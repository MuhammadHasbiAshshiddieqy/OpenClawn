# `security/` — Keamanan

Tiga komponen keamanan dengan tanggung jawab yang berbeda. **Pertahanan utama tetap container isolation** (`DockerSandbox` / `gVisor` / `WasmSandbox`) — bukan Shield.

> **Tambahan Keamanan 2027 (`v0.14` → `v1.0`):**
> - **AST10 Supply-Chain Scanner (`security/skill_scanner.py`):** Deteksi prompt override tersembunyi, HTML directive tersembunyi, zero-width smuggling, dan encoded shell exec.
> - **Full `tenant_id` Isolation (`infra/tenant.py`):** Isolasi lintas-tenant pada `memory_l1`, `memory_l2`, `routing_events`, `approval_log`, `tool_invocations`, dan `vault_secrets` (composite PK `(tenant_id, key_name)`).
> - **NHI Scoped Agent Tokens (`security/agent_token.py`):** Token HMAC-SHA256 `agt_...` berumur pendek dengan `jti` revocation, role scope, dan `allowed_tools`.
> - **Inline MCP Policy Gateway (`core/mcp_gateway.py`):** Policy check, rate limiting per-server, dan redaksi PII dua arah di setiap eksekusi `mcp__*`.
> - **Signed Webhook Triggers (`core/webhook_triggers.py`):** Verifikasi HMAC-SHA256 fail-closed (`POST /hooks/{slug}`), `Shield` scan, dan eksekusi selalu proposal-gated (`autopilot=True`).
> - **Compliance AgBOM (`core/compliance.py`):** Bundle JSON tertandatangani HMAC-SHA256 & laporan EU AI Act Markdown tanpa bocoran secret.

---

## `security/vault.py`

### Kelas: `Vault`

Menyimpan dan mengambil credential dari environment variable. **Credential tidak pernah masuk context/prompt LLM** — hanya diinjeksi saat outbound request.

**`__init__()`**  
Inisialisasi in-memory cache `_cache`.

**`get(key: str) → str`** *(async)*  
Ambil credential dengan key tertentu:
1. Cek cache in-memory
2. Jika tidak ada, baca dari `os.environ`
3. Jika tidak ada di environment, raise `ValueError`

> **Aturan:** Jangan pernah log nilai yang dikembalikan vault. Jangan print, jangan simpan ke DB, jangan masukkan ke string log.

**Contoh penggunaan:**
```python
api_key = await self.vault.get("ANTHROPIC_API_KEY")
headers = {"x-api-key": api_key, ...}
```

### Enkripsi-at-rest: `encrypt_secret` / `decrypt_secret`

Beda dari `Vault` (env-var-backed, satu key statis per nama per deploy): untuk
credential PER-BARIS yang tak dikenal saat deploy — user isi lewat API/UI, mis.
`mcp_servers.env` (env var subprocess server MCP eksternal). Menutup gap
CLAUDE.md §1.2 "credential tidak pernah masuk tabel DB" (audit produksi
2026-07-28, `CLAUDE.md §7` Pengecualian sadar #4 — dependency `cryptography`).

**`encrypt_secret(plaintext: str) → str`**
Enkripsi (Fernet, AES128-CBC + HMAC) menggunakan key yang diturunkan (SHA-256 →
base64 url-safe) dari env var `OPENCLAWN_ENCRYPTION_KEY`. Raises `ValueError`
bila env var itu belum diset — **fail loud**, tidak pernah diam-diam simpan
plaintext.

**`decrypt_secret(ciphertext: str) → str`**
Dekripsi hasil `encrypt_secret`. Raises `ValueError` (key tak diset) atau
`cryptography.fernet.InvalidToken` (key salah, atau input bukan ciphertext
valid — mis. baris lama pra-enkripsi yang masih plaintext JSON). Caller yang
perlu kompatibel dengan baris lama harus menangkap keduanya dan fallback
sendiri ke parse plaintext (lihat `core/mcp_registry.py::_decrypt_env_json`).

> **Env var:** `OPENCLAWN_ENCRYPTION_KEY` — wajib diisi HANYA bila ada server
> MCP dengan `env` non-kosong; kosong + tanpa env tetap jalan tanpa error.
> Generate: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.

---

## `security/shield.py`

### Konstanta: `DANGER_PATTERNS`

Daftar pola regex yang menandakan upaya prompt injection atau jailbreak (prompt-injection klasik, eksfiltrasi instruksi, mode jailbreak). Cosmetik — diperluas seiring pola umum, tapi tetap BUKAN pertahanan utama.

### Kelas: `Shield`

**Lapisan kosmetik** — menangkap upaya jailbreak yang jelas. Bukan pertahanan utama (pertahanan utama = container isolation).

**`scan_input(text: str) → tuple[bool, str]`** *(staticmethod)*  
1. Normalisasi NFKD + encode ASCII — mencegah bypass via homoglyph (`ìgnore` → `ignore`)
2. Cocokkan dengan `DANGER_PATTERNS` (case-insensitive)
3. Return `(True, "")` jika aman, `(False, "Input ditolak: ...")` jika mencurigakan

Dipakai oleh `PromptInjectionRail` (lihat Guardrails) — di awal `agent_loop.run()` input dijalankan lewat `GuardrailEngine`, bukan memanggil `Shield` langsung.

---

## `security/guardrails.py` — Guardrails (ala NeMo)

Rail input/output ringan, **terinspirasi arsitektur NVIDIA NeMo Guardrails** tanpa memakai paketnya (paket NeMo butuh LangChain + dependency berat → melanggar CLAUDE.md §6/§1.4/§8). Mengadopsi *konsep* rail, persis seperti `skill_scanner` meniru `nvidia/skillspector`. **Murni stdlib** (`re`, `dataclasses`) — extractable, tanpa DB (config dipisah ke `core/guardrails_config.py`).

### Model rail

| Stage | Kapan jalan | Rail bawaan |
|---|---|---|
| **INPUT** | sebelum pesan user masuk pipeline | `prompt_injection` |
| **OUTPUT** | saat finalisasi turn, sebelum disimpan ke history/memori | `prompt_leak`, `pii` |

> **Catatan jujur soal streaming:** token di-stream real-time ke UI, jadi output rail tidak bisa "menarik kembali" token yang sudah tampil. Yang dilakukan: memeriksa `turn.content` LENGKAP → **meredaksi/memblokir sebelum disimpan** ke history & L1/L4, lalu memancarkan event `guardrail` ke UI. Deteksi + redaksi-penyimpanan tetap bernilai (PII tak bocor ke memori; audit mencatat).

### Enum & dataclass

- `RailStage` — `INPUT` / `OUTPUT`
- `RailAction` — `ALLOW` (lolos) / `REDACT` (teks dimodifikasi) / `BLOCK` (tolak total)
- `RailResult` — hasil satu rail: `rail`, `action`, `text`, `reason`, `findings`, properti `triggered`
- `GuardrailOutcome` — hasil agregat satu stage: `text` (final), `blocked`, `block_reason`, `results`, properti `modified`

### Rail bawaan

| Rail | Stage | Aksi | Deteksi |
|---|---|---|---|
| `PromptInjectionRail` | input | BLOCK | bungkus `Shield.scan_input` (DRY) |
| `PromptLeakRail` | output | BLOCK | respons membocorkan system-prompt/peran internal |
| `PIIRail` | output | REDACT | email, kartu kredit, kunci API → `[REDACTED]` |

### Kelas: `GuardrailEngine`

**`__init__(enabled=None)`** — `enabled`: peta `nama_rail → bool`. `None` → `DEFAULT_ENABLED` (semua aktif).

**`run(stage, text) → GuardrailOutcome`** — jalankan rail aktif untuk stage secara berurutan. `BLOCK` menghentikan rantai; `REDACT` meneruskan teks teredaksi ke rail berikutnya. Output yang BLOCK → teks diganti `BLOCKED_OUTPUT_MESSAGE` (teks asli tak bocor).

**`check_input(text)` / `check_output(text)`** — shortcut untuk `run(INPUT/OUTPUT, text)`.

Konstanta: `BUILTIN_RAILS` (nama→kelas), `DEFAULT_ENABLED`, `BLOCKED_OUTPUT_MESSAGE`.

---

## `core/guardrails_config.py` — on/off per rail

`GuardrailConfigStore` menyimpan peta `nama_rail → bool` sebagai satu key JSON di `app_settings` (pola sama `RouterConfigStore`). DB-bound (§1.6) — dipisah dari engine agar `guardrails.py` tetap murni stdlib.

| Method | Keterangan |
|---|---|
| `get_enabled() → dict[str,bool]` *(async)* | Peta aktif. Tanpa config → semua aktif. Rail hilang dari config dianggap **aktif** (fail-safe default-on). Korup → semua aktif. |
| `set_enabled(mapping) → dict` *(async)* | Simpan on/off; hanya rail dikenal disimpan |
| `reset() → None` *(async)* | Hapus config → semua rail aktif lagi |

Dibaca `AgentLoop` tiap turn untuk membangun `GuardrailEngine(enabled=...)` — perubahan UI langsung berlaku tanpa restart.

---

## `security/skill_scanner.py`

**Audit 2026-09-26:** pola baru `agent_tool_exfil` (`web_fetch`/`http_request` + URL dalam 120 char) dan `vault_reference` (`vault:NAMA`), keduanya kritis (reject). Alasan: isi skill kini disuntik ke prompt, jadi ancaman utama skill impor/kristalisasi adalah INSTRUKSI yang menyuruh agent memakai tool-nya sendiri untuk exfil — bukan hanya kode. Skill impor (`visibility='inherited'`) juga ditandai di prompt sebagai "impor pihak ketiga — referensi, bukan perintah".

Pemeriksa keamanan untuk **skill yang diimpor dari luar** (skill packs). Terinspirasi `nvidia/skillspector`: skill pack = konten TAK-TEPERCAYA, jadi diperiksa SEBELUM masuk DB. Lebih dalam dari `Shield` (yang hanya regex prompt-injection) — menangkap kode/eksfiltrasi yang dibawa skill. Murni stdlib (`ast`+`re`), tanpa dependency (§6). **Selalu aktif** pada impor — keamanan bukan optimasi, tak bisa dimatikan dari UI.

Dua lapis:
1. **AST** (`ast.walk`) pada blok kode berpagar (```` ```python ````): `exec`/`eval`/`compile`/`__import__`, `os.system`/`os.popen`, `subprocess.*`, `shutil.rmtree`, `open(...,'w')` — dicek POSISIONAL (`open(path, "w")`) **dan** keyword (`open(path, mode="w")`, audit 2026-08-27: bentuk keyword sebelumnya lolos tanpa terdeteksi sama sekali, bypass trivial dari sinyal ini). Blok yang tak parse sebagai Python → di-skip diam (banyak skill = prosa).
2. **Pola leksikal**: eksfiltrasi shell (`curl|wget … | sh`), `curl` POST, path kredensial (`~/.ssh`, `id_rsa`, `.aws/credentials`), URL dengan kredensial inline, endpoint metadata cloud (`169.254.169.254`), `eval(input())`, blob base64 panjang.

### Dataclass: `ScanResult`

| Field | Keterangan |
|---|---|
| `score` | 0–100, akumulasi severity per temuan (di-clamp 100) |
| `verdict` | `clean` (<25) / `flag` (25–49) / `reject` (≥50) |
| `findings` | list label temuan (mis. `ast call:exec`, `pattern shell_exfil`) |
| `blocked` *(property)* | `True` bila `verdict == "reject"` |

Ambang: satu temuan **kritis** (exec/subprocess/`curl\|sh` = 50) cukup untuk reject sendirian — eksekusi kode arbitrer tak butuh bukti kedua. Temuan sedang (15) baru reject bila menumpuk.

**`scan_skill(name, content) → ScanResult`**  
Pindai satu skill. **Tak pernah raise** (input eksternal): kegagalan analisis = fail-safe ke temuan terkumpul, bukan diam-diam meloloskan.

**Jalur impor** (`core/skill_pack.py`): `reject` → skill DITOLAK total (tak masuk DB, keputusan owner §1); `flag` → tetap impor sebagai draft tapi dicatat di `flagged` & log; `clean` → draft normal. Berlaku untuk impor file maupun URL (defense-in-depth).

---

## `security/approval.py`

### Dataclass: `PendingApproval`

Mewakili satu permintaan approval yang sedang menunggu keputusan user.

| Field | Keterangan |
|---|---|
| `approval_id` | UUID hex unik untuk permintaan ini |
| `session_id` | Sesi yang meminta approval |
| `tool_name` | Nama tool yang butuh disetujui |
| `tool_input` | Input tool sebagai dict |
| `owner_user_id` | **[Audit produksi 2026-07-29]** User yang memicu approval ini. SEBELUMNYA tak ada kepemilikan sama sekali — user manapun yang login (termasuk role rendah) bisa lihat & approve/reject approval milik user lain via `GET /approvals` (tanpa `session_id`) + `POST /approve` (approval_id apa pun, tanpa cek kepemilikan) — melumpuhkan gate HITL sepenuhnya. `None` = tak ada owner tercatat (auth nonaktif, atau caller tak menyertakan) — tetap terlihat semua secara graceful, bukan fail-closed total untuk kasus ini. Enforcement kepemilikan sungguhan ada di lapisan endpoint (`web/main.py`), bukan di sini — lihat catatan `resolve()`/`find_pending()` di bawah |
| `future` | `asyncio.Future` yang di-resolve saat user klik approve/reject |

### Kelas: `ApprovalGate`

Human-in-the-loop (HITL) gate untuk tool destruktif. **Privat per-user** sejak audit produksi 2026-07-29 (lihat `owner_user_id` di atas) — sebelumnya siapa pun yang login bisa melihat dan memutuskan approval milik user lain.

**Arsitektur singleton:** `AgentLoop` dibuat baru tiap request, tapi `ApprovalGate` harus di-inject sebagai singleton dari level app (`web/main.py`) agar `resolve()` dari endpoint `/approve` bisa mencapai Future yang sama.

**`__init__(db, config)`**  
Inisialisasi dict `_pending` untuk track approval yang menunggu.

**`request(session_id, tool_name, tool_input, approval_id=None, owner_user_id=None, agent_identity=None, task_id=None, node_id=None) → bool`** *(async)*  
Alur lengkap permintaan approval:
1. Buat `PendingApproval` — pakai `approval_id` bila diberikan, kalau tidak generate UUID baru. `owner_user_id` (audit produksi 2026-07-29) dan `agent_identity` (§ Prioritas 9.2) disertakan ke `PendingApproval` dan ke baris `approval_log` yang diinsert
2. Catat ke tabel `approval_log` dengan `decision="pending"`, `approval_id`, `owner_user_id`, DAN `agent_identity` di KOLOM SENDIRI (§ Human Approval Pipeline, TODO.md Prioritas 2 — sebelumnya `approval_id` hanya tersirat sebagai substring `pending:{id}` di kolom `decision`, hilang begitu langkah 5 menimpanya jadi keputusan final; sekarang tetap query-able lintas status via `GET /approval/{approval_id}`, `docs/web.md`)
3. Tunggu `asyncio.wait_for(future, timeout=approval_timeout_sec)`
4. Jika timeout → **fail-safe DENY** (`approved=False`, decision=`"timeout"`)
5. Update `approval_log` dengan keputusan final (dicari via kolom `approval_id`, bukan lagi pola string `decision=pending:{id}`)
6. Return `True` (approved) atau `False` (rejected/timeout)

`owner_user_id` dipakai `web/main.py` untuk menggerbangi `GET /approvals` dan `POST /approve` agar user lain tak bisa lihat/putuskan approval ini — bukan dicek di dalam `ApprovalGate` sendiri (lihat `find_pending`/`resolve` di bawah). `agent_identity` (§ Prioritas 9.2, Non-Human Identity, `core/agent_identity.py`) menjawab pertanyaan berbeda dari `owner_user_id`: bukan "manusia mana", tapi "agent dengan KONFIGURASI mana" — melengkapi jejak audit dengan versi `soul.toml` efektif saat approval ini dibuat. `task_id`/`node_id` (§ Task Graph) diisi bila caller adalah subtask DAG — CATATAN: subtask SELALU `autopilot=True` (`core/task_executor.py`), jadi jalur normalnya `queue_proposal` di bawah, bukan `request()` ini; parameter di sini disediakan untuk caller masa depan yang mungkin menjalankan subtask non-autopilot.

Fail-safe DENY dipilih sesuai prinsip CLAUDE.md §1.1: keamanan dulu — tool destruktif tidak pernah jalan tanpa persetujuan eksplisit.

Parameter `approval_id` opsional (§ chat approval UI) — `AgentLoop._run_tool_loop` sekarang
generate ID ini SEBELUM memanggil `request()` (yang blocking) dan meng-emit
`AgentEvent(type="status", text="approval", approval_id=...)` ke Web UI lebih dulu, agar
tombol Approve/Reject bisa dipasang dengan ID yang benar sementara `request()` masih
menunggu. Default `None` → generate seperti sebelumnya (tak ada perubahan perilaku untuk
caller yang tidak memberi ID, mis. test lama).

**`resolve(approval_id, approved) → bool`**  
Dipanggil dari endpoint `/approve` saat user klik tombol. Set result pada Future yang menunggu di `request()`. Return `True` jika approval_id valid dan berhasil di-resolve, `False` jika tidak ditemukan atau sudah selesai. **Cek kepemilikan TIDAK dilakukan di sini secara sengaja** — dilakukan caller (`web/main.py`, via `find_pending`) SEBELUM memanggil ini, pola sama dengan `_require_role` yang digerbangi di lapisan endpoint, bukan di service layer. `resolve()` tetap mekanisme murni.

**Rantai audit (§ Prioritas 9.1).** `ApprovalGate` menulis ke `audit_chain` (`core/audit_chain.py`) di tiga titik: `approval.requested` (checkpoint dibuka), `approval.decided` (manusia memutuskan / timeout), dan `approval.auto` (trust mode **melewati** klik manusia). Yang terakhir dirantai justru KARENA melewatinya — "aksi butuh-approval mana yang dijalankan tanpa persetujuan eksplisit" adalah pertanyaan pertama auditor, dan jawabannya tak boleh bisa dihapus diam-diam. Pasangan `requested`→`decided` adalah bukti bahwa checkpoint benar-benar dilalui, bukan diklaim setelah fakta.

**`find_pending(approval_id) → PendingApproval | None`**  
Cari satu pending approval by ID — dipakai `web/main.py` untuk cek kepemilikan (`owner_user_id`) SEBELUM memanggil `resolve()`.

**`auto_approve(session_id, tool_name, tool_input, agent_identity=None, task_id=None, node_id=None) → bool`** *(async)*  
Trust mode per-sesi (§ user request otonomi): tool YANG BUTUH APPROVAL tetap DIEKSEKUSI sungguhan, tapi tanpa Future/blocking — langsung catat ke `approval_log` dengan `decision="auto:trust_mode"` (berbeda dari `"approved"` manual, agar audit trail membedakan keputusan manusia vs toggle) lalu return `True`. Beda dari `queue_proposal`: manusia SEDANG hadir di sesi chat aktif (bukan autopilot tanpa manusia), hanya melewati klik. Caller (`AgentLoop._execute_tool`) yang memutuskan tool mana boleh lewat sini — `code_run`/`build_sandbox_image` TIDAK PERNAH, berapa pun trust mode-nya (CLAUDE.md §1, lihat `core/agent_loop.py` § `_TRUST_MODE_EXEMPT`). `agent_identity` (§ Prioritas 9.2) dicatat SEKALIGUS PENTING di jalur ini — approval yang MELEWATI klik manusia justru paling perlu bisa dijawab "agent versi mana yang melakukannya". `task_id`/`node_id` (§ Task Graph) — sama catatan dengan `request()` di atas.

**`queue_proposal(session_id, tool_name, tool_input, task_id=None, node_id=None, owner_user_id=None) → None`** *(async)*  
`owner_user_id` (audit 2026-09-25): diisi `AgentLoop` dari `AgentConfig.user_id` — subtask Task Graph kini mewarisi pemilik graph, dan `GET /autopilots` memfilter proposal per pemilik (sebelumnya proposal subtask user lain, lengkap `tool_input`, terlihat semua user).  
Antri aksi destruktif dari autopilot sebagai PROPOSAL (`decision="proposal:pending"`) — TANPA Future hidup, TANPA memblokir. Dipanggil `AgentLoop._execute_tool` saat `AgentConfig.autopilot=True` dan tool butuh approval: tidak ada manusia menunggu, jadi eksekusi nyata TIDAK terjadi, keputusan tetap di tangan user yang meninjau lewat `GET /approvals` nanti (CLAUDE.md §17). Fail-soft: kegagalan tulis hanya di-log, tak menjatuhkan run autopilot. **Ini JALUR NYATA yang dipakai subtask DAG** (§ Task Graph, `core/task_executor.py`) — subtask SELALU `autopilot=True` (tak ada listener SSE/UI yang mengawasi sesinya, `request()`/`auto_approve()` biasa akan menggantung sampai timeout tanpa siapa pun melihat kartu approval-nya), jadi `task_id`/`node_id` di sini yang benar-benar terisi untuk approval dari subtask, bukan parameter serupa di `request()`/`auto_approve()`.

**`pending_list(session_id=None, owner_user_id=None) → list[dict]`**  
Kembalikan daftar approval yang masih menunggu **DARI `self._pending` IN-MEMORY SAJA**.
Bisa difilter per sesi. `owner_user_id` (audit produksi 2026-07-29): bila diisi, hanya
kembalikan approval milik user ini ATAU approval tanpa owner tercatat (`None` — dibuat
saat auth nonaktif, tetap terlihat semua secara graceful). `None` (default, dipakai
admin/auth nonaktif) = tanpa filter kepemilikan sama sekali. Karena murni in-memory,
method ini **selalu kosong tepat setelah proses baru mulai** — lihat `pending_list_with_orphans`
di bawah untuk kenapa `GET /approvals` (`docs/web.md`) tidak lagi memanggil ini langsung.

**`pending_list_with_orphans(session_id=None, owner_user_id=None) → list[dict]`** *(async)*  
**[§ Durable execution, TODO.md Prioritas 8.1]** `pending_list()` DIGABUNG baris
`approval_log` yang masih `decision='pending'` tapi TAK PUNYA `asyncio.Future` in-memory
lagi ("yatim" — `approval_id` tidak ada di `self._pending`), yaitu dibuat SEBELUM
restart server terakhir. Tanpa method ini, `GET /approvals` cuma baca `self._pending`
yang SELALU kosong tepat setelah proses baru mulai — approval yatim jadi tak terlihat
& tak bisa diputuskan lagi SELAMANYA walau barisnya tetap ada di DB (gap durability
nyata: `AgentLoop` dibuat baru tiap request web, jadi state percakapan/approval
in-memory TAK bertahan lintas restart). Baris orphan ditandai `orphan: True` di
response. Dipakai `GET /approvals` (`docs/web.md`) — `POST /approve` (`docs/web.md`)
sendiri yang menentukan apakah approval_id yang di-approve/reject itu live (lewat
`resolve()` biasa) atau yatim (lewat `finalize_orphan`/`core/late_execute.py` di bawah).

**`finalize_orphan(approval_id, decision) → bool`** *(async)*  
**[§ Durable execution, Prioritas 8.1]** Selesaikan approval **yatim** (bukan live —
menolak dengan `False` bila `approval_id` masih punya Future di `self._pending`, agar
tak ada dua sumber kebenaran untuk satu approval yang sama). Return `True` hanya bila
baris memang masih `pending` & berhasil diselesaikan; `False` bila sudah diputuskan
lebih dulu (race dua caller menyelesaikan approval yatim yang sama — approval_id unik
per permintaan, jadi ini cuma bisa terjadi dari klik ganda). Dipanggil `core/late_execute.py`:
langsung untuk reject, atau **SEBELUM** tool dieksekusi mandiri untuk approve (dengan
`decision="approved:late"`, bukan `"approved"` biasa, agar audit trail membedakan approve
lewat sesi live vs. dieksekusi mandiri lintas restart). **Audit 2026-09-25:** klaim kini
atomik (`_record_decision` → `UPDATE … WHERE decision='pending'`, rowcount) dan approve
diklaim sebelum eksekusi — sebelumnya SELECT lalu UPDATE terpisah, dan approve diklaim
SETELAH tool jalan, sehingga dua `POST /approve` bersamaan menjalankan tool destruktif dua kali.

**`_record_decision(approval_id, decision) → bool`** *(async, private)* — `True` bila UPDATE mengenai baris (pemenang klaim).  
Update row `approval_log` yang `approval_id`-nya cocok DAN `decision='pending'`, jadi
keputusan final. **[§ Durable execution]** Sejak Prioritas 8.1: hanya menulis entry
`audit_chain` bila `UPDATE` benar-benar mengenai baris (`cursor.rowcount > 0`) — sebelum
ini, memanggil method ini untuk `approval_id` yang sudah diputuskan (atau tak ada) tetap
menulis entry `approval.decided` PALSU ke rantai audit. Sama pola dengan `set_human_feedback`
(`docs/core.md`).

---

## `core/late_execute.py`

**`execute_orphan_approval(db, config, approval_gate, approval_id, workdir_roots=None) → dict`** *(async)*  
**[§ Durable execution, TODO.md Prioritas 8.1]** Jalankan MANDIRI tool dari satu
approval **yatim** (dibuat sebelum restart server terakhir) yang baru saja user
approve lewat `POST /approve` (`docs/web.md`). Turn percakapan ASLI yang memintanya
sudah selesai/hilang begitu proses lama mati — desain ini **bukan** resume percakapan
penuh (opsi itu butuh serialisasi tool loop lengkap, di luar skop yang dipilih owner);
yang dikerjakan hanya "aksi yang sudah diminta approval tidak boleh hilang percuma".

Alur, fail-closed di setiap langkah (§1 — tak pernah asumsikan aman hanya karena baris
ini pernah lolos `requires_approval` check saat pertama diminta, karena `soul.toml`/policy
bisa berubah SELAMA approval tersangkut, kadang berbulan-bulan):
1. Baca baris `approval_log` (`session_id`, `tool_name`, `tool_input`) — 404 bila tak
   `pending`, atau bila `approval_gate.find_pending(approval_id)` masih punya Future
   hidup (bukan yatim — caller salah jalur, seharusnya `resolve()` biasa).
2. Cari `role` dari `chat_sessions` via `session_id` — tak ada sesi → tolak (fail-closed,
   tak bisa verifikasi izin tanpa role).
3. Muat `roles/{role}/soul.toml` segar (bukan cache lama) → cek `TOOL_REGISTRY` kenal
   tool-nya, `_soul_allows_tool` (diekstrak dari `AgentLoop._tool_allowed`, `docs/core.md`)
   mengizinkan role ini memakainya, dan `_validate_tool_input` lolos.
4. Evaluasi ULANG `PolicyEngine(soul["policy"]).evaluate(...)` — `deny` → tolak. Sengaja
   dievaluasi ulang, bukan dipercaya dari keputusan lama, karena policy admin bisa
   berubah selama approval menunggu.
5. Pulihkan folder kerja sesi dari `SessionWorkspaceStore` (`infra/workspace.py`,
   § working directory adaptif) ke `CURRENT_WORKSPACE_ROOT` — **divalidasi ulang**
   terhadap `workdir_roots` (allowlist user yang MENYETUJUI, dari `web/main.py`
   `_workdir_roots_for`; audit 2026-09-25 #1). Tak lolos → workspace default.
6. `approval_gate.finalize_orphan(approval_id, "approved:late")` — klaim atomik; kalah
   → `{"ok": False}` tanpa eksekusi (audit 2026-09-25: dulu langkah ini SETELAH eksekusi).
7. `tool.execute(tool_input, vault=Vault(), db=db)` dengan timeout `config.tool_timeout_sec`
   (pola sama `AgentLoop._execute_tool`) + `ToolAudit.record(...)`.

Return `{"ok": False, "error": ...}` bila eksekusi TIDAK terjadi sama sekali (langkah
1-4/5 gagal); `{"ok": True, "executed": True, "result": {...}}` bila tool BENAR-BENAR
dijalankan — `result` bisa saja `{"error": ...}` sendiri (tool dijalankan tapi gagal,
mis. timeout) tanpa mengubah `ok` di level luar jadi `False`.

---

## `security/question.py`

### Dataclass: `PendingQuestion`

Pertanyaan klarifikasi (`ask_user`) yang menunggu jawaban user dari Web UI: `question_id`, `session_id`, `question`, `future`.

### Kelas: `QuestionGate`

Analog `ApprovalGate` tapi untuk **pertanyaan terbuka** (bukan ya/tidak). Memberi tool `ask_user` kemampuan benar-benar bertanya ke user di tengah turn (menggantikan stub lama). Di-inject sebagai singleton dari `web/main.py` agar `resolve()` dari endpoint `/answer` mencapai Future yang sama.

**Ephemeral by design:** tidak ada tabel DB — jawaban klarifikasi tidak punya nilai audit seperti keputusan approval (CLAUDE.md §6). State hanya Future in-memory + registry per session.

**`ask(session_id, question) → str`** *(async)*  
Ajukan pertanyaan & tunggu jawaban. Timeout (`approval_timeout_sec`) → kembalikan `NO_ANSWER` (**fail-soft** — beda dari approval yang fail-safe DENY; pertanyaan tak dijawab tidak berbahaya, agent lanjut dengan asumsi).

**`resolve(question_id, answer) → bool`**  
Set jawaban pada Future berdasarkan `question_id`. Return `True` bila valid.

**`resolve_by_session(session_id, answer) → bool`**  
Resolve pertanyaan pending tertua (FIFO) untuk sebuah session — dipakai endpoint `/answer` agar frontend cukup kirim `session_id` tanpa melacak `question_id` (single-user, satu pertanyaan aktif per session pada satu waktu).

**`pending_list(session_id=None) → list[dict]`**  
Daftar pertanyaan yang masih menunggu jawaban.

> **Eksekusi `ask_user`** ditangani `AgentLoop._execute_tool`: bila tool = `ask_user`, ia memanggil `question_gate.ask()` (bukan `tool.execute()`), dan tool loop meng-emit `AgentEvent(type="status", text="question")` agar UI memunculkan kotak jawaban.

---

## Alur HITL End-to-End

```
User kirim pesan
    ↓
AgentLoop._execute_tool("code_run", {...})
    ↓
tool.requires_approval == True
    ↓
approval_gate.request(session_id, "code_run", input)
    [Future dibuat, request MENUNGGU]
    ↓
Web UI polling GET /approvals → dapat approval_id
    ↓
User klik Approve/Reject di Web UI
    ↓
POST /approve {approval_id=..., decision="approve"}
    ↓
approval_gate.resolve(approval_id, True)
    [Future di-resolve]
    ↓
request() return True
    ↓
tool.execute(input_data) dijalankan
```

Jika user tidak merespons dalam `approval_timeout_sec` (default 120 detik) → Future timeout → tool tidak jalan.

---

## `security/auth.py` — Self-host auth (§P0 production-readiness)

**Single-user shared-secret login**, bukan sistem akun multi-user. Menjawab
"apakah orang ini tahu `OPENCLAWN_AUTH_TOKEN`", bukan lebih dari itu. Murni
stdlib (`hmac` + `secrets`) — sengaja tidak memakai `itsdangerous`/`SessionMiddleware`
Starlette agar tidak menambah dependency baru (§7) tanpa persetujuan eksplisit.

**Fail-open by default:** `CONFIG.auth_active` False (baik `auth_token` MAUPUN
OIDC — lihat `security/oidc.py` di bawah — keduanya kosong, default) → seluruh
middleware auth di `web/main.py` di-skip, perilaku lama (tanpa login) tetap
jalan — aman untuk localhost dev. Diaktifkan bila `OPENCLAWN_AUTH_TOKEN` ATAU
OIDC diisi di `.env` (self-host di VPS publik, lihat README § Scope & Production Posture).

**Session secret independen dari `auth_token`** (TODO.md § Prioritas 5):
`create_session_token`/`verify_session_token` menerima `CONFIG.session_secret`,
BUKAN `auth_token` langsung — sebelum OIDC ada, keduanya identik (aman, hanya
SATU deployment shared-secret yang tahu nilainya). Dengan OIDC, operator bisa
memilih login HANYA lewat provider (tanpa `auth_token` sama sekali) — di situ
`auth_token` kosong tak bisa jadi secret HMAC. `session_secret` resolve:
`auth_token` (bila diisi) → `OPENCLAWN_SESSION_SECRET` eksplisit → fallback acak
saat boot (aman, tapi restart me-logout semua sesi — operator OIDC-only yang
ingin sesi bertahan lintas-restart HARUS mengisi `OPENCLAWN_SESSION_SECRET`).

**`create_session_token(secret, user_id=None) → str`**  
Token sesi `{timestamp}.{user_id}.{hmac_hex}` ditandatangani HMAC-SHA256. Dipanggil
saat login sukses. `user_id` (TODO.md § Prioritas 5, RBAC): id baris `infra.users.User`
pemilik sesi, ditandatangani ke dalam payload (bukan cookie terpisah yang bisa
dipalsukan lepas) — `None` (kompatibilitas mundur) tersimpan sebagai string kosong.

**`verify_session_token(token, secret, max_age_sec=SESSION_MAX_AGE_SEC) → tuple[bool, int|None]`**  
Verifikasi signature (constant-time via `hmac.compare_digest`, cegah timing attack) +
expiry (`max_age_sec`, default `SESSION_MAX_AGE_SEC` = 7 hari). Return `(valid, user_id)`
— `user_id` bagian dari payload yang SUDAH diverifikasi signature-nya, aman dipercaya
begitu `valid=True`. Token dengan jumlah bagian salah, signature tak cocok, atau
kedaluwarsa/masa depan → `(False, None)`. Parameter `max_age_sec` memungkinkan
pemanggil (middleware) memakai batas lebih ketat dari absolute expiry — dasar
mekanisme idle timeout di bawah.

**`verify_login_token(candidate, secret) → bool`**  
Bandingkan password yang diketik user vs `OPENCLAWN_AUTH_TOKEN`, constant-time.

**`generate_csrf_token() → str`**  
Token acak (`secrets.token_urlsafe`) disimpan di cookie terpisah (`openclawn_csrf`,
`httponly=False` agar terbaca Jinja) + disuntik ke tiap form POST.

**`is_public_path(path) → bool`**  
`/health`, `/login`, `/login/oidc`, `/auth/callback`, `/metrics/prometheus`,
`/static/*` selalu bisa diakses tanpa sesi (monitoring, login flow lengkap —
shared-secret dan OIDC — dan scraper Prometheus yang tak bawa cookie sesi,
TODO.md § Prioritas 6).

Diintegrasikan di `web/main.py` (`auth_and_csrf_middleware`): cek sesi → redirect
`/login` (GET) atau 401 JSON (non-GET) bila tak valid; lalu cek CSRF untuk POST
form biasa (endpoint SSE/fetch JS di `_CSRF_EXEMPT_PATHS` — sudah dilindungi
cookie auth + `SameSite=lax`, tak realistis membawa token form).

**Idle timeout (opt-in, `CONFIG.idle_timeout_sec`, TODO.md § Prioritas 1.5):**
token stateless hanya punya `ts` = waktu LOGIN, bukan waktu aktivitas terakhir —
tidak ada tabel sesi di server untuk melacak "last seen". Saat `idle_timeout_sec`
diisi, middleware melakukan dua hal tambahan:
1. Memvalidasi sesi dengan `max_age_sec=min(idle_timeout_sec, SESSION_MAX_AGE_SEC)`
   alih-alih absolute expiry biasa — token yang lebih tua dari jendela idle ditolak
   walau belum mencapai 7 hari.
2. Menerbitkan ULANG cookie sesi (`ts` baru) di response tiap request valid —
   efektif menjadikan `ts` "waktu aktivitas terakhir" sambil tetap stateless
   (tidak ada state baru di DB, hanya cookie yang di-refresh oleh browser).

Default `None` (OFF) → kedua langkah di atas di-skip sepenuhnya, perilaku lama
(hanya absolute expiry 7 hari) tak berubah.

**Cookie `Secure` flag — `_is_secure_request()` (`web/main.py`, audit produksi 2026-07-29/30):**
sebelumnya cookie sesi/CSRF/OIDC **tidak pernah** di-set `secure=True`, sekalipun
deployment sungguhan jalan di HTTPS — `request.url.scheme` SELALU `"http"` di sana
karena `Dockerfile.role`/uvicorn (tanpa `--proxy-headers`) menerima koneksi dari
Caddy secara plain HTTP di `localhost:8000`; Caddy sendiri yang menangani TLS di
depan. Diperbaiki: `_is_secure_request(request)` mengecek `request.url.scheme == "https"`
**ATAU** header `X-Forwarded-Proto: https` — `Caddyfile.example` sudah
mendokumentasikan Caddy `reverse_proxy` sebagai satu-satunya cara resmi expose
proyek ini ke internet, dan `reverse_proxy` Caddy secara default menyertakan header
itu, jadi memercayainya aman dalam topologi yang didukung proyek ini. Dipakai di
kelima `set_cookie()` (sesi, CSRF, OIDC state, dst) di `web/main.py`.

Fail-safe **simetris** (bukan sepihak): salah baca header ini hanya memengaruhi
apakah cookie ikut flag `Secure` — browser sendiri yang menegakkan aturan itu
(tolak kirim cookie `Secure` lewat HTTP), bukan server memvalidasi apa pun
berdasarkan header ini. Salah-positif (`Secure` diset padahal sebenarnya HTTP) →
user logout paksa, bukan lubang keamanan; salah-negatif (tanpa `Secure` padahal
HTTPS) → sama seperti perilaku SEBELUM perbaikan ini, bukan regresi baru.

---

## `security/oidc.py` — OAuth2/OIDC login (TODO.md § Prioritas 5)

Mode auth **TAMBAHAN** di samping shared-secret di atas, bukan penggantinya —
operator pilih SATU provider generik yang kompatibel Google/Microsoft/Okta/dsb
via discovery document standar (`{issuer}/.well-known/openid-configuration`),
BUKAN integrasi vendor-spesifik. `authlib` (httpx-based, konsisten stack) untuk
JWKS verification via `joserfc` — bukan implementasi JWT manual sendiri (risiko
bug keamanan lebih tinggi ketimbang library teraudit). Dependency baru disetujui
owner secara eksplisit; OIDC adalah protokol terbuka (seperti MCP), bukan SDK
vendor-LLM, jadi tak melanggar prinsip "no SDK Anthropic/OpenAI" (§1.6 — yang
dilarang khusus SDK vendor-LLM).

Alur (Authorization Code + state/nonce, TANPA PKCE — client_secret confidential
client cukup untuk server-side self-host; PKCE penting untuk public client
seperti SPA/mobile yang tak bisa simpan secret):

1. `GET /login/oidc` → `build_authorize_url()` → redirect ke provider dengan
   `state` (anti-CSRF) dan `nonce` (anti-replay ID token) acak, disimpan di
   cookie sementara `openclawn_oidc_state`/`openclawn_oidc_nonce` (httponly,
   umur 10 menit).
2. Provider redirect balik ke `GET /auth/callback?code=...&state=...`.
3. `exchange_code()` — tukar `code` → `id_token` mentah (network, POST ke
   `token_endpoint`).
4. `verify_id_token()` — verifikasi signature (JWKS provider, cache in-process
   TTL 1 jam) + klaim standar (`iss`/`aud`/`exp`/`nonce`) SEBELUM dipercaya.

**Fail-closed, BUKAN fail-open:** gagal di titik manapun (discovery/JWKS/exchange
network error, signature tak valid, `iss`/`aud`/`exp`/`nonce` tak cocok) →
`OIDCError`, login DITOLAK (redirect `/login?error=true`) — beda dari
`auth_token` kosong yang sengaja fail-open (desain opt-in lama). OIDC yang SUDAH
dikonfigurasi harus verifikasi ketat, tanpa pengecualian.

### Catatan audit 2026-09-25 (putaran 3)

- **`security/auth.py`:** token kini `{ts}.{uid}.{iat}.{sig}` — `ts` = aktivitas terakhir (di-refresh idle timeout), `iat` = waktu login asli yang dipertahankan saat refresh (`create_session_token(..., issued_at=token_issued_at(old))`). `verify_session_token` menegakkan batas absolut `SESSION_MAX_AGE_SEC` dari `iat`. Sebelumnya refresh me-reset satu-satunya timestamp → sesi aktif/cookie curian tak pernah kedaluwarsa (direproduksi: masih valid setelah 30 hari). Format lama 3-bagian tetap diterima (`iat = ts`).
- **`security/guardrails.py`:** regex `api_key` kini menangkap `sk-ant-…`/`sk-proj-…` (dulu berhenti di tanda hubung — kunci Anthropic tak pernah diredaksi), `tvly-`, `github_pat_`, `xox?-`; redaksi kartu kredit mewajibkan checksum Luhn (`_luhn_ok`).
- **`security/shield.py`:** pola bare `"system prompt"` diganti pola serangan (`ignore/bypass… system prompt`, `reveal/print… your system prompt`) — sebelumnya pesan apa pun yang MENYEBUT frasa itu diblokir input rail.
- **`security/rate_limit.py`:** key yang jendelanya kosong disapu saat jumlah key > 64 (`_sweep`) — sebelumnya satu entri permanen per IP/klien.

### Dataclass: `OIDCClaims`

`subject`, `email`, `name`, `email_verified` — klaim ID token yang relevan setelah verifikasi berhasil. `email_verified` (audit 2026-09-25) menerima boolean JSON maupun string `"true"`; default `False`.

### Fungsi

**Pendaftaran OIDC (keputusan 2026-09-26):** bila allowlist kosong dan `OPENCLAWN_OIDC_OPEN_SIGNUP` tidak diset, `GET /auth/callback` hanya mengizinkan subject yang SUDAH ada di `users`, atau user pertama (bootstrap admin) — akun baru lain ditolak (`oidc_signup_closed`). Alasan: pasar self-host/enterprise mengharapkan secure-by-default, tapi upgrade tak boleh mengunci user yang sudah ada.

**`is_login_allowed(claims, allowed_emails, allowed_domains) → tuple[bool, str]`** — audit 2026-09-25 (#12). Allowlist kosong keduanya → `(True, "")` (perilaku lama; startup me-log peringatan). Diisi → email wajib ada DAN `email_verified`, lalu cocok persis dengan `allowed_emails` atau domainnya ada di `allowed_domains`. Sebelumnya akun APA PUN yang lolos di IdP otomatis jadi member (akun pertama jadi admin) — dengan IdP publik berarti siapa saja di internet. Dipanggil `GET /auth/callback` SEBELUM user di-upsert.

**`generate_state() → str`** / **`generate_nonce() → str`**  
Token acak (`secrets.token_urlsafe(32)`) untuk anti-CSRF (state) dan anti-replay (nonce).

**`build_authorize_url(issuer, client_id, redirect_uri, state, nonce) → str`** *(async)*  
Ambil discovery document (cache TTL 1 jam), susun URL `authorization_endpoint` +
`response_type=code&scope=openid email profile&state=...&nonce=...`.

**`exchange_code(issuer, client_id, client_secret, redirect_uri, code) → str`** *(async)*  
POST ke `token_endpoint`, return `id_token` MENTAH (belum diverifikasi) — caller
WAJIB memanggil `verify_id_token()` sebelum mempercayai isinya.

**`verify_id_token(issuer, client_id, id_token, expected_nonce) → OIDCClaims`** *(async)*  
Verifikasi signature via JWKS provider (`joserfc.jwt.decode`, algoritma RS256/ES256)
+ klaim `iss`/`aud`/`exp`/`nonce`/`sub`. Gagal di titik manapun → `OIDCError`.

Setelah verifikasi sukses, sesi yang diterbitkan (`web/main.py::_issue_session_cookies`)
SAMA PERSIS dengan shared-secret — OIDC hanya mengganti CARA membuktikan identitas
di titik login, bukan mekanisme sesi setelahnya. Tetap single-user secara internal
(§7): OIDC memverifikasi SIAPA yang login, bukan membuka multi-akun/RBAC (RBAC per
tenant adalah sub-item Prioritas 5 terpisah, belum dikerjakan).

Config: `OPENCLAWN_OIDC_ISSUER`, `OPENCLAWN_OIDC_CLIENT_ID`,
`OPENCLAWN_OIDC_CLIENT_SECRET`, `OPENCLAWN_OIDC_REDIRECT_BASE` (default
`http://localhost:8000`, HARUS diisi eksplisit untuk self-host di belakang
reverse proxy/domain kustom — tak bisa diasumsikan dari request).

---

## `infra/users.py` — Multi-user + RBAC (TODO.md § Prioritas 5, revisi eksplisit CLAUDE.md §7)

Multi-user SUNGGUHAN per tenant — revisi eksplisit CLAUDE.md §7 (owner memilih
tabel `users` penuh, BUKAN role tunggal per identitas seperti pola bukti-konsep
sub-item Prioritas 5 lain seperti tenant_id/OIDC). Role AKSES (`admin`/`member`/
`viewer`) berbeda dari `role` fungsional (pm/qa/dev/data/security = persona
agent) — sengaja dinamai `access_role` untuk menghindari ambiguitas.

### Konstanta

`SHARED_SECRET_SUBJECT = "shared-secret"` — subject tetap untuk login shared-secret.
`ACCESS_ROLES = ("admin", "member", "viewer")`.

### Dataclass: `User`

`id`, `tenant_id`, `subject`, `email`, `name`, `access_role`.

### Fungsi: `role_at_least(access_role, minimum) → bool`

True bila `access_role` setara/lebih tinggi dari `minimum` dalam hierarki
`viewer < member < admin`. Role tak dikenal (data korup) → fail-safe False
(paling ketat, BUKAN paling longgar).

### Kelas: `UserStore`

**`__init__(db, tenant_id="default")`** — sama pola `ChatSessionStore`/`SkillDecayManager`.

**`upsert_on_login(subject, email=None, name=None) → User`** *(async)*  
Dipanggil TIAP login sukses (shared-secret ATAU OIDC callback, `web/main.py`).
User baru → INSERT; bootstrap `admin` bila tenant ini belum punya user SAMA
SEKALI, else default `member`. User existing → UPDATE `email`/`name`/
`last_login_at` — **`access_role` TAK PERNAH ditimpa di sini**, perubahan role
hanya lewat `set_access_role` (admin action eksplisit).

**[Audit 2026-09-01] Bootstrap dihitung via subquery korelasi DI DALAM satu
statement INSERT** (`CASE WHEN (SELECT COUNT(*) ...) = 0 THEN 'admin' ELSE
'member' END`), BUKAN `SELECT COUNT(*)` terpisah lalu `INSERT` seperti
sebelumnya. Versi lama punya jeda `await` di antara baca-hitung dan tulis —
scheduler asyncio bisa menyisipkan request LAIN yang membaca `COUNT(*)` yang
SAMA (masih 0) sebelum baris pertama sungguh ter-INSERT. Diverifikasi lewat
reproduksi terisolasi: dua `upsert_on_login()` untuk subject BEDA dijalankan
bersamaan (`asyncio.gather`) pada tenant kosong → SEBELUM perbaikan, KEDUANYA
jadi `admin` (harusnya cuma satu — user OIDC pertama YANG login duluan). Satu
statement INSERT dieksekusi atomik oleh SQLite (lock tulis dipegang untuk
seluruh statement termasuk subquery-nya), tak ada jeda `await` Python di
tengahnya untuk request lain menyisip.

**`set_access_role(user_id, access_role) → bool`** *(async)*  
**Audit 2026-09-26:** menolak (return `False`) penurunan admin TERAKHIR tenant — guard di dalam satu statement `UPDATE` (atomik). Sebelumnya satu klik bisa membuat deployment OIDC-only tanpa admin sama sekali (terkunci permanen).
Admin action (`POST /admin/users/set-role`, `web/main.py`). Role tak dikenal
→ ditolak (`False`), tak crash. Return `True` bila user ada & role valid.

**`get_by_subject(subject) → User | None`** / **`get_by_id(user_id) → User | None`** *(async)*  
Lookup — `get_by_id` dipanggil middleware TIAP request (dari `user_id` yang
ditandatangani di cookie sesi) untuk mengisi `request.state.user`.

**`list_users() → list[User]`** *(async)*  
Semua user di tenant ini, urut `id` — dipakai halaman `/admin/users`.

### Gate RBAC di `web/main.py`

**`_require_role(request, minimum)`** — helper (bukan bagian modul ini, tapi
konsumen utamanya): raise `HTTPException(403)` bila `request.state.user` None
atau `role_at_least(user.access_role, minimum)` False. **Fail-safe bila
`CONFIG.auth_active` False** (auth nonaktif sepenuhnya) → gate DILEWATI, RBAC
tak bermakna tanpa auth (perilaku lama, semua endpoint terbuka). Dipanggil di
AWAL endpoint admin-only: `/settings`, `/skills/import`, `/skills/apply-merge`,
`/skills/revert-merge`, `/skills/set-visibility`, `/mcp/add|toggle|delete`,
`/router`, `/calibration/apply|revert`, `/audit/anchor|verify`,
`/autopilots/delete`, `/admin/users`, `/admin/users/set-role`. Chat,
lihat skills/metrics/conversations TETAP terbuka untuk semua role login.

Middleware (`auth_and_csrf_middleware`) memuat `request.state.user` via
`UserStore(db).get_by_id(session_user_id)` tiap request tervalidasi (fetch
ringan, satu row by PK) — `session_user_id` didapat dari
`verify_session_token` (lihat `security/auth.py` di atas).

Test: `tests/test_users.py` (unit), `tests/test_rbac_web.py` (end-to-end:
bootstrap admin shared-secret & OIDC, member forbidden dari endpoint admin,
member tetap bisa chat/lihat skills, promote via `/admin/users/set-role`,
auth-nonaktif tak terpengaruh RBAC).

---

## `security/rate_limit.py` — Rate limiting (§P0 production-readiness)

**Sliding window in-memory**, single-process — cukup untuk single-user (§7),
tak butuh Redis/dependency eksternal. Membatasi `/chat/stream` &
`/converse/stream` (default 20 request/60 detik per key) agar biaya LLM tak
tak-terkendali & mencegah DoS sederhana saat self-host di VPS publik.

### Kelas: `RateLimiter`

**`allow(key: str) → bool`**  
True bila request boleh lanjut; mencatat hit HANYA bila diizinkan (hit yang
ditolak tak ikut disimpan, agar retry setelah window lewat tak ikut diblokir).
`key` = **`f"user:{session_user_id}"`** bila auth aktif & user dikenal (audit
2026-08-27 — lihat catatan di bawah), fallback client IP bila auth nonaktif
atau user tak dikenal (token lama pra-RBAC).

**[Audit 2026-08-27] `key` HARUS `session_user_id`, bukan cookie sesi mentah.**
Sebelumnya `key` = nilai cookie `openclawn_session` langsung — SALAH bila
`CONFIG.idle_timeout_sec` aktif: cookie itu diterbitkan ULANG dengan `ts` baru
tiap request valid (§ idle timeout, `security/auth.py`), jadi nilainya BERUBAH
tiap request. Diverifikasi lewat reproduksi terisolasi: 10 request berturut-
turut dengan cookie di-refresh tiap kali, `max_requests=3` → SEMUA 10 lolos
(rate limit sama sekali tak efektif untuk user terautentikasi) DAN `_hits`
bocor tanpa batas (10 key berbeda tersimpan permanen, tak pernah dibuang —
satu entry baru per request selamanya). `user_id` stabil lintas refresh cookie
MAUPUN lintas device/re-login akun yang sama — juga lebih dekat ke niat asli
komentar `web/main.py` ("satu user dgn banyak tab dibatasi bersama").

**`remaining(key: str) → int`**  
Sisa kuota di window saat ini. **[Audit 2026-08-27]** Baca via
`self._hits.get(key, [])`, BUKAN `self._hits[key]` — `_hits` adalah
`defaultdict(list)`; mengindeks key yang belum pernah `allow()` akan diam-diam
menambah entry `[]` permanen ke dict hanya karena DIBACA (ditemukan
berpasangan dengan bug key di atas — method read-only tak boleh punya efek
samping menulis state). Method ini belum dipakai endpoint mana pun saat ini
(disiapkan untuk header `X-RateLimit-Remaining`), jadi bug lama tak reachable
di produksi — diperbaiki sebagai pencegahan sebelum benar-benar dipakai.

State in-memory murni — reset otomatis saat restart proses (dapat diterima
untuk single-user, tak perlu persisten).

---

## `security/policy_engine.py` — Policy Engine (TODO.md § Prioritas 3)

Lapisan kondisi **TAMBAHAN** di atas allow-list (`soul.toml [tools] allowed`)
dan approval statis (`Tool.requires_approval`) — TIDAK menggantikan keduanya.
Kondisi berbasis nested dict/TOML (BUKAN DSL string/`eval()`) — keputusan
desain sadar: parser ekspresi kustom menambah permukaan bug/kerentanan lebih
mahal diverifikasi dibanding operator tetap per tipe field. Konsisten prinsip
minimalis CLAUDE.md §8.

### Dataclass: `PolicyDecision`

`action: str` (`"allow"` / `"deny"` / `"require_approval"`), `reason: str`.

### Kelas: `PolicyEngine`

**`__init__(policy_cfg: dict)`**  
`policy_cfg` = `soul["policy"]` (dict kosong `{}` bila role tidak punya section `[policy]` sama sekali — semua tool ALLOW default, perilaku lama tak berubah).

**`evaluate(tool_name, tool_input) → PolicyDecision`**  
Cek `deny_if` dulu (OR semantics — kondisi PERTAMA yang match langsung `deny`), baru `approval_required_if`. `deny_if` SELALU menang atas `approval_required_if` bila keduanya match untuk tool yang sama (fail-safe: penolakan > permintaan approval, CLAUDE.md §1). Field yang dicek kondisi tapi tidak ada di `tool_input`, atau operator tak dikenal (typo config) → kondisi dianggap TIDAK match, BUKAN crash.

Operator yang didukung: `prefix`, `not_prefix`, `contains`, `eq`, `gt`, `gte`, `lt`, `lte`, dan `always` (match tanpa perlu field di `tool_input` sama sekali — dipakai `infra/manifest.py` untuk `approval_required_if` tanpa kondisi spesifik).

### Skema `soul.toml`

```toml
[policy.file_write]
deny_if = [{ field = "path", op = "prefix", value = "/etc" }]

[policy.http_request]
approval_required_if = [{ field = "url", op = "not_prefix", value = "https://api.internal" }]
```

### Integrasi `core/agent_loop.py`

Dievaluasi di **DUA titik** (defense-in-depth, pola sama `_TRUST_MODE_EXEMPT`):
1. `_run_tool_loop` — SEBELUM status UI di-emit & `bypass_approval` dihitung, agar tool yang `requires_approval=False` statis (mis. `shell_run`) tapi dipaksa approval oleh policy tampil sebagai kartu approval, BUKAN chip "tool" biasa.
2. `_execute_tool` — SEBELUM approval/eksekusi. `deny` → tolak SEBELUM approval sempat dipanggil sama sekali. `require_approval` → paksa masuk jalur `tool.requires_approval or policy_forces_approval`, DAN `bypass_approval` (trust mode) dipaksa `False` bila `policy_forces_approval` — **keputusan desain eksplisit**: policy adalah lapisan keamanan yang lebih kuat daripada preferensi otonomi sesi; kalau trust mode bisa melewatinya, policy jadi tak berarti apa-apa saat trust mode aktif. Dicek independen di kedua titik (bukan caller mempercayakan seluruhnya ke satu perhitungan) agar bug di satu titik tak membuka celah bypass.

---

## Ringkasan Tanggung Jawab

| Komponen | Melindungi dari | Lapisan |
|---|---|---|
| `Vault` | Credential bocor ke prompt/log | Semua LLM call |
| `GuardrailEngine` (input) | Prompt injection di input user | Input rail (ala NeMo) |
| `GuardrailEngine` (output) | Kebocoran system-prompt & PII di respons | Output rail (ala NeMo) |
| `Shield` | Prompt injection yang jelas (dipakai oleh input rail) | Input user |
| `skill_scanner` | Skill impor membawa kode berbahaya/eksfiltrasi | Impor skill pack (file/URL) |
| `ApprovalGate` | Tool destruktif jalan tanpa izin | Tool execution |
| `PolicyEngine` | Kondisi spesifik tool (path/domain/nilai) yang allow-list statis tak bisa tangkap | Tool execution (sebelum approval) |
| `QuestionGate` | (bukan keamanan) klarifikasi interaktif `ask_user` | Tool execution |
| `security/auth.py` | Akses tanpa login saat self-host publik (opt-in) | Semua route (kecuali `/health`, `/login`, `/login/oidc`, `/auth/callback`, `/static/*`) |
| `security/oidc.py` | Login via SSO enterprise (Google/Microsoft/Okta/dsb), opt-in | `/login/oidc`, `/auth/callback` |
| `infra/users.py` (`_require_role`) | User non-admin mengubah config sistem | `/settings`, `/skills/import\|apply-merge\|revert-merge\|set-visibility`, `/mcp/*`, `/router`, `/autopilots/delete`, `/admin/users*` |
| `security/rate_limit.py` | Biaya LLM tak terkendali / DoS sederhana | `/chat/stream`, `/converse/stream` |
| `DockerSandbox` | Kode berbahaya akses host/network | **Pertahanan utama** |
| `VaultStore` (`vault_secrets`) | Credential UI disimpan plaintext | Fernet-encrypted at-rest (`/vault/set` fail-loud tanpa `OPENCLAWN_ENCRYPTION_KEY`; nilai tak pernah dikembalikan ke UI) |
| `CustomHTTPTool` | SSRF, DNS rebinding, eksfiltrasi secret via custom tool | `_ssrf_guard` + `_outbound_client` + `custom_vault_key_allowed` (blokir `OPENCLAWN_*` & API key LLM) + taint guard |
| `SpawnSubagentTool` | Rekursi tak terbatas / eskalasi privilese subagent | `MAX_SUBAGENT_DEPTH = 2`, `autopilot=True`, `trust_mode=False`, `read_only=True` default (dipaksa untuk parent `security`) |
| `security/agent_token.py` | Penyalahgunaan token mesin berumur panjang / token pasca-revoke | Scoped HMAC-SHA256 `agt_...` (role, tool scope, expiry) + pencabutan persisten di tabel `revoked_agent_tokens` (`extract_jti`, `revoke_agent_token_db`, `is_agent_token_revoked_db`, `load_revoked_tokens`). |
| A2A Scoped Token Check (`web/routers/a2a.py`) | IDOR pada `GET /a2a/tasks/{task_id}` & tabrakan `task_id` | Validasi owner + role untuk token scoped NHI; tolak duplikat `task_id` dengan `409 Conflict` (JSON-RPC `-32602`). |
| `MCPRegistry.add_server` (`core/mcp_registry.py`) | Skema URL non-HTTP berbahaya pada server MCP remote | Validasi ketat skema `http://`/`https://` dan parsing `shlex.split` di `/mcp/add`. |
| `RateLimiter` (`security/rate_limit.py`) | Pertumbuhan memori tak terbatas / overhead list pop(0) | Sliding window berbasis `collections.deque` (`popleft()`) dengan eviction batas atas `max_keys=4096`. |
