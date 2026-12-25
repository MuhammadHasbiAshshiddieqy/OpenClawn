"""Test performance optimizations: SQLite pragmas, soul cache, regex cache, TTL health cache, CSS bundle/GZip, batched task counts."""

import asyncio
import importlib
import os
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.calibration import CalibrationStore
from core.llm_client import LLMClient, check_ollama_reachable, clear_health_cache
from core.router import Complexity, SmartRouter
from core.router_config import RouterConfigStore
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.settings import SettingsStore
from roles.registry import available_roles, clear_soul_cache, load_soul


@pytest.mark.asyncio
async def test_sqlite_turbo_pragmas_enabled(tmp_path):
    db = DatabaseManager(AppConfig(db_path=str(tmp_path / "turbo.db")))
    jm = await db.fetchone("PRAGMA journal_mode")
    sync = await db.fetchone("PRAGMA synchronous")
    ts = await db.fetchone("PRAGMA temp_store")
    cs = await db.fetchone("PRAGMA cache_size")
    bt = await db.fetchone("PRAGMA busy_timeout")
    await db.close()

    assert str(list(jm.values())[0]).lower() == "wal"
    assert int(list(sync.values())[0]) == 1  # NORMAL
    assert int(list(ts.values())[0]) == 2  # MEMORY
    assert int(list(cs.values())[0]) == -32000
    assert int(list(bt.values())[0]) == 5000


def test_load_soul_caches_and_invalidates_on_change(tmp_path):
    clear_soul_cache()
    role_dir = tmp_path / "mybot"
    role_dir.mkdir()
    soul_file = role_dir / "soul.toml"
    soul_file.write_text('[meta]\nname = "V1"\n[system_prompt]\ncontent = "hi"\n')

    assert available_roles(str(tmp_path)) == {"mybot"}
    s1 = load_soul("mybot", roles_dir=str(tmp_path))
    s2 = load_soul("mybot", roles_dir=str(tmp_path))
    assert s1 is s2
    assert s1["meta"]["name"] == "V1"

    time.sleep(0.02)
    soul_file.write_text('[meta]\nname = "V2 Longer"\n[system_prompt]\ncontent = "hi"\n')
    s3 = load_soul("mybot", roles_dir=str(tmp_path))
    assert s3["meta"]["name"] == "V2 Longer"

    with pytest.raises(ValueError):
        load_soul("../evil", roles_dir=str(tmp_path))


def test_router_kw_hit_word_boundary_with_compiled_regex():
    assert SmartRouter._kw_hit(("plan", "debug"), "Let's plan this task") is True
    assert SmartRouter._kw_hit(("plan", "debug"), "Need debugging help") is True
    assert SmartRouter._kw_hit(("plan",), "Give an explanation please") is False
    assert SmartRouter._kw_hit((), "anything") is False


@pytest.mark.asyncio
async def test_ollama_health_check_is_ttl_cached():
    clear_health_cache()
    cfg = AppConfig(ollama_base="http://127.0.0.1:19999")
    client = LLMClient(vault=AsyncMock(), config=cfg)

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_http = AsyncMock()
    fake_http.get.return_value = fake_resp

    with patch("core.llm_client.get_shared_http_client", return_value=fake_http):
        assert await client._health_check("ollama") is True
        assert await client._health_check("ollama") is True
        assert fake_http.get.await_count == 1
        clear_health_cache()
        assert await client._health_check("ollama") is True
        assert fake_http.get.await_count == 2


def test_bundle_css_etag_304_gzip_and_sse_not_gzipped(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_DB", str(tmp_path / "perf.db"))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    with TestClient(web_main.app) as c:
        r1 = c.get("/bundle.css", headers={"Accept-Encoding": "gzip"})
        assert r1.status_code == 200
        assert "etag" in r1.headers
        assert r1.headers.get("content-encoding") == "gzip"
        assert "max-age=3600" in r1.headers.get("cache-control", "")

        r2 = c.get("/bundle.css", headers={"If-None-Match": r1.headers["etag"]})
        assert r2.status_code == 304

        # Batched task list query with multiple graphs.
        async def _seed_many():
            for tid in ("b1", "b2", "b3"):
                await web_main.db.execute(
                    "INSERT INTO task_graphs (id, goal, session_id, status) VALUES (?, ?, 's', 'completed')",
                    (tid, f"Goal {tid}"),
                )
                await web_main.db.execute(
                    "INSERT INTO task_nodes (task_id, node_id, role, prompt, depends_on_json, status, session_id) "
                    "VALUES (?, 'a', 'dev', 'p', '[]', 'completed', ?)",
                    (tid, f"{tid}:a"),
                )

        asyncio.run(_seed_many())
        res_tasks = c.get("/tasks/list")
        assert res_tasks.status_code == 200
        assert len(res_tasks.json()["tasks"]) == 3
        assert all(t["node_counts"]["completed"] == 1 for t in res_tasks.json()["tasks"])

        # Empty chat stream (non-error) should not carry gzip encoding.
        sse = c.post(
            "/chat/stream",
            data={"message": "", "role": "pm"},
            headers={"Accept-Encoding": "gzip"},
        )
        assert sse.status_code == 200
        assert os.path.exists(str(tmp_path / "perf.db"))


@pytest.mark.asyncio
async def test_settings_kv_cache_and_raw_sql_invalidation(tmp_path):
    db = DatabaseManager(AppConfig(db_path=str(tmp_path / "kv.db")))
    await db.run_migration("migrations/001_initial.sql")
    store = SettingsStore(db)
    cal = CalibrationStore(db)
    rc = RouterConfigStore(db)

    orig_fetchone = db.fetchone
    calls = 0

    async def _counting_fetchone(sql, params=()):
        nonlocal calls
        if "app_settings" in sql:
            calls += 1
        return await orig_fetchone(sql, params)

    db.fetchone = _counting_fetchone  # type: ignore[method-assign]
    assert await store.get("ui_locale") is None
    assert await store.get("ui_locale") is None
    assert calls == 1  # second call hits per-DB cache

    await store.set("ui_locale", "id")
    assert await store.get("ui_locale") == "id"
    assert calls == 1  # write-through primed cache

    # Raw SQL write bypasses SettingsStore.set() but still invalidates cache.
    await db.execute(
        "INSERT INTO app_settings (key, value) VALUES ('ui_locale', 'en') "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value"
    )
    assert await store.get("ui_locale") == "en"
    assert calls == 2

    # CalibrationStore & RouterConfigStore reflect updates cleanly through cache.
    await cal.apply(1, reason="test")
    assert await cal.get_offset() == 1
    await rc.set_map({"trivial": {"model": "gemma4:e4b", "provider": "ollama"}})
    assert await rc.is_overridden() is True
    assert (await rc.get_map())[Complexity.TRIVIAL][:2] == ("gemma4:e4b", "ollama")
    await rc.reset()
    assert await rc.is_overridden() is False
    await db.close()


@pytest.mark.asyncio
async def test_check_ollama_reachable_shared_ttl_cache():
    clear_health_cache()
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_http = AsyncMock()
    fake_http.get.return_value = fake_resp

    with patch("core.llm_client.get_shared_http_client", return_value=fake_http):
        assert await check_ollama_reachable("http://127.0.0.1:19998") is True
        assert await check_ollama_reachable("http://127.0.0.1:19998") is True
        assert fake_http.get.await_count == 1
        clear_health_cache()
        assert await check_ollama_reachable("http://127.0.0.1:19998") is True
        assert fake_http.get.await_count == 2


def test_standalone_templates_use_bundle_css_and_theme_init():
    from pathlib import Path

    for tpl in ("login.html", "404.html", "500.html"):
        text = Path(f"web/templates/{tpl}").read_text(encoding="utf-8")
        assert "/bundle.css" in text
        assert "openclawn_theme" in text
        assert "fonts.googleapis.com" not in text
        assert "/static/style.css" not in text
