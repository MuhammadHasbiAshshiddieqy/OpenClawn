"""Deep Audit Wave 4 regression tests: sandbox DB masking & mount validation, timeout -k / ephemeral cleanup, Workspace NUL & ancestor move protection, MemorySearch & DbQuery tenant isolation, symlink escape defense, Calc/Datetime bounds, Grep single file, Subagent/DAG privilege containment, and ContextVar reset."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import infra.config as config_mod
from core.session_env import session_runtime_context
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.workspace import (
    CURRENT_WORKSPACE_ROOT,
    WorkspaceViolation,
    contains_app_data,
    resolve_in_workspace,
    validate_workdir_candidate,
)
from tools.data import CsvQueryTool, DbQueryTool, MemorySearchTool
from tools.file_ops import FileDeleteTool, FileMoveTool, FileReadTool
from tools.sandbox import SANDBOX_BUILD_TIMEOUT_SEC, DockerSandbox, _sensitive_masks
from tools.sandbox_image import BuildSandboxImageTool, _requirement_line_ok
from tools.search import GrepTool
from tools.shell import DirTreeTool, ListDirTool
from tools.subagent import SpawnSubagentTool
from tools.task_graph_submit import TaskGraphSubmitTool
from tools.utility import CalcTool, DatetimeNowTool


def test_sensitive_masks_covers_app_db_and_rejects_colon_path(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "openclawn.db"
    db_file.write_bytes(b"sqlite")
    wal_file = data_dir / "openclawn.db-wal"
    wal_file.write_bytes(b"wal")
    monkeypatch.setattr(
        config_mod,
        "CONFIG",
        replace(config_mod.CONFIG, workspace_root=str(tmp_path), db_path=str(db_file)),
    )
    masks = _sensitive_masks(str(tmp_path))
    joined = " ".join(masks)
    assert "/dev/null:/work/data/openclawn.db:ro" in joined
    assert "/dev/null:/work/data/openclawn.db-wal:ro" in joined

    bad_dir = tmp_path / "a:rw"
    bad_dir.mkdir()
    (bad_dir / ".env").write_text("SECRET=1")
    with pytest.raises(ValueError, match="safely masked"):
        _sensitive_masks(str(tmp_path))


@pytest.mark.asyncio
async def test_sandbox_timeout_k_ephemeral_name_and_build_marker_validation(tmp_path):
    captured: list[list[str]] = []

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return b"ok", b""

        def kill(self):
            pass

        async def wait(self):
            return 0

    async def _fake_exec(*args, **_kw):
        captured.append(list(args))
        return FakeProc()

    with patch("tools.sandbox.asyncio.create_subprocess_exec", side_effect=_fake_exec):
        res = await DockerSandbox().run_python("print('ok')")
        assert res["exit_code"] == 0
        res2 = await DockerSandbox().run_shell("ls", str(tmp_path))
        assert res2["exit_code"] == 0

    assert any("--name" in c and "-k" in c and "5" in c for c in captured)
    assert BuildSandboxImageTool.timeout_sec == SANDBOX_BUILD_TIMEOUT_SEC
    assert _requirement_line_ok('requests ; python_version >= "3" --global-option=x') is False
    assert _requirement_line_ok("requests>=2.31") is True


def test_workspace_nul_and_contains_app_data_move_guard(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "openclawn.db"
    db_file.write_bytes(b"db")
    cfg = replace(config_mod.CONFIG, workspace_root=str(tmp_path), db_path=str(db_file))
    monkeypatch.setattr(config_mod, "CONFIG", cfg)

    assert contains_app_data(data_dir.resolve(), cfg) is True
    with pytest.raises(WorkspaceViolation):
        resolve_in_workspace("foo\x00bar", str(tmp_path))
    resolved, err = validate_workdir_candidate("foo\x00bar", allowed_roots=(str(tmp_path),))
    assert resolved is None and err is not None


@pytest.mark.asyncio
async def test_file_move_blocks_data_dir_and_delete_unlinks_symlink_only(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_file = data_dir / "openclawn.db"
    db_file.write_bytes(b"db")
    outside = tmp_path.parent / f"outside_target_{tmp_path.name}.txt"
    outside.write_text("KEEP")
    link = tmp_path / "mylink.txt"
    link.symlink_to(outside)

    cfg = replace(config_mod.CONFIG, workspace_root=str(tmp_path), db_path=str(db_file))
    monkeypatch.setattr(config_mod, "CONFIG", cfg)
    tok = CURRENT_WORKSPACE_ROOT.set(str(tmp_path))
    try:
        mv = await FileMoveTool().execute({"source": "data", "destination": "data_copy"}, None)
        assert "error" in mv
        assert db_file.exists()

        dl = await FileDeleteTool().execute({"path": "mylink.txt"}, None)
        assert dl.get("ok") is True
        assert not link.is_symlink()
        assert outside.exists()

        # Range read stops cleanly on large file
        big_txt = tmp_path / "big.txt"
        big_txt.write_text("line\n" * 10000)
        rr = await FileReadTool().execute({"path": "big.txt", "start_line": 1}, None)
        assert rr["truncated"] is True
    finally:
        CURRENT_WORKSPACE_ROOT.reset(tok)
        outside.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_memory_search_and_db_query_tenant_isolation_and_csv_validation(
    tmp_path, monkeypatch
):
    db = DatabaseManager(AppConfig(db_path=str(tmp_path / "w4_data.db")))
    await db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(
        config_mod,
        "CONFIG",
        replace(
            config_mod.CONFIG, auth_token="sec", session_secret="sec", workspace_root=str(tmp_path)
        ),
    )
    try:
        await db.execute(
            "INSERT INTO skills (tenant_id, role, skill_name, skill_content, visibility, status) "
            "VALUES ('tenant-a', 'dev', 'sk-a', 'secret-needle alpha', 'shared', 'active')"
        )
        await db.execute(
            "INSERT INTO memory_l1 (tenant_id, role, key, value) "
            "VALUES ('tenant-a', 'dev', 'k1', 'secret-needle l1')"
        )
        await db.execute(
            "INSERT INTO memory_l2 (tenant_id, role, user_id, fact) "
            "VALUES ('tenant-a', 'dev', 'u1', 'secret-needle l2')"
        )
        for tbl in ("skills", "memory_l1", "memory_l2"):
            r_b = await MemorySearchTool().execute(
                {
                    "query": "secret-needle",
                    "table": tbl,
                    "_role": "dev",
                    "_user_id": "u1",
                    "_tenant_id": "tenant-b",
                },
                None,
                db=db,
            )
            assert r_b["results"] == []
            r_a = await MemorySearchTool().execute(
                {
                    "query": "secret-needle",
                    "table": tbl,
                    "_role": "dev",
                    "_user_id": "u1",
                    "_tenant_id": "tenant-a",
                },
                None,
                db=db,
            )
            assert len(r_a["results"]) == 1

        # DbQueryTool blocks sensitive tables, recursive CTE, and non-default tenant admins
        for sql in (
            "SELECT * FROM vault_secrets",
            "SELECT * FROM custom_tools",
            "SELECT * FROM webhook_triggers",
            "SELECT * FROM sqlite_master",
            "WITH RECURSIVE x(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM x) SELECT * FROM x",
        ):
            res = await DbQueryTool().execute(
                {"sql": sql, "_access_role": "admin", "_tenant_id": "default"}, None, db=db
            )
            assert "error" in res

        res_mt = await DbQueryTool().execute(
            {"sql": "SELECT 1", "_access_role": "admin", "_tenant_id": "tenant-b"}, None, db=db
        )
        assert "error" in res_mt

        # CsvQueryTool rejects multi-char delimiter without crashing
        fcsv = tmp_path / "t.csv"
        fcsv.write_text("a,b\n1,2\n")
        tok = CURRENT_WORKSPACE_ROOT.set(str(tmp_path))
        try:
            rc = await CsvQueryTool().execute({"path": "t.csv", "delimiter": ",,"}, None)
            assert "error" in rc
        finally:
            CURRENT_WORKSPACE_ROOT.reset(tok)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_shell_symlink_escape_grep_single_file_calc_and_datetime_bounds(tmp_path):
    outside_dir = tmp_path.parent / f"esc_{tmp_path.name}"
    outside_dir.mkdir(exist_ok=True)
    (outside_dir / "secret.txt").write_text("nope")
    link_dir = tmp_path / "esc_link"
    link_dir.symlink_to(outside_dir)
    single = tmp_path / "one.py"
    single.write_text("needle_here = 1\n")

    tok = CURRENT_WORKSPACE_ROOT.set(str(tmp_path))
    try:
        ls = await ListDirTool().execute({"path": "."}, None)
        assert all(e["name"] != "esc_link" for e in ls["entries"])
        dt = await DirTreeTool().execute({"path": "."}, None)
        assert "esc_link" not in dt["tree"]
        assert "secret.txt" not in dt["tree"]

        gr = await GrepTool().execute({"pattern": "needle_here", "path": "one.py"}, None)
        assert gr["count"] == 1
        assert gr["matches"][0]["file"] == "one.py"
    finally:
        CURRENT_WORKSPACE_ROOT.reset(tok)
        (outside_dir / "secret.txt").unlink(missing_ok=True)
        outside_dir.rmdir()

    assert "error" in await CalcTool().execute({"expression": "1000000 ** 1000"}, None)
    assert "error" in await CalcTool().execute({"expression": "((((10**100)**20)**20)**20)"}, None)
    assert "error" in await DatetimeNowTool().execute({"add_days": 1e12}, None)
    assert "error" in await DatetimeNowTool().execute({"add_days": "nan"}, None)


@pytest.mark.asyncio
async def test_subagent_privilege_cap_nested_dag_block_and_session_env_reset(tmp_path):
    db = DatabaseManager(
        AppConfig(db_path=str(tmp_path / "w4_sub.db"), workspace_root=str(tmp_path))
    )
    await db.run_migration("migrations/001_initial.sql")
    seen_cfgs = []

    class FakeAgent:
        def __init__(self, cfg):
            seen_cfgs.append(cfg)

        async def run(self, _p):
            if False:
                yield None

    try:
        with patch("tools.subagent._build_subagent_loop", side_effect=lambda c, _d: FakeAgent(c)):
            res = await SpawnSubagentTool().execute(
                {
                    "_session_id": "p1",
                    "_role": "pm",
                    "_user_id": "u1",
                    "role": "dev",
                    "task": "try shell",
                    "read_only": False,
                },
                MagicMock(),
                db=db,
            )
        assert res["ok"] is True
        assert seen_cfgs[0].allowed_tools_override is not None
        assert "shell_run" not in seen_cfgs[0].allowed_tools_override

        nested = await TaskGraphSubmitTool().execute(
            {
                "_session_id": "s1",
                "_subagent_depth": 1,
                "nodes": [{"node_id": "n1", "role": "dev", "prompt": "x"}],
            },
            AsyncMock(),
            db=db,
        )
        assert "error" in nested

        # session_runtime_context resets CURRENT_WORKSPACE_ROOT even if mutated mid-turn
        before = CURRENT_WORKSPACE_ROOT.get()
        cfg_obj = SimpleNamespace(
            tenant_id="default",
            workdir_roots=None,
            workspace_override=None,
            persist_history=False,
            session_id="ctx-1",
        )
        async with session_runtime_context(cfg_obj, db):
            CURRENT_WORKSPACE_ROOT.set(str(tmp_path))
            assert CURRENT_WORKSPACE_ROOT.get() == str(tmp_path)
        assert CURRENT_WORKSPACE_ROOT.get() == before
    finally:
        await db.close()
