"""Q3 2027 tests: Full multi-tenant isolation, scoped NHI tokens, inline MCP policy gateway."""

import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from core.audit import RoutingAuditor
from core.mcp_gateway import MCPPolicyGateway
from core.router import Complexity, RouteDecision
from core.tool_audit import ToolAudit
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.tenant import CURRENT_TENANT_ID
from memory.layers import MemoryManager
from security.agent_token import (
    clear_revoked_tokens,
    issue_agent_token,
    revoke_agent_token,
    verify_agent_token,
)
from security.approval import ApprovalGate
from security.policy_engine import PolicyEngine
from security.vault import Vault, VaultStore


@pytest.fixture
async def q3_db(tmp_path: Path):
    clear_revoked_tokens()
    cfg = AppConfig(db_path=str(tmp_path / "q3.db"), workspace_root=str(tmp_path))
    db = DatabaseManager(cfg)
    await db.run_migration("migrations/001_initial.sql")
    yield db, cfg
    clear_revoked_tokens()
    await db.close()


@pytest.mark.asyncio
async def test_cross_tenant_isolation_across_all_tables(q3_db):
    db, cfg = q3_db
    os.environ["OPENCLAWN_ENCRYPTION_KEY"] = "tenant-test-key-0987654321"
    try:
        # 1. Memory L1 & L2 isolation
        mem_a = MemoryManager("dev", "s-a", db, tenant_id="tenant-a")
        mem_b = MemoryManager("dev", "s-b", db, tenant_id="tenant-b")
        await mem_a.update_checkpoint("Tenant A secret checkpoint")
        await mem_a.add_fact("Tenant A only fact", importance=5)
        await mem_b.add_fact("Tenant B only fact", importance=5)

        ctx_b = await mem_b.load_context("fact", [])
        assert ctx_b["l1"] == {}
        assert ctx_b["l2"] == ["Tenant B only fact"]
        assert not any("Tenant A" in f["fact"] for f in await mem_b.list_facts())

        # 2. RoutingAuditor isolation
        auditor = RoutingAuditor(db)
        dec = RouteDecision(
            model="gemma4:e4b",
            provider="ollama",
            complexity=Complexity.SIMPLE,
            complexity_score=1,
            cost_per_1k=0.0,
            reason="test",
            soul_upgrade_hit=False,
            dimensions={
                "query_tokens": 5,
                "has_tech_kw": 0,
                "needs_multistep": 0,
                "history_len": 0,
                "role": "dev",
                "has_urgency": 0,
                "needs_stream": 0,
                "is_continuation": 0,
                "soul_upgrade_hit": 0,
            },
        )
        await auditor.log_decision("s-a", "dev", "q-a", dec, tenant_id="tenant-a")
        assert await auditor.role_report(tenant_id="tenant-b") == []
        assert len(await auditor.role_report(tenant_id="tenant-a")) == 1

        # 3. ToolAudit isolation
        ta = ToolAudit(db)
        await ta.record("s-a", "dev", "file_read", "ok", 10, tenant_id="tenant-a")
        assert await ta.summary(tenant_id="tenant-b") == []
        assert len(await ta.summary(tenant_id="tenant-a")) == 1

        # 4. ApprovalGate isolation
        gate = ApprovalGate(db, cfg)
        await gate.queue_proposal("s-a", "code_run", {"code": "print(1)"}, tenant_id="tenant-a")
        await db.execute(
            "INSERT INTO approval_log (session_id, tool_name, tool_input, decision, approval_id, tenant_id) "
            "VALUES ('s-a', 'code_run', '{}', 'pending', 'appr-a', 'tenant-a')"
        )
        assert await gate.pending_list_with_orphans(tenant_id="tenant-b") == []
        assert len(await gate.pending_list_with_orphans(tenant_id="tenant-a")) == 1

        # 5. Vault isolation
        vs = VaultStore(db)
        await vs.set_secret("API_TOKEN", "secret-alpha", tenant_id="tenant-a")
        await vs.set_secret("API_TOKEN", "secret-beta", tenant_id="tenant-b")
        vault = Vault(db=db)
        assert await vault.get("API_TOKEN", tenant_id="tenant-a") == "secret-alpha"
        assert await vault.get("API_TOKEN", tenant_id="tenant-b") == "secret-beta"
        assert [k["key_name"] for k in await vs.list_keys(tenant_id="tenant-a")] == ["API_TOKEN"]
        await vs.delete_secret("API_TOKEN", tenant_id="tenant-a")
        assert await vs.list_keys(tenant_id="tenant-a") == []
        assert len(await vs.list_keys(tenant_id="tenant-b")) == 1
    finally:
        os.environ.pop("OPENCLAWN_ENCRYPTION_KEY", None)


@pytest.mark.asyncio
async def test_legacy_vault_secrets_table_rebuild(tmp_path: Path):
    db = DatabaseManager(AppConfig(db_path=str(tmp_path / "legacy.db")))
    conn = await db.conn()
    await conn.execute(
        """CREATE TABLE vault_secrets (
               key_name TEXT PRIMARY KEY,
               ciphertext TEXT NOT NULL,
               description TEXT DEFAULT '',
               updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
           )"""
    )
    await conn.execute(
        "INSERT INTO vault_secrets (key_name, ciphertext, description) VALUES ('LEGACY_KEY', 'ct-1', 'old')"
    )
    await conn.commit()
    await db.run_migration("migrations/001_initial.sql")
    row = await db.fetchone(
        "SELECT tenant_id, key_name, ciphertext FROM vault_secrets WHERE key_name='LEGACY_KEY'"
    )
    assert row is not None and row["tenant_id"] == "default" and row["ciphertext"] == "ct-1"
    await db.close()


def test_nhi_agent_token_issue_verify_scope_and_revoke():
    secret = "test-signing-secret"
    tok, claims = issue_agent_token(
        secret,
        user_id="42",
        role="security",
        agent_identity="security@abc123",
        tenant_id="acme",
        allowed_tools=["file_read", "grep"],
        ttl_sec=120,
    )
    assert tok.startswith("agt_")
    verified = verify_agent_token(tok, secret, required_role="security", required_tool="file_read")
    assert verified is not None and verified.tenant_id == "acme"
    assert verify_agent_token(tok, secret, required_role="dev") is None
    assert verify_agent_token(tok, secret, required_tool="shell_run") is None
    assert verify_agent_token(tok, "wrong-secret") is None

    revoke_agent_token(claims.jti)
    assert verify_agent_token(tok, secret) is None


@pytest.mark.asyncio
async def test_nhi_token_studio_and_a2a_enforcement(q3_db):
    db, _ = q3_db
    import web.main as wm

    cfg = AppConfig(
        db_path=db._path,
        auth_token="admin-secret",
        session_secret="admin-secret",
    )
    with patch.object(wm, "db", db), patch.object(wm, "CONFIG", cfg):
        tok, _ = issue_agent_token(
            cfg.session_secret,
            user_id="7",
            role="security",
            agent_identity="security@deadbeef",
            tenant_id="tenant-nhi",
            allowed_tools=["file_read"],
            ttl_sec=120,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            # Wrong role -> 403
            denied = await client.post(
                "/a2a/tasks/send",
                json={"role": "dev", "prompt": "hi"},
                headers={"Authorization": f"Bearer {tok}"},
            )
            assert denied.status_code == 403

            # Matching role succeeds and propagates tenant_id
            seen_tenants: list[str] = []

            class _FakeAgent:
                def __init__(self, agent_cfg, **kwargs):
                    seen_tenants.append(CURRENT_TENANT_ID.get())
                    assert agent_cfg.allowed_tools_override == frozenset({"file_read"})

                async def run(self, prompt):
                    yield type("Ev", (), {"type": "token", "text": "ok-nhi"})()

            with patch.object(wm, "AgentLoop", _FakeAgent):
                ok = await client.post(
                    "/a2a/tasks/send",
                    json={"role": "security", "prompt": "audit"},
                    headers={"Authorization": f"Bearer {tok}"},
                )
                assert ok.status_code == 200
                assert seen_tenants == ["tenant-nhi"]


@pytest.mark.asyncio
async def test_mcp_policy_gateway_policy_rate_limit_and_pii():
    gw = MCPPolicyGateway(max_requests_per_server=2, window_sec=60)
    client = AsyncMock()
    client.call_tool.return_value = {
        "note": "Contact user@example.com with key sk-ant-api03-1234567890abcdefghij"
    }

    # 1. Policy deny blocks before remote call
    deny_engine = PolicyEngine({"mcp__fs__danger": {"deny_if": [{"op": "always"}]}})
    denied = await gw.call(
        "fs",
        "mcp__fs__danger",
        "danger",
        {"x": 1},
        client,
        policy_engine=deny_engine,
    )
    assert "policy denied" in denied["error"]
    client.call_tool.assert_not_awaited()

    # 2. Scope deny blocks before remote call
    scoped = await gw.call(
        "fs",
        "mcp__fs__read",
        "read",
        {},
        client,
        allowed_tools=frozenset({"mcp__fs__other"}),
    )
    assert "outside token scope" in scoped["error"]

    # 3. Allowed call redacts PII outbound & inbound
    res = await gw.call(
        "fs",
        "mcp__fs__read",
        "read",
        {"email": "alice@example.com"},
        client,
    )
    sent_args = client.call_tool.await_args.args[1]
    assert "[REDACTED]" in sent_args["email"]
    assert "user@example.com" not in res["note"]
    assert "[REDACTED]" in res["note"]
    assert "email" in res["_gateway_pii_redacted"]

    # 4. Rate limit kicks in on 3rd request (max_requests_per_server=2)
    await gw.call("fs", "mcp__fs__read", "read", {}, client)
    rl = await gw.call("fs", "mcp__fs__read", "read", {}, client)
    assert "rate limit exceeded" in rl["error"]
