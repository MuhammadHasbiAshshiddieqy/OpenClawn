from tools.base import Tool
from tools.file_ops import (
    ApplyPatchTool,
    FileAppendTool,
    FileDeleteTool,
    FileEditTool,
    FileInfoTool,
    FileMoveTool,
    FileReadTool,
    FileWriteTool,
    ReadManyTool,
)
from tools.web import HttpRequestTool, WebFetchTool, WebSearchTool
from tools.interaction import AskUserTool
from tools.code import CodeRunTool
from tools.sandbox_image import BuildSandboxImageTool
from tools.sandbox_persist import SandboxPersistEnableTool
from tools.shell import DirTreeTool, ListDirTool, ShellRunTool
from tools.search import GlobTool, GrepTool
from tools.document import DocReadTool, DocWriteTool, PdfReadTool, PdfWriteTool
from tools.data import CsvQueryTool, DbQueryTool, JsonQueryTool, MemorySearchTool, MemoryWriteTool
from tools.git import GitDiffTool, GitLogTool, GitStatusTool
from tools.todo import TodoWriteTool
from tools.task_graph_submit import TaskGraphSubmitTool
from tools.subagent import SpawnSubagentTool
from tools.blocker import ReportBlockerTool
from tools.workspace_tool import SetWorkdirTool
from tools.utility import CalcTool, DatetimeNowTool, DiffTextTool

TOOL_REGISTRY: dict[str, Tool] = {
    # filesystem (workspace-bounded)
    "file_read": FileReadTool(),
    "read_many": ReadManyTool(),
    "file_write": FileWriteTool(),
    "file_edit": FileEditTool(),
    "file_append": FileAppendTool(),
    "apply_patch": ApplyPatchTool(),
    "file_delete": FileDeleteTool(),
    "file_move": FileMoveTool(),
    "file_info": FileInfoTool(),
    "list_dir": ListDirTool(),
    "dir_tree": DirTreeTool(),
    "set_workdir": SetWorkdirTool(),
    "glob": GlobTool(),
    "grep": GrepTool(),
    "pdf_read": PdfReadTool(),
    "doc_read": DocReadTool(),
    "doc_write": DocWriteTool(),
    "pdf_write": PdfWriteTool(),
    # git (read-only, via sandbox)
    "git_status": GitStatusTool(),
    "git_diff": GitDiffTool(),
    "git_log": GitLogTool(),
    # eksekusi (sandboxed)
    "shell_run": ShellRunTool(),
    "code_run": CodeRunTool(),
    "build_sandbox_image": BuildSandboxImageTool(),
    "sandbox_persist_enable": SandboxPersistEnableTool(),
    # akses luar
    "web_fetch": WebFetchTool(),
    "web_search": WebSearchTool(),
    "http_request": HttpRequestTool(),
    # data & memori
    "db_query": DbQueryTool(),
    "csv_query": CsvQueryTool(),
    "memory_search": MemorySearchTool(),
    "memory_write": MemoryWriteTool(),
    "json_query": JsonQueryTool(),
    # utilitas
    "calc": CalcTool(),
    "diff_text": DiffTextTool(),
    "datetime_now": DatetimeNowTool(),
    # interaksi & manajemen
    "ask_user": AskUserTool(),
    "todo_write": TodoWriteTool(),
    "task_graph_submit": TaskGraphSubmitTool(),
    "spawn_subagent": SpawnSubagentTool(),
    "report_blocker": ReportBlockerTool(),
}


def resolve_tool(
    name: str,
    tenant_id: str | None = None,
    *,
    registry: dict[str, Tool] | None = None,
) -> Tool | None:
    """Resolve tool by bare name within `tenant_id`, preferring suffixed tenant registration."""
    from infra.tenant import current_tenant_id

    reg = TOOL_REGISTRY if registry is None else registry
    tid = current_tenant_id(tenant_id)
    if tid != "default":
        suffixed = reg.get(f"{name}@{tid}")
        if suffixed is not None:
            suff_tid = getattr(suffixed, "tenant_id", None)
            if suff_tid is None or suff_tid == tid:
                return suffixed
    tool = reg.get(name)
    if tool is None:
        return None
    tool_tid = getattr(tool, "tenant_id", None)
    if tool_tid is not None and tool_tid != tid:
        return None
    return tool
