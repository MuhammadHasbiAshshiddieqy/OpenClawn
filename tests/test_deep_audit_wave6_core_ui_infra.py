"""Wave 6 deep audit regression tests: LLM client adapters & fallback safety,
PostgreSQL runtime compatibility, observability auth & host-admin guards,
frontend/router validation & UI gating, bot_builder hardening, and deploy configs."""

from __future__ import annotations

import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

import core.llm_client as llm_mod
from core.audit import RoutingAuditor
from core.audit_chain import AuditChain
from core.autopilot import AutopilotStore
from core.bot_builder import generate_bot_from_prompt, render_soul_toml, save_bot
from core.eval_harness import load_eval_cases
from core.llm_client import LLMChunk, LLMClient, ProviderUnavailable, to_gemini_contents
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.manifest import _toml_value
from infra.postgres_adapter import PostgresDatabaseManager
from infra.sql_dialect import translate_sql_to_postgres
from infra.users import UserStore
from memory.layers import L1_VISIBLE_SQL
from security.auth import create_session_token
from web import main as web_main


# ── LLM Client ────────────────────────────────────────────────────────────────


def test_to_gemini_contents_prepends_user_turn_and_omits_gif():
    contents = to_gemini_contents(
        [
            {"role": "assistant", "content": "previous reply"},
            {
                "role": "user",
                "content": "inspect",
                "images": [{"mime_type": "image/gif", "data": "R0lGODlh"}],
            },
        ]
    )
    assert contents[0]["role"] == "user"
    assert contents[0]["parts"][0]["text"] == "[earlier conversation]"
    assert contents[1]["role"] == "model"
    user_parts = contents[2]["parts"]
    assert all("inlineData" not in p for p in user_parts)
    assert any("image/gif omitted" in p.get("text", "") for p in user_parts)


def test_plaintext_tool_calls_mistral_multi_and_llama3_nested():
    mistral_text = (
        'Thinking... [TOOL_CALLS] [{"name": "file_read", "arguments": {"path": "a.py"}}, '
        '{"name": "grep", "arguments": {"pattern": "TODO"}}] done'
    )
    cleaned, calls = LLMClient.parse_plaintext_tool_calls(mistral_text)
    assert [c["name"] for c in calls] == ["file_read", "grep"]
    assert calls[1]["input"] == {"pattern": "TODO"}
    assert "[TOOL_CALLS]" not in cleaned

    llama_text = 'Prefix\n<|python_tag|>{"name": "calc", "parameters": {"meta": {"nested": 1}}}'
    cleaned_l, calls_l = LLMClient.parse_plaintext_tool_calls(llama_text)
    assert len(calls_l) == 1
    assert calls_l[0] == {"name": "calc", "input": {"meta": {"nested": 1}}}
    assert "<|python_tag|>" not in cleaned_l


@pytest.mark.asyncio
async def test_stream_with_fallback_lazy_marker_and_no_midstream_splice():
    cfg = AppConfig(fallback_chain=(("ollama", "backup-m"),))
    client = LLMClient(vault=MagicMock(), config=cfg)

    calls = 0

    async def fake_stream_one(prov, mdl, *_args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ProviderUnavailable("primary down")
        yield LLMChunk(type="text", text="from-backup")

    with (
        patch.object(client, "_health_check", AsyncMock(return_value=True)),
        patch.object(client, "_stream_one", side_effect=fake_stream_one),
    ):
        chunks = [c async for c in client.stream_with_fallback("ollama", "primary-m", [])]
    assert [c.type for c in chunks] == ["fallback", "text"]
    assert chunks[0].fallback_model == "backup-m"

    # Mid-stream failure after emitting a chunk must propagate, NOT splice backup
    calls = 0

    async def fake_mid_fail(prov, mdl, *_args):
        nonlocal calls
        calls += 1
        if calls == 1:
            yield LLMChunk(type="text", text="partial")
            raise ProviderUnavailable("dropped")
        yield LLMChunk(type="text", text="wrong-splice")

    with (
        patch.object(client, "_health_check", AsyncMock(return_value=True)),
        patch.object(client, "_stream_one", side_effect=fake_mid_fail),
    ):
        got = []
        with pytest.raises(ProviderUnavailable):
            async for c in client.stream_with_fallback("ollama", "primary-m", []):
                got.append(c)
    assert [c.text for c in got] == ["partial"]


@pytest.mark.asyncio
async def test_openai_compat_requires_registered_base_url_even_with_db(tmp_path: Path):
    db = DatabaseManager(AppConfig(db_path=str(tmp_path / "w6.db")))
    await db.run_migration("migrations/001_initial.sql")
    try:
        client = LLMClient(vault=MagicMock(), config=AppConfig(), db=db)
        with pytest.raises(ProviderUnavailable, match="base_url"):
            async for _ in client._openai_compat("openai_compat", "unregistered", [], None, 64):
                pass
    finally:
        await db.close()


class _FakeStreamResp:
    def __init__(self, lines: list[str]):
        self._lines = lines

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    def raise_for_status(self):
        return None

    async def aiter_lines(self):
        for line in self._lines:
            yield line


@pytest.mark.asyncio
async def test_ollama_zero_prompt_eval_and_claude_cache_tokens_and_gemini_done():
    cfg = AppConfig(ollama_base="http://localhost:11434/")
    vault = MagicMock()
    vault.get = AsyncMock(return_value="k")
    client = LLMClient(vault=vault, config=cfg)

    ollama_http = MagicMock()
    ollama_http.stream.return_value = _FakeStreamResp(
        [
            json.dumps(
                {
                    "message": {"content": "ok"},
                    "done": True,
                    "prompt_eval_count": 0,
                    "eval_count": 7,
                }
            )
        ]
    )
    with patch.object(llm_mod, "get_shared_http_client", return_value=ollama_http):
        chunks = [c async for c in client._ollama("m", [], None, 32)]
    assert any(
        c.type == "usage" and c.usage == {"input_tokens": 0, "output_tokens": 7} for c in chunks
    )
    assert "//api/chat" not in ollama_http.stream.call_args[0][1]

    claude_http = MagicMock()
    claude_http.stream.return_value = _FakeStreamResp(
        [
            "data: ",
            "data: [DONE]",
            "data: "
            + json.dumps(
                {
                    "type": "message_start",
                    "message": {
                        "usage": {
                            "input_tokens": 10,
                            "cache_creation_input_tokens": 20,
                            "cache_read_input_tokens": 30,
                        }
                    },
                }
            ),
            "data: " + json.dumps({"type": "message_delta", "usage": {"output_tokens": 5}}),
        ]
    )
    with patch.object(llm_mod, "get_shared_http_client", return_value=claude_http):
        c_chunks = [c async for c in client._claude("claude-test", [], None, 32)]
    assert any(
        c.type == "usage" and c.usage == {"input_tokens": 60, "output_tokens": 5} for c in c_chunks
    )

    gemini_http = MagicMock()
    gemini_http.stream.return_value = _FakeStreamResp(
        [
            "data: [DONE]",
            "data: " + json.dumps({"candidates": [{"content": None}]}),
            "data: "
            + json.dumps(
                {
                    "candidates": [
                        {"content": {"parts": [{"functionCall": {"name": "ping", "args": "bad"}}]}}
                    ]
                }
            ),
        ]
    )
    with patch.object(llm_mod, "get_shared_http_client", return_value=gemini_http):
        g_chunks = [c async for c in client._gemini("gemini-test", [], None, 32)]
    assert len(g_chunks) == 1 and g_chunks[0].tool_input == {}


@pytest.mark.asyncio
async def test_shared_http_client_recreates_on_new_loop():
    await llm_mod.close_shared_http_client()
    c1 = llm_mod.get_shared_http_client()
    c1._openclawn_loop = object()  # type: ignore[attr-defined]
    c2 = llm_mod.get_shared_http_client()
    assert c2 is not c1
    await llm_mod.close_shared_http_client()


# ── PostgreSQL Runtime Compatibility ──────────────────────────────────────────


def test_postgres_dialect_and_portable_l1_sql():
    assert "GLOB" not in L1_VISIBLE_SQL.upper()
    assert "SUBSTR(key, 1, 13) != 'last_summary:'" in L1_VISIBLE_SQL
    sql = "SELECT date('now'), date(created_at), MIN(a, b), MIN(x) FROM t"
    pg = translate_sql_to_postgres(sql)
    assert "CAST(NOW() AT TIME ZONE 'UTC' AS DATE)" in pg
    assert "CAST((created_at) AT TIME ZONE 'UTC' AS DATE)" in pg
    assert "LEAST(a, b)" in pg
    assert "MIN(x)" in pg


@pytest.mark.asyncio
async def test_postgres_adapter_normalizes_datetime_and_autopilot_ts_params():
    dt = datetime(2026, 12, 25, 10, 30, 0, tzinfo=UTC)
    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=[{"id": 1, "created_at": dt}])
    pool.fetchrow = AsyncMock(return_value={"id": 1, "created_at": dt})
    pool.execute = AsyncMock(return_value="UPDATE 1")
    pool.fetchval = AsyncMock(return_value=9)
    pg_db = PostgresDatabaseManager(AppConfig(database_url="postgresql://x/y"), pool=pool)

    rows = await pg_db.fetchall("SELECT id, created_at FROM t")
    assert rows[0]["created_at"] == "2026-12-25 10:30:00"
    one = await pg_db.fetchone("SELECT id, created_at FROM t WHERE id=?", (1,))
    assert one["created_at"] == "2026-12-25 10:30:00"

    ap = AutopilotStore(pg_db)
    await ap.due(now=dt)
    assert isinstance(pool.fetch.call_args[0][1], datetime)
    assert pool.fetch.call_args[0][1].tzinfo is not None


@pytest.mark.asyncio
async def test_audit_chain_postgres_uses_advisory_lock():
    conn = MagicMock()
    tx = MagicMock()
    tx.__aenter__ = AsyncMock(return_value=tx)
    tx.__aexit__ = AsyncMock(return_value=False)
    conn.transaction.return_value = tx
    conn.execute = AsyncMock()
    conn.fetchval = AsyncMock(return_value="deadbeef")

    acq = MagicMock()
    acq.__aenter__ = AsyncMock(return_value=conn)
    acq.__aexit__ = AsyncMock(return_value=False)
    pool = MagicMock()
    pool.acquire.return_value = acq

    pg_db = PostgresDatabaseManager(AppConfig(database_url="postgresql://x/y"), pool=pool)
    h = await AuditChain(pg_db).append("routing.decision", {"k": "v"})
    assert h == "deadbeef"
    lock_sql = conn.execute.call_args[0][0]
    assert "pg_advisory_xact_lock" in lock_sql


@pytest.mark.asyncio
async def test_audit_reports_round_in_python(tmp_path: Path):
    db = DatabaseManager(AppConfig(db_path=str(tmp_path / "audit.db")))
    await db.run_migration("migrations/001_initial.sql")
    try:
        await db.execute(
            """INSERT INTO routing_events
               (session_id, role, provider, model_chosen, complexity_label, query_text,
                cost_usd, latency_ms, human_feedback)
               VALUES ('s1', 'pm', 'ollama', 'm', 'simple', 'q', 0.123456, 201, 4),
                      ('s2', 'pm', 'ollama', 'm', 'simple', 'q', 0.123456, 202, 5)"""
        )
        aud = RoutingAuditor(db)
        cal = await aud.calibration_report()
        rr = await aud.role_report()
        assert cal[0]["avg_cost"] == 0.12346
        assert rr[0]["avg_latency_ms"] == 202
        assert rr[0]["avg_human_feedback"] == 4.5
    finally:
        await db.close()


# ── Observability, Host-Admin Guards & Router Validation ──────────────────────


@pytest.mark.asyncio
async def test_otel_requires_auth_and_host_admin_blocks_non_default_tenant(tmp_path: Path):
    db = DatabaseManager(AppConfig(db_path=str(tmp_path / "obs.db")))
    await db.run_migration("migrations/001_initial.sql")
    orig_db = web_main.db
    orig_cfg = web_main.CONFIG
    try:
        web_main.db = db
        web_main.CONFIG = AppConfig(
            db_path=str(tmp_path / "obs.db"),
            workspace_root=str(tmp_path),
            auth_token="tok-obs",
        )
        users_a = UserStore(db, tenant_id="tenant-a")
        u_a = await users_a.upsert_on_login("admin-a", "a@example.com", "Admin A")
        await users_a.set_access_role(u_a.id, "admin")
        sess_a = create_session_token(web_main.CONFIG.session_secret, user_id=u_a.id)
        hdr_a = {
            "Cookie": f"openclawn_session={sess_a}; openclawn_csrf=tok-csrf",
            "X-CSRF-Token": "tok-csrf",
        }

        async with AsyncClient(
            transport=ASGITransport(app=web_main.app), base_url="http://test"
        ) as client:
            assert (await client.get("/metrics/otel")).status_code == 401
            ok = await client.get("/metrics/otel", headers=hdr_a)
            assert ok.status_code == 200
            # Host-global routes blocked for non-default tenant admins (even with valid CSRF)
            assert (await client.get("/audit/verify", headers=hdr_a)).status_code == 403
            r_bot = await client.post(
                "/bots/create",
                data={"slug": "xbot", "name": "X", "system_prompt": "Hi"},
                headers=hdr_a,
            )
            assert r_bot.status_code == 403
            assert "csrf" not in r_bot.text.lower()
            # Non-dict JSON returns 400 (never 500)
            for ep in ("/bots/generate", "/policy/simulate", "/studio/agent-token"):
                r = await client.post(
                    ep,
                    content="[]",
                    headers={**hdr_a, "Content-Type": "application/json"},
                )
                assert r.status_code == 400, f"{ep} -> {r.status_code}"
    finally:
        web_main.db = orig_db
        web_main.CONFIG = orig_cfg
        await db.close()


# ── Bot Builder & Manifest ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_bot_builder_and_manifest_hardening(tmp_path: Path):
    assert "\\u007f" in _toml_value("a\x7fb")

    # LLM returning non-list tools / upgrade_keywords must not crash
    class _BadLLM:
        async def stream_with_fallback(self, *_a):
            yield LLMChunk(
                type="text",
                text=json.dumps(
                    {
                        "name": "Weird",
                        "slug": "weird-bot",
                        "tools": "not-a-list",
                        "upgrade_keywords": 123,
                        "policy_preset": "readonly",
                    }
                ),
            )

    spec = await generate_bot_from_prompt("read only helper", llm=_BadLLM(), use_llm=True)
    assert isinstance(spec["tools"], list) and isinstance(spec["upgrade_keywords"], list)

    with pytest.raises(ValueError, match="policy_preset"):
        render_soul_toml(
            {
                "slug": "bad-preset",
                "name": "Bad",
                "system_prompt": "hi",
                "policy_preset": "nonexistent",
            }
        )

    ro = render_soul_toml(
        {
            "slug": "ro-bot",
            "name": "RO",
            "system_prompt": "hi",
            "tools": ["file_read", "shell_run", "file_write"],
            "policy_preset": "readonly",
        }
    )
    parsed_ro = tomllib.loads(ro)
    assert parsed_ro["tools"]["allowed"] == ["file_read"]
    assert "\\u007f" in render_soul_toml(
        {"slug": "del-bot", "name": "D\x7f", "system_prompt": "hi"}
    )

    # Builtin security role blocks mutating tools; contract preserved on overwrite
    roles_dir = tmp_path / "roles"
    sec_dir = roles_dir / "security"
    sec_dir.mkdir(parents=True)
    (sec_dir / "soul.toml").write_text(
        '[meta]\nrole = "security"\nname = "Sec"\n'
        '[system_prompt]\ncontent = "hi"\n'
        '[tools]\nallowed = ["file_read"]\n'
        '[contract]\nobjective = "keep me"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="security"):
        save_bot(
            {
                "slug": "security",
                "name": "Sec",
                "system_prompt": "hi",
                "tools": ["shell_run"],
            },
            roles_dir=str(roles_dir),
            overwrite=True,
        )
    save_bot(
        {
            "slug": "security",
            "name": "Sec",
            "system_prompt": "hi",
            "tools": ["file_read"],
        },
        roles_dir=str(roles_dir),
        overwrite=True,
    )
    saved_text = (sec_dir / "soul.toml").read_text(encoding="utf-8")
    assert '[contract]\nobjective = "keep me"' in saved_text

    # Symlink dir rejected
    evil_target = tmp_path / "outside"
    evil_target.mkdir()
    (roles_dir / "symbot").symlink_to(evil_target)
    with pytest.raises(ValueError, match="traversal|symlink"):
        save_bot(
            {"slug": "symbot", "name": "Sym", "system_prompt": "hi"},
            roles_dir=str(roles_dir),
        )


# ── Static Frontend & Deployment Sanity ───────────────────────────────────────


def test_frontend_and_deployment_configs_hardened(tmp_path: Path):
    chat_js = Path("web/static/chat.js").read_text(encoding="utf-8")
    assert "if (activeSingle) return;" in chat_js
    assert chat_js.count("evType === 'guardrail'") == 2
    assert chat_js.count("endAnswerMode();") >= 3
    assert "escapeHtml((d.label || d.role || '').toUpperCase())" in chat_js
    assert "escapeHtml(d.reason || '')" in chat_js

    hist_js = Path("web/static/chat-history.js").read_text(encoding="utf-8")
    assert "activeSingle.abort()" in hist_js and "activeConvo.abort()" in hist_js

    triggers = Path("web/templates/triggers.html").read_text(encoding="utf-8")
    assert "{% raw %}Review {{event}}" in triggers
    assert "var(--danger)" not in triggers
    assert "var(--danger)" not in Path("web/static/css/chat.css").read_text(encoding="utf-8")
    assert 'class="error-banner"' not in Path("web/templates/studio.html").read_text(
        encoding="utf-8"
    )

    caddy = Path("Caddyfile.example").read_text(encoding="utf-8")
    assert "reverse_proxy localhost:8000 {" in caddy and "flush_interval -1" in caddy

    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    assert "127.0.0.1:8000:8000" in compose
    assert "127.0.0.1:3000:3000" in compose
    assert "127.0.0.1:5432:5432" in compose
    assert "${POSTGRES_PASSWORD:-}" in compose
    assert "roles-data:/app/roles" in compose
    assert "OPENCLAWN_ROLE" not in compose

    d_role = Path("Dockerfile.role").read_text(encoding="utf-8")
    assert d_role.index("COPY . .") < d_role.index("pip install --no-cache-dir -e .")
    assert "OPENCLAWN_ROLE" not in d_role

    d_sbx = Path("Dockerfile.sandbox").read_text(encoding="utf-8")
    assert "git config --system --add safe.directory /work" in d_sbx

    entry = Path("docker-entrypoint.sh").read_text(encoding="utf-8")
    assert "/app/roles" in entry

    # eval_harness discovers nested evals/<role>/*.yaml
    eval_dir = tmp_path / "evals" / "dev"
    eval_dir.mkdir(parents=True)
    (eval_dir / "sample.yaml").write_text(
        "- name: nested\n  input: hello\n  expect: {min_length: 1}\n",
        encoding="utf-8",
    )
    cases = load_eval_cases(str(tmp_path / "evals"))
    assert len(cases) == 1 and cases[0].role == "dev"
