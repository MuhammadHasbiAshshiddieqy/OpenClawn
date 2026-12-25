"""Multi-worker coordination over PostgreSQL LISTEN/NOTIFY and advisory locks.

When running against SQLite (single-worker mode), every method is a safe no-op
so single-process deployments incur zero overhead. When running against
PostgreSQL with `--workers > 1`, workers coordinate:
  - `sse_event`: relays RUNTIME_EVENTS frames across workers
  - `approval_resolved`: resolves HITL ApprovalGate futures on peer workers
  - `question_resolved`: resolves QuestionGate futures on peer workers
  - `runtime_control`: propagates kill-switch / pause / resume / abort signals
  - `kv_cache_invalidate`: clears stale `app_settings` caches across workers
  - `advisory_lock(name)`: serializes AutopilotScheduler and SandboxReaper ticks
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import struct
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from infra.logging import log

COORD_CHANNEL = "openclawn_coord"
MAX_NOTIFY_BYTES = 7500


def advisory_lock_key(name: str) -> int:
    """Deterministic signed 64-bit integer key for PostgreSQL advisory locks."""
    digest = hashlib.sha256((name or "openclawn").encode("utf-8")).digest()[:8]
    return struct.unpack(">q", digest)[0]


class PostgresCoordinator:
    """Cross-worker pub/sub & advisory lock helper backed by PostgreSQL."""

    def __init__(
        self,
        db: Any,
        *,
        worker_id: str | None = None,
        notify_fn: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.db = db
        self.worker_id = worker_id or f"w-{uuid.uuid4().hex[:12]}"
        self._notify_fn = notify_fn
        self._handlers: dict[str, list[Callable[[dict], None]]] = {}
        self._listen_conn: Any = None
        self._started = False
        self.is_postgres = bool(
            getattr(db, "is_postgres", False) or getattr(db, "_is_postgres", False)
        )

    def register_handler(self, kind: str, handler: Callable[[dict], None]) -> None:
        self._handlers.setdefault(kind, []).append(handler)

    def _on_pg_notify(self, _conn: Any, _pid: int, _channel: str, payload: str) -> None:
        self.handle_notification(payload)

    def handle_notification(self, raw_payload: str) -> None:
        """Decode incoming NOTIFY JSON payload and dispatch to handlers (no self-echo)."""
        try:
            envelope = json.loads(raw_payload)
        except (TypeError, json.JSONDecodeError):
            log.debug("pg_coord_invalid_payload")
            return
        if not isinstance(envelope, dict):
            return
        if envelope.get("worker_id") == self.worker_id:
            return
        kind = str(envelope.get("kind") or "")
        payload = envelope.get("payload")
        if not kind or not isinstance(payload, dict):
            return
        for handler in list(self._handlers.get(kind, ())):
            try:
                handler(payload)
            except Exception as exc:  # noqa: BLE001 — fail-soft handler boundary
                log.warning("pg_coord_handler_failed", kind=kind, error=str(exc))

    async def start(self) -> None:
        """Open a dedicated LISTEN connection when running on PostgreSQL."""
        if self._started or not self.is_postgres:
            return
        url = getattr(self.db, "_url", "")
        if not url:
            return
        try:
            import asyncpg  # type: ignore[import-not-found]
        except ImportError as exc:
            log.warning("pg_coord_asyncpg_missing", error=str(exc))
            return
        try:
            conn = await asyncpg.connect(dsn=url)
            await conn.add_listener(COORD_CHANNEL, self._on_pg_notify)
            self._listen_conn = conn
            self._started = True
            log.info("pg_coord_started", worker_id=self.worker_id, channel=COORD_CHANNEL)
        except Exception as exc:  # noqa: BLE001 — fail-soft startup
            log.warning("pg_coord_start_failed", error=str(exc))

    async def stop(self) -> None:
        """Detach listener and close dedicated LISTEN connection."""
        conn = self._listen_conn
        self._listen_conn = None
        self._started = False
        if conn is None:
            return
        try:
            await conn.remove_listener(COORD_CHANNEL, self._on_pg_notify)
        except Exception:  # noqa: BLE001 — best-effort cleanup
            pass
        try:
            await conn.close()
        except Exception:  # noqa: BLE001 — best-effort cleanup
            pass

    async def publish(self, kind: str, payload: dict) -> bool:
        """Publish an envelope via `pg_notify` (or injected `notify_fn`)."""
        if not self.is_postgres and self._notify_fn is None:
            return False
        raw = json.dumps(
            {"worker_id": self.worker_id, "kind": kind, "payload": payload},
            separators=(",", ":"),
            ensure_ascii=False,
        )
        if len(raw.encode("utf-8")) > MAX_NOTIFY_BYTES:
            log.warning("pg_coord_payload_too_large", kind=kind, size=len(raw))
            return False
        try:
            if self._notify_fn is not None:
                res = self._notify_fn(COORD_CHANNEL, raw)
                if asyncio.iscoroutine(res):
                    await res
                return True
            pool = await self.db.conn()
            await pool.execute("SELECT pg_notify($1, $2)", COORD_CHANNEL, raw)
            return True
        except Exception as exc:  # noqa: BLE001 — fail-soft notify
            log.warning("pg_coord_publish_failed", kind=kind, error=str(exc))
            return False

    def publish_nowait(self, kind: str, payload: dict) -> None:
        """Schedule `publish()` asynchronously without blocking sync callers."""
        if not (self._started or self._notify_fn is not None):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(self.publish(kind, payload))

    @asynccontextmanager
    async def advisory_lock(self, name: str) -> AsyncIterator[bool]:
        """Acquire a non-blocking PostgreSQL advisory lock for background ticks.

        Yields `True` immediately on non-PostgreSQL backends. On PostgreSQL, acquires
        a dedicated connection from the pool so lock/unlock always share the same session.
        """
        if not self.is_postgres:
            yield True
            return
        key = advisory_lock_key(name)
        pool = await self.db.conn()
        acquired = False
        if hasattr(pool, "acquire"):
            async with pool.acquire() as conn:
                try:
                    acquired = bool(await conn.fetchval("SELECT pg_try_advisory_lock($1)", key))
                    yield acquired
                finally:
                    if acquired:
                        try:
                            await conn.fetchval("SELECT pg_advisory_unlock($1)", key)
                        except Exception as exc:  # noqa: BLE001 — best-effort unlock
                            log.warning("pg_advisory_unlock_failed", lock=name, error=str(exc))
        else:
            # Mock-pool fallback (unit tests without acquire context manager)
            try:
                acquired = bool(await pool.fetchval("SELECT pg_try_advisory_lock($1)", key))
                yield acquired
            finally:
                if acquired:
                    try:
                        await pool.fetchval("SELECT pg_advisory_unlock($1)", key)
                    except Exception:  # noqa: BLE001
                        pass
