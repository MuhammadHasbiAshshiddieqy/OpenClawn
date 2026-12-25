"""Tool pencarian: glob (cari file by pattern) + grep (cari teks di file).

Keduanya pure-Python & dibatasi ke workspace — tidak butuh shell, tidak menyentuh
host, lebih mudah dipanggil model lokal ketimbang menyusun perintah `find`/`grep`.
"""

import asyncio
import os
from pathlib import Path

import regex

from infra.config import CONFIG
from infra.workspace import WorkspaceViolation, is_sensitive_path, resolve_in_current_workspace
from tools.base import Tool

MAX_GLOB_RESULTS = 200
MAX_GREP_MATCHES = 100
# Folder yang dilewati saat scan rekursif — hemat waktu & hindari noise.
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"}
# Audit produksi 2026-08-02 (CLAUDE.md §7 Pengecualian sadar #5): batas waktu
# regex PER BARIS — pattern catastrophic-backtracking (ReDoS) dari argumen LLM
# bisa macetkan proses tanpa ini. `regex` module (bukan stdlib `re`) dipakai
# karena punya parameter timeout= native; stdlib re tak punya mekanisme untuk
# menginterupsi regex CPU-bound yang sedang jalan sama sekali.
GREP_LINE_TIMEOUT_SEC = 1.0


def _safe_file(p: Path, root: Path) -> bool:
    """True bila `p` file biasa yang target NYATA-nya (setelah ikuti symlink) masih
    di dalam root dan bukan file credential/data internal.

    Audit 2026-09-25 (#10): sebelumnya grep/glob membuka symlink apa adanya —
    `notes.txt -> ~/.aws/credentials` di repo tak tepercaya terbaca lewat grep
    (tanpa approval) padahal file_read sudah benar menolaknya. Diverifikasi via
    reproduksi sebelum diperbaiki."""
    try:
        if not p.is_file():
            return False
        real = p.resolve()
    except (OSError, RuntimeError):
        return False
    if real != root and root not in real.parents:
        return False
    return not is_sensitive_path(real)


_MAX_GREP_FILE_BYTES = 2 * 1024 * 1024


def _iter_files(root: Path, base: Path | str):
    """Yield file di dalam root (mendukung path tunggal maupun direktori)."""
    target = Path(base) if isinstance(base, Path) else (root / base if base else root)
    if not target.exists():
        return
    if target.is_file():
        if _safe_file(target, root):
            yield target
        return
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        cur = Path(dirpath)
        for name in sorted(filenames):
            p = cur / name
            if _safe_file(p, root):
                yield p


class GlobTool(Tool):
    name = "glob"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        pattern = (input_data.get("pattern") or "").strip()
        sub = (input_data.get("path") or "").strip()
        if not pattern:
            return {"error": "pattern wajib diisi (mis. '*.py' atau '**/test_*.py')"}
        try:
            root = resolve_in_current_workspace(".", CONFIG.workspace_root)
            base = resolve_in_current_workspace(sub, CONFIG.workspace_root) if sub else root
        except WorkspaceViolation as e:
            return {"error": str(e)}

        # Audit 2026-09-25: scan filesystem sinkron dipindah ke thread — sebelumnya
        # glob di folder besar membekukan event loop (semua request user lain ikut
        # macet selama scan).
        return await asyncio.to_thread(_glob_sync, root, base, pattern)

    def schema(self) -> dict:
        return {
            "name": "glob",
            "description": (
                "Cari file berdasarkan pola nama (glob) di dalam workspace. "
                "Contoh pattern: '*.py' (di root), '**/*.py' (rekursif), 'src/**/test_*.py'. "
                "Pakai ini untuk menemukan file sebelum membacanya dengan file_read."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Pola glob, mis. '**/*.py'"},
                    "path": {
                        "type": "string",
                        "description": "Subfolder awal (opsional, default seluruh workspace).",
                    },
                },
                "required": ["pattern"],
            },
        }


def _glob_sync(root: Path, base: Path, pattern: str) -> dict:
    try:
        matches = []
        for p in base.glob(pattern):
            if any(part in SKIP_DIRS for part in p.parts):
                continue
            # Pattern berisi '..' bisa menunjuk ke luar root — lewati, jangan bocorkan.
            if not _safe_file(p, root):
                continue
            try:
                rel = p.absolute().relative_to(root)
            except ValueError:
                continue
            if ".." in rel.parts:
                continue
            matches.append(str(rel))
            if len(matches) >= MAX_GLOB_RESULTS:
                break
        return {"matches": sorted(matches), "count": len(matches)}
    except (OSError, ValueError, NotImplementedError) as e:
        # NotImplementedError: pathlib menolak pattern absolut ("/etc/*").
        return {"error": f"Glob gagal: {e}"}


def _grep_sync(root: Path, base: Path | str, compiled) -> dict:
    matches: list[dict] = []
    for p in _iter_files(root, base):
        try:
            if p.stat().st_size > _MAX_GREP_FILE_BYTES:
                continue
            with open(p, encoding="utf-8", errors="strict") as f:
                for lineno, line in enumerate(f, 1):
                    try:
                        hit = compiled.search(line, timeout=GREP_LINE_TIMEOUT_SEC)
                    except TimeoutError:
                        # Audit produksi 2026-08-02: pattern catastrophic-
                        # backtracking (ReDoS) terdeteksi — hentikan SELURUH
                        # pencarian, bukan cuma lewati baris ini (pattern yang
                        # sama akan lambat lagi di baris berikutnya, jadi
                        # lanjut scan tetap DoS agregat walau tiap panggilan
                        # individual dibatasi).
                        return {
                            "error": (
                                "Regex terlalu lambat pada satu baris (kemungkinan "
                                "catastrophic backtracking) — pencarian dihentikan."
                            )
                        }
                    if hit:
                        matches.append(
                            {
                                "file": str(p.relative_to(root)),
                                "line": lineno,
                                "text": line.rstrip("\n")[:300],
                            }
                        )
                        if len(matches) >= MAX_GREP_MATCHES:
                            return {
                                "matches": matches,
                                "count": len(matches),
                                "truncated": True,
                            }
        except (UnicodeDecodeError, PermissionError, OSError):
            continue  # lewati file binary/tak terbaca
    return {"matches": matches, "count": len(matches), "truncated": False}


class GrepTool(Tool):
    name = "grep"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        pattern = input_data.get("pattern") or ""
        sub = (input_data.get("path") or "").strip()
        case_insensitive = bool(input_data.get("case_insensitive", False))
        if not pattern:
            return {"error": "pattern (regex) wajib diisi"}
        try:
            flags = regex.IGNORECASE if case_insensitive else 0
            compiled = regex.compile(pattern, flags)
        except regex.error as e:
            return {"error": f"Regex tidak valid: {e}"}
        try:
            root = resolve_in_current_workspace(".", CONFIG.workspace_root)
            base = resolve_in_current_workspace(sub, CONFIG.workspace_root) if sub else root
        except WorkspaceViolation as e:
            return {"error": str(e)}

        # Audit 2026-09-25: scan sinkron di thread (lihat GlobTool).
        return await asyncio.to_thread(_grep_sync, root, base, compiled)

    def schema(self) -> dict:
        return {
            "name": "grep",
            "description": (
                "Cari teks/pola (regex) di dalam isi file pada workspace. "
                "Mengembalikan file, nomor baris, dan teks yang cocok. "
                "Pakai ini untuk menemukan di mana sebuah fungsi/variabel/string didefinisikan."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Pola regex yang dicari."},
                    "path": {
                        "type": "string",
                        "description": "Subfolder pencarian (opsional, default seluruh workspace).",
                    },
                    "case_insensitive": {
                        "type": "boolean",
                        "description": "Pencarian tanpa membedakan huruf besar/kecil.",
                    },
                },
                "required": ["pattern"],
            },
        }
