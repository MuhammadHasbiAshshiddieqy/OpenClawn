"""SQLite → PostgreSQL SQL dialect translator ringan (zero dependencies).

Hanya mengubah token DI LUAR string literal `'...'` agar nilai string (mis. pesan
error atau teks yang berisi tanda `?`) tidak pernah rusak.
"""

import re

_JULIANDAY_DIFF_RE = re.compile(
    r"julianday\(\s*'now'\s*\)\s*-\s*julianday\(\s*([^)]+?)\s*\)",
    re.IGNORECASE,
)
_DATETIME_NOW_RE = re.compile(r"\bdatetime\(\s*'now'\s*\)", re.IGNORECASE)
_DATE_NOW_RE = re.compile(r"\bdate\(\s*'now'\s*\)", re.IGNORECASE)
_INSERT_OR_IGNORE_RE = re.compile(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", re.IGNORECASE)
_SHA256_RE = re.compile(r"\bSHA256\(\s*([^)]+?)\s*\)", re.IGNORECASE)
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


def translate_sql_to_postgres(sql: str) -> str:
    """Terjemahkan query SQLite umum ke dialek PostgreSQL (`$1, $2, ...`)."""
    has_insert_or_ignore = bool(_INSERT_OR_IGNORE_RE.search(sql))
    # Terapkan pola fungsi yang memuat argumen literal `'now'` lebih dulu.
    working = _JULIANDAY_DIFF_RE.sub(
        lambda m: f"(EXTRACT(EPOCH FROM (NOW() - {m.group(1).strip()})) / 86400.0)",
        sql,
    )
    working = _DATETIME_NOW_RE.sub("NOW()", working)
    working = _DATE_NOW_RE.sub("CURRENT_DATE", working)
    working = _INSERT_OR_IGNORE_RE.sub("INSERT INTO", working)
    working = _SHA256_RE.sub(
        lambda m: f"encode(digest(COALESCE({m.group(1).strip()}, ''), 'sha256'), 'hex')",
        working,
    )

    placeholder_idx = 0
    out_parts: list[str] = []
    for is_lit, chunk in _split_sql_literals(working):
        if is_lit:
            out_parts.append(chunk)
            continue
        rebuilt: list[str] = []
        for ch in chunk:
            if ch == "?":
                placeholder_idx += 1
                rebuilt.append(f"${placeholder_idx}")
            else:
                rebuilt.append(ch)
        out_parts.append("".join(rebuilt))

    translated = "".join(out_parts)
    if has_insert_or_ignore and "ON CONFLICT" not in translated.upper():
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
