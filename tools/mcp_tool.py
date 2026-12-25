"""Bungkus tool MCP eksternal sebagai `Tool` OpenCLAWN.

Kunci integrasi aman: tool MCP TIDAK mendapat jalur istimewa. Ia menjadi subclass
`Tool` biasa di `TOOL_REGISTRY` yang sama, sehingga otomatis melewati SEMUA pagar
yang ada: izin per-role (`_tool_allowed`), validasi schema, telemetri, timeout, dan
— yang terpenting — `requires_approval`.

KEAMANAN (§1): tool dari server eksternal = TAK TERKENDALI → `requires_approval=True`
SELALU (HITL). Di mode autopilot otomatis jadi proposal (tak pernah eksekusi senyap).
Nama di-prefix `mcp__<server>__<tool>` agar tak bentrok dengan tool bawaan & jelas
asalnya bagi user yang meng-approve.
"""

from core.mcp_client import MCPClient, MCPToolSpec
from core.mcp_gateway import MCP_GATEWAY
from infra.tenant import current_tenant_id
from tools.base import Tool

# Prefix nama agar tool MCP selalu dapat dibedakan dari 40 tool bawaan.
MCP_PREFIX = "mcp__"


def mcp_tool_name(server: str, tool: str) -> str:
    """Nama terdaftar untuk tool MCP: `mcp__<server>__<tool>`."""
    return f"{MCP_PREFIX}{server}__{tool}"


class MCPTool(Tool):
    """Adapter: satu tool MCP → antarmuka `Tool`. SELALU butuh approval (§1)."""

    # Server eksternal tak terkendali → wajib HITL. Tidak bisa di-override.
    requires_approval = True

    def __init__(self, spec: MCPToolSpec, client: MCPClient, tenant_id: str = "default"):
        self._spec = spec
        self._client = client
        self.tenant_id = (tenant_id or "default").strip() or "default"
        self.name = mcp_tool_name(spec.server, spec.name)

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        if current_tenant_id(input_data.get("_tenant_id")) != self.tenant_id:
            return {"error": f"MCP tool '{self.name}' bukan milik tenant aktif"}
        role = input_data.get("_role")
        policy_engine = input_data.get("_policy_engine")
        allowed_tools = input_data.get("_allowed_tools_override")
        approval_granted = input_data.get("_approval_granted")
        args = {k: v for k, v in input_data.items() if not k.startswith("_")}
        return await MCP_GATEWAY.call(
            self._spec.server,
            self.name,
            self._spec.name,
            args,
            self._client,
            role=role,
            policy_engine=policy_engine,
            allowed_tools=allowed_tools,
            approval_granted=approval_granted,
            tenant_id=self.tenant_id,
        )

    def schema(self) -> dict:
        # Schema dari server MCP, dipakai LLM untuk memanggil + divalidasi AgentLoop.
        desc = self._spec.description or f"Tool MCP dari server '{self._spec.server}'."
        return {
            "name": self.name,
            "description": f"[MCP:{self._spec.server}] {desc} (butuh persetujuan)",
            "input_schema": self._spec.input_schema or {"type": "object", "properties": {}},
        }
