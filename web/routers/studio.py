"""Admin, router config, settings, policy engine, and role studio routes."""

import json
import os
import tomllib
from pathlib import Path

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

from core.agent_identity import agent_identity, config_hash
from core.audit import RoutingAuditor
from core.router import Complexity, SmartRouter
from core.router_config import RouterConfigStore
from infra.i18n import LOCALES
from infra.logging import log
from infra.manifest import ManifestError, _replace_policy_sections, generate_policy_toml_block
from infra.settings import KNOWN_MODELS, SettingsStore
from infra.users import UserStore
from roles.contracts import CONTRACT_REGISTRY
from security.policy_engine import evaluate_tool_policy
from tools import TOOL_REGISTRY
from web.runtime import get_main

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
        allowed = sorted(soul.get("tools", {}).get("allowed", []))
        builtin_tools_count = sum(1 for t in allowed if t in TOOL_REGISTRY)
        mcp_patterns = [t for t in allowed if t not in TOOL_REGISTRY]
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
            "all_tools": sorted(TOOL_REGISTRY.keys()),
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
    return m.templates.TemplateResponse(
        request,
        "studio.html",
        {
            "roles_data": roles_data,
            "all_tools": sorted(TOOL_REGISTRY.keys()),
            "identities": identities,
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


@router.get("/admin/users", response_class=HTMLResponse)
async def admin_users_page(request: Request, saved: bool = False):
    m = get_main()
    m._require_role(request, "admin")
    users = await UserStore(m.db).list_users()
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
        await UserStore(m.db).set_access_role(user_id, access_role)
    return RedirectResponse(url="/admin/users?saved=true", status_code=303)


@router.get("/router", response_class=HTMLResponse)
async def router_page(request: Request, saved: bool = False):
    m = get_main()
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
            "known_models": KNOWN_MODELS,
            "overridden": overridden,
            "saved": saved,
            **await m._ui_ctx("router", request),
        },
    )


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
    current = await store.get_model_override()
    compaction = await store.get_compaction_mode()
    return m.templates.TemplateResponse(
        request,
        "settings.html",
        {
            "known_models": KNOWN_MODELS,
            "current": current,
            "compaction": compaction,
            "saved": saved,
            "locales": LOCALES,
            **await m._ui_ctx("settings", request),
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

    return RedirectResponse(url="/settings?saved=true", status_code=303)
