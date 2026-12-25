"""Loop 8/10 regression tests: modularization of post_turn, session_env,
settings router, and chat-history.js with full backward compatibility.
"""

from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

import web.main as wm
from core.agent_loop import AgentConfig, AgentLoop, Turn, generator_model_of
from core.llm_client import LLMChunk
from core.post_turn import (
    generate_session_title,
    generator_model_of as pt_generator_model_of,
    render_history,
)
from core.session_env import session_runtime_context
from infra.chat_sessions import ChatSessionStore
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.tenant import CURRENT_TENANT_ID
from infra.workspace import CURRENT_WORKDIR_ROOTS, CURRENT_WORKSPACE_ROOT
from security.approval import ApprovalGate


@pytest.fixture
async def db():
    cfg = AppConfig(db_path=":memory:")
    mgr = DatabaseManager(cfg)
    await mgr.run_migration("migrations/001_initial.sql")
    yield mgr
    await mgr.close()


@pytest.mark.asyncio
async def test_post_turn_helpers_and_agent_loop_compat(db):
    assert generator_model_of is pt_generator_model_of
    assert hasattr(AgentLoop, "_post_turn")
    assert hasattr(AgentLoop, "_render_history")

    t_single = Turn(role="assistant", model_used="gemma4:e4b", models_used=["gemma4:e4b"])
    assert pt_generator_model_of(t_single) == "gemma4:e4b"

    t_mixed = Turn(role="assistant", models_used=["gemma4:e4b", "claude-sonnet-4-6"])
    assert pt_generator_model_of(t_mixed) == "mixed:gemma4:e4b+claude-sonnet-4-6"

    t_empty = Turn(role="assistant", model_used="fallback-m")
    assert pt_generator_model_of(t_empty) == "fallback-m"

    rendered = render_history(
        [Turn(role="user", content="hi"), Turn(role="assistant", content="yo")]
    )
    assert rendered == "user: hi\nassistant: yo"

    # Title generation success + fail-safe on exception.
    store = ChatSessionStore(db)
    await store.ensure_created("s-title", "pm")

    class _OkLLM:
        async def stream_with_fallback(self, *args, **kwargs):
            yield LLMChunk(type="text", text="Quick Roadmap Summary")

    await generate_session_title(_OkLLM(), store, AppConfig(db_path=":memory:"), "s-title", "hi")
    row = await db.fetchone("SELECT title FROM chat_sessions WHERE session_id='s-title'")
    assert row["title"] == "Quick Roadmap Summary"

    class _FailLLM:
        async def stream_with_fallback(self, *args, **kwargs):
            raise RuntimeError("offline")
            yield  # pragma: no cover

    await store.ensure_created("s-fail", "pm")
    await generate_session_title(_FailLLM(), store, AppConfig(db_path=":memory:"), "s-fail", "hi")
    assert await store.has_title("s-fail") is False


@pytest.mark.asyncio
async def test_session_runtime_context_binds_and_resets_on_error(db, tmp_path):
    before_tenant = CURRENT_TENANT_ID.get()
    before_ws = CURRENT_WORKSPACE_ROOT.get()
    before_roots = CURRENT_WORKDIR_ROOTS.get()

    cfg = AgentConfig(
        role="dev",
        session_id="s-ctx",
        persist_history=False,
        tenant_id="tenant-ctx",
        workspace_override=str(tmp_path),
        workdir_roots=(str(tmp_path),),
    )
    with pytest.raises(RuntimeError, match="boom"):
        async with session_runtime_context(cfg, db):
            assert CURRENT_TENANT_ID.get() == "tenant-ctx"
            assert CURRENT_WORKDIR_ROOTS.get() == (str(tmp_path),)
            assert CURRENT_WORKSPACE_ROOT.get() == str(tmp_path.resolve())
            raise RuntimeError("boom")

    assert CURRENT_TENANT_ID.get() == before_tenant
    assert CURRENT_WORKSPACE_ROOT.get() == before_ws
    assert CURRENT_WORKDIR_ROOTS.get() == before_roots

    # Disallowed path is ignored (fail-closed) without crashing.
    bad_cfg = AgentConfig(
        role="dev",
        session_id="s-bad",
        persist_history=False,
        workspace_override="/nonexistent/openclawn-blocked-dir",
        workdir_roots=(str(tmp_path),),
    )
    async with session_runtime_context(bad_cfg, db):
        assert CURRENT_WORKSPACE_ROOT.get() is None


def test_split_settings_router_and_chat_history_js(db, monkeypatch):
    cfg = dataclasses.replace(wm.CONFIG, auth_token="")
    monkeypatch.setattr(wm, "db", db)
    monkeypatch.setattr(wm, "CONFIG", cfg)
    monkeypatch.setattr(wm, "approval_gate", ApprovalGate(db, cfg))

    client = TestClient(wm.app, base_url="http://localhost")
    for path in ("/studio", "/router", "/settings", "/static/chat-history.js"):
        assert client.get(path).status_code == 200, f"{path} failed"
    home = client.get("/")
    assert home.status_code == 200
    assert "/static/chat.js" in home.text
    assert "/static/chat-history.js" in home.text
