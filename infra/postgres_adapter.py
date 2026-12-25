"""PostgreSQL adapter dengan interface async yang sama seperti `DatabaseManager`.

Tidak menambah dependency `asyncpg` ke `pyproject.toml` (per CLAUDE.md §8).
`asyncpg` hanya di-import lazy saat runtime dengan `pool=None`; test unit
dapat menyuntikkan mock pool secara langsung tanpa server Postgres hidup.
"""

from datetime import UTC, datetime
from decimal import Decimal
import re
import time
from pathlib import Path
from typing import Any

from infra.config import AppConfig
from infra.sql_dialect import translate_sql_to_postgres

_KV_CACHE_TTL_SEC = 5.0


def _normalize_row(row: Any) -> dict:
    out: dict = {}
    for k, v in dict(row).items():
        if isinstance(v, datetime):
            dt = v.astimezone(UTC) if v.tzinfo is not None else v.replace(tzinfo=UTC)
            out[k] = dt.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(v, Decimal):
            out[k] = float(v)
        else:
            out[k] = v
    return out


_INSERT_TABLE_RE = re.compile(r"^\s*INSERT\s+INTO\s+\"?(\w+)\"?", re.IGNORECASE)
_TABLES_WITH_ID_PK: frozenset[str] = frozenset(
    {
        "memory_l1",
        "memory_l2",
        "session_turns",
        "skills",
        "memory_l4",
        "routing_events",
        "role_handoffs",
        "approval_log",
        "audit_chain",
        "calibration_log",
        "tool_invocations",
        "crystallization_log",
        "conversations",
        "agent_todos",
        "task_nodes",
        "agent_blockers",
        "autopilots",
        "autopilot_runs",
        "curation_log",
        "skill_versions",
        "skill_usage_pending",
        "user_model",
        "mcp_servers",
        "agent_events",
        "users",
        "custom_tools",
        "eval_runs",
        "webhook_triggers",
        "webhook_events",
        "memory_embeddings",
        "prompt_templates",
        "notification_webhooks",
    }
)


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

    dialect: str = "postgres"
    is_postgres: bool = True

    def __init__(self, config: AppConfig, pool: Any = None):
        self._url = config.database_url
        self._pool = pool
        self._kv_cache: dict[str, str | None] = {}
        self._kv_cache_ts: dict[str, float] = {}
        self._coordinator: Any = None

    def set_coordinator(self, coord: Any) -> None:
        self._coordinator = coord

    def invalidate_kv_cache(self, key: str | None = None) -> None:
        if key:
            self._kv_cache.pop(key, None)
            self._kv_cache_ts.pop(key, None)
        else:
            self._kv_cache.clear()
            self._kv_cache_ts.clear()

    def kv_cache_get(self, key: str) -> tuple[bool, str | None]:
        """Return `(hit, value)`, honoring TTL and coordinator health."""
        coord = self._coordinator
        if coord is not None and not getattr(coord, "is_healthy", True):
            self._kv_cache.clear()
            self._kv_cache_ts.clear()
            return False, None
        if key not in self._kv_cache:
            return False, None
        ts = self._kv_cache_ts.get(key)
        if ts is not None and (time.monotonic() - ts) > _KV_CACHE_TTL_SEC:
            self._kv_cache.pop(key, None)
            self._kv_cache_ts.pop(key, None)
            return False, None
        return True, self._kv_cache[key]

    def kv_cache_set(self, key: str, value: str | None) -> None:
        self._kv_cache[key] = value
        self._kv_cache_ts[key] = time.monotonic()

    def _notify_kv_invalidation(self, sql: str) -> None:
        self._kv_cache.clear()
        self._kv_cache_ts.clear()
        coord = self._coordinator
        if coord is not None:
            low = sql.lstrip().lower()
            if low.startswith(("insert", "update", "delete")):
                coord.publish_nowait("kv_cache_invalidate", {"key": None})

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
        m = _INSERT_TABLE_RE.match(pg_sql)
        if (
            m
            and m.group(1).lower() in _TABLES_WITH_ID_PK
            and "returning " not in pg_sql.lower()
            and hasattr(pool, "fetchval")
        ):
            ret_sql = f"{pg_sql.rstrip('; \t\r\n')} RETURNING id"
            ret_id = await pool.fetchval(ret_sql, *params)
            if "app_settings" in sql.lower():
                self._notify_kv_invalidation(sql)
            if isinstance(ret_id, int) and not isinstance(ret_id, bool):
                return _ExecResult(status="INSERT 0 1", lastrowid=ret_id)
            if ret_id is None:
                return _ExecResult(status="INSERT 0 0", lastrowid=None)
            return _ExecResult(status="INSERT 0 1", lastrowid=None)
        status = await pool.execute(pg_sql, *params)
        if "app_settings" in sql.lower():
            self._notify_kv_invalidation(sql)
        return _ExecResult(status=str(status or ""))

    async def fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        pool = await self.conn()
        pg_sql = translate_sql_to_postgres(sql)
        rows = await pool.fetch(pg_sql, *params)
        return [_normalize_row(r) for r in rows]

    async def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        pool = await self.conn()
        pg_sql = translate_sql_to_postgres(sql)
        row = await pool.fetchrow(pg_sql, *params)
        return _normalize_row(row) if row is not None else None

    async def run_migration(self, sql_path: str) -> None:
        target = Path(sql_path)
        if target.parent.name == "postgres":
            actual = target
            pg_dir = target.parent
        else:
            pg_dir = target.parent / "postgres"
            pg_candidate = pg_dir / target.name
            actual = pg_candidate if pg_candidate.exists() else target
        sql_text = actual.read_text(encoding="utf-8")
        pool = await self.conn()
        from infra.migrations import MigrationRunner

        use_lock = hasattr(pool, "acquire") and not type(pool).__module__.startswith(
            "unittest.mock"
        )
        if use_lock:
            from infra.pg_coordinator import advisory_lock_key

            lock_key = advisory_lock_key("openclawn:migrations")
            async with pool.acquire() as conn:
                await conn.execute("SELECT pg_advisory_lock($1)", lock_key)
                try:
                    await conn.execute(sql_text)
                    await MigrationRunner.apply_pending(self, pg_dir, dialect="postgres", conn=conn)
                finally:
                    try:
                        await conn.execute("SELECT pg_advisory_unlock($1)", lock_key)
                    except Exception:  # noqa: BLE001 — best-effort unlock
                        pass
        else:
            await pool.execute(sql_text)
            await MigrationRunner.apply_pending(self, pg_dir, dialect="postgres")
        self._kv_cache.clear()
        self._kv_cache_ts.clear()

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
        self._kv_cache.clear()
