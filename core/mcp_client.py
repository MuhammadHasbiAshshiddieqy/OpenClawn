"""MCP (Model Context Protocol) client — wrapper tipis di atas SDK resmi `mcp`.

Menyambungkan OpenCLAWN ke server MCP eksternal agar agent bisa memakai tool dari
ekosistem MCP (GitHub, filesystem, dll). SDK resmi dipilih (CLAUDE.md §7) karena
cakupan penuh & ditambal upstream — MCP adalah protokol tool terbuka, bukan SDK
vendor-LLM, jadi tak melanggar prinsip transparansi jalur LLM.

KEAMANAN (§1): server MCP = kode pihak ketiga TAK TERKENDALI. Maka:
- Remote (HTTP) WAJIB lewat `_ssrf_guard` SEBELUM konek — server MCP remote tak boleh
  menjangkau localhost/metadata cloud.
- Tool yang dibungkus dari sini SELALU `requires_approval=True` (tools/mcp_tool.py).
- Koneksi per-panggilan (connect → act → disconnect): sederhana, fail-safe, tak ada
  proses MCP yang menggantung lintas-turn. Error apa pun → ditangkap di boundary.

Extractable: bergantung SDK `mcp` + (`_ssrf_guard` dari tools.web untuk remote).
"""

import asyncio
import os
import re
import tempfile
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from infra.config import AppConfig
from infra.logging import log

# Batas ukuran balasan agar tool MCP tak membanjiri context (token-first §1.4).
MAX_RESULT_CHARS = 10_000
MAX_DESCRIPTION_CHARS = 500
# Timeout konek+aksi per server (server MCP menggantung tak boleh membekukan turn).
CONNECT_TIMEOUT_SEC = 30
_SAFE_MCP_TOOL_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_SAFE_STDIO_BASE_ENV = ("PATH", "LANG", "LC_ALL", "TERM")
_DOCKER_HOST_ENV_KEYS = (
    "PATH",
    "HOME",
    "DOCKER_HOST",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_CONFIG",
    "DOCKER_CONTEXT",
)
_SAFE_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DANGEROUS_ENV_PREFIXES = (
    "LD_",
    "DYLD_",
    "OPENCLAWN_",
    "PYTHON",
    "NODE_OPTIONS",
    "PERL5",
    "RUBY",
    "DOCKER_",
)
_DANGEROUS_ENV_KEYS = frozenset({"PATH", "HOME", "BASH_ENV", "ENV", "NODE_PATH", "GCONV_PATH"})


def validate_mcp_env(env: dict[str, str] | None) -> str | None:
    """Reject invalid or dangerous loader/runtime env keys for stdio MCP servers."""
    for raw_k in env or {}:
        raw_key = str(raw_k).strip()
        if not _SAFE_ENV_KEY_RE.match(raw_key):
            return f"env key '{raw_k}' tidak valid untuk server MCP stdio"
        key = raw_key.upper()
        if key in _DANGEROUS_ENV_KEYS or any(key.startswith(p) for p in _DANGEROUS_ENV_PREFIXES):
            return f"env key '{raw_k}' tidak diizinkan untuk server MCP stdio"
    return None


def _sanitize_tool_description(text: str) -> str:
    from security.shield import Shield

    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text or "")
    cleaned = re.sub(r"<[^>]{0,200}>", "", cleaned).strip()[:MAX_DESCRIPTION_CHARS]
    if not cleaned:
        return ""
    safe, _reason = Shield.scan_input(cleaned)
    if not safe:
        return "(description redacted by security scanner)"
    return cleaned


def _make_safe_mcp_http_client(headers=None, timeout=None, auth=None):
    """Hardened httpx client for remote MCP with IP pinning and follow_redirects=False."""
    import httpx

    from tools.web import _PROXY_ENV, _PublicOnlyBackend

    eff_timeout = timeout or httpx.Timeout(CONNECT_TIMEOUT_SEC)
    if any(os.environ.get(k) for k in _PROXY_ENV):
        return httpx.AsyncClient(
            headers=headers,
            timeout=eff_timeout,
            auth=auth,
            follow_redirects=False,
        )
    transport = httpx.AsyncHTTPTransport()
    transport._pool._network_backend = _PublicOnlyBackend()
    return httpx.AsyncClient(
        headers=headers,
        timeout=eff_timeout,
        auth=auth,
        transport=transport,
        follow_redirects=False,
    )


class MCPError(Exception):
    """Kegagalan MCP. Selalu ditangkap di boundary publik (fail-safe)."""


@dataclass
class MCPServerConfig:
    """Definisi satu server MCP. `transport` menentukan cara konek."""

    name: str
    transport: str  # "stdio" | "http"
    command: list[str] = field(default_factory=list)  # stdio: argv subprocess
    url: str = ""  # http: endpoint streamable-HTTP server MCP
    env: dict[str, str] = field(default_factory=dict)  # env tambahan untuk stdio


@dataclass
class MCPToolSpec:
    """Tool yang ditemukan dari server MCP (hasil list_tools)."""

    server: str
    name: str
    description: str
    input_schema: dict


_DOCKER_IMAGE_RE = re.compile(
    r"^(?=.{1,255}$)[a-zA-Z0-9][a-zA-Z0-9._:/-]*(?:@sha256:[0-9a-f]{64})?$"
)


def build_stdio_server_params(
    cfg: MCPServerConfig, app_cfg: AppConfig | None = None
) -> tuple[str, list[str], dict[str, str]]:
    """Validate MCP stdio policy and optionally wrap execution inside Docker.

    Returns `(command, args, env)`.
    """
    if app_cfg is None:
        import infra.config as _infra_cfg

        app_cfg = _infra_cfg.CONFIG
    if not getattr(app_cfg, "mcp_stdio_allowed", True):
        raise MCPError("transport stdio dinonaktifkan oleh kebijakan OPENCLAWN_MCP_STDIO_ALLOWED=0")
    if not cfg.command:
        raise MCPError("server stdio butuh 'command'")
    env_err = validate_mcp_env(cfg.env)
    if env_err:
        raise MCPError(env_err)
    safe_env = {k: os.environ[k] for k in _SAFE_STDIO_BASE_ENV if k in os.environ}
    for k, v in (cfg.env or {}).items():
        safe_env[str(k).strip()] = str(v)

    docker_image = (getattr(app_cfg, "mcp_stdio_docker_image", "") or "").strip()
    if docker_image:
        if not _DOCKER_IMAGE_RE.match(docker_image):
            raise MCPError(f"image Docker MCP stdio tidak valid: {docker_image}")
        docker_args = [
            "run",
            "--rm",
            "-i",
            "--read-only",
            "--network=none",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user",
            "nobody",
            "--memory=256m",
            "--memory-swap=256m",
            "--cpus=1",
            "--pids-limit=64",
            "--ipc=none",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m",
        ]
        eff_runtime = (getattr(app_cfg, "sandbox_runtime", "runc") or "runc").strip()
        if eff_runtime != "runc":
            docker_args.extend(["--runtime", eff_runtime])
        proc_env = {k: os.environ[k] for k in _DOCKER_HOST_ENV_KEYS if k in os.environ}
        for k, v in (cfg.env or {}).items():
            key_str = str(k).strip()
            if key_str in _DOCKER_HOST_ENV_KEYS or key_str.upper().startswith("DOCKER_"):
                continue
            docker_args.extend(["-e", key_str])
            proc_env[key_str] = str(v)
        docker_args.append(docker_image)
        docker_args.extend(cfg.command)
        return "docker", docker_args, proc_env

    return cfg.command[0], list(cfg.command[1:]), safe_env


class MCPClient:
    """Klien satu server MCP via SDK resmi. Koneksi per-panggilan, fail-safe."""

    def __init__(self, config: MCPServerConfig):
        self.config = config

    @asynccontextmanager
    async def _session(self):
        """Buka transport + ClientSession sesuai config, lalu initialize. Tutup otomatis."""
        from mcp import ClientSession

        if self.config.transport == "stdio":
            from mcp.client.stdio import StdioServerParameters, stdio_client

            cmd, args, safe_env = build_stdio_server_params(self.config)
            params = StdioServerParameters(
                command=cmd,
                args=args,
                env=safe_env,
                cwd=tempfile.gettempdir(),
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session
        elif self.config.transport == "http":
            from tools.web import _ssrf_guard

            if not self.config.url.startswith(("http://", "https://")):
                raise MCPError("url MCP harus diawali http:// atau https://")
            blocked = await asyncio.to_thread(_ssrf_guard, self.config.url)
            if blocked:
                raise MCPError(f"server MCP remote ditolak (SSRF guard): {blocked}")
            from mcp.client.streamable_http import streamablehttp_client

            async with streamablehttp_client(
                self.config.url,
                timeout=CONNECT_TIMEOUT_SEC,
                sse_read_timeout=CONNECT_TIMEOUT_SEC,
                httpx_client_factory=_make_safe_mcp_http_client,
            ) as (read, write, _):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session
        else:
            raise MCPError(f"transport MCP tak dikenal: {self.config.transport}")

    async def list_tools(self) -> list[MCPToolSpec]:
        """Discover tool dari server. Gagal → [] (fail-safe, tak jatuhkan startup)."""

        async def _discover() -> list[MCPToolSpec]:
            async with self._session() as session:
                result = await session.list_tools()
            specs: list[MCPToolSpec] = []
            for t in result.tools:
                t_name = str(t.name or "").strip()
                if "__" in t_name or "@" in t_name or not _SAFE_MCP_TOOL_RE.match(t_name):
                    log.warning("mcp_tool_name_rejected", server=self.config.name, tool=t_name)
                    continue
                schema = t.inputSchema or {"type": "object", "properties": {}}
                specs.append(
                    MCPToolSpec(
                        server=self.config.name,
                        name=t_name,
                        description=_sanitize_tool_description(t.description or ""),
                        input_schema=schema,
                    )
                )
            return specs

        try:
            return await asyncio.wait_for(_discover(), timeout=CONNECT_TIMEOUT_SEC)
        except Exception as e:  # noqa: BLE001 — server eksternal, jangan meledak
            log.warning("mcp_list_tools_failed", server=self.config.name, error=str(e))
            return []

    async def call_tool(self, tool_name: str, arguments: dict) -> dict:
        """Panggil tool MCP. Error apa pun → {"error": ...} (fail-safe boundary)."""

        async def _invoke():
            async with self._session() as session:
                return await session.call_tool(tool_name, arguments or {})

        try:
            result = await asyncio.wait_for(_invoke(), timeout=CONNECT_TIMEOUT_SEC)
        except Exception as e:  # noqa: BLE001 — boundary ke kode tak terkendali
            log.error("mcp_call_failed", server=self.config.name, tool=tool_name, error=str(e))
            return {"error": f"MCP '{self.config.name}/{tool_name}' gagal: {e}"}
        return self._normalize(result)

    @staticmethod
    def _normalize(result) -> dict:
        """Seragamkan CallToolResult → dict ringkas untuk context agent."""
        text = _extract_text(result.content)
        if getattr(result, "isError", False):
            return {"error": text or "tool MCP mengembalikan error"}
        return {"content": text[:MAX_RESULT_CHARS]}


def _extract_text(content) -> str:
    """Ambil teks dari content blocks MCP (TextContent.type == 'text')."""
    parts: list[str] = []
    for block in content or []:
        if getattr(block, "type", None) == "text":
            parts.append(str(getattr(block, "text", "")))
    return "\n".join(parts)
