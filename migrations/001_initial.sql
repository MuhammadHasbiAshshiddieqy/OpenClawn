-- migrations/001_initial.sql

-- ===================== MEMORY =====================
-- tenant_id: [Multi-Tenant, TODO.md § Prioritas 5] default 'default' untuk
-- single-tenant. UNIQUE menyertakan tenant_id sejak skema awal — DB LAMA tanpa
-- kolom ini di-rebuild otomatis via DatabaseManager._rebuild_tables_for_multi_tenant
-- (lihat infra/database.py, migrations/002_multi_tenant.sql untuk rencana penuh).
CREATE TABLE IF NOT EXISTS memory_l1 (
    id INTEGER PRIMARY KEY, tenant_id TEXT DEFAULT 'default', role TEXT NOT NULL,
    key TEXT NOT NULL, value TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(tenant_id, role, key)
);

CREATE TABLE IF NOT EXISTS memory_l2 (
    id INTEGER PRIMARY KEY, tenant_id TEXT DEFAULT 'default', role TEXT NOT NULL,
    user_id TEXT DEFAULT 'default',
    fact TEXT NOT NULL, importance INTEGER DEFAULT 1,
    locale TEXT DEFAULT 'neutral',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
-- idx_l2_role (dengan tenant_id) SENGAJA TIDAK statis di sini — dibuat di
-- DatabaseManager._ensure_columns() SETELAH tenant_id ditambal ke DB LAMA.
-- CREATE TABLE IF NOT EXISTS di atas adalah no-op untuk tabel existing (skema
-- lama tanpa tenant_id), jadi index yang mereferensikan tenant_id di sini akan
-- gagal "no such column" untuk DB lama. Lihat idx_approval_id untuk pola sama.

-- Transkrip percakapan PER-SESI untuk single-agent chat. AgentLoop dibuat baru
-- tiap request web (self.history selalu kosong di awal), sehingga sebelumnya turn
-- N+1 tak pernah melihat turn N — model menganggap "konteks kurang" walau di sesi
-- yang sama (§ user report). Tabel ini menyimpan tiap giliran (user/assistant)
-- ber-session_id lalu dimuat kembali ke self.history di awal run(). Dipisah dari
-- conversations (multi-agent) karena granularitasnya per-turn, bukan per-transkrip.
CREATE TABLE IF NOT EXISTS session_turns (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    session_id TEXT NOT NULL,
    agent_role TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL,        -- 'user' | 'assistant'
    content TEXT NOT NULL,
    meta_json TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_session_turns ON session_turns(session_id, id);

-- Folder kerja aktif PER-SESI, bisa diubah agent sendiri lewat tool set_workdir
-- (§ user request: "pindah direktori secara dinamis" via chat, bukan cuma field
-- UI). Satu baris per sesi (UPSERT) — beda dari session_turns yang append-log,
-- ini state "saat ini", bukan riwayat. Dibaca di awal AgentLoop.run() SEBELUM
-- workspace_override dari form UI (override eksplisit form tetap menang bila
-- diisi user secara manual di UI pada request itu — lihat core/agent_loop.py).
CREATE TABLE IF NOT EXISTS session_workspace (
    session_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL DEFAULT '',
    workdir TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Image sandbox proyek AKTIF per-sesi (§ Prioritas 8.3, sandbox proyek besar/
-- kompleks) — lihat infra/sandbox_image.py::SessionSandboxImageStore. Diisi
-- setelah tool build_sandbox_image sukses; code_run/shell_run otomatis memakai
-- image ini untuk sisa sesi lewat CURRENT_SANDBOX_IMAGE (ContextVar dipulihkan
-- dari sini di awal tiap AgentLoop.run(), sama pola session_workspace di atas).
CREATE TABLE IF NOT EXISTS session_sandbox_image (
    session_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL DEFAULT '',
    image_tag TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Container sandbox PERSISTEN aktif per-sesi (§ IMPROVEMENT-Sandbox-Isolation-
-- Parallelization.md Fase 3, sandbox lifecycle) — lihat
-- infra/sandbox_lifecycle.py::SessionSandboxContainerStore. Diisi setelah tool
-- sandbox_persist_enable sukses; code_run (HANYA code_run, tidak shell_run)
-- otomatis exec ke container ini alih-alih docker run --rm sekali-pakai.
-- Baris DIHAPUS oleh core/sandbox_reaper.py begitu container di-destroy
-- (state operasional murni, bukan audit trail — tak ada nilai menyimpan histori).
CREATE TABLE IF NOT EXISTS session_sandbox_container (
    session_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL DEFAULT '',
    container_id TEXT NOT NULL,
    volume_name TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'running',   -- running | paused
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_used_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Metadata sesi chat single-agent untuk sidebar riwayat (§ user report: "chat
-- selalu ke-reset", tak ada cara membuka chat baru/lanjutkan/hapus riwayat).
-- Terpisah dari session_turns (transkrip per-giliran) — ini metadata TAMPILAN
-- (judul, kapan dibuat/terakhir aktif, role) untuk daftar di sidebar. `title`
-- NULL sampai turn pertama selesai & judul di-generate LLM lokal (async,
-- tak menghambat jawaban pertama user). `deleted_at` soft-delete (bukan DELETE
-- fisik) agar audit trail approval_log/tool_invocations lama tetap konsisten
-- referensinya — baris session_turns terkait TETAP dihapus fisik saat user
-- menghapus riwayat (lihat ChatSessionStore.delete), hanya metadata ini yang soft.
CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    title TEXT,
    pinned INTEGER NOT NULL DEFAULT 0,
    tenant_id TEXT DEFAULT 'default',  -- [Multi-Tenant, TODO.md § Prioritas 5] wired penuh — lihat ChatSessionStore
    owner_user_id TEXT,                -- [Audit produksi 2026-07-29] user yang membuat sesi ini — GET /chat-sessions* & DELETE digerbangi ini agar user lain (di tenant sama) tak bisa baca/hapus chat orang lain. NULL = tak tercatat (auth nonaktif, atau sesi dibuat sebelum fitur ini) — tetap terlihat semua secara graceful.
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    deleted_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_active
    ON chat_sessions(tenant_id, deleted_at, updated_at DESC);

-- ===================== SKILLS + DECAY [#2] =====================
-- tenant_id: [Multi-Tenant, TODO.md § Prioritas 5] WIRED PENUH — SkillDecayManager
-- benar-benar filter per-tenant. UNIQUE menyertakan tenant_id sejak skema awal.
CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY, tenant_id TEXT DEFAULT 'default', role TEXT NOT NULL,
    skill_name TEXT NOT NULL, trigger_pattern TEXT, skill_content TEXT NOT NULL,
    visibility TEXT DEFAULT 'private',     -- private | shared | inherited
    status TEXT DEFAULT 'active',          -- active | draft | archived | merged
    confidence REAL DEFAULT 0.0,
    generator_model TEXT,                  -- model yang menghasilkan [#3, untuk evaluator gating]
    use_count INTEGER DEFAULT 0,
    last_used_at TIMESTAMP,
    decay_score REAL DEFAULT 1.0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    -- Compounding intelligence: I1 curator (merge) + I3 refine (version).
    merged_into INTEGER REFERENCES skills(id),  -- I1: skill yang menyerap isi ini (status='merged')
    version INTEGER NOT NULL DEFAULT 1,          -- I3: dinaikkan tiap refine/merge
    draft_success_count INTEGER NOT NULL DEFAULT 0,  -- I2: draft naik 'active' setelah N sukses
    UNIQUE(tenant_id, role, skill_name)
);
-- idx_skills_active (dengan tenant_id) SENGAJA TIDAK statis di sini — tabel
-- `skills` untuk DB LAMA menjalani REBUILD PENUH (bukan cuma ALTER TABLE) via
-- DatabaseManager._rebuild_tables_for_multi_tenant, karena UNIQUE constraint di
-- atas berubah. Index index dibuat DI DALAM method rebuild itu setelah tabel
-- baru siap — index statis di sini akan gagal "no such column" untuk skema
-- lama sebelum rebuild sempat jalan (pola sama idx_l2_role/idx_approval_id).

-- ===================== SESSION ARCHIVE (FTS5) =====================
CREATE VIRTUAL TABLE IF NOT EXISTS memory_l4 USING fts5(
    role, session_id, summary, full_content, created_at UNINDEXED
);

-- ===================== ROUTING AUDIT [#1] =====================
CREATE TABLE IF NOT EXISTS routing_events (
    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
    user_id TEXT DEFAULT 'default',        -- [Audit log format actor_is_agent, § Prioritas 2] AgentConfig.user_id, query-able terpisah dari session_id (integrasi SIEM eksternal)
    actor_is_agent INTEGER DEFAULT 1,      -- selalu 1 di sini (baris ini SELALU tindakan agent) — eksplisit karena pola GitHub control plane mengharapkan field ini, bukan diasumsikan
    tenant_id TEXT DEFAULT 'default',      -- [Multi-Tenant] isolasi tenant penuh
    query_text TEXT NOT NULL,
    dim_query_tokens INTEGER, dim_has_tech_kw INTEGER, dim_needs_multistep INTEGER,
    dim_history_len INTEGER, dim_role TEXT, dim_has_urgency INTEGER,
    dim_needs_stream INTEGER, dim_is_continuation INTEGER,
    dim_soul_upgrade_hit INTEGER,          -- [v0.3] keyword dari soul.toml cocok?
    dim_has_code_signal INTEGER,           -- [multilingual routing, audit 2026-07-27] sinyal kode/URL lintas-bahasa
    dim_query_script TEXT,                 -- [multilingual routing] script Unicode dominan query (latin/cjk/arabic/dst.)
    dim_language_bumped INTEGER,           -- [multilingual routing] threshold digeser krn script di luar tier lokal
    complexity_score INTEGER, complexity_label TEXT,
    model_chosen TEXT, provider TEXT, routing_reason TEXT,
    fallback_used INTEGER DEFAULT 0,        -- [v0.3] apakah fallback chain terpakai?
    tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL, latency_ms INTEGER,
    had_correction INTEGER DEFAULT 0, correction_detail TEXT,
    evidence_json TEXT,                    -- [Evidence-Based Response] snapshot policy/skill/guardrail, query-able via GET /evidence/{id}
    human_feedback INTEGER,                -- [Runtime Evaluation Engine] rating eksplisit user 1-5 via POST /feedback/{id}, NULL = belum diberi. Beda dari had_correction (sinyal implisit dari teks pesan berikutnya)
    agent_identity TEXT,                   -- [§ Prioritas 9.2, Non-Human Identity] "{role}@{hash12}" dari core/agent_identity.py — hash SELURUH soul.toml efektif saat turn ini, BUKAN cuma nama role. Config berubah → identitas baru otomatis. NULL = dibuat sebelum kolom ini ada.
    task_id TEXT,                          -- [§ Task Graph] diisi bila turn ini adalah eksekusi satu subtask DAG (core/task_executor.py). NULL = turn chat biasa.
    node_id TEXT,                          -- [§ Task Graph] id node dalam task_id di atas. NULL = turn chat biasa.
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_routing_label ON routing_events(complexity_label, had_correction);
-- idx_routing_agent_identity SENGAJA TAK DI SINI: dibuat DatabaseManager._ensure_columns()
-- SETELAH kolom agent_identity ditambal ke DB lama — pola yang sama seperti
-- idx_approval_id/idx_l2_role/idx_skills_active (index statis untuk kolom yang
-- ditambahkan setelah rilis awal akan gagal "no such column" di DB lama).

-- Retensi minimum 180 hari (§ Prioritas 9.1 follow-up, EU AI Act Article 12,
-- infra/retention.py::MIN_RETENTION_DAYS — UBAH KEDUANYA BERSAMAAN bila
-- angka ini berubah, SQL tak bisa import konstanta Python). Aman statis di
-- sini (beda dari index di atas) karena hanya mereferensikan `created_at`,
-- kolom yang SUDAH ADA sejak tabel ini dibuat pertama kali — bukan kolom
-- baru yang butuh migrasi DB lama. Trigger memblokir SELURUH statement DELETE
-- (bukan cuma baris yang melanggar) bila ADA satu baris yang lebih muda dari
-- 180 hari — fail-closed, diverifikasi langsung: batch DELETE campuran
-- baris tua+muda di-rollback SELURUHNYA, baris tua yang seharusnya boleh
-- dihapus pun ikut bertahan (CLAUDE.md §1: keamanan/kepatuhan dulu, bukan
-- "hapus sebisanya").
CREATE TRIGGER IF NOT EXISTS trg_retention_routing_events
BEFORE DELETE ON routing_events
FOR EACH ROW
WHEN julianday('now') - julianday(OLD.created_at) < 180
BEGIN
    SELECT RAISE(ABORT, 'retention: routing_events baris ini < 180 hari (EU AI Act Article 12, retensi minimum)');
END;

-- ===================== ROLE HANDOFFS [#4] =====================
CREATE TABLE IF NOT EXISTS role_handoffs (
    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
    tenant_id TEXT DEFAULT 'default',
    from_role TEXT NOT NULL, to_role TEXT NOT NULL,
    task_input TEXT NOT NULL, contract_name TEXT NOT NULL,
    output_json TEXT, validation_ok INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ===================== APPROVAL LOG [audit gap] =====================
-- approval_id: kolom di skema BARU langsung (untuk DB baru); untuk DB LAMA
-- (dibuat sebelum kolom ini ada), _ensure_columns() menambalnya via ALTER TABLE
-- SETELAH executescript ini selesai. Index-nya (idx_approval_id) SENGAJA tidak
-- dibuat statis di sini — kalau CREATE INDEX dijalankan sebelum ALTER TABLE
-- menambal kolom di DB lama, "no such column: approval_id" (kolom belum ada
-- saat index dibuat). Index dibuat oleh DatabaseManager._ensure_columns()
-- setelah kolom dipastikan ada, aman untuk DB baru maupun lama.
CREATE TABLE IF NOT EXISTS approval_log (
    id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
    tool_name TEXT NOT NULL, tool_input TEXT,
    decision TEXT,                          -- pending | approved | rejected | timeout | auto:trust_mode | proposal:pending
    approval_id TEXT,                       -- [Human Approval Pipeline] kolom eksplisit — SEBELUMNYA hanya tersirat sebagai substring "pending:{id}" di decision, hilang setelah resolve. Query-able via GET /approval/{approval_id}
    tenant_id TEXT DEFAULT 'default',       -- [Multi-Tenant] isolasi tenant penuh
    owner_user_id TEXT,                     -- [Audit produksi 2026-07-29] user yang memicu approval ini — GET /approvals & POST /approve digerbangi ini agar user lain tak bisa lihat/putuskan approval milik orang lain. NULL = tak tercatat (auth nonaktif).
    agent_identity TEXT,                    -- [§ Prioritas 9.2, Non-Human Identity] lihat routing_events — sama kolom, sama makna, di tabel checkpoint manusia. NULL = dibuat sebelum kolom ini ada.
    task_id TEXT,                           -- [§ Task Graph] lihat routing_events — sama kolom, sama makna. NULL = bukan approval dari subtask DAG.
    node_id TEXT,                           -- [§ Task Graph] lihat routing_events.
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Retensi minimum 180 hari — sama alasan & perilaku dengan trigger
-- routing_events di atas (infra/retention.py::MIN_RETENTION_DAYS).
CREATE TRIGGER IF NOT EXISTS trg_retention_approval_log
BEFORE DELETE ON approval_log
FOR EACH ROW
WHEN julianday('now') - julianday(OLD.created_at) < 180
BEGIN
    SELECT RAISE(ABORT, 'retention: approval_log baris ini < 180 hari (EU AI Act Article 12, retensi minimum)');
END;

-- ===================== AUDIT CHAIN (tamper-evident) [§ Prioritas 9.1] =====================
-- Rantai hash APPEND-ONLY atas titik keputusan agent + checkpoint manusia.
-- Menjawab EU AI Act Article 12 (enforceable 2026-08-02): logging otomatis yang
-- cukup untuk traceability, dan membuat modifikasi retroaktif TERDETEKSI.
--
-- Kenapa tabel sendiri, bukan kolom hash di routing_events/approval_log:
-- kedua tabel itu DIMUTASI setelah INSERT (finalize/check_correction/
-- set_human_feedback, resolve approval), jadi hash in-place akan invalid tiap
-- mutasi. Di sini mutasi = entry BARU, entry lama tak pernah disentuh.
-- JANGAN pernah UPDATE/DELETE tabel ini — itu memutus rantai (dan memang
-- dirancang supaya ketahuan bila terjadi). Lihat core/audit_chain.py.
CREATE TABLE IF NOT EXISTS audit_chain (
    id INTEGER PRIMARY KEY,                 -- urutan rantai (monotonik)
    entry_type TEXT NOT NULL,               -- routing.decision | routing.finalized | approval.requested | approval.decided | approval.auto
    ref_table TEXT,                         -- tabel sumber (routing_events / approval_log), '' bila tak ada
    ref_id INTEGER,                         -- id baris sumber — penghubung ke data penuh
    payload_json TEXT NOT NULL,             -- snapshot kanonik apa yang terjadi (JSON sort_keys, separator rapat)
    created_at TEXT NOT NULL,               -- diisi Python (BUKAN DEFAULT CURRENT_TIMESTAMP) karena ikut di-hash — harus sama persis saat verifikasi
    prev_hash TEXT NOT NULL,                -- record_hash entry sebelumnya; '' untuk entry pertama (genesis)
    record_hash TEXT NOT NULL               -- SHA256(canonical_body || prev_hash)
);
CREATE INDEX IF NOT EXISTS idx_audit_chain_ref ON audit_chain(ref_table, ref_id);

-- Retensi minimum 180 hari — sama alasan dengan trigger routing_events di
-- atas (infra/retention.py::MIN_RETENTION_DAYS). Di tabel ini KEDUA ALASAN
-- berlaku sekaligus: komentar "JANGAN pernah UPDATE/DELETE tabel ini" di atas
-- sudah menyatakan niat append-only, trigger ini yang MENEGAKKANNYA sungguhan
-- (bukan cuma komentar yang bisa diabaikan maintainer masa depan) — sekaligus
-- retensi minimum EU AI Act. `julianday()` diverifikasi langsung bisa
-- mem-parse `created_at` di sini walau formatnya ISO8601 Python
-- (`datetime.now(UTC).isoformat()`, ada 'T' & offset +00:00), BEDA dari
-- format `CURRENT_TIMESTAMP` SQLite di tabel lain — tidak diasumsikan.
CREATE TRIGGER IF NOT EXISTS trg_retention_audit_chain
BEFORE DELETE ON audit_chain
FOR EACH ROW
WHEN julianday('now') - julianday(OLD.created_at) < 180
BEGIN
    SELECT RAISE(ABORT, 'retention: audit_chain baris ini < 180 hari (EU AI Act Article 12, retensi minimum; tabel ini juga sengaja append-only)');
END;

-- Audit 2026-09-26: komentar di atas mengklaim append-only DITEGAKKAN, padahal
-- hanya DELETE yang diblokir — UPDATE lolos. Trigger ini menutupnya untuk
-- jalur kode mana pun. Penyerang dengan akses tulis penuh ke file DB tetap bisa
-- DROP TRIGGER lebih dulu — itu yang ditangkap verify() + anchoring, bukan ini.
CREATE TRIGGER IF NOT EXISTS trg_append_only_audit_chain
BEFORE UPDATE ON audit_chain
BEGIN
    SELECT RAISE(ABORT, 'audit_chain append-only: UPDATE tidak diizinkan (entry baru, bukan mengubah yang lama)');
END;

-- ===================== APP SETTINGS (runtime override) =====================
-- Key-value sederhana untuk override yang bisa diubah lewat /settings tanpa restart.
-- mis. model_override_provider / model_override_model (paksa semua tier ke 1 model).
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ===================== CALIBRATION LOG [#1 self-calibration] =====================
-- Jejak audit setiap kali threshold router digeser dari rekomendasi kalibrasi.
-- Menutup loop Inovasi 1: audit → rekomendasi → APPLY (tercatat di sini) → revert.
-- Tiap baris menyimpan offset sebelum/sesudah + alasan + apakah masih aktif (untuk revert).
CREATE TABLE IF NOT EXISTS calibration_log (
    id INTEGER PRIMARY KEY,
    old_offset INTEGER NOT NULL,            -- threshold offset sebelum apply
    new_offset INTEGER NOT NULL,            -- threshold offset sesudah apply
    reason TEXT,                            -- ringkasan rekomendasi yang memicu (label/issue)
    source TEXT DEFAULT 'manual',           -- 'calibration' (dari saran) | 'revert' | 'manual'
    active INTEGER DEFAULT 1,               -- 1 = ini state aktif terakhir; 0 = sudah di-revert/digantikan
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_calibration_active ON calibration_log(active);

-- ===================== TOOL INVOCATIONS [telemetri tooling] =====================
-- Audit penggunaan tool: tool mana dipakai, role apa, hasil (ok/error/timeout),
-- latency. Setara Inovasi 1 untuk tools — menjawab "tool mana yang berguna".
-- Dicatat di titik eksekusi terpusat (_execute_tool), bukan per-tool.
CREATE TABLE IF NOT EXISTS tool_invocations (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    user_id TEXT DEFAULT 'default',        -- [Audit log format actor_is_agent, § Prioritas 2] lihat routing_events
    actor_is_agent INTEGER DEFAULT 1,
    tenant_id TEXT DEFAULT 'default',      -- [Multi-Tenant] isolasi tenant penuh
    tool_name TEXT NOT NULL,
    outcome TEXT NOT NULL,                  -- ok | error | timeout
    latency_ms INTEGER,
    task_id TEXT,                           -- [§ Task Graph] lihat routing_events. NULL = bukan tool call dari subtask DAG.
    node_id TEXT,                           -- [§ Task Graph] lihat routing_events.
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_tool_invocations ON tool_invocations(tool_name, outcome);

-- ===================== CRYSTALLIZATION LOG [#3 observability] =====================
-- Jejak SETIAP percobaan kristalisasi (Inovasi 3), termasuk yang jadi draft/duplicate.
-- Tabel skills hanya menyimpan hasil yang tersimpan; ini membuat KEPUTUSAN evaluator
-- (confidence/gaps/active-vs-draft + model generator vs evaluator) kasat mata di /skills.
CREATE TABLE IF NOT EXISTS crystallization_log (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    role TEXT NOT NULL,
    skill_name TEXT NOT NULL,
    generator_model TEXT,
    evaluator_model TEXT,
    confidence INTEGER,                     -- 1..5 dari self-evaluation
    critical_gaps INTEGER,                  -- 1 = ada gap kritis
    status TEXT NOT NULL,                   -- active | draft | duplicate
    reasoning TEXT,                         -- satu kalimat alasan evaluator
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_crystallization_role ON crystallization_log(role, status);

-- ===================== CONVERSATIONS [multi-agent persistence] =====================
-- Simpan transkrip percakapan multi-agent (pipeline/debate/orchestrator) agar bisa
-- ditinjau ulang. Ephemeral sebelumnya (in-memory) — hilang saat refresh. Satu baris
-- per run; transcript disimpan sebagai JSON list [[role, content], ...].
CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    session_id TEXT NOT NULL,
    pattern TEXT NOT NULL,                  -- pipeline | debate | orchestrator
    participants TEXT,                      -- CSV peserta (lead-first utk orchestrator)
    initial_message TEXT,
    transcript_json TEXT NOT NULL,          -- JSON [[role, content], ...]
    turns INTEGER DEFAULT 0,
    end_reason TEXT,                        -- strategy_done | max_turns | stopped
    cost_usd REAL DEFAULT 0.0,
    owner_user_id TEXT,                     -- [Audit 2026-09-26] user pemicu (NULL = auth nonaktif/lama) — filter /activity & /conversations per user
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_conversations_session ON conversations(session_id);

-- ===================== AGENT TODOS [tool todo_write] =====================
-- Daftar langkah multi-step yang dikelola agent lewat tool todo_write, per sesi.
-- Satu baris = satu item; tiap panggilan todo_write MENGGANTI seluruh daftar sesi
-- (snapshot, pola sama harness). UI menampilkan progres agar user lihat rencana agent.
CREATE TABLE IF NOT EXISTS agent_todos (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    position INTEGER NOT NULL,               -- urutan dalam daftar
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | in_progress | completed
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_agent_todos_session ON agent_todos(session_id, position);

-- ===================== TASK GRAPH [tool task_graph_submit] =====================
-- DAG subtask (§ Task Graph, dari IMPROVEMENT-Sandbox-Isolation-Parallelization.md
-- Fase 1+2 — owner memilih submission EKSPLISIT, bukan auto-decompose LLM, untuk
-- versi ini). Beda dari agent_todos (daftar langkah linear SATU sesi, tanpa
-- dependency): satu task_graphs = satu DAG subtask lintas-sesi, tiap subtask
-- berjalan sebagai AgentLoop TERPISAH (task_nodes.session_id = "{task_id}:{node_id}"),
-- bisa paralel bila tak saling depends_on. Lihat core/task_graph.py (model murni)
-- + core/task_executor.py (eksekusi sungguhan, ditulis/dibaca dua tabel ini).
CREATE TABLE IF NOT EXISTS task_graphs (
    id TEXT PRIMARY KEY,                     -- uuid4 hex
    tenant_id TEXT DEFAULT 'default',
    goal TEXT,                               -- deskripsi ringkas (opsional, untuk tampilan)
    owner_user_id TEXT,                      -- pola sama chat_sessions/approval_log — belum digerbangi endpoint apa pun di versi ini (observability/replay = fase terpisah)
    session_id TEXT NOT NULL,                -- sesi chat ASAL yang memanggil task_graph_submit
    status TEXT NOT NULL DEFAULT 'running',  -- running | completed | failed | partial
    allowed_tools_json TEXT,
    creator_access_role TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS task_nodes (
    id INTEGER PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task_graphs(id),
    node_id TEXT NOT NULL,                   -- id lokal, unik dalam SATU task_id
    role TEXT NOT NULL,
    prompt TEXT NOT NULL,
    depends_on_json TEXT NOT NULL DEFAULT '[]',  -- list node_id lain dalam task_id yang sama
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | running | completed | failed | blocked
    attempt_count INTEGER NOT NULL DEFAULT 0,
    result_summary TEXT,                     -- dipotong MAX_RESULT_SUMMARY_CHARS (core/task_executor.py) — token-first §1.4
    error TEXT,
    session_id TEXT NOT NULL,                -- "{task_id}:{node_id}" — AgentConfig.session_id subtask ini
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(task_id, node_id)
);
CREATE INDEX IF NOT EXISTS idx_task_nodes_task ON task_nodes(task_id);

-- ===================== AGENT BLOCKERS [tool report_blocker] =====================
-- Terinspirasi "proactive blocker reporting" Multica: agent dapat MENANDAI hambatan
-- yang dihadapinya (mis. kredensial hilang, kebutuhan tak jelas) sebagai sinyal
-- terstruktur — bukan sekadar teks di jawaban. Ditampilkan menonjol di UI agar user
-- bisa menanggapi. Berbeda dari ask_user (yang MEMBLOKIR menunggu jawaban): blocker
-- bersifat asinkron — agent melaporkan lalu lanjut/berhenti, user meninjau kapan saja.
CREATE TABLE IF NOT EXISTS agent_blockers (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    summary TEXT NOT NULL,                   -- ringkas: apa yang menghambat
    detail TEXT,                             -- konteks tambahan (opsional)
    severity TEXT NOT NULL DEFAULT 'medium', -- low | medium | high
    status TEXT NOT NULL DEFAULT 'open',     -- open | resolved
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    resolved_at TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_agent_blockers_status ON agent_blockers(status, created_at DESC);

-- ===================== AUTOPILOTS [scheduled agent runs] =====================
-- Terinspirasi "Autopilots" Multica: tugas berulang yang dijalankan otomatis (mis.
-- audit harian, ringkasan mingguan). KEAMANAN (CLAUDE.md §1, §17): autopilot berjalan
-- TANPA manusia di depan, jadi tool yang butuh approval TIDAK dieksekusi — melainkan
-- diantri sebagai PROPOSAL (approval_log pending) untuk ditinjau user. Scheduler =
-- loop asyncio in-process (tanpa dependency baru), interval sederhana (UTC, tanpa cron).
CREATE TABLE IF NOT EXISTS autopilots (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    name TEXT NOT NULL,
    role TEXT NOT NULL,                      -- role yang menjalankan tugas
    prompt TEXT NOT NULL,                    -- instruksi tugas terjadwal
    interval_sec INTEGER NOT NULL,           -- jeda antar-jalan (detik); UTC, tanpa cron
    enabled INTEGER NOT NULL DEFAULT 1,      -- 1=aktif, 0=jeda
    last_run_at TIMESTAMP,                   -- kapan terakhir dijalankan (NULL=belum)
    next_run_at TIMESTAMP,                   -- kapan due berikutnya (dihitung scheduler)
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_autopilots_due ON autopilots(enabled, next_run_at);

-- Riwayat tiap eksekusi autopilot — agar user bisa meninjau hasil & proposal.
CREATE TABLE IF NOT EXISTS autopilot_runs (
    id INTEGER PRIMARY KEY,
    autopilot_id INTEGER NOT NULL,
    session_id TEXT NOT NULL,                -- sesi run (tautkan ke routing_events dll)
    status TEXT NOT NULL DEFAULT 'running',  -- running | done | error
    output TEXT,                             -- ringkasan jawaban agent
    proposals INTEGER NOT NULL DEFAULT 0,    -- jumlah aksi destruktif yang DIANTRI (bukan dieksekusi)
    error TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_autopilot_runs ON autopilot_runs(autopilot_id, id DESC);

-- ===================== SKILL CURATOR [I1: merge/dedup] =====================
-- Compounding intelligence: gabungkan skill mirip agar library tak terfragmentasi.
-- Anti kehilangan data (§1): loser TIDAK dihapus (status='merged', merged_into=winner);
-- semua revertible. Setiap merge tercatat di sini → kasat mata & dapat dibatalkan.
CREATE TABLE IF NOT EXISTS curation_log (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    role TEXT NOT NULL,
    action TEXT NOT NULL,                    -- merge | revert_merge
    status TEXT NOT NULL DEFAULT 'applied',  -- pending | applied | reverted (curation_auto=False → pending)
    winner_id INTEGER,                       -- skill yang bertahan / hasil sintesis
    loser_ids TEXT,                          -- JSON array id yang diserap
    similarity REAL,                         -- skor pre-filter leksikal (0..1)
    judge_confidence INTEGER,                -- 1..5 dari LLM judge
    merged_content TEXT,                     -- konten sintesis judge, disimpan sampai di-apply
    reasoning TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_curation_role ON curation_log(role, created_at DESC);

-- ===================== SKILL VERSIONS [I3: refine — revertible] =====================
-- Riwayat konten skill sebelum tiap refine/merge, agar perubahan dapat ditinjau & dibatalkan.
CREATE TABLE IF NOT EXISTS skill_versions (
    id INTEGER PRIMARY KEY,
    skill_id INTEGER NOT NULL REFERENCES skills(id),
    version INTEGER NOT NULL,
    skill_content TEXT NOT NULL,
    reason TEXT,                             -- refine_on_correction | merge
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_skill_versions_skill ON skill_versions(skill_id, version DESC);

-- ===================== SKILL USAGE PENDING [I2/I3: jembatan antar-turn] =====================
-- AgentLoop dibuat baru tiap request → "skill apa yang dipakai turn lalu" harus
-- dipersistenkan agar turn BERIKUTNYA (yang membawa sinyal had_correction) bisa
-- menentukan outcome: sukses → promote draft / revive; dikoreksi → reset draft + refine.
-- Satu baris per (session, turn): JSON daftar skill_id yang disuntik ke turn itu.
CREATE TABLE IF NOT EXISTS skill_usage_pending (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    skill_ids TEXT NOT NULL,                 -- JSON array skill_id yang dipakai turn ini
    resolved INTEGER NOT NULL DEFAULT 0,     -- 1 = sudah diproses outcome-nya
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_skill_usage_pending ON skill_usage_pending(session_id, resolved, id DESC);

-- ===================== USER MODEL [I5: profil naratif lintas sesi] =====================
-- Opsional (user_model_enabled). Ringkasan naratif tentang user dari L2 facts + transkrip,
-- diperbarui throttled (1×/hari). Versioned + revertible (tak ada drift senyap). Lokal &
-- dapat dihapus user (privasi §1). Per role agar tiap peran punya lensa sendiri.
CREATE TABLE IF NOT EXISTS user_model (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    role TEXT NOT NULL,
    user_id TEXT DEFAULT 'default',
    version INTEGER NOT NULL DEFAULT 1,
    profile TEXT NOT NULL,                   -- ringkasan naratif singkat
    active INTEGER NOT NULL DEFAULT 1,        -- 1 = versi aktif disuntik ke context
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_user_model_role ON user_model(role, active, version DESC);

-- ===================== MCP SERVERS [tool eksternal via Model Context Protocol] =====================
-- Server MCP yang disambungkan agar agent memakai tool ekosistem MCP. KEAMANAN (§1):
-- server = kode pihak ketiga tak terkendali → tool yang ditemukan SELALU butuh approval
-- (HITL); remote (http) di-guard SSRF sebelum konek. Definisi disimpan di sini agar
-- dapat dikelola lewat /mcp tanpa edit kode. command/env/url disimpan sebagai teks/JSON.
CREATE TABLE IF NOT EXISTS mcp_servers (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,                       -- nama unik per tenant (dipakai di prefix mcp__<name>__tool)
    transport TEXT NOT NULL,                  -- stdio | http
    command TEXT,                             -- stdio: argv sebagai JSON array
    url TEXT,                                 -- http: endpoint server MCP
    env TEXT,                                 -- stdio: env tambahan sebagai JSON object
    enabled INTEGER NOT NULL DEFAULT 1,       -- 1 = dimuat saat startup
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(tenant_id, name)
);

-- ===================== AGENT EVENTS [Event-Driven Runtime, TODO.md § Prioritas 4] =====================
-- Event-sourcing RINGAN di atas SQLite yang sudah ada (bukan migrasi database
-- baru) — persist event LEVEL TINGGI (status/file_created/guardrail/usage) dari
-- ConversationOrchestrator.event_bus agar replay-able LINTAS-RESTART proses
-- (EventBus.events in-memory hilang saat proses restart). SENGAJA TIDAK
-- menyimpan token/thinking granular (bisa >1000 event per turn, isi lengkapnya
-- sudah ada di conversations.transcript_json/session_turns) — token-first §1.4.
CREATE TABLE IF NOT EXISTS agent_events (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    event_type TEXT NOT NULL,                 -- status | file_created | guardrail | usage
    payload_json TEXT,                        -- detail/approval_id/usage dict sebagai JSON
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_agent_events_session ON agent_events(session_id, turn_index);

-- ===================== USERS + RBAC [TODO.md § Prioritas 5, revisi CLAUDE.md §7] =====================
-- Multi-user SUNGGUHAN per tenant (bukan lagi "satu identitas per deployment") —
-- revisi eksplisit CLAUDE.md §7, disetujui owner. Role AKSES (admin/member/viewer)
-- berbeda dari `role` fungsional (pm/qa/dev/data/security = persona agent) di
-- tabel lain — kolom di sini sengaja bernama `access_role` untuk menghindari
-- ambiguitas dengan `role` fungsional yang sudah ada di mana-mana.
--
-- `subject`: identitas unik per pengguna. Shared-secret login (single-secret,
-- security/auth.py) SELALU memetakan ke subject tetap 'shared-secret' (satu baris,
-- role admin, dibuat otomatis saat pertama login). OIDC login memetakan ke
-- klaim `sub` provider (unik per akun, lihat security/oidc.py::OIDCClaims).
--
-- Bootstrap: user OIDC PERTAMA yang login untuk satu tenant otomatis jadi admin
-- (tak ada admin sebelumnya untuk mengangkatnya) — user berikutnya default
-- 'member'. Admin mengelola role user lain lewat UI (GET/POST /admin/users).
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    subject TEXT NOT NULL,                    -- 'shared-secret' ATAU klaim 'sub' provider OIDC
    email TEXT,
    name TEXT,
    access_role TEXT NOT NULL DEFAULT 'member', -- admin | member | viewer
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    last_login_at TIMESTAMP,
    UNIQUE(tenant_id, subject)
);
CREATE INDEX IF NOT EXISTS idx_users_tenant ON users(tenant_id);

-- ===================== CUSTOM HTTP TOOLS (Tools Hub UI) =====================
CREATE TABLE IF NOT EXISTS custom_tools (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'GET',
    url_template TEXT NOT NULL,
    headers_json TEXT NOT NULL DEFAULT '{}',
    body_template TEXT DEFAULT '',
    params_schema_json TEXT NOT NULL DEFAULT '{"type":"object","properties":{}}',
    allowed_roles_json TEXT NOT NULL DEFAULT '["dev"]',
    timeout_sec INTEGER NOT NULL DEFAULT 20,
    requires_approval INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(tenant_id, name)
);

-- ===================== VAULT SECRETS (encrypted-at-rest via Fernet) =====================
CREATE TABLE IF NOT EXISTS vault_secrets (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    key_name TEXT NOT NULL,
    ciphertext TEXT NOT NULL,
    description TEXT DEFAULT '',
    allowed_roles_json TEXT NOT NULL DEFAULT '[]',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tenant_id, key_name)
);

-- ===================== TRAJECTORY EVAL RUNS (Q1 2027) =====================
CREATE TABLE IF NOT EXISTS eval_runs (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    suite_name TEXT NOT NULL,
    total_cases INTEGER NOT NULL DEFAULT 0,
    passed_cases INTEGER NOT NULL DEFAULT 0,
    pass_rate REAL NOT NULL DEFAULT 0.0,
    avg_latency_ms REAL NOT NULL DEFAULT 0.0,
    total_cost_usd REAL NOT NULL DEFAULT 0.0,
    results_json TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_eval_runs_tenant ON eval_runs(tenant_id, id DESC);

-- ===================== DURABLE RUN CHECKPOINTS (Q2 2027) =====================
CREATE TABLE IF NOT EXISTS run_checkpoints (
    run_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL DEFAULT 'default',
    prompt TEXT NOT NULL,
    hop_index INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    messages_json TEXT NOT NULL DEFAULT '[]',
    idempotency_keys_json TEXT NOT NULL DEFAULT '{}',
    turn_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_run_checkpoints_status ON run_checkpoints(tenant_id, status, updated_at DESC);

-- ===================== SIGNED WEBHOOK TRIGGERS (Q2 2027) =====================
CREATE TABLE IF NOT EXISTS webhook_triggers (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'generic',
    role TEXT NOT NULL,
    prompt_template TEXT NOT NULL,
    secret_vault_key TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_triggered_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_webhook_triggers_tenant ON webhook_triggers(tenant_id, enabled);

CREATE TABLE IF NOT EXISTS webhook_events (
    id INTEGER PRIMARY KEY,
    trigger_id INTEGER NOT NULL REFERENCES webhook_triggers(id),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    delivery_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    status TEXT NOT NULL,
    session_id TEXT,
    proposals INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_webhook_events_trigger ON webhook_events(trigger_id, id DESC);

-- ===================== HYBRID LOCAL MEMORY EMBEDDINGS (Q4 2027) =====================
CREATE TABLE IF NOT EXISTS memory_embeddings (
    id INTEGER PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'default',
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    text_preview TEXT NOT NULL,
    vector_json TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(tenant_id, role, user_id, source_kind, source_id)
);
CREATE INDEX IF NOT EXISTS idx_memory_embeddings_lookup ON memory_embeddings(tenant_id, role, source_kind);

-- ===================== REVOKED NHI AGENT TOKENS (Q3 2027) =====================
CREATE TABLE IF NOT EXISTS revoked_agent_tokens (
    jti TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    role TEXT,
    revoked_by TEXT,
    expires_at INTEGER,
    revoked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tenant_id, jti)
);
CREATE INDEX IF NOT EXISTS idx_revoked_agent_tokens_tenant
    ON revoked_agent_tokens(tenant_id, revoked_at DESC);

-- ===================== SAVED PROMPT TEMPLATES (v1.1) =====================
CREATE TABLE IF NOT EXISTS prompt_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(tenant_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_prompt_templates_tenant
    ON prompt_templates(tenant_id, updated_at DESC);

-- ===================== OUTBOUND NOTIFICATION WEBHOOKS (v1.1) =====================
CREATE TABLE IF NOT EXISTS notification_webhooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    channel_type TEXT NOT NULL DEFAULT 'generic',
    url TEXT NOT NULL,
    events_json TEXT NOT NULL DEFAULT '["approval_pending","kill_switch","budget_alert","autopilot_proposal"]',
    secret_vault_key TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    last_status TEXT,
    last_error TEXT,
    last_sent_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_notification_webhooks_tenant
    ON notification_webhooks(tenant_id, id DESC);

-- ===================== VERSIONED FORWARD MIGRATIONS (v1.1.0) =====================
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ===================== BACKGROUND JOBS & WEBHOOK DEDUP (v1.1.1) =====================
CREATE TABLE IF NOT EXISTS background_jobs (
    job_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    result_json TEXT,
    error TEXT,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_background_jobs_tenant_created
    ON background_jobs(tenant_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_webhook_events_delivery
    ON webhook_events(trigger_id, delivery_id)
    WHERE status != 'rejected';

-- ===================== TEAM SQUADS (v1.2.0) =====================
CREATE TABLE IF NOT EXISTS team_squads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    pattern TEXT NOT NULL DEFAULT 'pipeline',
    participants_json TEXT NOT NULL DEFAULT '["pm","dev"]',
    rounds INTEGER NOT NULL DEFAULT 2,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (tenant_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_team_squads_tenant
    ON team_squads(tenant_id, updated_at DESC);
