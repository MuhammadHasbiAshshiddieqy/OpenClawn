import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlparse

import httpcore
import httpx

from infra.config import CONFIG
from tools.base import Tool

ALLOWED_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
MAX_BODY = CONFIG.tool_max_output
ALLOWED_SCHEMES = ("http://", "https://")


def _ssrf_guard(url: str) -> str | None:
    """Tolak URL yang menunjuk ke host internal/privat (anti-SSRF, §1 keamanan).

    Mengembalikan pesan error bila diblokir, atau None bila aman. Resolusi DNS
    dilakukan di sini agar nama domain yang mengarah ke IP internal (DNS rebinding)
    ikut tertangkap — bukan hanya literal IP.
    """
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        port = parsed.port or None
    except ValueError:
        return "URL atau port tidak valid"
    if not host:
        return "URL tidak memiliki host yang valid"

    # Resolusi SEMUA alamat host; bila salah satu internal/kosong/invalid → tolak (fail-closed).
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, ValueError):
        return f"Host '{host}' tidak dapat di-resolve"

    if not infos:
        return f"Host '{host}' tidak dapat di-resolve"

    for info in infos:
        addr = info[4][0]
        if not _is_public_ip(addr):
            return (
                f"Akses ke host internal/privat ditolak (SSRF guard): {host} → {addr}. "
                "web_fetch hanya boleh menjangkau alamat publik."
            )
    return None


MAX_REDIRECTS = 5
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")


def _is_public_ip(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL:
            return False
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None:
            ip = ip.sixtofour
        elif ip.teredo is not None:
            client_ip, server_ip = ip.teredo
            return _is_public_ip(str(client_ip)) and _is_public_ip(str(server_ip))
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


class _PublicOnlyBackend(httpcore.AsyncNetworkBackend):
    """Network backend httpcore yang me-resolve host, menolak bila ADA alamat
    non-publik, lalu connect ke IP yang SUDAH divalidasi itu.

    Audit 2026-09-25: `_ssrf_guard` me-resolve DNS, lalu httpx me-resolve LAGI
    saat connect — domain dengan TTL 0 bisa menjawab IP publik untuk guard lalu
    169.254.169.254 untuk koneksi (DNS rebinding). Validasi di titik connect
    menutup celah waktu itu; TLS tetap memakai hostname asli (SNI + verifikasi
    sertifikat dilakukan httpcore setelah connect_tcp)."""

    def __init__(self) -> None:
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        loop = asyncio.get_running_loop()
        try:
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise httpcore.ConnectError(f"Host '{host}' tidak dapat di-resolve") from e
        addrs = [info[4][0] for info in infos]
        if not addrs or not all(_is_public_ip(a) for a in addrs):
            raise httpcore.ConnectError(
                f"Akses ke host internal/privat ditolak (SSRF guard saat connect): {host}"
            )
        return await self._inner.connect_tcp(
            addrs[0],
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError("unix socket tidak diizinkan untuk tool web")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


_PROXY_ENV = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _outbound_client(timeout: float = 30, *, follow_redirects: bool = False) -> httpx.AsyncClient:
    """Client httpx untuk tool web dengan validasi IP di titik connect.

    Bila operator memakai proxy keluar (env *_PROXY), koneksi TCP menuju proxy
    (biasanya IP privat) — pinning dilewati dan resolusi tujuan jadi tanggung
    jawab proxy; `_ssrf_guard` di depan tetap berlaku."""
    if any(os.environ.get(k) for k in _PROXY_ENV):
        return httpx.AsyncClient(timeout=timeout, follow_redirects=follow_redirects)
    transport = httpx.AsyncHTTPTransport()
    # httpx 0.28 tak mengekspos parameter network_backend; atribut pool ini
    # dikunci versinya di uv.lock dan dijaga test (tests/test_tools.py).
    transport._pool._network_backend = _PublicOnlyBackend()
    return httpx.AsyncClient(
        timeout=timeout, transport=transport, follow_redirects=follow_redirects
    )


# Audit 2026-09-25 (#3): credential milik APLIKASI sendiri tak boleh dikirim ke
# host eksternal lewat header `vault:KEY` — sebelumnya KEY apa pun di environment
# bisa di-resolve (termasuk OPENCLAWN_ENCRYPTION_KEY / OPENCLAWN_AUTH_TOKEN /
# API key LLM), jadi satu approval (atau NOL approval di trust mode) cukup untuk
# mengirimnya ke server penyerang. Semua `OPENCLAWN_*` ikut ditolak.
_APP_SECRET_KEYS = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
        "TAVILY_API_KEY",
        "DATABASE_URL",
        "PGPASSWORD",
        "POSTGRES_PASSWORD",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "GOOGLE_APPLICATION_CREDENTIALS",
    }
)
_BLOCKED_VAULT_PREFIXES = ("OPENCLAWN_", "AWS_", "PG", "POSTGRES_")


def vault_key_allowed(key: str) -> bool:
    """True bila `key` boleh di-resolve dari Vault untuk http_request."""
    norm = (key or "").strip().upper()
    if not norm:
        return False
    if any(norm.startswith(p) for p in _BLOCKED_VAULT_PREFIXES) or norm in _APP_SECRET_KEYS:
        return False
    if CONFIG.http_vault_allowed_keys:
        allowed_norm = {k.strip().upper() for k in CONFIG.http_vault_allowed_keys}
        return norm in allowed_norm
    return True


def uses_vault_credential(tool_input: dict) -> bool:
    """True bila input http_request menyuntik credential Vault ke header — dipakai
    AgentLoop agar trust mode TIDAK bisa melewati approval untuk request ini."""
    headers = tool_input.get("headers")
    if not isinstance(headers, dict):
        return False
    return any(isinstance(v, str) and v.startswith("vault:") for v in headers.values())


class SSRFBlockedRedirect(Exception):
    """Redirect chain mengarah ke host internal/privat — diblokir SEBELUM diikuti."""


def _url_origin(url: str) -> tuple[str, str, int | None]:
    try:
        p = urlparse(url)
        scheme = p.scheme.lower()
        host = (p.hostname or "").lower()
        port = p.port or (443 if scheme == "https" else (80 if scheme == "http" else None))
        return (scheme, host, port)
    except ValueError:
        return ("", "", None)


async def _stream_capped(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    max_chars: int,
    *,
    sensitive_headers: set[str] | None = None,
    **kwargs,
) -> tuple[int, str, bool]:
    """Stream response, berhenti begitu `max_chars` tercapai.

    Mengikuti redirect secara manual sambil re-validasi SSRF guard tiap hop,
    menghapus kredensial/header sensitif saat lintas origin, dan mengubah
    301/302/303 non-GET/HEAD ke GET tanpa body.
    """
    current_url = url
    current_method = method
    req_kwargs = dict(kwargs)
    if "headers" in req_kwargs and isinstance(req_kwargs["headers"], dict):
        req_kwargs["headers"] = dict(req_kwargs["headers"])
    strip_names = {"authorization", "proxy-authorization", "cookie"}
    if sensitive_headers:
        strip_names |= {h.lower() for h in sensitive_headers}

    for _ in range(MAX_REDIRECTS + 1):
        async with client.stream(current_method, current_url, **req_kwargs) as resp:
            if resp.is_redirect and resp.headers.get("location"):
                next_url = str(httpx.URL(current_url).join(resp.headers["location"]))
                blocked = await asyncio.to_thread(_ssrf_guard, next_url)
                if blocked:
                    raise SSRFBlockedRedirect(
                        f"Redirect ke host internal/privat diblokir (SSRF guard): {blocked}"
                    )
                if _url_origin(next_url) != _url_origin(current_url):
                    if isinstance(req_kwargs.get("headers"), dict):
                        req_kwargs["headers"] = {
                            k: v
                            for k, v in req_kwargs["headers"].items()
                            if k.lower() not in strip_names
                        }
                if resp.status_code in (301, 302, 303) and current_method.upper() not in (
                    "GET",
                    "HEAD",
                ):
                    current_method = "GET"
                    for body_key in ("json", "content", "data"):
                        req_kwargs.pop(body_key, None)
                    if isinstance(req_kwargs.get("headers"), dict):
                        req_kwargs["headers"] = {
                            k: v
                            for k, v in req_kwargs["headers"].items()
                            if k.lower() not in ("content-length", "content-type")
                        }
                current_url = next_url
                continue
            parts: list[str] = []
            total = 0
            async for chunk in resp.aiter_text():
                parts.append(chunk)
                total += len(chunk)
                if total > max_chars:
                    break
            text = "".join(parts)
            truncated = len(text) > max_chars
            return resp.status_code, text[:max_chars], truncated
    raise SSRFBlockedRedirect(f"Terlalu banyak redirect (maksimum {MAX_REDIRECTS})")


class WebFetchTool(Tool):
    name = "web_fetch"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        url = (input_data.get("url") or "").strip()
        if not url:
            return {"error": "url wajib diisi"}
        if not url.startswith(ALLOWED_SCHEMES):
            return {"error": "url harus diawali http:// atau https://"}
        # Anti-SSRF SEBELUM request keluar (§1 keamanan dulu).
        # Resolusi DNS di thread — getaddrinfo sinkron memblokir event loop.
        blocked = await asyncio.to_thread(_ssrf_guard, url)
        if blocked:
            return {"error": blocked}
        try:
            async with _outbound_client() as client:
                # Truncation seragam via tool_max_output (token-first §1.4), bukan
                # angka hardcoded. Jaring akhir di AgentLoop tetap berlaku.
                status, content, truncated = await _stream_capped(client, "GET", url, MAX_BODY)
                return {"status": status, "content": content, "truncated": truncated}
        except SSRFBlockedRedirect as e:
            return {"error": str(e)}
        except httpx.HTTPError as e:
            return {"error": str(e)}

    def schema(self) -> dict:
        return {
            "name": "web_fetch",
            "description": "Ambil konten mentah dari satu URL publik (GET). Untuk mencari di web pakai web_search.",
            "input_schema": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        }


class WebSearchTool(Tool):
    """Cari di web via Tavily API. API key diambil dari Vault, tak pernah ke prompt."""

    name = "web_search"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        query = (input_data.get("query") or "").strip()
        if not query:
            return {"error": "query wajib diisi"}
        try:
            # Vault: kredensial hanya diinjeksi saat outbound, tak pernah masuk context (§1.2).
            api_key = await vault.get("TAVILY_API_KEY")
        except ValueError:
            return {
                "error": (
                    "web_search butuh TAVILY_API_KEY di environment. "
                    "Dapatkan gratis di https://tavily.com lalu set di .env."
                )
            }
        try:
            max_results = max(1, min(20, int(input_data.get("max_results") or 5)))
        except (ValueError, TypeError):
            max_results = 5
        try:
            async with _outbound_client() as client:
                resp = await client.post(
                    "https://api.tavily.com/search",
                    json={
                        "api_key": api_key,
                        "query": query,
                        "max_results": max_results,
                    },
                )
                resp.raise_for_status()
                data = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            return {"error": f"Pencarian gagal: {e}"}
        if not isinstance(data, dict):
            return {"error": "Pencarian gagal: respons upstream bukan JSON object"}

        results = [
            {
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "snippet": r.get("content", "")[:500],
            }
            for r in data.get("results", [])
        ]
        return {"query": query, "results": results, "answer": data.get("answer", "")}

    def schema(self) -> dict:
        return {
            "name": "web_search",
            "description": (
                "Cari informasi di web (mengembalikan judul, URL, cuplikan). "
                "Pakai ini untuk pertanyaan faktual/terkini, lalu web_fetch untuk membaca URL hasilnya."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer", "description": "Jumlah hasil (default 5)."},
                },
                "required": ["query"],
            },
        }


class HttpRequestTool(Tool):
    """HTTP request generik ke API eksternal. Destruktif (bisa POST/DELETE) → approval."""

    name = "http_request"
    requires_approval = True

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        url = (input_data.get("url") or "").strip()
        method = (input_data.get("method") or "GET").upper()
        headers = input_data.get("headers") or {}
        body = input_data.get("body")
        if not url:
            return {"error": "url wajib diisi"}
        if not url.startswith(ALLOWED_SCHEMES):
            return {"error": "url harus diawali http:// atau https://"}
        if method not in ALLOWED_METHODS:
            return {"error": f"method tidak didukung: {method}"}
        if not isinstance(headers, dict):
            return {"error": "headers harus berupa object key-value"}
        # Anti-SSRF: walau http_request butuh approval, internal host tetap diblokir
        # agar approval bukan satu-satunya penghalang ke service internal (§1).
        # Resolusi DNS di thread — getaddrinfo sinkron memblokir event loop.
        blocked = await asyncio.to_thread(_ssrf_guard, url)
        if blocked:
            return {"error": blocked}

        # Header yang menyebut kredensial diambil dari Vault, bukan dari prompt model.
        # Konvensi: nilai header berbentuk "vault:NAMA_KEY" akan di-resolve di sini.
        try:
            resolved_headers = {}
            sensitive_headers: set[str] = set()
            for k, v in headers.items():
                if isinstance(v, str) and v.startswith("vault:"):
                    key = v[len("vault:") :].strip().upper()
                    if not vault_key_allowed(key):
                        return {
                            "error": (
                                f"Kredensial vault '{key}' tidak boleh dipakai http_request "
                                "(credential internal aplikasi atau di luar "
                                "OPENCLAWN_HTTP_VAULT_KEYS)."
                            )
                        }
                    role = input_data.get("_role")
                    try:
                        resolved_headers[k] = await vault.get(key, role=role)
                    except TypeError:
                        resolved_headers[k] = await vault.get(key)
                    sensitive_headers.add(str(k))
                else:
                    resolved_headers[k] = v
        except ValueError as e:
            return {"error": f"Kredensial vault tidak ditemukan: {e}"}

        try:
            async with _outbound_client() as client:
                kwargs: dict = {"headers": resolved_headers}
                if body is not None:
                    if isinstance(body, (dict, list)):
                        kwargs["json"] = body
                    else:
                        kwargs["content"] = str(body)
                status, text, truncated = await _stream_capped(
                    client,
                    method,
                    url,
                    MAX_BODY,
                    sensitive_headers=sensitive_headers,
                    **kwargs,
                )
            return {"status": status, "body": text, "truncated": truncated}
        except SSRFBlockedRedirect as e:
            return {"error": str(e)}
        except httpx.HTTPError as e:
            return {"error": str(e)}

    def schema(self) -> dict:
        return {
            "name": "http_request",
            "description": (
                "Panggil HTTP API eksternal (GET/POST/PUT/PATCH/DELETE) dengan header & body. "
                "Untuk kredensial, set nilai header ke 'vault:NAMA_KEY' agar diambil aman dari Vault "
                "(jangan tulis API key langsung). SELALU butuh persetujuan user."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string"},
                    "method": {
                        "type": "string",
                        "description": "GET (default)/POST/PUT/PATCH/DELETE",
                    },
                    "headers": {
                        "type": "object",
                        "description": "Header opsional. Nilai 'vault:KEY' di-resolve dari Vault.",
                    },
                    "body": {"description": "Body request (object→JSON, atau string)."},
                },
                "required": ["url"],
            },
        }
