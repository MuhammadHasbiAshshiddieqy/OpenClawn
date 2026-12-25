"""A2A (Agent-to-Agent) protocol helpers — Agent Card & task envelope builder."""

import tomllib
from pathlib import Path

from infra.config import AppConfig
from infra.version import APP_VERSION
from roles.registry import available_roles

A2A_PROTOCOL_VERSION = "0.2"


def build_agent_card(
    base_url: str,
    config: AppConfig,
    roles_dir: str = "roles",
) -> dict:
    """Bangun Agent Card publik read-only (tanpa secret/PII) dari `roles/*/soul.toml`."""
    skills: list[dict] = []
    for role in available_roles(roles_dir):
        soul_path = Path(roles_dir) / role / "soul.toml"
        name = role.upper()
        desc = f"OpenCLAWN {role} role agent"
        try:
            with soul_path.open("rb") as f:
                soul = tomllib.load(f)
            meta = soul.get("meta") or {}
            name = meta.get("name") or name
            desc = meta.get("description") or desc
            allowed = soul.get("tools", {}).get("allowed", [])
        except OSError:
            allowed = []
        skills.append(
            {
                "id": role,
                "name": name,
                "description": desc,
                "tags": ["openclawn", role],
                "examples": [],
                "inputModes": ["text/plain"],
                "outputModes": ["text/plain", "application/json"],
                "toolCount": len(allowed),
            }
        )

    schemes: list[str] = []
    if config.auth_active:
        schemes.append("sessionCookie")
    if config.a2a_token:
        schemes.append("bearer")
    if not schemes:
        schemes.append("none")

    clean_base = base_url.rstrip("/")
    return {
        "name": "OpenCLAWN",
        "description": "Self-hosted AI agent control plane with policy-before-dispatch, HITL approvals, and immutable audit evidence.",
        "url": f"{clean_base}/a2a/tasks/send",
        "version": APP_VERSION,
        "protocolVersion": A2A_PROTOCOL_VERSION,
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": True,
        },
        "authentication": {"schemes": schemes},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": skills,
    }


def extract_a2a_request(payload: dict) -> tuple[bool, str | int | None, str, str, str | None]:
    """Parse payload JSON-RPC 2.0 (`tasks/send`) atau flat JSON.

    Return `(is_jsonrpc, rpc_id, role, prompt, task_id)`.
    """
    is_jsonrpc = payload.get("jsonrpc") == "2.0"
    rpc_id = payload.get("id")
    if is_jsonrpc:
        method = payload.get("method")
        if method != "tasks/send":
            raise ValueError(f"unsupported A2A method: {method}")
        params = payload.get("params") or {}
        task_id = str(params.get("id") or "").strip() or None
        role = str(params.get("role") or (params.get("metadata") or {}).get("role") or "pm").strip()
        msg = params.get("message") or {}
        parts = msg.get("parts") or []
        prompt_parts = [
            str(p.get("text") or "")
            for p in parts
            if isinstance(p, dict) and p.get("text") is not None
        ]
        prompt = "\n".join(prompt_parts).strip() or str(params.get("prompt") or "").strip()
    else:
        task_id = str(payload.get("id") or "").strip() or None
        role = str(payload.get("role") or "pm").strip()
        prompt = str(payload.get("prompt") or payload.get("message") or "").strip()
    return is_jsonrpc, rpc_id, role, prompt, task_id


def format_a2a_task(
    task_id: str,
    state: str,
    role: str,
    text: str = "",
    error: str | None = None,
) -> dict:
    """Bangun representasi Task A2A standar."""
    a2a_state = {
        "completed": "completed",
        "failed": "failed",
        "running": "working",
        "pending": "submitted",
    }.get(state, state)
    out: dict = {
        "id": task_id,
        "status": {"state": a2a_state},
        "metadata": {"role": role},
    }
    if text:
        out["artifacts"] = [{"parts": [{"type": "text", "text": text}]}]
    if error:
        out["status"]["error"] = error
    return out
