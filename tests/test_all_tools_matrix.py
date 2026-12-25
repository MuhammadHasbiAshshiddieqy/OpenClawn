"""Exhaustive verification matrix covering ALL 40 tools in TOOL_REGISTRY + bug fixes."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from core.bot_builder import TOOL_GROUPS
from core.llm_client import to_ollama_tools
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.workspace import CURRENT_WORKSPACE_ROOT, CURRENT_WORKDIR_ROOTS
from tools import TOOL_REGISTRY
from tools.sandbox import SandboxUnavailable

TESTED_TOOLS: set[str] = set()


def _mark(name: str):
    TESTED_TOOLS.add(name)
    return TOOL_REGISTRY[name]


def _use_workspace(tmp_path):
    t1 = CURRENT_WORKSPACE_ROOT.set(str(tmp_path))
    t2 = CURRENT_WORKDIR_ROOTS.set((str(tmp_path),))
    return t1, t2


def _reset_workspace(tokens):
    CURRENT_WORKSPACE_ROOT.reset(tokens[0])
    CURRENT_WORKDIR_ROOTS.reset(tokens[1])


def test_all_40_schemas_valid_for_providers_and_bot_builder():
    builtin = {k: v for k, v in TOOL_REGISTRY.items() if not k.startswith(("mcp__", "custom__"))}
    assert len(builtin) == 41
    grouped = {name for names in TOOL_GROUPS.values() for name in names}
    assert grouped == set(builtin.keys()), (
        f"TOOL_GROUPS mismatch: missing={set(builtin) - grouped}, extra={grouped - set(builtin)}"
    )

    schemas = [tool.schema() for tool in builtin.values()]
    ollama_tools = to_ollama_tools(schemas)
    assert len(ollama_tools) == 41

    for name, tool in builtin.items():
        s = tool.schema()
        assert s["name"] == name
        assert s.get("description") and isinstance(s["description"], str)
        inp = s["input_schema"]
        assert inp.get("type") == "object"
        props = inp.get("properties", {})
        for req in inp.get("required", []):
            assert req in props, f"{name}: required '{req}' missing from properties"


@pytest.mark.asyncio
async def test_filesystem_tools_and_bug_fixes(tmp_path):
    tokens = _use_workspace(tmp_path)
    vault = AsyncMock()
    try:
        (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (tmp_path / "sub").mkdir()

        # file_write
        wr = await _mark("file_write").execute(
            {"path": "sub/hello.txt", "content": "line1\nline2\nline3\nline4\n"}, vault
        )
        assert wr["ok"] is True

        # file_read full + line range
        fr = await _mark("file_read").execute(
            {"path": "sub/hello.txt", "start_line": 2, "end_line": 3}, vault
        )
        assert fr["content"] == "line2\nline3\n"
        assert fr["start_line"] == 2 and fr["end_line"] == 3 and fr["total_lines"] == 4
        bad_range = await TOOL_REGISTRY["file_read"].execute(
            {"path": "sub/hello.txt", "start_line": 5, "end_line": 2}, vault
        )
        assert "error" in bad_range

        # read_many
        rm = await _mark("read_many").execute({"paths": ["sub/hello.txt", ".env"]}, vault)
        assert rm["count"] == 2
        assert "content" in rm["files"][0]
        assert "error" in rm["files"][1]

        # file_edit + directory guard
        fe = await _mark("file_edit").execute(
            {"path": "sub/hello.txt", "old_string": "line2", "new_string": "LINE2"}, vault
        )
        assert fe["ok"] is True
        assert "error" in await TOOL_REGISTRY["file_edit"].execute(
            {"path": "sub", "old_string": "a", "new_string": "b"}, vault
        )

        # file_append
        fa = await _mark("file_append").execute(
            {"path": "sub/hello.txt", "content": "line5\n"}, vault
        )
        assert fa["ok"] is True

        # apply_patch + non-dict edit + directory guard
        ap = await _mark("apply_patch").execute(
            {
                "path": "sub/hello.txt",
                "edits": [{"old_string": "LINE2", "new_string": "L2"}],
            },
            vault,
        )
        assert ap["ok"] is True
        assert "error" in await TOOL_REGISTRY["apply_patch"].execute(
            {"path": "sub/hello.txt", "edits": ["not-a-dict"]}, vault
        )
        assert "error" in await TOOL_REGISTRY["apply_patch"].execute(
            {"path": "sub", "edits": [{"old_string": "a", "new_string": "b"}]}, vault
        )

        # file_info
        fi = await _mark("file_info").execute({"path": "sub/hello.txt"}, vault)
        assert fi["exists"] is True and fi["type"] == "file" and fi["line_count"] == 5
        assert len(fi["sha256"]) == 64
        fi_dir = await TOOL_REGISTRY["file_info"].execute({"path": "sub"}, vault)
        assert fi_dir["type"] == "dir"

        # file_move + overwrite guard + traversal block
        mv = await _mark("file_move").execute(
            {"source": "sub/hello.txt", "destination": "moved/hello.txt"}, vault
        )
        assert mv["ok"] is True
        assert "error" in await TOOL_REGISTRY["file_move"].execute(
            {"source": "moved/hello.txt", "destination": "../evil.txt"}, vault
        )

        # file_write target then check overwrite=False blocks overwrite
        await TOOL_REGISTRY["file_write"].execute({"path": "dup.txt", "content": "x"}, vault)
        assert "error" in await TOOL_REGISTRY["file_move"].execute(
            {"source": "moved/hello.txt", "destination": "dup.txt", "overwrite": False}, vault
        )
        assert (
            await TOOL_REGISTRY["file_move"].execute(
                {"source": "moved/hello.txt", "destination": "dup.txt", "overwrite": True}, vault
            )
        )["ok"] is True

        # file_delete (file, empty dir, refuses non-empty dir, refuses root, refuses .env)
        assert "error" in await _mark("file_delete").execute({"path": "."}, vault)
        assert "error" in await TOOL_REGISTRY["file_delete"].execute({"path": ".env"}, vault)
        # sub is empty now, moved is empty now
        assert (await TOOL_REGISTRY["file_delete"].execute({"path": "sub"}, vault))["ok"] is True
        assert (await TOOL_REGISTRY["file_delete"].execute({"path": "dup.txt"}, vault))[
            "ok"
        ] is True
        await TOOL_REGISTRY["file_write"].execute({"path": "nonempty/a.txt", "content": "1"}, vault)
        assert "error" in await TOOL_REGISTRY["file_delete"].execute({"path": "nonempty"}, vault)
        assert (await TOOL_REGISTRY["file_delete"].execute({"path": "nonempty/a.txt"}, vault))[
            "ok"
        ] is True
        assert (await TOOL_REGISTRY["file_delete"].execute({"path": "nonempty"}, vault))[
            "ok"
        ] is True
    finally:
        _reset_workspace(tokens)


@pytest.mark.asyncio
async def test_search_and_tree_tools(tmp_path):
    tokens = _use_workspace(tmp_path)
    vault = AsyncMock()
    try:
        (tmp_path / ".env").write_text("API_KEY=secret\n", encoding="utf-8")
        (tmp_path / ".venv").mkdir()
        (tmp_path / ".venv" / "ignored.py").write_text("HelloWorld\n", encoding="utf-8")
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "app.py").write_text("HelloWorld = 1\n", encoding="utf-8")

        # list_dir hides .env and sets truncated
        ld = await _mark("list_dir").execute({"path": "."}, vault)
        names = [e["name"] for e in ld["entries"]]
        assert "src" in names and ".env" not in names
        assert ld["truncated"] is False

        # dir_tree skips .venv & .env
        dt = await _mark("dir_tree").execute({"path": ".", "max_depth": 3}, vault)
        assert "src/" in dt["tree"] and "app.py" in dt["tree"]
        assert ".venv" not in dt["tree"] and ".env" not in dt["tree"]

        # glob
        gl = await _mark("glob").execute({"pattern": "**/*.py"}, vault)
        assert "src/app.py" in gl["matches"]

        # grep case_insensitive + prunes .venv
        gr_cs = await _mark("grep").execute({"pattern": "helloworld"}, vault)
        assert gr_cs["count"] == 0
        gr_ci = await TOOL_REGISTRY["grep"].execute(
            {"pattern": "helloworld", "case_insensitive": True}, vault
        )
        assert gr_ci["count"] == 1
        assert gr_ci["matches"][0]["file"] == "src/app.py"

        # set_workdir
        sw = await _mark("set_workdir").execute(
            {"path": str(tmp_path / "src"), "_session_id": "s-wd"}, vault
        )
        assert sw["ok"] is True
    finally:
        _reset_workspace(tokens)


@pytest.mark.asyncio
async def test_document_tools_roundtrip_and_guards(tmp_path):
    tokens = _use_workspace(tmp_path)
    vault = AsyncMock()
    try:
        dw = _mark("doc_write")
        dr = _mark("doc_read")
        pw = _mark("pdf_write")
        pr = _mark("pdf_read")

        # Nested subdir creation + DOCX roundtrip
        assert (
            await dw.execute(
                {
                    "path": "out/spec.docx",
                    "format": "docx",
                    "content": {
                        "title": "Spec",
                        "sections": [{"heading": "H1", "body": "DocxBody"}],
                    },
                },
                vault,
            )
        )["ok"] is True
        r_docx = await dr.execute({"path": "out/spec.docx"}, vault)
        assert r_docx["format"] == "docx" and "DocxBody" in r_docx["content"]

        # PPTX roundtrip
        assert (
            await dw.execute(
                {
                    "path": "out/deck.pptx",
                    "format": "pptx",
                    "content": {
                        "title": "Deck",
                        "slides": [{"title": "S1", "bullets": ["PptxBullet"]}],
                    },
                },
                vault,
            )
        )["ok"] is True
        r_pptx = await dr.execute({"path": "out/deck.pptx"}, vault)
        assert r_pptx["format"] == "pptx" and "PptxBullet" in r_pptx["content"]

        # XLSX roundtrip
        assert (
            await dw.execute(
                {
                    "path": "out/sheet.xlsx",
                    "format": "xlsx",
                    "content": {"sheet": "Data", "headers": ["k", "v"], "rows": [["alpha", 42]]},
                },
                vault,
            )
        )["ok"] is True
        r_xlsx = await dr.execute({"path": "out/sheet.xlsx", "sheet": "Data"}, vault)
        assert (
            r_xlsx["format"] == "xlsx"
            and "alpha" in r_xlsx["content"]
            and "42" in r_xlsx["content"]
        )

        # Non-dict section guard
        bad_sec = await dw.execute(
            {"path": "out/bad.docx", "format": "docx", "content": {"sections": ["oops"]}},
            vault,
        )
        assert "error" in bad_sec

        # PDF roundtrip + dir guard
        assert (
            await pw.execute(
                {
                    "path": "out/report.pdf",
                    "content": {
                        "title": "Report",
                        "sections": [{"heading": "Sum", "body": "PdfBody"}],
                    },
                },
                vault,
            )
        )["ok"] is True
        r_pdf = await pr.execute({"path": "out/report.pdf"}, vault)
        assert "PdfBody" in r_pdf["text"]
        assert "error" in await pr.execute({"path": "out"}, vault)
    finally:
        _reset_workspace(tokens)


@pytest.mark.asyncio
async def test_data_memory_and_utility_tools(tmp_path):
    tokens = _use_workspace(tmp_path)
    vault = AsyncMock()
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration("migrations/001_initial.sql")
    try:
        # csv_query
        (tmp_path / "sales.csv").write_text(
            "name,amount,region\nA,100,ID\nB,250,SG\nC,150,ID\n", encoding="utf-8"
        )
        (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
        cq = await _mark("csv_query").execute(
            {
                "path": "sales.csv",
                "where": {"column": "amount", "op": "gt", "value": 120},
                "columns": ["name", "amount"],
                "sort_by": "amount",
                "desc": True,
                "aggregate": {"column": "amount", "op": "sum"},
            },
            vault,
        )
        assert cq["matched_rows"] == 2
        assert cq["rows"][0]["name"] == "B"
        assert cq["aggregate"]["value"] == 400.0
        assert "error" in await TOOL_REGISTRY["csv_query"].execute({"path": ".env"}, vault)

        # memory_write + memory_search per-user isolation
        mw = _mark("memory_write")
        ms = _mark("memory_search")
        await mw.execute(
            {
                "fact": "Alice prefers dark theme",
                "importance": 5,
                "_role": "dev",
                "_user_id": "alice",
            },
            vault,
            db=db,
        )
        res_alice = await ms.execute(
            {"query": "dark theme", "table": "memory_l2", "_role": "dev", "_user_id": "alice"},
            vault,
            db=db,
        )
        res_bob = await ms.execute(
            {"query": "dark theme", "table": "memory_l2", "_role": "dev", "_user_id": "bob"},
            vault,
            db=db,
        )
        assert res_alice["count"] == 1
        assert res_bob["count"] == 0

        # db_query keyword bypass fix
        dq = _mark("db_query")
        assert "error" in await dq.execute({"sql": "SELECT 1\nDELETE\tFROM skills"}, vault, db=db)
        assert "error" in await dq.execute({"sql": "SELECT (DROP TABLE skills)"}, vault, db=db)
        ok_dq = await dq.execute(
            {"sql": "SELECT created_at FROM routing_events LIMIT 1"}, vault, db=db
        )
        assert "rows" in ok_dq

        # json_query
        jq = await _mark("json_query").execute({"json": {"a": [{"b": 99}]}, "path": "a.0.b"}, vault)
        assert jq["value"] == 99

        # calc (safe AST + DoS/escape blocking)
        calc = _mark("calc")
        assert (await calc.execute({"expression": "sqrt(144) + mean([10, 20, 30])"}, vault))[
            "result"
        ] == 32.0
        assert "error" in await calc.execute({"expression": "9**9**9"}, vault)
        assert "error" in await calc.execute({"expression": "__import__('os').system('id')"}, vault)
        assert "error" in await calc.execute({"expression": "(1).__class__"}, vault)

        # diff_text (inline + files + traversal blocked)
        dt = _mark("diff_text")
        inline = await dt.execute({"text_a": "a\nb\n", "text_b": "a\nc\n"}, vault)
        assert inline["changed"] is True and "-b" in inline["diff"] and "+c" in inline["diff"]
        (tmp_path / "f1.txt").write_text("one\ntwo\n", encoding="utf-8")
        (tmp_path / "f2.txt").write_text("one\nthree\n", encoding="utf-8")
        fd = await dt.execute({"path_a": "f1.txt", "path_b": "f2.txt"}, vault)
        assert fd["changed"] is True and "+three" in fd["diff"]
        assert "error" in await dt.execute({"path_a": "../etc/passwd", "path_b": "f2.txt"}, vault)

        # datetime_now
        dn = _mark("datetime_now")
        now_jkt = await dn.execute(
            {"timezone": "Asia/Jakarta", "add_days": 1, "diff_from": "2020-01-01T00:00:00Z"}, vault
        )
        assert now_jkt["timezone"] == "Asia/Jakarta" and now_jkt["diff_days"] > 100
        assert "error" in await dn.execute({"timezone": "Mars/Olympus"}, vault)
    finally:
        await db.close()
        _reset_workspace(tokens)


@pytest.mark.asyncio
async def test_sandbox_web_and_agent_tools_graceful(tmp_path):
    tokens = _use_workspace(tmp_path)
    vault = AsyncMock()
    vault.get.side_effect = ValueError("missing key")
    db = DatabaseManager(AppConfig(db_path=":memory:"))
    await db.run_migration("migrations/001_initial.sql")
    try:
        # SandboxUnavailable handled gracefully across all docker-backed tools
        for name, payload in (
            ("code_run", {"code": "print(1)"}),
            ("shell_run", {"command": "ls"}),
            ("git_status", {}),
            ("git_diff", {}),
            ("git_log", {}),
            ("build_sandbox_image", {"path": "requirements.txt"}),
            ("sandbox_persist_enable", {"_session_id": "s-p"}),
        ):
            tool = _mark(name)
            if name == "build_sandbox_image":
                (tmp_path / "requirements.txt").write_text("pytest==8.0.0\n", encoding="utf-8")
            with (
                patch.object(
                    tool.sandbox, "run_python", side_effect=SandboxUnavailable("no docker")
                )
                if name == "code_run"
                else patch.object(
                    tool.sandbox, "run_shell", side_effect=SandboxUnavailable("no docker")
                )
                if name in ("shell_run", "git_status", "git_diff", "git_log")
                else patch.object(
                    tool.sandbox, "build_project_image", side_effect=SandboxUnavailable("no docker")
                )
                if name == "build_sandbox_image"
                else patch.object(
                    tool.sandbox, "create_persistent", side_effect=SandboxUnavailable("no docker")
                )
            ):
                res = await tool.execute(payload, vault, db=db)
                assert "error" in res and "Docker" in res["error"]

        # Web tools SSRF + graceful missing key + bad max_results
        assert "error" in await _mark("web_fetch").execute({"url": "http://127.0.0.1/"}, vault)
        assert "error" in await _mark("http_request").execute({"url": "http://127.0.0.1/"}, vault)
        ws = await _mark("web_search").execute({"query": "test", "max_results": "oops"}, vault)
        assert "error" in ws and "TAVILY_API_KEY" in ws["error"]

        # Agent interaction/orchestration tools
        assert "answer" in await _mark("ask_user").execute({"question": "ok?"}, vault)
        td = await _mark("todo_write").execute(
            {"_session_id": "s-t", "todos": [{"content": "step 1", "status": "in_progress"}]},
            vault,
            db=db,
        )
        assert td["ok"] is True
        rb = await _mark("report_blocker").execute(
            {"_session_id": "s-t", "_role": "dev", "summary": "missing env", "severity": "low"},
            vault,
            db=db,
        )
        assert rb["ok"] is True
        tg = await _mark("task_graph_submit").execute(
            {"_session_id": "s-t", "nodes": [{"node_id": "a", "role": "badrole", "prompt": "x"}]},
            vault,
            db=db,
        )
        assert "error" in tg
        sa_bad = await _mark("spawn_subagent").execute(
            {"_session_id": "s-t", "_role": "dev", "role": "no_such_role", "task": "x"},
            vault,
            db=db,
        )
        assert "error" in sa_bad
        sa_depth = await _mark("spawn_subagent").execute(
            {"_session_id": "s-t", "_role": "dev", "_subagent_depth": 2, "role": "qa", "task": "x"},
            vault,
            db=db,
        )
        assert "error" in sa_depth and "kedalaman" in sa_depth["error"]
    finally:
        await db.close()
        _reset_workspace(tokens)


def test_every_registered_tool_was_exercised():
    builtin = {k for k in TOOL_REGISTRY if not k.startswith(("mcp__", "custom__"))}
    assert TESTED_TOOLS == builtin, f"Untested tools: {builtin - TESTED_TOOLS}"
    assert asyncio.iscoroutinefunction(TOOL_REGISTRY["calc"].execute)
