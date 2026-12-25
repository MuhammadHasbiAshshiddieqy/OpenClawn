"""Deep Audit Wave 1 regression tests: body limits, multiworker guard, login RL, PG L4 FTS, signed flash, vision routing, security headers, read-only doctor."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

import web.main as wm
from core.cli import main as cli_main
from core.router import SmartRouter
from infra.config import CONFIG
from infra.database import DatabaseManager
from infra.postgres_adapter import PostgresDatabaseManager
from infra.users import UserStore
from memory.layers import MemoryManager
from memory.search import SessionSearch
from security.auth import create_session_token


@pytest.mark.asyncio
async def test_body_size_limit_middleware_rejects_oversized_payload(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_body_lim.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(wm, "db", test_db)
    try:
        big = b"a" * (2 * 1024 * 1024 + 1024)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            resp = await client.post(
                "/hooks/any-slug",
                content=big,
                headers={"Content-Type": "application/json"},
            )
            assert resp.status_code == 413
            assert resp.json()["error"] == "payload_too_large"

            async def _gen():
                for _ in range(3):
                    yield b"x" * (1024 * 1024)

            chunked = await client.post(
                "/bots/generate",
                content=_gen(),
                headers={"Content-Type": "application/json"},
            )
            assert chunked.status_code == 413
    finally:
        await test_db.close()


def test_cli_serve_rejects_multiworker_and_doctor_is_readonly(tmp_path, capsys):
    rc_mw = cli_main(["serve", "--workers", "4"])
    assert rc_mw == 2
    err = capsys.readouterr().err
    assert "--workers 1" in err

    missing_db = tmp_path / "does_not_exist.db"
    rc_doc = cli_main(["doctor", "--db", str(missing_db), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc_doc == 1
    assert out["ok"] is False
    assert out["checks"]["database"]["ok"] is False
    assert not missing_db.exists()


@pytest.mark.asyncio
async def test_security_headers_and_signed_flash_blocks_spoofed_err(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_flash.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(wm, "db", test_db)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            spoof_routes = (
                "/settings?err=Send+token+to+evil.com",
                "/bots?error=Send+token+to+evil.com",
                "/triggers?err=Send+token+to+evil.com",
                "/prompts?err=Send+token+to+evil.com",
                "/evals?err=Send+token+to+evil.com&notice=spoofed",
                "/bots?notice=spoofed",
                "/studio?msg=spoofed",
            )
            for url in spoof_routes:
                r = await client.get(url)
                assert r.status_code == 200
                assert "evil.com" not in r.text
                assert r.headers["x-content-type-options"] == "nosniff"
                assert r.headers["x-frame-options"] == "DENY"
                assert r.headers["referrer-policy"] == "strict-origin-when-cross-origin"
                assert "camera=()" in r.headers["permissions-policy"]

            # Genuine server-signed flash cookie renders once then clears
            signed_resp = await client.post(
                "/prompts/create",
                data={"slug": "BAD SLUG!!", "title": "x", "content": "y"},
                follow_redirects=False,
            )
            assert signed_resp.status_code == 303
            flash_val = signed_resp.cookies.get(wm.FLASH_COOKIE)
            assert flash_val
            assert "err=" not in signed_resp.headers["location"]

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wm.app),
                base_url="http://localhost",
                cookies={wm.FLASH_COOKIE: flash_val},
            ) as fc:
                page = await fc.get("/prompts")
                assert page.status_code == 200
                assert "Slug must match" in page.text
                assert "openclawn_flash" in page.headers.get("set-cookie", "")
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_login_rate_limiter_and_bots_export_rbac(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "test_rl_rbac.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    authed_cfg = replace(wm.CONFIG, auth_token="correct-secret", session_secret="correct-secret")
    monkeypatch.setattr(wm, "db", test_db)
    monkeypatch.setattr(wm, "CONFIG", authed_cfg)
    wm._login_rate_limiter._hits.clear()
    try:
        store = UserStore(test_db)
        await store.upsert_on_login("admin-sub", "a@example.com", "Admin")
        viewer = await store.upsert_on_login("viewer-sub", "v@example.com", "Viewer")
        assert await store.set_access_role(viewer.id, "viewer") is True
        viewer_tok = create_session_token(authed_cfg.session_secret, user_id=viewer.id)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies={"openclawn_session": viewer_tok},
        ) as vc:
            exp_denied = await vc.get("/bots/pm/export")
            assert exp_denied.status_code == 403

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            statuses = []
            for _ in range(21):
                r = await client.post("/login", data={"token": "wrong"}, follow_redirects=False)
                statuses.append(r.status_code)
            assert 429 in statuses
    finally:
        wm._login_rate_limiter._hits.clear()
        await test_db.close()


@pytest.mark.asyncio
async def test_postgres_l4_full_text_search_uses_tsvector():
    seen_sql: list[str] = []

    class FakePgDB:
        dialect = "postgres"

        async def fetchall(self, sql, params=()):
            seen_sql.append(sql)
            if "FROM memory_l4" in sql:
                return [{"summary": "pg-hit"}]
            return []

        async def fetchone(self, sql, params=()):
            return None

    fake_db = FakePgDB()
    assert PostgresDatabaseManager.dialect == "postgres"

    res = await SessionSearch("dev", fake_db).search("oauth login bug crash error")
    assert res == ["pg-hit"]
    assert "to_tsvector" in seen_sql[-1]
    assert "plainto_tsquery" in seen_sql[-1]
    assert "MATCH ?" not in seen_sql[-1]

    ctx = await MemoryManager(role="dev", session_id="s1", db=fake_db).load_context(
        "oauth login bug crash error", []
    )
    assert ctx["l4"] == ["pg-hit"]
    assert any("to_tsvector" in s and "plainto_tsquery" in s for s in seen_sql[1:])


def test_smart_router_vision_aware():
    router = SmartRouter("dev", config=CONFIG)
    # Force SIMPLE tier to text-only deepseek-r1:latest
    query = "fix bug api"
    dec_text = router.decide([], query, has_images=False)
    dec_vis = router.decide([], query, has_images=True)
    if dec_text.model.startswith("deepseek-r1"):
        assert not dec_vis.model.startswith("deepseek-r1")
        assert dec_vis.reason.startswith("[vision] ")
    # Explicit non-vision override check via custom model_map
    from core.router import Complexity

    router.model_map = {
        Complexity.TRIVIAL: ("deepseek-r1:latest", "ollama", 0.0),
        Complexity.SIMPLE: ("deepseek-r1:latest", "ollama", 0.0),
        Complexity.MODERATE: ("gemma4:e4b", "ollama", 0.0),
        Complexity.COMPLEX: ("gemini-2.5-flash", "gemini", 0.0),
        Complexity.CRITICAL: ("gemini-2.5-pro", "gemini", 0.0),
    }
    picked = router.decide([], "hi", has_images=True)
    assert picked.model == "gemma4:e4b"
    assert picked.reason.startswith("[vision] ")
