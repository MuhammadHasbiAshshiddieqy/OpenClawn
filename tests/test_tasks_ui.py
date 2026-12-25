"""Test Task Graph DAG Visualizer page & list endpoint (P0 #2)."""

import asyncio
import importlib

import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("OPENCLAWN_DB", str(db_file))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("OPENCLAWN_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("OPENCLAWN_OIDC_ISSUER", raising=False)
    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)
    from fastapi.testclient import TestClient

    with TestClient(web_main.app) as c:
        yield c, web_main


async def _seed_task(db, task_id: str, owner_user_id: str | None = None):
    await db.execute(
        """INSERT INTO task_graphs (id, goal, owner_user_id, session_id, status)
           VALUES (?, ?, ?, 'parent-s', 'completed')""",
        (task_id, f"Goal {task_id}", owner_user_id),
    )
    await db.execute(
        """INSERT INTO task_nodes
           (task_id, node_id, role, prompt, depends_on_json, status, session_id)
           VALUES (?, 'n1', 'pm', 'Plan', '[]', 'completed', ?)""",
        (task_id, f"{task_id}:n1"),
    )
    await db.execute(
        """INSERT INTO task_nodes
           (task_id, node_id, role, prompt, depends_on_json, status, session_id)
           VALUES (?, 'n2', 'dev', 'Build', '["n1"]', 'failed', ?)""",
        (task_id, f"{task_id}:n2"),
    )


def test_tasks_page_empty(client):
    c, _ = client
    resp = c.get("/tasks")
    assert resp.status_code == 200
    assert "Task Graphs" in resp.text


def test_tasks_list_returns_status_counts(client):
    c, web_main = client
    asyncio.run(_seed_task(web_main.db, "tg-1"))
    resp = c.get("/tasks/list")
    assert resp.status_code == 200
    items = resp.json()["tasks"]
    assert len(items) == 1
    assert items[0]["task_id"] == "tg-1"
    assert items[0]["total_nodes"] == 2
    assert items[0]["node_counts"]["completed"] == 1
    assert items[0]["node_counts"]["failed"] == 1


def test_tasks_page_renders_seeded_graph(client):
    c, web_main = client
    asyncio.run(_seed_task(web_main.db, "tg-2"))
    resp = c.get("/tasks?selected=tg-2")
    assert resp.status_code == 200
    assert "Goal tg-2" in resp.text
    assert "dag-stage" in resp.text


def test_tasks_list_owner_isolation(tmp_path, monkeypatch):
    from tests.test_rbac_web import _bootstrap_admin_and_get_id, _login_via_oidc, _make_client_oidc
    from infra.users import UserStore

    with _make_client_oidc(tmp_path, monkeypatch) as c:
        import web.main as web_main

        alice_id = asyncio.run(_bootstrap_admin_and_get_id())
        _login_via_oidc(c, "user-bob")
        bob = asyncio.run(UserStore(web_main.db).get_by_subject("user-bob"))
        asyncio.run(_seed_task(web_main.db, "tg-alice", str(alice_id)))
        asyncio.run(_seed_task(web_main.db, "tg-bob", str(bob.id)))

        ids = {t["task_id"] for t in c.get("/tasks/list").json()["tasks"]}
        assert ids == {"tg-bob"}
