"""Tool `spawn_subagent`: delegasi subtask terisolasi ke satu atau beberapa subagent paralel.

Keamanan & governance:
- Depth dibatasi keras (`MAX_SUBAGENT_DEPTH = 2`) agar tidak pernah terjadi rekursi tak terbatas.
- Child selalu berjalan dengan `autopilot=True`, `trust_mode=False`, dan `persist_history=False`
  (sesi terisolasi `{parent}:sub:{sub_id}` sehingga transkrip tidak tercampur dan aksi destruktif
  menjadi proposal pending, tidak pernah dieksekusi diam-diam).
- `read_only=True` secara default (atau bila parent role = `security`) memaksa
  `allowed_tools_override=READ_ONLY_SUBAGENT_TOOLS` untuk mencegah eskalasi privilese.
"""

from __future__ import annotations

import asyncio
import time
import uuid

from infra.config import CONFIG
from infra.tenant import current_tenant_id
from roles.registry import available_roles
from tools.base import Tool

MAX_SUBAGENT_DEPTH = 2
MAX_PARALLEL_SUBAGENTS = 4
SUBAGENT_TIMEOUT_SEC = 90

READ_ONLY_SUBAGENT_TOOLS: frozenset[str] = frozenset(
    {
        "list_dir",
        "dir_tree",
        "file_info",
        "file_read",
        "read_many",
        "glob",
        "grep",
        "memory_search",
        "json_query",
        "csv_query",
        "web_search",
        "web_fetch",
        "git_status",
        "git_diff",
        "git_log",
        "pdf_read",
        "doc_read",
        "calc",
        "diff_text",
        "datetime_now",
        "ask_user",
        "todo_write",
        "report_blocker",
    }
)


def _normalize_requests(input_data: dict) -> tuple[list[dict] | None, str | None]:
    """Terima format tunggal `{role, task, ...}` atau batch `{tasks: [...]}`."""
    raw_tasks = input_data.get("tasks")
    if raw_tasks is not None:
        if not isinstance(raw_tasks, list) or not raw_tasks:
            return None, "tasks harus list berisi minimal 1 objek {role, task}"
        if len(raw_tasks) > MAX_PARALLEL_SUBAGENTS:
            return None, f"terlalu banyak subagent paralel (maks {MAX_PARALLEL_SUBAGENTS})"
        items = raw_tasks
    else:
        items = [input_data]

    known_roles = available_roles()
    normalized: list[dict] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            return None, f"subagent ke-{i} harus objek {{role, task}}"
        role = str(item.get("role") or "").strip()
        task = str(item.get("task") or "").strip()
        if not role or not task:
            return None, f"subagent ke-{i} wajib memiliki field 'role' dan 'task'"
        if role not in known_roles:
            return None, f"role subagent '{role}' tidak dikenal"
        label = str(item.get("label") or f"{role} subtask").strip()[:64]
        read_only = item.get("read_only")
        if read_only is None:
            read_only = True
        normalized.append(
            {
                "role": role,
                "task": task,
                "label": label,
                "read_only": bool(read_only),
            }
        )
    return normalized, None


def _build_subagent_loop(cfg, db):
    """Factory lokal untuk menghindari siklus impor `core.agent_loop` <-> `tools`."""
    from core.agent_loop import AgentLoop
    from security.approval import ApprovalGate

    return AgentLoop(cfg, db=db, config=CONFIG, approval=ApprovalGate(db, CONFIG))


class SpawnSubagentTool(Tool):
    name = "spawn_subagent"
    requires_approval = False
    timeout_sec = 180

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        session_id = str(input_data.get("_session_id") or "").strip()
        if not session_id:
            return {"error": "spawn_subagent butuh konteks sesi (internal)"}
        if db is None:
            return {"error": "spawn_subagent butuh database"}

        parent_depth = int(input_data.get("_subagent_depth") or 0)
        if parent_depth >= MAX_SUBAGENT_DEPTH:
            return {
                "error": (
                    f"Batas kedalaman subagent tercapai (max={MAX_SUBAGENT_DEPTH}). "
                    "Kerjakan task ini langsung tanpa spawn subagent baru."
                )
            }

        specs, err = _normalize_requests(input_data)
        if err or not specs:
            return {"error": err or "invalid subagent request"}

        parent_role = str(input_data.get("_role") or "")
        user_id = str(input_data.get("_user_id") or "default")
        access_role = input_data.get("_access_role")
        workspace_override = input_data.get("_workspace_override")
        workdir_roots = input_data.get("_workdir_roots")

        from core.agent_loop import AgentConfig
        from roles.registry import load_soul

        parent_allowed: frozenset[str] | None = None
        if parent_role:
            try:
                raw_allowed = (load_soul(parent_role).get("tools") or {}).get("allowed") or ()
                parent_allowed = (
                    frozenset(str(t) for t in raw_allowed) if raw_allowed else frozenset()
                )
            except (OSError, ValueError):
                parent_allowed = frozenset()

        caller_override = input_data.get("_allowed_tools_override")
        caller_override_set = (
            frozenset(str(t) for t in caller_override) if caller_override is not None else None
        )
        parent_tainted = bool(input_data.get("_private_data_read"))

        async def _run_one(spec: dict) -> dict:
            sub_id = uuid.uuid4().hex[:8]
            child_session = f"{session_id}:sub:{sub_id}"
            effective_read_only = bool(spec["read_only"] or parent_role == "security")
            if effective_read_only:
                base_allowed: frozenset[str] | None = (
                    (READ_ONLY_SUBAGENT_TOOLS & parent_allowed)
                    if parent_allowed is not None
                    else READ_ONLY_SUBAGENT_TOOLS
                )
            else:
                base_allowed = parent_allowed
            if caller_override_set is not None:
                allowed_override: frozenset[str] | None = (
                    (base_allowed & caller_override_set)
                    if base_allowed is not None
                    else caller_override_set
                )
            else:
                allowed_override = base_allowed
            cfg = AgentConfig(
                role=spec["role"],
                session_id=child_session,
                user_id=user_id,
                autopilot=True,
                trust_mode=False,
                persist_history=False,
                workspace_override=workspace_override,
                workdir_roots=workdir_roots,
                access_role=access_role,
                subagent_depth=parent_depth + 1,
                allowed_tools_override=allowed_override,
                tenant_id=current_tenant_id(input_data.get("_tenant_id")),
                initial_taint=parent_tainted,
                is_inter_agent_turn=True,
            )
            started = time.monotonic()
            content_parts: list[str] = []
            tool_calls = 0
            model = ""
            tokens_in = 0
            tokens_out = 0
            status = "done"
            error_msg = ""
            child_tainted = parent_tainted

            async def _drain() -> None:
                nonlocal tool_calls, model, tokens_in, tokens_out, child_tainted
                agent = _build_subagent_loop(cfg, db)
                try:
                    async for ev in agent.run(spec["task"]):
                        if ev.type == "token":
                            content_parts.append(ev.text)
                        elif ev.type == "status" and ev.text in (
                            "tool",
                            "tool_trusted",
                            "approval",
                        ):
                            tool_calls += 1
                        elif ev.type == "guardrail" and ev.replacement_text is not None:
                            content_parts.clear()
                            content_parts.append(ev.replacement_text)
                        elif ev.type == "usage" and isinstance(ev.usage, dict):
                            model = str(ev.usage.get("model") or model)
                            tokens_in += int(ev.usage.get("tokens_in") or 0)
                            tokens_out += int(ev.usage.get("tokens_out") or 0)
                finally:
                    if bool(getattr(agent, "_private_data_read", False)):
                        child_tainted = True

            try:
                await asyncio.wait_for(_drain(), timeout=SUBAGENT_TIMEOUT_SEC)
            except asyncio.TimeoutError:
                status = "timeout"
                error_msg = f"Subagent timeout setelah {SUBAGENT_TIMEOUT_SEC}s"
            except Exception as exc:  # noqa: BLE001 — degradasi anggun per subagent
                status = "error"
                error_msg = str(exc)

            latency_ms = int((time.monotonic() - started) * 1000)
            summary = "".join(content_parts).strip()
            if not summary and error_msg:
                summary = f"ERROR: {error_msg}"
            return {
                "sub_id": sub_id,
                "role": spec["role"],
                "label": spec["label"],
                "task": spec["task"],
                "read_only": effective_read_only,
                "status": status,
                "summary": summary[:4000],
                "model": model,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "latency_ms": latency_ms,
                "tool_calls": tool_calls,
                "_child_tainted": child_tainted,
                **({"error": error_msg} if error_msg else {}),
            }

        results = list(await asyncio.gather(*(_run_one(s) for s in specs)))
        any_tainted = any(r.pop("_child_tainted", False) for r in results)
        out: dict = {"ok": True, "subagents": results, "_private_data_read": any_tainted}
        if len(results) == 1:
            out["summary"] = results[0]["summary"]
        return out

    def schema(self) -> dict:
        return {
            "name": "spawn_subagent",
            "description": (
                "Spawn satu subagent (role + task) atau hingga 4 subagent paralel (tasks) "
                "dengan sesi terisolasi untuk membantu penelitian, review, atau analisis. "
                "Default read_only=True dan selalu berjalan di mode autopilot aman."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "role": {
                        "type": "string",
                        "description": "Role subagent untuk delegasi tunggal (pm/dev/qa/data/custom).",
                    },
                    "task": {
                        "type": "string",
                        "description": "Instruksi tugas jelas untuk subagent tunggal.",
                    },
                    "label": {
                        "type": "string",
                        "description": "Label singkat tampilan untuk trace card subagent (opsional).",
                    },
                    "read_only": {
                        "type": "boolean",
                        "description": "Default true — batasi subagent hanya ke tool baca/inspeksi.",
                    },
                    "tasks": {
                        "type": "array",
                        "description": "Daftar hingga 4 subtask paralel {role, task, label?, read_only?}.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "role": {"type": "string"},
                                "task": {"type": "string"},
                                "label": {"type": "string"},
                                "read_only": {"type": "boolean"},
                            },
                            "required": ["role", "task"],
                        },
                    },
                },
            },
        }
