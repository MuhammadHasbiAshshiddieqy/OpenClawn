"""Tools Hub routes: custom HTTP tool builder + built-in tools catalog."""

from __future__ import annotations

import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core.bot_builder import TOOL_GROUPS
from core.custom_tool_registry import CustomToolRegistry
from infra.users import role_at_least
from security.vault import Vault, VaultStore
from tools import TOOL_REGISTRY
from web.runtime import get_main

router = APIRouter()


def _is_admin_req(m, request: Request) -> bool:
    if not m.CONFIG.auth_active:
        return True
    user = getattr(request.state, "user", None)
    return user is not None and role_at_least(user.access_role, "admin")


def _redact_tool_for_viewer(tool: dict) -> dict:
    url = str(tool.get("url_template") or "")
    if "?" in url:
        url = url.split("?", 1)[0] + "?•••"
    redacted = dict(tool)
    redacted["url_template"] = url
    redacted["headers"] = {}
    redacted["headers_json"] = "{}"
    redacted["body_template"] = ""
    return redacted


def _builtin_tools_catalog() -> list[dict]:
    group_for: dict[str, str] = {}
    for gname, names in TOOL_GROUPS.items():
        for n in names:
            group_for[n] = gname
    items: list[dict] = []
    for name in sorted(TOOL_REGISTRY.keys()):
        if name.startswith(("mcp__", "custom__")):
            continue
        tool = TOOL_REGISTRY[name]
        desc = ""
        try:
            desc = str(tool.schema().get("description") or "")
        except Exception:  # noqa: BLE001
            desc = ""
        items.append(
            {
                "name": name,
                "group": group_for.get(name, "other"),
                "requires_approval": bool(getattr(tool, "requires_approval", False)),
                "description": desc,
            }
        )
    return items


@router.get("/tools", response_class=HTMLResponse)
async def tools_page(request: Request):
    m = get_main()
    is_admin = _is_admin_req(m, request)
    custom_tools = await CustomToolRegistry(m.db).list_tools()
    if not is_admin:
        custom_tools = [_redact_tool_for_viewer(t) for t in custom_tools]
    builtin_tools = _builtin_tools_catalog()
    vault_keys = await VaultStore(m.db).list_keys() if is_admin else []
    return m.templates.TemplateResponse(
        request,
        "tools.html",
        {
            "custom_tools": custom_tools,
            "builtin_tools": builtin_tools,
            "tool_groups": list(TOOL_GROUPS.keys()),
            "roles": m.available_roles(),
            "vault_keys": vault_keys,
            "msg": (
                request.query_params.get("msg")
                if request.query_params.get("msg") in {"created", "updated", "toggled", "deleted"}
                else ""
            ),
            "error": m._read_flash_error(request),
            **await m._ui_ctx("tools", request),
        },
    )


@router.get("/tools/list")
async def tools_list(request: Request):
    m = get_main()
    is_admin = _is_admin_req(m, request)
    custom_tools = await CustomToolRegistry(m.db).list_tools()
    if not is_admin:
        custom_tools = [_redact_tool_for_viewer(t) for t in custom_tools]
    builtin_tools = _builtin_tools_catalog()
    return JSONResponse({"ok": True, "custom_tools": custom_tools, "builtin_tools": builtin_tools})


@router.post("/tools/create")
async def tools_create(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    allowed_roles = [str(r) for r in form.getlist("allowed_roles") if str(r).strip()]
    if not allowed_roles:
        allowed_roles = ["dev"]
    try:
        timeout_sec = int(form.get("timeout_sec") or 20)
    except ValueError:
        timeout_sec = 20
    req_approval = str(form.get("requires_approval") or "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )
    res = await CustomToolRegistry(m.db).create_tool(
        name=str(form.get("name") or ""),
        description=str(form.get("description") or ""),
        method=str(form.get("method") or "GET"),
        url_template=str(form.get("url_template") or ""),
        headers_json=str(form.get("headers_json") or "{}"),
        body_template=str(form.get("body_template") or ""),
        params_schema_json=str(
            form.get("params_schema_json") or '{"type":"object","properties":{}}'
        ),
        allowed_roles=allowed_roles,
        timeout_sec=timeout_sec,
        requires_approval=req_approval,
    )
    if res.get("ok"):
        pg_coord = getattr(m, "pg_coordinator", None)
        if pg_coord is not None:
            pg_coord.publish_nowait("tools_reload", {"kind": "custom"})
    if want_json:
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)
    if not res.get("ok"):
        return m._redirect_with_error(request, "/tools", str(res.get("error") or "error"))
    return RedirectResponse(url="/tools?msg=created", status_code=303)


@router.post("/tools/{tool_id}/update")
async def tools_update(request: Request, tool_id: int):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    allowed_roles = [str(r) for r in form.getlist("allowed_roles") if str(r).strip()]
    if not allowed_roles:
        allowed_roles = ["dev"]
    try:
        timeout_sec = int(form.get("timeout_sec") or 20)
    except ValueError:
        timeout_sec = 20
    req_approval = str(form.get("requires_approval") or "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )
    res = await CustomToolRegistry(m.db).update_tool(
        tool_id,
        name=str(form.get("name") or ""),
        description=str(form.get("description") or ""),
        method=str(form.get("method") or "GET"),
        url_template=str(form.get("url_template") or ""),
        headers_json=str(form.get("headers_json") or "{}"),
        body_template=str(form.get("body_template") or ""),
        params_schema_json=str(
            form.get("params_schema_json") or '{"type":"object","properties":{}}'
        ),
        allowed_roles=allowed_roles,
        timeout_sec=timeout_sec,
        requires_approval=req_approval,
    )
    if res.get("ok"):
        pg_coord = getattr(m, "pg_coordinator", None)
        if pg_coord is not None:
            pg_coord.publish_nowait("tools_reload", {"kind": "custom"})
    if want_json:
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)
    if not res.get("ok"):
        return m._redirect_with_error(request, "/tools", str(res.get("error") or "error"))
    return RedirectResponse(url="/tools?msg=updated", status_code=303)


@router.post("/tools/{tool_id}/toggle")
async def tools_toggle(request: Request, tool_id: int):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    enabled = str(form.get("enabled") or "") == "1"
    await CustomToolRegistry(m.db).set_enabled(tool_id, enabled)
    pg_coord = getattr(m, "pg_coordinator", None)
    if pg_coord is not None:
        pg_coord.publish_nowait("tools_reload", {"kind": "custom"})
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": True, "enabled": enabled})
    return RedirectResponse(url="/tools?msg=toggled", status_code=303)


@router.post("/tools/{tool_id}/delete")
async def tools_delete(request: Request, tool_id: int):
    m = get_main()
    m._require_role(request, "admin")
    await CustomToolRegistry(m.db).delete_tool(tool_id)
    pg_coord = getattr(m, "pg_coordinator", None)
    if pg_coord is not None:
        pg_coord.publish_nowait("tools_reload", {"kind": "custom"})
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": True})
    return RedirectResponse(url="/tools?msg=deleted", status_code=303)


@router.post("/tools/{tool_id}/test")
async def tools_test(request: Request, tool_id: int):
    m = get_main()
    m._require_role(request, "admin")
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)
        raw_input = body.get("sample_input") or {}
        execute = bool(body.get("execute", False))
    else:
        form = await request.form()
        raw_input = form.get("sample_input") or "{}"
        execute = str(form.get("execute") or "").strip().lower() in ("1", "true", "on", "yes")

    if isinstance(raw_input, str):
        try:
            sample_input = json.loads(raw_input) if raw_input.strip() else {}
        except json.JSONDecodeError as exc:
            return JSONResponse({"ok": False, "error": f"Invalid JSON: {exc}"}, status_code=400)
    elif isinstance(raw_input, dict):
        sample_input = raw_input
    else:
        sample_input = {}

    res = await CustomToolRegistry(m.db).test_tool(
        tool_id, sample_input, Vault(db=m.db), execute=execute
    )
    status = (
        200
        if res.get("ok")
        else (
            400
            if res.get("ssrf_blocked") or "tidak ditemukan" in str(res.get("error", ""))
            else 200
        )
    )
    return JSONResponse(res, status_code=status)
