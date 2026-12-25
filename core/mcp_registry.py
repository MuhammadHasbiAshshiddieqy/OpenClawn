"""Registry server MCP — CRUD definisi server + muat tool-nya ke TOOL_REGISTRY.

Menjembatani definisi server (DB, tabel `mcp_servers`) dengan tool runtime: saat
startup (`load_all`), tiap server enabled di-discover, dan tiap tool-nya dibungkus
`MCPTool` lalu didaftarkan ke `TOOL_REGISTRY` global dengan nama `mcp__<server>__<tool>`.

KEAMANAN (§1): semua MCP tool `requires_approval=True` (lihat MCPTool). Discover
fail-safe: server yang error di-skip, tak menjatuhkan startup. Tool MCP yang sudah
terdaftar dibuang dulu sebelum reload agar idempoten.

Extractable: bergantung DatabaseManager + MCPClient + TOOL_REGISTRY.
"""

import json

from cryptography.fernet import InvalidToken

from core.mcp_client import MCPClient, MCPServerConfig
from infra.database import DatabaseManager
from infra.logging import log
from infra.tenant import current_tenant_id
from security.vault import decrypt_secret, encrypt_secret
from tools import TOOL_REGISTRY
from tools.mcp_tool import MCP_PREFIX, MCPTool

_MCP_LOAD_LOCK = None


def _decrypt_env_json(raw: str | None) -> dict:
    """Dekripsi kolom `mcp_servers.env`, dengan fallback ke baris LAMA yang masih
    plaintext JSON (pra-enkripsi, audit 2026-07-28) — lihat security/vault.py.
    Fail-safe: key salah/tak diset/JSON rusak → {} (server tetap dimuat tanpa
    env, bukan crash)."""
    if not raw:
        return {}
    try:
        raw = decrypt_secret(raw)
    except (InvalidToken, ValueError):
        pass  # bukan ciphertext valid (baris lama) atau key belum diset — coba apa adanya
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}


class MCPRegistry:
    """Kelola server MCP (DB) + registrasi dinamis tool-nya ke TOOL_REGISTRY."""

    def __init__(self, db: DatabaseManager, tenant_id: str | None = None):
        self.db = db
        self._tenant_id = tenant_id

    def _tid(self, tenant_id: str | None = None) -> str:
        return current_tenant_id(tenant_id if tenant_id is not None else self._tenant_id)

    # ── CRUD server ────────────────────────────────────────────────────────────

    async def add_server(
        self,
        name: str,
        transport: str,
        command: list[str] | None = None,
        url: str = "",
        env: dict | None = None,
        tenant_id: str | None = None,
    ) -> dict:
        """Tambah definisi server MCP. Validasi minimal sesuai transport."""
        import asyncio
        import re

        from core.mcp_client import validate_mcp_env

        tid = self._tid(tenant_id)
        name = name.strip()
        if not name or transport not in ("stdio", "http"):
            return {"error": "name wajib & transport harus stdio|http"}
        if "__" in name or "@" in name or not re.match(r"^[a-z0-9][a-z0-9_-]{0,47}$", name):
            return {"error": "name server MCP harus lowercase [a-z0-9_-] tanpa '__' atau '@'"}
        if transport == "stdio":
            from core.mcp_client import MCPError, build_stdio_server_params

            if (
                not isinstance(command, list)
                or not command
                or not all(isinstance(c, str) and c.strip() and "\x00" not in c for c in command)
            ):
                return {"error": "transport stdio butuh command (list string non-kosong)"}
            try:
                build_stdio_server_params(
                    MCPServerConfig(
                        name=name,
                        transport="stdio",
                        command=command,
                        env=env or {},
                    )
                )
            except MCPError as e:
                return {"error": str(e)}
        if transport == "http" and not url.strip():
            return {"error": "transport http butuh url"}
        if transport == "http" and not url.strip().startswith(("http://", "https://")):
            return {"error": "transport http butuh url http:// atau https://"}
        if transport == "http":
            from tools.web import _ssrf_guard

            blocked = await asyncio.to_thread(_ssrf_guard, url.strip())
            if blocked:
                return {"error": f"url MCP ditolak (SSRF guard): {blocked}"}
        env_err = validate_mcp_env(env)
        if env_err:
            return {"error": env_err}
        env_value = json.dumps({})
        if env:
            try:
                env_value = encrypt_secret(json.dumps(env))
            except ValueError as e:
                return {"error": str(e)}
        try:
            await self.db.execute(
                """INSERT INTO mcp_servers (tenant_id, name, transport, command, url, env, enabled)
                   VALUES (?,?,?,?,?,?,1)""",
                (
                    tid,
                    name,
                    transport,
                    json.dumps(command or []),
                    url.strip(),
                    env_value,
                ),
            )
        except Exception as e:  # noqa: BLE001 — kemungkinan UNIQUE(tenant_id, name)
            return {"error": f"gagal menambah server (nama mungkin sudah ada): {e}"}
        return {"ok": True, "name": name}

    async def list_servers(self, tenant_id: str | None = None) -> list[dict]:
        """Daftar server MCP untuk tenant aktif (tanpa mengembalikan env mentah/ciphertext)."""
        tid = self._tid(tenant_id)
        rows = await self.db.fetchall(
            "SELECT * FROM mcp_servers "
            "WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
            "ORDER BY id DESC",
            (tid, tid),
        )
        for row in rows:
            row["has_env"] = bool(_decrypt_env_json(row.get("env")))
            row.pop("env", None)
        return rows

    async def set_enabled(
        self, server_id: int, enabled: bool, tenant_id: str | None = None
    ) -> None:
        tid = self._tid(tenant_id)
        await self.db.execute(
            "UPDATE mcp_servers SET enabled=? "
            "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (1 if enabled else 0, server_id, tid, tid),
        )

    async def delete(self, server_id: int, tenant_id: str | None = None) -> None:
        tid = self._tid(tenant_id)
        await self.db.execute(
            "DELETE FROM mcp_servers "
            "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (server_id, tid, tid),
        )

    # ── Muat tool ke registry ───────────────────────────────────────────────────

    def _config_from_row(self, row: dict) -> MCPServerConfig:
        try:
            command = json.loads(row.get("command") or "[]")
        except (json.JSONDecodeError, TypeError):
            command = []
        return MCPServerConfig(
            name=row["name"],
            transport=row["transport"],
            command=command,
            url=row.get("url") or "",
            env=_decrypt_env_json(row.get("env")),
        )

    @staticmethod
    def _clear_registered() -> None:
        """Buang semua tool MCP dari TOOL_REGISTRY (idempoten sebelum reload)."""
        for key in [k for k in TOOL_REGISTRY if k.startswith(MCP_PREFIX)]:
            del TOOL_REGISTRY[key]

    async def load_all(self) -> dict:
        """Discover & daftarkan tool dari semua server enabled secara atomik. Fail-safe per server."""
        import asyncio

        global _MCP_LOAD_LOCK
        if _MCP_LOAD_LOCK is None:
            _MCP_LOAD_LOCK = asyncio.Lock()
        async with _MCP_LOAD_LOCK:
            rows = await self.db.fetchall(
                "SELECT * FROM mcp_servers WHERE enabled=1 "
                "ORDER BY CASE WHEN tenant_id='default' OR tenant_id IS NULL THEN 0 ELSE 1 END, id"
            )
            staged: dict[str, MCPTool] = {}
            errors: list[str] = []
            for row in rows:
                cfg = self._config_from_row(row)
                try:
                    client = MCPClient(cfg)
                    specs = await client.list_tools()
                except Exception as e:  # noqa: BLE001 — server eksternal, jangan jatuhkan startup
                    errors.append(f"{cfg.name}: {e}")
                    log.warning("mcp_load_server_failed", server=cfg.name, error=str(e))
                    continue
                row_tid = str(row.get("tenant_id") or "default")
                for spec in specs:
                    tool = MCPTool(spec, client, tenant_id=row_tid)
                    reg_key = f"{tool.name}@{row_tid}" if row_tid != "default" else tool.name
                    staged[reg_key] = tool
                log.info("mcp_server_loaded", server=cfg.name, tenant=row_tid, tools=len(specs))
            self._clear_registered()
            TOOL_REGISTRY.update(staged)
            total_tools = len(staged)
        return {"servers": len(rows), "tools": total_tools, "errors": errors}

    async def discovered_tools(self, tenant_id: str | None = None) -> list[dict]:
        """Daftar tool MCP milik tenant aktif yang saat ini terdaftar (untuk UI /mcp)."""
        tid = self._tid(tenant_id)
        return [
            {"name": v.name, "schema": v.schema()}
            for k, v in sorted(TOOL_REGISTRY.items())
            if k.startswith(MCP_PREFIX) and getattr(v, "tenant_id", "default") == tid
        ]
