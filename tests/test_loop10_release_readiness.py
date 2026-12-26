from pathlib import Path
import re
import tomllib

import httpx
import pytest

from core.a2a import build_agent_card
from core.compliance import ComplianceReporter
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.i18n import STRINGS
from infra.version import APP_VERSION
from tools import TOOL_REGISTRY
import web.main as wm

ROOT = Path(__file__).resolve().parent.parent


def test_app_version_single_source_of_truth() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    expected = pyproject["project"]["version"]
    assert APP_VERSION == "1.2.0"
    assert APP_VERSION == expected
    assert wm.app.version == APP_VERSION
    card = build_agent_card("http://localhost:8000", AppConfig(db_path=":memory:"))
    assert card["version"] == APP_VERSION


@pytest.mark.asyncio
async def test_health_and_agbom_expose_app_version(monkeypatch) -> None:
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
    try:
        orig_db = wm.db
        wm.db = db

        async def _fake_ollama(*args, **kwargs):
            return False

        monkeypatch.setattr("web.routers.chat.check_ollama_reachable", _fake_ollama)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            resp = await client.get("/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["version"] == APP_VERSION
            assert body["ok"] is True
            assert "ANTHROPIC_API_KEY" not in body
            assert "GOOGLE_API_KEY" not in body

        agbom = await ComplianceReporter(db, AppConfig(db_path=":memory:")).build_agbom()
        assert agbom["app_version"] == APP_VERSION
        assert "hard_stop" in agbom["budget"]
        assert agbom["signature"]["alg"] == "HMAC-SHA256"
        assert agbom["signature"]["value"]
    finally:
        wm.db = orig_db
        await db.close()


def test_i18n_complete_en_id_parity_and_template_coverage() -> None:
    assert STRINGS
    for key, entry in STRINGS.items():
        assert isinstance(entry.get("en"), str) and entry["en"].strip(), f"Missing en for {key}"
        assert isinstance(entry.get("id"), str) and entry["id"].strip(), f"Missing id for {key}"

    dynamic_prefixes = ("approvals.notice_", "skills.msg_", "tools.msg_", "triggers.msg_")
    for prefix in dynamic_prefixes:
        assert any(k.startswith(prefix) for k in STRINGS), f"No STRINGS entries for {prefix}*"

    used: set[str] = set()
    sources = [
        *sorted((ROOT / "web" / "templates").glob("*.html")),
        *sorted((ROOT / "web" / "routers").glob("*.py")),
        ROOT / "web" / "main.py",
    ]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"(?<![a-zA-Z0-9_])t\(\s*['\"]([a-zA-Z0-9_.-]+)['\"]", text):
            used.add(match.group(1))

    missing = sorted(k for k in used if k not in STRINGS and k not in dynamic_prefixes)
    assert not missing, f"Static t(...) keys missing from infra/i18n.py: {missing}"


def test_security_invariants_and_roles_hygiene() -> None:
    role_dirs = {
        p.name for p in (ROOT / "roles").iterdir() if p.is_dir() and not p.name.startswith("__")
    }
    assert role_dirs == {"data", "dev", "pm", "qa", "security"}

    assert TOOL_REGISTRY["code_run"].requires_approval is True

    sec_soul = tomllib.loads(
        (ROOT / "roles" / "security" / "soul.toml").read_text(encoding="utf-8")
    )
    allowed = set((sec_soul.get("tools") or {}).get("allowed") or [])
    forbidden_write_exec = {
        "file_write",
        "file_edit",
        "file_delete",
        "file_move",
        "file_append",
        "apply_patch",
        "code_run",
        "shell_run",
        "doc_write",
        "pdf_write",
    }
    assert allowed.isdisjoint(forbidden_write_exec), (
        f"security role must remain read-only, found: {sorted(allowed & forbidden_write_exec)}"
    )
