"""Test headless CLI / CI runner (P2 #9)."""

import asyncio
import json
from unittest.mock import patch

from core import cli
from core.agent_loop import AgentEvent
from core.audit_chain import AuditChain
from infra.config import AppConfig
from infra.database import DatabaseManager


def test_cli_policy_test_exit_codes(capsys):
    assert cli.main(["policy-test", "--role", "dev", "--tool", "file_read"]) == 0
    out_allow = json.loads(capsys.readouterr().out)
    assert out_allow["effective_decision"] == "allow"

    assert cli.main(["policy-test", "--role", "dev", "--tool", "code_run"]) == 2
    out_appr = json.loads(capsys.readouterr().out)
    assert out_appr["effective_decision"] == "require_approval"

    assert cli.main(["policy-test", "--role", "dev", "--tool", "nonexistent"]) == 1
    out_deny = json.loads(capsys.readouterr().out)
    assert out_deny["effective_decision"] == "deny"


def test_cli_audit_verify_valid_and_tampered(tmp_path, capsys):
    db_file = tmp_path / "audit.db"

    async def _seed():
        db = DatabaseManager(AppConfig(db_path=str(db_file)))
        await db.run_migration("migrations/001_initial.sql")
        await AuditChain(db).append("routing.decision", {"x": 1}, "routing_events", 1)
        await db.close()

    asyncio.run(_seed())
    assert cli.main(["audit-verify", "--db", str(db_file), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True

    # Tamper payload directly (drop trigger first to simulate DB compromise).
    async def _tamper():
        db = DatabaseManager(AppConfig(db_path=str(db_file)))
        conn = await db.conn()
        await conn.execute("DROP TRIGGER IF EXISTS trg_append_only_audit_chain")
        await conn.execute("UPDATE audit_chain SET payload_json='{\"x\":999}'")
        await conn.commit()
        await db.close()

    asyncio.run(_tamper())
    assert cli.main(["audit-verify", "--db", str(db_file), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_cli_run_json_and_contract_validation(tmp_path, capsys):
    db_file = tmp_path / "cli.db"

    class _FakeLoop:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, prompt):
            yield AgentEvent(type="token", text="not valid json for pm contract")
            yield AgentEvent(type="usage", usage={"event_id": 7, "tokens_in": 3, "tokens_out": 4})

    with patch.object(cli, "AgentLoop", _FakeLoop):
        code_fail = cli.main(
            [
                "run",
                "--role",
                "pm",
                "--prompt",
                "plan",
                "--db",
                str(db_file),
                "--json",
                "--contract",
            ]
        )
    assert code_fail == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["contract_valid"] is False
    assert payload["event_id"] == 7

    class _OkLoop:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, prompt):
            yield AgentEvent(type="token", text="hello")
            yield AgentEvent(type="usage", usage={"event_id": 8})

    with patch.object(cli, "AgentLoop", _OkLoop):
        code_ok = cli.main(
            ["run", "--role", "pm", "--prompt", "hi", "--db", str(db_file), "--json"]
        )
    assert code_ok == 0
    assert json.loads(capsys.readouterr().out)["response"] == "hello"
