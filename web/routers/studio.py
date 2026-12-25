"""Admin, router config, settings, policy engine, and role studio routes."""

import asyncio
import json
import os
import tomllib
from pathlib import Path

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

from urllib.parse import quote

from core.agent_identity import agent_identity, config_hash
from core.audit import RoutingAuditor
from core.budget import CostBudgetGuard
from core.guardrails_config import GuardrailConfigStore
from core.router import Complexity, SmartRouter
from core.router_config import RouterConfigStore
from infra.i18n import LOCALES
from infra.logging import log
from infra.manifest import ManifestError, _replace_policy_sections, generate_policy_toml_block
from infra.model_registry import ModelRegistry, SUPPORTED_PROVIDERS
from infra.settings import SettingsStore
from infra.tenant import current_tenant_id
from infra.users import UserStore
from memory.hybrid_search import HybridMemoryIndex
from roles.contracts import CONTRACT_REGISTRY
from security.agent_token import (
    extract_jti,
    issue_agent_token,
    list_revoked_tokens,
    revoke_agent_token_db,
)
from security.guardrails import BUILTIN_RAILS
from security.policy_engine import evaluate_tool_policy
from security.vault import VaultStore, is_encryption_configured
from tools import TOOL_REGISTRY
from tools.sandbox import sandbox_profile_info
from web.runtime import get_main


def _builtin_tool_names() -> list[str]:
    return sorted(k for k in TOOL_REGISTRY if not k.startswith(("mcp__", "custom__")))


router = APIRouter()


def _load_all_roles_studio(m) -> list[dict]:
    roles_data: list[dict] = []
    for role in m.available_roles():
        soul_path = Path("roles") / role / "soul.toml"
        try:
            with soul_path.open("rb") as f:
                soul = tomllib.load(f)
        except OSError:
            continue
        contract_cls = CONTRACT_REGISTRY.get(role)
        contract_fields: list[dict] = []
        if contract_cls is not None:
            schema = contract_cls.model_json_schema()
            required = set(schema.get("required") or [])
            for fname, fmeta in (schema.get("properties") or {}).items():
                contract_fields.append(
                    {
                        "name": fname,
                        "type": fmeta.get("type") or "object",
                        "required": fname in required,
                        "description": fmeta.get("description") or "",
                    }
                )
        builtin_set = set(_builtin_tool_names())
        allowed = sorted(soul.get("tools", {}).get("allowed", []))
        builtin_tools_count = sum(1 for t in allowed if t in builtin_set)
        mcp_patterns = [t for t in allowed if t not in builtin_set]
        routing_cfg = soul.get("routing") or {}
        meta_pair = m.ROLES_META.get(role, [role.upper(), ""])
        roles_data.append(
            {
                "role": role,
                "title": soul.get("meta", {}).get("name") or meta_pair[0],
                "summary": meta_pair[1],
                "identity": agent_identity(role, soul),
                "config_hash": config_hash(soul),
                "allowed_tools": allowed,
                "builtin_tools_count": builtin_tools_count,
                "mcp_patterns": mcp_patterns,
                "routing": {
                    "prefer_local": bool(routing_cfg.get("prefer_local", False)),
                    "upgrade_keywords": list(routing_cfg.get("upgrade_keywords") or []),
                },
                "policy": soul.get("policy") or {},
                "contract_name": contract_cls.__name__ if contract_cls else None,
                "contract_fields": contract_fields,
                "system_prompt": (soul.get("system_prompt") or {}).get("content", ""),
            }
        )
    return roles_data


def _render_manifest_yaml(roles_data: list[dict]) -> str:
    team: dict[str, dict] = {}
    for r in roles_data:
        if r["policy"]:
            team[r["role"]] = {"policy": r["policy"]}
    return yaml.safe_dump({"team": team}, sort_keys=True, allow_unicode=True)


@router.get("/policy", response_class=HTMLResponse)
async def policy_page(request: Request, saved: bool = False):
    m = get_main()
    roles_data = _load_all_roles_studio(m)
    return m.templates.TemplateResponse(
        request,
        "policy.html",
        {
            "roles_data": roles_data,
            "roles": [r["role"] for r in roles_data],
            "all_tools": _builtin_tool_names(),
            "manifest_yaml": _render_manifest_yaml(roles_data),
            "saved": saved,
            **await m._ui_ctx("policy", request),
        },
    )


@router.post("/policy/simulate")
async def policy_simulate(request: Request):
    m = get_main()
    m._require_role(request, "viewer")
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — invalid JSON returns 400
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
        role = str(body.get("role") or "").strip()
        tool_name = str(body.get("tool_name") or "").strip()
        raw_input = body.get("tool_input")
    else:
        form = await request.form()
        role = str(form.get("role") or "").strip()
        tool_name = str(form.get("tool_name") or "").strip()
        raw_input = form.get("tool_input")

    if isinstance(raw_input, str):
        stripped = raw_input.strip()
        if not stripped:
            tool_input: dict = {}
        else:
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError as exc:
                return JSONResponse(
                    {"ok": False, "error": f"invalid tool_input JSON: {exc}"},
                    status_code=400,
                )
            if not isinstance(parsed, dict):
                return JSONResponse(
                    {"ok": False, "error": "tool_input must be a JSON object"},
                    status_code=400,
                )
            tool_input = parsed
    elif isinstance(raw_input, dict):
        tool_input = raw_input
    elif raw_input is None:
        tool_input = {}
    else:
        return JSONResponse(
            {"ok": False, "error": "tool_input must be a JSON object"},
            status_code=400,
        )

    result = evaluate_tool_policy(role, tool_name, tool_input)
    status = 200 if result.get("ok") else 400
    return JSONResponse(result, status_code=status)


@router.post("/policy/apply-yaml")
async def policy_apply_yaml(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    manifest_text = str(form.get("manifest_yaml") or "")
    dry_run = str(form.get("dry_run") or "").strip().lower() in ("1", "true", "on", "yes")
    want_json = "application/json" in (request.headers.get("accept") or "")

    try:
        data = yaml.safe_load(manifest_text)
    except yaml.YAMLError as exc:
        err = f"Invalid YAML: {exc}"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else RedirectResponse(url="/policy?saved=false", status_code=303)
        )

    if not isinstance(data, dict) or not isinstance(data.get("team"), dict):
        err = "Manifest must be a YAML object with root key 'team'"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else RedirectResponse(url="/policy?saved=false", status_code=303)
        )

    known = set(m.available_roles())
    pending: list[tuple[str, Path, str]] = []
    try:
        for role, cfg in data["team"].items():
            if not isinstance(cfg, dict) or "policy" not in cfg:
                continue
            if role not in known:
                raise ManifestError(f"Unknown role in manifest: '{role}'")
            soul_path = Path("roles") / role / "soul.toml"
            policy_block = generate_policy_toml_block(cfg["policy"] or {})
            updated = _replace_policy_sections(soul_path.read_text(), policy_block)
            try:
                tomllib.loads(updated)
            except tomllib.TOMLDecodeError as exc:
                raise ManifestError(f"Invalid TOML for role '{role}': {exc}") from exc
            pending.append((role, soul_path, updated))
    except ManifestError as exc:
        return (
            JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            if want_json
            else RedirectResponse(url="/policy?saved=false", status_code=303)
        )

    updated_roles = [r for r, _, _ in pending]
    if dry_run:
        return JSONResponse({"ok": True, "dry_run": True, "roles": updated_roles})

    for _, soul_path, updated in pending:
        tmp = soul_path.with_suffix(".toml.tmp")
        tmp.write_text(updated)
        os.replace(tmp, soul_path)
    log.info("policy_yaml_applied", roles=updated_roles)
    if want_json:
        return JSONResponse({"ok": True, "dry_run": False, "roles": updated_roles})
    return RedirectResponse(url="/policy?saved=true", status_code=303)


@router.get("/studio", response_class=HTMLResponse)
async def studio_page(request: Request):
    m = get_main()
    roles_data = _load_all_roles_studio(m)
    identities = await RoutingAuditor(m.db).identity_report()
    revoked_tokens = await list_revoked_tokens(m.db, tenant_id=current_tenant_id(), limit=20)
    return m.templates.TemplateResponse(
        request,
        "studio.html",
        {
            "roles_data": roles_data,
            "all_tools": _builtin_tool_names(),
            "identities": identities,
            "revoked_tokens": revoked_tokens,
            "msg": request.query_params.get("msg", ""),
            "error": request.query_params.get("err", ""),
            **await m._ui_ctx("studio", request),
        },
    )


@router.get("/studio/roles")
async def studio_roles_json():
    m = get_main()
    roles_data = _load_all_roles_studio(m)
    identities = await RoutingAuditor(m.db).identity_report()
    return {
        "roles": roles_data,
        "all_tools": sorted(TOOL_REGISTRY.keys()),
        "identities": identities,
    }


@router.get("/studio/manifest.yaml")
async def studio_manifest_yaml(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    roles_data = _load_all_roles_studio(m)
    return PlainTextResponse(
        _render_manifest_yaml(roles_data),
        media_type="text/yaml; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="clawn.yaml"'},
    )


@router.post("/studio/agent-token")
async def studio_issue_agent_token(request: Request):
    """Mint a short-lived scoped NHI agent token for A2A / MCP calls."""
    m = get_main()
    m._require_role(request, "admin")
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
        role = str((body or {}).get("role") or "").strip()
        raw_tools = (body or {}).get("allowed_tools") or []
        allowed_tools = [str(t).strip() for t in raw_tools if str(t).strip()]
        try:
            ttl_sec = int((body or {}).get("ttl_sec") or 300)
        except (TypeError, ValueError):
            ttl_sec = 300
    else:
        form = await request.form()
        role = str(form.get("role") or "").strip()
        raw_tools_str = str(form.get("allowed_tools") or "").strip()
        allowed_tools = [t.strip() for t in raw_tools_str.split(",") if t.strip()]
        try:
            ttl_sec = int(form.get("ttl_sec") or 300)
        except (TypeError, ValueError):
            ttl_sec = 300

    if role not in m.available_roles():
        return JSONResponse({"ok": False, "error": f"unknown role: {role}"}, status_code=400)
    soul_path = Path("roles") / role / "soul.toml"
    with soul_path.open("rb") as f:
        soul = tomllib.load(f)
    current_user = getattr(request.state, "user", None)
    user_id = str(current_user.id) if current_user else "default"
    token, claims = issue_agent_token(
        m.CONFIG.session_secret,
        user_id=user_id,
        role=role,
        agent_identity=agent_identity(role, soul),
        tenant_id=current_tenant_id(),
        allowed_tools=allowed_tools,
        ttl_sec=ttl_sec,
    )
    return JSONResponse({"ok": True, "token": token, "claims": claims.to_dict()})


@router.post("/studio/agent-token/revoke")
async def studio_revoke_agent_token(request: Request):
    """Persistently revoke an NHI agent token by raw `agt_...` token or `jti`."""
    m = get_main()
    m._require_role(request, "admin")
    ctype = (request.headers.get("content-type") or "").lower()
    want_json = "application/json" in (request.headers.get("accept") or "") or (
        "application/json" in ctype
    )
    if "application/json" in ctype:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
        raw_val = str((body or {}).get("token") or (body or {}).get("jti") or "").strip()
    else:
        form = await request.form()
        raw_val = str(form.get("token") or form.get("jti") or "").strip()

    jti, expires_at, role = extract_jti(raw_val)
    if not jti:
        if want_json:
            return JSONResponse({"ok": False, "error": "invalid jti or token"}, status_code=400)
        return RedirectResponse(url="/studio?err=invalid_jti", status_code=303)

    current_user = getattr(request.state, "user", None)
    revoked_by = str(current_user.subject or current_user.id) if current_user else "admin"
    await revoke_agent_token_db(
        m.db,
        jti,
        tenant_id=current_tenant_id(),
        role=role,
        revoked_by=revoked_by,
        expires_at=expires_at,
    )
    log.info("agent_token_revoked", jti=jti, role=role, revoked_by=revoked_by)
    if want_json:
        return JSONResponse({"ok": True, "jti": jti})
    return RedirectResponse(url="/studio?msg=revoked", status_code=303)


@router.get("/admin/users", response_class=HTMLResponse)
async def admin_users_page(request: Request, saved: bool = False):
    m = get_main()
    m._require_role(request, "admin")
    users = await UserStore(m.db, tenant_id=current_tenant_id()).list_users()
    return m.templates.TemplateResponse(
        request,
        "admin_users.html",
        {
            "users": users,
            "access_roles": ("admin", "member", "viewer"),
            "saved": saved,
            **await m._ui_ctx("admin_users", request),
        },
    )


@router.post("/admin/users/set-role")
async def admin_users_set_role(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    try:
        user_id = int(form.get("user_id") or 0)
    except (ValueError, TypeError):
        user_id = 0
    access_role = (form.get("access_role") or "").strip()
    if user_id:
        await UserStore(m.db, tenant_id=current_tenant_id()).set_access_role(user_id, access_role)
    return RedirectResponse(url="/admin/users?saved=true", status_code=303)


@router.get("/router", response_class=HTMLResponse)
async def router_page(request: Request, saved: bool = False):
    m = get_main()
    model_reg = ModelRegistry(m.db)
    known_models = await model_reg.all_models()
    custom_models = await model_reg.list_custom()
    vault_keys = await VaultStore(m.db).list_keys()
    active = await RouterConfigStore(m.db).get_map()
    overridden = await RouterConfigStore(m.db).is_overridden()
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
            "msg": request.query_params.get("msg"),
            "error": request.query_params.get("err"),
            **await m._ui_ctx("router", request),
        },
    )


@router.post("/models/add")
async def models_add(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    try:
        res = await ModelRegistry(m.db).add_model(
            provider=str(form.get("provider") or ""),
            model=str(form.get("model") or ""),
            label=str(form.get("label") or ""),
            base_url=str(form.get("base_url") or ""),
            api_key_vault=str(form.get("api_key_vault") or ""),
        )
    except ValueError as exc:
        return (
            JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            if want_json
            else RedirectResponse(url=f"/router?err={quote(str(exc))}", status_code=303)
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
    m._require_role(request, "admin")
    want_json = "application/json" in (request.headers.get("accept") or "")
    res = await ModelRegistry(m.db).sync_ollama(m.CONFIG.ollama_base)
    if want_json:
        return JSONResponse(res, status_code=200 if res.get("ok") else 502)
    if not res.get("ok"):
        return RedirectResponse(
            url=f"/router?err={quote(str(res.get('error') or 'sync failed'))}", status_code=303
        )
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
            "msg": request.query_params.get("msg"),
            "error": request.query_params.get("err"),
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
                else RedirectResponse(url=f"/settings?err={quote(err)}#guardrails", status_code=303)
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
            else RedirectResponse(url=f"/settings?err={quote(str(exc))}#vault", status_code=303)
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
