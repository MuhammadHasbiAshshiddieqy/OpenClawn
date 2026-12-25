"""Audit Pass 1 regression tests: session isolation, CSRF, fail-closed alerts, SSE proposals, UI edge cases."""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest

import core.notifications as notif_mod
import web.main as wm
from core.agent_loop import AgentEvent
from core.event_bus import RUNTIME_EVENTS
from core.notifications import NotificationWebhookStore, send_notification
from infra.backup import backup_database
from infra.chat_sessions import ChatSessionStore
from infra.database import DatabaseManager
from infra.users import UserStore
from security.auth import create_session_token


@pytest.mark.asyncio
async def test_openai_gateway_session_isolation_and_stream_error_no_stop(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_oai_sec.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    authed_cfg = replace(
        wm.CONFIG, auth_token="master-tok", session_secret="master-tok", a2a_token="a2a-tok"
    )
    monkeypatch.setattr(wm, "db", test_db)
    monkeypatch.setattr(wm, "CONFIG", authed_cfg)

    class ErrorAgentLoop:
        def __init__(self, cfg, db=None, approval=None, question_gate=None):
            self.cfg = cfg

        async def run(self, user_message, *, images=None):
            yield AgentEvent(type="error", text="boom")
            yield AgentEvent(type="token", text="should-not-appear")

    monkeypatch.setattr(wm, "AgentLoop", ErrorAgentLoop)
    try:
        # Seed a session owned by tenant-other
        await ChatSessionStore(test_db, tenant_id="tenant-other").ensure_created(
            "sess-foreign", "pm", owner_user_id="99"
        )
        # Seed a session owned by user 1 in default tenant
        store = UserStore(test_db)
        await store.upsert_on_login("admin-sub", "a@example.com", "Admin")
        bob = await store.upsert_on_login("bob-sub", "b@example.com", "Bob")
        await ChatSessionStore(test_db, tenant_id="default").ensure_created(
            "sess-alice", "pm", owner_user_id="1"
        )
        bob_tok = create_session_token(authed_cfg.session_secret, user_id=bob.id)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            # Cross-tenant session hijack rejected with 403
            r_tenant = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer master-tok"},
                json={
                    "model": "openclawn/pm",
                    "session_id": "sess-foreign",
                    "messages": [{"role": "user", "content": "steal"}],
                },
            )
            assert r_tenant.status_code == 403
            assert r_tenant.json()["error"]["code"] == "session_forbidden"

            # Cross-user session hijack rejected with 403 (use client-level cookies)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wm.app),
                base_url="http://localhost",
                cookies={"openclawn_session": bob_tok, "openclawn_csrf": "csrf-bob"},
            ) as bob_client:
                r_user = await bob_client.post(
                    "/v1/chat/completions",
                    headers={"X-CSRF-Token": "csrf-bob"},
                    json={
                        "model": "openclawn/pm",
                        "session_id": "sess-alice",
                        "messages": [{"role": "user", "content": "steal"}],
                    },
                )
            assert r_user.status_code == 403
            assert r_user.json()["error"]["code"] == "session_forbidden"

            # Streaming error must NOT emit finish_reason="stop" or trailing tokens
            r_err = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer master-tok"},
                json={
                    "model": "openclawn/pm",
                    "session_id": "sess-new-owned",
                    "stream": True,
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            assert r_err.status_code == 200
            assert "agent_error" in r_err.text
            assert "should-not-appear" not in r_err.text
            assert '"finish_reason": "stop"' not in r_err.text
            assert r_err.text.strip().endswith("data: [DONE]")

            meta = await ChatSessionStore(test_db, tenant_id="default").get_meta("sess-new-owned")
            assert meta is not None
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_notification_fails_closed_when_vault_secret_missing(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_notif_fc.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(notif_mod, "_ssrf_guard", lambda _url: None)
    monkeypatch.delenv("MISSING_HOOK_SECRET", raising=False)
    try:
        store = NotificationWebhookStore(test_db)
        created = await store.create(
            name="Signed Hook",
            channel_type="generic",
            url="https://93.184.216.34/hook",
            events=["kill_switch"],
            secret_vault_key="MISSING_HOOK_SECRET",
        )
        assert created["ok"] is True
        hook = await store.get_by_id(created["id"])

        dry = await send_notification(test_db, hook, "kill_switch", "Halt", "Test", dry_run=True)
        assert dry["ok"] is False
        assert dry["secret_configured"] is False
        assert dry["signature_header_present"] is False

        called = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            live = await send_notification(
                test_db, hook, "kill_switch", "Halt", "Test", dry_run=False, http_client=mock_client
            )
        assert live["ok"] is False
        assert live["error"] == "secret_not_configured"
        assert called is False
        refreshed = await store.get_by_id(created["id"])
        assert refreshed["last_error"] == "secret_not_configured"
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_csrf_enforced_on_patch_and_proposal_resolve_emits_sse(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_csrf_sse.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    authed_cfg = replace(wm.CONFIG, auth_token="secret-tok", session_secret="secret-tok")
    monkeypatch.setattr(wm, "db", test_db)
    monkeypatch.setattr(wm, "CONFIG", authed_cfg)
    try:
        user = await UserStore(test_db).upsert_on_login("admin-sub", "a@example.com", "Admin")
        tok = create_session_token(authed_cfg.session_secret, user_id=user.id)
        await ChatSessionStore(test_db).ensure_created("s-csrf", "pm", owner_user_id=str(user.id))

        await test_db.execute(
            """INSERT INTO approval_log (session_id, tool_name, tool_input, decision, owner_user_id, tenant_id)
               VALUES ('s-csrf', 'code_run', '{}', 'proposal:pending', ?, 'default')""",
            (str(user.id),),
        )
        prop_row = await test_db.fetchone("SELECT id FROM approval_log LIMIT 1")
        q = RUNTIME_EVENTS.subscribe_stream("default")
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wm.app),
                base_url="http://localhost",
                cookies={"openclawn_session": tok, "openclawn_csrf": "csrf-xyz"},
            ) as client:
                # PATCH without CSRF header rejected with 403
                no_csrf = await client.patch("/chat-sessions/s-csrf", json={"title": "Renamed"})
                assert no_csrf.status_code == 403
                assert no_csrf.json()["error"] == "csrf_failed"

                # PATCH with valid X-CSRF-Token succeeds
                ok_csrf = await client.patch(
                    "/chat-sessions/s-csrf",
                    headers={"X-CSRF-Token": "csrf-xyz"},
                    json={"title": "Renamed"},
                )
                assert ok_csrf.status_code == 200
                assert ok_csrf.json()["session"]["title"] == "Renamed"

                # Dismissing proposal emits SSE approval_changed event
                res = await client.post(
                    "/proposals/resolve",
                    headers={"X-CSRF-Token": "csrf-xyz", "Accept": "application/json"},
                    data={"proposal_id": str(prop_row["id"]), "action": "dismiss"},
                )
                assert res.status_code == 200
                ev = q.get_nowait()
                assert ev["topic"] == "approval_changed"
                assert ev["payload"]["action"] == "proposal_resolved"
        finally:
            RUNTIME_EVENTS.unsubscribe_stream("default", q)
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_banner_msg_allowlist_and_metrics_bad_days(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_ui_edges.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(wm, "db", test_db)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            for route, prefix in (
                ("/triggers?msg=injected_key", "triggers.msg_injected_key"),
                ("/prompts?msg=injected_key", "prompts.msg_injected_key"),
                ("/skills?msg=injected_key", "skills.msg_injected_key"),
                ("/tools?msg=injected_key", "tools.msg_injected_key"),
            ):
                r = await client.get(route)
                assert r.status_code == 200
                assert prefix not in r.text

            m = await client.get("/metrics?audit_days=not-a-number")
            assert m.status_code == 200
    finally:
        await test_db.close()


def test_backup_same_second_uniqueness(tmp_path):
    src = tmp_path / "openclawn.db"
    src.write_bytes(b"")
    import sqlite3

    conn = sqlite3.connect(str(src))
    conn.execute("CREATE TABLE t (x INT)")
    conn.commit()
    conn.close()

    bkp_dir = tmp_path / "backups"
    p1 = backup_database(str(src), str(bkp_dir))
    p2 = backup_database(str(src), str(bkp_dir))
    assert p1.exists() and p2.exists()
    assert p1 != p2


def test_postgres_dialect_balanced_julianday_max_and_is_param():
    from infra.sql_dialect import translate_sql_to_postgres

    q_diff = "SELECT julianday('now') - julianday(COALESCE(last_used_at, created_at)) AS days_idle FROM skills"
    out_diff = translate_sql_to_postgres(q_diff)
    assert (
        out_diff
        == "SELECT (EXTRACT(EPOCH FROM (NOW() - COALESCE(last_used_at, created_at)))::double precision / 86400.0) AS days_idle FROM skills"
    )
    assert out_diff.count("(") == out_diff.count(")")

    assert (
        "EXTRACT(EPOCH FROM NOW())::double precision / 86400.0 + 2440587.5"
        in translate_sql_to_postgres("SELECT julianday('now') AS now")
    )
    assert translate_sql_to_postgres("UPDATE t SET v=? WHERE key=? AND value IS ?") == (
        "UPDATE t SET v=$1 WHERE key=$2 AND value IS NOT DISTINCT FROM $3"
    )

    q_max = (
        "UPDATE skills SET decay_score = decay_score * POWER(?, MAX(0.0, ? - "
        "MAX(julianday(COALESCE(last_used_at, created_at)), ?))) WHERE tenant_id=?"
    )
    out_max = translate_sql_to_postgres(q_max)
    assert "GREATEST(0.0," in out_max
    assert "GREATEST((EXTRACT(EPOCH FROM (COALESCE(last_used_at, created_at)))" in out_max
    assert out_max.count("(") == out_max.count(")")

    assert translate_sql_to_postgres("SELECT MAX(id) FROM skills") == "SELECT MAX(id) FROM skills"


@pytest.mark.asyncio
async def test_router_and_settings_msg_allowlist(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_msg_al.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(wm, "db", test_db)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            r = await client.get("/router?msg=ollama_synced_evil")
            assert r.status_code == 200
            assert "evil" not in r.text
            assert "saved-banner" not in r.text

            s = await client.get("/settings?msg=spoofed_banner")
            assert s.status_code == 200
            assert "saved-banner" not in s.text
    finally:
        await test_db.close()
