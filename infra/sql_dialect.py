"""SQLite → PostgreSQL SQL dialect translator ringan (zero dependencies).

Hanya mengubah token DI LUAR string literal `'...'` agar nilai string (mis. pesan
error atau teks yang berisi tanda `?`) tidak pernah rusak.
"""

from collections.abc import Callable
import re

_INSERT_OR_IGNORE_RE = re.compile(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", re.IGNORECASE)
_IS_PARAM_RE = re.compile(r"\bIS\s+\?", re.IGNORECASE)
_JULIANDAY_NOW_PREFIX_RE = re.compile(
    r"\bjulianday\(\s*'now'\s*\)\s*-\s*julianday\s*\(", re.IGNORECASE
)
_NON_WORD_RE = re.compile(r"[^\w\s-]+", re.UNICODE)


def _split_sql_literals(sql: str) -> list[tuple[bool, str]]:
    """Pecah SQL menjadi segmen `(is_string_literal, text)` (menghormati escape `''`)."""
    segments: list[tuple[bool, str]] = []
    buf: list[str] = []
    in_quote = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if in_quote:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    buf.append("'")
                    i += 1
                else:
                    segments.append((True, "".join(buf)))
                    buf = []
                    in_quote = False
        elif ch == "'":
            if buf:
                segments.append((False, "".join(buf)))
                buf = []
            buf.append(ch)
            in_quote = True
        else:
            buf.append(ch)
        i += 1
    if buf:
        segments.append((in_quote, "".join(buf)))
    return segments


def _find_matching_paren(sql: str, open_idx: int) -> int:
    """Return index of matching `)` for `sql[open_idx] == '('`, respecting quotes, or -1."""
    depth = 0
    in_quote = False
    i = open_idx
    n = len(sql)
    while i < n:
        ch = sql[i]
        if in_quote:
            if ch == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    i += 2
                    continue
                in_quote = False
        elif ch == "'":
            in_quote = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _has_top_level_comma(args_str: str) -> bool:
    """True if `args_str` contains a comma at parenthesis depth 0 outside single quotes."""
    depth = 0
    in_quote = False
    i = 0
    n = len(args_str)
    while i < n:
        ch = args_str[i]
        if in_quote:
            if ch == "'":
                if i + 1 < n and args_str[i + 1] == "'":
                    i += 2
                    continue
                in_quote = False
        elif ch == "'":
            in_quote = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            return True
        i += 1
    return False


def _replace_func_calls(sql: str, func_name: str, replacer: Callable[[str], str]) -> str:
    """Rewrite balanced `func_name(...)` calls outside SQL string literals."""
    pattern = re.compile(rf"\b{re.escape(func_name)}\s*\(", re.IGNORECASE)
    out: list[str] = []
    pos = 0
    n = len(sql)
    in_quote = False
    while pos < n:
        ch = sql[pos]
        if in_quote:
            out.append(ch)
            if ch == "'":
                if pos + 1 < n and sql[pos + 1] == "'":
                    out.append("'")
                    pos += 2
                    continue
                in_quote = False
            pos += 1
            continue
        if ch == "'":
            in_quote = True
            out.append(ch)
            pos += 1
            continue
        m = pattern.match(sql, pos)
        if m:
            open_idx = m.end() - 1
            close_idx = _find_matching_paren(sql, open_idx)
            if close_idx != -1:
                inner = sql[open_idx + 1 : close_idx]
                rewritten_inner = _replace_func_calls(inner, func_name, replacer)
                out.append(replacer(rewritten_inner))
                pos = close_idx + 1
                continue
        out.append(ch)
        pos += 1
    return "".join(out)


def _rewrite_julianday_diff(sql: str) -> str:
    """Rewrite `julianday('now') - julianday(<expr>)` with balanced parentheses."""
    out: list[str] = []
    pos = 0
    n = len(sql)
    in_quote = False
    while pos < n:
        ch = sql[pos]
        if in_quote:
            out.append(ch)
            if ch == "'":
                if pos + 1 < n and sql[pos + 1] == "'":
                    out.append("'")
                    pos += 2
                    continue
                in_quote = False
            pos += 1
            continue
        if ch == "'":
            in_quote = True
            out.append(ch)
            pos += 1
            continue
        m = _JULIANDAY_NOW_PREFIX_RE.match(sql, pos)
        if m:
            open_idx = m.end() - 1
            close_idx = _find_matching_paren(sql, open_idx)
            if close_idx != -1:
                expr = sql[open_idx + 1 : close_idx].strip()
                out.append(f"(EXTRACT(EPOCH FROM (NOW() - {expr}))::double precision / 86400.0)")
                pos = close_idx + 1
                continue
        out.append(ch)
        pos += 1
    return "".join(out)


def _rewrite_julianday(args_str: str) -> str:
    expr = args_str.strip()
    if expr.lower() == "'now'":
        return "(EXTRACT(EPOCH FROM NOW())::double precision / 86400.0 + 2440587.5)"
    return f"(EXTRACT(EPOCH FROM ({expr}))::double precision / 86400.0 + 2440587.5)"


def _rewrite_sha256(args_str: str) -> str:
    return f"encode(digest(COALESCE({args_str.strip()}, ''), 'sha256'), 'hex')"


def _rewrite_scalar_max(args_str: str) -> str:
    if _has_top_level_comma(args_str):
        return f"GREATEST({args_str})"
    return f"MAX({args_str})"


def _rewrite_scalar_min(args_str: str) -> str:
    if _has_top_level_comma(args_str):
        return f"LEAST({args_str})"
    return f"MIN({args_str})"


def _rewrite_datetime(args_str: str) -> str:
    if args_str.strip().lower() == "'now'":
        return "NOW()"
    return f"datetime({args_str})"


def _rewrite_date(args_str: str) -> str:
    if args_str.strip().lower() == "'now'":
        return "CAST(NOW() AT TIME ZONE 'UTC' AS DATE)"
    return f"CAST(({args_str}) AT TIME ZONE 'UTC' AS DATE)"


def translate_sql_to_postgres(sql: str) -> str:
    """Terjemahkan query SQLite umum ke dialek PostgreSQL (`$1, $2, ...`)."""
    has_insert_or_ignore = any(
        _INSERT_OR_IGNORE_RE.search(chunk)
        for is_lit, chunk in _split_sql_literals(sql)
        if not is_lit
    )
    working = _rewrite_julianday_diff(sql)
    working = _replace_func_calls(working, "julianday", _rewrite_julianday)
    working = _replace_func_calls(working, "datetime", _rewrite_datetime)
    working = _replace_func_calls(working, "date", _rewrite_date)
    working = _replace_func_calls(working, "SHA256", _rewrite_sha256)
    working = _replace_func_calls(working, "MAX", _rewrite_scalar_max)
    working = _replace_func_calls(working, "MIN", _rewrite_scalar_min)

    placeholder_idx = 0
    out_parts: list[str] = []
    for is_lit, chunk in _split_sql_literals(working):
        if is_lit:
            out_parts.append(chunk)
            continue
        chunk = _INSERT_OR_IGNORE_RE.sub("INSERT INTO", chunk)
        chunk = _IS_PARAM_RE.sub("IS NOT DISTINCT FROM ?", chunk)
        rebuilt: list[str] = []
        for ch in chunk:
            if ch == "?":
                placeholder_idx += 1
                rebuilt.append(f"${placeholder_idx}")
            else:
                rebuilt.append(ch)
        out_parts.append("".join(rebuilt))

    translated = "".join(out_parts)
    has_on_conflict = any(
        re.search(r"\bON\s+CONFLICT\b", chunk, re.IGNORECASE)
        for is_lit, chunk in _split_sql_literals(translated)
        if not is_lit
    )
    if has_insert_or_ignore and not has_on_conflict:
        stripped = translated.rstrip()
        trailing_semi = ";" if stripped.endswith(";") else ""
        if trailing_semi:
            stripped = stripped[:-1].rstrip()
        translated = f"{stripped} ON CONFLICT DO NOTHING{trailing_semi}"
    return translated


def pg_fts_query(query: str) -> str:
    """Bersihkan teks bebas agar aman untuk Postgres `plainto_tsquery('simple', $1)`."""
    cleaned = _NON_WORD_RE.sub(" ", query or "")
    tokens = [tok.strip("-") for tok in cleaned.split() if tok.strip("-")]
    return " ".join(tokens)
