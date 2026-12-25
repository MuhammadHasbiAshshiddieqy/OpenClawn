"""Event-Driven Runtime (TODO.md § Prioritas 4) — event bus in-process murni
Python (`asyncio.Queue` + callback registry), TANPA broker eksternal.

Menjawab "agent jadi producer/consumer event, bukan saling panggil langsung"
(TREND.md) untuk komunikasi antar-role di `core/conversation.py`. Versi ini
SENGAJA single-proses/in-memory — jalur upgrade opsional ke NATS atau
PostgreSQL LISTEN/NOTIFY untuk deployment yang butuh skala lintas-proses
dicatat sebagai evaluasi terpisah di TODO.md, bukan dikerjakan di sini
(prinsip token-first §1.4: jangan bangun kompleksitas yang belum dibutuhkan
pilot nyata).

Extractable (CLAUDE.md §1.6): tanpa dependency ke web/DB/config — modul
generik yang bisa dipakai ulang di luar OpenCLAWN.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from infra.logging import log

Handler = Callable[[Any], Awaitable[None]]


@dataclass
class Event:
    """Satu event yang tersimpan di `EventBus.events` untuk replay/audit —
    terpisah dari mekanisme subscribe/callback langsung di bawah."""

    topic: str
    payload: Any


class EventBus:
    """Publish/subscribe in-process. `publish()` memanggil SEMUA handler yang
    subscribe ke topic itu (fail-safe: satu handler gagal tidak menghentikan
    yang lain atau membuat publish() melempar), LALU menaruh event ke
    `self.events` (asyncio.Queue) untuk siapa pun yang mau replay/audit
    seluruh riwayat event tanpa perlu subscribe di awal.
    """

    def __init__(self) -> None:
        self._subscribers: dict[str, list[Handler]] = {}
        self.events: asyncio.Queue[Event] = asyncio.Queue()

    def subscribe(self, topic: str, handler: Handler) -> None:
        self._subscribers.setdefault(topic, []).append(handler)

    def unsubscribe(self, topic: str, handler: Handler) -> None:
        handlers = self._subscribers.get(topic)
        if handlers and handler in handlers:
            handlers.remove(handler)

    async def publish(self, topic: str, payload: Any) -> None:
        for handler in list(self._subscribers.get(topic, [])):
            try:
                await handler(payload)
            except Exception as exc:  # noqa: BLE001 — satu handler gagal, jangan jatuhkan yang lain
                log.error("event_bus_handler_failed", topic=topic, error=str(exc))
        await self.events.put(Event(topic=topic, payload=payload))


class StreamLimitExceeded(Exception):
    """Raised when SSE stream connection caps are reached."""


class RuntimeEventBroker:
    """Tenant-isolated non-blocking pub/sub broker feeding GET /events/stream SSE."""

    MAX_STREAMS_PER_USER = 5
    MAX_STREAMS_PER_TENANT = 50
    MAX_STREAMS_GLOBAL = 200

    def __init__(self, max_queue_size: int = 64) -> None:
        self._max_queue_size = max_queue_size
        self._streams: dict[str, set[asyncio.Queue[dict]]] = {}
        self._meta: dict[asyncio.Queue[dict], tuple[str, str, bool]] = {}
        self._remote_publisher: Callable[[str, dict, str], None] | None = None

    def set_remote_publisher(self, publisher: Callable[[str, dict, str], None] | None) -> None:
        self._remote_publisher = publisher

    def subscribe_stream(
        self,
        tenant_id: str = "default",
        *,
        user_id: str = "default",
        is_admin: bool = True,
    ) -> asyncio.Queue[dict]:
        tid = (tenant_id or "default").strip() or "default"
        uid = (user_id or "default").strip() or "default"
        total = sum(len(b) for b in self._streams.values())
        if total >= self.MAX_STREAMS_GLOBAL:
            raise StreamLimitExceeded("global SSE stream cap reached")
        bucket = self._streams.get(tid, set())
        if len(bucket) >= self.MAX_STREAMS_PER_TENANT:
            raise StreamLimitExceeded("tenant SSE stream cap reached")
        user_count = sum(1 for q in bucket if self._meta.get(q, ("", "", True))[1] == uid)
        if user_count >= self.MAX_STREAMS_PER_USER:
            raise StreamLimitExceeded("user SSE stream cap reached")
        q: asyncio.Queue[dict] = asyncio.Queue(maxsize=self._max_queue_size)
        self._streams.setdefault(tid, set()).add(q)
        self._meta[q] = (tid, uid, bool(is_admin))
        return q

    def unsubscribe_stream(self, tenant_id: str, q: asyncio.Queue[dict]) -> None:
        tid = (tenant_id or "default").strip() or "default"
        self._meta.pop(q, None)
        bucket = self._streams.get(tid)
        if bucket:
            bucket.discard(q)
            if not bucket:
                self._streams.pop(tid, None)

    def publish_local_nowait(
        self, topic: str, payload: dict, *, tenant_id: str = "default"
    ) -> None:
        """Broadcast non-blockingly to local in-process SSE queues only (no remote echo)."""
        event = {"topic": topic, "payload": payload}
        owner_uid = payload.get("owner_user_id") if isinstance(payload, dict) else None
        if tenant_id == "*":
            targets = [q for bucket in list(self._streams.values()) for q in list(bucket)]
        else:
            tid = (tenant_id or "default").strip() or "default"
            targets = list(self._streams.get(tid, ()))
        for q in targets:
            if owner_uid is not None:
                _t, sub_uid, sub_is_admin = self._meta.get(q, ("", "", True))
                if not sub_is_admin and sub_uid != str(owner_uid):
                    continue
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def publish_nowait(self, topic: str, payload: dict, *, tenant_id: str = "default") -> None:
        """Broadcast non-blockingly locally and relay to remote coordinator if configured."""
        self.publish_local_nowait(topic, payload, tenant_id=tenant_id)
        if self._remote_publisher is not None:
            try:
                self._remote_publisher(topic, payload, tenant_id)
            except Exception as exc:  # noqa: BLE001 — fail-soft relay
                log.warning("runtime_event_remote_publish_failed", topic=topic, error=str(exc))


RUNTIME_EVENTS = RuntimeEventBroker()
