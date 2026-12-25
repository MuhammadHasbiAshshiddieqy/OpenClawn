"""Tool data: db_query (SELECT-only), memory_search, json_query.

db_query & memory_search memakai `DatabaseManager` (di-inject lewat `db=`).
json_query murni stdlib.
"""

import asyncio
import csv
import json
import re
from pathlib import Path

import infra.config as _config_mod
from infra.workspace import WorkspaceViolation, resolve_in_current_workspace
from memory.layers import L1_VISIBLE_SQL, MemoryManager, checkpoint_key
from tools.base import Tool

MAX_ROWS = 100
# Keyword yang menandakan operasi tulis/DDL — db_query menolaknya (read-only, §keamanan).
_FORBIDDEN = (
    "insert",
    "update",
    "delete",
    "drop",
    "alter",
    "create",
    "replace",
    "truncate",
    "attach",
    "pragma",
    "vacuum",
)
# Audit 2026-09-25 (#11): tabel identitas/credential — tak pernah boleh dibaca
# db_query, bahkan oleh admin (mcp_servers.env terenkripsi tetap credential;
# users berisi email/subject semua akun).
_DENIED_TABLES = (
    "users",
    "mcp_servers",
    "vault_secrets",
    "custom_tools",
    "webhook_triggers",
    "notification_webhooks",
    "revoked_agent_tokens",
    "sqlite_master",
    "sqlite_schema",
    "sqlite_temp_master",
)
_MAX_CSV_BYTES = 10 * 1024 * 1024
_MAX_CSV_ROWS = 50_000
# Kutip/bracket identifier SQL dibuang sebelum pencocokan nama tabel agar
# `"users"`, `[users]`, `` `users` `` tak lolos.
_IDENT_QUOTES = re.compile(r"[\"`\[\]]")
# Tabel yang boleh dibaca memory_search (introspeksi memori/skill, bukan kredensial).
_MEM_TABLES = {"memory_l1", "memory_l2", "skills"}


class DbQueryTool(Tool):
    """Jalankan SQL SELECT read-only ke DB internal. Tidak bisa menulis/DDL."""

    name = "db_query"
    requires_approval = True  # tetap minta approval — akses ke state internal

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        if db is None:
            return {"error": "db_query butuh koneksi database (tidak tersedia di konteks ini)"}
        sql = (input_data.get("sql") or "").strip().rstrip(";").strip()
        if not sql:
            return {"error": "sql wajib diisi"}

        # Audit 2026-09-25 (#11): di mode multi-user (auth aktif) db_query membaca
        # SELURUH DB lintas user/tenant (session_turns, approval_log, ...) dan
        # approval-nya diputuskan oleh user yang meminta SENDIRI — bukan
        # penghalang. Hanya admin (operator) yang boleh. `_access_role` disuntik
        # AgentLoop dari sesi login, bukan dari argumen model.
        if _config_mod.CONFIG.auth_active:
            if input_data.get("_access_role") != "admin":
                return {"error": "db_query hanya untuk admin di deployment multi-user"}
            from infra.tenant import current_tenant_id

            if current_tenant_id(input_data.get("_tenant_id")) != "default":
                return {"error": "db_query hanya tersedia untuk platform admin (tenant default)"}

        lowered = sql.lower()
        # Hanya izinkan SELECT atau CTE (WITH ... SELECT). Read-only mutlak.
        if not (lowered.startswith("select") or lowered.startswith("with")):
            return {"error": "Hanya query SELECT yang diizinkan (read-only)"}
        if re.search(r"\brecursive\b", lowered):
            return {"error": "WITH RECURSIVE tidak diizinkan di db_query"}
        # Cegah multi-statement & keyword tulis (defense in depth; execute() juga single-stmt).
        if ";" in sql:
            return {"error": "Hanya satu statement SELECT (tanpa ';')"}
        for kw in _FORBIDDEN:
            # cocokkan dengan batas kata regex agar 'created_at' lolos tapi '\ndelete\t' / '(drop' ditolak.
            if re.search(rf"\b{kw}\b", lowered):
                return {"error": f"Operasi '{kw}' tidak diizinkan — db_query read-only"}

        normalized = _IDENT_QUOTES.sub(" ", lowered)
        for table in _DENIED_TABLES:
            if re.search(rf"\b{table}\b", normalized):
                return {"error": f"Tabel '{table}' tidak boleh dibaca db_query"}

        capped_sql = f"SELECT * FROM ({sql}) AS _q LIMIT {MAX_ROWS + 1}"
        try:
            rows = await db.fetchall(capped_sql)
        except Exception as e:  # error SQL (sintaks/tabel) — kembalikan, jangan crash
            return {"error": f"Query gagal: {e}"}
        return {"rows": rows[:MAX_ROWS], "count": len(rows), "truncated": len(rows) > MAX_ROWS}

    def schema(self) -> dict:
        return {
            "name": "db_query",
            "description": (
                "Jalankan query SQL SELECT read-only ke database internal agent "
                "(memori, skill, audit routing). Hanya SELECT — tidak bisa mengubah data. "
                "Tabel: memory_l1, memory_l2, skills, routing_events, role_handoffs, approval_log. "
                "SELALU butuh persetujuan user."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"sql": {"type": "string", "description": "Query SELECT."}},
                "required": ["sql"],
            },
        }


class MemorySearchTool(Tool):
    """Cari di memori (L1/L2) & skill berdasarkan kata kunci. Read-only, no approval."""

    name = "memory_search"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        if db is None:
            return {"error": "memory_search butuh koneksi database"}
        query = (input_data.get("query") or "").strip()
        table = (input_data.get("table") or "skills").strip().lower()
        # Audit produksi 2026-07-30: `_role` diinjeksi SISTEM oleh agent_loop.py
        # (lihat allowlist injeksi konteks di sana) — BUKAN dari argumen LLM,
        # model tak boleh mengarang role sendiri. SEBELUMNYA query di sini tak
        # difilter role sama sekali (requires_approval=False pula), jadi satu
        # role bisa baca memori/skill privat role lain tanpa approval — melanggar
        # isolasi yang sama dijaga skill visibility (private/shared/inherited).
        role = input_data.get("_role")
        if not query:
            return {"error": "query wajib diisi"}
        if table not in _MEM_TABLES:
            return {"error": f"table harus salah satu dari {sorted(_MEM_TABLES)}"}
        if not role:
            # Fail-closed: konteks role tak tersedia → jangan buka semua data,
            # tolak alih-alih diam-diam mengembalikan lintas-role.
            return {"error": "konteks role tidak tersedia — pencarian ditolak"}

        # Kolom teks yang dicari per tabel (sesuai schema 001_initial.sql).
        col = {"memory_l1": "value", "memory_l2": "fact", "skills": "skill_content"}[table]
        like = f"%{query}%"
        from infra.tenant import current_tenant_id

        tid = current_tenant_id(input_data.get("_tenant_id"))
        tenant_sql = "(tenant_id=? OR (?='default' AND tenant_id IS NULL))"
        try:
            if table == "skills":
                rows = await db.fetchall(
                    f"SELECT * FROM {table} WHERE {col} LIKE ? "  # noqa: S608 — table dari allowlist
                    f"AND {tenant_sql} AND status='active' "
                    "AND (role=? OR visibility IN ('shared','inherited')) LIMIT ?",
                    (like, tid, tid, role, MAX_ROWS),
                )
            elif table == "memory_l1":
                rows = await db.fetchall(
                    f"SELECT * FROM memory_l1 WHERE value LIKE ? AND role=? "
                    f"AND {tenant_sql} "
                    f"AND {L1_VISIBLE_SQL} LIMIT ?",
                    (
                        like,
                        role,
                        tid,
                        tid,
                        checkpoint_key(input_data.get("_session_id") or ""),
                        MAX_ROWS,
                    ),
                )
            else:
                user_id = input_data.get("_user_id") or "default"
                rows = await db.fetchall(
                    f"SELECT * FROM {table} WHERE {col} LIKE ? AND role=? AND user_id=? "  # noqa: S608
                    f"AND {tenant_sql} LIMIT ?",
                    (like, role, user_id, tid, tid, MAX_ROWS),
                )
        except Exception as e:
            return {"error": f"Pencarian gagal: {e}"}
        return {"table": table, "results": rows, "count": len(rows)}

    def schema(self) -> dict:
        return {
            "name": "memory_search",
            "description": (
                "Cari di memori agent (skills, memory_l1, memory_l2) berdasarkan kata kunci. "
                "Pakai untuk mengingat solusi/skill atau konteks sesi sebelumnya. Read-only."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Kata kunci yang dicari."},
                    "table": {
                        "type": "string",
                        "description": "skills (default), memory_l1, atau memory_l2.",
                    },
                },
                "required": ["query"],
            },
        }


class JsonQueryTool(Tool):
    """Ekstrak nilai dari JSON via dot-path (mis. 'data.items.0.name'). Stdlib."""

    name = "json_query"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        raw = input_data.get("json")
        path = (input_data.get("path") or "").strip()
        if raw is None:
            return {"error": "json wajib diisi (string atau object)"}
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except json.JSONDecodeError as e:
            return {"error": f"JSON tidak valid: {e}"}

        if not path:
            return {"value": data}  # tanpa path → kembalikan seluruh struktur (sudah ter-parse)

        cur = data
        for key in path.split("."):
            try:
                if isinstance(cur, list):
                    cur = cur[int(key)]
                elif isinstance(cur, dict):
                    cur = cur[key]
                else:
                    return {"error": f"Tidak bisa menelusuri '{key}': bukan object/array"}
            except (KeyError, IndexError, ValueError):
                return {"error": f"Path '{path}' tidak ditemukan di '{key}'"}
        return {"value": cur}

    def schema(self) -> dict:
        return {
            "name": "json_query",
            "description": (
                "Ekstrak nilai dari data JSON memakai dot-path. "
                "Contoh path: 'results.0.title' atau 'user.name'. Path kosong = seluruh data. "
                "Pakai setelah http_request/file_read untuk mengambil field tertentu."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "json": {"description": "Data JSON (string atau object)."},
                    "path": {"type": "string", "description": "Dot-path, mis. 'a.b.0.c'."},
                },
                "required": ["json"],
            },
        }


_CSV_OPS = {"eq", "ne", "contains", "gt", "lt", "gte", "lte"}
_CSV_AGGS = {"count", "sum", "avg", "min", "max"}


def _to_float(val):
    try:
        return float(str(val).strip())
    except (ValueError, TypeError):
        return None


def _csv_match(row: dict, where: dict) -> bool:
    col = str(where.get("column") or "").strip()
    op = str(where.get("op") or "eq").strip().lower()
    target = where.get("value")
    if not col or op not in _CSV_OPS:
        return False
    raw = row.get(col, "")
    if op == "eq":
        n1, n2 = _to_float(raw), _to_float(target)
        return (n1 == n2) if (n1 is not None and n2 is not None) else str(raw) == str(target)
    if op == "ne":
        n1, n2 = _to_float(raw), _to_float(target)
        return (n1 != n2) if (n1 is not None and n2 is not None) else str(raw) != str(target)
    if op == "contains":
        return str(target or "").lower() in str(raw or "").lower()
    n1, n2 = _to_float(raw), _to_float(target)
    if n1 is None or n2 is None:
        return False
    if op == "gt":
        return n1 > n2
    if op == "lt":
        return n1 < n2
    if op == "gte":
        return n1 >= n2
    return n1 <= n2


def _query_csv_sync(
    safe: Path,
    delimiter: str | None,
    columns: list[str] | None,
    where: dict | None,
    sort_by: str | None,
    desc: bool,
    aggregate: dict | None,
    limit: int,
) -> dict:
    if safe.is_dir():
        return {"error": f"'{safe.name}' adalah direktori, bukan file CSV/TSV."}
    if delimiter is not None and (not isinstance(delimiter, str) or len(delimiter) != 1):
        return {"error": "delimiter harus tepat 1 karakter string"}
    delim = delimiter if delimiter is not None else ("\t" if safe.suffix.lower() == ".tsv" else ",")
    try:
        if safe.stat().st_size > _MAX_CSV_BYTES:
            return {"error": f"File CSV terlalu besar (maks {_MAX_CSV_BYTES} byte)"}
        with open(safe, encoding="utf-8", errors="replace", newline="") as f:
            reader = csv.DictReader(f, delimiter=delim)
            headers = list(reader.fieldnames or [])
            all_rows: list[dict] = []
            for idx, r in enumerate(reader):
                if idx >= _MAX_CSV_ROWS:
                    break
                all_rows.append(dict(r))
    except FileNotFoundError:
        return {"error": f"File tidak ditemukan: {safe.name}"}
    except PermissionError:
        return {"error": f"Akses ditolak: {safe.name}"}
    except (csv.Error, TypeError, OSError) as e:
        return {"error": f"Gagal mem-parsing CSV: {e}"}

    if where:
        if not isinstance(where, dict) or str(where.get("op") or "eq").lower() not in _CSV_OPS:
            return {"error": f"where.op harus salah satu dari {sorted(_CSV_OPS)}"}
        matched = [r for r in all_rows if _csv_match(r, where)]
    else:
        matched = all_rows

    if sort_by:
        if sort_by not in headers:
            return {"error": f"Kolom sort_by '{sort_by}' tidak ada di header"}

        def _sort_key(r: dict):
            num = _to_float(r.get(sort_by))
            return (0, num) if num is not None else (1, str(r.get(sort_by) or ""))

        matched = sorted(matched, key=_sort_key, reverse=desc)

    agg_result = None
    if aggregate:
        if not isinstance(aggregate, dict):
            return {"error": "aggregate harus objek {column, op}"}
        aop = str(aggregate.get("op") or "count").strip().lower()
        acol = str(aggregate.get("column") or "").strip()
        if aop not in _CSV_AGGS:
            return {"error": f"aggregate.op harus salah satu dari {sorted(_CSV_AGGS)}"}
        if aop == "count":
            agg_result = {"op": "count", "column": acol or "*", "value": len(matched)}
        else:
            nums = [n for r in matched if (n := _to_float(r.get(acol))) is not None]
            if not nums:
                agg_result = {"op": aop, "column": acol, "value": None}
            elif aop == "sum":
                agg_result = {"op": "sum", "column": acol, "value": sum(nums)}
            elif aop == "avg":
                agg_result = {"op": "avg", "column": acol, "value": sum(nums) / len(nums)}
            elif aop == "min":
                agg_result = {"op": "min", "column": acol, "value": min(nums)}
            else:
                agg_result = {"op": "max", "column": acol, "value": max(nums)}

    out_rows = matched[:limit]
    if columns:
        valid_cols = [c for c in columns if c in headers]
        out_rows = [{c: r.get(c) for c in valid_cols} for r in out_rows]

    return {
        "headers": headers,
        "total_rows": len(all_rows),
        "matched_rows": len(matched),
        "rows": out_rows,
        "aggregate": agg_result,
    }


class CsvQueryTool(Tool):
    """Query file CSV/TSV workspace (filter, sort, projection, aggregasi). Stdlib."""

    name = "csv_query"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or "").strip()
        if not path:
            return {"error": "path wajib diisi"}
        try:
            safe = resolve_in_current_workspace(path, _config_mod.CONFIG.workspace_root)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        if not safe.exists():
            return {"error": f"File tidak ditemukan: {path}"}
        try:
            limit = max(1, min(MAX_ROWS, int(input_data.get("limit") or 25)))
        except (ValueError, TypeError):
            limit = 25
        columns = input_data.get("columns")
        if columns is not None and not isinstance(columns, list):
            return {"error": "columns harus berupa array string"}
        return await asyncio.to_thread(
            _query_csv_sync,
            safe,
            input_data.get("delimiter"),
            [str(c) for c in columns] if columns else None,
            input_data.get("where"),
            (input_data.get("sort_by") or "").strip() or None,
            bool(input_data.get("desc", False)),
            input_data.get("aggregate"),
            limit,
        )

    def schema(self) -> dict:
        return {
            "name": "csv_query",
            "description": (
                "Query file CSV/TSV di dalam workspace: filter (where), pilih kolom, "
                "urutkan (sort_by), hitung aggregasi (count/sum/avg/min/max), dan limit. "
                "Read-only, murni stdlib."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path CSV/TSV relatif ke workspace."},
                    "delimiter": {
                        "type": "string",
                        "description": "Pemisah opsional (default , atau \\t).",
                    },
                    "columns": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Kolom yang ditampilkan (opsional).",
                    },
                    "where": {
                        "type": "object",
                        "description": "Filter {column, op: eq|ne|contains|gt|lt|gte|lte, value}.",
                    },
                    "sort_by": {"type": "string", "description": "Kolom pengurutan (opsional)."},
                    "desc": {"type": "boolean", "description": "Urut turun bila true."},
                    "aggregate": {
                        "type": "object",
                        "description": "Aggregasi {column, op: count|sum|avg|min|max}.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maks baris output (1..100, default 25).",
                    },
                },
                "required": ["path"],
            },
        }


class MemoryWriteTool(Tool):
    """Simpan fakta eksplisit per-user ke memory_l2 (terisolasi per role & user_id)."""

    name = "memory_write"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        if db is None:
            return {"error": "memory_write butuh koneksi database"}
        role = input_data.get("_role")
        if not role:
            return {"error": "konteks role tidak tersedia — penulisan ditolak"}
        fact = str(input_data.get("fact") or "").strip()[:500]
        if not fact:
            return {"error": "fact wajib diisi"}
        try:
            importance = max(1, min(5, int(input_data.get("importance") or 3)))
        except (ValueError, TypeError):
            importance = 3
        from security.guardrails import PIIRail
        from security.shield import Shield

        safe, reason = Shield.scan_input(fact)
        if not safe:
            return {"error": f"memory_write ditolak scanner keamanan: {reason}"}
        fact = PIIRail().check(fact).text
        session_id = str(input_data.get("_session_id") or "")
        user_id = str(input_data.get("_user_id") or "default")
        await MemoryManager(
            role=role,
            session_id=session_id,
            db=db,
            user_id=user_id,
            tenant_id=input_data.get("_tenant_id"),
        ).add_fact(fact, importance=importance)
        return {"ok": True, "role": role, "fact": fact, "importance": importance}

    def schema(self) -> dict:
        return {
            "name": "memory_write",
            "description": (
                "Simpan fakta penting ke memori jangka panjang (memory_l2) milik role "
                "dan user saat ini agar dapat diingat di sesi berikutnya lewat memory_search."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "fact": {"type": "string", "description": "Fakta ringkas (maks 500 karakter)."},
                    "importance": {
                        "type": "integer",
                        "description": "Tingkat kepentingan 1..5 (default 3).",
                    },
                },
                "required": ["fact"],
            },
        }
