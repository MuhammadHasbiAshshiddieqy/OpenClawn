"""Wave 12 (v1.2.0) tests: CI PG cast, T3 Code thinking/tool timeline, workspace ergonomics & Orca bot studio."""

from __future__ import annotations

from pathlib import Path
import re
from unittest.mock import patch

import httpx
import pytest

from core.agent_loop import AgentConfig, AgentLoop
from core.bot_builder import (
    build_soul_dict_from_spec,
    parse_imported_bot_bundle,
    refine_bot_spec,
    render_soul_toml,
)
from core.llm_client import LLMChunk
from core.squads import SquadStore
from core.tool_dispatch import (
    _PLAN_MODE_READ_ONLY_TOOLS,
    classify_tool_category,
    format_tool_action_label,
    summarize_tool_result,
)
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.users import UserStore
from memory.layers import MemoryManager
from security.auth import SESSION_COOKIE, create_session_token
from tools.interaction import AskUserTool
from tools.todo import TodoWriteTool
import web.main as wm

ROOT = Path(__file__).resolve().parent.parent


async def _fresh_db() -> DatabaseManager:
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration(str(ROOT / "migrations" / "001_initial.sql"))
    return db


def test_pg_004_casts_attname_to_text_and_005_exists() -> None:
    sql_004 = (ROOT / "migrations" / "postgres" / "004_wave11_constraints_and_jobs.sql").read_text(
        encoding="utf-8"
    )
    assert "array_agg(a.attname ORDER BY" not in sql_004
    assert sql_004.count("array_agg(a.attname::text ORDER BY k.ord)") == 5
    assert (ROOT / "migrations" / "005_wave12_ux_and_squads.sql").is_file()
    assert (ROOT / "migrations" / "postgres" / "005_wave12_ux_and_squads.sql").is_file()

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
    assert sq == pg and len(sq) == 44 and "team_squads" in sq


def test_tool_dispatch_timeline_helpers_and_redaction() -> None:
    assert classify_tool_category("file_read") == "read"
    assert classify_tool_category("grep") == "search"
    assert classify_tool_category("file_edit") == "edit"
    assert classify_tool_category("shell_run") == "exec"
    assert classify_tool_category("web_fetch") == "web"
    assert classify_tool_category("todo_write") == "agent"
    assert classify_tool_category("mcp__github__list_issues") == "mcp"
    assert classify_tool_category("custom__jira") == "custom"

    assert format_tool_action_label("file_read", {"path": "core/main.py"}) == (
        "Read",
        "core/main.py",
    )
    assert format_tool_action_label("mcp__gh__pr", {}) == ("MCP", "gh/pr")
    assert format_tool_action_label("todo_write", {"todos": [{}, {}]}) == ("Plan", "2 steps")

    res_exec = summarize_tool_result(
        "shell_run",
        {"stdout": "ok https://user:secret@host.io/x", "stderr": "warn", "exit_code": 0},
    )
    assert res_exec["ok"] is True
    assert res_exec["exit_code"] == 0
    assert "secret@" not in res_exec["preview"]
    assert "***@" in res_exec["preview"]

    res_err = summarize_tool_result("file_read", {"error": "not found"})
    assert res_err["ok"] is False
    assert "not found" in res_err["summary"]

    assert "file_write" not in _PLAN_MODE_READ_ONLY_TOOLS
    assert "shell_run" not in _PLAN_MODE_READ_ONLY_TOOLS
    assert "code_run" not in _PLAN_MODE_READ_ONLY_TOOLS
    assert "file_read" in _PLAN_MODE_READ_ONLY_TOOLS
    assert "todo_write" in _PLAN_MODE_READ_ONLY_TOOLS


@pytest.mark.asyncio
async def test_todo_write_returns_items_and_ask_user_schema_has_options() -> None:
    db = await _fresh_db()
    try:
        res = await TodoWriteTool().execute(
            {
                "_session_id": "s-todo-1",
                "todos": [
                    {"content": "Step 1", "status": "completed"},
                    {"content": "Step 2", "status": "in_progress"},
                ],
            },
            vault=None,
            db=db,
        )
        assert res["ok"] is True
        assert res["items"] == [
            {"content": "Step 1", "status": "completed"},
            {"content": "Step 2", "status": "in_progress"},
        ]
        schema = AskUserTool().schema()
        assert "options" in schema["input_schema"]["properties"]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_agent_loop_emits_tool_lifecycle_plan_mode_and_persists_meta() -> None:
    db = await _fresh_db()
    try:
        calls = 0

        async def _fake_stream(provider, model, messages, tools=None, max_tokens=4096):
            nonlocal calls
            calls += 1
            if calls == 1:
                yield LLMChunk(type="thinking", text="Planning carefully...")
                yield LLMChunk(
                    type="tool_call",
                    tool_name="todo_write",
                    tool_input={"todos": [{"content": "Inspect", "status": "completed"}]},
                    tool_id="c1",
                )
            else:
                yield LLMChunk(type="text", text="Done inspecting.")

        soul = build_soul_dict_from_spec(
            {
                "slug": "draft-plan",
                "name": "Draft Planner",
                "system_prompt": "Be crisp.",
                "tools": ["file_read", "file_write", "shell_run", "todo_write"],
                "knowledge_notes": "Always cite line numbers.",
            }
        )
        agent = AgentLoop(
            AgentConfig(
                role="draft-plan",
                session_id="sess-w12-meta",
                plan_mode=True,
                model_override=("ollama", "gemma4:e4b"),
                reasoning_effort="low",
                soul_override=soul,
            ),
            db=db,
        )
        assert agent._tool_allowed("file_read") is True
        assert agent._tool_allowed("todo_write") is True
        assert agent._tool_allowed("file_write") is False
        assert agent._tool_allowed("shell_run") is False

        events = []
        with patch.object(agent.llm, "stream_with_fallback", side_effect=_fake_stream):
            async for ev in agent.run("plan this"):
                events.append(ev)

        ev_types = [e.type for e in events]
        assert "tool_start" in ev_types
        assert "tool_done" in ev_types
        assert "todo_update" in ev_types
        todo_ev = next(e for e in events if e.type == "todo_update")
        assert todo_ev.data["items"][0]["content"] == "Inspect"

        turns = await MemoryManager(
            role="draft-plan", session_id="sess-w12-meta", db=db
        ).load_turns(limit=10, include_meta=True)
        assistant_turn = next(t for t in turns if t["role"] == "assistant")
        assert assistant_turn["meta"]["plan_mode"] is True
        assert "Planning carefully" in assistant_turn["meta"]["thinking_preview"]
        assert assistant_turn["meta"]["tools"][0]["tool"] == "todo_write"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_fork_session_mentions_and_squads_endpoints(tmp_path) -> None:
    db = await _fresh_db()
    orig_db, orig_cfg = wm.db, wm.CONFIG
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "hello.py").write_text("print(1)\n", encoding="utf-8")
    (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
    wm.db = db
    auth_cfg = AppConfig(db_path=":memory:", auth_token="w12-tok", workspace_root=str(ws))
    wm.CONFIG = auth_cfg
    try:
        users = UserStore(db)
        admin = await users.upsert_on_login("sub-w12-adm", email="a@w12.io", name="Adm")
        member = await users.upsert_on_login("sub-w12-mem", email="m@w12.io", name="Mem")
        a_tok = create_session_token(auth_cfg.session_secret, user_id=admin.id)
        m_tok = create_session_token(auth_cfg.session_secret, user_id=member.id)
        csrf = "csrf-w12"

        # Seed session owned by admin with 3 turns
        await db.execute(
            "INSERT INTO chat_sessions (session_id, role, title, tenant_id, owner_user_id) "
            "VALUES ('orig-s1', 'dev', 'Original', 'default', ?)",
            (str(admin.id),),
        )
        mem = MemoryManager(role="dev", session_id="orig-s1", db=db)
        await mem.append_turn("user", "t0")
        await mem.append_turn("assistant", "t1", meta={"thinking_ms": 200})
        await mem.append_turn("user", "t2")

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies={SESSION_COOKIE: a_tok, wm.CSRF_COOKIE: csrf},
            headers={"X-CSRF-Token": csrf},
        ) as client:
            # Fork up to turn index 1 (keeps t0 & t1)
            r_fork = await client.post("/chat-sessions/orig-s1/fork", json={"up_to_turn_index": 1})
            assert r_fork.status_code == 200
            new_sid = r_fork.json()["session"]["session_id"]
            assert "(fork)" in r_fork.json()["session"]["title"]
            r_turns = await client.get(f"/chat-sessions/{new_sid}/turns")
            assert len(r_turns.json()["turns"]) == 2
            assert r_turns.json()["turns"][1]["meta"]["thinking_ms"] == 200

            # Mentions returns hello.py, hides .env
            r_men = await client.get("/context/mentions?q=")
            assert r_men.status_code == 200
            files = r_men.json()["files"]
            assert "hello.py" in files
            assert ".env" not in files

            # Squads CRUD
            r_sq_list = await client.get("/squads")
            assert any(s["slug"] == "feature-delivery" for s in r_sq_list.json()["squads"])
            r_sq_add = await client.post(
                "/squads",
                json={
                    "name": "Quick Pair",
                    "pattern": "debate",
                    "participants": ["dev", "qa"],
                    "rounds": 2,
                },
            )
            assert r_sq_add.status_code == 200
            sq_slug = r_sq_add.json()["squad"]["slug"]
            assert sq_slug == "quick-pair"
            r_sq_del = await client.delete(f"/squads/{sq_slug}")
            assert r_sq_del.status_code == 200

        # Non-owner cannot fork admin's session
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies={SESSION_COOKIE: m_tok, wm.CSRF_COOKIE: csrf},
            headers={"X-CSRF-Token": csrf},
        ) as mem_client:
            r_forb = await mem_client.post("/chat-sessions/orig-s1/fork", json={})
            assert r_forb.status_code == 403

        # Built-in squad cannot be deleted
        with pytest.raises(ValueError):
            await SquadStore(db).delete_squad("feature-delivery")
    finally:
        wm.db, wm.CONFIG = orig_db, orig_cfg
        await db.close()


@pytest.mark.asyncio
async def test_bot_builder_enriched_refine_import_and_playground() -> None:
    spec = {
        "slug": "code-helper",
        "name": "Code Helper",
        "description": "Helps review code",
        "avatar": "🧠",
        "starter_prompts": ["Review git diff", "Explain architecture"],
        "knowledge_notes": "Prefer minimal patches.",
        "preferred_model": "ollama:gemma4:e4b",
        "system_prompt": "Be thorough and accurate.",
        "tools": ["file_read", "file_write", "grep"],
        "policy_preset": "standard",
    }
    toml_bundle = render_soul_toml(spec)
    parsed = parse_imported_bot_bundle(toml_bundle)
    assert parsed["avatar"] == "🧠"
    assert parsed["starter_prompts"] == ["Review git diff", "Explain architecture"]
    assert parsed["knowledge_notes"] == "Prefer minimal patches."
    assert parsed["preferred_model"] == "ollama:gemma4:e4b"

    # Reject forbidden tools on security role import
    with pytest.raises(ValueError):
        parse_imported_bot_bundle(
            '{"slug":"security","name":"Sec","system_prompt":"x","tools":["shell_run"]}'
        )

    refined = await refine_bot_spec(spec, "buat read-only dan ringkas dalam bahasa indonesia")
    assert refined["policy_preset"] == "readonly"
    assert "file_write" not in refined["tools"]
    assert "concise" in refined["system_prompt"].lower()
    assert "indonesian" in refined["system_prompt"].lower()

    # Live playground endpoint does not touch roles/ on disk
    db = await _fresh_db()
    orig_db, orig_cfg = wm.db, wm.CONFIG
    wm.db = db
    wm.CONFIG = AppConfig(db_path=":memory:")
    try:

        async def _fake_stream(provider, model, messages, tools=None, max_tokens=4096):
            yield LLMChunk(type="text", text="Playground reply OK")

        with patch("core.llm_client.LLMClient.stream_with_fallback", side_effect=_fake_stream):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
            ) as client:
                r_ref = await client.post(
                    "/bots/refine",
                    json={"spec": spec, "instruction": "read-only"},
                )
                assert r_ref.status_code == 200
                assert r_ref.json()["bot"]["policy_preset"] == "readonly"

                r_test = await client.post(
                    "/bots/test",
                    json={"spec": spec, "message": "hello"},
                )
                assert r_test.status_code == 200
                assert r_test.json()["reply"] == "Playground reply OK"
        assert not (ROOT / "roles" / "code-helper").exists()
    finally:
        wm.db, wm.CONFIG = orig_db, orig_cfg
        await db.close()


def test_wave12_frontend_assets_and_templates_wired() -> None:
    index_html = (ROOT / "web" / "templates" / "index.html").read_text(encoding="utf-8")
    bots_html = (ROOT / "web" / "templates" / "bots.html").read_text(encoding="utf-8")
    timeline_js = (ROOT / "web" / "static" / "chat-timeline.js").read_text(encoding="utf-8")
    chat_js = (ROOT / "web" / "static" / "chat.js").read_text(encoding="utf-8")
    md_js = (ROOT / "web" / "static" / "chat-markdown.js").read_text(encoding="utf-8")

    # chat-timeline.js must load AFTER chat.js to avoid TDZ issues
    assert index_html.index("chat.js") < index_html.index("chat-timeline.js")
    assert "inspector-drawer" in index_html
    assert "quick-bot-modal" in index_html
    assert "mention-menu" in index_html
    assert "btn-mode-plan" in index_html
    assert "bot-playground-out" in bots_html
    assert "/bots/import" in bots_html
    assert "/bots/refine" in bots_html
    assert "/bots/test" in bots_html
    assert "clearAllThinkingTimers" in timeline_js
    assert "X-CSRF-Token" in timeline_js
    assert chat_js.count("X-CSRF-Token") >= 8
    assert "X-CSRF-Token" in md_js
