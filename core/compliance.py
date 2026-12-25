"""One-click AgBOM & EU AI Act compliance bundle exporter (Q4 2027).

Never includes secrets, ciphertext, or MCP env values — only inventory metadata,
integrity hashes, verification results, and HMAC-SHA256 bundle signature.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import datetime, timezone
from pathlib import Path

from core.agent_identity import agent_identity
from core.audit_anchor import verify_against_anchors
from core.audit_chain import AuditChain
from core.budget import CostBudgetGuard
from core.guardrails_config import GuardrailConfigStore
from infra.config import CONFIG, AppConfig
from infra.database import DatabaseManager
from infra.tenant import current_tenant_id
from infra.version import APP_VERSION
from roles.registry import available_roles, load_soul
from tools.sandbox import sandbox_profile_info


def _canonical_json(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def sign_agbom_bundle(bundle: dict, secret: str) -> dict:
    """Attach HMAC-SHA256 signature over the bundle without the `signature` key."""
    unsigned = {k: v for k, v in bundle.items() if k != "signature"}
    sig_val = hmac.new(
        secret.encode("utf-8"), _canonical_json(unsigned), hashlib.sha256
    ).hexdigest()
    return {
        **unsigned,
        "signature": {"alg": "HMAC-SHA256", "value": sig_val},
    }


def verify_agbom_signature(bundle: dict, secret: str) -> bool:
    """Constant-time verification of an AgBOM bundle's HMAC-SHA256 signature."""
    sig = bundle.get("signature")
    if not isinstance(sig, dict) or sig.get("alg") != "HMAC-SHA256":
        return False
    supplied = str(sig.get("value") or "")
    if not supplied or not secret:
        return False
    unsigned = {k: v for k, v in bundle.items() if k != "signature"}
    expected = hmac.new(
        secret.encode("utf-8"), _canonical_json(unsigned), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(supplied.lower(), expected.lower())


class ComplianceReporter:
    """Generates signed AgBOM JSON bundles and EU AI Act Markdown reports."""

    def __init__(self, db: DatabaseManager, config: AppConfig = CONFIG):
        self.db = db
        self.config = config

    async def build_agbom(self, tenant_id: str | None = None) -> dict:
        tid = current_tenant_id(tenant_id)
        chain = AuditChain(self.db)
        (
            chain_verify,
            chain_head,
            anchors,
            skills_rows,
            mcp_rows,
            custom_tools_rows,
            approval_rows,
            eval_row,
            guardrails,
            budget_status,
        ) = await asyncio.gather(
            chain.verify(),
            chain.head(),
            verify_against_anchors(self.db, self.config.audit_anchor_path),
            self.db.fetchall(
                """SELECT role, skill_name, version, status, visibility
                   FROM skills
                   WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL)) AND status='active'
                   ORDER BY role, skill_name""",
                (tid, tid),
            ),
            self.db.fetchall(
                "SELECT name, transport, enabled FROM mcp_servers "
                "WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL)) ORDER BY name",
                (tid, tid),
            ),
            self.db.fetchall(
                "SELECT name, method, requires_approval, enabled FROM custom_tools "
                "WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL)) ORDER BY name",
                (tid, tid),
            ),
            self.db.fetchall(
                """SELECT decision, COUNT(*) AS count
                   FROM approval_log
                   WHERE tenant_id=? OR (?='default' AND tenant_id IS NULL)
                   GROUP BY decision""",
                (tid, tid),
            ),
            self.db.fetchone(
                """SELECT id, suite_name, total_cases, passed_cases, pass_rate, created_at
                   FROM eval_runs WHERE tenant_id=? ORDER BY id DESC LIMIT 1""",
                (tid,),
            ),
            GuardrailConfigStore(self.db, tenant_id=tid).get_enabled(),
            CostBudgetGuard(self.db, self.config).check_today(tenant_id=tid),
        )
        budget = budget_status.to_dict()

        roles_inv: list[dict] = []
        for role in sorted(available_roles()):
            soul_path = Path("roles") / role / "soul.toml"
            try:
                raw_bytes = soul_path.read_bytes()
                soul = load_soul(role)
            except (OSError, ValueError):
                continue
            roles_inv.append(
                {
                    "role": role,
                    "agent_identity": agent_identity(role, soul),
                    "soul_sha256": hashlib.sha256(raw_bytes).hexdigest(),
                    "allowed_tools_count": len((soul.get("tools") or {}).get("allowed") or []),
                    "policy_rules_count": len(soul.get("policy") or {}),
                }
            )

        bundle = {
            "schema_version": "openclawn.agbom.v1",
            "app_version": APP_VERSION,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "tenant_id": tid,
            "service_name": self.config.otel_service_name,
            "sandbox": sandbox_profile_info(self.config),
            "audit_chain": {
                "valid": bool(chain_verify.get("ok")),
                "checked": chain_verify.get("checked", 0),
                "head_hash": (chain_head or {}).get("record_hash"),
                "anchors_valid": bool(anchors.get("ok", True)),
                "anchors_checked": anchors.get("anchors_checked", 0),
            },
            "guardrails": guardrails,
            "budget": {
                "daily_budget_usd": budget.get("daily_budget_usd"),
                "daily_spend_usd": budget.get("daily_spend_usd"),
                "hard_stop": bool(budget.get("hard_stopped", False)),
            },
            "roles": roles_inv,
            "active_skills": [dict(r) for r in skills_rows],
            "mcp_servers": [
                {"name": r["name"], "transport": r["transport"], "enabled": bool(r["enabled"])}
                for r in mcp_rows
            ],
            "custom_tools": [
                {
                    "name": r["name"],
                    "method": r["method"],
                    "requires_approval": bool(r["requires_approval"]),
                    "enabled": bool(r["enabled"]),
                }
                for r in custom_tools_rows
            ],
            "hitl_summary": {str(r["decision"]): int(r["count"]) for r in approval_rows},
            "latest_eval": dict(eval_row) if eval_row else None,
        }
        return sign_agbom_bundle(bundle, self.config.session_secret)

    async def render_eu_ai_act_markdown(self, tenant_id: str | None = None) -> str:
        agbom = await self.build_agbom(tenant_id=tenant_id)
        ac = agbom["audit_chain"]
        sb = agbom["sandbox"]
        lines = [
            "# OpenCLAWN EU AI Act & AgBOM Compliance Report",
            "",
            f"- **Schema:** `{agbom['schema_version']}`",
            f"- **App Version:** `{agbom.get('app_version', '')}`",
            f"- **Generated (UTC):** `{agbom['generated_at']}`",
            f"- **Tenant:** `{agbom['tenant_id']}`",
            f"- **Service:** `{agbom['service_name']}`",
            f"- **Bundle Signature (`{agbom['signature']['alg']}`):** `{agbom['signature']['value']}`",
            "",
            "## 1. Article 12 — Record-Keeping & Tamper-Evident Audit Chain",
            f"- Audit chain valid: **{ac['valid']}** (`{ac['checked']}` entries checked)",
            f"- External anchors valid: **{ac['anchors_valid']}** (`{ac['anchors_checked']}` anchors checked)",
            f"- Head hash: `{ac['head_hash'] or 'genesis'}`",
            "",
            "## 2. Sandbox Isolation & Guardrails Posture",
            f"- Sandbox profile: `{sb['profile']}` (runtime: `{sb['runtime']}`, network isolated: `{sb['network_isolated']}`, read-only root: `{sb['read_only_root']}`)",
            f"- Active guardrails: `{json.dumps(agbom['guardrails'], sort_keys=True)}`",
            "",
            "## 3. Article 50 — Agent Roles & Integrity Inventory (AgBOM)",
            "| Role | Identity | Tools | Policy Rules | soul.toml SHA-256 |",
            "|---|---|---:|---:|---|",
        ]
        for r in agbom["roles"]:
            lines.append(
                f"| `{r['role']}` | `{r['agent_identity']}` | {r['allowed_tools_count']} | "
                f"{r['policy_rules_count']} | `{r['soul_sha256'][:16]}…` |"
            )
        lines.extend(
            [
                "",
                "## 4. Human-in-the-Loop (HITL) Decisions",
                f"- Summary: `{json.dumps(agbom['hitl_summary'], sort_keys=True)}`",
                "",
                "## 5. External Tooling Inventory (Zero Secrets Included)",
                f"- Active skills: **{len(agbom['active_skills'])}**",
                f"- MCP servers: **{len(agbom['mcp_servers'])}**",
                f"- Custom HTTP tools: **{len(agbom['custom_tools'])}**",
                "",
            ]
        )
        if agbom["latest_eval"]:
            ev = agbom["latest_eval"]
            lines.extend(
                [
                    "## 6. Latest Trajectory Evaluation",
                    f"- Suite: `{ev['suite_name']}` — **{ev['passed_cases']}/{ev['total_cases']}** ({ev['pass_rate']}%)",
                    "",
                ]
            )
        return "\n".join(lines)
