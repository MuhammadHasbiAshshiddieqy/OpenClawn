"""Tool `build_sandbox_image` — bangun image sandbox khusus SATU proyek dengan
dependency Python di-*bake* saat `docker build` (§ Prioritas 8.3, keputusan
owner: opsi (a) — image kustom per-proyek, network hanya terbuka saat build,
BUKAN saat eksekusi kode sungguhan via code_run/shell_run).

Setelah tool ini sukses, `code_run`/`shell_run` OTOMATIS memakai image baru
untuk SISA sesi ini (`infra/sandbox_image.py::CURRENT_SANDBOX_IMAGE`,
dipulihkan lintas turn/restart dari `session_sandbox_image` — pola sama
folder kerja adaptif) — model TIDAK perlu memanggil tool lain untuk
"memilih" image.
"""

import asyncio
import re
import shlex

import infra.config as _infra_cfg
from infra.config import CONFIG
from infra.sandbox_image import CURRENT_SANDBOX_IMAGE, SessionSandboxImageStore
from infra.tenant import current_tenant_id
from infra.workspace import WorkspaceViolation, resolve_in_current_workspace
from tools.base import Tool
from tools.sandbox import SANDBOX_BUILD_TIMEOUT_SEC, DockerSandbox, SandboxUnavailable

_INITIAL_CONFIG = CONFIG


def _effective_config():
    return CONFIG if CONFIG is not _INITIAL_CONFIG else _infra_cfg.CONFIG


MAX_REQUIREMENTS_BYTES = 20_000
MAX_REQUIREMENTS_LINES = 200

# Audit 2026-09-25: allowlist bentuk baris — HANYA paket dari index by nama
# (PEP 508 tanpa URL): nama, extras, penentu versi, environment marker. Sebelumnya
# hanya baris berawalan "-" yang ditolak, sehingga `pkg @ https://...`,
# `https://.../x.whl`, `git+https://...`, path lokal & `file://` tetap diinstal
# saat build ber-network (bertentangan dengan klaim docstring di bawah).
_REQ_NAME_SPEC = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*"  # nama
    r"(\[[A-Za-z0-9._,\s-]+\])?"  # extras
    r"\s*((===|==|!=|<=|>=|~=|<|>)\s*[A-Za-z0-9.*+!_-]+"
    r"(\s*,\s*(===|==|!=|<=|>=|~=|<|>)\s*[A-Za-z0-9.*+!_-]+)*)?\s*$"
)
# `--hash` pin per baris adalah fitur KEAMANAN (pip --require-hashes) — diizinkan.
_HASH_OPT = re.compile(r"\s+--hash=sha(256|384|512):[0-9a-fA-F]+")


_STRICT_HASH_TOKEN = re.compile(r"^--hash=sha(256|384|512):[0-9a-fA-F]+$")


_COMMENT_RE = re.compile(r"(?:^|\s+)#.*$")


def _strip_comment(line: str) -> str:
    return _COMMENT_RE.sub("", line).strip()


def _requirement_line_ok(line: str) -> bool:
    if "\\" in line or "\x00" in line or "$" in line:
        return False
    body = _strip_comment(line)
    try:
        tokens = shlex.split(body)
    except ValueError:
        return False
    for tok in tokens:
        if "://" in tok or "@" in tok:
            return False
        if tok.startswith("-") and not _STRICT_HASH_TOKEN.match(tok):
            return False
    body = _HASH_OPT.sub("", " " + body).strip()
    spec, _, marker = body.partition(";")
    if "'" in spec or '"' in spec:
        return False
    if marker:
        if "://" in marker or "@" in marker or "\\" in marker:
            return False
        if re.search(r"(?:^|[\s\"'])--?[A-Za-z]", marker):
            return False
        try:
            m_tokens = shlex.split(marker)
        except ValueError:
            return False
        if any(t.startswith("-") for t in m_tokens):
            return False
    return bool(_REQ_NAME_SPEC.match(spec.strip()))


def _extract_package_name(line: str) -> str:
    body = _strip_comment(line)
    body = _HASH_OPT.sub("", " " + body).strip()
    spec, _, _ = body.partition(";")
    spec = spec.strip()
    m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)", spec)
    if not m:
        return ""
    return re.sub(r"[-_.]+", "-", m.group(1)).lower()


def _validate_requirements(content: str, *, allowlist: tuple[str, ...] | None = None) -> str | None:
    """Validasi ringan `requirements.txt` SEBELUM dipakai membangun image
    dengan network terbuka (§ residual risk, lihat docstring
    `DockerSandbox.build_project_image`). Return pesan error atau `None` bila lolos.

    Menolak baris yang diawali `-` (opsi pip: `-e`/`--index-url`/`-r`/`-c`/dst)
    — ini satu-satunya cara `requirements.txt` bisa mengalihkan sumber paket ke
    index pihak ketiga tak tepercaya atau instalasi VCS/lokal arbitrer. Paket
    dari PyPI resmi via nama biasa (`paket==1.2.3`) tetap bisa menjalankan kode
    arbitrer lewat `setup.py`/build backend-nya sendiri saat `pip install` —
    risiko inheren pip, TIDAK dihapus validasi ini, hanya dipersempit permukaannya.
    """
    if not content.strip():
        return "requirements.txt kosong — tidak ada yang perlu dibangun"
    if len(content.encode()) > MAX_REQUIREMENTS_BYTES:
        return f"requirements.txt melebihi {MAX_REQUIREMENTS_BYTES} byte"
    lines = content.splitlines()
    if len(lines) > MAX_REQUIREMENTS_LINES:
        return f"requirements.txt melebihi {MAX_REQUIREMENTS_LINES} baris"
    eff_allowlist = {
        re.sub(r"[-_.]+", "-", p.strip()).lower()
        for p in (
            allowlist if allowlist is not None else _effective_config().sandbox_build_allowlist
        )
        if p.strip()
    }
    valid_count = 0
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("-"):
            return f"baris opsi pip ditolak (tak diizinkan): '{stripped}'"
        if not _requirement_line_ok(stripped):
            return (
                f"baris ditolak: '{stripped}' — hanya paket index by nama/versi "
                "(tanpa URL, VCS, path lokal, variabel $, atau opsi pip selain --hash)"
            )
        if eff_allowlist:
            pkg = _extract_package_name(stripped)
            if pkg not in eff_allowlist:
                return f"paket '{pkg}' tidak ada dalam OPENCLAWN_SANDBOX_BUILD_ALLOWLIST"
        valid_count += 1
    if valid_count == 0:
        return "requirements.txt kosong — tidak ada paket valid untuk dibangun"
    return None


class BuildSandboxImageTool(Tool):
    """Bangun image sandbox proyek dari `requirements.txt` di workspace.

    SELALU butuh approval (CLAUDE.md §1, non-negotiable) — build-nya sendiri
    membuka network sementara, sama kelas sensitivitas dengan `code_run`
    (lihat `AgentLoop._TRUST_MODE_EXEMPT`, tak bisa dilewati trust mode).
    """

    name = "build_sandbox_image"
    requires_approval = True
    timeout_sec = SANDBOX_BUILD_TIMEOUT_SEC

    def __init__(self):
        self.sandbox = DockerSandbox()

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        path = (input_data.get("path") or "requirements.txt").strip()
        session_id = input_data.get("_session_id")
        try:
            safe = resolve_in_current_workspace(path, _effective_config().workspace_root)
        except WorkspaceViolation as e:
            return {"error": str(e)}
        try:
            st = safe.stat()
            if st.st_size > MAX_REQUIREMENTS_BYTES:
                return {"error": f"requirements.txt melebihi {MAX_REQUIREMENTS_BYTES} byte"}
            content = await asyncio.to_thread(safe.read_text, encoding="utf-8")
        except FileNotFoundError:
            return {"error": f"'{path}' tidak ditemukan di workspace"}
        except IsADirectoryError:
            return {"error": f"'{path}' adalah direktori, bukan file"}
        except (PermissionError, UnicodeDecodeError, OSError) as e:
            return {"error": f"Gagal membaca '{path}': {e}"}

        validation_err = _validate_requirements(content)
        if validation_err:
            return {"error": validation_err}

        tid = current_tenant_id(input_data.get("_tenant_id"))
        user_id = str(input_data.get("_user_id") or "default")
        role = str(input_data.get("_role") or "")
        try:
            result = await self.sandbox.build_project_image(content, tenant_id=tid)
        except SandboxUnavailable as e:
            return {"error": f"{e}. build_sandbox_image butuh Docker."}

        if result["ok"]:
            CURRENT_SANDBOX_IMAGE.set(result["image"])
            if db is not None and session_id:
                await SessionSandboxImageStore(db).set(
                    session_id,
                    result["image"],
                    tenant_id=tid,
                    owner_user_id=user_id,
                    role=role,
                )

        return result

    def schema(self) -> dict:
        return {
            "name": "build_sandbox_image",
            "description": (
                "Bangun image sandbox KHUSUS proyek ini dari requirements.txt di "
                "workspace — dependency di-install SEKALI SAAT BUILD (network hanya "
                "terbuka di situ), lalu code_run/shell_run otomatis memakai image ini "
                "untuk SISA sesi (tanpa network saat eksekusi, seperti biasa). "
                "Pakai ini SEBELUM code_run bila proyek butuh paket di luar numpy/pandas."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "Path requirements.txt relatif ke workspace. "
                            "Default 'requirements.txt'."
                        ),
                    },
                },
                "required": [],
            },
        }
