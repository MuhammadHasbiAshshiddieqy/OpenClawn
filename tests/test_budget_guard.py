"""Test CostBudgetGuard, AgentLoop hard-stop downgrade, and /metrics/budget (P1 #8)."""

import asyncio
import importlib
from unittest.mock import AsyncMock

import pytest

from core.agent_loop import AgentConfig, AgentLoop
from core.audit import RoutingAuditor
from core.budget import CostBudgetGuard
from core.llm_client import LLMChunk
from core.router import Complexity, RouteDecision
from infra.config import AppConfig
from infra.database import DatabaseManager


@pytest.fixture
async def db():
    manager = DatabaseManager(AppConfig(db_path=":memory:"))
    await manager.run_migration("migrations/001_initial.sql")
    yield manager
    await manager.close()


async def _seed_cloud_turn(db, role="dev", model="gemini-2.5-pro", tin=100_000, tout=100_000):
    await db.execute(
        """INSERT INTO routing_events
           (session_id, role, query_text, model_chosen, provider, complexity_label,
            tokens_in, tokens_out, cost_usd, latency_ms)
           VALUES ('s1', ?, 'q', ?, 'gemini', 'critical', ?, ?, 0.0, 50)""",
        (role, model, tin, tout),
    )


@pytest.mark.asyncio
async def test_budget_guard_soft_warning_and_hard_stop(db):
    # 100k in ($0.125) + 100k out ($1.00) = $1.125
    await _seed_cloud_turn(db)
    cfg_warn = AppConfig(
        db_path=":memory:",
        daily_budget_usd=1.30,
        budget_soft_warn_pct=0.8,
        budget_hard_stop=True,
    )
    st_warn = await CostBudgetGuard(db, cfg_warn).check_today()
    assert st_warn.daily_spend_usd == pytest.approx(1.125)
    assert st_warn.soft_warning is True
    assert st_warn.hard_stopped is False
    assert st_warn.per_role_usd["dev"] == pytest.approx(1.125)

    cfg_stop = AppConfig(
        db_path=":memory:",
        daily_budget_usd=1.00,
        budget_soft_warn_pct=0.8,
        budget_hard_stop=True,
    )
    st_stop = await CostBudgetGuard(db, cfg_stop).check_today()
    assert st_stop.hard_stopped is True


@pytest.mark.asyncio
async def test_auditor_reports_include_estimated_costs(db):
    await _seed_cloud_turn(db)
    auditor = RoutingAuditor(db)
    cal = await auditor.calibration_report()
    roles = await auditor.role_report()
    assert cal[0]["avg_cost"] == 0.0
    assert cal[0]["estimated_avg_cost"] == pytest.approx(1.125)
    assert roles[0]["estimated_cost_usd"] == pytest.approx(1.125)


@pytest.mark.asyncio
async def test_agent_loop_downgrades_to_local_on_hard_stop(db):
    await _seed_cloud_turn(db)
    cfg = AppConfig(
        db_path=":memory:",
        daily_budget_usd=0.50,
        budget_hard_stop=True,
    )
    loop = AgentLoop(AgentConfig(role="dev", session_id="s-budget"), db=db, config=cfg)

    def _cloud_route(messages, query):
        return RouteDecision(
            model="gemini-2.5-pro",
            provider="gemini",
            complexity=Complexity.CRITICAL,
            complexity_score=9,
            reason="complex",
            cost_per_1k=0.0,
            dimensions={
                "query_tokens": 5,
                "has_tech_kw": 1,
                "needs_multistep": 1,
                "history_len": 0,
                "role": "dev",
                "has_urgency": 0,
                "needs_stream": 1,
                "is_continuation": 0,
                "soul_upgrade_hit": 0,
            },
            soul_upgrade_hit=False,
        )

    loop.router.decide = _cloud_route
    called_providers = []

    async def _fake_stream(provider, model, *args, **kwargs):
        called_providers.append((provider, model))
        yield LLMChunk(type="text", text="local reply")

    loop.llm.stream_with_fallback = _fake_stream
    loop.decay.maybe_run_decay_pass = AsyncMock()
    loop.curator.maybe_run_curation_pass = AsyncMock()

    statuses = []
    async for ev in loop.run("do something"):
        if ev.type == "status":
            statuses.append(ev.text)
    await asyncio.sleep(0.05)

    assert "budget_downgrade" in statuses
    assert called_providers[0][0] == "ollama"


def test_metrics_budget_endpoint_and_page(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("OPENCLAWN_DAILY_BUDGET_USD", "2.5")
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    with TestClient(web_main.app) as c:
        resp = c.get("/metrics/budget")
        assert resp.status_code == 200
        assert resp.json()["daily_budget_usd"] == 2.5
        page = c.get("/metrics")
        assert page.status_code == 200
        assert "Daily Cost Budget" in page.text
