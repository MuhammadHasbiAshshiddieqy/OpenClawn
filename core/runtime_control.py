"""Global Kill-Switch & cooperative run Pause/Resume/Abort control plane (Q2 2027)."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from core.event_bus import RUNTIME_EVENTS
from core.notifications import dispatch_event_background
from infra.database import DatabaseManager
from infra.logging import log

KILL_SWITCH_SETTING_KEY = "runtime_kill_switch"


@dataclass
class ActiveRun:
    run_id: str
    session_id: str
    role: str
    user_id: str
    tenant_id: str
    started_at: float = field(default_factory=time.time)
    tokens_in: int = 0
    tokens_out: int = 0
    status: str = "running"  # running | paused | aborted
    abort_event: asyncio.Event = field(default_factory=asyncio.Event)
    pause_event: asyncio.Event = field(default_factory=asyncio.Event)

    def __post_init__(self) -> None:
        # Set = running (not paused). Clear = paused.
        self.pause_event.set()

    def to_dict(self) -> dict:
        elapsed = max(0.0, time.time() - self.started_at)
        total_tok = self.tokens_in + self.tokens_out
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "role": self.role,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "status": self.status,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "total_tokens": total_tok,
            "elapsed_sec": round(elapsed, 1),
            "tokens_per_sec": round(total_tok / elapsed, 1) if elapsed > 0.2 else 0.0,
        }


class RuntimeControl:
    """In-process live run registry backed by persistent kill-switch in `app_settings`."""

    def __init__(self) -> None:
        self._kill_switch: bool = False
        self._runs: dict[str, ActiveRun] = {}
        self._coordinator = None

    def set_coordinator(self, coord) -> None:
        self._coordinator = coord

    def apply_remote_event(self, payload: dict, db: DatabaseManager | None = None) -> None:
        """Apply a cross-worker control event locally without re-broadcasting."""
        action = str(payload.get("action") or "")
        if action == "kill_switch":
            active = bool(payload.get("active"))
            self._kill_switch = active
            if db is not None:
                cache = getattr(db, "_kv_cache", None)
                if cache is not None:
                    cache[KILL_SWITCH_SETTING_KEY] = "1" if active else "0"
            if active:
                for run in list(self._runs.values()):
                    if run.status != "aborted":
                        run.status = "aborted"
                        run.abort_event.set()
                        run.pause_event.set()
            RUNTIME_EVENTS.publish_local_nowait(
                "kill_switch_changed", {"active": active}, tenant_id="*"
            )
        elif action in ("pause", "resume", "abort"):
            run_id = str(payload.get("run_id") or "")
            tenant_id = payload.get("tenant_id")
            if run_id:
                self._apply_run_action_local(action, run_id, tenant_id=tenant_id)

    def _apply_run_action_local(
        self, action: str, run_id: str, *, tenant_id: str | None = None
    ) -> bool:
        run = self._runs.get(run_id)
        if run is None:
            return False
        if tenant_id is not None and run.tenant_id != tenant_id:
            return False
        if action == "pause":
            if run.status == "aborted":
                return False
            run.status = "paused"
            run.pause_event.clear()
            status = "paused"
        elif action == "resume":
            if run.status == "aborted":
                return False
            run.status = "running"
            run.pause_event.set()
            status = "running"
        else:
            run.status = "aborted"
            run.abort_event.set()
            run.pause_event.set()
            status = "aborted"
        RUNTIME_EVENTS.publish_nowait(
            "run_changed",
            {
                "run_id": run_id,
                "role": run.role,
                "status": status,
                "owner_user_id": run.user_id,
            },
            tenant_id=run.tenant_id,
        )
        return True

    def reset(self) -> None:
        """Reset in-memory state (used by test teardown)."""
        self._kill_switch = False
        self._runs.clear()

    async def is_kill_switch_active(self, db: DatabaseManager | None = None) -> bool:
        if db is not None:
            if hasattr(db, "kv_cache_get"):
                hit, cached = db.kv_cache_get(KILL_SWITCH_SETTING_KEY)
                if hit:
                    if cached is not None:
                        self._kill_switch = str(cached or "") == "1"
                    return self._kill_switch
            try:
                row = await db.fetchone(
                    "SELECT value FROM app_settings WHERE key=?",
                    (KILL_SWITCH_SETTING_KEY,),
                )
                val = row.get("value") if row is not None else None
                if hasattr(db, "kv_cache_set"):
                    db.kv_cache_set(KILL_SWITCH_SETTING_KEY, val)
                if val is not None:
                    self._kill_switch = str(val or "") == "1"
            except Exception as exc:  # noqa: BLE001 — fall back to in-memory flag
                log.debug("kill_switch_db_read_fallback", error=str(exc))
        return self._kill_switch

    async def set_kill_switch(self, db: DatabaseManager | None, active: bool) -> dict:
        self._kill_switch = bool(active)
        if db is not None:
            await db.execute(
                """INSERT INTO app_settings (key, value, updated_at)
                   VALUES (?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(key) DO UPDATE SET
                       value=excluded.value, updated_at=CURRENT_TIMESTAMP""",
                (KILL_SWITCH_SETTING_KEY, "1" if active else "0"),
            )
            cache = getattr(db, "_kv_cache", None)
            if cache is not None:
                cache[KILL_SWITCH_SETTING_KEY] = "1" if active else "0"
        aborted = 0
        if active:
            for run in list(self._runs.values()):
                if run.status != "aborted":
                    run.status = "aborted"
                    run.abort_event.set()
                    run.pause_event.set()
                    aborted += 1
        log.warning("runtime_kill_switch_changed", active=self._kill_switch, aborted_runs=aborted)
        if self._coordinator is not None:
            # Relay kill_switch_changed once via runtime_control (no duplicate sse_event)
            RUNTIME_EVENTS.publish_local_nowait(
                "kill_switch_changed",
                {"active": self._kill_switch},
                tenant_id="*",
            )
            self._coordinator.publish_nowait(
                "runtime_control",
                {"action": "kill_switch", "active": self._kill_switch},
            )
        else:
            RUNTIME_EVENTS.publish_nowait(
                "kill_switch_changed",
                {"active": self._kill_switch},
                tenant_id="*",
            )
        if db is not None:
            dispatch_event_background(
                db,
                "kill_switch",
                f"Global kill-switch {'ACTIVATED' if self._kill_switch else 'CLEARED'}",
                f"aborted_runs={aborted}",
                {"active": self._kill_switch, "aborted_runs": aborted},
                tenant_id="default",
            )
        return {"kill_switch": self._kill_switch, "aborted_runs": aborted}

    def register_run(
        self,
        run_id: str,
        session_id: str,
        role: str,
        *,
        user_id: str = "default",
        tenant_id: str = "default",
    ) -> ActiveRun:
        run = ActiveRun(
            run_id=run_id,
            session_id=session_id,
            role=role,
            user_id=user_id,
            tenant_id=tenant_id,
        )
        self._runs[run_id] = run
        RUNTIME_EVENTS.publish_nowait(
            "run_changed",
            {
                "run_id": run_id,
                "role": role,
                "status": run.status,
                "owner_user_id": user_id,
            },
            tenant_id=tenant_id,
        )
        return run

    def unregister_run(self, run_id: str) -> None:
        run = self._runs.pop(run_id, None)
        if run is not None:
            RUNTIME_EVENTS.publish_nowait(
                "run_changed",
                {
                    "run_id": run_id,
                    "role": run.role,
                    "status": "done",
                    "owner_user_id": run.user_id,
                },
                tenant_id=run.tenant_id,
            )

    def update_tokens(self, run_id: str, tokens_in: int, tokens_out: int) -> None:
        run = self._runs.get(run_id)
        if run is not None:
            run.tokens_in = tokens_in
            run.tokens_out = tokens_out

    def pause_run(self, run_id: str, *, tenant_id: str | None = None) -> bool:
        changed = self._apply_run_action_local("pause", run_id, tenant_id=tenant_id)
        if self._coordinator is not None:
            self._coordinator.publish_nowait(
                "runtime_control", {"action": "pause", "run_id": run_id, "tenant_id": tenant_id}
            )
        return changed

    def resume_run(self, run_id: str, *, tenant_id: str | None = None) -> bool:
        changed = self._apply_run_action_local("resume", run_id, tenant_id=tenant_id)
        if self._coordinator is not None:
            self._coordinator.publish_nowait(
                "runtime_control", {"action": "resume", "run_id": run_id, "tenant_id": tenant_id}
            )
        return changed

    def abort_run(self, run_id: str, *, tenant_id: str | None = None) -> bool:
        changed = self._apply_run_action_local("abort", run_id, tenant_id=tenant_id)
        if self._coordinator is not None:
            self._coordinator.publish_nowait(
                "runtime_control", {"action": "abort", "run_id": run_id, "tenant_id": tenant_id}
            )
        return changed

    def list_active_runs(
        self, tenant_id: str | None = None, *, user_id: str | None = None
    ) -> list[dict]:
        return [
            r.to_dict()
            for r in self._runs.values()
            if (tenant_id is None or r.tenant_id == tenant_id)
            and (user_id is None or r.user_id == user_id)
        ]

    async def check_gate(self, run_id: str, db: DatabaseManager | None = None) -> str:
        """Cooperative gate checked between hops/tools. Returns 'ok' or 'aborted'."""
        if await self.is_kill_switch_active(db):
            return "aborted"
        run = self._runs.get(run_id)
        if run is None:
            return "ok"
        if run.abort_event.is_set() or run.status == "aborted":
            return "aborted"
        while not run.pause_event.is_set():
            if run.abort_event.is_set() or await self.is_kill_switch_active(db):
                return "aborted"
            await asyncio.sleep(0.05)
        if run.abort_event.is_set() or await self.is_kill_switch_active(db):
            return "aborted"
        return "ok"

    async def snapshot(
        self,
        db: DatabaseManager | None = None,
        tenant_id: str | None = None,
        *,
        user_id: str | None = None,
    ) -> dict:
        ks = await self.is_kill_switch_active(db)
        runs = self.list_active_runs(tenant_id=tenant_id, user_id=user_id)
        return {
            "kill_switch": ks,
            "active_runs": runs,
            "active_count": len(runs),
            "total_tokens": sum(r["total_tokens"] for r in runs),
        }


RUNTIME_CONTROL = RuntimeControl()
