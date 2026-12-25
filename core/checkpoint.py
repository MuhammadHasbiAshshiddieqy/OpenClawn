"""Durable step-level execution checkpointing & idempotent tool replay (Q2 2027).

Persists agent loop progress per hop (`messages_json`, `idempotency_keys_json`,
`turn_json`) into `run_checkpoints` so interrupted, paused, or crashed runs can
resume cleanly without duplicating already-executed tool side effects.
"""

from __future__ import annotations

import hashlib
import json

from infra.database import DatabaseManager
from infra.logging import log
from infra.tenant import current_tenant_id

MAX_CHECKPOINT_MESSAGES_BYTES = 200_000


def make_idempotency_key(hop_index: int, tool_name: str, tool_input: dict) -> str:
    """Deterministic SHA-256 key identifying one tool call within a hop."""
    canonical = json.dumps(
        {"hop": hop_index, "tool": tool_name, "input": tool_input or {}},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


class RunCheckpointer:
    """Fail-soft SQLite/PostgreSQL checkpoint store for durable AgentLoop runs."""

    def __init__(self, db: DatabaseManager):
        self.db = db

    async def start_run(
        self,
        run_id: str,
        session_id: str,
        role: str,
        prompt: str,
        *,
        user_id: str = "default",
        tenant_id: str | None = None,
    ) -> None:
        tid = current_tenant_id(tenant_id)
        try:
            await self.db.execute(
                """INSERT INTO run_checkpoints
                   (run_id, session_id, role, tenant_id, user_id, prompt, hop_index,
                    status, messages_json, idempotency_keys_json, turn_json, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, 0, 'running', '[]', '{}', '{}', CURRENT_TIMESTAMP)
                   ON CONFLICT(run_id) DO UPDATE SET
                       status='running', error=NULL, updated_at=CURRENT_TIMESTAMP
                   WHERE run_checkpoints.tenant_id = excluded.tenant_id""",
                (run_id, session_id, role, tid, user_id or "default", (prompt or "")[:4000]),
            )
        except Exception as exc:  # noqa: BLE001 — checkpointing must not break turns
            log.warning("checkpoint_start_failed", run_id=run_id, error=str(exc))

    async def save_hop(
        self,
        run_id: str,
        hop_index: int,
        messages: list,
        idempotency_results: dict[str, dict],
        turn_summary: dict,
        *,
        status: str = "running",
        tenant_id: str | None = None,
    ) -> None:
        tid = current_tenant_id(tenant_id)
        try:
            msgs_raw = json.dumps(messages, ensure_ascii=False, default=str)
            if len(msgs_raw.encode("utf-8")) > MAX_CHECKPOINT_MESSAGES_BYTES:
                # Keep system message + most recent turns within cap.
                compact = (messages[:1] + messages[-8:]) if len(messages) > 9 else messages
                msgs_raw = json.dumps(compact, ensure_ascii=False, default=str)
            idem_raw = json.dumps(idempotency_results, ensure_ascii=False, default=str)
            turn_raw = json.dumps(turn_summary, ensure_ascii=False, default=str)
            await self.db.execute(
                """UPDATE run_checkpoints
                   SET hop_index=?, status=?, messages_json=?, idempotency_keys_json=?,
                       turn_json=?, updated_at=CURRENT_TIMESTAMP
                   WHERE run_id=? AND tenant_id=?""",
                (hop_index, status, msgs_raw, idem_raw, turn_raw, run_id, tid),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("checkpoint_save_failed", run_id=run_id, hop=hop_index, error=str(exc))

    async def mark_finished(
        self,
        run_id: str,
        status: str = "completed",
        error: str | None = None,
        *,
        tenant_id: str | None = None,
    ) -> None:
        tid = current_tenant_id(tenant_id)
        try:
            await self.db.execute(
                """UPDATE run_checkpoints
                   SET status=?, error=?, updated_at=CURRENT_TIMESTAMP
                   WHERE run_id=? AND tenant_id=?""",
                (status, (error or "")[:1000] if error else None, run_id, tid),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("checkpoint_finish_failed", run_id=run_id, error=str(exc))

    async def load(self, run_id: str, tenant_id: str | None = None) -> dict | None:
        tid = current_tenant_id(tenant_id)
        try:
            row = await self.db.fetchone(
                """SELECT run_id, session_id, role, tenant_id, user_id, prompt, hop_index,
                          status, messages_json, idempotency_keys_json, turn_json, error,
                          created_at, updated_at
                   FROM run_checkpoints WHERE run_id=? AND tenant_id=?""",
                (run_id, tid),
            )
        except Exception:  # noqa: BLE001
            return None
        if not row:
            return None
        return self._decode_row(row)

    async def list_runs(
        self,
        limit: int = 30,
        *,
        resumable_only: bool = False,
        tenant_id: str | None = None,
        user_id: str | None = None,
        strict_ownership: bool = False,
    ) -> list[dict]:
        tid = current_tenant_id(tenant_id)
        clauses = ["tenant_id=?"]
        params: list[object] = [tid]
        if resumable_only:
            clauses.append("status IN ('running', 'paused', 'aborted', 'failed')")
        if user_id is not None:
            if strict_ownership:
                clauses.append("user_id=?")
                params.append(user_id)
            else:
                clauses.append("(user_id=? OR user_id='default' OR user_id IS NULL)")
                params.append(user_id)
        where_sql = " AND ".join(clauses)
        params.append(limit)
        try:
            rows = await self.db.fetchall(
                f"""SELECT run_id, session_id, role, tenant_id, user_id, prompt, hop_index,
                           status, messages_json, idempotency_keys_json, turn_json, error,
                           created_at, updated_at
                    FROM run_checkpoints
                    WHERE {where_sql}
                    ORDER BY updated_at DESC LIMIT ?""",
                tuple(params),
            )
        except Exception:  # noqa: BLE001
            return []
        return [self._decode_row(r) for r in rows]

    @staticmethod
    def _decode_row(row: dict) -> dict:
        item = dict(row)
        for col, dest, default in (
            ("messages_json", "messages", []),
            ("idempotency_keys_json", "idempotency_results", {}),
            ("turn_json", "turn", {}),
        ):
            raw = item.pop(col, None)
            try:
                item[dest] = json.loads(raw) if raw else default
            except (json.JSONDecodeError, TypeError):
                item[dest] = default
        item["idempotency_count"] = len(item["idempotency_results"])
        return item
