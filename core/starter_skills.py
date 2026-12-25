"""Curated default procedural starter skills (2 per core role, zero external deps).

Seeded idempotently on fresh startup using reserved high IDs (`9001..9010`) so they
never collide with low IDs (`1, 2`) used by existing unit tests. Every skill passes
`Shield.scan_input()` and `scan_skill()` before insertion.
"""

from __future__ import annotations

from infra.database import DatabaseManager
from infra.logging import log
from security.shield import Shield
from security.skill_scanner import scan_skill

SEED_MARKER_KEY = "starter_skills_seeded_v1"

STARTER_SKILLS: tuple[dict, ...] = (
    # ── DEV ──────────────────────────────────────────────────────────────────
    {
        "id": 9001,
        "role": "dev",
        "skill_name": "Safe Bugfix Loop",
        "trigger_pattern": "bug, fix, error, crash, regression, traceback, debug",
        "skill_content": (
            "## Trigger\nWhen diagnosing or fixing a bug, error, or regression.\n"
            "## Steps\n"
            "1. Locate relevant code with `grep`/`glob` and inspect with `file_read` before editing.\n"
            "2. Identify the root cause (not just the symptom) and check adjacent callers.\n"
            "3. Apply the smallest targeted change using `file_edit` or `apply_patch`.\n"
            "4. Verify behavior via `code_run` or diff review (`git_diff`); never claim fixed if unverified.\n"
            "## Outcome\nRoot cause stated clearly, minimal patch applied, verification result reported honestly."
        ),
    },
    {
        "id": 9002,
        "role": "dev",
        "skill_name": "Minimal Refactor Checklist",
        "trigger_pattern": "refactor, cleanup, modularize, extract, simplify, architecture",
        "skill_content": (
            "## Trigger\nWhen refactoring or splitting existing modules.\n"
            "## Steps\n"
            "1. Map public symbols and imports with `grep` and `read_many`.\n"
            "2. Preserve backwards-compatible signatures and re-exports where callers depend on them.\n"
            "3. Keep changes scoped; avoid unrelated formatting churn or new dependencies.\n"
            "4. Check `git_diff` and verify affected tests with `code_run`.\n"
            "## Outcome\nCleaner module boundaries with zero broken callers and documented residual risks."
        ),
    },
    # ── QA ───────────────────────────────────────────────────────────────────
    {
        "id": 9003,
        "role": "qa",
        "skill_name": "PR Diff Risk Review",
        "trigger_pattern": "review, pr, pull request, diff, code review, patch",
        "skill_content": (
            "## Trigger\nWhen reviewing a pull request, commit, or diff.\n"
            "## Steps\n"
            "1. Run `git_status` and `git_diff` (or `diff_text`) to see the real changes.\n"
            "2. Read surrounding context with `file_read` before flagging issues.\n"
            "3. Check happy path, boundary/empty inputs, error handling, auth/RBAC, and injection sinks.\n"
            "4. Classify findings by severity (critical/high/medium/low) with exact `file:line` references.\n"
            "## Outcome\nActionable risk-ranked review plus explicit `coverage_gaps` for untested areas."
        ),
    },
    {
        "id": 9004,
        "role": "qa",
        "skill_name": "Test Case Design Matrix",
        "trigger_pattern": "test case, qa plan, pytest, regression, edge case, acceptance",
        "skill_content": (
            "## Trigger\nWhen designing test cases or validating acceptance criteria.\n"
            "## Steps\n"
            "1. List each requirement and map happy, boundary, negative/error, and security scenarios.\n"
            "2. Check existing tests via `glob`/`grep` to avoid duplicate cases and match conventions.\n"
            "3. Output concise executable cases; use `doc_write` (xlsx) only when a spreadsheet is requested.\n"
            "4. Flag untestable requirements or missing fixtures with `report_blocker`.\n"
            "## Outcome\nBalanced test matrix with clear pass criteria and uncovered gap list."
        ),
    },
    # ── PM ───────────────────────────────────────────────────────────────────
    {
        "id": 9005,
        "role": "pm",
        "skill_name": "PRD & User Story Framing",
        "trigger_pattern": "prd, user story, acceptance criteria, spec, roadmap, dokumen",
        "skill_content": (
            "## Trigger\nWhen drafting a PRD, feature spec, roadmap, or user stories.\n"
            "## Steps\n"
            "1. Inspect existing docs/code via `dir_tree`, `grep`, or `file_read` to stay grounded.\n"
            "2. State target user, core problem, measurable outcome, and explicit non-goals.\n"
            "3. Break scope into independent, testable user stories with Given/When/Then acceptance criteria.\n"
            "4. Save via `doc_write`/`pdf_write` when Office/PDF is requested, else `file_write`.\n"
            "## Outcome\nClear, prioritized spec with measurable acceptance criteria and honest `open_questions`."
        ),
    },
    {
        "id": 9006,
        "role": "pm",
        "skill_name": "Competitive Research Brief",
        "trigger_pattern": "competitor, market, trend, benchmark, research, compare",
        "skill_content": (
            "## Trigger\nWhen comparing competitors, tools, or market trends.\n"
            "## Steps\n"
            "1. Search recent credible sources using `web_search` and read primary links via `web_fetch`.\n"
            "2. Compare capabilities, security/governance posture, pricing/lock-in, and gaps in a table.\n"
            "3. Separate verified facts (with citations) from inference.\n"
            "4. Recommend concrete next bets ranked by impact vs. effort.\n"
            "## Outcome\nCited comparison brief ready for prioritization decisions."
        ),
    },
    # ── DATA ─────────────────────────────────────────────────────────────────
    {
        "id": 9007,
        "role": "data",
        "skill_name": "Tabular Dataset Profiling",
        "trigger_pattern": "csv, tsv, excel, xlsx, dataset, table, spreadsheet, analyze",
        "skill_content": (
            "## Trigger\nWhen inspecting, summarizing, or querying tabular datasets.\n"
            "## Steps\n"
            "1. Check size with `file_info`; use `csv_query` (CSV/TSV) or `doc_read` (.xlsx) before Docker.\n"
            "2. Verify column names, row count, missing/null values, duplicates, and extreme outliers.\n"
            "3. Use `csv_query` aggregations or `calc` for exact sums, ratios, and percentages.\n"
            "4. Use `code_run` only for deeper statistical tests, correlation, or modeling.\n"
            "## Outcome\nVerified metrics with explicit data-quality caveats and confidence rating."
        ),
    },
    {
        "id": 9008,
        "role": "data",
        "skill_name": "KPI & Variance Check",
        "trigger_pattern": "kpi, metric, trend, forecast, variance, sql, query, anomaly",
        "skill_content": (
            "## Trigger\nWhen explaining metric trends, anomalies, or SQL query results.\n"
            "## Steps\n"
            "1. Confirm exact metric formula, denominator, and time window (`datetime_now` if needed).\n"
            "2. Pull read-only facts with `db_query` (SELECT-only) or `csv_query`; double-check math via `calc`.\n"
            "3. Distinguish correlation from causation and note sample size/seasonality limits.\n"
            "4. Save durable KPI definitions with `memory_write` (never raw PII rows).\n"
            "## Outcome\nMethodology-backed insight with exact numbers and honest caveats."
        ),
    },
    # ── SECURITY ─────────────────────────────────────────────────────────────
    {
        "id": 9009,
        "role": "security",
        "skill_name": "OWASP Agentic Audit Checklist",
        "trigger_pattern": "security, audit, vulnerability, injection, ssrf, owasp, threat model",
        "skill_content": (
            "## Trigger\nWhen performing a read-only security audit or threat review.\n"
            "## Steps\n"
            "1. Map trust boundaries and entry points with `dir_tree`, `glob`, and `grep`.\n"
            "2. Check OWASP Agentic risks: goal hijack, tool misuse, privilege abuse, SSRF, taint/exfil, rogue loops.\n"
            "3. Read actual code via `file_read` and cite `file:line`; never echo secret values.\n"
            "4. Separate confirmed vulnerabilities from uninspected areas and residual risk.\n"
            "## Outcome\nRead-only risk-ranked report with concrete mitigations for Dev."
        ),
    },
    {
        "id": 9010,
        "role": "security",
        "skill_name": "Privacy & PII Flow Review",
        "trigger_pattern": "pii, privacy, gdpr, compliance, secret, token, credential, leak",
        "skill_content": (
            "## Trigger\nWhen auditing PII handling, secrets hygiene, or compliance readiness.\n"
            "## Steps\n"
            "1. Search schemas, logs, and routes with `grep` and read-only `db_query` (metadata only).\n"
            "2. Trace storage, logging, outbound HTTP/LLM calls, and retention controls for PII/secrets.\n"
            "3. Confirm credentials live only in Vault/env and are encrypted at rest.\n"
            "4. Document gaps, `pii_detected` flag, and least-privilege remediation steps.\n"
            "## Outcome\nActionable privacy/secrets audit citing locations only, never raw values."
        ),
    },
)


async def ensure_starter_skills(db: DatabaseManager, *, force: bool = False) -> dict:
    """Seed 10 curated starter skills idempotently (skipped once seeded unless `force=True`)."""
    if not force:
        marker = await db.fetchone("SELECT value FROM app_settings WHERE key=?", (SEED_MARKER_KEY,))
        if marker and marker.get("value") == "1":
            return {"seeded": 0, "skipped": True}

    seeded = 0
    for skill in STARTER_SKILLS:
        safe, reason = Shield.scan_input(f"{skill['skill_name']}\n{skill['skill_content']}")
        if not safe:
            log.warning("starter_skill_shield_blocked", name=skill["skill_name"], reason=reason)
            continue
        scan = scan_skill(skill["skill_name"], skill["skill_content"])
        if scan.blocked:
            log.warning(
                "starter_skill_scanner_blocked",
                name=skill["skill_name"],
                findings=scan.findings,
            )
            continue
        cur = await db.execute(
            """INSERT OR IGNORE INTO skills
               (id, tenant_id, role, skill_name, trigger_pattern, skill_content,
                visibility, status, confidence, generator_model, decay_score, version)
               VALUES (?, 'default', ?, ?, ?, ?, 'private', 'active', 5.0, 'starter:builtin', 1.0, 1)""",
            (
                skill["id"],
                skill["role"],
                skill["skill_name"],
                skill["trigger_pattern"],
                skill["skill_content"],
            ),
        )
        if cur.rowcount:
            seeded += 1

    if getattr(db, "dialect", "sqlite") == "postgres":
        await db.execute(
            "SELECT setval(pg_get_serial_sequence('skills', 'id'), "
            "GREATEST((SELECT COALESCE(MAX(id), 1) FROM skills), 1))"
        )
    await db.execute(
        """INSERT INTO app_settings (key, value) VALUES (?, '1')
           ON CONFLICT(key) DO UPDATE SET value='1', updated_at=CURRENT_TIMESTAMP""",
        (SEED_MARKER_KEY,),
    )
    if seeded:
        log.info("starter_skills_seeded", count=seeded, force=force)
    return {"seeded": seeded, "skipped": False}
