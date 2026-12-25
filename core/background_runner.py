"""Bounded async background job runner (202 Accepted) with DB persistence & tenant isolation."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from core.event_bus import RUNTIME_EVENTS
from infra.logging import log
from infra.tenant import CURRENT_TENANT_ID

MAX_RESULT_JSON_BYTES = 16 * 1024


class BackgroundQueueFull(Exception):
    """Raised when queued + active background jobs hit `max_queued`."""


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


def _bound_result_json(result: Any) -> str | None:
    if result is None:
        return None
    try:
        raw = json.dumps(result, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        raw = json.dumps({"summary": str(result)[:500]}, ensure_ascii=False)
    if len(raw.encode("utf-8")) > MAX_RESULT_JSON_BYTES:
        return json.dumps({"truncated": True, "preview": raw[:2000]}, ensure_ascii=False)
    return raw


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
    """Executes async jobs behind a bounded `asyncio.Semaphore` with optional DB persistence."""

    def __init__(
        self,
        max_concurrency: int = 8,
        max_history: int = 200,
        max_queued: int = 100,
        db: Any = None,
    ) -> None:
        self.max_concurrency = max(1, int(max_concurrency))
        self.max_history = max(10, int(max_history))
        self.max_queued = max(1, int(max_queued))
        self._db = db
        self._semaphore = asyncio.Semaphore(self.max_concurrency)
        self._jobs: dict[str, BackgroundJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._persist_tasks: set[asyncio.Task] = set()

    def set_db(self, db: Any) -> None:
        self._db = db

    def _publish(self, job: BackgroundJob) -> None:
        payload = {
            "job_id": job.job_id,
            "kind": job.kind,
            "status": job.status,
            "error": "execution_failed" if (job.kind == "webhook" and job.error) else job.error,
            # Unowned jobs (webhook / shared-token A2A / eval) are admin-only on SSE.
            "owner_user_id": job.owner_user_id if job.owner_user_id is not None else "__admin__",
        }
        RUNTIME_EVENTS.publish_nowait("bg_task_changed", payload, tenant_id=job.tenant_id)

    def _schedule_persist(self, job: BackgroundJob) -> None:
        if self._db is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self._persist_job(job))
        self._persist_tasks.add(task)
        task.add_done_callback(self._persist_tasks.discard)

    async def _persist_job(self, job: BackgroundJob) -> None:
        if self._db is None:
            return
        try:
            res_json = _bound_result_json(job.result)
            meta_json = json.dumps(job.meta, ensure_ascii=False, default=str)[:4000]
            await self._db.execute(
                """INSERT INTO background_jobs
                       (job_id, kind, tenant_id, owner_user_id, status,
                        created_at, started_at, finished_at, result_json, error, meta_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(job_id) DO UPDATE SET
                       status=excluded.status,
                       started_at=excluded.started_at,
                       finished_at=excluded.finished_at,
                       result_json=excluded.result_json,
                       error=excluded.error""",
                (
                    job.job_id,
                    job.kind,
                    job.tenant_id,
                    job.owner_user_id,
                    job.status,
                    job.created_at,
                    job.started_at,
                    job.finished_at,
                    res_json,
                    job.error,
                    meta_json,
                ),
            )
        except Exception as exc:  # noqa: BLE001 — fail-soft persistence
            log.debug("bg_job_persist_failed", job_id=job.job_id, error=str(exc))

    def _prune(self, tenant_id: str | None = None) -> None:
        if tenant_id is not None:
            terminal = sorted(
                (
                    j
                    for j in self._jobs.values()
                    if j.tenant_id == tenant_id and j.status in ("completed", "failed")
                ),
                key=lambda j: j.finished_at or j.created_at,
            )
            excess = len(terminal) - self.max_history
            for old in terminal[: max(0, excess)]:
                self._jobs.pop(old.job_id, None)
            return
        tenants = {j.tenant_id for j in self._jobs.values()}
        for tid in tenants:
            self._prune(tid)

    def submit(
        self,
        kind: str,
        coro_factory: Callable[[], Awaitable[Any]],
        *,
        tenant_id: str = "default",
        owner_user_id: str | None = None,
        meta: dict | None = None,
        on_cancel: Callable[[], Awaitable[None]] | None = None,
    ) -> dict:
        """Schedule a job immediately and return its queued descriptor dict."""
        if len(self._tasks) >= self.max_queued:
            raise BackgroundQueueFull(f"background job queue full ({self.max_queued})")
        job_id = f"job-{uuid.uuid4().hex[:16]}"
        tid = (tenant_id or "default").strip() or "default"
        job = BackgroundJob(
            job_id=job_id,
            kind=kind,
            tenant_id=tid,
            owner_user_id=owner_user_id,
            meta=dict(meta or {}),
        )
        self._jobs[job_id] = job
        self._prune(tid)
        self._publish(job)
        self._schedule_persist(job)

        async def _runner() -> None:
            started_body = False
            try:
                async with self._semaphore:
                    started_body = True
                    job.status = "running"
                    job.started_at = time.time()
                    self._publish(job)
                    self._schedule_persist(job)
                    tok = CURRENT_TENANT_ID.set(job.tenant_id)
                    try:
                        job.result = await coro_factory()
                        job.status = "completed"
                    except asyncio.CancelledError:
                        job.status = "failed"
                        job.error = "cancelled"
                        if on_cancel is not None:
                            try:
                                await asyncio.shield(on_cancel())
                            except Exception:  # noqa: BLE001
                                pass
                        raise
                    except Exception as exc:  # noqa: BLE001 — isolate background job failures
                        job.status = "failed"
                        job.error = str(exc)[:500]
                        log.error("bg_job_failed", job_id=job_id, kind=kind, error=job.error)
                    finally:
                        CURRENT_TENANT_ID.reset(tok)
            except asyncio.CancelledError:
                if not started_body:
                    job.status = "failed"
                    job.error = "cancelled"
                    if on_cancel is not None:
                        try:
                            await asyncio.shield(on_cancel())
                        except Exception:  # noqa: BLE001
                            pass
                raise
            finally:
                job.finished_at = time.time()
                self._tasks.pop(job_id, None)
                self._prune(job.tenant_id)
                self._publish(job)
                self._schedule_persist(job)

        task = asyncio.create_task(_runner())
        self._tasks[job_id] = task
        return job.to_dict()

    @staticmethod
    def _row_to_dict(row: dict) -> dict:
        result = None
        if row.get("result_json"):
            try:
                result = json.loads(row["result_json"])
            except (TypeError, json.JSONDecodeError):
                result = None
        meta = {}
        if row.get("meta_json"):
            try:
                parsed_meta = json.loads(row["meta_json"])
                if isinstance(parsed_meta, dict):
                    meta = parsed_meta
            except (TypeError, json.JSONDecodeError):
                meta = {}
        return {
            "job_id": row["job_id"],
            "kind": row["kind"],
            "tenant_id": row.get("tenant_id") or "default",
            "owner_user_id": row.get("owner_user_id"),
            "status": row["status"],
            "created_at": row.get("created_at"),
            "started_at": row.get("started_at"),
            "finished_at": row.get("finished_at"),
            "result": result,
            "error": row.get("error"),
            "meta": meta,
        }

    def get(self, job_id: str, *, tenant_id: str = "default") -> dict | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        tid = (tenant_id or "default").strip() or "default"
        if job.tenant_id != tid:
            return None
        return job.to_dict()

    async def get_async(self, job_id: str, *, tenant_id: str = "default") -> dict | None:
        """Fetch job from local memory, falling back to `background_jobs` DB for peer workers."""
        local = self.get(job_id, tenant_id=tenant_id)
        if local is not None:
            return local
        if self._db is None:
            return None
        tid = (tenant_id or "default").strip() or "default"
        try:
            row = await self._db.fetchone(
                "SELECT * FROM background_jobs WHERE job_id=? AND tenant_id=?",
                (job_id, tid),
            )
            return self._row_to_dict(row) if row is not None else None
        except Exception:  # noqa: BLE001
            return None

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
                if job.owner_user_id != owner_user_id:
                    continue
            out.append(job)
            if len(out) >= limit:
                break
        return [j.to_dict() for j in out]

    async def list_jobs_async(
        self,
        *,
        tenant_id: str = "default",
        owner_user_id: str | None = None,
        strict_ownership: bool = False,
        limit: int = 50,
    ) -> list[dict]:
        """List jobs across local memory + `background_jobs` DB table (tenant/owner isolated)."""
        tid = (tenant_id or "default").strip() or "default"
        merged: dict[str, dict] = {
            j["job_id"]: j
            for j in self.list_jobs(
                tenant_id=tid,
                owner_user_id=owner_user_id,
                strict_ownership=strict_ownership,
                limit=limit,
            )
        }
        if self._db is not None:
            try:
                if owner_user_id is None:
                    rows = await self._db.fetchall(
                        "SELECT * FROM background_jobs WHERE tenant_id=? "
                        "ORDER BY created_at DESC LIMIT ?",
                        (tid, limit),
                    )
                else:
                    rows = await self._db.fetchall(
                        "SELECT * FROM background_jobs WHERE tenant_id=? AND owner_user_id=? "
                        "ORDER BY created_at DESC LIMIT ?",
                        (tid, owner_user_id, limit),
                    )
                for row in rows:
                    merged.setdefault(row["job_id"], self._row_to_dict(row))
            except Exception:  # noqa: BLE001
                pass
        return sorted(merged.values(), key=lambda j: j.get("created_at") or 0, reverse=True)[:limit]

    async def shutdown(self, timeout: float = 10.0) -> None:
        tasks = list(self._tasks.values())
        if tasks:
            for task in tasks:
                task.cancel()
            await asyncio.wait(tasks, timeout=timeout)
            self._tasks.clear()
        ptasks = list(self._persist_tasks)
        if ptasks:
            await asyncio.wait(ptasks, timeout=2.0)
            self._persist_tasks.clear()
