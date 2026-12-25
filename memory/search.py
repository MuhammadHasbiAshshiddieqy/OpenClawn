"""FTS5 cross-session search. Fungsionalitas dasar ada di layers.py;
modul ini mengekspos interface standalone agar bisa diekstrak sebagai paket terpisah."""

import re

from infra.database import DatabaseManager
from infra.logging import log
from infra.sql_dialect import pg_fts_query

SPECIFIC_TERMS = ["bug", "error", "oauth", "api", "deploy", "fix", "crash"]


def fts5_query(raw: str) -> str:
    """Ubah query bebas user → query FTS5 yang aman.

    Query mentah memicu syntax error: karakter seperti . , : ( ) " adalah
    operator/sintaks FTS5. Solusinya: ekstrak token alfanumerik saja, bungkus
    tiap token dalam kutip ganda (term literal), gabung dengan OR untuk
    pencocokan parsial. String kosong → caller harus skip MATCH.
    """
    tokens = re.findall(r"\w+", raw, flags=re.UNICODE)
    return " OR ".join(f'"{t}"' for t in tokens)


class SessionSearch:
    """Cross-session FTS5 search untuk memory L4."""

    def __init__(self, role: str, db: DatabaseManager):
        self.role = role
        self.db = db

    def should_search(self, query: str) -> bool:
        """Threshold adaptif: > 3 kata ATAU mengandung term teknis spesifik."""
        if len(query.split()) > 3:
            return True
        q = query.lower()
        return any(t in q for t in SPECIFIC_TERMS)

    async def search(
        self,
        query: str,
        limit: int = 3,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
    ) -> list[str]:
        """Return daftar summary dari sesi lama yang relevan (ter-scope tenant/user)."""
        if not self.should_search(query):
            return []
        match = fts5_query(query)
        if not match:  # query tanpa token kata → tak ada yang bisa dicari
            return []
        from infra.tenant import current_tenant_id
        from memory.layers import l4_owner_filter

        tid = current_tenant_id(tenant_id)
        owner_sql, owner_params = l4_owner_filter(user_id or "default", tid)
        try:
            if getattr(self.db, "dialect", "sqlite") == "postgres":
                pg_q = pg_fts_query(query)
                if not pg_q:
                    return []
                rows = await self.db.fetchall(
                    f"""SELECT summary FROM memory_l4
                       WHERE role=? AND {owner_sql}
                         AND to_tsvector('simple', COALESCE(summary, '') || ' ' || COALESCE(full_content, ''))
                             @@ plainto_tsquery('simple', ?)
                       ORDER BY ts_rank(
                           to_tsvector('simple', COALESCE(summary, '') || ' ' || COALESCE(full_content, '')),
                           plainto_tsquery('simple', ?)
                       ) DESC LIMIT ?""",
                    (self.role, *owner_params, pg_q, pg_q, limit),
                )
            else:
                rows = await self.db.fetchall(
                    f"""SELECT summary FROM memory_l4
                       WHERE role=? AND {owner_sql} AND memory_l4 MATCH ? ORDER BY rank LIMIT ?""",
                    (self.role, *owner_params, match, limit),
                )
            return [r["summary"] for r in rows]
        except Exception as e:
            # FTS5 syntax error atau table belum ada → skip gracefully, tapi tetap log.
            log.debug("fts5_search_skipped", role=self.role, error=str(e))
            return []

    async def archive(self, session_id: str, summary: str, full_content: str) -> None:
        """Simpan sesi selesai ke L4 untuk future search."""
        await self.db.execute(
            """INSERT INTO memory_l4 (role, session_id, summary, full_content, created_at)
               VALUES (?,?,?,?, datetime('now'))""",
            (self.role, session_id, summary, full_content),
        )
