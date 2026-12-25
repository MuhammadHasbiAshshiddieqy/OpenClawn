"""Router, model registry, runtime settings, guardrails, budget, and Vault routes."""

import asyncio
import re

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from core.budget import CostBudgetGuard
from core.guardrails_config import GuardrailConfigStore
from core.router import Complexity, SmartRouter
from core.router_config import RouterConfigStore
from infra.i18n import LOCALES
from infra.logging import log
from infra.model_registry import SUPPORTED_PROVIDERS, ModelRegistry
from infra.settings import SettingsStore
from memory.hybrid_search import HybridMemoryIndex
from security.guardrails import BUILTIN_RAILS
from security.vault import VaultStore, is_encryption_configured
from tools.sandbox import sandbox_profile_info
from web.runtime import get_main

router = APIRouter()


@router.get("/router", response_class=HTMLResponse)
async def router_page(request: Request, saved: bool = False):
    m = get_main()
    model_reg = ModelRegistry(m.db)
    router_store = RouterConfigStore(m.db)
    known_models, custom_models, vault_keys, active, overridden, ui_ctx = await asyncio.gather(
        model_reg.all_models(),
        model_reg.list_custom(),
        VaultStore(m.db).list_keys(),
        router_store.get_map(),
        router_store.is_overridden(),
        m._ui_ctx("router", request),
    )
    tiers = []
    for tier in Complexity:
        model, provider, _ = active[tier]
        default_model, default_provider, _ = SmartRouter.MODELS[tier]
        tiers.append(
            {
                "key": tier.value,
                "label": tier.value.upper(),
                "model": model,
                "provider": provider,
                "is_default": (model == default_model and provider == default_provider),
            }
        )
    if not ui_ctx["is_admin"]:
        vault_keys = []
        custom_models = [
            {**cm, "base_url": "•••" if cm.get("base_url") else "", "api_key_vault": ""}
            for cm in custom_models
        ]
    return m.templates.TemplateResponse(
        request,
        "router.html",
        {
            "tiers": tiers,
            "known_models": known_models,
            "custom_models": custom_models,
            "supported_providers": SUPPORTED_PROVIDERS,
            "vault_keys": vault_keys,
            "overridden": overridden,
            "saved": saved,
            "msg": (
                request.query_params.get("msg")
                if request.query_params.get("msg") in {"model_added", "model_deleted"}
                or re.fullmatch(r"ollama_synced_\d+", request.query_params.get("msg") or "")
                else None
            ),
            "error": m._read_flash_error(request),
            **ui_ctx,
        },
    )


@router.post("/models/add")
async def models_add(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    from infra.tenant import current_tenant_id

    is_host_admin = (not m.CONFIG.auth_active) or (
        current_tenant_id(getattr(request.state, "tenant_id", None)) == "default"
    )
    try:
        res = await ModelRegistry(m.db).add_model(
            provider=str(form.get("provider") or ""),
            model=str(form.get("model") or ""),
            label=str(form.get("label") or ""),
            base_url=str(form.get("base_url") or ""),
            api_key_vault=str(form.get("api_key_vault") or ""),
            allow_private=is_host_admin,
        )
    except ValueError as exc:
        return (
            JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/router", str(exc))
        )
    log.info("custom_model_added", provider=res["model"]["provider"], model=res["model"]["model"])
    if want_json:
        return JSONResponse(res)
    return RedirectResponse(url="/router?msg=model_added", status_code=303)


@router.post("/models/delete")
async def models_delete(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    res = await ModelRegistry(m.db).delete_model(
        provider=str(form.get("provider") or ""),
        model=str(form.get("model") or ""),
    )
    if want_json:
        return JSONResponse(res)
    return RedirectResponse(url="/router?msg=model_deleted", status_code=303)


@router.post("/models/sync-ollama")
async def models_sync_ollama(request: Request):
    m = get_main()
    m._require_host_admin(request)
    want_json = "application/json" in (request.headers.get("accept") or "")
    res = await ModelRegistry(m.db).sync_ollama(m.CONFIG.ollama_base)
    if want_json:
        return JSONResponse(res, status_code=200 if res.get("ok") else 502)
    if not res.get("ok"):
        return m._redirect_with_error(request, "/router", str(res.get("error") or "sync failed"))
    return RedirectResponse(url=f"/router?msg=ollama_synced_{res.get('added', 0)}", status_code=303)


@router.post("/router")
async def router_save(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    if (form.get("action") or "") == "reset":
        await RouterConfigStore(m.db).reset()
        log.info("router_map_reset")
        return RedirectResponse(url="/router?saved=true", status_code=303)
    mapping: dict[str, dict[str, str]] = {}
    for tier in Complexity:
        choice = (form.get(f"tier_{tier.value}") or "").strip()
        provider, _, model = choice.partition("|")
        if provider and model:
            mapping[tier.value] = {"provider": provider, "model": model}
    result = await RouterConfigStore(m.db).set_map(mapping)
    log.info("router_map_saved", **result)
    return RedirectResponse(url="/router?saved=true", status_code=303)


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(request: Request, saved: bool = False):
    m = get_main()
    store = SettingsStore(m.db)
    vault_store = VaultStore(m.db)
    (
        known_models,
        current,
        compaction,
        guardrails_enabled,
        budget_cfg,
        budget_status,
        vault_keys,
        provider_keys,
        hybrid_retrieval,
        hybrid_stats,
        ui_ctx,
    ) = await asyncio.gather(
        ModelRegistry(m.db).all_models(),
        store.get_model_override(),
        store.get_compaction_mode(),
        GuardrailConfigStore(m.db).get_enabled(),
        store.get_budget_config(m.CONFIG),
        CostBudgetGuard(m.db, m.CONFIG).check_today(),
        vault_store.list_keys(),
        vault_store.provider_key_status(),
        store.get_hybrid_retrieval(m.CONFIG),
        HybridMemoryIndex(m.db, m.CONFIG).stats(),
        m._ui_ctx("settings", request),
    )
    guardrails_meta = [
        {"name": name, "stage": cls.stage.value} for name, cls in BUILTIN_RAILS.items()
    ]
    sandbox_info = sandbox_profile_info(m.CONFIG)
    if not ui_ctx["is_admin"]:
        vault_keys = []
    return m.templates.TemplateResponse(
        request,
        "settings.html",
        {
            "known_models": known_models,
            "current": current,
            "compaction": compaction,
            "hybrid_retrieval": hybrid_retrieval,
            "hybrid_stats": hybrid_stats,
            "sandbox_info": sandbox_info,
            "guardrails_enabled": guardrails_enabled,
            "guardrails_meta": guardrails_meta,
            "budget_cfg": budget_cfg,
            "budget_status": budget_status,
            "vault_keys": vault_keys,
            "provider_keys": provider_keys,
            "encryption_ready": is_encryption_configured(),
            "saved": saved,
            "msg": (
                request.query_params.get("msg")
                if request.query_params.get("msg")
                in {
                    "guardrails_saved",
                    "guardrails_reset",
                    "budget_saved",
                    "budget_reset",
                    "vault_saved",
                    "vault_deleted",
                    "reindexed",
                }
                else None
            ),
            "error": m._read_flash_error(request),
            "locales": LOCALES,
            **ui_ctx,
        },
    )


@router.post("/settings")
async def settings_save(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    choice = (form.get("model_choice") or "").strip()
    store = SettingsStore(m.db)

    if not choice or choice == "auto":
        await store.set_model_override(None, None)
    else:
        provider, _, model = choice.partition("|")
        if provider and model:
            await store.set_model_override(provider, model)

    await store.set_compaction_mode((form.get("compaction_mode") or "off").strip())
    await store.set_ui_locale((form.get("ui_locale") or "en").strip())
    if form.get("hybrid_retrieval_present") == "1" or "hybrid_retrieval" in form:
        enabled = str(form.get("hybrid_retrieval") or "").strip().lower() in (
            "1",
            "true",
            "on",
            "yes",
        )
        await store.set_hybrid_retrieval(enabled)

    return RedirectResponse(url="/settings?saved=true#general", status_code=303)


@router.post("/settings/reindex-embeddings")
async def settings_reindex_embeddings(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    res = await HybridMemoryIndex(m.db, m.CONFIG).reindex_l2_facts()
    log.info("l2_embeddings_reindexed", **res)
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse(res)
    return RedirectResponse(url="/settings?msg=reindexed#general", status_code=303)


@router.post("/settings/guardrails")
async def settings_guardrails_save(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    store = GuardrailConfigStore(m.db)
    if (form.get("action") or "") == "reset":
        await store.reset()
        return (
            JSONResponse({"ok": True, "enabled": await store.get_enabled()})
            if want_json
            else RedirectResponse(url="/settings?msg=guardrails_reset#guardrails", status_code=303)
        )
    mapping = {
        name: str(form.get(f"rail_{name}") or "").strip().lower() in ("1", "true", "on", "yes")
        for name in BUILTIN_RAILS
    }
    res = await store.set_enabled(mapping)
    log.info("guardrails_updated_ui", **res)
    if want_json:
        return JSONResponse({"ok": True, "enabled": res["saved"]})
    return RedirectResponse(url="/settings?msg=guardrails_saved#guardrails", status_code=303)


@router.post("/settings/budget")
async def settings_budget_save(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    store = SettingsStore(m.db)
    if (form.get("action") or "") == "reset":
        await store.reset_budget_config()
        return (
            JSONResponse({"ok": True, "budget": await store.get_budget_config(m.CONFIG)})
            if want_json
            else RedirectResponse(url="/settings?msg=budget_reset#guardrails", status_code=303)
        )
    raw_daily = str(form.get("daily_budget_usd") or "").strip()
    daily_usd: float | None = None
    if raw_daily != "":
        try:
            daily_usd = float(raw_daily)
        except ValueError:
            err = "Batas budget harian harus berupa angka USD"
            return (
                JSONResponse({"ok": False, "error": err}, status_code=400)
                if want_json
                else m._redirect_with_error(request, "/settings#guardrails", err)
            )
    try:
        soft_pct = float(form.get("soft_warn_pct") or 80)
        if soft_pct > 1.0:
            soft_pct = soft_pct / 100.0
    except ValueError:
        soft_pct = 0.8
    hard_stop = str(form.get("budget_hard_stop") or "").strip().lower() in (
        "1",
        "true",
        "on",
        "yes",
    )
    await store.set_budget_config(daily_usd, soft_pct, hard_stop)
    cfg = await store.get_budget_config(m.CONFIG)
    if want_json:
        return JSONResponse({"ok": True, "budget": cfg})
    return RedirectResponse(url="/settings?msg=budget_saved#guardrails", status_code=303)


@router.post("/vault/set")
async def vault_set_secret(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    key_name = str(form.get("key_name") or "")
    secret_val = str(form.get("secret_value") or "")
    desc = str(form.get("description") or "")
    try:
        res = await VaultStore(m.db).set_secret(key_name, secret_val, desc)
    except ValueError as exc:
        return (
            JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/settings#vault", str(exc))
        )
    log.info("vault_secret_saved", key_name=res["key_name"])
    if want_json:
        return JSONResponse(res)
    return RedirectResponse(url="/settings?msg=vault_saved#vault", status_code=303)


@router.post("/vault/delete")
async def vault_delete_secret(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    key_name = str(form.get("key_name") or "")
    res = await VaultStore(m.db).delete_secret(key_name)
    if want_json:
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)
    return RedirectResponse(url="/settings?msg=vault_deleted#vault", status_code=303)
