# Changelog

All notable changes to OpenCLAWN are documented here. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/); versioning is
[SemVer](https://semver.org/). Versi 0.7.0 menandai keluarnya dari fase
pre-release (`-alpha`) menjadi rilis stabil pertama.

## [Unreleased]

## [1.2.1] - 2026-12-26

### Fixed — Wave 12.1 Deep Security, Reliability & UX Audit Hardening
- **Playground Sandbox & RBAC (`web/routers/bots.py`, `core/agent_loop.py`, `core/session_env.py`):**
  - Restricted `POST /bots/test` to host admins, isolated runs under synthetic `__playground_*` roles with `ephemeral=True`, `plan_mode=True`, `allowed_tools_override=frozenset({"calc", "datetime_now"})`, no proposal queueing or DB/memory pollution, ephemeral soul input guardrail checks, and `"playground-"` added to `_RESERVED_SESSION_PREFIXES`.
- **Model Override Validation & Gemini URL Encoding (`core/bot_builder.py`, `core/llm_client.py`, `web/routers/chat.py`, `core/agent_loop.py`):**
  - Added `is_valid_model_pair()` rejecting path/query/control injection, URL-encoded Gemini model path segments, validated overrides against `ModelRegistry.all_models()`, enforced admin-only cloud overrides on `/chat/stream`, respected admin global override precedence when auth is active, and capped `reasoning_effort="high"` at operator `llm_max_tokens_*`.
- **Cross-Tenant Tool Isolation & Bundle Import Hardening (`core/bot_builder.py`):**
  - Filtered tool discovery and sanitization via `_visible_tool_names(tenant_id)`, rejected YAML aliases (Billion Laughs DoS) via `_NoAliasSafeLoader`, validated TOML section/list types (`ValueError`/HTTP 400), and preserved `[policy]` rules as `"strict"` when `meta.policy_preset` is omitted.
- **PII Redaction, Pre-Execution Diffs & `meta_json` Integrity (`core/tool_dispatch.py`, `core/agent_loop.py`, `memory/layers.py`, `tools/todo.py`):**
  - Ran `PIIRail` across tool previews, action labels, and persisted `turn_meta` (wiping thinking/target/summary when output is blocked).
  - Gated `approval`/`question`/`subagent` SSE events on allowed & non-denied tools, computed `precomputed_diff` before execution (supporting `apply_patch` `edits` and `proposed=True`), capped diff reads at 2 MiB, replaced raw `meta_json[:4000]` slicing with structural truncation, and capped `todo_write` item content at 240 chars.
- **Context Mentions, Fork Session & Squad Ownership (`web/routers/chat.py`, `infra/chat_sessions.py`, `core/squads.py`, `migrations/`):**
  - Moved `/context/mentions` walk off the event loop (`asyncio.to_thread`), enforced `_within` + `is_sensitive_path` (blocking symlink escapes & `.db` files), avoided GET-side `mkdir`, and filtered SQL skills before `LIMIT 12`.
  - Fixed `fork_session` to slice latest 500 turns atomically, reject negative `up_to_turn_index` with HTTP 400, added `team_squads.owner_user_id` (`006_wave12_squad_owner.sql`) with owner-or-admin RBAC, and added `pg_table_is_visible(t.oid)` to PG `004_wave11_constraints_and_jobs.sql`.
- **Frontend Thinking, Timeline, Mentions, Starter Prompts & CSS (`web/static/*.js`, `web/static/css/*.css`, `web/templates/bots.html`):**
  - Fixed multi-hop thinking timers (`accumMs`/`hopStartedAt`), unconditional collapse on token/tool/approval/question/turn, delegated starter prompts with `data-q`, `@` mention race/cursor/overlap guards, `_hasTurnArtifacts` guard & `finalizeRunningTimeline`, work-group `.is-done`/error auto-expand/missing `call_id` fallback, live `turnIndex`/multi-agent Fork guard, `applySquadPreset` ordering, Inspector refresh & historical trace hydration, `ask_user` chip locking & error handling, `origSlug` preservation on bot refine, `finally` abort race guards, `.pill-select` chevrons, light-mode `--accent: #1d4ed8` WCAG AA contrast, and mobile inspector z-index / topbar layout.

## [1.2.0] - 2026-12-26

### Summary — Wave 12: T3 Code Thinking & Tool Timeline, Workspace Ergonomics, Orca Bot Studio & PG CI Fix
- **CI PostgreSQL Fix (`migrations/postgres/004_wave11_constraints_and_jobs.sql`):**
  - Cast all 5 `array_agg(a.attname ORDER BY k.ord)` calls to `a.attname::text` to resolve `UndefinedFunctionError: operator does not exist: name[] = text[]` on PostgreSQL 16 CI.
- **Database Schema & Forward Migrations (`44/44` SQLite ↔ PG parity):**
  - Added `session_turns.meta_json` (persists thinking duration/preview, tool summaries, and plan mode state) and `team_squads` table across both dialects, plus `005_wave12_ux_and_squads.sql` forward migrations and `_COLUMN_MIGRATIONS["session_turns"]`.
- **T3 Code Thinking & Collapsible Tool Timeline (`core/tool_dispatch.py`, `core/agent_loop.py`, `web/static/chat-timeline.js`):**
  - Added structured `tool_start`, `tool_done` (duration, verb/target, redacted diff/terminal preview, exit code), and `todo_update` (`items` snapshot) SSE events across single-agent and multi-agent streams, plus optional 1-click `options` buttons for `ask_user`.
  - Replaced bulky dashed thinking boxes and static yellow tool cards with T3 Code hairline shimmer thinking blocks (live `0.1s` timer, auto-scroll, auto-collapse, history restore, leak-free timer cleanup), grouped consecutive read/search work logs, expandable diff/terminal rows, and live `todo_write` checklists.
- **T3 Code Workspace & Composer Ergonomics:**
  - Added **Act / Plan** mode toggle (`plan_mode=True` strictly enforces `_PLAN_MODE_READ_ONLY_TOOLS` fail-closed + 1-click **"Execute Plan →"** action), inline **Model Override** & **Reasoning Effort** pills, **`@file`/`@skill`/`@bot` context mentions** (`GET /context/mentions`, workdir/tenant/owner/sensitive-file guarded), **Right-Side Inspector Drawer** (`Files`, `Trace`, `Session`), and **Fork Thread** (`POST /chat-sessions/{id}/fork` with tenant & owner isolation).
- **Orca-Grade Bot Studio & Squads (`core/bot_builder.py`, `core/squads.py`, `web/routers/bots.py`, `web/templates/bots.html`):**
  - Upgraded `/bots` to a split-pane studio with **Refine with Prompt** (`POST /bots/refine`), **Live Test Playground** (`POST /bots/test` via ephemeral in-memory `soul_override` + `SmartRouter(soul=...)` without touching `roles/`), **Import Bot Bundle** (`POST /bots/import`, TOML/JSON/YAML validated via `render_soul_toml`), and per-bot `avatar`, `starter_prompts`, `knowledge_notes`, and `preferred_model`.
  - Added **In-Chat Quick Bot Creator Modal** (`+ New Bot` / `/create-bot <desc>`) and **Saved Multi-Agent Squad Presets** (`GET/POST/DELETE /squads` + `/squad <slug>`).
- **Tests & Zero New Runtime Dependencies:**
  - Added `tests/test_wave12_t3code_orca_ux.py`; full EN/ID i18n parity; zero new runtime dependencies.

## [1.1.1] - 2026-12-25

### Summary — Wave 11 Deep Audit Hardening, Multi-Worker Durability, CI/E2E Fixes & UX Polish
- **CI, Live PostgreSQL & Playwright E2E Fixes:**
  - Mocked `sys.modules["asyncpg"] = None` in `test_postgres_adapter_raises_helpful_error_without_asyncpg` so `postgres-parity` CI passes with `--extra postgres`.
  - Converted all 16 cross-event-loop `TestClient(...)` calls inside `async def` tests across 10 test files to `httpx.AsyncClient(ASGITransport)` to eliminate `aiosqlite` Linux CI deadlocks.
  - Normalized PostgreSQL `Decimal` values to `float` in `infra/postgres_adapter.py::_normalize_row()`, cast `EXTRACT(EPOCH ...)::double precision` in `infra/sql_dialect.py`, and coerced `days_idle` to `float` in `web/routers/skills.py`.
  - Fixed Playwright E2E (`ThreadingHTTPServer`, `domcontentloaded` wait instead of SSE-blocking `networkidle`, scoped assertions, mock title reply, clean env isolation) and added `--no-sync` in `.github/workflows/ci.yml`.
  - Isolated `scripts/e2e_live_test.py` Scenario B/C state and added `finally:` cleanup in `tests/test_postgres_live_integration.py`.
- **Database Schema, Constraints & Multi-Worker Coordination:**
  - Added `background_jobs` table and partial unique webhook delivery index `uq_webhook_events_delivery` across both SQLite and PostgreSQL schemas (43/43 parity), plus forward migration `004_wave11_constraints_and_jobs.sql` (including idempotent PG PK/UNIQUE upgrades) wrapped in `conn.transaction()`.
  - Hardened `PostgresCoordinator` with `is_healthy`, 20s keepalive supervisor loop, exponential reconnect backoff, reconnect hooks, strong-ref `_bg_tasks`, and `json.dumps(..., default=str)`.
  - Wired `bg_runner.set_db(db)`, `question_resolved_session`, `tools_reload` (MCP + custom tools), authorized `conversation_control` (owner/tenant/admin check), and `on_reconnect` cache invalidation + kill-switch refresh in `web/main.py`.
  - Hardened `ApprovalGate.request()` to fail closed when `_record_decision` returns `False`, and fixed duplicate peer `kill_switch_changed` SSE events.
- **DB-Backed Async Jobs & Atomic Claims:**
  - Upgraded `BackgroundTaskRunner` with `BackgroundQueueFull` (HTTP 503), `max_queued=100`, DB persistence, `get_async()`/`list_jobs_async()`, per-tenant pruning, 16 KB result bounding, `owner_user_id="__admin__"` on unowned SSE events, and `on_cancel` callbacks.
  - Required admin role for unowned `/jobs` when `auth_active`, redacted webhook error details for non-admins, added atomic webhook delivery claims, atomic `task_graphs` async resume claiming (`409` on conflict), A2A global PK `409` + cancel cleanup, and PG advisory lock on checkpoint resume.
- **Security & Runtime Hardening:**
  - `tools/sandbox_image.py` & `tools/sandbox.py`: rejected `$` in requirements lines, stripped tab/whitespace comments via regex, rejected comment-only files, read `CONFIG` dynamically, passed build proxy keys without values in argv (values via `env=`), validated proxy URLs via `urlparse`, and redacted proxy/userinfo credentials from `log_tail`.
  - `core/mcp_client.py` & `core/mcp_registry.py`: enforced strict env key regex & blocklist (`PATH`, `HOME`, `DOCKER_*`, `BASH_ENV`, `ENV`, `NODE_PATH`, `GCONV_PATH`), allowed `@sha256:` image digests, preserved host Docker env vars, switched to key-only `-e K`, added container resource limits (`--memory=256m`, `--cpus=1`, `--pids-limit=64`, `--ipc=none`, `--tmpfs`), and validated stdio configs before DB insert.
  - `core/otlp_exporter.py`: tracked background export tasks in `_BG_TASKS`, pooled `httpx.AsyncClient` with `close_otlp_client()`, normalized W3C non-zero lowercase hex IDs, validated endpoint URLs & RFC 7230 headers (blocking `Content-Type` override), scrubbed URLs from logs, and moved payload/header build inside `try:`.
  - `web/main.py` & `web/security_helpers.py`: bound `X-Request-ID` at middleware entry with `reset_contextvars`, applied `X-Request-ID` and security headers to all early 401/303/403/429 responses and 413 body-limit responses, and keyed `_CSS_BUNDLE_CACHE` by resolved directory.
  - `core/turn_planner.py` & `core/agent_loop.py`: aligned and wired `apply_budget_downgrade` to `BudgetStatus`, switched `AgentLoop._run()` to `reset_contextvars`.
  - `web/routers/openai_compat.py`: ensured non-streaming `run_stream.aclose()` in `finally:`.
  - `security/process_hardening.py`: set explicit 64-bit `libc.prctl` `argtypes`/`restype`, added best-effort `RLIMIT_CORE=(0, 0)`, and logged warning in `lifespan` when Linux `pr_set_dumpable` fails.
- **Frontend JS UX & CSRF Defense-in-Depth:**
  - Switched session cleanly via `startNewChat()` when `/role` or `/prompt` changes `activeRole` in `chat.js`.
  - Attached `X-CSRF-Token` header to all POST fetches in `chat.js` and `chat-approvals.js`.
  - Cleared stale messages and updated role/session properly for empty sessions in `chat-history.js`.
  - Added `stopImmediatePropagation()`/`stopPropagation()` on `Escape` handling for mobile drawer, command palette, and confirm modal in `ui.js`.

## [1.1.0] - 2026-12-25

### Summary — Multi-Worker Scaling, Forward Migrations, Async Jobs, Observability, Modularization & Enterprise Hardening (Wave 10)
- **Versioned Forward Migrations (`infra/migrations.py`):**
  - Added `schema_migrations` tracking table to both `migrations/001_initial.sql` and `migrations/postgres/001_initial.sql` (42/42 exact table parity).
  - Added `MigrationRunner` with comment-only doc skipping, idempotent execution, `migrations/postgres/002_wave9_isolation.sql`, and `003_schema_migrations_bootstrap.sql` wired into both `DatabaseManager.run_migration()` and `PostgresDatabaseManager.run_migration()`.
- **Multi-Worker PostgreSQL Coordination (`infra/pg_coordinator.py`):**
  - Added `LISTEN/NOTIFY` coordination across `RUNTIME_EVENTS`, `ApprovalGate`, `QuestionGate`, `RUNTIME_CONTROL`, and `PostgresDatabaseManager._kv_cache` invalidation with self-echo suppression.
  - Added PostgreSQL advisory locks around `AutopilotScheduler.run_due_once()` and `SandboxReaper.run_due_once()`.
  - Unlocked `--workers > 1` in `core/cli.py` when `OPENCLAWN_DATABASE_URL` uses PostgreSQL while retaining the fail-loud guard for SQLite.
- **Async Background Execution (`core/background_runner.py`):**
  - Added bounded `asyncio.Semaphore` background runner (`OPENCLAWN_MAX_CONCURRENT_BG_TASKS`) with `GET /jobs` and tenant/owner-scoped `GET /jobs/{job_id}`.
  - Added opt-in `202 Accepted` async mode (`?async=1`, `Prefer: respond-async`, `async: true`, or `OPENCLAWN_WEBHOOK_ASYNC=1`) for `/hooks/{slug}`, `/a2a/tasks/send`, `/tasks/{task_id}/resume`, and `/evals/run`.
- **Correlation & Zero-SDK OTLP/HTTP JSON Exporter (`core/otlp_exporter.py`):**
  - Enabled `structlog.contextvars.merge_contextvars`, sanitized `X-Request-ID` header echo/binding, and `run_id` binding across HTTP middleware and `AgentLoop._run()`.
  - Added optional fail-soft OTLP/HTTP JSON GenAI span push (`OPENCLAWN_OTLP_ENDPOINT`, `OPENCLAWN_OTLP_HEADERS`) using existing `httpx`.
- **Enterprise Runtime Hardening:**
  - Added Linux `PR_SET_DUMPABLE=0` hardening (`security/process_hardening.py`).
  - Added `OPENCLAWN_MCP_STDIO_ALLOWED` policy block and optional read-only Docker wrapper (`OPENCLAWN_MCP_STDIO_DOCKER_IMAGE`) for MCP stdio servers.
  - Added `OPENCLAWN_SANDBOX_BUILD_PROXY` (`--build-arg HTTP_PROXY/HTTPS_PROXY`) and `OPENCLAWN_SANDBOX_BUILD_ALLOWLIST` PEP-503 package allowlist for `build_sandbox_image`.
- **Monolith Modularization (100% Backward-Compatible Re-Exports):**
  - Split `infra/i18n.py` → `infra/i18n_en.py` + `infra/i18n_id.py` + slim `infra/i18n.py`.
  - Split `web/static/chat.js` (1,595 → 981 LOC) → `chat-markdown.js`, `chat-approvals.js`, `chat-attachments.js`.
  - Split `core/llm_client.py` → `core/llm_parsers.py` with full re-exports.
  - Split `core/agent_loop.py` → `core/turn_planner.py` with full re-exports.
  - Split `web/main.py` → `web/security_helpers.py` with full re-exports.
- **CI, Live PostgreSQL & Browser Playwright E2E:**
  - Added `tests/test_postgres_live_integration.py` (enabled in CI with `--extra postgres` and live `e2e_live_test.py`).
  - Added `tests/e2e/test_browser_playwright.py` and dedicated `browser-e2e` CI job.
  - Upgraded JS CI check to lint every `web/static/*.js` file.

## [1.0.2] - 2026-12-25

### Summary — Per-Agent Isolation & Deep Security Hardening (Wave 9)
- **Filesystem & Workspace Isolation:**
  - Protected app source (`core/`, `security/`, `web/`, `infra/`, `tools/`, `memory/`, `migrations/`, `scripts/`), `roles/*/soul.toml`, root manifests (`pyproject.toml`, Docker configs), `.openclawn/context.md`, `openclawn-docker-certs`, and `data/backups/*.db*` from workspace read/write/download exposure.
  - Added `write=True` enforcement across all file mutation tools and strict extension matching in `DocWriteTool`/`PdfWriteTool` (closing `doc_write(format="md")` bypass).
  - Added opt-in `OPENCLAWN_ISOLATE_AGENT_WORKSPACES` and mandatory per-tenant workspace isolation via `isolated_workspace_root()`, fail-closed `/workspace/download` for unregistered non-default tenant sessions, host-admin-only `_workdir_roots_for`, `default_workdir_roots() == ()` when `auth_active=True`, and explicit `workdir_roots=()` on `/hooks`, `/v1`, `/a2a`, autopilots, evals, and MCP server entrypoints.
  - Switched `Dockerfile.role` and `docker-compose.yml` to isolated `/sandbox/workspace` (`workspace-data` volume) outside `/app`.
- **Sandbox, Persistent Containers & Custom Images:**
  - Scoped `session_sandbox_container`, `session_sandbox_image`, and `session_workspace` by `(tenant_id, owner_user_id, role)`; reset `CURRENT_SANDBOX_IMAGE` and `CURRENT_PERSISTENT_SANDBOX` on entry to `session_runtime_context` so subagents/TaskGraph nodes never inherit parent containers.
  - Enforced per-tenant persistent container quotas and container/image cleanup on `ChatSessionStore.soft_delete()`.
  - Fixed `pip` `shlex`/line-continuation parser differential bypass in `tools/sandbox_image.py`, normalized + tenant-namespaced project image tags, and added `--only-binary=:all: --disable-pip-version-check` at image build time.
  - Added `--cap-drop=ALL`, `--pids-limit=64`, `--memory-swap`, `--ipc=none`, `--ulimit`, `noexec,nosuid,nodev` on `/tmp`, fail-closed `_sensitive_masks()` with `data/` tmpfs mask, and serialized unique temp script execution + cleanup in `exec_persistent()`.
- **Taint Propagation, Subagent/TaskGraph & Durable Checkpoints:**
  - Propagated lethal-trifecta taint (`_private_data_read`) bidirectionally across `spawn_subagent`, `TaskGraphExecutor`, and `ConversationOrchestrator`; added `code_run`, `list_dir`, `glob` to `_PRIVATE_DATA_TOOLS` and `web_search`, `http_request`, `mcp__*` to `_EXFIL_TOOLS`; ensured `trust_mode=True` never bypasses taint-forced approval, `mcp__*`, or non-default-tenant vault `custom__*` tools.
  - Intersected `READ_ONLY_SUBAGENT_TOOLS` with `parent_allowed` (fail-closed on empty/error) so restricted roles (`qa`, `security`) cannot escalate via `spawn_subagent`.
  - Persisted `allowed_tools_json` and `creator_access_role` on `task_graphs` and enforced them (plus atomic claim and privilege cap) on `POST /tasks/{task_id}/resume`.
  - Hardened `run_checkpoints` with tenant/role/user/session scope verification, taint persistence, policy/allowlist enforcement on idempotency replay, metadata-only `GET /tasks/checkpoints`, atomic resume claiming, and creator privilege capping.
  - Added `<peer_output untrusted_data="true">` trust framing, `is_inter_agent_turn=True`, `trust_mode=False`, per-role sub-session IDs, and strict directive JSON validation in `ConversationOrchestrator`.
- **ModelRegistry & LLMClient SSRF / Key-Exfil:**
  - Cleared default `OPENAI_API_KEY` when `provider="openai"` uses a custom `base_url`.
  - Blocked private/loopback/internal hosts for non-default tenants (`allow_private=False`), made `validate_base_url_dns()` fail-closed on DNS errors, gated `/models/sync-ollama` to `_require_host_admin`, and used IP-pinned `_outbound_client(timeout=180)` for non-default tenant custom endpoints.
- **Skills, Memory, Vault, CustomHTTPTool & MCP:**
  - Added combined `scan_skill_content_safe()` (Shield + AST/pattern) across crystallize (now rejects unsafe skills outright), refine (role/private-scoped), curator `_propose`/`_merge`/`apply_pending_merge`, draft promotion, and `POST /skills/{id}/status`.
  - Blocked imported/inherited drafts from auto-injection/auto-promotion; isolated `security` role from cross-role shared skills; filtered `status='active'` in `MemorySearchTool`; added `user_id` column + unique constraint + orphan deletion on `memory_embeddings`; enforced `session_turns` `(tenant_id, agent_role)` binding and `chat_sessions` role-binding on `/chat/stream` and `/v1/chat/completions`; sanitized `memory_write` & `/memory/facts` with `Shield` + `PIIRail`.
  - Added `allowed_roles_json` per-role ACL on `vault_secrets` (with `security` restricted), blocked host placeholders & traversal in `CustomHTTPTool`, enforced `allowed_roles` even under `custom__*` wildcard, and made `CustomToolRegistry`/`MCPRegistry` reloads lock-protected and atomic.
  - Hardened `MCPClient` HTTP with IP-pinned `httpx_client_factory` (`follow_redirects=False`) and `CONNECT_TIMEOUT_SEC`, stdio with minimal env + dangerous loader-key blocklist + temp `cwd`, tool name/description sanitization, `@tenant` collision verification in `resolve_tool()`, wildcard matching in `PolicyEngine`, and `allowed_tools`/`require_approval` forwarding in `MCPPolicyGateway`.
- **Web Gateways, Guardrails & DoS Protection:**
  - Fixed $O(n^2)$ ReDoS in `PIIRail` email regex and expanded redaction for `agt_...`, `ASIA...`, `gh[ousr]_...`, and PEM keys; fixed `Shield` `"ignore all previous instructions"` pattern; caught `RecursionError`/`MemoryError` + oversized AST blocks in `skill_scanner._scan_ast()`.
  - Propagated `AgentEvent.replacement_text` for `redacted`/`blocked` output guardrails across `/v1/chat/completions`, `/a2a/tasks/send`, `/tasks/checkpoints/{id}/resume`, `ConversationOrchestrator`, and `core/mcp_server.py`.
  - Enforced per-user/tenant/global SSE caps (HTTP 429) and 30-min lifetime in `RuntimeEventBroker` / `/events/stream`; owner-filtered SSE events and `RUNTIME_CONTROL.snapshot()`.
  - Scoped NHI rate limits per `(tenant_id, user_id)`, `/hooks/{slug}` per `(client_ip, path)` with delivery deduplication & `event_type` validation, added rate limits for `/studio/agent-token`, `/skills/import`, `/evals/run`, `/notifications/*/test`; capped `/evals/run` suites to 50 cases and forced deterministic mocks when `live=False`; capped outbound response reads in `send_notification()` and `SkillPack.import_url()`; changed `revoked_agent_tokens` PK to `(tenant_id, jti)`; added `Content-Security-Policy` and conditional `Strict-Transport-Security`.

## [1.0.1] - 2026-12-25

### Summary — Adversarial Security, Multi-Tenant, Postgres Parity, LLM, Frontend & Deploy Hardening (Audit Passes 1–8 / Waves 1–8)
- **Security & Auth (Waves 1, 3, 6, 7, 8):**
  - `_BodySizeLimitMiddleware` LIFO placement + `BaseExceptionGroup` handling; `--workers > 1` fail-loudly guard; login rate limiting; HMAC-signed expiring `openclawn_flash` & `FLASH_INFO_COOKIE` cookies; `Permissions-Policy` hardening.
  - OIDC PKCE `S256`, JWKS rotation `force_refresh`, `nonce`/`azp`/`nbf`/`iss`/`exp`/email-domain validation, atomic `upsert_on_login_if_allowed`, immediate deleted-user rejection (never falling back to `"default"`), multipart CSRF `isinstance(..., str)` guard, `/metrics/otel` session + deleted-user 401 guard.
  - Vault blocked env prefixes (`OPENCLAWN_`, `AWS_`, `PG`, `POSTGRES_`, `DATABASE_URL`, `GOOGLE_APPLICATION_CREDENTIALS`) + no host env fallback for non-default tenants; `PolicyEngine` POSIX `//` normalization + `/` path segment boundary matching + URL prefix boundary matching; `skill_scanner` obfuscation/alias hardening; `ApprovalGate` cancellation orphan window closed + concurrent 409 conflict handling.
  - SSRF hardening across `tools/web.py`, `tools/custom_tool.py`, and `infra/model_registry.py` (IPv4-mapped/compatible/translated IPv6, 6to4, Teredo, NAT64 `64:ff9b::/96` + `64:ff9b:1::/48`, alt IPv4 decimal/octal/hex/short-dotted encodings, trailing dots, IDNA Unicode-dot normalization, cross-origin redirect secret-header stripping + 301/302/303 downgrade, and call-time DNS resolution check).
  - Stripped all LLM-supplied `_`-prefixed internal keys in `AgentLoop._execute_tool()` and `execute_orphan_approval()`; enforced `_require_host_admin` on `/audit/*`, `/calibration/*`, `/policy/apply-yaml`, `/bots/*` mutations, `/control/kill-switch`, and `/mcp/{add,toggle,delete}`; intersected caller `allowed_tools_override` in `spawn_subagent` and `task_graph_submit` while blocking recursive DAG calls.
- **Multi-Tenant Isolation (Waves 2, 4, 5, 7, 8):**
  - Full `tenant_id` schema, migration, index, and query parity across `task_graphs`, `conversations`, `autopilots`, `agent_blockers`, `user_model`, `crystallization_log`, `curation_log`, `role_handoffs`, `mcp_servers`, and `custom_tools` (including legacy SQLite table rebuilds).
  - Tenant-scoped `SettingsStore` (model override, budget, guardrails, router map, custom models), `QuestionGate`, `ConversationControl` registry, `NotificationWebhookStore` delivery updates, `l4_owner_filter`, `/studio/roles` `all_tools`, reserved orphan session guards across chat and `/v1/chat/completions`, and tenant-aware `resolve_tool()` for colliding `custom__*` / `mcp__*` tool names.
  - Explicit host-global `CalibrationStore` (`tenant_id="default"`) with `maybe_auto_apply()` gated to `"default"` tenant; `core/mcp_server.py` tenant propagation & HTTP client cleanup.
- **Tools & Sandbox Safety (Wave 4):**
  - `contains_app_data` guard across file/delete/move ops, sensitive DB/config masks + capped stream draining + deterministic container cleanup on timeout/cancel in `DockerSandbox`, `WasmSandbox` path validation, `DbQueryTool` expanded denylist + `WITH RECURSIVE` block + non-default tenant block + row wrap limit, `CalcTool` bit/pow guards, `DiffTextTool` & `PdfReadTool`/`DocReadTool` size caps, and `GrepTool` single-file/symlink handling.
- **LLM Client & Streaming Reliability (Waves 5, 6, 8):**
  - Event-loop-aware `_shared_http_client`, trailing-slash base URL normalization, lazy fallback signaling without mid-stream splicing, `llm_max_retries` enforcement, mandatory registered `base_url` for `openai_compat`, Gemini leading-model turn fix & `image/gif` omission, Claude cached token accounting, Ollama `prompt_eval_count == 0` usage preservation, SSE error/empty/`[DONE]` guards, Mistral multi-item & Llama3 `raw_decode` plaintext tool-call parsers, explicit inner generator `aclose()` on SSE disconnect, and moving SSE `done` yield outside `finally:`.
- **PostgreSQL Runtime Compatibility (Waves 6, 7, 8):**
  - Replaced SQLite-only `NOT GLOB` with portable `SUBSTR`, translated `date(...)` to UTC `CAST(... AS DATE)` and 2-arg `MIN` to `LEAST`, made `INSERT OR IGNORE` / `ON CONFLICT` detection literal-safe, moved `AVG` rounding into Python, bound tz-aware `datetime` params in `AutopilotStore`, normalized `datetime` rows to UTC strings in `PostgresDatabaseManager`, serialized `AuditChain.append()` with `pg_advisory_xact_lock`, and advanced `skills_id_seq` via `setval` after seeding starter skills.
- **Frontend UI/UX, Bot Builder & Deployment (Waves 6, 7, 8):**
  - `chat.js` / `chat-history.js`: `guardrail` blocked/redacted handlers in both single & multi-agent streams (with rAF cancel & `guardrailBlocked` guard across turn transitions and stream end), `activeSingle` double-send guard, `endAnswerMode()` cleanup, `escapeHtml` fixes, abort & `mySessionId` guards on session switches.
  - Removed duplicate `resumeBtn` listener in `tasks.html`; fixed `triggers.html` `{% raw %}` placeholder, `var(--red)` / `var(--green)` theme variables, `studio.html` error banner class, `policy.html` / `admin_users.html` flash errors, non-dict JSON `400` validation across routers, and consistent `is_admin` / `can_edit` UI RBAC gating across `approvals`, `tasks`, `bots`, `metrics`, `skills`, `activity`, and `settings`.
  - `core/bot_builder.py` / `infra/manifest.py`: `\x7f` TOML escaping, `policy_preset` validation & readonly filter, symlink checks, `tempfile.mkstemp` atomic writes, builtin `[contract]` preservation, and `security` mutating-tool denylist.
  - Deployment configs: `Caddyfile.example` nested `flush_interval -1`, `Dockerfile.sandbox` `git` + `safe.directory`, `Dockerfile.role` source-before-editable-install & dead env cleanup, `docker-entrypoint.sh` `/app/roles` chown, `docker-compose.yml` `127.0.0.1` bindings + `roles-data` volume + SQLite-safe `${POSTGRES_PASSWORD:-}`, optional `postgres = ["asyncpg>=0.29"]` extra (zero new runtime deps), commented `.env.example` placeholders, and nested `eval_harness.py` discovery.
- **Verification:** `1523+` pytest passing, `141/141` cold imports clean, `41/41` SQLite↔PostgreSQL table parity, `866/866` EN/ID i18n parity, `24/24` Jinja2 templates valid, `56/56` CSS vars defined, `ruff`/`compileall`/`node --check` clean, live 3-scenario E2E passing, and Audit Pass 8.1 returning `0 GENUINE ISSUES FOUND`.

## [1.0.0] - 2026-12-25

### Summary — Full Q1–Q4 2027 Roadmap, 10 Hardening Loops, UI/UX Waves 1–3 & Platform Expansion Packages 1–4
- **Platform Expansion (Packages 1–4):**
  - **#1 OpenAI-Compatible Governed Gateway (`web/routers/openai_compat.py`):** `GET /v1/models` and `POST /v1/chat/completions` (streaming SSE & non-streaming, Bearer/NHI scoped token auth, always `autopilot=True` & `trust_mode=False`, SSRF-safe base64 `image_url` support).
  - **#2 OpenCLAWN as MCP Server (`core/mcp_server.py`):** `openclawn mcp-serve` stdio server exposing 5 governed tools (`openclawn_list_roles`, `openclawn_policy_test`, `openclawn_audit_verify`, `openclawn_memory_search`, `openclawn_run_role`).
  - **#3 Outbound Alert Webhooks (`core/notifications.py`):** SSRF-guarded Slack/Discord/Generic webhooks (`notification_webhooks` table, SQLite + PostgreSQL), Vault HMAC-SHA256 signing, dry-run tester in `/triggers`, and non-blocking hooks for approvals, kill-switch, budget alerts, and proposals.
  - **#4 Parallel Read-Only Tool Execution:** `can_parallelize_tool_batch()` with `asyncio.Semaphore(4)` in `core/agent_loop.py` while preserving taint isolation.
  - **#5 Multimodal Vision (`core/vision.py`):** strict PNG/JPEG/WebP/GIF validation (max 4 images / 4 MB) across Anthropic, Gemini, Ollama, and OpenAI adapters with drag-drop/paste/thumbnail previews in Chat (never storing base64 blobs in DB checkpoints).
  - **#6 Chat Session Productivity:** search, pin, inline rename, Markdown/JSON export (`GET /chat-sessions/{id}/export`), and bubble Edit/Regenerate.
  - **#7 Saved Prompt Library (`/prompts`):** Shield-checked reusable prompt templates callable via `/prompt <slug>` slash commands.
  - **#8 Audit Trail Explorer & 14-Day SVG Trends:** filterable admin Audit Explorer on `/metrics`, CSV (formula-injection safe) & JSONL exports (`GET /audit/export`), and zero-dependency inline SVG cost/latency trend charts (`GET /metrics/trends`).
  - **#9 Real-Time EventBus SSE Push:** tenant-isolated `RUNTIME_EVENTS` broker powering `GET /events/stream` connected to sidebar badge, `/approvals/center`, and `/activity` with polling fallback.
  - **#10 Ops CLI & Postgres Compose Profile:** `openclawn doctor [--json]`, `openclawn backup [--keep N] [--list]`, and opt-in `profiles: ["postgres"]` `postgres:16-alpine` service in `docker-compose.yml`.
- **Single-source release version (`infra/version.py`):** `APP_VERSION` (`1.0.0`) wired into FastAPI `app.version`, `GET /health`, `/.well-known/agent.json`, and AgBOM compliance exports (`/compliance/agbom`, `/compliance/report`), eliminating stale hardcoded version strings.
- **Multi-tenant isolation & DB parity (Loop 1):** `CURRENT_TENANT_ID` propagation across SSE/`AgentLoop`/subagents, SQL tenant filters across approvals/skills/budget/OTel/activity/metrics, `create_database_manager()` wiring, PostgreSQL `RETURNING id` parity, `Vault(db=db)` in late-execute & bots, and dynamic sandbox profile creation.
- **Persistent NHI revocation & auth UX (Loop 2):** `UserStore.get_by_id_any_tenant()`, `revoked_agent_tokens` table (SQLite + PostgreSQL) with admin mint/copy/revoke UI in `/studio`, CSRF + redirect handling on `/approve` forms, and bilingual `kill_switch`/`aborted` labels.
- **Durable Task Graph DAG resume (Loop 3):** `TaskGraphExecutor.resume(task_id)` (skips completed nodes, preserves cumulative `attempt_count`), owner/tenant checkpoint isolation, PostgreSQL-compatible `ORDER BY id DESC`, and `POST /tasks/{task_id}/resume` + UI button.
- **Unified Evals & `--live` mode (Loop 4):** unified rubric YAML (`setup_files`, `contains`/`not_contains`/`min_length`) in `core/trajectory_eval.py`, `openclawn eval --live`, `GET /evals/runs/{run_id}`, and expandable `/evals` UI.
- **Webhook dry-run tester & runtime hybrid retrieval (Loop 5):** admin-only pure dry-run `POST /triggers/{trigger_id}/test` (no secret leak, zero `webhook_events` written), runtime hybrid retrieval toggle, incremental L2 reindex endpoint (`POST /settings/reindex-embeddings`), and sandbox profile badge.
- **Security & concurrency hardening (Loop 6):** A2A scoped NHI token owner/role check + `409 Conflict` duplicate `task_id`, tenant-scoped `RuntimeControl`, `MCPRegistry` HTTP/HTTPS scheme check + `shlex.split`, shared HTTP client pooling in embeddings, and bounded `collections.deque` `RateLimiter(max_keys=4096)`.
- **Performance & AgBOM fix (Loop 7):** 8 SQLite + 9 PostgreSQL composite indexes, cached kill-switch KV lookup (`db._kv_cache`), `asyncio.gather()` query parallelization, and `ComplianceReporter.build_agbom()` `hard_stopped` fix.
- **Modularization refactor (Loop 8):** extracted `core/post_turn.py`, `core/session_env.py`, `web/routers/settings.py`, and `web/static/chat-history.js` while preserving full route/API compatibility.
- **CLI packaging, docs & repo hygiene (Loop 9):** added `[build-system]` in `pyproject.toml` so `uv run openclawn` works out of the box, removed ~6.9 MB unused binary demo duplicates, and synchronized `.env.example`, `README.md`, `docker-compose.yml`, and `docs/*`.
- **Verification (Loop 10):** `log.debug` fallbacks replacing remaining silent `except Exception: pass` paths, expanded live E2E coverage (health version, `chat-history.js`, agent card version, AgBOM, NHI mint/revoke, eval run detail), `1424` pytest passing, `scripts/bench_perf.py` green, and 3-scenario live E2E passing.

## [0.13.0] - 2026-12-25

### Added & Improved
- **Self-service UI Management Suite:**
  - **Tools Hub (`/tools`):** SSRF-guarded Custom HTTP Tools CRUD with DNS pinning, `vault:KEY` masking, taint protection, dry-run tester, and searchable 41 built-in tools catalog.
  - **Skill CRUD (`/skills`):** direct create/edit/activate/archive/delete forms guarded by `Shield` and `skill_scanner`.
  - **Settings 3-Tab (`/settings`):** live Guardrails toggles (`prompt_injection`, `prompt_leak`, `pii`), runtime Daily Cost Budget guardrails, and Fernet-encrypted Vault & Secrets Manager (`vault_secrets`, never exposing secret values).
  - **Model & Provider Registry (`/router`):** one-click Ollama model sync (`/models/sync-ollama`), custom & OpenAI-compatible model registration (`openai`, `openai_compat`), and raw-httpx SSE streaming with tool call parsing.
- **Native Subagent Delegation (`spawn_subagent`, 40 → 41 built-in tools):** single & parallel (max 4) isolated `AgentLoop` subagents with `MAX_SUBAGENT_DEPTH = 2`, `autopilot=True`, `trust_mode=False`, `read_only=True` default (forced for `security`), and live collapsible SSE `subagent` trace cards in chat.
- **Orca-style Prompt Bot Builder & Platform Features:** `/bots` (create/clone/edit/export `soul.toml`/prompt-to-bot), Task Graph DAG UI, Approval & Proposal Center, Policy Engine UI & Dry-Run Simulator, Soul & Role Studio (built-in vs MCP tool counter), per-user Memory L2, CLI runner, OTel GenAI `/metrics/otel`, A2A Gateway, and PostgreSQL adapter + migrations.
- **UI/UX Redesign & Performance:** T3 Code clean Dark/Light theme parity with zero-FOUC init, global `⌘K` / `Ctrl+K` Command Palette, custom confirm modal (`data-confirm`), hash-synced tabs, improved Light Theme contrast, pre-compressed `/bundle.css`, `_SseSafeGZipMiddleware`, SQLite turbo pragmas, KV/soul/health caches, 60fps `requestAnimationFrame` streaming, `scripts/bench_perf.py`, and README demo walkthrough (`assets/demo.mp4` + `assets/demo.gif`).
- **Tools (30 → 41 built-in) & Hardening:** added `file_delete`, `file_move`, `file_info`, `dir_tree`, `doc_read`, `csv_query`, `memory_write`, `calc`, `diff_text`, `datetime_now`, and `spawn_subagent`; fixed 9 tool bugs, modularized `web/routers/*` and `core/tool_dispatch.py`, hardened CSRF (`X-CSRF-Token`), and fixed `_with_heartbeat` `ContextVar` SSE leak via single producer task + queue.
- **Verification:** `1360` pytest passing, `ruff` clean (`217` files), and 3-scenario live E2E harness (`scripts/e2e_live_test.py`) green.

### Fixed — Cross-layer audit (TODO.md § 17)

A whole-codebase pass focused on the seams *between* modules — issues that the earlier per-layer audits couldn't see. Every critical/high finding was reproduced in isolation before the fix, and the same reproduction scripts were re-run afterwards.

**Critical — data/credential exposure**
- **Unrestricted working directory.** `set_workdir` (no approval) and the UI `workdir` field accepted any folder, including `/`. Any logged-in user could read `/proc/self/environ` (every API key plus `OPENCLAWN_ENCRYPTION_KEY`) through `file_read`, or download the whole multi-tenant DB through `/workspace/download`. Folders now have to sit inside an allowlist: `OPENCLAWN_WORKDIR_ROOTS`, defaulting to home + workspace without auth. With auth on, only admins can switch folders, and only inside that list. Saved folders are re-validated on every turn and on every download.
- **Memory leaking across users.** The L1 `last_summary` checkpoint was one row per *role*, so user A's last answer was injected into user B's prompt on every turn. L4 archives were searched across all sessions. L1 is now per session and L4 per session owner.
- **Zero-approval credential exfiltration.** The default workspace `.` contains `.env`, and both `file_read` and `web_fetch` need no approval. Credential files (`.env*`, `.ssh`, `.aws`, …) and the app's DB are now refused by every file tool and masked in `shell_run`/`git_*` sandbox mounts. `http_request` rejects `vault:` refs to the app's own secrets (optional allowlist `OPENCLAWN_HTTP_VAULT_KEYS`), and trust mode can no longer skip approval for `vault:` requests.

**High — core innovations & LLM path**
- **Innovation 2 (decay) was broken.** The throttle state lived on a per-request instance, so decay ran on every turn, and each pass re-applied `0.97^days_since_used`. Reproduced: a skill unused for 2 days dropped from 1.0 to 0.54 in 10 turns. The throttle is now stored in the DB with an atomic claim, decay is incremental since the last pass, and `last_used_at` is written in UTC.
- **Innovation 3's evaluator ≥ generator rule could be bypassed** through the fallback chain. An evaluator that falls back is now treated as unverified (the skill stays draft), and turns answered by more than one model report a mixed generator.
- **A missing API key crashed the turn** instead of falling back. The Vault's `ValueError` is now mapped to `ProviderUnavailable`, and skill-feedback resolution is fail-soft.
- **Claude tool calling never worked**: inputs were always `{}`, input tokens were lost, and `role: "tool"` messages came back as HTTP 400. **Gemini never saw tool results. Ollama received Anthropic-format tool schemas.** Explicit per-provider message and tool adapters were added. Tool calls now carry IDs, every tool call in a hop runs (previously only the last), token usage is summed across hops, only transient errors are retried, and Anthropic stream `error` events trigger fallback.
- `grep`/`glob` followed symlinks out of the workspace; scans now also run off the event loop.
- RBAC: `db_query` is admin-only in multi-user mode and never reads `users`/`mcp_servers`. The `viewer` role is now actually read-only.
- OIDC gains an email/domain allowlist (`OPENCLAWN_OIDC_ALLOWED_EMAILS` / `_DOMAINS`, which requires `email_verified`). An empty allowlist keeps the old permissive behaviour and logs a startup warning.

**Medium / low**
- The SSRF check now also runs at connect time: a custom httpcore network backend closes the DNS-rebinding window.
- `/chat/stream` checks who owns the `session_id`.
- Timed-out docker processes are killed; `run_python` no longer crashes on non-UTF8 output.
- The `/\evil.com` open redirect is closed.
- The production image no longer installs `[dev]` extras.
- Skill trigger matching now uses word overlap. Previously the query had to contain the first 60 characters of the original task verbatim.
- Correction detection is less noisy.
- The crystallizer is tenant-scoped, and a strong reference to the `_post_turn` task is kept.

87 new tests (1205 passed, up from 1118), ruff clean, no new dependencies.

**Second pass**
- Orphan-approval execution now re-validates the saved session folder against the approver's allowlist. Before, the #1 hole was still reachable through that path.
- Orphan approvals are now claimed atomically *before* the tool runs. Before, two concurrent `POST /approve` calls both executed the tool.
- `task_graph_submit` had been capped by the 40s `tool_timeout_sec`, while each node gets 300s. Graphs stuck at `running`, subtasks were orphaned, and results were lost. The graph now has its own budget (`task_graph_timeout_sec`, default 1800s) via the new `Tool.timeout_sec`. A cancelled executor now cancels its children and closes the graph as `failed`.
- Subtasks inherit the graph owner. Proposals record their owner, and `/autopilots` filters them by owner.
- Deleting a chat now also removes its L4 archive (the full transcript) and its L1 checkpoint.
- `pdf_write` escapes reportlab markup, so `<img src>` in LLM text can no longer embed a local file. Document I/O runs in a thread.
- Skill-pack URL import uses the connect-time SSRF client. The SSRF DNS checks in the skill pack and MCP no longer block the event loop.

8 more tests (1213 passed).

**Third pass (`security/` + remaining tools)**
- **Critical:** with auth disabled (the default), CSRF protection was off too. Any website a developer visited could POST cross-site to `localhost:8000/mcp/add`, registering and immediately starting an MCP stdio server that runs an arbitrary host command (reproduced). The same held for `/chat/stream` with `trust_mode=true`. State-changing requests are now rejected when they are cross-origin (`Sec-Fetch-Site` / `Origin` vs `Host`), whether or not auth is on. With auth off, the `Host` header must also be local or listed in `OPENCLAWN_ALLOWED_HOSTS`, which blocks DNS rebinding.
- With idle timeout enabled, the 7-day absolute session limit never applied: every refresh reset the token's only timestamp, and a token was reproduced as still valid after 30 days. Tokens now carry the original login time (`iat`).
- The PII rail never redacted Anthropic keys (`sk-ant-…`). It now also catches `sk-proj-`, `tvly-`, `github_pat_` and Slack tokens, and credit-card redaction requires a Luhn check.
- Merely mentioning "system prompt" no longer trips the injection rail.
- With auth off, the rate limit could be bypassed with a random session cookie. Idle limiter keys are now swept.
- `build_sandbox_image` accepted URL/VCS/local-path requirements. Lines must now be plain index requirements (PEP 508 by name, `--hash` allowed).

27 more tests (1240 passed).

**Fourth pass: owner-delegated decisions ("best fit for the market")**
- **OIDC:** without an allowlist, *new* sign-ups are closed. Existing users and the bootstrap admin can still log in, so upgrades don't lock anyone out. `OPENCLAWN_OIDC_OPEN_SIGNUP=true` restores the old behaviour.
- **Code execution in Docker Compose** via an isolated Docker-in-Docker sidecar (`docker-compose.sandbox.yml`), never the host's `docker.sock`. Verified end-to-end: `run_python`/`run_shell` work, `.env` is masked, networking is blocked, and `/work` is read-only.
- **`web_fetch`** needs approval once the turn has read private data (workspace files, DB, memory, MCP). Pure web research stays click-free, and trust mode may skip the approval.
- Fixed:
  - `code_run` failed on every call on Linux hosts, because the script directory was 0700 while the container runs as `nobody`.
  - Crystallized skills were injected as names only; their steps are now included.
  - Claude prompt caching never hit, because dynamic memory sat inside the cached block.
  - Anthropic histories could start with an assistant turn.
  - Router keywords matched mid-word.
  - DB backups were world-readable.
  - Found by the end-to-end run: the DinD TLS SAN didn't cover the service name, and pip timed out during image builds.

15 more tests (1255 passed).

**Fifth pass (remaining modules)**
- `/conversations` showed the **full transcripts** of every user's multi-agent conversations to anyone logged in. `/activity` exposed every user's conversation prompts and blocker details, and `/blockers/resolve` accepted any blocker id. Conversations now record `owner_user_id`, and all three are scoped per owner for non-admins.
- The last admin could be demoted, which permanently locked OIDC-only deployments out of administration. `set_access_role` now has an atomic guard against this.
- `audit_chain`: append-only is now actually enforced by a `BEFORE UPDATE` trigger (previously only DELETE was blocked). `verify()` streams the chain in batches instead of loading it all at once.
- `apply_manifest`:
  - String values are escaped (a newline used to produce an invalid `soul.toml`).
  - Tool names and condition keys must be safe identifiers, so they can no longer inject TOML sections.
  - Roles are validated, and every file is parse-checked before any write, then written atomically.
- The tool-output token cap now also applies to large dict/list values.
- Optional bearer token for `/metrics/prometheus` (`OPENCLAWN_METRICS_TOKEN`).

11 more tests (1266 passed).

**Sixth pass (`memory/`, logging)**
- The skill curator's merge judge was hard-coded to the weakest local model, yet it rewrites the content of skills produced by stronger models. The judge now follows `EVALUATOR_FOR` for both skills' generators. If the generators map to different evaluators, or the judge falls back to another model, the skills are not merged.
- The log secret scrubber is now installed on import, so CLI scripts ran unscrubbed before this. Key matching works on word segments, so `tokens_in` is no longer redacted, and Tavily and fine-grained GitHub tokens are now caught.
- The per-role user profile (I5) is disabled when auth is on, because in multi-user mode it would leak across users.

7 more tests (1273 passed).

**Seventh pass (frontend, skill scanner, scripts)**
- **Approval cards didn't show what was being approved.**
  - For `code_run` the card showed only the *last* 57 characters of one parameter, so the start of the code, where a payload would go, was hidden.
  - For `http_request`, `db_query`, `apply_patch` and MCP tools it showed just the tool name.
  - Approval events now carry the full tool input (up to 4000 characters), and the card renders it.
- **Memory poisoning.** Skill content is injected into prompts, so injected exfiltration instructions could be crystallized into an active skill. Crystallized, refined and merged skill content is now scanned. The scanner catches tool-exfiltration directives (`web_fetch`/`http_request` plus a URL) and `vault:` references. Imported skills are labelled in the prompt as third-party reference material, not instructions.
- `scripts/run_evals.py` had silently run evals in the repo root: its temp workspace was rejected by the new workdir allowlist. It now passes `workdir_roots` explicitly.

9 more tests (1282 passed).

### Fixed — CRITICAL: path traversal via `role` → arbitrary soul.toml load (TODO.md § 16)

Found while auditing the frontend (tracing where `chat.js`'s `role` form field ends up server-side). The `role` string was used completely unvalidated to build a filesystem path in four places — `core/agent_loop.py`, `core/router.py`, `core/late_execute.py`, `core/task_graph.py` all did the equivalent of `open(f"roles/{role}/soul.toml")` with no check that `role` was one of the actual configured roles.

Verified with an isolated reproduction: a crafted `role` like `"../../../../tmp/pwn_dir"` made the app load an attacker-planted `soul.toml` from outside `roles/`, picking up an attacker-chosen system prompt and tool allow-list (`code_run`, `shell_run`, `file_write`, `http_request`) — full privilege escalation past the entire soul.toml/RBAC permission model. Reachable from `POST /chat/stream`'s `role` field and `POST /converse/stream`'s `participants` field, neither of which requires login by default (auth is off unless explicitly configured).

Added `roles/registry.py::available_roles()`, a safe set-membership validator, and applied it independently at every vulnerable call site plus both web-layer entry points. 11 new tests, each verified to fail against the old code before the fix. 1118 passed, ruff clean.

### Fixed — Re-audit `web/main.py` (TODO.md § 14)

Five real ownership/RBAC gaps found re-auditing the web layer (last dedicated pass was 2026-07-29; the file has grown substantially since — Task Graph, MCP, sandbox reaper, multi-agent conversations).

- **`/converse/stream`** never populated `AgentConfig.user_id`, so every approval raised inside a multi-agent conversation was recorded with `owner_user_id=None` — which the existing ownership filter treats as visible to any logged-in user via a normal `GET /approvals` poll, fully bypassing HITL for that path. Now threads the requesting user's id through, same as `/chat/stream`.
- **`/converse/interject`** and **`/converse/stop`** had no ownership check at all — any authenticated user could inject fake messages into, or kill, another user's live conversation by guessing/knowing its `session_id`. Now gated via a new in-memory `_conversation_owners` registry (multi-agent conversations have no `chat_sessions` row to check against).
- **`GET /approval/{approval_id}`** and **`GET /evidence/{event_id}`** had no `Request` parameter at all, hence no ownership check — despite sibling endpoints (`POST /approve`, `/chat-sessions/{id}/turns`) already enforcing it. `evidence_id` is a sequential autoincrement integer, making it trivially enumerable across the whole tenant.
- **`/skills/apply-merge`** and **`/skills/revert-merge`** were missing the `_require_role("admin")` gate their sibling `/skills/set-visibility` has, despite mutating the same shared skill corpus.
- A minor reliability fix: two concurrent `/converse/stream` calls sharing a `session_id` (e.g. two tabs) could let the one that finishes first tear down the still-running other's control object.

One finding — `GET /workspace/download` "bypassable" by omitting `session_id` — was investigated and left alone: the underlying default workspace is already a shared folder with no per-user isolation at the tool level (`file_read` et al.), so patching just this endpoint would be a false sense of security. Flagged as an architecture question for the owner, not fixed unilaterally.

11 new tests, 1107 passed (from 1096), ruff clean.

### Fixed — Audit lapisan `core/` (TODO.md § 13)

Three real bugs found auditing all 26 files of `core/` for the first time — read code + isolated reproduction before fixing, same methodology as the `security/`/`infra/` audits.

- **`AgentLoop.run()`**: uncaught `SandboxUnavailable` in the persistent-sandbox auto-resume path crashed every future turn of a session once Docker became unavailable, with no self-healing (the DB row stayed `paused` forever). Now wrapped in try/except, falling back to the ephemeral `code_run` path.
- **SSRF guard bypass via redirect**: `web_fetch`, `http_request`, and `SkillPack.import_url` validated the target host before the request but used `follow_redirects=True`, letting a 3xx response silently redirect to an internal host (cloud metadata, localhost, RFC1918) with no re-validation. Redirects are now followed manually with the guard re-checked on every hop, capped at 5.
- **Multi-agent deadlock**: `ConversationOrchestrator._run_agent_turn` only sent its queue sentinel on the success path — any exception from a sub-agent's turn left `run()` waiting on `queue.get()` forever, with the actual exception never retrieved or logged. The sentinel now sends from `finally`, and the exception propagates normally instead of hanging.

12 new tests plus 1 outdated mock fixed, 1096 passed (from 1084), ruff clean.

### Added — Sandbox: persistent lifecycle, opt-in per sesi (TODO.md § Prioritas 12 Fase 3)

Fase TERAKHIR dari proposal `IMPROVEMENT-Sandbox-Isolation-Parallelization.md`
— sengaja ditunda paling akhir karena satu-satunya yang melonggarkan trade-off
keamanan (owner disetujui EKSPLISIT via `AskUserQuestion`: bangun, opt-in per
sesi, tersedia untuk semua role dengan `code_run`). Semua 5 fase proposal kini
selesai diproses.

- Tool baru `sandbox_persist_enable` (`requires_approval=True` selalu,
  `_TRUST_MODE_EXEMPT`) — hidupkan container `docker run -d` + named Docker
  volume untuk `/work`, menggantikan mount temp-dir `:ro` sekali pakai. Sesi
  yang tak opt-in: `code_run` byte-identik jalur ephemeral lama. Diizinkan
  role `dev`/`qa`/`data` (yang sudah punya `code_run`).
- `tools/sandbox.py::DockerSandbox` — 6 method baru: `create_persistent`,
  `exec_persistent` (kode via stdin, bukan argv shell), `pause_persistent`/
  `resume_persistent`, `destroy_persistent` (fail-soft). Flag keamanan wajib
  (`--network none`, `--read-only`, non-root, `no-new-privileges`) tetap
  utuh — HANYA `/work` yang jadi writable+persisten.
- `core/sandbox_reaper.py::SandboxReaper` (baru) — bentuk sama
  `AutopilotScheduler`. Idle > `sandbox_persist_idle_ttl_sec` (600s) →
  pause; tak dipakai > `sandbox_persist_destroy_ttl_sec` (3600s) → destroy
  permanen (container + volume + baris DB).
- `AppConfig.sandbox_persist_max_containers` (default 5) — batas DoS baru
  yang model ephemeral lama tak punya.
- Tabel baru `session_sandbox_container`; `infra/sandbox_lifecycle.py`
  (ContextVar `CURRENT_PERSISTENT_SANDBOX` + `SessionSandboxContainerStore`),
  pola sama `infra/sandbox_image.py`.

35 test baru (`tests/test_sandbox_lifecycle.py`, `tests/test_sandbox_persist_tool.py`,
`tests/test_sandbox_reaper.py`, + argv/trust-mode di `test_tools.py`/
`test_trust_mode.py`). **1084 passed** (+35), ruff bersih, tanpa dependency baru.

### Added — Sandbox: runtime isolasi pluggable (TODO.md § Prioritas 12 Fase 5)

Dipilih owner secara eksplisit lebih dulu dari Fase 3 (sandbox lifecycle,
butuh persetujuan trade-off keamanan terpisah — dikerjakan belakangan,
lihat entri di atas) karena rendah-risiko (satu config knob).

- `AppConfig.sandbox_runtime: str = "runc"` (env `OPENCLAWN_SANDBOX_RUNTIME`)
  — `tools/sandbox.py::_base_docker_args` meneruskannya sebagai `--runtime
  <value>` ke `docker run` HANYA bila non-default (mis. `"runsc"` untuk
  gVisor). Default tak pernah menyentuh argv, perilaku lama tak berubah.
  Berlaku hanya untuk `run_python`/`run_shell`, bukan `build_project_image`.
- Firecracker/microVM tetap direkomendasikan dilewati — bukan flag Docker
  biasa, butuh stack orkestrasi terpisah jarang tersedia di VPS self-host.

2 test baru (`tests/test_tools.py`). **1049 passed** (+2), ruff bersih,
tanpa dependency baru.

### Added — Task Graph Fase 4: observability/replay (TODO.md § Prioritas 12)

Susulan Fase 1+2 (DAG + concurrency) — dipilih karena eksplisit rendah-risiko
(murni baca data yang sudah ada, tak menyentuh sandbox/keamanan). Fase 3
(sandbox lifecycle) tetap ditunda, butuh persetujuan trade-off keamanan
terpisah sebelum kode ditulis.

- `GET /tasks/{task_id}` — baris `task_graphs` + seluruh `task_nodes`-nya.
- `GET /tasks/{task_id}/timeline` — gabungan `routing_events`+
  `tool_invocations`+`approval_log` (filter `task_id`, diurut waktu), pola
  sama `GET /evidence/{event_id}`.
- Kepemilikan (`task_graphs.owner_user_id`) digerbangi SEJAK endpoint ini
  dibuat — pola sama `GET /chat-sessions/{id}/turns`.
- Tak ada migrasi/kolom baru — semua sudah tersedia dari Fase 1+2.

9 test baru (`tests/test_task_graph_web.py`, `tests/test_rbac_web.py`).
**1047 passed** (+9), ruff bersih, tanpa dependency baru.

### Added — Task Graph: DAG subtask dengan eksekusi paralel (TODO.md § Prioritas 12)

Dikerjakan atas arahan eksplisit owner setelah membaca proposal eksternal
("IMPROVEMENT-Sandbox-Isolation-Parallelization.md") yang mengusulkan
arsitektur ala Manus. Owner memilih HANYA Fase 1 (DAG model + orchestrator)
+ Fase 2 (concurrency engine + fault containment) untuk dikerjakan sekarang,
dengan submission EKSPLISIT (bukan auto-decompose LLM). Sandbox lifecycle,
observability/replay endpoint, dan runtime isolasi pluggable (gVisor/
Firecracker) sengaja ditunda — dicatat sebagai non-goal, bukan lupa.
Minimalisme CLAUDE.md §8 dilonggarkan untuk inisiatif ini atas arahan owner
eksplisit; ranking keamanan #1 CLAUDE.md TIDAK dilonggarkan.

- `core/task_graph.py` (baru) — model DAG murni: `TaskNode`/`TaskGraph`,
  validasi fail-closed (node_id duplikat, dependency tak dikenal, role tak
  dikenal, siklus via DFS 3-warna) sebelum satu subtask pun mulai.
- `core/task_executor.py` (baru) — `TaskGraphExecutor`, penjadwalan
  event-driven dibatasi `task_graph_max_concurrency`, fault containment
  struktural (try/except di titik eksekusi, bukan hanya agregasi) — satu
  node gagal permanen hanya memblokir `transitive_dependents()`-nya, node
  independen lain tetap jalan (graph `status="partial"`). Retry+backoff
  eksponensial per node (`task_graph_max_node_attempts`, sekaligus jadi
  circuit breaker-nya). Tiap subtask **WAJIB** `autopilot=True` — pelajaran
  langsung dari bug `scripts/run_evals.py`: tak ada listener SSE untuk
  subtask, jadi tool butuh-approval diantri sebagai proposal
  (`queue_proposal`), bukan menggantung.
- Tool baru `task_graph_submit` (`requires_approval=False`, izin
  `pm`/`dev`/`qa`/`data`) — agent memecah satu goal jadi subtask eksplisit
  dengan dependency; independen berjalan paralel, masing-masing `AgentLoop`
  terpisah dengan sesi sendiri (context hygiene).
- `task_id`/`node_id` di-thread opsional (pola sama `agent_identity`) lewat
  `AgentConfig` → `RoutingAuditor`/`ApprovalGate`/`ToolAudit`, kolom nullable
  baru di `routing_events`/`approval_log`/`tool_invocations`. Tabel baru
  `task_graphs`+`task_nodes`.

39 test baru (`tests/test_task_graph.py`, `tests/test_task_executor.py`,
`tests/test_task_graph_submit.py`, plus passthrough di test audit/security/
tools yang sudah ada). **1038 passed** (+39), ruff bersih, tanpa dependency
baru. Dua bug ditemukan lewat test yang gagal lebih dulu sebelum diperbaiki
(cek TODO.md § Prioritas 12 untuk detail).

### Fixed — Audit lapisan infra/: race condition pada bootstrap admin pertama (TODO.md § Prioritas 11)

`UserStore.upsert_on_login` menghitung "apakah tenant ini user pertama"
lewat `SELECT COUNT(*)` TERPISAH dari `INSERT` — jeda `await` di antaranya
memungkinkan dua login OIDC pertama yang BERSAMAAN (persis kondisi setup
awal instance baru) sama-sama membaca `COUNT=0` sebelum salah satunya
sungguh ter-INSERT, membuat KEDUANYA jadi admin. Reproduksi terisolasi
(`asyncio.gather` dua subject beda) mengonfirmasi bug ini sebelum diperbaiki.

Diperbaiki: `access_role` sekarang dihitung via subquery korelasi DI DALAM
satu statement `INSERT` — atomik terhadap SQLite writer lock, tak ada jeda
untuk request lain menyisip. 1 test regresi baru. **999 passed** (+1), ruff
bersih, tanpa dependency baru.

### Fixed — Audit lapisan security/: rate-limit bypass, IDOR di /answer, bypass skill scanner (TODO.md § Prioritas 10)

Babak audit baru atas internal modul `security/` (beda dari audit endpoint
`web/` sebelumnya). Semua temuan diverifikasi lewat reproduksi terisolasi —
tiap bug dikonfirmasi GAGAL lebih dulu terhadap kode lama sebelum diperbaiki.

- **`RateLimiter` tak efektif + bocor memori saat idle timeout aktif** — kunci
  rate-limit sebelumnya nilai cookie sesi MENTAH, yang berubah TIAP REQUEST
  saat `OPENCLAWN_IDLE_TIMEOUT_SEC` diisi (cookie di-refresh dengan `ts` baru
  tiap request valid). Reproduksi: 10 request dengan cookie berbeda-beda untuk
  user yang sama, `max_requests=3` → 10/10 lolos + 10 entry bocor permanen di
  `_hits`. Diperbaiki: key = `user_id` (stabil), bukan cookie. `remaining()`
  juga diperbaiki (defaultdict side-effect menambah entry hanya karena dibaca).
- **`POST /answer` — IDOR, tanpa cek kepemilikan sama sekali.** Satu-satunya
  endpoint session-scoped yang lolos dari audit kepemilikan sebelumnya (
  `QuestionGate` tak menyimpan `owner_user_id`, beda dari `ApprovalGate`).
  User mana pun bisa menjawab pertanyaan klarifikasi `ask_user` milik sesi
  user lain. Diperbaiki: cek kepemilikan via `chat_sessions.owner_user_id`.
- **`security/skill_scanner.py` — `open(path, mode="w")` (keyword) lolos
  deteksi sepenuhnya**, padahal bentuk posisional `open(path, "w")` yang
  IDENTIK terdeteksi. Diperbaiki: cek posisional dan keyword `mode=`.
- **OIDC callback — perbandingan `state` bukan constant-time**, tak konsisten
  dengan perbandingan token sejenis lain di codebase (sudah timing-safe).
  Diperbaiki ke `hmac.compare_digest` untuk konsistensi.

6 test regresi baru. **998 passed** (+6), ruff bersih, tanpa dependency baru.

### Added — Sandbox proyek besar/kompleks: image kustom per-proyek (TODO.md § Prioritas 8.3)

`code_run`/`shell_run` sebelumnya hanya punya `numpy`/`pandas` bawaan
(`Dockerfile.sandbox`) — proyek nyata yang butuh paket lain tak bisa jalan
sama sekali. Dari 3 opsi kandidat, **owner memilih opsi (a):** image sandbox
kustom PER-PROYEK dengan dependency di-*bake* saat `docker build`, network
HANYA terbuka di situ, TIDAK PERNAH saat `docker run` eksekusi kode
sungguhan — invarian inti §1 (network isolation = pertahanan utama) tetap
utuh.

- `infra/sandbox_image.py` (baru) — `CURRENT_SANDBOX_IMAGE`/
  `SessionSandboxImageStore`, pola sama `infra/workspace.py`: image proyek
  aktif per-sesi bertahan lintas turn & lintas restart server.
- `DockerSandbox.build_project_image()` (`tools/sandbox.py`) — image baru
  `FROM SANDBOX_IMAGE` dasar di build context terisolasi (hanya
  `requirements.txt` + `Dockerfile` ter-generate), `pip install`, cache via
  `docker image inspect` (hash konten sebagai tag) — skip rebuild tanpa
  network bila sudah pernah dibangun. Satu-satunya invocation Docker di
  modul ini yang sengaja tanpa `--network none`.
- Tool baru `build_sandbox_image` (`tools/sandbox_image.py`) —
  `requires_approval=True` non-negotiable (ditambahkan ke
  `_TRUST_MODE_EXEMPT` sekelas `code_run`). Validasi `requirements.txt`:
  tolak baris opsi pip (`-e`/`--index-url`/`-r`/dst) yang bisa mengalihkan
  sumber paket ke index tak tepercaya. Ditambahkan ke allow-list role
  `dev`/`qa`/`data`.
- `code_run`/`shell_run` otomatis memakai image proyek aktif
  (`effective_sandbox_image()`) tanpa perubahan lain — sesi yang tak pernah
  membangun tetap `SANDBOX_IMAGE` dasar.

25 test baru (`tests/test_sandbox_image.py`, `tests/test_trust_mode.py`).
**993 passed** (+25), ruff bersih, tanpa dependency baru. **Diverifikasi
dengan Docker nyata** (bukan cuma mock): base image dibangun, `termcolor`
diinstall via PyPI sungguhan, cache hit terbukti tanpa network (0.02s vs
0.4s), `code_run` terbukti memakai image proyek lalu kembali ke image dasar
saat context di-reset, dan baris `--index-url` berbahaya terbukti ditolak
sebelum sampai ke `docker build`.

### Added — Durable execution: approval yatim tetap terlihat & bisa dieksekusi lintas restart (TODO.md § Prioritas 8.1)

`ApprovalGate._pending` murni in-memory — begitu server restart, baris
`approval_log` yang masih `decision='pending'` tak punya `asyncio.Future`
lagi untuk di-resolve, jadi tak terlihat di `GET /approvals` & tak bisa
diputuskan lagi SELAMANYA walau barisnya tetap ada di DB. Gap ini
dikonfirmasi lewat kode sebelum implementasi (bukan asumsi).

**Keputusan desain (dipilih owner secara eksplisit):** orphan cleanup +
late-execute — approval yang tersangkut dibuat terlihat lagi dan tool-nya
BENAR-BENAR dijalankan mandiri saat user approve, BUKAN resume percakapan/
tool-loop penuh (turn asli tetap hilang lintas restart; user perlu tanya
ulang di chat untuk melanjutkan dari hasil eksekusi).

- `ApprovalGate.pending_list_with_orphans()` (`security/approval.py`) —
  `pending_list()` lama digabung baris `approval_log` `pending` tanpa
  Future in-memory ("yatim", `orphan: true`). Dipakai `GET /approvals`.
- `ApprovalGate.finalize_orphan(approval_id, decision)` — selesaikan
  approval yatim, menolak bila approval ternyata masih live.
  `_record_decision` sekaligus diperbaiki: hanya menulis entry
  `audit_chain` bila `UPDATE` benar-benar mengenai baris (`rowcount > 0`) —
  sebelumnya bisa menulis entry `approval.decided` palsu.
- `core/late_execute.py` (baru) — `execute_orphan_approval()` menjalankan
  tool dari approval yatim mandiri: role dari `chat_sessions`, `soul.toml`
  dimuat segar, allow-list role (`_soul_allows_tool`, diekstrak module-level
  dari `AgentLoop._tool_allowed`) & `PolicyEngine` **dievaluasi ulang**
  (bukan dipercaya dari keputusan lama — policy bisa berubah selama
  approval tersangkut), folder kerja sesi dipulihkan dari
  `SessionWorkspaceStore`, lalu `tool.execute()` sungguhan. Decision ditulis
  `"approved:late"` untuk membedakan dari approve lewat sesi live.
- `POST /approve` (`web/main.py`) — jatuh ke jalur baru saat approval tak
  live lagi, mengembalikan `executed`/`result` untuk eksekusi mandiri.

14 test baru (`tests/test_durable_approval.py`,
`tests/test_durable_approval_web.py`): visibilitas orphan, non-duplikasi
untuk approval live, fail-closed sesi/role/policy, eksekusi nyata menulis
file ke workspace sesi, endpoint end-to-end via `TestClient`. **968
passed** (+14), ruff bersih, tanpa dependency baru.

### Fixed — Root-caused the eval harness "no such table: memory_l1" anomaly (TODO.md § Prioritas 8.4)

Investigasi lanjutan atas anomali yang dicatat saat eval harness dibangun.
**Bukan bug di `core/agent_loop.py`/`memory/layers.py`** seperti diduga
semula — murni bug timeout di `scripts/run_evals.py` sendiri.

Dibuktikan lewat reproduksi bertahap: repro 1 kasus sederhana tak memicu
bug; repro dengan `tool_loop_detected` yang persis sama juga tak memicu;
baru reproduksi **dua kasus berurutan dalam satu proses** (persis alur
`_main()` sungguhan) berhasil memicu secara konsisten — mengarahkan ke
interaksi antar-kasus.

**Akar masalah:** `_run_one_case` menunggu background task `_post_turn`
HANYA 10 detik sebelum `db.close()` — tapi `_post_turn` sendiri memanggil
`_generate_session_title()` yang bisa memicu cascade fallback hingga 4
model × retry+backoff (>10 detik saat Ollama lambat). Timeout terlampaui →
kode lama menutup DB TANPA mengecek task selesai atau belum → `_post_turn`
kasus itu lanjut jalan DI BACKGROUND sementara KASUS BERIKUTNYA sudah
mulai → menabrak DB yang sudah tertutup, muncul sebagai `"no such table"`
(bukan `"Cannot operate on a closed database"` yang lebih jelas) karena
closure terjadi di tengah operasi yang sudah diantre di aiosqlite.

**Perbaikan:** timeout dinaikkan ke 60 detik + pengecekan eksplisit
`pending` setelahnya — bila masih ada, DB SENGAJA TIDAK ditutup (dibiarkan
bocor sampai proses keluar, jauh lebih aman daripada merusak task yang
masih jalan) dan operator diberi peringatan jelas. Diverifikasi dengan
reproduksi PERSIS SAMA yang tadinya gagal 2× berturut-turut — sekarang
bersih tanpa error di kedua kasus.

### Added — Eval harness: regression test kualitas jawaban agent (TODO.md § Prioritas 8.2)

Menjawab gap yang sebelumnya tak tertutup: `crystallizer.py` (I3) menilai
kualitas skill, `calibration_report`/`role_report` (I1) mengukur akurasi
routing — tapi tak ada cara sistematis menjawab "apakah perubahan
prompt/model/router menurunkan kualitas JAWABAN agent" (mirip promptfoo/evals).

- **`core/eval_harness.py`** (baru) — logika murni (`EvalCase`,
  `load_eval_cases`, `evaluate_rubric`), diuji lewat pytest TANPA LLM
  (konsisten CLAUDE.md §5). Skor via **rubrik deterministik**
  (`contains`/`not_contains`/`tool_called`/`tool_not_called`/`min_length`),
  BUKAN LLM-judge — menghindari non-determinisme & biaya tambahan untuk
  manfaat belum terbukti perlu.
- **`scripts/run_evals.py`** (baru) — jembatan ke `AgentLoop` SUNGGUHAN
  (butuh Ollama nyala), di luar suite pytest, pola sama `seed_routing.py`.
  `AgentConfig(autopilot=True)` supaya tool butuh-approval diantri sebagai
  proposal (bukan menunggu manusia yang tak ada), tapi `Turn.tool_calls`
  tetap mencatat NIAT model — rubrik mengukur pilihan, bukan hasil eksekusi.
- **`evals/dev/basic.yaml`** — 2 kasus contoh membuktikan mekanisme.

**Dijalankan sungguhan terhadap Ollama lokal**, bukan diasumsikan bekerja —
menemukan & memperbaiki dua bug nyata di skrip: (1) `_post_turn` adalah
background task fire-and-forget yang masih jalan setelah generator `run()`
habis, DB berumur-pendek skrip menutup diri terlalu cepat dan menabraknya
("Cannot operate on a closed database") — diperbaiki dengan menunggu task
baru sebelum `db.close()`; (2) `config=` custom lupa diteruskan ke
`AgentLoop`, diam-diam jatuh ke `CONFIG` global. Run nyata juga menyingkap
(tapi TIDAK memperbaiki — di luar scope, dicatat TODO.md §8.4) anomali
`_post_turn` di kondisi tertentu — bukti bahwa harness ini menangkap kelas
bug yang tak terlihat dari test dengan LLM di-mock, persis tujuannya dibangun.

Tanpa dependency baru (`pyyaml` sudah ada sejak Prioritas 3). 22 test baru
(`tests/test_eval_harness.py`). Diverifikasi via Docker (`python:3.12-slim`
+ `uv sync --frozen`, sama CI): **954 passed**, ruff bersih.

### Added — Sinyal koreksi & human feedback ikut dirantai (TODO.md § Prioritas 9.1 follow-up (a))

Merevisi keputusan awal saat audit chain dibangun ("`had_correction`/
`human_feedback` tak dirantai — itu sinyal kalibrasi, bukan bukti tindakan
agent"). Ditinjau ulang: keduanya BUKAN cuma umpan balik kalibrasi router —
mereka bukti bahwa satu tindakan agent ternyata bermasalah menurut user,
relevan-langsung untuk traceability EU AI Act Article 12. Tanpa dirantai,
siapa pun dengan akses tulis DB bisa diam-diam menghapus jejak bahwa user
pernah mengoreksi jawaban atau memberi rating buruk — persis kelas
manipulasi yang seharusnya ditutup fitur ini, bukan dikecualikan darinya.

- **Dua entry type baru:** `routing.corrected` (`RoutingAuditor.check_correction`)
  dan `routing.human_feedback` (`RoutingAuditor.set_human_feedback`).
- `check_correction()` di-refactor dari UPDATE-via-subquery jadi SELECT-id-dulu
  → UPDATE-by-id, supaya `ref_id` yang benar tersedia untuk `chain.append()`
  DAN entry rantai hanya ditulis bila benar-benar ADA event sebelumnya untuk
  sesi itu (turn pertama dengan kata "salah" di dalamnya tidak menulis entry
  palsu yang menunjuk event yang tak pernah ada). **Kontrak return value
  fungsi ini tidak berubah** — masih murni berdasar sinyal di teks pesan,
  dipakai `SkillFeedback.resolve_previous` apa adanya.
- `set_human_feedback()` menulis entry rantai hanya bila rating valid **dan**
  `event_id` benar-benar ter-update (`cursor.rowcount > 0`).
- Diverifikasi manual end-to-end: skenario "user mengoreksi jawaban →
  penyerang mencoba menghapus jejak koreksi itu" — percobaan `DELETE FROM
  audit_chain WHERE entry_type='routing.corrected'` ditolak GANDA oleh
  append-only design DAN trigger retensi 180 hari (follow-up sebelumnya).

Tanpa dependency baru. 6 test baru (`tests/test_audit.py`), 0 regresi.
Diverifikasi via Docker (`python:3.12-slim` + `uv sync --frozen`, sama CI):
**932 passed**, ruff bersih.

### Added — Retensi minimum 180 hari, ditegakkan trigger DB (TODO.md § Prioritas 9.1 follow-up)

Audit: proyek ini tidak punya mekanisme pruning apa pun untuk `routing_events`/
`approval_log`/`audit_chain` — jadi syarat retensi minimum EU AI Act Article 12
terpenuhi trivial hari ini. Gapnya bukan pelanggaran yang terjadi sekarang,
melainkan tidak adanya pagar yang mencegah kode masa depan (skrip pruning
untuk alasan ruang disk, mis.) melanggarnya tanpa disadari.

- **`infra/retention.py`** (baru) — `MIN_RETENTION_DAYS = 180`, satu sumber
  kebenaran untuk dokumentasi & test.
- **Tiga trigger SQLite** (`trg_retention_routing_events`,
  `trg_retention_approval_log`, `trg_retention_audit_chain`) di
  `migrations/001_initial.sql` — `BEFORE DELETE ... WHEN (umur < 180 hari)
  RAISE(ABORT, ...)`. Penegakan SUNGGUHAN di level database, bukan konvensi
  "panggil fungsi ini dulu" yang bisa dilupakan — tak bisa dilewati jalur kode
  mana pun, termasuk raw SQL. Diverifikasi langsung (bukan diasumsikan):
  `RAISE(ABORT)` menembus `aiosqlite` sebagai `sqlite3.IntegrityError`; batch
  `DELETE` yang mengenai baris tua+muda sekaligus di-**rollback seluruhnya**
  (fail-closed) — baris tua yang sebenarnya boleh dihapus pun ikut bertahan.
- **Efek samping berharga:** untuk data < 180 hari, trigger ini membuat
  serangan truncation/rewrite-lewat-delete terhadap `audit_chain` (batas
  jaminan yang didokumentasikan saat fitur itu dibangun) **mustahil secara
  struktural**, bukan cuma terdeteksi anchoring — anchoring tetap relevan
  untuk data ≥ 180 hari atau manipulasi lewat jalur non-SQL.
- **`scripts/seed_routing.py` disesuaikan** — data sintetis sekarang
  di-backdate `MIN_RETENTION_DAYS + 5` hari supaya `--clear` tetap berfungsi
  tanpa perlu pengecualian khusus di trigger (trigger tetap berlaku SAMA
  untuk semua baris, termasuk data uji).
- **Batas yang sengaja belum diselesaikan:** tegangan dengan permintaan
  penghapusan GDPR (PII yang mungkin ikut tersimpan di `query_text`/
  `tool_input`) — butuh desain redaksi konten, kelas masalah berbeda, di
  luar scope perubahan ini.

Tanpa dependency baru. 9 test baru (`tests/test_retention.py`) + 5 test lama
(`test_audit_chain.py`, `test_audit_anchor.py`) disesuaikan — trigger ini
memblokir DELETE yang sebelumnya dipakai test-test itu untuk mensimulasikan
tampering pada data segar, jadi entry yang di-DELETE dalam skenario uji kini
sengaja dibuat tua (`_append_backdated`) agar tetap bisa menguji skenario
yang sama.

### Added — Audit chain anchoring (TODO.md § Prioritas 9.1 follow-up)

Menutup gap yang didokumentasikan jujur sendiri saat audit chain dibangun:
`AuditChain.verify()` mendeteksi isi yang diubah dan entry yang dihapus/
disisipkan/ditukar urutan, TAPI tidak mendeteksi truncation (entry TERAKHIR
dihapus) atau penulisan-ulang SELURUH rantai dengan hash konsisten — dua
serangan itu menghasilkan rantai yang secara internal tetap valid.

- **`core/audit_anchor.py`** (baru) — `write_anchor()` menyimpan snapshot
  `(id, record_hash)` rantai ke file JSON Lines TERPISAH dari database secara
  berkala, idempoten (tanpa aktivitas baru → tidak menulis duplikat).
  `verify_against_anchors()` mengecek tiap titik yang pernah di-anchor masih
  ada di tabel dengan hash yang SAMA PERSIS — truncation membuatnya hilang,
  rewrite penuh membuatnya hilang atau berubah (SQLite menggunakan kembali id
  terkecil kosong setelah tabel dikosongkan, jadi id yang sama bisa muncul
  lagi dengan hash berbeda; tetap tertangkap perbandingan hash sederhana).
- **`scripts/anchor_audit_chain.py`** (baru) — CLI untuk cron/systemd timer,
  pola sama `scripts/backup_db.py`. `--verify` keluar dengan exit code 1 bila
  ada anchor yang tak cocok, untuk alerting otomatis.
- **`GET /audit/verify`** diperluas dengan field `anchors`; **`POST /audit/anchor`**
  (baru) untuk trigger manual dari Web UI. Keduanya admin-only.
- **Batas jaminan didokumentasikan jujur, sama disiplin dengan audit chain
  itu sendiri:** file anchor lokal (default `data/audit_anchors.jsonl`) BARU
  jadi anchor yang independen dari mesin yang dijaga setelah disalin off-host
  secara berkala — penyerang dengan akses tulis filesystem penuh tetap bisa
  mengubah keduanya. Kebijakan "disalin ke mana" tetap di luar scope kode,
  sama seperti `backup_db.py` tak mengatur ke mana backup disalin.

Tanpa dependency baru. 22 test baru (`tests/test_audit_anchor.py`,
`tests/test_audit_anchor_web.py`, 2 penambahan `tests/test_rbac_web.py`) —
termasuk dua test yang secara eksplisit mereproduksi skenario truncation dan
rewrite penuh yang TIDAK tertangkap `verify()` sendirian, membuktikan
anchoring benar-benar menutupnya.

### Added — Non-Human Identity: identitas agent sebagai first-class citizen (TODO.md § Prioritas 9.2)

Melengkapi audit chain di atas: hash chaining membuktikan LOG tak diubah;
fitur ini menjawab log itu **tentang siapa**. Sebelumnya OpenCLAWN membedakan
"agent vs manusia" (`actor_is_agent`, selalu `1`) dan "user mana yang
memicu" (`owner_user_id`) — tapi bukan "agent dengan KONFIGURASI mana",
padahal `soul.toml` satu role bisa berubah kapan saja (tool allow-list,
`[policy]`, system prompt) tanpa jejak di audit trail.

- **`core/agent_identity.py`** (baru) — `agent_identity(role, soul)` menghasilkan
  identitas stabil `"{role}@{hash12}"` dari SHA-256 seluruh `soul.toml` efektif
  (canonical JSON, `sort_keys`) — bukan subset field pilihan tangan, supaya
  field baru yang ditambahkan ke `soul.toml` di masa depan otomatis tercermin.
  Config sama → identitas sama, lintas sesi/restart; config berubah (tool
  dicabut/ditambah, policy diedit) → identitas baru otomatis, tanpa tabel
  versioning terpisah.
- Dihitung sekali di `AgentLoop.__init__` (setelah `soul.toml` di-cache) dan
  diteruskan ke `RoutingAuditor.log_decision()` serta
  `ApprovalGate.request()`/`auto_approve()` — kolom `agent_identity` baru di
  `routing_events` dan `approval_log`, DAN ikut ke payload `audit_chain`
  (`routing.decision`, `approval.requested`, `approval.auto`) sehingga
  identitas juga terlindungi hash chaining, bukan cuma kolom DB biasa.
- **`RoutingAuditor.identity_report()`** + **`GET /metrics/identities`** —
  daftar `(role, agent_identity)` yang pernah aktif dengan rentang waktu.
  Satu `role` dengan lebih dari satu `agent_identity` = `soul.toml` role itu
  pernah berubah, terlihat langsung dari data tanpa tabel versioning.

Tanpa dependency baru (`hashlib` stdlib). 21 test baru
(`tests/test_agent_identity.py`, penambahan `tests/test_audit.py` dan
`tests/test_security.py`) — termasuk simulasi nyata role yang sama dengan
tool allow-list dicabut, memverifikasi dua identitas berbeda muncul di
`identity_report()`.

### Added — Tamper-evident audit trail (TODO.md § Prioritas 9.1)

Rantai hash **append-only** (`core/audit_chain.py`, tabel `audit_chain`) atas
titik keputusan agent dan checkpoint manusia. Menjawab EU AI Act Article 12
yang menjadi *enforceable* 2 Agustus 2026, sekaligus menjadikan pilar README
**"Immutable Audit Evidence"** klaim yang benar-benar didukung implementasi —
sebelum ini `routing_events`/`approval_log` hanyalah baris SQLite biasa yang
bisa diubah atau dihapus tanpa meninggalkan jejak.

- **Tabel terpisah, bukan kolom hash di tabel yang ada** — `routing_events`
  dimutasi berkali-kali setelah INSERT (`finalize`, `check_correction` di turn
  berikutnya, `set_human_feedback`), jadi hash in-place akan invalid tiap
  mutasi dan rantai tak akan pernah verify. Append-only menghindarinya, dan
  membuat urutan "diputuskan → diselesaikan → dikoreksi" terlihat sebagai
  sejarah yang bisa diaudit, bukan satu baris yang ditimpa.
- **Penulisan atomik** — fungsi SQLite kustom `SHA256` didaftarkan
  `DatabaseManager` (pola sama `POWER()` untuk skill decay) sehingga baca
  `prev_hash` + hitung hash + INSERT terjadi dalam SATU statement. Tanpa ini,
  dua turn bersamaan bisa membaca head yang sama lalu menulis rantai bercabang
  — yang akan tampak sebagai "rantai rusak" padahal tak ada manipulasi.
- **Titik yang dirantai:** `routing.decision` (sebelum LLM dipanggil),
  `routing.finalized` (hasil turn), `approval.requested`, `approval.decided`,
  dan `approval.auto` — yang terakhir dirantai justru KARENA trust mode
  melewati klik manusia; "aksi butuh-approval mana yang jalan tanpa
  persetujuan eksplisit" adalah pertanyaan pertama auditor.
- **`GET /audit/verify`** (admin-only) — `{ok, checked, broken_at, reason, head}`.
  `broken_at` menunjuk entry pertama yang bermasalah, jadi operator tahu sejak
  kapan riwayat tak bisa dipercaya, bukan cuma "rusak/tidak".
- **Batas jaminan didokumentasikan jujur dan dikunci test:** hash chain membuat
  perubahan retroaktif *terdeteksi*, bukan *mustahil*. Penghapusan entry
  terakhir dan penulisan-ulang seluruh rantai TIDAK tertangkap `verify()` —
  hanya oleh anchoring (menyalin `head` ke luar sistem secara berkala, itu
  sebabnya endpoint mengembalikannya). Dua test sengaja mengunci keterbatasan
  ini agar tak berubah jadi klaim "immutable" yang berlebihan.

Tanpa dependency baru (`hashlib` stdlib). 13 test baru
(`tests/test_audit_chain.py`) menguji setiap bentuk manipulasi realistis —
ubah isi, hapus di tengah, sisipkan, tukar urutan, tabrakan delimiter —
dengan menulis langsung ke DB di belakang punggung `AuditChain`, meniru
penyerang berakses file DB alih-alih lewat API.

### Added — Estimasi penghematan biaya hybrid routing (TODO.md § Prioritas 9.4)

**Temuan yang mengubah pendekatan:** rencana awal ("agregasi `cost_usd` yang
sudah tersimpan") ternyata tak bisa dieksekusi apa adanya — `cost_per_1k` di
`SmartRouter.MODELS` dan `RouterConfigStore.get_map()` SENGAJA selalu `0.0`
("cost nyata tak dipetakan; jangan tebak", keputusan lama untuk keputusan
routing live), sehingga `routing_events.cost_usd` SELALU nol untuk setiap
baris — tak ada data biaya nyata untuk diagregasi.

- **`core/cost_pricing.py`** (baru) — tabel harga publik bertanggal-verifikasi
  untuk model yang aktif dipakai (Ollama gratis; Gemini Flash/Pro; Claude
  Haiku/Sonnet), dengan `estimate_cost_usd()` yang mengembalikan `None`
  (bukan `0.0`) untuk model tak dikenal — konsisten prinsip "jangan tebak"
  yang sama, diterapkan ke pelaporan retrospektif, bukan keputusan live.
- **`RoutingAuditor.cost_savings_report()`** — menghitung ULANG biaya dari
  `model_chosen` + token aktual (bukan kolom `cost_usd`), dibandingkan
  counterfactual "seandainya semua dikirim ke tier CRITICAL default"
  (`SmartRouter.MODELS`, tak terpengaruh override `/router` — baseline
  stabil). Baris dengan model tak dikenal dikeluarkan dari agregat
  (`turns_unpriced`), bukan dianggap gratis.
- **`GET /metrics/cost-savings`** (JSON) + kartu ringkasan di `/metrics` —
  keduanya SELALU menandai hasil `is_estimate: true` dan menyertakan tanggal
  verifikasi harga serta disclaimer eksplisit (tak memperhitungkan prompt
  caching/batch discount/kontrak kustom) — keputusan desain yang sama
  persis dengan batas-jaminan hash chain di atas: jangan klaim lebih dari
  yang bisa dibuktikan.

Tanpa dependency baru. 18 test baru (`tests/test_cost_pricing.py`,
penambahan `tests/test_audit.py`, `tests/test_cost_savings_web.py`) —
termasuk satu regresi kunci yang mengunci bahwa report TIDAK BOLEH kembali
membaca kolom `cost_usd` yang selalu nol itu.

## [0.12.0] — 2026-08-02

Rilis terbesar sejauh ini: dua inisiatif governance/multi-tenant penuh
(Policy Engine, Event-Driven Runtime, Multi-Tenant & Enterprise RBAC),
ekosistem (Prometheus, skill marketplace, integrasi OpenConnector), DAN
audit production-readiness menyeluruh yang menemukan & menutup beberapa gap
keamanan nyata — termasuk satu yang melumpuhkan gate human-approval untuk
user lain. Semua backward-compatible. Dua dependency baru disetujui owner
eksplisit (`cryptography`, `regex` — lihat CLAUDE.md §7).

### Security — Audit production-readiness (temuan & perbaikan)

Audit menyeluruh atas seluruh codebase (security/sandbox, reliability LLM,
4 inovasi inti, ops/deployment, lapisan web/, memory/roles/tools) menemukan
dan menutup gap berikut — beberapa di antaranya bug nyata di produksi saat
ini, bukan hipotesis:

- **Approval hijack + chat history lintas-user (paling serius).** Sesi chat
  dan approval pending sebelumnya sama sekali tak punya kepemilikan
  per-user, hanya per-tenant — user manapun yang login (termasuk role
  rendah) bisa baca/hapus riwayat chat user lain, dan lebih parah lagi bisa
  melihat serta approve/reject aksi berbahaya (`code_run`, dst.) milik user
  lain, melumpuhkan gate human-approval sepenuhnya. Kolom `owner_user_id`
  baru di `chat_sessions` & `approval_log`, digerbangi di semua endpoint
  terkait; admin tetap punya oversight penuh.
- **Stored XSS** di preview parameter tool pada status chat (path/command/
  code tool, atau nama tool dari server MCP eksternal yang tak tepercaya)
  — escape universal.
- **5 endpoint system-config tanpa RBAC gate** (kalibrasi router, visibility
  skill, autopilot) — ditambahkan `_require_role`, konsisten endpoint
  sejenis yang sudah tergerbangi.
- **`memory_search` cross-role data leak** — tool tanpa approval yang bisa
  baca memori/skill privat role lain, melanggar isolasi visibility skill
  marketplace. Sekarang difilter per-role via konteks sistem, fail-closed
  tanpa role.
- **Evaluator gating crystallizer (Inovasi 3) drift** dari roster router —
  solusi tier tertinggi (Gemini) bisa dievaluasi model yang plausibel lebih
  lemah tanpa disadari. Diperbaiki + fail-safe ke `draft` untuk model tak
  dikenal di masa depan.
- **Retry LLM yang diam-diam tak pernah jalan** — `@retry` tenacity di
  async generator streaming tak pernah benar-benar retry; ditulis ulang
  manual, hanya retry sebelum chunk pertama terkirim (hindari duplikasi
  output ke browser).
- **`mcp_servers.env` plaintext di DB** — sekarang dienkripsi-at-rest
  (Fernet, dependency `cryptography` baru), baris lama tetap terbaca.
- **Log secret-scrubbing tidak rekursif** — field bersarang (mis. header
  `Authorization` di dalam dict) sebelumnya lolos sensor sama sekali.
- **Formula injection XLSX** (`doc_write`) dari konten LLM/web tak
  dipercaya — escape standar OWASP.
- **Resource exhaustion**: `web_fetch`/`http_request`/`file_read`/
  `read_many` membaca seluruh body/file ke memori sebelum dipotong ke
  batas — sekarang streaming/bounded-read, tanpa dependency baru.
- **ReDoS di `GrepTool`** — regex dari LLM tanpa timeout bisa macetkan
  proses. Dependency `regex` baru (drop-in `re` dengan `timeout=` native),
  diverifikasi langsung bahwa timeout genuinely menginterupsi pattern
  catastrophic-backtracking yang sebelumnya hang >30 detik.
- **Cookie sesi/CSRF/OIDC tanpa flag `Secure`** — sekarang kondisional
  berdasar `X-Forwarded-Proto` (Caddy, satu-satunya topologi produksi yang
  direkomendasikan, sudah set header ini secara default).
- **`Dockerfile.role` berjalan sebagai root** — satu-satunya image tanpa
  non-root user. Entrypoint baru (`docker-entrypoint.sh`) chown lalu drop
  privilege via `setpriv` (bukan `USER` statis — bind-mount `./data` yang
  auto-dibuat Docker biasanya root:root). Diverifikasi Linux VM sungguhan:
  tulis berhasil sebagai uid 1000, graceful shutdown SIGTERM 0.36 detik.
- Perbaikan pendukung: `httpx.AsyncClient` pooled (bukan baru tiap call),
  3 dimensi router multibahasa yang tak pernah tersimpan ke audit trail,
  `.dockerignore` baru, resource limit `docker-compose.yml`, 7 env var
  terdokumentasi di `.env.example`.

`db_query`'s kurangnya pembatasan tabel dievaluasi tapi sengaja DIBIARKAN
(keputusan owner eksplisit) — `requires_approval=True` yang sudah ada
dianggap memadai sebagai primary defense; allowlist regex yang bisa
di-bypass dinilai lebih berbahaya (rasa aman palsu) daripada tanpa
allowlist sama sekali.

### Added — Multi-Tenant & Enterprise Identity (TODO Prioritas 5)

- **`tenant_id`** di 6 tabel via migrasi otomatis; `ChatSessionStore` &
  `SkillDecayManager` wired penuh sebagai bukti konsep (tabel lain dapat
  kolomnya, query belum difilter — scope terdokumentasi, follow-up).
- **OAuth2/OIDC login** (`security/oidc.py`) sebagai mode auth TAMBAHAN di
  samping shared-secret, bukan pengganti — discovery document + JWKS
  verification via `authlib`/`joserfc`.
- **Multi-user RBAC sungguhan** (tabel `users`, role admin/member/viewer) —
  melampaui "single-user internal" yang sebelumnya jadi asumsi dasar
  (revisi eksplisit CLAUDE.md §7). Endpoint config sistem digerbangi
  admin-only; chat & halaman read-only tetap terbuka semua role.
- Dokumentasi jalur migrasi SQLite→PostgreSQL (`docs/postgres-migration.md`)
  — opsi, bukan migrasi yang didorong.

### Added — Policy Engine + clawn.yaml (TODO Prioritas 3)

- **`security/policy_engine.py`**: lapisan kondisi TAMBAHAN di atas
  allow-list statis & `requires_approval` statis (bukan pengganti) —
  `deny_if`/`approval_required_if` per-tool via TOML nested dict (bukan
  DSL/`eval()`), dievaluasi di dua titik defense-in-depth. Trust mode tidak
  bisa bypass approval yang dipaksa policy.
- **`clawn.yaml`** (`infra/manifest.py`): manifest deklaratif tim/role di
  atas `soul.toml` — idempoten, opt-in per-role, fail-closed.

### Added — Event-Driven Runtime (TODO Prioritas 4)

- **`core/event_bus.py`**: pub/sub in-process murni asyncio, tanpa broker
  eksternal. `core/conversation.py` refactor penuh jadi producer/consumer
  granular per event (token/thinking/status/usage) — API publik
  `ConversationOrchestrator.run()` dijaga identik, streaming real-time
  tetap utuh. Tabel `agent_events` baru untuk audit trail level tinggi.

### Added — Governance & Audit Trail (TODO Prioritas 2)

- **Evidence-Based Response** (`GET /evidence/{event_id}`): snapshot
  policy/skill/guardrail per turn.
- **Human Approval Pipeline** sebagai node query-able
  (`GET /approval/{approval_id}`) — `approval_id` kolom sendiri, bukan lagi
  tersirat di kolom `decision`.
- **Runtime Evaluation Engine**: KPI per-role (`role_report`), rating
  eksplisit user (`POST /feedback/{event_id}`).
- Format audit log standar pasar: kolom `user_id` + `actor_is_agent`
  eksplisit di `routing_events`/`tool_invocations`.

### Added — Ecosystem & Ops (TODO Prioritas 6)

- **`GET /metrics/prometheus`**: 8 metric family, hand-written exposition
  format.
- **Cross-role skill marketplace**: visibility `private`/`shared`/
  `inherited` pada skill, `POST /skills/set-visibility`.
- **Integrasi OpenConnector** (opsional, third-party Apache-2.0): gateway
  1000+ provider SaaS lewat MCP standar, dijalankan sebagai container Docker
  independen, akses granular per role (`security` dikecualikan by design).

### Fixed

- Agent Gemini berhalusinasi telah membuat file (mis. PDF) padahal tidak
  pernah memanggil tool — `_gemini()` sebelumnya tak pernah meneruskan
  parameter `tools` ke API Gemini sejak awal.
- SQLite backup/restore (`infra/backup.py`, Online Backup API) + session
  idle timeout opsional.

### Docs

README direposisikan sebagai "Agent Control Plane" dengan riset pasar 2026
tervalidasi (governance gap, perbandingan LangChain/CrewAI/AutoGen);
diagram Mermaid disinkronkan ulang terhadap kode aktual.

### Tests

850+ test hijau (dari 636 di v0.11.0) — setiap perbaikan security di atas
disertai test regresi baru; suite lengkap diverifikasi via Docker
`python:3.12-slim` + `uv sync --frozen` (setara CI) sepanjang rilis ini,
bukan cuma statis, karena environment dev lokal tak punya Python 3.12.

## [0.11.0] — 2026-07-02

Rilis otonomi & riwayat chat: agent butuh lebih sedikit approval untuk aksi
yang sudah aman lewat sandbox, bisa pindah folder lewat percakapan, dan chat
tidak lagi reset saat reload. Ditambah dua bug fix dari laporan pengguna
langsung. Semua backward-compatible, tanpa dependency baru.

### Added — Trust mode & shell_run tanpa approval
`shell_run` tak lagi `requires_approval` — Docker sandbox (`--network none`,
`--read-only`, non-root) sudah jadi pertahanan nyata; approval di sini cuma
gesekan. `code_run` TETAP selalu approval (CLAUDE.md §1, tidak bisa ditawar).
- **`tools/shell.py`** — `requires_approval = False`.
- **`core/agent_loop.py`** — `AgentConfig.trust_mode` (toggle per-sesi, tidak
  persist antar reload) + `_TRUST_MODE_EXEMPT = frozenset({"code_run"})`
  dicek di DUA titik (emit status UI & eksekusi) — defense-in-depth agar bug
  di satu titik saja tak membuka celah `code_run` lolos tanpa approval.
- **`security/approval.py`** — `auto_approve()` untuk jalur trust mode.
- **Web UI** — toggle "Trust mode" di mode-bar, badge "trusted" di kartu tool.

### Added — Pindah folder kerja lewat chat (persist sepanjang sesi)
Sebelumnya folder kerja per-sesi hanya bisa diubah lewat field UI (v0.10.0).
Kini agent bisa pindah folder saat diminta di tengah percakapan, dan
perubahan itu bertahan untuk sisa sesi — bukan cuma giliran saat itu.
- **`tools/workspace_tool.py`** (`SetWorkdirTool`, baru) + **`infra/workspace.py`**
  (`SessionWorkspaceStore`) + tabel **`session_workspace`** (baru).
- **`core/agent_loop.py`** — `run()` memuat override tersimpan dari DB saat
  `workspace_override` kosong, bukan hanya dari parameter per-request.
- Ditambahkan ke `allowed` tools semua role + instruksi soul.toml.

### Added — Riwayat chat: sidebar, sesi baru, lanjutkan, hapus
Sebelumnya `session_id` di-generate ulang tiap render halaman → chat selalu
"reset". Kini sesi bertahan lintas reload dan bisa dikelola dari UI.
- **`infra/chat_sessions.py`** (`ChatSessionStore`, baru) + tabel
  **`chat_sessions`** (baru). Judul dibuat LLM ringan dari 20 kata awal + 10
  kata akhir pesan pertama (bukan potongan mentah — hemat token untuk pesan
  panjang, tetap deskriptif untuk pesan tak terstruktur).
- **`web/main.py`** — `GET /chat-sessions` (list + grouping gabungan
  waktu×role — backend kembalikan key stabil `today`/`7d`/dst., label di
  frontend i18n, §1.5 no hardcoded locale), `GET /chat-sessions/{id}/turns`
  (resume), `DELETE /chat-sessions/{id}` (soft-delete `chat_sessions`,
  hard-delete `session_turns`/`session_workspace`-nya).
- **Web UI** — sidebar riwayat, tombol sesi baru, klik untuk lanjutkan,
  hapus dengan konfirmasi. `localStorage` hanya menyimpan `session_id` aktif
  (bukan konten chat — §6 tetap tidak ada state browser untuk data).

### Added — QA bisa menyimpan test case sebagai Word/Excel/PDF
- **`roles/qa/soul.toml`** — tambah `doc_write`/`pdf_write` ke `allowed`
  + instruksi format→tool (sudah ada pola sama di PM/Dev).

### Fixed — Error "No answer" saat generate contoh PRD (role PM)
Direproduksi live: `gemma4:e4b` merencanakan tool call yang BENAR di dalam
`<think>` ("Action Plan: ... Use `file_write`...") tapi stream Ollama
berhenti *natural* (`done: true`) sebelum pernah keluar ke aksi nyata —
BUKAN soal `max_tokens` (token keluar jauh di bawah cap lama maupun baru).
- **`roles/pm/soul.toml`** — PRD/dokumen kini menembus tier `COMPLEX` (cloud)
  lewat kombinasi `upgrade_keywords` + `multistep_keywords`, bukan berhenti
  di tier lokal yang reasoning-heavy.
- **`infra/config.py`** — `llm_max_tokens_default` (4096) /
  `llm_max_tokens_with_tools` (8192, naik dari default umum) sebagai
  perbaikan pendukung; terbukti lewat reproduksi TIDAK cukup sendirian.

### Fixed — Indikator "sedang berpikir" selalu di paling atas chat
`#status-line` sebelumnya nested di dalam `#chat-box` (flex-column tanpa
scroll sendiri) sehingga `position: sticky` tak punya containing block yang
benar terhadap scrolling ancestor (`.chat-scroll`).
- **`web/templates/index.html`** / **`web/static/css/chat.css`** —
  `#status-line` dipindah jadi sibling langsung `#chat-box` di dalam
  `.chat-scroll`.

### Tests
`test_trust_mode.py`, `test_set_workdir.py`, `test_chat_sessions.py` (baru)
+ regresi routing PM (`test_pm_prd_request_routes_to_cloud_not_local_reasoning_model`,
`test_pm_unrelated_query_still_stays_local`) — total 622 test hijau.

## [0.10.0] — 2026-07-02

Rilis UX & memori: perbaikan alur chat yang membuat agent terasa "lupa" dan
"macet". Semua backward-compatible, tanpa dependency baru.

### Added — Working directory adaptif per-sesi (ala Claude Code/OpenClaw)
Folder kerja bisa dipilih per-sesi dari UI, bukan hanya `OPENCLAWN_WORKSPACE` global.
- **`infra/workspace.py`** — `CURRENT_WORKSPACE_ROOT` ContextVar + `effective_workspace_root`
  / `resolve_in_current_workspace` (tanpa mengubah signature `Tool.execute`).
- **`tools/{file_ops,document,search,shell,git}.py`** — hormati `workspace_override` per-sesi.
- **`web/main.py`** — `_validate_workdir` (fail-closed) + `GET /workdir/check` (validasi live).
- **Web UI** — field workdir di mode-bar dengan umpan balik valid/invalid saat mengetik.

### Added — Riwayat percakapan per-sesi (agent ingat konteks)
Sebelumnya `AgentLoop` dibuat baru tiap request → `self.history` kosong, sehingga
"Mana file-nya?" tak punya rujukan walau di sesi yang sama.
- **`session_turns`** (tabel baru) + `MemoryManager.load_turns`/`append_turn`.
- **`core/agent_loop.py`** — muat transkrip sesi di awal `run()`, persist di finalize;
  `AgentConfig.persist_history` (single-agent True, multi-agent False).
- **`infra/config.py`** — `session_history_turns` (default 20).

### Added — Heartbeat SSE (hentikan "Server not responding" palsu)
- **`web/main.py`** — `_with_heartbeat` kirim komentar `: ping` tiap 10 dtk selama agent
  diam; koneksi tak pernah putus (tak perlu reconnect). Watchdog frontend dinaikkan ke
  25 dtk & di-reword jadi "masih bekerja".

### Fixed — Agent menulis file berulang untuk task simpel
Model lokal (Gemma/DeepSeek) memanggil `file_write` berulang karena giliran assistant
yang MEMANGGIL tool tak pernah ditulis balik ke `messages`.
- **`core/agent_loop.py`** — writeback giliran `assistant`+`tool` ke messages,
  `_format_tool_result` (teks sukses eksplisit), deteksi loop tulis-path-sama.

### Fixed — Form approval chat tak bisa disetujui
Dulu tak ada tombol; semua tool butuh-approval timeout diam-diam.
- **`security/approval.py`** — `request(..., approval_id=None)` agar `AgentLoop` bisa
  pre-generate ID & emit ke UI sebelum blocking → kartu Approve/Reject dengan preview
  parameter (path/command) & aksen "menunggu".

### Fixed — Model hanya mencetak kode, tak membuat file
- **`roles/{dev,pm,qa}/soul.toml`** — instruksi eksplisit: permintaan buat/simpan file
  WAJIB panggil `file_write`; cetak-di-chat tak dianggap selesai. Ditambah alur download
  file yang berhasil ditulis (`GET /workspace/download`).

### Tests
`test_agent_tool_loop.py`, `test_session_history.py`, `test_heartbeat.py`,
`test_file_download.py` — total 578 test hijau.

## [0.9.0] — 2026-07-01

### Added — Self-host production hardening (opt-in auth, CSRF, rate limiting)
Menjawab temuan P0 valid dari audit production-readiness (no auth/HTTPS/CSRF/rate-limit
= blocker untuk expose ke internet). Semua **default mati** (`OPENCLAWN_AUTH_TOKEN`
kosong) — perilaku lama tanpa login tetap jalan untuk localhost/VPN. Tanpa dependency
baru: auth pakai stdlib `hmac`/`secrets` (bukan `SessionMiddleware` Starlette yang butuh
`itsdangerous`), rate limit in-memory (single-process cukup untuk single-user, §7).
- **`security/auth.py`** — login shared-secret single-user, session cookie HMAC-signed
  (7 hari, verifikasi constant-time), token CSRF.
- **`security/rate_limit.py`** — sliding window untuk `/chat/stream` & `/converse/stream`
  (default 20 req/60 detik), independen dari status auth.
- **`web/main.py`** — middleware auth+CSRF+rate-limit, route `/login` + `/logout`,
  exception handler 404/500 kustom (tak bocorkan stack trace), startup health check
  (log status Ollama/API key/auth tanpa memblokir boot), `/health` kini melaporkan
  `ollama`/`cloud_keys`/`auth_enabled`.
- Template baru `login.html`/`404.html`/`500.html` + tombol Sign out di sidebar (tampil
  hanya bila auth aktif).
- `Caddyfile.example` (reverse proxy TLS otomatis) + healthcheck `docker-compose.yml`
  (stdlib `urllib`, bukan `curl` — hindari menambah paket ke image slim).
- Dokumentasi (README, `docs/security.md`, `docs/web.md`, `docs/infra.md`,
  `docs/tests.md`) diperbarui — klaim lama "Authentication: Not included" di README
  sudah usang, diganti panduan self-host publik.

**Bug ditemukan & diperbaiki via test-first:** rate limiter awalnya ikut ter-bypass total
saat auth dimatikan (early-return auth menyelimuti blok rate-limit yang seharusnya
independen). Sudah diperbaiki + test regresi.

## [0.8.0] — 2026-07-01

### Added — Gated Skill Curator (I1 completion, §8)
`curation_auto` (default `False`) sebelumnya ditulis di config tapi tak pernah dibaca —
curator selalu langsung merge begitu judge confidence memenuhi ambang, melanggar
filosofi "usul dulu, manusia apply" yang sama dipakai kalibrasi router. Sekarang default
merge hanya **diusulkan** (`curation_log.status='pending'`) dan menunggu tombol **Terapkan**
di `/skills`; `curation_auto=True` tetap tersedia untuk auto-merge langsung.
- `memory/curator.py`: `_propose()`/`apply_pending_merge()` baru, `_merge()` di-refactor
  jadi `_apply_merge()` bersama; `revert_last_merge()` hanya melihat baris `status='applied'`.
- `web/main.py` + `skills.html`: endpoint `POST /skills/apply-merge` + tombol Terapkan.

### Added — Bahasa tampilan UI (English default, switch ke Indonesian)
Seluruh teks statis di 9 halaman web (nav, tombol, judul, pesan status — sebelumnya
campuran Indonesia hardcoded) kini lewat `infra/i18n.py` (`t()`/`translator()`, ~180 key).
Default **English**; switch ke **Indonesian** via dropdown di `/settings`, disimpan per-server
di `app_settings` (`ui_locale`). **Tidak mengubah bahasa respons agent** — agent tetap selalu
mengikuti bahasa pesan user (§1.5), locale ini murni untuk label/tombol UI.

### Changed — Refactor teknis Web UI (dari audit UI/UX)
- **Sidebar DRY**: markup sidebar (diduplikasi di 9 template) dipindah ke
  `web/templates/_sidebar.html`, di-include via `page` context var; bonus `aria-current="page"`
  di nav aktif.
- **CSS terorganisir**: `style.css` monolitik (1082 baris) dipecah ke `web/static/css/*.css`
  per topik (base/layout/chat/pages/activity/autopilots/skills/conversations/toast);
  `style.css` jadi entry point `@import`.
- **JS diekstrak**: ~700 baris JS inline di `index.html` dipindah ke `web/static/chat.js`
  (cacheable browser), data server-side lewat `window.OPENCLAWN_DATA`.
- **Aksesibilitas & keamanan**: SRI `integrity` hash (dihitung nyata dari CDN pinned version)
  untuk `marked`/`DOMPurify`, `prefers-reduced-motion` respect, `--text-faint` kontras dinaikkan
  (`#6f6690` → `#7d73a0`), `aria-live="polite"` untuk region SSE.

### Fixed — Migrasi kolom untuk instalasi lama (regresi §I1)
`CREATE TABLE IF NOT EXISTS` adalah no-op pada tabel yang sudah ada, jadi kolom yang
ditambahkan setelah rilis awal (`curation_log.status`/`merged_content`,
`skills.merged_into`/`version`) tak pernah muncul di DB lama → `/skills` 500
(`no such column: status`). `infra/database.py` sekarang menambal kolom yang hilang di
tabel existing tiap startup (`PRAGMA table_info` + `ALTER TABLE ADD COLUMN`, idempoten,
tanpa kehilangan data).

### Fixed — Activity timeline label overlap
Regresi dari framing "evidence" sebelumnya: label kind diperpanjang ("Routing" → "Routing
evidence" dst) tapi lebar kolom grid tak disesuaikan, menyebabkan label terpanjang meluber
ke kolom judul. Kolom dilebarkan + label boleh membungkus.

Tests: **513 passing**, ruff clean.

## [0.7.0] — 2026-06-17

Rilis stabil pertama (keluar dari fase alpha). MINOR bump di atas v0.6.0-alpha.

### Added — Guardrails (terinspirasi NVIDIA NeMo Guardrails)
Sebelumnya tak ada lapisan yang memeriksa **output** LLM sebelum sampai ke user —
gap keamanan terbesar. Ditambahkan kerangka rail input/output, mengadopsi *arsitektur*
NeMo Guardrails secara native tanpa paketnya (paket NeMo butuh LangChain + dependency
berat → melanggar prinsip minimal §6/§1.4/§8). Sejalan dengan `skill_scanner` yang
meniru `nvidia/skillspector`.
- **`security/guardrails.py`** — `GuardrailEngine` + rail MURNI stdlib (extractable):
  - INPUT: `PromptInjectionRail` (membungkus `Shield`, BLOCK).
  - OUTPUT: `PromptLeakRail` (BLOCK respons yang membocorkan system-prompt/peran),
    `PIIRail` (REDACT email/kartu kredit/kunci API → `[REDACTED]`).
- **`core/guardrails_config.py`** — `GuardrailConfigStore`: on/off per rail disimpan
  di `app_settings` (key `guardrails_enabled`), dibaca tiap turn → perubahan UI berlaku
  tanpa restart. Fail-safe default-on (config korup/hilang → semua rail aktif, §1).
- **Integrasi `agent_loop`:** input rail di awal `run()`; output rail saat finalisasi
  turn — meredaksi/memblokir **sebelum** disimpan ke history & memori (L1/L4 tak
  tercemar PII), lalu memancarkan event SSE `guardrail` ke UI.
- Catatan jujur soal streaming: token yang sudah ter-stream tak bisa ditarik; output
  rail bekerja pada `turn.content` lengkap untuk menjaga PII keluar dari penyimpanan
  dan menandai UI.

### Fixed — FTS5 query sanitization (memory L4)
Query user dikirim mentah ke FTS5 `MATCH`, padahal tanda baca (`.` `,` `:` `(` `)` `"`)
adalah sintaks operator FTS5 — sehingga query biasa seperti "bug login: OAuth." selalu
melempar syntax error dan **L4 cross-session search gagal diam-diam** untuk mayoritas
query nyata.
- **`fts5_query()`** di `memory/search.py`: ekstrak token `\w+`, bungkus tiap token
  sebagai literal berkutip, gabung dengan `OR`. Diterapkan di `SessionSearch.search`
  dan `MemoryManager.load_context`. Query bertanda baca kini **menemukan hasil**,
  bukan error.

## [0.6.0-alpha] — 2026-06-22

### Added — UI enhancements (Web UI)
Sepuluh peningkatan UX di halaman chat utama: **tool call cards** (kartu visual
nama tool + input + status approval), **copy button** otomatis di code block,
**smart auto-scroll** (diam saat user scroll ke atas, lanjut saat ada konten baru),
**collapsible sidebar** untuk layar kecil, **toast notifications**, **drag & drop
file** ke composer, **keyboard shortcut** (Ctrl+K fokus composer, Escape blur), dan
**syntax highlighting** (highlight.js) untuk code block.

### Fixed — UI batch (audit pasca-merge)
Audit batch UI menemukan beberapa cacat nyata yang langsung diperbaiki:
- **Drag & drop** semula memakai `file.path` (API Electron — selalu `undefined`
  di browser) lalu auto-mengirim prompt rusak. Kini membaca **isi** file via
  `FileReader` ke composer (tanpa auto-send, batas 256 KiB, guard `Files`-only agar
  drag teks ke textarea tetap normal) dengan umpan balik toast.
- **Syntax highlight + copy button** tak pernah jalan untuk jawaban streaming:
  `MutationObserver` hanya terpicu saat node `.msg-body` baru, padahal streaming
  me-rewrite `innerHTML` pada node yang **sama**. Diganti `finalizeBody()` yang
  dipanggil **sekali per giliran** setelah stream selesai (mode single & conversation).
- Hapus override `renderMarkdown` no-op (dead code) dan `MutationObserver` boros.
- **highlight.js v11.9.0** kini di-host **lokal** di `web/static/` (local-first,
  tanpa dependency CDN runtime); load bersifat opsional — `finalizeBody()` men-skip
  highlight secara senyap bila `hljs` tak tersedia.
- Cabut **typing indicator** (titik-tiga): status line sudah meng-cover state
  menunggu, dua indikator "sedang bekerja" terasa berlebih.

## [0.5.0-alpha] — 2026-06-21

### Added — skill scanner (terinspirasi nvidia/skillspector)
Skill packs sudah membuka jalur "terima skill dari URL/file eksternal", tapi scanner-nya
hanya 4 regex `Shield` kosmetik — tak sepadan dengan ancaman skill yang membawa kode.
- **`security/skill_scanner.py`** — pemindai dua lapis MURNI stdlib (`ast` + `re`):
  AST mendeteksi `exec`/`eval`/`subprocess`/`os.system`/`__import__`/`open(write)` pada
  blok kode; pola leksikal menangkap eksfiltrasi (`curl|sh`), path kredensial (`~/.ssh`,
  `id_rsa`), URL ber-kredensial, endpoint metadata cloud. Skor 0–100 → verdict
  `clean`/`flag`/`reject`.
- **Wiring impor (§1 keamanan-dulu):** risiko tinggi → DITOLAK total (tak masuk DB,
  keputusan owner); risiko sedang → tetap draft tapi dicatat `flagged`; bersih → draft.
  **SELALU aktif** (keamanan, bukan optimasi — tak bisa dimatikan dari UI). Berlaku impor
  file & URL. `Shield.DANGER_PATTERNS` juga diperluas (eksfiltrasi instruksi/jailbreak).
- Tak pernah crash (input eksternal) & tak false-positive pada prosa biasa. +12 test.

### Added — context compaction "headroom" (opt-in, terinspirasi chopratejas/headroom)
Saat context window penuh, compactor default MEMOTONG turn terlama (truncation — jujur
tapi yang hilang benar-benar hilang). Compaction MERINGKAS turn lama jadi satu blok
alih-alih membuang — hemat token tanpa kehilangan konteks total (§1.4).
- **OPT-IN, default OFF (§8):** diatur di `/settings` (`off`|`local`|`cloud`). `off` =
  truncation aman; `local` = ringkas via model lokal kecil (gratis/privat); `cloud` =
  via model cloud (kualitas untuk history kompleks). Peringkasan via LLM bisa membuang
  nuansa & menambah latensi — karenanya tak dipaksakan.
- **`ContextCompactor.compact()`** (async, pre-pass sebelum `build()`): ringkas turn lama
  jadi `[compacted] …`, sisakan N turn terbaru UTUH. **Fail-safe (§1.3):** muat budget /
  summarizer error / ringkasan kosong / sudah ringkasan → history asli (truncation lama).
  Summarizer di-inject (seam bersih) → testable tanpa LLM. +9 test.

### Added — single-user production polish
Setelah review pihak ketiga (yang sebagian keliru menilai OpenCLAWN sebagai produk
multi-user), dua gap yang BENAR-BENAR valid untuk self-hosted single-user ditutup:
- **`/health` endpoint** — JSON status + cek konektivitas DB, untuk monitoring self-hosted.
- **Stale-draft cleanup** — draft yang tua (`draft_stale_days`, default 14) & tak pernah
  terbukti (`draft_success_count=0`) diarsipkan saat decay pass — cegah menumpuk. ARSIP,
  bukan hapus (konsisten "tak ada kehilangan data senyap"). `draft_stale_days=0` → nonaktif.
- README: section **Scope & Production Posture** — menegaskan auth/Postgres/scaling DI LUAR
  scope secara SADAR (§7 single-user), bukan utang teknis. +5 test.

### Added — MCP (Model Context Protocol) client
OpenCLAWN kini dapat memakai tool dari **server MCP eksternal** (GitHub, filesystem,
dll) — sebelumnya hanya 26 tool bawaan. Via SDK resmi `mcp` (CLAUDE.md §7: MCP bukan
SDK vendor-LLM, jadi tak melanggar transparansi jalur LLM).
- **Transport:** stdio (subprocess lokal) + HTTP streamable (remote).
- **Keamanan (§1):** tool MCP **SELALU butuh approval** (HITL; di autopilot jadi
  proposal) — server eksternal tak terkendali. Remote di-guard SSRF sebelum konek.
  Role harus **opt-in** via `soul.toml` wildcard `mcp__*` / `mcp__<server>__*`.
- Tool MCP tak dapat jalur istimewa: dibungkus `MCPTool` (subclass `Tool`), lewat
  pagar yang sama (izin/validasi/telemetri/timeout). Discover fail-safe (server error
  di-skip, tak jatuhkan startup). Kelola via halaman `/mcp` (tabel `mcp_servers`).
- `core/mcp_client.py` · `core/mcp_registry.py` · `tools/mcp_tool.py`. +19 test (420→439).

## [0.4.0-alpha] — 2026-06-20

Pre-release kedua. Membangun di atas 4 inovasi inti: multi-agent conversation matang,
**autopilots** terjadwal (proposal-gated), **skill packs** (export/import), **compounding
intelligence** (skill yang merapikan & memperbaiki dirinya), **activity timeline**,
**blocker reporting**, **routing multibahasa**, dan pengerasan keamanan (SSRF guard).
Masih fase research — single-user, API dapat berubah, test memakai mock LLM.

### Changed — routing multibahasa (§1.5), tiga lapis sinyal
Routing kini menangani dua masalah multibahasa secara eksplisit (deterministik, tanpa LLM):
- **Keyword config+soul (§1.5):** keyword tech/multistep/urgency tak lagi hardcoded di
  core → `AppConfig.routing_*_keywords` (default ID+EN) + ekstra per role via
  `soul.toml [routing]`. Memperbaiki pelanggaran §1.5.
- **Sinyal struktural bahasa-agnostik** (`has_code_signal`): deteksi code fence/URL/
  simbol kode → query teknis pendek dalam bahasa APA PUN naik tier tanpa keyword.
- **Language bump (Masalah B, opt-in `routing_language_bump`, default OFF):** deteksi
  script query via Unicode (`_detect_script`); bila di luar `routing_local_scripts`
  (default `latin`), naikkan tier ke model cloud yang umumnya lebih multibahasa —
  menjawab "model belum tentu kuat di semua bahasa".
- Didokumentasikan lengkap di `docs/core.md` (cara kerja, keterbatasan jujur, cara
  perluas). +12 test (router 16→28, total 408→420).

### Added — Compounding Intelligence (Sprint 6–8, Hermes-parity)
Library skill kini **merapikan & memperbaiki dirinya** seiring pemakaian — efek
compounding, tetap dalam rem: gated, versioned, revertible, auditable.
- **Prasyarat — revive ter-wire:** `mark_used` dulu ada tapi tak pernah dipanggil
  (revive dorman); kini di-wire via `SkillFeedback` + tabel `skill_usage_pending`.
- **I1 Skill Curator** (`memory/curator.py`) — gabung/dedup skill mirip (pre-filter
  Jaccard → LLM judge gated ≥4). Loser jadi `merged` (tak dihapus), revertible.
  Panel "Curation" + tombol Batalkan di `/skills`; jejak di `curation_log`.
- **I2 Draft auto-promotion** — draft yang dipakai-sukses N× naik `active`; dikoreksi
  → reset. Draft dapat 1 slot percobaan di `get_active_skills`.
- **I3 Skill refine-on-correction** — skill yang menyesatkan (turn-nya dikoreksi)
  ditulis ulang oleh evaluator ≥ generator, hanya bila confident; versi lama di
  `skill_versions` (revertible).
- **I4 Guarded auto-apply** kalibrasi routing — opt-in (`calibration_auto_apply`,
  default OFF §8), throttled, clamp ±1, `source='auto'`, tetap revertible. Badge
  `auto-tune` di `/metrics`.
- **I5 Dialectic user model** (opsional, `memory/user_model.py`) — profil user naratif
  lintas sesi, default OFF, versioned, dapat dihapus (privasi §1).

Semua pass throttled & post-turn (tak memblokir turn). +35 test (373→408).

### Added — fitur terinspirasi Multica (multica-ai/multica)
- **Activity Timeline** (`/activity`) — linimasa kronologis aksi agent lintas tabel
  (routing · tool · handoff · conversation · crystallize · blocker), filter per role.
  Agregasi read-only, tanpa tabel baru (`core/activity.py`).
- **Proactive blocker reporting** — tool `report_blocker` (tool ke-26): agent menandai
  hambatan secara terstruktur & asinkron (beda dari `ask_user` yang memblokir). Tampil
  menonjol di `/activity`, bisa ditutup user (`agent_blockers`).
- **Autopilots** (`/autopilots`) — tugas agent terjadwal (scheduler asyncio in-process,
  tanpa dependency baru). **Aman by design (§1, §17):** berjalan read-only; aksi
  butuh-approval TIDAK dieksekusi otomatis — diantri sebagai *proposal* untuk ditinjau
  user (`AgentConfig.autopilot`, `ApprovalGate.queue_proposal`). Misfire-safe.
- **Skill packs** (`/skills/export`, `/skills/import`) — berbagi skill antar-instalasi
  sebagai berkas Markdown (terinspirasi `skills-lock.json` Multica). **Impor berlapis
  keamanan (§1):** SSRF guard (URL) → Shield scan (anti prompt-injection) → status
  `draft` (tak auto-masuk context, user aktifkan manual) → hash SHA-256 (integritas,
  dicatat di `skills-lock.json`). `core/skill_pack.py`.

### Security
- SSRF guard pada `web_fetch`/`http_request` (rilis sebelumnya, dipertahankan).
- Autopilot tidak pernah mengeksekusi aksi destruktif tanpa persetujuan eksplisit —
  HITL tetap utuh meski agent berjalan tanpa manusia di depan.

## [0.3.0-alpha] — 2026-06-19

First tagged pre-release. Feature-complete against the v0.3 core spec, but still in
the **research/experiment phase**: single-user, no auth, APIs may shift before a
stable `0.3.0`. All tests mock the LLM/Docker/Ollama layers — expect to validate
your own local setup end-to-end.

### The 4 core innovations
- **Routing audit + self-calibration** — every routing decision is logged with its
  8 dimensions and later checked for correction; `/metrics` surfaces tuning
  recommendations you apply (or revert) by hand.
- **Skill decay** — skills fade exponentially (`0.97 ^ days_idle`) and archive below
  threshold; reuse revives them.
- **Confidence-gated crystallization** — the agent self-evaluates a solution before
  storing it as a skill; an evaluator no weaker than the generator gates it.
- **Role output contracts** — typed Pydantic handoffs (PM/Dev/QA/Data/Security);
  invalid output degrades gracefully (`validation_ok=0`) instead of crashing.

### Multi-agent conversation
- Three patterns over one orchestrator: **pipeline** (sequential handoff), **debate**
  (round-robin N rounds), **orchestrator** (lead delegates dynamically with a fixed
  fallback). Live **stop** and **interject** mid-conversation. Transcripts archived
  to `/conversations`.

### Hybrid LLM + routing
- Local-first fallback chain (Ollama → Gemini) with graceful degradation; raw httpx,
  no vendor SDKs (audit transparency). Editable tier→model map via `/router`; manual
  model override via `/settings`.

### Tooling (25 tools)
- Files (read/write/edit/patch/glob/grep, batch `read_many`), code & shell **only**
  inside a Docker sandbox (`--network none`, `--read-only`, non-root,
  `no-new-privileges`), documents (`doc_write` docx/pptx/xlsx/md, `pdf_write`,
  `pdf_read`), git (read-only status/diff/log via sandbox), `todo_write`, web
  (`web_fetch`/`web_search`/`http_request`).

### Security
- `code_run`/`shell_run` never execute on the host — Docker sandbox only.
- Credentials injected from `Vault` on outbound requests only; never in
  context/prompt/DB, and scrubbed from logs.
- **Anti-SSRF guard** on `web_fetch`/`http_request`: rejects loopback, RFC1918, and
  link-local hosts (incl. cloud metadata `169.254.169.254`), resolving DNS to catch
  rebinding.
- Central tool safety net: schema validation + timeout + graceful error + telemetry.

### Observability & ops
- `/metrics` (routing calibration + tool telemetry), `/skills` (decay curves +
  crystallization log), `/conversations` (multi-agent archive).
- GitHub Actions CI (ruff format + lint + pytest) with an enforced `uv.lock` for
  reproducible builds.

### Quality
- **325 tests** passing, `ruff` clean.
