"""Operations routes: /conversations, /activity, /blockers/resolve, /autopilots*, /mcp*."""

import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from core.activity import OWNED_SESSIONS_SQL, ActivityTimeline
from core.mcp_registry import MCPRegistry
from infra.logging import log
from web.runtime import get_main

router = APIRouter()


@router.get("/conversations", response_class=HTMLResponse)
async def conversations_page(request: Request):
    m = get_main()
    owner = m._session_owner_filter(request)
    cols = """id, pattern, participants, initial_message, transcript_json,
              turns, end_reason, cost_usd, created_at"""
    if owner is None:
        rows = await m.db.fetchall(f"SELECT {cols} FROM conversations ORDER BY id DESC LIMIT 50")
    else:
        rows = await m.db.fetchall(
            f"SELECT {cols} FROM conversations WHERE owner_user_id = ? ORDER BY id DESC LIMIT 50",
            (owner,),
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
    timeline = await ActivityTimeline(m.db).recent(role=active_role, owner_user_id=owner)
    owned = f"AND {OWNED_SESSIONS_SQL}" if owner is not None else ""
    open_blockers = await m.db.fetchall(
        f"""SELECT id, role, summary, detail, severity, created_at
            FROM agent_blockers WHERE status='open' {owned}
            ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                     id DESC LIMIT 20""",
        (owner, owner) if owner is not None else (),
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
            **await m._ui_ctx("activity", request),
        },
    )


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
        if owner is None:
            await m.db.execute(
                "UPDATE agent_blockers SET status='resolved', resolved_at=CURRENT_TIMESTAMP "
                "WHERE id=?",
                (blocker_id,),
            )
        else:
            await m.db.execute(
                "UPDATE agent_blockers SET status='resolved', resolved_at=CURRENT_TIMESTAMP "
                f"WHERE id=? AND {OWNED_SESSIONS_SQL}",
                (blocker_id, owner, owner),
            )
    return RedirectResponse(url="/activity", status_code=303)


@router.get("/autopilots", response_class=HTMLResponse)
async def autopilots_page(request: Request):
    m = get_main()
    autopilots = await m.autopilot_store.list_all()
    runs = await m.autopilot_store.recent_runs()
    owner_filter = m._session_owner_filter(request)
    if owner_filter is None:
        proposals = await m.db.fetchall(
            """SELECT id, session_id, tool_name, tool_input, created_at
               FROM approval_log WHERE decision='proposal:pending'
               ORDER BY id DESC LIMIT 30"""
        )
    elif m.CONFIG.strict_ownership:
        proposals = await m.db.fetchall(
            """SELECT id, session_id, tool_name, tool_input, created_at
               FROM approval_log WHERE decision='proposal:pending'
                 AND owner_user_id = ?
               ORDER BY id DESC LIMIT 30""",
            (owner_filter,),
        )
    else:
        proposals = await m.db.fetchall(
            """SELECT id, session_id, tool_name, tool_input, created_at
               FROM approval_log WHERE decision='proposal:pending'
                 AND (owner_user_id IS NULL OR owner_user_id = ?)
               ORDER BY id DESC LIMIT 30""",
            (owner_filter,),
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
    m._require_role(request, "admin")
    form = await request.form()
    name = (form.get("name") or "").strip()
    transport = (form.get("transport") or "stdio").strip()
    command_raw = (form.get("command") or "").strip()
    url = (form.get("url") or "").strip()
    command = command_raw.split() if command_raw else []
    reg = MCPRegistry(m.db)
    result = await reg.add_server(name, transport, command=command, url=url)
    if result.get("ok"):
        await reg.load_all()
        log.info("mcp_server_added", name=name, transport=transport)
    return RedirectResponse(url="/mcp", status_code=303)


@router.post("/mcp/toggle")
async def mcp_toggle(request: Request):
    m = get_main()
    m._require_role(request, "admin")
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
    return RedirectResponse(url="/mcp", status_code=303)


@router.post("/mcp/delete")
async def mcp_delete(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    try:
        sid = int(form.get("server_id") or 0)
    except (ValueError, TypeError):
        sid = 0
    if sid:
        reg = MCPRegistry(m.db)
        await reg.delete(sid)
        await reg.load_all()
    return RedirectResponse(url="/mcp", status_code=303)
