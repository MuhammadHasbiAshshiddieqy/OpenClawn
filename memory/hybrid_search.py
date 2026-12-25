"""Pure-Python local hybrid retrieval (embeddings + cosine + RRF, Q4 2027).

Zero third-party dependencies:
- When `OPENCLAWN_HYBRID_RETRIEVAL=1`, tries local Ollama `/api/embeddings`
  (`OPENCLAWN_EMBED_MODEL`, 2s timeout) and falls back cleanly to a deterministic
  L2-normalized hashed trigram + word-token embedding vector (`local_embed`).
- Combines vector ranks with keyword/FTS5 ranks via Reciprocal Rank Fusion (RRF).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Sequence

from infra.config import CONFIG, AppConfig
from infra.database import DatabaseManager
from infra.logging import log
from infra.tenant import current_tenant_id

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def local_embed(text: str, dims: int = 128) -> list[float]:
    """Deterministic L2-normalized hashed trigram + word vector (zero deps, zero network)."""
    vec = [0.0] * dims
    cleaned = (text or "").lower().strip()
    if not cleaned:
        return vec
    words = _TOKEN_RE.findall(cleaned)
    features: list[tuple[str, float]] = [(f"w:{w}", 2.0) for w in words if len(w) >= 2]
    joined = " ".join(words)
    for i in range(max(0, len(joined) - 2)):
        tri = joined[i : i + 3]
        if tri.strip():
            features.append((f"c:{tri}", 1.0))
    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dims
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [round(v / norm, 6) for v in vec]
    return vec


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def rrf_fuse(rankings: list[list[str]], k: int = 60) -> list[str]:
    """Reciprocal Rank Fusion over multiple ordered ID/text rankings."""
    scores: dict[str, float] = {}
    for rank_list in rankings:
        seen: set[str] = set()
        for idx, item in enumerate(rank_list, start=1):
            if item in seen:
                continue
            seen.add(item)
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + idx)
    return [item for item, _ in sorted(scores.items(), key=lambda kv: kv[1], reverse=True)]


async def embed_text(
    text: str, config: AppConfig = CONFIG, *, force_ollama: bool | None = None
) -> list[float]:
    """Embed text via local Ollama `/api/embeddings` if enabled, else `local_embed`."""
    try_ollama = config.hybrid_retrieval_enabled if force_ollama is None else force_ollama
    if try_ollama and config.ollama_base:
        try:
            from core.llm_client import get_shared_http_client

            url = config.ollama_base.rstrip("/") + "/api/embeddings"
            client = get_shared_http_client()
            resp = await client.post(
                url,
                json={"model": config.embed_model, "prompt": (text or "")[:2000]},
                timeout=2.0,
            )
            if resp.status_code == 200:
                emb = (resp.json() or {}).get("embedding")
                if isinstance(emb, list) and emb and all(isinstance(x, (int, float)) for x in emb):
                    return [float(x) for x in emb]
        except Exception as exc:  # noqa: BLE001 — fail-safe to zero-dep local embedding
            log.debug("ollama_embed_fallback_local", error=str(exc))
    return local_embed(text)


class HybridMemoryIndex:
    """Tenant-scoped SQLite/PostgreSQL embedding index for hybrid semantic search."""

    def __init__(self, db: DatabaseManager, config: AppConfig = CONFIG):
        self.db = db
        self.config = config

    async def upsert(
        self,
        role: str,
        source_kind: str,
        source_id: str,
        text: str,
        *,
        tenant_id: str | None = None,
        user_id: str = "default",
    ) -> None:
        tid = current_tenant_id(tenant_id)
        uid = (user_id or "default").strip() or "default"
        cleaned = (text or "").strip()
        if not cleaned:
            return
        digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:32]
        vec = await embed_text(cleaned, self.config)
        await self.db.execute(
            """INSERT INTO memory_embeddings
               (tenant_id, role, user_id, source_kind, source_id, content_hash, text_preview, vector_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(tenant_id, role, user_id, source_kind, source_id) DO UPDATE SET
                   content_hash=excluded.content_hash,
                   text_preview=excluded.text_preview,
                   vector_json=excluded.vector_json,
                   created_at=CURRENT_TIMESTAMP""",
            (tid, role, uid, source_kind, str(source_id), digest, cleaned[:300], json.dumps(vec)),
        )

    async def delete(
        self,
        role: str,
        source_kind: str,
        source_id: str,
        *,
        tenant_id: str | None = None,
        user_id: str | None = None,
    ) -> None:
        tid = current_tenant_id(tenant_id)
        if user_id is not None:
            await self.db.execute(
                "DELETE FROM memory_embeddings WHERE tenant_id=? AND role=? AND user_id=? "
                "AND source_kind=? AND source_id=?",
                (tid, role, (user_id or "default"), source_kind, str(source_id)),
            )
        else:
            await self.db.execute(
                "DELETE FROM memory_embeddings WHERE tenant_id=? AND role=? "
                "AND source_kind=? AND source_id=?",
                (tid, role, source_kind, str(source_id)),
            )

    async def search(
        self,
        role: str,
        query: str,
        *,
        top_k: int = 5,
        source_kind: str | None = None,
        tenant_id: str | None = None,
        user_id: str = "default",
    ) -> list[dict]:
        tid = current_tenant_id(tenant_id)
        uid = (user_id or "default").strip() or "default"
        if source_kind:
            rows = await self.db.fetchall(
                """SELECT source_kind, source_id, text_preview, vector_json
                   FROM memory_embeddings
                   WHERE tenant_id=? AND role=? AND user_id=? AND source_kind=?""",
                (tid, role, uid, source_kind),
            )
        else:
            rows = await self.db.fetchall(
                """SELECT source_kind, source_id, text_preview, vector_json
                   FROM memory_embeddings
                   WHERE tenant_id=? AND role=? AND user_id=?""",
                (tid, role, uid),
            )
        if not rows:
            return []
        q_vec = await embed_text(query, self.config)
        scored: list[dict] = []
        for r in rows:
            try:
                vec = json.loads(r["vector_json"] or "[]")
            except (json.JSONDecodeError, TypeError):
                continue
            sim = cosine_similarity(q_vec, vec)
            scored.append(
                {
                    "source_kind": r["source_kind"],
                    "source_id": r["source_id"],
                    "text_preview": r["text_preview"],
                    "score": round(sim, 4),
                }
            )
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:top_k]

    async def reindex_l2_facts(self, *, tenant_id: str | None = None, limit: int = 500) -> dict:
        """Incrementally index existing L2 memory facts into `memory_embeddings`."""
        tid = current_tenant_id(tenant_id)
        rows = await self.db.fetchall(
            """SELECT id, role, user_id, fact FROM memory_l2
               WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
               ORDER BY id DESC LIMIT ?""",
            (tid, tid, limit),
        )
        existing_rows = await self.db.fetchall(
            """SELECT role, user_id, source_id, content_hash FROM memory_embeddings
               WHERE tenant_id=? AND source_kind='l2'""",
            (tid,),
        )
        existing = {
            (r["role"], (r.get("user_id") or "default"), str(r["source_id"])): r["content_hash"]
            for r in existing_rows
        }
        indexed = 0
        skipped = 0
        for r in rows:
            cleaned = (r.get("fact") or "").strip()
            if not cleaned:
                skipped += 1
                continue
            uid = (r.get("user_id") or "default").strip() or "default"
            digest = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:32]
            key = (r["role"], uid, str(r["id"]))
            if existing.get(key) == digest:
                skipped += 1
                continue
            await self.upsert(r["role"], "l2", str(r["id"]), cleaned, tenant_id=tid, user_id=uid)
            indexed += 1
        return {"ok": True, "indexed": indexed, "skipped": skipped, "total": len(rows)}

    async def stats(self, *, tenant_id: str | None = None) -> dict:
        """Return tenant-scoped counts of indexed embeddings vs L2 facts."""
        tid = current_tenant_id(tenant_id)
        try:
            emb_row = await self.db.fetchone(
                "SELECT COUNT(*) AS n FROM memory_embeddings WHERE tenant_id=?", (tid,)
            )
            l2_row = await self.db.fetchone(
                "SELECT COUNT(*) AS n FROM memory_l2 "
                "WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
                (tid, tid),
            )
            return {
                "embeddings_count": int((emb_row or {}).get("n") or 0),
                "l2_facts_count": int((l2_row or {}).get("n") or 0),
            }
        except Exception:  # noqa: BLE001 — fail-soft on unmigrated DB
            return {"embeddings_count": 0, "l2_facts_count": 0}
