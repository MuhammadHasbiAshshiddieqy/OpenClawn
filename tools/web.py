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

    Model agent bisa diminta/dimanipulasi memfetch service internal yang tak boleh
    diakses dari luar: Ollama (`localhost:11434`), endpoint metadata cloud
    (`169.254.169.254`), atau jaringan privat RFC1918. Karena `web_fetch` tidak
    butuh approval, guard ini adalah satu-satunya penghalang.

    Mengembalikan pesan error bila diblokir, atau None bila aman. Resolusi DNS
    dilakukan di sini agar nama domain yang mengarah ke IP internal (DNS rebinding)
    ikut tertangkap — bukan hanya literal IP.
    """
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        return "URL tidak memiliki host yang valid"

    # Resolusi SEMUA alamat host; bila salah satu internal → tolak (konservatif).
    try:
        infos = socket.getaddrinfo(host, parsed.port or None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return f"Host '{host}' tidak dapat di-resolve"

    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        # is_global False menangkup loopback, private (RFC1918), link-local
        # (termasuk 169.254.169.254 metadata cloud), reserved, dan multicast.
        if not ip.is_global:
            return (
                f"Akses ke host internal/privat ditolak (SSRF guard): {host} → {addr}. "
                "web_fetch hanya boleh menjangkau alamat publik."
            )
    return None


MAX_REDIRECTS = 5


def _is_public_ip(addr: str) -> bool:
    ip = ipaddress.ip_address(addr)
    # IPv4-mapped IPv6 (::ffff:127.0.0.1) dinilai sebagai IPv4 aslinya.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global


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


def _outbound_client() -> httpx.AsyncClient:
    """Client httpx untuk tool web dengan validasi IP di titik connect.

    Bila operator memakai proxy keluar (env *_PROXY), koneksi TCP menuju proxy
    (biasanya IP privat) — pinning dilewati dan resolusi tujuan jadi tanggung
    jawab proxy; `_ssrf_guard` di depan tetap berlaku."""
    if any(os.environ.get(k) for k in _PROXY_ENV):
        return httpx.AsyncClient(timeout=30)
    transport = httpx.AsyncHTTPTransport()
    # httpx 0.28 tak mengekspos parameter network_backend; atribut pool ini
    # dikunci versinya di uv.lock dan dijaga test (tests/test_tools.py).
    transport._pool._network_backend = _PublicOnlyBackend()
    return httpx.AsyncClient(timeout=30, transport=transport)


# Audit 2026-09-25 (#3): credential milik APLIKASI sendiri tak boleh dikirim ke
# host eksternal lewat header `vault:KEY` — sebelumnya KEY apa pun di environment
# bisa di-resolve (termasuk OPENCLAWN_ENCRYPTION_KEY / OPENCLAWN_AUTH_TOKEN /
# API key LLM), jadi satu approval (atau NOL approval di trust mode) cukup untuk
# mengirimnya ke server penyerang. Semua `OPENCLAWN_*` ikut ditolak.
_APP_SECRET_KEYS = frozenset({"ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "TAVILY_API_KEY"})


def vault_key_allowed(key: str) -> bool:
    """True bila `key` boleh di-resolve dari Vault untuk http_request."""
    if key.startswith("OPENCLAWN_") or key in _APP_SECRET_KEYS:
        return False
    if CONFIG.http_vault_allowed_keys:
        return key in CONFIG.http_vault_allowed_keys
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


async def _stream_capped(
    client: httpx.AsyncClient, method: str, url: str, max_chars: int, **kwargs
) -> tuple[int, str, bool]:
    """Stream response, berhenti begitu `max_chars` tercapai — TIDAK menunggu
    seluruh body masuk memori dulu.

    Audit produksi 2026-07-30: sebelumnya `resp.text[:MAX_BODY]` memotong
    SETELAH seluruh body sudah dibaca via `client.get()`/`client.request()` —
    host yang mengirim body multi-GB (termasuk yang attacker-controlled,
    web_fetch tidak butuh approval) tetap membebani memori proses penuh
    sebelum dipotong. Berhenti membaca lebih awal via `client.stream()` +
    `aiter_text()` menutup ini tanpa dependency baru.

    Audit produksi 2026-09-15: `client` HARUS dibuat dengan `follow_redirects`
    default (`False`) — redirect diikuti MANUAL di sini, tiap hop `Location`
    di-re-validasi lewat `_ssrf_guard` SEBELUM diikuti. Sebelumnya
    `follow_redirects=True` membuat guard hanya berlaku untuk URL AWAL: server
    publik (atau yang disusupi) yang membalas 3xx ke host internal
    (169.254.169.254, `localhost`, dst) lolos sepenuhnya karena httpx
    mengikutinya sendiri tanpa validasi ulang — persis celah yang guard ini
    ada untuk mencegah. Dibatasi `MAX_REDIRECTS` agar rantai redirect panjang/
    melingkar tak menggantung permintaan.
    """
    current_url = url
    for _ in range(MAX_REDIRECTS + 1):
        async with client.stream(method, current_url, **kwargs) as resp:
            if resp.is_redirect and resp.headers.get("location"):
                next_url = str(httpx.URL(current_url).join(resp.headers["location"]))
                blocked = await asyncio.to_thread(_ssrf_guard, next_url)
                if blocked:
                    raise SSRFBlockedRedirect(
                        f"Redirect ke host internal/privat diblokir (SSRF guard): {blocked}"
                    )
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
        except httpx.HTTPError as e:
            return {"error": f"Pencarian gagal: {e}"}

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
            for k, v in headers.items():
                if isinstance(v, str) and v.startswith("vault:"):
                    key = v[len("vault:") :]
                    if not vault_key_allowed(key):
                        return {
                            "error": (
                                f"Kredensial vault '{key}' tidak boleh dipakai http_request "
                                "(credential internal aplikasi atau di luar "
                                "OPENCLAWN_HTTP_VAULT_KEYS)."
                            )
                        }
                    resolved_headers[k] = await vault.get(key)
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
                    client, method, url, MAX_BODY, **kwargs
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
