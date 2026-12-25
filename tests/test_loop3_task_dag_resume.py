"""Loop 3/10 regression tests: durable Task Graph DAG resume, checkpoint owner
isolation, tenant/RBAC propagation, and PostgreSQL-safe ordering.
"""

from __future__ import annotations

import dataclasses

import httpx
import pytest

import web.main as wm
from core.checkpoint import RunCheckpointer
from core.task_executor import TaskGraphExecutor
from core.task_graph import TaskGraph, TaskGraphError, TaskNode
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.users import UserStore
from security.approval import ApprovalGate
from security.auth import SESSION_COOKIE, create_session_token


@pytest.fixture
async def db():
    cfg = AppConfig(db_path=":memory:")
    mgr = DatabaseManager(cfg)
    await mgr.run_migration("migrations/001_initial.sql")
    yield mgr
    await mgr.close()


class _Turn:
    def __init__(self, content: str):
        self.content = content


def _make_cfg(**overrides) -> AppConfig:
    defaults = dict(
        db_path=":memory:",
        task_graph_max_concurrency=2,
        task_graph_max_node_attempts=2,
        task_graph_retry_backoff_sec=0.0,
        task_graph_node_timeout_sec=5,
    )
    defaults.update(overrides)
    return AppConfig(**defaults)


@pytest.mark.asyncio
async def test_dag_resume_skips_completed_and_reruns_failed_and_blocked(db):
    calls: list[str] = []
    seen_tenants: list[str | None] = []
    fail_b = True

    class _FakeAgent:
        def __init__(self, cfg):
            self.cfg = cfg
            self.history = []

        async def run(self, prompt: str):
            calls.append(self.cfg.node_id)
            seen_tenants.append(self.cfg.tenant_id)
            if self.cfg.node_id == "B" and fail_b:
                raise RuntimeError("transient B failure")
            self.history.append(_Turn(f"done:{self.cfg.node_id}"))
            yield

    graph = TaskGraph(
        [
            TaskNode(node_id="A", role="pm", prompt="plan"),
            TaskNode(node_id="B", role="dev", prompt="build", depends_on=["A"]),
            TaskNode(node_id="C", role="qa", prompt="verify", depends_on=["B"]),
        ]
    )
    cfg = _make_cfg()
    exec1 = TaskGraphExecutor(db, cfg, lambda c: _FakeAgent(c), tenant_id="tenant-dag")
    res1 = await exec1.run("tg-1", graph, owner_user_id="7", parent_session_id="ps-1", goal="ship")
    assert res1["status"] == "partial"
    assert res1["nodes"]["A"]["status"] == "completed"
    assert res1["nodes"]["B"]["status"] == "failed"
    assert res1["nodes"]["C"]["status"] == "blocked"
    assert seen_tenants and all(t == "tenant-dag" for t in seen_tenants)
    assert calls.count("A") == 1

    # Resume: B now succeeds; A must NOT run again.
    calls.clear()
    fail_b = False
    exec2 = TaskGraphExecutor(db, cfg, lambda c: _FakeAgent(c), tenant_id="tenant-dag")
    res2 = await exec2.resume("tg-1")
    assert res2["status"] == "completed"
    assert res2["skipped_completed"] == 1
    assert res2["resumed_nodes"] == 2
    assert "A" not in calls
    assert calls == ["B", "C"]

    node_a = await db.fetchone(
        "SELECT attempt_count, result_summary FROM task_nodes WHERE task_id='tg-1' AND node_id='A'"
    )
    node_b = await db.fetchone(
        "SELECT attempt_count, status FROM task_nodes WHERE task_id='tg-1' AND node_id='B'"
    )
    assert node_a["attempt_count"] == 1 and node_a["result_summary"] == "done:A"
    assert node_b["attempt_count"] == 3 and node_b["status"] == "completed"

    # Resuming an already-completed graph is a no-op with 0 agent invocations.
    calls.clear()
    res3 = await exec2.resume("tg-1")
    assert res3["status"] == "completed"
    assert res3["resumed_nodes"] == 0
    assert calls == []


@pytest.mark.asyncio
async def test_dag_resume_rejects_missing_or_running_graph(db):
    cfg = _make_cfg()
    executor = TaskGraphExecutor(db, cfg, lambda c: None)  # type: ignore[arg-type]
    with pytest.raises(TaskGraphError):
        await executor.resume("does-not-exist")

    await db.execute(
        "INSERT INTO task_graphs (id, goal, session_id, status) VALUES ('tg-run', 'g', 's', 'running')"
    )
    with pytest.raises(TaskGraphError):
        await executor.resume("tg-run")


@pytest.mark.asyncio
async def test_tasks_resume_route_ownership_conflict_and_checkpoint_isolation(db, monkeypatch):
    secret = "loop3-secret"
    cfg = dataclasses.replace(
        wm.CONFIG,
        auth_token=secret,
        session_secret=secret,
        strict_ownership=True,
        task_graph_retry_backoff_sec=0.0,
        task_graph_max_node_attempts=1,
    )
    monkeypatch.setattr(wm, "db", db)
    monkeypatch.setattr(wm, "CONFIG", cfg)
    monkeypatch.setattr(wm, "approval_gate", ApprovalGate(db, cfg))

    admin = await UserStore(db, tenant_id="default").upsert_on_login("adm", email="a@ex.com")
    mem_a = await UserStore(db, tenant_id="default").upsert_on_login("mem-a", email="ma@ex.com")
    mem_b = await UserStore(db, tenant_id="default").upsert_on_login("mem-b", email="mb@ex.com")
    assert admin.access_role == "admin"

    def _client(uid: int):
        tok = create_session_token(secret, user_id=uid)
        csrf = f"csrf-{uid}"
        return (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wm.app),
                base_url="http://localhost",
                cookies={SESSION_COOKIE: tok, wm.CSRF_COOKIE: csrf},
            ),
            {"x-csrf-token": csrf, "Accept": "application/json"},
        )

    client_a, hdr_a = _client(mem_a.id)
    client_b, hdr_b = _client(mem_b.id)

    # Seed partial graph owned by mem_a + running graph owned by mem_a.
    await db.execute(
        "INSERT INTO task_graphs (id, goal, owner_user_id, session_id, status) "
        "VALUES ('tg-a', 'resume me', ?, 's-a', 'partial')",
        (str(mem_a.id),),
    )
    await db.execute(
        "INSERT INTO task_nodes (task_id, node_id, role, prompt, depends_on_json, status, "
        "attempt_count, result_summary, session_id) "
        "VALUES ('tg-a', 'n1', 'pm', 'p1', '[]', 'completed', 1, 'ok1', 'tg-a:n1')"
    )
    await db.execute(
        "INSERT INTO task_nodes (task_id, node_id, role, prompt, depends_on_json, status, "
        "attempt_count, error, session_id) "
        "VALUES ('tg-a', 'n2', 'dev', 'p2', '[\"n1\"]', 'failed', 1, 'boom', 'tg-a:n2')"
    )
    await db.execute(
        "INSERT INTO task_graphs (id, goal, owner_user_id, session_id, status) "
        "VALUES ('tg-busy', 'busy', ?, 's-b', 'running')",
        (str(mem_a.id),),
    )

    async with client_a, client_b:
        # Ownership check & running conflict check.
        assert (await client_b.post("/tasks/tg-a/resume", headers=hdr_b)).status_code == 403
        assert (await client_a.post("/tasks/tg-busy/resume", headers=hdr_a)).status_code == 409

        # Resume partial graph via mocked AgentLoop.
        class _RouteAgent:
            def __init__(self, agent_cfg, db, approval, question_gate):
                self.cfg = agent_cfg
                self.history = []

            async def run(self, prompt: str):
                self.history.append(_Turn(f"resumed:{self.cfg.node_id}"))
                yield

        monkeypatch.setattr(wm, "AgentLoop", _RouteAgent)
        ok_res = await client_a.post("/tasks/tg-a/resume", headers=hdr_a)
        assert ok_res.status_code == 200
        body = ok_res.json()
        assert body["ok"] is True and body["status"] == "completed"
        assert body["skipped_completed"] == 1 and body["resumed_nodes"] == 1

        # Checkpoint owner isolation under strict_ownership=True.
        cp = RunCheckpointer(db)
        await cp.start_run("run-a", "sa", "pm", "secret A", user_id=str(mem_a.id))
        await cp.start_run("run-b", "sb", "pm", "secret B", user_id=str(mem_b.id))
        list_a = (await client_a.get("/tasks/checkpoints")).json()["checkpoints"]
        assert [r["run_id"] for r in list_a] == ["run-a"]

        # /tasks HTML renders resume button and no raw i18n keys.
        page = await client_a.get("/tasks")
    assert page.status_code == 200
    assert 'id="task-resume-btn"' in page.text
    assert "tasks." not in page.text
