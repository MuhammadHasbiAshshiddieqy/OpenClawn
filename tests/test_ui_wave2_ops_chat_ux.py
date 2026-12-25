from pathlib import Path

import httpx
import pytest

from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.i18n import STRINGS
import web.main as wm

ROOT = Path(__file__).resolve().parent.parent


def test_sidebar_collapsible_branding_and_desktop_toggle() -> None:
    sidebar = (ROOT / "web" / "templates" / "_sidebar.html").read_text(encoding="utf-8")
    assert "playful · sharp" not in sidebar
    assert "nav.brand_sub" in sidebar
    assert '<details class="nav-section"' in sidebar
    assert "user-pill" in sidebar

    base = (ROOT / "web" / "templates" / "_base.html").read_text(encoding="utf-8")
    assert 'id="sidebar-collapse-btn"' in base
    assert "openclawn_sidebar_collapsed" in base

    ui_js = (ROOT / "web" / "static" / "ui.js").read_text(encoding="utf-8")
    assert "openclawn_sidebar_collapsed" in ui_js
    assert "openclawn_nav_groups" in ui_js
    assert "refreshApprovalsBadge" in ui_js
    assert "=== 'b'" in ui_js

    layout_css = (ROOT / "web" / "static" / "css" / "layout.css").read_text(encoding="utf-8")
    assert "body.sidebar-collapsed .app" in layout_css
    assert "details.nav-section" in layout_css


def test_chat_composer_attach_jump_slash_and_onboarding() -> None:
    index_html = (ROOT / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    for token in (
        'id="provider-setup-banner"',
        'id="attach-file-btn"',
        'id="attach-file-input"',
        'id="scroll-bottom-btn"',
        'id="slash-menu"',
    ):
        assert token in index_html, f"index.html missing {token}"

    chat_js = (ROOT / "web" / "static" / "chat.js").read_text(encoding="utf-8")
    attach_js = (ROOT / "web" / "static" / "chat-attachments.js").read_text(encoding="utf-8")
    assert "insertTextFile" in attach_js
    assert "updateSlashMenu" in chat_js
    assert "provider-setup-banner" in chat_js
    assert "sidebar-toggle" not in chat_js


@pytest.mark.asyncio
async def test_approvals_pretty_json_and_live_ops_polling() -> None:
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
    await db.execute(
        """INSERT INTO approval_log
           (approval_id, session_id, tool_name, tool_input, decision, tenant_id)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            "prop-pretty-1",
            "sess-p1",
            "http_request",
            '{"url":"https://example.com","method":"POST"}',
            "proposal:pending",
            "default",
        ),
    )

    orig_db, orig_cfg, orig_gate = wm.db, wm.CONFIG, wm.approval_gate
    wm.db = db
    wm.CONFIG = AppConfig(db_path=":memory:")
    from security.approval import ApprovalGate

    wm.approval_gate = ApprovalGate(db, wm.CONFIG)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            resp = await client.get("/approvals/center")
            assert resp.status_code == 200
            assert "&#34;url&#34;: &#34;https://example.com&#34;" in resp.text or (
                '"url": "https://example.com"' in resp.text
            )
            assert 'id="approvals-live-toggle"' in resp.text
    finally:
        wm.db = orig_db
        wm.CONFIG = orig_cfg
        wm.approval_gate = orig_gate
        await db.close()

    activity_html = (ROOT / "web" / "templates" / "activity.html").read_text(encoding="utf-8")
    assert "fetch('/control/status')" in activity_html
    assert 'id="ctrl-active-count"' in activity_html

    tasks_html = (ROOT / "web" / "templates" / "tasks.html").read_text(encoding="utf-8")
    assert "pollTimer" in tasks_html
    assert "task.status === 'running'" in tasks_html


def test_wave2_i18n_keys_en_id_parity() -> None:
    keys = [
        "nav.sidebar_collapse",
        "nav.brand_sub",
        "index.attach_title",
        "index.scroll_bottom",
        "index.provider_missing",
        "index.provider_setup_vault",
        "index.provider_setup_router",
        "index.slash_new",
        "index.slash_role",
        "index.slash_mode",
        "index.slash_trust",
        "approvals.live_poll_on",
        "approvals.live_poll_off",
    ]
    for key in keys:
        assert key in STRINGS, f"Missing i18n key {key}"
        assert STRINGS[key].get("en"), f"Missing en for {key}"
        assert STRINGS[key].get("id"), f"Missing id for {key}"
