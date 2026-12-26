"""Loop 1/10 regression tests: multi-tenant SSE/SQL isolation, Postgres lastrowid,
DB Vault & MCP gateway in late_execute, bots Vault/LLM db wiring, and CodeRunTool sandbox factory.
"""

from __future__ import annotations

import dataclasses
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from cryptography.fernet import Fernet

import web.main as wm
from core.activity import ActivityTimeline
from core.agent_loop import AgentEvent
from core.budget import CostBudgetGuard
from core.late_execute import execute_orphan_approval
from core.otel_adapter import build_otel_genai_snapshot
from core.skill_pack import SkillPack
from infra.chat_sessions import ChatSessionStore
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.postgres_adapter import PostgresDatabaseManager
from infra.tenant import CURRENT_TENANT_ID
from infra.users import User
from security.approval import ApprovalGate
from security.auth import SESSION_COOKIE, create_session_token
from security.vault import VaultStore
from tools.code import CodeRunTool
from tools.sandbox import SandboxUnavailable, WasmSandbox


@pytest.fixture
async def db():
    cfg = AppConfig(db_path=":memory:")
    mgr = DatabaseManager(cfg)
    await mgr.run_migration("migrations/001_initial.sql")
    yield mgr
    await mgr.close()


def _install_test_db(monkeypatch, db_mgr: DatabaseManager, *, auth_secret: str = "test-secret-123"):
    cfg = dataclasses.replace(
        wm.CONFIG,
        auth_token=auth_secret,
        session_secret=auth_secret,
    )
    users_by_id = {
        1: User(1, "default", "u-default", "d@example.com", "Default", "admin"),
        10: User(10, "tenant-alpha", "u-alpha", "a@example.com", "Alpha", "admin"),
        20: User(20, "tenant-beta", "u-beta", "b@example.com", "Beta", "admin"),
        30: User(30, "tenant-a", "u-ta", "ta@example.com", "TA", "admin"),
        40: User(40, "tenant-b", "u-tb", "tb@example.com", "TB", "admin"),
    }

    async def _fake_get_by_id(self, user_id: int):
        return users_by_id.get(user_id)

    monkeypatch.setattr(wm, "db", db_mgr)
    monkeypatch.setattr(wm, "CONFIG", cfg)
    monkeypatch.setattr(wm, "approval_gate", ApprovalGate(db_mgr, cfg))
    monkeypatch.setattr(wm.UserStore, "get_by_id_any_tenant", _fake_get_by_id)
    return cfg


def _auth_for_user(secret: str, user_id: int) -> tuple[dict[str, str], dict[str, str]]:
    tok = create_session_token(secret, user_id=user_id)
    csrf = "csrf-loop1-token"
    return (
        {SESSION_COOKIE: tok, wm.CSRF_COOKIE: csrf},
        {"x-csrf-token": csrf},
    )


@pytest.mark.asyncio
async def test_sse_chat_stream_preserves_tenant_id_in_generator_and_agent_loop(db, monkeypatch):
    """CURRENT_TENANT_ID must remain bound while StreamingResponse generate() runs."""
    cfg = _install_test_db(monkeypatch, db)
    seen: dict[str, object] = {}

    class _FakeAgent:
        def __init__(self, agent_cfg, db, approval, question_gate):
            seen["cfg_tenant"] = agent_cfg.tenant_id

        async def run(self, message: str):
            seen["run_ctx_tenant"] = CURRENT_TENANT_ID.get()
            yield AgentEvent(type="token", text="ok")

    monkeypatch.setattr(wm, "AgentLoop", _FakeAgent)
    alpha_cookies, alpha_headers = _auth_for_user(cfg.session_secret, 10)
    beta_cookies, beta_headers = _auth_for_user(cfg.session_secret, 20)
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies=alpha_cookies,
        ) as client_alpha,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies=beta_cookies,
        ) as client_beta,
    ):
        resp = await client_alpha.post(
            "/chat/stream",
            data={"message": "hello", "role": "pm", "session_id": "sess-alpha-1"},
            headers=alpha_headers,
        )
        assert resp.status_code == 200
        assert seen["cfg_tenant"] == "tenant-alpha"
        assert seen["run_ctx_tenant"] == "tenant-alpha"

        row = await db.fetchone(
            "SELECT tenant_id FROM chat_sessions WHERE session_id=?", ("sess-alpha-1",)
        )
        assert row is not None and row["tenant_id"] == "tenant-alpha"

        # Cross-tenant access to tenant-alpha's session must be blocked (403).
        assert (await client_beta.get("/chat-sessions/sess-alpha-1/turns")).status_code == 403
        assert (
            await client_beta.delete("/chat-sessions/sess-alpha-1", headers=beta_headers)
        ).status_code == 403
        resp_cross = await client_beta.post(
            "/chat/stream",
            data={"message": "hijack", "role": "pm", "session_id": "sess-alpha-1"},
            headers=beta_headers,
        )
        assert resp_cross.status_code == 403
        assert (
            await client_beta.post(
                "/answer",
                data={"session_id": "sess-alpha-1", "answer": "hi"},
                headers=beta_headers,
            )
        ).status_code == 403


@pytest.mark.asyncio
async def test_soft_delete_blocks_cross_tenant_wipe(db):
    store_a = ChatSessionStore(db, tenant_id="tenant-a")
    store_b = ChatSessionStore(db, tenant_id="tenant-b")
    await store_a.ensure_created("s-priv", "pm")
    await db.execute(
        "INSERT INTO session_turns (session_id, role, content) VALUES (?, ?, ?)",
        ("s-priv", "user", "top secret"),
    )

    await store_b.soft_delete("s-priv")
    turns = await db.fetchall("SELECT content FROM session_turns WHERE session_id=?", ("s-priv",))
    assert len(turns) == 1
    assert await store_a.belongs_to_tenant("s-priv") is True
    assert await store_b.belongs_to_tenant("s-priv") is False

    await store_a.soft_delete("s-priv")
    turns_after = await db.fetchall(
        "SELECT content FROM session_turns WHERE session_id=?", ("s-priv",)
    )
    assert turns_after == []


@pytest.mark.asyncio
async def test_approvals_skills_metrics_and_analytics_tenant_isolation(db, monkeypatch):
    cfg = _install_test_db(monkeypatch, db)
    # Seed tenant A and tenant B rows in approval_log, skills, routing_events, tool_invocations.
    await db.execute(
        "INSERT INTO approval_log (approval_id, session_id, tool_name, tool_input, decision, tenant_id) "
        "VALUES ('ap-a', 's-a', 'file_write', '{}', 'proposal:pending', 'tenant-a')"
    )
    await db.execute(
        "INSERT INTO approval_log (approval_id, session_id, tool_name, tool_input, decision, tenant_id) "
        "VALUES ('ap-b', 's-b', 'file_write', '{}', 'proposal:pending', 'tenant-b')"
    )
    await db.execute(
        "INSERT INTO skills (tenant_id, role, skill_name, skill_content, status) "
        "VALUES ('tenant-a', 'dev', 'Skill A', 'Safe alpha guide', 'active')"
    )
    await db.execute(
        "INSERT INTO skills (tenant_id, role, skill_name, skill_content, status) "
        "VALUES ('tenant-b', 'dev', 'Skill B', 'Safe beta guide', 'active')"
    )
    sk_a = await db.fetchone("SELECT id FROM skills WHERE skill_name='Skill A'")
    assert sk_a is not None

    await db.execute(
        "INSERT INTO routing_events "
        "(session_id, role, user_id, tenant_id, query_text, complexity_label, model_chosen, provider, "
        "tokens_in, tokens_out, latency_ms, evidence_json, created_at) "
        "VALUES ('s-a', 'dev', 'default', 'tenant-a', 'q-a', 'simple', 'claude-sonnet-4-6', "
        "'anthropic', 1000, 500, 120, '{\"ok\": true}', datetime('now'))"
    )
    await db.execute(
        "INSERT INTO routing_events "
        "(session_id, role, user_id, tenant_id, query_text, complexity_label, model_chosen, provider, "
        "tokens_in, tokens_out, latency_ms, evidence_json, created_at) "
        "VALUES ('s-b', 'dev', 'default', 'tenant-b', 'q-b', 'simple', 'claude-sonnet-4-6', "
        "'anthropic', 2000, 1000, 220, '{\"ok\": false}', datetime('now'))"
    )
    ev_a = await db.fetchone("SELECT id FROM routing_events WHERE session_id='s-a'")
    assert ev_a is not None
    await db.execute(
        "INSERT INTO tool_invocations (session_id, role, tenant_id, tool_name, outcome, latency_ms) "
        "VALUES ('s-a', 'dev', 'tenant-a', 'file_read', 'ok', 10)"
    )
    await db.execute(
        "INSERT INTO tool_invocations (session_id, role, tenant_id, tool_name, outcome, latency_ms) "
        "VALUES ('s-b', 'dev', 'tenant-b', 'grep', 'ok', 20)"
    )

    # HTTP checks for tenant-b trying to read tenant-a records.
    cookies_a, headers_a = _auth_for_user(cfg.session_secret, 30)
    cookies_b, headers_b = _auth_for_user(cfg.session_secret, 40)
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies=cookies_a,
        ) as client_a,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies=cookies_b,
        ) as client_b,
    ):
        assert (await client_a.get("/approval/ap-a")).status_code == 200
        assert (await client_b.get("/approval/ap-a")).status_code == 404
        assert (await client_b.get("/approvals/summary")).json()["proposals"] == 1
        assert (await client_a.get(f"/skills/{sk_a['id']}")).status_code == 200
        assert (await client_b.get(f"/skills/{sk_a['id']}")).status_code == 404
        assert (await client_a.get(f"/evidence/{ev_a['id']}")).status_code == 200
        assert (await client_b.get(f"/evidence/{ev_a['id']}")).status_code == 404
        assert (
            await client_b.post(
                f"/feedback/{ev_a['id']}",
                data={"rating": "5"},
                headers=headers_b,
            )
        ).status_code == 404
        assert (
            await client_a.post(
                f"/feedback/{ev_a['id']}",
                data={"rating": "5"},
                headers=headers_a,
            )
        ).status_code == 200

    # SkillPack export & import scoping.
    pack_a = await SkillPack(db, cfg).export_skills(role="dev", tenant_id="tenant-a")
    assert "Skill A" in pack_a and "Skill B" not in pack_a
    res = await SkillPack(db, cfg).import_pack(
        "name: Imported Gamma\nrole: dev\n\nHelpful checklist for debugging.\n",
        tenant_id="tenant-a",
    )
    assert res["imported"] == 1
    imp_row = await db.fetchone("SELECT tenant_id FROM skills WHERE skill_name='Imported Gamma'")
    assert imp_row is not None and imp_row["tenant_id"] == "tenant-a"

    # Analytics scoping: budget, OTel, activity timeline.
    b_a = await CostBudgetGuard(db, cfg).check_today(tenant_id="tenant-a")
    b_b = await CostBudgetGuard(db, cfg).check_today(tenant_id="tenant-b")
    assert b_a.turns_today == 1 and b_b.turns_today == 1
    assert b_b.daily_spend_usd > b_a.daily_spend_usd

    otel_a = await build_otel_genai_snapshot(db, tenant_id="tenant-a")
    assert len(otel_a["recent_spans"]) == 1
    assert otel_a["recent_spans"][0]["attributes"]["openclawn.session_id"] == "s-a"

    act_a = await ActivityTimeline(db).recent(tenant_id="tenant-a")
    titles_a = {e["title"] for e in act_a}
    assert "file_read" in titles_a and "grep" not in titles_a


@pytest.mark.asyncio
async def test_postgres_adapter_insert_returning_id_and_conflict_noop():
    pool = AsyncMock()
    pool.fetchval.return_value = 42
    cfg = AppConfig(database_url="postgresql://user:pass@localhost/openclawn")
    mgr = PostgresDatabaseManager(cfg, pool=pool)

    res = await mgr.execute(
        "INSERT INTO routing_events (session_id, role, query_text) VALUES (?, ?, ?)",
        ("s1", "pm", "hello"),
    )
    assert res.lastrowid == 42
    assert res.rowcount == 1
    pool.fetchval.assert_awaited_once_with(
        "INSERT INTO routing_events (session_id, role, query_text) VALUES ($1, $2, $3) RETURNING id",
        "s1",
        "pm",
        "hello",
    )

    pool.fetchval.return_value = None
    noop = await mgr.execute(
        "INSERT OR IGNORE INTO skills (role, skill_name, skill_content) VALUES (?, ?, ?)",
        ("pm", "dup", "body"),
    )
    assert noop.lastrowid is None
    assert noop.rowcount == 0


@pytest.mark.asyncio
async def test_late_execute_uses_db_vault_and_injects_mcp_gateway_metadata(db, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    await VaultStore(db).set_secret("ORPHAN_SECRET", "super-secret-value")

    await ChatSessionStore(db).ensure_created("s-late", "dev")
    await db.execute(
        "INSERT INTO approval_log (approval_id, session_id, tool_name, tool_input, decision) "
        "VALUES ('ap-mcp', 's-late', 'mcp__demo__ping', '{\"msg\": \"hi\"}', 'pending')"
    )

    captured: dict = {}

    class _FakeMCPTool:
        def schema(self):
            return {
                "name": "mcp__demo__ping",
                "input_schema": {"type": "object", "properties": {"msg": {"type": "string"}}},
            }

        async def execute(self, input_data, vault, db=None):
            captured["secret"] = await vault.get("ORPHAN_SECRET")
            captured["role"] = input_data.get("_role")
            captured["has_policy"] = input_data.get("_policy_engine") is not None
            return {"pong": input_data.get("msg")}

    cfg = AppConfig(db_path=":memory:")
    gate = ApprovalGate(db, cfg)
    with (
        patch.dict("core.late_execute.TOOL_REGISTRY", {"mcp__demo__ping": _FakeMCPTool()}),
        patch("core.late_execute._soul_allows_tool", return_value=True),
    ):
        outcome = await execute_orphan_approval(db, cfg, gate, "ap-mcp")

    assert outcome["ok"] is True
    assert outcome["executed"] is True
    assert outcome["result"] == {"pong": "hi"}
    assert captured == {"secret": "super-secret-value", "role": "dev", "has_policy": True}


@pytest.mark.asyncio
async def test_bots_router_passes_db_to_vault_and_llm(db, monkeypatch):
    _install_test_db(monkeypatch, db)
    seen: dict = {}

    class _FakeVault:
        def __init__(self, db=None, tenant_id=None):
            seen["vault_db"] = db

    class _FakeLLM:
        def __init__(self, vault, config, db=None):
            seen["llm_db"] = db

    monkeypatch.setattr("web.routers.bots.Vault", _FakeVault)
    monkeypatch.setattr("web.routers.bots.LLMClient", _FakeLLM)

    async def _fake_gen(prompt, llm=None, use_llm=False, tenant_id=None):
        return {
            "slug": "helper-bot",
            "name": "Helper Bot",
            "description": "d",
            "color": "#3b82f6",
            "system_prompt": "Be helpful.",
            "tools": [],
            "prefer_local": True,
            "upgrade_keywords": [],
            "policy_preset": "standard",
        }

    monkeypatch.setattr("web.routers.bots.generate_bot_from_prompt", _fake_gen)
    cookies, headers = _auth_for_user(wm.CONFIG.session_secret, 1)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wm.app),
        base_url="http://localhost",
        cookies=cookies,
    ) as client:
        resp = await client.post(
            "/bots/generate",
            json={"prompt": "make a helper bot", "use_llm": True},
            headers=headers,
        )
    assert resp.status_code == 200
    assert seen["vault_db"] is db
    assert seen["llm_db"] is db


@pytest.mark.asyncio
async def test_code_run_respects_wasm_profile_and_preserves_mocking(monkeypatch):
    # Wasm profile routes through create_sandbox and fails closed (never host fallback).
    wasm_cfg = AppConfig(sandbox_profile="wasm")
    monkeypatch.setattr("tools.sandbox.CONFIG", wasm_cfg)
    tool = CodeRunTool()
    assert isinstance(tool._active_sandbox(), WasmSandbox)
    res = await tool.execute({"code": "print(1)"}, vault=None)
    assert "error" in res and "sandbox" in res["error"].lower()

    # Mocking tool.sandbox.run_python still works cleanly under default docker profile.
    docker_cfg = AppConfig(sandbox_profile="docker")
    monkeypatch.setattr("tools.sandbox.CONFIG", docker_cfg)
    tool2 = CodeRunTool()
    tool2.sandbox.run_python = AsyncMock(return_value={"stdout": "7\n", "exit_code": 0})
    assert await tool2.execute({"code": "print(7)"}, vault=None) == {
        "stdout": "7\n",
        "exit_code": 0,
    }

    # Explicit SandboxUnavailable still returns safe error message.
    tool3 = CodeRunTool()
    tool3.sandbox = MagicMock()
    tool3.sandbox.run_python = AsyncMock(side_effect=SandboxUnavailable("no docker"))
    res3 = await tool3.execute({"code": "print(1)"}, vault=None)
    assert "no docker" in res3["error"]
