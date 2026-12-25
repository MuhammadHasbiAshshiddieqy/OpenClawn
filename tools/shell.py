import asyncio
from pathlib import Path

from infra.config import CONFIG
from infra.workspace import (
    WorkspaceViolation,
    _within,
    effective_workspace_root,
    is_sensitive_path,
    resolve_in_current_workspace,
)
from tools.base import Tool
from tools.sandbox import DockerSandbox, SandboxUnavailable

MAX_CMD_LEN = 2000
_TREE_SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
}


class ShellRunTool(Tool):
    """Jalankan perintah shell read-only DI DALAM Docker sandbox.

    Keamanan #1: TIDAK ada eksekusi di host. Workspace di-mount read-only,
    --network none, non-root, no-new-privileges (lihat DockerSandbox._base_docker_args).
    Bila Docker tidak tersedia → gagal aman, bukan fallback ke host.

    requires_approval=False (§ user request otonomi): sandbox — bukan approval —
    adalah pertahanan di sini (CLAUDE.md §17, "Shield lapisan kosmetik, pertahanan
    utama = container isolation"). Command APA PUN yang dikirim ke sini secara fisik
    tak bisa menulis ke host maupun menjangkau network, jadi meminta approval manusia
    tidak menambah keamanan nyata — hanya gesekan untuk command read-only sehari-hari
    (grep/find/ls/git log). Beda dari code_run (TETAP selalu approval, CLAUDE.md §1 —
    aturan itu tidak disentuh oleh perubahan ini).
    """

    name = "shell_run"
    requires_approval = False

    def __init__(self):
        self.sandbox = DockerSandbox()

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        command = (input_data.get("command") or "").strip()
        if not command:
            return {"error": "command wajib diisi"}
        if len(command) > MAX_CMD_LEN:
            return {"error": f"command terlalu panjang (maks {MAX_CMD_LEN} karakter)"}
        try:
            return await self.sandbox.run_shell(
                command, effective_workspace_root(CONFIG.workspace_root)
            )
        except SandboxUnavailable as e:
            # Fail-safe: tidak ada Docker → tidak menjalankan apa pun di host.
            return {"error": f"{e}. shell_run butuh Docker dan tidak akan jalan di host."}
        except (WorkspaceViolation, ValueError) as e:
            return {"error": str(e)}

    def schema(self) -> dict:
        return {
            "name": "shell_run",
            "description": (
                "Jalankan perintah shell read-only (grep, find, ls, cat, git log, wc) "
                "di dalam sandbox terisolasi atas workspace. Filesystem read-only & tanpa "
                "network — tidak bisa memodifikasi file atau mengakses internet. "
                "Untuk membaca 1 file pakai file_read; untuk list folder pakai list_dir."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "Perintah shell read-only. Contoh: 'grep -rn TODO .' atau 'find . -name \"*.py\"'",
                    },
                },
                "required": ["command"],
            },
        }


def _list_dir_sync(p: Path, root: Path) -> dict:
    entries = []
    for child in sorted(p.iterdir()):
        try:
            resolved = child.resolve()
            if not _within(resolved, root) or is_sensitive_path(resolved):
                continue
        except (OSError, RuntimeError):
            continue
        entries.append({"name": child.name, "type": "dir" if child.is_dir() else "file"})
    return {"path": str(p), "entries": entries[:200], "truncated": len(entries) > 200}


class ListDirTool(Tool):
    """List isi direktori dalam workspace. Read-only, tidak butuh approval."""

    name = "list_dir"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or ".").strip()
        try:
            root = resolve_in_current_workspace(".", CONFIG.workspace_root)
            p = resolve_in_current_workspace(path, CONFIG.workspace_root)
        except WorkspaceViolation as e:
            return {"error": str(e)}

        if not p.exists():
            return {"error": f"Direktori tidak ditemukan: {path}"}
        if not p.is_dir():
            return {"error": f"Bukan direktori: {path}"}

        try:
            return await asyncio.to_thread(_list_dir_sync, p, root)
        except PermissionError:
            return {"error": f"Akses ditolak: {path}"}
        except OSError as e:
            return {"error": f"Gagal membaca direktori: {e}"}

    def schema(self) -> dict:
        return {
            "name": "list_dir",
            "description": (
                "List isi satu direktori (nama file + tipe), dibatasi ke workspace. "
                "Gunakan SEKALI per direktori — jangan panggil ulang dengan path yang sama. "
                "Setelah dapat daftar file, gunakan file_read untuk membaca isinya. "
                "Jika sudah punya daftarnya, langsung jawab tanpa memanggil tool ini lagi."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Path direktori relatif terhadap workspace. Default: root workspace.",
                    }
                },
                "required": [],
            },
        }


def _dir_tree_sync(base: Path, root: Path, max_depth: int, max_entries: int) -> dict:
    lines: list[str] = [f"{base.name or '.'}/"]
    count = 0
    truncated = False

    def _walk(cur: Path, depth: int, prefix: str) -> None:
        nonlocal count, truncated
        if depth > max_depth or truncated:
            return
        try:
            children = sorted(cur.iterdir(), key=lambda c: (not c.is_dir(), c.name.lower()))
        except (PermissionError, OSError):
            return
        safe_children: list[Path] = []
        for child in children:
            if child.name in _TREE_SKIP_DIRS:
                continue
            try:
                resolved = child.resolve()
                if not _within(resolved, root) or is_sensitive_path(resolved):
                    continue
            except (OSError, RuntimeError):
                continue
            safe_children.append(child)
        for idx, child in enumerate(safe_children):
            if count >= max_entries:
                truncated = True
                return
            is_last = idx == len(safe_children) - 1
            branch = "└── " if is_last else "├── "
            is_dir = child.is_dir()
            lines.append(f"{prefix}{branch}{child.name}{'/' if is_dir else ''}")
            count += 1
            if is_dir and not child.is_symlink() and depth < max_depth:
                ext = "    " if is_last else "│   "
                _walk(child, depth + 1, prefix + ext)

    _walk(base, 1, "")
    return {
        "path": str(base),
        "tree": "\n".join(lines),
        "entries": count,
        "truncated": truncated,
    }


class DirTreeTool(Tool):
    """Pohon direktori rekursif ringkas (pruning SKIP_DIRS & file sensitif)."""

    name = "dir_tree"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or ".").strip()
        try:
            root = resolve_in_current_workspace(".", CONFIG.workspace_root)
            base = resolve_in_current_workspace(path, CONFIG.workspace_root)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        if not base.exists():
            return {"error": f"Direktori tidak ditemukan: {path}"}
        if not base.is_dir():
            return {"error": f"Bukan direktori: {path}"}
        try:
            max_depth = max(1, min(6, int(input_data.get("max_depth") or 3)))
        except (ValueError, TypeError):
            max_depth = 3
        try:
            max_entries = max(1, min(300, int(input_data.get("max_entries") or 150)))
        except (ValueError, TypeError):
            max_entries = 150
        return await asyncio.to_thread(_dir_tree_sync, base, root, max_depth, max_entries)

    def schema(self) -> dict:
        return {
            "name": "dir_tree",
            "description": (
                "Tampilkan struktur pohon direktori workspace secara rekursif & ringkas "
                "(melewati .git, node_modules, .venv, __pycache__, serta file sensitif)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Subfolder awal (default '.')."},
                    "max_depth": {
                        "type": "integer",
                        "description": "Kedalaman maks (1..6, default 3).",
                    },
                    "max_entries": {
                        "type": "integer",
                        "description": "Maks entri (1..300, default 150).",
                    },
                },
                "required": [],
            },
        }
