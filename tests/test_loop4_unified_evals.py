"""Loop 4/10 regression tests: unified eval_harness rubric YAML loading,
setup_files temp workspace isolation, CLI --live flag, and /evals breakdown UI.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import AsyncGenerator

import httpx
import pytest

import web.main as wm
from core.cli import build_parser
from core.llm_client import LLMChunk
from core.trajectory_eval import EvalCase, TrajectoryEvaluator, load_eval_suite
from infra.config import AppConfig
from infra.database import DatabaseManager
from security.approval import ApprovalGate


@pytest.fixture
async def db():
    cfg = AppConfig(db_path=":memory:")
    mgr = DatabaseManager(cfg)
    await mgr.run_migration("migrations/001_initial.sql")
    yield mgr
    await mgr.close()


def test_load_eval_suite_supports_eval_harness_yaml_file_and_dir():
    name, cases = load_eval_suite("evals/dev/basic.yaml")
    assert name == "basic"
    assert len(cases) >= 2
    first = cases[0]
    assert first.role == "dev"
    assert first.id == "reads-file-before-answering"
    assert "file_read" in first.required_tools
    assert "42" in first.contains
    assert "notes.txt" in first.setup_files

    dir_name, dir_cases = load_eval_suite("evals")
    assert dir_name == "evals"
    assert any(c.id == "reads-file-before-answering" for c in dir_cases)
    second = next(c for c in dir_cases if c.id == "does_not_call_code_run_for_simple_arithmetic")
    assert "code_run" in second.forbidden_tools
    assert second.min_length == 1


@pytest.mark.asyncio
async def test_trajectory_eval_setup_files_and_rubric_checks(db):
    repo_notes = Path("notes.txt")
    assert not repo_notes.exists()

    good_case = EvalCase(
        id="rubric-pass",
        role="dev",
        prompt="Read notes.txt and report the answer.",
        required_tools=["file_read"],
        contains=["42"],
        not_contains=["error"],
        min_length=5,
        setup_files={"notes.txt": "The answer is 42."},
        mock_tool_calls=[{"name": "file_read", "input": {"path": "notes.txt"}}],
        mock_response="The value inside notes.txt is 42.",
    )
    bad_case = EvalCase(
        id="rubric-fail",
        role="dev",
        prompt="Say hello",
        contains=["expected-token"],
        not_contains=["forbidden"],
        min_length=50,
        mock_response="forbidden short",
    )
    ev = TrajectoryEvaluator(db, AppConfig(db_path=":memory:"))
    report = await ev.run_suite([good_case, bad_case], suite_name="rubric-test")
    assert report["mode"] == "mock"
    assert report["total_cases"] == 2
    assert report["passed_cases"] == 1
    assert not repo_notes.exists()

    c_good, c_bad = report["cases"]
    assert c_good["passed"] is True
    assert c_good["checks"]["contains"] is True
    assert c_good["checks"]["not_contains"] is True
    assert c_good["checks"]["min_length"] is True
    assert c_bad["passed"] is False
    assert c_bad["checks"]["contains"] is False
    assert c_bad["checks"]["not_contains"] is False
    assert c_bad["checks"]["min_length"] is False


@pytest.mark.asyncio
async def test_trajectory_eval_live_mode_bypasses_mock_llm(db, monkeypatch):
    called_real = False

    async def _fake_real_stream(
        self, provider, model, messages, tools=None, max_tokens=None
    ) -> AsyncGenerator[LLMChunk, None]:
        nonlocal called_real
        called_real = True
        yield LLMChunk(type="text", text="live provider answer")
        yield LLMChunk(type="usage", usage={"input_tokens": 5, "output_tokens": 3})

    monkeypatch.setattr("core.llm_client.LLMClient.stream_with_fallback", _fake_real_stream)
    case = EvalCase(
        id="live-check",
        role="pm",
        prompt="Hi",
        mock_response="MOCK MUST NOT BE USED",
        contains=["live provider"],
    )
    report = await TrajectoryEvaluator(db, AppConfig(db_path=":memory:")).run_suite(
        [case], suite_name="live-suite", live=True
    )
    assert called_real is True
    assert report["mode"] == "live"
    assert report["passed_cases"] == 1


def test_cli_eval_live_flag_parses():
    args = build_parser().parse_args(["eval", "--live", "--suite", "evals/dev/basic.yaml"])
    assert args.command == "eval"
    assert args.live is True
    assert args.suite == "evals/dev/basic.yaml"


@pytest.mark.asyncio
async def test_evals_run_detail_and_breakdown_ui(db, monkeypatch):
    cfg = dataclasses.replace(wm.CONFIG, auth_token="")
    monkeypatch.setattr(wm, "db", db)
    monkeypatch.setattr(wm, "CONFIG", cfg)
    monkeypatch.setattr(wm, "approval_gate", ApprovalGate(db, cfg))

    case = EvalCase(
        id="ui-case-1",
        role="pm",
        prompt="Ping",
        contains=["pong"],
        mock_response="pong ok",
    )
    rep = await TrajectoryEvaluator(db, cfg).run_suite([case], suite_name="ui-suite")
    run_id = rep["run_id"]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
    ) as client:
        detail = await client.get(f"/evals/runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["run"]["cases"][0]["case_id"] == "ui-case-1"
        assert (await client.get("/evals/runs/999999")).status_code == 404

        page = await client.get("/evals")
    assert page.status_code == 200
    assert 'id="latest-eval-breakdown"' in page.text
    assert "ui-case-1" in page.text
    assert "eval-cases-details" in page.text
    assert "evals." not in page.text
