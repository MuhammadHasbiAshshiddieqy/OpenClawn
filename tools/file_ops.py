import asyncio
import hashlib
import shutil
from datetime import UTC, datetime
from pathlib import Path

import aiofiles

from infra.config import CONFIG
from infra.workspace import (
    WorkspaceViolation,
    contains_app_data,
    is_sensitive_path,
    resolve_in_current_workspace,
)
from tools.base import Tool

MAX_READ = CONFIG.tool_max_output
# read_many: batasi jumlah file per panggilan & porsi per file agar tidak membanjiri
# context (token-first §1.4). Total tetap dijepit jaring pengaman di _execute_tool.
MAX_FILES_PER_BATCH = 10
PER_FILE_BUDGET = 4_000


class FileReadTool(Tool):
    name = "file_read"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = input_data.get("path", "")
        if not path:
            return {"error": "path wajib diisi"}
        start_line = input_data.get("start_line")
        end_line = input_data.get("end_line")
        has_range = start_line is not None or end_line is not None
        if has_range:
            try:
                sl = int(start_line) if start_line is not None else 1
                el = int(end_line) if end_line is not None else 10_000_000
            except (ValueError, TypeError):
                return {"error": "start_line dan end_line harus berupa integer >= 1"}
            if sl < 1 or el < sl:
                return {"error": "Rentang baris tidak valid (wajib 1 <= start_line <= end_line)"}
        try:
            # Keamanan #1: tolak path di luar workspace (anti ../ & symlink).
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        try:
            if has_range:
                return await asyncio.to_thread(self._read_range_sync, safe, sl, el)
            # Baca dibatasi MAX_READ+1 char, BUKAN seluruh file dulu (audit produksi
            # 2026-07-30: file multi-GB di workspace sebelumnya dimuat penuh ke
            # memori sebelum dipotong). +1 char cukup untuk deteksi truncated
            # tanpa perlu tahu ukuran file sebenarnya.
            async with aiofiles.open(safe) as f:
                content = await f.read(MAX_READ + 1)
            truncated = len(content) > MAX_READ
            return {"content": content[:MAX_READ], "truncated": truncated}
        except FileNotFoundError:
            return {"error": f"File tidak ditemukan: {path}"}
        except IsADirectoryError:
            return {"error": f"'{path}' adalah direktori, bukan file. Gunakan list_dir."}
        except PermissionError:
            return {"error": f"Akses ditolak: {path}"}
        except UnicodeDecodeError:
            return {"error": f"File bukan teks (binary?): {path}"}

    @staticmethod
    def _read_range_sync(safe: Path, sl: int, el: int) -> dict:
        selected: list[str] = []
        acc_chars = 0
        total_lines = 0
        truncated = False
        with open(safe, encoding="utf-8", errors="strict") as f:
            for lineno, line in enumerate(f, 1):
                total_lines = lineno
                if lineno < sl:
                    continue
                if lineno > el:
                    break
                if acc_chars <= MAX_READ:
                    selected.append(line)
                    acc_chars += len(line)
                if acc_chars > MAX_READ:
                    truncated = True
                    break
        text = "".join(selected)
        actual_end = min(el, total_lines) if total_lines >= sl else sl - 1
        return {
            "content": text[:MAX_READ],
            "start_line": sl,
            "end_line": actual_end,
            "total_lines": total_lines,
            "truncated": truncated or len(text) > MAX_READ,
        }

    def schema(self) -> dict:
        return {
            "name": "file_read",
            "description": (
                "Baca isi file teks. Opsional start_line/end_line (1-indexed) untuk "
                "membaca sebagian file besar. Path relatif terhadap workspace; "
                "akses di luar workspace ditolak. Gunakan sebelum mengedit file."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {
                        "type": "integer",
                        "description": "Baris awal (1-indexed, opsional).",
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "Baris akhir (1-indexed, opsional).",
                    },
                },
                "required": ["path"],
            },
        }


class ReadManyTool(Tool):
    """Baca beberapa file dalam SATU panggilan → hemat tool hop & token vs N file_read.

    Tiap path divalidasi workspace-safe terpisah; satu file gagal tidak menggagalkan
    yang lain (kegagalan per-file dilaporkan, bukan exception). Read-only — tanpa approval.
    """

    name = "read_many"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        paths = input_data.get("paths")
        if not isinstance(paths, list) or not paths:
            return {"error": "paths wajib berupa list path (minimal satu)"}
        capped = paths[:MAX_FILES_PER_BATCH]
        files: list[dict] = []
        for path in capped:
            entry: dict = {"path": path}
            try:
                safe = resolve_in_current_workspace(str(path), CONFIG.workspace_root)
            except WorkspaceViolation as e:
                entry["error"] = str(e)
                files.append(entry)
                continue
            try:
                # Sama seperti FileReadTool: batasi bacaan per file, jangan muat
                # seluruh file dulu.
                async with aiofiles.open(safe) as f:
                    content = await f.read(PER_FILE_BUDGET + 1)
                entry["content"] = content[:PER_FILE_BUDGET]
                entry["truncated"] = len(content) > PER_FILE_BUDGET
            except FileNotFoundError:
                entry["error"] = "tidak ditemukan"
            except (IsADirectoryError, PermissionError, UnicodeDecodeError) as e:
                entry["error"] = type(e).__name__
            files.append(entry)
        return {
            "files": files,
            "count": len(files),
            "skipped": max(0, len(paths) - len(capped)),
        }

    def schema(self) -> dict:
        return {
            "name": "read_many",
            "description": (
                f"Baca beberapa file teks sekaligus (maks {MAX_FILES_PER_BATCH} per panggilan). "
                "Lebih efisien dari memanggil file_read berulang. Path relatif ke workspace; "
                "file di luar workspace ditolak. Tiap file dipotong agar context tetap ringkas."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Daftar path file relatif ke workspace.",
                    }
                },
                "required": ["paths"],
            },
        }


class FileWriteTool(Tool):
    name = "file_write"
    requires_approval = True  # tool destruktif — memodifikasi filesystem user

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = input_data.get("path", "")
        content = input_data.get("content", "")
        if not path:
            return {"error": "path wajib diisi"}
        if not isinstance(content, str):
            return {"error": "content harus string"}
        try:
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root, write=True)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        try:
            # Buat folder induk bila belum ada (masih dalam workspace — sudah divalidasi).
            safe.parent.mkdir(parents=True, exist_ok=True)
            async with aiofiles.open(safe, "w") as f:
                await f.write(content)
            return {"ok": True, "path": str(safe), "bytes": len(content)}
        except PermissionError:
            return {"error": f"Akses ditolak: {path}"}
        except IsADirectoryError:
            return {"error": f"'{path}' adalah direktori."}
        except OSError as e:
            return {"error": f"Gagal menulis {path}: {e}"}

    def schema(self) -> dict:
        return {
            "name": "file_write",
            "description": (
                "Tulis (atau timpa) seluruh isi file. Untuk perubahan kecil pada file "
                "yang sudah ada, lebih baik gunakan file_edit. Path dibatasi ke workspace. "
                "SELALU butuh persetujuan user."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        }


class FileEditTool(Tool):
    """Edit parsial: ganti `old_string` jadi `new_string` di file yang sudah ada.

    Lebih aman & hemat token dari file_write untuk perubahan kecil. `old_string`
    harus cocok PERSIS dan unik (kecuali replace_all) agar tidak salah edit.
    """

    name = "file_edit"
    requires_approval = True  # destruktif — memodifikasi file

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = input_data.get("path", "")
        old = input_data.get("old_string", "")
        new = input_data.get("new_string", "")
        replace_all = bool(input_data.get("replace_all", False))
        if not path:
            return {"error": "path wajib diisi"}
        if not old:
            return {"error": "old_string wajib diisi (teks yang akan diganti)"}
        if old == new:
            return {"error": "old_string dan new_string identik — tidak ada perubahan"}
        try:
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root, write=True)
        except WorkspaceViolation as e:
            return {"error": str(e)}

        try:
            if safe.stat().st_size > 10 * 1024 * 1024:
                return {"error": "File terlalu besar untuk file_edit (maks 10 MiB)"}
            async with aiofiles.open(safe) as f:
                content = await f.read()
        except FileNotFoundError:
            return {"error": f"File tidak ditemukan: {path}"}
        except IsADirectoryError:
            return {"error": f"'{path}' adalah direktori, bukan file."}
        except (PermissionError, UnicodeDecodeError, OSError) as e:
            return {"error": f"Gagal membaca {path}: {e}"}

        count = content.count(old)
        if count == 0:
            return {"error": "old_string tidak ditemukan di file (harus cocok persis)"}
        if count > 1 and not replace_all:
            return {
                "error": (
                    f"old_string muncul {count}x — tidak unik. Perpanjang konteksnya agar "
                    "unik, atau set replace_all=true untuk mengganti semua."
                )
            }

        updated = content.replace(old, new) if replace_all else content.replace(old, new, 1)
        try:
            async with aiofiles.open(safe, "w") as f:
                await f.write(updated)
        except (PermissionError, OSError) as e:
            return {"error": f"Gagal menulis {path}: {e}"}
        return {"ok": True, "path": str(safe), "replacements": count if replace_all else 1}

    def schema(self) -> dict:
        return {
            "name": "file_edit",
            "description": (
                "Ganti potongan teks di file yang sudah ada (edit parsial). "
                "old_string harus cocok PERSIS dengan isi file dan unik (kecuali replace_all). "
                "Baca file dulu dengan file_read agar old_string tepat. Path dibatasi ke workspace. "
                "SELALU butuh persetujuan user."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_string": {"type": "string", "description": "Teks lama (cocok persis)."},
                    "new_string": {"type": "string", "description": "Teks pengganti."},
                    "replace_all": {
                        "type": "boolean",
                        "description": "Ganti semua kemunculan, bukan hanya yang pertama.",
                    },
                },
                "required": ["path", "old_string", "new_string"],
            },
        }


class FileAppendTool(Tool):
    """Tambah konten ke akhir file (buat jika belum ada). Destruktif → approval."""

    name = "file_append"
    requires_approval = True

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = input_data.get("path", "")
        content = input_data.get("content", "")
        if not path:
            return {"error": "path wajib diisi"}
        if not isinstance(content, str) or not content:
            return {"error": "content wajib diisi"}
        try:
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root, write=True)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        try:
            safe.parent.mkdir(parents=True, exist_ok=True)
            async with aiofiles.open(safe, "a") as f:
                await f.write(content)
            return {"ok": True, "path": str(safe), "appended": len(content)}
        except PermissionError:
            return {"error": f"Akses ditolak: {path}"}
        except IsADirectoryError:
            return {"error": f"'{path}' adalah direktori."}
        except OSError as e:
            return {"error": f"Gagal menambah ke {path}: {e}"}

    def schema(self) -> dict:
        return {
            "name": "file_append",
            "description": (
                "Tambahkan konten ke AKHIR file tanpa menimpa isi lama (buat file bila belum ada). "
                "Cocok untuk log/catatan. Path dibatasi ke workspace. SELALU butuh persetujuan user."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        }


class ApplyPatchTool(Tool):
    """Multi-edit atomik: beberapa (old→new) dalam satu file sekaligus.

    Atomik: bila SALAH SATU edit tidak cocok/tidak unik, TIDAK ada yang ditulis.
    Mencegah file setengah ter-edit. Destruktif → approval.
    """

    name = "apply_patch"
    requires_approval = True

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = input_data.get("path", "")
        edits = input_data.get("edits")
        if not path:
            return {"error": "path wajib diisi"}
        if not isinstance(edits, list) or not edits:
            return {"error": "edits wajib berupa list non-kosong [{old_string,new_string}]"}
        try:
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root, write=True)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        try:
            if safe.stat().st_size > 10 * 1024 * 1024:
                return {"error": "File terlalu besar untuk apply_patch (maks 10 MiB)"}
            async with aiofiles.open(safe) as f:
                content = await f.read()
        except FileNotFoundError:
            return {"error": f"File tidak ditemukan: {path}"}
        except IsADirectoryError:
            return {"error": f"'{path}' adalah direktori, bukan file."}
        except (PermissionError, UnicodeDecodeError, OSError) as e:
            return {"error": f"Gagal membaca {path}: {e}"}

        # Validasi SEMUA edit dulu (atomik) sebelum menulis apa pun.
        working = content
        for i, ed in enumerate(edits):
            if not isinstance(ed, dict):
                return {"error": f"edit #{i + 1}: harus objek {{old_string, new_string}}"}
            old = ed.get("old_string", "")
            new = ed.get("new_string", "")
            if not old:
                return {"error": f"edit #{i + 1}: old_string kosong"}
            cnt = working.count(old)
            if cnt == 0:
                return {
                    "error": f"edit #{i + 1}: old_string tidak ditemukan (mungkin sudah diubah edit sebelumnya)"
                }
            if cnt > 1:
                return {
                    "error": f"edit #{i + 1}: old_string muncul {cnt}x — tidak unik, perpanjang konteks"
                }
            working = working.replace(old, new, 1)

        try:
            async with aiofiles.open(safe, "w") as f:
                await f.write(working)
        except (PermissionError, OSError) as e:
            return {"error": f"Gagal menulis {path}: {e}"}
        return {"ok": True, "path": str(safe), "edits_applied": len(edits)}

    def schema(self) -> dict:
        return {
            "name": "apply_patch",
            "description": (
                "Terapkan beberapa edit (old_string→new_string) ke SATU file secara atomik. "
                "Setiap old_string harus cocok persis & unik. Bila ada satu yang gagal, "
                "tidak ada perubahan ditulis (file tidak setengah ter-edit). "
                "Pakai untuk beberapa perubahan sekaligus di file yang sama. Path dibatasi ke "
                "workspace. SELALU butuh persetujuan user."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "edits": {
                        "type": "array",
                        "description": "Daftar edit, tiap item {old_string, new_string}.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_string": {"type": "string"},
                                "new_string": {"type": "string"},
                            },
                            "required": ["old_string", "new_string"],
                        },
                    },
                },
                "required": ["path", "edits"],
            },
        }


class FileDeleteTool(Tool):
    """Hapus satu file atau direktori kosong di dalam workspace. Destruktif → approval."""

    name = "file_delete"
    requires_approval = True

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or "").strip()
        if not path:
            return {"error": "path wajib diisi"}
        try:
            root = resolve_in_current_workspace(".", CONFIG.workspace_root)
            raw_p = Path(path)
            raw_candidate = raw_p if raw_p.is_absolute() else (root / raw_p)
            parent_resolved = raw_candidate.parent.resolve()
            if parent_resolved != root and root not in parent_resolved.parents:
                raise WorkspaceViolation(f"Path '{path}' di luar workspace.")
            if is_sensitive_path(parent_resolved):
                raise WorkspaceViolation(f"Akses ke '{path}' ditolak: path sensitif.")
            if raw_candidate.is_symlink():
                raw_candidate.unlink()
                return {"ok": True, "deleted": str(raw_candidate)}
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root, write=True)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        except (ValueError, OSError, RuntimeError) as e:
            return {"error": f"Gagal memvalidasi {path}: {e}"}
        if safe == root:
            return {"error": "Menghapus root workspace ditolak"}
        if contains_app_data(safe):
            return {"error": f"Akses ke '{path}' ditolak: direktori memuat data internal aplikasi."}
        if not safe.exists():
            return {"error": f"Path tidak ditemukan: {path}"}
        try:
            if safe.is_dir():
                if any(safe.iterdir()):
                    return {
                        "error": (
                            "Direktori tidak kosong — hanya file atau direktori kosong "
                            "yang boleh dihapus"
                        )
                    }
                safe.rmdir()
            else:
                safe.unlink()
            return {"ok": True, "deleted": str(safe)}
        except PermissionError:
            return {"error": f"Akses ditolak: {path}"}
        except OSError as e:
            return {"error": f"Gagal menghapus {path}: {e}"}

    def schema(self) -> dict:
        return {
            "name": "file_delete",
            "description": (
                "Hapus satu file atau direktori kosong di dalam workspace. "
                "Menolak menghapus root workspace maupun direktori berisi file. "
                "SELALU butuh persetujuan user."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        }


class FileMoveTool(Tool):
    """Pindahkan atau ganti nama file/folder di dalam workspace. Destruktif → approval."""

    name = "file_move"
    requires_approval = True

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        source = (input_data.get("source") or "").strip()
        destination = (input_data.get("destination") or "").strip()
        overwrite = bool(input_data.get("overwrite", False))
        if not source or not destination:
            return {"error": "source dan destination wajib diisi"}
        try:
            root = resolve_in_current_workspace(".", CONFIG.workspace_root)
            raw_src_p = Path(source)
            raw_src = raw_src_p if raw_src_p.is_absolute() else (root / raw_src_p)
            src_parent = raw_src.parent.resolve()
            if src_parent != root and root not in src_parent.parents:
                raise WorkspaceViolation(f"Path '{source}' di luar workspace.")
            src_is_link = raw_src.is_symlink()
            src = (
                raw_src
                if src_is_link
                else resolve_in_current_workspace(source, CONFIG.workspace_root, write=True)
            )
            dst = resolve_in_current_workspace(destination, CONFIG.workspace_root, write=True)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        except (ValueError, OSError, RuntimeError) as e:
            return {"error": f"Gagal memvalidasi path: {e}"}
        if src == root:
            return {"error": "Memindahkan root workspace ditolak"}
        if not src_is_link and contains_app_data(src):
            return {
                "error": f"Akses ke '{source}' ditolak: direktori memuat data internal aplikasi."
            }
        if not src_is_link and not src.exists():
            return {"error": f"Source tidak ditemukan: {source}"}
        if dst.exists() and not overwrite:
            return {
                "error": f"Destination sudah ada: {destination} (set overwrite=true untuk menimpa)"
            }
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists() and overwrite and dst.is_file():
                dst.unlink()
            await asyncio.to_thread(shutil.move, str(src), str(dst))
            return {"ok": True, "source": str(src), "path": str(dst)}
        except PermissionError:
            return {"error": "Akses ditolak saat memindahkan file"}
        except (shutil.Error, OSError) as e:
            return {"error": f"Gagal memindahkan: {e}"}

    def schema(self) -> dict:
        return {
            "name": "file_move",
            "description": (
                "Pindahkan atau ganti nama file/folder di dalam workspace. "
                "Keduanya wajib berada di dalam workspace. Menolak menimpa tujuan "
                "kecuali overwrite=true. SELALU butuh persetujuan user."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Path asal relatif ke workspace."},
                    "destination": {
                        "type": "string",
                        "description": "Path tujuan relatif ke workspace.",
                    },
                    "overwrite": {
                        "type": "boolean",
                        "description": "Timpa bila file tujuan sudah ada.",
                    },
                },
                "required": ["source", "destination"],
            },
        }


_INFO_MAX_LINE_BYTES = 2 * 1024 * 1024
_INFO_MAX_HASH_BYTES = 5 * 1024 * 1024


def _file_info_sync(safe: Path, orig_path: str) -> dict:
    if not safe.exists():
        return {"exists": False, "path": orig_path}
    st = safe.stat()
    is_dir = safe.is_dir()
    info: dict = {
        "exists": True,
        "path": str(safe),
        "type": "dir" if is_dir else "file",
        "size_bytes": st.st_size,
        "modified_at": datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat(),
    }
    if not is_dir:
        if st.st_size <= _INFO_MAX_LINE_BYTES:
            try:
                with open(safe, encoding="utf-8", errors="strict") as f:
                    info["line_count"] = sum(1 for _ in f)
            except (UnicodeDecodeError, OSError):
                info["line_count"] = None
        if st.st_size <= _INFO_MAX_HASH_BYTES:
            h = hashlib.sha256()
            with open(safe, "rb") as f:
                for chunk in iter(lambda: f.read(65536), b""):
                    h.update(chunk)
            info["sha256"] = h.hexdigest()
    return info


class FileInfoTool(Tool):
    """Metadata file/direktori (ukuran, waktu ubah, jumlah baris, sha256) tanpa muat isi penuh."""

    name = "file_info"
    requires_approval = False

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or "").strip()
        if not path:
            return {"error": "path wajib diisi"}
        try:
            safe = resolve_in_current_workspace(path, CONFIG.workspace_root)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        try:
            return await asyncio.to_thread(_file_info_sync, safe, path)
        except OSError as e:
            return {"error": f"Gagal membaca metadata {path}: {e}"}

    def schema(self) -> dict:
        return {
            "name": "file_info",
            "description": (
                "Cek metadata file/folder dalam workspace (tipe, ukuran byte, waktu ubah ISO UTC, "
                "jumlah baris untuk file teks <= 2 MiB, dan sha256 untuk file <= 5 MiB)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        }
