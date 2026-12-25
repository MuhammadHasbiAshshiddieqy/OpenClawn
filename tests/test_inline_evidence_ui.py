"""Test inline evidence drawer & 1-5 rating wiring (P0 #1)."""

import asyncio
import importlib
import json
from unittest.mock import AsyncMock

import pytest

from core.agent_loop import AgentConfig, AgentEvent, AgentLoop
from core.llm_client import LLMChunk
from infra.config import AppConfig
from infra.database import DatabaseManager


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("OPENCLAWN_DB", str(db_file))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("OPENCLAWN_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("OPENCLAWN_OIDC_ISSUER", raising=False)
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    with TestClient(web_main.app) as c:
        yield c, web_main


def test_agent_loop_emits_event_id_in_usage():
    async def _run():
        cfg = AppConfig(db_path=":memory:")
        db = DatabaseManager(cfg)
        await db.run_migration("migrations/001_initial.sql")
        loop = AgentLoop(AgentConfig(role="pm", session_id="s-ev1"), db=db, config=cfg)

        async def _fake_stream(*args, **kwargs):
            yield LLMChunk(type="text", text="Halo dunia")

        loop.llm.stream_with_fallback = _fake_stream
        loop.decay.maybe_run_decay_pass = AsyncMock()
        loop.curator.maybe_run_curation_pass = AsyncMock()

        usage_events = []
        async for ev in loop.run("hi"):
            if ev.type == "usage":
                usage_events.append(ev)
        await asyncio.sleep(0.05)
        await db.close()
        return usage_events

    events = asyncio.run(_run())
    assert len(events) == 1
    assert isinstance(events[0].usage["event_id"], int)
    assert events[0].usage["event_id"] > 0


def test_index_html_exposes_csrf_and_evidence_keys(client):
    c, _ = client
    resp = c.get("/")
    assert resp.status_code == 200
    assert "CSRF_TOKEN" in resp.text
    assert "evidenceLabel" in resp.text
    assert "rateLabel" in resp.text


def test_chat_stream_forwards_event_id_in_usage(client):
    c, web_main = client

    class _FakeAgent:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, msg):
            yield AgentEvent(type="token", text="ok")
            yield AgentEvent(
                type="usage",
                usage={
                    "event_id": 42,
                    "tokens_in": 10,
                    "tokens_out": 5,
                    "cost_usd": 0.0,
                    "latency_ms": 12,
                    "model": "gemma4:e4b",
                    "context_tokens": 50,
                    "max_context_tokens": 28000,
                },
            )

    orig = web_main.AgentLoop
    web_main.AgentLoop = _FakeAgent
    try:
        resp = c.post(
            "/chat/stream",
            data={"message": "hello", "role": "pm", "session_id": "s-ev-sse"},
        )
    finally:
        web_main.AgentLoop = orig

    assert resp.status_code == 200
    usage_lines = [
        line[len("data: ") :]
        for line in resp.text.splitlines()
        if line.startswith("data: ") and '"event_id"' in line
    ]
    assert len(usage_lines) == 1
    payload = json.loads(usage_lines[0])
    assert payload["event_id"] == 42
