"""PostgreSQL adapter dengan interface async yang sama seperti `DatabaseManager`.

Tidak menambah dependency `asyncpg` ke `pyproject.toml` (per CLAUDE.md §8).
`asyncpg` hanya di-import lazy saat runtime dengan `pool=None`; test unit
dapat menyuntikkan mock pool secara langsung tanpa server Postgres hidup.
"""

from pathlib import Path
from typing import Any

from infra.config import AppConfig
from infra.sql_dialect import translate_sql_to_postgres


class _ExecResult:
    """Objek hasil ringan yang meniru `cursor.rowcount` / `cursor.lastrowid`."""

    def __init__(self, status: str = "", lastrowid: int | None = None):
        self.status = status
        self.lastrowid = lastrowid
        self.rowcount = self._parse_rowcount(status)

    @staticmethod
    def _parse_rowcount(status: str) -> int:
        parts = (status or "").strip().split()
        if parts and parts[-1].isdigit():
            return int(parts[-1])
        return 0


class PostgresDatabaseManager:
    """Adapter PostgreSQL pluggable yang mengikuti interface `DatabaseManager`."""

    def __init__(self, config: AppConfig, pool: Any = None):
        self._url = config.database_url
        self._pool = pool
        self._kv_cache: dict[str, str | None] = {}

    async def conn(self) -> Any:
        if self._pool is None:
            try:
                import asyncpg  # type: ignore[import-not-found]
            except ImportError as exc:
                raise RuntimeError(
                    "PostgreSQL backend requires optional package 'asyncpg' "
                    "(not installed in this environment). See docs/postgres-migration.md."
                ) from exc
            self._pool = await asyncpg.create_pool(dsn=self._url)
        return self._pool

    async def execute(self, sql: str, params: tuple = ()) -> _ExecResult:
        pool = await self.conn()
        pg_sql = translate_sql_to_postgres(sql)
        status = await pool.execute(pg_sql, *params)
        if "app_settings" in sql.lower():
            self._kv_cache.clear()
        return _ExecResult(status=str(status or ""))

    async def fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        pool = await self.conn()
        pg_sql = translate_sql_to_postgres(sql)
        rows = await pool.fetch(pg_sql, *params)
        return [dict(r) for r in rows]

    async def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        pool = await self.conn()
        pg_sql = translate_sql_to_postgres(sql)
        row = await pool.fetchrow(pg_sql, *params)
        return dict(row) if row is not None else None

    async def run_migration(self, sql_path: str) -> None:
        target = Path(sql_path)
        pg_candidate = target.parent / "postgres" / target.name
        actual = pg_candidate if pg_candidate.exists() else target
        sql_text = actual.read_text(encoding="utf-8")
        pool = await self.conn()
        await pool.execute(sql_text)
        self._kv_cache.clear()

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
        self._kv_cache.clear()
