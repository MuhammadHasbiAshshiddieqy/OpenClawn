"""Loop 7/10 regression & performance tests: composite SQL indexes (zero full-table
SCAN), kill-switch KV cache invalidation, parallelized ActivityTimeline, and
ComplianceReporter hard_stopped / tenant scoping fix.
"""

from __future__ import annotations

import pytest

from core.activity import ActivityTimeline
from core.compliance import ComplianceReporter
from core.runtime_control import KILL_SWITCH_SETTING_KEY, RUNTIME_CONTROL
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.settings import SettingsStore


@pytest.fixture
async def db():
    cfg = AppConfig(db_path=":memory:")
    mgr = DatabaseManager(cfg)
    await mgr.run_migration("migrations/001_initial.sql")
    yield mgr
    await mgr.close()


@pytest.mark.asyncio
async def test_hot_queries_use_composite_indexes(db):
    queries = [
        (
            "routing_tenant_id",
            "SELECT id, session_id FROM routing_events WHERE tenant_id='default' ORDER BY id DESC LIMIT 50",
            False,
        ),
        (
            "routing_task_id",
            "SELECT id FROM routing_events WHERE task_id='t1'",
            False,
        ),
        (
            "tool_tenant_id",
            "SELECT tool_name FROM tool_invocations WHERE tenant_id='default' ORDER BY id DESC LIMIT 60",
            False,
        ),
        (
            "tool_task_id",
            "SELECT id FROM tool_invocations WHERE task_id='t1'",
            False,
        ),
        (
            "approval_tenant_decision_id",
            "SELECT id FROM approval_log WHERE tenant_id='default' AND decision='proposal:pending' ORDER BY id DESC LIMIT 50",
            False,
        ),
        (
            "approval_task_id",
            "SELECT id FROM approval_log WHERE task_id='t1'",
            False,
        ),
        (
            "task_graphs_owner_created",
            "SELECT id FROM task_graphs WHERE owner_user_id='1' ORDER BY created_at DESC, id DESC LIMIT 50",
            True,
        ),
        (
            "conversations_owner_id",
            "SELECT id FROM conversations WHERE owner_user_id='1' ORDER BY id DESC LIMIT 50",
            False,
        ),
    ]
    for name, sql, check_no_btree in queries:
        rows = await db.fetchall(f"EXPLAIN QUERY PLAN {sql}")
        details = " | ".join(str(r.get("detail") or "") for r in rows)
        assert ("USING INDEX" in details) or ("USING COVERING INDEX" in details), (
            f"{name} did not use an index: {details}"
        )
        assert "SCAN " not in details, f"{name} performed a full table scan: {details}"
        if check_no_btree:
            assert "USE TEMP B-TREE" not in details, f"{name} used temp B-tree: {details}"


@pytest.mark.asyncio
async def test_runtime_control_kill_switch_uses_kv_cache_and_invalidates(db):
    RUNTIME_CONTROL.reset()
    original_fetchone = db.fetchone
    calls = 0

    async def _counting_fetchone(sql: str, params: tuple = ()):
        nonlocal calls
        if "app_settings" in sql:
            calls += 1
        return await original_fetchone(sql, params)

    db.fetchone = _counting_fetchone  # type: ignore[method-assign]
    try:
        assert await RUNTIME_CONTROL.is_kill_switch_active(db) is False
        assert calls == 1
        assert KILL_SWITCH_SETTING_KEY in db._kv_cache
        # Second call served strictly from _kv_cache (0 SQL queries).
        assert await RUNTIME_CONTROL.is_kill_switch_active(db) is False
        assert calls == 1

        # Mutation updates DB and cache.
        await RUNTIME_CONTROL.set_kill_switch(db, True)
        assert await RUNTIME_CONTROL.is_kill_switch_active(db) is True
        assert calls == 1

        # Clearing cache forces fresh DB read reflecting True.
        db._kv_cache.clear()
        assert await RUNTIME_CONTROL.is_kill_switch_active(db) is True
        assert calls == 2

        await RUNTIME_CONTROL.set_kill_switch(db, False)
        assert await RUNTIME_CONTROL.is_kill_switch_active(db) is False
    finally:
        db.fetchone = original_fetchone  # type: ignore[method-assign]
        RUNTIME_CONTROL.reset()


@pytest.mark.asyncio
async def test_compliance_agbom_reports_hard_stopped_and_scopes_tenant(db):
    cfg = AppConfig(db_path=":memory:", session_secret="s" * 32)
    await SettingsStore(db, tenant_id="tenant-a").set_budget_config(0.001, 0.8, True)
    await db.execute(
        "INSERT INTO routing_events "
        "(session_id, role, user_id, tenant_id, query_text, complexity_label, model_chosen, provider, "
        "tokens_in, tokens_out, created_at) "
        "VALUES ('s-a', 'dev', 'default', 'tenant-a', 'q', 'moderate', 'claude-sonnet-4-6', "
        "'anthropic', 50000, 10000, datetime('now'))"
    )
    bundle_a = await ComplianceReporter(db, cfg).build_agbom(tenant_id="tenant-a")
    bundle_b = await ComplianceReporter(db, cfg).build_agbom(tenant_id="tenant-b")
    assert bundle_a["budget"]["hard_stop"] is True
    assert bundle_a["budget"]["daily_spend_usd"] > 0
    assert bundle_b["budget"]["hard_stop"] is False
    assert bundle_b["budget"]["daily_spend_usd"] == 0.0


@pytest.mark.asyncio
async def test_activity_timeline_parallel_merge_and_sort(db):
    await db.execute(
        "INSERT INTO routing_events "
        "(session_id, role, tenant_id, query_text, complexity_label, model_chosen, provider, created_at) "
        "VALUES ('s1', 'dev', 'default', 'q', 'simple', 'gemma4:e4b', 'ollama', '2026-01-01 10:00:00')"
    )
    await db.execute(
        "INSERT INTO tool_invocations "
        "(session_id, role, tenant_id, tool_name, outcome, latency_ms, created_at) "
        "VALUES ('s1', 'dev', 'default', 'file_read', 'ok', 5, '2026-01-01 10:05:00')"
    )
    await db.execute(
        "INSERT INTO role_handoffs "
        "(session_id, from_role, to_role, task_input, contract_name, validation_ok, created_at) "
        "VALUES ('s1', 'pm', 'dev', 'spec', 'DevOutput', 1, '2026-01-01 10:02:00')"
    )
    events = await ActivityTimeline(db).recent(limit=10)
    assert [e["kind"] for e in events] == ["tool", "handoff", "route"]
