"""Tests for native spawn_subagent delegation tool, safety bounds, and SSE events."""

import asyncio
from unittest.mock import AsyncMock, patch

import pytest

from core.agent_loop import AgentConfig, AgentEvent, AgentLoop
from infra.config import AppConfig
from infra.database import DatabaseManager
from tools.subagent import MAX_SUBAGENT_DEPTH, READ_ONLY_SUBAGENT_TOOLS, SpawnSubagentTool


async def _make_db(tmp_path):
    cfg = AppConfig(db_path=str(tmp_path / "sub.db"), workspace_root=str(tmp_path))
    db = DatabaseManager(cfg)
    await db.run_migration("migrations/001_initial.sql")
    return db, cfg


@pytest.mark.asyncio
async def test_spawn_subagent_single_and_safety_flags(tmp_path):
    db, _ = await _make_db(tmp_path)
    seen_cfgs: list[AgentConfig] = []

    class FakeAgent:
        def __init__(self, cfg):
            seen_cfgs.append(cfg)

        async def run(self, prompt: str):
            yield AgentEvent(type="status", text="tool", detail="file_read")
            yield AgentEvent(type="token", text=f"Done: {prompt}")
            yield AgentEvent(
                type="usage",
                usage={"model": "gemma4:e4b", "tokens_in": 10, "tokens_out": 5},
            )

    try:
        with patch(
            "tools.subagent._build_subagent_loop", side_effect=lambda cfg, _db: FakeAgent(cfg)
        ):
            res = await SpawnSubagentTool().execute(
                {
                    "_session_id": "parent-s1",
                    "_role": "dev",
                    "_user_id": "u-1",
                    "_subagent_depth": 0,
                    "role": "qa",
                    "task": "Review edge cases",
                    "label": "QA Edge Check",
                },
                AsyncMock(),
                db=db,
            )
        assert res["ok"] is True
        assert len(res["subagents"]) == 1
        sub = res["subagents"][0]
        assert sub["status"] == "done"
        assert sub["summary"] == "Done: Review edge cases"
        assert sub["tool_calls"] == 1
        assert sub["tokens_in"] == 10 and sub["tokens_out"] == 5

        cfg = seen_cfgs[0]
        assert cfg.autopilot is True
        assert cfg.trust_mode is False
        assert cfg.persist_history is False
        assert cfg.subagent_depth == 1
        assert cfg.session_id.startswith("parent-s1:sub:")
        assert cfg.allowed_tools_override == READ_ONLY_SUBAGENT_TOOLS
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_spawn_subagent_parallel_and_security_readonly_forced(tmp_path):
    db, _ = await _make_db(tmp_path)
    seen_cfgs: list[AgentConfig] = []

    class FakeAgent:
        def __init__(self, cfg):
            seen_cfgs.append(cfg)

        async def run(self, prompt: str):
            yield AgentEvent(type="token", text=f"ok:{prompt}")

    try:
        with patch(
            "tools.subagent._build_subagent_loop", side_effect=lambda cfg, _db: FakeAgent(cfg)
        ):
            res = await SpawnSubagentTool().execute(
                {
                    "_session_id": "parent-s2",
                    "_role": "security",
                    "tasks": [
                        {"role": "dev", "task": "t1", "read_only": False},
                        {"role": "qa", "task": "t2", "read_only": False},
                    ],
                },
                AsyncMock(),
                db=db,
            )
        assert res["ok"] is True
        assert len(res["subagents"]) == 2
        from roles.registry import load_soul

        sec_allowed = frozenset((load_soul("security").get("tools") or {}).get("allowed") or ())
        expected = READ_ONLY_SUBAGENT_TOOLS & sec_allowed
        assert "web_fetch" not in expected and "web_search" not in expected
        assert all(c.allowed_tools_override == expected for c in seen_cfgs)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_spawn_subagent_depth_limit_and_timeout(tmp_path):
    db, _ = await _make_db(tmp_path)
    try:
        depth_err = await SpawnSubagentTool().execute(
            {"_session_id": "s", "_subagent_depth": MAX_SUBAGENT_DEPTH, "role": "qa", "task": "x"},
            AsyncMock(),
            db=db,
        )
        assert "error" in depth_err

        bad_batch = await SpawnSubagentTool().execute(
            {
                "_session_id": "s",
                "tasks": [{"role": "qa", "task": str(i)} for i in range(5)],
            },
            AsyncMock(),
            db=db,
        )
        assert "error" in bad_batch

        class SlowAgent:
            async def run(self, _prompt: str):
                await asyncio.sleep(5)
                yield AgentEvent(type="token", text="never")

        with (
            patch("tools.subagent.SUBAGENT_TIMEOUT_SEC", 0.05),
            patch("tools.subagent._build_subagent_loop", side_effect=lambda _c, _d: SlowAgent()),
        ):
            timed = await SpawnSubagentTool().execute(
                {"_session_id": "s", "role": "qa", "task": "slow"},
                AsyncMock(),
                db=db,
            )
        assert timed["ok"] is True
        assert timed["subagents"][0]["status"] == "timeout"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_agent_loop_depth_blocks_spawn_subagent(tmp_path):
    db, cfg = await _make_db(tmp_path)
    try:
        loop = AgentLoop(
            AgentConfig(role="dev", session_id="s-d", subagent_depth=MAX_SUBAGENT_DEPTH),
            db=db,
            config=cfg,
        )
        assert loop._tool_allowed("spawn_subagent") is False
        ro_loop = AgentLoop(
            AgentConfig(
                role="dev", session_id="s-ro", allowed_tools_override=READ_ONLY_SUBAGENT_TOOLS
            ),
            db=db,
            config=cfg,
        )
        assert ro_loop._tool_allowed("file_write") is False
        assert ro_loop._tool_allowed("file_read") is True
    finally:
        await db.close()
