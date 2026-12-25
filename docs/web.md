# `web/` — Web UI dan API Endpoints

FastAPI app dengan HTMX dan Server-Sent Events (SSE) streaming. Interface utama untuk berinteraksi dengan agent.

> **Arsitektur modular (`web/runtime.py` + `web/routers/`):** Semua route dipecah ke modul `web/routers/{auth,chat,approvals,metrics,skills,tasks,ops,studio,a2a}.py`. Tiap handler mengakses state runtime (`db`, `CONFIG`, `approval_gate`, `AgentLoop`, dll.) secara dinamis lewat `web.runtime.get_main()` agar `importlib.reload(web.main)` dan monkeypatching di test tetap berfungsi penuh.
>
> **Halaman & API baru (P0–P2):**
> - **Inline Evidence & Rating:** `chat.js` membaca `event_id` dari SSE `usage`, menampilkan tombol Evidence (`GET /evidence/{event_id}`) dan rating bintang 1–5 (`POST /feedback/{event_id}` dengan `CSRF_TOKEN`).
> - **Task Graph UI:** `GET /tasks` (`tasks.html` dengan SVG DAG & replay timeline), `GET /tasks/list` (JSON ringkasan status per graph).
> - **Approval & Proposal Center:** `GET /approvals/center` (`approvals.html`), `GET /approvals/summary` (badge sidebar live), `POST /proposals/resolve` (approve/execute fail-closed atau dismiss proposal).
> - **Policy Engine UI & Simulator:** `GET /policy`, `POST /policy/simulate` (dry-run via `security/policy_engine.py::evaluate_tool_policy`), `POST /policy/apply-yaml` (admin-only, atomic write).
> - **Soul & Role Studio:** `GET /studio`, `GET /studio/roles` (identitas non-manusia, matriks 30 tool, schema kontrak Pydantic, riwayat drift), `GET /studio/manifest.yaml` (admin-only export `clawn.yaml`).
> - **Per-User Memory L2 & Profile:** `GET/POST /memory/facts`, `POST /memory/facts/delete`, `POST /memory/profile/clear` (terintegrasi di `skills.html`).
> - **Budget & OTel GenAI:** `GET /metrics/budget` (estimasi biaya harian + kartu di `metrics.html`), `GET /metrics/otel` (snapshot semantik `gen_ai.*`, dijaga `OPENCLAWN_METRICS_TOKEN`).
> - **A2A Protocol Gateway:** `GET /.well-known/agent.json` (Agent Card read-only), `POST /a2a/tasks/send` (JSON-RPC 2.0 atau flat JSON, `autopilot=True`, dukung `OPENCLAWN_A2A_TOKEN`), `GET /a2a/tasks/{task_id}`.
> - **Orca-style Bot Builder (`/bots`):** `GET /bots`, `GET /bots/list`, `GET /bots/{slug}/export` (unduh `soul.toml`), `POST /bots/generate` (preview prompt→bot, wajib `X-CSRF-Token` saat auth aktif), `POST /bots/create`, `POST /bots/quick-create`, `POST /bots/{slug}/update`, `POST /bots/{slug}/delete` (admin-only mutasi, CSRF, slug ketat), tombol Clone 1-klik & filter pencarian langsung.
> - **Performa & T3 Code UI:** `GET /bundle.css` (single cached CSS bundle + ETag + 304 + cache-busting `?v={{ asset_v }}` di semua template termasuk `login.html`, `404.html`, `500.html`), `_SseSafeGZipMiddleware` (GZip non-SSE + `Cache-Control`), `_with_heartbeat` berbasis satu producer `asyncio.Task` + `asyncio.Queue` (mencegah crash `ContextVar.reset()` lintas-context pada SSE `/chat/stream` & `/converse/stream`), streaming markdown 60fps via `requestAnimationFrame`, token permukaan semantik dark/light dengan `[hidden] { display: none !important; }`, perbaikan duplikasi `PM Agent Agent` & `.brand .tag`, zero-FOUC theme init, serta indikator `budget_warning`/`budget_downgrade` dan warna dot bot kustom di `chat.js`.
> - **Hardening A2A & Converse:** `POST /a2a/tasks/send` menangani event `error` (status `failed`) dan `guardrail` (`blocked`); `POST /converse/stream` mem-parsing `rounds` secara aman (jepit `0..10`).
> - **Q1–Q4 2027 Control Plane Features:** `GET /evals`, `GET /evals/runs`, `POST /evals/run` (trajectory evals), `GET /skills/export?format=skillmd`, unified diff previews di `/approvals/center` & chat, `GET /tasks/checkpoints` & `POST /tasks/checkpoints/{run_id}/resume`, `GET /triggers`, `POST /hooks/{slug}` (HMAC-SHA256 webhook receiver), `GET /control/status` & `POST /control/kill-switch` & `POST /control/runs/{run_id}/{pause|resume|abort}`, `POST /studio/agent-token` (short-lived NHI `agt_...`), `GET /compliance/agbom`, dan `GET /compliance/report`.

---

## `web/main.py`

### Setup

```python
db = DatabaseManager(CONFIG)
approval_gate = ApprovalGate(db, CONFIG)  # singleton level app
```

`ApprovalGate` dibuat sekali di level app — bukan per request — agar `resolve()` dari endpoint `/approve` bisa mencapai Future yang dibuat oleh request `/chat/stream` yang sedang berjalan.

### Lifespan (`lifespan`)

Dipanggil oleh FastAPI saat startup dan shutdown:
- **Startup:** setup logging, jalankan migration SQL (`migrations/001_initial.sql`), **startup health check** (§P0 production-readiness) — cek Ollama reachability + API key cloud yang terkonfigurasi, di-LOG (`startup_health`) TIDAK memblokir boot (§8: "Ollama offline ≠ agent mati"); warning terpisah bila tak ada provider LLM sama sekali terjangkau, bila TIDAK ADA mode auth aktif (`CONFIG.auth_active` False — baik shared-secret maupun OIDC, TODO.md § Prioritas 5), atau bila OIDC aktif tanpa `OPENCLAWN_AUTH_TOKEN`/`OPENCLAWN_SESSION_SECRET` eksplisit (sesi akan hilang tiap restart), atau bila OIDC aktif tanpa allowlist email/domain (`startup_oidc_no_allowlist`, audit 2026-09-25 #12)
- **Shutdown:** tutup koneksi DB

### Middleware (`auth_and_csrf_middleware`)

Self-host auth + CSRF + rate limit (§P0 production-readiness, `security/auth.py` +
`security/oidc.py` + `security/rate_limit.py`). **Fail-open**: `CONFIG.auth_active`
False (default, kedua mode kosong) → seluruh middleware di-skip, perilaku lama tanpa
login tetap jalan. Aktif bila `OPENCLAWN_AUTH_TOKEN` ATAU OIDC diisi — sesi
ditandatangani `CONFIG.session_secret` (BUKAN `auth_token` langsung, lihat
`docs/security.md` § `security/auth.py` untuk kenapa):
1. Sesi tak valid → redirect `/login` (GET) atau 401 JSON (non-GET). `/health`, `/login`,
   `/login/oidc`, `/auth/callback`, `/static/*` selalu publik.
2. POST form biasa maupun JSON (`POST /bots/generate`, `POST /policy/simulate`) wajib membawa token CSRF cocok (`X-CSRF-Token` header atau field form `csrf_token` vs cookie `openclawn_csrf`) → 403 `csrf_failed` bila hilang/tak cocok. **[Audit 2026-12-25, kritis]** `await request.body()` wajib dipanggil sebelum `await request.form()` di dalam middleware — Starlette `BaseHTTPMiddleware` (`_CachedRequest`) hanya memutar ulang body ke route handler bila `_body` sudah ter-cache; sebelumnya `request.form()` langsung menguras stream sehingga seluruh POST form ber-CSRF menerima form kosong saat auth aktif (`/settings`, `/router`, `/autopilots*`, `/mcp/*`, `/skills/*`, `/admin/users/set-role`, `/calibration/apply`, `/blockers/resolve`, `/feedback/{event_id}`). Endpoint
   SSE/fetch JS (`/chat/stream`, `/converse/stream`, `/converse/interject`,
   `/converse/stop`, `/answer`, `/approve`, `/a2a/tasks/send`) di-exempt — dilindungi cookie auth +
   `SameSite=lax` (atau Bearer token A2A).
3. `/chat/stream` & `/converse/stream` dibatasi `RateLimiter` (default 20/60 detik per
   `user_id` terautentikasi, fallback IP bila auth nonaktif/user tak dikenal) → 429 JSON
   + header `Retry-After` bila terlampaui. **[Audit 2026-08-27]** kunci sebelumnya
   nilai cookie sesi MENTAH — salah bila idle timeout aktif (cookie di-refresh tiap
   request, lihat poin 1), membuat rate limit sama sekali tak efektif untuk user
   terautentikasi & `RateLimiter._hits` bocor tanpa batas. Detail lengkap:
   `docs/security.md` § `security/rate_limit.py`.

### Gerbang origin & host — SELALU aktif (audit 2026-09-25, kritis)

Dijalankan di awal `auth_and_csrf_middleware`, **termasuk saat auth nonaktif** (sebelumnya auth OFF = CSRF OFF: situs mana pun yang dibuka developer bisa POST lintas-situs ke `localhost:8000/mcp/add` — server MCP stdio = perintah arbitrer di host, langsung dijalankan — atau `/chat/stream` dengan `trust_mode=true`; direproduksi):
- **Host (hanya saat auth nonaktif):** `_request_host()` harus `localhost`/`127.0.0.1`/`::1` atau ada di `CONFIG.allowed_hosts` → selain itu 403 `host_not_allowed` (anti DNS rebinding).
- **Origin (semua method selain GET/HEAD/OPTIONS):** `_is_cross_origin()` — `Sec-Fetch-Site` `cross-site`/`same-site`, `Origin: null`, atau `Origin` yang netloc-nya ≠ `Host` → 403 `cross_origin_blocked`. Klien non-browser tanpa kedua header tetap lolos (bukan vektor CSRF). Reverse proxy HARUS mempertahankan header `Host` (default Caddy).
- **Rate limit:** tanpa user terverifikasi, kunci = IP klien (sebelumnya nilai cookie sesi mentah → cookie acak per request = kuota baru).

### RBAC, kepemilikan & folder kerja (audit 2026-09-25)

Berlaku hanya bila `CONFIG.auth_active` (auth nonaktif = single-user, perilaku lama).

- **Viewer benar-benar read-only (#11).** `_require_role(request, "member")` di awal `POST /chat/stream`, `/converse/stream`, `/converse/interject`, `/converse/stop`, `/approve`, `/answer`, `/feedback/{id}`, `/blockers/resolve`, dan `DELETE /chat-sessions/{id}` — sebelumnya role `viewer` tak ditegakkan di endpoint mana pun.
- **Kepemilikan `session_id`.** `/chat/stream` menolak (403) `session_id` milik user lain (`ChatSessionStore.get_owner` + `_can_access_owned_resource`) — sebelumnya tahu UUID sesi orang lain cukup untuk memuat riwayatnya ke context agent. `/converse/stream` menolak mengambil alih percakapan AKTIF milik user lain di `_conversation_owners`.
- **Folder kerja (#1, kritis).** `_workdir_roots_for(request)` → allowlist root: auth nonaktif = `default_workdir_roots()`; auth aktif = `CONFIG.workdir_allowed_roots` untuk **admin** saja, tuple kosong untuk member/viewer. Dipakai `/chat/stream`, `/converse/stream` (juga diteruskan ke `AgentConfig.workdir_roots`), `GET /workdir/check`, dan `GET /workspace/download` (folder tersimpan di `session_workspace` divalidasi ulang; tak lolos → root default).
- **`_access_role_of(request)`** → `AgentConfig.access_role` (dipakai `db_query` admin-only).
- **OIDC allowlist (#12).** `GET /auth/callback` memanggil `security/oidc.py::is_login_allowed` setelah verifikasi token — di luar allowlist → `/login?error=true`, user tak dibuat.
- **Redirect pasca-login.** `_safe_next(url)` dipakai `GET /login` (nilai hidden field), `POST /login`, `GET /login/oidc`, `/auth/callback`: hanya path relatif; `//…`, backslash (`/\evil.com` — dinormalisasi browser jadi `//evil.com`), dan karakter kontrol → `/`.

### Exception handlers

**404** (`StarletteHTTPException`, status 404) → render `404.html` (ramah, tanpa detail
internal). **Unhandled exception** (`Exception`) → log traceback server-side
(`unhandled_exception`), render `500.html` — **tidak pernah** membocorkan stack trace ke
client.

### Endpoints

---

#### `GET /health`

**Health check** untuk monitoring self-hosted (single-user, §7) + Docker healthcheck.
Verifikasi DB (`SELECT 1` murah) + Ollama via `core/llm_client.py::check_ollama_reachable` (shared TTL cache 15s up / 10s down) + key cloud yang terkonfigurasi. Return JSON `{ok, service, database: "up"|"down", ollama: "up"|"down",
cloud_keys: {anthropic, gemini}, auth_enabled, oidc_enabled, tools}` — `auth_enabled`
mencerminkan `CONFIG.auth_active` (shared-secret ATAU OIDC), `oidc_enabled` khusus
menandai apakah OIDC spesifiknya dikonfigurasi (TODO.md § Prioritas 5). `ok` hanya bergantung DB — Ollama
down TIDAK membuat `ok=False` (fallback chain menangani), dilaporkan terpisah di `ollama`.
Dipakai oleh `docker-compose.yml` healthcheck (stdlib `urllib`, bukan `curl` — image slim
tak menyertakannya).

---

#### `GET /login`, `POST /login`, `POST /logout`

**Self-host auth** (§P0 production-readiness, opt-in via `OPENCLAWN_AUTH_TOKEN`).

`GET /login` → redirect `/` bila `CONFIG.auth_active` False (tak ada mode auth
aktif sama sekali); render `login.html` (form password bila `shared_secret_enabled`,
tombol SSO bila `oidc_enabled` — keduanya bisa aktif bersamaan, lihat § OIDC di
bawah). Query `?next=` dibawa sebagai hidden field, `?error=true` menampilkan
pesan token salah.

`POST /login` → verifikasi `token` vs `OPENCLAWN_AUTH_TOKEN` (constant-time). Salah →
redirect `/login?error=true`. Benar → set cookie `openclawn_session` (signed HMAC,
7 hari, ditandatangani `CONFIG.session_secret`) + `openclawn_csrf` (dibaca template
untuk field CSRF form), redirect ke `next` (divalidasi harus path relatif — cegah
open-redirect ke domain eksternal).

`POST /logout` → hapus kedua cookie, redirect `/login`. Butuh `csrf_token` valid seperti
form lain (tombol Sign out di sidebar, hanya tampil bila `auth_enabled`).

---

#### `GET /login/oidc`, `GET /auth/callback`

**OAuth2/OIDC login** (TODO.md § Prioritas 5, opt-in via `OPENCLAWN_OIDC_ISSUER`
+ `OPENCLAWN_OIDC_CLIENT_ID` + `OPENCLAWN_OIDC_CLIENT_SECRET`). Detail alur
lengkap & keamanan di `docs/security.md` § `security/oidc.py` — ringkasan endpoint:

`GET /login/oidc` → redirect `/login` bila OIDC tak dikonfigurasi. Bila dikonfigurasi:
generate `state`+`nonce`, simpan di cookie sementara `openclawn_oidc_state`
(berisi `{state}:{next}`) + `openclawn_oidc_nonce` (httponly, umur 10 menit),
redirect ke `authorization_endpoint` provider (dari discovery document).

`GET /auth/callback?code=...&state=...` → validasi `state` cocok dengan cookie
(`hmac.compare_digest`, bukan `!=` — audit 2026-08-27, konsisten dengan
perbandingan CSRF/login token lain di codebase ini yang sengaja timing-safe),
tukar `code` → `id_token` (network), verifikasi signature+klaim (JWKS provider).
Gagal di titik manapun → redirect `/login?error=true` (fail-closed, BUKAN
fail-open). Sukses → set cookie sesi SAMA PERSIS seperti `POST /login` biasa
(`_issue_session_cookies`, shared helper kedua jalur login), hapus cookie
state/nonce sementara, redirect ke `next` yang tersimpan di cookie state.

---

#### `GET /`

**Halaman chat utama.**

Query params:
- `role` (default: `"pm"`) — role agent yang dipakai (single mode). Bila tidak dikenal → fallback ke role pertama.

Template: `web/templates/index.html`

Context yang dikirim ke template:
- `role` — role aktif
- `available_roles` — di-scan dinamis via `available_roles()` dari folder `roles/*/soul.toml` (urutan stabil: `_ROLE_ORDER` dulu, lalu sisanya alfabetis). Saat ini: `pm, dev, qa, data, security`.
- `roles_meta` — `ROLES_META`: map role → `[judul, deskripsi]` untuk sidebar/topbar/header bubble.
- `default_participants` — `CONFIG.conversation_default_participants` (chip peserta yang aktif secara default; role lain opt-in).
- `session_id` — UUID baru tiap halaman dimuat

---

#### `POST /chat/stream`

**Kirim pesan ke agent, terima respons via SSE streaming.**

Form data:
- `message` — pesan user (wajib, tidak boleh kosong)
- `role` — role agent (default `"pm"`)
- `session_id` — ID sesi (default UUID baru)
- `workdir` — folder kerja adaptif per-sesi (opsional, kosong = default server). Divalidasi `_validate_workdir` — lihat `GET /workdir/check` di bawah.
- `trust_mode` — `"true"`/`"1"`/`"on"` → aktifkan trust mode untuk turn ini (§ user request otonomi). Tool yang butuh approval (kecuali `code_run`, CLAUDE.md §1) tetap dieksekusi tanpa menunggu klik Approve/Reject. Default kosong/false = perilaku lama.

Response: `StreamingResponse` dengan `media_type="text/event-stream"`.

**Sidebar riwayat chat** (§ user report: chat selalu ke-reset): `generate()` mendaftarkan `session_id` ke `chat_sessions` (`ChatSessionStore.ensure_created`, idempoten) SEBELUM turn jalan — sesi muncul di sidebar walau turn pertama gagal/timeout. Judul di-generate belakangan oleh `AgentLoop._post_turn` (lihat `docs/core.md`).

**Protokol SSE bernama** (named events) — frontend membedakan isi jawaban dari sinyal proses agar user tahu agent sedang apa, bukan diam karena macet:

```
event: status                          ← sinyal proses (tidak ditampilkan sbg jawaban)
data: {"text":"routing","detail":"gemini:gemini-2.0-flash"}

event: status
data: {"text":"thinking","detail":""}

event: thinking                        ← potongan reasoning model (blok collapsible)
data: "token nalar"

event: token                           ← potongan isi jawaban
data: token1

event: usage                           ← ringkasan turn + meter budget token (§1.4)
data: {"tokens_in":..,"tokens_out":..,"cost_usd":..,"context_tokens":..,"max_context_tokens":28000}

event: error                           ← hanya jika exception (mis. semua provider gagal)
data: {"text":"Semua provider gagal..."}

event: done                            ← selalu dikirim terakhir (finally), penanda selesai
data: [DONE]
```

Label status: `routing` (model dipilih), `thinking` (LLM mulai), `tool` (`detail`=nama tool), `tool_trusted` (§ user request otonomi — tool yang biasanya butuh approval dieksekusi langsung karena trust mode aktif; `detail`=preview tool+parameter, badge UI "trusted" bukan kartu Approve/Reject), `fallback` (`detail`=model), `question` (`detail`=teks pertanyaan `ask_user`). Payload `status`/`error` berupa JSON; `token` dan `thinking` adalah teks MENTAH (JSON-encoded) yang dirender markdown di frontend. Event `thinking` muncul bila model mengeluarkan reasoning (`<think>` lokal, extended-thinking Anthropic, `parts.thought` Gemini) — UI menampilkannya di blok collapsible yang auto-collapse saat token jawaban pertama tiba. Event `usage` (sekali, sebelum `done`) membawa ringkasan turn + `context_tokens`/`max_context_tokens` untuk meter budget token di footer composer; meter menguning di ≥70% dan memerah di ≥90% batas. Di `/converse/stream`, budget muncul di `conversation_end.usage.peak_context_tokens` (PEAK lintas-giliran, bukan jumlah).

`event: done` selalu di-emit di blok `finally`, dan exception apa pun dari `agent.run()` ditangkap → `event: error` + di-log (`chat_stream_failed`). Jadi stream tidak pernah berakhir diam-diam tanpa penanda.

**Heartbeat SSE** (`_with_heartbeat`, membungkus `generate()` di `/chat/stream` & `/converse/stream`): selama agent diam lama (model lokal lambat, reasoning tanpa token, tool berjalan), tak ada frame terkirim → watchdog frontend menyangka "server not responding" padahal koneksi HIDUP. Wrapper me-race event berikutnya vs timeout `_HEARTBEAT_SEC` (10s); bila timeout menang, kirim komentar SSE `: ping\n\n` lalu tunggu lagi. Parser SSE MENGABAIKAN baris komentar (tak jadi frame data), tapi kedatangannya me-reset watchdog client (`readSSE` meneruskannya sebagai `'ping'`) & menjaga koneksi hangat (proxy tak memutus idle). **Tak ada reconnect** — koneksi tak pernah putus, jadi tak ada yang perlu disambung ulang. Watchdog frontend (`STALL_MS`=25s, > 2× interval) kini hanya menyala saat beberapa heartbeat berturut hilang (lambat sungguhan) dengan teks "masih bekerja" (bukan "server tidak merespons" yang menakutkan).

Frontend ([web/templates/index.html](../web/templates/index.html)) memisahkan dua jenis umpan balik:

- **Action chips (persisten)** — disisipkan ke dalam kolom chat, sebelum bubble jawaban, sehingga **tertinggal sebagai jejak histori**. Untuk action bermakna: `routing`, `tool`, `fallback`, dan `error`. Urutan terbaca: user → action → action → jawaban.
- **Status line (efemeral)** — di atas input box, hanya untuk sinyal sementara `thinking` ("Berpikir…") dan "Menulis jawaban…". Hilang saat turn selesai (`done`).

Plus **watchdog** 20 detik: bila tak ada frame masuk dalam jendela itu → status "⚠️ Server tidak merespons". Bila stream selesai tanpa token & tanpa error → chip persisten "⚠️ Tidak ada jawaban (semua model gagal/kosong)".

`AgentLoop` dibuat baru per request, tapi menerima singleton `approval_gate` agar HITL bisa berfungsi.

**Sidebar riwayat chat** (`web/static/chat.js`, § user report — lihat juga `docs/infra.md` § `infra/chat_sessions.py`):
- **`localStorage`** (`openclawn_active_session`) menyimpan `session_id` AKTIF. `restoreActiveSession()` (IIFE di awal file) membaca ini saat halaman dimuat & menimpa `form.session_id.value` (yang di-render server sebagai uuid baru tiap load) — inilah perbaikan akar masalah "chat selalu ke-reset": refresh browser TIDAK lagi memulai sesi baru.
- **"Chat baru"** (`#new-chat-btn` → `startNewChat()`): generate `session_id` client-side baru, simpan ke localStorage, lalu `location.reload()` — reload dipilih sengaja agar state UI lain (mode select, convo config) ikut ter-reset bersih tanpa rekonstruksi DOM manual.
- **"Lanjutkan chat"** (klik item riwayat → `loadChatSession(id)`): fetch `GET /chat-sessions/{id}/turns`, render ulang tiap giliran sebagai bubble (`userBubble`/`newAssistantBubble` yang sudah ada), lalu jadikan sesi itu aktif (`setSessionId`) — pesan berikutnya melanjutkan sesi ini via `/chat/stream` normal (tak ada endpoint khusus "lanjutkan", cukup ganti `session_id` yang dikirim).
- **Hapus** (`deleteChatSession`): `confirm()` dulu, lalu `DELETE /chat-sessions/{id}`; bila sesi yang dihapus adalah sesi aktif → otomatis `startNewChat()`.
- **`renderChatHistory()`**: fetch `GET /chat-sessions`, kelompokkan per `bucket` (heading, urutan tetap `today→yesterday→7d→30d→older`) lalu render tiap item dengan label kecil per `role` (dot warna, tak ada sub-heading terpisah — § user request grouping ganda tanpa berlapis-lapis). Dipanggil ulang tiap event custom `openclawn:turn-complete` (di-dispatch `runSingle` di `finally`, jadi tetap refresh meski turn error) agar sesi baru/judul yang baru selesai di-generate langsung terlihat.

---

#### `POST /converse/stream`

**Multi-agent conversation** — beberapa role saling mengobrol, di-stream per giliran.

Form data: `message`, `pattern` (`pipeline`|`debate`|`orchestrator`), `participants` (CSV opsional), `rounds` (debate), `session_id`, `workdir` (opsional), `trust_mode` (opsional — sama semantik dengan `/chat/stream`, diteruskan ke tiap `AgentConfig` yang dibuat `agent_factory`).

**Semantik urutan `participants`** (penting — UI mengirim chip sesuai urutan ini):
- `pipeline`: urutan = urutan handoff (mis. `dev,qa` → dev lalu qa).
- `orchestrator`: **elemen pertama = lead**, sisanya = workers. Lead tidak harus `pm` — UI menandai chip lead dengan ★ dan memindahkannya ke depan. Tanpa `participants`, default `config.conversation_default_participants` dipakai (lead = `pm`).
- `debate`: urutan giliran round-robin; `rounds` menentukan jumlah siklus.

Membangun `TurnStrategy` via `make_strategy` (`participants[0]` jadi lead untuk orchestrator), `ConversationControl(disconnect_check=request.is_disconnected)`, mendaftarkannya di `_conversations[session_id]` DAN `_conversation_owners[session_id]` (registry modul-level, pola sama `ApprovalGate._pending`), lalu stream SSE. `finally`: deregister KEDUA registry — tapi hanya bila `_conversations[session_id]` masih menunjuk ke `ConversationControl` instance milik request INI (audit produksi 2026-09-18: dua `/converse/stream` bersamaan dengan `session_id` sama, mis. dua tab berbagi `localStorage`, sebelumnya bisa membuat request yang selesai lebih dulu menghapus entri milik request LAIN yang masih berjalan).

**Kepemilikan (audit produksi 2026-09-18):** `agent_factory` sekarang mengisi `AgentConfig.user_id` dari `request.state.user` — SEBELUMNYA tak pernah diisi, sehingga approval dari tool butuh-approval di percakapan multi-agent SELALU tercatat `owner_user_id=None` di `approval_log`, dan `_can_access_owned_resource` memperlakukan `None` sebagai "terlihat semua orang" (fail-safe untuk resource lama TANPA owner, bukan untuk resource yang seharusnya punya satu) — user login mana pun bisa melihatnya lewat `GET /approvals` biasa lalu memutuskannya, melumpuhkan HITL untuk seluruh jalur multi-agent. `_conversation_owners` (in-memory, bukan tabel DB — percakapan multi-agent `persist_history=False`, tak punya baris `chat_sessions` untuk dijadikan sumber kepemilikan seperti `/answer`) dipakai `/converse/interject`/`/converse/stop` di bawah.

Frame SSE (tambahan dari `/chat/stream`):
```
event: turn               data: {"role":"pm","label":"PM","turn":0}     ← mulai giliran (UI buka bubble berlabel)
event: token              data: {"role":"pm","text":"..."}              ← token (objek, beda dari /chat/stream)
event: thinking           data: {"role":"pm","text":"..."}              ← reasoning model (blok collapsible per bubble)
event: status             data: {"role":"pm","text":"thinking","detail":""}   ← termasuk text:"question" untuk ask_user
event: conversation_end   data: {"reason":"strategy_done|max_turns|stopped","usage":{...}}
event: done               data: [DONE]
```

`usage` di `conversation_end` adalah agregat lintas-giliran: `{tokens_in, tokens_out, cost_usd, latency_ms, turns}` (UI menampilkannya sebagai ringkasan; cost ditampilkan hanya bila > 0).

#### `POST /converse/interject`

User menyela percakapan aktif. Form: `session_id`, `message` → `control.add_interjection(message)`. Disuntik ke giliran berikutnya. Return `{ok}`. **RBAC (audit produksi 2026-09-18):** `_can_access_owned_resource(request, _conversation_owners.get(session_id))` sebelum menyuntik — SEBELUMNYA tak digerbangi sama sekali (pola bug sama `/answer` sebelum diaudit 2026-08-27), user login mana pun bisa menyuntikkan pesan palsu ke percakapan user lain hanya dengan menebak/mengetahui `session_id`.

#### `POST /converse/stop`

Hentikan percakapan (cadangan; STOP utama lewat `AbortController.abort()` di frontend yang memicu `is_disconnected`). Form: `session_id` → `control.stop()`. Return `{ok}`. **RBAC (audit produksi 2026-09-18):** sama gate & alasan `/converse/interject` di atas.

---

#### `GET /approvals`

**Daftar permintaan approval yang menunggu keputusan.** Endpoint pendukung/introspeksi
(mis. dashboard eksternal) — Web UI chat TIDAK melakukan polling terpisah ke endpoint
ini (lihat catatan di bawah untuk bagaimana chat sesungguhnya menampilkan approval).

**Kepemilikan (audit produksi 2026-07-29):** hanya approval milik user request ini
(atau tanpa owner tercatat) yang dikembalikan — SEBELUMNYA memanggil ini tanpa
`session_id` mengembalikan approval SEMUA user, termasuk `tool_input` mentah
(path/command/code) milik user lain. Admin (atau auth nonaktif) tetap lihat semua.
Difilter via `ApprovalGate.pending_list_with_orphans(session_id, owner_user_id=...)`
(`docs/security.md`).

**[§ Durable execution, TODO.md Prioritas 8.1]** Sejak Prioritas 8.1, response juga
menyertakan approval yang dibuat SEBELUM restart server terakhir ("yatim" — tak punya
`asyncio.Future` in-memory lagi, ditandai `orphan: true`). Sebelumnya `AgentLoop`
dibuat baru tiap request web sehingga approval pending yang belum sempat diputuskan
saat server mati jadi tak terlihat SELAMANYA di endpoint ini walau barisnya tetap
`pending` di `approval_log` — lihat `POST /approve` di bawah untuk bagaimana
approval yatim ini tetap bisa diputuskan (termasuk dieksekusi mandiri bila approve).

Query params:
- `session_id` (opsional) — filter per sesi

Response:
```json
{
  "pending": [
    {
      "approval_id": "abc123",
      "session_id": "...",
      "tool_name": "code_run",
      "tool_input": {"code": "..."}
    },
    {
      "approval_id": "xyz789",
      "session_id": "...",
      "tool_name": "file_write",
      "tool_input": {"path": "..."},
      "orphan": true
    }
  ]
}
```

---

#### `GET /workdir/check`

**Validasi live folder kerja adaptif per-sesi (§ working directory adaptif).**

Query param:
- `path` — folder yang diketik user (boleh kosong)

Response:
```json
{"ok": true, "resolved": "/abs/path", "default": false}   // valid
{"ok": true, "resolved": null, "default": true}           // kosong → pakai default server
{"ok": false, "error": "Folder '...' tidak ditemukan atau tidak bisa diakses."}
```

Memakai `_validate_workdir` yang SAMA dengan jalur eksekusi (fail-closed) agar hasil UI konsisten dengan yang benar-benar dipakai. Dipanggil `chat.js` (debounced 350ms) saat user mengetik di `#workdir-input` → memberi umpan balik warna (border hijau valid / merah invalid) via kelas `.valid`/`.invalid` pada `.workdir-pick`, sehingga folder salah ketik ketahuan SEGERA, bukan gagal di tengah turn. GET → tidak butuh CSRF.

---

#### `GET /chat-sessions`

**Daftar riwayat chat untuk sidebar (§ user report: chat selalu ke-reset, tak ada cara buka chat baru/lanjutkan/hapus riwayat).**

**Kepemilikan (audit produksi 2026-07-29):** hanya sesi milik user request ini (atau
tanpa owner tercatat) yang dikembalikan — SEBELUMNYA seluruh tenant terlihat oleh
siapa pun yang login. Admin (atau auth nonaktif) tetap lihat semua. Difilter via
`ChatSessionStore.list_active(owner_user_id=...)`.

Response:
```json
{"sessions": [
  {"session_id": "...", "role": "pm", "title": "Diskusi fitur baru", "created_at": "...", "updated_at": "...", "bucket": "today"},
  ...
]}
```

`bucket` adalah KUNCI stabil (`today`/`yesterday`/`7d`/`30d`/`older`, dihitung `_time_bucket` berbasis tanggal kalender, bukan selisih 24 jam) — BUKAN label berbahasa, agar terjemahan (§1.5) tetap di frontend (`chat.js` § `BUCKET_LABELS` memetakan ke `T.bucketToday` dst). `title` kosong (belum ter-generate, lihat `docs/core.md` § `_generate_session_title`) di-fallback `"New chat"` di response ini, bukan `NULL` mentah. Diurutkan `updated_at DESC` (terbaru dulu) — `chat.js` mengelompokkan GANDA (§ user request): heading per `bucket`, lalu label kecil per `role` di dalam tiap item (bukan sub-heading terpisah).

---

#### `GET /chat-sessions/{session_id}/turns`

**Transkrip penuh satu sesi — dipakai UI untuk "lanjutkan" chat dari riwayat.**

**Kepemilikan (audit produksi 2026-07-29):** kepemilikan dicek SEBELUM transkrip
dikembalikan (`_can_access_owned_resource`, via `ChatSessionStore.get_owner`) — `403`
bila bukan pemilik/admin. SEBELUMNYA ini IDOR: user manapun bisa baca transkrip sesi
siapa pun hanya dengan menebak/mengetahui `session_id`.

Response: `{"session_id": "...", "turns": [{"role": "user"|"assistant", "content": "..."}, ...]}` (urut lama→baru, via `MemoryManager.load_turns`, cap 500 giliran). Sesi tak dikenal / belum ada turn → `turns: []` (bukan 404 — konsisten dengan `load_turns` yang fail-safe kembalikan list kosong).

---

#### `DELETE /chat-sessions/{session_id}`

**Hapus riwayat chat (§ user request).**

**Kepemilikan (audit produksi 2026-07-29):** kepemilikan dicek SEBELUM menghapus
(pola sama endpoint `turns` di atas) — `403` bila bukan pemilik/admin. SEBELUMNYA
IDOR: user manapun bisa hapus riwayat chat siapa pun.

Response: `{"ok": true}`. Soft-delete metadata sidebar (`chat_sessions.deleted_at`), TAPI transkrip (`session_turns`) & folder aktif (`session_workspace`) dihapus FISIK (`ChatSessionStore.soft_delete`) — user minta "hapus", isi percakapan harus benar hilang, bukan cuma disembunyikan dari sidebar.

---

#### `GET /evidence/{event_id}`

**Evidence-Based Response (§ Evidence-Based Response, TODO.md § Prioritas 2) — snapshot policy/skill/guardrail untuk satu turn.**

`event_id` = `id` baris `routing_events` (nilai yang sama dicatat `RoutingAuditor.log_decision`). Response:
```json
{
  "event_id": 42, "session_id": "...", "role": "pm", "created_at": "...",
  "evidence": {
    "policy": {"provider": "gemini", "model": "gemini-2.5-flash", "complexity": "complex", "reason": "..."},
    "memory": ["prd-template-skill"],
    "guardrail": {"status": "clean", "detail": ""}
  }
}
```
`evidence: null` bila turn belum selesai (finalize belum jalan) atau berasal dari sebelum fitur ini ada — dibedakan dari `404` (event benar-benar tak ada). Confidence SENGAJA tidak disertakan — crystallizer jalan async di `_post_turn` (hanya saat ≥3 tool call & kondisi tertentu terpenuhi), bukan sinkron per-turn, jadi menyertakannya di sini akan menyesatkan (§ `core/agent_loop.py::run()` komentar evidence).

**Kepemilikan (audit produksi 2026-09-18):** `_can_access_owned_resource(request, owner)`
sebelum mengembalikan evidence, `owner` = `routing_events.user_id` (kolom
`AgentConfig.user_id`, `"default"` diperlakukan sebagai "tak tercatat" — pola
sama `core/agent_loop.py` saat memanggil `ApprovalGate.request`). SEBELUMNYA
endpoint ini tak digerbangi sama sekali, DAN `event_id` adalah integer
autoincrement BERURUTAN — user login mana pun (termasuk role terendah) bisa
mengiterasi `1, 2, 3, ...` untuk membaca evidence (policy/model/skill/guardrail)
seluruh sesi lintas tenant, jauh lebih mudah dieksploitasi daripada endpoint
by-ID lain yang memakai UUID acak.

---

#### `POST /approve`

**User memutuskan approve atau reject untuk tool destruktif.**

**Kepemilikan (audit produksi 2026-07-29) — TEMUAN PALING SERIUS minggu itu:**
kepemilikan dicek SEBELUM `resolve()` (`approval_gate.find_pending(approval_id)` →
`_can_access_owned_resource`) → `403 {"ok": false, "error": "forbidden"}` bila bukan
pemilik/admin. SEBELUMNYA `approval_id` APA PUN bisa di-approve/reject user manapun
(hijack lintas-user) — melumpuhkan gate HITL (§1) sepenuhnya, karena approval yang
seharusnya menunggu keputusan pemilik aslinya bisa diputuskan orang lain.

Form data:
- `approval_id` — ID approval
- `decision` — `"approve"` atau `"reject"`

Response (approval live — sesi masih berjalan di proses ini):
```json
{"ok": true, "approval_id": "abc123", "decision": "approve"}
```

Atau jika parameter tidak valid:
```json
{"ok": false, "error": "approval_id dan decision (approve|reject) wajib"}
```

Memanggil `approval_gate.resolve(approval_id, decision == "approve")` yang meng-unblock Future di `AgentLoop._execute_tool()`.

**[§ Durable execution, TODO.md Prioritas 8.1] Approval yatim (lintas restart server):**
bila `approval_gate.find_pending(approval_id)` sudah `None` (tak ada Future in-memory —
server sempat restart sementara approval ini masih menunggu), endpoint jatuh ke jalur
kedua: cek langsung baris `approval_log` (`decision='pending'`, sekaligus cek kepemilikan
`owner_user_id` di sana). Turn percakapan ASLI yang memintanya sudah hilang (bukan resume
penuh — keputusan desain, lihat `core/late_execute.py`), tapi aksinya sendiri TIDAK
dibiarkan hilang percuma:
- `decision="reject"` → `ApprovalGate.finalize_orphan(approval_id, "rejected")`, tool
  TIDAK dijalankan.
- `decision="approve"` → `core.late_execute.execute_orphan_approval(...)` menjalankan
  tool MANDIRI (re-validasi role/policy segar, restore folder kerja sesi dari
  `session_workspace`, lalu `tool.execute(...)` sungguhan) dan mencatat
  `decision="approved:late"` (bukan `"approved"` biasa, agar audit trail membedakan
  dari approve lewat sesi live).

Response untuk jalur yatim menyertakan field tambahan:
```json
{
  "ok": true, "approval_id": "xyz789", "decision": "approved",
  "executed": true, "result": {"ok": true, "path": "...", "bytes": 12},
  "error": null
}
```
`ok: false` berarti eksekusi TIDAK terjadi sama sekali (approval sudah diputuskan lebih
dulu, atau ditolak fail-closed — sesi/role/tool tak dikenal, policy deny, dst; lihat
`error`) — beda dari `result.error` yang berarti tool BENAR-BENAR dijalankan tapi gagal
sendiri (mis. timeout). Hasil dikembalikan hanya lewat response JSON ini, TIDAK dikirim
ke sesi chat asli (SSE turn itu sudah selesai/hilang) — user perlu tanya ulang di chat
bila ingin agent melanjutkan dari hasil eksekusi ini.

**Bagaimana chat SESUNGGUHNYA menampilkan approval (§ chat approval UI):** sebelumnya
`GET /approvals` didokumentasikan sebagai "dipolling Web UI", tapi `chat.js` sama sekali
tidak pernah memanggilnya — setiap tool `requires_approval=True` selalu timeout diam-diam
setelah `approval_timeout_sec` karena tak ada tombol Approve/Reject di mana pun. Perbaikan:
`AgentLoop` kini men-generate `approval_id` **sebelum** memanggil `ApprovalGate.request()`
(yang blocking) dan meng-emit `AgentEvent(type="status", text="approval", approval_id=...)`
lewat SSE (`event: status` di `/chat/stream` & `/converse/stream`, field `approval_id`
disertakan di payload JSON). `chat.js` (`appendApprovalCard`) merender kartu dengan tombol
Approve/Reject yang langsung `POST /approve` dengan ID tersebut — begitu diklik, Future yang
sedang ditunggu `ApprovalGate.request()` ter-resolve dan stream lanjut, tanpa perlu menunggu
timeout. Kartu memisahkan `detail` (`tool_name(param)`) jadi nama tool + baris parameter
tersendiri (user melihat JELAS path/command yang akan dijalankan sebelum setuju), dengan
aksen amber berdenyut selama pending (`.approval-pending`, § `chat.css`) yang berhenti &
berubah warna sesuai keputusan. Endpoint `GET /approvals` tetap ada sebagai introspeksi
read-only, bukan jalur utama.

---

#### `GET /approval/{approval_id}`

**Human Approval Pipeline sebagai node query-able (§ Human Approval Pipeline, TODO.md § Prioritas 2).**

Berbeda dari `GET /approvals` (list SEMUA yang masih pending, sumber `ApprovalGate._pending` in-memory DIGABUNG baris yatim di DB — lihat `pending_list_with_orphans` di atas), endpoint ini melacak SATU `approval_id` lintas seluruh siklus hidupnya (pending → approved/rejected/timeout/auto:trust_mode/**approved:late**), dibaca dari DB (`approval_log.approval_id`, kolom independen dari mekanisme `asyncio.Future` in-memory). `decision="approved:late"` (§ Durable execution, Prioritas 8.1) berarti tool dieksekusi MANDIRI lewat `core/late_execute.py` — bukan lewat sesi live — setelah server sempat restart selagi approval ini menunggu. Response:
```json
{
  "approval_id": "cf1196b7...", "session_id": "...", "tool_name": "file_write",
  "tool_input": {"path": "test.txt", "content": "..."},
  "decision": "approved", "created_at": "..."
}
```
`404` bila `approval_id` tak pernah tercatat sama sekali. Catatan: baris dari jalur `ApprovalGate.auto_approve()` (trust mode) TIDAK punya `approval_id` (tidak ada manusia menunggu ID untuk di-resolve) — hanya baris dari `request()` (approval interaktif) yang query-able lewat endpoint ini.

**Kepemilikan (audit produksi 2026-09-18):** `_can_access_owned_resource(request,
row["owner_user_id"])` sebelum mengembalikan detail — `403` bila bukan
pemilik/admin. SEBELUMNYA endpoint ini (beda dari `POST /approve` yang sudah
diaudit 2026-07-29) tak digerbangi sama sekali walau `approval_log` sudah
punya kolom `owner_user_id` sejak audit itu. `approval_id` acak (`uuid4().hex`,
tak semudah `/evidence/{id}` untuk dienumerasi), tapi tanpa gate ini id yang
bocor lewat jalur MANAPUN tetap memberi akses baca `tool_input` siapa pun.

---

#### `GET /tasks/{task_id}`

**Status satu DAG subtask + tiap node-nya (§ Task Graph, TODO.md § Prioritas
12 Fase 4 — observability/replay, dibangun belakangan setelah Fase 1+2 yang
hanya punya return value tool `task_graph_submit` sebagai satu-satunya cara
lihat hasil).**

**Kepemilikan:** digerbangi sejak endpoint ini pertama kali dibuat (bukan gap
yang ditambal belakangan) — `task_graphs.owner_user_id` dicek via
`_can_access_owned_resource`, pola sama `GET /chat-sessions/{id}/turns`. `403`
bila bukan pemilik/admin, `404` bila `task_id` tak dikenal.

Response:
```json
{
  "task_id": "...", "goal": "...", "session_id": "...", "status": "completed",
  "created_at": "...", "finished_at": "...",
  "nodes": [
    {
      "node_id": "A", "role": "dev", "prompt": "...", "depends_on": [],
      "status": "completed", "attempt_count": 1, "result_summary": "...",
      "error": null, "session_id": "task-id:A", "created_at": "...", "updated_at": "..."
    }
  ]
}
```

---

#### `GET /tasks/{task_id}/timeline`

**Gabungan `routing_events`+`tool_invocations`+`approval_log` untuk SATU
`task_id`, diurut waktu — "replay" satu DAG lintas node.** Pola sama
`GET /evidence/{event_id}`: flat, query-able JSON, bukan raw dump. Kepemilikan
sama seperti `GET /tasks/{task_id}` di atas (dicek via `task_graphs`, bukan
tiap tabel sumber satu-satu — ketiganya pasti milik task ini karena `task_id`
yang SAMA dipakai `core/task_executor.py` menulis semuanya).

Response:
```json
{
  "task_id": "...",
  "timeline": [
    {"kind": "routing", "node_id": "A", "created_at": "...", "role": "dev", "model": "...", "provider": "...", "complexity": "...", "cost_usd": 0.0, "latency_ms": 500},
    {"kind": "tool", "node_id": "A", "created_at": "...", "tool_name": "file_read", "outcome": "ok", "latency_ms": 5},
    {"kind": "approval", "node_id": "A", "created_at": "...", "tool_name": "code_run", "decision": "proposal:pending"}
  ]
}
```
`timeline` kosong (`[]`) bila task belum memicu satu pun routing/tool/approval
— bukan 404 (task-nya sendiri ADA, cuma belum ada event tercatat).

---

#### `POST /answer`

**User menjawab pertanyaan klarifikasi (`ask_user`).**

**Kepemilikan (audit 2026-08-27):** kepemilikan `session_id` dicek (via
`ChatSessionStore.get_owner` + `_can_access_owned_resource`) SEBELUM
`resolve_by_session()` — 403 bila bukan pemilik/admin. SEBELUMNYA endpoint ini
SATU-SATUNYA jalur session-scoped yang lolos dari audit kepemilikan 2026-07-29
(`/chat-sessions/*`, `/approve` sudah digerbangi saat itu) — user login mana
pun bisa menjawab pertanyaan klarifikasi `ask_user` milik sesi user LAIN hanya
dengan menebak/mengetahui `session_id`-nya, menyuntikkan jawaban palsu ke
tengah turn agent orang lain. `QuestionGate` sendiri tak menyimpan
`owner_user_id` (beda dari `ApprovalGate`/`PendingApproval`) — kepemilikan
dicek via `chat_sessions.owner_user_id`, tabel yang SAMA dipakai endpoint sesi
lain, bukan menambah state baru.

Form data:
- `session_id` — sesi yang sedang menunggu jawaban
- `answer` — teks jawaban user

Response: `{"ok": true}` bila ada pertanyaan pending untuk sesi itu, `{"ok": false, ...}` bila tidak, `403 {"ok": false, "error": "forbidden"}` bila bukan pemilik sesi.

Memanggil `question_gate.resolve_by_session(session_id, answer)` yang meng-unblock Future di `AgentLoop._execute_tool()` (jalur `ask_user`). Frontend mengirim jawaban ke sini saat status `question` aktif, alih-alih memulai chat baru. `QuestionGate` di-inject sebagai singleton dari level app (sama seperti `ApprovalGate`).

---

#### `GET /metrics`

**Dashboard kalibrasi routing.**

Template: `web/templates/metrics.html`

Menjalankan:
1. `RoutingAuditor(db).calibration_report()` — data dari DB
2. `RoutingCalibrator().summary(report)` — rekomendasi tuning + `net_offset_delta`
3. `CalibrationStore(db).get_offset()` + `.history()` — offset aktif & riwayat
4. `ToolAudit(db).summary()` — statistik penggunaan tool

Context yang dikirim:
- `report` — list data per complexity label (total, corrections, correction_rate, avg_cost)
- `role_report` — Runtime Evaluation Engine (§ Prioritas 2 TODO.md): list data per **role/agent** (total, corrections, correction_rate, avg_cost, avg_latency_ms, avg_human_feedback) — `RoutingAuditor.role_report()`, `docs/core.md`. Dirender sebagai tabel **Role Performance** di `metrics.html` dan tersedia pula sebagai JSON via `GET /metrics/roles` di bawah
- `calibration` — dict `{total_events, has_enough_data, net_offset_delta, recommendations, current_offset, history}`
- `tool_stats` — list per tool `{tool_name, total, errors, timeouts, fail_rate, avg_latency_ms}`
- `cost_savings` — Estimasi penghematan hybrid routing (§ Prioritas 9.4): `RoutingAuditor.cost_savings_report()`, `docs/core.md`. Dirender sebagai kartu ringkasan (bukan tabel) — lihat `GET /metrics/cost-savings` di bawah untuk skema lengkap. **Selalu berlabel estimasi** (`is_estimate: true`) di UI, tidak pernah ditampilkan seolah tagihan nyata.

> **Demo tanpa traffic:** dashboard ini kosong sampai ada `routing_events`. Untuk mengisinya dengan data **sintetis** (demo saja, bukan untuk tuning), jalankan `python scripts/seed_routing.py` — lihat [scripts.md](scripts.md).

---

#### `GET /metrics/roles`

**Runtime Evaluation Engine (§ Prioritas 2 TODO.md) — varian JSON murni dari `role_report`.**

Untuk konsumsi programatik (dashboard SIEM eksternal, laporan terjadwal) tanpa parsing HTML `/metrics`. Response:
```json
{"roles": [
  {"role": "pm", "total": 100, "corrections": 1, "correction_rate": 1.0,
   "avg_cost": 0.0, "avg_latency_ms": 35953.0, "avg_human_feedback": null},
  ...
]}
```
`avg_human_feedback: null` berarti belum ada turn di role itu yang diberi rating lewat `POST /feedback/{event_id}` di bawah — bukan berarti dinilai buruk.

---

#### `GET /metrics/identities`

**Non-Human Identity (§ Prioritas 9.2) — daftar `(role, agent_identity)` yang pernah aktif.**

Response:
```json
{"identities": [
  {"role": "dev", "agent_identity": "dev@66c2a14cb44c", "total": 42,
   "first_seen": "2026-08-01 09:00:00", "last_seen": "2026-08-27 07:36:31"},
  {"role": "dev", "agent_identity": "dev@bb57d625a090", "total": 5,
   "first_seen": "2026-08-27 07:35:00", "last_seen": "2026-08-27 07:36:31"}
]}
```

Dua baris `role` sama dengan `agent_identity` berbeda (seperti contoh di atas) berarti `soul.toml` role itu **berubah** di antara `last_seen` yang lebih lama dan `first_seen` yang lebih baru — misalnya tool allow-list dicabut/ditambah. Baris dengan `agent_identity` yang tak pernah tercatat (data lama sebelum kolom ini ada) TIDAK muncul di sini — lihat `docs/core.md` § `identity_report()`.

---

#### `GET /metrics/cost-savings`

**Estimasi penghematan biaya dari hybrid routing (§ Prioritas 9.4) — varian JSON murni dari kartu di `/metrics`.**

Response:
```json
{
  "is_estimate": true,
  "turns_counted": 42,
  "turns_unpriced": 0,
  "baseline_model": "gemini-2.5-pro",
  "actual_cost_usd": 7.5,
  "counterfactual_cost_usd": 21.25,
  "estimated_savings_usd": 13.75,
  "estimated_savings_pct": 64.7,
  "pricing_verified_on": "2026-08-27"
}
```

**`is_estimate` selalu `true`** — dihitung dari tarif publik (`core/cost_pricing.py`), BUKAN dari kolom `routing_events.cost_usd` (yang selalu `0.0`, lihat `docs/core.md` § `RoutingAuditor.cost_savings_report`) dan bukan tagihan nyata (tak memperhitungkan prompt caching/batch discount/kontrak kustom). `baseline_model` = model tier `CRITICAL` **default** (`SmartRouter.MODELS`, tak terpengaruh override `/router`) — dipakai sebagai patokan "seandainya semua query dikirim ke model paling mahal". `turns_unpriced` = jumlah turn yang dikeluarkan dari agregat karena `model_chosen`-nya tak ada di tabel harga (dikeluarkan, bukan dianggap gratis).

---

#### `GET /metrics/prometheus`

**Audit 2026-09-26:** bila `OPENCLAWN_METRICS_TOKEN` diisi, wajib `Authorization: Bearer <token>` (constant-time) → 401 bila salah/absen. Kosong = tetap publik.

**Prometheus text-exposition format** (TODO.md § Prioritas 6) — untuk integrasi
Grafana/Datadog/scraper Prometheus lain, tanpa perlu SDK `prometheus_client`.
Detail metric family lengkap: `docs/core.md` § `core/prometheus_metrics.py`.

**PUBLIC** (`security/auth.py::PUBLIC_PATHS`) — tetap 200 tanpa sesi walau auth
aktif, sama pola `/health`. Alasan: scraper Prometheus tak bawa cookie
browser; data yang di-expose murni agregat operasional (jumlah, bukan
detail/PII/kredensial).

```bash
curl http://localhost:8000/metrics/prometheus
```

Contoh konfigurasi `prometheus.yml`:
```yaml
scrape_configs:
  - job_name: openclawn
    static_configs:
      - targets: ["localhost:8000"]
    metrics_path: /metrics/prometheus
```

---

#### `POST /feedback/{event_id}`

**User memberi rating eksplisit 1-5 untuk satu turn (Runtime Evaluation Engine).**

`event_id` = `id` baris `routing_events` (sama dengan `GET /evidence/{event_id}`). Form data: `rating` (int 1-5).

Response sukses: `{"ok": true, "event_id": 141, "rating": 5}`. `400` bila `rating` di luar 1-5 atau bukan angka (`{"ok": false, "error": "rating harus 1-5"}`); `404` bila `event_id` tak ditemukan; `403` bila bukan pemilik event / admin (saat auth aktif). Beda dari `had_correction` (`core/audit.py::check_correction`) yang disimpulkan IMPLISIT dari kata di pesan berikutnya — ini sinyal eksplisit yang sengaja diberi user.

**Kepemilikan (audit 2026-12-25):** mengecek `routing_events.user_id` lewat `_can_access_owned_resource()` sebelum memanggil `set_human_feedback()` (pola sama `GET /evidence/{event_id}` — `"default"` diperlakukan sebagai tanpa owner tercatat). Sebelumnya member mana pun dapat merusak kalibrasi dan menyuntik entri `routing.human_feedback` ke `audit_chain` milik user lain.

---

#### `GET /audit/verify`

**Verifikasi integritas rantai audit (§ Prioritas 9.1, EU AI Act Article 12).**

Response: `{"ok": bool, "checked": N, "broken_at": id|null, "reason": "...", "head": {"id","record_hash","created_at"}, "anchors": {"ok","anchors_checked","failed","reason"}}`. `broken_at` menunjuk entry pertama yang bermasalah — operator tahu **sejak kapan** riwayat tak bisa dipercaya, bukan cuma "rusak/tidak".

**RBAC:** `_require_role(request, "admin")` — hasilnya mengungkap ada/tidaknya manipulasi riwayat, informasi yang sendirinya sensitif (penyerang yang tahu rantai sudah rusak tahu pula manipulasinya belum ketahuan). Tak berlaku bila `CONFIG.auth_active` False.

**`anchors` (§ Prioritas 9.1 follow-up, `core/audit_anchor.py`) — menutup batas jaminan `head`/`verify()` di bawah.** `verify()` sendirian TIDAK menangkap dua serangan: penghapusan entry terakhir (truncation) dan penulisan-ulang seluruh rantai. `anchors` mengeceknya terhadap snapshot yang tersimpan di `CONFIG.audit_anchor_path` (file JSONL terpisah dari database). `anchors.anchors_checked == 0` berarti **belum pernah di-anchor** (jalankan `scripts/anchor_audit_chain.py` atau `POST /audit/anchor` di bawah), BUKAN indikasi masalah. Batas jaminan lengkap (kenapa file anchor lokal saja belum cukup tanpa disalin off-host) didokumentasikan jujur di [`docs/core.md`](core.md) § `core/audit_anchor.py` — jangan diklaim lebih di UI/marketing.

---

#### `POST /audit/anchor`

**Tulis anchor baru sekarang (§ Prioritas 9.1 follow-up) — pemicu manual dari Web UI.**

Response: `{"written": bool, "anchor": {"id","record_hash","chain_created_at","anchored_at"} | null}`. `written: false` berarti tak ada aktivitas baru di rantai sejak anchor terakhir (idempoten — tidak menulis baris duplikat).

**RBAC:** `_require_role(request, "admin")` — menulis file di luar database adalah config sistem sensitif. Pelengkap `scripts/anchor_audit_chain.py` (dijalankan cron/systemd timer untuk anchoring berkala tanpa perlu akses shell) — endpoint ini untuk trigger manual/demo.

---

#### `POST /calibration/apply`

**Terapkan rekomendasi kalibrasi — loop tertutup Inovasi 1.** Form: `delta` (dijepit ke `{-1,0,+1}`), `reason`.

Memanggil `CalibrationStore.apply(delta, reason, source="calibration")`: menggeser offset threshold router (disimpan di `app_settings`, dibaca `SmartRouter` tiap turn) dan mencatat baris audit ke `calibration_log`. Redirect ke `/metrics`. **Dipicu manusia** (tombol), bukan auto-apply.

**RBAC (audit produksi 2026-07-29, TODO.md § Prioritas 5):** `_require_role(request, "admin")` di awal handler — mengubah threshold router untuk SEMUA user memengaruhi tenant, bukan aksi member/viewer biasa. SEBELUMNYA endpoint ini tak digerbangi sama sekali walau endpoint config sistem lain (`/settings`, `/router`) sudah. Tak berlaku bila `CONFIG.auth_active` False.

#### `POST /calibration/revert`

Membatalkan kalibrasi aktif terakhir via `CalibrationStore.revert()` — mengembalikan offset ke state sebelumnya, mencatat baris `source='revert'`. Redirect ke `/metrics`.

**RBAC (audit produksi 2026-07-29, TODO.md § Prioritas 5):** `_require_role(request, "admin")`, alasan & catatan sama seperti `/calibration/apply` di atas.

---

#### `GET /skills`

**Visualisasi skill decay (Inovasi 2).**

Template: `web/templates/skills.html`

Membaca seluruh `skills` (semua role) langsung dari DB (read-only). Untuk setiap skill aktif, **memproyeksikan** skor decay terkini (`decay_score * base^hari_idle`) karena decay pass di-throttle 1 jam sehingga nilai tersimpan bisa stale. Skill arsip memakai skor tersimpan (final).

Context yang dikirim:
- `skills` — list dict per skill: `role`, `skill_name`, `status`, `confidence`, `use_count`, `days_idle`, `projected_score`, `score_pct`, `near_archive`
- `counts` — `{active, draft, archived}`
- `threshold`, `threshold_pct` — ambang arsip (dari `CONFIG.skill_archive_threshold`)
- `decay_base` — `CONFIG.skill_decay_base`

Bar decay tiap baris menandai garis ambang arsip; fill berubah warna (kuning→merah) saat skill mendekati arsip. Halaman ini juga menampilkan **percobaan kristalisasi** (`crystallization_log`): status active/draft/duplicate, confidence, gap kritis, generator→evaluator, alasan (observability Inovasi 3).

---

#### `GET /conversations`

**Audit 2026-09-26:** non-admin (auth aktif) hanya melihat percakapan dengan `owner_user_id` miliknya — baris lama tanpa owner TIDAK ditampilkan ke non-admin (isinya transkrip utuh, fail-closed). Sebelumnya transkrip lengkap semua user terlihat siapa pun yang login.

**Arsip percakapan multi-agent.**

Template: `web/templates/conversations.html`

Membaca 50 percakapan terakhir dari tabel `conversations` (diisi `ConversationOrchestrator._persist`). Tiap entri `<details>` menampilkan pattern, peserta, jumlah giliran, alasan akhir, biaya, dan transkrip penuh `[[role, content], ...]`. Read-only.

Context: `conversations` — list dict `{pattern, participants, initial_message, transcript, turns, end_reason, cost_usd, created_at}`.

---

#### `GET /workspace/download`

**Unduh file yang ditulis agent** (`?path=` relatif ke workspace). Dibatasi ke
`CONFIG.workspace_root` lewat guard yang sama dipakai tool file (`resolve_in_workspace`,
`infra/workspace.py`) — path traversal (`../`), path absolut di luar workspace, atau
symlink yang keluar workspace semuanya ditolak. Path tak ditemukan, di luar workspace,
atau menunjuk direktori → 404 seragam (tidak membedakan alasan ke client, agar tak
membocorkan struktur filesystem di luar workspace). Dipicu dari chip download di chat
(lihat `AgentEvent(type="file_created")` — `core/agent_loop.py` — dan `chat.js`
`appendFileDownload()`), muncul otomatis tiap kali tool penulis file (`file_write`,
`file_edit`, `file_append`, `apply_patch`, `doc_write`, `pdf_write`) sukses.

---

#### `GET /skills/export` & `POST /skills/import`

**Berbagi skill antar-instalasi** (skill packs, terinspirasi Multica). Lewat `core/skill_pack.py`.

`GET /skills/export?role=` → unduh skill `active` sebagai berkas Markdown (`Content-Disposition: attachment`); role tak dikenal → ekspor semua.

`POST /skills/import` → impor pack dari `pack_text` (tempel) atau `url`, opsional `target_role`. **Berlapis keamanan (§1):** `_require_role(request, "admin")` (TODO.md § Prioritas 5, RBAC — impor kode/konten pihak ketiga adalah config sistem) → SSRF guard (URL) → Shield scan → status **`draft`** (tak auto-masuk context, user aktifkan manual) → hash. Redirect `/skills?import_msg=...` dengan ringkasan. UI ada di `skills.html` (panel `<details>` ekspor/impor).

`POST /skills/apply-merge` → terapkan satu usulan merge `pending` (I1, gated `curation_auto=False` §8 default): winner menyerap konten sintesis, loser → `merged`. Form: `role`, `curation_id`. Redirect `/skills`. Panel "Curation" menampilkan tombol **Terapkan** untuk usulan `pending` terbaru. **RBAC (audit produksi 2026-09-18):** `_require_role(request, "admin")` — mutasi corpus skill bersama satu role, kelas sama `/skills/set-visibility` di bawah; sebelumnya tak digerbangi sama sekali (drift saat endpoint ini ditambahkan belakangan).

`POST /skills/revert-merge` → batalkan merge skill yang **sudah diterapkan** (I1, `status='applied'`) untuk satu role: loser kembali `active`, winner ke konten/versi sebelum merge. Form: `role`. Redirect `/skills`. Panel "Curation" di `skills.html` menampilkan `curation_log` + tombol Batalkan untuk baris `applied` terbaru. `/metrics` menampilkan badge `auto-tune ON/OFF` (I4, `CONFIG.calibration_auto_apply`). **RBAC (audit produksi 2026-09-18):** `_require_role(request, "admin")`, sama alasan `/skills/apply-merge` di atas.

`POST /skills/set-visibility` → Skill Marketplace lintas-role (TODO.md § Prioritas 6): toggle `visibility` satu skill antara `private` (default, hanya role pemilik) dan `shared` (terlihat semua role — lihat `SkillDecayManager.get_active_skills`, `docs/memory.md`). Form: `skill_id`, `visibility` (`private`|`shared`). `visibility='inherited'` (hasil impor skill pack) TIDAK bisa diubah lewat endpoint ini — query `WHERE ... AND visibility != 'inherited'` membuat UPDATE jadi no-op untuk baris begitu (sudah lintas-role sejak asalnya, bukan toggle sadar user). Redirect `/skills`. Tombol toggle di tabel skill `skills.html`, tersembunyi (diganti label statis) untuk skill `inherited`.

**RBAC (audit produksi 2026-07-29, TODO.md § Prioritas 5):** `_require_role(request, "admin")` di awal handler — mengubah visibilitas skill lintas-role adalah config sistem, memengaruhi context yang disuntik ke SEMUA role. SEBELUMNYA tak digerbangi. Tak berlaku bila `CONFIG.auth_active` False.

---

#### `GET /activity`

**Audit 2026-09-26:** linimasa & daftar blocker terbuka difilter pemilik untuk non-admin (`ActivityTimeline.recent(owner_user_id=...)`).

**Linimasa aksi agent** (terinspirasi Activity Timeline Multica). Template: `web/templates/activity.html`.

Agregasi read-only lintas tabel via `ActivityTimeline.recent(role)` (routing/tool/handoff/conversation/crystallize/blocker). Param `?role=` opsional memfokuskan satu peran (role tak dikenal → abaikan, tampil semua). Blocker terbuka (`agent_blockers.status='open'`) ditampilkan menonjol di banner atas, diurut severity. Read-only.

#### `POST /blockers/resolve`

**Audit 2026-09-26:** non-admin hanya bisa me-resolve blocker dari sesi miliknya (`OWNED_SESSIONS_SQL`); sebelumnya blocker id apa pun.

Tandai blocker `resolved` (`agent_blockers.status`, set `resolved_at`). Form: `blocker_id`. Redirect `/activity`.

---

#### `GET /mcp` + `POST /mcp/add` · `/mcp/toggle` · `/mcp/delete`

**Kelola server MCP eksternal** (tool ekosistem Model Context Protocol). Template: `web/templates/mcp.html`.

`GET /mcp` → daftar server (`mcp_servers`) + tool yang ditemukan (`MCPRegistry.discovered_tools`). `POST /mcp/add` → tambah server (`name`, `transport` stdio|http, `command` dipisah spasi, atau `url`) lalu `load_all()` untuk discover segera. `toggle`/`delete` mengubah status & reload. **Keamanan (§1):** tool MCP selalu butuh approval; remote di-guard SSRF; role harus opt-in via `soul.toml` (`mcp__*`). Server dimuat saat lifespan startup (fail-safe). **RBAC (TODO.md § Prioritas 5):** ketiga endpoint POST (`add`/`toggle`/`delete`) memanggil `_require_role(request, "admin")` — menambah server MCP eksternal adalah config sistem sensitif.

---

#### `GET /autopilots` & `POST /autopilots`

**Kelola tugas agent terjadwal** (terinspirasi Autopilots Multica). Template: `web/templates/autopilots.html`.

`GET` menampilkan jadwal (`AutopilotStore.list_all`), riwayat run (`recent_runs`), dan proposal menunggu (`approval_log.decision='proposal:pending'` — aksi destruktif yang DIANTRI autopilot, bukan dieksekusi). **Audit 2026-09-25:** proposal difilter `_session_owner_filter` (non-admin: milik sendiri + tanpa owner, yaitu autopilot admin) — sebelumnya proposal subtask Task Graph user lain beserta `tool_input` terlihat semua user. `POST` membuat autopilot: form `name`, `role` (harus dikenal), `prompt`, `every` + `unit` (menit/jam/hari → detik). Validasi gagal → redirect tanpa membuat.

**Keamanan (§1, §17):** autopilot dijalankan `_run_autopilot` dengan `AgentConfig.autopilot=True` → tool butuh-approval tidak dieksekusi, diantri jadi proposal. Scheduler (`AutopilotScheduler`) start/stop di lifespan.

#### `POST /autopilots/toggle` & `POST /autopilots/delete`

Aktif/jeda (`set_enabled`) dan hapus (`delete`) autopilot. Form: `autopilot_id` (+ `enabled` untuk toggle). Redirect `/autopilots`.

**RBAC (TODO.md § Prioritas 5):** `POST /autopilots/delete` memanggil `_require_role(request, "admin")` — menghapus tugas terjadwal tak bisa dibatalkan. `/autopilots/toggle` TIDAK di-gate (pause/resume dianggap operasional biasa, bukan config sistem destruktif).

---

#### `GET /router` & `POST /router`

**Editor peta tier→model.** Template: `web/templates/router.html`.

**RBAC (TODO.md § Prioritas 5):** `POST /router` memanggil `_require_role(request, "admin")` — mengubah peta model adalah config sistem, bukan aksi member/viewer biasa. `GET` tetap terbuka untuk semua role login (lihat mapping aktif tanpa mengubahnya). Tak berlaku bila `CONFIG.auth_active` False (auth nonaktif).

`GET` menampilkan 5 tier (TRIVIAL→CRITICAL) dengan dropdown model dari `KNOWN_MODELS`, preselect model aktif, + tanda `default` per tier. `POST` menyimpan: tiap tier dikirim sebagai field `tier_<key>` berformat `provider|model` → `RouterConfigStore.set_map()`; `action=reset` → `RouterConfigStore.reset()`. Redirect `/router?saved=true`.

Router tetap memutuskan TIER otomatis; halaman ini hanya menentukan MODEL tiap tier. Model offline → fallback chain. Beda dari `/settings` (yang memaksa SEMUA tier ke 1 model, mematikan router).

Context: `tiers` (list `{key, label, model, provider, is_default}`), `known_models`, `overridden`, `saved`.

---

#### `GET /settings`

**Halaman override model.**

Template: `web/templates/settings.html`

Menampilkan dropdown pilihan model dari `KNOWN_MODELS` (gemma4 lokal, Claude, Gemini) plus opsi **Otomatis** (default). Membaca override aktif via `SettingsStore.get_model_override()`.

Query params:
- `saved` (opsional, bool) — tampilkan notifikasi "Tersimpan" setelah POST

Context yang dikirim:
- `known_models` — list `(provider, model, label)`
- `current` — `(provider, model)` jika override aktif, `None` jika mode otomatis
- `saved` — flag notifikasi

#### `POST /settings`

**Simpan pilihan model.**

**RBAC (TODO.md § Prioritas 5):** `_require_role(request, "admin")` di awal handler — override model & mode compaction adalah config sistem. Tak berlaku bila `CONFIG.auth_active` False.

Form data:
- `model_choice` — `"auto"` (kembali ke router otomatis) atau `"provider|model"` (mis. `"gemini|gemini-2.0-flash"`)

Menyimpan via `SettingsStore.set_model_override()`, lalu redirect (303) ke `/settings?saved=true`.

---

#### `GET /admin/users` & `POST /admin/users/set-role`

**Kelola role akses user** (TODO.md § Prioritas 5, RBAC — revisi eksplisit CLAUDE.md §7). Template: `web/templates/admin_users.html`. **Admin-only** — kedua endpoint memanggil `_require_role(request, "admin")` (tak berlaku bila `CONFIG.auth_active` False).

`GET` menampilkan semua user tenant ini (`UserStore.list_users()`) beserta `access_role`. Link sidebar "Users" hanya muncul bila `is_admin and auth_enabled` (lihat `_ui_ctx`, `_sidebar.html`).

`POST /admin/users/set-role` — form `user_id` + `access_role` (dropdown, auto-submit `onchange`). Role tak valid → diam-diam diabaikan (`UserStore.set_access_role` fail-safe `False`, bukan crash). Redirect `/admin/users?saved=true`.

Admin bisa demote diri sendiri — TIDAK dicegah secara khusus (konsisten "admin tahu apa yang dilakukan", mirip Unix root).

> **Hubungan dengan router:** Override adalah *pilihan sadar* yang memaksa semua query ke satu model — berguna untuk eksperimen (mis. memakai Gemini saja). Router otomatis (Inovasi #1) tetap default saat `model_choice=auto`. Keputusan router asli tetap tercatat di audit walaupun override aktif.

---

## `web/templates/`

### `_base.html` & `web/static/ui.js`

Layout dasar bersama (`{% extends "_base.html" %}`) untuk seluruh halaman aplikasi (`index`, `activity`, `autopilots`, `mcp`, `metrics`, `skills`, `conversations`, `router`, `settings`, `admin_users`). Menyediakan `<html lang="{{ locale or 'en' }}">`, `<header class="topbar">` dengan tombol menu drawer responsif (`#mobile-menu-btn`), backdrop off-canvas, dan memuat `web/static/ui.js` (drawer responsif, toggle field transpor MCP, serta verifikasi/anchor rantai audit di `/metrics`).

### `_sidebar.html`

Sidebar bersama, di-`{% include %}` oleh semua halaman lewat context `_ui_ctx()`
(`web/main.py`). Selain nav link statis (chat/activity/autopilots/mcp/metrics/skills/
conversations/router/settings), dua link kondisional:
- **Users** (`/admin/users`) — hanya bila `is_admin and auth_enabled`.
- **Connectors** — hanya bila `connector_url` terisi (`OPENCLAWN_CONNECTOR_URL`, default
  kosong = link tak ditampilkan). Entry point ke dashboard
  [OpenConnector](https://github.com/oomol-lab/open-connector) (third-party, opsional,
  Apache-2.0 — lihat `docs/tools.md` § Integrasi OpenConnector), link statis sederhana
  (`target="_blank"`, bukan dynamic health-check-aware) yang membuka tab baru.

### `index.html`

Template halaman chat. Fitur:
- Form input dengan HTMX (`hx-post="/chat/stream"`, `hx-target="#chat-box"`, `hx-swap="beforeend"`)
- SSE streaming dengan HTMX SSE extension
- Role selector (pm/qa/dev)
- Session ID di-pass sebagai hidden input

### `metrics.html`

Template dashboard `/metrics`. Menampilkan:
- KPI ringkas di atas (Total Turn Audit, Offset Aktif, Auto-Tune, Est. Hemat)
- Tabel data per complexity label: total event, koreksi, correction rate (dengan bar visual), avg cost
- Tabel **Role Performance** (`role_report`): turn, correction rate, avg latency, avg cost, avg rating
- Bagian **Tuning Recommendations** (dari `RoutingCalibrator`):
  - Badge untuk "cukup data" vs "belum cukup data"
  - Daftar rekomendasi: label, issue (under/over-provisioned), sample size, saran teks
  - Offset threshold aktif + tombol **Apply**/**Revert** (loop tertutup) + tabel riwayat kalibrasi
- Bagian **Penggunaan Tool** (`tool_stats`): tabel per tool — dipakai, error, timeout, fail rate (dengan bar visual), avg latency
- Kartu **Estimasi Penghematan Hybrid Routing** (`cost_savings`)
- Kartu **Audit Chain Integrity** (khusus admin): tombol verifikasi (`GET /audit/verify`) & tulis anchor (`POST /audit/anchor` dengan `csrf_token`)

### `skills.html`

Template dashboard `/skills`. Menampilkan:
- Count chip active/draft/archived
- Tabel per skill: nama, role (role-dot), status, bar decay terproyeksi dengan garis ambang arsip, hari idle, use_count, confidence
- Tabel **Kristalisasi** (Inovasi 3): percobaan terakhir — status, confidence, gap kritis, generator→evaluator, alasan

### `conversations.html`

Template arsip `/conversations`. Daftar `<details>` per run: pattern + peserta + ringkasan (giliran/alasan/biaya/waktu) di summary, transkrip penuh (bubble per role, user dibedakan) di body.

### `router.html`

Template `/router`. Tabel 5 tier dengan dropdown model per tier (dari `KNOWN_MODELS`) + tombol Simpan/Reset. Tanda `default` bila tier masih memakai model bawaan.

### `settings.html`

Template halaman `/settings`. Menampilkan:
- Dropdown pilihan model (opsi **Otomatis** + daftar `KNOWN_MODELS`)
- Status mode aktif (otomatis vs override `provider/model`)
- Catatan kebutuhan API key (`.env`) untuk model cloud dan Ollama untuk model lokal

---

## Static Files

`/static/` → direktori `web/static/`  
Mount ke FastAPI untuk CSS, JS, gambar, dll.

---

## Cara Menjalankan

```bash
# Development
uvicorn web.main:app --reload --port 8000

# Production (tanpa reload)
uvicorn web.main:app --port 8000 --workers 1
```

> Single worker karena `AgentLoop` menyimpan history di memory (per-instance). Multi-worker membutuhkan session store eksternal.

Buka:
- `http://localhost:8000` — chat interface
- `http://localhost:8000/metrics` — routing calibration dashboard (+ apply/revert kalibrasi)
- `http://localhost:8000/skills` — skill decay + kristalisasi dashboard
- `http://localhost:8000/conversations` — arsip percakapan multi-agent
- `http://localhost:8000/router` — editor peta tier→model + Model & Provider Registry (`/models/add`, `/models/delete`, `/models/sync-ollama`)
- `http://localhost:8000/settings` — 3 tab: General, Guardrails & Budget (`/settings/guardrails`, `/settings/budget`), Encrypted Vault & Secrets (`/vault/set`, `/vault/delete`)
- `http://localhost:8000/tools` — Tools Hub (Custom HTTP Tool builder + dry-run SSRF test + katalog 41 built-in tools)
- `http://localhost:8000/skills` — skill decay + kristalisasi + CRUD skill satuan (`/skills/create`, `/skills/{id}/update|status|delete`)
- **Global Command Palette (`⌘K` / `Ctrl+K`)** & custom confirm modal (`data-confirm`) di semua halaman via `_base.html` + `ui.js`.

---

## Pemisahan Router & Endpoint Control-Plane (Loops 1–8)

- **`web/routers/settings.py`** — dipisahkan dari `web/routers/studio.py`: menangani `/router`, `/models/*`, `/settings*` (termasuk `POST /settings/reindex-embeddings`), dan `/vault/*`. `web/routers/studio.py` fokus pada Policy, Role Studio, NHI Tokens, dan Admin Users.
- **`web/static/chat-history.js`** — modul riwayat sesi chat yang diekstrak dari `web/static/chat.js` (dimuat tepat setelah `chat.js` di `index.html`).

| Endpoint | Fungsi |
|---|---|
| `POST /studio/agent-token` · `POST /studio/agent-token/revoke` | Mint & revoke scoped NHI token (`agt_...`, persisten di `revoked_agent_tokens`, admin-only). |
| `POST /tasks/{task_id}/resume` | Resume node Task Graph DAG yang gagal/belum selesai (403 owner check, 409 bila masih berjalan). |
| `GET /tasks/checkpoints` · `POST /tasks/checkpoints/{run_id}/resume` | Daftar & resume checkpoint run (terisolasi per owner/tenant). |
| `GET /evals` · `GET /evals/runs/{run_id}` | Dashboard trajectory evaluation & detail check per run (expandable). |
| `GET /triggers` · `POST /triggers/{trigger_id}/test` · `POST /hooks/{slug}` | Kelola webhook trigger, dry-run HMAC/Shield tanpa menulis `webhook_events` (admin-only), dan ingress HMAC fail-closed. |
| `POST /settings/reindex-embeddings` | Reindex inkremental fakta L2 ke `memory_embeddings` untuk hybrid retrieval lokal. |
| `GET /control/status` · `POST /control/kill-switch` · `POST /control/runs/{run_id}/{pause\|resume\|abort}` | Status runtime, kill-switch global, dan pause/resume/abort run (tenant-scoped). |
| `GET /compliance/agbom` · `GET /compliance/report` | Ekspor AgBOM JSON bertanda tangan & laporan Markdown EU AI Act (tanpa membocorkan secret). |
| `GET /.well-known/agent.json` · `POST /a2a/tasks/send` · `GET /a2a/tasks/{task_id}` | Agent card publik & gateway tugas A2A (JSON-RPC/REST, `409` duplicate `task_id`, cek owner+role pada scoped NHI token). |
