# `infra/` — Fondasi Infrastruktur

Modul ini dibangun **pertama** sebelum semua modul lain. Semua modul bergantung pada `infra/`. Jangan tulis modul lain sebelum `infra/` jalan dan tertest.

---

## `infra/config.py`

### Kelas: `AppConfig`

Dataclass **frozen** (immutable setelah dibuat) yang menyimpan seluruh konfigurasi global. Semua angka ajaib ada di sini — tidak tersebar di kode.

```python
CONFIG = AppConfig.from_env()  # singleton global, di-inject ke semua modul
```

#### Field

| Field | Default | Keterangan |
|---|---|---|
| `db_path` | `data/openclawn.db` | Path file SQLite |
| `audit_anchor_path` | `data/audit_anchors.jsonl` | § Prioritas 9.1 follow-up (Non-Human Identity/audit chain anchoring) — file TERPISAH dari `db_path`, sengaja: menutup batas jaminan `AuditChain.verify()` (truncation/rewrite penuh tak tertangkap verify() sendirian). Lihat `core/audit_anchor.py`. Isi via `OPENCLAWN_AUDIT_ANCHOR_PATH` |
| `ollama_base` | `http://localhost:11434` | URL base Ollama |
| `anthropic_base` | `https://api.anthropic.com` | URL base Anthropic API |
| `gemini_base` | `https://generativelanguage.googleapis.com` | URL base Google AI Studio (Gemini) |
| `auth_token` | `""` (kosong) | §P0 self-host auth — password shared satu-satunya user. Kosong = mode shared-secret DIMATIKAN (default, aman localhost). Isi via `OPENCLAWN_AUTH_TOKEN` di `.env` untuk self-host di VPS publik. Lihat `security/auth.py` & README § Scope and Production Posture |
| `oidc_issuer`, `oidc_client_id`, `oidc_client_secret` | `""` (kosong) | OAuth2/OIDC login (TODO.md § Prioritas 5) — mode auth TAMBAHAN, bukan pengganti shared-secret. Kosong (salah satu saja) = OIDC DIMATIKAN. Isi via `OPENCLAWN_OIDC_ISSUER`/`OPENCLAWN_OIDC_CLIENT_ID`/`OPENCLAWN_OIDC_CLIENT_SECRET`. Lihat `security/oidc.py` |
| `oidc_redirect_base` | `http://localhost:8000` | Base URL publik server, dipakai membangun `redirect_uri` callback (`{ini}/auth/callback`). HARUS diisi eksplisit (`OPENCLAWN_OIDC_REDIRECT_BASE`) untuk self-host di belakang reverse proxy/domain kustom |
| `oidc_allowed_emails`, `oidc_allowed_domains` | `()` (kosong) | Audit 2026-09-25 (#12) — allowlist login OIDC (email persis / domain email, lowercase). Diisi → email WAJIB `email_verified` & cocok salah satu; kosong keduanya → semua akun yang lolos di IdP boleh masuk (perilaku lama; startup me-log `startup_oidc_no_allowlist`). **Wajib diisi untuk IdP publik (Google).** Env `OPENCLAWN_OIDC_ALLOWED_EMAILS` / `OPENCLAWN_OIDC_ALLOWED_DOMAINS` (koma) |
| `oidc_open_signup` | `False` | Keputusan 2026-09-26 — tanpa allowlist OIDC, pendaftaran akun BARU ditutup (user lama tetap bisa login, user pertama tetap bootstrap admin). `True` = perilaku lama (akun apa pun di IdP jadi member). Env `OPENCLAWN_OIDC_OPEN_SIGNUP=true` |
| `session_secret` | acak per-boot (`secrets.token_urlsafe(32)`) | Secret HMAC untuk menandatangani cookie sesi. `from_env()` resolve: `auth_token` (bila diisi, kompatibilitas mundur) → `OPENCLAWN_SESSION_SECRET` eksplisit → fallback acak. **Operator OIDC-only (tanpa `auth_token`) HARUS mengisi `OPENCLAWN_SESSION_SECRET`** agar sesi tak hilang tiap restart server |
| `connector_url` | `""` (kosong) | URL dashboard [OpenConnector](https://github.com/oomol-lab/open-connector) (third-party, opsional, Apache-2.0) — dipakai untuk entry point link di sidebar Web UI (`_ui_ctx()` → `web/templates/_sidebar.html`). Kosong (default) = link TIDAK ditampilkan, integrasi tetap opt-in. Isi via `OPENCLAWN_CONNECTOR_URL` bila container `connector` dijalankan (`docker-compose.yml` § profile `connector`) — `http://localhost:3000` untuk dev, subdomain publik untuk deployment (`Caddyfile.example` § `connector.example.com`). Lihat `docs/tools.md` § Integrasi OpenConnector |
| `auth_active` | *(property, bukan field)* | `True` bila SALAH SATU mode auth (`auth_token` ATAU OIDC) aktif — dipakai middleware, BUKAN `bool(auth_token)` lama yang tak tahu soal OIDC-only |
| `idle_timeout_sec` | `None` (OFF) | Opt-in, TODO.md § Prioritas 1.5 — logout otomatis setelah N detik TAK aktif (beda dari `SESSION_MAX_AGE_SEC` = absolute expiry 7 hari sejak login, tetap berlaku sebagai batas atas). Isi via `OPENCLAWN_IDLE_TIMEOUT_SEC` di `.env`. Hanya berpengaruh bila auth aktif (`auth_active`). Lihat `security/auth.py` & middleware `auth_and_csrf_middleware` di `web/main.py` |
| `workdir_allowed_roots` | `()` (kosong) | Audit 2026-09-25 (#1, kritis) — allowlist root folder kerja per-sesi (field UI `workdir` / tool `set_workdir`). Kosong → `default_workdir_roots()`: home user + `workspace_root` bila auth nonaktif; **tak ada override sama sekali** bila auth aktif. Saat auth aktif hanya **admin** yang boleh memakai allowlist ini (member/viewer: tuple kosong). Env `OPENCLAWN_WORKDIR_ROOTS` (dipisah `os.pathsep`, mis. `/srv/a:/srv/b`) |
| `metrics_token` | `""` (kosong) | Audit 2026-09-26 — token bearer opsional untuk `GET /metrics/prometheus` & `GET /metrics/otel`. Kosong = publik (perilaku lama). Env `OPENCLAWN_METRICS_TOKEN` |
| `strict_ownership` | `False` | Opt-in: bila `True` saat auth aktif, resource `owner_user_id IS NULL` disembunyikan dari non-admin. Env `OPENCLAWN_STRICT_OWNERSHIP` |
| `daily_budget_usd` | `None` | Batas estimasi biaya harian USD (berbasis `core/cost_pricing.py`). Env `OPENCLAWN_DAILY_BUDGET_USD` |
| `budget_soft_warn_pct` | `0.8` | Persentase ambang peringatan dini budget (0.1–1.0). Env `OPENCLAWN_BUDGET_SOFT_WARN_PCT` |
| `budget_hard_stop` | `False` | Bila `True`, rute cloud otomatis turun ke model lokal Ollama saat batas harian tercapai. Env `OPENCLAWN_BUDGET_HARD_STOP` |
| `database_url` | `""` (kosong) | Kosong = SQLite `db_path`; `postgresql://...` → `PostgresDatabaseManager` via `create_database_manager()`. Env `OPENCLAWN_DATABASE_URL` |
| `otel_service_name` | `"openclawn"` | Nama `service.name` untuk snapshot `GET /metrics/otel`. Env `OPENCLAWN_OTEL_SERVICE_NAME` |
| `a2a_token` | `""` (kosong) | Token Bearer opsional untuk klien eksternal `/a2a/*`. Env `OPENCLAWN_A2A_TOKEN` |

> **Performa SQLite & KV Cache (`infra/database.py`, `infra/postgres_adapter.py`, `infra/settings.py`):** `DatabaseManager.conn()` menerapkan `WAL`, `synchronous=NORMAL`, `temp_store=MEMORY`, `cache_size=-32000` (32 MiB), `mmap_size=268435456` (256 MiB), dan `busy_timeout=5000`. Baik `DatabaseManager` maupun `PostgresDatabaseManager` menyediakan `_kv_cache` per-instance yang dipakai `SettingsStore`, `CalibrationStore`, dan `RouterConfigStore` — di-invalidate otomatis saat `execute()` menyentuh `app_settings` (termasuk SQL mentah), `run_migration()`, dan `close()`.
| `allowed_hosts` | `()` (kosong) | Audit 2026-09-25 (kritis) — Host header tambahan yang diterima saat auth NONAKTIF, selain `localhost`/`127.0.0.1`/`::1` (anti DNS rebinding: domain penyerang yang di-resolve ke 127.0.0.1 dianggap same-origin oleh browser). Env `OPENCLAWN_ALLOWED_HOSTS` (koma, tanpa port) |
| `http_vault_allowed_keys` | `()` (kosong) | Audit 2026-09-25 (#3) — nama env var yang boleh dipakai sebagai `vault:KEY` di header `http_request`. Kosong → semua KECUALI credential aplikasi (`OPENCLAWN_*`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `TAVILY_API_KEY`) yang SELALU ditolak. Env `OPENCLAWN_HTTP_VAULT_KEYS` (koma) |
| `max_context_tokens` | `28_000` | Batas token context window |
| `max_tool_hops` | `5` | Maksimum iterasi tool loop per turn |
| `llm_max_tokens_default` | `4096` | Cap output per hop LLM saat hop TANPA tool (`tools_schema` kosong, mis. ringkas percakapan di `_maybe_compact`) |
| `llm_max_tokens_with_tools` | `8192` | Cap output per hop LLM saat hop BERTOOL (`tools_schema` terisi). Dinaikkan dari default setelah bug "No answer": model reasoning-heavy (Gemma `<think>`) butuh ruang lebih untuk merencanakan tool call. **Catatan investigasi:** menaikkan angka ini SENDIRIAN tidak selalu cukup — bila model berhenti *natural* (`done: true`) di tengah `<think>` sebelum sempat bertindak, itu bukan soal token habis (lihat kasus PM/PRD yang justru diperbaiki lewat routing ke tier lebih kuat, § `docs/roles.md` role `pm`) |
| `llm_max_retries` | `3` | Retry maksimum untuk LLM transient error |
| `approval_timeout_sec` | `120` | Detik sebelum HITL approval di-timeout (→ DENY) |
| `decay_interval_sec` | `3600` | Throttle decay pass: minimal 1 jam antar jalan |
| `skill_decay_base` | `0.97` | Base exponential decay per hari |
| `skill_archive_threshold` | `0.3` | Skor di bawah ini → skill diarsipkan |
| `skill_revive_boost` | `0.5` | Kenaikan skor saat skill dipakai lagi |
| `max_active_skills` | `8` | Maksimum skill aktif yang di-load per turn (milik role sendiri) |
| `max_shared_skills` | `3` | Skill Marketplace lintas-role (TODO.md § Prioritas 6): maksimum skill role LAIN (`visibility IN ('shared','inherited')`) yang ikut disuntik, terpisah dari `max_active_skills` |
| `confidence_threshold` | `4` | Batas bawah confidence crystallizer (1–5) |
| `archive_after_turns` | `6` | Jumlah turn sebelum sesi diarsipkan ke L4 |
| `session_history_turns` | `20` | Giliran terbaru sesi ini yang dimuat ulang ke history tiap request (batas atas; build() memangkas lagi per budget token) |
| `draft_stale_days` | `14` | Draft tua & tak terbukti (`draft_success_count=0`) diarsipkan saat decay pass; `0` = nonaktif |
| `routing_tech_keywords` | ID+EN | Keyword teknis untuk skor routing (§1.5: tak hardcoded locale; soul.toml dapat menambah per role) |
| `routing_multistep_keywords` | ID+EN | Keyword multi-langkah (analyze/compare/analisis/bandingkan…) |
| `routing_urgency_keywords` | ID+EN | Keyword urgensi (urgent/segera/deadline…) |
| `routing_language_bump` | `False` | Multibahasa lapis 2 (opt-in): naikkan tier bila script query di luar `routing_local_scripts` (model cloud lebih multibahasa). Default OFF agar tak menambah biaya |
| `routing_local_scripts` | `("latin",)` | Script (sistem tulisan) yang dianggap kuat di tier lokal — query di luar ini di-bump bila `routing_language_bump` aktif |
| `compaction_default_mode` | `"off"` | Mode compaction headroom bila `/settings` kosong: `off` (truncation, aman) / `local` / `cloud`. Opt-in karena peringkasan LLM menambah latensi & bisa membuang nuansa |
| `compaction_local_model` | `("ollama", "gemma4:e2b")` | Model lokal untuk meringkas turn lama saat mode `local` (peringkasan = ekstraktif, model kecil cukup) |
| `compaction_keep_recent` | `4` | Jumlah turn terbaru yang DIPERTAHANKAN utuh (tak diringkas) |
| `compaction_min_old_turns` | `3` | Minimal turn lama agar peringkasan dijalankan (hindari LLM call sia-sia) |
| `sandbox_runtime` | `"runc"` | **[§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 5]** Runtime container untuk `code_run`/`shell_run` (`tools/sandbox.py`). Default `"runc"` (bawaan Docker) — TIDAK diteruskan sebagai `--runtime` sama sekali, perilaku lama tak berubah. Isi `"runsc"` (gVisor) via `OPENCLAWN_SANDBOX_RUNTIME` untuk isolasi lebih kuat; operator bertanggung jawab memastikan runtime itu terpasang di Docker daemon-nya. Firecracker/microVM sengaja tak didukung — butuh stack orkestrasi terpisah, di luar skop satu config knob |
| `sandbox_tmp_dir` | `None` | Keputusan 2026-09-26 — direktori skrip sementara `run_python`. Wajib volume bersama (path SAMA di app & daemon) saat daemon Docker di sidecar DinD (`docker-compose.sandbox.yml` → `/sandbox/tmp`). Env `OPENCLAWN_SANDBOX_TMPDIR` |
| `sandbox_persist_idle_ttl_sec` | `600` | **[§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3]** Sandbox persisten idle lebih lama dari ini → `SandboxReaper` men-`docker pause` (hemat CPU host, state tetap ada) |
| `sandbox_persist_destroy_ttl_sec` | `3600` | **[Fase 3]** Sandbox persisten tak dipakai lebih lama dari ini (terlepas state pause/running) → `SandboxReaper` men-destroy PERMANEN (`docker rm` + `docker volume rm`) |
| `sandbox_persist_max_containers` | `5` | **[Fase 3]** Batas sandbox persisten aktif SEKALIGUS — dicek `sandbox_persist_enable` sebelum membuat container baru. Menutup permukaan DoS baru yang tak ada di model ephemeral lama |
| `sandbox_reaper_tick_sec` | `60` | **[Fase 3]** Interval `SandboxReaper` mengevaluasi ulang semua sandbox persisten aktif |
| `task_graph_max_concurrency` | `3` | **[§ Task Graph]** Batas subtask BERSAMAAN dalam satu DAG — konservatif karena tiap subtask adalah `AgentLoop` penuh (bisa memanggil `code_run`/sandbox sendiri) |
| `task_graph_max_node_attempts` | `3` | **[§ Task Graph]** Percobaan maksimum per node sebelum menyerah permanen (`status='failed'`) — INI SEKALIGUS breaker-nya, tak ada abstraksi circuit-breaker terpisah |
| `task_graph_retry_backoff_sec` | `2.0` | **[§ Task Graph]** Backoff dasar antar percobaan node (eksponensial: `base * 2^(attempt-1)`) |
| `task_graph_node_timeout_sec` | `300` | **[§ Task Graph]** Timeout keras per node — subtask yang menggantung tak boleh membekukan seluruh graph selamanya |
| `task_graph_timeout_sec` | `1800` | **[Audit 2026-09-25]** Budget TOTAL satu graph — dipakai sebagai `TaskGraphSubmitTool.timeout_sec`. Sebelumnya tool ini ikut `tool_timeout_sec` (40s < 300s per node), sehingga graph nyata hampir selalu terpotong |
| `fallback_chain` | lihat di bawah | Urutan model jika provider utama gagal |

**Fallback chain default:**
```
gemma4:e4b (ollama) → deepseek-r1:latest (ollama) → neural-chat:latest (ollama) → gemini-2.5-flash (gemini)
```

#### Method

**`from_env() → AppConfig`** *(classmethod)*  
Baca konfigurasi dari environment variables. Variabel yang dibaca:
- `OPENCLAWN_DB` → `db_path`
- `OPENCLAWN_AUDIT_ANCHOR_PATH` → `audit_anchor_path`
- `OLLAMA_BASE` → `ollama_base`
- `ANTHROPIC_BASE` → `anthropic_base`
- `GEMINI_BASE` → `gemini_base`
- `OPENCLAWN_OIDC_ISSUER`/`OPENCLAWN_OIDC_CLIENT_ID`/`OPENCLAWN_OIDC_CLIENT_SECRET`/`OPENCLAWN_OIDC_REDIRECT_BASE` → field `oidc_*`
- `OPENCLAWN_SESSION_SECRET` → `session_secret` (hanya dipakai bila `auth_token` kosong — lihat tabel field di atas)

> **API key** (`ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`) tidak masuk `AppConfig` — diambil saat dibutuhkan lewat `Vault` (lihat [security.md](security.md)), bukan disimpan di config.

> **`.env` di-load otomatis.** Saat modul ini di-import, `load_dotenv()` (dari `infra/env.py`) dipanggil **sebelum** `CONFIG` dibangun, sehingga key dari file `.env` tersedia di `os.environ` untuk config maupun `Vault`. Tidak perlu lagi men-source `.env` manual saat menjalankan `uvicorn`.

---

## `infra/env.py`

Pemuat `.env` minimal — tanpa dependency eksternal (`python-dotenv` sengaja tidak ditambahkan, stack final).

#### Method

**`load_dotenv(path: str | Path | None = None) → None`**  
Baca pasangan `KEY=VALUE` dari file `.env` (default: `.env` di root project) ke `os.environ`. Idempoten dan aman dipanggil berkali-kali.

- File tidak ada → diam, tidak error (`.env` opsional).
- Key yang **sudah ada** di environment tidak ditimpa — env asli (CI/deploy) selalu menang.
- Komentar (`#`) dan baris kosong diabaikan; tanda kutip pembungkus nilai di-strip.

Dipanggil sekali di puncak `infra/config.py`. Karena hampir semua entry point meng-import `infra.config`, loader berlaku untuk web server, script, maupun test.

---

## `infra/database.py`

### Kelas: `DatabaseManager`

Memegang **satu koneksi shared** per proses (`aiosqlite`). Di-pass ke semua modul via dependency injection — jangan buat koneksi baru di tiap metode.

Fitur khusus saat koneksi pertama dibuka:
- WAL mode diaktifkan (`PRAGMA journal_mode=WAL`) untuk performa write concurrrent
- Foreign keys diaktifkan (`PRAGMA foreign_keys=ON`)
- Custom function `POWER(base, exp)` didaftarkan — SQLite tidak punya bawaan, dibutuhkan untuk exponential decay di `skill_decay.py`

#### Method

**`conn() → aiosqlite.Connection`** *(async)*  
Kembalikan koneksi aktif. Buka dan konfigurasi koneksi jika belum ada (lazy init).

**`execute(sql, params=()) → aiosqlite.Cursor`** *(async)*  
Eksekusi SQL DML (INSERT/UPDATE/DELETE) dan commit. Return cursor (untuk `lastrowid`, `rowcount`).

**`fetchall(sql, params=()) → list[dict]`** *(async)*  
Eksekusi SELECT dan kembalikan semua baris sebagai list of dict.

**`fetchone(sql, params=()) → dict | None`** *(async)*  
Eksekusi SELECT dan kembalikan satu baris sebagai dict, atau `None` jika tidak ada.

**`run_migration(sql_path: str) → None`** *(async)*  
Baca file SQL dari `sql_path` dan jalankan sebagai script (untuk migration). Dipanggil saat startup di `web/main.py`.

**`close() → None`** *(async)*  
Tutup koneksi. Dipanggil saat shutdown.

---

## `infra/retention.py` — Retensi Minimum (TODO.md § Prioritas 9.1 follow-up, EU AI Act Article 12)

Article 12 mewajibkan retensi minimum 6 bulan untuk log sistem AI risiko-tinggi. Proyek ini tidak punya mekanisme pruning apa pun untuk tabel audit — jadi syarat itu terpenuhi trivial hari ini. Gapnya bukan pelanggaran yang terjadi sekarang, melainkan tidak adanya pagar yang mencegah kode masa depan (mis. skrip pruning untuk alasan ruang disk) melanggarnya tanpa disadari.

**`MIN_RETENTION_DAYS = 180`** — satu-satunya konstanta modul ini, dipakai dokumentasi & test. **Penegakan sungguhan ADA DI TRIGGER SQLite** (`migrations/001_initial.sql`: `trg_retention_routing_events`, `trg_retention_approval_log`, `trg_retention_audit_chain`), BUKAN di modul Python ini — sengaja, supaya tak bisa dilewati jalur kode mana pun (termasuk raw SQL maintainer masa depan). Trigger `BEFORE DELETE ... WHEN julianday('now') - julianday(OLD.created_at) < 180` me-`RAISE(ABORT, ...)` — SQLite melempar `sqlite3.IntegrityError` yang menembus `aiosqlite` apa adanya (diverifikasi langsung, bukan diasumsikan).

**Perilaku fail-closed pada batch DELETE:** satu statement `DELETE ... WHERE` yang mengenai baris tua DAN muda sekaligus di-**ROLLBACK SELURUHNYA** — termasuk baris tua yang sebenarnya boleh dihapus. Diverifikasi langsung (`tests/test_retention.py::test_batch_delete_mixing_old_and_young_rolls_back_entirely`) — bukan asumsi dari perilaku SQLite yang didokumentasikan, karena semantik `RAISE(ABORT)` per-baris dalam batch statement tidak selalu intuitif.

**Trigger hanya `BEFORE DELETE`** — UPDATE (dipakai `finalize()`/`check_correction()`/`resolve()` dst) sama sekali tidak tersentuh, alur normal tak terpengaruh.

**Kenapa `migrations/001_initial.sql` statis (bukan pola `_ensure_columns()` seperti index lain):** trigger ini hanya mereferensikan `created_at`, kolom yang SUDAH ADA sejak tabel-tabel itu dibuat pertama kali — bukan kolom baru yang butuh migrasi DB lama, jadi aman `CREATE TRIGGER IF NOT EXISTS` statis di `executescript`.

**Efek samping yang berguna (bukan tujuan awal):** karena trigger memblokir DELETE apa pun pada baris < 180 hari, serangan "truncation"/"rewrite lewat delete" terhadap `audit_chain` (§ `core/audit_anchor.py`, batas jaminan `AuditChain.verify()`) kini **mustahil secara struktural untuk data segar** — bukan cuma terdeteksi lewat anchoring. Anchoring tetap relevan untuk data yang sudah di luar jendela retensi, atau manipulasi lewat jalur di luar SQL (mis. edit file mentah).

**Batas yang belum diselesaikan, sengaja:** trigger ini tidak menyentuh tegangan dengan permintaan penghapusan GDPR (hak dihapus) untuk PII yang mungkin ikut tersimpan di `query_text`/`tool_input` — itu butuh desain redaksi konten, kelas masalah berbeda, di luar scope perubahan ini.

---

## `infra/backup.py`

Backup/restore SQLite (§ production-readiness — gap dicatat di `PRODUCTION-READINESS.md` §0 & `TODO.md` § Prioritas 1.5). Dipakai lewat `scripts/backup_db.py` (cron/systemd timer) atau dipanggil langsung. Bukan `DatabaseManager` — file ini murni operasi filesystem/sqlite3 stdlib, tidak butuh koneksi shared aplikasi.

### Fungsi: `backup_database(source_path: str, backup_dir: str) → Path`

Salin `source_path` ke `backup_dir/openclawn_{timestamp}.db` (format `YYYYMMDDTHHMMSS`), return path tujuan. Pakai `sqlite3.Connection.backup()` (SQLite Online Backup API) — **bukan** `shutil.copy`/`cp` — karena aman dipanggil selagi server (koneksi WAL lain) masih hidup; hasilnya snapshot konsisten, bukan salinan byte yang berpotensi setengah-tertulis. `FileNotFoundError` bila `source_path` tidak ada.

### Fungsi: `list_backups(backup_dir: str) → list[Path]`

List file `openclawn_*.db` di `backup_dir`, terbaru dulu (sort by nama — timestamp di nama file membuat ini otomatis kronologis). Direktori tidak ada → list kosong (bukan error).

### Fungsi: `prune_old_backups(backup_dir: str, keep: int) → list[Path]`

Hapus semua backup KECUALI `keep` yang terbaru. Return list path yang dihapus. Retensi berbasis JUMLAH file (bukan umur) — lebih mudah diprediksi operator self-host dibanding "hapus yang lebih tua dari N hari" saat frekuensi backup bisa berubah.

---

## `infra/logging.py`

### Fungsi: `setup_logging() → None`
Konfigurasi `structlog` dengan JSON renderer. Dipanggil **sekali** saat startup aplikasi di `lifespan`. Output berupa JSON satu baris per event yang mudah di-parse oleh log aggregator.

Processor yang diaktifkan (urut):
- `add_log_level` — tambah field `level`
- `TimeStamper(fmt="iso")` — tambah timestamp ISO 8601
- `scrub_secrets` — **redact secret** sebelum render (§1.2 defense-in-depth)
- `JSONRenderer()` — render ke JSON

### Fungsi: `scrub_secrets(logger, method_name, event_dict) → dict`

**Audit 2026-09-26:** nama field dicocokkan per SEGMEN kata (`_is_secret_key`: segmen `token`/`secret`/`password`/`authorization`/`cookie`/… atau frasa `api_key`/`private_key`/`access_key`) — sebelumnya substring `token` ikut me-redact `tokens_in`/`max_tokens`. Pola nilai ditambah `tvly-…` dan `github_pat_…`. `setup_logging()` kini juga dipanggil saat modul diimpor (idempoten) — sebelumnya skrip CLI yang mengimpor modul core berjalan dengan konfigurasi default structlog TANPA scrubber.
Processor structlog yang me-redact secret SEBELUM di-render JSON, sebagai lapisan terakhir di atas `Vault` (yang menjaga credential keluar dari prompt). Bukan izin untuk log secret — tetap jangan log nilai vault.
- Field dengan nama mengandung `api_key`/`token`/`secret`/`password`/`authorization` → nilai di-`[REDACTED]` penuh.
- Nilai string berpola secret (`sk-…`, `Bearer …`, `ghp_…`, AWS/Google/Slack key) → bagian yang cocok di-redact.
- Fail-soft: error saat scrub tidak menjatuhkan logging.

### Variabel: `log`
Logger structlog siap pakai. Di-import di semua modul yang butuh logging:
```python
from infra.logging import log

log.info("event_name", key=value, ...)
log.warning("event_name", ...)
log.error("event_name", ...)
```

> **Aturan:** Setiap error di background task **HARUS** ter-log. Jangan `except: pass`.

---

## `infra/settings.py`

Setting runtime yang bisa diubah lewat halaman `/settings` **tanpa restart**. Menyimpan: (1) **override model** — memaksa semua routing ke satu `(provider, model)`, melewati `SmartRouter`; (2) **mode compaction** — `off`/`local`/`cloud` untuk peringkasan context headroom. Keduanya *pilihan sadar* untuk eksperimen/development; default-nya (router otomatis + compaction `off`) tetap berlaku jika tak diubah.

### Konstanta: `KNOWN_MODELS`

List `(provider, model, label)` untuk dropdown `/settings`. Mencakup gemma4 lokal, Claude, dan Gemini. Bukan pembatas keras — hanya saran tampilan.

### Kelas: `SettingsStore`

Murni di atas `DatabaseManager` (tabel `app_settings` key-value).

| Method | Keterangan |
|---|---|
| `get(key) → str \| None` *(async)* | Baca satu setting |
| `set(key, value) → None` *(async)* | Tulis setting; `None`/`""` menghapus baris (UPSERT) |
| `get_model_override() → tuple[str, str] \| None` *(async)* | `(provider, model)` jika override aktif, `None` jika router otomatis |
| `set_model_override(provider, model) → None` *(async)* | Set override; kirim `None`/`None` untuk kembali ke router otomatis |
| `get_compaction_mode(default="off") → str` *(async)* | Mode compaction: `off`/`local`/`cloud`. Nilai tak dikenal → fail-safe ke `default` |
| `set_compaction_mode(mode) → None` *(async)* | Set mode; nilai tak valid/`None` → kembali ke `off` |
| `get_ui_locale() → str` *(async)* | Bahasa tampilan UI (`en`/`id`, lihat `infra/i18n.py`) — **bukan** bahasa respons agent (§1.5, agent selalu ikut bahasa pesan user). Default `en`; nilai tak dikenal → fail-safe ke `en` |
| `set_ui_locale(locale) → None` *(async)* | Set locale UI; nilai tak dikenal/`None` → kembali ke `en` |

Override dianggap aktif hanya jika **provider dan model** keduanya terisi — partial (satu saja) = tetap otomatis. Mode compaction valid: `COMPACTION_MODES = ("off","local","cloud")`.

---

## `infra/workspace.py`

Batasi akses filesystem tool ke satu folder kerja (keamanan #1), plus folder kerja adaptif per-sesi (§ working directory adaptif + § user request "pindah direktori dinamis lewat chat").

### Fungsi: `resolve_in_workspace(candidate, workspace_root) → Path`

Resolve `candidate` dan pastikan tetap di dalam `workspace_root`. Me-raise `WorkspaceViolation` bila keluar (lewat `..`, absolute path, atau symlink) **atau** bila path sensitif (`is_sensitive_path`, audit 2026-09-25 #3) — berlaku untuk semua tool file dan `GET /workspace/download`.

### Fungsi: `is_sensitive_name(name) → bool` / `is_sensitive_path(path, config=None) → bool`

Audit 2026-09-25 (#3). `is_sensitive_name`: satu komponen path adalah credential yang dikenal — `.env`, `.env.*` (kecuali `.env.example`/`.sample`/`.template`), `.ssh`, `.aws`, `.gnupg`, `.docker`, `.kube`, `.netrc`, `.pgpass`, `.git-credentials`, `.npmrc`, `.pypirc`. `is_sensitive_path`: SEMUA komponen path absolut dicek, plus file data internal (`db_path` + `-wal`/`-shm`/`-journal`, `audit_anchor_path`). `config` None → `infra.config.CONFIG` dibaca saat dipanggil (bukan diikat saat import). Dipakai juga `tools/sandbox.py::_sensitive_masks` untuk menutupi file ini di mount sandbox.

### Fungsi: `default_workdir_roots(config=None) → tuple[str, ...]` / `effective_workdir_roots() → tuple[str, ...]`

Allowlist root folder kerja (audit 2026-09-25 #1). `default_workdir_roots`: `config.workdir_allowed_roots` bila diisi; else auth nonaktif → `(home, workspace_root)`; else auth aktif → `()`. `effective_workdir_roots`: ContextVar `CURRENT_WORKDIR_ROOTS` bila diset (AgentLoop dari `AgentConfig.workdir_roots`; diwarisi subtask Task Graph), else default.

### Fungsi: `effective_workspace_root(config_default) → str`

`CURRENT_WORKSPACE_ROOT` (ContextVar) bila diset, kalau tidak `config_default`.

### Fungsi: `resolve_in_current_workspace(candidate, config_default) → Path`

`resolve_in_workspace` yang root-nya ikut `effective_workspace_root` — dipakai tool file (`tools/file_ops.py` dll.) menggantikan `resolve_in_workspace(path, CONFIG.workspace_root)` langsung, agar folder kerja per-sesi otomatis terpakai tanpa mengubah signature `Tool.execute()`.

### Fungsi: `validate_workdir_candidate(raw, allowed_roots=None) → tuple[str | None, str | None]`

Validasi folder kerja pilihan user SEBELUM dipakai sebagai workspace root — fail-closed: path tak lolos TIDAK PERNAH diteruskan ke ContextVar/DB. Return `(resolved_path, None)` bila valid, `(None, error_message)` bila tidak. Syarat: ada & direktori, **di dalam salah satu `allowed_roots`** (None → `effective_workdir_roots()`; tuple kosong → selalu ditolak), dan bukan folder credential. **Audit 2026-09-25 (#1, kritis):** sebelumnya permisif soal lokasi (termasuk `/`) — user login mana pun bisa membaca `/proc/self/environ`/DB lewat `file_read` tanpa approval. Dipakai: field UI (`web/main.py` § `GET /workdir/check`, `/chat/stream`, `/converse/stream`, `/workspace/download`), tool `set_workdir`, dan `AgentLoop.run()` (validasi ulang folder tersimpan di `session_workspace` — baris lama di luar allowlist diabaikan).

### Kelas: `SessionWorkspaceStore`

Folder kerja aktif per-sesi, tersimpan di DB (tabel `session_workspace`, lihat `docs/database.md`). Terpisah dari `MemoryManager` (role-scoped) agar tool `set_workdir` tak perlu import `memory/layers.py`; murni di atas `DatabaseManager`, pola sama `SettingsStore`.

| Method | Keterangan |
|---|---|
| `get(session_id) → str \| None` *(async)* | Folder aktif sesi ini, `None` jika belum pernah diset |
| `set(session_id, workdir) → None` *(async)* | UPSERT — satu baris per sesi, menimpa nilai lama |

Dibaca `AgentLoop.run()` di awal turn (bila `workspace_override` form kosong & `persist_history=True`); ditulis `SetWorkdirTool` saat tool `set_workdir` sukses.

---

## `infra/chat_sessions.py`

Metadata sesi chat single-agent untuk sidebar riwayat (§ user report: "chat selalu ke-reset", tak ada cara membuka chat baru/lanjutkan/hapus riwayat). Akar masalah lama: `session_id` di-generate ulang (uuid acak server) SETIAP kali halaman `/` di-load — tak pernah disimpan di browser (diperbaiki di `chat.js` via `localStorage`, lihat `docs/web.md`).

### Konstanta

| Nama | Nilai | Keterangan |
|---|---|---|
| `MAX_TITLE_CHARS` | `60` | Judul dipotong ke batas ini (dengan `…`) saat disimpan |
| `TITLE_INPUT_HEAD_WORDS` | `20` | Kata pertama dari pesan yang dikirim ke LLM pembuat judul |
| `TITLE_INPUT_TAIL_WORDS` | `10` | Kata terakhir dari pesan yang dikirim ke LLM pembuat judul |

### Fungsi: `truncate_for_title_prompt(message: str) → str`

Potong pesan jadi `head ... tail` bila melebihi `TITLE_INPUT_HEAD_WORDS + TITLE_INPUT_TAIL_WORDS` kata; dikirim utuh bila tidak (§ user request: pesan pertama bisa panjang, jangan bayar token generate judul untuk seluruh isinya — LLM kecil tetap dapat konteks AWAL dan AKHIR, karena topik kadang baru jelas di akhir paragraf). Murni fungsi string tanpa I/O.

### Kelas: `ChatSessionStore`

Murni di atas `DatabaseManager` (tabel `chat_sessions`, lihat `docs/database.md`).

**`__init__(db, tenant_id="default")`** — Multi-Tenant (TODO.md § Prioritas 5, WIRED PENUH): `tenant_id` opsional, default `'default'`. Instance ini terikat SATU tenant — semua method di bawah men-scope ke tenant tersebut.

| Method | Keterangan |
|---|---|
| `ensure_created(session_id, role) → None` *(async)* | Daftarkan sesi baru (`INSERT OR IGNORE` — idempoten, tak menimpa title/waktu sesi yang sudah ada), menyertakan `tenant_id` instance. Dipanggil `/chat/stream` SEBELUM turn jalan, agar sesi muncul di sidebar walau turn pertama gagal/timeout |
| `touch(session_id) → None` *(async)* | Perbarui `updated_at` — dipanggil tiap turn (`AgentLoop._post_turn`) agar urutan sidebar (terbaru dulu) mencerminkan aktivitas terakhir |
| `set_title(session_id, title) → None` *(async)* | Simpan judul; strip tanda kutip pembungkus (LLM kadang membungkus jawaban dengan `"..."`) & potong ke `MAX_TITLE_CHARS` |
| `has_title(session_id) → bool` *(async)* | Cek apakah sesi sudah punya judul — gate agar generate judul hanya sekali (turn pertama) |
| `list_active(limit=200) → list[dict]` *(async)* | Sesi MILIK TENANT INI yang belum dihapus, terbaru dulu — mentah (tak dikelompokkan; `web/main.py` § `GET /chat-sessions` yang menghitung `bucket` waktu). Sesi tenant lain tak pernah muncul |
| `soft_delete(session_id) → None` *(async)* | Hapus dari sidebar (`deleted_at` terisi — metadata tetap ada untuk audit trail), TAPI `session_turns`, `session_workspace`, arsip `memory_l4` dan checkpoint `memory_l1` (`last_summary:<session_id>`) terkait dihapus FISIK (audit 2026-09-25: L4 berisi transkrip penuh dan sebelumnya tertinggal — tetap dicari FTS & disuntik ke prompt) (user minta "hapus", isi percakapan harus benar hilang). WHERE menyertakan `tenant_id=?` (defense-in-depth) — tenant A tak bisa menghapus sesi tenant B walau tahu `session_id`-nya |

Judul di-generate `AgentLoop._generate_session_title` (dipanggil `_post_turn` di turn pertama, gated `has_title`) via `compaction_local_model` (gemma4:e2b) — model kecil yang sama dipakai `_maybe_compact`, konsisten & gratis (lokal). Fail-safe (§1.3): LLM/parsing gagal → sesi tetap tanpa judul (sidebar fallback ke `"New chat"`), tak menjatuhkan turn.

---

## `infra/users.py` — Multi-user + RBAC (TODO.md § Prioritas 5, revisi eksplisit CLAUDE.md §7)

Multi-user SUNGGUHAN per tenant (bukan lagi "satu identitas per deployment") —
revisi eksplisit CLAUDE.md §7, disetujui owner (tabel penuh, bukan role tunggal
per identitas seperti pola bukti-konsep sub-item Prioritas 5 lain). Detail
lengkap di `docs/security.md` § `infra/users.py` (tempat modul ini didokumentasikan
utuh, karena erat kaitannya dengan `security/auth.py`/`security/oidc.py`) dan
`docs/database.md` § `users`. Ringkasan:

- `SHARED_SECRET_SUBJECT`, `ACCESS_ROLES = ("admin", "member", "viewer")`.
- `role_at_least(access_role, minimum) → bool` — hierarki `viewer < member < admin`.
- `UserStore(db, tenant_id="default")`: `upsert_on_login`, `set_access_role`,
  `get_by_subject`, `get_by_id`, `list_users` — semua `*(async)*`.

---

## `infra/manifest.py` — clawn.yaml (TODO.md § Prioritas 3)

Manifest deklaratif tim/role DI ATAS `soul.toml` — operator menulis policy sekali per tool di `clawn.yaml`, bukan menyunting `[policy.*]` manual di tiap `soul.toml`. Dijalankan via `scripts/apply_manifest.py`, bukan otomatis saat startup (perubahan config harus sadar/eksplisit, bukan tersirat tiap restart).

**Dependency baru: PyYAML** (disetujui owner secara eksplisit, lihat `pyproject.toml`) — HANYA untuk parsing `clawn.yaml`. Penulisan ke `soul.toml` TETAP text-based section replace (bukan serializer TOML generik) — `system_prompt` multi-baris kompleks harus tetap byte-identik, hanya blok `[policy.*]` yang dicari & diganti.

### Exception: `ManifestError`

Kegagalan memuat/menerapkan manifest — pesan jelas ke operator, bukan traceback generik. Dilempar untuk: file tak ada, YAML tak valid, skema tanpa key `team` di root, atau role yang disebut manifest tapi `soul.toml`-nya tak ditemukan (tidak diam-diam membuat file baru).

### Fungsi: `load_manifest(manifest_path) → dict`

Baca & validasi `clawn.yaml`. Raise `ManifestError` untuk kondisi di atas.

### Fungsi: `generate_policy_toml_block(policy) → str`

Render dict `{tool_name: {deny_if: [...], approval_required_if: [...]}}` jadi blok TOML `[policy.<tool_name>]` siap disisipkan. Angka ditulis TANPA quote, string DENGAN quote (`_toml_value`) — penting karena kondisi numerik (`op: "gt"`, `value: 300`) harus banding angka, bukan string. Dict kosong → string kosong.

### Fungsi: `apply_manifest(manifest_path, roles_dir="roles") → list[str]`

**Audit 2026-09-26:** role harus ada di `available_roles(roles_dir)`; nama tool & key kondisi harus identifier aman (`[A-Za-z0-9_-]+`, cegah injeksi section TOML); nilai string di-escape JSON (dulu newline menghasilkan soul.toml invalid); SEMUA role dirender & di-parse `tomllib` dulu sebelum ada yang ditulis; penulisan atomik (file `.toml.tmp` + `os.replace`).

Terapkan `clawn.yaml` ke `soul.toml` tiap role yang disebut di `team:`. Return list role yang benar-benar diubah.

- Role tanpa key `policy` di manifest-nya → **di-skip** (no-op untuk role itu, bukan menghapus policy yang mungkin sudah ada dari sumber lain).
- Role yang disebut manifest tapi `soul.toml`-nya tidak ada di `roles_dir` → `ManifestError` (bukan membuat file baru diam-diam — itu keputusan operator).
- Role yang **tidak disebut** manifest sama sekali → `soul.toml`-nya tidak disentuh (opt-in per-role, bukan all-or-nothing).
- Idempoten: menjalankan `apply_manifest` berkali-kali dengan manifest sama tidak menumpuk blok `[policy.*]` duplikat — blok lama dihapus (regex `_POLICY_SECTION_RE`) sebelum blok baru disisipkan.

### Skema `clawn.yaml`

```yaml
team:
  pm:
    policy:
      pdf_write:
        approval_required_if:
          - field: content
            op: contains
            value: confidential
  dev:
    policy:
      shell_run:
        approval_required_if:
          - op: always
```

**Catatan scope:** field `model`/`approval` top-level di skema PDF asli (`team.<role>.model`, `team.<role>.approval`) dicatat di manifest tapi BELUM di-generate ke `soul.toml` — hanya `policy` yang diproses saat ini. Perluasan lanjutan dilacak terpisah di `TODO.md`.

---

## `infra/version.py` — Single-Source App Version

- **`get_app_version() -> str`:** membaca `[project].version` dari `pyproject.toml` terlebih dulu (memakai stdlib `tomllib`, sehingga checkout editable selalu mencerminkan versi terbaru tanpa reinstall), fallback ke `importlib.metadata.version("openclawn")`, lalu `"0.0.0-dev"`.
- **`APP_VERSION: str`:** konstanta global yang dipakai bersama oleh FastAPI `app.version` (`web/main.py`), `GET /health` (`web/routers/chat.py`), `/.well-known/agent.json` (`core/a2a.py`), dan ekspor AgBOM (`core/compliance.py`).
