"""Test Unified Approval & Proposal Center (P0 #3)."""

import asyncio
import importlib

import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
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
        yield c, web_main


async def _seed_proposal(db, session_id="autopilot-1", owner_user_id=None) -> int:
    await db.execute(
        """INSERT INTO approval_log (session_id, tool_name, tool_input, decision, owner_user_id)
           VALUES (?, 'file_write', '{"path":"a.txt"}', 'proposal:pending', ?)""",
        (session_id, owner_user_id),
    )
    row = await db.fetchone("SELECT id FROM approval_log ORDER BY id DESC LIMIT 1")
    return row["id"]


def test_approvals_center_and_summary(client):
    c, web_main = client
    asyncio.run(_seed_proposal(web_main.db))

    summary = c.get("/approvals/summary")
    assert summary.status_code == 200
    assert summary.json()["proposals"] == 1
    assert summary.json()["total_pending"] == 1

    page = c.get("/approvals/center?notice=not_a_real_notice")
    assert page.status_code == 200
    assert "file_write" in page.text
    assert "approvals.notice_not_a_real_notice" not in page.text


def test_proposal_dismiss_updates_status(client):
    c, web_main = client
    pid = asyncio.run(_seed_proposal(web_main.db))
    resp = c.post(
        "/proposals/resolve",
        data={"proposal_id": str(pid), "action": "dismiss"},
        headers={"Accept": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json()["decision"] == "proposal:rejected"

    row = asyncio.run(web_main.db.fetchone("SELECT decision FROM approval_log WHERE id=?", (pid,)))
    assert row["decision"] == "proposal:rejected"


def test_proposal_approve_without_source_session_fails_closed(client):
    c, web_main = client
    pid = asyncio.run(_seed_proposal(web_main.db, session_id="autopilot-missing"))
    resp = c.post(
        "/proposals/resolve",
        data={"proposal_id": str(pid), "action": "approve"},
        headers={"Accept": "application/json"},
    )
    assert resp.status_code == 409
    assert resp.json()["ok"] is False
    row = asyncio.run(web_main.db.fetchone("SELECT decision FROM approval_log WHERE id=?", (pid,)))
    assert row["decision"] == "rejected"


def test_proposal_resolve_rbac_and_ownership(tmp_path, monkeypatch):
    from infra.users import UserStore
    from tests.test_rbac_web import _bootstrap_admin_and_get_id, _login_via_oidc, _make_client_oidc

    with _make_client_oidc(tmp_path, monkeypatch) as c:
        import web.main as web_main

        alice_id = asyncio.run(_bootstrap_admin_and_get_id())
        pid = asyncio.run(_seed_proposal(web_main.db, owner_user_id=str(alice_id)))

        _login_via_oidc(c, "user-bob")
        csrf = c.cookies.get("openclawn_csrf")
        resp = c.post(
            "/proposals/resolve",
            data={"proposal_id": str(pid), "action": "dismiss", "csrf_token": csrf},
            headers={"Accept": "application/json"},
        )
        assert resp.status_code == 403

        # Viewer tidak boleh resolve proposal miliknya sendiri.
        bob = asyncio.run(UserStore(web_main.db).get_by_subject("user-bob"))
        asyncio.run(UserStore(web_main.db).set_access_role(bob.id, "viewer"))
        bob_pid = asyncio.run(_seed_proposal(web_main.db, owner_user_id=str(bob.id)))
        resp_viewer = c.post(
            "/proposals/resolve",
            data={"proposal_id": str(bob_pid), "action": "dismiss", "csrf_token": csrf},
            headers={"Accept": "application/json"},
        )
        assert resp_viewer.status_code == 403
