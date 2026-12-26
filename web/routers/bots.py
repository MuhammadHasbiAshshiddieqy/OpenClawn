"""Orca-style Bot Builder routes: /bots, /bots/list, /bots/generate, /bots/refine, /bots/test, /bots/import, /bots/create, /bots/quick-create, /bots/{slug}/export, /bots/{slug}/update, /bots/{slug}/delete."""

import asyncio
from pathlib import Path
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core.agent_loop import AgentConfig
from core.bot_builder import (
    ACCENT_PALETTE,
    BUILTIN_ROLES,
    MAX_IMPORT_BYTES,
    POLICY_PRESETS,
    SLUG_RE,
    STARTER_TEMPLATES,
    TOOL_GROUPS,
    TOOL_PRESETS,
    build_soul_dict_from_spec,
    delete_bot,
    ensure_unique_slug,
    generate_bot_from_prompt,
    list_bots,
    parse_imported_bot_bundle,
    refine_bot_spec,
    save_bot,
)
from core.llm_client import LLMClient
from infra.logging import log
from infra.model_registry import ModelRegistry
from infra.settings import KNOWN_MODELS
from infra.tenant import CURRENT_TENANT_ID, current_tenant_id
from roles.registry import available_roles
from security.guardrails import PIIRail
from security.vault import Vault
from web.runtime import get_main

router = APIRouter()


def _parse_tools_field(form) -> list[str]:
    values = form.getlist("tools") if hasattr(form, "getlist") else []
    out: list[str] = []
    for item in values:
        for part in str(item).split(","):
            name = part.strip()
            if name:
                out.append(name)
    return out


def _parse_keywords(raw: str) -> list[str]:
    return [k.strip().lower() for k in (raw or "").split(",") if k.strip()]


@router.get("/bots", response_class=HTMLResponse)
async def bots_page(request: Request):
    m = get_main()
    bots = list_bots()
    return m.templates.TemplateResponse(
        request,
        "bots.html",
        {
            "bots": bots,
            "templates": STARTER_TEMPLATES,
            "tool_groups": TOOL_GROUPS,
            "tool_presets": TOOL_PRESETS,
            "policy_presets": list(POLICY_PRESETS.keys()),
            "palette": ACCENT_PALETTE,
            "known_models": KNOWN_MODELS,
            "notice": (
                request.query_params.get("notice", "")
                if request.query_params.get("notice", "")
                in {"created", "updated", "deleted", "imported"}
                else ""
            ),
            "error": m._read_flash_error(request),
            **await m._ui_ctx("bots", request),
        },
    )


@router.get("/bots/list")
async def bots_list_json():
    return {"bots": list_bots()}


@router.post("/bots/generate")
async def bots_generate_preview(request: Request):
    m = get_main()
    m._require_role(request, "member")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — invalid JSON returns 400
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        return JSONResponse({"ok": False, "error": "prompt is required"}, status_code=400)
    use_llm = bool(body.get("use_llm", False))
    req_tenant = current_tenant_id(getattr(request.state, "tenant_id", None))
    llm = LLMClient(Vault(db=m.db), m.CONFIG, db=m.db) if use_llm else None
    spec = await generate_bot_from_prompt(prompt, llm=llm, use_llm=use_llm, tenant_id=req_tenant)
    spec["slug"] = ensure_unique_slug(spec["slug"])
    return {"ok": True, "bot": spec}


@router.post("/bots/refine")
async def bots_refine(request: Request):
    m = get_main()
    m._require_role(request, "member")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("spec"), dict):
        return JSONResponse({"ok": False, "error": "spec object is required"}, status_code=400)
    instruction = str(body.get("instruction") or "").strip()
    if not instruction:
        return JSONResponse({"ok": False, "error": "instruction is required"}, status_code=400)
    use_llm = bool(body.get("use_llm", False))
    req_tenant = current_tenant_id(getattr(request.state, "tenant_id", None))
    llm = LLMClient(Vault(db=m.db), m.CONFIG, db=m.db) if use_llm else None
    try:
        refined = await refine_bot_spec(
            body["spec"], instruction, llm=llm, use_llm=use_llm, tenant_id=req_tenant
        )
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return {"ok": True, "bot": refined}


@router.post("/bots/test")
async def bots_live_test(request: Request):
    """Run an ephemeral, sandboxed dry-run playground turn against a draft bot spec."""
    m = get_main()
    m._require_host_admin(request)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
    if not isinstance(body, dict) or not isinstance(body.get("spec"), dict):
        return JSONResponse({"ok": False, "error": "spec object is required"}, status_code=400)
    message = str(body.get("message") or "").strip()[:2000]
    if not message:
        return JSONResponse({"ok": False, "error": "message is required"}, status_code=400)
    try:
        soul_dict = build_soul_dict_from_spec(body["spec"])
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)

    pref_model = str((soul_dict.get("routing") or {}).get("preferred_model") or "").strip()
    if pref_model:
        if ":" not in pref_model:
            return JSONResponse({"ok": False, "error": "invalid preferred_model"}, status_code=400)
        p_prov, p_mod = pref_model.split(":", 1)
        allowed_models = {
            (prov.lower(), mdl) for prov, mdl, _lbl in await ModelRegistry(m.db).all_models()
        }
        if (p_prov.strip().lower(), p_mod.strip()) not in allowed_models:
            return JSONResponse(
                {"ok": False, "error": f"unregistered preferred_model: {pref_model}"},
                status_code=400,
            )

    req_tenant = current_tenant_id(getattr(request.state, "tenant_id", None))
    cur_user = getattr(request.state, "user", None)
    owner_uid = str(cur_user.id) if cur_user is not None else "default"
    session_id = f"playground-{uuid.uuid4().hex[:10]}"
    sandbox_role = f"__playground_{uuid.uuid4().hex[:8]}"

    agent = m.AgentLoop(
        AgentConfig(
            role=sandbox_role,
            session_id=session_id,
            user_id=owner_uid,
            autopilot=False,
            ephemeral=True,
            plan_mode=True,
            allowed_tools_override=frozenset({"calc", "datetime_now"}),
            persist_history=False,
            workdir_roots=(),
            access_role=m._access_role_of(request),
            tenant_id=req_tenant,
            soul_override=soul_dict,
        ),
        db=m.db,
        approval=m.approval_gate,
        question_gate=m.question_gate,
    )

    tokens: list[str] = []
    thinking: list[str] = []
    tools_used: list[dict] = []
    model_used = ""
    latency_ms = 0
    err_msg = ""
    tenant_tok = CURRENT_TENANT_ID.set(req_tenant)

    async def _run_turn() -> None:
        nonlocal model_used, latency_ms, err_msg
        async for ev in agent.run(message):
            if ev.type == "token":
                tokens.append(ev.text)
            elif ev.type == "thinking":
                thinking.append(ev.text)
            elif ev.type == "tool_done" and isinstance(ev.data, dict):
                tools_used.append(
                    {
                        "tool": ev.data.get("tool") or ev.text,
                        "summary": ev.data.get("summary") or "",
                        "ok": bool(ev.data.get("ok")),
                        "duration_ms": int(ev.data.get("duration_ms") or 0),
                    }
                )
            elif ev.type == "usage" and isinstance(ev.usage, dict):
                model_used = str(ev.usage.get("model") or "")
                latency_ms = int(ev.usage.get("latency_ms") or 0)
            elif ev.type == "error":
                err_msg = ev.text or ev.detail or "test error"

    try:
        await asyncio.wait_for(_run_turn(), timeout=45.0)
    except asyncio.TimeoutError:
        return JSONResponse({"ok": False, "error": "playground timeout (45s)"}, status_code=504)
    except Exception as exc:  # noqa: BLE001
        log.warning("bot_playground_failed", role=sandbox_role, error=str(exc))
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    finally:
        CURRENT_TENANT_ID.reset(tenant_tok)

    if err_msg and not tokens:
        return JSONResponse({"ok": False, "error": err_msg}, status_code=502)
    redacted_thinking = PIIRail().check("".join(thinking)[:2000]).text
    return {
        "ok": True,
        "reply": "".join(tokens),
        "thinking": redacted_thinking,
        "tools": tools_used,
        "model": model_used,
        "latency_ms": latency_ms,
    }


@router.post("/bots/import")
async def bots_import(request: Request):
    m = get_main()
    m._require_host_admin(request)
    want_json = "application/json" in (request.headers.get("accept") or "")
    ctype = (request.headers.get("content-type") or "").lower()
    raw_text = ""
    overwrite = False
    if "application/json" in ctype:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)
        raw_text = str(body.get("bundle_text") or "")
        overwrite = bool(body.get("overwrite", False))
        want_json = True
    else:
        form = await request.form()
        raw_text = str(form.get("bundle_text") or "")
        overwrite = str(form.get("overwrite") or "").lower() in ("1", "true", "on", "yes")
        upload = form.get("bundle_file")
        if upload is not None and hasattr(upload, "read"):
            raw_bytes = await upload.read(MAX_IMPORT_BYTES + 1)
            if len(raw_bytes) > MAX_IMPORT_BYTES:
                msg = f"Bundle exceeds {MAX_IMPORT_BYTES} bytes"
                return (
                    JSONResponse({"ok": False, "error": msg}, status_code=400)
                    if want_json
                    else m._redirect_with_error(request, "/bots", msg)
                )
            if raw_bytes:
                raw_text = raw_bytes.decode("utf-8", errors="replace")
    try:
        spec = parse_imported_bot_bundle(raw_text)
        if spec["slug"] in BUILTIN_ROLES:
            spec["slug"] = ensure_unique_slug(f"{spec['slug']}-custom")
        elif not overwrite and spec["slug"] in available_roles():
            spec["slug"] = ensure_unique_slug(spec["slug"])
        bot = save_bot(spec, overwrite=overwrite and spec["slug"] not in BUILTIN_ROLES)
    except ValueError as exc:
        if want_json:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return m._redirect_with_error(request, "/bots", str(exc))
    log.info("bot_imported", slug=bot["slug"], tools=len(bot["tools"]))
    if want_json:
        return JSONResponse({"ok": True, "bot": bot, "chat_url": f"/?role={bot['slug']}"})
    return RedirectResponse(url="/bots?notice=imported", status_code=303)


@router.post("/bots/create")
async def bots_create(request: Request):
    m = get_main()
    m._require_host_admin(request)
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    spec = {
        "slug": str(form.get("slug") or form.get("name") or "").strip(),
        "name": str(form.get("name") or "").strip(),
        "description": str(form.get("description") or "").strip(),
        "color": str(form.get("color") or ACCENT_PALETTE[0]).strip(),
        "avatar": str(form.get("avatar") or "").strip(),
        "starter_prompts": str(form.get("starter_prompts") or ""),
        "knowledge_notes": str(form.get("knowledge_notes") or ""),
        "preferred_model": str(form.get("preferred_model") or "").strip(),
        "system_prompt": str(form.get("system_prompt") or "").strip(),
        "tools": _parse_tools_field(form),
        "prefer_local": str(form.get("prefer_local") or "").lower() in ("1", "true", "on", "yes"),
        "upgrade_keywords": _parse_keywords(str(form.get("upgrade_keywords") or "")),
        "policy_preset": str(form.get("policy_preset") or "standard").strip(),
    }
    try:
        bot = save_bot(spec, overwrite=False)
    except ValueError as exc:
        if want_json:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return m._redirect_with_error(request, "/bots", str(exc))
    log.info("bot_created", slug=bot["slug"], tools=len(bot["tools"]))
    if want_json:
        return JSONResponse({"ok": True, "bot": bot, "chat_url": f"/?role={bot['slug']}"})
    from urllib.parse import quote

    return RedirectResponse(url=f"/?role={quote(bot['slug'])}", status_code=303)


@router.post("/bots/quick-create")
async def bots_quick_create(request: Request):
    m = get_main()
    m._require_host_admin(request)
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    prompt = str(form.get("prompt") or "").strip()
    if not prompt:
        if want_json:
            return JSONResponse({"ok": False, "error": "prompt is required"}, status_code=400)
        return m._redirect_with_error(request, "/bots", "Prompt is required")
    use_llm = str(form.get("use_llm") or "").lower() in ("1", "true", "on", "yes")
    llm = LLMClient(Vault(db=m.db), m.CONFIG, db=m.db) if use_llm else None
    spec = await generate_bot_from_prompt(prompt, llm=llm, use_llm=use_llm)
    spec["slug"] = ensure_unique_slug(spec["slug"])
    try:
        bot = save_bot(spec, overwrite=False)
    except ValueError as exc:
        if want_json:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return m._redirect_with_error(request, "/bots", str(exc))
    log.info("bot_quick_created", slug=bot["slug"], source=spec.get("source"))
    if want_json:
        return JSONResponse({"ok": True, "bot": bot, "chat_url": f"/?role={bot['slug']}"})
    from urllib.parse import quote

    return RedirectResponse(url=f"/?role={quote(bot['slug'])}", status_code=303)


@router.get("/bots/{slug}/export")
async def bots_export(slug: str, request: Request):
    m = get_main()
    m._require_role(request, "member")
    clean = (slug or "").strip().lower()
    if not SLUG_RE.match(clean) or clean not in available_roles():
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    base = Path("roles").resolve()
    target = (base / clean / "soul.toml").resolve()
    if target.parent.parent != base or not target.is_file():
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    toml_text = target.read_text(encoding="utf-8")
    return Response(
        content=toml_text,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{clean}-soul.toml"'},
    )


@router.post("/bots/{slug}/update")
async def bots_update(slug: str, request: Request):
    m = get_main()
    m._require_host_admin(request)
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    spec = {
        "slug": slug,
        "name": str(form.get("name") or slug.upper()).strip(),
        "description": str(form.get("description") or "").strip(),
        "color": str(form.get("color") or ACCENT_PALETTE[0]).strip(),
        "avatar": str(form.get("avatar") or "").strip(),
        "starter_prompts": str(form.get("starter_prompts") or ""),
        "knowledge_notes": str(form.get("knowledge_notes") or ""),
        "preferred_model": str(form.get("preferred_model") or "").strip(),
        "system_prompt": str(form.get("system_prompt") or "").strip(),
        "tools": _parse_tools_field(form),
        "prefer_local": str(form.get("prefer_local") or "").lower() in ("1", "true", "on", "yes"),
        "upgrade_keywords": _parse_keywords(str(form.get("upgrade_keywords") or "")),
        "policy_preset": str(form.get("policy_preset") or "standard").strip(),
    }
    try:
        bot = save_bot(spec, overwrite=True)
    except ValueError as exc:
        if want_json:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return m._redirect_with_error(request, "/bots", str(exc))
    log.info("bot_updated", slug=bot["slug"])
    if want_json:
        return JSONResponse({"ok": True, "bot": bot})
    return RedirectResponse(url="/bots?notice=updated", status_code=303)


@router.post("/bots/{slug}/delete")
async def bots_delete(slug: str, request: Request):
    m = get_main()
    m._require_host_admin(request)
    want_json = "application/json" in (request.headers.get("accept") or "")
    try:
        ok = delete_bot(slug)
    except ValueError as exc:
        if want_json:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return m._redirect_with_error(request, "/bots", str(exc))
    if want_json:
        return JSONResponse({"ok": ok}, status_code=200 if ok else 404)
    return RedirectResponse(url="/bots?notice=deleted", status_code=303)
