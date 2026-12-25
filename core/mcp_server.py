"""OpenCLAWN as a governed MCP server over stdio (`openclawn mcp-serve`).

Exposes a minimal, audited, proposal-gated subset of OpenCLAWN capabilities to
external MCP clients (Claude Desktop, Cursor, VS Code, etc.) without bypassing
approval gates or policy rules.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace

import mcp.types as mcp_types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from core.agent_loop import AgentConfig, AgentLoop
from core.audit_chain import AuditChain
from core.llm_client import close_shared_http_client
from infra.config import CONFIG, AppConfig
from infra.database import create_database_manager
from infra.tenant import current_tenant_id
from roles.registry import available_roles, load_soul
from security.policy_engine import evaluate_tool_policy
from security.vault import Vault
from tools.data import MemorySearchTool

MCP_TOOLS_SPEC: list[mcp_types.Tool] = [
    mcp_types.Tool(
        name="openclawn_list_roles",
        description="List installed OpenCLAWN agent roles and their short descriptions.",
        inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    mcp_types.Tool(
        name="openclawn_policy_test",
        description="Dry-run OpenCLAWN tool policy evaluation for a given role, tool, and input.",
        inputSchema={
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "Role name (e.g. pm, dev, qa, security)"},
                "tool": {"type": "string", "description": "Tool name (e.g. code_run, file_read)"},
                "tool_input": {
                    "type": "object",
                    "description": "Optional tool input arguments to evaluate",
                },
            },
            "required": ["role", "tool"],
        },
    ),
    mcp_types.Tool(
        name="openclawn_audit_verify",
        description="Verify OpenCLAWN tamper-evident audit hash chain integrity.",
        inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
    ),
    mcp_types.Tool(
        name="openclawn_memory_search",
        description="Search role-scoped OpenCLAWN memory (skills, memory_l1, memory_l2).",
        inputSchema={
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "Role name to scope search to"},
                "query": {"type": "string", "description": "Search keyword"},
                "table": {
                    "type": "string",
                    "enum": ["skills", "memory_l1", "memory_l2"],
                    "description": "Memory table to search (default: skills)",
                },
            },
            "required": ["role", "query"],
        },
    ),
    mcp_types.Tool(
        name="openclawn_run_role",
        description=(
            "Run an OpenCLAWN agent role headlessly in autopilot mode "
            "(approval-required tools are always queued as proposals, never silently executed)."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "role": {"type": "string", "description": "Role name (e.g. pm, dev, qa, security)"},
                "prompt": {"type": "string", "description": "Prompt text for the agent"},
                "workdir": {"type": "string", "description": "Optional workspace directory"},
                "session_id": {"type": "string", "description": "Optional session ID"},
            },
            "required": ["role", "prompt"],
        },
    ),
]


def _role_summary(role: str) -> dict:
    try:
        soul = load_soul(role)
    except Exception:  # noqa: BLE001 — list remaining roles gracefully
        soul = {}
    meta = soul.get("identity") or soul.get("meta") or {}
    name = str(meta.get("name") or role.upper())
    desc = str(meta.get("description") or soul.get("description") or "")
    return {"role": role, "name": name, "description": desc}


async def execute_mcp_tool(
    db,
    config: AppConfig,
    name: str,
    arguments: dict | None = None,
    *,
    tenant_id: str | None = None,
) -> dict:
    """Dispatch one governed MCP tool call and return a JSON-serializable dict."""
    args = arguments if isinstance(arguments, dict) else {}
    tid = current_tenant_id(tenant_id)

    if name == "openclawn_list_roles":
        roles = available_roles()
        return {"ok": True, "roles": [_role_summary(r) for r in roles]}

    if name == "openclawn_policy_test":
        role = str(args.get("role") or "").strip()
        tool = str(args.get("tool") or "").strip()
        tool_input = args.get("tool_input") if isinstance(args.get("tool_input"), dict) else {}
        if not role or not tool:
            return {"ok": False, "error": "role and tool are required"}
        return {"ok": True, **evaluate_tool_policy(role, tool, tool_input)}

    if name == "openclawn_audit_verify":
        chain = AuditChain(db)
        res = await chain.verify()
        return {**res, "head": await chain.head()}

    if name == "openclawn_memory_search":
        role = str(args.get("role") or "").strip()
        query = str(args.get("query") or "").strip()
        table = str(args.get("table") or "skills").strip().lower()
        if role not in available_roles():
            return {"ok": False, "error": f"Unknown role: '{role}'"}
        if not query:
            return {"ok": False, "error": "query is required"}
        result = await MemorySearchTool().execute(
            {
                "query": query,
                "table": table,
                "_role": role,
                "_user_id": "default",
                "_session_id": "mcp",
                "_tenant_id": tid,
            },
            vault=Vault(db=db, tenant_id=tid),
            db=db,
        )
        ok = "error" not in result
        return {"ok": ok, **result}

    if name == "openclawn_run_role":
        role = str(args.get("role") or "").strip()
        prompt = str(args.get("prompt") or "").strip()
        workdir = str(args.get("workdir") or "").strip()
        session_id = str(args.get("session_id") or "").strip() or f"mcp-{uuid.uuid4().hex[:12]}"
        if role not in available_roles():
            return {"ok": False, "error": f"Unknown role: '{role}'"}
        if not prompt:
            return {"ok": False, "error": "prompt is required"}

        # SECURITY INVARIANT: autopilot=True and trust_mode=False ALWAYS so external
        # MCP clients never bypass human approval or trigger silent destructive execution.
        agent = AgentLoop(
            AgentConfig(
                role=role,
                session_id=session_id,
                autopilot=True,
                trust_mode=False,
                persist_history=False,
                workdir_roots=(),
                tenant_id=tid,
                workspace_override=workdir or None,
            ),
            db=db,
            config=config,
        )
        tokens: list[str] = []
        tool_calls: list[dict] = []
        usage: dict = {}
        event_id = None
        async for ev in agent.run(prompt):
            if ev.type == "token":
                tokens.append(ev.text)
            elif ev.type == "guardrail" and getattr(ev, "replacement_text", None) is not None:
                tokens = [ev.replacement_text or ""]
            elif ev.type == "guardrail" and ev.text == "blocked":
                tokens = [f"[blocked: {ev.detail or 'guardrail'}]"]
            elif ev.type == "status" and ev.text.startswith("tool"):
                tool_calls.append({"status": ev.text, "detail": ev.detail})
            elif ev.type == "usage" and isinstance(ev.usage, dict):
                usage = ev.usage
                event_id = ev.usage.get("event_id")
            elif ev.type == "error":
                return {
                    "ok": False,
                    "role": role,
                    "session_id": session_id,
                    "error": ev.text or ev.detail or "agent error",
                }
        return {
            "ok": True,
            "role": role,
            "session_id": session_id,
            "event_id": event_id,
            "response": "".join(tokens),
            "tool_calls": tool_calls,
            "usage": usage,
        }

    return {"ok": False, "error": f"Unknown tool: {name}"}


def build_mcp_server(db, config: AppConfig = CONFIG) -> Server:
    """Build an MCP Server instance backed by the provided DB and config."""
    server = Server("openclawn")

    @server.list_tools()
    async def _list_tools() -> list[mcp_types.Tool]:
        return list(MCP_TOOLS_SPEC)

    @server.call_tool()
    async def _call_tool(name: str, arguments: dict) -> list[mcp_types.TextContent]:
        result = await execute_mcp_tool(db, config, name, arguments)
        return [
            mcp_types.TextContent(
                type="text",
                text=json.dumps(result, ensure_ascii=False, default=str),
            )
        ]

    return server


async def serve_mcp_stdio(db_path: str = "") -> None:
    """Run the governed OpenCLAWN MCP server over stdio."""
    cfg = replace(CONFIG, db_path=db_path or CONFIG.db_path)
    db = create_database_manager(cfg)
    await db.run_migration("migrations/001_initial.sql")
    try:
        server = build_mcp_server(db, config=cfg)
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )
    finally:
        await close_shared_http_client()
        await db.close()
