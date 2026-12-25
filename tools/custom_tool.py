"""Custom HTTP Tool engine yang dapat dibuat dan dikelola langsung lewat UI (`/tools`).

Keamanan non-negotiable:
- Validasi SSRF pada URL final (`tools.web._ssrf_guard`) + `_outbound_client()` (DNS pinning).
- Header `vault:KEY` selalu divalidasi lewat allowlist (`vault_key_allowed`, plus `OPENAI_API_KEY`
  dilarang agar API key LLM tak pernah dieksfiltrasi) dan tidak pernah di-log atau dikembalikan.
- Default `requires_approval=True` dan diproteksi taint exfiltration di `AgentLoop`.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from urllib.parse import quote

from infra.config import CONFIG
from infra.tenant import current_tenant_id
from tools.base import Tool
from tools.web import (
    ALLOWED_METHODS,
    _outbound_client,
    _ssrf_guard,
    _stream_capped,
    vault_key_allowed,
)

CUSTOM_TOOL_PREFIX = "custom__"
_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_EXTRA_DENIED_VAULT_KEYS = frozenset({"OPENAI_API_KEY"})


def custom_vault_key_allowed(key: str) -> bool:
    return key not in _EXTRA_DENIED_VAULT_KEYS and vault_key_allowed(key)


@dataclass
class CustomToolSpec:
    id: int
    name: str
    description: str
    method: str
    url_template: str
    headers: dict[str, str] = field(default_factory=dict)
    body_template: str = ""
    params_schema: dict = field(default_factory=lambda: {"type": "object", "properties": {}})
    allowed_roles: tuple[str, ...] = ("dev",)
    timeout_sec: int = 20
    requires_approval: bool = True
    enabled: bool = True
    tenant_id: str = "default"

    @property
    def registry_name(self) -> str:
        return f"{CUSTOM_TOOL_PREFIX}{self.name}"

    def uses_vault(self) -> bool:
        return any(
            isinstance(v, str) and v.startswith("vault:") for v in (self.headers or {}).values()
        )


def _interpolate_url(template: str, params: dict) -> str:
    def _sub(match: re.Match) -> str:
        key = match.group(1)
        val = str(params.get(key, ""))
        if val in (".", "..") or ".." in val or "\\" in val:
            raise ValueError(f"Parameter URL '{key}' mengandung karakter/segmen terlarang")
        return quote(val, safe="")

    return _PLACEHOLDER_RE.sub(_sub, template)


def _interpolate_body(template: str, params: dict) -> str:
    if not template:
        return ""

    def _sub(match: re.Match) -> str:
        key = match.group(1)
        if key not in params:
            return ""
        val = params[key]
        if isinstance(val, (dict, list)):
            return json.dumps(val, ensure_ascii=False)
        return str(val)

    return _PLACEHOLDER_RE.sub(_sub, template)


def render_request(spec: CustomToolSpec, input_data: dict, mask_secrets: bool = True) -> dict:
    """Render URL, headers (masked by default), and body without executing HTTP."""
    params = {k: v for k, v in (input_data or {}).items() if not str(k).startswith("_")}
    url = _interpolate_url(spec.url_template, params)
    body = _interpolate_body(spec.body_template, params)
    headers: dict[str, str] = {}
    for k, v in (spec.headers or {}).items():
        if mask_secrets and isinstance(v, str) and v.startswith("vault:"):
            headers[k] = f"<vault:{v[6:].strip()}>"
        else:
            headers[k] = str(v)
    return {
        "method": spec.method.upper(),
        "url": url,
        "headers": headers,
        "body": body,
    }


class CustomHTTPTool(Tool):
    """Wrapper runtime untuk definisi `custom_tools` dari DB."""

    def __init__(self, spec: CustomToolSpec):
        self.spec = spec
        self.name = spec.registry_name
        self.requires_approval = bool(spec.requires_approval)
        self.timeout_sec = max(3, min(60, int(spec.timeout_sec or 20)))
        self.allowed_roles = tuple(spec.allowed_roles or ())
        self.tenant_id = (spec.tenant_id or "default").strip() or "default"

    def uses_vault_credential(self) -> bool:
        return self.spec.uses_vault()

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        if current_tenant_id(input_data.get("_tenant_id")) != self.tenant_id:
            return {"error": f"Custom tool '{self.spec.name}' bukan milik tenant aktif"}
        role = input_data.get("_role")
        if role and self.allowed_roles and role not in self.allowed_roles:
            return {
                "error": f"Role '{role}' tidak diizinkan menjalankan custom tool '{self.spec.name}'"
            }
        try:
            rendered = render_request(self.spec, input_data, mask_secrets=False)
        except ValueError as exc:
            return {"error": str(exc)}
        url = rendered["url"]
        method = rendered["method"]
        if method not in ALLOWED_METHODS:
            return {"error": f"HTTP method tidak didukung: {method}"}
        if not url.startswith(("http://", "https://")):
            return {"error": "URL custom tool wajib diawali http:// atau https://"}
        ssrf_err = await asyncio.to_thread(_ssrf_guard, url)
        if ssrf_err:
            return {"error": ssrf_err}

        resolved_headers: dict[str, str] = {}
        sensitive_headers: set[str] = set()
        for k, v in rendered["headers"].items():
            if isinstance(v, str) and v.startswith("vault:"):
                vault_key = v[6:].strip().upper()
                if not custom_vault_key_allowed(vault_key):
                    return {"error": f"Credential '{vault_key}' tidak diizinkan untuk custom tool"}
                try:
                    try:
                        resolved_headers[k] = await vault.get(vault_key, role=role)
                    except TypeError:
                        resolved_headers[k] = await vault.get(vault_key)
                    sensitive_headers.add(str(k))
                except ValueError as exc:
                    return {"error": str(exc)}
            else:
                resolved_headers[k] = str(v)

        kwargs: dict = {"headers": resolved_headers, "timeout": self.timeout_sec}
        if method in ("POST", "PUT", "PATCH") and rendered["body"]:
            body_text = rendered["body"]
            try:
                kwargs["json"] = json.loads(body_text)
            except json.JSONDecodeError:
                kwargs["content"] = body_text

        try:
            async with _outbound_client() as client:
                status_code, body, truncated = await _stream_capped(
                    client,
                    method,
                    url,
                    CONFIG.tool_max_output,
                    sensitive_headers=sensitive_headers,
                    **kwargs,
                )
        except Exception as exc:  # noqa: BLE001 — gagal eksternal kembali rapi ke LLM
            return {"error": f"Custom tool '{self.spec.name}' gagal: {exc}"}

        return {
            "ok": 200 <= status_code < 400,
            "status_code": status_code,
            "body": body,
            "truncated": truncated,
        }

    def schema(self) -> dict:
        schema_obj = self.spec.params_schema
        if not isinstance(schema_obj, dict) or schema_obj.get("type") != "object":
            schema_obj = {"type": "object", "properties": {}}
        return {
            "name": self.name,
            "description": f"[Custom HTTP] {self.spec.description}",
            "input_schema": schema_obj,
        }
