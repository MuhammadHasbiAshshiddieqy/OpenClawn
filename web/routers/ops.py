"""Operations routes: /conversations, /activity, /blockers/resolve, /autopilots*, /mcp*."""

import asyncio
import json
import shlex

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from core.activity import OWNED_SESSIONS_SQL, ActivityTimeline
from core.event_bus import RUNTIME_EVENTS
from core.mcp_registry import MCPRegistry
from core.runtime_control import RUNTIME_CONTROL
from infra.logging import log
from infra.tenant import current_tenant_id
from web.runtime import get_main

router = APIRouter()


@router.get("/conversations", response_class=HTMLResponse)
async def conversations_page(request: Request):
    m = get_main()
    owner = m._session_owner_filter(request)
    tid = current_tenant_id()
    cols = """id, pattern, participants, initial_message, transcript_json,
              turns, end_reason, cost_usd, created_at"""
    if owner is None:
        rows = await m.db.fetchall(
            f"SELECT {cols} FROM conversations "
            "WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
            "ORDER BY id DESC LIMIT 50",
            (tid, tid),
        )
    else:
        rows = await m.db.fetchall(
            f"SELECT {cols} FROM conversations "
            "WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
            "AND owner_user_id = ? ORDER BY id DESC LIMIT 50",
            (tid, tid, owner),
        )
    convos = []
    for r in rows:
        try:
            transcript = json.loads(r["transcript_json"])
        except (json.JSONDecodeError, TypeError):
            transcript = []
        convos.append({**r, "transcript": transcript})
    return m.templates.TemplateResponse(
        request,
        "conversations.html",
        {"conversations": convos, **await m._ui_ctx("conversations", request)},
    )


@router.get("/activity", response_class=HTMLResponse)
async def activity_page(request: Request, role: str | None = None):
    m = get_main()
    roles = m.available_roles()
    active_role = role if role in roles else None
    owner = m._session_owner_filter(request)
    tid = current_tenant_id()
    timeline = await ActivityTimeline(m.db).recent(
        role=active_role, owner_user_id=owner, tenant_id=tid
    )
    owned = f"AND {OWNED_SESSIONS_SQL}" if owner is not None else ""
    open_blockers = await m.db.fetchall(
        f"""SELECT id, role, summary, detail, severity, created_at
            FROM agent_blockers
            WHERE status='open'
              AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) {owned}
            ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                     id DESC LIMIT 20""",
        (tid, tid, owner, owner) if owner is not None else (tid, tid),
    )
    return m.templates.TemplateResponse(
        request,
        "activity.html",
        {
            "events": timeline,
            "kinds": ActivityTimeline.KINDS,
            "roles": roles,
            "active_role": active_role,
            "open_blockers": open_blockers,
            "control": await RUNTIME_CONTROL.snapshot(
                m.db,
                tenant_id=current_tenant_id(),
                user_id=m._session_owner_filter(request),
            ),
            **await m._ui_ctx("activity", request),
        },
    )


@router.get("/control/status")
async def control_status(request: Request):
    m = get_main()
    return await RUNTIME_CONTROL.snapshot(
        m.db,
        tenant_id=current_tenant_id(),
        user_id=m._session_owner_filter(request),
    )


@router.post("/control/kill-switch")
async def control_kill_switch(request: Request):
    m = get_main()
    m._require_host_admin(request)
    want_json = "application/json" in (request.headers.get("accept") or "")
    ctype = (request.headers.get("content-type") or "").lower()
    raw_enabled: str | bool | None = None
    toggle = False
    if "application/json" in ctype:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
        if isinstance(body, dict):
            if body.get("toggle"):
                toggle = True
            elif "enabled" in body:
                raw_enabled = body.get("enabled")
    else:
        form = await request.form()
        if str(form.get("toggle") or "") == "1":
            toggle = True
        elif "enabled" in form:
            raw_enabled = str(form.get("enabled") or "")
    if toggle:
        active = not (await RUNTIME_CONTROL.is_kill_switch_active(m.db))
    elif isinstance(raw_enabled, bool):
        active = raw_enabled
    else:
        active = str(raw_enabled or "").strip().lower() in ("1", "true", "yes", "on")
    res = await RUNTIME_CONTROL.set_kill_switch(m.db, active)
    if want_json or "application/json" in ctype:
        return JSONResponse({"ok": True, **res})
    return RedirectResponse(url="/activity", status_code=303)


@router.post("/control/runs/{run_id}/{action}")
async def control_run_action(request: Request, run_id: str, action: str):
    m = get_main()
    m._require_role(request, "admin")
    want_json = "application/json" in (request.headers.get("accept") or "")
    tid = current_tenant_id()
    if action == "pause":
        ok = RUNTIME_CONTROL.pause_run(run_id, tenant_id=tid)
    elif action == "resume":
        ok = RUNTIME_CONTROL.resume_run(run_id, tenant_id=tid)
    elif action == "abort":
        ok = RUNTIME_CONTROL.abort_run(run_id, tenant_id=tid)
    else:
        return JSONResponse({"ok": False, "error": "invalid action"}, status_code=400)
    if not ok:
        pg_coord = getattr(m, "pg_coordinator", None)
        if pg_coord is not None and getattr(pg_coord, "is_healthy", False):
            cp = await m.db.fetchone(
                "SELECT status FROM run_checkpoints "
                "WHERE run_id=? AND tenant_id=? AND status IN ('running', 'paused')",
                (run_id, tid),
            )
            if cp is not None:
                if want_json:
                    return JSONResponse(
                        {"ok": True, "relayed": True, "run_id": run_id, "action": action},
                        status_code=202,
                    )
                return RedirectResponse(url="/activity", status_code=303)
    if want_json:
        return JSONResponse(
            {"ok": ok, "run_id": run_id, "action": action}, status_code=200 if ok else 404
        )
    return RedirectResponse(url="/activity", status_code=303)


@router.post("/blockers/resolve")
async def blockers_resolve(request: Request):
    m = get_main()
    m._require_role(request, "member")
    form = await request.form()
    try:
        blocker_id = int(form.get("blocker_id") or 0)
    except (ValueError, TypeError):
        blocker_id = 0
    if blocker_id:
        owner = m._session_owner_filter(request)
        tid = current_tenant_id()
        if owner is None:
            await m.db.execute(
                "UPDATE agent_blockers SET status='resolved', resolved_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
                (blocker_id, tid, tid),
            )
        else:
            await m.db.execute(
                "UPDATE agent_blockers SET status='resolved', resolved_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
                f"AND {OWNED_SESSIONS_SQL}",
                (blocker_id, tid, tid, owner, owner),
            )
    return RedirectResponse(url="/activity", status_code=303)


@router.get("/autopilots", response_class=HTMLResponse)
async def autopilots_page(request: Request):
    m = get_main()
    autopilots = await m.autopilot_store.list_all()
    runs = await m.autopilot_store.recent_runs()
    tid = current_tenant_id()
    owner_filter = m._session_owner_filter(request)
    if owner_filter is None:
        proposals = await m.db.fetchall(
            """SELECT id, session_id, tool_name, tool_input, created_at
               FROM approval_log WHERE decision='proposal:pending'
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
               ORDER BY id DESC LIMIT 30""",
            (tid, tid),
        )
    elif m.CONFIG.strict_ownership:
        proposals = await m.db.fetchall(
            """SELECT id, session_id, tool_name, tool_input, created_at
               FROM approval_log WHERE decision='proposal:pending'
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                 AND owner_user_id = ?
               ORDER BY id DESC LIMIT 30""",
            (tid, tid, owner_filter),
        )
    else:
        proposals = await m.db.fetchall(
            """SELECT id, session_id, tool_name, tool_input, created_at
               FROM approval_log WHERE decision='proposal:pending'
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                 AND (owner_user_id IS NULL OR owner_user_id = ?)
               ORDER BY id DESC LIMIT 30""",
            (tid, tid, owner_filter),
        )
    return m.templates.TemplateResponse(
        request,
        "autopilots.html",
        {
            "autopilots": autopilots,
            "runs": runs,
            "proposals": proposals,
            "roles": m.available_roles(),
            **await m._ui_ctx("autopilots", request),
        },
    )


@router.post("/autopilots")
async def autopilots_create(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    name = (form.get("name") or "").strip()
    role = (form.get("role") or "").strip()
    prompt = (form.get("prompt") or "").strip()
    try:
        every = int(form.get("every") or 0)
    except (ValueError, TypeError):
        every = 0
    unit = (form.get("unit") or "hour").strip()
    factor = {"minute": 60, "hour": 3600, "day": 86400}.get(unit, 3600)
    interval_sec = every * factor
    if not name or not prompt or role not in m.available_roles() or interval_sec <= 0:
        return RedirectResponse(url="/autopilots", status_code=303)
    ap_id = await m.autopilot_store.create(name, role, prompt, interval_sec)
    log.info("autopilot_created", autopilot=ap_id, role=role, interval_sec=interval_sec)
    return RedirectResponse(url="/autopilots", status_code=303)


@router.post("/autopilots/toggle")
async def autopilots_toggle(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    try:
        ap_id = int(form.get("autopilot_id") or 0)
    except (ValueError, TypeError):
        ap_id = 0
    enabled = (form.get("enabled") or "") == "1"
    if ap_id:
        await m.autopilot_store.set_enabled(ap_id, enabled)
    return RedirectResponse(url="/autopilots", status_code=303)


@router.post("/autopilots/delete")
async def autopilots_delete(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    try:
        ap_id = int(form.get("autopilot_id") or 0)
    except (ValueError, TypeError):
        ap_id = 0
    if ap_id:
        await m.autopilot_store.delete(ap_id)
    return RedirectResponse(url="/autopilots", status_code=303)


@router.get("/mcp", response_class=HTMLResponse)
async def mcp_page(request: Request):
    m = get_main()
    reg = MCPRegistry(m.db)
    servers = await reg.list_servers()
    discovered = await reg.discovered_tools()
    return m.templates.TemplateResponse(
        request,
        "mcp.html",
        {"servers": servers, "discovered": discovered, **await m._ui_ctx("mcp", request)},
    )


@router.post("/mcp/add")
async def mcp_add(request: Request):
    m = get_main()
    m._require_host_admin(request)
    form = await request.form()
    name = (form.get("name") or "").strip()
    transport = (form.get("transport") or "stdio").strip()
    command_raw = (form.get("command") or "").strip()
    url = (form.get("url") or "").strip()
    if command_raw:
        try:
            command = shlex.split(command_raw)
        except ValueError:
            command = command_raw.split()
    else:
        command = []
    reg = MCPRegistry(m.db)
    result = await reg.add_server(name, transport, command=command, url=url)
    if result.get("ok"):
        await reg.load_all()
        pg_coord = getattr(m, "pg_coordinator", None)
        if pg_coord is not None:
            pg_coord.publish_nowait("tools_reload", {"kind": "mcp"})
        log.info("mcp_server_added", name=name, transport=transport)
    return RedirectResponse(url="/mcp", status_code=303)


@router.post("/mcp/toggle")
async def mcp_toggle(request: Request):
    m = get_main()
    m._require_host_admin(request)
    form = await request.form()
    try:
        sid = int(form.get("server_id") or 0)
    except (ValueError, TypeError):
        sid = 0
    enabled = (form.get("enabled") or "") == "1"
    if sid:
        reg = MCPRegistry(m.db)
        await reg.set_enabled(sid, enabled)
        await reg.load_all()
        pg_coord = getattr(m, "pg_coordinator", None)
        if pg_coord is not None:
            pg_coord.publish_nowait("tools_reload", {"kind": "mcp"})
    return RedirectResponse(url="/mcp", status_code=303)


@router.post("/mcp/delete")
async def mcp_delete(request: Request):
    m = get_main()
    m._require_host_admin(request)
    form = await request.form()
    try:
        sid = int(form.get("server_id") or 0)
    except (ValueError, TypeError):
        sid = 0
    if sid:
        reg = MCPRegistry(m.db)
        await reg.delete(sid)
        await reg.load_all()
        pg_coord = getattr(m, "pg_coordinator", None)
        if pg_coord is not None:
            pg_coord.publish_nowait("tools_reload", {"kind": "mcp"})
    return RedirectResponse(url="/mcp", status_code=303)


@router.get("/events/stream")
async def runtime_events_stream(request: Request, once: int = 0):
    """Tenant-isolated real-time SSE stream backed by RUNTIME_EVENTS broker."""
    from core.event_bus import StreamLimitExceeded

    m = get_main()
    m._require_role(request, "viewer")
    tid = current_tenant_id(getattr(request.state, "tenant_id", None))
    user = getattr(request.state, "user", None)
    uid = str(user.id) if user is not None else "default"
    is_admin = (not m.CONFIG.auth_active) or (m._session_owner_filter(request) is None)
    q = None
    if not once:
        try:
            q = RUNTIME_EVENTS.subscribe_stream(tid, user_id=uid, is_admin=is_admin)
        except StreamLimitExceeded as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=429)

    async def _gen():
        deadline = asyncio.get_running_loop().time() + 1800.0
        try:
            yield 'event: connected\ndata: {"ok": true}\n\n'
            if once or q is None:
                return
            while asyncio.get_running_loop().time() < deadline:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield f"event: {ev['topic']}\ndata: {json.dumps(ev['payload'])}\n\n"
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            if q is not None:
                RUNTIME_EVENTS.unsubscribe_stream(tid, q)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
