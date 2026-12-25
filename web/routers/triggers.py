"""Signed inbound webhook triggers UI & public HMAC-verified receiver (/hooks/{slug})."""

import json
import uuid
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core.agent_loop import AgentConfig
from core.webhook_triggers import (
    VALID_SOURCES,
    WebhookTriggerStore,
    render_trigger_prompt,
    verify_webhook_signature,
)
from infra.logging import log
from infra.tenant import CURRENT_TENANT_ID
from security.vault import Vault
from web.runtime import get_main

router = APIRouter()


@router.get("/triggers", response_class=HTMLResponse)
async def triggers_page(request: Request):
    m = get_main()
    store = WebhookTriggerStore(m.db)
    triggers = await store.list_all()
    events = await store.recent_events(limit=30)
    return m.templates.TemplateResponse(
        request,
        "triggers.html",
        {
            "triggers": triggers,
            "events": events,
            "roles": m.available_roles(),
            "sources": VALID_SOURCES,
            "base_url": str(request.base_url).rstrip("/"),
            "msg": request.query_params.get("msg", ""),
            "error": request.query_params.get("err", ""),
            **await m._ui_ctx("triggers", request),
        },
    )


@router.post("/triggers/create")
async def triggers_create(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    role = (form.get("role") or "").strip()
    if role not in m.available_roles():
        err = f"Unknown role: {role}"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else RedirectResponse(url=f"/triggers?err={quote(err)}", status_code=303)
        )
    res = await WebhookTriggerStore(m.db).create(
        slug=str(form.get("slug") or ""),
        name=str(form.get("name") or ""),
        source_type=str(form.get("source_type") or "generic"),
        role=role,
        prompt_template=str(form.get("prompt_template") or ""),
        secret_vault_key=str(form.get("secret_vault_key") or ""),
    )
    if want_json:
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)
    if not res.get("ok"):
        return RedirectResponse(
            url=f"/triggers?err={quote(str(res.get('error')))}", status_code=303
        )
    return RedirectResponse(url="/triggers?msg=created", status_code=303)


@router.post("/triggers/{trigger_id}/toggle")
async def triggers_toggle(request: Request, trigger_id: int):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    enabled = (form.get("enabled") or "") == "1"
    await WebhookTriggerStore(m.db).set_enabled(trigger_id, enabled)
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": True, "id": trigger_id, "enabled": enabled})
    return RedirectResponse(url="/triggers?msg=updated", status_code=303)


@router.post("/triggers/{trigger_id}/delete")
async def triggers_delete(request: Request, trigger_id: int):
    m = get_main()
    m._require_role(request, "admin")
    deleted = await WebhookTriggerStore(m.db).delete(trigger_id)
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": deleted, "id": trigger_id}, status_code=200 if deleted else 404)
    return RedirectResponse(url="/triggers?msg=deleted", status_code=303)


@router.post("/hooks/{slug}")
async def receive_webhook(request: Request, slug: str):
    """Public signed webhook receiver (fail-closed HMAC-SHA256 + proposal-gated autopilot)."""
    m = get_main()
    store = WebhookTriggerStore(m.db)
    trigger = await store.get_by_slug(slug)
    if not trigger or not trigger.get("enabled"):
        return JSONResponse({"ok": False, "error": "trigger not found"}, status_code=404)

    raw_body = await request.body()
    delivery_id = (
        request.headers.get("x-github-delivery")
        or request.headers.get("x-request-id")
        or uuid.uuid4().hex
    )
    event_type = (
        request.headers.get("x-github-event")
        or request.headers.get("x-event-type")
        or trigger.get("source_type")
        or "generic"
    )
    tenant_id = trigger.get("tenant_id") or "default"
    tok = CURRENT_TENANT_ID.set(tenant_id)
    try:
        try:
            secret = await Vault(db=m.db).get(trigger["secret_vault_key"])
        except ValueError:
            await store.record_event(
                trigger_id=trigger["id"],
                tenant_id=tenant_id,
                delivery_id=delivery_id,
                event_type=event_type,
                status="error",
                error="secret_not_configured",
            )
            return JSONResponse(
                {"ok": False, "error": "trigger secret unavailable"}, status_code=401
            )

        sig_ok, sig_reason = verify_webhook_signature(raw_body, secret, dict(request.headers))
        if not sig_ok:
            log.warning("webhook_signature_rejected", slug=slug, reason=sig_reason)
            await store.record_event(
                trigger_id=trigger["id"],
                tenant_id=tenant_id,
                delivery_id=delivery_id,
                event_type=event_type,
                status="rejected",
                error=sig_reason,
            )
            return JSONResponse({"ok": False, "error": sig_reason}, status_code=401)

        try:
            payload = json.loads(raw_body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {}

        prompt, shield_err = render_trigger_prompt(
            trigger["prompt_template"], event_type, payload if isinstance(payload, dict) else {}
        )
        if shield_err or not prompt:
            await store.record_event(
                trigger_id=trigger["id"],
                tenant_id=tenant_id,
                delivery_id=delivery_id,
                event_type=event_type,
                status="blocked",
                error=shield_err or "shield_blocked",
            )
            return JSONResponse({"ok": False, "error": shield_err or "blocked"}, status_code=400)

        session_id = f"hook-{slug}-{delivery_id[:8]}"
        before_row = await m.db.fetchone(
            "SELECT COUNT(*) AS n FROM approval_log WHERE session_id=? AND decision='proposal:pending'",
            (session_id,),
        )
        before = (before_row or {}).get("n", 0)
        agent = m.AgentLoop(
            AgentConfig(
                role=trigger["role"],
                session_id=session_id,
                autopilot=True,
                persist_history=False,
            ),
            db=m.db,
            approval=m.approval_gate,
            question_gate=m.question_gate,
        )
        try:
            async for _ev in agent.run(prompt):
                pass
        except Exception as exc:  # noqa: BLE001
            await store.record_event(
                trigger_id=trigger["id"],
                tenant_id=tenant_id,
                delivery_id=delivery_id,
                event_type=event_type,
                status="error",
                session_id=session_id,
                error=str(exc),
            )
            return JSONResponse({"ok": False, "error": "trigger execution failed"}, status_code=500)

        after_row = await m.db.fetchone(
            "SELECT COUNT(*) AS n FROM approval_log WHERE session_id=? AND decision='proposal:pending'",
            (session_id,),
        )
        proposals = max(0, (after_row or {}).get("n", 0) - before)
        await store.record_event(
            trigger_id=trigger["id"],
            tenant_id=tenant_id,
            delivery_id=delivery_id,
            event_type=event_type,
            status="ok",
            session_id=session_id,
            proposals=proposals,
        )
        return {
            "ok": True,
            "delivery_id": delivery_id,
            "session_id": session_id,
            "proposals": proposals,
            "status": "ok",
        }
    finally:
        CURRENT_TENANT_ID.reset(tok)
