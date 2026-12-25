"""Live PostgreSQL integration tests (executed in CI against postgres:16-alpine).

Cleanly skipped locally when `OPENCLAWN_DATABASE_URL` is not configured as Postgres
or optional package `asyncpg` is not installed.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

_PG_URL = os.environ.get("OPENCLAWN_DATABASE_URL", "").strip()
_IS_PG = _PG_URL.lower().startswith(("postgresql://", "postgres://"))

pytestmark = pytest.mark.skipif(
    not _IS_PG,
    reason="OPENCLAWN_DATABASE_URL is not set to a PostgreSQL instance",
)

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.asyncio
async def test_postgres_live_migrations_crud_and_stores() -> None:
    pytest.importorskip("asyncpg")
    from core.audit_chain import AuditChain
    from core.autopilot import AutopilotStore
    from infra.chat_sessions import ChatSessionStore
    from infra.config import AppConfig
    from infra.migrations import MigrationRunner
    from infra.postgres_adapter import PostgresDatabaseManager
    from memory.skill_decay import SkillDecayManager

    cfg = AppConfig(database_url=_PG_URL)
    db = PostgresDatabaseManager(cfg)
    try:
        await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
        # Idempotent re-run must succeed cleanly
        await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))

        applied = await MigrationRunner.list_applied(db)
        versions = {r["version"] for r in applied}
        assert "001_initial" in versions
        assert "002_wave9_isolation" in versions
        assert "003_schema_migrations_bootstrap" in versions

        # ChatSessionStore CRUD
        sessions = ChatSessionStore(db, tenant_id="pg-ci-tenant")
        await sessions.ensure_created("pg-sess-1", role="dev")
        await sessions.set_title("pg-sess-1", "PG Live Test")
        listed = await sessions.list_active(limit=10)
        assert any(s["session_id"] == "pg-sess-1" for s in listed)

        # AuditChain append + verify
        chain = AuditChain(db)
        await chain.append("approval_requested", {"approval_id": "pg-test-1"})
        verify_res = await chain.verify()
        assert verify_res["ok"] is True

        # AutopilotStore insert + RETURNING id
        ap_store = AutopilotStore(db)
        ap_id = await ap_store.create(
            name="pg-ci-ap",
            role="pm",
            prompt="status check",
            interval_sec=3600,
        )
        assert isinstance(ap_id, int) and ap_id > 0

        # SkillDecayManager upsert + fetch
        decay = SkillDecayManager("dev", db, cfg, tenant_id="pg-ci-tenant")
        await db.execute(
            "INSERT INTO skills (tenant_id, role, skill_name, trigger_pattern, skill_content, status, decay_score) "
            "VALUES (?, ?, ?, ?, ?, 'active', 1.0) "
            "ON CONFLICT(tenant_id, role, skill_name) DO UPDATE SET skill_content=excluded.skill_content",
            ("pg-ci-tenant", "dev", "pg_live_skill", "testing", "steps here"),
        )
        skills = await decay.get_active_skills("testing")
        assert any(s["skill_name"] == "pg_live_skill" for s in skills)
    finally:
        for stmt, params in (
            ("DELETE FROM chat_sessions WHERE session_id=?", ("pg-sess-1",)),
            ("DELETE FROM autopilots WHERE name=?", ("pg-ci-ap",)),
            (
                "DELETE FROM skills WHERE tenant_id=? AND skill_name=?",
                ("pg-ci-tenant", "pg_live_skill"),
            ),
        ):
            try:
                await db.execute(stmt, params)
            except Exception:  # noqa: BLE001 — best-effort CI cleanup
                pass
        await db.close()


@pytest.mark.asyncio
async def test_postgres_live_coordinator_notify_and_advisory_lock() -> None:
    pytest.importorskip("asyncpg")
    from infra.config import AppConfig
    from infra.pg_coordinator import PostgresCoordinator
    from infra.postgres_adapter import PostgresDatabaseManager

    cfg = AppConfig(database_url=_PG_URL)
    db1 = PostgresDatabaseManager(cfg)
    db2 = PostgresDatabaseManager(cfg)
    c1 = PostgresCoordinator(db1, worker_id="ci-worker-1")
    c2 = PostgresCoordinator(db2, worker_id="ci-worker-2")
    received: list[dict] = []
    got = asyncio.Event()

    def _on_evt(payload: dict) -> None:
        received.append(payload)
        got.set()

    c2.register_handler("sse_event", _on_evt)
    try:
        await c1.start()
        await c2.start()
        await asyncio.sleep(0.1)
        sent = await c1.publish("sse_event", {"topic": "ping", "tenant_id": "default"})
        assert sent is True
        await asyncio.wait_for(got.wait(), timeout=5.0)
        assert received and received[0]["topic"] == "ping"

        async with c1.advisory_lock("ci_lock_test") as lock1:
            assert lock1 is True
            async with c2.advisory_lock("ci_lock_test") as lock2:
                assert lock2 is False
    finally:
        await c1.stop()
        await c2.stop()
        await db1.close()
        await db2.close()
