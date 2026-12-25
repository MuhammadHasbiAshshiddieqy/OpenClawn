"""Loop 6/10 regression tests: A2A scoped NHI token IDOR & duplicate task conflict,
tenant-scoped runtime control & autopilot proposals, RateLimiter OOM cap,
MCP HTTP scheme validation & shlex parsing, and shared HTTP client reuse.
"""

from __future__ import annotations

import dataclasses
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

import web.main as wm
from core.mcp_registry import MCPRegistry
from core.runtime_control import RUNTIME_CONTROL
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.users import UserStore
from memory.hybrid_search import embed_text
from security.agent_token import clear_revoked_tokens, issue_agent_token
from security.approval import ApprovalGate
from security.auth import SESSION_COOKIE, create_session_token
from security.rate_limit import RateLimiter


@pytest.fixture
async def db():
    cfg = AppConfig(db_path=":memory:")
    mgr = DatabaseManager(cfg)
    await mgr.run_migration("migrations/001_initial.sql")
    yield mgr
    await mgr.close()


def _install_auth(monkeypatch, db_mgr: DatabaseManager, secret: str = "loop6-secret"):
    cfg = dataclasses.replace(wm.CONFIG, auth_token=secret, session_secret=secret)
    monkeypatch.setattr(wm, "db", db_mgr)
    monkeypatch.setattr(wm, "CONFIG", cfg)
    monkeypatch.setattr(wm, "approval_gate", ApprovalGate(db_mgr, cfg))
    return cfg


def _client_for(secret: str, user_id: int) -> tuple[httpx.AsyncClient, dict[str, str]]:
    tok = create_session_token(secret, user_id=user_id)
    csrf = f"csrf-{user_id}"
    return (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies={SESSION_COOKIE: tok, wm.CSRF_COOKIE: csrf},
        ),
        {"x-csrf-token": csrf, "Accept": "application/json"},
    )


@pytest.mark.asyncio
async def test_a2a_scoped_token_idor_and_duplicate_task_conflict(db, monkeypatch):
    clear_revoked_tokens()
    cfg = _install_auth(monkeypatch, db)
    await db.execute(
        "INSERT INTO task_graphs (id, goal, owner_user_id, session_id, status) "
        "VALUES ('t-alice-pm', 'g1', 'alice', 's1', 'completed')"
    )
    await db.execute(
        "INSERT INTO task_nodes (task_id, node_id, role, prompt, status, result_summary, session_id) "
        "VALUES ('t-alice-pm', 'a2a', 'pm', 'p', 'completed', 'ok', 's1')"
    )
    await db.execute(
        "INSERT INTO task_graphs (id, goal, owner_user_id, session_id, status) "
        "VALUES ('t-bob-pm', 'g2', 'bob', 's2', 'completed')"
    )
    await db.execute(
        "INSERT INTO task_nodes (task_id, node_id, role, prompt, status, result_summary, session_id) "
        "VALUES ('t-bob-pm', 'a2a', 'pm', 'p', 'completed', 'secret-bob', 's2')"
    )
    await db.execute(
        "INSERT INTO task_graphs (id, goal, owner_user_id, session_id, status) "
        "VALUES ('t-alice-dev', 'g3', 'alice', 's3', 'completed')"
    )
    await db.execute(
        "INSERT INTO task_nodes (task_id, node_id, role, prompt, status, result_summary, session_id) "
        "VALUES ('t-alice-dev', 'a2a', 'dev', 'p', 'completed', 'dev-only', 's3')"
    )

    tok, _ = issue_agent_token(
        cfg.session_secret,
        user_id="alice",
        role="pm",
        agent_identity="pm@test",
        tenant_id="default",
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
    ) as client:
        hdr = {"Authorization": f"Bearer {tok}"}

        assert (await client.get("/a2a/tasks/t-alice-pm", headers=hdr)).status_code == 200
        assert (await client.get("/a2a/tasks/t-bob-pm", headers=hdr)).status_code == 403
        assert (await client.get("/a2a/tasks/t-alice-dev", headers=hdr)).status_code == 403

        # Duplicate task_id returns 409 for both REST and JSON-RPC.
        dup_rest = await client.post(
            "/a2a/tasks/send",
            json={"id": "t-alice-pm", "role": "pm", "prompt": "duplicate"},
            headers=hdr,
        )
        assert dup_rest.status_code == 409

        dup_rpc = await client.post(
            "/a2a/tasks/send",
            json={
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tasks/send",
                "params": {"id": "t-alice-pm", "role": "pm", "prompt": "dup"},
            },
            headers=hdr,
        )
        assert dup_rpc.status_code == 409
        assert dup_rpc.json()["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_runtime_control_and_autopilot_proposals_tenant_isolation(db, monkeypatch):
    RUNTIME_CONTROL.reset()
    cfg = _install_auth(monkeypatch, db)
    admin_a = await UserStore(db, tenant_id="tenant-a").upsert_on_login("aa", email="a@a.com")
    admin_b = await UserStore(db, tenant_id="tenant-b").upsert_on_login("ab", email="b@b.com")
    assert admin_a.access_role == "admin" and admin_b.access_role == "admin"

    RUNTIME_CONTROL.register_run("run-tenant-a", "sa", "pm", user_id="1", tenant_id="tenant-a")
    RUNTIME_CONTROL.register_run("run-tenant-b", "sb", "dev", user_id="2", tenant_id="tenant-b")

    ca, ha = _client_for(cfg.session_secret, admin_a.id)
    cb, hb = _client_for(cfg.session_secret, admin_b.id)
    async with ca, cb:
        # /control/status only exposes caller's tenant runs.
        assert [r["run_id"] for r in (await ca.get("/control/status")).json()["active_runs"]] == [
            "run-tenant-a"
        ]
        assert [r["run_id"] for r in (await cb.get("/control/status")).json()["active_runs"]] == [
            "run-tenant-b"
        ]

        # Tenant B cannot pause/resume/abort Tenant A's run.
        assert (await cb.post("/control/runs/run-tenant-a/abort", headers=hb)).status_code == 404
        assert RUNTIME_CONTROL._runs["run-tenant-a"].status == "running"
        assert (await ca.post("/control/runs/run-tenant-a/pause", headers=ha)).status_code == 200
        assert RUNTIME_CONTROL._runs["run-tenant-a"].status == "paused"

        # Autopilot proposals filtered by tenant.
        await db.execute(
            "INSERT INTO approval_log (approval_id, session_id, tool_name, tool_input, decision, tenant_id) "
            "VALUES ('p-a', 'ap-a', 'file_write', '{\"secret\":\"alpha-only\"}', 'proposal:pending', 'tenant-a')"
        )
        page_b = await cb.get("/autopilots")
        assert page_b.status_code == 200
        assert "alpha-only" not in page_b.text
        page_a = await ca.get("/autopilots")
        assert "alpha-only" in page_a.text
    RUNTIME_CONTROL.reset()


def test_rate_limiter_enforces_max_keys_cap():
    rl = RateLimiter(max_requests=3, window_sec=60, max_keys=16)
    for i in range(200):
        assert rl.allow(f"10.0.0.{i}") is True
    assert len(rl._hits) <= 16
    assert rl.allow("victim") is True
    assert rl.allow("victim") is True
    assert rl.allow("victim") is True
    assert rl.allow("victim") is False


@pytest.mark.asyncio
async def test_mcp_http_scheme_validation_and_shlex_args(db, monkeypatch):
    reg = MCPRegistry(db)
    bad = await reg.add_server("bad-file", "http", url="file:///etc/passwd")
    assert "error" in bad and "http://" in bad["error"]
    blocked_local = await reg.add_server("bad-local", "http", url="http://localhost:8080/mcp")
    assert "error" in blocked_local and "SSRF" in blocked_local["error"]
    from unittest.mock import patch

    with patch("tools.web._ssrf_guard", return_value=None):
        good = await reg.add_server("good-http", "http", url="https://mcp.example.com/mcp")
    assert good.get("ok") is True

    cfg = _install_auth(monkeypatch, db)
    admin = await UserStore(db, tenant_id="default").upsert_on_login("adm", email="a@ex.com")
    client, hdr = _client_for(cfg.session_secret, admin.id)
    monkeypatch.setattr(MCPRegistry, "load_all", AsyncMock(return_value={"servers": 0, "tools": 0}))
    async with client:
        res = await client.post(
            "/mcp/add",
            data={
                "name": "quoted-stdio",
                "transport": "stdio",
                "command": 'python -m demo --root "/tmp/my dir"',
            },
            headers=hdr,
            follow_redirects=False,
        )
    assert res.status_code == 303
    row = await db.fetchone("SELECT command FROM mcp_servers WHERE name='quoted-stdio'")
    assert row is not None
    assert '"/tmp/my dir"' in row["command"]


@pytest.mark.asyncio
async def test_embed_text_reuses_shared_http_client(monkeypatch):
    fake_resp = MagicMock(status_code=200)
    fake_resp.json.return_value = {"embedding": [0.1, 0.2, 0.3]}
    fake_client = MagicMock()
    fake_client.post = AsyncMock(return_value=fake_resp)

    monkeypatch.setattr("core.llm_client.get_shared_http_client", lambda: fake_client)
    cfg = AppConfig(hybrid_retrieval_enabled=True, ollama_base="http://127.0.0.1:11434")
    vec = await embed_text("hello world", config=cfg)
    assert vec == [0.1, 0.2, 0.3]
    fake_client.post.assert_awaited_once()
