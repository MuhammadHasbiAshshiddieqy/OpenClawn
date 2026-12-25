"""Inline MCP Policy Gateway (Q3 2027).

Wraps every external MCP tool call with:
1. Optional NHI token tool-scope enforcement (`allowed_tools`).
2. `PolicyEngine` evaluation for the calling role.
3. Per-server sliding-window rate limiting (`RateLimiter`).
4. Bidirectional `PIIRail` redaction on outbound args and inbound responses.
"""

from __future__ import annotations

from typing import Any

from roles.registry import load_soul
from security.guardrails import PIIRail, RailAction
from security.policy_engine import PolicyEngine
from security.rate_limit import RateLimiter


class MCPPolicyGateway:
    """Transparent policy, rate-limit, and PII-redaction gateway for MCP tools."""

    def __init__(self, max_requests_per_server: int = 30, window_sec: int = 60):
        self.limiter = RateLimiter(max_requests=max_requests_per_server, window_sec=window_sec)
        self.pii = PIIRail()

    def redact_value(self, value: Any) -> tuple[Any, list[str]]:
        """Recursively redact PII in strings, dicts, and lists."""
        findings: list[str] = []
        if isinstance(value, str):
            res = self.pii.check(value)
            if res.action is RailAction.REDACT:
                return res.text, list(res.findings)
            return value, findings
        if isinstance(value, dict):
            out: dict = {}
            for k, v in value.items():
                clean_v, sub = self.redact_value(v)
                out[k] = clean_v
                findings.extend(sub)
            return out, findings
        if isinstance(value, list):
            out_list = []
            for item in value:
                clean_i, sub = self.redact_value(item)
                out_list.append(clean_i)
                findings.extend(sub)
            return out_list, findings
        return value, findings

    async def call(
        self,
        server_name: str,
        tool_full_name: str,
        remote_tool_name: str,
        args: dict,
        client,
        *,
        role: str | None = None,
        policy_engine: PolicyEngine | None = None,
        allowed_tools: frozenset[str] | set[str] | None = None,
        approval_granted: bool | None = None,
        tenant_id: str | None = None,
    ) -> dict:
        if allowed_tools is not None and tool_full_name not in allowed_tools:
            return {"error": f"MCP gateway denied: '{tool_full_name}' outside token scope"}

        engine = policy_engine
        if engine is None and role:
            try:
                soul = load_soul(role)
                engine = PolicyEngine(soul.get("policy", {}))
            except (OSError, ValueError):
                engine = None
        if engine is not None:
            decision = engine.evaluate(tool_full_name, args)
            if decision.action == "deny":
                return {"error": f"MCP gateway policy denied '{tool_full_name}': {decision.reason}"}
            if decision.action == "require_approval" and approval_granted is False:
                return {
                    "error": (
                        f"MCP gateway approval required for '{tool_full_name}': {decision.reason}"
                    )
                }

        from infra.tenant import current_tenant_id

        tid = current_tenant_id(tenant_id)
        if not self.limiter.allow(f"mcp:{tid}:{server_name}"):
            return {"error": f"MCP gateway rate limit exceeded for server '{server_name}'"}

        safe_args, _out_pii = self.redact_value(args or {})
        raw_result = await client.call_tool(remote_tool_name, safe_args)
        clean_result, in_pii = self.redact_value(raw_result)
        if isinstance(clean_result, dict) and in_pii:
            clean_result = {**clean_result, "_gateway_pii_redacted": sorted(set(in_pii))}
        return clean_result


MCP_GATEWAY = MCPPolicyGateway()
