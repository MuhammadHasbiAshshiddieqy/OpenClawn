from pathlib import Path
import re

from infra.i18n import STRINGS

ROOT = Path(__file__).resolve().parent.parent


def test_light_theme_hljs_sun_moon_and_a11y() -> None:
    base_css = (ROOT / "web" / "static" / "css" / "base.css").read_text(encoding="utf-8")
    for token in ('[data-theme="light"] .hljs', ".skip-link", ".icon-sun", ".icon-moon"):
        assert token in base_css, f"base.css missing {token}"

    base_html = (ROOT / "web" / "templates" / "_base.html").read_text(encoding="utf-8")
    for token in ("skip-link", 'id="main-content"', "icon-sun", "icon-moon", "aria-pressed"):
        assert token in base_html, f"_base.html missing {token}"

    ui_js = (ROOT / "web" / "static" / "ui.js").read_text(encoding="utf-8")
    for token in ("trapFocus", "aria-pressed", "data-copy-text", "lastCmdFocus"):
        assert token in ui_js, f"ui.js missing {token}"


def test_no_hardcoded_english_headers_in_polished_templates() -> None:
    targets = (
        "activity.html",
        "tasks.html",
        "router.html",
        "settings.html",
        "tools.html",
        "triggers.html",
    )
    offenders: list[str] = []
    for name in targets:
        text = (ROOT / "web" / "templates" / name).read_text(encoding="utf-8")
        for match in re.finditer(r"<th[^>]*>([A-Z][A-Za-z0-9 /]+)</th>", text):
            offenders.append(f"{name}: {match.group(0)}")
    assert not offenders, f"Found hardcoded English <th> headers: {offenders}"


def test_search_empty_states_copy_buttons_and_bot_tool_counter() -> None:
    bots = (ROOT / "web" / "templates" / "bots.html").read_text(encoding="utf-8")
    assert bots.count('id="bots-search-empty"') == 1
    assert 'id="bot-tools-count"' in bots
    assert 'id="bot-tools-filter"' in bots

    tools = (ROOT / "web" / "templates" / "tools.html").read_text(encoding="utf-8")
    assert 'id="builtin-tools-empty"' in tools

    triggers = (ROOT / "web" / "templates" / "triggers.html").read_text(encoding="utf-8")
    assert "data-copy-text=" in triggers

    settings = (ROOT / "web" / "templates" / "settings.html").read_text(encoding="utf-8")
    assert "data-copy-text=" in settings


def test_wave3_i18n_keys_en_id_parity() -> None:
    keys = [
        "nav.skip_to_content",
        "common.no_results",
        "common.col_run",
        "common.col_role",
        "common.col_status",
        "common.col_tokens",
        "common.col_key",
        "common.col_provider",
        "common.col_source",
        "common.col_description",
        "common.col_updated",
        "common.col_model",
        "common.col_label",
        "common.col_endpoint",
        "common.col_tool",
        "common.col_group",
        "common.col_gate",
        "common.col_event",
        "common.col_proposals",
        "common.copy",
        "common.copied",
        "common.enable",
        "common.disable",
        "common.delete",
        "control.btn_pause",
        "control.btn_resume",
        "control.btn_abort",
        "bots.edit_prefix",
        "bots.selected_tools",
        "bots.filter_tools_ph",
        "tools.dry_run_running",
        "tools.dry_run_ok",
        "tools.dry_run_err",
        "vault.keygen_hint",
    ]
    for key in keys:
        assert key in STRINGS, f"Missing i18n key {key}"
        assert STRINGS[key].get("en"), f"Missing en for {key}"
        assert STRINGS[key].get("id"), f"Missing id for {key}"
