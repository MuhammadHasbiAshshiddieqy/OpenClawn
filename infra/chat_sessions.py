"""Metadata sesi chat single-agent untuk sidebar riwayat (§ user report: "chat
selalu ke-reset", tak ada cara membuka chat baru/lanjutkan/hapus riwayat).

Akar masalah lama: `session_id` di-generate ulang (uuid acak) SETIAP kali
halaman `/` di-load — tak pernah disimpan di browser, jadi refresh selalu
terasa seperti chat baru walau `session_turns` sudah menyimpan transkrip.
Perbaikannya di sisi frontend (localStorage, lihat `chat.js`); modul ini
menyediakan metadata (judul, waktu, role) yang dibaca sidebar.

Judul di-generate LLM lokal (gemma4:e2b, sama tier `compaction_local_model`)
dari POTONGAN pesan pertama — bukan pesan penuh (§ user request: pesan awal
bisa panjang, jangan lempar semuanya cuma untuk judul). `title` NULL sampai
turn pertama selesai; sidebar menampilkan potongan mentah sebagai fallback
sementara generate berjalan di background.
"""

from infra.database import DatabaseManager

MAX_TITLE_CHARS = 60
# Ambil N kata pertama + M kata terakhir dari pesan panjang sebagai input
# generator judul (§ user request) — LLM kecil tetap dapat konteks awal DAN
# akhir (topik kadang baru jelas di akhir paragraf) tanpa membayar token untuk
# seluruh pesan. Pesan pendek (di bawah ambang ini) dikirim utuh, tak dipotong.
TITLE_INPUT_HEAD_WORDS = 20
TITLE_INPUT_TAIL_WORDS = 10


def truncate_for_title_prompt(message: str) -> str:
    """Potong pesan jadi `head...tail` bila melebihi head+tail kata; utuh bila tidak.

    Murni fungsi string — tanpa I/O — agar mudah diuji terpisah dari pemanggilan LLM.
    """
    words = message.split()
    limit = TITLE_INPUT_HEAD_WORDS + TITLE_INPUT_TAIL_WORDS
    if len(words) <= limit:
        return message
    head = " ".join(words[:TITLE_INPUT_HEAD_WORDS])
    tail = " ".join(words[-TITLE_INPUT_TAIL_WORDS:])
    return f"{head} ... {tail}"


class ChatSessionStore:
    """CRUD metadata sesi chat + daftar untuk sidebar (grouping waktu, per-role)."""

    def __init__(self, db: DatabaseManager, tenant_id: str = "default"):
        self.db = db
        # Multi-Tenant (TODO.md § Prioritas 5) — bukti konsep wiring penuh: tiap
        # instance ChatSessionStore terikat SATU tenant, list_active hanya
        # mengembalikan sesi tenant ini. Deployment single-tenant existing tetap
        # jalan tanpa perubahan (default 'default', konsisten dengan skema).
        self.tenant_id = tenant_id

    async def ensure_created(
        self, session_id: str, role: str, owner_user_id: str | None = None
    ) -> None:
        """Daftarkan sesi baru bila belum ada — idempoten (INSERT OR IGNORE).

        Dipanggil di awal `/chat/stream` SEBELUM turn jalan, agar sesi muncul di
        sidebar bahkan jika turn pertama gagal/timeout (user tetap lihat sesi
        "kosong" alih-alih hilang total).

        `owner_user_id` (audit produksi 2026-07-29): identitas user pembuat
        sesi — dipakai `list_active`/`get_owner` untuk isolasi per-user
        (beda dari `tenant_id` yang mengisolasi per-TIM). None bila auth
        nonaktif (tak ada konsep user)."""
        await self.db.execute(
            "INSERT OR IGNORE INTO chat_sessions (session_id, role, tenant_id, owner_user_id) "
            "VALUES (?, ?, ?, ?)",
            (session_id, role, self.tenant_id, owner_user_id),
        )

    async def touch(self, session_id: str) -> None:
        """Perbarui `updated_at` — dipanggil tiap turn agar urutan sidebar (terbaru
        dulu) mencerminkan aktivitas terakhir, bukan cuma waktu dibuat."""
        await self.db.execute(
            "UPDATE chat_sessions SET updated_at=CURRENT_TIMESTAMP WHERE session_id=?",
            (session_id,),
        )

    async def set_title(self, session_id: str, title: str) -> None:
        title = title.strip().strip('"').strip("'")
        if len(title) > MAX_TITLE_CHARS:
            title = title[: MAX_TITLE_CHARS - 1].rstrip() + "…"
        await self.db.execute(
            "UPDATE chat_sessions SET title=? WHERE session_id=?", (title, session_id)
        )

    async def has_title(self, session_id: str) -> bool:
        row = await self.db.fetchone(
            "SELECT title FROM chat_sessions WHERE session_id=?", (session_id,)
        )
        return bool(row and row["title"])

    async def list_active(
        self,
        limit: int = 200,
        owner_user_id: str | None = None,
        strict_ownership: bool = False,
        query: str = "",
    ) -> list[dict]:
        """Sesi belum dihapus MILIK TENANT INI, pinned dulu lalu terbaru."""
        clauses = ["deleted_at IS NULL", "tenant_id=?"]
        params: list[object] = [self.tenant_id]
        if owner_user_id is not None:
            if strict_ownership:
                clauses.append("owner_user_id=?")
                params.append(owner_user_id)
            else:
                clauses.append("(owner_user_id IS NULL OR owner_user_id=?)")
                params.append(owner_user_id)
        q = (query or "").strip().lower()
        if q:
            like_pat = f"%{q}%"
            clauses.append(
                "(LOWER(COALESCE(title, '')) LIKE ? OR EXISTS ("
                "SELECT 1 FROM session_turns st "
                "WHERE st.session_id = chat_sessions.session_id AND LOWER(st.content) LIKE ?))"
            )
            params.extend([like_pat, like_pat])
        params.append(limit)
        sql = (
            "SELECT session_id, role, title, COALESCE(pinned, 0) AS pinned, created_at, updated_at "
            f"FROM chat_sessions WHERE {' AND '.join(clauses)} "
            "ORDER BY COALESCE(pinned, 0) DESC, updated_at DESC LIMIT ?"
        )
        rows = await self.db.fetchall(sql, tuple(params))
        return [dict(r) for r in rows]

    async def get_meta(self, session_id: str) -> dict | None:
        row = await self.db.fetchone(
            "SELECT session_id, role, title, COALESCE(pinned, 0) AS pinned, created_at, updated_at "
            "FROM chat_sessions WHERE session_id=? AND tenant_id=? AND deleted_at IS NULL",
            (session_id, self.tenant_id),
        )
        return dict(row) if row else None

    async def rename(self, session_id: str, title: str) -> bool:
        if not await self.belongs_to_tenant(session_id):
            return False
        clean = (title or "").strip().strip('"').strip("'")
        if not clean:
            return False
        if len(clean) > MAX_TITLE_CHARS:
            clean = clean[: MAX_TITLE_CHARS - 1].rstrip() + "…"
        await self.db.execute(
            "UPDATE chat_sessions SET title=?, updated_at=CURRENT_TIMESTAMP "
            "WHERE session_id=? AND tenant_id=? AND deleted_at IS NULL",
            (clean, session_id, self.tenant_id),
        )
        return True

    async def set_pinned(self, session_id: str, pinned: bool) -> bool:
        if not await self.belongs_to_tenant(session_id):
            return False
        await self.db.execute(
            "UPDATE chat_sessions SET pinned=? "
            "WHERE session_id=? AND tenant_id=? AND deleted_at IS NULL",
            (1 if pinned else 0, session_id, self.tenant_id),
        )
        return True

    async def get_owner(self, session_id: str) -> str | None:
        """`owner_user_id` sesi ini, atau None bila sesi tak ada / tak punya owner
        tercatat — dipakai web/main.py cek kepemilikan sebelum GET turns/DELETE."""
        row = await self.db.fetchone(
            "SELECT owner_user_id FROM chat_sessions WHERE session_id=?", (session_id,)
        )
        return row["owner_user_id"] if row else None

    async def belongs_to_tenant(self, session_id: str) -> bool:
        """True bila sesi belum terdaftar atau milik tenant ini (cegah IDOR lintas-tenant)."""
        row = await self.db.fetchone(
            "SELECT tenant_id FROM chat_sessions WHERE session_id=?", (session_id,)
        )
        if row is None:
            return True
        return (row["tenant_id"] or "default") == self.tenant_id

    async def soft_delete(self, session_id: str) -> None:
        """Hapus dari sidebar (soft — metadata tetap ada untuk audit trail lama),
        TAPI transkrip (`session_turns`), folder aktif (`session_workspace`), arsip
        L4 (`memory_l4`) dan checkpoint L1 sesi ini dihapus FISIK — user minta "hapus", isi percakapan harus benar hilang.

        Isolasi tenant: `belongs_to_tenant` dan `tenant_id=?` mencegah tenant A
        menghapus metadata maupun isi percakapan tenant B walau menebak session_id-nya
        (UUID sudah sulit ditebak, ini lapis kedua defense-in-depth)."""
        if not await self.belongs_to_tenant(session_id):
            return
        cur = await self.db.execute(
            "UPDATE chat_sessions SET deleted_at=CURRENT_TIMESTAMP "
            "WHERE session_id=? AND tenant_id=? AND deleted_at IS NULL",
            (session_id, self.tenant_id),
        )
        if not cur.rowcount:
            # Unregistered or already-deleted session: never delete unscoped/other-tenant data.
            return
        await self.db.execute(
            "DELETE FROM session_turns WHERE session_id=? AND (tenant_id=? OR tenant_id='default' OR tenant_id IS NULL)",
            (session_id, self.tenant_id),
        )
        await self.db.execute(
            "DELETE FROM session_workspace WHERE session_id=? AND tenant_id=?",
            (session_id, self.tenant_id),
        )
        await self.db.execute(
            "DELETE FROM session_sandbox_image WHERE session_id=? AND tenant_id=?",
            (session_id, self.tenant_id),
        )
        container = await self.db.fetchone(
            "SELECT container_id, volume_name FROM session_sandbox_container "
            "WHERE session_id=? AND tenant_id=?",
            (session_id, self.tenant_id),
        )
        if container:
            await self.db.execute(
                "DELETE FROM session_sandbox_container WHERE session_id=? AND tenant_id=?",
                (session_id, self.tenant_id),
            )
            try:
                from tools.sandbox import DockerSandbox

                await DockerSandbox().destroy_persistent(
                    container["container_id"], container["volume_name"]
                )
            except Exception:  # noqa: BLE001 — best-effort cleanup when Docker is offline
                pass
        # Audit 2026-09-25: arsip L4 (full_content = transkrip penuh, bisa dicari
        # FTS dan disuntik ke prompt berikutnya) dan checkpoint L1 per sesi
        # SEBELUMNYA tertinggal setelah "hapus" — isi percakapan tak benar hilang.
        await self.db.execute("DELETE FROM memory_l4 WHERE session_id=?", (session_id,))
        await self.db.execute(
            "DELETE FROM memory_l1 WHERE key=? AND tenant_id=?",
            (f"last_summary:{session_id}", self.tenant_id),
        )

    async def fork_session(
        self,
        source_session_id: str,
        new_session_id: str,
        *,
        up_to_turn_index: int | None = None,
        owner_user_id: str | None = None,
    ) -> dict | None:
        """Clone metadata & turns (up to `up_to_turn_index`) into a brand-new session."""
        if up_to_turn_index is not None and up_to_turn_index < 0:
            raise ValueError("up_to_turn_index must be >= 0")
        if not await self.belongs_to_tenant(source_session_id):
            return None
        meta = await self.get_meta(source_session_id)
        if meta is None:
            return None
        try:
            rows = await self.db.fetchall(
                """SELECT agent_role, role, content, meta_json FROM session_turns
                   WHERE session_id=? AND tenant_id=? ORDER BY id DESC LIMIT 500""",
                (source_session_id, self.tenant_id),
            )
            has_meta_col = True
        except Exception:  # noqa: BLE001 — fallback schema lama tanpa meta_json
            rows = await self.db.fetchall(
                """SELECT agent_role, role, content FROM session_turns
                   WHERE session_id=? AND tenant_id=? ORDER BY id DESC LIMIT 500""",
                (source_session_id, self.tenant_id),
            )
            has_meta_col = False
        rows = list(reversed(rows))
        if up_to_turn_index is not None:
            rows = rows[: up_to_turn_index + 1]
        base_title = (meta.get("title") or "Chat").strip()
        fork_title = f"{base_title[: MAX_TITLE_CHARS - 7]} (fork)"
        sess_sql = (
            "INSERT INTO chat_sessions (session_id, role, title, tenant_id, owner_user_id) "
            "VALUES (?, ?, ?, ?, ?)"
        )
        sess_params = (new_session_id, meta["role"], fork_title, self.tenant_id, owner_user_id)
        if has_meta_col:
            turn_sql = (
                "INSERT INTO session_turns (tenant_id, session_id, agent_role, role, content, meta_json) "
                "VALUES (?, ?, ?, ?, ?, ?)"
            )
            turn_params = [
                (
                    self.tenant_id,
                    new_session_id,
                    r.get("agent_role") or meta["role"],
                    r["role"],
                    r["content"],
                    r.get("meta_json"),
                )
                for r in rows
            ]
        else:
            turn_sql = (
                "INSERT INTO session_turns (tenant_id, session_id, agent_role, role, content) "
                "VALUES (?, ?, ?, ?, ?)"
            )
            turn_params = [
                (
                    self.tenant_id,
                    new_session_id,
                    r.get("agent_role") or meta["role"],
                    r["role"],
                    r["content"],
                )
                for r in rows
            ]

        dialect = getattr(self.db, "dialect", "sqlite")
        if dialect == "sqlite" and hasattr(self.db, "conn"):
            conn = await self.db.conn()
            try:
                await conn.execute(sess_sql, sess_params)
                if turn_params:
                    await conn.executemany(turn_sql, turn_params)
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise
        elif dialect == "postgres" and hasattr(self.db, "conn"):
            pool = await self.db.conn()
            if hasattr(pool, "acquire"):
                from infra.sql_dialect import translate_sql_to_postgres

                pg_sess_sql = translate_sql_to_postgres(sess_sql)
                pg_turn_sql = translate_sql_to_postgres(turn_sql)
                async with pool.acquire() as pg_conn:
                    async with pg_conn.transaction():
                        await pg_conn.execute(pg_sess_sql, *sess_params)
                        if turn_params:
                            await pg_conn.executemany(pg_turn_sql, turn_params)
            else:
                await self.db.execute(sess_sql, sess_params)
                for tp in turn_params:
                    await self.db.execute(turn_sql, tp)
        else:
            await self.db.execute(sess_sql, sess_params)
            for tp in turn_params:
                await self.db.execute(turn_sql, tp)
        return await self.get_meta(new_session_id)
