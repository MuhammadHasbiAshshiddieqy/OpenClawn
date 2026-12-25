"""Signed inbound webhook triggers UI & public HMAC-verified receiver (/hooks/{slug})."""

import hashlib
import hmac
import json
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core.agent_loop import AgentConfig
from core.background_runner import BackgroundQueueFull, wants_async_request
from core.notifications import (
    VALID_CHANNEL_TYPES,
    VALID_EVENT_TYPES,
    NotificationWebhookStore,
    send_notification,
)
from core.webhook_triggers import (
    VALID_SOURCES,
    WebhookTriggerStore,
    render_trigger_prompt,
    verify_webhook_signature,
)
from urllib.parse import urlparse

from infra.logging import log
from infra.tenant import CURRENT_TENANT_ID
from infra.users import role_at_least
from security.vault import Vault
from tools.web import vault_key_allowed
from web.runtime import get_main

router = APIRouter()
_INFLIGHT_DELIVERIES: set[tuple[int, str]] = set()


def _mask_url(url: str) -> str:
    try:
        p = urlparse(url or "")
        if p.scheme and p.hostname:
            return f"{p.scheme}://{p.hostname}/•••"
    except ValueError:
        pass
    return "•••"


def _is_admin_req(m, request: Request) -> bool:
    if not m.CONFIG.auth_active:
        return True
    user = getattr(request.state, "user", None)
    return user is not None and role_at_least(user.access_role, "admin")


@router.get("/triggers", response_class=HTMLResponse)
async def triggers_page(request: Request):
    m = get_main()
    store = WebhookTriggerStore(m.db)
    triggers = await store.list_all()
    events = await store.recent_events(limit=30)
    notifications = await NotificationWebhookStore(m.db).list_all()
    ui_ctx = await m._ui_ctx("triggers", request)
    if not ui_ctx["is_admin"]:
        triggers = [{**t, "secret_vault_key": "•••"} for t in triggers]
        notifications = [
            {
                **n,
                "url": _mask_url(n.get("url") or ""),
                "secret_vault_key": "•••" if n.get("secret_vault_key") else "",
            }
            for n in notifications
        ]
    return m.templates.TemplateResponse(
        request,
        "triggers.html",
        {
            "triggers": triggers,
            "events": events,
            "notifications": notifications,
            "channel_types": VALID_CHANNEL_TYPES,
            "notification_events": VALID_EVENT_TYPES,
            "roles": m.available_roles(),
            "sources": VALID_SOURCES,
            "base_url": str(request.base_url).rstrip("/"),
            "msg": (
                request.query_params.get("msg", "")
                if request.query_params.get("msg", "") in {"created", "updated", "deleted"}
                else ""
            ),
            "error": m._read_flash_error(request),
            **ui_ctx,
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
            else m._redirect_with_error(request, "/triggers", err)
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
        return m._redirect_with_error(request, "/triggers", str(res.get("error")))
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


@router.post("/triggers/{trigger_id}/test")
async def triggers_dry_run_test(request: Request, trigger_id: int):
    """Pure dry-run webhook test: checks Vault secret, HMAC-SHA256 round-trip, and Shield."""
    m = get_main()
    m._require_role(request, "admin")
    trigger = await WebhookTriggerStore(m.db).get_by_id(trigger_id)
    if not trigger:
        return JSONResponse({"ok": False, "error": "trigger not found"}, status_code=404)

    default_payload = {
        "repository": {"full_name": "demo/repo"},
        "title": "Dry-run test event",
        "summary": "Simulated signed webhook delivery",
    }
    event_type = trigger.get("source_type") or "generic"
    payload = default_payload
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        raw_req = await request.body()
        if raw_req.strip():
            try:
                body = json.loads(raw_req.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                return JSONResponse({"ok": False, "error": f"invalid json: {exc}"}, status_code=400)
            if isinstance(body, dict):
                if body.get("event_type"):
                    event_type = str(body["event_type"]).strip()[:80]
                if "payload" in body:
                    raw_p = body["payload"]
                    if isinstance(raw_p, str):
                        try:
                            parsed_p = json.loads(raw_p)
                        except json.JSONDecodeError as exc:
                            return JSONResponse(
                                {"ok": False, "error": f"invalid payload json: {exc}"},
                                status_code=400,
                            )
                        payload = parsed_p if isinstance(parsed_p, dict) else {"data": parsed_p}
                    elif isinstance(raw_p, dict):
                        payload = raw_p
    elif "form" in ctype:
        form = await request.form()
        if form.get("event_type"):
            event_type = str(form.get("event_type")).strip()[:80]
        raw_p = str(form.get("payload") or "").strip()
        if raw_p:
            try:
                parsed_p = json.loads(raw_p)
            except json.JSONDecodeError as exc:
                return JSONResponse(
                    {"ok": False, "error": f"invalid payload json: {exc}"}, status_code=400
                )
            payload = parsed_p if isinstance(parsed_p, dict) else {"data": parsed_p}

    secret = ""
    secret_configured = False
    if vault_key_allowed(trigger["secret_vault_key"]):
        try:
            secret = await Vault(db=m.db).get(trigger["secret_vault_key"])
            secret_configured = True
        except ValueError:
            secret_configured = False

    if secret_configured:
        raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        sig_ok, sig_reason = verify_webhook_signature(
            raw_body, secret, {"x-hub-signature-256": f"sha256={digest}"}
        )
    else:
        sig_ok, sig_reason = False, "secret_not_configured"

    rendered_prompt, shield_err = render_trigger_prompt(
        trigger["prompt_template"], event_type, payload
    )
    return JSONResponse(
        {
            "ok": bool(secret_configured and sig_ok and not shield_err),
            "trigger_id": trigger_id,
            "slug": trigger["slug"],
            "secret_configured": secret_configured,
            "signature_verified": sig_ok,
            "signature_reason": sig_reason,
            "shield_ok": shield_err is None,
            "shield_error": shield_err,
            "rendered_prompt": rendered_prompt or "",
        }
    )


@router.post("/hooks/{slug}")
async def receive_webhook(request: Request, slug: str):
    """Public signed webhook receiver (fail-closed HMAC-SHA256 + proposal-gated autopilot)."""
    m = get_main()
    store = WebhookTriggerStore(m.db)
    trigger = await store.get_by_slug(slug)
    if not trigger or not trigger.get("enabled"):
        return JSONResponse({"ok": False, "error": "trigger not found"}, status_code=404)

    raw_body = await request.body()
    explicit_delivery_id = (
        request.headers.get("x-github-delivery") or request.headers.get("x-request-id") or ""
    ).strip()
    delivery_id = explicit_delivery_id or uuid.uuid4().hex
    import re

    raw_event_type = (
        request.headers.get("x-github-event")
        or request.headers.get("x-event-type")
        or trigger.get("source_type")
        or "generic"
    ).strip()
    event_type = raw_event_type if re.match(r"^[a-zA-Z0-9._-]{1,64}$", raw_event_type) else "event"
    tenant_id = trigger.get("tenant_id") or "default"
    tok = CURRENT_TENANT_ID.set(tenant_id)
    try:
        try:
            if not vault_key_allowed(trigger["secret_vault_key"]):
                return JSONResponse({"ok": False, "error": "disallowed vault key"}, status_code=403)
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

        if explicit_delivery_id:
            if (trigger["id"], explicit_delivery_id) in _INFLIGHT_DELIVERIES:
                return JSONResponse({"ok": True, "duplicate": True}, status_code=200)
            dup = await m.db.fetchone(
                "SELECT id FROM webhook_events "
                "WHERE trigger_id=? AND delivery_id=? AND status!='rejected' LIMIT 1",
                (trigger["id"], explicit_delivery_id),
            )
            if dup is not None:
                return JSONResponse({"ok": True, "duplicate": True}, status_code=200)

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
        claimed_event_id: int | None = None
        if explicit_delivery_id:
            claim_cur = await m.db.execute(
                "INSERT OR IGNORE INTO webhook_events "
                "(trigger_id, tenant_id, delivery_id, event_type, status, session_id, proposals) "
                "VALUES (?, ?, ?, ?, 'queued', ?, 0)",
                (trigger["id"], tenant_id, explicit_delivery_id, event_type, session_id),
            )
            if not claim_cur.rowcount:
                return JSONResponse({"ok": True, "duplicate": True}, status_code=200)
            claimed_event_id = claim_cur.lastrowid

        async def _finish_event(status: str, *, proposals: int = 0, error: str | None = None):
            if claimed_event_id is not None:
                await m.db.execute(
                    "UPDATE webhook_events SET status=?, proposals=?, error=? WHERE id=?",
                    (status, proposals, error[:500] if error else None, claimed_event_id),
                )
            else:
                await store.record_event(
                    trigger_id=trigger["id"],
                    tenant_id=tenant_id,
                    delivery_id=delivery_id,
                    event_type=event_type,
                    status=status,
                    session_id=session_id,
                    proposals=proposals,
                    error=error,
                )

        if wants_async_request(request, default=m.CONFIG.webhook_async):
            inflight_key = (trigger["id"], explicit_delivery_id) if explicit_delivery_id else None
            if inflight_key is not None:
                _INFLIGHT_DELIVERIES.add(inflight_key)

            async def _run_hook_bg():
                try:
                    before_row_bg = await m.db.fetchone(
                        "SELECT COUNT(*) AS n FROM approval_log WHERE session_id=? AND decision='proposal:pending' "
                        "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
                        (session_id, tenant_id, tenant_id),
                    )
                    before_bg = (before_row_bg or {}).get("n", 0)
                    agent_bg = m.AgentLoop(
                        AgentConfig(
                            role=trigger["role"],
                            session_id=session_id,
                            autopilot=True,
                            persist_history=False,
                            workdir_roots=(),
                            tenant_id=tenant_id,
                        ),
                        db=m.db,
                        approval=m.approval_gate,
                        question_gate=m.question_gate,
                    )
                    try:
                        async for _ev in agent_bg.run(prompt):
                            pass
                    except Exception as exc:  # noqa: BLE001
                        await _finish_event("error", error=str(exc))
                        raise
                    after_row_bg = await m.db.fetchone(
                        "SELECT COUNT(*) AS n FROM approval_log WHERE session_id=? AND decision='proposal:pending' "
                        "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
                        (session_id, tenant_id, tenant_id),
                    )
                    proposals_bg = max(0, (after_row_bg or {}).get("n", 0) - before_bg)
                    await _finish_event("ok", proposals=proposals_bg)
                    return {
                        "delivery_id": delivery_id,
                        "session_id": session_id,
                        "proposals": proposals_bg,
                        "status": "ok",
                    }
                finally:
                    if inflight_key is not None:
                        _INFLIGHT_DELIVERIES.discard(inflight_key)

            async def _on_cancel_hook():
                if inflight_key is not None:
                    _INFLIGHT_DELIVERIES.discard(inflight_key)
                await _finish_event("error", error="cancelled")

            try:
                job = m.bg_runner.submit(
                    "webhook",
                    _run_hook_bg,
                    tenant_id=tenant_id,
                    meta={"slug": slug, "delivery_id": delivery_id, "session_id": session_id},
                    on_cancel=_on_cancel_hook,
                )
            except BackgroundQueueFull:
                if inflight_key is not None:
                    _INFLIGHT_DELIVERIES.discard(inflight_key)
                await _finish_event("error", error="queue_full")
                return JSONResponse({"ok": False, "error": "queue_full"}, status_code=503)
            except Exception:
                if inflight_key is not None:
                    _INFLIGHT_DELIVERIES.discard(inflight_key)
                await _finish_event("error", error="submit_failed")
                raise
            return JSONResponse(
                {
                    "ok": True,
                    "accepted": True,
                    "job_id": job["job_id"],
                    "status_url": f"/jobs/{job['job_id']}",
                    "delivery_id": delivery_id,
                    "session_id": session_id,
                    "status": "queued",
                },
                status_code=202,
            )

        before_row = await m.db.fetchone(
            "SELECT COUNT(*) AS n FROM approval_log WHERE session_id=? AND decision='proposal:pending' "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (session_id, tenant_id, tenant_id),
        )
        before = (before_row or {}).get("n", 0)
        agent = m.AgentLoop(
            AgentConfig(
                role=trigger["role"],
                session_id=session_id,
                autopilot=True,
                persist_history=False,
                workdir_roots=(),
                tenant_id=tenant_id,
            ),
            db=m.db,
            approval=m.approval_gate,
            question_gate=m.question_gate,
        )
        try:
            async for _ev in agent.run(prompt):
                pass
        except Exception as exc:  # noqa: BLE001
            await _finish_event("error", error=str(exc))
            return JSONResponse({"ok": False, "error": "trigger execution failed"}, status_code=500)

        after_row = await m.db.fetchone(
            "SELECT COUNT(*) AS n FROM approval_log WHERE session_id=? AND decision='proposal:pending' "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (session_id, tenant_id, tenant_id),
        )
        proposals = max(0, (after_row or {}).get("n", 0) - before)
        await _finish_event("ok", proposals=proposals)
        return {
            "ok": True,
            "delivery_id": delivery_id,
            "session_id": session_id,
            "proposals": proposals,
            "status": "ok",
        }
    finally:
        CURRENT_TENANT_ID.reset(tok)


@router.get("/notifications/list")
async def notifications_list(request: Request):
    m = get_main()
    m._require_role(request, "viewer")
    items = await NotificationWebhookStore(m.db).list_all()
    if not _is_admin_req(m, request):
        items = [
            {
                **n,
                "url": _mask_url(n.get("url") or ""),
                "secret_vault_key": "•••" if n.get("secret_vault_key") else "",
            }
            for n in items
        ]
    return {"notifications": items}


@router.post("/notifications/create")
async def notifications_create(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    raw_events = [str(v) for v in form.getlist("events") if str(v).strip()]
    events = raw_events if raw_events else list(VALID_EVENT_TYPES)
    res = await NotificationWebhookStore(m.db).create(
        name=str(form.get("name") or ""),
        channel_type=str(form.get("channel_type") or "generic"),
        url=str(form.get("url") or ""),
        events=events,
        secret_vault_key=str(form.get("secret_vault_key") or ""),
    )
    if want_json:
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)
    if not res.get("ok"):
        return m._redirect_with_error(request, "/triggers", str(res.get("error")))
    return RedirectResponse(url="/triggers?msg=created", status_code=303)


@router.post("/notifications/{hook_id}/toggle")
async def notifications_toggle(request: Request, hook_id: int):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    enabled = (form.get("enabled") or "") == "1"
    await NotificationWebhookStore(m.db).set_enabled(hook_id, enabled)
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": True, "id": hook_id, "enabled": enabled})
    return RedirectResponse(url="/triggers?msg=updated", status_code=303)


@router.post("/notifications/{hook_id}/delete")
async def notifications_delete(request: Request, hook_id: int):
    m = get_main()
    m._require_role(request, "admin")
    deleted = await NotificationWebhookStore(m.db).delete(hook_id)
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": deleted, "id": hook_id}, status_code=200 if deleted else 404)
    return RedirectResponse(url="/triggers?msg=deleted", status_code=303)


@router.post("/notifications/{hook_id}/test")
async def notifications_test(request: Request, hook_id: int):
    """Dry-run (default) or live verification test for one outbound notification webhook."""
    m = get_main()
    m._require_role(request, "admin")
    hook = await NotificationWebhookStore(m.db).get_by_id(hook_id)
    if not hook:
        return JSONResponse(
            {"ok": False, "error": "notification webhook not found"}, status_code=404
        )
    live = False
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        raw = await request.body()
        if raw.strip():
            try:
                body = json.loads(raw.decode("utf-8"))
                if isinstance(body, dict):
                    live = bool(body.get("live", False))
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
    res = await send_notification(
        m.db,
        hook,
        "approval_pending",
        "Test alert from OpenCLAWN",
        "Outbound webhook verification test",
        {"test": True, "channel": hook.get("channel_type")},
        dry_run=not live,
    )
    return JSONResponse(res, status_code=200 if res.get("ok") else 400)
