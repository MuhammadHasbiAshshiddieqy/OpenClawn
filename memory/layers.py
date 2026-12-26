import asyncio
import json
import re
from pathlib import Path

from infra.config import CONFIG, AppConfig
from infra.database import DatabaseManager
from infra.logging import log
from infra.settings import SettingsStore
from infra.sql_dialect import pg_fts_query
from infra.tenant import current_tenant_id
from memory.hybrid_search import HybridMemoryIndex, rrf_fuse
from memory.search import fts5_query
from security.shield import Shield

SPECIFIC_TERMS = [
    "bug",
    "error",
    "oauth",
    "api",
    "deploy",
    "fix",
    "crash",
    "sql",
    "auth",
    "test",
    "schema",
    "policy",
    "docker",
    "perf",
    "config",
    "migration",
    "budget",
    "skill",
    "vault",
    "mcp",
    "csv",
    "pdf",
    "git",
]
_L2_WORD_RE = re.compile(r"\w+", re.UNICODE)
MAX_WORKSPACE_CONTEXT_CHARS = 1500


def _rank_l2_facts(rows: list[dict], query: str) -> list[str]:
    """Urutkan fakta L2 berdasarkan (importance + 2 * keyword_overlap_hits)."""
    q_words = {w for w in _L2_WORD_RE.findall((query or "").lower()) if len(w) >= 3}

    def _score(row: dict) -> tuple[float, int]:
        fact = str(row.get("fact") or "")
        imp = float(row.get("importance") or 1)
        if not q_words:
            return (imp, 0)
        f_words = {w for w in _L2_WORD_RE.findall(fact.lower()) if len(w) >= 3}
        hits = len(q_words & f_words)
        return (imp + 2.0 * hits, hits)

    ranked = sorted(rows, key=_score, reverse=True)
    return [str(r["fact"]) for r in ranked if r.get("fact")]


def load_workspace_knowledge(workspace_root: str) -> str:
    """Muat `.openclawn/context.md` bila ada, aman di dalam workspace, dan lolos Shield."""
    if not workspace_root:
        return ""
    try:
        root = Path(workspace_root).resolve()
        candidate = (root / ".openclawn" / "context.md").resolve()
        candidate.relative_to(root)
        if not candidate.is_file():
            return ""
        text = candidate.read_text(encoding="utf-8", errors="ignore").strip()
    except (OSError, ValueError):
        return ""
    if not text:
        return ""
    text = text[:MAX_WORKSPACE_CONTEXT_CHARS]
    safe, reason = Shield.scan_input(text)
    if not safe:
        log.warning("workspace_knowledge_blocked", path=str(candidate), reason=reason)
        return ""
    return text


# Audit 2026-09-25 (#2, kritis): checkpoint L1 SEBELUMNYA satu baris per ROLE
# (`key='last_summary'`) — 500 char jawaban terakhir user A disuntik ke prompt
# user B yang memakai role sama, tiap turn, tanpa serangan apa pun. Sekarang
# per SESI: key `last_summary:<session_id>`, dan baris `last_summary` global
# lama diabaikan saat membaca (tak dihapus — bukan data yang boleh dibuang diam-diam).
CHECKPOINT_KEY = "last_summary"
# Klausa SQL: baris L1 yang boleh dilihat sesi ini = key non-checkpoint (fakta
# role bersama) + checkpoint milik sesi ini sendiri. SUBSTR (bukan LIKE) karena
# '_' di "last_summary" adalah wildcard LIKE.
L1_VISIBLE_SQL = "(key = ? OR (key != 'last_summary' AND SUBSTR(key, 1, 13) != 'last_summary:'))"


def checkpoint_key(session_id: str) -> str:
    return f"{CHECKPOINT_KEY}:{session_id}"


def l4_owner_filter(user_id: str, tenant_id: str | None = None) -> tuple[str, tuple]:
    """Klausa SQL (+ parameter) yang membatasi arsip L4 ke sesi milik `user_id` & tenant aktif."""
    tid = current_tenant_id(tenant_id)
    if not user_id or user_id == "default":
        if tid == "default":
            return (
                "session_id NOT IN (SELECT session_id FROM chat_sessions "
                "WHERE owner_user_id IS NOT NULL "
                "OR (tenant_id IS NOT NULL AND tenant_id != 'default'))",
                (),
            )
        return (
            "session_id IN (SELECT session_id FROM chat_sessions "
            "WHERE owner_user_id IS NULL AND tenant_id = ?)",
            (tid,),
        )
    return (
        "session_id IN (SELECT session_id FROM chat_sessions "
        "WHERE owner_user_id = ? AND (tenant_id = ? OR (? = 'default' AND tenant_id IS NULL)))",
        (user_id, tid, tid),
    )


def _serialize_turn_meta(meta: dict, max_chars: int = 4000) -> str | None:
    """Serialize turn metadata structurally within `max_chars` (never slice JSON mid-string)."""
    try:
        data: dict = {
            "thinking_ms": int(meta.get("thinking_ms") or 0),
            "thinking_preview": str(meta.get("thinking_preview") or ""),
            "tools": [dict(t) for t in (meta.get("tools") or []) if isinstance(t, dict)],
            "plan_mode": bool(meta.get("plan_mode")),
        }
        raw = json.dumps(data, ensure_ascii=False, default=str)
        if len(raw) <= max_chars:
            return raw
        for preview_limit in (800, 300, 0):
            data["thinking_preview"] = data["thinking_preview"][:preview_limit]
            raw = json.dumps(data, ensure_ascii=False, default=str)
            if len(raw) <= max_chars:
                return raw
        for item in data["tools"]:
            if "target" in item:
                item["target"] = str(item.get("target") or "")[:40]
            if "summary" in item:
                item["summary"] = str(item.get("summary") or "")[:60]
        raw = json.dumps(data, ensure_ascii=False, default=str)
        if len(raw) <= max_chars:
            return raw
        while data["tools"]:
            data["tools"].pop()
            raw = json.dumps(data, ensure_ascii=False, default=str)
            if len(raw) <= max_chars:
                return raw
        minimal = {
            "thinking_ms": int(meta.get("thinking_ms") or 0),
            "plan_mode": bool(meta.get("plan_mode")),
        }
        return json.dumps(minimal, ensure_ascii=False)
    except (TypeError, ValueError):
        return None


class MemoryManager:
    """L0-L4 memory management. L4 pakai FTS5 untuk cross-session search."""

    def __init__(
        self,
        role: str,
        session_id: str,
        db: DatabaseManager,
        user_id: str = "default",
        tenant_id: str | None = None,
        config: AppConfig = CONFIG,
    ):
        self.role = role
        self.session_id = session_id
        self.db = db
        self.user_id = user_id
        self._tenant_id = tenant_id
        self.config = config

    def _tid(self) -> str:
        return current_tenant_id(self._tenant_id)

    async def _hybrid_enabled(self) -> bool:
        try:
            return await SettingsStore(self.db).get_hybrid_retrieval(self.config)
        except Exception:  # noqa: BLE001 — fail-soft if app_settings missing
            return bool(self.config.hybrid_retrieval_enabled)

    async def load_context(self, query: str, skills: list) -> dict:
        own_key = checkpoint_key(self.session_id)
        uid = self.user_id or "default"
        tid = self._tid()

        async def _load_l1() -> list[dict]:
            return await self.db.fetchall(
                f"SELECT key, value FROM memory_l1 WHERE role=? "
                f"AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) AND {L1_VISIBLE_SQL} LIMIT 20",
                (self.role, tid, tid, own_key),
            )

        async def _load_l2() -> list[dict]:
            if uid == "default":
                return await self.db.fetchall(
                    "SELECT id, fact, importance FROM memory_l2 WHERE role=? "
                    "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
                    "AND (user_id='default' OR user_id IS NULL) "
                    "ORDER BY importance DESC, id DESC LIMIT 30",
                    (self.role, tid, tid),
                )
            return await self.db.fetchall(
                "SELECT id, fact, importance FROM memory_l2 WHERE role=? "
                "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) AND user_id=? "
                "ORDER BY importance DESC, id DESC LIMIT 30",
                (self.role, tid, tid, uid),
            )

        match = fts5_query(query)
        need_l4 = bool(match and (len(query.split()) > 3 or self._has_specific_term(query)))

        async def _load_l4() -> list[str]:
            if not need_l4:
                return []
            owner_sql, owner_params = l4_owner_filter(self.user_id, tenant_id=tid)
            try:
                if getattr(self.db, "dialect", "sqlite") == "postgres":
                    pg_q = pg_fts_query(query)
                    if not pg_q:
                        return []
                    l4_rows = await self.db.fetchall(
                        f"""SELECT summary FROM memory_l4
                           WHERE role=?
                             AND to_tsvector('simple', COALESCE(summary, '') || ' ' || COALESCE(full_content, ''))
                                 @@ plainto_tsquery('simple', ?)
                             AND {owner_sql}
                           ORDER BY ts_rank(
                               to_tsvector('simple', COALESCE(summary, '') || ' ' || COALESCE(full_content, '')),
                               plainto_tsquery('simple', ?)
                           ) DESC LIMIT 3""",
                        (self.role, pg_q, *owner_params, pg_q),
                    )
                else:
                    l4_rows = await self.db.fetchall(
                        f"""SELECT summary FROM memory_l4
                           WHERE role=? AND memory_l4 MATCH ? AND {owner_sql}
                           ORDER BY rank LIMIT 3""",
                        (self.role, match, *owner_params),
                    )
                return [r["summary"] for r in l4_rows]
            except Exception as e:
                log.debug("fts5_load_skipped", role=self.role, error=str(e))
                return []

        l1_rows, l2_rows, l4 = await asyncio.gather(_load_l1(), _load_l2(), _load_l4())
        l1 = {(CHECKPOINT_KEY if r["key"] == own_key else r["key"]): r["value"] for r in l1_rows}
        l2 = _rank_l2_facts(l2_rows, query)
        if query and l2_rows and await self._hybrid_enabled():
            try:
                vec_hits = await HybridMemoryIndex(self.db, self.config).search(
                    self.role,
                    query,
                    top_k=10,
                    source_kind="l2",
                    tenant_id=tid,
                    user_id=self.user_id or "default",
                )
                id_to_fact = {
                    str(r["id"]): str(r["fact"])
                    for r in l2_rows
                    if r.get("id") is not None and r.get("fact")
                }
                vec_ranked = [
                    id_to_fact[h["source_id"]] for h in vec_hits if h["source_id"] in id_to_fact
                ]
                if vec_ranked:
                    l2 = rrf_fuse([l2, vec_ranked])
            except Exception as exc:  # noqa: BLE001 — hybrid search fail-safe
                log.debug("hybrid_search_skipped", role=self.role, error=str(exc))
        return {"l1": l1, "l2": l2, "l3": skills, "l4": l4}

    def _has_specific_term(self, query: str) -> bool:
        q = query.lower()
        return any(t in q for t in SPECIFIC_TERMS)

    async def load_turns(self, limit: int = 20, *, include_meta: bool = False) -> list[dict]:
        """Muat transkrip giliran (user/assistant) sesi INI, urut lama→baru.

        Memperbaiki hilangnya konteks percakapan (§ user report: agent seolah tak
        pernah baca chat sebelumnya, bahkan di sesi yang sama). `include_meta=True`
        mengembalikan `{id, role, content, meta}` untuk UI riwayat chat.
        """
        tid = self._tid()
        cols = "id, role, content, meta_json" if include_meta else "role, content"
        try:
            if self.role:
                rows = await self.db.fetchall(
                    f"""SELECT {cols} FROM session_turns
                       WHERE session_id=? AND tenant_id=? AND (agent_role=? OR agent_role='')
                       ORDER BY id DESC LIMIT ?""",
                    (self.session_id, tid, self.role, limit),
                )
            else:
                rows = await self.db.fetchall(
                    f"""SELECT {cols} FROM session_turns
                       WHERE session_id=? AND tenant_id=?
                       ORDER BY id DESC LIMIT ?""",
                    (self.session_id, tid, limit),
                )
        except Exception:  # noqa: BLE001 — fallback schema lama tanpa meta_json
            if not include_meta:
                raise
            if self.role:
                rows = await self.db.fetchall(
                    """SELECT id, role, content FROM session_turns
                       WHERE session_id=? AND tenant_id=? AND (agent_role=? OR agent_role='')
                       ORDER BY id DESC LIMIT ?""",
                    (self.session_id, tid, self.role, limit),
                )
            else:
                rows = await self.db.fetchall(
                    """SELECT id, role, content FROM session_turns
                       WHERE session_id=? AND tenant_id=?
                       ORDER BY id DESC LIMIT ?""",
                    (self.session_id, tid, limit),
                )
        out: list[dict] = []
        for r in reversed(rows):
            if not include_meta:
                out.append({"role": r["role"], "content": r["content"]})
                continue
            meta = {}
            raw_meta = r.get("meta_json")
            if raw_meta:
                try:
                    parsed = json.loads(raw_meta)
                    if isinstance(parsed, dict):
                        meta = parsed
                except (TypeError, json.JSONDecodeError):
                    meta = {}
            out.append(
                {"id": r.get("id"), "role": r["role"], "content": r["content"], "meta": meta}
            )
        return out

    async def append_turn(self, role: str, content: str, *, meta: dict | None = None) -> None:
        """Simpan satu giliran (user/assistant) ke transkrip sesi (persist multi-turn)."""
        if not content:
            return
        tid = self._tid()
        meta_json = _serialize_turn_meta(meta) if meta else None
        if meta_json is not None:
            try:
                await self.db.execute(
                    "INSERT INTO session_turns (tenant_id, session_id, agent_role, role, content, meta_json) "
                    "VALUES (?,?,?,?,?,?)",
                    (tid, self.session_id, self.role, role, content, meta_json),
                )
                return
            except Exception:  # noqa: BLE001 — fallback schema lama tanpa meta_json
                pass
        await self.db.execute(
            "INSERT INTO session_turns (tenant_id, session_id, agent_role, role, content) "
            "VALUES (?,?,?,?,?)",
            (tid, self.session_id, self.role, role, content),
        )

    async def update_checkpoint(self, summary: str) -> None:
        tid = self._tid()
        await self.db.execute(
            """INSERT INTO memory_l1 (tenant_id, role, key, value) VALUES (?, ?, ?, ?)
               ON CONFLICT(tenant_id, role, key) DO UPDATE SET value=excluded.value,
               updated_at=CURRENT_TIMESTAMP""",
            (tid, self.role, checkpoint_key(self.session_id), summary[:500]),
        )

    async def add_fact(self, fact: str, importance: int = 1, locale: str = "neutral") -> None:
        uid = self.user_id or "default"
        tid = self._tid()
        cur = await self.db.execute(
            "INSERT INTO memory_l2 (tenant_id, role, user_id, fact, importance, locale) VALUES (?,?,?,?,?,?)",
            (tid, self.role, uid, fact, importance, locale),
        )
        if cur.lastrowid is not None and await self._hybrid_enabled():
            try:
                await HybridMemoryIndex(self.db, self.config).upsert(
                    self.role, "l2", str(cur.lastrowid), fact, tenant_id=tid, user_id=uid
                )
            except Exception as exc:  # noqa: BLE001 — embedding fail-safe
                log.debug("hybrid_upsert_skipped", role=self.role, error=str(exc))

    async def list_facts(self, role: str | None = None, limit: int = 100) -> list[dict]:
        """Daftar fakta L2 milik user & tenant saat ini (opsional filter role)."""
        uid = self.user_id or "default"
        tid = self._tid()
        t_clause = "(tenant_id=? OR (?='default' AND tenant_id IS NULL))"
        if role:
            if uid == "default":
                rows = await self.db.fetchall(
                    f"SELECT id, role, user_id, fact, importance, locale, created_at "
                    f"FROM memory_l2 WHERE role=? AND {t_clause} AND (user_id='default' OR user_id IS NULL) "
                    "ORDER BY importance DESC, id DESC LIMIT ?",
                    (role, tid, tid, limit),
                )
            else:
                rows = await self.db.fetchall(
                    f"SELECT id, role, user_id, fact, importance, locale, created_at "
                    f"FROM memory_l2 WHERE role=? AND {t_clause} AND user_id=? "
                    "ORDER BY importance DESC, id DESC LIMIT ?",
                    (role, tid, tid, uid, limit),
                )
        elif uid == "default":
            rows = await self.db.fetchall(
                f"SELECT id, role, user_id, fact, importance, locale, created_at "
                f"FROM memory_l2 WHERE {t_clause} AND (user_id='default' OR user_id IS NULL) "
                "ORDER BY role, importance DESC, id DESC LIMIT ?",
                (tid, tid, limit),
            )
        else:
            rows = await self.db.fetchall(
                f"SELECT id, role, user_id, fact, importance, locale, created_at "
                f"FROM memory_l2 WHERE {t_clause} AND user_id=? "
                "ORDER BY role, importance DESC, id DESC LIMIT ?",
                (tid, tid, uid, limit),
            )
        return [dict(r) for r in rows]

    async def delete_fact(self, fact_id: int, allow_any_owner: bool = False) -> bool:
        """Hapus satu fakta L2. Non-admin hanya boleh menghapus fakta miliknya dalam tenant sama."""
        uid = self.user_id or "default"
        tid = self._tid()
        t_clause = "(tenant_id=? OR (?='default' AND tenant_id IS NULL))"
        if allow_any_owner:
            cur = await self.db.execute(
                f"DELETE FROM memory_l2 WHERE id=? AND {t_clause}", (fact_id, tid, tid)
            )
        elif uid == "default":
            cur = await self.db.execute(
                f"DELETE FROM memory_l2 WHERE id=? AND {t_clause} AND (user_id='default' OR user_id IS NULL)",
                (fact_id, tid, tid),
            )
        else:
            cur = await self.db.execute(
                f"DELETE FROM memory_l2 WHERE id=? AND {t_clause} AND user_id=?",
                (fact_id, tid, tid, uid),
            )
        if cur.rowcount > 0:
            try:
                await HybridMemoryIndex(self.db, self.config).delete(
                    self.role,
                    "l2",
                    str(fact_id),
                    tenant_id=tid,
                    user_id=None if allow_any_owner else uid,
                )
            except Exception as exc:  # noqa: BLE001 — cleanup fail-soft
                log.debug("hybrid_delete_skipped", role=self.role, error=str(exc))
            return True
        return False

    async def archive_session(self, summary: str, full_content: str) -> None:
        """Arsipkan sesi ke L4. Idempoten per sesi: ganti arsip lama session ini
        agar tidak menumpuk duplikat saat dipanggil berulang (FTS5 tak punya UNIQUE)."""
        await self.db.execute(
            "DELETE FROM memory_l4 WHERE role=? AND session_id=?",
            (self.role, self.session_id),
        )
        await self.db.execute(
            """INSERT INTO memory_l4 (role, session_id, summary, full_content, created_at)
               VALUES (?,?,?,?, datetime('now'))""",
            (self.role, self.session_id, summary, full_content),
        )
