"""Runtime settings yang bisa diubah lewat /settings tanpa restart.

Saat ini: override model — memaksa SEMUA routing ke satu (provider, model),
melewati keputusan otomatis SmartRouter. Override adalah *pilihan sadar* untuk
eksperimen/development; router cerdas tetap default jika override kosong.

Murni di atas DatabaseManager (CLAUDE.md §1.6) — tabel app_settings key-value.
"""

from infra.database import DatabaseManager
from infra.i18n import DEFAULT_LOCALE, LOCALES
from infra.tenant import current_tenant_id

# Pilihan model yang diketahui, untuk dropdown /settings.
# Bukan pembatas keras — hanya saran tampilan. (provider, model, label).
KNOWN_MODELS: list[tuple[str, str, str]] = [
    # Lokal (Ollama) — setup utama, urut per kapasitas (selaras tier router).
    ("ollama", "gemma4:e4b", "Gemma4 e4b (lokal, ringan — TRIVIAL)"),
    ("ollama", "deepseek-r1:latest", "DeepSeek-R1 (lokal, reasoning — SIMPLE)"),
    ("ollama", "qwen3.5:9b", "Qwen3.5 9B (lokal, paling mampu — MODERATE)"),
    ("ollama", "neural-chat:latest", "Neural Chat (lokal, cadangan)"),
    ("ollama", "qwen2.5-coder:latest", "Qwen2.5 Coder (lokal, tool-capable)"),
    # Cloud — hanya untuk tier berat / eksperimen.
    ("gemini", "gemini-2.5-flash", "Gemini 2.5 Flash (cloud)"),
    ("gemini", "gemini-2.5-pro", "Gemini 2.5 Pro (cloud)"),
    ("gemini", "gemini-2.0-flash", "Gemini 2.0 Flash (cloud)"),
    ("anthropic", "claude-haiku-4-5-20251001", "Claude Haiku 4.5 (cloud)"),
    ("anthropic", "claude-sonnet-4-6", "Claude Sonnet 4.6 (cloud)"),
]

_KEY_PROVIDER = "model_override_provider"
_KEY_MODEL = "model_override_model"
_KEY_COMPACTION = "compaction_mode"
_KEY_UI_LOCALE = "ui_locale"
_KEY_BUDGET_DAILY = "budget_daily_usd"
_KEY_BUDGET_WARN = "budget_soft_warn_pct"
_KEY_BUDGET_HARD = "budget_hard_stop"
_KEY_HYBRID_RETRIEVAL = "hybrid_retrieval_enabled"

# Mode compaction yang valid (lihat core/compactor.py). off = truncation lama (aman).
COMPACTION_MODES = ("off", "local", "cloud")


class SettingsStore:
    """Baca/tulis setting runtime. Override model = (provider, model) atau None."""

    def __init__(self, db: DatabaseManager, tenant_id: str | None = None):
        self.db = db
        self._tenant_id = tenant_id

    def _scoped_key(self, key: str) -> str:
        tid = current_tenant_id(self._tenant_id)
        return key if tid == "default" else f"tenant:{tid}:{key}"

    async def get(self, key: str) -> str | None:
        sk = self._scoped_key(key)
        cache = getattr(self.db, "_kv_cache", None)
        if cache is not None and sk in cache:
            return cache[sk]
        row = await self.db.fetchone("SELECT value FROM app_settings WHERE key=?", (sk,))
        val = row["value"] if row else None
        if cache is not None:
            cache[sk] = val
        return val

    async def set(self, key: str, value: str | None) -> None:
        sk = self._scoped_key(key)
        if value is None or value == "":
            await self.db.execute("DELETE FROM app_settings WHERE key=?", (sk,))
            cache = getattr(self.db, "_kv_cache", None)
            if cache is not None:
                cache[sk] = None
            return
        await self.db.execute(
            """INSERT INTO app_settings (key, value) VALUES (?, ?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value,
               updated_at=CURRENT_TIMESTAMP""",
            (sk, value),
        )
        cache = getattr(self.db, "_kv_cache", None)
        if cache is not None:
            cache[sk] = value

    async def get_model_override(self) -> tuple[str, str] | None:
        """Return (provider, model) jika override aktif, None jika router otomatis."""
        provider = await self.get(_KEY_PROVIDER)
        model = await self.get(_KEY_MODEL)
        if provider and model:
            return provider, model
        return None

    async def set_model_override(self, provider: str | None, model: str | None) -> None:
        """Set override. Kirim None/'' di keduanya untuk kembali ke router otomatis."""
        await self.set(_KEY_PROVIDER, provider)
        await self.set(_KEY_MODEL, model)

    async def get_compaction_mode(self, default: str = "off") -> str:
        """Mode compaction headroom: off (truncation, aman) | local | cloud.

        Nilai tak dikenal → fail-safe ke `default` (tak diam-diam menyalakan LLM call).
        """
        value = await self.get(_KEY_COMPACTION)
        if value in COMPACTION_MODES:
            return value
        return default

    async def set_compaction_mode(self, mode: str | None) -> None:
        """Set mode compaction. None/'' atau nilai tak valid → kembali ke 'off'."""
        if mode not in COMPACTION_MODES:
            mode = None  # set() menghapus baris → get_compaction_mode pakai default 'off'
        await self.set(_KEY_COMPACTION, mode)

    async def get_ui_locale(self) -> str:
        """Bahasa tampilan WEB UI (bukan bahasa respons agent, §1.5). Default English.

        Terpisah total dari locale agent — agent selalu mengikuti bahasa pesan user.
        Nilai tak dikenal → fail-safe ke DEFAULT_LOCALE (bukan exception).
        """
        value = await self.get(_KEY_UI_LOCALE)
        return value if value in LOCALES else DEFAULT_LOCALE

    async def set_ui_locale(self, locale: str | None) -> None:
        """Set bahasa tampilan UI. None/'' atau nilai tak dikenal → kembali ke default English."""
        if locale not in LOCALES:
            locale = None  # set() menghapus baris → get_ui_locale pakai DEFAULT_LOCALE
        await self.set(_KEY_UI_LOCALE, locale)

    async def get_budget_config(self, fallback_config=None) -> dict:
        """Ambil konfigurasi budget harian runtime (override `app_settings` > `AppConfig`)."""
        raw_daily = await self.get(_KEY_BUDGET_DAILY)
        raw_warn = await self.get(_KEY_BUDGET_WARN)
        raw_hard = await self.get(_KEY_BUDGET_HARD)

        daily_usd = getattr(fallback_config, "daily_budget_usd", None)
        if raw_daily is not None:
            if raw_daily.strip() == "":
                daily_usd = None
            else:
                try:
                    val = float(raw_daily)
                    daily_usd = val if val > 0 else None
                except ValueError:
                    pass

        warn_pct = float(getattr(fallback_config, "budget_soft_warn_pct", 0.8))
        if raw_warn is not None and raw_warn.strip() != "":
            try:
                pct = float(raw_warn)
                if 0.05 <= pct <= 1.0:
                    warn_pct = pct
            except ValueError:
                pass

        hard_stop = bool(getattr(fallback_config, "budget_hard_stop", False))
        if raw_hard is not None and raw_hard.strip() != "":
            hard_stop = raw_hard.strip().lower() in ("1", "true", "on", "yes")

        return {
            "daily_budget_usd": daily_usd,
            "budget_soft_warn_pct": warn_pct,
            "budget_hard_stop": hard_stop,
            "overridden": any(x is not None for x in (raw_daily, raw_warn, raw_hard)),
        }

    async def set_budget_config(
        self,
        daily_budget_usd: float | None,
        soft_warn_pct: float,
        hard_stop: bool,
    ) -> None:
        if daily_budget_usd is not None and daily_budget_usd <= 0:
            daily_budget_usd = None
        clamped_warn = max(0.05, min(1.0, float(soft_warn_pct)))
        await self.set(
            _KEY_BUDGET_DAILY, "" if daily_budget_usd is None else f"{daily_budget_usd:.4f}"
        )
        await self.set(_KEY_BUDGET_WARN, f"{clamped_warn:.2f}")
        await self.set(_KEY_BUDGET_HARD, "1" if hard_stop else "0")

    async def reset_budget_config(self) -> None:
        await self.set(_KEY_BUDGET_DAILY, None)
        await self.set(_KEY_BUDGET_WARN, None)
        await self.set(_KEY_BUDGET_HARD, None)

    async def get_hybrid_retrieval(self, fallback_config=None) -> bool:
        """Runtime toggle for local hybrid RRF/embedding retrieval."""
        raw = await self.get(_KEY_HYBRID_RETRIEVAL)
        if raw is None or raw.strip() == "":
            return bool(getattr(fallback_config, "hybrid_retrieval_enabled", False))
        return raw.strip().lower() in ("1", "true", "on", "yes")

    async def set_hybrid_retrieval(self, enabled: bool) -> None:
        await self.set(_KEY_HYBRID_RETRIEVAL, "1" if enabled else "0")
