"""Saved prompt template library routes (/prompts)."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core.prompt_library import PromptTemplateStore
from infra.tenant import current_tenant_id
from infra.users import role_at_least
from web.runtime import get_main

router = APIRouter()


@router.get("/prompts", response_class=HTMLResponse)
async def prompts_page(request: Request):
    m = get_main()
    m._require_role(request, "viewer")
    store = PromptTemplateStore(m.db, tenant_id=current_tenant_id())
    prompts = await store.list_all(
        owner_user_id=m._session_owner_filter(request),
        strict_ownership=m.CONFIG.strict_ownership,
    )
    user = getattr(request.state, "user", None)
    can_edit = (not m.CONFIG.auth_active) or (
        user is not None and role_at_least(user.access_role, "member")
    )
    raw_msg = request.query_params.get("msg", "")
    return m.templates.TemplateResponse(
        request,
        "prompts.html",
        {
            "prompts": prompts,
            "roles": m.available_roles(),
            "can_edit": can_edit,
            "msg": raw_msg if raw_msg in {"created", "deleted"} else "",
            "error": m._read_flash_error(request),
            **await m._ui_ctx("prompts", request),
        },
    )


@router.get("/prompts/list")
async def prompts_list_json(request: Request):
    m = get_main()
    m._require_role(request, "viewer")
    store = PromptTemplateStore(m.db, tenant_id=current_tenant_id())
    prompts = await store.list_all(
        owner_user_id=m._session_owner_filter(request),
        strict_ownership=m.CONFIG.strict_ownership,
    )
    return {"prompts": prompts}


@router.post("/prompts/create")
async def prompts_create(request: Request):
    m = get_main()
    m._require_role(request, "member")
    ctype = (request.headers.get("content-type") or "").lower()
    want_json = "application/json" in (request.headers.get("accept") or "") or (
        "application/json" in ctype
    )
    if "application/json" in ctype:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)
        slug = str(body.get("slug") or "")
        title = str(body.get("title") or "")
        role = str(body.get("role") or "")
        content = str((body or {}).get("content") or "")
    else:
        form = await request.form()
        slug = str(form.get("slug") or "")
        title = str(form.get("title") or "")
        role = str(form.get("role") or "")
        content = str(form.get("content") or "")

    roles = m.available_roles()
    if role and role not in roles:
        err = f"Unknown role: {role}"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/prompts", err)
        )

    user = getattr(request.state, "user", None)
    owner_id = str(user.id) if user else None
    store = PromptTemplateStore(m.db, tenant_id=current_tenant_id())
    try:
        item = await store.create(
            slug=slug, title=title, content=content, role=role, owner_user_id=owner_id
        )
    except ValueError as exc:
        return (
            JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/prompts", str(exc))
        )
    if want_json:
        return JSONResponse({"ok": True, "prompt": item}, status_code=200)
    return RedirectResponse(url="/prompts?msg=created", status_code=303)


@router.post("/prompts/{template_id}/delete")
async def prompts_delete(template_id: int, request: Request):
    m = get_main()
    m._require_role(request, "member")
    want_json = "application/json" in (request.headers.get("accept") or "")
    user = getattr(request.state, "user", None)
    is_admin = (not m.CONFIG.auth_active) or (user is not None and user.access_role == "admin")
    owner_id = str(user.id) if user else None
    ok = await PromptTemplateStore(m.db, tenant_id=current_tenant_id()).delete(
        template_id,
        owner_user_id=owner_id,
        is_admin=is_admin,
        strict_ownership=m.CONFIG.strict_ownership,
    )
    if not ok:
        return (
            JSONResponse({"ok": False, "error": "not found or forbidden"}, status_code=404)
            if want_json
            else m._redirect_with_error(request, "/prompts", "Prompt not found or forbidden")
        )
    if want_json:
        return JSONResponse({"ok": True})
    return RedirectResponse(url="/prompts?msg=deleted", status_code=303)
