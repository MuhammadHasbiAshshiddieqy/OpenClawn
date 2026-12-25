"""Loop 2/10 regression tests: persistent NHI token revocation, multi-tenant
cookie auth resolution, Role Studio token UI, Approvals Center CSRF/redirect,
and chat kill_switch/aborted status labels.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import httpx
import pytest

import web.main as wm
from infra.chat_sessions import ChatSessionStore
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.users import UserStore
from security.agent_token import (
    clear_revoked_tokens,
    extract_jti,
    load_revoked_tokens,
    verify_agent_token,
)
from security.approval import ApprovalGate
from security.auth import SESSION_COOKIE, create_session_token


@pytest.fixture
async def db():
    cfg = AppConfig(db_path=":memory:")
    mgr = DatabaseManager(cfg)
    await mgr.run_migration("migrations/001_initial.sql")
    yield mgr
    await mgr.close()


def _install_auth(monkeypatch, db_mgr: DatabaseManager, secret: str = "loop2-secret"):
    cfg = dataclasses.replace(wm.CONFIG, auth_token=secret, session_secret=secret)
    monkeypatch.setattr(wm, "db", db_mgr)
    monkeypatch.setattr(wm, "CONFIG", cfg)
    monkeypatch.setattr(wm, "approval_gate", ApprovalGate(db_mgr, cfg))
    return cfg


def _client_for(secret: str, user_id: int) -> tuple[httpx.AsyncClient, dict[str, str]]:
    tok = create_session_token(secret, user_id=user_id)
    csrf = "csrf-loop2"
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wm.app),
        base_url="http://localhost",
        cookies={SESSION_COOKIE: tok, wm.CSRF_COOKIE: csrf},
    )
    return client, {"x-csrf-token": csrf}


@pytest.mark.asyncio
async def test_non_default_tenant_cookie_auth_and_admin_users_scoping(db, monkeypatch):
    cfg = _install_auth(monkeypatch, db)
    u_default = await UserStore(db, tenant_id="default").upsert_on_login(
        "def-admin", email="def@example.com", name="Def Admin"
    )
    u_z = await UserStore(db, tenant_id="tenant-z").upsert_on_login(
        "z-admin", email="z@example.com", name="Z Admin"
    )
    assert u_default.access_role == "admin"
    assert u_z.access_role == "admin"

    # Without patching UserStore.get_by_id, tenant-z user authenticates cleanly!
    client_z, _hdr = _client_for(cfg.session_secret, u_z.id)
    async with client_z:
        resp = await client_z.get("/admin/users")
    assert resp.status_code == 200
    assert "z@example.com" in resp.text
    assert "def@example.com" not in resp.text


@pytest.mark.asyncio
async def test_persistent_nhi_agent_token_revocation_and_studio_ui(db, monkeypatch):
    clear_revoked_tokens()
    cfg = _install_auth(monkeypatch, db)
    admin = await UserStore(db, tenant_id="default").upsert_on_login("adm", email="a@example.com")
    member = await UserStore(db, tenant_id="default").upsert_on_login("mem", email="m@example.com")
    assert admin.access_role == "admin" and member.access_role == "member"

    admin_client, admin_hdr = _client_for(cfg.session_secret, admin.id)
    member_client, _mem_hdr = _client_for(cfg.session_secret, member.id)
    async with admin_client, member_client:
        # Admin sees NHI token section on /studio; member does not.
        studio_admin = await admin_client.get("/studio")
        assert studio_admin.status_code == 200
        assert 'id="nhi-tokens"' in studio_admin.text
        assert "studio." not in studio_admin.text
        studio_member = await member_client.get("/studio")
        assert studio_member.status_code == 200
        assert 'id="nhi-tokens"' not in studio_member.text

        # Mint token.
        mint = await admin_client.post(
            "/studio/agent-token",
            json={"role": "pm", "allowed_tools": ["file_read"], "ttl_sec": 600},
            headers=admin_hdr,
        )
        assert mint.status_code == 200
        tok = mint.json()["token"]
        jti = mint.json()["claims"]["jti"]
        assert verify_agent_token(tok, cfg.session_secret) is not None
        extracted_jti, extracted_exp, extracted_role = extract_jti(tok)
        assert extracted_jti == jti and extracted_exp is not None and extracted_role == "pm"

        # Revoke via raw token through POST /studio/agent-token/revoke.
        rev = await admin_client.post(
            "/studio/agent-token/revoke",
            json={"token": tok},
            headers=admin_hdr,
        )
        assert rev.status_code == 200 and rev.json()["jti"] == jti

        # Simulate restart: clear in-memory cache; middleware MUST still reject revoked token via DB!
        clear_revoked_tokens()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as anon:
            a2a_res = await anon.post(
                "/a2a/tasks/send",
                json={"jsonrpc": "2.0", "id": 1, "method": "tasks/send", "params": {}},
                headers={"Authorization": f"Bearer {tok}"},
            )
        assert a2a_res.status_code == 401

        # Also warm cache via load_revoked_tokens().
        clear_revoked_tokens()
        assert await load_revoked_tokens(db) >= 1
        assert verify_agent_token(tok, cfg.session_secret) is None

        # Second mint revoked via form with bare JTI redirects cleanly to /studio?msg=revoked.
        mint2 = await admin_client.post(
            "/studio/agent-token",
            json={"role": "dev", "ttl_sec": 300},
            headers=admin_hdr,
        )
        jti2 = mint2.json()["claims"]["jti"]
        rev2 = await admin_client.post(
            "/studio/agent-token/revoke",
            data={"token": jti2},
            headers=admin_hdr,
            follow_redirects=False,
        )
        assert rev2.status_code == 303
        assert rev2.headers["location"] == "/studio?msg=revoked"

        # Invalid JTI returns 400 JSON.
        bad = await admin_client.post(
            "/studio/agent-token/revoke",
            json={"jti": "!!bad"},
            headers=admin_hdr,
        )
        assert bad.status_code == 400
    clear_revoked_tokens()


@pytest.mark.asyncio
async def test_approvals_center_has_csrf_and_redirect_support(db, monkeypatch):
    cfg = _install_auth(monkeypatch, db)
    admin = await UserStore(db, tenant_id="default").upsert_on_login("adm", email="a@example.com")
    client, headers = _client_for(cfg.session_secret, admin.id)
    async with client:
        await ChatSessionStore(db).ensure_created("s-orph", "dev")
        await db.execute(
            "INSERT INTO approval_log (approval_id, session_id, tool_name, tool_input, decision, tenant_id) "
            "VALUES ('ap-orph-1', 's-orph', 'file_write', '{}', 'pending', 'default')"
        )

        page = await client.get("/approvals/center")
        assert page.status_code == 200
        assert 'action="/approve"' in page.text
        assert 'name="redirect" value="center"' in page.text
        assert page.text.count('name="csrf_token"') >= 2

        # Form POST with redirect=center redirects 303 back to /approvals/center?notice=dismissed.
        rej = await client.post(
            "/approve",
            data={"approval_id": "ap-orph-1", "decision": "reject", "redirect": "center"},
            headers=headers,
            follow_redirects=False,
        )
        assert rej.status_code == 303
        assert rej.headers["location"] == "/approvals/center?notice=dismissed"

        # Plain POST without redirect=center still returns JSON.
        plain = await client.post(
            "/approve",
            data={"approval_id": "ap-missing", "decision": "reject"},
            headers=headers,
        )
        assert plain.status_code == 200
        assert plain.json()["ok"] is False


def test_chat_status_labels_cover_kill_switch_and_aborted():
    idx = Path("web/templates/index.html").read_text(encoding="utf-8")
    js = Path("web/static/chat.js").read_text(encoding="utf-8")
    assert "statusKillSwitch" in idx and "statusAborted" in idx
    assert "case 'kill_switch':" in js
    assert "case 'aborted':" in js
