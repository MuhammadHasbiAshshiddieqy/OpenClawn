"""Metrics, evidence, feedback, audit chain, and calibration routes."""

import asyncio
import hmac
import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.audit import RoutingAuditor
from core.audit_anchor import verify_against_anchors, write_anchor
from core.audit_chain import AuditChain
from core.budget import CostBudgetGuard
from core.calibration import CalibrationStore, RoutingCalibrator
from core.compliance import ComplianceReporter
from core.otel_adapter import build_otel_genai_snapshot
from core.prometheus_metrics import render_prometheus_metrics
from core.tool_audit import ToolAudit
from infra.logging import log
from infra.tenant import current_tenant_id
from web.runtime import get_main

router = APIRouter()


@router.get("/evidence/{event_id}")
async def get_turn_evidence(request: Request, event_id: int):
    m = get_main()
    tid = current_tenant_id()
    row = await m.db.fetchone(
        "SELECT id, session_id, role, user_id, evidence_json, created_at "
        "FROM routing_events WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (event_id, tid, tid),
    )
    if row is None:
        raise StarletteHTTPException(status_code=404, detail="evidence not found")
    owner = row["user_id"] if row["user_id"] and row["user_id"] != "default" else None
    if not m._can_access_owned_resource(request, owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    return {
        "event_id": row["id"],
        "session_id": row["session_id"],
        "role": row["role"],
        "created_at": row["created_at"],
        "evidence": json.loads(row["evidence_json"]) if row["evidence_json"] else None,
    }


@router.get("/metrics", response_class=HTMLResponse)
async def metrics(request: Request):
    m = get_main()
    auditor = RoutingAuditor(m.db)
    store = CalibrationStore(m.db)
    (
        report,
        role_report,
        cost_savings,
        tool_stats,
        budget_status,
        current_offset,
        history,
        ui_ctx,
    ) = await asyncio.gather(
        auditor.calibration_report(),
        auditor.role_report(),
        auditor.cost_savings_report(),
        ToolAudit(m.db).summary(),
        CostBudgetGuard(m.db, m.CONFIG).check_today(),
        store.get_offset(),
        store.history(),
        m._ui_ctx("metrics", request),
    )
    calibration = RoutingCalibrator().summary(report)
    calibration["current_offset"] = current_offset
    calibration["history"] = history
    calibration["auto_apply"] = m.CONFIG.calibration_auto_apply
    return m.templates.TemplateResponse(
        request,
        "metrics.html",
        {
            "report": report,
            "role_report": role_report,
            "calibration": calibration,
            "tool_stats": tool_stats,
            "cost_savings": cost_savings,
            "budget": budget_status.to_dict(),
            **ui_ctx,
        },
    )


@router.get("/metrics/roles")
async def metrics_roles_json():
    m = get_main()
    return {"roles": await RoutingAuditor(m.db).role_report()}


@router.get("/metrics/identities")
async def metrics_identities_json():
    m = get_main()
    return {"identities": await RoutingAuditor(m.db).identity_report()}


@router.get("/metrics/cost-savings")
async def metrics_cost_savings_json():
    m = get_main()
    return await RoutingAuditor(m.db).cost_savings_report()


@router.get("/metrics/budget")
async def metrics_budget_json():
    m = get_main()
    return (await CostBudgetGuard(m.db, m.CONFIG).check_today()).to_dict()


def _check_metrics_bearer(m, request: Request) -> JSONResponse | None:
    if m.CONFIG.metrics_token:
        supplied = request.headers.get("authorization", "")
        expected = f"Bearer {m.CONFIG.metrics_token}"
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            return JSONResponse(
                {"ok": False, "error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
    return None


@router.get("/metrics/otel")
async def metrics_otel_json(request: Request, limit: int = 50):
    m = get_main()
    denied = _check_metrics_bearer(m, request)
    if denied is not None:
        return denied
    clamped = max(1, min(200, limit))
    return await build_otel_genai_snapshot(
        m.db, service_name=m.CONFIG.otel_service_name, limit=clamped
    )


@router.get("/metrics/prometheus")
async def metrics_prometheus(request: Request):
    m = get_main()
    denied = _check_metrics_bearer(m, request)
    if denied is not None:
        return denied
    return PlainTextResponse(
        await render_prometheus_metrics(m.db),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@router.post("/feedback/{event_id}")
async def submit_human_feedback(event_id: int, request: Request):
    m = get_main()
    m._require_role(request, "member")
    form = await request.form()
    try:
        rating = int(form.get("rating") or 0)
    except (ValueError, TypeError):
        rating = 0
    if not 1 <= rating <= 5:
        return JSONResponse(
            {"ok": False, "error": "rating harus 1-5"},
            status_code=400,
        )
    tid = current_tenant_id()
    row = await m.db.fetchone(
        "SELECT id, user_id FROM routing_events "
        "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (event_id, tid, tid),
    )
    if row is None:
        raise StarletteHTTPException(status_code=404, detail="event not found")
    owner = row["user_id"] if row["user_id"] and row["user_id"] != "default" else None
    if not m._can_access_owned_resource(request, owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    ok = await RoutingAuditor(m.db).set_human_feedback(event_id, rating)
    if not ok:
        raise StarletteHTTPException(status_code=404, detail="event not found")
    return {"ok": True, "event_id": event_id, "rating": rating}


@router.get("/audit/verify")
async def audit_verify(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    chain = AuditChain(m.db)
    result = await chain.verify()
    anchors = await verify_against_anchors(m.db, m.CONFIG.audit_anchor_path)
    return {**result, "head": await chain.head(), "anchors": anchors}


@router.post("/audit/anchor")
async def audit_anchor_now(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    entry = await write_anchor(m.db, m.CONFIG.audit_anchor_path)
    return {"written": entry is not None, "anchor": entry}


@router.get("/compliance/agbom")
async def compliance_agbom_export(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    bundle = await ComplianceReporter(m.db, m.CONFIG).build_agbom()
    return JSONResponse(
        bundle,
        headers={"Content-Disposition": 'attachment; filename="openclawn-agbom.json"'},
    )


@router.get("/compliance/report")
async def compliance_report_export(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    md = await ComplianceReporter(m.db, m.CONFIG).render_eu_ai_act_markdown()
    return PlainTextResponse(
        md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="openclawn-eu-ai-act-report.md"'},
    )


@router.post("/calibration/apply")
async def calibration_apply(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    try:
        delta = int(form.get("delta") or 0)
    except (ValueError, TypeError):
        delta = 0
    delta = max(-1, min(1, delta))
    if delta == 0:
        return RedirectResponse(url="/metrics", status_code=303)
    reason = (form.get("reason") or "kalibrasi dari /metrics").strip()
    result = await CalibrationStore(m.db).apply(delta, reason, source="calibration")
    log.info("calibration_applied", **result, reason=reason)
    return RedirectResponse(url="/metrics", status_code=303)


@router.post("/calibration/revert")
async def calibration_revert(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    result = await CalibrationStore(m.db).revert()
    log.info("calibration_reverted", **result)
    return RedirectResponse(url="/metrics", status_code=303)
