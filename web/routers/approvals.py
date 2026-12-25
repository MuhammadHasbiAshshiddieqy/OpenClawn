"""Approval & Proposal routes: /approvals, /approvals/center, /approvals/summary, /approval/{id}, /approve, /proposals/resolve."""

import asyncio
import json
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.event_bus import RUNTIME_EVENTS
from core.late_execute import execute_orphan_approval
from core.tool_dispatch import build_approval_diff
from infra.tenant import current_tenant_id
from web.runtime import get_main

router = APIRouter()


async def _query_proposals(m, request: Request, limit: int = 50) -> list[dict]:
    tid = current_tenant_id()
    owner_filter = m._session_owner_filter(request)
    if owner_filter is None:
        rows = await m.db.fetchall(
            """SELECT id, approval_id, session_id, tool_name, tool_input, owner_user_id, created_at
               FROM approval_log WHERE decision='proposal:pending'
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
               ORDER BY id DESC LIMIT ?""",
            (tid, tid, limit),
        )
    elif m.CONFIG.strict_ownership:
        rows = await m.db.fetchall(
            """SELECT id, approval_id, session_id, tool_name, tool_input, owner_user_id, created_at
               FROM approval_log WHERE decision='proposal:pending'
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                 AND owner_user_id=?
               ORDER BY id DESC LIMIT ?""",
            (tid, tid, owner_filter, limit),
        )
    else:
        rows = await m.db.fetchall(
            """SELECT id, approval_id, session_id, tool_name, tool_input, owner_user_id, created_at
               FROM approval_log WHERE decision='proposal:pending'
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                 AND (owner_user_id IS NULL OR owner_user_id=?)
               ORDER BY id DESC LIMIT ?""",
            (tid, tid, owner_filter, limit),
        )
    return [dict(r) for r in rows]


async def _query_history(m, request: Request, limit: int = 30) -> list[dict]:
    tid = current_tenant_id()
    owner_filter = m._session_owner_filter(request)
    if owner_filter is None:
        rows = await m.db.fetchall(
            """SELECT id, approval_id, session_id, tool_name, decision, created_at
               FROM approval_log
               WHERE decision NOT IN ('pending', 'proposal:pending')
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
               ORDER BY id DESC LIMIT ?""",
            (tid, tid, limit),
        )
    elif m.CONFIG.strict_ownership:
        rows = await m.db.fetchall(
            """SELECT id, approval_id, session_id, tool_name, decision, created_at
               FROM approval_log
               WHERE decision NOT IN ('pending', 'proposal:pending')
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                 AND owner_user_id=?
               ORDER BY id DESC LIMIT ?""",
            (tid, tid, owner_filter, limit),
        )
    else:
        rows = await m.db.fetchall(
            """SELECT id, approval_id, session_id, tool_name, decision, created_at
               FROM approval_log
               WHERE decision NOT IN ('pending', 'proposal:pending')
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                 AND (owner_user_id IS NULL OR owner_user_id=?)
               ORDER BY id DESC LIMIT ?""",
            (tid, tid, owner_filter, limit),
        )
    return [dict(r) for r in rows]


async def _collect_pending(m, request: Request, session_id: str | None = None) -> list[dict]:
    owner_filter = m._session_owner_filter(request)
    return await m.approval_gate.pending_list_with_orphans(
        session_id,
        owner_user_id=owner_filter,
        strict_ownership=m.CONFIG.strict_ownership,
    )


@router.get("/approvals")
async def approvals(request: Request, session_id: str | None = None):
    m = get_main()
    return {"pending": await _collect_pending(m, request, session_id=session_id)}


@router.get("/approvals/summary")
async def approvals_summary(request: Request):
    m = get_main()
    pending = await _collect_pending(m, request)
    live = sum(1 for p in pending if not p.get("orphan"))
    orphan = sum(1 for p in pending if p.get("orphan"))
    proposals = await _query_proposals(m, request, limit=200)
    return {
        "live": live,
        "orphan": orphan,
        "proposals": len(proposals),
        "total_pending": live + orphan + len(proposals),
    }


@router.get("/approvals/center", response_class=HTMLResponse)
async def approvals_center_page(request: Request):
    m = get_main()
    pending, raw_proposals, history, ui_ctx = await asyncio.gather(
        _collect_pending(m, request),
        _query_proposals(m, request),
        _query_history(m, request),
        m._ui_ctx("approvals", request),
    )
    ws_root = m.CONFIG.workspace_root

    def _attach_diff(item: dict) -> dict:
        raw_input = item.get("tool_input")
        parsed_input = raw_input
        if isinstance(raw_input, str):
            try:
                parsed_input = json.loads(raw_input)
            except (json.JSONDecodeError, TypeError):
                parsed_input = {}
        diff_text = (
            build_approval_diff(item.get("tool_name", ""), parsed_input, ws_root)
            if isinstance(parsed_input, dict)
            else ""
        )
        pretty_input = (
            json.dumps(parsed_input, indent=2, ensure_ascii=False)
            if isinstance(parsed_input, (dict, list))
            else str(raw_input or "")
        )
        return {**item, "diff_preview": diff_text, "tool_input_pretty": pretty_input}

    live_pending = [_attach_diff(p) for p in pending if not p.get("orphan")]
    orphan_pending = [_attach_diff(p) for p in pending if p.get("orphan")]
    proposals = [_attach_diff(p) for p in raw_proposals]
    raw_notice = request.query_params.get("notice", "")
    notice = (
        raw_notice
        if raw_notice in {"invalid", "not_found", "dismissed", "executed", "failed"}
        else ""
    )
    return m.templates.TemplateResponse(
        request,
        "approvals.html",
        {
            "live_pending": live_pending,
            "orphan_pending": orphan_pending,
            "proposals": proposals,
            "history": history,
            "notice": notice,
            **ui_ctx,
        },
    )


@router.post("/proposals/resolve")
async def resolve_proposal(request: Request):
    m = get_main()
    m._require_role(request, "member")
    form = await request.form()
    try:
        proposal_id = int(form.get("proposal_id") or 0)
    except (ValueError, TypeError):
        proposal_id = 0
    action = (form.get("action") or "").strip().lower()
    want_json = "application/json" in (request.headers.get("accept") or "")

    if not proposal_id or action not in ("approve", "dismiss"):
        payload = {"ok": False, "error": "proposal_id dan action (approve|dismiss) wajib"}
        return (
            JSONResponse(payload, status_code=400)
            if want_json
            else RedirectResponse(url="/approvals/center?notice=invalid", status_code=303)
        )

    tid = current_tenant_id()
    row = await m.db.fetchone(
        """SELECT id, approval_id, session_id, tool_name, tool_input, owner_user_id
           FROM approval_log
           WHERE id=? AND decision='proposal:pending'
             AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
        (proposal_id, tid, tid),
    )
    if row is None:
        payload = {"ok": False, "error": "proposal not found or already resolved"}
        return (
            JSONResponse(payload, status_code=404)
            if want_json
            else RedirectResponse(url="/approvals/center?notice=not_found", status_code=303)
        )

    if not m._can_access_owned_resource(request, row["owner_user_id"]):
        raise StarletteHTTPException(status_code=403, detail="forbidden")

    if action == "dismiss":
        await m.db.execute(
            "UPDATE approval_log SET decision='proposal:rejected' "
            "WHERE id=? AND decision='proposal:pending' "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (proposal_id, tid, tid),
        )
        RUNTIME_EVENTS.publish_nowait(
            "approval_changed",
            {
                "action": "proposal_resolved",
                "proposal_id": proposal_id,
                "decision": "proposal:rejected",
            },
            tenant_id=tid,
        )
        payload = {"ok": True, "proposal_id": proposal_id, "decision": "proposal:rejected"}
        return (
            JSONResponse(payload)
            if want_json
            else RedirectResponse(url="/approvals/center?notice=dismissed", status_code=303)
        )

    # Approve & execute fail-closed via execute_orphan_approval bila sesi sumber valid.
    approval_id = row["approval_id"] or uuid.uuid4().hex
    claim_cur = await m.db.execute(
        "UPDATE approval_log SET approval_id=?, decision='pending' "
        "WHERE id=? AND decision='proposal:pending' "
        "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (approval_id, proposal_id, tid, tid),
    )
    if claim_cur.rowcount <= 0:
        return (
            JSONResponse({"ok": False, "error": "proposal already resolved"}, status_code=409)
            if want_json
            else RedirectResponse(url="/approvals/center", status_code=303)
        )
    outcome = await execute_orphan_approval(
        m.db,
        m.CONFIG,
        m.approval_gate,
        approval_id,
        workdir_roots=m._workdir_roots_for(request),
    )
    if not outcome.get("ok"):
        # Pastikan tidak tersangkut di 'pending' bila sesi sumber (mis. autopilot) tak ada.
        await m.db.execute(
            "UPDATE approval_log SET decision='proposal:rejected' "
            "WHERE id=? AND decision='pending' "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (proposal_id, tid, tid),
        )
    RUNTIME_EVENTS.publish_nowait(
        "approval_changed",
        {
            "action": "proposal_resolved",
            "proposal_id": proposal_id,
            "decision": "executed" if outcome.get("ok") else "proposal:rejected",
        },
        tenant_id=tid,
    )
    payload = {
        "ok": bool(outcome.get("ok")),
        "proposal_id": proposal_id,
        "approval_id": approval_id,
        "executed": bool(outcome.get("executed")),
        "result": outcome.get("result"),
        "error": outcome.get("error"),
    }
    if want_json:
        return JSONResponse(payload, status_code=200 if payload["ok"] else 409)
    notice = "executed" if payload["ok"] else "failed"
    return RedirectResponse(url=f"/approvals/center?notice={notice}", status_code=303)


@router.get("/approval/{approval_id}")
async def get_approval_status(request: Request, approval_id: str):
    m = get_main()
    tid = current_tenant_id()
    row = await m.db.fetchone(
        """SELECT approval_id, session_id, tool_name, tool_input, decision, created_at, owner_user_id
           FROM approval_log
           WHERE approval_id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
        (approval_id, tid, tid),
    )
    if row is None:
        raise StarletteHTTPException(status_code=404, detail="approval not found")
    if not m._can_access_owned_resource(request, row["owner_user_id"]):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    return {
        "approval_id": row["approval_id"],
        "session_id": row["session_id"],
        "tool_name": row["tool_name"],
        "tool_input": json.loads(row["tool_input"]) if row["tool_input"] else None,
        "decision": row["decision"],
        "created_at": row["created_at"],
    }


@router.post("/approve")
async def approve(request: Request):
    m = get_main()
    m._require_role(request, "member")
    form = await request.form()
    approval_id = (form.get("approval_id") or "").strip()
    decision = (form.get("decision") or "").strip().lower()
    redirect_center = (form.get("redirect") or "").strip() == "center"
    want_json = "application/json" in (request.headers.get("accept") or "")

    def _done(payload: dict, notice: str, status_code: int = 200):
        if redirect_center and not want_json:
            return RedirectResponse(url=f"/approvals/center?notice={notice}", status_code=303)
        if status_code != 200:
            return JSONResponse(payload, status_code=status_code)
        return payload

    if not approval_id or decision not in ("approve", "reject"):
        return _done(
            {"ok": False, "error": "approval_id dan decision (approve|reject) wajib"},
            "invalid",
        )

    tid = current_tenant_id()
    pending = m.approval_gate.find_pending(approval_id)
    if pending is not None:
        pending_tenant = getattr(pending, "tenant_id", None)
        if pending_tenant and pending_tenant != tid:
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        if not m._can_access_owned_resource(request, pending.owner_user_id):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        resolved = m.approval_gate.resolve(approval_id, decision == "approve")
        notice = ("executed" if decision == "approve" else "dismissed") if resolved else "failed"
        return _done({"ok": resolved, "approval_id": approval_id, "decision": decision}, notice)

    row = await m.db.fetchone(
        "SELECT owner_user_id FROM approval_log WHERE approval_id=? AND decision='pending' "
        "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (approval_id, tid, tid),
    )
    if row is None:
        return _done(
            {"ok": False, "error": "approval tidak ditemukan atau sudah diputuskan"},
            "not_found",
        )
    if not m._can_access_owned_resource(request, row["owner_user_id"]):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)

    pg_coord = getattr(m, "pg_coordinator", None)
    if pg_coord is not None and getattr(pg_coord, "is_healthy", False):
        await pg_coord.publish(
            "approval_resolved",
            {"approval_id": approval_id, "approved": decision == "approve"},
        )
        expected_decisions = (
            ("approved", "approved:late") if decision == "approve" else ("rejected",)
        )
        for _ in range(20):
            await asyncio.sleep(0.05)
            check = await m.db.fetchone(
                "SELECT decision FROM approval_log WHERE approval_id=? "
                "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
                (approval_id, tid, tid),
            )
            if check is not None and check.get("decision") != "pending":
                actual = str(check.get("decision") or "")
                matched = actual in expected_decisions
                if matched:
                    return _done(
                        {
                            "ok": True,
                            "approval_id": approval_id,
                            "decision": decision,
                            "relayed": True,
                        },
                        "executed" if decision == "approve" else "dismissed",
                    )
                return _done(
                    {
                        "ok": False,
                        "approval_id": approval_id,
                        "decision": actual,
                        "error": f"approval already {actual}",
                    },
                    "failed",
                )

    if decision == "reject":
        finalized = await m.approval_gate.finalize_orphan(approval_id, "rejected")
        return _done(
            {"ok": finalized, "approval_id": approval_id, "decision": "rejected"},
            "dismissed" if finalized else "failed",
        )

    outcome = await execute_orphan_approval(
        m.db,
        m.CONFIG,
        m.approval_gate,
        approval_id,
        workdir_roots=m._workdir_roots_for(request),
    )
    return _done(
        {
            "ok": outcome["ok"],
            "approval_id": approval_id,
            "decision": "approved" if outcome["ok"] else decision,
            "executed": outcome.get("executed", False),
            "result": outcome.get("result"),
            "error": outcome.get("error"),
        },
        "executed" if outcome["ok"] else "failed",
    )
