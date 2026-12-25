"""Test PostgreSQL dialect translator, adapter, factory, and DDL parity (P2 #11)."""

import re
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from infra.config import AppConfig
from infra.database import DatabaseManager, create_database_manager
from infra.postgres_adapter import PostgresDatabaseManager
from infra.sql_dialect import pg_fts_query, translate_sql_to_postgres


def test_translate_sql_placeholders_skips_literals():
    sql = "SELECT * FROM users WHERE note = 'what?' AND tenant_id = ? AND subject = ?"
    out = translate_sql_to_postgres(sql)
    assert out == "SELECT * FROM users WHERE note = 'what?' AND tenant_id = $1 AND subject = $2"


def test_translate_sql_functions_and_insert_or_ignore():
    sql = "INSERT OR IGNORE INTO chat_sessions (session_id, created_at) VALUES (?, datetime('now'))"
    out = translate_sql_to_postgres(sql)
    assert "INSERT INTO chat_sessions" in out
    assert "NOW()" in out
    assert "$1" in out
    assert out.endswith("ON CONFLICT DO NOTHING")

    jd = translate_sql_to_postgres("SELECT julianday('now') - julianday(created_at) FROM skills")
    assert "EXTRACT(EPOCH FROM (NOW() - created_at))::double precision / 86400.0" in jd

    sha = translate_sql_to_postgres("SELECT SHA256(payload_json) FROM audit_chain")
    assert "encode(digest(COALESCE(payload_json, ''), 'sha256'), 'hex')" in sha


def test_pg_fts_query_strips_special_chars():
    assert pg_fts_query("bug: login (OAuth)!") == "bug login OAuth"


@pytest.mark.asyncio
async def test_postgres_adapter_with_mock_pool():
    pool = AsyncMock()
    pool.execute.return_value = "UPDATE 2"
    pool.fetch.return_value = [{"id": 1, "role": "dev"}]
    pool.fetchrow.return_value = {"id": 1, "role": "dev"}

    cfg = AppConfig(database_url="postgresql://user:pass@localhost/openclawn")
    mgr = PostgresDatabaseManager(cfg, pool=pool)

    res = await mgr.execute("UPDATE skills SET status=? WHERE role=?", ("archived", "dev"))
    assert res.rowcount == 2
    pool.execute.assert_awaited_with("UPDATE skills SET status=$1 WHERE role=$2", "archived", "dev")

    rows = await mgr.fetchall("SELECT id, role FROM skills WHERE role=?", ("dev",))
    assert rows == [{"id": 1, "role": "dev"}]

    one = await mgr.fetchone("SELECT id, role FROM skills WHERE id=?", (1,))
    assert one == {"id": 1, "role": "dev"}

    await mgr.run_migration("migrations/001_initial.sql")
    # 1 UPDATE + 001_initial + schema_migrations ensure + 001 record + 3 forward migrations (SQL + record)
    assert pool.execute.await_count == 10
    executed_sqls = [str(call.args[0]) for call in pool.execute.await_args_list]
    assert any("schema_migrations" in s for s in executed_sqls)
    assert any(
        "ALTER TABLE session_turns ADD COLUMN IF NOT EXISTS agent_role" in s for s in executed_sqls
    )
    await mgr.close()
    pool.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_postgres_adapter_raises_helpful_error_without_asyncpg(monkeypatch):
    monkeypatch.setitem(sys.modules, "asyncpg", None)
    cfg = AppConfig(database_url="postgresql://user:pass@localhost/openclawn")
    mgr = PostgresDatabaseManager(cfg)
    with pytest.raises(RuntimeError, match="asyncpg"):
        await mgr.conn()


def test_create_database_manager_factory_routing():
    sqlite_mgr = create_database_manager(AppConfig(db_path=":memory:"))
    assert isinstance(sqlite_mgr, DatabaseManager)

    pg_mgr = create_database_manager(AppConfig(database_url="postgresql://localhost/db"))
    assert isinstance(pg_mgr, PostgresDatabaseManager)


def test_postgres_migration_table_parity():
    sqlite_sql = Path("migrations/001_initial.sql").read_text(encoding="utf-8")
    pg_sql = Path("migrations/postgres/001_initial.sql").read_text(encoding="utf-8")
    pat = re.compile(
        r"^CREATE\s+(?:VIRTUAL\s+)?TABLE\s+IF\s+NOT\s+EXISTS\s+(\w+)",
        re.IGNORECASE | re.MULTILINE,
    )
    sqlite_tables = set(pat.findall(sqlite_sql))
    pg_tables = set(pat.findall(pg_sql))
    assert sqlite_tables == pg_tables
