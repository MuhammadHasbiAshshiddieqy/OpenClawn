"""A2A Gateway routes: /.well-known/agent.json, /a2a/tasks/send, /a2a/tasks/{task_id}."""

import asyncio
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.a2a import build_agent_card, extract_a2a_request, format_a2a_task
from core.agent_loop import AgentConfig
from core.background_runner import BackgroundQueueFull, wants_async_request
from infra.logging import log
from infra.tenant import current_tenant_id
from web.runtime import get_main

router = APIRouter()


@router.get("/.well-known/agent.json")
async def a2a_agent_card(request: Request):
    m = get_main()
    base_url = str(request.base_url).rstrip("/")
    return build_agent_card(base_url, m.CONFIG)


@router.post("/a2a/tasks/send")
async def a2a_send_task(request: Request):
    m = get_main()
    a2a_authed = bool(getattr(request.state, "a2a_authenticated", False))
    if not a2a_authed:
        m._require_role(request, "member")

    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001 — invalid JSON returns 400
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)

    try:
        is_jsonrpc, rpc_id, role, prompt, req_task_id = extract_a2a_request(payload)
    except ValueError as exc:
        if payload.get("jsonrpc") == "2.0":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "error": {"code": -32601, "message": str(exc)},
                },
                status_code=400,
            )
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    if role not in m.available_roles():
        return JSONResponse({"ok": False, "error": f"unknown role: {role}"}, status_code=400)
    if not prompt:
        return JSONResponse({"ok": False, "error": "prompt is required"}, status_code=400)

    claims = getattr(request.state, "agent_token_claims", None)
    if claims is not None and claims.role and claims.role != role:
        return JSONResponse(
            {"ok": False, "error": f"agent token scoped to role '{claims.role}', not '{role}'"},
            status_code=403,
        )

    tid = current_tenant_id()
    task_id = req_task_id or f"a2a-{uuid.uuid4().hex[:12]}"
    existing = await m.db.fetchone(
        "SELECT id FROM task_graphs WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (task_id, tid, tid),
    )
    if existing is not None:
        if is_jsonrpc:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32602, "message": "task_id already exists"},
                },
                status_code=409,
            )
        return JSONResponse({"ok": False, "error": "task_id already exists"}, status_code=409)

    session_id = f"a2a-{task_id}"
    current_user = getattr(request.state, "user", None)
    owner_user_id = (
        claims.user_id if claims is not None else (str(current_user.id) if current_user else None)
    )
    allowed_override = (
        frozenset(claims.allowed_tools) if (claims is not None and claims.allowed_tools) else None
    )

    ins_cur = await m.db.execute(
        """INSERT OR IGNORE INTO task_graphs (id, tenant_id, goal, owner_user_id, session_id, status)
           VALUES (?, ?, ?, ?, ?, 'running')""",
        (task_id, tid, prompt[:240], owner_user_id, session_id),
    )
    if not ins_cur.rowcount:
        if is_jsonrpc:
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32602, "message": "task_id already exists"},
                },
                status_code=409,
            )
        return JSONResponse({"ok": False, "error": "task_id already exists"}, status_code=409)
    await m.db.execute(
        """INSERT INTO task_nodes (task_id, node_id, role, prompt, depends_on_json, status, session_id)
           VALUES (?, 'a2a', ?, ?, '[]', 'running', ?)""",
        (task_id, role, prompt, session_id),
    )

    # autopilot=True wajib agar tool butuh-approval selalu diantri sebagai proposal (CLAUDE.md §1).
    agent = m.AgentLoop(
        AgentConfig(
            role=role,
            session_id=session_id,
            user_id=owner_user_id or "default",
            autopilot=True,
            persist_history=False,
            access_role=m._access_role_of(request),
            workdir_roots=()
            if getattr(request.state, "a2a_authenticated", False)
            else m._workdir_roots_for(request),
            task_id=task_id,
            node_id="a2a",
            allowed_tools_override=allowed_override,
            tenant_id=current_tenant_id(),
        ),
        db=m.db,
        approval=m.approval_gate,
        question_gate=m.question_gate,
    )

    async def _mark_a2a_terminal(status: str, result_text: str, error_msg: str | None) -> None:
        await m.db.execute(
            "UPDATE task_nodes SET status=?, attempt_count=1, result_summary=?, error=?, "
            "updated_at=CURRENT_TIMESTAMP WHERE task_id=? AND node_id='a2a'",
            (status, result_text[:2000] if result_text else None, error_msg, task_id),
        )
        await m.db.execute(
            "UPDATE task_graphs SET status=?, finished_at=CURRENT_TIMESTAMP WHERE id=?",
            (status, task_id),
        )

    async def _execute_a2a(*, compact: bool = False) -> dict:
        output_parts: list[str] = []
        error_msg: str | None = None
        final_status = "completed"
        try:
            async for ev in agent.run(prompt):
                if ev.type == "token":
                    output_parts.append(ev.text)
                elif ev.type == "error":
                    final_status = "failed"
                    error_msg = ev.text or ev.detail or "agent error"
                elif ev.type == "guardrail" and getattr(ev, "replacement_text", None) is not None:
                    output_parts = [ev.replacement_text or ""]
                elif ev.type == "guardrail" and ev.text == "blocked":
                    output_parts = [f"[blocked: {ev.detail or 'guardrail'}]"]
        except asyncio.CancelledError:
            await asyncio.shield(_mark_a2a_terminal("failed", "".join(output_parts), "cancelled"))
            raise
        except Exception as exc:  # noqa: BLE001 — fail-safe task error reporting
            log.error("a2a_task_failed", task_id=task_id, role=role, error=str(exc))
            final_status = "failed"
            error_msg = str(exc)

        result_text = "".join(output_parts)
        await _mark_a2a_terminal(final_status, result_text, error_msg)
        if compact:
            return {"task_id": task_id, "status": final_status, "role": role}
        return format_a2a_task(task_id, final_status, role, text=result_text, error=error_msg)

    if wants_async_request(request, payload):

        async def _on_cancel_a2a() -> None:
            await _mark_a2a_terminal("failed", "", "cancelled")

        try:
            job = m.bg_runner.submit(
                "a2a_task",
                lambda: _execute_a2a(compact=True),
                tenant_id=tid,
                owner_user_id=owner_user_id,
                meta={"task_id": task_id, "role": role},
                on_cancel=_on_cancel_a2a,
            )
        except BackgroundQueueFull:
            await _mark_a2a_terminal("failed", "", "queue_full")
            return JSONResponse({"ok": False, "error": "queue_full"}, status_code=503)
        task_accepted = {
            **format_a2a_task(task_id, "running", role),
            "accepted": True,
            "job_id": job["job_id"],
            "status_url": f"/a2a/tasks/{task_id}",
        }
        body_out = (
            {"jsonrpc": "2.0", "id": rpc_id, "result": task_accepted}
            if is_jsonrpc
            else task_accepted
        )
        return JSONResponse(body_out, status_code=202)

    task_obj = await _execute_a2a()
    if is_jsonrpc:
        return {"jsonrpc": "2.0", "id": rpc_id, "result": task_obj}
    return task_obj


@router.get("/a2a/tasks/{task_id}")
async def a2a_get_task(request: Request, task_id: str):
    m = get_main()
    a2a_authed = bool(getattr(request.state, "a2a_authenticated", False))
    tid = current_tenant_id()
    task_row = await m.db.fetchone(
        "SELECT id, status, owner_user_id FROM task_graphs "
        "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (task_id, tid, tid),
    )
    if task_row is None:
        raise StarletteHTTPException(status_code=404, detail="task not found")
    node_rows = await m.db.fetchall(
        "SELECT role, result_summary, error FROM task_nodes WHERE task_id=? ORDER BY id",
        (task_id,),
    )
    node_row = node_rows[0] if node_rows else None
    claims = getattr(request.state, "agent_token_claims", None)
    if claims is not None:
        if task_row["owner_user_id"] is None and m.CONFIG.strict_ownership:
            raise StarletteHTTPException(status_code=403, detail="forbidden")
        if task_row["owner_user_id"] and task_row["owner_user_id"] != claims.user_id:
            raise StarletteHTTPException(status_code=403, detail="forbidden")
        if claims.role and any(nr.get("role") and nr["role"] != claims.role for nr in node_rows):
            raise StarletteHTTPException(status_code=403, detail="forbidden")
    elif not a2a_authed and not m._can_access_owned_resource(request, task_row["owner_user_id"]):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    role = node_row["role"] if node_row else "pm"
    text = (node_row["result_summary"] or "") if node_row else ""
    error = node_row["error"] if node_row else None
    return format_a2a_task(task_row["id"], task_row["status"], role, text=text, error=error)
