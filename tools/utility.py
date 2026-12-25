"""Tool utilitas pure-stdlib: calc (AST aman), diff_text (unified diff), datetime_now."""

import ast
import asyncio
import difflib
import math
import operator
import statistics
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from infra.config import CONFIG
from infra.workspace import WorkspaceViolation, resolve_in_current_workspace
from tools.base import Tool

_MAX_EXPR_LEN = 500
_MAX_AST_NODES = 120
_MAX_EXP = 1000

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_SAFE_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sum": sum,
    "sqrt": math.sqrt,
    "pow": math.pow,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "floor": math.floor,
    "ceil": math.ceil,
    "mean": statistics.mean,
    "median": statistics.median,
    "stdev": statistics.stdev,
}
_SAFE_CONSTS = {"pi": math.pi, "e": math.e}


_MAX_INT_BITS = 4096
_MAX_DIFF_BYTES = 2 * 1024 * 1024


def _check_bounds(val):
    if isinstance(val, int) and not isinstance(val, bool) and val.bit_length() > _MAX_INT_BITS:
        raise ValueError("Hasil integer terlalu besar")
    return val


def _safe_pow(base, exp):
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        raise ValueError("Eksponen harus numerik")
    if abs(exp) > _MAX_EXP:
        raise ValueError(f"Pangkat terlalu besar (maks |exp|={_MAX_EXP})")
    if abs(base) > 1 and exp > 0:
        try:
            est_bits = exp * math.log2(float(abs(base)))
        except (OverflowError, ValueError) as exc:
            raise ValueError("Operasi pangkat berisiko overflow") from exc
        if est_bits > _MAX_INT_BITS:
            raise ValueError("Operasi pangkat berisiko overflow")
    return _check_bounds(base**exp)


def _eval_node(node: ast.AST):
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.Name) and node.id in _SAFE_CONSTS:
        return _SAFE_CONSTS[node.id]
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_eval_node(el) for el in node.elts]
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        val = _eval_node(node.operand)
        if not isinstance(val, (int, float)):
            raise ValueError("Operand unary harus numerik")
        return _check_bounds(_UNARY_OPS[type(node.op)](val))
    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left)
        right = _eval_node(node.right)
        if not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
            raise ValueError("Operand aritmatika harus numerik")
        if isinstance(node.op, ast.Pow):
            return _safe_pow(left, right)
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise ValueError(f"Operator tidak diizinkan: {type(node.op).__name__}")
        return _check_bounds(op(left, right))
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_FUNCS:
            raise ValueError("Fungsi tidak diizinkan")
        if node.keywords:
            raise ValueError("Keyword argument tidak didukung di calc")
        args = [_eval_node(a) for a in node.args]
        if node.func.id == "pow" and len(args) == 2:
            return _safe_pow(args[0], args[1])
        return _check_bounds(_SAFE_FUNCS[node.func.id](*args))
    raise ValueError(f"Ekspresi tidak diizinkan: {type(node).__name__}")


class CalcTool(Tool):
    """Kalkulator matematika/statistik aman berbasis AST (tanpa eval())."""

    name = "calc"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        expr = str(input_data.get("expression") or "").strip()
        if not expr:
            return {"error": "expression wajib diisi"}
        if len(expr) > _MAX_EXPR_LEN:
            return {"error": f"expression terlalu panjang (maks {_MAX_EXPR_LEN} karakter)"}
        try:
            tree = ast.parse(expr, mode="eval")
            if sum(1 for _ in ast.walk(tree)) > _MAX_AST_NODES:
                return {"error": f"expression terlalu kompleks (maks {_MAX_AST_NODES} node AST)"}
            result = _eval_node(tree)
            if isinstance(result, float) and (math.isnan(result) or math.isinf(result)):
                return {"error": "Hasil bukan angka hingga (NaN/Inf)"}
            return {"expression": expr, "result": result}
        except ZeroDivisionError:
            return {"error": "Pembagian dengan nol"}
        except (SyntaxError, ValueError, TypeError, OverflowError, statistics.StatisticsError) as e:
            return {"error": f"Kalkulasi gagal: {e}"}

    def schema(self) -> dict:
        return {
            "name": "calc",
            "description": (
                "Hitung ekspresi matematika & statistik dengan aman (AST evaluator, tanpa eval). "
                "Mendukung + - * / // % **, konstanta pi/e, serta fungsi abs, round, min, max, "
                "sum, sqrt, pow, log, log10, exp, sin, cos, tan, floor, ceil, mean, median, stdev."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "Ekspresi matematika, mis. 'sqrt(144) + mean([10, 20, 30])'.",
                    }
                },
                "required": ["expression"],
            },
        }


class DiffTextTool(Tool):
    """Unified diff antara dua file workspace atau dua string inline. Stdlib."""

    name = "diff_text"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path_a = (input_data.get("path_a") or "").strip()
        path_b = (input_data.get("path_b") or "").strip()
        text_a = input_data.get("text_a")
        text_b = input_data.get("text_b")
        try:
            ctx = max(0, min(10, int(input_data.get("context_lines") or 3)))
        except (ValueError, TypeError):
            ctx = 3

        if path_a and path_b:
            try:
                sa = resolve_in_current_workspace(path_a, CONFIG.workspace_root)
                sb = resolve_in_current_workspace(path_b, CONFIG.workspace_root)
            except WorkspaceViolation as e:
                return {"error": str(e)}
            if not sa.exists() or not sb.exists():
                return {"error": "Salah satu file tidak ditemukan"}
            if sa.is_dir() or sb.is_dir():
                return {"error": "diff_text hanya mendukung file, bukan direktori"}
            try:
                if sa.stat().st_size > _MAX_DIFF_BYTES or sb.stat().st_size > _MAX_DIFF_BYTES:
                    return {
                        "error": f"File terlalu besar untuk diff_text (maks {_MAX_DIFF_BYTES} byte)"
                    }
                a_lines = await asyncio.to_thread(
                    lambda: sa.read_text(encoding="utf-8", errors="replace").splitlines(True)
                )
                b_lines = await asyncio.to_thread(
                    lambda: sb.read_text(encoding="utf-8", errors="replace").splitlines(True)
                )
            except OSError as e:
                return {"error": f"Gagal membaca file: {e}"}
            label_a, label_b = path_a, path_b
        elif text_a is not None and text_b is not None:
            ta, tb = str(text_a), str(text_b)
            if (
                len(ta.encode("utf-8", "ignore")) > _MAX_DIFF_BYTES
                or len(tb.encode("utf-8", "ignore")) > _MAX_DIFF_BYTES
            ):
                return {
                    "error": f"Teks terlalu besar untuk diff_text (maks {_MAX_DIFF_BYTES} byte)"
                }
            a_lines = ta.splitlines(True)
            b_lines = tb.splitlines(True)
            label_a, label_b = "a", "b"
        else:
            return {"error": "Isi pasangan (path_a, path_b) atau (text_a, text_b)"}

        diff_text = await asyncio.to_thread(
            lambda: "".join(
                difflib.unified_diff(a_lines, b_lines, fromfile=label_a, tofile=label_b, n=ctx)
            )
        )
        cap = CONFIG.tool_max_output
        truncated = len(diff_text) > cap
        return {
            "diff": diff_text[:cap],
            "changed": bool(diff_text),
            "truncated": truncated,
        }

    def schema(self) -> dict:
        return {
            "name": "diff_text",
            "description": (
                "Buat unified diff antara dua file workspace (path_a, path_b) atau "
                "dua teks langsung (text_a, text_b). Murni stdlib & read-only."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path_a": {
                        "type": "string",
                        "description": "File pertama (relatif workspace).",
                    },
                    "path_b": {"type": "string", "description": "File kedua (relatif workspace)."},
                    "text_a": {
                        "type": "string",
                        "description": "Teks pertama (alternatif path_a).",
                    },
                    "text_b": {"type": "string", "description": "Teks kedua (alternatif path_b)."},
                    "context_lines": {
                        "type": "integer",
                        "description": "Baris konteks (0..10, default 3).",
                    },
                },
                "required": [],
            },
        }


class DatetimeNowTool(Tool):
    """Waktu sekarang berbasis timezone + aritmatika tanggal + selisih ISO-8601."""

    name = "datetime_now"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        tz_name = (input_data.get("timezone") or "UTC").strip()
        try:
            tz = ZoneInfo(tz_name)
        except (ZoneInfoNotFoundError, ValueError):
            return {
                "error": f"Timezone tidak dikenal: '{tz_name}' (contoh valid: UTC, Asia/Jakarta)"
            }

        now = datetime.now(tz)
        try:
            add_days = float(input_data.get("add_days") or 0)
            add_hours = float(input_data.get("add_hours") or 0)
        except (ValueError, TypeError):
            return {"error": "add_days dan add_hours harus berupa angka"}

        if not (math.isfinite(add_days) and math.isfinite(add_hours)):
            return {"error": "add_days dan add_hours harus angka hingga (finite)"}
        try:
            target = now + timedelta(days=add_days, hours=add_hours)
        except (OverflowError, ValueError):
            return {"error": "Offset tanggal di luar rentang yang valid"}
        out: dict = {
            "timezone": tz_name,
            "iso": target.isoformat(),
            "date": target.strftime("%Y-%m-%d"),
            "time": target.strftime("%H:%M:%S"),
            "weekday": target.strftime("%A"),
            "unix_ts": int(target.timestamp()),
        }
        diff_from = (input_data.get("diff_from") or "").strip()
        if diff_from:
            try:
                parsed = datetime.fromisoformat(diff_from.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=tz)
                delta = target - parsed
                out["diff_seconds"] = round(delta.total_seconds(), 2)
                out["diff_days"] = round(delta.total_seconds() / 86400.0, 4)
            except ValueError as e:
                return {"error": f"Format diff_from ISO-8601 tidak valid: {e}"}
        return out

    def schema(self) -> dict:
        return {
            "name": "datetime_now",
            "description": (
                "Ambil tanggal & jam saat ini dalam timezone tertentu (default UTC), "
                "dengan opsi offset (add_days/add_hours) dan hitung selisih dari tanggal ISO-8601 (diff_from)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "timezone": {
                        "type": "string",
                        "description": "Nama IANA timezone (mis. Asia/Jakarta).",
                    },
                    "add_days": {"type": "number", "description": "Tambah/kurang hari (opsional)."},
                    "add_hours": {"type": "number", "description": "Tambah/kurang jam (opsional)."},
                    "diff_from": {
                        "type": "string",
                        "description": "Tanggal/waktu ISO-8601 pembanding (opsional).",
                    },
                },
                "required": [],
            },
        }
