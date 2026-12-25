"""Policy engine, Role Studio, NHI agent tokens, and admin user management routes."""

import json
import os
import tomllib
from pathlib import Path

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse

from core.agent_identity import agent_identity, config_hash
from core.audit import RoutingAuditor
from infra.logging import log
from infra.manifest import ManifestError, _replace_policy_sections, generate_policy_toml_block
from infra.tenant import current_tenant_id
from infra.users import UserStore
from roles.contracts import CONTRACT_REGISTRY
from security.agent_token import (
    extract_jti,
    issue_agent_token,
    list_revoked_tokens,
    revoke_agent_token_db,
)
from security.policy_engine import evaluate_tool_policy
from tools import TOOL_REGISTRY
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
            "error": m._read_flash_error(request),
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
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)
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
    m._require_host_admin(request)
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
            else m._redirect_with_error(request, "/policy", err)
        )

    if not isinstance(data, dict) or not isinstance(data.get("team"), dict):
        err = "Manifest must be a YAML object with root key 'team'"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/policy", err)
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
            else m._redirect_with_error(request, "/policy", str(exc))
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
            "msg": (
                request.query_params.get("msg", "")
                if request.query_params.get("msg", "") in {"revoked"}
                else ""
            ),
            "error": m._read_flash_error(request),
            **await m._ui_ctx("studio", request),
        },
    )


@router.get("/studio/roles")
async def studio_roles_json():
    m = get_main()
    roles_data = _load_all_roles_studio(m)
    identities = await RoutingAuditor(m.db).identity_report()
    tid = current_tenant_id()
    return {
        "roles": roles_data,
        "all_tools": sorted(
            {t.name for t in TOOL_REGISTRY.values() if getattr(t, "tenant_id", None) in (None, tid)}
        ),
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
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)
        role = str(body.get("role") or "").strip()
        raw_tools = body.get("allowed_tools") or []
        allowed_tools = [str(t).strip() for t in raw_tools if str(t).strip()]
        try:
            ttl_sec = int(body.get("ttl_sec") or 300)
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
    try:
        with soul_path.open("rb") as f:
            soul = tomllib.load(f)
    except OSError:
        return JSONResponse({"ok": False, "error": f"role not found: {role}"}, status_code=404)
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
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)
        raw_val = str(body.get("token") or body.get("jti") or "").strip()
    else:
        form = await request.form()
        raw_val = str(form.get("token") or form.get("jti") or "").strip()

    tid = current_tenant_id()
    if raw_val.startswith("agt_"):
        from security.agent_token import verify_agent_token_signature

        sig_claims = verify_agent_token_signature(raw_val, m.CONFIG.session_secret)
        if sig_claims is None:
            if want_json:
                return JSONResponse(
                    {"ok": False, "error": "invalid token signature"}, status_code=400
                )
            return m._redirect_with_error(request, "/studio", "invalid_jti")
        if sig_claims.tenant_id != tid:
            if want_json:
                return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
            return m._redirect_with_error(request, "/studio", "forbidden")
        jti, expires_at, role = sig_claims.jti, sig_claims.exp, sig_claims.role
    else:
        jti, expires_at, role = extract_jti(raw_val)
    if not jti:
        if want_json:
            return JSONResponse({"ok": False, "error": "invalid jti or token"}, status_code=400)
        return m._redirect_with_error(request, "/studio", "invalid_jti")

    current_user = getattr(request.state, "user", None)
    revoked_by = str(current_user.subject or current_user.id) if current_user else "admin"
    await revoke_agent_token_db(
        m.db,
        jti,
        tenant_id=tid,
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
            "error": m._read_flash_error(request),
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
    if not user_id:
        return m._redirect_with_error(request, "/admin/users", "Invalid user ID")
    ok = await UserStore(m.db, tenant_id=current_tenant_id()).set_access_role(user_id, access_role)
    if not ok:
        return m._redirect_with_error(request, "/admin/users", "Failed to update user role")
    return RedirectResponse(url="/admin/users?saved=true", status_code=303)
