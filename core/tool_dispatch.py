"""Helper murni tool dispatch yang diekstrak dari `core/agent_loop.py`.

Berisi validasi input, format parameter/hasil tool, pratinjau approval HITL,
cek allow-list soul.toml, guard privasi/eksfiltrasi, truncator output, dan
detektor loop panggilan tool berulang. Semua simbol dire-export oleh
`core/agent_loop.py` untuk kompatibilitas mundur penuh.
"""

import difflib
import json

from infra.workspace import WorkspaceViolation, is_sensitive_name, resolve_in_workspace
from tools.web import uses_vault_credential

# Tool yang menulis/menimpa file di workspace — sukses dari salah satu ini memicu
# AgentEvent(type="file_created") agar UI bisa menawarkan link download.
_FILE_WRITE_TOOLS = frozenset(
    {"file_write", "file_edit", "file_append", "apply_patch", "file_move", "doc_write", "pdf_write"}
)

# Tool yang TIDAK PERNAH boleh dilewati oleh AgentConfig.trust_mode — approval-nya
# adalah aturan keras CLAUDE.md §1 ("code_run → True selalu").
_TRUST_MODE_EXEMPT = frozenset({"code_run", "build_sandbox_image", "sandbox_persist_enable"})

# Keputusan 2026-09-26 ("lethal trifecta"): tool pembaca data privat menandai
# turn "tercemar"; setelah itu tool kanal keluar (_EXFIL_TOOLS) wajib approval.
_PRIVATE_DATA_TOOLS = frozenset(
    {
        "file_read",
        "read_many",
        "file_info",
        "list_dir",
        "dir_tree",
        "glob",
        "grep",
        "pdf_read",
        "doc_read",
        "csv_query",
        "diff_text",
        "db_query",
        "memory_search",
        "shell_run",
        "code_run",
        "git_diff",
        "git_log",
        "git_status",
    }
)
_EXFIL_TOOLS = frozenset({"web_fetch", "web_search", "http_request"})

# Read-only, side-effect-free tools safe to execute concurrently within a single
# LLM hop when policy allows and no approval/taint boundary is crossed.
_PARALLEL_SAFE_TOOLS = frozenset(
    {
        "file_read",
        "read_many",
        "file_info",
        "list_dir",
        "dir_tree",
        "glob",
        "grep",
        "pdf_read",
        "doc_read",
        "csv_query",
        "json_query",
        "diff_text",
        "datetime_now",
        "calc",
        "memory_search",
        "git_status",
        "git_diff",
        "git_log",
        "web_search",
        "web_fetch",
    }
)

# Audit 2026-09-26: batas pratinjau input tool di kartu approval.
APPROVAL_PREVIEW_MAX_CHARS = 4000
_LOOP_THRESHOLD = 2


def _reads_private_data(name: str) -> bool:
    return name in _PRIVATE_DATA_TOOLS or name.startswith("mcp__")


def can_parallelize_tool_batch(
    names: list[str],
    policy_actions: list[str],
    requires_approval_flags: list[bool],
) -> bool:
    """Return True only when an entire multi-tool hop can safely run in parallel.

    Preserves the lethal-trifecta taint guard: if a batch mixes any private-data
    reader with any outbound exfil tool (e.g. `file_read` + `web_fetch`), keep it
    sequential so taint marks the turn before `web_fetch` runs.
    """
    if len(names) < 2:
        return False
    if len(policy_actions) != len(names) or len(requires_approval_flags) != len(names):
        return False
    if any(n not in _PARALLEL_SAFE_TOOLS for n in names):
        return False
    if any(requires_approval_flags):
        return False
    if any(act != "allow" for act in policy_actions):
        return False
    if any(_reads_private_data(n) for n in names) and any(n in _EXFIL_TOOLS for n in names):
        return False
    return True


def _trust_mode_exempt(name: str, tool_input: dict, tenant_id: str | None = None) -> bool:
    """True bila panggilan ini TAK boleh dilewati trust mode."""
    if name in _TRUST_MODE_EXEMPT:
        return True
    if name.startswith("mcp__"):
        return True
    if name.startswith("custom__"):
        from tools import resolve_tool

        tool_obj = resolve_tool(name, tenant_id)
        if tool_obj is not None and callable(getattr(tool_obj, "uses_vault_credential", None)):
            if tool_obj.uses_vault_credential():
                return True
    return name == "http_request" and uses_vault_credential(tool_input)


def _format_tool_params(tool_name: str, params: dict) -> str:
    """Buat label ringkas 'tool_name(param=value)' untuk action chip di UI."""
    key_map = {
        "list_dir": "path",
        "dir_tree": "path",
        "file_read": "path",
        "file_write": "path",
        "file_delete": "path",
        "file_move": "destination",
        "file_info": "path",
        "doc_read": "path",
        "csv_query": "path",
        "memory_write": "fact",
        "calc": "expression",
        "diff_text": "path_a",
        "datetime_now": "timezone",
        "shell_run": "command",
        "web_fetch": "url",
        "code_run": "code",
        "ask_user": "question",
        "spawn_subagent": "label",
    }
    key = key_map.get(tool_name)
    if key and key in params:
        val = str(params[key])
        if len(val) > 60:
            val = "…" + val[-57:]
        return f"{tool_name}({val})"
    return tool_name


def build_approval_diff(tool_name: str, tool_input: dict, workspace_root: str | None = None) -> str:
    """Bangun unified diff aman untuk tool penulis file di kartu approval HITL."""
    if not isinstance(tool_input, dict):
        return ""
    if tool_name == "apply_patch":
        patch = str(tool_input.get("patch") or "").strip()
        if not patch:
            return ""
        return patch[:APPROVAL_PREVIEW_MAX_CHARS]
    if tool_name not in ("file_edit", "file_write", "file_append", "file_delete"):
        return ""
    rel_path = str(tool_input.get("path") or "").strip()
    if not rel_path or is_sensitive_name(rel_path):
        return ""
    if not workspace_root:
        from infra.config import CONFIG

        workspace_root = CONFIG.workspace_root
    try:
        resolved = resolve_in_workspace(rel_path, workspace_root)
    except (WorkspaceViolation, ValueError, OSError):
        return ""
    if is_sensitive_name(resolved.name):
        return ""

    old_text = ""
    if resolved.is_file():
        try:
            raw = resolved.read_bytes()
            if b"\x00" in raw[:1024]:
                return ""
            old_text = raw.decode("utf-8", errors="replace")
        except OSError:
            return ""

    if tool_name == "file_edit":
        needle = str(tool_input.get("old_text") or tool_input.get("old_string") or "")
        repl = str(tool_input.get("new_text") or tool_input.get("new_string") or "")
        if not needle or needle not in old_text:
            return ""
        new_text = old_text.replace(needle, repl, 1)
    elif tool_name == "file_write":
        new_text = str(tool_input.get("content") or "")
    elif tool_name == "file_append":
        new_text = old_text + str(tool_input.get("content") or "")
    elif tool_name == "file_delete":
        if not resolved.is_file():
            return ""
        new_text = ""
    else:
        return ""

    diff_lines = list(
        difflib.unified_diff(
            old_text.splitlines(),
            new_text.splitlines(),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            lineterm="",
        )
    )
    if not diff_lines:
        return ""
    text = "\n".join(diff_lines)
    if len(text) > APPROVAL_PREVIEW_MAX_CHARS:
        extra = len(text) - APPROVAL_PREVIEW_MAX_CHARS
        text = text[:APPROVAL_PREVIEW_MAX_CHARS] + f"\n…[dipotong, {extra} char lagi]"
    return text


def approval_preview(
    tool_input: dict, tool_name: str = "", workspace_root: str | None = None
) -> str:
    """Input tool lengkap (diff + JSON rapi) untuk ditampilkan di kartu approval HITL.

    Field internal berawalan `_` (disuntik AgentLoop) dibuang."""
    visible = {k: v for k, v in (tool_input or {}).items() if not str(k).startswith("_")}
    diff_text = build_approval_diff(tool_name, visible, workspace_root) if tool_name else ""
    body = json.dumps(visible, ensure_ascii=False, indent=2, default=str)
    text = f"--- DIFF PREVIEW ---\n{diff_text}\n\n{body}" if diff_text else body
    if len(text) > APPROVAL_PREVIEW_MAX_CHARS:
        extra = len(text) - APPROVAL_PREVIEW_MAX_CHARS
        text = text[:APPROVAL_PREVIEW_MAX_CHARS] + f"\n…[dipotong, {extra} char lagi]"
    return text


def _format_tool_result(tool_name: str, result: dict) -> str:
    """Ubah hasil tool jadi teks yang JELAS untuk model, bukan repr dict Python."""
    if not isinstance(result, dict):
        return str(result)
    if result.get("error"):
        return f"ERROR: {result['error']}"
    if tool_name in _FILE_WRITE_TOOLS and result.get("ok") and result.get("path"):
        return (
            f"SUCCESS: file written to {result['path']} "
            f"({result.get('bytes', result.get('appended', result.get('replacements', 0)))} bytes). "
            "The file is now saved. Do NOT write it again — report completion to the user."
        )
    if result.get("ok"):
        return "SUCCESS: " + ", ".join(f"{k}={v}" for k, v in result.items() if k != "ok")
    return str(result)


def _validate_tool_input(tool, input_data: dict) -> str | None:
    """Validasi ringan input vs `input_schema` tool (required fields ada & tak kosong)."""
    try:
        schema = tool.schema().get("input_schema", {})
    except Exception:  # noqa: BLE001 — schema rusak tak boleh menjatuhkan eksekusi
        return None
    if not isinstance(input_data, dict):
        return f"Input untuk '{tool.name}' harus objek, bukan {type(input_data).__name__}"
    required = schema.get("required", [])
    missing = [f for f in required if input_data.get(f) in (None, "")]
    if missing:
        return f"Tool '{tool.name}' butuh field: {', '.join(missing)}"
    return None


def _soul_allows_tool(soul: dict, name: str) -> bool:
    """Cek `[tools] allowed` di satu soul.toml dict (mendukung wildcard MCP & custom)."""
    allowed = soul.get("tools", {}).get("allowed", [])
    if name in allowed:
        return True
    if name.startswith(("mcp__", "custom__")):
        for pat in allowed:
            if pat in ("mcp__*", "custom__*") and name.startswith(pat[:-1]):
                return True
            if pat.endswith("*") and name.startswith(pat[:-1]):
                return True
    return False


def truncate_tool_output(result: dict, limit: int) -> dict:
    """Potong field teks maupun dict/list bersarang ke `limit` char (token-first §1.4)."""
    if not isinstance(result, dict):
        return result
    out: dict = {}
    for k, v in result.items():
        if isinstance(v, str):
            text = v
        elif isinstance(v, (dict, list, tuple)):
            text = json.dumps(v, ensure_ascii=False, default=str)
            if len(text) <= limit:
                out[k] = v
                continue
        else:
            out[k] = v
            continue
        if len(text) > limit:
            out[k] = text[:limit] + f"\n…[dipotong, {len(text) - limit} char lagi]"
        else:
            out[k] = v
    return out


class ToolLoopDetector:
    """Detektor panggilan tool berulang (input identik atau tulis path sama)."""

    def __init__(self, exact_threshold: int = _LOOP_THRESHOLD, write_threshold: int = 1):
        self.exact_threshold = exact_threshold
        self.write_threshold = write_threshold
        self._last_call: tuple[str, str] | None = None
        self._repeat_count = 0
        self._last_write_target: tuple[str, str] | None = None
        self._write_repeat_count = 0

    def check(self, tool_name: str, tool_input: dict) -> tuple[str | None, int]:
        """Return `(reason, count)` bila terdeteksi loop, atau `(None, 0)` bila aman."""
        call_key = (tool_name, repr(sorted(tool_input.items())))
        if call_key == self._last_call:
            self._repeat_count += 1
            if self._repeat_count >= self.exact_threshold:
                return ("tool_loop_detected", self._repeat_count + 1)
        else:
            self._repeat_count = 0
        self._last_call = call_key

        if tool_name in _FILE_WRITE_TOOLS:
            write_target = (tool_name, str(tool_input.get("path", "")))
            if write_target == self._last_write_target and write_target[1]:
                self._write_repeat_count += 1
                if self._write_repeat_count >= self.write_threshold:
                    return ("tool_loop_detected_same_path", self._write_repeat_count + 1)
            else:
                self._write_repeat_count = 0
            self._last_write_target = write_target
        return (None, 0)
