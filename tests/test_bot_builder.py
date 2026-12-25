"""Test Orca-style Bot Builder & Prompt-to-Bot Generator (Wave 2)."""

import asyncio
import importlib
from pathlib import Path

import pytest

from core.bot_builder import (
    delete_bot,
    generate_bot_from_prompt,
    list_bots,
    save_bot,
    synthesize_bot_from_prompt,
)
from core.llm_client import LLMChunk


def test_synthesize_bot_from_prompt_intents_and_readonly():
    sec = synthesize_bot_from_prompt(
        "Buatkan bot auditor keamanan read-only untuk repo Python — jangan edit file"
    )
    assert sec["policy_preset"] == "readonly"
    assert "file_write" not in sec["tools"]
    assert "code_run" not in sec["tools"]
    assert "file_read" in sec["tools"]

    data = synthesize_bot_from_prompt("Create a SQL and Excel data analytics copilot")
    assert "db_query" in data["tools"]
    assert "json_query" in data["tools"]

    writer = synthesize_bot_from_prompt("Bot penulis dokumentasi README dan laporan PDF")
    assert "pdf_write" in writer["tools"]
    assert "doc_write" in writer["tools"]


@pytest.mark.asyncio
async def test_generate_bot_from_prompt_llm_and_fallback():
    class _GoodLLM:
        async def stream_with_fallback(self, *args, **kwargs):
            yield LLMChunk(
                type="text",
                text='{"name":"Go Reviewer","slug":"go-rev","description":"Reviews Go code","color":"#22c55e","system_prompt":"Review Go carefully.","tools":["file_read","fake_evil_tool","git_diff"],"prefer_local":true,"upgrade_keywords":["concurrency"],"policy_preset":"readonly"}',
            )

    spec = await generate_bot_from_prompt("Go reviewer bot", llm=_GoodLLM(), use_llm=True)
    assert spec["source"] == "llm"
    assert spec["slug"] == "go-rev"
    assert "fake_evil_tool" not in spec["tools"]
    assert "file_read" in spec["tools"]

    class _FailLLM:
        async def stream_with_fallback(self, *args, **kwargs):
            raise RuntimeError("offline")
            yield  # pragma: no cover

    fb = await generate_bot_from_prompt("Security audit bot", llm=_FailLLM(), use_llm=True)
    assert fb["source"] == "heuristic"
    assert fb["policy_preset"] == "strict"


def test_bot_crud_isolated_tmp_dir(tmp_path):
    rdir = str(tmp_path)
    created = save_bot(
        {
            "slug": "doc-helper",
            "name": "Doc Helper",
            "description": 'Handles "quotes"\nand docs',
            "color": "#06b6d4",
            "system_prompt": 'Write "clean" docs.\nLine 2.',
            "tools": ["file_read", "file_write", "not_a_real_tool"],
            "prefer_local": True,
            "upgrade_keywords": ["spec"],
            "policy_preset": "standard",
        },
        roles_dir=rdir,
    )
    assert created["slug"] == "doc-helper"
    assert created["tools"] == ["file_read", "file_write"]
    assert len(list_bots(roles_dir=rdir)) == 1

    with pytest.raises(ValueError):
        save_bot({"slug": "../evil", "name": "Bad", "system_prompt": "x"}, roles_dir=rdir)

    with pytest.raises(ValueError):
        delete_bot("dev", roles_dir=rdir)

    assert delete_bot("doc-helper", roles_dir=rdir) is True
    assert delete_bot("doc-helper", roles_dir=rdir) is False


def test_bots_web_endpoints_full_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_DB", str(tmp_path / "bots.db"))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("OPENCLAWN_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("OPENCLAWN_OIDC_ISSUER", raising=False)
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    slug = "zz-test-bot"
    created_dir = Path("roles") / slug
    try:
        with TestClient(web_main.app) as c:
            assert c.get("/bots").status_code == 200
            assert c.get("/bots/list").status_code == 200

            gen = c.post(
                "/bots/generate",
                json={"prompt": "Read-only research bot for web search"},
            )
            assert gen.status_code == 200
            assert gen.json()["ok"] is True

            cr = c.post(
                "/bots/create",
                data={
                    "slug": slug,
                    "name": "ZZ Test Bot",
                    "description": "Temp verification bot",
                    "color": "#22c55e",
                    "system_prompt": "Be concise.",
                    "tools": ["file_read", "list_dir"],
                    "prefer_local": "1",
                    "upgrade_keywords": "test",
                    "policy_preset": "readonly",
                },
                headers={"Accept": "application/json"},
            )
            assert cr.status_code == 200
            assert cr.json()["bot"]["slug"] == slug

            home = c.get(f"/?role={slug}")
            assert home.status_code == 200
            assert "ZZ Test Bot" in home.text

            up = c.post(
                f"/bots/{slug}/update",
                data={
                    "name": "ZZ Updated Bot",
                    "description": "Updated desc",
                    "color": "#06b6d4",
                    "system_prompt": "Stay sharp.",
                    "tools": ["file_read"],
                    "policy_preset": "readonly",
                },
                headers={"Accept": "application/json"},
            )
            assert up.status_code == 200
            assert up.json()["bot"]["name"] == "ZZ Updated Bot"

            import tomllib

            exp = c.get(f"/bots/{slug}/export")
            assert exp.status_code == 200
            assert f'filename="{slug}-soul.toml"' in exp.headers.get("content-disposition", "")
            parsed = tomllib.loads(exp.text)
            assert parsed["meta"]["name"] == "ZZ Updated Bot"

            assert c.get("/bots/dev/export").status_code == 200
            assert c.get("/bots/nonexistent-bot-xyz/export").status_code == 404
            assert c.get("/bots/..%2Fetc/export").status_code in (400, 404)

            dl = c.post(f"/bots/{slug}/delete", headers={"Accept": "application/json"})
            assert dl.status_code == 200
            assert dl.json()["ok"] is True

            # Built-in role tidak boleh dihapus.
            deny = c.post("/bots/dev/delete", headers={"Accept": "application/json"})
            assert deny.status_code == 400
    finally:
        if created_dir.exists():
            import shutil

            shutil.rmtree(created_dir)


def test_bots_mutations_require_admin_when_auth_active(tmp_path, monkeypatch):
    from tests.test_rbac_web import _bootstrap_admin_and_get_id, _login_via_oidc, _make_client_oidc

    with _make_client_oidc(tmp_path, monkeypatch) as c:
        asyncio.run(_bootstrap_admin_and_get_id())
        _login_via_oidc(c, "user-bob")
        csrf = c.cookies.get("openclawn_csrf")

        assert c.post("/bots/generate", json={"prompt": "helper bot"}).status_code == 403
        assert (
            c.post(
                "/bots/generate",
                json={"prompt": "helper bot"},
                headers={"X-CSRF-Token": csrf},
            ).status_code
            == 200
        )
        assert (
            c.post(
                "/bots/quick-create",
                data={"prompt": "helper bot", "csrf_token": csrf},
                headers={"Accept": "application/json"},
            ).status_code
            == 403
        )
        assert (
            c.post(
                "/bots/dev/delete",
                data={"csrf_token": csrf},
                headers={"Accept": "application/json"},
            ).status_code
            == 403
        )
