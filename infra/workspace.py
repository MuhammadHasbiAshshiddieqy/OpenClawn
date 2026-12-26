"""Workspace guard — batasi akses filesystem tool ke satu folder kerja.

Keamanan #1: tool file (read/write/edit/glob/grep/list_dir) TIDAK boleh menyentuh
file di luar `workspace_root`. Penyerang (atau model yang halusinasi) bisa mencoba
keluar lewat `../../etc/passwd` atau symlink yang menunjuk ke luar — keduanya
dipatahkan dengan me-`resolve()` path (collapse `..` + follow symlink) lalu
memastikan hasilnya masih di dalam root yang sudah di-resolve.

Modul ini sengaja kecil & tanpa dependency OpenCLAWN selain stdlib, agar mudah
diaudit dan dipakai ulang oleh semua tool.

Working directory ADAPTIF per-sesi (§ user request, ala Claude Code/OpenClaw):
`CONFIG.workspace_root` tetap default global (env var, cocok localhost/single
folder), tapi tiap turn AgentLoop bisa menyetel `CURRENT_WORKSPACE_ROOT`
(`contextvars.ContextVar`) ke folder pilihan user untuk SESI itu. Semua tool
(`tools/file_ops.py` dll.) memanggil `CONFIG.workspace_root` langsung — mengubah
signature `Tool.execute()` di ~15 file demi ini terlalu invasif. ContextVar
menghindari itu: aman untuk request konkuren (tiap request py context sendiri,
tak saling menimpa seperti mutable global biasa) TANPA mengubah satu pun tool.
"""

import contextvars
import re
from collections.abc import Sequence
from pathlib import Path

import infra.config as _config_mod
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.tenant import current_tenant_id

# Audit 2026-09-25 (#1, kritis): folder kerja pilihan user (UI field ATAU tool
# set_workdir) SEBELUMNYA boleh folder MANA PUN — termasuk `/`. Di deployment
# multi-user itu berarti user login mana pun (bahkan viewer) bisa membaca
# `/proc/self/environ` (semua API key + OPENCLAWN_ENCRYPTION_KEY) lewat
# file_read tanpa approval, atau mengunduh DB seluruh tenant lewat
# /workspace/download. Sekarang dibatasi ke allowlist root (lihat
# `default_workdir_roots`) — tetap lebih longgar dari resolve_in_workspace
# (banyak root, bukan satu), tapi tak lagi tanpa batas.

# None → pakai CONFIG.workspace_root (perilaku lama, tak ada perubahan). Diisi
# oleh AgentLoop.run() dari AgentConfig.workspace_override (kalau user mengisi
# field folder kerja di UI) sebelum tool loop berjalan.
CURRENT_WORKSPACE_ROOT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "CURRENT_WORKSPACE_ROOT", default=None
)

# Allowlist root folder kerja untuk turn yang sedang berjalan. None → default
# config (`default_workdir_roots(CONFIG)`). Diisi AgentLoop.run() dari
# AgentConfig.workdir_roots — web/main.py menghitungnya per-request dari RBAC
# (non-admin saat auth aktif → tuple kosong = tak boleh pindah folder sama
# sekali). Subtask Task Graph mewarisi nilai ini otomatis (create_task menyalin
# context), jadi member tak bisa melebarkan akses lewat subtask.
CURRENT_WORKDIR_ROOTS: contextvars.ContextVar[tuple[str, ...] | None] = contextvars.ContextVar(
    "CURRENT_WORKDIR_ROOTS", default=None
)

# Audit 2026-09-25 (#3): nama file/folder yang berisi credential — ditolak oleh
# SEMUA tool file (read/write/grep/glob/download) dan di-mask di sandbox
# shell_run. Sebelumnya workspace default `.` (root repo) membuat `.env` bisa
# dibaca file_read TANPA approval lalu dikirim keluar lewat web_fetch (juga
# tanpa approval) — satu prompt injection cukup untuk mencuri semua API key.
_SENSITIVE_NAMES = frozenset(
    {
        ".ssh",
        ".aws",
        ".gnupg",
        ".docker",
        ".kube",
        ".netrc",
        ".pgpass",
        ".git-credentials",
        ".npmrc",
        ".pypirc",
        "openclawn-docker-certs",
    }
)
_ENV_TEMPLATE_NAMES = frozenset({".env.example", ".env.sample", ".env.template"})
_APP_WRITE_PROTECTED_DIRS = frozenset(
    {
        "roles",
        "core",
        "security",
        "web",
        "infra",
        "tools",
        "memory",
        "migrations",
        "scripts",
    }
)
_APP_WRITE_PROTECTED_FILES = frozenset(
    {
        "pyproject.toml",
        "Dockerfile.role",
        "Dockerfile.sandbox",
        "docker-compose.yml",
        "docker-compose.sandbox.yml",
        "docker-entrypoint.sh",
    }
)
_SAFE_WS_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9._-]")


class WorkspaceViolation(Exception):
    """Di-raise saat path keluar dari workspace root."""


def is_sensitive_name(name: str) -> bool:
    """True bila satu komponen path adalah file/folder credential yang dikenal."""
    n = name.lower()
    if n in _SENSITIVE_NAMES:
        return True
    if n == ".env" or (n.startswith(".env.") and n not in _ENV_TEMPLATE_NAMES):
        return True
    return False


def _app_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _app_data_files(config: AppConfig) -> set[Path]:
    """File data internal aplikasi (DB SQLite + WAL/SHM + anchor audit) — isinya
    seluruh tenant, tak boleh dibaca lewat tool agent walau ada di workspace."""
    files: set[Path] = set()
    if config.db_path and config.db_path != ":memory:":
        db = Path(config.db_path).resolve()
        files |= {db, Path(f"{db}-wal"), Path(f"{db}-shm"), Path(f"{db}-journal")}
    if config.audit_anchor_path:
        files.add(Path(config.audit_anchor_path).resolve())
    return files


def _app_data_backup_dir(config: AppConfig) -> Path | None:
    if config.db_path and config.db_path != ":memory:":
        return Path(config.db_path).resolve().parent / "backups"
    return None


def _current_config() -> AppConfig:
    # Dibaca saat dipanggil (bukan diikat saat import) — config bisa di-reload
    # (test web, atau reload proses) tanpa modul ini memegang objek basi.
    return _config_mod.CONFIG


def is_sensitive_path(path: Path, config: AppConfig | None = None) -> bool:
    """True bila `path` (absolut, sudah di-resolve) menunjuk ke credential atau
    file data internal. Memeriksa SEMUA komponen path, bukan cuma nama akhir —
    `~/.ssh/config` dan `proj/.env.local` sama-sama ditolak."""
    if any(is_sensitive_name(part) for part in path.parts):
        return True
    cfg = config or _current_config()
    if path in _app_data_files(cfg):
        return True
    if cfg.db_path and cfg.db_path != ":memory:":
        db_parent = Path(cfg.db_path).resolve().parent
        backup_dir = db_parent / "backups"
        if _within(path, backup_dir):
            return True
        if path.parent == db_parent and path.name.lower().endswith(
            (".db", ".db-wal", ".db-shm", ".db-journal")
        ):
            return True
    return False


def is_write_protected_path(path: Path, config: AppConfig | None = None) -> bool:
    """True bila `path` (absolut, resolved) tidak boleh dimodifikasi tool tulis agent.

    Melindungi `.openclawn/` (cegah poisoning `.openclawn/context.md` lintas role/tenant)
    dan file sumber/konfigurasi/roles di install root OpenClawn (`roles/*/soul.toml`,
    `core/`, `security/`, `web/`, manifest Docker/pyproject).
    """
    _ = config
    if any(part == ".openclawn" for part in path.parts):
        return True
    app_root = _app_root()
    if _within(path, app_root) and path != app_root:
        rel = path.relative_to(app_root)
        if rel.parts and rel.parts[0] in _APP_WRITE_PROTECTED_DIRS:
            return True
        if len(rel.parts) == 1 and rel.parts[0] in _APP_WRITE_PROTECTED_FILES:
            return True
    return False


def contains_app_data(path: Path, config: AppConfig | None = None) -> bool:
    """True bila `path` sama dengan atau direktori induk dari file DB/anchor internal."""
    cfg = config or _current_config()
    protected = _app_data_files(cfg)
    if any(path == p or path in p.parents for p in protected):
        return True
    backup_dir = _app_data_backup_dir(cfg)
    if backup_dir is not None and (path == backup_dir or path in backup_dir.parents):
        return True
    return False


def isolated_workspace_root(
    base_root: str,
    *,
    tenant_id: str,
    role: str,
    isolate_agents: bool = False,
    create: bool = True,
) -> str:
    """Return an isolated per-tenant (and optionally per-role) workspace directory.

    For `tenant_id == 'default'` with `isolate_agents=False`, returns `base_root`
    unchanged so local single-user dev and existing tests remain compatible.
    """
    tid = current_tenant_id(tenant_id)
    if tid == "default" and not isolate_agents:
        return base_root
    safe_tid = _SAFE_WS_SEGMENT_RE.sub("_", tid).strip("._") or "default"
    safe_role = _SAFE_WS_SEGMENT_RE.sub("_", (role or "default").strip()).strip("._") or "default"
    target = Path(base_root).resolve() / ".openclawn_workspaces" / safe_tid / safe_role
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return str(target)


def default_workdir_roots(config: AppConfig | None = None) -> tuple[str, ...]:
    """Allowlist root folder kerja bila tak ada yang lebih spesifik.

    - auth AKTIF (multi-user) → SELALU tuple kosong kecuali di-inject eksplisit
      oleh caller admin host via `AgentConfig.workdir_roots`.
    - auth NONAKTIF + `config.workdir_allowed_roots` diisi → pakai allowlist itu.
    - Kosong + auth NONAKTIF (localhost single-user) → home user + workspace default.
    """
    config = config or _current_config()
    if config.auth_active:
        return ()
    if config.workdir_allowed_roots:
        return tuple(config.workdir_allowed_roots)
    return (str(Path.home()), config.workspace_root)


def effective_workdir_roots() -> tuple[str, ...]:
    """Allowlist yang berlaku untuk turn ini (ContextVar bila diset, else default)."""
    roots = CURRENT_WORKDIR_ROOTS.get()
    return roots if roots is not None else default_workdir_roots()


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def resolve_in_workspace(candidate: str, workspace_root: str, *, write: bool = False) -> Path:
    """Resolve `candidate` dan pastikan tetap di dalam `workspace_root`.

    Mengembalikan `Path` absolut yang sudah di-resolve bila aman. Me-raise
    `WorkspaceViolation` bila path keluar dari root (lewat `..`, absolute path,
    atau symlink). `candidate` boleh relatif (diukur dari root) atau absolut.
    """
    if not candidate or not candidate.strip():
        raise WorkspaceViolation("path kosong")

    try:
        root = Path(workspace_root).resolve()
        raw = Path(candidate)
        base = raw if raw.is_absolute() else (root / raw)
        resolved = base.resolve()
    except (ValueError, OSError, RuntimeError) as exc:
        raise WorkspaceViolation(f"Path '{candidate}' tidak valid: {exc}") from exc

    if not _within(resolved, root):
        raise WorkspaceViolation(
            f"Path '{candidate}' di luar workspace. Akses dibatasi ke '{root}'."
        )
    # Audit 2026-09-25 (#3): credential & DB internal tak pernah boleh disentuh
    # tool agent, walau secara fisik ada di dalam workspace.
    if is_sensitive_path(resolved):
        raise WorkspaceViolation(
            f"Akses ke '{candidate}' ditolak: file credential/data internal dilindungi."
        )
    if write and is_write_protected_path(resolved):
        raise WorkspaceViolation(
            f"Akses tulis ke '{candidate}' ditolak: path internal/konfigurasi aplikasi dilindungi."
        )
    return resolved


def effective_workspace_root(config_default: str) -> str:
    """`CURRENT_WORKSPACE_ROOT` bila diset (folder pilihan user untuk sesi ini),
    kalau tidak `config_default` (CONFIG.workspace_root, perilaku lama)."""
    override = CURRENT_WORKSPACE_ROOT.get()
    return override if override else config_default


def resolve_in_current_workspace(
    candidate: str, config_default: str, *, write: bool = False
) -> Path:
    """`resolve_in_workspace` tapi root-nya ikut `effective_workspace_root` —
    dipakai tool file (`tools/file_ops.py` dll.) menggantikan pemanggilan
    `resolve_in_workspace(path, CONFIG.workspace_root)` langsung, agar folder
    kerja per-sesi (§ working directory adaptif) otomatis terpakai tanpa
    mengubah signature `Tool.execute()`."""
    return resolve_in_workspace(candidate, effective_workspace_root(config_default), write=write)


def validate_workdir_candidate(
    raw: str, allowed_roots: Sequence[str] | None = None
) -> tuple[str | None, str | None]:
    """Validasi folder kerja pilihan user SEBELUM dipakai sebagai workspace root —
    fail-closed: path tak lolos TIDAK PERNAH diteruskan ke ContextVar/DB. Return
    `(resolved_path, None)` bila valid, `(None, error_message)` bila tidak.

    Dipakai DUA jalur (§ working directory adaptif + § user request "pindah
    direktori dinamis lewat chat"): field UI (`web/main.py` § `GET /workdir/check`,
    `/chat/stream`) dan tool `set_workdir` (`tools/workspace_tool.py`) — satu
    sumber kebenaran agar keduanya konsisten.

    `allowed_roots` None → `effective_workdir_roots()` (ContextVar turn ini atau
    default config). Folder harus berada DI DALAM salah satu root (audit
    2026-09-25 #1) dan bukan folder credential (`.ssh`, `.aws`, ...).
    """
    raw = (raw or "").strip()
    if not raw:
        return None, None  # kosong = tak ada override, bukan error
    try:
        p = Path(raw).expanduser().resolve(strict=True)
    except (ValueError, OSError, RuntimeError):
        return None, f"Folder '{raw}' tidak ditemukan atau tidak bisa diakses."
    if not p.is_dir():
        return None, f"'{raw}' bukan direktori."

    roots = tuple(allowed_roots) if allowed_roots is not None else effective_workdir_roots()
    if not roots:
        return None, (
            "Mengganti folder kerja tidak diizinkan di deployment ini "
            "(minta admin mengisi OPENCLAWN_WORKDIR_ROOTS)."
        )
    resolved_roots = []
    for r in roots:
        try:
            resolved_roots.append(Path(r).expanduser().resolve())
        except (ValueError, OSError, RuntimeError):
            continue
    if not any(_within(p, root) for root in resolved_roots):
        return None, (
            f"Folder '{raw}' di luar area yang diizinkan "
            f"({', '.join(str(r) for r in resolved_roots)})."
        )
    if is_sensitive_path(p):
        return (
            None,
            f"Folder '{raw}' berisi credential dan tidak boleh dipakai sebagai folder kerja.",
        )
    return str(p), None


class SessionWorkspaceStore:
    """Folder kerja aktif per-sesi, tersimpan di DB (§ user request: "pindah
    direktori secara dinamis" lewat chat, bukan cuma field UI sekali per-request).

    Terpisah dari `MemoryManager` (yang role-scoped) agar tool `set_workdir`
    (`tools/workspace_tool.py`) tak perlu import `memory/layers.py` — modul ini
    murni di atas `DatabaseManager`, sama pola `SettingsStore` (§ infra/settings.py).
    Satu baris per `session_id` (UPSERT): state "folder AKTIF sekarang", bukan riwayat.
    """

    def __init__(self, db: DatabaseManager):
        self.db = db

    async def get(
        self,
        session_id: str,
        *,
        tenant_id: str | None = None,
        role: str | None = None,
    ) -> str | None:
        tid = current_tenant_id(tenant_id)
        row = await self.db.fetchone(
            "SELECT workdir, tenant_id, role FROM session_workspace WHERE session_id=?",
            (session_id,),
        )
        if not row:
            return None
        row_tid = (row.get("tenant_id") or "default").strip() or "default"
        if row_tid != tid:
            return None
        row_role = (row.get("role") or "").strip()
        if role and row_role and row_role != role:
            return None
        return row["workdir"]

    async def set(
        self,
        session_id: str,
        workdir: str,
        *,
        tenant_id: str | None = None,
        role: str | None = None,
    ) -> None:
        tid = current_tenant_id(tenant_id)
        r = (role or "").strip()
        await self.db.execute(
            """INSERT INTO session_workspace (session_id, tenant_id, role, workdir) VALUES (?, ?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET workdir=excluded.workdir,
               tenant_id=excluded.tenant_id,
               role=CASE WHEN session_workspace.role='' THEN excluded.role ELSE session_workspace.role END,
               updated_at=CURRENT_TIMESTAMP
               WHERE session_workspace.tenant_id=excluded.tenant_id""",
            (session_id, tid, r, workdir),
        )
