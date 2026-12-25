"""Registry model & provider kustom (disimpan di `app_settings`, tanpa dependency baru).

Menggabungkan `KNOWN_MODELS` bawaan dengan model tambahan dari UI (Ollama hasil sync,
Gemini, Anthropic, OpenAI, maupun endpoint OpenAI-compatible seperti LM Studio / vLLM /
OpenRouter / Groq).
"""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from urllib.parse import urlparse

import httpx

from core.llm_client import get_shared_http_client
from infra.database import DatabaseManager
from infra.settings import KNOWN_MODELS, SettingsStore

CUSTOM_MODELS_KEY = "custom_models"
SUPPORTED_PROVIDERS = ("ollama", "gemini", "anthropic", "openai", "openai_compat")
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/@-]{1,120}$")
_VAULT_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


_BLOCKED_METADATA_HOSTS = frozenset(
    {
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",
        "metadata.google.internal",
        "fd00:ec2::254",
    }
)
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL_USE = ipaddress.ip_network("64:ff9b:1::/48")
_IPV4_COMPAT_V6 = ipaddress.ip_network("::/96")
_IPV4_TRANSLATED_V6 = ipaddress.ip_network("::ffff:0:0:0/96")


def _check_ip_allowed(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_private: bool = True
) -> None:
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL_USE:
            raise ValueError("base_url tidak boleh menunjuk ke alamat link-local/metadata/NAT64")
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if ip in _IPV4_COMPAT_V6 and ip != ipaddress.IPv6Address("::1"):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip in _IPV4_TRANSLATED_V6:
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    for cand in candidates:
        if (
            str(cand) in _BLOCKED_METADATA_HOSTS
            or cand.is_link_local
            or cand.is_multicast
            or cand.is_unspecified
        ):
            raise ValueError("base_url tidak boleh menunjuk ke alamat link-local/metadata/NAT64")
        if not allow_private and (cand.is_private or cand.is_loopback or cand.is_reserved):
            raise ValueError(
                "base_url untuk tenant non-default tidak boleh menunjuk ke alamat private/loopback"
            )


_BLOCKED_INTERNAL_HOSTS = frozenset({"localhost", "host.docker.internal", "ip6-localhost"})


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    clean = host.split("%", 1)[0]
    try:
        return ipaddress.ip_address(clean)
    except ValueError:
        pass
    try:
        packed = socket.inet_aton(clean)
        return ipaddress.IPv4Address(packed)
    except OSError:
        return None


def _idna_ascii_host(raw_host: str) -> str:
    """Normalize Unicode/IDNA host (incl. U+3002/U+FF0E/U+FF61 dots) to ASCII."""
    lower = (raw_host or "").strip().lower()
    if ":" in lower:  # IPv6 literal (with optional %zone)
        return lower.rstrip(".")
    try:
        ascii_host = lower.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("base_url memiliki hostname IDNA tidak valid") from exc
    return ascii_host.rstrip(".")


def _canonicalize_url_host(url: str, ascii_host: str) -> str:
    """Return URL with non-IPv6 hostname replaced by its IDNA-normalized ASCII form."""
    parsed = urlparse(url)
    raw_host = parsed.hostname or ""
    if ":" in raw_host or raw_host.lower() == ascii_host:
        return url
    try:
        norm = str(httpx.URL(url)).rstrip("/")
        return norm
    except httpx.InvalidURL as exc:
        raise ValueError("base_url tidak valid") from exc


def _normalize_base_url(raw: str, *, allow_private: bool = True) -> str:
    url = (raw or "").strip().rstrip("/")
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("base_url atau port tidak valid") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("base_url harus diawali http:// atau https:// dan punya host valid")
    host = _idna_ascii_host(parsed.hostname)
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("base_url tidak boleh menunjuk ke endpoint metadata cloud")
    if not allow_private and (host in _BLOCKED_INTERNAL_HOSTS or host.endswith(".localhost")):
        raise ValueError(
            "base_url untuk tenant non-default tidak boleh menunjuk ke localhost/host internal"
        )
    ip = _parse_ip_literal(host)
    if ip is not None:
        _check_ip_allowed(ip, allow_private=allow_private)
    normalized = _canonicalize_url_host(url, host)
    try:
        httpx_host = _idna_ascii_host(httpx.URL(normalized).host)
    except httpx.InvalidURL as exc:
        raise ValueError("base_url tidak valid") from exc
    if httpx_host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("base_url tidak boleh menunjuk ke endpoint metadata cloud")
    if not allow_private and (
        httpx_host in _BLOCKED_INTERNAL_HOSTS or httpx_host.endswith(".localhost")
    ):
        raise ValueError(
            "base_url untuk tenant non-default tidak boleh menunjuk ke localhost/host internal"
        )
    h_ip = _parse_ip_literal(httpx_host)
    if h_ip is not None:
        _check_ip_allowed(h_ip, allow_private=allow_private)
    return normalized


def validate_base_url_dns(url: str, *, allow_private: bool = True) -> None:
    """Resolve hostname at call time and reject disallowed IPs (fail-closed on DNS errors)."""
    parsed = urlparse((url or "").strip())
    raw_host = parsed.hostname or ""
    if not raw_host:
        return
    host = _idna_ascii_host(raw_host)
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError("base_url tidak boleh menunjuk ke endpoint metadata cloud")
    if not allow_private and (host in _BLOCKED_INTERNAL_HOSTS or host.endswith(".localhost")):
        raise ValueError(
            "base_url untuk tenant non-default tidak boleh menunjuk ke localhost/host internal"
        )
    ip = _parse_ip_literal(host)
    if ip is not None:
        _check_ip_allowed(ip, allow_private=allow_private)
        return
    try:
        infos = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"Hostname base_url '{host}' tidak dapat di-resolve") from exc
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        resolved = _parse_ip_literal(raw_ip)
        if resolved is not None:
            _check_ip_allowed(resolved, allow_private=allow_private)


class ModelRegistry:
    """CRUD model kustom + sinkronisasi otomatis model Ollama lokal."""

    def __init__(self, db: DatabaseManager):
        self.db = db

    async def list_custom(self) -> list[dict]:
        raw_val = await SettingsStore(self.db).get(CUSTOM_MODELS_KEY)
        if not raw_val:
            return []
        try:
            data = json.loads(raw_val)
        except (json.JSONDecodeError, TypeError):
            return []
        if not isinstance(data, list):
            return []
        out: list[dict] = []
        for item in data:
            if isinstance(item, dict) and item.get("provider") and item.get("model"):
                out.append(
                    {
                        "provider": str(item["provider"]),
                        "model": str(item["model"]),
                        "label": str(item.get("label") or f"{item['model']} ({item['provider']})"),
                        "base_url": str(item.get("base_url") or ""),
                        "api_key_vault": str(item.get("api_key_vault") or ""),
                    }
                )
        return out

    async def _save_custom(self, items: list[dict]) -> None:
        await SettingsStore(self.db).set(CUSTOM_MODELS_KEY, json.dumps(items))

    async def all_models(self) -> list[tuple[str, str, str]]:
        """Gabungan KNOWN_MODELS + model kustom (dedup berdasarkan `(provider, model)`)."""
        merged: list[tuple[str, str, str]] = []
        seen: set[tuple[str, str]] = set()
        for prov, model, label in KNOWN_MODELS:
            if (prov, model) not in seen:
                seen.add((prov, model))
                merged.append((prov, model, label))
        for item in await self.list_custom():
            key = (item["provider"], item["model"])
            if key not in seen:
                seen.add(key)
                merged.append((item["provider"], item["model"], item["label"]))
        return merged

    async def get_spec(self, provider: str, model: str) -> dict | None:
        for item in await self.list_custom():
            if item["provider"] == provider and item["model"] == model:
                return item
        return None

    async def add_model(
        self,
        provider: str,
        model: str,
        label: str = "",
        base_url: str = "",
        api_key_vault: str = "",
        *,
        allow_private: bool = True,
    ) -> dict:
        import asyncio

        prov = (provider or "").strip().lower()
        mdl = (model or "").strip()
        if prov not in SUPPORTED_PROVIDERS:
            raise ValueError(f"Provider tidak didukung: '{prov}'")
        if not _MODEL_NAME_RE.match(mdl):
            raise ValueError("Nama model tidak valid (spasi/karakter terlarang)")
        norm_url = _normalize_base_url(base_url, allow_private=allow_private)
        if norm_url and not allow_private:
            await asyncio.to_thread(validate_base_url_dns, norm_url, allow_private=False)
        if prov == "openai_compat" and not norm_url:
            raise ValueError("Provider 'openai_compat' wajib mengisi base_url")
        vault_key = (api_key_vault or "").strip().upper()
        if vault_key and not _VAULT_KEY_RE.match(vault_key):
            raise ValueError("api_key_vault harus nama key HURUF_BESAR_UNDERSCORE")
        if vault_key:
            from tools.web import vault_key_allowed

            if not vault_key_allowed(vault_key):
                raise ValueError(f"api_key_vault '{vault_key}' tidak diizinkan")
        clean_label = (label or "").strip()[:80] or f"{mdl} ({prov})"

        items = await self.list_custom()
        new_entry = {
            "provider": prov,
            "model": mdl,
            "label": clean_label,
            "base_url": norm_url,
            "api_key_vault": vault_key,
        }
        updated = [it for it in items if not (it["provider"] == prov and it["model"] == mdl)]
        updated.append(new_entry)
        await self._save_custom(updated)
        return {"ok": True, "model": new_entry}

    async def delete_model(self, provider: str, model: str) -> dict:
        prov = (provider or "").strip().lower()
        mdl = (model or "").strip()
        items = await self.list_custom()
        updated = [it for it in items if not (it["provider"] == prov and it["model"] == mdl)]
        removed = len(items) - len(updated)
        if removed:
            await self._save_custom(updated)
        return {"ok": True, "removed": removed}

    async def sync_ollama(self, ollama_base: str) -> dict:
        """Ambil daftar model terpasang dari Ollama `/api/tags` dan tambahkan yang baru."""
        url = f"{ollama_base.rstrip('/')}/api/tags"
        try:
            client = get_shared_http_client()
            resp = await client.get(url, timeout=5.0)
            resp.raise_for_status()
            payload = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            return {"ok": False, "added": 0, "error": f"Gagal menghubungi Ollama: {exc}"}

        existing = {(p, m) for p, m, _ in await self.all_models()}
        custom = await self.list_custom()
        added: list[str] = []
        for entry in payload.get("models") or []:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or "").strip()
            if not name or not _MODEL_NAME_RE.match(name):
                continue
            if ("ollama", name) in existing:
                continue
            custom.append(
                {
                    "provider": "ollama",
                    "model": name,
                    "label": f"{name} (lokal, Ollama sync)",
                    "base_url": "",
                    "api_key_vault": "",
                }
            )
            existing.add(("ollama", name))
            added.append(name)
        if added:
            await self._save_custom(custom)
        return {"ok": True, "added": len(added), "models": added}
