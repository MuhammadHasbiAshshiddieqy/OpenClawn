"""Wave 11 (v1.1.1) deep audit regression & security hardening tests."""

from __future__ import annotations

import asyncio
from decimal import Decimal
import hashlib
import hmac
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from core.background_runner import BackgroundQueueFull, BackgroundTaskRunner
from core.budget import BudgetStatus
from core.conversation import ConversationControl
from core.mcp_client import (
    MCPServerConfig,
    MCPError,
    build_stdio_server_params,
    validate_mcp_env,
)
from core.mcp_registry import MCPRegistry
from core.otlp_exporter import (
    _BG_TASKS,
    build_otlp_span_payload,
    close_otlp_client,
    dispatch_otlp_span_background,
    export_otlp_span,
    parse_otlp_headers,
)
from core.router import Complexity, RouteDecision
from core.turn_planner import apply_budget_downgrade
import infra.config as infra_config
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.postgres_adapter import _normalize_row
from infra.sql_dialect import translate_sql_to_postgres
from infra.users import UserStore
from security.approval import ApprovalGate
from security.auth import SESSION_COOKIE, create_session_token
from security.process_hardening import harden_process
from security.vault import VaultStore
from tools.sandbox import DockerSandbox
from tools.sandbox_image import _validate_requirements
import web.main as wm
from web.security_helpers import build_css_bundle

ROOT = Path(__file__).resolve().parent.parent


async def _fresh_db() -> DatabaseManager:
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
    return db


def test_postgres_decimal_normalization_and_dialect_cast() -> None:
    row = _normalize_row({"days_idle": Decimal("3.25"), "count": 2, "label": "ok"})
    assert isinstance(row["days_idle"], float)
    assert row["days_idle"] == 3.25
    assert row["count"] == 2
    sql_diff = translate_sql_to_postgres(
        "SELECT (julianday('now') - julianday(last_used)) AS days_idle FROM skills"
    )
    assert "::double precision" in sql_diff
    sql_jd = translate_sql_to_postgres("SELECT julianday(created_at) FROM skills")
    assert "::double precision" in sql_jd


def test_sandbox_requirements_hardening_and_dynamic_allowlist(monkeypatch) -> None:
    assert _validate_requirements("requests==2.32.0 # inline") is None
    assert _validate_requirements("requests==2.32.0\t# tab comment") is None
    assert _validate_requirements("${HTTP_PROXY}==1.0") is not None
    assert _validate_requirements("pkg==1.0; os_name=='${FOO}'") is not None
    assert _validate_requirements("# only comment\n   \n# another") is not None

    patched = AppConfig(db_path=":memory:", sandbox_build_allowlist=("requests",))
    monkeypatch.setattr(infra_config, "CONFIG", patched)
    assert _validate_requirements("requests==2.32.0") is None
    assert _validate_requirements("flask==3.0.0") is not None


@pytest.mark.asyncio
async def test_sandbox_build_proxy_env_only_validation_and_redaction(monkeypatch) -> None:
    sb = DockerSandbox()
    secret_proxy = "http://user:s3cr3t@proxy.internal:8080"

    bad_cfg = AppConfig(db_path=":memory:", sandbox_build_proxy="ftp://proxy.internal:21")
    monkeypatch.setattr(infra_config, "CONFIG", bad_cfg)
    inspect_ok = MagicMock()
    inspect_ok.returncode = 1
    inspect_ok.wait = AsyncMock(return_value=1)
    with patch("asyncio.create_subprocess_exec", new=AsyncMock(return_value=inspect_ok)):
        res = await sb.build_project_image("requests==2.32.0\n")
    assert res["ok"] is False
    assert "tidak valid" in (res["error"] or "")

    good_cfg = AppConfig(db_path=":memory:", sandbox_build_proxy=secret_proxy)
    monkeypatch.setattr(infra_config, "CONFIG", good_cfg)
    captured: dict = {}

    async def _fake_exec(*cmd, **kwargs):
        proc = MagicMock()
        if cmd[:3] == ("docker", "image", "inspect"):
            proc.returncode = 1
            proc.wait = AsyncMock(return_value=1)
            return proc
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        proc.returncode = 1
        proc.communicate = AsyncMock(
            return_value=(b"", f"failed via {secret_proxy} and https://alice:pw@reg.io/x".encode())
        )
        return proc

    with patch("asyncio.create_subprocess_exec", new=AsyncMock(side_effect=_fake_exec)):
        res = await sb.build_project_image("requests==2.32.0\n")

    assert res["ok"] is False
    joined_cmd = " ".join(captured["cmd"])
    assert "s3cr3t" not in joined_cmd
    assert secret_proxy not in joined_cmd
    assert "HTTP_PROXY" in captured["cmd"]
    assert captured["env"]["HTTP_PROXY"] == secret_proxy
    assert captured["env"]["HTTPS_PROXY"] == secret_proxy
    assert "s3cr3t" not in res["log_tail"]
    assert "pw@" not in res["log_tail"]
    assert "[redacted-proxy]" in res["log_tail"]


def test_mcp_stdio_env_validation_limits_digest_and_dind(monkeypatch) -> None:
    for bad_key in ("PATH", "HOME", "DOCKER_HOST", "BASH_ENV", "ENV", "NODE_PATH", "GCONV_PATH"):
        assert validate_mcp_env({bad_key: "x"}) is not None
    assert validate_mcp_env({"BAD KEY": "x"}) is not None
    assert validate_mcp_env({"1ABC": "x"}) is not None
    assert validate_mcp_env({"API_KEY_1": "ok"}) is None

    digest = "a" * 64
    img = f"ghcr.io/example/mcp-server:1.0@sha256:{digest}"
    monkeypatch.setenv("DOCKER_HOST", "tcp://docker:2375")
    monkeypatch.setenv("HOME", "/tmp/fakehome")
    dyn_cfg = AppConfig(
        db_path=":memory:",
        mcp_stdio_allowed=True,
        mcp_stdio_docker_image=img,
        sandbox_runtime="runsc",
    )
    monkeypatch.setattr(infra_config, "CONFIG", dyn_cfg)

    cfg = MCPServerConfig(
        name="demo",
        transport="stdio",
        command=["server", "--stdio"],
        env={"API_TOKEN": "supersecret"},
    )
    cmd, args, proc_env = build_stdio_server_params(cfg)
    assert cmd == "docker"
    assert "--memory=256m" in args
    assert "--memory-swap=256m" in args
    assert "--cpus=1" in args
    assert "--pids-limit=64" in args
    assert "--ipc=none" in args
    assert "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m" in args
    assert "--runtime" in args and "runsc" in args
    assert "supersecret" not in " ".join(args)
    assert "-e" in args and "API_TOKEN" in args
    assert proc_env["API_TOKEN"] == "supersecret"
    assert proc_env["DOCKER_HOST"] == "tcp://docker:2375"
    assert proc_env["HOME"] == "/tmp/fakehome"

    bad_img_cfg = AppConfig(
        db_path=":memory:", mcp_stdio_allowed=True, mcp_stdio_docker_image="bad image!"
    )
    with pytest.raises(MCPError):
        build_stdio_server_params(cfg, bad_img_cfg)


@pytest.mark.asyncio
async def test_mcp_registry_validates_command_before_insert() -> None:
    db = await _fresh_db()
    try:
        reg = MCPRegistry(db)
        res = await reg.add_server("bad1", "stdio", command="not-a-list")  # type: ignore[arg-type]
        assert "error" in res
        res2 = await reg.add_server("bad2", "stdio", command=[""])
        assert "error" in res2
        rows = await reg.list_servers()
        assert rows == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_otlp_exporter_w3c_ids_headers_tasks_and_fail_soft() -> None:
    payload = build_otlp_span_payload(
        {"trace_id": "0" * 32, "span_id": "NOT_HEX", "name": "test"}, service_name="svc"
    )
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    assert len(span["traceId"]) == 32 and span["traceId"] != "0" * 32
    assert span["traceId"] == span["traceId"].lower()
    assert len(span["spanId"]) == 16 and span["spanId"] == span["spanId"].lower()

    parsed = parse_otlp_headers("Authorization=Bearer tok,Content-Type=text/plain,Bad Header=x")
    assert parsed == {"Authorization": "Bearer tok"}

    cfg_bad = AppConfig(db_path=":memory:", otlp_endpoint="ftp://user:pw@otel.local/v1/traces")
    assert await export_otlp_span({"name": "x"}, config=cfg_bad) is False

    # Fail-soft when payload builder raises inside export_otlp_span
    cfg_ok = AppConfig(db_path=":memory:", otlp_endpoint="https://otel.example/v1/traces")
    with patch("core.otlp_exporter.build_otlp_span_payload", side_effect=RuntimeError("boom")):
        assert await export_otlp_span({"name": "x"}, config=cfg_ok) is False

    # Background task is tracked in _BG_TASKS
    gate = asyncio.Event()

    async def _slow_export(*args, **kwargs):
        await gate.wait()
        return True

    with patch("core.otlp_exporter.export_otlp_span", side_effect=_slow_export):
        dispatch_otlp_span_background({"name": "bg"}, config=cfg_ok)
        assert len(_BG_TASKS) >= 1
        gate.set()
        await asyncio.sleep(0.05)
    assert not _BG_TASKS
    await close_otlp_client()


@pytest.mark.asyncio
async def test_middleware_early_returns_and_413_include_request_id(monkeypatch) -> None:
    db = await _fresh_db()
    orig_db, orig_cfg = wm.db, wm.CONFIG
    wm.db = db
    wm.CONFIG = AppConfig(db_path=":memory:", auth_token="secret-tok")
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            r401 = await client.post("/skills/import", headers={"X-Request-ID": "req-early-401"})
            assert r401.status_code == 401
            assert r401.headers.get("X-Request-ID") == "req-early-401"
            assert r401.headers.get("X-Content-Type-Options") == "nosniff"
            assert r401.headers.get("X-Frame-Options") == "DENY"

            r403 = await client.post(
                "/skills/import",
                headers={"Origin": "https://evil.example", "X-Request-ID": "req-early-403"},
            )
            assert r403.status_code == 403
            assert r403.headers.get("X-Request-ID") == "req-early-403"
            assert r403.headers.get("X-Frame-Options") == "DENY"

            r413 = await client.post(
                "/skills/import",
                content=b"x" * (2 * 1024 * 1024 + 64),
                headers={"X-Request-ID": "req-413-ok"},
            )
            assert r413.status_code == 413
            assert r413.headers.get("X-Request-ID") == "req-413-ok"
    finally:
        wm.db, wm.CONFIG = orig_db, orig_cfg
        await db.close()


@pytest.mark.asyncio
async def test_approval_gate_fails_closed_when_record_decision_fails() -> None:
    db = await _fresh_db()
    gate = ApprovalGate(db, AppConfig(db_path=":memory:", approval_timeout_sec=5))
    try:
        with patch.object(gate, "_record_decision", new=AsyncMock(return_value=False)):
            wait_task = asyncio.create_task(gate.request("s1", "code_run", {"code": "print(1)"}))
            await asyncio.sleep(0.05)
            pending = gate.pending_list()
            assert len(pending) == 1
            gate.resolve(pending[0]["approval_id"], True)
            assert await wait_task is False
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_background_runner_db_persistence_queue_limit_and_rbac() -> None:
    db = await _fresh_db()
    orig_db, orig_cfg, orig_runner = wm.db, wm.CONFIG, wm.bg_runner
    runner = BackgroundTaskRunner(max_concurrency=1, max_queued=2, db=db)
    wm.db = db
    wm.bg_runner = runner
    auth_cfg = AppConfig(db_path=":memory:", auth_token="admin-tok")
    wm.CONFIG = auth_cfg
    try:
        gate = asyncio.Event()

        async def _hold():
            await gate.wait()
            return {"ok": True}

        j1 = runner.submit("eval", _hold, tenant_id="default", owner_user_id=None)
        j2 = runner.submit("eval", _hold, tenant_id="default", owner_user_id="1")
        with pytest.raises(BackgroundQueueFull):
            runner.submit("eval", _hold, tenant_id="default", owner_user_id="1")

        # Queued cancel triggers on_cancel callback
        cancelled: list[str] = []
        gate.set()
        await asyncio.sleep(0.05)
        await runner.shutdown()

        # Verify DB persistence via fresh runner reading DB
        fresh_runner = BackgroundTaskRunner(max_concurrency=1, db=db)
        persisted = await fresh_runner.get_async(j1["job_id"], tenant_id="default")
        assert persisted is not None and persisted["status"] == "completed"
        jobs_list = await fresh_runner.list_jobs_async(tenant_id="default")
        assert {j["job_id"] for j in jobs_list} >= {j1["job_id"], j2["job_id"]}

        # RBAC: member cannot read unowned job; admin can
        users = UserStore(db)
        admin = await users.upsert_on_login("sub-a1", email="a1@example.com", name="Admin")
        member = await users.upsert_on_login("sub-m1", email="m1@example.com", name="Member")
        m_tok = create_session_token(auth_cfg.session_secret, user_id=member.id)
        a_tok = create_session_token(auth_cfg.session_secret, user_id=admin.id)

        wm.bg_runner = fresh_runner
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            r_mem = await client.get(f"/jobs/{j1['job_id']}", cookies={SESSION_COOKIE: m_tok})
            assert r_mem.status_code == 403
            r_mem_list = await client.get("/jobs", cookies={SESSION_COOKIE: m_tok})
            assert r_mem_list.status_code == 200
            assert all(j["job_id"] != j1["job_id"] for j in r_mem_list.json()["jobs"])

            r_adm = await client.get(f"/jobs/{j1['job_id']}", cookies={SESSION_COOKIE: a_tok})
            assert r_adm.status_code == 200

        # Ensure cancel callback works on queued task
        r2 = BackgroundTaskRunner(max_concurrency=1, max_queued=4, db=db)
        blocker = asyncio.Event()

        async def _block():
            await blocker.wait()
            return {}

        async def _on_cancel():
            cancelled.append("yes")

        r2.submit("webhook", _block, tenant_id="default")
        queued_job = r2.submit(
            "webhook",
            _block,
            tenant_id="default",
            on_cancel=_on_cancel,
        )
        await asyncio.sleep(0.02)
        await r2.shutdown()
        assert r2.get(queued_job["job_id"], tenant_id="default")["status"] == "failed"
        assert cancelled == ["yes"]
    finally:
        wm.db, wm.CONFIG, wm.bg_runner = orig_db, orig_cfg, orig_runner
        await db.close()


@pytest.mark.asyncio
async def test_webhook_atomic_dedup_and_queue_full_503(monkeypatch) -> None:
    monkeypatch.setenv("OPENCLAWN_ENCRYPTION_KEY", "wave11-test-encryption-key-32bytes!")
    db = await _fresh_db()
    orig_db, orig_cfg, orig_runner = wm.db, wm.CONFIG, wm.bg_runner
    wm.db = db
    wm.CONFIG = AppConfig(db_path=":memory:")
    wm.bg_runner = BackgroundTaskRunner(max_concurrency=1, max_queued=5, db=db)
    try:
        secret = "whsec_wave11_test"
        await VaultStore(db).set_secret("HOOK_SECRET_W11", secret)
        await db.execute(
            """INSERT INTO webhook_triggers
               (tenant_id, slug, name, source_type, role, prompt_template, secret_vault_key, enabled)
               VALUES ('default', 'w11-hook', 'Wave 11 Hook', 'github', 'dev', 'Process {{title}}', 'HOOK_SECRET_W11', 1)"""
        )
        body = json.dumps({"title": "ping"}).encode()
        sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        headers = {
            "X-Hub-Signature-256": sig,
            "X-GitHub-Delivery": "deliv-atomic-1",
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            r1, r2 = await asyncio.gather(
                client.post("/hooks/w11-hook?async=1", content=body, headers=headers),
                client.post("/hooks/w11-hook?async=1", content=body, headers=headers),
            )
            statuses = sorted([r1.status_code, r2.status_code])
            assert statuses == [200, 202]
            dup_body = r1.json() if r1.status_code == 200 else r2.json()
            assert dup_body.get("duplicate") is True

            # Queue full -> 503
            full_headers = {**headers, "X-GitHub-Delivery": "deliv-full-1"}
            with patch.object(
                wm.bg_runner, "submit", side_effect=BackgroundQueueFull("queue full")
            ):
                r503 = await client.post(
                    "/hooks/w11-hook?async=1", content=body, headers=full_headers
                )
            assert r503.status_code == 503
        await wm.bg_runner.shutdown()
    finally:
        wm.db, wm.CONFIG, wm.bg_runner = orig_db, orig_cfg, orig_runner
        await db.close()


@pytest.mark.asyncio
async def test_a2a_duplicate_task_id_returns_409() -> None:
    db = await _fresh_db()
    orig_db, orig_cfg, orig_runner = wm.db, wm.CONFIG, wm.bg_runner
    wm.db = db
    wm.CONFIG = AppConfig(db_path=":memory:")
    wm.bg_runner = BackgroundTaskRunner(max_concurrency=2, max_queued=5, db=db)
    try:
        # Pre-seed task_graphs row under another tenant to verify global PK 409
        await db.execute(
            """INSERT INTO task_graphs (id, tenant_id, goal, owner_user_id, session_id, status)
               VALUES ('dup-global-id', 'other-tenant', 'g', NULL, 's', 'running')"""
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            resp = await client.post(
                "/a2a/tasks/send?async=1",
                json={"id": "dup-global-id", "role": "dev", "prompt": "hi"},
            )
            assert resp.status_code == 409
    finally:
        wm.db, wm.CONFIG, wm.bg_runner = orig_db, orig_cfg, orig_runner
        await db.close()


@pytest.mark.asyncio
async def test_task_graph_async_resume_already_running_returns_409() -> None:
    db = await _fresh_db()
    orig_db, orig_cfg, orig_runner = wm.db, wm.CONFIG, wm.bg_runner
    wm.db = db
    wm.CONFIG = AppConfig(db_path=":memory:")
    wm.bg_runner = BackgroundTaskRunner(max_concurrency=2, max_queued=5, db=db)
    try:
        await db.execute(
            """INSERT INTO task_graphs (id, tenant_id, goal, owner_user_id, session_id, status)
               VALUES ('tg-running-1', 'default', 'goal', NULL, 'sess-tg-1', 'running')"""
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            resp = await client.post(
                "/tasks/tg-running-1/resume?async=1",
                headers={"Accept": "application/json"},
            )
            assert resp.status_code == 409
    finally:
        wm.db, wm.CONFIG, wm.bg_runner = orig_db, orig_cfg, orig_runner
        await db.close()


def test_apply_budget_downgrade_process_hardening_css_cache_and_conv_auth(tmp_path) -> None:
    route = RouteDecision(
        provider="anthropic",
        model="claude-sonnet-4-6",
        complexity=Complexity.COMPLEX,
        complexity_score=8,
        reason="complex",
        cost_per_1k=0.015,
        dimensions={},
        soul_upgrade_hit=False,
    )
    status = BudgetStatus(
        daily_spend_usd=10.0,
        daily_budget_usd=5.0,
        utilization_pct=200.0,
        soft_warning=True,
        hard_stopped=True,
        per_role_usd={"dev": 10.0},
        turns_today=5,
        unknown_model_turns=0,
    )
    apply_budget_downgrade(route, status, ("ollama", "gemma4:e4b"))
    assert route.provider == "ollama"
    assert route.model == "gemma4:e4b"
    assert route.cost_per_1k == 0.0
    assert "[budget_downgrade→ollama:gemma4:e4b]" in route.reason

    hard = harden_process()
    assert {"platform", "pr_set_dumpable", "rlimit_core_zero", "skipped"} <= set(hard.keys())

    # CSS cache keyed by directory (multi-dir does not clobber)
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    for name in wm._CSS_BUNDLE_FILES:
        (dir_a / name).write_text("body { color: red; }\n", encoding="utf-8")
        (dir_b / name).write_text("body { color: blue; }\n", encoding="utf-8")
    etag_a, data_a, _ = build_css_bundle(dir_a)
    etag_b, data_b, _ = build_css_bundle(dir_b)
    assert etag_a != etag_b
    assert b"red" in data_a and b"blue" in data_b
    assert dir_a.resolve() in wm._CSS_BUNDLE_CACHE
    assert dir_b.resolve() in wm._CSS_BUNDLE_CACHE

    # conversation_control handler checks tenant + owner
    ctrl = ConversationControl(disconnect_check=AsyncMock(return_value=False))
    wm._conversations["conv-auth-1"] = ctrl
    wm._conversation_tenants["conv-auth-1"] = "tenant-a"
    wm._conversation_owners["conv-auth-1"] = "user-1"
    try:
        wm._handle_conversation_control(
            {
                "action": "stop",
                "session_id": "conv-auth-1",
                "tenant_id": "tenant-b",
                "owner_user_id": "user-1",
                "is_admin": False,
            }
        )
        assert not ctrl._stopped
        wm._handle_conversation_control(
            {
                "action": "stop",
                "session_id": "conv-auth-1",
                "tenant_id": "tenant-a",
                "owner_user_id": "user-2",
                "is_admin": False,
            }
        )
        assert not ctrl._stopped
        wm._handle_conversation_control(
            {
                "action": "stop",
                "session_id": "conv-auth-1",
                "tenant_id": "tenant-a",
                "owner_user_id": "user-1",
                "is_admin": False,
            }
        )
        assert ctrl._stopped
    finally:
        wm._conversations.pop("conv-auth-1", None)
        wm._conversation_tenants.pop("conv-auth-1", None)
        wm._conversation_owners.pop("conv-auth-1", None)


def test_frontend_js_csrf_role_switch_and_escape_guards() -> None:
    chat_js = (ROOT / "web" / "static" / "chat.js").read_text(encoding="utf-8")
    approvals_js = (ROOT / "web" / "static" / "chat-approvals.js").read_text(encoding="utf-8")
    history_js = (ROOT / "web" / "static" / "chat-history.js").read_text(encoding="utf-8")
    ui_js = (ROOT / "web" / "static" / "ui.js").read_text(encoding="utf-8")

    assert chat_js.count("'X-CSRF-Token': CSRF_TOKEN") >= 5
    assert approvals_js.count("'X-CSRF-Token': CSRF_TOKEN") >= 2
    assert chat_js.count("startNewChat();") >= 2
    assert "if (emptyState) emptyState.hidden = false;" in history_js
    assert "setSessionId(sessionId, turnRole);" in history_js
    assert ui_js.count("e.stopImmediatePropagation();") >= 4
