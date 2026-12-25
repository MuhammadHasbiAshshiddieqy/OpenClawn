"""Versioned forward SQL migration runner for SQLite and PostgreSQL."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_MIGRATION_FILE_RE = re.compile(r"^(\d+)_([A-Za-z0-9._-]+)\.sql$")
_INITIAL_VERSION = "001_initial"
_INITIAL_NAME = "001_initial.sql"
_ENSURE_TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS schema_migrations ("
    "version TEXT PRIMARY KEY, "
    "name TEXT NOT NULL, "
    "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
    ")"
)


def _has_executable_sql(sql_text: str) -> bool:
    """Return True if SQL contains at least one non-comment, non-whitespace statement."""
    cleaned_lines = []
    for line in sql_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        cleaned_lines.append(stripped)
    joined = "\n".join(cleaned_lines)
    # Remove block comments /* ... */
    joined = re.sub(r"/\*.*?\*/", "", joined, flags=re.DOTALL).strip()
    return bool(joined)


def discover_migrations(directory: Path) -> list[tuple[str, str, Path]]:
    """Return sorted list of executable `(version, filename, path)` forward migrations.

    Skips `001_*` (initial bootstrap) and comment-only doc files (e.g. `002_multi_tenant.sql`).
    """
    if not directory.exists() or not directory.is_dir():
        return []
    found: list[tuple[int, str, str, Path]] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        m = _MIGRATION_FILE_RE.match(path.name)
        if not m:
            continue
        num = int(m.group(1))
        if num <= 1:
            continue
        try:
            sql_text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if not _has_executable_sql(sql_text):
            continue
        version = path.stem
        found.append((num, version, path.name, path))
    found.sort(key=lambda item: (item[0], item[1]))
    return [(version, name, path) for _num, version, name, path in found]


class MigrationRunner:
    """Applies pending forward SQL migrations once and records them in `schema_migrations`."""

    @staticmethod
    async def ensure_table(db: Any) -> None:
        await db.execute(_ENSURE_TABLE_SQL)

    @staticmethod
    async def list_applied(db: Any) -> list[dict]:
        await MigrationRunner.ensure_table(db)
        return await db.fetchall(
            "SELECT version, name, applied_at FROM schema_migrations ORDER BY version"
        )

    @staticmethod
    async def apply_pending(
        db: Any,
        migrations_dir: Path,
        *,
        dialect: str = "sqlite",
        conn: Any = None,
    ) -> list[str]:
        if dialect == "postgres" and conn is not None:
            await conn.execute(_ENSURE_TABLE_SQL)
            await conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES ($1, $2) "
                "ON CONFLICT(version) DO NOTHING",
                _INITIAL_VERSION,
                _INITIAL_NAME,
            )
            rows = await conn.fetch("SELECT version FROM schema_migrations")
            applied = {str(r["version"]) for r in rows if "version" in dict(r)}
        else:
            await MigrationRunner.ensure_table(db)
            await db.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (?, ?) "
                "ON CONFLICT(version) DO NOTHING",
                (_INITIAL_VERSION, _INITIAL_NAME),
            )
            rows = await db.fetchall("SELECT version FROM schema_migrations")
            applied = {str(r["version"]) for r in rows if "version" in r}

        newly_applied: list[str] = []
        for version, filename, path in discover_migrations(migrations_dir):
            if version in applied:
                continue
            sql_text = path.read_text(encoding="utf-8")
            target_conn = conn if conn is not None else await db.conn()
            if dialect == "sqlite":
                await target_conn.executescript(sql_text)
                await target_conn.commit()
                await db.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (?, ?) "
                    "ON CONFLICT(version) DO NOTHING",
                    (version, filename),
                )
            elif conn is not None and hasattr(conn, "transaction"):
                async with conn.transaction():
                    await conn.execute(sql_text)
                    await conn.execute(
                        "INSERT INTO schema_migrations (version, name) VALUES ($1, $2) "
                        "ON CONFLICT(version) DO NOTHING",
                        version,
                        filename,
                    )
            else:
                await target_conn.execute(sql_text)
                await db.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES (?, ?) "
                    "ON CONFLICT(version) DO NOTHING",
                    (version, filename),
                )
            applied.add(version)
            newly_applied.append(version)
        return newly_applied
