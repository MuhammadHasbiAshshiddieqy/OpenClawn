import hashlib

from pathlib import Path

import aiosqlite
from infra.config import AppConfig

# Kolom yang ditambahkan ke tabel yang SUDAH ADA setelah rilis awal (mis. Skill
# Curator/Compounding I1-I3). `CREATE TABLE IF NOT EXISTS` di migrations/001_initial.sql
# adalah no-op pada tabel existing, jadi kolom baru tak pernah muncul di DB lama →
# "no such column" saat runtime. Daftar ini di-cek tiap startup (idempoten, aman
# dijalankan berkali-kali) agar instalasi lama otomatis dapat kolom baru tanpa
# migrasi manual atau menghapus data.
_ADDED_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "skills": [
        ("merged_into", "INTEGER REFERENCES skills(id)"),
        ("version", "INTEGER NOT NULL DEFAULT 1"),
        ("draft_success_count", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "curation_log": [
        ("status", "TEXT NOT NULL DEFAULT 'applied'"),
        ("merged_content", "TEXT"),
        ("tenant_id", "TEXT DEFAULT 'default'"),
    ],
    "routing_events": [
        # Evidence-Based Response (TODO.md § Prioritas 2): snapshot JSON dari
        # policy/skill/guardrail yang berlaku SAAT turn ini berjalan — data yang
        # sebelumnya cuma tersirat lintas kolom, sekarang satu payload query-able
        # via GET /evidence/{id}. Kompetitor besar (LangChain/CrewAI/AutoGen)
        # eksplisit belum ship ini (§ KESIMPULAN.md §2.2).
        ("evidence_json", "TEXT"),
        # Runtime Evaluation Engine (TODO.md § Prioritas 2): rating eksplisit
        # user (1-5) via POST /feedback/{event_id}. NULL = belum diberi feedback.
        ("human_feedback", "INTEGER"),
        # Audit log format actor_is_agent (TODO.md § Prioritas 2, pola GitHub
        # control plane): user_id query-able terpisah dari session_id +
        # actor_is_agent eksplisit — memudahkan integrasi SIEM eksternal.
        ("user_id", "TEXT DEFAULT 'default'"),
        ("actor_is_agent", "INTEGER DEFAULT 1"),
        # Multi-Tenant (TODO.md § Prioritas 5) — lihat komentar approval_log.
        ("tenant_id", "TEXT DEFAULT 'default'"),
        # Multilingual routing (TODO.md Prioritas 7, audit produksi 2026-07-27):
        # SmartRouter._dimensions()/decide() sudah lama menghasilkan 3 dimensi ini
        # (fitur multilingual routing, commit 40847e8/8c22767) tapi log_decision()
        # tak pernah menyimpannya — auditor tak bisa lihat KENAPA suatu query
        # dinaikkan tier lewat sinyal kode/bahasa, bukan keyword biasa.
        ("dim_has_code_signal", "INTEGER"),
        ("dim_query_script", "TEXT"),
        ("dim_language_bumped", "INTEGER"),
        # Non-Human Identity (TODO.md § Prioritas 9.2): "{role}@{hash12}" dari
        # core/agent_identity.py — sudah di CREATE TABLE untuk DB baru, baris
        # ini menambal DB LAMA.
        ("agent_identity", "TEXT"),
        # § Task Graph (core/task_executor.py): sudah di CREATE TABLE untuk DB
        # baru, baris ini menambal DB LAMA. NULL = turn chat biasa (bukan subtask).
        ("task_id", "TEXT"),
        ("node_id", "TEXT"),
    ],
    "approval_log": [
        # Human Approval Pipeline (TODO.md § Prioritas 2): approval_id SEBELUMNYA
        # hanya tersirat sebagai substring sementara "pending:{id}" di kolom
        # decision, hilang setelah resolve() menimpanya jadi "approved"/"rejected".
        # Kolom sendiri agar bisa di-query lintas status via GET /approval/{id}.
        ("approval_id", "TEXT"),
        # Multi-Tenant (TODO.md § Prioritas 5, migrations/002_multi_tenant.sql):
        # fondasi skema — default 'default' untuk kompatibilitas mundur.
        # Kode query BELUM di-filter per-tenant untuk tabel ini (lihat komentar
        # migrations/002_multi_tenant.sql untuk scope wiring saat ini).
        ("tenant_id", "TEXT DEFAULT 'default'"),
        # Audit produksi 2026-07-29: sudah di CREATE TABLE untuk DB baru — baris
        # ini menambal DB LAMA (dibuat sebelum kolom ini ada).
        ("owner_user_id", "TEXT"),
        # Non-Human Identity (TODO.md § Prioritas 9.2) — sama kolom & alasan
        # seperti routing_events di atas.
        ("agent_identity", "TEXT"),
        # § Task Graph — sama kolom & alasan seperti routing_events di atas.
        ("task_id", "TEXT"),
        ("node_id", "TEXT"),
    ],
    "tool_invocations": [
        # Audit log format actor_is_agent (TODO.md § Prioritas 2) — sama seperti
        # routing_events, lihat komentar di atas.
        ("user_id", "TEXT DEFAULT 'default'"),
        ("actor_is_agent", "INTEGER DEFAULT 1"),
        ("tenant_id", "TEXT DEFAULT 'default'"),
        # § Task Graph — sama kolom & alasan seperti routing_events di atas.
        ("task_id", "TEXT"),
        ("node_id", "TEXT"),
    ],
    "memory_l2": [
        # Multi-Tenant (TODO.md § Prioritas 5) — lihat komentar approval_log.
        ("tenant_id", "TEXT DEFAULT 'default'"),
        # Per-user isolation untuk Memory L2 & UserModel I5.
        ("user_id", "TEXT DEFAULT 'default'"),
    ],
    "user_model": [
        # Per-user isolation untuk profil naratif dialectic user model (I5).
        ("user_id", "TEXT DEFAULT 'default'"),
        ("tenant_id", "TEXT DEFAULT 'default'"),
    ],
    "conversations": [
        # Audit 2026-09-26: pemilik percakapan multi-agent — sebelumnya tak tercatat
        # sama sekali, sehingga /activity & /conversations menampilkan prompt dan
        # transkrip SEMUA user ke member mana pun. NULL = auth nonaktif / baris lama.
        ("owner_user_id", "TEXT"),
        ("tenant_id", "TEXT DEFAULT 'default'"),
    ],
    "task_graphs": [
        ("tenant_id", "TEXT DEFAULT 'default'"),
        ("allowed_tools_json", "TEXT"),
        ("creator_access_role", "TEXT"),
    ],
    "session_turns": [
        ("tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
        ("agent_role", "TEXT NOT NULL DEFAULT ''"),
        ("meta_json", "TEXT"),
    ],
    "team_squads": [
        ("owner_user_id", "TEXT"),
    ],
    "session_workspace": [
        ("tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
        ("role", "TEXT NOT NULL DEFAULT ''"),
    ],
    "session_sandbox_image": [
        ("tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
        ("owner_user_id", "TEXT NOT NULL DEFAULT 'default'"),
        ("role", "TEXT NOT NULL DEFAULT ''"),
    ],
    "session_sandbox_container": [
        ("tenant_id", "TEXT NOT NULL DEFAULT 'default'"),
        ("owner_user_id", "TEXT NOT NULL DEFAULT 'default'"),
        ("role", "TEXT NOT NULL DEFAULT ''"),
    ],
    "vault_secrets": [
        ("allowed_roles_json", "TEXT NOT NULL DEFAULT '[]'"),
    ],
    "autopilots": [
        ("tenant_id", "TEXT DEFAULT 'default'"),
    ],
    "agent_blockers": [
        ("tenant_id", "TEXT DEFAULT 'default'"),
    ],
    "crystallization_log": [
        ("tenant_id", "TEXT DEFAULT 'default'"),
    ],
    "role_handoffs": [
        ("tenant_id", "TEXT DEFAULT 'default'"),
    ],
    "chat_sessions": [
        # Multi-Tenant (TODO.md § Prioritas 5): WIRED PENUH — ChatSessionStore
        # benar-benar filter per-tenant (bukan cuma kolom pasif seperti tabel
        # multi-tenant lain di atas). Lihat migrations/002_multi_tenant.sql.
        ("tenant_id", "TEXT DEFAULT 'default'"),
        # Audit produksi 2026-07-29: sudah di CREATE TABLE untuk DB baru — baris
        # ini menambal DB LAMA (dibuat sebelum kolom ini ada).
        ("owner_user_id", "TEXT"),
        ("pinned", "INTEGER NOT NULL DEFAULT 0"),
    ],
}


class DatabaseManager:
    """
    Satu koneksi shared per proses. Di-pass ke semua modul via dependency injection.
    Daftarkan POWER(base, exp) sebagai custom function karena SQLite tidak punya bawaan —
    dibutuhkan untuk exponential decay di skill_decay.py.
    """

    dialect: str = "sqlite"

    def __init__(self, config: AppConfig):
        self._path = config.db_path
        self._conn: aiosqlite.Connection | None = None
        self._kv_cache: dict[str, str | None] = {}

    async def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            self._conn = await aiosqlite.connect(self._path)
            self._conn.row_factory = aiosqlite.Row
            await self._conn.execute("PRAGMA journal_mode=WAL")
            await self._conn.execute("PRAGMA synchronous=NORMAL")
            await self._conn.execute("PRAGMA temp_store=MEMORY")
            await self._conn.execute("PRAGMA cache_size=-32000")
            await self._conn.execute("PRAGMA mmap_size=268435456")
            await self._conn.execute("PRAGMA busy_timeout=5000")
            await self._conn.execute("PRAGMA foreign_keys=ON")
            # POWER() dibutuhkan untuk exponential decay (§12)
            await self._conn.create_function("POWER", 2, lambda b, e: b**e)
            # SHA256() dibutuhkan audit chain (TODO.md § Prioritas 9.1) — agar
            # penulisan rantai bisa ATOMIK dalam satu statement (baca prev_hash +
            # hitung hash + INSERT sekaligus), bukan read-then-write yang bisa
            # bercabang saat dua turn bersamaan. Pola sama POWER() di atas.
            await self._conn.create_function(
                "SHA256", 1, lambda s: hashlib.sha256((s or "").encode("utf-8")).hexdigest()
            )
        return self._conn

    async def execute(self, sql: str, params: tuple = ()) -> aiosqlite.Cursor:
        db = await self.conn()
        cursor = await db.execute(sql, params)
        await db.commit()
        if "app_settings" in sql.lower():
            self._kv_cache.clear()
        return cursor

    async def fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        db = await self.conn()
        async with db.execute(sql, params) as cursor:
            return [dict(row) async for row in cursor]

    async def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        db = await self.conn()
        async with db.execute(sql, params) as cursor:
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def run_migration(self, sql_path: str) -> None:
        """Jalankan migration SQL dari file, tambal kolom lama, lalu jalankan forward migrations."""
        with open(sql_path) as f:
            sql = f.read()
        db = await self.conn()
        await db.executescript(sql)
        await db.commit()
        self._kv_cache.clear()
        await self._ensure_columns()
        from infra.migrations import MigrationRunner

        await MigrationRunner.apply_pending(self, Path(sql_path).parent, dialect="sqlite")

    async def _ensure_columns(self) -> None:
        """Tambal kolom yang hilang di tabel EXISTING (lihat `_ADDED_COLUMNS`).

        `CREATE TABLE IF NOT EXISTS` tak menyentuh tabel yang sudah ada, jadi kolom
        yang ditambahkan setelah rilis awal tak pernah muncul di DB lama tanpa ini.
        Idempoten: hanya ALTER kolom yang benar-benar belum ada (PRAGMA table_info).
        """
        db = await self.conn()
        for table, columns in _ADDED_COLUMNS.items():
            async with db.execute(f"PRAGMA table_info({table})") as cursor:
                existing = {row[1] async for row in cursor}
            for name, decl in columns:
                if name not in existing:
                    await db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        await db.commit()

        # Index untuk kolom yang ditambal di atas — DIBUAT SETELAH ALTER TABLE
        # selesai (bukan statis di migrations/001_initial.sql) karena DB LAMA
        # baru mendapat kolomnya di baris atas; CREATE INDEX yang jalan lebih
        # dulu (di executescript sebelum _ensure_columns dipanggil) akan gagal
        # "no such column" untuk DB lama tanpa kolom ini sejak awal.
        await db.execute("CREATE INDEX IF NOT EXISTS idx_approval_id ON approval_log(approval_id)")
        # Multi-Tenant (TODO.md § Prioritas 5): index composite dengan tenant_id
        # untuk chat_sessions — DB baru sudah dapat ini dari migrations/001_initial.sql
        # langsung, tapi IF NOT EXISTS aman dijalankan lagi (no-op untuk DB baru).
        # Untuk DB LAMA, index lama TANPA tenant_id (idx_chat_sessions_active dari
        # skema pra-multi-tenant) mungkin masih ada — dibiarkan (tak dihapus,
        # menghindari operasi destruktif yang tak perlu), index baru ini melengkapinya.
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_tenant_active "
            "ON chat_sessions(tenant_id, deleted_at, updated_at DESC)"
        )
        # memory_l2.tenant_id ditambal via _ADDED_COLUMNS di atas — index yang
        # mereferensikannya HARUS menunggu sampai baris ini (setelah ALTER TABLE
        # selesai), bukan statis di migrations/001_initial.sql (lihat komentar
        # migration file — pola sama idx_approval_id, gagal "no such column"
        # untuk DB lama bila dibuat lebih dulu).
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_l2_role ON memory_l2(tenant_id, role, importance DESC)"
        )
        # Non-Human Identity (TODO.md § Prioritas 9.2): agent_identity ditambal
        # via _ADDED_COLUMNS di atas — index yang mereferensikannya menunggu
        # sampai baris ini, pola sama idx_approval_id/idx_l2_role.
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_routing_agent_identity "
            "ON routing_events(role, agent_identity)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_memory_l2_role_user "
            "ON memory_l2(role, user_id, importance DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_model_role_user "
            "ON user_model(role, user_id, active, version DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_tool_invocations_tenant "
            "ON tool_invocations(tenant_id, tool_name)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_routing_tenant "
            "ON routing_events(tenant_id, created_at DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_approval_tenant ON approval_log(tenant_id, decision)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_routing_tenant_id ON routing_events(tenant_id, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_routing_task_id ON routing_events(task_id)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_tool_invocations_tenant_id "
            "ON tool_invocations(tenant_id, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_tool_invocations_task_id ON tool_invocations(task_id)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_approval_tenant_decision_id "
            "ON approval_log(tenant_id, decision, id DESC)"
        )
        await db.execute("CREATE INDEX IF NOT EXISTS idx_approval_task_id ON approval_log(task_id)")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_graphs_owner_created "
            "ON task_graphs(owner_user_id, created_at DESC, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_owner_id "
            "ON conversations(owner_user_id, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_task_graphs_tenant_created "
            "ON task_graphs(tenant_id, created_at DESC, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_conversations_tenant_id "
            "ON conversations(tenant_id, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_autopilots_tenant ON autopilots(tenant_id, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_agent_blockers_tenant_status "
            "ON agent_blockers(tenant_id, status, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_user_model_tenant_role_user "
            "ON user_model(tenant_id, role, user_id, active, version DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_crystallization_tenant "
            "ON crystallization_log(tenant_id, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_curation_tenant ON curation_log(tenant_id, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_role_handoffs_tenant ON role_handoffs(tenant_id, id DESC)"
        )
        await db.commit()
        # Rebuild tabel (skills, memory_l1, vault_secrets, mcp_servers, custom_tools)
        await self._rebuild_tables_for_multi_tenant()
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_mcp_servers_tenant ON mcp_servers(tenant_id, id DESC)"
        )
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_custom_tools_tenant ON custom_tools(tenant_id, id DESC)"
        )
        await db.commit()

    async def _rebuild_tables_for_multi_tenant(self) -> None:
        """Multi-Tenant (TODO.md § Prioritas 5) — rebuild `memory_l1` dan `skills`
        agar constraint UNIQUE menyertakan `tenant_id` (`UNIQUE(role, key)` →
        `UNIQUE(tenant_id, role, key)`, dst). SQLite tidak bisa ALTER constraint
        tabel existing, jadi dilakukan CREATE TABLE baru → COPY data (tenant_id
        default 'default' untuk baris lama) → DROP tabel lama → RENAME.

        Idempoten: dicek via PRAGMA table_info — bila `tenant_id` SUDAH ada di
        skema tabel, rebuild di-skip (sudah pernah dijalankan, aman dipanggil
        berkali-kali tiap startup seperti `_ensure_columns` lainnya).
        """
        db = await self.conn()

        async with db.execute("PRAGMA table_info(memory_l1)") as cursor:
            existing = {row[1] async for row in cursor}
        if "tenant_id" not in existing:
            await db.executescript(
                """
                CREATE TABLE memory_l1_new (
                    id INTEGER PRIMARY KEY, tenant_id TEXT DEFAULT 'default', role TEXT NOT NULL,
                    key TEXT NOT NULL, value TEXT NOT NULL,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(tenant_id, role, key)
                );
                INSERT INTO memory_l1_new (id, tenant_id, role, key, value, updated_at)
                    SELECT id, 'default', role, key, value, updated_at FROM memory_l1;
                DROP TABLE memory_l1;
                ALTER TABLE memory_l1_new RENAME TO memory_l1;
                """
            )

        async with db.execute("PRAGMA table_info(skills)") as cursor:
            existing = {row[1] async for row in cursor}
        if "tenant_id" not in existing:
            # DB super-lama (pra-I1) mungkin belum punya trigger_pattern/visibility
            # sama sekali (tak ada di _ADDED_COLUMNS, kolom itu ada sejak awal proyek
            # tapi fixture test membuktikan skema minimal tanpa itu juga mungkin ada
            # di lapangan) — SELECT hanya kolom yang benar-benar ada, biar tak "no
            # such column", nilai yang hilang jatuh ke DEFAULT tabel baru.
            select_cols = []
            insert_cols = []
            for col, default_expr in [
                ("id", "id"),
                ("role", "role"),
                ("skill_name", "skill_name"),
                ("trigger_pattern", "trigger_pattern" if "trigger_pattern" in existing else "NULL"),
                ("skill_content", "skill_content"),
                ("visibility", "visibility" if "visibility" in existing else "'private'"),
                ("status", "status" if "status" in existing else "'active'"),
                ("confidence", "confidence" if "confidence" in existing else "0.0"),
                ("generator_model", "generator_model" if "generator_model" in existing else "NULL"),
                ("use_count", "use_count" if "use_count" in existing else "0"),
                ("last_used_at", "last_used_at" if "last_used_at" in existing else "NULL"),
                ("decay_score", "decay_score" if "decay_score" in existing else "1.0"),
                (
                    "created_at",
                    "created_at" if "created_at" in existing else "CURRENT_TIMESTAMP",
                ),
                ("merged_into", "merged_into" if "merged_into" in existing else "NULL"),
                ("version", "version" if "version" in existing else "1"),
                (
                    "draft_success_count",
                    "draft_success_count" if "draft_success_count" in existing else "0",
                ),
            ]:
                insert_cols.append(col)
                select_cols.append(default_expr)
            insert_list = ", ".join(insert_cols)
            select_list = ", ".join(select_cols)
            await db.executescript(
                f"""
                CREATE TABLE skills_new (
                    id INTEGER PRIMARY KEY, tenant_id TEXT DEFAULT 'default', role TEXT NOT NULL,
                    skill_name TEXT NOT NULL, trigger_pattern TEXT, skill_content TEXT NOT NULL,
                    visibility TEXT DEFAULT 'private',
                    status TEXT DEFAULT 'active',
                    confidence REAL DEFAULT 0.0,
                    generator_model TEXT,
                    use_count INTEGER DEFAULT 0,
                    last_used_at TIMESTAMP,
                    decay_score REAL DEFAULT 1.0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    merged_into INTEGER REFERENCES skills(id),
                    version INTEGER NOT NULL DEFAULT 1,
                    draft_success_count INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(tenant_id, role, skill_name)
                );
                INSERT INTO skills_new (tenant_id, {insert_list})
                    SELECT 'default', {select_list} FROM skills;
                DROP TABLE skills;
                ALTER TABLE skills_new RENAME TO skills;
                CREATE INDEX IF NOT EXISTS idx_skills_active
                    ON skills(tenant_id, role, status, decay_score DESC);
                """
            )

        async with db.execute("PRAGMA table_info(vault_secrets)") as cursor:
            vault_cols = {row[1] async for row in cursor}
        if vault_cols and "tenant_id" not in vault_cols:
            await db.executescript(
                """
                CREATE TABLE vault_secrets_new (
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    key_name TEXT NOT NULL,
                    ciphertext TEXT NOT NULL,
                    description TEXT DEFAULT '',
                    allowed_roles_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (tenant_id, key_name)
                );
                INSERT INTO vault_secrets_new
                    (tenant_id, key_name, ciphertext, description, allowed_roles_json, updated_at)
                    SELECT 'default', key_name, ciphertext, description, '[]', updated_at
                    FROM vault_secrets;
                DROP TABLE vault_secrets;
                ALTER TABLE vault_secrets_new RENAME TO vault_secrets;
                """
            )

        async with db.execute("PRAGMA table_info(mcp_servers)") as cursor:
            mcp_cols = {row[1] async for row in cursor}
        if mcp_cols and "tenant_id" not in mcp_cols:
            await db.executescript(
                """
                CREATE TABLE mcp_servers_new (
                    id INTEGER PRIMARY KEY,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    name TEXT NOT NULL,
                    transport TEXT NOT NULL,
                    command TEXT,
                    url TEXT,
                    env TEXT,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(tenant_id, name)
                );
                INSERT INTO mcp_servers_new
                    (id, tenant_id, name, transport, command, url, env, enabled, created_at)
                    SELECT id, 'default', name, transport, command, url, env, enabled, created_at
                    FROM mcp_servers;
                DROP TABLE mcp_servers;
                ALTER TABLE mcp_servers_new RENAME TO mcp_servers;
                """
            )

        async with db.execute("PRAGMA table_info(custom_tools)") as cursor:
            ct_cols = {row[1] async for row in cursor}
        if ct_cols and "tenant_id" not in ct_cols:
            await db.executescript(
                """
                CREATE TABLE custom_tools_new (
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
                INSERT INTO custom_tools_new
                    (id, tenant_id, name, description, method, url_template, headers_json,
                     body_template, params_schema_json, allowed_roles_json, timeout_sec,
                     requires_approval, enabled, created_at, updated_at)
                    SELECT id, 'default', name, description, method, url_template, headers_json,
                           body_template, params_schema_json, allowed_roles_json, timeout_sec,
                           requires_approval, enabled, created_at, updated_at
                    FROM custom_tools;
                DROP TABLE custom_tools;
                ALTER TABLE custom_tools_new RENAME TO custom_tools;
                """
            )

        async with db.execute("PRAGMA table_info(memory_embeddings)") as cursor:
            emb_cols = {row[1] async for row in cursor}
        if emb_cols and "user_id" not in emb_cols:
            await db.executescript(
                """
                CREATE TABLE memory_embeddings_new (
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
                INSERT INTO memory_embeddings_new
                    (id, tenant_id, role, user_id, source_kind, source_id,
                     content_hash, text_preview, vector_json, created_at)
                    SELECT id, tenant_id, role, 'default', source_kind, source_id,
                           content_hash, text_preview, vector_json, created_at
                    FROM memory_embeddings;
                DROP TABLE memory_embeddings;
                ALTER TABLE memory_embeddings_new RENAME TO memory_embeddings;
                CREATE INDEX IF NOT EXISTS idx_memory_embeddings_lookup
                    ON memory_embeddings(tenant_id, role, source_kind);
                """
            )

        async with db.execute("PRAGMA table_info(revoked_agent_tokens)") as cursor:
            rev_rows = [row async for row in cursor]
        rev_pk_cols = {row[1] for row in rev_rows if row[5]}
        if rev_rows and "tenant_id" not in rev_pk_cols:
            await db.executescript(
                """
                CREATE TABLE revoked_agent_tokens_new (
                    jti TEXT NOT NULL,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    role TEXT,
                    revoked_by TEXT,
                    expires_at INTEGER,
                    revoked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (tenant_id, jti)
                );
                INSERT OR IGNORE INTO revoked_agent_tokens_new
                    (jti, tenant_id, role, revoked_by, expires_at, revoked_at)
                    SELECT jti, COALESCE(tenant_id, 'default'), role, revoked_by, expires_at, revoked_at
                    FROM revoked_agent_tokens;
                DROP TABLE revoked_agent_tokens;
                ALTER TABLE revoked_agent_tokens_new RENAME TO revoked_agent_tokens;
                CREATE INDEX IF NOT EXISTS idx_revoked_agent_tokens_tenant
                    ON revoked_agent_tokens(tenant_id, revoked_at DESC);
                """
            )

    def kv_cache_get(self, key: str) -> tuple[bool, str | None]:
        if key in self._kv_cache:
            return True, self._kv_cache[key]
        return False, None

    def kv_cache_set(self, key: str, value: str | None) -> None:
        self._kv_cache[key] = value

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None
        self._kv_cache.clear()


def create_database_manager(config: AppConfig):
    """Factory pluggable: pilih `PostgresDatabaseManager` jika `database_url` Postgres."""
    url = (config.database_url or "").strip().lower()
    if url.startswith(("postgresql://", "postgres://")):
        from infra.postgres_adapter import PostgresDatabaseManager

        return PostgresDatabaseManager(config)
    return DatabaseManager(config)
