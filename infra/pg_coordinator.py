"""Multi-worker coordination over PostgreSQL LISTEN/NOTIFY and advisory locks.

When running against SQLite (single-worker mode), every method is a safe no-op
so single-process deployments incur zero overhead. When running against
PostgreSQL with `--workers > 1`, workers coordinate:
  - `sse_event`: relays RUNTIME_EVENTS frames across workers
  - `approval_resolved`: resolves HITL ApprovalGate futures on peer workers
  - `question_resolved` / `question_resolved_session`: resolves QuestionGate futures
  - `runtime_control`: propagates kill-switch / pause / resume / abort signals
  - `kv_cache_invalidate`: clears stale `app_settings` caches across workers
  - `tools_reload`: reloads MCP / Custom HTTP Tool registries across workers
  - `conversation_control`: relays multi-agent interject / stop commands
  - `advisory_lock(name)`: serializes AutopilotScheduler, SandboxReaper, and resume ticks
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
_KEEPALIVE_SEC = 20.0
_RECONNECT_BASE_SEC = 1.0
_RECONNECT_MAX_SEC = 30.0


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
        self._on_reconnect: list[Callable[[], Any]] = []
        self._listen_conn: Any = None
        self._started = False
        self._stopping = False
        self._disconnected = asyncio.Event()
        self._supervisor_task: asyncio.Task | None = None
        self._bg_tasks: set[asyncio.Task] = set()
        self.is_postgres = bool(
            getattr(db, "is_postgres", False) or getattr(db, "_is_postgres", False)
        )

    @property
    def is_healthy(self) -> bool:
        if not self._started or self._listen_conn is None:
            return False
        closed_fn = getattr(self._listen_conn, "is_closed", None)
        if callable(closed_fn):
            try:
                return not bool(closed_fn())
            except Exception:  # noqa: BLE001
                return False
        return True

    def register_handler(self, kind: str, handler: Callable[[dict], None]) -> None:
        self._handlers.setdefault(kind, []).append(handler)

    def register_on_reconnect(self, callback: Callable[[], Any]) -> None:
        self._on_reconnect.append(callback)

    def _on_pg_notify(self, _conn: Any, _pid: int, _channel: str, payload: str) -> None:
        self.handle_notification(payload)

    def _on_conn_terminated(self, _conn: Any) -> None:
        self._started = False
        self._disconnected.set()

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

    async def _connect_listener(self) -> bool:
        url = getattr(self.db, "_url", "")
        if not url:
            return False
        try:
            import asyncpg  # type: ignore[import-not-found]
        except ImportError as exc:
            log.warning("pg_coord_asyncpg_missing", error=str(exc))
            return False
        try:
            conn = await asyncpg.connect(dsn=url)
            if hasattr(conn, "add_termination_listener"):
                conn.add_termination_listener(self._on_conn_terminated)
            await conn.add_listener(COORD_CHANNEL, self._on_pg_notify)
            self._listen_conn = conn
            self._started = True
            self._disconnected.clear()
            log.info("pg_coord_started", worker_id=self.worker_id, channel=COORD_CHANNEL)
            return True
        except Exception as exc:  # noqa: BLE001 — fail-soft startup/reconnect
            self._started = False
            self._listen_conn = None
            log.warning("pg_coord_start_failed", error=str(exc))
            return False

    async def _close_listener(self) -> None:
        conn = self._listen_conn
        self._listen_conn = None
        self._started = False
        if conn is None:
            return
        try:
            await conn.remove_listener(COORD_CHANNEL, self._on_pg_notify)
        except Exception:  # noqa: BLE001
            pass
        try:
            await conn.close()
        except Exception:  # noqa: BLE001
            pass

    async def _fire_reconnect_hooks(self) -> None:
        if hasattr(self.db, "invalidate_kv_cache"):
            self.db.invalidate_kv_cache(None)
        for cb in list(self._on_reconnect):
            try:
                res = cb()
                if asyncio.iscoroutine(res):
                    await res
            except Exception as exc:  # noqa: BLE001
                log.warning("pg_coord_reconnect_hook_failed", error=str(exc))

    async def _supervisor_loop(self) -> None:
        backoff = _RECONNECT_BASE_SEC
        while not self._stopping:
            if self.is_healthy:
                backoff = _RECONNECT_BASE_SEC
                try:
                    await asyncio.wait_for(self._disconnected.wait(), timeout=_KEEPALIVE_SEC)
                except asyncio.TimeoutError:
                    try:
                        await self._listen_conn.execute("SELECT 1")
                        continue
                    except Exception as exc:  # noqa: BLE001
                        log.warning("pg_coord_keepalive_failed", error=str(exc))
                await self._close_listener()
                if self._stopping:
                    break
            ok = await self._connect_listener()
            if ok:
                backoff = _RECONNECT_BASE_SEC
                await self._fire_reconnect_hooks()
            else:
                await asyncio.sleep(backoff)
                backoff = min(_RECONNECT_MAX_SEC, backoff * 2)

    async def start(self) -> None:
        """Open a dedicated LISTEN connection and supervise reconnects on PostgreSQL."""
        if not self.is_postgres or self._supervisor_task is not None:
            return
        self._stopping = False
        await self._connect_listener()
        self._supervisor_task = asyncio.create_task(self._supervisor_loop())
        self._supervisor_task.add_done_callback(lambda _t: None)

    async def stop(self) -> None:
        """Stop supervisor, cancel pending publish tasks, and close LISTEN connection."""
        self._stopping = True
        self._disconnected.set()
        if self._supervisor_task is not None:
            self._supervisor_task.cancel()
            try:
                await self._supervisor_task
            except BaseException:  # noqa: BLE001
                pass
            self._supervisor_task = None
        if self._bg_tasks:
            tasks = list(self._bg_tasks)
            for t in tasks:
                t.cancel()
            await asyncio.wait(tasks, timeout=2.0)
            self._bg_tasks.clear()
        await self._close_listener()

    async def publish(self, kind: str, payload: dict) -> bool:
        """Publish an envelope via `pg_notify` (or injected `notify_fn`)."""
        if not self.is_postgres and self._notify_fn is None:
            return False
        try:
            raw = json.dumps(
                {"worker_id": self.worker_id, "kind": kind, "payload": payload},
                separators=(",", ":"),
                ensure_ascii=False,
                default=str,
            )
            if len(raw.encode("utf-8")) > MAX_NOTIFY_BYTES:
                log.warning("pg_coord_payload_too_large", kind=kind, size=len(raw))
                return False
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

    def _on_bg_done(self, task: asyncio.Task) -> None:
        self._bg_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            log.warning("pg_coord_bg_publish_failed", error=str(exc))

    def publish_nowait(self, kind: str, payload: dict) -> None:
        """Schedule `publish()` with strong task tracking without blocking sync callers."""
        if not (self._started or self._notify_fn is not None or self.is_postgres):
            return
        if not self.is_postgres and self._notify_fn is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.publish(kind, payload))
        self._bg_tasks.add(task)
        task.add_done_callback(self._on_bg_done)

    @asynccontextmanager
    async def advisory_lock(self, name: str) -> AsyncIterator[bool]:
        """Acquire a non-blocking PostgreSQL advisory lock for background ticks."""
        if not self.is_postgres:
            yield True
            return
        key = advisory_lock_key(name)
        pool = await self.db.conn()
        acquired = False
        use_acquire = hasattr(pool, "acquire") and not type(pool).__module__.startswith(
            "unittest.mock"
        )
        if use_acquire:
            async with pool.acquire() as conn:
                try:
                    acquired = bool(await conn.fetchval("SELECT pg_try_advisory_lock($1)", key))
                    yield acquired
                finally:
                    if acquired:
                        try:
                            await conn.fetchval("SELECT pg_advisory_unlock($1)", key)
                        except Exception as exc:  # noqa: BLE001
                            log.warning("pg_advisory_unlock_failed", lock=name, error=str(exc))
        else:
            try:
                acquired = bool(await pool.fetchval("SELECT pg_try_advisory_lock($1)", key))
                yield acquired
            finally:
                if acquired:
                    try:
                        await pool.fetchval("SELECT pg_advisory_unlock($1)", key)
                    except Exception:  # noqa: BLE001
                        pass
