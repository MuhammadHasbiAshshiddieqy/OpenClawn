# `core/` — Otak Agent

Modul core berisi logika utama: agent loop, LLM client, router, audit, crystallizer, compactor, calibration advisor, dan multi-agent conversation.

> **Modul tambahan:**
> - `core/tool_dispatch.py`: helper murni tool dispatch (validasi input, format parameter/hasil, `approval_preview`, `_soul_allows_tool`, guard privasi/eksfiltrasi, `truncate_tool_output`, `ToolLoopDetector`); dire-export oleh `core/agent_loop.py`.
> - `core/budget.py`: `CostBudgetGuard` & `BudgetStatus` berbasis `core/cost_pricing.py` (peringatan dini & hard-stop downgrade ke model lokal Ollama di `AgentLoop._run()`).
> - `core/cli.py`: runner headless/CI (`openclawn run`, `openclawn audit-verify`, `openclawn policy-test`) dengan `[project.scripts]` di `pyproject.toml`.
> - `core/otel_adapter.py`: builder snapshot JSON OpenTelemetry GenAI (`stability: "development"`, zero-dep).
> - `core/a2a.py`: builder Agent Card & parser/formatter task A2A v0.2.
> - `core/bot_builder.py`: Orca-style Bot Builder + Prompt-to-Bot Generator (heuristic EN/ID + opsional LLM, preset tool/policy, validasi slug & `tomllib.loads()` sebelum tulis atomik, proteksi role bawaan).
> - `core/cli.py`: juga menyediakan `openclawn serve` (`uvloop` + `httptools` + fallback otomatis).

---

## `core/conversation.py` — Multi-Agent Conversation

Beberapa agent (role) saling mengobrol. Ide inti: **percakapan = urutan giliran agent; sebuah `TurnStrategy` memutuskan siapa bicara berikutnya & kapan berhenti.** Tiga pola = tiga strategy di atas satu orchestrator. Modul extractable: hanya bergantung `DatabaseManager`, `AppConfig`, `agent_factory` — tanpa import web. Tiap giliran = `AgentLoop.run()` penuh.

### Dataclass: `ConversationEvent`

| Field | Keterangan |
|---|---|
| `type` | `"turn"` (mulai giliran → UI buka bubble baru) / `"token"` / `"status"` / `"conversation_end"` |
| `role` | Role yang sedang bicara |
| `text`, `detail` | Seperti `AgentEvent`; untuk `turn` text=label role, untuk `conversation_end` detail=alasan |
| `turn_index` | Ordinal giliran (0-based) |

### Dataclass: `ConversationState`
Transkrip `(role, content)` lintas giliran, `last_output` (contract tervalidasi terakhir atau `{"text": raw}`), `turn_index`, `round_index`.

### Kelas: `ConversationControl`
Kontrol STOP + INTERJECT, web-agnostic. `stop()`, `add_interjection(text)`, `pop_interjection()`, `is_stopped() → bool` *(async)* (cek flag + `disconnect_check` opsional yang di-wire ke `request.is_disconnected`).

### Kelas: `TurnStrategy` (ABC) + turunannya
- `next_speaker(state) → str | None` — role berikutnya, `None` = selesai.
- `build_turn_input(state, role, interjection) → str` — rakit prompt giliran.
- `wants_contract(role) → bool` — apakah output divalidasi vs `CONTRACT_REGISTRY`.

| Strategy | Pola | Terminasi |
|---|---|---|
| `PipelineStrategy(participants)` | Urut sekali: pm→dev→qa. Suapkan output role sebelumnya; `wants_contract=True`. | Setelah participant terakhir |
| `DebateStrategy(participants, rounds)` | Round-robin `rounds` siklus; suapkan transkrip penuh (free text). | Setelah `rounds × len(participants)` giliran |
| `OrchestratorStrategy(lead, workers)` | Lead delegasi dinamis via directive JSON (`{"delegate_to","task"}`/`{"done":true}`). Setelah worker → balik ke lead. | Lead `done`, atau **fallback** alur tetap (lead→workers→lead) bila directive tak terbaca |

### Kelas: `ConversationOrchestrator`
`__init__(strategy, db, agent_factory, session_id, config=CONFIG, control=None, pattern="", event_bus=None)`. `pattern` dipakai saat persistensi (label arsip). `event_bus` opsional (default: `EventBus` baru per-orchestrator, tak dishare lintas percakapan).

**`run(initial_message) → AsyncGenerator[ConversationEvent, None]`** *(async)*
Loop sampai `max_conversation_turns`/strategy selesai/STOP. Per giliran: cek stop → `next_speaker` → rakit input (+interjection) → emit `turn` → **event-driven internal** (§ Event-Driven Runtime, TODO.md Prioritas 4): `_run_agent_turn` dijalankan sebagai `asyncio.Task` terpisah yang mem-PUBLISH tiap `AgentEvent` (token/thinking/status/usage) ke `self.event_bus` topic `conversation.agent_event`; `run()` sendiri SUBSCRIBE topic itu (handler menaruh item ke `asyncio.Queue` lokal per-giliran) dan membaca dari queue tersebut untuk `yield` `ConversationEvent` — bukan lagi memanggil `agent.run()` langsung inline dalam loop `while`. Perilaku publik (urutan/isi event yang di-yield, sifat streaming per-token) **identik** dengan sebelum refactor; `usage` TETAP tidak pernah di-yield ke caller (diakumulasi diam-diam ke `totals`), hanya dipublish ke bus untuk observer eksternal. Bila `wants_contract` validasi + tulis `role_handoffs` (**gagal → tetap lanjut dgn teks mentah**, keputusan degrade-graceful). Di setiap `conversation_end` memanggil `_persist`.

**`_run_agent_turn(role, turn_input, ti, totals, queue) → tuple[str, bool]`** *(async, private)*
Jalankan `agent_factory(role).run()`, publish tiap `AgentEvent` ke `event_bus`, kirim sentinel `None` ke `queue` saat selesai (penanda `run()` berhenti membaca). Return `(collected_text, stopped_mid)` — diambil `run()` via `await run_task` setelah loop baca queue selesai.

**`_persist_agent_event(item)`** *(async, private)*
Subscriber `conversation.agent_event` yang jalan **sepanjang hidup orchestrator** (didaftarkan di `__init__`, beda dari subscriber sementara per-giliran yang dipakai `run()` untuk streaming UI) — menulis event LEVEL TINGGI (`status`/`file_created`/`guardrail`/`usage`) ke tabel `agent_events` agar replay-able **lintas-restart proses** (`EventBus.events` in-memory hilang saat restart). `token`/`thinking` SENGAJA di-skip (volume besar per turn, isi lengkap sudah ada di `conversations.transcript_json` — token-first §1.4). Fail-soft, pola sama `_persist`.

**`_persist(initial_message, state, end_reason, totals)`** *(async, private)*
Simpan transkrip ke tabel `conversations` (pattern, participants, transcript JSON, turns, end_reason, cost). Fail-soft — arsip bukan jalur kritis. Satu baris per run.

### Fungsi: `make_strategy(pattern, participants, rounds, config) → TurnStrategy`
Bangun strategy dari parameter request (`pipeline`/`debate`/`orchestrator`); default participants dari config.

---

## `core/event_bus.py` — Event-Driven Runtime (TODO.md § Prioritas 4)

Event bus in-process murni Python (`asyncio.Queue` + callback registry) — **TANPA broker eksternal**. Menjawab "agent jadi producer/consumer event, bukan saling panggil langsung" untuk komunikasi antar-role di `core/conversation.py`. Extractable (§1.6): tanpa dependency web/DB/config.

### Dataclass: `Event`
`topic: str`, `payload: Any` — satu entri di `EventBus.events` (untuk replay/audit, terpisah dari mekanisme subscribe langsung).

### Kelas: `EventBus`

| Method | Keterangan |
|---|---|
| `subscribe(topic, handler)` | Daftarkan callback async untuk topic |
| `unsubscribe(topic, handler)` | Hapus callback (no-op bila tak terdaftar) |
| `publish(topic, payload) → None` *(async)* | Panggil SEMUA handler subscribe topic itu (fail-safe: satu handler exception di-log, tidak menghentikan handler lain atau melempar dari `publish()`), LALU taruh `Event(topic, payload)` ke `self.events` (`asyncio.Queue`) untuk replay tanpa perlu subscribe di awal |

**Jalur upgrade opsional (evaluasi, BUKAN implementasi — TODO.md § Prioritas 4 item 3):** versi ini sengaja single-proses/in-memory. Untuk deployment yang butuh skala LINTAS-PROSES (mis. worker terpisah per role, horizontal scaling), dua jalur upgrade dievaluasi:

- **PostgreSQL LISTEN/NOTIFY** — paling murah secara operasional bila proyek sudah migrasi ke Postgres (§ TODO.md Prioritas 5, multi-tenant). Native ke DB yang sudah ada, tanpa infra tambahan. Batasan: payload NOTIFY terbatas ~8KB, tidak ada persistent queue bawaan (consumer yang sedang down akan kehilangan notifikasi, perlu polling `agent_events` sebagai fallback).
- **NATS** — lebih cocok bila kebutuhan sudah melampaui satu database tunggal (throughput tinggi, banyak consumer independen, deployment multi-region). Butuh infra tambahan (broker terpisah) — TIDAK diaktifkan kecuali ada pilot nyata yang membutuhkannya (prinsip token-first/minimalis §1.4, §8: jangan bangun kompleksitas yang belum terbukti perlu).

Keduanya TIDAK diaktifkan sekarang — `EventBus` in-process + persist `agent_events` sudah cukup untuk single-proses (skala saat ini). Migrasi ke salah satu jalur ini hanya dilakukan saat ada bukti konkret (pilot/beban nyata) yang membutuhkan skala lintas-proses, bukan spekulatif.

---

## `core/agent_loop.py`

Entry point utama untuk setiap percakapan. Setiap request dari Web UI menginstansiasi `AgentLoop` baru.

### Dataclass: `AgentConfig`

Konfigurasi per-sesi agent.

| Field | Keterangan |
|---|---|
| `role` | Role aktif: `"pm"`, `"qa"`, atau `"dev"` |
| `session_id` | ID sesi unik (UUID) |
| `user_id` | ID user (default `"default"` — single-user mode) |
| `autopilot` | `True` → tool butuh-approval TIDAK dieksekusi, diantri sebagai proposal (§1, §17). Default `False`. |
| `workspace_override` | Folder kerja adaptif per-sesi; menggantikan `CONFIG.workspace_root` via ContextVar hanya selama turn. `None` = default server. Divalidasi di `web/main.py`. |
| `persist_history` | `True` (default) → muat/simpan riwayat sesi ke `session_turns` (single-agent, agar turn berikutnya ingat konteks). `False` untuk multi-agent (strategy kelola transkrip sendiri). |
| `trust_mode` | `True` → tool yang butuh approval (kecuali `_TRUST_MODE_EXEMPT`) TETAP DIEKSEKUSI tanpa menunggu klik manusia (§ user request otonomi). Beda dari `autopilot`: manusia sedang hadir di sesi aktif, hanya melewati klik. Default `False`. Toggle UI per-pengiriman, tak persist. |
| `workdir_roots` | **[Audit 2026-09-25 #1]** Allowlist root folder kerja turn ini (`tuple` atau `None`). `None` → warisi ContextVar `CURRENT_WORKDIR_ROOTS` yang aktif (subtask Task Graph) atau `default_workdir_roots()`. `web/main.py` mengisinya per request dari RBAC (`_workdir_roots_for`). `workspace_override` DAN folder tersimpan di `session_workspace` divalidasi ulang terhadap ini di `run()` — tak lolos → diabaikan (log `workdir_override_rejected`). |
| `access_role` | **[Audit 2026-09-25 #11]** `access_role` user pemilik turn (`admin`/`member`/`viewer`) bila auth aktif, `None` bila tidak. Disuntik ke `db_query` sebagai `_access_role` (menimpa nilai apa pun dari model). |
| `task_id` / `node_id` | **[§ Task Graph]** Diisi HANYA bila `AgentLoop` ini menjalankan satu subtask DAG (`core/task_executor.py`), bukan turn chat biasa. `None` (default) = tak ada perubahan perilaku. Diteruskan ke `RoutingAuditor`/`ApprovalGate`/`ToolAudit` (kolom nullable, pola sama `agent_identity`) agar audit trail subtask query-able per graph. |

### Konstanta: `_TRUST_MODE_EXEMPT`

`frozenset({"code_run", "build_sandbox_image", "sandbox_persist_enable"})` — tool yang TIDAK PERNAH bisa dilewati `AgentConfig.trust_mode`, berapa pun nilainya. Approval `code_run` adalah aturan keras CLAUDE.md §1 ("code_run → True selalu"), bukan preferensi tool yang bisa dilonggarkan fitur otonomi; `build_sandbox_image` (§ Prioritas 8.3) ditambahkan sekelas sensitivitas — `docker build`-nya sendiri membuka network sementara. Dicek di DUA tempat (defense in depth): `_run_tool_loop` (menentukan status event mana yang di-emit ke UI) dan `_execute_tool` (menentukan `auto_approve` vs `request` yang benar-benar dipanggil) — sehingga bug di satu titik tak membuka celah tool ini lolos tanpa approval.

**`_trust_mode_exempt(name, tool_input) → bool`** — dipakai di kedua titik itu (audit 2026-09-25 #3): `_TRUST_MODE_EXEMPT` **plus** `http_request` yang header-nya memakai `vault:KEY` (`tools/web.py::uses_vault_credential`) — tanpa ini trust mode membuat prompt injection bisa mengirim credential ke host mana pun tanpa satu klik.

### Dataclass: `Turn`

Merepresentasikan satu turn percakapan.

| Field | Keterangan |
|---|---|
| `role` | `"user"` atau `"assistant"` |
| `content` | Teks konten turn |
| `tool_calls` | Daftar tool yang dipanggil dalam turn ini |
| `tokens_in` | Token input dikonsumsi |
| `tokens_out` | Token output dihasilkan |
| `model_used` | Nama model yang dipakai |
| `cost_usd` | Estimasi biaya dalam USD |
| `latency_ms` | Latensi total turn dalam milidetik |
| `fallback_used` | Apakah fallback chain aktif |
| `models_used` | **[Audit 2026-09-25 #5]** Model yang BENAR-BENAR menjawab tiap hop (setelah fallback). `model_used` = model hop terakhir. |

**`generator_model_of(turn) → str`** — generator yang dilaporkan ke crystallizer: satu model → nama itu; >1 model (fallback di tengah turn) → `"mixed:a+b"` yang sengaja tak ada di `EVALUATOR_FOR`, sehingga hasilnya draft (unverified).

**Approval berbasis taint (keputusan 2026-09-26, "lethal trifecta").** Setelah turn ini menjalankan tool pembaca data privat (`_PRIVATE_DATA_TOOLS`: `file_read`, `read_many`, `grep`, `pdf_read`, `db_query`, `memory_search`, `shell_run`, `git_*`, plus semua `mcp__*`) dengan sukses, `self._private_data_read = True` dan tool kanal-keluar (`_EXFIL_TOOLS` = `web_fetch`) butuh approval (`_taint_requires_approval`) — URL bisa membawa data di query/path/subdomain. Riset web murni tanpa membaca data lokal tetap tanpa klik. Trust mode boleh melewatinya (tercatat `auto:trust_mode`); autopilot → proposal. Di-reset tiap awal turn. **Residual:** turn berikutnya bisa mengandung isi file lewat riwayat jawaban assistant — taint tak menjalar lintas turn.

**Pratinjau approval (audit 2026-09-26).** `approval_preview(tool_input)` → JSON input tool UTUH (field internal `_*` dibuang, dibatasi `APPROVAL_PREVIEW_MAX_CHARS`=4000 dengan penanda potong), dikirim di `AgentEvent.preview` / `ConversationEvent.preview` → SSE `status.preview` → kartu approval `chat.js`. Sebelumnya kartu hanya memuat `_format_tool_params` (57 char TERAKHIR satu parameter, atau sekadar nama tool untuk `http_request`/`db_query`/`apply_patch`/MCP) — manusia meng-approve tanpa melihat awal kode/URL/SQL.

**Tool loop (audit 2026-09-25):** SEMUA tool call dalam satu hop dieksekusi (dulu hanya yang terakhir). Tiap panggilan diberi ID (`tool_id` dari provider, atau `call_<hex>`); riwayat ditulis sebagai satu pesan `assistant` (teks hop + `tool_calls[{id, function, thought_signature?}]`) lalu satu pesan `tool` per hasil (`tool_call_id`, `name`, `content`) — format internal ini diterjemahkan per provider di `core/llm_client.py`. Usage token: nilai terakhir dalam satu hop (Gemini kumulatif), DIJUMLAH antar hop. `skill_feedback.resolve_previous` dibungkus try/except — kegagalannya tak menggagalkan turn. Task `_post_turn` disimpan di `_BACKGROUND_TASKS` (referensi kuat, cegah GC di tengah jalan).

### Dataclass: `AgentEvent`

Event yang di-stream `run()` ke Web UI. Memisahkan isi jawaban dari sinyal proses agar user tahu agent sedang apa (tidak terlihat menggantung).

| Field | Keterangan |
|---|---|
| `type` | `"token"` (jawaban), `"thinking"` (reasoning model), `"status"` (sinyal proses), `"usage"` (ringkasan biaya turn di akhir), atau `"file_created"` (tool penulis file sukses, § download) |
| `text` | Untuk `token`/`thinking`: isi teks. Untuk `status`: label (`routing`/`thinking`/`tool`/`approval`/`fallback`/`question`/`loop_stopped`). Untuk `file_created`: path file (dalam workspace) |
| `detail` | Konteks status opsional (mis. `provider:model` saat `routing`, nama tool saat `tool`/`approval`, teks pertanyaan saat `question`) |
| `usage` | Untuk `usage`: `{tokens_in, tokens_out, cost_usd, latency_ms, model}` |
| `approval_id` | Untuk `status` dengan `text="approval"`: ID approval yang bisa dikirim ke `POST /approve` (§ chat approval UI) |

`type="file_created"` di-emit di `_run_tool_loop` saat tool di `_FILE_WRITE_TOOLS`
(`file_write`, `file_edit`, `file_append`, `apply_patch`, `doc_write`, `pdf_write`)
mengembalikan `{"ok": True, "path": ...}` — **bukan** dari input mentah model (path
bisa berubah lewat workspace guard). Web UI (`web/main.py`, `chat.js`) merender ini
sebagai chip link ke `GET /workspace/download?path=...` (dibatasi ke `workspace_root`,
lihat `docs/web.md`).

`type="status", text="approval"` di-emit **sebelum** memanggil `_execute_tool` untuk
tool `requires_approval=True` di sesi interaktif (bukan autopilot) — regresi lama:
semua tool butuh-approval selalu timeout karena Web UI tak pernah menampilkan tombol
Approve/Reject. `approval_id` di-generate di `_run_tool_loop` (bukan di dalam
`ApprovalGate.request`, yang blocking) lalu diteruskan ke `_execute_tool(name, input,
approval_id=...)` → `ApprovalGate.request(..., approval_id=...)`, sehingga ID yang
sama dipakai UI dan backend untuk sesi menunggu yang sama. Lihat `docs/web.md`
§ `POST /approve` untuk alur UI lengkap.

> `type="thinking"` di-emit dari reasoning model dan ditampilkan di blok collapsible terpisah di UI — **tidak** masuk `turn.content` (bukan jawaban final, jadi tidak di-crystallize/diarsipkan).

### Kelas: `AgentLoop`

Orkestrasi lengkap satu sesi percakapan.

**`__init__(agent_cfg, db, config=CONFIG, approval=None)`**  
Inisialisasi semua komponen: LLM client, memory manager, skill decay, router, auditor, compactor, crystallizer, approval gate, dan shield. Muat `soul.toml` sekali saat init (di-cache di `self._soul`).

> `approval` harus di-inject dari level app (singleton `ApprovalGate`) agar endpoint `/approve` bisa me-resolve Future yang sama yang ditunggu di sini.

**`run(user_message: str) → AsyncGenerator[AgentEvent, None]`** *(async generator)*  
Pipeline utama per turn. Menghasilkan `AgentEvent` (`token` + `status`) ke Web UI via SSE. Status di-emit di titik kunci: `routing` (setelah model dipilih), `thinking` (sebelum tiap stream LLM), `tool` (sebelum eksekusi tool), `fallback` (saat fallback chain aktif). Urutan:

0. **Resolve & set workspace root** — prioritas: (a) `AgentConfig.workspace_override` dari form UI bila diisi eksplisit di request ini; (b) kalau kosong & `persist_history=True`, folder tersimpan di `session_workspace` (`SessionWorkspaceStore.get`) dari panggilan tool `set_workdir` di turn SEBELUMNYA (§ user request "pindah direktori dinamis lewat chat" — `AgentLoop` dibuat baru tiap request, jadi perpindahan folder harus dimuat balik dari DB, bukan cuma ContextVar in-memory yang sudah reset); (c) default `CONFIG.workspace_root`. Hasilnya di-set ke `CURRENT_WORKSPACE_ROOT` (ContextVar), di-reset di `finally` agar tak bocor ke request lain.
0b. **Resolve & set sandbox image proyek** *(§ Prioritas 8.3, sandbox proyek besar/kompleks)* — bila `persist_history=True`, muat `session_sandbox_image` (`SessionSandboxImageStore.get`, `infra/sandbox_image.py`) — image yang ditulis tool `build_sandbox_image` di turn manapun sebelumnya untuk sesi ini. Bila ada, di-set ke `CURRENT_SANDBOX_IMAGE` (ContextVar), sama pola langkah 0 — `code_run`/`shell_run` (`tools/sandbox.py::DockerSandbox._base_docker_args`) otomatis memakainya untuk SISA turn ini, tanpa model perlu memanggil tool lain. `None` (sesi belum pernah membangun image) → ContextVar tetap `None`, `code_run`/`shell_run` jatuh ke `SANDBOX_IMAGE` dasar (perilaku lama, tak berubah). Direset di `finally` yang sama dengan langkah 0.
0c. **Resolve & set sandbox PERSISTEN** *(§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3, sandbox lifecycle)* — bila `persist_history=True`, muat `session_sandbox_container` (`SessionSandboxContainerStore.get`, `infra/sandbox_lifecycle.py`) — container yang diaktifkan tool `sandbox_persist_enable` di turn manapun sebelumnya. Bila ada: `touch()` (tandai dipakai turn ini, dasar keputusan idle `SandboxReaper`), auto-`resume_persistent` bila statenya `paused` (transparan bagi model, tak perlu tool "resume"), lalu set `CURRENT_PERSISTENT_SANDBOX` (ContextVar) — `code_run` (HANYA `code_run`, TIDAK `shell_run`) otomatis exec ke container yang sama untuk SISA turn ini. `None` (sesi belum pernah opt-in) → `code_run` jatuh ke jalur ephemeral `--rm` lama, tak berubah. Direset di `finally` yang sama dengan langkah 0.
1. **Shield scan** — tolak input mencurigakan sebelum masuk pipeline
2. **Correction check** — deteksi apakah turn sebelumnya dikoreksi user (audit feedback)
2b. **Load session history** — bila `persist_history` & `self.history` kosong, muat giliran sesi ini dari `session_turns` (`MemoryManager.load_turns`, cap `session_history_turns`) → agent ingat percakapan lintas-request (§ user report). Multi-agent skip (kelola transkrip sendiri).
3. **Load active skills** — ambil skill dari decay manager (Inovasi 2)
4. **Load memory context** — L1/L2/L3/L4 (Inovasi 2 lanjutan)
5. **Build messages** — compaction pre-pass opsional (`_maybe_compact`, off by default), lalu compactor merakit context dengan budget token (termasuk history sesi yang dimuat di 2b)
6. **Route + log decision** — soul-aware routing, catat ke audit DB (Inovasi 1). Jika ada **model override** dari `/settings` (`SettingsStore.get_model_override()`), provider/model dipaksa ke pilihan itu — keputusan router asli tetap tercatat di `reason` untuk transparansi audit
7. **Tool loop** — iterasi tool call (tidak rekursif)
8. **Finalize** — update audit record; persist giliran user+assistant ke `session_turns` (bila `persist_history`, setelah guardrail OUTPUT → versi teredaksi)
9. **Post-turn** — background task: tulis L1 checkpoint, arsip L4, decay pass, crystallize

**`_run_tool_loop(messages, route, tools_schema, turn) → AsyncGenerator[AgentEvent, None]`** *(async generator, private)*  
Loop iteratif (bukan rekursif) untuk menangani tool call. Meng-emit `AgentEvent` (`thinking`/`token`/`tool`/`approval`/`file_created`/`fallback`). Berhenti saat tidak ada tool call pending atau `max_tool_hops` tercapai.
- **Writeback giliran tool:** setelah tool dieksekusi, DUA pesan ditulis kembali ke `messages` — giliran `assistant` yang MEMANGGIL tool (`tool_calls`, format Ollama/OpenAI-compatible) lalu hasilnya (`role="tool"`). Sebelumnya hanya hasil yang di-append; model lokal (Gemma/DeepSeek) tak melihat bahwa ia sudah memanggil tool, jadi memanggil ULANG tool yang sama (§ user report: menulis file berulang).
- **Hasil tool diformat** lewat `_format_tool_result` (teks sukses/gagal eksplisit, bukan repr dict) agar model kecil mengenali "selesai".
- **Deteksi loop 2 lapis:** (a) tool+input identik berturut-turut ≥2× → hard stop; (b) khusus `_FILE_WRITE_TOOLS`, path yang sama berturut-turut ≥1× (kali kedua) → hard stop (menulis ulang file identik bukan alur normal). Keduanya meng-emit `AgentEvent(type="status", text="loop_stopped")`.
- **Trust mode (§ user request otonomi):** `bypass_approval` dihitung SEBELUM eksekusi (`trust_mode` aktif, bukan autopilot, tool bukan `_TRUST_MODE_EXEMPT`, DAN bukan `policy_forces_approval` — lihat poin Policy Engine di bawah) — menentukan status yang di-emit ke UI: `AgentEvent(type="status", text="tool_trusted", ...)` (chip biasa + badge "trusted") alih-alih `text="approval"` (kartu Approve/Reject) untuk tool yang `requires_approval_effective` (`tool.requires_approval` ATAU `policy_forces_approval`). Diteruskan ke `_execute_tool` sebagai parameter, bukan dihitung ulang di sana.
- **Policy Engine (TODO.md § Prioritas 3):** `self.policy_engine.evaluate(tool_name, tool_input)` dipanggil DI SINI juga (bukan hanya `_execute_tool`) agar status UI konsisten dengan apa yang benar-benar terjadi saat eksekusi. `policy_forces_approval` (`action == "require_approval"`) membuat `requires_approval_effective = True` walau `tool.requires_approval` statis `False`, DAN memaksa `bypass_approval = False` — trust mode TIDAK BISA melewati approval yang dipaksa policy (§ `docs/security.md` § `PolicyEngine` untuk alasan desain).
- **`hop_max_tokens`:** dihitung tiap hop dari `tools_schema` — `CONFIG.llm_max_tokens_with_tools` (8192) bila `tools_schema` terisi, `CONFIG.llm_max_tokens_default` (4096) bila kosong. Dilempar ke `stream_with_fallback(...)` sebagai argumen ke-5. § bug "No answer" (model lokal reasoning-heavy kehabisan giliran di `<think>` sebelum sempat bertindak): menaikkan cap ini SAJA tidak menjamin perbaikan bila model berhenti *natural* (`done: true`, bukan truncated) — lihat `docs/roles.md` role `pm` untuk kasus nyata yang perbaikannya lewat routing ke tier lebih kuat, bukan token budget.

**`_execute_tool(name, input_data, approval_id=None, bypass_approval=False) → dict`** *(async, private)*  
Eksekusi satu tool dengan jaring pengaman §1.3: cek keberadaan → cek izin role → **validasi input vs schema** (`_validate_tool_input`) → **Policy Engine** (`PolicyEngine.evaluate`, TODO.md § Prioritas 3) → approval jika perlu → jalankan dalam `asyncio.wait_for(timeout=tool_timeout_sec)` dengan try/except yang mengubah exception/timeout apa pun menjadi `{"error": ...}` anggun → potong output seragam (`_truncate_tool_output`) → catat telemetri (`ToolAudit.record`). Satu tool yang gagal/menggantung tidak menjatuhkan turn.

Policy Engine dicek SEBELUM approval: `action="deny"` → tolak SEBELUM approval sempat dipanggil sama sekali (lebih ketat dari sekadar meminta approval untuk sesuatu yang harus ditolak mutlak). `action="require_approval"` → `policy_forces_approval=True`, memaksa masuk cabang approval di bawah meski `tool.requires_approval` statis `False` (mis. `shell_run`).

Cabang approval, urut prioritas: (1) `autopilot` → `ApprovalGate.queue_proposal` (tool TIDAK dieksekusi, proposal untuk ditinjau); (2) `bypass_approval and name not in _TRUST_MODE_EXEMPT and not policy_forces_approval` → `ApprovalGate.auto_approve` (tool TETAP dieksekusi, tercatat `decision="auto:trust_mode"`); (3) selain itu → `ApprovalGate.request` biasa (blocking, menunggu klik manusia atau timeout→DENY). `code_run` SELALU jatuh ke (3) berapa pun `bypass_approval`-nya — pengecualian dicek langsung di sini, bukan hanya dipercaya dari caller. `policy_forces_approval` juga SELALU jatuh ke (3) meski `bypass_approval=True` diteruskan caller — **defense-in-depth** (pola sama `_TRUST_MODE_EXEMPT`): keputusan trust-mode-bypass untuk approval yang dipaksa policy dicek independen DUA kali (di `_run_tool_loop` untuk status UI, dan di sini untuk eksekusi), bukan caller mempercayakan seluruhnya ke satu perhitungan.

**`_truncate_tool_output(result) → dict`** *(private)*  
**Audit 2026-09-26:** nilai dict/list kini diserialisasi JSON dan dipotong seperti teks bila melebihi `tool_max_output` — sebelumnya hanya field string yang dipotong, sehingga `json_query` tanpa path, baris `db_query` panjang, atau hasil MCP lolos utuh ke context. Nilai kecil tak disentuh.
Potong field teks hasil tool yang melebihi `tool_max_output` (token-first §1.4) — jaring akhir agar tidak ada tool yang membanjiri context.

**`_validate_tool_input(tool, input_data) → str | None`** *(module-level)*  
Validasi ringan input vs `input_schema` (required fields ada & non-kosong). Return pesan error (dikirim balik ke model agar memperbaiki) atau `None`. Bukan validator JSON-Schema penuh — cukup menangkap kesalahan umum model lokal tanpa dependency.

**`_format_tool_result(tool_name, result) → str`** *(module-level)*  
Ubah dict hasil tool jadi teks jelas untuk model: `ERROR: ...` bila ada error, `SUCCESS: file written to ... Do NOT write it again` untuk tool `_FILE_WRITE_TOOLS` yang sukses (sinyal terminal agar model lokal tak mengulang), `SUCCESS: k=v...` untuk ok lain, `str(result)` sebagai fallback. Dipakai `_run_tool_loop` saat menulis hasil ke `messages`.

**`_tool_allowed(name) → bool`** *(private)*  
Cek apakah tool ada di daftar `soul.toml[tools][allowed]` untuk role aktif — delegasi ke `_soul_allows_tool(self._soul, name)` (lihat di bawah).

**`_soul_allows_tool(soul, name) → bool`** *(module-level)*  
**[§ Durable execution, TODO.md Prioritas 8.1]** Logika cek allow-list (termasuk wildcard `mcp__*`/`mcp__<server>__*`) DIEKSTRAK dari `_tool_allowed` jadi fungsi murni atas satu `soul` dict yang sudah dimuat, tanpa perlu instance `AgentLoop` — dipakai `core/late_execute.py` untuk memvalidasi ulang izin role saat mengeksekusi approval yatim (`soul.toml` role itu dimuat segar dari `chat_sessions.role`, bukan dari instance `AgentLoop` yang sudah tak ada). Satu sumber kebenaran keamanan, bukan diduplikasi di dua tempat.

**`_tools_for_role() → list`** *(private)*  
Kembalikan schema hanya untuk tool yang diizinkan role ini (hemat token).

**`_post_turn(user_message, turn, active_skills, history_snapshot) → None`** *(async, private)*  
Background task yang berjalan setelah turn selesai. Tidak memblokir SSE stream:
- **Sidebar riwayat chat** (§ user report): `ChatSessionStore.touch` (urutan terbaru dulu) + generate judul via `_generate_session_title` SEKALI di turn pertama (`has_title` gate) — hanya bila `persist_history` (single-agent)
- Tulis L1 checkpoint jika turn punya konten (tiap turn)
- Arsip ke L4 jika history sudah cukup panjang (`archive_after_turns`)
- Jalankan decay pass (throttled)
- Crystallize jika syarat terpenuhi (≥ 3 tool calls)

**`_generate_session_title(user_message) → None`** *(async, private)*  
Judul sidebar dari pesan pertama sesi, via LLM lokal kecil (`compaction_local_model`, gemma4:e2b — sama tier dipakai `_maybe_compact`). `truncate_for_title_prompt` (§ `infra/chat_sessions.py`) memotong pesan panjang jadi head+tail kata SEBELUM dikirim ke LLM (§ user request — pesan pertama bisa panjang, tak perlu membayar token generate judul untuk seluruh isinya). Fail-safe (§1.3): LLM/parsing gagal → sesi tetap tanpa judul (sidebar fallback ke `"New chat"`), di-log `session_title_generation_failed`, tak menjatuhkan turn.

**`_post_turn_done(task) → None`** *(private)*  
Callback `add_done_callback` untuk menangkap error dari background task `_post_turn`.

**`_render_history(history) → str`** *(static, private)*  
Serialisasi list `Turn` menjadi teks untuk arsip L4.

**`_load_soul_once() → dict`** *(private)*  
Baca `roles/{role}/soul.toml` dan cache hasilnya. Dipanggil sekali di `__init__`.

**`_maybe_compact(memory_ctx, user_message) → list[Turn]`** *(async, private)*  
Pre-pass compaction headroom (opt-in `/settings`, default `off`). Baca mode dari `SettingsStore.get_compaction_mode()`; `off` → kembalikan `self.history` apa adanya (truncation lama). `local`/`cloud` → bungkus LLM (tier lokal `compaction_local_model`, atau cloud via ujung `fallback_chain`) sebagai summarizer lalu panggil `ContextCompactor.compact()`. Semua jalur fail-safe ke history asli (§1.3) — tak pernah menjatuhkan turn.

---

## `core/llm_client.py`

**Entry point tunggal untuk semua interaksi LLM.** Tidak ada modul lain yang boleh memanggil Ollama/Claude langsung.

### Dataclass: `LLMChunk`

Unit terkecil output streaming dari LLM.

| Field | Nilai `type` | Keterangan |
|---|---|---|
| `type` | `"text"` | Token jawaban final |
| `type` | `"thinking"` | Token reasoning model (lihat ThinkTagSplitter & parser) |
| `type` | `"tool_call"` | LLM ingin panggil tool |
| `type` | `"usage"` | Data penggunaan token |
| `type` | `"fallback"` | Sinyal bahwa fallback aktif |
| `text` | — | Konten teks (untuk type `text`/`thinking`) |
| `tool_name` | — | Nama tool (untuk type `tool_call`) |
| `tool_input` | — | Input tool sebagai dict |
| `usage` | — | Dict `{input_tokens, output_tokens}` |
| `fallback_used` | — | True jika fallback aktif |
| `fallback_model` | — | Nama model fallback yang dipakai |
| `tool_id` | — | ID tool call dari provider (Anthropic `toolu_...`); kosong → AgentLoop membuat sendiri |
| `tool_signature` | — | Gemini `thoughtSignature` pada `functionCall`, dikirim balik di giliran berikutnya |

### Kelas: `ThinkTagSplitter`

Memisahkan reasoning inline `<think>...</think>` dari teks jawaban secara **streaming-safe**. Model GGUF lokal (deepseek-r1, qwen, gemma) menaruh nalar di dalam `<think>` di tengah content; karena di-stream token demi token, tag bisa terpotong (`<thi` lalu `nk>`). Splitter menahan ekor yang berpotensi bagian tag sampai pasti.

**`feed(chunk) → list[tuple[str, str]]`** — proses satu potongan stream → daftar `(kind, text)` dengan `kind ∈ {"thinking","text"}`.
**`flush() → list[tuple[str, str]]`** — emit sisa buffer di akhir stream (tag tak tertutup → diperlakukan apa adanya).

### Exception: `ProviderUnavailable`

Di-raise ketika semua provider dalam fallback chain gagal.

### Fungsi modul: `get_shared_http_client()` / `close_shared_http_client()`

Client `httpx.AsyncClient` **pooled satu proses** (audit produksi 2026-07-27:
sebelumnya tiap panggilan health-check/stream membuat client baru, membuang
TCP/TLS handshake + keep-alive tiap turn di bawah traffic konkuren).
`get_shared_http_client()` membuat lazy sekali lalu dipakai ulang lintas
request/modul (timeout tetap per-call lewat parameter `timeout=`, bukan
default client — tiap provider punya kebutuhan timeout berbeda).
`close_shared_http_client()` dipanggil dari `lifespan` FastAPI (`web/main.py`)
saat shutdown. Juga dipakai untuk 2 health-check Ollama di `web/main.py`
(startup + `/health`), bukan hanya `LLMClient` internal.

### Fungsi modul: adapter format per provider (audit 2026-09-25 #7-#9)

Format internal AgentLoop (bergaya OpenAI/Ollama, lihat `core/agent_loop.py` § Tool loop) diterjemahkan eksplisit per provider — sebelumnya dikirim apa adanya: Anthropic menolak role `tool` (400) sehingga tool calling Claude tak pernah jalan, Gemini membuang pesan tool (model tak pernah melihat hasil tool), Ollama menerima schema tanpa `type/function/parameters`.

- **`to_anthropic_messages(messages) → list`** — `tool_calls` → blok `tool_use`; pesan `tool` → blok `tool_result` di giliran `user`; giliran ber-role sama digabung; konten kosong dibuang; `system` dilewati (dikirim terpisah); giliran pertama `assistant` (sisa truncation/compaction) didahului placeholder `user` (audit 2026-09-26 — API menolak dengan 400).
- **`to_gemini_contents(messages) → list`** — `tool_calls` → part `functionCall` (+ `thoughtSignature` bila ada); pesan `tool` → part `functionResponse {name, response: {content}}`; giliran ber-role sama digabung.
- **`to_ollama_tools(tools) → list`** — `{name, description, input_schema}` → `{"type": "function", "function": {name, description, parameters}}`.
- **`to_ollama_messages(messages) → list`** — pesan `tool` pakai `tool_name`; field asing dibuang.
- **`_is_transient(err) → bool`** *(private)* — hanya error transport dan HTTP 408/409/425/429/5xx yang di-retry; 4xx lain (400 payload salah, 401 key salah) langsung gagal ke fallback.

### Kelas: `LLMClient`

**`__init__(vault, config)`**  
Terima `Vault` untuk mengambil API key saat dibutuhkan.

**`stream_with_fallback(provider, model, messages, tools=None, max_tokens=4096) → AsyncGenerator[LLMChunk, None]`** *(async generator)*  
Satu-satunya method publik. Coba `(provider, model)` utama, jika gagal turun ke `config.fallback_chain`. Setiap fallback yang aktif menghasilkan `LLMChunk(type="fallback")` sebagai sinyal ke consumer (untuk audit logging).

- Retry hanya untuk `httpx.HTTPError` transien (`_is_transient`). Error logika tidak di-retry.
- Provider dilewati (lanjut ke fallback berikutnya) pada `httpx.HTTPError`, `ProviderUnavailable`, atau `json.JSONDecodeError` (baris stream korup). **Audit 2026-09-25 (#6):** API key tak diset kini `ProviderUnavailable` lewat `_api_key()` — sebelumnya `ValueError` dari Vault lolos dan menjatuhkan turn tanpa mencoba fallback sama sekali. Provider tak dikenal (typo di `/router`) juga `ProviderUnavailable`, bukan jawaban kosong diam-diam.
- Untuk Anthropic: system prompt di-wrap dengan `cache_control: ephemeral` untuk prompt caching (hemat hingga 90% biaya bagian statis).

**`_health_check(provider) → bool`** *(async, private)*  
Ping health endpoint sebelum call. Ollama: `GET /api/tags`. Anthropic: asumsikan up (retry handle transient).

**`_stream_one(provider, model, messages, tools, max_tokens) → AsyncGenerator[LLMChunk, None]`** *(async generator, private)*  
Retry manual dengan exponential backoff (audit produksi 2026-07-27: `@retry`
tenacity TIDAK bisa membungkus async generator sungguhan — hanya retry
exception saat *pembuatan* generator yang lazy, tak pernah gagal, bukan saat
*iterasi*; refactor jadi loop manual di sini). Retry HANYA berlaku sebelum
chunk pertama ter-`yield` ke caller — kegagalan `httpx.HTTPError` setelah itu
langsung propagate (tak di-retry, supaya tak menduplikasi output yang sudah
terlanjur dikirim ke browser via SSE), ditangani `stream_with_fallback` lewat
pindah provider. Memanggil `_stream_one_attempt()` (dispatch murni, tanpa
retry) ke `_ollama()`/`_claude()`/`_gemini()`.

**`_ollama(model, messages, tools, max_tokens) → AsyncGenerator[LLMChunk, None]`** *(async generator, private)*  
Streaming request ke `POST /api/chat` Ollama. Parse NDJSON response.

> **Plaintext tool call parsing:** Banyak model GGUF lokal (Gemma, Qwen, Llama, Mistral, DeepSeek)
> mengeluarkan tool call sebagai token teks di stream `content`, bukan sebagai field JSON
> `message.tool_calls`. `_ollama` kini me-*buffer* seluruh teks stream, lalu memanggil
> `parse_plaintext_tool_calls()` di akhir untuk mendeteksi 7 format tool call berbeda.
> Tool call yang terdeteksi di-prioritaskan bersama native `tool_calls`. Hasil teks
> dibersihkan dari token tool call sebelum dikirim ke user.

**`parse_plaintext_tool_calls(text) → tuple[str, list[dict]]`** *(static method)*  
Parse 7 format plaintext tool call dari berbagai keluarga model:

| Format | Keluarga Model | Pola |
|---|---|---|
| `gemma` | Gemma 4 | `<\|tool_call>call:NAME{args}<tool_call\|>` |
| `qwen` | Qwen 2.5/3 | `<tool_call>{"name":...,"arguments":...}</tool_call>` |
| `llama3` | Llama 3.1/3.2 | `<\|python_tag\|>{"name":...,"parameters":...}` |
| `mistral` | Mistral/Mixtral | `[TOOL_CALLS] [{"name":...,"arguments":...}]` |
| `deepseek` | DeepSeek | `<｜tool▁call▁begin｜>{...}<｜tool▁call▁end｜>` |
| `functionary` | Functionary v3 | `<\|from\|>assistant\n<\|recipient\|>NAME\n<\|content\|>{args}\n<\|stop\|>` |
| `tool_code` | Generic | `<tool_code>NAME{args}</tool_code>` |

Return: `(cleaned_text, [{"name": "...", "input": {...}}, ...])` — teks bersih tanpa token tool call + daftar parsed call.

> **Reasoning/thinking:** `_ollama` melewatkan content lewat `ThinkTagSplitter` (memisahkan `<think>…</think>` → `LLMChunk(type="thinking")`) dan juga menangkap field `message.thinking` terpisah (API Ollama baru). Hanya bagian non-thinking yang masuk buffer deteksi tool call.

**`_claude(model, messages, tools, max_tokens) → AsyncGenerator[LLMChunk, None]`** *(async generator, private)*  
Streaming request ke `POST /v1/messages` Anthropic (`messages` lewat `to_anthropic_messages`). Parse SSE response (`data:` lines). `text_delta` → `text`; `thinking_delta` (extended thinking) → `LLMChunk(type="thinking")`; `input_json_delta` diakumulasi per blok dan `tool_call` baru di-yield di `content_block_stop` dengan input lengkap + `tool_id` (audit 2026-09-25 #7: dulu di-yield di `content_block_start` dengan input `{}`); `input_tokens` dari `message_start` digabung dengan `output_tokens` di `message_delta`; event `error` di tengah stream → `ProviderUnavailable`. API key diambil dari `Vault` tepat sebelum request — tidak pernah di-cache di memori lebih lama dari perlu.

**`_gemini(model, messages, tools, max_tokens) → AsyncGenerator[LLMChunk, None]`** *(async generator, private)*  
Streaming request ke Google AI Studio (`POST /v1beta/models/{model}:streamGenerateContent?alt=sse`). API key (`GOOGLE_API_KEY`) diambil dari `Vault`, dikirim via header `x-goog-api-key`. Mengonversi format internal ke format Gemini (`systemInstruction` + `contents` via `to_gemini_contents`, termasuk `functionCall`/`functionResponse` — audit 2026-09-25 #8). Bila `tools` terisi, dikonversi ke `tools: [{functionDeclarations: [...]}]` Gemini-style (schema internal Anthropic-style `input_schema` → `parameters`, konversi di sini agar `tools/*.py` tetap provider-agnostic). Parse SSE → `candidates[].content.parts[].text` dan `usageMetadata`; `parts[]` dengan `thought=true` → `LLMChunk(type="thinking")`; `parts[]` dengan `functionCall` → `LLMChunk(type="tool_call", tool_name=..., tool_input=...)` (args Gemini sudah objek native, tidak perlu di-parse JSON manual seperti plaintext tool call model lokal).

**Provider yang didukung:** `ollama`, `anthropic`, `gemini`.

> **Tidak ada SDK.** Raw `httpx` dipakai secara sengaja untuk transparansi audit — setiap header dan payload bisa diperiksa. Gemini pun lewat raw httpx, bukan SDK Google.

---

## `core/router.py`

Router yang membaca kepribadian role (`soul.toml`) untuk memilih model yang tepat.

### Enum: `Complexity`

Lima level kompleksitas query:
`TRIVIAL` → `SIMPLE` → `MODERATE` → `COMPLEX` → `CRITICAL`

### Dataclass: `RouteDecision`

Keputusan routing yang dikembalikan `SmartRouter.decide()`.

| Field | Keterangan |
|---|---|
| `model` | Nama model yang dipilih |
| `provider` | `"ollama"`, `"anthropic"`, atau `"gemini"` |
| `complexity` | Level `Complexity` yang dipilih |
| `complexity_score` | Skor numerik sebelum di-label |
| `reason` | Penjelasan teks keputusan routing |
| `cost_per_1k` | Estimasi biaya per 1000 token (USD) |
| `dimensions` | Dict 8 dimensi input (untuk audit) |
| `soul_upgrade_hit` | True jika soul upgrade_keyword cocok |

### Kelas: `SmartRouter`

**Pencocokan keyword (audit 2026-09-26):** `_kw_hit(keywords, text)` mencocokkan keyword di AWAL kata (`(?<!\w)kw`), dipakai untuk tech/multistep/urgency/soul `upgrade_keywords`. Sebelumnya substring murni — `plan` cocok di "explanation", `model` di "remodel" — menaikkan skor & biaya model tanpa alasan dan mencemari data kalibrasi Inovasi 1. Bentuk turunan ("planning", "debugging") tetap cocok.

**`__init__(role, soul_path=None, threshold_offset=0, config=CONFIG)`**  
Baca `soul.toml` sekali dan ekstrak `prefer_local` serta `upgrade_keywords`. `threshold_offset` = offset kalibrasi global (loop tertutup #1): negatif → router naik tier lebih cepat, positif → bertahan tier murah lebih lama, `0` → perilaku asli. `AgentLoop` menyetel `router.threshold_offset = await CalibrationStore.get_offset()` sebelum tiap `decide()`.

### Dukungan multibahasa (penting — dibaca lengkap)

Routing multibahasa OpenCLAWN menangani **dua masalah berbeda**, dengan tiga lapis sinyal yang saling melengkapi. Sengaja **deterministik & tanpa LLM** (routing harus cepat & dapat diaudit) — jadi semuanya heuristik, bukan klasifikasi sempurna.

**Masalah A — menilai KOMPLEKSITAS query lintas bahasa.** Apakah query bahasa X itu rumit?

| Lapis | Sinyal | Multibahasa? | Catatan |
|---|---|---|---|
| 1. Netral-bahasa | `query_tokens` (panjang), `history_len`, `is_continuation` | ✅ universal | **Lantai** yang selalu jalan untuk bahasa apa pun, tapi kasar — tak bedakan "tulis quicksort" (pendek tapi kompleks) dari "halo" (pendek trivial). |
| 2. Keyword | `has_tech_kw`, `needs_multistep`, `has_urgency` | ⚠️ per-bahasa | Dari `config.routing_*_keywords` (default ID+EN) + ekstra soul (`tech_keywords`/`multistep_keywords`/`urgency_keywords`). Tajam, tapi **hanya untuk bahasa yang keyword-nya diisi**. |
| 3. Struktural | `has_code_signal` (`_has_code_signal`) | ✅ universal | Deteksi code fence ` ``` `, URL, ≥2 simbol kode (`{}();=>` dst). "Tulis fungsi" dalam bahasa apa pun membawa sinyal ini → **menutup kelemahan lapis 2** tanpa daftar keyword. +2 skor. |

**Masalah B — apakah MODEL yang dipilih kuat di bahasa itu?** (`routing_language_bump`, **opt-in, default OFF**). Router mendeteksi *script* (sistem tulisan) query via Unicode block (`_detect_script` → `latin`/`cjk`/`arabic`/`cyrillic`/`devanagari`/`other`). Bila script **di luar** `config.routing_local_scripts` (default `("latin",)` — mencakup ID/EN/ES/dll), threshold digeser −1 → **naik tier** ke model cloud yang umumnya lebih multibahasa. Dimensi `query_script` & `language_bumped` dicatat untuk audit.

**Keterbatasan jujur (by design):**
- Lapis 2 keyword **per-bahasa** — bahasa baru perlu keyword diisi (config/soul). Tanpa itu, hanya lapis 1+3 yang jalan (masih fungsional, kurang tajam untuk query non-teknis).
- `_detect_script` deteksi **sistem tulisan, bukan bahasa** — tak bisa bedakan Jepang vs Cina (sama-sama `cjk`), atau Inggris vs Spanyol (sama-sama `latin`). Cukup untuk keputusan tier, tak cukup untuk hal lain.
- Asumsi "cloud lebih multibahasa" tidak selalu benar untuk SEMUA bahasa — karenanya `routing_language_bump` **opt-in** (menaikkan tier = lebih mahal). Aktifkan bila menargetkan user multibahasa & model lokal Anda lemah di bahasa mereka.

**Cara memperluas:** (1) tambah keyword bahasa target di `config.routing_*_keywords` atau `soul.toml [routing]` per role; (2) bila tier lokal Anda kuat di script tertentu, masukkan ke `routing_local_scripts` agar tak di-bump; (3) aktifkan `routing_language_bump` untuk auto-naik-tier pada bahasa di luar kapasitas lokal.

**`decide(messages, query) → RouteDecision`**  
Hitung dimensi → skor → label → pilih model. Soul upgrade_keyword menambah +3 ke skor dan **bypass** `prefer_local`. `threshold_offset` kalibrasi selalu berlaku (termasuk saat soul hit). Model untuk tier diambil dari `self.model_map` (default = `MODELS`, bisa di-override per-turn dari `RouterConfigStore`); fallback ke `MODELS` bila tier tak ada di peta override.

**Atribut `model_map`** — peta `tier→(model, provider, cost)` aktif. `AgentLoop` menyetelnya dari `RouterConfigStore.get_map()` sebelum tiap `decide()`. Router tetap memutuskan TIER; peta hanya menentukan MODEL tiap tier.

**`_dimensions(messages, query) → dict`** *(private)*  
Hitung 8 dimensi dari query dan history:
- `query_tokens` — estimasi token query
- `has_tech_kw` — mengandung kata teknis?
- `needs_multistep` — butuh analisis multi-langkah?
- `history_len` — panjang history
- `role` — role aktif
- `has_urgency` — ada kata urgensi?
- `needs_stream` — selalu 1
- `is_continuation` — apakah lanjutan (history > 2)?

**`_score(dimensions) → int`** *(private)*  
Konversi dimensi ke skor numerik.

**`_label(score, threshold_shift) → Complexity`** *(private)*  
Map skor ke label. `threshold_shift` menggabungkan `prefer_local` (+1, lebih lama di Ollama) dan `threshold_offset` kalibrasi.

**`_explain(complexity, soul_hit) → str`** *(private)*  
Teks penjelasan untuk audit record.

**Peta model** (setup utama LOKAL — tier ringan→sedang dilayani Ollama, tier berat naik ke Gemini cloud):

| Complexity | Model | Provider |
|---|---|---|
| TRIVIAL | `gemma4:e4b` | Ollama |
| SIMPLE | `deepseek-r1:latest` | Ollama |
| MODERATE | `qwen3.5:9b` | Ollama |
| COMPLEX | `gemini-2.5-flash` | Gemini |
| CRITICAL | `gemini-2.5-pro` | Gemini |

> Tier lokal dibedakan **per kapasitas model** — makin sulit case, makin mampu model (gemma4:e4b ringan → deepseek-r1 → qwen3.5:9b paling mampu lokal). Fallback chain mengikuti urutan yang sama. `MODELS` adalah **default**; user bisa mengubah peta tier→model lewat `/router` (lihat `RouterConfigStore` di bawah) tanpa menyentuh kode.

> ✅ **Resolusi bug (2026-07-02, ditemukan lewat bug report nyata):** sebelumnya tier
> COMPLEX/CRITICAL naik ke Gemini, tapi `_gemini()` tidak bisa memanggil tool sama sekali —
> parameter `tools` tidak pernah diteruskan, jadi model hanya bisa menjawab teks. Efeknya:
> agent (mis. role PM diminta buat PDF) mengklaim sudah memanggil `pdf_write` dan file
> "berhasil dibuat", padahal tool TIDAK PERNAH benar-benar dipanggil — halusinasi murni,
> bukan macet berpikir. Root cause: perbaikan sebelumnya untuk bug "No answer" PRD
> (§ `roles/pm/soul.toml`, reroute PRD/dokumen ke tier COMPLEX) tanpa sadar mengarahkan
> traffic yang BUTUH tool ke provider yang tak bisa memanggil tool. **Sudah diperbaiki:**
> `_gemini()` sekarang menerima `tools` dan mengonversinya ke format `functionDeclarations`
> Gemini (dari schema internal Anthropic-style `input_schema` → `parameters`); response
> `functionCall` di-parse jadi `LLMChunk(type="tool_call", ...)` sama seperti provider lain.
> Diverifikasi lewat reproduksi live: turn PDF sekarang menghasilkan `file_created` event
> nyata, bukan lagi teks yang mengklaim sudah membuat file.

---

## `core/router_config.py` — Override Peta Tier→Model

DB-bound (hanya `DatabaseManager`, §1.6). Menyimpan override peta tier→model sebagai satu key JSON di `app_settings` (`router_model_map`). Router tetap memutuskan TIER; store ini menentukan MODEL tiap tier. Dibaca `AgentLoop` per-turn → di-set ke `router.model_map` (pola sama `threshold_offset`).

### Kelas: `RouterConfigStore`

**`get_map() → dict[Complexity, tuple]`** *(async)*  
Peta aktif. Tanpa override / korup / parsial → fail-safe ke `MODELS` penuh (router tak pernah kehilangan tier).

**`set_map(mapping) → dict`** *(async)*  
Simpan override. `mapping`: `{tier_value: {model, provider}}`. Hanya tier valid + provider dikenal (`ollama`/`gemini`/`anthropic`) yang disimpan.

**`reset()`** *(async)* — hapus override, kembali ke default `MODELS`.

**`is_overridden() → bool`** *(async)* — apakah ada peta kustom aktif.

> Model offline saat dipakai → ditangani `fallback_chain` yang sudah ada (tak ada validasi saat simpan).

---

## `core/agent_identity.py` — Non-Human Identity (TODO.md § Prioritas 9.2)

OpenCLAWN sudah membedakan "agent vs manusia" (`actor_is_agent`, selalu `1`) dan "user mana yang memicu" (`owner_user_id`) — tapi keduanya belum menjawab pertanyaan audit yang lebih tajam: **agent dengan KONFIGURASI mana** yang melakukan tindakan ini? `soul.toml` satu role bisa berubah kapan saja (tool allow-list, `[policy]`, system prompt); tanpa identitas per-versi, dua tindakan role yang sama dengan PERMISSION BERBEDA terlihat identik di audit trail.

Melengkapi § Prioritas 9.1 (`core/audit_chain.py`): hash chaining membuktikan LOG tak diubah; identitas di sini menjawab log itu **tentang siapa**.

**`config_hash(soul) → str`**  
SHA-256 hex penuh dari **seluruh** isi `soul.toml` yang dimuat, di-canonical-kan sebagai JSON `sort_keys` (urutan key TOML tak bermakna semantik, tak boleh memengaruhi hash). Deterministik: konten sama → hash sama, di proses/mesin/waktu mana pun.

**`agent_identity(role, soul) → str`**  
Identitas stabil `"{role}@{hash12}"`. Sengaja menghash **seluruh** dict `soul` (bukan subset field pilihan tangan) — supaya field baru yang ditambahkan ke `soul.toml` di masa depan otomatis ikut tercermin tanpa perlu mengingat memperbarui modul ini. Role sama + config PERSIS sama → identitas sama, lintas sesi/restart. Config berubah (tool dicabut/ditambah, policy diedit, prompt diubah) → identitas baru otomatis, tanpa tabel versioning terpisah.

Dihitung sekali oleh `AgentLoop.__init__` (`self.agent_identity`, setelah `self._soul` di-cache) dan diteruskan ke `RoutingAuditor.log_decision()` dan `ApprovalGate.request()`/`auto_approve()`.

---

## `core/task_graph.py` + `core/task_executor.py` — Task Graph (DAG subtask)

**[§ Task Graph, dari `IMPROVEMENT-Sandbox-Isolation-Parallelization.md` Fase
1+2]** DAG subtask dengan eksekusi paralel — owner memilih **submission
eksplisit** (bukan auto-decompose LLM) untuk versi ini: agent memecah sendiri
satu goal jadi daftar subtask dengan dependency lewat tool `task_graph_submit`
(`docs/tools.md`), bukan lewat modul planner terpisah. Fase lanjutan (sandbox
lifecycle, observability/replay, runtime pluggable) sengaja **ditunda** —
lihat catatan non-goal di bawah.

Beda dari `core/conversation.py` (pipeline/debate/orchestrator, **sekuensial**,
sedikit role tetap merefine SATU artefak bersama, sengaja saling melihat
transkrip): task graph untuk **subtask independen sebanyak apa pun**, sengaja
TIDAK berbagi transkrip mentah (context hygiene) — tiap subtask adalah
`AgentLoop` baru dengan sesi sendiri. Keduanya tetap terpisah, bukan digabung
jadi satu abstraksi (memaksa keduanya jadi satu akan merusak kebenaran
sequential-refinement `conversation.py` ATAU mengalahkan tujuan context-hygiene
task graph).

### `core/task_graph.py` — model murni (tanpa I/O/DB/LLM)

**Dataclass `TaskNode`**: `node_id`, `role`, `prompt`, `depends_on: list[str]`,
`status` (`pending|running|completed|failed|blocked`), `attempt_count`,
`result_summary`, `error`.

**Kelas `TaskGraph(nodes, roles_dir="roles")`**:
- `validate()` — cek `depends_on` ke node tak dikenal, role tak dikenal (cek
  `roles/<role>/soul.toml` ada, SAMA pola `infra/manifest.py::apply_manifest`
  — bukan registry baru), dan siklus (`detect_cycle()`, DFS 3-warna). Node_id
  duplikat dicek di `__init__` (dict comprehension `{n.node_id: n for n in
  nodes}` akan diam-diam menimpa duplikat sebelum `validate()` sempat melihatnya
  — makanya dicek lebih dulu, sebelum dict dibangun). **Fail-closed**: graph
  malformed/cyclic ditolak SELURUHNYA sebelum satu subtask pun mulai.
- `ready_nodes(completed: set[str]) -> list[TaskNode]` — node `pending` yang
  SEMUA `depends_on`-nya ∈ `completed`. Mengasumsikan `completed` konsisten
  dengan `node.status` (caller — `TaskGraphExecutor` — selalu menjaga
  keduanya sinkron).
- `transitive_dependents(node_id) -> set[str]` — semua node yang (langsung/tak
  langsung) `depends_on` node ini, dipakai menandai `blocked` saat satu node
  gagal permanen.
- `is_terminal() -> bool` — tak ada node `pending`/`running` tersisa.

### `core/task_executor.py` — eksekusi sungguhan

**`TaskGraphExecutor(db, config, agent_factory)`** — `agent_factory:
Callable[[AgentConfig], AgentLoop]` disuntik caller (tool), bukan hardcode di
sini (testable dengan `AgentLoop` palsu, lihat `docs/tests.md`).

**`run(task_id, graph, owner_user_id, parent_session_id, goal="") -> dict`**
*(async)* — persist `task_graphs`+`task_nodes` (lihat `docs/database.md`),
lalu jalankan graph sampai tuntas via **penjadwalan event-driven** (bukan
"wave" tetap — begitu satu node selesai, langsung cek ulang node mana yang
BARU siap, node cepat tak menunggu sibling lambat yang tak jadi dependency-nya):
loop `while not graph.is_terminal()`, isi `running: dict[node_id, Task]` dari
`ready_nodes()` (dibatasi `config.task_graph_max_concurrency`), `asyncio.wait(
running.values(), return_when=FIRST_COMPLETED)`, lalu proses yang selesai
(masuk `completed` bila sukses, tandai `transitive_dependents()` sebagai
`blocked` bila gagal permanen). Tak ada yang `ready` DAN tak ada yang `running`
→ sisa `pending` ditandai `blocked` (dependency-nya gagal di cabang lain),
loop selesai — bukan berputar tanpa akhir. Return `{"status":
"completed"|"partial"|"failed", "nodes": {node_id: {status, result_summary,
error}}}` — `"partial"` berarti SEBAGIAN node completed, sebagian
failed/blocked (dihargai sebagai hasil nyata, bukan dibuang jadi "failed" total).

**`_run_node(task_id, node)`** *(async, private)* — retry dengan backoff
eksponensial (`config.task_graph_retry_backoff_sec * 2^(attempt-1)`) sampai
`config.task_graph_max_node_attempts` (INI SEKALIGUS breaker-nya — tak ada
abstraksi circuit-breaker terpisah). Setiap `AgentLoop.run()` dibungkus
`asyncio.timeout(config.task_graph_node_timeout_sec)` DAN try/except di titik
eksekusi (bukan hanya di titik agregasi via `return_exceptions=True`) — fault
containment STRUKTURAL: satu node yang meledak TAK PERNAH menjalar ke
`asyncio.wait`, jadi tak mungkin membatalkan sibling yang jalan bersamaan.

**Pembatalan (audit 2026-09-25).** `run()` memisahkan loop penjadwalan ke `_drive()` dan
ringkasan ke `_finalize()`. Bila executor sendiri dibatalkan (timeout tool di
`AgentLoop._execute_tool`, disconnect), semua child task dibatalkan & ditunggu, node
`pending`/`running` ditandai `failed` ("graph dibatalkan…"), dan `task_graphs.status`
ditutup `failed` sebelum exception diteruskan — sebelumnya subtask tetap jalan tanpa
induk dan baris graph macet `running` selamanya (direproduksi). `task_graph_submit`
kini memakai `Tool.timeout_sec = CONFIG.task_graph_timeout_sec` (default 1800s),
bukan `tool_timeout_sec` (40s) yang jauh di bawah timeout per node (300s). Subtask
mewarisi `user_id` pemilik graph.

**`AgentConfig` untuk tiap subtask** (dibuat `_run_node`, BUKAN opsional):
`session_id=f"{task_id}:{node_id}"` (sesi terpisah — context hygiene, bukan
berbagi transkrip induk), `persist_history=False` (fresh, tak memuat
`session_turns` sesi lain), **`autopilot=True` WAJIB** — subtask di sini TAK
PUNYA listener SSE/UI yang mengawasi sesinya; tool butuh-approval lewat
`ApprovalGate.request()` biasa akan menggantung sampai timeout tanpa siapa pun
pernah melihat kartu approval-nya. Dengan `autopilot=True`, tool semacam itu
diantri sebagai proposal (`ApprovalGate.queue_proposal`, sudah terpasang
`AgentLoop._execute_tool`) — tercatat, bisa ditinjau lewat `GET /approvals`
nanti, TIDAK menggantung graph. Pelajaran langsung dari bug
`scripts/run_evals.py` (TODO.md § Prioritas 8.2).

**Tak ada streaming event subtask ke UI mana pun untuk versi ini** —
`_run_node` menguras `agent.run()` (`async for _ in agent.run(...): pass`)
tanpa forward event kemana pun; parent turn mendapat ringkasan AKHIR sebagai
return value tool `task_graph_submit`. Observability/replay real-time adalah
fase lanjutan yang ditunda (lihat non-goal di bawah).

### `task_id`/`node_id` di audit trail

Diteruskan sebagai kwarg opsional (pola SAMA `agent_identity`, TIDAK PERNAH
wajib, `None` = turn chat biasa) lewat: `AgentConfig.task_id`/`.node_id` →
`RoutingAuditor.log_decision()` → `ApprovalGate.request()`/`auto_approve()`/
`queue_proposal()` (jalur yang SEBENARNYA dipakai subtask, karena
`autopilot=True` selalu) → `ToolAudit.record()`. Kolom nullable di
`routing_events`/`approval_log`/`tool_invocations` (lihat `docs/database.md`).
`RoutingAuditor.finalize()` TIDAK butuh parameter yang sama — UPDATE-nya
dikunci `event_id`, baris yang sama sudah membawa kolom ini dari INSERT
`log_decision()`.

### Observability/replay — `GET /tasks/{task_id}`, `/timeline` (Fase 4, selesai)

**[§ Task Graph Fase 4]** Dibangun BELAKANGAN setelah Fase 1+2 (yang hanya
punya return value tool `task_graph_submit` sebagai satu-satunya cara lihat
hasil graph). `GET /tasks/{task_id}` (`web/main.py`) mengembalikan baris
`task_graphs` + seluruh `task_nodes`-nya; `GET /tasks/{task_id}/timeline`
menggabungkan `routing_events`+`tool_invocations`+`approval_log` (filter
`task_id=?`, diurut `created_at`) jadi satu daftar "replay" lintas node —
kolom/tabel yang sudah ada dari Fase 1+2 membuat ini murah dibangun, tanpa
migrasi baru. Kepemilikan (`task_graphs.owner_user_id`) digerbangi via
`_can_access_owned_resource`, pola sama `GET /chat-sessions/{id}/turns` —
lihat `docs/web.md` untuk skema response lengkap.

### Non-goal versi ini (dicatat, bukan lupa)

- **Auto-decompose LLM** (goal → DAG otomatis) — v1 butuh DAG datang SUDAH
  terstruktur lewat argumen tool `nodes`.
- **Runtime isolasi pluggable** (gVisor/Firecracker) — SUDAH dikerjakan
  (Fase 5, `sandbox_runtime`/`--runtime`, lihat `tools/sandbox.py`).
- **Sandbox lifecycle** (persist/pause/resume/recycle) — SUDAH dikerjakan
  (Fase 3, lihat bagian "Persistent Sandbox" di bawah). Semua 5 fase
  `IMPROVEMENT-Sandbox-Isolation-Parallelization.md` selesai.

### Persistent Sandbox — sandbox lifecycle (Fase 3, selesai)

**[§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3]** Fase terakhir,
sengaja ditunda paling akhir karena satu-satunya yang melonggarkan trade-off
keamanan (owner disetujui EKSPLISIT via `AskUserQuestion`: bangun, opt-in per
sesi, tersedia untuk semua role dengan `code_run` — `dev`/`qa`/`data`).
Sebelum fase ini, setiap `docker run` untuk `code_run` selalu `--rm` +
temp-dir sekali pakai; state (file, package terinstall) hilang total begitu
container keluar. Sekarang sesi bisa memanggil tool `sandbox_persist_enable`
untuk membuat container `docker run -d` + named Docker volume yang bertahan
lintas panggilan `code_run` berikutnya dalam sesi yang sama.

**Lingkup SENGAJA hanya `code_run`, TIDAK PERNAH `shell_run`** — `shell_run`
ada murni untuk inspeksi workspace ASLI read-only; `code_run` sudah sama
sekali tak pernah mount workspace asli (kode ditulis ke temp-dir sekali
pakai), jadi mengganti mount itu dengan volume persisten adalah perubahan
mandiri tanpa mencampur dua concern berbeda.

Flag keamanan wajib (`--network none`, `--read-only`, non-root,
`no-new-privileges`, `--runtime` bila non-default) TETAP tak berubah untuk
container persisten — HANYA `/work` yang jadi writable+persisten lewat named
volume, menggantikan mount temp-dir `:ro`. Lihat `infra/sandbox_lifecycle.py`
(module docstring) untuk rasionalisasi lengkap.

**Alur:** `sandbox_persist_enable` (`requires_approval=True`, `_TRUST_MODE_EXEMPT`
— sekelas sensitivitas `build_sandbox_image`) → `DockerSandbox.create_persistent`
→ baris `session_sandbox_container` (lihat `docs/database.md`) → ContextVar
`CURRENT_PERSISTENT_SANDBOX` (`infra/sandbox_lifecycle.py`, pola SAMA
`CURRENT_SANDBOX_IMAGE`/`CURRENT_WORKSPACE_ROOT`) dipulihkan `AgentLoop.run()`
tiap turn dari DB, sehingga bertahan lintas turn maupun restart server. Sesi
yang tak pernah opt-in: `effective_persistent_container()` selalu `None`,
`code_run` byte-identik jalur ephemeral lama.

**Auto-resume:** bila container sedang `paused` (idle di-pause reaper) dan
sesi memanggil `code_run` lagi, `AgentLoop.run()` otomatis
`resume_persistent` sebelum turn berjalan — transparan bagi model, tak perlu
tool "resume" terpisah.

**Batas DoS baru:** `AppConfig.sandbox_persist_max_containers` (default 5)
dicek `sandbox_persist_enable` sebelum membuat container baru — permukaan
risiko yang tak ada di model ephemeral (banyak sesi opt-in sekaligus bisa
membebani host tanpa batas).

### `core/sandbox_reaper.py` — `SandboxReaper`

Loop asyncio in-process, bentuk **SAMA PERSIS** `AutopilotScheduler` di bawah
(`start()`/`stop()`/`_loop()`/`run_due_once()`, `add_done_callback` crash
logger) — dua modul memecahkan masalah bentuk sama ("cek jadwal/keadaan tiap
tick, ambil tindakan"). Dipasang `web/main.py` lifespan sama seperti
`autopilot_scheduler`.

**`run_due_once(now=None) → dict`** *(async)* Evaluasi SEMUA baris
`session_sandbox_container`: idle > `sandbox_persist_idle_ttl_sec` (default
600s) & `state=="running"` → `pause_persistent` + `set_state("paused")`; idle
> `sandbox_persist_destroy_ttl_sec` (default 3600s, dicek TERLEPAS dari
state, selalu jendela yang lebih panjang) → `destroy_persistent` + hapus
baris DB permanen. Return `{"paused": [...], "destroyed": [...]}`
(`session_id`) — dipisah dari `_loop` agar test memicu satu evaluasi tanpa
menunggu tick nyata. Container Docker & baris SQLite sama-sama bertahan
lintas restart proses app — reaper yang start ulang melanjutkan dari
`last_used_at` yang sama, tak ada yang jadi yatim.

---

## `core/audit_chain.py` — Tamper-Evident Audit Trail (TODO.md § Prioritas 9.1)

Rantai hash **append-only** atas titik keputusan agent + checkpoint manusia. Menjawab EU AI Act Article 12 (enforceable 2026-08-02) dan menjadikan pilar README "Immutable Audit Evidence" klaim yang **didukung implementasi** — sebelumnya `routing_events`/`approval_log` hanya baris SQLite biasa yang bisa diubah/dihapus tanpa jejak.

**Kenapa tabel terpisah, bukan kolom hash di tabel audit yang ada:** `routing_events` DIMUTASI berkali-kali setelah INSERT (`finalize()`, `check_correction()` di turn berikutnya, `set_human_feedback()` kapan saja). Hash in-place akan invalid tiap mutasi → rantai tak akan pernah verify. Di sini mutasi = entry BARU; entry lama tak pernah disentuh. Efek samping yang berguna: urutan "diputuskan → diselesaikan → dikoreksi" terlihat sebagai sejarah, bukan satu baris yang ditimpa.

### Konstanta: entry type

`routing.decision` (sebelum LLM dipanggil) · `routing.finalized` (sesudah turn selesai) · `approval.requested` (checkpoint manusia dibuka) · `approval.decided` (manusia memutuskan / timeout) · `approval.auto` (trust mode MELEWATI klik manusia — dirantai justru karena melewatinya) · `routing.corrected` (user mengoreksi turn sebelumnya) · `routing.human_feedback` (rating eksplisit 1-5).

Sengaja **selektif**: hanya titik keputusan relevan-compliance. Bisa ditambah nanti tanpa memecah rantai lama.

**`routing.corrected`/`routing.human_feedback` DIRANTAI** (§ Prioritas 9.1 follow-up (a), direvisi dari keputusan awal "tak dirantai — sinyal kalibrasi, bukan bukti tindakan agent"): keduanya BUKAN cuma umpan balik kalibrasi router — mereka bukti bahwa satu tindakan agent ternyata bermasalah menurut user, relevan-langsung untuk traceability EU AI Act Article 12. Tanpa dirantai, siapa pun dengan akses tulis DB bisa diam-diam menghapus jejak bahwa user pernah mengoreksi/memberi rating buruk. Diwire di `RoutingAuditor.check_correction()` (hanya bila ADA event sebelumnya untuk sesi — turn pertama tak menulis entry palsu) dan `RoutingAuditor.set_human_feedback()` (hanya bila rating valid & `event_id` ditemukan). Kontrak return value KEDUA fungsi **tidak berubah** oleh penambahan ini.

### Kelas: `AuditChain`

**Audit 2026-09-26:** trigger `trg_append_only_audit_chain` (BEFORE UPDATE → ABORT) kini menegakkan append-only yang sebelumnya hanya diklaim komentar (dulu hanya DELETE yang diblokir). `verify()` membaca rantai per batch (`VERIFY_BATCH_SIZE` = 2000, keyset pagination) dan menyerahkan event loop di antaranya — sebelumnya seluruh rantai dimuat & di-hash sekaligus. Catatan: bila baris >180 hari suatu saat di-prune (diizinkan trigger retensi), `verify()` dari genesis akan melaporkan putus di baris pertama yang tersisa — anchoring yang membedakan pruning sah vs manipulasi.

**`append(entry_type, payload, ref_table="", ref_id=None) → str | None`** *(async)*
Tambah satu entry ke ujung rantai; return `record_hash` (atau `None` bila gagal). Penulisan **ATOMIK dalam satu statement SQL** — `prev_hash` dibaca lewat subquery di dalam INSERT yang sama, sehingga dua turn bersamaan tak bisa membaca head yang sama lalu menulis rantai bercabang (yang akan tampak sebagai "rantai rusak" padahal tak ada manipulasi — alarm palsu yang merusak kepercayaan pada mekanisme ini). Hash dihitung fungsi SQLite `SHA256` yang didaftarkan `DatabaseManager` — pola sama `POWER()` untuk skill decay.

**FAIL-SOFT (keputusan sadar):** kegagalan menulis rantai TIDAK menjatuhkan turn user — hanya di-log error. Alasannya: entry yang hilang tetap terdeteksi `verify()` sebagai lompatan hash (jadi kegagalan tak pernah senyap), sedangkan menggagalkan turn karena masalah audit membuat sistem berhenti melayani justru saat DB bermasalah. Konsisten pola fail-soft audit lain (`queue_proposal`, `_log_attempt`).

**`verify() → dict`** *(async)*
Return `{"ok", "checked", "broken_at", "reason"}`. Mengecek **dua** hal per entry: (1) `prev_hash` cocok `record_hash` entry sebelumnya (rantai tak terputus/tersisip), dan (2) `record_hash` benar hasil hash isi entry itu (isi tak diubah). Mengecek hanya salah satu tak cukup — (1) saja lolos bila isi diubah tanpa menyentuh hash; (2) saja lolos bila entry di tengah dihapus. `broken_at` = `id` entry pertama yang bermasalah, supaya operator tahu **sejak kapan** riwayat tak bisa dipercaya.

**`head() → dict | None`** *(async)*
Entry terakhir (`id`, `record_hash`, `created_at`) — untuk **anchoring**.

### Batas jaminan (jangan diklaim lebih dari ini)

Hash chain membuat perubahan retroaktif **terdeteksi**, bukan **mustahil**. Dua batasan yang dikunci test (`tests/test_audit_chain.py`) agar tak dilebih-lebihkan di dokumentasi:

| Serangan | Ditangkap `verify()`? | Yang menangkapnya |
|---|---|---|
| Isi entry diubah | ✅ | `record_hash` tak cocok isi |
| Entry di tengah dihapus / disisipkan / ditukar urutan | ✅ | `prev_hash` menggantung |
| Entry **terakhir** dihapus (truncation) — data < 180 hari | ❌ (`verify()` sendirian) | ✅ **mustahil secara struktural** — trigger retensi (`infra/retention.py`) menolak DELETE-nya sama sekali |
| Entry **terakhir** dihapus (truncation) — data ≥ 180 hari | ❌ (`verify()` sendirian) | ✅ oleh `core/audit_anchor.py` (§ Prioritas 9.1 follow-up) |
| **Seluruh** rantai ditulis ulang dengan hash konsisten — data < 180 hari | ❌ (`verify()` sendirian) | ✅ **mustahil secara struktural**, alasan sama |
| **Seluruh** rantai ditulis ulang — data ≥ 180 hari | ❌ (`verify()` sendirian) | ✅ oleh `core/audit_anchor.py`, alasan sama |

Karena itu `GET /audit/verify` mengembalikan `head` DAN `anchors` (lihat `core/audit_anchor.py` di bawah) — mekanisme anchoring lokal SUDAH ADA, tapi kebijakan "salin file anchor ke mana" tetap di luar scope kode (lihat batas jaminan anchoring sendiri di bawah). Tanda tangan kriptografis per-entry (ECDSA, pola IETF `draft-sharif-agent-audit-trail`) tetap di luar scope: butuh manajemen kunci yang belum ada di proyek ini.

**Fungsi modul:** `canonical_payload(payload)` (JSON `sort_keys` + separator rapat), `compute_hash(body, prev_hash)` (satu-satunya definisi hash — dipakai saat menulis maupun verifikasi supaya tak bisa divergen), `_canonical_body(...)` *(private)*. Body dibangun sebagai **JSON kanonik**, bukan penggabungan berdelimiter (`a|b|c`), karena nilai yang mengandung delimiter bisa membuat dua entry berbeda menghasilkan body identik — celah tabrakan yang diuji `test_delimiter_injection_does_not_collide`.

> **ASUMSI:** ini bukan RFC 8785 (JCS) penuh — cukup untuk verifikasi oleh implementasi ini sendiri (satu-satunya konsumen saat ini). Bila sistem LAIN perlu memverifikasi rantai kita, JCS penuh jadi relevan, terutama untuk float (aturan serialisasinya beda antar bahasa).

---

## `core/audit_anchor.py` — Anchoring (TODO.md § Prioritas 9.1 follow-up)

Menutup DUA batas jaminan `AuditChain.verify()` di atas (truncation, rewrite penuh) dengan menyimpan snapshot `(id, record_hash)` ke **file terpisah** dari database (JSON Lines, append-only) secara berkala, lalu memverifikasi titik yang pernah di-anchor masih ada di tabel dengan hash yang sama persis.

**`write_anchor(db, anchor_path) → dict | None`** *(async)*  
Tulis satu baris anchor baru bila `head()` rantai berbeda dari anchor terakhir tersimpan. **Idempoten** — dipanggil berulang (cron) tanpa aktivitas baru tidak menumpuk baris duplikat. Return `None` bila rantai kosong atau tak ada perubahan sejak anchor terakhir.

**`verify_against_anchors(db, anchor_path) → dict`** *(async)*  
Untuk tiap anchor tersimpan: baris `id` itu HARUS masih ada di `audit_chain` dengan `record_hash` yang SAMA. Baris hilang → truncation/rewrite (§ SQLite menggunakan kembali id terkecil kosong untuk `INTEGER PRIMARY KEY` biasa setelah tabel dikosongkan, jadi rewrite penuh bisa membuat `id` yang sama muncul lagi dengan hash BERBEDA — tetap tertangkap perbandingan hash). Return `{"ok", "anchors_checked", "failed", "reason"}`. `anchors_checked=0` (file belum ada) BUKAN kegagalan — belum pernah di-anchor.

### Batas jaminan anchoring itu sendiri (jujur, sama semangat di atas)

File anchor **by default di disk yang sama** dengan database — penyerang dengan akses tulis penuh ke filesystem bisa mengubah keduanya secara konsisten. Nilai mekanisme ini SEBELUM disalin off-host: (1) menangkap korupsi/bug, bukan cuma serangan sengaja; (2) format berbeda (JSONL vs tabel SQL) berarti penyerang harus tahu dan mengubah DUA representasi. Nilai **sungguhan** (independen dari mesin yang dijaga) baru didapat kalau operator menyalin file ini off-host secara berkala — kebijakan "disalin ke mana" tetap di luar scope kode, sama seperti `scripts/backup_db.py` tak mengatur ke mana backup disalin.

**Konfigurasi:** `AppConfig.audit_anchor_path` (default `data/audit_anchors.jsonl`, env `OPENCLAWN_AUDIT_ANCHOR_PATH`) — file terpisah dari `db_path` secara sengaja.

**Pemicu:** `scripts/anchor_audit_chain.py` (dijalankan cron/systemd timer, exit code 1 bila `--verify` gagal — untuk alerting) ATAU `POST /audit/anchor` (manual dari Web UI, `docs/web.md`).

---

## `core/audit.py` — Inovasi 1

Mencatat setiap keputusan routing dan apakah terbukti tepat.

### Konstanta: `CORRECTION_SIGNALS`

Daftar kata/frasa yang menandakan user mengoreksi respons sebelumnya (sinyal feedback). Mencakup Indonesia & English (core locale-neutral §1.5). Dicocokkan per-kata (batas kata), frasa "salah satu" dikecualikan.

### Konstanta: `CORRECTION_SIGNALS_LEADING` / Fungsi: `is_correction(user_message) → bool`

Audit 2026-09-25: sinyal LEMAH (`harusnya`, `should be`, `no,`, `no.`, `nope`) hanya dihitung bila MEMBUKA pesan — sebelumnya dicocokkan di mana saja sebagai substring, sehingga permintaan biasa ("file yang harusnya berisi...", "pilih salah satu") memicu koreksi palsu → refine/reset skill dan data kalibrasi tercemar. `check_correction` memakai `is_correction`.

### Kelas: `RoutingAuditor`

**`log_decision(session_id, role, query, route, user_id="default", agent_identity=None) → int`** *(async)*  
Catat keputusan routing ke tabel `routing_events` **sebelum** LLM call. Return `lastrowid` (dipakai sebagai `event_id` untuk `finalize`). Semua 8 dimensi dicatat. `user_id` (§ Audit log format actor_is_agent, TODO.md Prioritas 2) — `AgentConfig.user_id`, default `"default"` selaras single-user design saat ini (CLAUDE.md §7). `actor_is_agent` TIDAK diparameterkan — selalu `1` via `DEFAULT` kolom (setiap baris tabel ini memang tindakan agent), pola audit log standar pasar (GitHub control plane) yang memudahkan integrasi SIEM eksternal. `agent_identity` (§ Prioritas 9.2, `core/agent_identity.py`) — `None` untuk caller lama yang belum menghitungnya (backward-compat).

Juga menulis entry `routing.decision` ke rantai audit (`self.chain`, lihat `core/audit_chain.py`) — payload ringkas (model/provider/complexity/`query_preview` 200 char), bukan salinan penuh baris; `ref_id` menunjuk ke `routing_events` untuk data lengkap.

**`finalize(event_id, turn, evidence=None) → None`** *(async)*  
Update record dengan hasil aktual **setelah** turn selesai: token in/out, cost, latensi, fallback flag. `evidence` (opsional, § Evidence-Based Response TODO.md Prioritas 2) — dict `{policy, memory, guardrail}` di-serialize JSON ke kolom `evidence_json`, query-able via `GET /evidence/{event_id}` (`docs/web.md`). Dibangun di `AgentLoop.run()` dari `route`/`active_skills`/hasil guardrail OUTPUT — semua data yang SUDAH tersedia sinkron saat turn selesai, tidak menambah query baru.

Juga menulis entry `routing.finalized` ke rantai audit — entry **baru**, bukan mengubah entry `routing.decision` (rantai append-only, lihat `core/audit_chain.py`).

**`check_correction(user_message, session_id) → bool`** *(async)*  
Dipanggil di **awal setiap turn** (oleh `AgentLoop.run`). Jika pesan user mengandung sinyal koreksi, update record turn **sebelumnya** di session yang sama dengan `had_correction=1`. Aman dipanggil selalu — UPDATE hanya kena bila ada event sebelumnya untuk session. (Tidak boleh di-gate `self.history`: AgentLoop dibuat baru tiap request web → history selalu kosong → koreksi tak pernah terdeteksi.) Return `True` murni berdasar sinyal di teks pesan (dipakai `SkillFeedback.resolve_previous`) — **kontrak ini tak berubah** oleh penambahan chain di bawah.

Juga menulis entry `routing.corrected` ke rantai audit (§ Prioritas 9.1 follow-up (a)) — **HANYA bila ada event sebelumnya untuk session ini** (di-SELECT eksplisit dulu sebelum UPDATE, supaya turn pertama dengan kata "salah" di dalamnya tidak menulis entry rantai palsu yang menunjuk ke event yang tak pernah ada).

**`calibration_report() → list[dict]`** *(async)*  
Agregasi per `complexity_label`: total event, jumlah koreksi, correction rate (%), avg cost. Dipakai oleh `/metrics` dan `RoutingCalibrator`.

**`role_report() → list[dict]`** *(async)*  
Runtime Evaluation Engine (§ Prioritas 2 TODO.md): agregasi per **role/agent** (bukan per `complexity_label`) — total event, koreksi, correction rate, avg cost, avg latency, `avg_human_feedback`. `avg_human_feedback` dihitung `AVG()` SQL yang otomatis mengabaikan `NULL` — jadi `NULL` di hasil berarti "belum ada yang menilai role ini", BUKAN "dinilai buruk" (beda makna dari `0`). Dipakai `/metrics` (HTML) dan `GET /metrics/roles` (JSON, `docs/web.md`).

**`set_human_feedback(event_id, rating) → bool`** *(async)*  
Simpan rating eksplisit 1-5 user untuk satu turn ke `routing_events.human_feedback` — sinyal **eksplisit**, beda dari `had_correction` (disimpulkan implisit dari kata di pesan berikutnya via `check_correction`). Return `False` (tanpa menulis) bila `rating` di luar 1-5 atau `event_id` tidak ditemukan (`cursor.rowcount == 0`) — caller (`POST /feedback/{event_id}`, `docs/web.md`) yang menerjemahkan ini jadi HTTP 400/404.

Juga menulis entry `routing.human_feedback` ke rantai audit (§ Prioritas 9.1 follow-up (a)) — hanya bila rating valid **dan** `event_id` benar-benar ter-update (`cursor.rowcount > 0`), supaya rating tak valid/event tak dikenal tidak ikut menulis entry rantai.

**`cost_savings_report() → dict`** *(async)*  
Estimasi penghematan biaya dari hybrid routing (§ Prioritas 9.4). **TIDAK memakai kolom `routing_events.cost_usd`** — kolom itu SELALU `0.0` untuk setiap baris, karena `SmartRouter.MODELS` dan `RouterConfigStore.get_map()` sengaja menyetel `cost_per_1k=0.0` untuk semua tier ("cost nyata tak dipetakan; jangan tebak" — keputusan yang benar untuk keputusan routing LIVE, tapi berarti tak ada data biaya nyata untuk diagregasi). Method ini menghitung ULANG dari `model_chosen` + token aktual via tarif publik `core/cost_pricing.py::estimate_cost_usd`.

*Counterfactual* = biaya seandainya token yang sama diproses model tier `Complexity.CRITICAL` **default** (`SmartRouter.MODELS`, bukan peta yang mungkin di-override via `/router`) — baseline tetap, supaya angka penghematan tak bergeser di bawah kaki hanya karena operator mengubah konfigurasi model.

Baris dengan `model_chosen` di luar tabel harga (`turns_unpriced`) DIKELUARKAN dari agregat, bukan dianggap gratis. Return dict: `is_estimate` (selalu `True`), `turns_counted`, `turns_unpriced`, `baseline_model`, `actual_cost_usd`, `counterfactual_cost_usd`, `estimated_savings_usd`, `estimated_savings_pct`, `pricing_verified_on`. Dipakai `/metrics` (kartu HTML) dan `GET /metrics/cost-savings` (JSON, `docs/web.md`).

**`identity_report() → list[dict]`** *(async)*  
Non-Human Identity (§ Prioritas 9.2): daftar `(role, agent_identity)` yang pernah aktif, dengan `total`, `first_seen`, `last_seen`. Menjawab pertanyaan audit "agent dengan konfigurasi mana yang aktif pada tanggal Y" langsung dari data yang ada, TANPA tabel versioning terpisah. Baris `agent_identity IS NULL` (dicatat sebelum kolom ini ada, atau caller lama) DIKELUARKAN — laporan ini soal identitas yang **diketahui**. Satu `role` dengan **lebih dari satu** `agent_identity` berarti `soul.toml` role itu pernah berubah. Dipakai `GET /metrics/identities` (`docs/web.md`).

---

## `core/cost_pricing.py` — Referensi Harga Model (§ Prioritas 9.4)

Tabel harga publik untuk **estimasi retrospektif**, bukan untuk keputusan routing live (itu tetap "jangan tebak", lihat `core/router_config.py`). Setiap baris `MODEL_PRICING_USD_PER_1M` diberi sumber & tanggal verifikasi (`PRICING_VERIFIED_ON`) di komentar modul — jangan tambah model tanpa sumber terverifikasi.

**`estimate_cost_usd(model, tokens_in, tokens_out) → float | None`**  
`(tokens_in × tarif_input + tokens_out × tarif_output) / 1_000_000`. Return `None` bila `model` tak ada di tabel — caller **wajib** mengeluarkan baris ini dari agregat, bukan memperlakukan `None` sebagai `0` (biaya tak diketahui ≠ biaya nol). Tidak memperhitungkan prompt caching, batch discount, atau tarif kontrak kustom — hasil selalu estimasi, bukan tagihan nyata.

---

## `core/eval_harness.py` — Eval Harness (TODO.md § Prioritas 8.2)

Regression test kualitas JAWABAN agent — bukan cuma routing (I1) atau kualitas skill (I3). Menjawab "apakah perubahan prompt/model/router menurunkan kualitas jawaban" secara sistematis (mirip promptfoo/evals), sebelumnya cuma bisa diketahui dari laporan user setelah fakta.

**Desain sengaja sederhana:** skor via **rubrik deterministik** (substring/tool-called/panjang minimum), BUKAN LLM-judge — LLM-judge menambah non-determinisme dan biaya (satu LLM call lagi per kasus) untuk manfaat belum terbukti perlu. Kalau nanti dibutuhkan, LLM-judge harus ditambah sebagai mode terpisah yang **tunduk aturan evaluator≥generator** (I3, `EVALUATOR_FOR`) — jangan ditambah tanpa aturan itu diperiksa ulang.

**Pemisahan sengaja dari `scripts/run_evals.py`:** modul ini HANYA logika murni (parsing YAML, evaluasi rubrik) — TIDAK menyentuh `AgentLoop`/LLM sama sekali, supaya bisa diuji lewat pytest biasa tanpa melanggar CLAUDE.md §5 ("LLM: selalu mock"). Menjalankan kasus lewat agent sungguhan (butuh Ollama nyala) ada di `scripts/run_evals.py`, di luar suite pytest.

### Dataclass: `EvalCase`

`name`, `role`, `input`, `setup_files` (dict `{path_relatif: isi}` untuk file yang dibuat di workspace sebelum agent dijalankan), `expect` (dict rubrik), `source_path`.

### Dataclass: `EvalResult`

`case_name`, `passed`, `failures` (list pesan kegagalan, SEMUA dilaporkan bukan cuma yang pertama), `tool_calls` (nama tool yang dipanggil), `answer_preview` (dipotong 200 karakter).

### Konstanta: `SUPPORTED_EXPECT_KEYS`

`contains`, `not_contains`, `tool_called`, `tool_not_called`, `min_length` — dikunci test agar tak diam-diam divergen dari yang benar-benar dicek `evaluate_rubric()`.

**`load_eval_cases(path) → list[EvalCase]`**  
Muat dari satu file YAML atau semua `*.yaml` di satu direktori. `role` diambil dari NAMA FOLDER induk (`evals/dev/x.yaml` → role `"dev"`), bukan field eksplisit — menghindari duplikasi/typo. Satu file YAML = satu LIST kasus (bukan satu kasus per file), memudahkan pengelompokan tematik. Raise `ValueError` bila isi file bukan list.

**`evaluate_rubric(case, answer, tool_calls) → EvalResult`**  
Pure function — cek `answer`/`tool_calls` terhadap `case.expect`. `contains`/`not_contains` case-insensitive. Tanpa `expect` sama sekali → selalu lolos (tak ada kriteria = tak ada yang bisa gagal).

---

## `core/crystallizer.py` — Inovasi 3

Agent menilai kualitas solusinya sendiri sebelum menyimpan sebagai skill.

### Konstanta

- `MIN_TOOL_CALLS = 3` — syarat minimum tool call sebelum crystallize dicoba
- `CONFIDENCE_THRESHOLD = 4` — batas bawah confidence (dari 5)
- `EVALUATOR_FOR` — map dari generator model ke evaluator model

**Aturan kritis:** evaluator harus **minimal setara** generator. Solusi Sonnet tidak boleh dinilai model 7B.

**`refine_on_correction(skill_id, correction_trace) → dict`** *(async)* — **I3**  
Perbaiki skill yang menyesatkan saat dipakai (turn-nya dikoreksi). Evaluator ≥ generator menulis ulang konten; diterapkan HANYA bila `improved && confidence ≥ CONFIDENCE_THRESHOLD`. Konten lama → `skill_versions` (revertible), `version += 1`. Confidence rendah → konten TIDAK disentuh (fail-safe). Dipicu via `SkillFeedback`, dijepit `refine_max_per_pass`.

```python
EVALUATOR_FOR = {
    "gemma4:e2b":  ("ollama",     "gemma4:e4b"),
    "gemma4:e4b":  ("ollama",     "gemma4:12b"),
    "gemma4:12b":  ("anthropic",  "claude-haiku-4-5-20251001"),
    "claude-haiku-4-5-20251001": ("anthropic", "claude-haiku-4-5-20251001"),
    "claude-sonnet-4-6":         ("anthropic", "claude-sonnet-4-6"),
}
```

### Kelas: `ConfidenceCrystallizer`

**`should_attempt(history) → bool`**  
Return True jika total tool call dalam history ≥ `MIN_TOOL_CALLS`.

**`__init__(role, llm, db, tenant_id="default")`** — `tenant_id` (audit 2026-09-25) ditulis ke `skills` saat INSERT dan memfilter `refine_on_correction`.

**`crystallize(task, solution, history, generator_model) → dict`** *(async)*  
**Memory poisoning (audit 2026-09-26):** konten skill dipindai `security/skill_scanner.scan_skill` sebelum disimpan — temuan berisiko tinggi (mis. direktif `web_fetch https://…`, `vault:KEY`) memaksa status `draft` walau evaluator memberi confidence tinggi. `refine_on_correction` dan merge curator memakai pemindaian yang sama sebelum menimpa skill aktif. Alasan: sejak putaran 4 isi skill disuntik ke prompt setiap turn.
Proses crystallization lengkap:
1. Pilih evaluator dari `EVALUATOR_FOR`. **Audit 2026-09-25 (#5):** bila `stream_with_fallback` mengirim chunk `fallback` (evaluator yang diminta gagal, diganti model lain), hasil dianggap **unverified** → selalu `draft`, dan `evaluator` yang dicatat = model pengganti. `refine_on_correction` dengan evaluator fallback → `skipped`.
2. Jalankan self-evaluation via LLM
3. Tentukan status: `"active"` jika confidence ≥ 4 dan tidak ada critical gaps, `"draft"` jika tidak
4. Simpan ke tabel `skills`
5. Catat percobaan ke `crystallization_log` via `_log_attempt` (observability Inovasi 3)

Return dict dengan `skill_name`, `status`, `evaluator`, `confidence`, `critical_gaps`, `reasoning`.

**`_log_attempt(skill_name, generator_model, evaluator_model, status, ev)`** *(async, private)*  
Catat satu percobaan kristalisasi (termasuk `draft`/`duplicate`) ke `crystallization_log` agar keputusan evaluator kasat mata di `/skills`. Fail-soft.

**`_self_evaluate(task, solution, provider, model) → dict`** *(async, private)*  
Prompt evaluator model untuk menilai solusi dalam format JSON ketat: `{confidence, critical_gaps, reasoning}`.

**`_parse(raw) → dict`** *(private)*  
Parse JSON response evaluator. Jika parse gagal → fail-safe ke `confidence=1, critical_gaps=True` (skill tidak masuk active).

**`_format(task, steps, solution, ev) → str`** *(private)*  
Render konten skill sebagai markdown terstruktur.

**`_slug(task) → str`** *(private)*  
Buat nama skill dari 5 kata pertama task (`"task-langkah-pertama"`).

---

## `core/compactor.py`

Merakit `messages` list dengan batas token. Memastikan context tidak melebihi `max_context_tokens`.

Dua strategi saat budget habis:
- **default** — `build()` MEMOTONG turn lama (truncation). Bodoh tapi jujur: yang hilang benar-benar hilang, tak ada yang dikarang.
- **opt-in** — `compact()` MERINGKAS turn lama jadi satu blok (terinspirasi `chopratejas/headroom`) sebelum `build()`. Hemat token tanpa kehilangan konteks total (§1.4). Diaktifkan via `/settings` (mode `off`|`local`|`cloud`); default `off`.

### Fungsi: `_estimate_tokens(text) → int`

Heuristik `len(text) // 4` (±4 karakter per token). Tidak butuh dependency tiktoken.

### Kelas: `ContextCompactor`

**`compact(history, summarizer, *, keep_recent=4, min_old_turns=3, reserve_tokens=0) → list`** *(async)*  
Ringkas turn lama jadi satu turn ringkasan (`[compacted] …`) bila history melebihi budget, menyisakan `keep_recent` turn terbaru UTUH. `summarizer` adalah callable async yang di-inject `AgentLoop` (membungkus LLM tier lokal/cloud) — seam bersih agar compactor tetap extractable & bisa di-test tanpa LLM. **Fail-safe (§1.3):** history muat / turn lama < `min_old_turns` / summarizer error / ringkasan kosong / sudah ada blok ringkasan → kembalikan history asli (lalu `build()` truncation seperti biasa). Tak pernah mengubah input maupun crash turn.

**`build(soul, memory, history, user_message) → list[dict]`**  
Rakit messages dengan urutan:
1. System prompt (soul + memory block)
2. History turns (dari terbaru, potong jika budget habis, maks 20 turns)
3. User message baru

**`estimate_context_tokens(messages) → int`**  
Estimasi token total context window (prompt-side) dengan heuristik yang sama dengan trimming. Dipakai `AgentLoop` untuk memancarkan meter budget token (§1.4) di event `usage` (`context_tokens` + `max_context_tokens`), dirender frontend sebagai bar yang menguning/memerah saat mendekati batas.

**`_build_system(soul, memory) → str`** *(private)*  
Gabungkan soul prompt dengan memory yang relevan:
- `## State` dari L1 (max 20 item)
- `## Facts` dari L2 (max 10 fakta, urut importance)
- `## Active Skills` dari L3 (max 5 skill). **Audit 2026-09-26:** sebelumnya HANYA nama skill — model tak pernah melihat langkah hasil kristalisasi. Kini 3 skill teratas disuntik dengan isi bagian `## Trigger`/`## Steps`/`## Outcome` (`_skill_body`, dipotong 700 char; `Self-evaluation`/`Metadata` dibuang), sisanya nama saja; skill `draft` diberi tanda "belum terverifikasi".
- **Penanda `DYNAMIC_CONTEXT_MARKER`** memisahkan soul (stabil) dari seluruh konteks dinamis di atas. `core/llm_client.py::split_system` memberi `cache_control` HANYA ke bagian soul untuk Anthropic (sebelumnya memori yang berubah tiap turn ikut di blok ber-cache → prompt caching tak pernah kena); provider lain menerima teks utuh tanpa penanda (`_plain_system`). Tetap satu pesan system — router memakai `len(messages)` sebagai dimensi.
- `## Past Sessions` dari L4 (max 3 arsip)

---

## `core/calibration.py` — Inovasi 1 (lanjutan)

Dua bagian: `RoutingCalibrator` (advisor MURNI, tanpa DB) menerjemahkan data audit menjadi rekomendasi; `CalibrationStore` (DB-bound) menutup loop dengan menyimpan offset threshold aktif + jejak audit. **Apply tetap keputusan manusia** (tombol di `/metrics`) — bukan auto-apply.

### Konstanta

| Konstanta | Nilai | Keterangan |
|---|---|---|
| `MIN_SAMPLE_FOR_SIGNAL` | `10` | Sampel minimum agar saran dianggap valid |
| `HIGH_CORRECTION_RATE` | `20.0` | % koreksi → under-provisioned |
| `LOW_CORRECTION_RATE` | `5.0` | % koreksi → over-provisioned (khusus label cloud) |
| `CLOUD_LABELS` | `{"complex", "critical"}` | Label yang pakai Claude (berbiaya) |
| `ROUTER_OFFSET_KEY` | `"router_threshold_offset"` | Key di `app_settings` tempat offset aktif disimpan (dibaca `SmartRouter`) |
| `OFFSET_MIN`, `OFFSET_MAX` | `-3`, `3` | Batas offset agar kalibrasi tak pernah ekstrem |

### Dataclass: `Recommendation`

| Field | Keterangan |
|---|---|
| `label` | Complexity label yang disarankan untuk diubah |
| `issue` | `"under_provisioned"` atau `"over_provisioned"` |
| `correction_rate` | Correction rate (%) label ini |
| `sample_size` | Jumlah sampel yang dianalisis |
| `suggestion` | Teks saran yang bisa dibaca manusia |
| `offset_delta` | Arah geser offset disarankan: `-1` (under, naik tier lebih cepat) atau `+1` (over, bertahan murah) |

### Kelas: `RoutingCalibrator`

Murni dan extractable: input berupa `list[dict]` dari `calibration_report()`, tidak sentuh DB langsung.

**`__init__(min_sample, high_rate, low_rate)`**  
Parameter bisa di-override untuk kebutuhan testing.

**`analyze(report) → list[Recommendation]`**  
Loop seluruh report:
- Skip jika sampel < `min_sample`
- `rate >= high_rate` → `under_provisioned` + saran naik level
- `rate <= low_rate` DAN label cloud DAN ada cost → `over_provisioned` + saran turun level

**`summary(report) → dict`**  
Return dict siap-tampil untuk endpoint `/metrics`:
```json
{
  "total_events": 42,
  "has_enough_data": true,
  "net_offset_delta": -1,
  "recommendations": [...]
}
```
`net_offset_delta` = arah geser global (jumlah `offset_delta` semua saran, dijepit ke `{-1,0,+1}`). Frontend memakainya untuk tombol Apply satu-klik; `0` artinya saran saling meniadakan.

**`_suggest_upgrade(label) → str`** *(private)*  
Teks saran untuk label under-provisioned: arahkan ke tier di atasnya.

**`_suggest_downgrade(label) → str`** *(private)*  
Teks saran untuk label cloud over-provisioned: turun ke tier lebih murah.

**`_neighbor(label, direction) → str | None`** *(private)*  
Kembalikan label sebelum/sesudah dalam `COMPLEXITY_ORDER`, atau `None` jika sudah di ujung.

### Kelas: `CalibrationStore`

DB-bound (hanya bergantung `DatabaseManager`, §1.6). Mengelola offset threshold aktif + jejak audit untuk loop tertutup. Offset aktif disimpan di `app_settings[ROUTER_OFFSET_KEY]` dan dibaca `SmartRouter` setiap turn (`AgentLoop` set `router.threshold_offset` sebelum `decide()`).

**`get_offset() → int`** *(async)*  
Offset aktif (default `0` = router asli). Fail-safe ke `0` bila nilai korup — tidak pernah meng-crash router.

**`apply(delta, reason, source="calibration") → dict`** *(async)*  
Geser offset sebesar `delta` (dijepit ke `[OFFSET_MIN, OFFSET_MAX]`), nonaktifkan baris audit aktif sebelumnya, tulis baris baru `active=1` ke `calibration_log`, update `app_settings`. Return `{old_offset, new_offset, changed}`.

**`revert() → dict`** *(async)*  
Kembalikan offset ke `old_offset` dari baris aktif terakhir; catat baris `source='revert'`. No-op bila tak ada riwayat. Audit lama tetap utuh (tidak dihapus).

**`history(limit=20) → list[dict]`** *(async)*  
Riwayat perubahan offset terbaru-dulu untuk ditampilkan di `/metrics`.

**`maybe_auto_apply(config, calibrator=None) → dict`** *(async)* — **I4**  
Guarded auto-apply (opt-in §8): bila `config.calibration_auto_apply=True`, throttled (`calibration_auto_interval_sec`) & butuh data cukup (`calibration_auto_min_sample`), ambil rekomendasi top-1 lalu `apply()` dengan delta **dijepit ±`calibration_auto_max_step`** (=1). `source='auto'`, tetap revertible. Default `False` → no-op. Dipanggil post-turn dari AgentLoop.

Audit penggunaan tool (setara Inovasi 1 untuk routing). DB-bound (hanya `DatabaseManager`, §1.6), extractable. Dicatat terpusat di `AgentLoop._execute_tool`, bukan per-tool.

### Kelas: `ToolAudit`

**`record(session_id, role, tool_name, outcome, latency_ms, user_id="default")`** *(async)*  
Catat satu eksekusi ke tabel `tool_invocations`. **Fail-soft**: kegagalan menulis hanya di-log, tidak diteruskan — telemetri tak boleh menjatuhkan turn. `user_id` (§ Audit log format actor_is_agent, TODO.md Prioritas 2) — sama seperti `RoutingAuditor.log_decision`, default `"default"`. `actor_is_agent` selalu `1` via `DEFAULT` kolom.

**`summary() → list[dict]`** *(async)*  
Agregasi per tool untuk `/metrics`: `total`, `errors`, `timeouts`, `fail_rate` (%), `avg_latency_ms`. Diurut paling sering dipakai dulu.

---

## `core/activity.py` — Activity Timeline

**Audit 2026-09-26:** `recent(role=None, limit=60, owner_user_id=None)` — bila `owner_user_id` diisi (web: non-admin saat auth aktif), routing/tool difilter `user_id`, percakapan `owner_user_id`, blocker lewat `OWNED_SESSIONS_SQL` (sesi chat ATAU percakapan milik user). Handoff & kristalisasi (hanya nama role/skill, dibagi per role) tak difilter. Sebelumnya `initial_message` percakapan & `detail` blocker SEMUA user terlihat. `ConversationOrchestrator(..., owner_user_id=None)` menulis `conversations.owner_user_id`.

Linimasa kronologis aksi agent (terinspirasi *Activity Timeline* Multica). **Tanpa tabel baru** — mengagregasi peristiwa yang sudah dicatat: `routing_events`, `tool_invocations`, `role_handoffs`, `conversations`, `crystallization_log`, `agent_blockers`. Read-only & extractable (hanya `DatabaseManager`).

### Kelas: `ActivityTimeline`

**`recent(role=None, limit=60) → list[dict]`** *(async)*  
Gabungkan peristiwa lintas-tabel jadi satu linimasa terurut waktu (terbaru dulu). Tiap baris diseragamkan: `{kind, role, title, detail, outcome, created_at}`. `role=None` → semua peran; filter role memfokuskan satu peran (padanan "agent profile"). `conversation` hanya muncul saat `role=None` (tak punya kolom role tunggal). **Fail-soft**: sumber yang rusak/hilang di-skip, tak menjatuhkan halaman. `KINDS` memetakan jenis → label tampil.

---

## `core/autopilot.py` — Autopilots (tugas terjadwal)

Tugas agent berulang yang dijalankan otomatis (terinspirasi *Autopilots* Multica). **Scheduler = loop asyncio in-process** (tanpa dependency baru, §7), interval detik berbasis UTC tanpa cron/DST. **Keamanan (§1, §17):** dijalankan dengan `AgentConfig.autopilot=True` → tool butuh-approval TIDAK dieksekusi, diantri sebagai proposal lewat `ApprovalGate.queue_proposal`.

### Kelas: `AutopilotStore` (DB-bound, extractable)
CRUD `autopilots` + riwayat `autopilot_runs`. Metode utama: `create(name, role, prompt, interval_sec)` *(async)* (interval di-floor ke `MIN_INTERVAL_SEC`=60), `list_all`/`get`/`set_enabled`/`delete` *(async)*, `due(now=None)` *(async)* (aktif & `next_run_at` lewat), `mark_ran(id, interval_sec)` *(async)* (reschedule dari sekarang — misfire-safe), `record_run`/`recent_runs` *(async)*.

### Kelas: `AutopilotScheduler`
Loop asyncio: cek due tiap `tick_sec`, jalankan via `runner` callable (disuntik web layer → AgentLoop autopilot mode; modul ini tak impor web/AgentLoop). `start()`/`stop()` *(async)* dipasang di lifespan FastAPI. **`run_due_once() → int`** *(async)* dipisah agar bisa di-test tanpa menunggu tick. `mark_ran` dipanggil SEBELUM eksekusi agar tick tumpang-tindih tak menjalankan ganda. Error per-run dicatat ke `autopilot_runs` (fail-soft), error loop di-log (`add_done_callback`, audit #3).

---

## `core/skill_pack.py` — Berbagi Skill (export/import)

Ekspor & impor skill antar-instalasi (terinspirasi sistem skill + `skills-lock.json` Multica). Skill OpenCLAWN bisa lahir dari crystallization; modul ini menambah jalur **berbagi**. DB-bound + stdlib + httpx (URL).

### Kelas: `SkillPack`

**`export_skills(role=None) → str`** *(async)*  
Render skill `active` (opsional per role) → satu pack Markdown berfrontmatter (`name/role/trigger_pattern/generator_model/confidence/hash` + konten). Hanya `active` (draft/archived tak dibagi).

**`import_pack(text, target_role=None) → dict`** *(async)*  
Impor pack → DB. **Berlapis keamanan (§1):** (2) `Shield.scan_input` tolak pola injeksi → (3) status **`draft`** (tak auto-masuk context; `get_active_skills` hanya ambil `active`) → (4) hash SHA-256 diverifikasi bila disertakan. `ON CONFLICT(tenant_id, role, skill_name) DO NOTHING` (tak menimpa skill lokal — constraint disesuaikan mengikuti Multi-Tenant, TODO.md § Prioritas 5; `tenant_id` tak disebut eksplisit di INSERT sehingga jatuh ke DEFAULT `'default'` skema). Tiap skill divalidasi sendiri — gagal satu tak jatuhkan lainnya. Return `{imported, skipped, reasons}`. Batas `MAX_IMPORT_BYTES`.

**`import_url(url, target_role=None) → dict`** *(async)*  
Impor dari URL publik. **Lapis 1:** `_ssrf_guard` (tolak host internal) + scheme `http(s)` saja, lalu delegasi ke `import_pack`.

**`_record_lock(name, digest)`** *(async, private)*  
Catat hash skill impor ke `skills-lock.json` di `workspace_root` (integritas, fail-soft). Lockfile di-gitignore (state lokal); commit sengaja bila ingin men-pin pack bersama.

---

## `core/mcp_client.py` — Klien MCP (Model Context Protocol)

Menyambungkan agent ke server MCP eksternal (tool ekosistem MCP: GitHub, filesystem, dll). Wrapper tipis di atas **SDK resmi `mcp`** (CLAUDE.md §7 — bukan SDK vendor-LLM, jadi tak melanggar transparansi). **Keamanan (§1):** server = kode tak terkendali → remote di-guard SSRF sebelum konek; koneksi per-panggilan (connect→act→disconnect) agar fail-safe & tak ada proses menggantung.

### Dataclass: `MCPServerConfig`
`name`, `transport` (`stdio`|`http`), `command` (argv stdio), `url` (http), `env`.

### Dataclass: `MCPToolSpec`
Tool yang ditemukan: `server`, `name`, `description`, `input_schema`.

### Kelas: `MCPClient`
- **`list_tools() → list[MCPToolSpec]`** *(async)* — discover tool (initialize→list_tools). Gagal → `[]` (fail-safe).
- **`call_tool(tool_name, arguments) → dict`** *(async)* — panggil tool (tools/call). Error apa pun → `{"error": ...}`. Hasil dinormalkan ke `{"content": text}` (dipotong `MAX_RESULT_CHARS`). Remote ke host internal ditolak SSRF.

---

## `core/mcp_registry.py` — Registry Server MCP

CRUD definisi server (tabel `mcp_servers`) + muat tool-nya ke `TOOL_REGISTRY`.

### Kelas: `MCPRegistry`
- **`add_server(name, transport, command, url, env) → dict`** *(async)* — validasi sesuai transport (stdio butuh command, http butuh url). `env` non-kosong dienkripsi-at-rest (`security/vault.py::encrypt_secret`, CLAUDE.md §7 Pengecualian #4) sebelum disimpan — bukan lagi plaintext JSON. Tanpa `OPENCLAWN_ENCRYPTION_KEY` ter-set, memanggil ini dengan `env` non-kosong mengembalikan `{"error": ...}` (fail loud, bukan diam-diam plaintext); tanpa `env` sama sekali tetap jalan normal tanpa key.
- **`list_servers` / `set_enabled` / `delete`** *(async)* — kelola server. `list_servers()` tidak pernah mengembalikan nilai `env` (mentah maupun ciphertext) — hanya `has_env: bool`.
- **`load_all() → dict`** *(async)* — discover & daftarkan tool dari semua server enabled ke `TOOL_REGISTRY` dengan nama `mcp__<server>__<tool>`. **Idempoten** (buang tool MCP lama dulu); **fail-safe per server** (server error di-skip, startup tak jatuh). Dipanggil di lifespan + setelah perubahan via `/mcp`. `_config_from_row()` mendekripsi `env` untuk dipakai konek ke server sungguhan — dengan fallback ke parse plaintext bila baris LAMA pra-enkripsi (backward-compat, lihat `_decrypt_env_json`).
- **`discovered_tools() → list`** *(async)* — daftar tool MCP yang terdaftar (untuk `/mcp`).

### Fungsi modul: `_decrypt_env_json(raw) → dict`
Dekripsi kolom `env`; kalau `raw` bukan ciphertext valid (`InvalidToken`/`ValueError` — key belum diset, atau baris lama pra-enkripsi) fallback coba parse sebagai JSON plaintext apa adanya. JSON rusak/kosong → `{}`. Tak pernah raise ke caller.

---

## `core/prometheus_metrics.py` — Prometheus Metrics (TODO.md § Prioritas 6)

Format text-exposition Prometheus manual (BUKAN library `prometheus_client` —
CLAUDE.md §8: opsi ringan tanpa dependency baru di atas data yang sudah ada).
Semua metrik dibangun dari query agregat ke tabel yang SUDAH ADA
(`routing_events`, `tool_invocations`, `skills`, `approval_log`, `users`,
`autopilots`) — tak ada tabel/kolom baru. Dipakai `GET /metrics/prometheus`
(`web/main.py`, PUBLIC — lihat `docs/security.md`).

### Fungsi: `render_prometheus_metrics(db) → str` *(async)*

Render seluruh metric family dalam satu string text-exposition. Query murni
`SELECT`+`GROUP BY`, tanpa state — aman di-scrape berulang.

**Metric yang di-expose:**

| Metric | Type | Label | Sumber |
|---|---|---|---|
| `openclawn_routing_events_total` | counter | `complexity_label`, `role` | `routing_events` |
| `openclawn_routing_corrections_total` | counter | `complexity_label`, `role` | `routing_events.had_correction` |
| `openclawn_routing_cost_usd_total` | counter | `role` | `SUM(routing_events.cost_usd)` |
| `openclawn_tool_invocations_total` | counter | `tool_name`, `outcome` | `tool_invocations` |
| `openclawn_skills_total` | gauge | `role`, `status` | `skills` |
| `openclawn_approval_log_total` | gauge | `decision` | `approval_log` |
| `openclawn_users_total` | gauge | `access_role` | `users` (TODO.md § Prioritas 5, RBAC) |
| `openclawn_autopilots_total` | gauge | `enabled` | `autopilots` |

**Normalisasi decision legacy:** baris `approval_log.decision` historis
pra-Human-Approval-Pipeline (TODO.md § Prioritas 2) berformat
`"pending:{approval_id}"` (approval_id dulu di-encode ke kolom ini sebelum
kolom `approval_log.approval_id` terpisah ada) dinormalisasi ke `"pending"`
polos sebelum di-render — tanpa ini, tiap approval_id lama jadi label
cardinality baru (tak terbatas). Ditemukan saat verifikasi live terhadap
`data/openclawn.db` nyata yang masih menyimpan baris semacam ini.

**Escaping label:** `_escape_label_value()` meng-escape backslash, kutip
ganda, dan newline pada nilai label (nama tool/role bisa berisi karakter apa
pun secara teori) — mencegah nilai label memecah format text-exposition.

**HELP/TYPE selalu di-render** walau cardinality nol (belum ada data untuk
metric itu) — scraper/dashboard tetap tahu metric ini ada di sistem.

---

## Modul Tambahan & Modularisasi (Q1–Q4 2027 · Loops 1–8)

| Modul | Fungsi Utama |
|---|---|
| `core/post_turn.py` | Helper post-turn yang diekstrak dari `AgentLoop`: `generator_model_of`, `render_history`, `generate_session_title`, `run_post_turn` (memory, decay, feedback, curator, crystallizer). |
| `core/session_env.py` | Async context manager `session_runtime_context` yang mengikat dan mereset 5 `ContextVar` (tenant, role, user, workspace root, dll.) secara berurutan terbalik agar aman lintas SSE/subagent. |
| `core/task_executor.py` | Eksekutor Task Graph DAG dengan `resume(task_id)` *(async)* — validasi fail-closed, lewati node `completed`, reset hanya node non-completed, pertahankan `attempt_count` kumulatif, propagasi `workdir_roots`/`access_role`/`tenant_id`. |
| `core/checkpoint.py` | `RunCheckpointer` (`run_checkpoints`) untuk checkpoint per-hop, idempotent replay saat `resume_from_run_id`, serta isolasi `user_id` & `strict_ownership` di `list_runs()`. |
| `core/trajectory_eval.py` | Runner golden trajectory suite terpadu (`evals/`, `evals/<role>/*.yaml` dengan format rubric `name`, `input`, `setup_files`, `expect`, plus `contains`/`not_contains`/`min_length`). Mendukung `live=True` (`openclawn eval --live`) untuk bypass `_DeterministicEvalLLM`. |
| `core/webhook_triggers.py` | `WebhookTriggerStore` (`get_by_id()`, CRUD) dan penerima fail-closed HMAC-SHA256 `POST /hooks/{slug}` dengan `Shield` scan serta eksekusi proposal-gated `autopilot=True`. |
| `core/runtime_control.py` | Kill-switch global (di-cache lewat `db._kv_cache` dengan invalidasi di `set_kill_switch()`) dan kontrol run `pause_run` / `resume_run` / `abort_run` dengan validasi `tenant_id`. |
| `core/compliance.py` | `ComplianceReporter.build_agbom()` *(async)* (signed JSON AgBOM dengan `hard_stopped` akurat & `tenant_id`-scoped budget check) dan ekspor laporan Markdown EU AI Act. |
| `core/mcp_gateway.py` | Policy gateway inline membungkus `tools/mcp_tool.py`: `PolicyEngine`, per-server `RateLimiter`, cek scope NHI token, dan redaksi PII dua arah (`PIIRail`). |
