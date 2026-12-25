"""Bounded async background job runner (202 Accepted) with tenant isolation."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from core.event_bus import RUNTIME_EVENTS
from infra.logging import log
from infra.tenant import CURRENT_TENANT_ID


def wants_async_request(request: Any, payload: Any = None, *, default: bool = False) -> bool:
    """Detect whether an HTTP caller requested asynchronous (`202 Accepted`) execution."""
    q_async = str(request.query_params.get("async") or "").strip().lower()
    if q_async in ("1", "true", "yes", "on"):
        return True
    if q_async in ("0", "false", "no", "off"):
        return False
    prefer = str(request.headers.get("prefer") or "").lower()
    if "respond-async" in prefer:
        return True
    if isinstance(payload, dict) and isinstance(payload.get("async"), bool):
        return payload["async"]
    return bool(default)


@dataclass
class BackgroundJob:
    job_id: str
    kind: str
    tenant_id: str
    owner_user_id: str | None
    status: str = "queued"  # queued | running | completed | failed
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    result: Any = None
    error: str | None = None
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "tenant_id": self.tenant_id,
            "owner_user_id": self.owner_user_id,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "result": self.result,
            "error": self.error,
            "meta": dict(self.meta),
        }


class BackgroundTaskRunner:
    """Executes async jobs behind a bounded `asyncio.Semaphore` with live SSE notifications."""

    def __init__(self, max_concurrency: int = 8, max_history: int = 200) -> None:
        self.max_concurrency = max(1, int(max_concurrency))
        self.max_history = max(10, int(max_history))
        self._semaphore = asyncio.Semaphore(self.max_concurrency)
        self._jobs: dict[str, BackgroundJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def _publish(self, job: BackgroundJob) -> None:
        payload = {
            "job_id": job.job_id,
            "kind": job.kind,
            "status": job.status,
            "error": job.error,
        }
        if job.owner_user_id is not None:
            payload["owner_user_id"] = job.owner_user_id
        RUNTIME_EVENTS.publish_nowait("bg_task_changed", payload, tenant_id=job.tenant_id)

    def _prune(self) -> None:
        if len(self._jobs) <= self.max_history:
            return
        terminal = sorted(
            (j for j in self._jobs.values() if j.status in ("completed", "failed")),
            key=lambda j: j.finished_at or j.created_at,
        )
        excess = len(self._jobs) - self.max_history
        for old in terminal[:excess]:
            self._jobs.pop(old.job_id, None)

    def submit(
        self,
        kind: str,
        coro_factory: Callable[[], Awaitable[Any]],
        *,
        tenant_id: str = "default",
        owner_user_id: str | None = None,
        meta: dict | None = None,
    ) -> dict:
        """Schedule a job immediately and return its queued descriptor dict."""
        job_id = f"job-{uuid.uuid4().hex[:16]}"
        job = BackgroundJob(
            job_id=job_id,
            kind=kind,
            tenant_id=(tenant_id or "default").strip() or "default",
            owner_user_id=owner_user_id,
            meta=dict(meta or {}),
        )
        self._jobs[job_id] = job
        self._prune()
        self._publish(job)

        async def _runner() -> None:
            async with self._semaphore:
                job.status = "running"
                job.started_at = time.time()
                self._publish(job)
                tok = CURRENT_TENANT_ID.set(job.tenant_id)
                try:
                    job.result = await coro_factory()
                    job.status = "completed"
                except asyncio.CancelledError:
                    job.status = "failed"
                    job.error = "cancelled"
                    raise
                except Exception as exc:  # noqa: BLE001 — isolate background job failures
                    job.status = "failed"
                    job.error = str(exc)[:500]
                    log.error("bg_job_failed", job_id=job_id, kind=kind, error=job.error)
                finally:
                    CURRENT_TENANT_ID.reset(tok)
                    job.finished_at = time.time()
                    self._tasks.pop(job_id, None)
                    self._publish(job)

        task = asyncio.create_task(_runner())
        self._tasks[job_id] = task
        return job.to_dict()

    def get(self, job_id: str, *, tenant_id: str = "default") -> dict | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        tid = (tenant_id or "default").strip() or "default"
        if job.tenant_id != tid:
            return None
        return job.to_dict()

    def list_jobs(
        self,
        *,
        tenant_id: str = "default",
        owner_user_id: str | None = None,
        strict_ownership: bool = False,
        limit: int = 50,
    ) -> list[dict]:
        tid = (tenant_id or "default").strip() or "default"
        out: list[BackgroundJob] = []
        for job in sorted(self._jobs.values(), key=lambda j: j.created_at, reverse=True):
            if job.tenant_id != tid:
                continue
            if owner_user_id is not None:
                if strict_ownership and job.owner_user_id != owner_user_id:
                    continue
                if (
                    not strict_ownership
                    and job.owner_user_id is not None
                    and job.owner_user_id != owner_user_id
                ):
                    continue
            out.append(job)
            if len(out) >= limit:
                break
        return [j.to_dict() for j in out]

    async def shutdown(self, timeout: float = 10.0) -> None:
        tasks = list(self._tasks.values())
        if not tasks:
            return
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks, timeout=timeout)
        self._tasks.clear()
