"""Registry CRUD untuk `custom_tools` + loader dinamis ke `TOOL_REGISTRY`."""

from __future__ import annotations

import asyncio
import json
import re

from infra.database import DatabaseManager
from infra.logging import log
from infra.tenant import current_tenant_id
from tools import TOOL_REGISTRY
from tools.custom_tool import (
    CUSTOM_TOOL_PREFIX,
    CustomHTTPTool,
    CustomToolSpec,
    render_request,
)
from tools.web import ALLOWED_METHODS, _ssrf_guard

TOOL_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
_CUSTOM_LOAD_LOCK: asyncio.Lock | None = None


def _parse_json_obj(
    raw: str | dict | None, field_name: str, default: dict
) -> tuple[dict, str | None]:
    if raw is None or raw == "":
        return dict(default), None
    if isinstance(raw, dict):
        return raw, None
    try:
        parsed = json.loads(str(raw))
    except json.JSONDecodeError as exc:
        return {}, f"{field_name} harus JSON object valid: {exc}"
    if not isinstance(parsed, dict):
        return {}, f"{field_name} harus berupa JSON object {{...}}"
    return parsed, None


def _row_to_spec(row: dict) -> CustomToolSpec:
    headers, _ = _parse_json_obj(row.get("headers_json"), "headers_json", {})
    params_schema, _ = _parse_json_obj(
        row.get("params_schema_json"),
        "params_schema_json",
        {"type": "object", "properties": {}},
    )
    try:
        roles = json.loads(row.get("allowed_roles_json") or '["dev"]')
        if not isinstance(roles, list):
            roles = ["dev"]
    except (json.JSONDecodeError, TypeError):
        roles = ["dev"]
    return CustomToolSpec(
        id=int(row["id"]),
        name=str(row["name"]),
        description=str(row.get("description") or ""),
        method=str(row.get("method") or "GET").upper(),
        url_template=str(row.get("url_template") or ""),
        headers={str(k): str(v) for k, v in headers.items()},
        body_template=str(row.get("body_template") or ""),
        params_schema=params_schema,
        allowed_roles=tuple(str(r) for r in roles if str(r).strip()),
        timeout_sec=max(3, min(60, int(row.get("timeout_sec") or 20))),
        requires_approval=bool(row.get("requires_approval", 1)),
        enabled=bool(row.get("enabled", 1)),
        tenant_id=str(row.get("tenant_id") or "default"),
    )


def _spec_to_dict(spec: CustomToolSpec) -> dict:
    return {
        "id": spec.id,
        "name": spec.name,
        "registry_name": spec.registry_name,
        "description": spec.description,
        "method": spec.method,
        "url_template": spec.url_template,
        "headers": spec.headers,
        "headers_json": json.dumps(spec.headers, indent=2),
        "body_template": spec.body_template,
        "params_schema": spec.params_schema,
        "params_schema_json": json.dumps(spec.params_schema, indent=2),
        "allowed_roles": list(spec.allowed_roles),
        "timeout_sec": spec.timeout_sec,
        "requires_approval": spec.requires_approval,
        "enabled": spec.enabled,
        "uses_vault": spec.uses_vault(),
    }


def _validate_fields(
    name: str,
    description: str,
    method: str,
    url_template: str,
    headers_json: str | dict | None,
    params_schema_json: str | dict | None,
    allowed_roles: list[str] | None,
    timeout_sec: int,
) -> tuple[dict | None, str | None]:
    slug = (name or "").strip().lower()
    if not TOOL_SLUG_RE.match(slug):
        return None, "Nama tool harus lowercase [a-z0-9_-], panjang 2–32 karakter"
    desc = (description or "").strip()
    if not desc:
        return None, "Deskripsi tool wajib diisi"
    meth = (method or "GET").strip().upper()
    if meth not in ALLOWED_METHODS:
        return None, f"HTTP method harus salah satu dari {', '.join(sorted(ALLOWED_METHODS))}"
    url_t = (url_template or "").strip()
    if not url_t.startswith(("http://", "https://")):
        return None, "URL template wajib diawali http:// atau https://"
    from urllib.parse import urlparse

    parsed_url = urlparse(url_t)
    if (
        "{" in parsed_url.scheme
        or "}" in parsed_url.scheme
        or "{" in parsed_url.netloc
        or "}" in parsed_url.netloc
    ):
        return None, "Placeholder {param} tidak diizinkan pada scheme/host URL template"
    headers, err = _parse_json_obj(headers_json, "headers_json", {})
    if err:
        return None, err
    params_schema, err = _parse_json_obj(
        params_schema_json,
        "params_schema_json",
        {"type": "object", "properties": {}},
    )
    if err:
        return None, err
    if params_schema.get("type") != "object":
        return None, 'params_schema_json wajib memiliki "type": "object"'
    roles = [str(r).strip() for r in (allowed_roles or []) if str(r).strip()]
    if "security" in roles:
        return None, "Role 'security' (read-only) tidak boleh diberi akses custom HTTP tool"
    if not roles:
        roles = ["dev"]
    timeout_clamped = max(3, min(60, int(timeout_sec or 20)))
    return (
        {
            "name": slug,
            "description": desc[:300],
            "method": meth,
            "url_template": url_t,
            "headers_json": json.dumps({str(k): str(v) for k, v in headers.items()}),
            "params_schema_json": json.dumps(params_schema),
            "allowed_roles_json": json.dumps(roles),
            "timeout_sec": timeout_clamped,
        },
        None,
    )


class CustomToolRegistry:
    """Kelola custom HTTP tools di DB & sinkronkan ke `TOOL_REGISTRY`."""

    def __init__(self, db: DatabaseManager, tenant_id: str | None = None):
        self.db = db
        self._tenant_id = tenant_id

    def _tid(self, tenant_id: str | None = None) -> str:
        return current_tenant_id(tenant_id if tenant_id is not None else self._tenant_id)

    async def list_tools(self, tenant_id: str | None = None) -> list[dict]:
        tid = self._tid(tenant_id)
        rows = await self.db.fetchall(
            "SELECT * FROM custom_tools "
            "WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
            "ORDER BY id DESC",
            (tid, tid),
        )
        return [_spec_to_dict(_row_to_spec(r)) for r in rows]

    async def get_tool(self, tool_id: int, tenant_id: str | None = None) -> CustomToolSpec | None:
        tid = self._tid(tenant_id)
        row = await self.db.fetchone(
            "SELECT * FROM custom_tools "
            "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (tool_id, tid, tid),
        )
        return _row_to_spec(row) if row else None

    async def create_tool(
        self,
        *,
        name: str,
        description: str,
        method: str = "GET",
        url_template: str,
        headers_json: str | dict | None = None,
        body_template: str = "",
        params_schema_json: str | dict | None = None,
        allowed_roles: list[str] | None = None,
        timeout_sec: int = 20,
        requires_approval: bool = True,
        tenant_id: str | None = None,
    ) -> dict:
        tid = self._tid(tenant_id)
        clean, err = _validate_fields(
            name,
            description,
            method,
            url_template,
            headers_json,
            params_schema_json,
            allowed_roles,
            timeout_sec,
        )
        if err or not clean:
            return {"ok": False, "error": err or "invalid input"}
        try:
            await self.db.execute(
                """INSERT INTO custom_tools
                   (tenant_id, name, description, method, url_template, headers_json, body_template,
                    params_schema_json, allowed_roles_json, timeout_sec, requires_approval, enabled)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,1)""",
                (
                    tid,
                    clean["name"],
                    clean["description"],
                    clean["method"],
                    clean["url_template"],
                    clean["headers_json"],
                    (body_template or "").strip(),
                    clean["params_schema_json"],
                    clean["allowed_roles_json"],
                    clean["timeout_sec"],
                    1 if requires_approval else 0,
                ),
            )
        except Exception as exc:  # noqa: BLE001 — kemungkinan UNIQUE(tenant_id, name)
            return {"ok": False, "error": f"Gagal membuat custom tool: {exc}"}
        await self.load_all()
        row = await self.db.fetchone(
            "SELECT * FROM custom_tools "
            "WHERE name=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (clean["name"], tid, tid),
        )
        return {"ok": True, "tool": _spec_to_dict(_row_to_spec(row)) if row else None}

    async def update_tool(
        self,
        tool_id: int,
        *,
        name: str,
        description: str,
        method: str = "GET",
        url_template: str,
        headers_json: str | dict | None = None,
        body_template: str = "",
        params_schema_json: str | dict | None = None,
        allowed_roles: list[str] | None = None,
        timeout_sec: int = 20,
        requires_approval: bool = True,
        tenant_id: str | None = None,
    ) -> dict:
        tid = self._tid(tenant_id)
        existing = await self.get_tool(tool_id, tenant_id=tid)
        if existing is None:
            return {"ok": False, "error": "Custom tool tidak ditemukan"}
        clean, err = _validate_fields(
            name,
            description,
            method,
            url_template,
            headers_json,
            params_schema_json,
            allowed_roles,
            timeout_sec,
        )
        if err or not clean:
            return {"ok": False, "error": err or "invalid input"}
        try:
            await self.db.execute(
                """UPDATE custom_tools
                   SET name=?, description=?, method=?, url_template=?, headers_json=?,
                       body_template=?, params_schema_json=?, allowed_roles_json=?,
                       timeout_sec=?, requires_approval=?, updated_at=CURRENT_TIMESTAMP
                   WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
                (
                    clean["name"],
                    clean["description"],
                    clean["method"],
                    clean["url_template"],
                    clean["headers_json"],
                    (body_template or "").strip(),
                    clean["params_schema_json"],
                    clean["allowed_roles_json"],
                    clean["timeout_sec"],
                    1 if requires_approval else 0,
                    tool_id,
                    tid,
                    tid,
                ),
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Gagal memperbarui custom tool: {exc}"}
        await self.load_all()
        updated = await self.get_tool(tool_id, tenant_id=tid)
        return {"ok": True, "tool": _spec_to_dict(updated) if updated else None}

    async def set_enabled(self, tool_id: int, enabled: bool, tenant_id: str | None = None) -> dict:
        tid = self._tid(tenant_id)
        await self.db.execute(
            "UPDATE custom_tools SET enabled=?, updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (1 if enabled else 0, tool_id, tid, tid),
        )
        await self.load_all()
        return {"ok": True}

    async def delete_tool(self, tool_id: int, tenant_id: str | None = None) -> dict:
        tid = self._tid(tenant_id)
        await self.db.execute(
            "DELETE FROM custom_tools "
            "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (tool_id, tid, tid),
        )
        await self.load_all()
        return {"ok": True}

    @staticmethod
    def _clear_registered() -> None:
        for key in [k for k in TOOL_REGISTRY if k.startswith(CUSTOM_TOOL_PREFIX)]:
            del TOOL_REGISTRY[key]

    async def load_all(self) -> dict:
        import asyncio

        global _CUSTOM_LOAD_LOCK
        if _CUSTOM_LOAD_LOCK is None:
            _CUSTOM_LOAD_LOCK = asyncio.Lock()
        async with _CUSTOM_LOAD_LOCK:
            rows = await self.db.fetchall(
                "SELECT * FROM custom_tools WHERE enabled=1 "
                "ORDER BY CASE WHEN tenant_id='default' OR tenant_id IS NULL THEN 0 ELSE 1 END, id"
            )
            staged: dict[str, CustomHTTPTool] = {}
            for row in rows:
                spec = _row_to_spec(row)
                reg_key = (
                    f"{spec.registry_name}@{spec.tenant_id}"
                    if spec.tenant_id != "default"
                    else spec.registry_name
                )
                staged[reg_key] = CustomHTTPTool(spec)
            self._clear_registered()
            TOOL_REGISTRY.update(staged)
            count = len(staged)
        if count:
            log.info("custom_tools_loaded", count=count)
        return {"tools": count}

    async def test_tool(
        self,
        tool_id: int,
        sample_input: dict | None,
        vault,
        *,
        execute: bool = False,
    ) -> dict:
        spec = await self.get_tool(tool_id)
        if spec is None:
            return {"ok": False, "error": "Custom tool tidak ditemukan"}
        rendered = render_request(spec, sample_input or {}, mask_secrets=True)
        ssrf_err = await asyncio.to_thread(_ssrf_guard, rendered["url"])
        if ssrf_err:
            return {"ok": False, "ssrf_blocked": True, "rendered": rendered, "error": ssrf_err}
        if not execute:
            return {"ok": True, "dry_run": True, "rendered": rendered}
        result = await CustomHTTPTool(spec).execute(sample_input or {}, vault, db=self.db)
        return {
            "ok": bool(result.get("ok")),
            "dry_run": False,
            "rendered": rendered,
            "result": result,
        }
