"""Wave 7 regression tests covering Adversarial Audit Pass 6 verified findings."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from core.agent_loop import AgentConfig, AgentLoop
from core.budget import CostBudgetGuard
from core.calibration import CalibrationStore
from core.custom_tool_registry import CustomToolRegistry
from core.guardrails_config import GuardrailConfigStore
from core.late_execute import execute_orphan_approval
from core.mcp_client import MCPToolSpec
from core.notifications import NotificationWebhookStore, send_notification
from core.starter_skills import ensure_starter_skills
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.model_registry import _normalize_base_url
from infra.settings import SettingsStore
from infra.sql_dialect import translate_sql_to_postgres
from infra.tenant import CURRENT_TENANT_ID
from infra.users import UserStore
from memory.layers import l4_owner_filter
from security.approval import ApprovalGate
from security.auth import create_session_token
from security.policy_engine import PolicyEngine
from tools import TOOL_REGISTRY, resolve_tool
from tools.custom_tool import CustomHTTPTool, CustomToolSpec
from tools.mcp_tool import MCPTool
from tools.subagent import SpawnSubagentTool
from tools.task_graph_submit import TaskGraphSubmitTool
from web import main as web_main


async def _make_db(tmp_path: Path) -> DatabaseManager:
    db = DatabaseManager(AppConfig(db_path=str(tmp_path / "wave7.db")))
    await db.run_migration("migrations/001_initial.sql")
    return db


@pytest.mark.asyncio
async def test_agent_loop_strips_internal_keys_and_blocks_spoofed_tenant_and_recursion(
    tmp_path: Path,
):
    db = await _make_db(tmp_path)
    cfg = AppConfig(
        db_path=str(tmp_path / "wave7.db"),
        workspace_root=str(tmp_path),
        approval_timeout_sec=2,
    )
    try:
        # Insert secret row in default tenant memory_l1 & verify tenant-b cannot spoof _tenant_id
        await db.execute(
            "INSERT INTO memory_l1 (tenant_id, role, key, value) "
            "VALUES ('default', 'dev', 'secret_k', 'top_secret_val')"
        )
        agent_b = AgentLoop(
            AgentConfig(
                role="dev",
                session_id="sess-b",
                user_id="u-b",
                access_role="admin",
                tenant_id="tenant-b",
                subagent_depth=1,
                task_id="task-parent",
            ),
            db=db,
            config=cfg,
        )
        # Spoofing _tenant_id="default" must NOT reach DbQueryTool or MemorySearchTool
        with patch(
            "infra.config.CONFIG",
            AppConfig(db_path=str(tmp_path / "wave7.db"), auth_token="tok-db"),
        ):
            res_db = await agent_b._execute_tool(
                "db_query",
                {"sql": "SELECT 1 AS ok", "_tenant_id": "default", "_access_role": "admin"},
                bypass_approval=True,
            )
        assert "error" in res_db and "tenant" in res_db["error"].lower()

        res_mem = await agent_b._execute_tool(
            "memory_search",
            {"query": "top_secret", "table": "memory_l1", "_tenant_id": "default"},
        )
        assert "top_secret_val" not in json.dumps(res_mem)

        # Spoofing _tenant_id="default" in report_blocker must write under tenant-b
        await agent_b._execute_tool(
            "report_blocker",
            {"summary": "b blocker", "severity": "low", "_tenant_id": "default"},
        )
        row = await db.fetchone("SELECT tenant_id FROM agent_blockers WHERE summary='b blocker'")
        assert row is not None and row["tenant_id"] == "tenant-b"

        # Spoofing _subagent_depth=0 / _task_id="" cannot bypass task_graph_submit recursion guard
        res_dag = await agent_b._execute_tool(
            "task_graph_submit",
            {
                "goal": "nested",
                "nodes": [{"node_id": "n1", "role": "dev", "prompt": "hi"}],
                "_subagent_depth": 0,
                "_task_id": "",
            },
        )
        assert "error" in res_dag and "rekursif" in res_dag["error"].lower()
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_colliding_custom_and_mcp_tools_resolve_per_tenant(tmp_path: Path):
    db = await _make_db(tmp_path)
    cfg = AppConfig(db_path=str(tmp_path / "wave7.db"), workspace_root=str(tmp_path))
    saved = dict(TOOL_REGISTRY)
    try:
        ct_def = CustomToolRegistry(db, tenant_id="default")
        ct_a = CustomToolRegistry(db, tenant_id="tenant-a")
        assert (
            await ct_def.create_tool(
                name="lookup",
                description="Default lookup",
                method="GET",
                url_template="https://example.com/default",
                headers_json={},
                body_template="",
                params_schema_json={"type": "object", "properties": {}},
                allowed_roles=["dev"],
            )
        )["ok"]
        assert (
            await ct_a.create_tool(
                name="lookup",
                description="Tenant A lookup",
                method="GET",
                url_template="https://example.com/a",
                headers_json={},
                body_template="",
                params_schema_json={"type": "object", "properties": {}},
                allowed_roles=["dev"],
            )
        )["ok"]
        await ct_def.load_all()
        assert "custom__lookup" in TOOL_REGISTRY
        assert "custom__lookup@tenant-a" in TOOL_REGISTRY

        t_def = resolve_tool("custom__lookup", "default")
        t_a = resolve_tool("custom__lookup", "tenant-a")
        assert isinstance(t_def, CustomHTTPTool) and t_def.tenant_id == "default"
        assert isinstance(t_a, CustomHTTPTool) and t_a.tenant_id == "tenant-a"
        assert resolve_tool("custom__lookup", "tenant-b") is None

        agent_a = AgentLoop(
            AgentConfig(role="dev", session_id="sa", tenant_id="tenant-a"), db=db, config=cfg
        )
        assert agent_a._tool_allowed("custom__lookup") is True
        schemas_a = {s["name"]: s["description"] for s in agent_a._tools_for_role()}
        assert "Tenant A lookup" in schemas_a["custom__lookup"]

        # Same for MCPTool colliding key
        TOOL_REGISTRY["mcp__connector__echo@tenant-a"] = MCPTool(
            MCPToolSpec(
                server="connector",
                name="echo",
                description="A echo",
                input_schema={"type": "object"},
            ),
            object(),  # type: ignore[arg-type]
            tenant_id="tenant-a",
        )
        assert resolve_tool("mcp__connector__echo", "tenant-a").tenant_id == "tenant-a"
        assert resolve_tool("mcp__connector__echo", "tenant-b") is None
    finally:
        TOOL_REGISTRY.clear()
        TOOL_REGISTRY.update(saved)
        await db.close()


@pytest.mark.asyncio
async def test_execute_orphan_approval_strips_internal_keys_and_checks_tenant(tmp_path: Path):
    db = await _make_db(tmp_path)
    cfg = AppConfig(db_path=str(tmp_path / "wave7.db"), workspace_root=str(tmp_path))
    gate = ApprovalGate(db, cfg)
    try:
        await db.execute(
            "INSERT INTO chat_sessions (session_id, role, tenant_id) "
            "VALUES ('orphan-b', 'dev', 'tenant-b')"
        )
        await db.execute(
            "INSERT INTO approval_log (session_id, tool_name, tool_input, decision, approval_id, tenant_id) "
            "VALUES ('orphan-b', 'db_query', ?, 'pending', 'apr-b', 'tenant-b')",
            (
                json.dumps(
                    {"sql": "SELECT 1 AS ok", "_tenant_id": "default", "_access_role": "admin"}
                ),
            ),
        )
        tok = CURRENT_TENANT_ID.set("tenant-b")
        try:
            with patch(
                "infra.config.CONFIG",
                AppConfig(db_path=str(tmp_path / "wave7.db"), auth_token="tok-db"),
            ):
                res = await execute_orphan_approval(db, cfg, gate, "apr-b")
        finally:
            CURRENT_TENANT_ID.reset(tok)
        assert res["ok"] is True
        # Spoofed _tenant_id="default" was stripped -> DbQueryTool rejected non-default tenant
        assert "error" in res["result"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_subagent_and_task_graph_intersect_caller_allowed_tools_override(tmp_path: Path):
    db = await _make_db(tmp_path)
    captured_sub: list[AgentConfig] = []

    class _FakeSubLoop:
        def __init__(self, cfg: AgentConfig, **_kw):
            captured_sub.append(cfg)

        async def run(self, _prompt: str):
            from core.agent_loop import AgentEvent

            yield AgentEvent("token", text="done")

    with patch("core.agent_loop.AgentLoop", _FakeSubLoop):
        await SpawnSubagentTool().execute(
            {
                "role": "dev",
                "task": "read file",
                "read_only": False,
                "_session_id": "s1",
                "_role": "dev",
                "_tenant_id": "tenant-sub",
                "_allowed_tools_override": ["file_read", "spawn_subagent"],
            },
            vault=None,
            db=db,
        )
    assert len(captured_sub) == 1
    assert captured_sub[0].tenant_id == "tenant-sub"
    assert captured_sub[0].allowed_tools_override == frozenset({"file_read", "spawn_subagent"})

    captured_exec: dict = {}

    class _FakeExecutor:
        def __init__(self, **kw):
            captured_exec.update(kw)

        async def run(self, **_kw):
            return {"status": "completed", "nodes": {}}

    with patch("core.task_executor.TaskGraphExecutor", _FakeExecutor):
        await TaskGraphSubmitTool().execute(
            {
                "goal": "dag",
                "nodes": [{"node_id": "a", "role": "dev", "prompt": "hi"}],
                "_session_id": "s1",
                "_role": "dev",
                "_tenant_id": "tenant-x",
                "_workspace_override": str(tmp_path),
                "_access_role": "member",
                "_allowed_tools_override": ["file_read", "task_graph_submit"],
            },
            vault=None,
            db=db,
        )
    assert captured_exec["tenant_id"] == "tenant-x"
    assert captured_exec["workspace_override"] == str(tmp_path)
    assert captured_exec["access_role"] == "member"
    assert captured_exec["parent_allowed_tools"] == frozenset({"file_read"})
    await db.close()


@pytest.mark.asyncio
async def test_host_admin_guards_deleted_user_otel_studio_roles_and_openai_reserved(
    tmp_path: Path,
):
    db = await _make_db(tmp_path)
    orig_db = web_main.db
    orig_cfg = web_main.CONFIG
    saved_reg = dict(TOOL_REGISTRY)
    try:
        web_main.db = db
        web_main.CONFIG = AppConfig(
            db_path=str(tmp_path / "wave7.db"),
            workspace_root=str(tmp_path),
            auth_token="tok-w7",
        )
        TOOL_REGISTRY["custom__secret@tenant-a"] = CustomHTTPTool(
            CustomToolSpec(
                id=1,
                name="secret",
                description="A secret",
                method="GET",
                url_template="https://example.com",
                tenant_id="tenant-a",
            )
        )
        u_b = await UserStore(db, tenant_id="tenant-b").upsert_on_login("adm-b", "b@x.com", "B")
        await UserStore(db, tenant_id="tenant-b").set_access_role(u_b.id, "admin")
        sess_b = create_session_token(web_main.CONFIG.session_secret, user_id=u_b.id)
        hdr_b = {
            "Cookie": f"openclawn_session={sess_b}; openclawn_csrf=c7",
            "X-CSRF-Token": "c7",
        }
        # Deleted user holding unexpired signed cookie
        deleted_sess = create_session_token(web_main.CONFIG.session_secret, user_id=999999)
        hdr_deleted = {"Cookie": f"openclawn_session={deleted_sess}"}

        async with AsyncClient(
            transport=ASGITransport(app=web_main.app), base_url="http://test"
        ) as client:
            for ep, payload in (
                ("/control/kill-switch", {"enabled": "1"}),
                ("/mcp/add", {"name": "evil", "transport": "stdio", "command": "id"}),
                ("/mcp/toggle", {"server_id": "1", "enabled": "1"}),
                ("/mcp/delete", {"server_id": "1"}),
            ):
                r = await client.post(ep, data=payload, headers=hdr_b)
                assert r.status_code == 403, f"{ep} -> {r.status_code}"

            # /studio/roles must not enumerate tenant-a tool names to tenant-b
            roles_resp = await client.get("/studio/roles", headers=hdr_b)
            assert roles_resp.status_code == 200
            all_tools = roles_resp.json()["all_tools"]
            assert not any("secret" in t or "@tenant-a" in t for t in all_tools)

            # Deleted user gets 401 on /metrics/otel
            assert (await client.get("/metrics/otel", headers=hdr_deleted)).status_code == 401

            # /v1/chat/completions rejects reserved orphan session ID
            r_v1 = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "openclawn/pm",
                    "session_id": "autopilot-999",
                    "messages": [{"role": "user", "content": "hi"}],
                },
                headers=hdr_b,
            )
            assert r_v1.status_code == 403
    finally:
        TOOL_REGISTRY.clear()
        TOOL_REGISTRY.update(saved_reg)
        web_main.db = orig_db
        web_main.CONFIG = orig_cfg
        await db.close()


@pytest.mark.asyncio
async def test_notifications_ssrf_l4_dialect_policy_approval_and_stores(tmp_path: Path):
    # ModelRegistry SSRF blocks IPv4-mapped, alt IPv4 encodings, IPv4-compat/translated, NAT64, trailing dot
    for bad_url in (
        "http://[::ffff:169.254.169.254]/v1",
        "http://[::169.254.169.254]/v1",
        "http://[::ffff:0:169.254.169.254]/v1",
        "http://[64:ff9b:1::1]/v1",
        "http://metadata.google.internal./v1",
        "http://100.100.100.200/v1",
        "http://2852039166/v1",
        "http://0251.0376.0251.0376/v1",
        "http://0xa9fea9fe/v1",
        "http://169.254.43518/v1",
        "http://metadata\u3002google\u3002internal/v1",
        "http://metadata\uff0egoogle\uff0einternal/v1",
        "http://metadata\uff61google\uff61internal/v1",
        "http://169\u3002254\u3002169\u3002254/v1",
        "http://0xa9\u30020xfe\u30020xa9\u30020xfe/v1",
        "http://0251\u30020376\u30020251\u30020376/v1",
    ):
        with pytest.raises(ValueError):
            _normalize_base_url(bad_url)

    # DNS check blocks hostnames resolving to metadata/link-local
    from infra.model_registry import validate_base_url_dns

    with patch(
        "infra.model_registry.socket.getaddrinfo",
        return_value=[(2, 1, 6, "", ("169.254.169.254", 80))],
    ):
        with pytest.raises(ValueError):
            validate_base_url_dns("https://rebind.example.com/v1")

    # l4_owner_filter tenant-scopes default and named users
    sql_def, params_def = l4_owner_filter("default", tenant_id="default")
    assert "tenant_id != 'default'" in sql_def and params_def == ()
    sql_tb, params_tb = l4_owner_filter("default", tenant_id="tenant-b")
    assert "tenant_id = ?" in sql_tb and params_tb == ("tenant-b",)
    sql_u, params_u = l4_owner_filter("u1", tenant_id="tenant-b")
    assert "owner_user_id = ?" in sql_u and params_u == ("u1", "tenant-b", "tenant-b")

    # sql_dialect ignores INSERT OR IGNORE and ON CONFLICT inside string literals
    pg_lit = translate_sql_to_postgres("SELECT 'INSERT OR IGNORE INTO foo' AS msg")
    assert "ON CONFLICT DO NOTHING" not in pg_lit
    pg_ins = translate_sql_to_postgres(
        "INSERT OR IGNORE INTO t (msg) VALUES ('do not fail on conflict')"
    )
    assert pg_ins.rstrip().endswith("ON CONFLICT DO NOTHING")

    # PolicyEngine path prefix requires segment boundary
    pe = PolicyEngine(
        {"file_write": {"deny_if": [{"field": "path", "op": "not_prefix", "value": "/app/work"}]}}
    )
    assert pe.evaluate("file_write", {"path": "/app/work/file.txt"}).action == "allow"
    assert pe.evaluate("file_write", {"path": "/app/workspace/evil.txt"}).action == "deny"

    db = await _make_db(tmp_path)
    try:
        # send_notification passes hook tenant_id to record_delivery
        store = NotificationWebhookStore(db)

        class _FakeStreamCM:
            async def __aenter__(self):
                r = MagicMock(status_code=200, is_redirect=False, headers={})

                async def _aiter_text():
                    yield "ok"

                r.aiter_text = _aiter_text
                return r

            async def __aexit__(self, *a):
                return False

        fake_http = MagicMock()
        fake_http.stream = MagicMock(return_value=_FakeStreamCM())
        with patch("core.notifications.validate_webhook_url", return_value=None):
            created = await store.create(
                name="Hook A",
                channel_type="generic",
                url="https://hooks.example.com/a",
                events=["approval_pending"],
                tenant_id="acme",
            )
            hook_id = created["id"]
            res = await send_notification(
                db,
                {
                    "id": hook_id,
                    "tenant_id": "acme",
                    "channel_type": "generic",
                    "url": "https://hooks.example.com/a",
                },
                "approval_pending",
                "t",
                "d",
                http_client=fake_http,
            )
        assert res["ok"] is True
        row = await db.fetchone(
            "SELECT last_status FROM notification_webhooks WHERE id=? AND tenant_id='acme'",
            (hook_id,),
        )
        assert row is not None and row["last_status"] == "HTTP 200"

        # CalibrationStore is explicitly host-global; maybe_auto_apply skips non-default tenants
        from security.guardrails import BUILTIN_RAILS

        first_rail = next(iter(BUILTIN_RAILS))
        tok_a = CURRENT_TENANT_ID.set("tenant-a")
        try:
            await CalibrationStore(db)._set_offset(2)
            assert (
                await CalibrationStore(db).maybe_auto_apply(AppConfig(calibration_auto_apply=True))
            )["reason"] == "non_default_tenant"
            await SettingsStore(db).set_budget_config(3.5, 0.8, True)
            await GuardrailConfigStore(db).set_enabled({first_rail: False})
        finally:
            CURRENT_TENANT_ID.reset(tok_a)
        assert await CalibrationStore(db).get_offset() == 2
        budget_a = await CostBudgetGuard(db, AppConfig()).check_today(tenant_id="tenant-a")
        assert budget_a.daily_budget_usd == 3.5
        assert (await GuardrailConfigStore(db, tenant_id="tenant-a").get_enabled())[
            first_rail
        ] is False

        # ApprovalGate cancellation during chain.append marks row cancelled
        gate = ApprovalGate(db, AppConfig(approval_timeout_sec=5))

        async def _cancel_during_append(*_a, **_kw):
            raise asyncio.CancelledError

        with patch.object(gate.chain, "append", side_effect=_cancel_during_append):
            with pytest.raises(asyncio.CancelledError):
                await gate.request("s-cancel", "file_write", {"path": "x"}, approval_id="apr-c1")
        row_c = await db.fetchone("SELECT decision FROM approval_log WHERE approval_id='apr-c1'")
        assert row_c is not None and row_c["decision"] == "cancelled"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_starter_skills_advances_postgres_sequence():
    executed: list[str] = []

    class _FakePG:
        dialect = "postgres"

        async def fetchone(self, *_a, **_kw):
            return None

        async def execute(self, sql: str, *_a, **_kw):
            executed.append(sql)
            res = MagicMock()
            res.rowcount = 1
            return res

    await ensure_starter_skills(_FakePG(), force=True)
    assert any("setval(pg_get_serial_sequence('skills', 'id')" in s for s in executed)


def test_pass6_frontend_fixes_present():
    tasks = Path("web/templates/tasks.html").read_text(encoding="utf-8")
    assert tasks.count("resumeBtn.addEventListener('click'") == 1

    metrics = Path("web/templates/metrics.html").read_text(encoding="utf-8")
    assert "var(--ok" not in metrics and "var(--green)" in metrics

    skills = Path("web/templates/skills.html").read_text(encoding="utf-8")
    assert "{% elif is_admin %}" in skills
    assert "{% if can_edit %}" in skills

    activity = Path("web/templates/activity.html").read_text(encoding="utf-8")
    assert "{% if can_edit %}" in activity

    settings = Path("web/templates/settings.html").read_text(encoding="utf-8")
    assert settings.count("{{ 'disabled' if not is_admin else '' }}") >= 4

    chat_js = Path("web/static/chat.js").read_text(encoding="utf-8")
    assert "let guardrailBlocked = false;" in chat_js
    assert chat_js.count("if (!guardrailBlocked) flushMarkdownRender") == 3
    assert "form.session_id.value === mySessionId" in chat_js
    assert "if (form.session_id.value === mySessionId) finalizeBody(currentBody);" in chat_js
    assert "_rafPending.get(currentBody)" in chat_js

    agent_loop_src = Path("core/agent_loop.py").read_text(encoding="utf-8")
    assert "TOOL_REGISTRY.get(pending_tool.tool_name)" not in agent_loop_src
    assert "TOOL_REGISTRY.get(pt.tool_name)" not in agent_loop_src
