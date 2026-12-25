"""Package 3/4 tests: Governed MCP Server (#2) & SSRF-guarded Outbound Alert Webhooks (#3)."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import replace

import httpx
import pytest

import core.mcp_server as mcp_srv
import core.notifications as notif_mod
import web.main as wm
from core.agent_loop import AgentEvent
from core.cli import build_parser
from core.notifications import (
    NotificationWebhookStore,
    dispatch_event,
    format_notification_payload,
    send_notification,
    validate_webhook_url,
)
from core.runtime_control import RUNTIME_CONTROL
from infra.database import DatabaseManager
from security.approval import ApprovalGate


@pytest.mark.asyncio
async def test_mcp_server_tools_and_security_invariants(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_mcp.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    captured: list[dict] = []

    class FakeAgentLoop:
        def __init__(self, cfg, db=None, config=None):
            self.cfg = cfg

        async def run(self, prompt):
            captured.append({"cfg": self.cfg, "prompt": prompt})
            yield AgentEvent(type="token", text="MCP response ok")
            yield AgentEvent(
                type="usage",
                usage={"event_id": 7, "tokens_in": 5, "tokens_out": 3, "cost_usd": 0.0},
            )

    monkeypatch.setattr(mcp_srv, "AgentLoop", FakeAgentLoop)
    try:
        # Ensure Server object builds cleanly with all 5 governed tools
        server = mcp_srv.build_mcp_server(test_db, config=wm.CONFIG)
        assert server.name == "openclawn"
        assert {t.name for t in mcp_srv.MCP_TOOLS_SPEC} == {
            "openclawn_list_roles",
            "openclawn_policy_test",
            "openclawn_audit_verify",
            "openclawn_memory_search",
            "openclawn_run_role",
        }

        # 1. list_roles
        roles_res = await mcp_srv.execute_mcp_tool(test_db, wm.CONFIG, "openclawn_list_roles", {})
        assert roles_res["ok"] is True
        role_names = {r["role"] for r in roles_res["roles"]}
        assert {"pm", "dev", "qa", "data", "security"}.issubset(role_names)

        # 2. policy_test (code_run requires approval; security is read-only)
        pol_res = await mcp_srv.execute_mcp_tool(
            test_db,
            wm.CONFIG,
            "openclawn_policy_test",
            {"role": "dev", "tool": "code_run", "tool_input": {"code": "print(1)"}},
        )
        assert pol_res["ok"] is True
        assert pol_res["effective_decision"] == "require_approval"

        # 3. audit_verify
        audit_res = await mcp_srv.execute_mcp_tool(test_db, wm.CONFIG, "openclawn_audit_verify", {})
        assert audit_res["ok"] is True

        # 4. memory_search (seeded skill + unknown role rejection)
        await test_db.execute(
            "INSERT INTO skills (role, skill_name, skill_content, visibility) VALUES (?, ?, ?, ?)",
            ("dev", "git-triage", "Use git status triage before commit", "shared"),
        )
        mem_res = await mcp_srv.execute_mcp_tool(
            test_db,
            wm.CONFIG,
            "openclawn_memory_search",
            {"role": "dev", "query": "triage", "table": "skills"},
        )
        assert mem_res["ok"] is True
        assert mem_res["count"] == 1

        bad_mem = await mcp_srv.execute_mcp_tool(
            test_db,
            wm.CONFIG,
            "openclawn_memory_search",
            {"role": "ghost-role", "query": "x"},
        )
        assert bad_mem["ok"] is False

        # 5. run_role (ALWAYS autopilot=True & trust_mode=False)
        run_res = await mcp_srv.execute_mcp_tool(
            test_db,
            wm.CONFIG,
            "openclawn_run_role",
            {"role": "pm", "prompt": "Plan sprint 1"},
        )
        assert run_res["ok"] is True
        assert run_res["response"] == "MCP response ok"
        assert captured[-1]["cfg"].autopilot is True
        assert captured[-1]["cfg"].trust_mode is False

        # CLI parser accepts `openclawn mcp-serve`
        args = build_parser().parse_args(["mcp-serve", "--db", "/tmp/x.db"])
        assert args.command == "mcp-serve"
        assert args.db == "/tmp/x.db"
    finally:
        await test_db.close()


def test_notification_url_ssrf_and_formatters(monkeypatch):
    # Block localhost / private / metadata / invalid schemes
    for bad in (
        "http://127.0.0.1:8000/hook",
        "http://localhost:11434/api/chat",
        "http://169.254.169.254/latest/meta-data/",
        "file:///etc/passwd",
        "ftp://example.com/hook",
    ):
        assert validate_webhook_url(bad) is not None

    # Allow public IP literal
    assert validate_webhook_url("https://93.184.216.34/webhook") is None

    slack = format_notification_payload("slack", "kill_switch", "Halt", "Activated", {"n": 2})
    assert "blocks" in slack and slack["text"].startswith("[OpenCLAWN")

    discord = format_notification_payload(
        "discord", "budget_alert", "Budget", "80% reached", {"usd": 4.0}
    )
    assert discord["embeds"][0]["title"] == "Budget"

    generic = format_notification_payload("generic", "approval_pending", "Approve", "code_run")
    assert generic["source"] == "openclawn"
    assert generic["event_type"] == "approval_pending"


@pytest.mark.asyncio
async def test_notification_store_delivery_hmac_and_hooks(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_notif.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(notif_mod, "_ssrf_guard", lambda _url: None)
    try:
        store = NotificationWebhookStore(test_db)

        # Reject restricted OPENCLAWN_* Vault key
        bad_key = await store.create(
            name="Bad",
            channel_type="generic",
            url="https://93.184.216.34/hook",
            events=["kill_switch"],
            secret_vault_key="OPENCLAWN_AUTH_TOKEN",
        )
        assert bad_key["ok"] is False

        # Provide allowed HMAC secret via env fallback read by Vault.get()
        monkeypatch.setenv("ALERT_HMAC_KEY", "super-secret-key")

        created = await store.create(
            name="Ops Hook",
            channel_type="slack",
            url="https://93.184.216.34/hook",
            events=["approval_pending", "autopilot_proposal", "kill_switch"],
            secret_vault_key="ALERT_HMAC_KEY",
        )
        assert created["ok"] is True
        hook = await store.get_by_id(created["id"])
        assert hook is not None

        # Dry-run test produces signed payload without HTTP traffic
        dry = await send_notification(
            test_db, hook, "approval_pending", "Dry Test", "No send", {"k": 1}, dry_run=True
        )
        assert dry["ok"] is True
        assert dry["ssrf_ok"] is True
        assert dry["secret_configured"] is True
        assert dry["signature_header_present"] is True
        assert "blocks" in dry["payload"]

        # Live delivery via mock transport verifies HMAC signature header & DB status update
        seen_req: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen_req["body"] = request.content
            seen_req["sig"] = request.headers.get("X-OpenCLAWN-Signature")
            return httpx.Response(200, text="ok")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            sent_count = await dispatch_event(
                test_db,
                "kill_switch",
                "Kill-Switch ON",
                "aborted_runs=1",
                {"active": True},
                http_client=mock_client,
            )
        assert sent_count == 1
        expected_sig = hmac.new(b"super-secret-key", seen_req["body"], hashlib.sha256).hexdigest()
        assert seen_req["sig"] == f"sha256={expected_sig}"

        updated = await store.get_by_id(created["id"])
        assert updated["last_status"] == "HTTP 200"

        # Runtime hooks fire background tasks without raising
        fired: list[str] = []
        orig_bg = notif_mod.dispatch_event_background

        def spy_bg(db, event_type, title, detail, meta=None, *, tenant_id=None):
            fired.append(event_type)
            return None

        monkeypatch.setattr("security.approval.dispatch_event_background", spy_bg)
        monkeypatch.setattr("core.runtime_control.dispatch_event_background", spy_bg)
        try:
            gate = ApprovalGate(test_db, wm.CONFIG)
            await gate.queue_proposal("s1", "code_run", {"code": "1+1"})
            await RUNTIME_CONTROL.set_kill_switch(test_db, True)
            RUNTIME_CONTROL.reset()
        finally:
            monkeypatch.setattr(notif_mod, "dispatch_event_background", orig_bg)
        assert "autopilot_proposal" in fired
        assert "kill_switch" in fired
    finally:
        RUNTIME_CONTROL.reset()
        await test_db.close()


@pytest.mark.asyncio
async def test_notification_web_routes_crud_and_dry_run(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_notif_web.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(wm, "db", test_db)
    monkeypatch.setattr(notif_mod, "_ssrf_guard", lambda _url: None)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            create_resp = await client.post(
                "/notifications/create",
                data={
                    "name": "Discord Ops",
                    "channel_type": "discord",
                    "url": "https://93.184.216.34/discord",
                    "events": ["approval_pending", "budget_alert"],
                },
                headers={"Accept": "application/json"},
            )
            assert create_resp.status_code == 200
            hook_id = create_resp.json()["id"]

            list_resp = await client.get("/notifications/list")
            assert list_resp.status_code == 200
            assert len(list_resp.json()["notifications"]) == 1

            test_resp = await client.post(
                f"/notifications/{hook_id}/test",
                json={"live": False},
            )
            assert test_resp.status_code == 200
            assert test_resp.json()["dry_run"] is True
            assert test_resp.json()["ssrf_ok"] is True

            page_resp = await client.get("/triggers")
            assert page_resp.status_code == 200
            assert "Discord Ops" in page_resp.text

            tog_resp = await client.post(
                f"/notifications/{hook_id}/toggle",
                data={"enabled": "0"},
                headers={"Accept": "application/json"},
            )
            assert tog_resp.status_code == 200
            assert tog_resp.json()["enabled"] is False

            del_resp = await client.post(
                f"/notifications/{hook_id}/delete",
                headers={"Accept": "application/json"},
            )
            assert del_resp.status_code == 200
            assert del_resp.json()["ok"] is True
    finally:
        await test_db.close()
