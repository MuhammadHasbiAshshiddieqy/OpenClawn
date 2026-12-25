"""Package 4/4 tests: Audit Explorer & SVG Trends (#8), EventBus SSE (#9), Ops CLI & Compose (#10)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
import yaml

import web.main as wm
from core.audit import RoutingAuditor, sanitize_csv_cell
from core.cli import main as cli_main
from core.event_bus import RUNTIME_EVENTS
from infra.database import DatabaseManager
from infra.users import UserStore
from security.auth import create_session_token


def test_sanitize_csv_cell():
    assert sanitize_csv_cell("=1+1") == "'=1+1"
    assert sanitize_csv_cell("+cmd") == "'+cmd"
    assert sanitize_csv_cell("-2+3") == "'-2+3"
    assert sanitize_csv_cell("@SUM(A1)") == "'@SUM(A1)"
    assert sanitize_csv_cell("safe_text") == "safe_text"


@pytest.mark.asyncio
async def test_audit_explorer_trends_and_exports(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_audit_exp.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(wm, "db", test_db)
    try:
        # Seed routing, approval (with CSV formula payload), and tool invocation rows
        await test_db.execute(
            """INSERT INTO routing_events
               (session_id, role, query_text, model_chosen, provider, complexity_score,
                complexity_label, routing_reason, cost_usd, latency_ms, tokens_in, tokens_out,
                tenant_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'default')""",
            (
                "s1",
                "dev",
                "write tests",
                "gemini-2.5-flash",
                "gemini",
                5,
                "complex",
                "code",
                0.012,
                340,
                100,
                50,
            ),
        )
        await test_db.execute(
            """INSERT INTO approval_log
               (session_id, tool_name, tool_input, decision, agent_identity, tenant_id)
               VALUES (?, ?, ?, ?, ?, 'default')""",
            ("s1", "code_run", "=malicious()", "approved", "dev@abc123"),
        )
        await test_db.execute(
            """INSERT INTO tool_invocations
               (session_id, role, tool_name, outcome, latency_ms, tenant_id)
               VALUES (?, ?, ?, ?, ?, 'default')""",
            ("s1", "dev", "file_read", "ok", 18),
        )

        auditor = RoutingAuditor(test_db)
        trends = await auditor.daily_trends(days=14)
        assert trends["days"] == 14
        assert len(trends["series"]) == 14
        assert trends["max_turns"] >= 1
        assert trends["cost_points"]

        rows = await auditor.audit_explorer(
            role="dev", tool="code_run", decision="approved", days=30
        )
        assert len(rows) == 1
        assert rows[0]["kind"] == "approval"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            t_resp = await client.get("/metrics/trends?days=14")
            assert t_resp.status_code == 200
            assert len(t_resp.json()["series"]) == 14

            m_resp = await client.get("/metrics?audit_role=dev")
            assert m_resp.status_code == 200
            assert "<svg" in m_resp.text
            assert (
                "openclawn-audit.csv" not in m_resp.text
                or "/audit/export?format=csv" in m_resp.text
            )
            assert "/audit/export?format=csv" in m_resp.text

            csv_resp = await client.get("/audit/export?format=csv&days=30")
            assert csv_resp.status_code == 200
            assert "text/csv" in csv_resp.headers["content-type"]
            assert "'=malicious()" in csv_resp.text

            jl_resp = await client.get("/audit/export?format=jsonl&days=30")
            assert jl_resp.status_code == 200
            lines = [json.loads(line) for line in jl_resp.text.strip().splitlines()]
            assert len(lines) == 3

            bad_fmt = await client.get("/audit/export?format=xml")
            assert bad_fmt.status_code == 400
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_audit_export_rbac_for_viewer(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_audit_rbac.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    authed_cfg = replace(wm.CONFIG, auth_token="secret-tok", session_secret="secret-tok")
    monkeypatch.setattr(wm, "db", test_db)
    monkeypatch.setattr(wm, "CONFIG", authed_cfg)
    try:
        store = UserStore(test_db)
        await store.upsert_on_login("admin-sub", "a@example.com", "Admin")
        viewer = await store.upsert_on_login("viewer-sub", "v@example.com", "Viewer")
        assert await store.set_access_role(viewer.id, "viewer") is True
        tok = create_session_token(authed_cfg.session_secret, user_id=viewer.id)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies={"openclawn_session": tok},
        ) as client:
            resp = await client.get("/audit/export?format=csv")
            assert resp.status_code == 403
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_runtime_events_tenant_isolation_and_sse(tmp_path, monkeypatch):
    q_a = RUNTIME_EVENTS.subscribe_stream("tenant-a")
    q_b = RUNTIME_EVENTS.subscribe_stream("tenant-b")
    try:
        RUNTIME_EVENTS.publish_nowait("approval_changed", {"id": 1}, tenant_id="tenant-a")
        assert q_a.get_nowait()["payload"]["id"] == 1
        assert q_b.empty()

        RUNTIME_EVENTS.publish_nowait("kill_switch_changed", {"active": True}, tenant_id="*")
        assert q_a.get_nowait()["topic"] == "kill_switch_changed"
        assert q_b.get_nowait()["topic"] == "kill_switch_changed"
    finally:
        RUNTIME_EVENTS.unsubscribe_stream("tenant-a", q_a)
        RUNTIME_EVENTS.unsubscribe_stream("tenant-b", q_b)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
    ) as client:
        sse = await client.get("/events/stream?once=1")
        assert sse.status_code == 200
        assert "text/event-stream" in sse.headers["content-type"]
        assert "event: connected" in sse.text


def test_cli_doctor_and_backup_and_compose(tmp_path, capsys):
    import asyncio

    db_file = tmp_path / "ops.db"
    bkp_dir = tmp_path / "backups"

    # Initialize DB first because `openclawn doctor` is strictly read-only.
    async def _init_db():
        d = DatabaseManager(replace(wm.CONFIG, db_path=str(db_file)))
        await d.run_migration("migrations/001_initial.sql")
        await d.close()

    asyncio.run(_init_db())

    rc_doc = cli_main(["doctor", "--db", str(db_file), "--json"])
    doc_out = json.loads(capsys.readouterr().out)
    assert rc_doc == 0
    assert doc_out["ok"] is True
    assert doc_out["checks"]["database"]["ok"] is True
    assert doc_out["checks"]["audit_chain"]["ok"] is True
    assert isinstance(doc_out["checks"]["cloud_keys"]["detail"]["anthropic"], bool)

    # Create 3 backups keeping 2
    for _ in range(3):
        rc_b = cli_main(
            ["backup", "--db", str(db_file), "--dir", str(bkp_dir), "--keep", "2", "--json"]
        )
        b_out = json.loads(capsys.readouterr().out)
        assert rc_b == 0
        assert b_out["ok"] is True
        assert Path(b_out["backup_path"]).exists()

    rc_ls = cli_main(["backup", "--dir", str(bkp_dir), "--list", "--json"])
    ls_out = json.loads(capsys.readouterr().out)
    assert rc_ls == 0
    assert len(ls_out["backups"]) <= 2

    # docker-compose.yml contains opt-in postgres profile
    compose = yaml.safe_load(Path("docker-compose.yml").read_text(encoding="utf-8"))
    pg = compose["services"]["postgres"]
    assert pg["image"] == "postgres:16-alpine"
    assert "postgres" in pg["profiles"]
