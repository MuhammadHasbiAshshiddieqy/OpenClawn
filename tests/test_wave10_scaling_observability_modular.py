"""Wave 10 unit tests covering migrations, PG coordinator, async jobs, OTLP, hardening & splits."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from core.autopilot import AutopilotScheduler
from core.background_runner import BackgroundTaskRunner, wants_async_request
from core.event_bus import RUNTIME_EVENTS
from core.mcp_client import MCPError, MCPServerConfig, build_stdio_server_params
from core.otlp_exporter import build_otlp_span_payload, export_otlp_span, parse_otlp_headers
from core.runtime_control import RuntimeControl
from core.sandbox_reaper import SandboxReaper
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.logging import sanitize_request_id
from infra.migrations import MigrationRunner, discover_migrations
from infra.pg_coordinator import PostgresCoordinator, advisory_lock_key
from security.approval import ApprovalGate
from security.process_hardening import harden_process
from security.question import QuestionGate
from tools.sandbox_image import _validate_requirements
import web.main as wm

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.asyncio
async def test_migration_runner_sqlite_forward_and_idempotent(tmp_path: Path) -> None:
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    try:
        # Doc-only 002_multi_tenant.sql must be skipped, 003_* executed
        discovered = [v for v, _, _ in discover_migrations(ROOT / "migrations")]
        assert "002_multi_tenant" not in discovered
        assert "003_schema_migrations_bootstrap" in discovered

        await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
        applied = await MigrationRunner.list_applied(db)
        versions = {r["version"] for r in applied}
        assert "001_initial" in versions
        assert "003_schema_migrations_bootstrap" in versions

        # Re-run must be idempotent (0 newly applied)
        newly = await MigrationRunner.apply_pending(db, ROOT / "migrations", dialect="sqlite")
        assert newly == []

        # Custom forward migration executes once
        mig_dir = tmp_path / "migs"
        mig_dir.mkdir()
        (mig_dir / "004_custom_idx.sql").write_text(
            "CREATE TABLE IF NOT EXISTS w10_probe (id INTEGER PRIMARY KEY);",
            encoding="utf-8",
        )
        applied_new = await MigrationRunner.apply_pending(db, mig_dir, dialect="sqlite")
        assert applied_new == ["004_custom_idx"]
        assert await MigrationRunner.apply_pending(db, mig_dir, dialect="sqlite") == []
    finally:
        await db.close()


def test_postgres_forward_migrations_syntax_discovery() -> None:
    pg_migs = [v for v, _, _ in discover_migrations(ROOT / "migrations" / "postgres")]
    assert "002_wave9_isolation" in pg_migs
    assert "003_schema_migrations_bootstrap" in pg_migs
    assert pg_migs.index("002_wave9_isolation") < pg_migs.index("003_schema_migrations_bootstrap")


@pytest.mark.asyncio
async def test_pg_coordinator_relay_no_self_echo_and_advisory_locks() -> None:
    class _MockPool:
        def __init__(self, lock_result: bool = True):
            self.lock_result = lock_result
            self.calls: list[tuple] = []

        async def fetchval(self, sql: str, *args):
            self.calls.append((sql, args))
            return self.lock_result

        async def execute(self, sql: str, *args):
            self.calls.append((sql, args))
            return "SELECT 1"

    sent: list[tuple[str, str]] = []
    mock_db = SimpleNamespace(is_postgres=True, _url="postgres://fake", _kv_cache={"k": "v"})
    pool = _MockPool(lock_result=True)

    async def _conn():
        return pool

    mock_db.conn = _conn
    c1 = PostgresCoordinator(
        mock_db, worker_id="w1", notify_fn=lambda ch, raw: sent.append((ch, raw))
    )
    c2 = PostgresCoordinator(mock_db, worker_id="w2")

    # No self-echo
    hits: list[dict] = []
    c1.register_handler("sse_event", lambda p: hits.append(p))
    c1.handle_notification(
        json.dumps({"worker_id": "w1", "kind": "sse_event", "payload": {"x": 1}})
    )
    assert hits == []

    # Peer delivery works
    c2.register_handler("sse_event", lambda p: hits.append(p))
    assert await c1.publish("sse_event", {"topic": "t", "payload": {}, "tenant_id": "default"})
    assert len(sent) == 1
    c2.handle_notification(sent[0][1])
    assert hits == [{"topic": "t", "payload": {}, "tenant_id": "default"}]

    # Cross-worker ApprovalGate & QuestionGate & RuntimeControl resolution
    db_sql = DatabaseManager(AppConfig(db_path=":memory:"))
    await db_sql.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
    try:
        gate = ApprovalGate(db_sql, AppConfig(db_path=":memory:", approval_timeout_sec=5))
        qgate = QuestionGate(AppConfig(db_path=":memory:", approval_timeout_sec=5))
        rc = RuntimeControl()
        c2.register_handler(
            "approval_resolved",
            lambda p: gate.resolve_local(p["approval_id"], bool(p["approved"])),
        )
        c2.register_handler(
            "question_resolved",
            lambda p: qgate.resolve_local(p["question_id"], p["answer"]),
        )
        c2.register_handler("runtime_control", lambda p: rc.apply_remote_event(p, db=mock_db))

        req_task = asyncio.create_task(
            gate.request("s1", "code_run", {"code": "1"}, approval_id="ap-1")
        )
        q_task = asyncio.create_task(qgate.ask("s1", "why?"))
        await asyncio.sleep(0.02)
        q_id = next(iter(qgate._pending.keys()))

        c2.handle_notification(
            json.dumps(
                {
                    "worker_id": "w1",
                    "kind": "approval_resolved",
                    "payload": {"approval_id": "ap-1", "approved": True},
                }
            )
        )
        c2.handle_notification(
            json.dumps(
                {
                    "worker_id": "w1",
                    "kind": "question_resolved",
                    "payload": {"question_id": q_id, "answer": "yes"},
                }
            )
        )
        c2.handle_notification(
            json.dumps(
                {
                    "worker_id": "w1",
                    "kind": "runtime_control",
                    "payload": {"action": "kill_switch", "active": True},
                }
            )
        )
        assert await req_task is True
        assert await q_task == "yes"
        assert rc._kill_switch is True
    finally:
        await db_sql.close()

    # Deterministic 64-bit advisory lock key + scheduler/reaper skip when lock busy
    assert advisory_lock_key("autopilot_scheduler") == advisory_lock_key("autopilot_scheduler")
    busy_db = SimpleNamespace(
        is_postgres=True, conn=AsyncMock(return_value=_MockPool(lock_result=False))
    )
    busy_coord = PostgresCoordinator(busy_db, worker_id="w-busy")
    mock_store = SimpleNamespace(due=AsyncMock(return_value=[{"id": 1}]))
    sched = AutopilotScheduler(
        mock_store, runner=AsyncMock(), config=AppConfig(), coordinator=busy_coord
    )
    assert await sched.run_due_once() == 0
    mock_store.due.assert_not_called()

    reaper = SandboxReaper(
        DatabaseManager(AppConfig(db_path=":memory:")),
        config=AppConfig(db_path=":memory:"),
        coordinator=busy_coord,
    )
    assert await reaper.run_due_once() == {"paused": [], "destroyed": []}


def test_cli_workers_guard_sqlite_vs_postgres(monkeypatch, capsys) -> None:
    import core.cli as cli_mod
    import infra.config as cfg_mod

    monkeypatch.setattr(cfg_mod, "CONFIG", AppConfig(database_url=""))
    args = SimpleNamespace(
        host="127.0.0.1", port=8000, workers=2, reload=False, allow_unsafe_multiworker=False
    )
    assert cli_mod._cmd_serve(args) == 2
    assert "PostgreSQL" in capsys.readouterr().err

    called = {}
    monkeypatch.setattr(cfg_mod, "CONFIG", AppConfig(database_url="postgresql://u:p@localhost/db"))
    monkeypatch.setattr("uvicorn.run", lambda app, **kw: called.update({"app": app, **kw}))
    assert cli_mod._cmd_serve(args) == 0
    assert called["workers"] == 2


@pytest.mark.asyncio
async def test_background_runner_semaphore_and_202_endpoints(monkeypatch) -> None:
    # Semaphore caps concurrency to 2
    runner = BackgroundTaskRunner(max_concurrency=2, max_history=20)
    active = 0
    peak = 0

    async def _job():
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.03)
        active -= 1
        return {"ok": True}

    jobs = [runner.submit("test", _job, tenant_id="t1", owner_user_id="u1") for _ in range(5)]
    assert all(j["status"] == "queued" for j in jobs)
    await asyncio.sleep(0.15)
    assert peak <= 2
    assert runner.get(jobs[0]["job_id"], tenant_id="t1")["status"] == "completed"
    # Tenant isolation on get()
    assert runner.get(jobs[0]["job_id"], tenant_id="t2") is None

    # Request helper detection
    fake_req = SimpleNamespace(query_params={"async": "1"}, headers={})
    assert wants_async_request(fake_req) is True
    assert (
        wants_async_request(SimpleNamespace(query_params={}, headers={"prefer": "respond-async"}))
        is True
    )
    assert (
        wants_async_request(SimpleNamespace(query_params={}, headers={}), {"async": True}) is True
    )
    assert wants_async_request(SimpleNamespace(query_params={}, headers={}), default=False) is False

    # HTTP 202 on /a2a/tasks/send with async=true + GET /jobs/{id} + /evals/run async
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
    orig_db = wm.db
    orig_cfg = wm.CONFIG
    orig_runner = wm.bg_runner
    wm.db = db
    wm.CONFIG = AppConfig(db_path=":memory:", auth_token="")
    wm.bg_runner = runner
    try:

        class _FakeAgent:
            def __init__(self, cfg, **kwargs):
                self.cfg = cfg

            async def run(self, prompt):
                from core.agent_loop import AgentEvent

                yield AgentEvent(type="token", text="async-ok")

        monkeypatch.setattr(wm, "AgentLoop", _FakeAgent)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            r = await client.post(
                "/a2a/tasks/send",
                json={"role": "pm", "prompt": "hi", "async": True},
            )
            assert r.status_code == 202
            data = r.json()
            assert data["accepted"] is True
            assert data["job_id"]
            assert r.headers.get("X-Request-ID")

            await asyncio.sleep(0.05)
            jr = await client.get(f"/jobs/{data['job_id']}")
            assert jr.status_code == 200
            assert jr.json()["status"] == "completed"

            # Eval async 202
            er = await client.post(
                "/evals/run?async=1",
                headers={"Accept": "application/json", "Content-Type": "application/json"},
                json={"role": "pm"},
            )
            assert er.status_code == 202
            assert er.json()["accepted"] is True

            # Bad X-Request-ID is sanitized
            sr = await client.get("/health", headers={"X-Request-ID": "bad\nvalue!!!"})
            assert sr.status_code == 200
            assert sr.headers["X-Request-ID"].startswith("req-")
    finally:
        await runner.shutdown()
        wm.db = orig_db
        wm.CONFIG = orig_cfg
        wm.bg_runner = orig_runner
        await db.close()


@pytest.mark.asyncio
async def test_request_id_sanitization_and_otlp_exporter() -> None:
    assert sanitize_request_id("trace-123.abc_4") == "trace-123.abc_4"
    assert sanitize_request_id("bad id with spaces").startswith("req-")

    assert parse_otlp_headers("Authorization=Bearer tok, X-Org=acme") == {
        "Authorization": "Bearer tok",
        "X-Org": "acme",
    }
    payload = build_otlp_span_payload(
        {
            "provider": "ollama",
            "model": "gemma4:e4b",
            "tokens_in": 12,
            "tokens_out": 34,
            "role": "dev",
            "run_id": "run-1",
            "tenant_id": "default",
            "cost_usd": 0.0,
            "latency_ms": 120,
        },
        service_name="openclawn-test",
    )
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert span["name"] == "agent.turn"
    assert any(a["key"] == "gen_ai.request.model" for a in span["attributes"])

    # Empty endpoint → no-op False
    assert await export_otlp_span({}, AppConfig(otlp_endpoint="")) is False

    # Valid endpoint with mock HTTP transport
    seen: list[dict] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode()))
        return httpx.Response(200, json={"partialSuccess": {}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        ok = await export_otlp_span(
            {"provider": "ollama", "model": "gemma4:e4b"},
            AppConfig(otlp_endpoint="https://otel.example.com/v1/traces"),
            client=client,
        )
    assert ok is True
    assert len(seen) == 1

    # Fail-soft on HTTP 500
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(500))
    ) as client:
        assert (
            await export_otlp_span(
                {"model": "x"},
                AppConfig(otlp_endpoint="https://otel.example.com/v1/traces"),
                client=client,
            )
            is False
        )


def test_enterprise_hardening_process_mcp_stdio_and_sandbox_allowlist() -> None:
    res = harden_process()
    assert "platform" in res

    cfg_denied = AppConfig(mcp_stdio_allowed=False)
    with pytest.raises(MCPError):
        build_stdio_server_params(
            MCPServerConfig(name="fs", transport="stdio", command=["node", "srv.js"]),
            cfg_denied,
        )

    cfg_docker = AppConfig(mcp_stdio_allowed=True, mcp_stdio_docker_image="mcp/fs:1.0")
    cmd, args, _env = build_stdio_server_params(
        MCPServerConfig(
            name="fs", transport="stdio", command=["node", "srv.js"], env={"FOO": "bar"}
        ),
        cfg_docker,
    )
    assert cmd == "docker"
    assert "--read-only" in args
    assert "--network=none" in args
    assert "--cap-drop=ALL" in args
    assert "mcp/fs:1.0" in args

    assert _validate_requirements("requests==2.32.0", allowlist=("requests",)) is None
    err = _validate_requirements("evilpkg==1.0.0", allowlist=("requests",))
    assert err and "OPENCLAWN_SANDBOX_BUILD_ALLOWLIST" in err


def test_monolith_modularization_reexports_and_html_scripts() -> None:
    import core.agent_loop as al
    import core.llm_client as lc
    import infra.i18n as i18n

    # i18n split parity
    assert len(i18n.STRINGS) > 800
    assert i18n.t("nav.chat", "id") == "Obrolan"

    # LLM client re-exports
    for sym in (
        "ThinkTagSplitter",
        "split_system",
        "to_anthropic_messages",
        "to_gemini_contents",
        "to_ollama_tools",
        "to_ollama_messages",
        "to_openai_tools",
        "to_openai_messages",
        "_shared_http_client",
    ):
        assert hasattr(lc, sym), f"Missing core.llm_client.{sym}"

    # Agent loop re-exports
    assert hasattr(al, "build_turn_evidence")
    assert hasattr(al, "maybe_compact_history")
    assert hasattr(al, "AgentLoop")

    # web.main re-exports
    for sym in (
        "_safe_next",
        "_is_secure_request",
        "_is_cross_origin",
        "_build_css_bundle",
        "_SseSafeGZipMiddleware",
        "_BodySizeLimitMiddleware",
        "_sign_flash_message",
        "_verify_flash_message",
        "bg_runner",
    ):
        assert hasattr(wm, sym), f"Missing web.main.{sym}"

    # index.html loads all split chat scripts in safe order
    html = (ROOT / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    order = [
        "/static/chat-markdown.js",
        "/static/chat.js",
        "/static/chat-approvals.js",
        "/static/chat-attachments.js",
        "/static/chat-history.js",
    ]
    positions = [html.index(s) for s in order]
    assert positions == sorted(positions), f"Script order wrong: {positions}"

    # Clean up global broker remote publisher if altered
    RUNTIME_EVENTS.set_remote_publisher(None)


@pytest.mark.asyncio
async def test_async_webhook_concurrent_duplicate_rejected(monkeypatch) -> None:
    import hashlib
    import hmac

    import web.routers.triggers as triggers_mod
    from core.webhook_triggers import WebhookTriggerStore

    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
    runner = BackgroundTaskRunner(max_concurrency=2, max_history=20)
    gate = asyncio.Event()
    started = asyncio.Event()
    orig_db, orig_cfg, orig_runner = wm.db, wm.CONFIG, wm.bg_runner
    wm.db = db
    wm.CONFIG = AppConfig(db_path=":memory:", auth_token="")
    wm.bg_runner = runner
    monkeypatch.setenv("TEST_HOOK_SECRET_W10", "whsec-test-123")
    triggers_mod._INFLIGHT_DELIVERIES.clear()
    try:
        store = WebhookTriggerStore(db)
        await store.create(
            slug="w10-async-dedup",
            name="W10 Dedup",
            source_type="generic",
            role="pm",
            prompt_template="Event {{event_type}}: {{payload}}",
            secret_vault_key="TEST_HOOK_SECRET_W10",
        )

        class _SlowAgent:
            def __init__(self, cfg, **kwargs):
                self.cfg = cfg

            async def run(self, prompt):
                from core.agent_loop import AgentEvent

                started.set()
                await gate.wait()
                yield AgentEvent(type="token", text="done")

        monkeypatch.setattr(wm, "AgentLoop", _SlowAgent)
        body = b'{"hello":"world"}'
        sig = hmac.new(b"whsec-test-123", body, hashlib.sha256).hexdigest()
        headers = {
            "X-OpenClawn-Signature": f"sha256={sig}",
            "X-GitHub-Delivery": "deliv-concurrent-1",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            r1 = await client.post("/hooks/w10-async-dedup?async=1", content=body, headers=headers)
            assert r1.status_code == 202
            await asyncio.wait_for(started.wait(), timeout=2.0)

            # Second delivery while first is still running must be deduplicated immediately.
            r2 = await client.post("/hooks/w10-async-dedup?async=1", content=body, headers=headers)
            assert r2.status_code == 200
            assert r2.json()["duplicate"] is True

            gate.set()
            await asyncio.sleep(0.05)
            assert not triggers_mod._INFLIGHT_DELIVERIES
    finally:
        gate.set()
        await runner.shutdown()
        triggers_mod._INFLIGHT_DELIVERIES.clear()
        wm.db = orig_db
        wm.CONFIG = orig_cfg
        wm.bg_runner = orig_runner
        await db.close()
