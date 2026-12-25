"""Tests for Custom HTTP Tools engine, registry, SSRF protection, and /tools UI."""

import importlib

import pytest

from core.agent_loop import AgentConfig, AgentLoop
from core.custom_tool_registry import CustomToolRegistry
from core.tool_dispatch import _soul_allows_tool, _trust_mode_exempt
from infra.config import AppConfig
from infra.database import DatabaseManager
from security.vault import Vault
from tools import TOOL_REGISTRY
from tools.custom_tool import CustomHTTPTool, CustomToolSpec, render_request


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "tools_ui.db"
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
        yield c
    CustomToolRegistry._clear_registered()


@pytest.mark.asyncio
async def test_custom_tool_render_mask_and_ssrf(tmp_path):
    spec = CustomToolSpec(
        id=1,
        name="demo_api",
        description="Demo API call",
        method="POST",
        url_template="http://127.0.0.1:9999/items/{item_id}",
        headers={"Authorization": "vault:DEMO_SECRET"},
        body_template='{"q": "{query}"}',
    )
    masked = render_request(spec, {"item_id": "a/b", "query": "hi"}, mask_secrets=True)
    assert masked["url"] == "http://127.0.0.1:9999/items/a%2Fb"
    assert masked["headers"]["Authorization"] == "<vault:DEMO_SECRET>"
    assert masked["body"] == '{"q": "hi"}'

    tool = CustomHTTPTool(spec)
    res = await tool.execute({"item_id": "1"}, Vault())
    assert "error" in res and "SSRF" in res["error"]

    # Trust mode must not bypass custom tools referencing vault: credentials
    TOOL_REGISTRY[tool.name] = tool
    try:
        assert _trust_mode_exempt(tool.name, {}) is True
        assert _soul_allows_tool({"tools": {"allowed": ["custom__*"]}}, tool.name) is True
    finally:
        TOOL_REGISTRY.pop(tool.name, None)


@pytest.mark.asyncio
async def test_custom_tool_registry_crud_and_taint_guard(tmp_path):
    cfg = AppConfig(db_path=str(tmp_path / "ct.db"), workspace_root=str(tmp_path))
    db = DatabaseManager(cfg)
    await db.run_migration("migrations/001_initial.sql")
    try:
        reg = CustomToolRegistry(db)
        created = await reg.create_tool(
            name="status_ping",
            description="Check external status",
            method="GET",
            url_template="https://example.com/status/{env}",
            headers_json='{"X-Token": "vault:MY_TOK"}',
            params_schema_json='{"type":"object","properties":{"env":{"type":"string"}}}',
            allowed_roles=["pm", "dev"],
            requires_approval=False,
        )
        assert created["ok"] is True
        assert "custom__status_ping" in TOOL_REGISTRY

        loop_pm = AgentLoop(AgentConfig(role="pm", session_id="s-pm"), db=db, config=cfg)
        loop_qa = AgentLoop(AgentConfig(role="qa", session_id="s-qa"), db=db, config=cfg)
        assert loop_pm._tool_allowed("custom__status_ping") is True
        assert loop_qa._tool_allowed("custom__status_ping") is False
        # Taint guard requires approval for custom__* after private data read
        loop_pm._private_data_read = True
        assert loop_pm._taint_requires_approval("custom__status_ping") is True

        tid = created["tool"]["id"]
        await reg.set_enabled(tid, False)
        assert "custom__status_ping" not in TOOL_REGISTRY
        await reg.delete_tool(tid)
        assert await reg.list_tools() == []
    finally:
        CustomToolRegistry._clear_registered()
        await db.close()


def test_tools_hub_routes_and_ssrf_dry_run(client):
    page = client.get("/tools")
    assert page.status_code == 200
    assert "spawn_subagent" in page.text

    cr = client.post(
        "/tools/create",
        data={
            "name": "local_probe",
            "description": "Probe localhost (should be blocked)",
            "method": "GET",
            "url_template": "http://127.0.0.1:8000/secret",
            "headers_json": "{}",
            "params_schema_json": '{"type":"object","properties":{}}',
            "allowed_roles": ["dev"],
            "requires_approval": "1",
        },
        headers={"Accept": "application/json"},
    )
    assert cr.status_code == 200
    tool_id = cr.json()["tool"]["id"]

    tr = client.post(
        f"/tools/{tool_id}/test",
        json={"sample_input": {}, "execute": False},
    )
    assert tr.status_code == 400
    assert tr.json().get("ssrf_blocked") is True

    up = client.post(
        f"/tools/{tool_id}/update",
        data={
            "name": "local_probe",
            "description": "Updated desc",
            "method": "GET",
            "url_template": "https://example.com/ok",
            "headers_json": "{}",
            "params_schema_json": '{"type":"object","properties":{}}',
            "allowed_roles": ["dev"],
            "requires_approval": "1",
        },
        headers={"Accept": "application/json"},
    )
    assert up.status_code == 200
    assert up.json()["tool"]["description"] == "Updated desc"

    dl = client.post(f"/tools/{tool_id}/delete", headers={"Accept": "application/json"})
    assert dl.status_code == 200
