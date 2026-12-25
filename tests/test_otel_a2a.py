"""Test OTel GenAI thin adapter & A2A Protocol Gateway (P2 #10)."""

import asyncio
import importlib

import pytest

from core.agent_loop import AgentEvent
from core.otel_adapter import build_otel_genai_snapshot
from infra.config import AppConfig
from infra.database import DatabaseManager


@pytest.mark.asyncio
async def test_otel_genai_snapshot_structure():
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration("migrations/001_initial.sql")
    await db.execute(
        """INSERT INTO routing_events
           (session_id, role, provider, model_chosen, complexity_label, query_text,
            tokens_in, tokens_out, latency_ms, agent_identity)
           VALUES ('s1', 'dev', 'ollama', 'gemma4:e4b', 'simple', 'q', 100, 40, 250, 'dev@abc')"""
    )
    snap = await build_otel_genai_snapshot(db, service_name="openclawn-test")
    await db.close()

    assert snap["stability"] == "development"
    assert snap["resource"]["service.name"] == "openclawn-test"
    assert len(snap["recent_spans"]) == 1
    attrs = snap["recent_spans"][0]["attributes"]
    assert attrs["gen_ai.system"] == "ollama"
    assert attrs["gen_ai.usage.input_tokens"] == 100
    assert attrs["gen_ai.usage.output_tokens"] == 40


def test_otel_endpoint_respects_metrics_token(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("OPENCLAWN_METRICS_TOKEN", "otel-secret")
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    with TestClient(web_main.app) as c:
        assert c.get("/metrics/otel").status_code == 401
        ok = c.get("/metrics/otel", headers={"Authorization": "Bearer otel-secret"})
        assert ok.status_code == 200
        assert ok.json()["stability"] == "development"


def test_a2a_agent_card_and_task_send_with_token(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("OPENCLAWN_AUTH_TOKEN", "admin-pass")
    monkeypatch.setenv("OPENCLAWN_A2A_TOKEN", "a2a-secret")
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    class _FakeLoop:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, prompt):
            yield AgentEvent(type="token", text=f"Echo: {prompt}")

    orig = web_main.AgentLoop
    web_main.AgentLoop = _FakeLoop
    try:
        with TestClient(web_main.app) as c:
            card = c.get("/.well-known/agent.json")
            assert card.status_code == 200
            body = card.json()
            assert body["name"] == "OpenCLAWN"
            assert "bearer" in body["authentication"]["schemes"]
            assert len(body["skills"]) >= 5

            # Tanpa token → 401 saat auth aktif.
            assert (
                c.post("/a2a/tasks/send", json={"role": "dev", "prompt": "hi"}).status_code == 401
            )

            # JSON-RPC 2.0 dengan Bearer token.
            rpc_resp = c.post(
                "/a2a/tasks/send",
                headers={"Authorization": "Bearer a2a-secret"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tasks/send",
                    "params": {
                        "id": "task-rpc-1",
                        "role": "dev",
                        "message": {"parts": [{"type": "text", "text": "ping"}]},
                    },
                },
            )
            assert rpc_resp.status_code == 200
            res = rpc_resp.json()["result"]
            assert res["id"] == "task-rpc-1"
            assert res["status"]["state"] == "completed"
            assert res["artifacts"][0]["parts"][0]["text"] == "Echo: ping"

            get_resp = c.get(
                "/a2a/tasks/task-rpc-1",
                headers={"Authorization": "Bearer a2a-secret"},
            )
            assert get_resp.status_code == 200
            assert get_resp.json()["status"]["state"] == "completed"
    finally:
        web_main.AgentLoop = orig


def test_a2a_task_owner_isolation_and_viewer_block(tmp_path, monkeypatch):
    from infra.users import UserStore
    from tests.test_rbac_web import _bootstrap_admin_and_get_id, _login_via_oidc, _make_client_oidc

    with _make_client_oidc(tmp_path, monkeypatch) as c:
        import web.main as web_main

        alice_id = asyncio.run(_bootstrap_admin_and_get_id())
        asyncio.run(
            web_main.db.execute(
                """INSERT INTO task_graphs (id, goal, owner_user_id, session_id, status)
                   VALUES ('a2a-alice', 'secret', ?, 'a2a-alice', 'completed')""",
                (str(alice_id),),
            )
        )
        _login_via_oidc(c, "user-bob")
        assert c.get("/a2a/tasks/a2a-alice").status_code == 403

        bob = asyncio.run(UserStore(web_main.db).get_by_subject("user-bob"))
        asyncio.run(UserStore(web_main.db).set_access_role(bob.id, "viewer"))
        assert c.post("/a2a/tasks/send", json={"role": "pm", "prompt": "hi"}).status_code == 403


def test_a2a_task_marks_failed_on_error_event(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_DB", str(tmp_path / "a2a_err.db"))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("OPENCLAWN_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("OPENCLAWN_A2A_TOKEN", raising=False)
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    class _ErrLoop:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, prompt):
            yield AgentEvent(type="guardrail", text="blocked", detail="prompt_injection")
            yield AgentEvent(type="error", text="boom")

    orig = web_main.AgentLoop
    web_main.AgentLoop = _ErrLoop
    try:
        with TestClient(web_main.app) as c:
            resp = c.post("/a2a/tasks/send", json={"role": "dev", "prompt": "hi"})
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"]["state"] == "failed"
            assert body["status"]["error"] == "boom"
            assert "blocked: prompt_injection" in body["artifacts"][0]["parts"][0]["text"]
    finally:
        web_main.AgentLoop = orig
