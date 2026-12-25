"""Deep Audit Wave 2 regression tests: full multi-tenant isolation on secondary tables, signed info flash cookie, Permissions-Policy header, and upgrade migration safety."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest

import web.main as wm
from core.activity import ActivityTimeline
from core.autopilot import AutopilotStore, _iso, _utcnow
from core.conversation import ConversationOrchestrator, PipelineStrategy
from core.crystallizer import ConfidenceCrystallizer
from core.task_executor import TaskGraphExecutor
from core.task_graph import TaskGraph, TaskNode
from infra.database import DatabaseManager
from infra.tenant import CURRENT_TENANT_ID
from infra.users import UserStore
from memory.curator import SkillCuratorManager
from memory.user_model import UserModel
from security.auth import create_session_token
from tools.blocker import ReportBlockerTool


async def _make_tenant_clients(test_db: DatabaseManager, secret: str):
    store_a = UserStore(test_db, tenant_id="tenant-a")
    store_b = UserStore(test_db, tenant_id="tenant-b")
    user_a = await store_a.upsert_on_login("sub-a", "a@example.com", "Admin A")
    user_b = await store_b.upsert_on_login("sub-b", "b@example.com", "Admin B")
    tok_a = create_session_token(secret, user_id=user_a.id)
    tok_b = create_session_token(secret, user_id=user_b.id)
    csrf_a = "csrf-token-a"
    csrf_b = "csrf-token-b"
    cookies_a = {"openclawn_session": tok_a, wm.CSRF_COOKIE: csrf_a}
    cookies_b = {"openclawn_session": tok_b, wm.CSRF_COOKIE: csrf_b}
    return user_a, user_b, cookies_a, csrf_a, cookies_b, csrf_b


@pytest.mark.asyncio
async def test_task_graphs_and_a2a_multitenant_isolation(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "mt_tasks.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    cfg = replace(wm.CONFIG, auth_token="secret-xyz", session_secret="secret-xyz")
    monkeypatch.setattr(wm, "db", test_db)
    monkeypatch.setattr(wm, "CONFIG", cfg)
    try:
        user_a, _user_b, cookies_a, _csrf_a, cookies_b, csrf_b = await _make_tenant_clients(
            test_db, cfg.session_secret
        )

        class _FakeAgent:
            def __init__(self):
                self.history = [SimpleNamespace(content="done")]

            async def run(self, _prompt):
                if False:
                    yield None

        executor = TaskGraphExecutor(test_db, cfg, lambda _c: _FakeAgent(), tenant_id="tenant-a")
        graph = TaskGraph([TaskNode(node_id="n1", role="dev", prompt="build")])
        graph.validate()
        res = await executor.run("tg-a1", graph, str(user_a.id), "sess-a1", goal="Tenant A secret")
        assert res["status"] == "completed"

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies=cookies_a,
        ) as ca:
            listed_a = await ca.get("/tasks/list")
            assert listed_a.status_code == 200
            assert any(t["task_id"] == "tg-a1" for t in listed_a.json()["tasks"])
            assert (await ca.get("/tasks/tg-a1")).status_code == 200
            assert (await ca.get("/a2a/tasks/tg-a1")).status_code == 200

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies=cookies_b,
        ) as cb:
            listed_b = await cb.get("/tasks/list")
            assert listed_b.status_code == 200
            assert listed_b.json()["tasks"] == []
            assert (await cb.get("/tasks/tg-a1")).status_code == 404
            assert (await cb.get("/tasks/tg-a1/timeline")).status_code == 404
            assert (await cb.get("/a2a/tasks/tg-a1")).status_code == 404
            res_b = await cb.post(
                "/tasks/tg-a1/resume",
                headers={"Accept": "application/json", "X-CSRF-Token": csrf_b},
            )
            assert res_b.status_code == 404
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_conversations_handoffs_and_blockers_multitenant_isolation(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "mt_conv_blk.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    cfg = replace(wm.CONFIG, auth_token="secret-xyz", session_secret="secret-xyz")
    monkeypatch.setattr(wm, "db", test_db)
    monkeypatch.setattr(wm, "CONFIG", cfg)
    try:
        user_a, _user_b, cookies_a, _csrf_a, cookies_b, csrf_b = await _make_tenant_clients(
            test_db, cfg.session_secret
        )

        # Conversation + handoff in tenant-a
        orch = ConversationOrchestrator(
            strategy=PipelineStrategy(["pm"]),
            db=test_db,
            agent_factory=lambda _role: None,
            session_id="conv-a1",
            config=cfg,
            pattern="pipeline",
            owner_user_id=str(user_a.id),
            tenant_id="tenant-a",
        )
        await orch._persist(
            "Tenant A confidential roadmap",
            SimpleNamespace(transcript=[("user", "Tenant A confidential roadmap")]),
            "strategy_done",
            {"turns": 1, "cost_usd": 0.01},
        )
        await orch._record_handoff("pm", "plan task", '{"summary":"ok"}')

        # Blocker in tenant-a
        tok = CURRENT_TENANT_ID.set("tenant-a")
        try:
            res = await ReportBlockerTool().execute(
                {
                    "_session_id": "conv-a1",
                    "_role": "dev",
                    "summary": "Tenant A secret blocker",
                    "severity": "high",
                },
                vault=None,
                db=test_db,
            )
            assert res["ok"] is True
        finally:
            CURRENT_TENANT_ID.reset(tok)
        blocker = await test_db.fetchone(
            "SELECT id, tenant_id, status FROM agent_blockers WHERE summary=?",
            ("Tenant A secret blocker",),
        )
        assert blocker["tenant_id"] == "tenant-a"

        # ActivityTimeline isolation
        ev_a = await ActivityTimeline(test_db).recent(tenant_id="tenant-a")
        ev_b = await ActivityTimeline(test_db).recent(tenant_id="tenant-b")
        kinds_a = {e["kind"] for e in ev_a}
        assert {"conversation", "handoff", "blocker"}.issubset(kinds_a)
        assert ev_b == []

        # HTTP /conversations, /activity, /blockers/resolve isolation
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies=cookies_a,
        ) as ca:
            r_conv_a = await ca.get("/conversations")
            assert "Tenant A confidential roadmap" in r_conv_a.text
            r_act_a = await ca.get("/activity")
            assert "Tenant A secret blocker" in r_act_a.text

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app),
            base_url="http://localhost",
            cookies=cookies_b,
        ) as cb:
            r_conv_b = await cb.get("/conversations")
            assert "Tenant A confidential roadmap" not in r_conv_b.text
            r_act_b = await cb.get("/activity")
            assert "Tenant A secret blocker" not in r_act_b.text
            await cb.post(
                "/blockers/resolve",
                data={"blocker_id": str(blocker["id"])},
                headers={"X-CSRF-Token": csrf_b},
                follow_redirects=False,
            )

        still_open = await test_db.fetchone(
            "SELECT status FROM agent_blockers WHERE id=?", (blocker["id"],)
        )
        assert still_open["status"] == "open"
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_autopilots_multitenant_isolation_and_global_due(tmp_path):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "mt_auto.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    try:
        store = AutopilotStore(test_db)
        ap_a = await store.create("AP A", "dev", "audit a", 3600, tenant_id="tenant-a")
        ap_b = await store.create("AP B", "qa", "audit b", 3600, tenant_id="tenant-b")
        await store.record_run(ap_a, "autopilot-a", "done", "out-a", 1)

        assert [r["id"] for r in await store.list_all(tenant_id="tenant-a")] == [ap_a]
        assert [r["id"] for r in await store.list_all(tenant_id="tenant-b")] == [ap_b]
        assert await store.get(ap_a, tenant_id="tenant-b") is None

        # Cross-tenant toggle & delete must be no-ops
        await store.set_enabled(ap_a, False, tenant_id="tenant-b")
        await store.delete(ap_a, tenant_id="tenant-b")
        row_a = await store.get(ap_a, tenant_id="tenant-a")
        assert row_a is not None and row_a["enabled"] == 1

        # Runs scoped by parent autopilot's tenant
        assert len(await store.recent_runs(tenant_id="tenant-a")) == 1
        assert await store.recent_runs(tenant_id="tenant-b") == []

        # Scheduler due() remains global across tenants
        past = _iso(_utcnow() - timedelta(hours=1))
        await test_db.execute("UPDATE autopilots SET next_run_at=?", (past,))
        due_ids = {r["id"] for r in await store.due()}
        assert due_ids == {ap_a, ap_b}
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_user_model_curator_and_crystallization_multitenant_isolation(tmp_path):
    cfg = replace(wm.CONFIG, db_path=str(tmp_path / "mt_mem.db"), user_model_enabled=True)
    test_db = DatabaseManager(cfg)
    await test_db.run_migration("migrations/001_initial.sql")
    try:
        # UserModel isolation (same user_id string in two tenants)
        await test_db.execute(
            "INSERT INTO user_model (tenant_id, role, user_id, version, profile, active) "
            "VALUES ('tenant-a', 'dev', 'u1', 1, 'Profile A', 1)"
        )
        await test_db.execute(
            "INSERT INTO user_model (tenant_id, role, user_id, version, profile, active) "
            "VALUES ('tenant-b', 'dev', 'u1', 1, 'Profile B', 1)"
        )
        um_a = UserModel("dev", test_db, None, cfg, user_id="u1", tenant_id="tenant-a")
        um_b = UserModel("dev", test_db, None, cfg, user_id="u1", tenant_id="tenant-b")
        assert await um_a.get_active_profile() == "Profile A"
        assert await um_b.get_active_profile() == "Profile B"
        await um_b.clear()
        assert await um_a.get_active_profile() == "Profile A"
        assert await um_b.get_active_profile() == ""

        # SkillCuratorManager + crystallization_log isolation
        await test_db.execute(
            "INSERT INTO skills (tenant_id, role, skill_name, skill_content, status) "
            "VALUES ('tenant-a', 'dev', 'json-safe-1', 'parse json safely python', 'active')"
        )
        await test_db.execute(
            "INSERT INTO skills (tenant_id, role, skill_name, skill_content, status) "
            "VALUES ('tenant-b', 'dev', 'json-safe-2', 'parse json safely python', 'active')"
        )
        curator_a = SkillCuratorManager("dev", test_db, None, cfg, tenant_id="tenant-a")
        assert await curator_a._find_candidate_pairs() == []

        cryst_a = ConfidenceCrystallizer("dev", None, test_db, tenant_id="tenant-a")
        await cryst_a._log_attempt("s-a", "m1", "m2", "draft", {"confidence": 3, "reasoning": "ok"})
        ev_a = await ActivityTimeline(test_db).recent(tenant_id="tenant-a")
        ev_b = await ActivityTimeline(test_db).recent(tenant_id="tenant-b")
        assert any(e["kind"] == "crystallize" and e["title"] == "s-a" for e in ev_a)
        assert not any(e["kind"] == "crystallize" for e in ev_b)
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_skills_signed_info_flash_and_permissions_policy_header(tmp_path, monkeypatch):
    test_db = DatabaseManager(replace(wm.CONFIG, db_path=str(tmp_path / "mt_flash_info.db")))
    await test_db.run_migration("migrations/001_initial.sql")
    monkeypatch.setattr(wm, "db", test_db)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
        ) as client:
            spoof = await client.get("/skills?import_msg=phishing-banner-evil")
            assert spoof.status_code == 200
            assert "phishing-banner-evil" not in spoof.text
            assert spoof.headers["permissions-policy"] == "camera=(), microphone=(), geolocation=()"

            imp = await client.post(
                "/skills/import",
                data={"pack_text": "", "url": ""},
                follow_redirects=False,
            )
            assert imp.status_code == 303
            assert "import_msg=" not in imp.headers["location"]
            info_val = imp.cookies.get(wm.FLASH_INFO_COOKIE)
            assert info_val

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wm.app),
                base_url="http://localhost",
                cookies={wm.FLASH_INFO_COOKIE: info_val},
            ) as fc:
                page = await fc.get("/skills")
                assert page.status_code == 200
                assert "Gagal: tempel teks pack atau isi URL" in page.text
                assert wm.FLASH_INFO_COOKIE in page.headers.get("set-cookie", "")
    finally:
        await test_db.close()


@pytest.mark.asyncio
async def test_legacy_sqlite_upgrade_adds_tenant_id_columns_and_indexes(tmp_path):
    legacy_path = tmp_path / "legacy.db"
    db = DatabaseManager(replace(wm.CONFIG, db_path=str(legacy_path)))
    conn = await db.conn()
    await conn.executescript(
        """
        CREATE TABLE role_handoffs (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
            from_role TEXT NOT NULL, to_role TEXT NOT NULL, task_input TEXT NOT NULL,
            contract_name TEXT NOT NULL, output_json TEXT, validation_ok INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE crystallization_log (id INTEGER PRIMARY KEY, role TEXT NOT NULL,
            skill_name TEXT NOT NULL, generator_model TEXT, evaluator_model TEXT,
            confidence INTEGER, critical_gaps INTEGER, status TEXT NOT NULL, reasoning TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE conversations (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
            pattern TEXT NOT NULL, participants TEXT, initial_message TEXT,
            transcript_json TEXT NOT NULL, turns INTEGER DEFAULT 0, end_reason TEXT,
            cost_usd REAL DEFAULT 0.0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE task_graphs (id TEXT PRIMARY KEY, goal TEXT, owner_user_id TEXT,
            session_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'running',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, finished_at TIMESTAMP);
        CREATE TABLE agent_blockers (id INTEGER PRIMARY KEY, session_id TEXT NOT NULL,
            role TEXT NOT NULL, summary TEXT NOT NULL, detail TEXT,
            severity TEXT NOT NULL DEFAULT 'medium', status TEXT NOT NULL DEFAULT 'open',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, resolved_at TIMESTAMP);
        CREATE TABLE autopilots (id INTEGER PRIMARY KEY, name TEXT NOT NULL, role TEXT NOT NULL,
            prompt TEXT NOT NULL, interval_sec INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
            last_run_at TIMESTAMP, next_run_at TIMESTAMP, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE curation_log (id INTEGER PRIMARY KEY, role TEXT NOT NULL, action TEXT NOT NULL,
            winner_id INTEGER, loser_ids TEXT, similarity REAL, judge_confidence INTEGER,
            reasoning TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE user_model (id INTEGER PRIMARY KEY, role TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
            profile TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        """
    )
    await conn.commit()
    try:
        await db.run_migration("migrations/001_initial.sql")
        for tbl in (
            "role_handoffs",
            "crystallization_log",
            "conversations",
            "task_graphs",
            "agent_blockers",
            "autopilots",
            "curation_log",
            "user_model",
        ):
            cols = {r["name"] for r in await db.fetchall(f"PRAGMA table_info({tbl})")}
            assert "tenant_id" in cols, f"missing tenant_id on {tbl}"
    finally:
        await db.close()
