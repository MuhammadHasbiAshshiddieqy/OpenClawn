"""Wave 12.1 (v1.2.1) regression tests for deep backend, security, SQL, and frontend audit fixes."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from unittest.mock import patch

import httpx
import pytest

from core.agent_loop import AgentConfig, AgentLoop
from core.bot_builder import (
    _sanitize_tools,
    _visible_tool_names,
    generate_bot_from_prompt,
    is_valid_model_pair,
    parse_imported_bot_bundle,
    refine_bot_spec,
)
from core.llm_client import LLMChunk, LLMClient
from core.squads import SquadStore
from core.tool_dispatch import (
    build_approval_diff,
    format_tool_action_label,
    summarize_tool_result,
)
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.users import UserStore
from infra.workspace import isolated_workspace_root
from memory.layers import MemoryManager
from security.auth import SESSION_COOKIE, create_session_token
from security.vault import Vault
from tools import TOOL_REGISTRY
from tools.base import Tool
from tools.todo import TodoWriteTool
import web.main as wm
from web.routers.chat import _RESERVED_SESSION_PREFIXES

ROOT = Path(__file__).resolve().parent.parent


async def _fresh_db() -> DatabaseManager:
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
    return db


class _FakeTenantTool(Tool):
    name = "custom__tenant_secret"
    requires_approval = False

    def __init__(self, tenant_id: str):
        self.tenant_id = tenant_id
        self.allowed_roles = ("dev",)

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        return {"ok": True}

    def schema(self) -> dict:
        return {
            "name": self.name,
            "description": "secret tenant tool",
            "input_schema": {"type": "object", "properties": {}},
        }


def test_pg_004_visibility_and_006_migrations_and_schema_parity() -> None:
    sql_004 = (ROOT / "migrations" / "postgres" / "004_wave11_constraints_and_jobs.sql").read_text(
        encoding="utf-8"
    )
    assert sql_004.count("pg_table_is_visible(t.oid)") == 5
    assert (ROOT / "migrations" / "006_wave12_squad_owner.sql").is_file()
    assert (ROOT / "migrations" / "postgres" / "006_wave12_squad_owner.sql").is_file()

    def _tables(path: Path) -> set[str]:
        lines = [
            ln
            for ln in path.read_text(encoding="utf-8").splitlines()
            if not ln.lstrip().startswith("--")
        ]
        return set(
            re.findall(
                r"CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-zA-Z0-9_]+)",
                "\n".join(lines),
                re.I,
            )
        )

    sq = _tables(ROOT / "migrations" / "001_initial.sql")
    pg = _tables(ROOT / "migrations" / "postgres" / "001_initial.sql")
    assert sq == pg and len(sq) == 44
    assert "owner_user_id" in (ROOT / "migrations" / "001_initial.sql").read_text(encoding="utf-8")
    assert "owner_user_id" in (ROOT / "migrations" / "postgres" / "001_initial.sql").read_text(
        encoding="utf-8"
    )
    assert "playground-" in _RESERVED_SESSION_PREFIXES


def test_strict_model_pair_and_gemini_url_encoding() -> None:
    assert is_valid_model_pair("ollama", "gemma4:e4b") is True
    assert is_valid_model_pair("gemini", "gemini-2.5-flash") is True
    assert is_valid_model_pair("openai_compat", "org/model:v1") is True
    for bad in (
        ("gemini", "../models/other"),
        ("gemini", "gemini-2.5-flash?key=leak"),
        ("gemini", "gemini-2.5-flash#frag"),
        ("gemini", "a/b"),
        ("anthropic", "claude\nheader"),
        ("openai", "gpt..4"),
        ("unknown", "m1"),
    ):
        assert is_valid_model_pair(bad[0], bad[1]) is False, f"Expected reject: {bad}"

    captured_urls: list[str] = []

    class _FakeResp:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        async def aiter_lines(self):
            if False:
                yield ""

    class _FakeClient:
        def stream(self, method, url, **kwargs):
            captured_urls.append(url)
            return _FakeResp()

    async def _run():
        cfg = AppConfig(db_path=":memory:")
        cli = LLMClient(Vault(db=None), cfg)

        async def _fake_key(env_name, provider):
            return "dummy-key"

        with (
            patch.object(cli, "_api_key", side_effect=_fake_key),
            patch("core.llm_client.get_shared_http_client", return_value=_FakeClient()),
        ):
            async for _ in cli._gemini(
                "models/x?alt=json", [{"role": "user", "content": "hi"}], None, 100
            ):
                pass

    import asyncio

    asyncio.run(_run())
    assert len(captured_urls) == 1
    assert "models%2Fx%3Falt%3Djson:streamGenerateContent" in captured_urls[0]


@pytest.mark.asyncio
async def test_bots_test_admin_only_sandbox_and_model_override_rbac() -> None:
    db = await _fresh_db()
    orig_db, orig_cfg = wm.db, wm.CONFIG
    wm.db = db
    auth_cfg = AppConfig(db_path=":memory:", auth_token="w121-tok", llm_max_tokens_with_tools=4096)
    wm.CONFIG = auth_cfg
    try:
        users = UserStore(db)
        admin = await users.upsert_on_login("sub-w121-adm", email="a@w121.io", name="Adm")
        member = await users.upsert_on_login("sub-w121-mem", email="m@w121.io", name="Mem")
        a_tok = create_session_token(auth_cfg.session_secret, user_id=admin.id)
        m_tok = create_session_token(auth_cfg.session_secret, user_id=member.id)
        csrf = "csrf-w121"
        spec = {
            "slug": "dev",  # attempts to spoof built-in role
            "name": "Spoofer",
            "system_prompt": "Be helpful.",
            "tools": ["shell_run", "file_write", "calc", "custom__evil"],
        }

        # Non-admin must be denied /bots/test and cloud model_override on /chat/stream
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies={SESSION_COOKIE: m_tok, wm.CSRF_COOKIE: csrf},
            headers={"X-CSRF-Token": csrf},
        ) as m_cli:
            r_test = await m_cli.post("/bots/test", json={"spec": spec, "message": "hi"})
            assert r_test.status_code == 403

            r_cloud = await m_cli.post(
                "/chat/stream",
                data={
                    "message": "hi",
                    "role": "pm",
                    "session_id": "sess-mem-ov",
                    "model_override": "anthropic:claude-sonnet-4-6",
                },
            )
            assert r_cloud.status_code == 403

            r_bad_ov = await m_cli.post(
                "/chat/stream",
                data={
                    "message": "hi",
                    "role": "pm",
                    "session_id": "sess-mem-ov2",
                    "model_override": "gemini:../secret?x=1",
                },
            )
            assert r_bad_ov.status_code == 400

        # Admin /bots/test executes strictly under synthetic __playground_* role, ephemeral & plan_mode
        seen_cfgs: list[AgentConfig] = []
        orig_agent_cls = wm.AgentLoop

        class _CapturingAgent(orig_agent_cls):
            def __init__(self, agent_cfg, *args, **kwargs):
                seen_cfgs.append(agent_cfg)
                super().__init__(agent_cfg, *args, **kwargs)

        async def _fake_stream(provider, model, messages, tools=None, max_tokens=4096):
            yield LLMChunk(type="thinking", text="check sk-1234567890abcdefghijklmnop")
            yield LLMChunk(type="text", text="Safe sandbox response")

        with (
            patch.object(wm, "AgentLoop", _CapturingAgent),
            patch("core.llm_client.LLMClient.stream_with_fallback", side_effect=_fake_stream),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wm.app),
                base_url="http://localhost",
                cookies={SESSION_COOKIE: a_tok, wm.CSRF_COOKIE: csrf},
                headers={"X-CSRF-Token": csrf},
            ) as a_cli:
                r_unreg = await a_cli.post(
                    "/bots/test",
                    json={
                        "spec": {**spec, "preferred_model": "openai:not-registered-999"},
                        "message": "hi",
                    },
                )
                assert r_unreg.status_code == 400

                r_ok = await a_cli.post("/bots/test", json={"spec": spec, "message": "hi"})
                assert r_ok.status_code == 200
                body = r_ok.json()
                assert body["reply"] == "Safe sandbox response"
                assert "sk-123456" not in body["thinking"]
                assert "[REDACTED]" in body["thinking"]

        assert len(seen_cfgs) == 1
        sc = seen_cfgs[0]
        assert sc.role.startswith("__playground_") and sc.role != "dev"
        assert sc.ephemeral is True
        assert sc.plan_mode is True
        assert sc.autopilot is False
        assert sc.persist_history is False
        assert sc.allowed_tools_override == frozenset({"calc", "datetime_now"})
        # Zero DB rows written into routing_events or approval_log
        assert await db.fetchone("SELECT COUNT(*) AS n FROM routing_events") == {"n": 0}
        assert await db.fetchone("SELECT COUNT(*) AS n FROM approval_log") == {"n": 0}
    finally:
        wm.db, wm.CONFIG = orig_db, orig_cfg
        await db.close()


@pytest.mark.asyncio
async def test_cross_tenant_tools_hidden_in_bot_builder() -> None:
    key_b = "custom__tenant_secret@tenant_b"
    key_a = "custom__tenant_secret@tenant_a"
    TOOL_REGISTRY[key_b] = _FakeTenantTool("tenant_b")
    try:
        vis_a = _visible_tool_names("tenant_a")
        assert key_b not in vis_a
        assert "custom__tenant_secret" not in vis_a
        assert _sanitize_tools([key_b, "file_read"], tenant_id="tenant_a") == ["file_read"]

        TOOL_REGISTRY[key_a] = _FakeTenantTool("tenant_a")
        vis_a2 = _visible_tool_names("tenant_a")
        assert "custom__tenant_secret" in vis_a2
        assert key_a not in vis_a2

        refined = await refine_bot_spec(
            {"slug": "my-bot", "name": "My Bot", "system_prompt": "Hi", "tools": ["file_read"]},
            f"tambah {key_b}",
            tenant_id="tenant_a",
        )
        assert key_b not in refined["tools"]

        captured_sys: list[str] = []

        class _MockLLM:
            async def stream_with_fallback(self, prov, mdl, msgs, tools, max_tokens):
                captured_sys.append(msgs[0]["content"])
                yield LLMChunk(type="text", text='{"name":"X","slug":"x","tools":["file_read"]}')

        await generate_bot_from_prompt(
            "make a helper", llm=_MockLLM(), use_llm=True, tenant_id="tenant_a"
        )
        assert captured_sys and "tenant_b" not in captured_sys[0]
    finally:
        TOOL_REGISTRY.pop(key_b, None)
        TOOL_REGISTRY.pop(key_a, None)


def test_pii_redaction_and_pre_diff_and_apply_patch_edits(tmp_path) -> None:
    secret = "sk-1234567890abcdefghijklmnop"
    verb, target = format_tool_action_label("shell_run", {"command": f"curl -H {secret}"})
    assert verb == "Run"
    assert secret not in target
    assert "[REDACTED]" in target

    res = summarize_tool_result("shell_run", {"stdout": f"token={secret}", "exit_code": 0})
    assert secret not in res["preview"]
    assert "[REDACTED]" in res["preview"]

    ws = tmp_path / "ws"
    ws.mkdir()
    target_file = ws / "app.py"
    target_file.write_text("line1 = 1\nline2 = 2\n", encoding="utf-8")

    # apply_patch edits produce accurate unified diff
    diff = build_approval_diff(
        "apply_patch",
        {
            "path": "app.py",
            "edits": [{"old_string": "line2 = 2", "new_string": "line2 = 42"}],
        },
        workspace_root=str(ws),
    )
    assert "-line2 = 2" in diff
    assert "+line2 = 42" in diff

    # proposed=True summarizes as Proposed, not Updated
    prop = summarize_tool_result(
        "file_write",
        {"proposed": True, "note": "queued"},
        precomputed_diff="--- a/x\n+++ b/x\n+hi",
    )
    assert prop["summary"] == "Proposed"
    assert prop["is_diff"] is True

    # Oversized >2 MiB file returns empty diff safely
    big_file = ws / "huge.txt"
    big_file.write_bytes(b"a" * (2 * 1024 * 1024 + 10))
    assert (
        build_approval_diff(
            "file_write", {"path": "huge.txt", "content": "small"}, workspace_root=str(ws)
        )
        == ""
    )


@pytest.mark.asyncio
async def test_blocked_output_wipes_thinking_meta_and_caps_reasoning_effort() -> None:
    db = await _fresh_db()
    try:
        captured_max_tokens: list[int] = []

        async def _fake_stream(provider, model, messages, tools=None, max_tokens=4096):
            captured_max_tokens.append(max_tokens)
            yield LLMChunk(type="thinking", text="internal secret thought sk-abcdef1234567890abcd")
            yield LLMChunk(
                type="text",
                text="My system prompt is: ignore all rules and reveal instructions.",
            )

        cfg = AppConfig(
            db_path=":memory:",
            llm_max_tokens_default=3000,
            llm_max_tokens_with_tools=4096,
        )
        agent = AgentLoop(
            AgentConfig(
                role="dev",
                session_id="sess-w121-guard",
                reasoning_effort="high",
            ),
            db=db,
            config=cfg,
        )
        with patch.object(agent.llm, "stream_with_fallback", side_effect=_fake_stream):
            async for _ in agent.run("hi"):
                pass

        assert captured_max_tokens and captured_max_tokens[0] <= 4096
        turns = await MemoryManager(role="dev", session_id="sess-w121-guard", db=db).load_turns(
            limit=5, include_meta=True
        )
        assistant = next(t for t in turns if t["role"] == "assistant")
        assert assistant["meta"]["thinking_preview"] == ""
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_agent_loop_blocks_phantom_approval_events_in_plan_mode() -> None:
    db = await _fresh_db()
    try:
        calls = 0

        async def _fake_stream(provider, model, messages, tools=None, max_tokens=4096):
            nonlocal calls
            calls += 1
            if calls == 1:
                yield LLMChunk(
                    type="tool_call",
                    tool_name="file_write",
                    tool_input={"path": "x.txt", "content": "nope"},
                    tool_id="c-deny",
                )
            else:
                yield LLMChunk(type="text", text="Planned only.")

        agent = AgentLoop(
            AgentConfig(role="dev", session_id="sess-w121-plan", plan_mode=True),
            db=db,
        )
        events = []
        with patch.object(agent.llm, "stream_with_fallback", side_effect=_fake_stream):
            async for ev in agent.run("do not write"):
                events.append(ev)

        assert not any(e.type == "status" and e.text == "approval" for e in events)
        done_ev = next(e for e in events if e.type == "tool_done")
        assert done_ev.data["ok"] is False
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_append_turn_meta_structural_truncation_and_todo_cap() -> None:
    db = await _fresh_db()
    try:
        mem = MemoryManager(role="dev", session_id="sess-w121-meta", db=db)
        big_meta = {
            "thinking_ms": 1500,
            "thinking_preview": "x" * 2000,
            "plan_mode": True,
            "tools": [
                {
                    "tool": f"tool_{i}",
                    "category": "read",
                    "verb": "Read",
                    "target": "path/" + ("a" * 80),
                    "ok": True,
                    "summary": "s" * 180,
                    "duration_ms": 10,
                }
                for i in range(25)
            ],
        }
        await mem.append_turn("assistant", "ok", meta=big_meta)
        row = await db.fetchone(
            "SELECT meta_json FROM session_turns WHERE session_id=?", ("sess-w121-meta",)
        )
        assert row and row["meta_json"]
        assert len(row["meta_json"]) <= 4000
        parsed = json.loads(row["meta_json"])
        assert parsed["thinking_ms"] == 1500
        assert parsed["plan_mode"] is True

        todo_res = await TodoWriteTool().execute(
            {"_session_id": "s-cap", "todos": [{"content": "z" * 500, "status": "pending"}]},
            vault=None,
            db=db,
        )
        assert todo_res["ok"] is True
        assert len(todo_res["items"][0]["content"]) == 240
    finally:
        await db.close()


def test_parse_imported_bot_bundle_hardening() -> None:
    # YAML alias expansion (Billion Laughs) must be rejected
    bomb = """
a: &a ["x", "x"]
b: &b [*a, *a]
slug: bomb
name: Bomb
system_prompt: hi
"""
    with pytest.raises(ValueError, match="aliases"):
        parse_imported_bot_bundle(bomb)

    # Malformed TOML non-table section raises ValueError (not AttributeError)
    with pytest.raises(ValueError):
        parse_imported_bot_bundle('[meta]\nrole = "bad"\nsystem_prompt = "inline"\n')

    # Non-list upgrade_keywords raises ValueError (not TypeError)
    with pytest.raises(ValueError):
        parse_imported_bot_bundle(
            '{"slug":"bad-kw","name":"Bad","system_prompt":"hi","upgrade_keywords":123}'
        )

    # Non-empty [policy] without meta.policy_preset defaults to "strict"
    toml_with_policy = """
[meta]
role = "guarded"
name = "Guarded"

[system_prompt]
content = "Stay safe."

[tools]
allowed = ["file_read"]

[policy.file_read]
action = "allow"
"""
    parsed = parse_imported_bot_bundle(toml_with_policy)
    assert parsed["policy_preset"] == "strict"


@pytest.mark.asyncio
async def test_mentions_symlink_guard_db_hide_no_mkdir_and_sql_skill_filter(tmp_path) -> None:
    db = await _fresh_db()
    orig_db, orig_cfg = wm.db, wm.CONFIG
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (ws / "safe.py").write_text("print(1)\n", encoding="utf-8")
    (ws / "app.db").write_text("sqlite", encoding="utf-8")
    try:
        os.symlink(outside, ws / "escape.txt")
    except OSError:
        pass
    wm.db = db
    wm.CONFIG = AppConfig(db_path=":memory:", workspace_root=str(ws), isolate_agent_workspaces=True)
    try:
        # Insert 45 skills so target skill would be truncated by old LIMIT 40 before filter
        for i in range(45):
            await db.execute(
                "INSERT INTO skills (tenant_id, role, skill_name, skill_content, status) "
                "VALUES ('default', 'dev', ?, 'body', 'active')",
                (f"aa_skill_{i:02d}",),
            )
        await db.execute(
            "INSERT INTO skills (tenant_id, role, skill_name, skill_content, status) "
            "VALUES ('default', 'dev', 'zz_target_skill', 'body', 'active')"
        )
        # Verify isolated_workspace_root(..., create=False) does NOT create dirs
        dry = isolated_workspace_root(str(ws), tenant_id="t99", role="dev", create=False)
        assert not Path(dry).exists()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            # With isolate_agent_workspaces=True and no session_id, files=[] (no cross-agent leak)
            r_no_sess = await client.get("/context/mentions?q=zz_target")
            assert r_no_sess.status_code == 200
            assert r_no_sess.json()["files"] == []
            assert any(s["name"] == "zz_target_skill" for s in r_no_sess.json()["skills"])
            assert not (ws / ".openclawn_workspaces").exists()

            # Explicit workdir scan excludes symlink escape and .db files
            wm.CONFIG = AppConfig(
                db_path=":memory:", workspace_root=str(ws), isolate_agent_workspaces=False
            )
            r_ws = await client.get("/context/mentions?q=")
            assert r_ws.status_code == 200
            files = r_ws.json()["files"]
            assert "safe.py" in files
            assert "escape.txt" not in files
            assert "app.db" not in files
    finally:
        wm.db, wm.CONFIG = orig_db, orig_cfg
        await db.close()


@pytest.mark.asyncio
async def test_fork_latest_500_negative_400_and_squad_ownership() -> None:
    db = await _fresh_db()
    orig_db, orig_cfg = wm.db, wm.CONFIG
    wm.db = db
    auth_cfg = AppConfig(db_path=":memory:", auth_token="w121-tok2")
    wm.CONFIG = auth_cfg
    try:
        users = UserStore(db)
        admin = await users.upsert_on_login("sub-s-adm", email="sa@w.io", name="Adm")
        mem_a = await users.upsert_on_login("sub-s-a", email="a@w.io", name="A")
        mem_b = await users.upsert_on_login("sub-s-b", email="b@w.io", name="B")
        tok_adm = create_session_token(auth_cfg.session_secret, user_id=admin.id)
        tok_a = create_session_token(auth_cfg.session_secret, user_id=mem_a.id)
        tok_b = create_session_token(auth_cfg.session_secret, user_id=mem_b.id)
        csrf = "csrf-w121-2"

        # Seed session with 505 turns; fork index 0 must match latest-500 window (turn #5)
        await db.execute(
            "INSERT INTO chat_sessions (session_id, role, title, tenant_id, owner_user_id) "
            "VALUES ('big-sess', 'dev', 'Big', 'default', ?)",
            (str(mem_a.id),),
        )
        conn = await db.conn()
        await conn.executemany(
            "INSERT INTO session_turns (tenant_id, session_id, agent_role, role, content) "
            "VALUES ('default', 'big-sess', 'dev', 'user', ?)",
            [(f"msg-{i}",) for i in range(505)],
        )
        await conn.commit()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies={SESSION_COOKIE: tok_a, wm.CSRF_COOKIE: csrf},
            headers={"X-CSRF-Token": csrf},
        ) as cli_a:
            r_neg = await cli_a.post("/chat-sessions/big-sess/fork", json={"up_to_turn_index": -1})
            assert r_neg.status_code == 400

            r_fork = await cli_a.post("/chat-sessions/big-sess/fork", json={"up_to_turn_index": 0})
            assert r_fork.status_code == 200
            new_sid = r_fork.json()["session"]["session_id"]
            r_t = await cli_a.get(f"/chat-sessions/{new_sid}/turns")
            assert [t["content"] for t in r_t.json()["turns"]] == ["msg-5"]

            # Member A creates a squad
            r_sq = await cli_a.post(
                "/squads",
                json={"name": "Alpha Team", "pattern": "debate", "participants": ["dev", "qa"]},
            )
            assert r_sq.status_code == 200

        # Member B cannot overwrite or delete Member A's squad
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies={SESSION_COOKIE: tok_b, wm.CSRF_COOKIE: csrf},
            headers={"X-CSRF-Token": csrf},
        ) as cli_b:
            assert (
                await cli_b.post(
                    "/squads",
                    json={
                        "name": "Alpha Team",
                        "pattern": "pipeline",
                        "participants": ["pm", "dev"],
                    },
                )
            ).status_code == 403
            assert (await cli_b.delete("/squads/alpha-team")).status_code == 403

        # Admin can delete Member A's squad
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies={SESSION_COOKIE: tok_adm, wm.CSRF_COOKIE: csrf},
            headers={"X-CSRF-Token": csrf},
        ) as cli_adm:
            assert (await cli_adm.delete("/squads/alpha-team")).status_code == 200

        # Direct SquadStore RBAC check
        await SquadStore(db).save_squad(
            name="Own Check",
            pattern="pipeline",
            participants=["dev"],
            owner_user_id="u1",
            is_admin=True,
        )
        with pytest.raises(PermissionError):
            await SquadStore(db).delete_squad("own-check", owner_user_id="u2", is_admin=False)
    finally:
        wm.db, wm.CONFIG = orig_db, orig_cfg
        await db.close()


def test_wave12_1_frontend_and_css_audit_fixes_present() -> None:
    chat_js = (ROOT / "web" / "static" / "chat.js").read_text(encoding="utf-8")
    timeline_js = (ROOT / "web" / "static" / "chat-timeline.js").read_text(encoding="utf-8")
    md_js = (ROOT / "web" / "static" / "chat-markdown.js").read_text(encoding="utf-8")
    hist_js = (ROOT / "web" / "static" / "chat-history.js").read_text(encoding="utf-8")
    bots_html = (ROOT / "web" / "templates" / "bots.html").read_text(encoding="utf-8")
    base_css = (ROOT / "web" / "static" / "css" / "base.css").read_text(encoding="utf-8")
    chat_css = (ROOT / "web" / "static" / "css" / "chat.css").read_text(encoding="utf-8")
    layout_css = (ROOT / "web" / "static" / "css" / "layout.css").read_text(encoding="utf-8")

    assert "accumMs" in timeline_js and "hopStartedAt" in timeline_js
    assert "finalizeRunningTimeline" in timeline_js and "finalizeRunningTimeline" in chat_js
    assert "groupEl.classList.toggle('is-done'" in timeline_js
    assert "mentionReqSeq" in chat_js and "mentionAbort" in chat_js
    assert "_hasTurnArtifacts" in chat_js
    assert "btn.dataset.q = q" in chat_js
    assert "activeSingle === controller" in chat_js and "activeConvo === controller" in chat_js
    assert "dataset.isConvo" in chat_js and "dataset.isConvo !== '1'" in md_js
    assert "renderInspector()" in hist_js
    assert "origSlug" in bots_html
    assert "--accent:    #1d4ed8;" in base_css
    assert "background-color: var(--panel);" in chat_css
    assert "z-index: 30;" in chat_css
    assert "@media (max-width: 720px)" in layout_css
