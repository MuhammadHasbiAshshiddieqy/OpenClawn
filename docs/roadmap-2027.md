# OpenCLAWN Strategic Roadmap — 2027 & Beyond

> **Status (`v1.0.0`, December 2026):** All Q1–Q4 2027 milestones below are **implemented and
> hardened across 10 continuous verification loops** (`1420+` passing tests, 41 built-in tools +
> Custom HTTP Tools + MCP, 5 hardened default roles, native `spawn_subagent`, T3 Code Dark/Light UI,
> encrypted Vault, live Guardrails & Budget controls, persistent NHI revocation, durable DAG resume,
> unified evals `--live`, signed webhooks + dry-run tester, OTel GenAI `/metrics/otel`, A2A Gateway,
> AgBOM export, local hybrid retrieval, and PostgreSQL parity).

---

## 1. Market Trends Shaping Agentic AI in 2027+

Research across enterprise adoption, security frameworks, and developer platforms highlights
eight shifts defining the 2026–2027+ market:

1. **Agent Control Planes Over Raw Orchestration**
   - More than 70% of enterprises deploy agents in production, yet "agent sprawl" outpaces
     governance. Buyers now prioritize inventories, gateway policy enforcement, cost
     attribution, and instant global kill-switches over another agent loop wrapper.
2. **OWASP Top 10 for Agentic Applications (`ASI01–ASI10`) & Skills (`AST10`)**
   - Security moved past prompt injection to operational risk: goal hijacking (`ASI01`),
     tool misuse (`ASI02`), identity/privilege abuse (`ASI03`), insecure inter-agent comms
     (`ASI07`), rogue infinite loops (`ASI10`), and malicious skill supply chains (`AST10`).
3. **EU AI Act Milestones & Agent Bills of Materials (AgBOMs)**
   - Transparency duties (Article 50) and staged Annex III high-risk obligations running
     into late 2027 drive demand for tamper-evident audit chains, human-in-the-loop sign-off,
     and exportable AgBOMs (exact models, prompts, skills, tools, and MCP servers per run).
4. **Protocol Consolidation: MCP Gateways & A2A with Cryptographic Identity**
   - MCP standardizes model↔tool connectivity; A2A standardizes agent↔agent delegation.
     Control planes increasingly sit inline as inspecting gateways with per-tool scopes and
     DID/signed identity tokens.
5. **Context Engineering & Portable `SKILL.md` Standard**
   - Teams are replacing monolithic system prompts with compact XML-bounded souls plus
     modular, versioned `SKILL.md` procedural playbooks loaded on demand (separating
     *tool access* via MCP from *operating procedure* via Skills).
6. **Durable Execution for Long-Horizon Agents**
   - Borrowing from Temporal/durable DAG engines: step-level checkpointing, idempotent tool
     replay, and crash/restart resume without duplicating external side effects.
7. **Trajectory Evaluation (CI/CD for Agents)**
   - Output-only checks miss silent regressions (wrong tool order, skipped verification,
     excessive hops). Production teams evaluate the *entire execution trajectory* against
     golden datasets on every prompt/soul/model change.
8. **Non-Human Identity (NHI), Ephemeral MicroVMs & Ambient Triggers**
   - Short-lived scoped credentials per agent run, fast ephemeral Wasm/gVisor/Firecracker
     sandboxes, and webhook-driven "ambient" workflows (GitHub PRs, Slack, incident alerts).

---

## 2. OpenCLAWN `v0.13.0` Readiness Matrix

| 2027+ Capability | Current Status in `v0.13.0` | Key Gap to Close |
|---|---|---|
| Policy-Before-Dispatch & HITL Gate | **Strong** — static + `PolicyEngine`, taint guard, blocking HITL queue | Cryptographic approval receipts & diff previews for write tools |
| Immutable Audit Evidence | **Strong** — pre/post routing audit, SHA-256 chain, off-host anchor script | Exportable AgBOM bundle + signed Merkle/external TSA anchor |
| Modular Souls & Skills | **Strong** — XML-structured souls, 10 clean starter skills, Skill CRUD, `skill_scanner` | Native `SKILL.md` directory import/export (frontmatter + references) |
| Subagent & DAG Orchestration | **Strong** — `spawn_subagent` (depth/timeout/read-only) + Task Graph DAG UI | Durable step-level resume/replay across server restarts |
| Context & Knowledge Retrieval | **Good** — L1–L4, FTS5, L2 keyword ranking, `.openclawn/context.md` | Optional local hybrid semantic embeddings (zero cloud leak) |
| Trajectory Evaluation CI | **Partial** — 1–5 feedback, calibration, unit quality benchmarks | Golden trajectory runner CLI (`openclawn eval`) & `/evals` UI |
| Non-Human Identity (NHI) | **Partial** — `{role}@{hash12}` fingerprint + RBAC + Vault | Short-lived per-task tokens & strict tenant-filtered SQL across all tables |
| Sandbox Isolation | **Strong** — Docker (`network none`, read-only, non-root, optional `runsc`) | Lightweight Wasm/microVM profile & per-tool network allowlists |
| Protocol Interop (MCP & A2A) | **Good** — MCP client + A2A agent card & JSON-RPC endpoint | Inline MCP proxy gateway + signed A2A inter-agent auth |
| Ambient Event Triggers | **Partial** — cron `Autopilots` (proposal-gated) | Signed webhook triggers (GitHub PR, Jira, Slack, CI failures) |

---

## 3. Prioritized Roadmap (Q1–Q4 2027: `v0.14` → `v1.0`)

Design rule: keep OpenCLAWN **self-hosted, auditable, fast, and minimal** — add zero heavy
orchestration frameworks (no LangChain/Temporal cluster required for single-node installs).

### Q1 2027 (`v0.14`) — Trajectory Eval & Native `SKILL.md` Standard *(Implemented)*
- **`openclawn eval` CLI + `/evals` Dashboard:** `core/trajectory_eval.py`, `core/cli.py`,
  `web/routers/evals.py`, `web/templates/evals.html` (`eval_runs` table, 6-case golden suite
  for all 5 default roles + guardrail check, custom YAML/JSON suites).
- **Native `SKILL.md` Pack Interop:** `core/skill_pack.py` (YAML frontmatter import/export,
  `GET /skills/export?format=skillmd`, `import_skillmd_dir`) + `security/skill_scanner.py`
  `AST10` supply-chain checks (hidden directive, zero-width smuggling, encoded shell exec).
- **Inline Diff Previews in Approval Cards:** `core/tool_dispatch.py::build_approval_diff()`
  rendered color-coded inside chat approval cards (`chat.js`) and `/approvals/center`.

### Q2 2027 (`v0.15`) — Durable Execution & Ambient Webhook Triggers *(Implemented)*
- **Checkpointed Agent Runs (SQLite/PostgreSQL):** `core/checkpoint.py` (`run_checkpoints`
  table, hop persistence, idempotent tool replay on `resume_from_run_id`),
  `GET /tasks/checkpoints`, `POST /tasks/checkpoints/{run_id}/resume`, and `/tasks` UI table.
- **Signed Webhook Trigger Hub (`/triggers`):** `core/webhook_triggers.py`,
  `web/routers/triggers.py`, `web/templates/triggers.html` (`webhook_triggers` &
  `webhook_events` tables, fail-closed HMAC-SHA256 `POST /hooks/{slug}`, `Shield` scan,
  proposal-gated `autopilot=True` execution).
- **Global Kill-Switch & Run Pause/Takeover:** `core/runtime_control.py`, `/control/status`,
  `/control/kill-switch`, `/control/runs/{run_id}/{pause|resume|abort}`, alert banner in
  `_base.html`, `⌘K` palette action, and Live Runtime Control panel in `/activity`.

### Q3 2027 (`v0.16`) — Complete Multi-Tenant Isolation, NHI & MCP Gateway *(Implemented)*
- **Full `tenant_id` Enforcement:** `infra/tenant.py::CURRENT_TENANT_ID` wired across
  `memory_l1`, `memory_l2`, `routing_events`, `approval_log`, `tool_invocations`, and
  `vault_secrets` (composite PK `(tenant_id, key_name)` + legacy DB auto-rebuild).
- **Scoped Short-Lived Agent Tokens (NHI):** `security/agent_token.py` (`agt_...` HMAC-SHA256
  with `jti` revocation, role/tool scope, expiry), `POST /studio/agent-token`, and `/a2a/*`
  enforcement.
- **Inline MCP Policy Gateway:** `core/mcp_gateway.py` wrapping `tools/mcp_tool.py` with
  `PolicyEngine` checks, per-server `RateLimiter`, token-scope check, and bidirectional
  `PIIRail` redaction.

### Q4 2027 (`v1.0`) — Compliance Bundles, Hybrid Retrieval & Release Hardening *(Implemented)*
- **One-Click AgBOM & EU AI Act Export:** `core/compliance.py` (`GET /compliance/agbom`
  signed JSON + `GET /compliance/report` Markdown, zero secrets leaked) wired into `/metrics`.
- **Optional Local Hybrid Retrieval:** `memory/hybrid_search.py` (`memory_embeddings` table,
  local Ollama embeddings with zero-dep hashed trigram fallback, cosine + RRF fusion in
  `MemoryManager`, gated by `OPENCLAWN_HYBRID_RETRIEVAL`).
- **Hardened Execution Profiles:** `tools/sandbox.py` `sandbox_profile` (`docker` | `gvisor`
  `--runtime=runsc` | `wasm` `WasmSandbox` failing loud without host Python fallback).
- **PostgreSQL Production Parity:** `postgres-parity` job in `.github/workflows/ci.yml`
  applying `migrations/postgres/001_initial.sql` on `postgres:16-alpine` + adapter tests.
