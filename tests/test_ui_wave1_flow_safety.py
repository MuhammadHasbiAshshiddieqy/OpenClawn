import base64
import hashlib
from pathlib import Path
import re

import httpx
import pytest

from core.autopilot import AutopilotStore
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.users import UserStore
from security.auth import SESSION_COOKIE, create_session_token
import web.main as wm

ROOT = Path(__file__).resolve().parent.parent


def test_offline_vendored_markdown_assets_no_cdn() -> None:
    expected = {
        "marked.min.js": "/TQbtLCAerC3jgaim+N78RZSDYV7ryeoBCVqTuzRrFec2akfBkHS7ACQ3PQhvMVi",
        "purify.min.js": "+VfUPEb0PdtChMwmBcBmykRMDd+v6D/oFmB3rZM/puCMDYcIvF968OimRh4KQY9a",
    }
    for name, expected_b64 in expected.items():
        path = ROOT / "web" / "static" / name
        assert path.exists(), f"Missing vendored asset {path}"
        digest = base64.b64encode(hashlib.sha384(path.read_bytes()).digest()).decode("ascii")
        assert digest == expected_b64, f"SRI mismatch for {name}"

    index_html = (ROOT / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    assert "cdn.jsdelivr.net" not in index_html
    assert "/static/marked.min.js" in index_html
    assert "/static/purify.min.js" in index_html


def test_no_native_confirm_in_templates_or_chat_history() -> None:
    offenders: list[str] = []
    for path in sorted((ROOT / "web" / "templates").glob("*.html")):
        text = path.read_text(encoding="utf-8")
        if re.search(r"\b(?:window\.)?confirm\(", text):
            offenders.append(str(path.relative_to(ROOT)))
    hist_js = (ROOT / "web" / "static" / "chat-history.js").read_text(encoding="utf-8")
    if re.search(r"(?<!openclawn)(?<!window\.)\bconfirm\(", hist_js):
        offenders.append("web/static/chat-history.js")
    assert not offenders, f"Found native confirm() calls: {offenders}"


def test_cmd_palette_rbac_and_inplace_chat_guards() -> None:
    base_html = (ROOT / "web" / "templates" / "_base.html").read_text(encoding="utf-8")
    for token in (
        "isAdmin",
        "authEnabled",
        "pageLabels",
        "confirmKillSwitchOn",
        "confirmKillSwitchOff",
    ):
        assert token in base_html, f"_base.html missing {token}"

    ui_js = (ROOT / "web" / "static" / "ui.js").read_text(encoding="utf-8")
    assert "window.openclawnConfirm" in ui_js
    assert "if (isAdmin)" in ui_js
    assert "openclawnConfirm(msg)" in ui_js

    hist_js = (ROOT / "web" / "static" / "chat-history.js").read_text(encoding="utf-8")
    assert "location.reload()" not in hist_js
    assert "resetChatToEmpty" in hist_js
    assert "setActiveRole" in hist_js


@pytest.mark.asyncio
async def test_non_admin_readonly_rendering_and_autopilot_proposals_link(monkeypatch) -> None:
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
    secret = "wave1-test-secret"
    cfg = AppConfig(db_path=":memory:", auth_token=secret, session_secret=secret)

    orig_db, orig_cfg, orig_ap = wm.db, wm.CONFIG, wm.autopilot_store
    wm.db = db
    wm.CONFIG = cfg
    wm.autopilot_store = AutopilotStore(db)
    try:
        # First user becomes bootstrap admin; second user is member.
        await UserStore(db).upsert_on_login("admin-1", "a@example.com", "Admin")
        user = await UserStore(db).upsert_on_login("member-1", "m@example.com", "Member")
        assert user.access_role == "member"
        tok = create_session_token(secret, user_id=str(user.id))
        cookies = {SESSION_COOKIE: tok, wm.CSRF_COOKIE: "csrf-w1"}

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies=cookies,
        ) as client:
            bots = await client.get("/bots")
            assert bots.status_code == 200
            assert 'id="quick-bot-form"' not in bots.text
            assert 'id="btn-generate-preview"' not in bots.text
            assert "Administrator role is required" in bots.text

            for path in ("/mcp", "/router", "/settings", "/autopilots"):
                resp = await client.get(path)
                assert resp.status_code == 200, f"{path} -> {resp.status_code}"
                assert "Read-only view" in resp.text, f"Missing read-only banner on {path}"

            mcp = await client.get("/mcp")
            assert 'action="/mcp/add"' not in mcp.text

            rtr = await client.get("/router")
            assert 'class="router-actions"' not in rtr.text

            auto = await client.get("/autopilots")
            assert 'action="/autopilots"' not in auto.text
    finally:
        wm.db = orig_db
        wm.CONFIG = orig_cfg
        wm.autopilot_store = orig_ap
        await db.close()

    autopilots_tpl = (ROOT / "web" / "templates" / "autopilots.html").read_text(encoding="utf-8")
    assert 'href="/approvals/center"' in autopilots_tpl
