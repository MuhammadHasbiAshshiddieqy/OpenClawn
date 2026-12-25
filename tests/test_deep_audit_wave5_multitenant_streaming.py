"""Wave 5 deep audit regression tests: multi-tenant stores, tools/MCP isolation,
QuestionGate scoping, conversation control bounds, reserved session prefixes,
early SSE close handling, and prompt deletion ownership."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import patch

import aiosqlite
import pytest
from httpx import ASGITransport, AsyncClient

from core.agent_loop import AgentConfig, AgentEvent, AgentLoop
from core.compliance import ComplianceReporter
from core.conversation import ConversationControl
from core.custom_tool_registry import CustomToolRegistry
from core.guardrails_config import GuardrailConfigStore
from core.mcp_registry import MCPRegistry
from core.prompt_library import PromptTemplateStore
from core.router_config import RouterConfigStore
from core.router import Complexity
from security.guardrails import BUILTIN_RAILS
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.model_registry import ModelRegistry
from infra.settings import SettingsStore
from infra.tenant import CURRENT_TENANT_ID
from security.question import QuestionGate
from security.vault import encrypt_secret
from tools import TOOL_REGISTRY
from tools.custom_tool import CustomHTTPTool, CustomToolSpec
from tools.mcp_tool import MCPTool
from web import main as web_main


async def _make_db(tmp_path: Path) -> DatabaseManager:
    db = DatabaseManager(AppConfig(db_path=str(tmp_path / "wave5.db")))
    await db.run_migration("migrations/001_initial.sql")
    return db


@pytest.mark.asyncio
async def test_settings_and_dependent_stores_are_tenant_isolated(tmp_path: Path):
    db = await _make_db(tmp_path)
    try:
        tok_a = CURRENT_TENANT_ID.set("tenant-a")
        try:
            sa = SettingsStore(db)
            await sa.set_model_override("ollama", "model-a")
            await sa.set_budget_config(1.25, 0.5, True)
            first_rail = next(iter(BUILTIN_RAILS))
            await GuardrailConfigStore(db).set_enabled({first_rail: False})
            await RouterConfigStore(db).set_map(
                {Complexity.SIMPLE.value: {"provider": "ollama", "model": "a-fast"}}
            )
            await ModelRegistry(db).add_model(
                provider="openai_compat",
                model="m-a",
                label="Model A",
                base_url="https://example.com/v1",
                api_key_vault="LLM_A_KEY",
            )
        finally:
            CURRENT_TENANT_ID.reset(tok_a)

        tok_b = CURRENT_TENANT_ID.set("tenant-b")
        try:
            sb = SettingsStore(db)
            assert await sb.get_model_override() is None
            budget_b = await sb.get_budget_config()
            assert budget_b["daily_budget_usd"] != 1.25
            assert (await GuardrailConfigStore(db).get_enabled())[first_rail] is True
            assert await RouterConfigStore(db).is_overridden() is False
            assert await ModelRegistry(db).list_custom() == []
        finally:
            CURRENT_TENANT_ID.reset(tok_b)

        tok_def = CURRENT_TENANT_ID.set("default")
        try:
            assert await SettingsStore(db).get_model_override() is None
        finally:
            CURRENT_TENANT_ID.reset(tok_def)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_custom_tools_and_mcp_servers_tenant_isolation_and_agbom(tmp_path: Path):
    db = await _make_db(tmp_path)
    saved_registry = dict(TOOL_REGISTRY)
    try:
        ct_a = CustomToolRegistry(db, tenant_id="tenant-a")
        res_a = await ct_a.create_tool(
            name="ping",
            description="Tenant A ping",
            method="GET",
            url_template="https://example.com/a",
            headers_json={},
            body_template="",
            params_schema_json={"type": "object", "properties": {}},
            allowed_roles=["dev"],
        )
        assert res_a["ok"], res_a

        ct_b = CustomToolRegistry(db, tenant_id="tenant-b")
        res_b = await ct_b.create_tool(
            name="ping",
            description="Tenant B ping",
            method="GET",
            url_template="https://example.com/b",
            headers_json={},
            body_template="",
            params_schema_json={"type": "object", "properties": {}},
            allowed_roles=["dev"],
        )
        assert res_b["ok"], res_b

        assert len(await ct_a.list_tools()) == 1
        assert (await ct_a.list_tools())[0]["description"] == "Tenant A ping"
        assert len(await ct_b.list_tools()) == 1
        assert (await ct_b.list_tools())[0]["description"] == "Tenant B ping"
        assert await ct_a.get_tool(res_b["tool"]["id"]) is None

        # load_all registers both colliding names without overwriting tenant A
        await ct_a.load_all()
        custom_entries = [t for t in TOOL_REGISTRY.values() if isinstance(t, CustomHTTPTool)]
        assert {"tenant-a", "tenant-b"}.issubset({t.tenant_id for t in custom_entries})

        # Cross-tenant execute is blocked
        spec_a = CustomToolSpec(
            id=1,
            name="cross_test",
            description="d",
            method="GET",
            url_template="https://example.com",
            headers={},
            body_template="",
            params_schema={"type": "object", "properties": {}},
            allowed_roles=["dev"],
            tenant_id="tenant-a",
        )
        out = await CustomHTTPTool(spec_a).execute({"_tenant_id": "tenant-b"}, vault=None)
        assert "error" in out

        # AgentLoop._tool_allowed blocks cross-tenant custom/MCP tools
        cfg = AppConfig(db_path=str(tmp_path / "wave5.db"), workspace_root=str(tmp_path))
        agent_b = AgentLoop(
            AgentConfig(role="dev", session_id="s-b", tenant_id="tenant-b"),
            db=db,
            config=cfg,
        )
        tool_a = CustomHTTPTool(spec_a)
        TOOL_REGISTRY[tool_a.name] = tool_a
        assert agent_b._tool_allowed(tool_a.name) is False
        agent_a = AgentLoop(
            AgentConfig(role="dev", session_id="s-a", tenant_id="tenant-a"),
            db=db,
            config=cfg,
        )
        assert agent_a._tool_allowed(tool_a.name) is True

        # MCP servers isolation + execute tenant guard
        mr_a = MCPRegistry(db, tenant_id="tenant-a")
        mr_b = MCPRegistry(db, tenant_id="tenant-b")
        with patch("tools.web._ssrf_guard", return_value=None):
            assert (
                await mr_a.add_server(
                    name="shared",
                    transport="http",
                    url="https://mcp-a.example.com",
                )
            )["ok"]
            assert (
                await mr_b.add_server(
                    name="shared",
                    transport="http",
                    url="https://mcp-b.example.com",
                )
            )["ok"]
        assert len(await mr_a.list_servers()) == 1
        assert (await mr_a.list_servers())[0]["url"] == "https://mcp-a.example.com"
        assert (await mr_b.list_servers())[0]["url"] == "https://mcp-b.example.com"

        from core.mcp_client import MCPToolSpec

        mcp_tool = MCPTool(
            MCPToolSpec(
                server="connector",
                name="echo",
                description="echo",
                input_schema={"type": "object"},
            ),
            object(),  # type: ignore[arg-type]
            tenant_id="tenant-a",
        )
        mcp_err = await mcp_tool.execute({"_tenant_id": "tenant-b"}, vault=None)
        assert "error" in mcp_err
        TOOL_REGISTRY[mcp_tool.name] = mcp_tool
        assert agent_b._tool_allowed(mcp_tool.name) is False
        assert agent_a._tool_allowed(mcp_tool.name) is True

        # Compliance AGBOM filters mcp_servers & custom_tools per tenant
        with patch("tools.web._ssrf_guard", return_value=None):
            assert (
                await mr_a.add_server(
                    name="only_a",
                    transport="http",
                    url="https://only-a.example.com",
                )
            )["ok"]
        assert (
            await ct_b.create_tool(
                name="only_b",
                description="Tenant B only",
                method="GET",
                url_template="https://example.com/only-b",
                headers_json={},
                body_template="",
                params_schema_json={"type": "object", "properties": {}},
                allowed_roles=["dev"],
            )
        )["ok"]
        agbom_a = await ComplianceReporter(db, cfg).build_agbom(tenant_id="tenant-a")
        assert {s["name"] for s in agbom_a["mcp_servers"]} == {"shared", "only_a"}
        assert {t["name"] for t in agbom_a["custom_tools"]} == {"ping"}
    finally:
        TOOL_REGISTRY.clear()
        TOOL_REGISTRY.update(saved_registry)
        await db.close()


@pytest.mark.asyncio
async def test_legacy_sqlite_rebuild_adds_tenant_id_to_mcp_and_custom_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_file = tmp_path / "legacy.db"
    async with aiosqlite.connect(db_file) as conn:
        await conn.executescript(
            """
            CREATE TABLE mcp_servers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                transport TEXT NOT NULL,
                command TEXT DEFAULT '[]',
                url TEXT DEFAULT '',
                env TEXT DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT DEFAULT (datetime('now'))
            );
            INSERT INTO mcp_servers (name, transport, url, env)
            VALUES ('old_mcp', 'http', 'https://legacy.example.com', ?);

            CREATE TABLE custom_tools (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL,
                method TEXT NOT NULL DEFAULT 'GET',
                url_template TEXT NOT NULL,
                headers_json TEXT NOT NULL DEFAULT '{}',
                body_template TEXT NOT NULL DEFAULT '',
                params_schema_json TEXT NOT NULL DEFAULT '{}',
                allowed_roles_json TEXT NOT NULL DEFAULT '[]',
                timeout_sec INTEGER NOT NULL DEFAULT 20,
                requires_approval INTEGER NOT NULL DEFAULT 1,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
            INSERT INTO custom_tools (name, description, url_template)
            VALUES ('old_tool', 'legacy tool', 'https://legacy.example.com/t');
            """,
        )
        await conn.commit()

    from cryptography.fernet import Fernet

    monkeypatch.setenv("OPENCLAWN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db = DatabaseManager(AppConfig(db_path=str(db_file)))
    try:
        await db.run_migration("migrations/001_initial.sql")
        mcp_row = await db.fetchone("SELECT tenant_id, name FROM mcp_servers WHERE name='old_mcp'")
        assert mcp_row["tenant_id"] == "default"
        ct_row = await db.fetchone("SELECT tenant_id, name FROM custom_tools WHERE name='old_tool'")
        assert ct_row["tenant_id"] == "default"
        # Same name can now be created in another tenant!
        res = await CustomToolRegistry(db, tenant_id="other").create_tool(
            name="old_tool",
            description="other tenant tool",
            method="GET",
            url_template="https://other.example.com/t",
            headers_json={},
            body_template="",
            params_schema_json={"type": "object", "properties": {}},
            allowed_roles=["dev"],
        )
        assert res["ok"], res
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_question_gate_tenant_and_owner_isolation():
    cfg = AppConfig(approval_timeout_sec=5)
    gate = QuestionGate(cfg)
    task = asyncio.create_task(
        gate.ask("sess-1", "Continue?", tenant_id="tenant-a", owner_user_id="u1")
    )
    await asyncio.sleep(0)

    # Wrong tenant cannot see or resolve
    assert gate.pending_list("sess-1", tenant_id="tenant-b") == []
    assert (
        gate.resolve_by_session("sess-1", "no", tenant_id="tenant-b", owner_user_id="u1") is False
    )
    # Wrong owner cannot resolve
    assert (
        gate.resolve_by_session(
            "sess-1", "no", tenant_id="tenant-a", owner_user_id="u2", strict_ownership=True
        )
        is False
    )
    # Right tenant + owner succeeds
    assert (
        gate.resolve_by_session(
            "sess-1", "yes", tenant_id="tenant-a", owner_user_id="u1", strict_ownership=True
        )
        is True
    )
    assert await task == "yes"


@pytest.mark.asyncio
async def test_conversation_interjection_cap():
    ctrl = ConversationControl()
    for i in range(30):
        ctrl.add_interjection(f"msg-{i}")
    popped = []
    while True:
        item = ctrl.pop_interjection()
        if item is None:
            break
        popped.append(item)
    assert len(popped) == 20
    assert popped[0] == "msg-0"
    assert popped[-1] == "msg-19"


@pytest.mark.asyncio
async def test_prompt_store_strict_ownership_blocks_deleting_shared(tmp_path: Path):
    db = await _make_db(tmp_path)
    try:
        store = PromptTemplateStore(db, tenant_id="default")
        created = await store.create(
            slug="shared-prompt",
            title="Shared Prompt",
            content="Hello world",
            owner_user_id=None,
        )
        pid = created["id"]
        assert (
            await store.delete(pid, owner_user_id="u1", is_admin=False, strict_ownership=True)
            is False
        )
        assert (
            await store.delete(pid, owner_user_id="u1", is_admin=True, strict_ownership=True)
            is True
        )
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_chat_routes_reserved_prefixes_cross_tenant_converse_and_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db = await _make_db(tmp_path)
    orig_db = web_main.db
    orig_cfg = web_main.CONFIG
    orig_convs = dict(web_main._conversations)
    orig_owners = dict(web_main._conversation_owners)
    orig_tenants = dict(web_main._conversation_tenants)
    try:
        web_main.db = db
        web_main.CONFIG = AppConfig(
            db_path=str(tmp_path / "wave5.db"),
            workspace_root=str(tmp_path),
            auth_token="tok-test",
        )
        # Seed active conversation owned by tenant-a
        ctrl = ConversationControl()
        web_main._conversations["live-conv"] = ctrl
        web_main._conversation_owners["live-conv"] = None
        web_main._conversation_tenants["live-conv"] = "tenant-a"

        # Add a tenant-b user session
        from infra.users import UserStore
        from security.auth import create_session_token

        users = UserStore(db, tenant_id="tenant-b")
        u_b = await users.upsert_on_login("sub-b", "b@example.com", "User B")
        await users.set_access_role(u_b.id, "member")
        sess_b = create_session_token(web_main.CONFIG.session_secret, user_id=u_b.id)

        headers = {"Cookie": f"openclawn_session={sess_b}"}
        async with AsyncClient(
            transport=ASGITransport(app=web_main.app), base_url="http://test"
        ) as client:
            # Reserved orphan session IDs are forbidden
            for sid in ("autopilot-123", "a2a-abc", "hook-99", "mcp-xyz"):
                r = await client.get(f"/chat-sessions/{sid}/turns", headers=headers)
                assert r.status_code == 403, f"{sid} -> {r.status_code}"

            # Cross-tenant interject / stop forbidden
            r_int = await client.post(
                "/converse/interject",
                data={"session_id": "live-conv", "message": "hijack"},
                headers=headers,
            )
            assert r_int.status_code == 403
            r_stop = await client.post(
                "/converse/stop",
                data={"session_id": "live-conv"},
                headers=headers,
            )
            assert r_stop.status_code == 403

            # Non-default tenant /workspace/download without session_id forbidden
            secret_file = tmp_path / "host_secret.txt"
            secret_file.write_text("top secret", encoding="utf-8")
            r_dl = await client.get(
                "/workspace/download",
                params={"path": "host_secret.txt"},
                headers=headers,
            )
            assert r_dl.status_code == 403

            # Empty session_id gets replaced with UUID rather than ""
            class _FakeLoop:
                def __init__(self, cfg, **_kw):
                    self.cfg = cfg

                async def run(self, _msg, **_kw):
                    yield AgentEvent("token", text="hi")

            with patch.object(web_main, "AgentLoop", _FakeLoop):
                r_chat = await client.post(
                    "/chat/stream",
                    data={"role": "pm", "session_id": "   ", "message": "hello"},
                    headers=headers,
                )
            assert r_chat.status_code == 200
            assert "event: done" in r_chat.text
            row = await db.fetchone("SELECT session_id FROM chat_sessions LIMIT 1")
            assert row is not None and row["session_id"].strip() != ""
    finally:
        web_main._conversations.clear()
        web_main._conversations.update(orig_convs)
        web_main._conversation_owners.clear()
        web_main._conversation_owners.update(orig_owners)
        web_main._conversation_tenants.clear()
        web_main._conversation_tenants.update(orig_tenants)
        web_main.db = orig_db
        web_main.CONFIG = orig_cfg
        await db.close()


@pytest.mark.asyncio
async def test_legacy_mcp_encrypted_env_preserved_and_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from cryptography.fernet import Fernet

    monkeypatch.setenv("OPENCLAWN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db = await _make_db(tmp_path)
    try:
        enc = encrypt_secret('{"API_KEY": "abc"}')
        await db.execute(
            "INSERT INTO mcp_servers (tenant_id, name, transport, url, env, enabled) "
            "VALUES ('default', 'enc_srv', 'http', 'https://enc.example.com', ?, 1)",
            (enc,),
        )
        rows = await MCPRegistry(db, tenant_id="default").list_servers()
        assert len(rows) == 1
        assert rows[0]["has_env"] is True
        assert "env" not in rows[0]
        assert await MCPRegistry(db, tenant_id="other").list_servers() == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_early_sse_close_does_not_crash_on_generator_exit_and_cleans_up(
    tmp_path: Path,
):
    db = await _make_db(tmp_path)
    orig_db = web_main.db
    orig_cfg = web_main.CONFIG
    orig_convs = dict(web_main._conversations)
    orig_owners = dict(web_main._conversation_owners)
    orig_tenants = dict(web_main._conversation_tenants)
    try:
        web_main.db = db
        web_main.CONFIG = AppConfig(
            db_path=str(tmp_path / "wave5.db"),
            workspace_root=str(tmp_path),
        )

        class _SlowLoop:
            def __init__(self, cfg, **_kw):
                self.cfg = cfg

            async def run(self, _msg, **_kw):
                yield AgentEvent("token", text="first")
                await asyncio.sleep(5)
                yield AgentEvent("token", text="second")

        class _SlowOrch:
            def __init__(self, **_kw):
                pass

            async def run(self, _msg):
                from core.conversation import ConversationEvent

                yield ConversationEvent("token", role="pm", text="first")
                await asyncio.sleep(5)

        with (
            patch.object(web_main, "AgentLoop", _SlowLoop),
            patch.object(web_main, "ConversationOrchestrator", _SlowOrch),
        ):
            from web.routers.chat import chat_stream, converse_stream
            from starlette.requests import Request

            async def _make_req(data: dict) -> Request:
                body = "&".join(f"{k}={v}" for k, v in data.items()).encode()
                sent = False

                async def receive():
                    nonlocal sent
                    if not sent:
                        sent = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    return {"type": "http.disconnect"}

                return Request(
                    {
                        "type": "http",
                        "method": "POST",
                        "path": "/",
                        "headers": [(b"content-type", b"application/x-www-form-urlencoded")],
                    },
                    receive,
                )

            resp_chat = await chat_stream(
                await _make_req({"role": "pm", "session_id": "early-c", "message": "hi"})
            )
            it = resp_chat.body_iterator
            first = await it.__anext__()
            assert "first" in first
            await it.aclose()

            resp_conv = await converse_stream(
                await _make_req(
                    {
                        "pattern": "pipeline",
                        "participants": "pm",
                        "session_id": "early-v",
                        "message": "hi",
                    }
                )
            )
            it2 = resp_conv.body_iterator
            first2 = await it2.__anext__()
            assert "first" in first2
            await it2.aclose()
            assert "early-v" not in web_main._conversations
            assert "early-v" not in web_main._conversation_owners
            assert "early-v" not in web_main._conversation_tenants
    finally:
        web_main._conversations.clear()
        web_main._conversations.update(orig_convs)
        web_main._conversation_owners.clear()
        web_main._conversation_owners.update(orig_owners)
        web_main._conversation_tenants.clear()
        web_main._conversation_tenants.update(orig_tenants)
        web_main.db = orig_db
        web_main.CONFIG = orig_cfg
        await db.close()
