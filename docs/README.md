# Dokumentasi OpenCLAWN

Referensi teknis lengkap untuk semua modul dan fungsi dalam OpenCLAWN. Dibaca bersama [`CLAUDE.md`](../CLAUDE.md) dan [`openclawn-core-spec-v0.4.md`](../openclawn-core-spec-v0.4.md).

---

## Panduan Cepat

| Saya ingin tahu tentang... | Baca |
|---|---|
| Konfigurasi global, koneksi DB, logging, **SettingsStore** | [infra.md](infra.md) |
| Agent loop, LLM client (Ollama/Claude/**Gemini**), router (**multibahasa**), audit, crystallizer | [core.md](core.md) |
| **Multi-agent conversation** (pipeline/debate/orchestrator) | [core.md](core.md) · [web.md](web.md) |
| **Autopilots** (tugas terjadwal, proposal-gated) · **Activity timeline** | [core.md](core.md) · [web.md](web.md) |
| **Skill packs** (export/import antar-instalasi) + **skill scanner** (AST, anti kode berbahaya) | [core.md](core.md) · [security.md](security.md) · [web.md](web.md) |
| **Context compaction** (headroom, opt-in: ringkas turn lama, bukan buang) | [core.md](core.md) · [infra.md](infra.md) |
| **MCP** — tool dari server MCP eksternal (stdio/HTTP, approval-gated) | [core.md](core.md) · [tools.md](tools.md) · [web.md](web.md) |
| Sistem memori L1–L4, skill decay, FTS5 search | [memory.md](memory.md) |
| **Compounding**: curator (merge), draft promotion, refine, user model | [memory.md](memory.md) · [core.md](core.md) |
| Role PM/QA/Dev/Data/Security, handoff contract, soul.toml | [roles.md](roles.md) |
| Vault, Shield (+**SSRF guard**), ApprovalGate HITL (+proposal queue) | [security.md](security.md) · [tools.md](tools.md) |
| **Guardrails** (ala NeMo): input/output rails, PII redaction, prompt-leak block | [security.md](security.md) |
| **Self-host auth** (opt-in login: shared-secret + **OAuth2/OIDC**), CSRF, rate limiting — untuk deploy di VPS publik | [security.md](security.md) · [web.md](web.md) · `README.md` § Scope and Production Posture |
| **Multi-tenant** (`tenant_id`) + **multi-user RBAC** (admin/member/viewer) | [database.md](database.md) · [security.md](security.md) · [infra.md](infra.md) |
| Tool file/web/code/**blocker**, Docker sandbox | [tools.md](tools.md) |
| Endpoint FastAPI (`web/routers/*`), SSE streaming, Web UI, `/bots`, `/tasks`, `/approvals/center`, `/policy`, `/studio`, `/metrics/budget`, `/metrics/otel`, `/.well-known/agent.json`, `/a2a/*`, `/bundle.css` | [web.md](web.md) |
| Pilih/override model (Gemini, dll.) | [infra.md](infra.md) · [web.md](web.md) |
| Schema tabel SQLite, query contoh | [database.md](database.md) |
| Jalur migrasi SQLite→PostgreSQL (`infra/postgres_adapter.py`, `infra/sql_dialect.py`, `migrations/postgres/`) | [postgres-migration.md](postgres-migration.md) |
| Cara menulis test, daftar test per file | [tests.md](tests.md) |
| Script seed routing & sensitivity analysis | [scripts.md](scripts.md) |
| **Strategic Roadmap 2027+** (tren pasar, readiness matrix, Q1–Q4 2027) | [roadmap-2027.md](roadmap-2027.md) |
| **Trajectory Evals** (`/evals`, `openclawn eval [--live]`, unified rubric YAML) | [core.md](core.md) · [web.md](web.md) |
| **Signed Webhook Triggers** (`/triggers`, fail-closed HMAC `POST /hooks/{slug}`, dry-run tester) | [core.md](core.md) · [web.md](web.md) |
| **Global Kill-Switch & Runtime Control** (`core/runtime_control.py`, pause/resume/abort) | [core.md](core.md) · [web.md](web.md) |
| **Persistent Scoped NHI Tokens** (`security/agent_token.py`, `revoked_agent_tokens`) | [security.md](security.md) · [web.md](web.md) · [database.md](database.md) |
| **Durable DAG Resume & Checkpoints** (`TaskGraphExecutor.resume()`, `RunCheckpointer`) | [core.md](core.md) · [web.md](web.md) |
| **AgBOM & EU AI Act Compliance Export** (`core/compliance.py`, `/compliance/*`) | [core.md](core.md) · [web.md](web.md) |
| **Local Hybrid Retrieval** (`memory/hybrid_search.py`, cosine + RRF, runtime toggle & reindex) | [memory.md](memory.md) · [web.md](web.md) |

---

## Peta Arsitektur → Dokumen

```
web/main.py + web/routers/* → web.md
│   ├── auth · chat · approvals · metrics · skills · tasks · ops · studio · settings · bots · evals · triggers · a2a
│   └── web/runtime.py (get_main dynamic lookup)
│
├── AgentLoop        → core.md (agent_loop)
│   ├── LLMClient    → core.md (llm_client)
│   ├── SmartRouter  → core.md (router — multibahasa)
│   ├── RoutingAuditor / CalibrationStore → core.md (audit, calibration)
│   ├── ContextCompactor → core.md (compactor)
│   ├── ConfidenceCrystallizer → core.md (crystallizer + refine I3)
│   ├── MemoryManager → memory.md (layers)
│   ├── SkillDecayManager → memory.md (skill_decay + draft promotion I2)
│   ├── SkillFeedback / SkillCuratorManager / UserModel → memory.md (I1/I2/I3/I5)
│   ├── ApprovalGate → security.md (HITL + queue_proposal)
│   ├── Shield / Vault → security.md
│   ├── GuardrailEngine → security.md (input+output rails, ala NeMo)
│   ├── skill_scanner → security.md (AST + pola, lapis impor skill)
│   └── tool_audit · activity · autopilot · skill_pack → core.md
│
├── ConversationOrchestrator → core.md (conversation: pipeline/debate/orchestrator)
├── AutopilotScheduler → core.md (autopilot — scheduled, proposal-gated)
│
├── TOOL_REGISTRY (41 built-in + Custom HTTP Tools + MCP)
│   ├── file_ops · read_many · search · shell · code (+ DockerSandbox) → tools.md
│   ├── web (web_fetch/web_search/http_request + SSRF guard) → tools.md
│   ├── git · document (pdf/doc) · data · todo · report_blocker → tools.md
│   └── ask_user (QuestionGate) → tools.md
│
└── RoleNegotiator   → roles.md (registry + contracts)
    └── PM / QA / Dev / Data / Security Output
```

---

## 4 Inovasi Inti — Letak di Dokumentasi

| Inovasi | File | Dokumen |
|---|---|---|
| **1. Routing Audit + Self-Calibration** | `core/audit.py`, `core/calibration.py`, `scripts/` | [core.md §audit](core.md), [core.md §calibration](core.md), [scripts.md](scripts.md) |
| **2. Skill Decay** | `memory/skill_decay.py` | [memory.md §skill_decay](memory.md) |
| **3. Confidence-Gated Crystallization** | `core/crystallizer.py` | [core.md §crystallizer](core.md) |
| **4. Role Output Contracts** | `roles/contracts.py`, `roles/registry.py` | [roles.md](roles.md) |

---

## Cara Update Dokumentasi Ini

Dokumentasi ini dihasilkan dari membaca source code secara langsung. Saat ada perubahan kode:

1. **Fungsi berubah signature/behavior** → update file `docs/*.md` yang relevan
2. **File/kelas baru ditambahkan** → tambahkan section baru di dokumen folder yang sesuai
3. **Tabel DB berubah** → update [database.md](database.md)
4. **Test baru ditambahkan** → update [tests.md](tests.md) dengan deskripsi singkat

Aturan: dokumentasi harus selalu mencerminkan **kode yang ada sekarang**, bukan rencana atau state masa lalu.
