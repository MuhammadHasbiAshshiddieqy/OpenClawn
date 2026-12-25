"""Registry model & provider kustom (disimpan di `app_settings`, tanpa dependency baru).

Menggabungkan `KNOWN_MODELS` bawaan dengan model tambahan dari UI (Ollama hasil sync,
Gemini, Anthropic, OpenAI, maupun endpoint OpenAI-compatible seperti LM Studio / vLLM /
OpenRouter / Groq).
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

import httpx

from core.llm_client import get_shared_http_client
from infra.database import DatabaseManager
from infra.settings import KNOWN_MODELS

CUSTOM_MODELS_KEY = "custom_models"
SUPPORTED_PROVIDERS = ("ollama", "gemini", "anthropic", "openai", "openai_compat")
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/@-]{1,120}$")
_VAULT_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


def _normalize_base_url(raw: str) -> str:
    url = (raw or "").strip().rstrip("/")
    if not url:
        return ""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("base_url harus diawali http:// atau https:// dan punya host valid")
    return url


class ModelRegistry:
    """CRUD model kustom + sinkronisasi otomatis model Ollama lokal."""

    def __init__(self, db: DatabaseManager):
        self.db = db

    async def list_custom(self) -> list[dict]:
        row = await self.db.fetchone(
            "SELECT value FROM app_settings WHERE key=?", (CUSTOM_MODELS_KEY,)
        )
        if not row or not row.get("value"):
            return []
        try:
            data = json.loads(row["value"])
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
        await self.db.execute(
            """INSERT INTO app_settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value,
               updated_at=CURRENT_TIMESTAMP""",
            (CUSTOM_MODELS_KEY, json.dumps(items)),
        )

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
    ) -> dict:
        prov = (provider or "").strip().lower()
        mdl = (model or "").strip()
        if prov not in SUPPORTED_PROVIDERS:
            raise ValueError(f"Provider tidak didukung: '{prov}'")
        if not _MODEL_NAME_RE.match(mdl):
            raise ValueError("Nama model tidak valid (spasi/karakter terlarang)")
        norm_url = _normalize_base_url(base_url)
        if prov == "openai_compat" and not norm_url:
            raise ValueError("Provider 'openai_compat' wajib mengisi base_url")
        vault_key = (api_key_vault or "").strip().upper()
        if vault_key and not _VAULT_KEY_RE.match(vault_key):
            raise ValueError("api_key_vault harus nama key HURUF_BESAR_UNDERSCORE")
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
