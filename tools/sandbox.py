import asyncio
import hashlib
import os
import re
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlparse

import infra.config as _config_mod
from infra.config import CONFIG
from infra.logging import log
from infra.sandbox_image import effective_sandbox_image
from infra.sandbox_lifecycle import effective_persistent_container
from infra.tenant import current_tenant_id
from infra.workspace import WorkspaceViolation, _app_data_files, _within, is_sensitive_name

_INITIAL_CONFIG = CONFIG


def _effective_config():
    return CONFIG if CONFIG is not _INITIAL_CONFIG else _config_mod.CONFIG


# Spesifikasi sandbox code_run (keamanan WAJIB):
# - Tidak ada akses network (--network none)
# - Mount read-only kecuali /tmp yang writable & ephemeral
# - Timeout keras
# - Resource limit (memory, CPU)
# - Non-root user
# - Tidak ada akses ke host filesystem atau credential

SANDBOX_IMAGE = "openclawn-sandbox:latest"
SANDBOX_TIMEOUT_SEC = 30
SANDBOX_MEM_LIMIT = "256m"
SANDBOX_CPU_LIMIT = "0.5"

# § Prioritas 8.3 (sandbox proyek besar/kompleks, keputusan owner: opsi (a) —
# image kustom per-proyek dengan dependency di-bake saat docker build, network
# hanya terbuka DI SITU, bukan saat docker run eksekusi kode sungguhan).
SANDBOX_BUILD_TIMEOUT_SEC = 300
PROJECT_IMAGE_PREFIX = "openclawn-sandbox-proj"

# § IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3 (sandbox lifecycle,
# owner disetujui EKSPLISIT setelah trade-off keamanan dijelaskan — lihat
# infra/sandbox_lifecycle.py). Container/volume diberi nama DETERMINISTIK dari
# hash session_id (bukan random) — idempoten (panggilan create_persistent kedua
# untuk sesi yang sama menghasilkan nama yang sama, berguna untuk debugging via
# `docker ps`) dan menghindari perlu mem-parsing stdout `docker run` untuk id.
PERSISTENT_CONTAINER_PREFIX = "openclawn-persist"
PERSISTENT_TMPFS_SIZE = "64m"


# Audit 2026-09-25 (#3): batas pemindaian workspace saat mencari file credential
# untuk di-mask. Folder yang sama dilewati seperti tools/search.py (noise besar,
# bukan tempat .env). Batas atas mencegah scan workspace raksasa menunda tiap
# shell_run tanpa batas.
_MASK_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".tox"}
_MASK_MAX_DIRS = 5000
_MASK_MAX_ENTRIES = 100


_MAX_STDOUT_BYTES = 65_536
_MAX_STDERR_BYTES = 32_768


def _validate_mask_target(target: str) -> None:
    if ":" in target or "," in target or "\n" in target or "\x00" in target:
        raise ValueError(f"Sensitive path cannot be safely masked in Docker mount: {target!r}")


def _sensitive_masks(root: str) -> list[str]:
    """Argumen docker yang menutupi file/folder credential dan DB internal di dalam
    workspace (`/dev/null` untuk file, tmpfs kosong untuk folder) sebelum di-mount ke /work."""
    masks: list[str] = []
    seen_targets: set[str] = set()
    root_path = Path(root).resolve()

    def _mask_file(rel: str) -> None:
        target = "/work/" + os.path.normpath(rel)
        if target in seen_targets:
            return
        _validate_mask_target(target)
        seen_targets.add(target)
        masks.extend(["-v", f"/dev/null:{target}:ro"])

    def _mask_dir(rel: str) -> None:
        target = "/work/" + os.path.normpath(rel)
        if target in seen_targets:
            return
        _validate_mask_target(target)
        seen_targets.add(target)
        masks.extend(["--tmpfs", f"{target}:ro,size=1k"])

    # Always mask app SQLite DB / WAL / SHM / journal / audit anchor if inside workspace root.
    cfg = _config_mod.CONFIG
    if cfg.db_path and cfg.db_path != ":memory:":
        db_parent = Path(cfg.db_path).resolve().parent
        if _within(db_parent, root_path) and db_parent != root_path:
            _mask_dir(os.path.relpath(db_parent, root_path))
    for protected in sorted(_app_data_files(cfg)):
        if protected.exists() and _within(protected, root_path) and protected != root_path:
            _mask_file(os.path.relpath(protected, root_path))

    # Explicitly probe sensitive files inside skipped .git / top-level dirs.
    for rel_probe in (".git/config", ".git-credentials", ".npmrc", ".pypirc"):
        cand = root_path / rel_probe
        if cand.is_file():
            _mask_file(rel_probe)

    visited = 0
    for dirpath, dirnames, filenames in os.walk(root):
        visited += 1
        if visited > _MASK_MAX_DIRS or len(masks) >= _MASK_MAX_ENTRIES * 2:
            log.warning("sandbox_mask_scan_exceeded", root=root, dirs=visited)
            raise WorkspaceViolation(
                "Workspace terlalu besar atau memiliki terlalu banyak file sensitif untuk di-mask dengan aman di sandbox."
            )
        rel_dir = os.path.relpath(dirpath, root)
        keep = []
        for d in dirnames:
            if d in _MASK_SKIP_DIRS:
                continue
            if is_sensitive_name(d):
                _mask_dir(os.path.join(rel_dir, d))
                continue  # jangan turun ke dalam folder yang sudah ditutup
            keep.append(d)
        dirnames[:] = keep
        for f in filenames:
            if is_sensitive_name(f):
                _mask_file(os.path.join(rel_dir, f))
    return masks


async def _remove_container_quietly(name: str | None) -> None:
    if not name:
        return
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "rm",
            "-f",
            name,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        except BaseException:  # noqa: BLE001 — cleanup best-effort
            await _kill_quietly(proc)
    except Exception:  # noqa: BLE001 — cleanup best-effort
        pass


async def _read_stream_capped(stream, max_bytes: int) -> bytes:
    buf = bytearray()
    while True:
        chunk = await stream.read(8192)
        if not chunk:
            break
        remaining = max_bytes - len(buf)
        if remaining > 0:
            buf.extend(chunk[:remaining])
    return bytes(buf)


async def _communicate_capped(
    proc,
    timeout: float,
    *,
    max_stdout: int = _MAX_STDOUT_BYTES,
    max_stderr: int = _MAX_STDERR_BYTES,
    container_name: str | None = None,
) -> tuple[bytes, bytes]:
    stdout_stream = getattr(proc, "stdout", None)
    stderr_stream = getattr(proc, "stderr", None)
    has_stream_readers = isinstance(stdout_stream, asyncio.StreamReader) and isinstance(
        stderr_stream, asyncio.StreamReader
    )

    try:
        if has_stream_readers:

            async def _collect():
                out, err = await asyncio.gather(
                    _read_stream_capped(stdout_stream, max_stdout),
                    _read_stream_capped(stderr_stream, max_stderr),
                )
                await proc.wait()
                return out, err

            return await asyncio.wait_for(_collect(), timeout=timeout)
        return await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        await _kill_quietly(proc)
        await _remove_container_quietly(container_name)
        raise
    except BaseException:
        await _kill_quietly(proc)
        try:
            await asyncio.shield(_remove_container_quietly(container_name))
        except Exception:  # noqa: BLE001
            pass
        raise


async def _kill_quietly(proc) -> None:
    """Matikan proses docker client yang melewati timeout — sebelumnya dibiarkan
    hidup (dan container-nya tetap jalan) setelah wait_for menyerah."""
    try:
        proc.kill()
        await proc.wait()
    except (ProcessLookupError, AttributeError, TypeError):
        pass
    except Exception as exc:  # noqa: BLE001 — pembersihan tak boleh menutupi hasil timeout
        log.warning("sandbox_kill_failed", error=str(exc))


class SandboxUnavailable(Exception):
    """Docker tidak tersedia — sandbox tidak bisa jalan. Fail-safe, jangan jalan di host."""


# Flag keamanan WAJIB pada setiap invocation docker run (CLAUDE.md §1.1).
# Dipakai oleh _base_docker_args() agar konstruksi argv tunggal & terverifikasi —
# bukan didefinisikan ulang per call site (sebelumnya: rawan flag terhapus diam-diam).
_REQUIRED_FLAGS: tuple[tuple[str, ...], ...] = (
    ("--network", "none"),  # isolasi network total
    ("--read-only",),  # root filesystem read-only
    ("--user", "nobody"),  # non-root
    ("--security-opt", "no-new-privileges"),  # cegah escalation via setuid
)


class DockerSandbox:
    _persist_locks: dict[str, asyncio.Lock] = {}

    @staticmethod
    def _hardening_flags(tmpfs_size: str) -> list[str]:
        return [
            "--network",
            "none",
            "--memory",
            SANDBOX_MEM_LIMIT,
            "--memory-swap",
            SANDBOX_MEM_LIMIT,
            "--cpus",
            SANDBOX_CPU_LIMIT,
            "--pids-limit",
            "64",
            "--ipc",
            "none",
            "--cap-drop",
            "ALL",
            "--ulimit",
            "nofile=256:256",
            "--ulimit",
            "fsize=10485760:10485760",
            "--read-only",
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,nodev,size={tmpfs_size}",
        ]

    @staticmethod
    def _effective_runtime(config=None) -> str:
        cfg = config if config is not None else CONFIG
        if getattr(cfg, "sandbox_profile", "docker") == "gvisor":
            return "runsc"
        return getattr(cfg, "sandbox_runtime", "runc")

    def _base_docker_args(
        self, mount: str, tmpfs_size: str, extra: list[str] | None = None
    ) -> list[str]:
        """Bangun argv `docker run` dengan SEMUA flag keamanan wajib.

        Satu sumber kebenaran untuk run_python & run_shell — sehingga test bisa
        memverifikasi argv NYATA (bukan rekonstruksi manual yang bisa divergen).
        `mount` = spec `-v src:/work:ro`; selalu read-only. `extra` = mount
        tambahan (mask credential, lihat `_sensitive_masks`) sebelum image.
        """
        args = [
            "docker",
            "run",
            "--rm",
            *self._hardening_flags(tmpfs_size),
            "-v",
            mount,
            "--workdir",
            "/work",
            "--user",
            "nobody",
            "--security-opt",
            "no-new-privileges",
        ]
        if extra:
            args += extra
        # § IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 5 (runtime
        # isolasi pluggable): gVisor profile atau runtime non-default menambahkan
        # `--runtime`. Default "runc" tidak menyentuh argv sama sekali.
        eff_runtime = self._effective_runtime(CONFIG)
        if eff_runtime != "runc":
            args += ["--runtime", eff_runtime]
        args.append(
            # § Prioritas 8.3: image proyek (dibangun build_project_image) bila
            # sesi ini punya satu aktif, kalau tidak SANDBOX_IMAGE dasar —
            # perilaku lama tak berubah untuk sesi yang tak pernah membangun.
            effective_sandbox_image(SANDBOX_IMAGE)
        )
        return args

    async def run_python(self, code: str) -> dict:
        # § Fase 3 (sandbox lifecycle): sesi yang sudah punya sandbox persisten
        # aktif (tool sandbox_persist_enable) exec ke container yang SAMA alih-
        # alih docker run --rm sekali-pakai — state (file, package terinstall)
        # bertahan lintas panggilan code_run dalam sesi itu. None (default,
        # mayoritas sesi) → jalur ephemeral lama tak berubah sama sekali.
        container_id = effective_persistent_container()
        if container_id is not None:
            return await self.exec_persistent(container_id, code)

        with tempfile.TemporaryDirectory(dir=CONFIG.sandbox_tmp_dir) as workdir:
            script_path = os.path.join(workdir, "script.py")
            with open(script_path, "w") as f:
                f.write(code)
            # Audit 2026-09-26: TemporaryDirectory dibuat 0700 — container berjalan
            # sebagai `nobody` sehingga di host Linux (dan DinD) SETIAP code_run
            # gagal "Permission denied" membaca /work/script.py. Tak terlihat di
            # macOS karena Docker Desktop melonggarkan izin berkas. Mount tetap :ro.
            os.chmod(workdir, 0o755)
            os.chmod(script_path, 0o644)

            cname = f"openclawn-ephem-{uuid.uuid4().hex[:12]}"
            cmd = self._base_docker_args(f"{workdir}:/work:ro", "64m", ["--name", cname]) + [
                "timeout",
                "-k",
                "5",
                str(SANDBOX_TIMEOUT_SEC),
                "python",
                "/work/script.py",
            ]

            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, stderr = await _communicate_capped(
                    proc, SANDBOX_TIMEOUT_SEC + 8, container_name=cname
                )
                return {
                    "stdout": stdout.decode(errors="replace")[:4000],
                    "stderr": stderr.decode(errors="replace")[:2000],
                    "exit_code": proc.returncode,
                }
            except asyncio.TimeoutError:
                return {"error": "Eksekusi melebihi timeout", "exit_code": -1}
            except FileNotFoundError as e:
                # Docker tidak terpasang → fail-safe, JANGAN fallback ke host (keamanan #1).
                raise SandboxUnavailable("Docker tidak tersedia di environment ini") from e

    async def run_shell(self, command: str, workspace_root: str) -> dict:
        """Jalankan perintah shell read-only di dalam container terisolasi.

        Workspace di-mount READ-ONLY ke /work (--read-only filesystem + --network none),
        sehingga perintah seperti grep/find/ls/git aman: tidak bisa menulis ke host,
        tidak bisa keluar ke network, tidak bisa baca file di luar workspace yang dimount.
        """
        root = str(Path(workspace_root).resolve())
        try:
            masks = await asyncio.to_thread(_sensitive_masks, root)
        except ValueError as e:
            return {"error": str(e), "exit_code": -1}
        cname = f"openclawn-ephem-{uuid.uuid4().hex[:12]}"
        cmd = self._base_docker_args(f"{root}:/work:ro", "16m", ["--name", cname] + masks) + [
            "timeout",
            "-k",
            "5",
            str(SANDBOX_TIMEOUT_SEC),
            "sh",
            "-c",
            command,
        ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await _communicate_capped(
                proc, SANDBOX_TIMEOUT_SEC + 8, container_name=cname
            )
            return {
                "stdout": stdout.decode(errors="replace")[:4000],
                "stderr": stderr.decode(errors="replace")[:2000],
                "exit_code": proc.returncode,
            }
        except asyncio.TimeoutError:
            return {"error": "Perintah melebihi timeout", "exit_code": -1}
        except FileNotFoundError as e:
            raise SandboxUnavailable("Docker tidak tersedia di environment ini") from e

    async def build_project_image(
        self, requirements_content: str, *, tenant_id: str | None = None
    ) -> dict:
        """Bangun image sandbox KHUSUS satu proyek dengan dependency Python
        di-*bake* saat `docker build` — network HANYA terbuka DI SINI, bukan
        saat `docker run` eksekusi kode sungguhan (§ Prioritas 8.3, keputusan
        owner: opsi (a) dari 3 kandidat). Image dibangun FROM `SANDBOX_IMAGE`
        dasar (mewarisi semua properti keamanan lain — non-root, tanpa tooling
        ekstra), HANYA menambah `pip install -r requirements.txt`.

        Residual risk yang JUJUR didokumentasikan (§1/§17 — jangan beri rasa
        aman palsu): `pip install` bisa menjalankan kode arbitrer dari
        `setup.py`/build backend paket pihak ketiga SELAMA build — risiko
        inheren memakai pip apa pun sumbernya, bukan sesuatu yang bisa
        disandbox lebih jauh tanpa membangun ulang PyPI. Mitigasi ada di
        lapisan caller (`tools/sandbox_image.py::_validate_requirements`):
        baris yang mengandung opsi pip (`-e`/`--index-url`/`-r`/dst, apa pun
        yang diawali `-`) ditolak SEBELUM sampai sini — mencegah pengalihan ke
        index pihak ketiga tak tepercaya atau instalasi VCS/lokal arbitrer.

        Cache: image dengan tag yang SAMA (hash konten `requirements.txt`)
        di-skip rebuild — `docker image inspect` dulu, TANPA network sama
        sekali bila sudah pernah dibangun.

        Return `{"ok", "image", "cached", "error", "log_tail"}`.
        `SandboxUnavailable` di-raise HANYA bila Docker sendiri tak terpasang
        (pola sama run_python/run_shell) — kegagalan build (mis. paket tak ada
        di PyPI) dikembalikan sebagai dict, bukan exception, agar model bisa
        membaca pesan error & mencoba lagi.
        """

        def _normalized_reqs(raw: str) -> str:
            lines = [
                re.sub(r"(?:^|\s+)#.*$", "", ln).strip()
                for ln in raw.splitlines()
                if ln.strip() and not ln.strip().startswith("#")
            ]
            return "\n".join(sorted(ln for ln in lines if ln))

        content_hash = hashlib.sha256(_normalized_reqs(requirements_content).encode()).hexdigest()[
            :12
        ]
        tid = current_tenant_id(tenant_id)
        if tid != "default":
            tid_hash = hashlib.sha256(tid.encode()).hexdigest()[:8]
            tag = f"{PROJECT_IMAGE_PREFIX}:{tid_hash}-{content_hash}"
        else:
            tag = f"{PROJECT_IMAGE_PREFIX}:{content_hash}"

        try:
            inspect = await asyncio.create_subprocess_exec(
                "docker",
                "image",
                "inspect",
                tag,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(inspect.wait(), timeout=15.0)
            except BaseException:
                await _kill_quietly(inspect)
                raise
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "image": None,
                "cached": False,
                "error": "docker image inspect melebihi timeout 15s",
                "log_tail": "",
            }
        except FileNotFoundError as e:
            raise SandboxUnavailable("Docker tidak tersedia di environment ini") from e
        if inspect.returncode == 0:
            return {"ok": True, "image": tag, "cached": True, "error": None, "log_tail": ""}

        # Build context TERISOLASI (hanya requirements.txt + Dockerfile yang
        # dihasilkan) — BUKAN seluruh workspace, agar tak ada file/secret proyek
        # lain yang ikut terkirim ke proses build.
        with tempfile.TemporaryDirectory() as build_dir:
            (Path(build_dir) / "requirements.txt").write_text(requirements_content)
            (Path(build_dir) / "Dockerfile").write_text(
                f"FROM {SANDBOX_IMAGE}\n"
                "USER root\n"
                "COPY requirements.txt /tmp/requirements.txt\n"
                "RUN pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: -r /tmp/requirements.txt\n"
                "USER nobody\n"
            )
            # SENGAJA TANPA --network none — satu-satunya invocation Docker di
            # seluruh modul ini yang network-nya terbuka, dan hanya untuk
            # `docker build`, tidak pernah untuk `docker run` eksekusi kode.
            cmd = ["docker", "build"]
            build_env = None
            proxy = (_effective_config().sandbox_build_proxy or "").strip()
            if proxy:
                try:
                    parsed_proxy = urlparse(proxy)
                    _ = parsed_proxy.port
                    proxy_ok = (
                        parsed_proxy.scheme in ("http", "https")
                        and bool(parsed_proxy.hostname)
                        and not any(ch.isspace() or ord(ch) < 0x20 for ch in proxy)
                    )
                except ValueError:
                    proxy_ok = False
                if proxy_ok:
                    cmd += [
                        "--build-arg",
                        "HTTP_PROXY",
                        "--build-arg",
                        "HTTPS_PROXY",
                        "--build-arg",
                        "http_proxy",
                        "--build-arg",
                        "https_proxy",
                    ]
                    build_env = {
                        **os.environ,
                        "HTTP_PROXY": proxy,
                        "HTTPS_PROXY": proxy,
                        "http_proxy": proxy,
                        "https_proxy": proxy,
                    }
                else:
                    return {
                        "ok": False,
                        "image": None,
                        "cached": False,
                        "error": "OPENCLAWN_SANDBOX_BUILD_PROXY tidak valid",
                        "log_tail": "",
                    }
            cmd += ["-t", tag, build_dir]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                env=build_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                stdout, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=SANDBOX_BUILD_TIMEOUT_SEC
                )
            except asyncio.TimeoutError:
                await _kill_quietly(proc)
                return {
                    "ok": False,
                    "image": None,
                    "cached": False,
                    "error": f"Build melebihi timeout {SANDBOX_BUILD_TIMEOUT_SEC}s",
                    "log_tail": "",
                }
            except BaseException:
                await _kill_quietly(proc)
                raise
            if proc.returncode != 0:
                log_tail = stderr.decode(errors="replace")[-2000:]
                if proxy:
                    log_tail = log_tail.replace(proxy, "[redacted-proxy]")
                log_tail = re.sub(r"(https?://)[^/\s@]+@", r"\1***@", log_tail)
                return {
                    "ok": False,
                    "image": None,
                    "cached": False,
                    "error": "docker build gagal (lihat log_tail)",
                    "log_tail": log_tail,
                }

        return {"ok": True, "image": tag, "cached": False, "error": None, "log_tail": ""}

    async def create_persistent(self, session_id: str) -> dict:
        """Buat container sandbox PERSISTEN untuk satu sesi (§ Fase 3, sandbox
        lifecycle) — `docker run -d` (BUKAN `--rm`), tetap mewarisi SEMUA flag
        keamanan wajib (`--network none`, `--read-only`, non-root,
        `no-new-privileges`, `--runtime` bila non-default) dari sumber yang
        SAMA dengan sandbox ephemeral. HANYA `/work` yang berbeda: named Docker
        volume (writable, bertahan lintas `docker exec`) menggantikan mount
        temp-dir read-only sekali-pakai — root filesystem TETAP `--read-only`.

        `sleep infinity` sebagai command container: idiom standar agar
        container tetap hidup menunggu `docker exec` berikutnya (tak ada
        proses lain yang perlu dijalankan saat container baru dibuat).

        Nama container/volume DETERMINISTIK dari hash `session_id` (bukan
        random) — panggilan kedua untuk sesi yang sama menghasilkan nama
        yang sama (idempoten, memudahkan debug via `docker ps`), dan
        menghindari perlu mem-parsing stdout `docker run` untuk container id.

        Return `{"ok": True, "container_id", "volume_name"}` atau
        `{"ok": False, "error"}`. `SandboxUnavailable` HANYA bila Docker
        sendiri tak terpasang (pola sama method lain di kelas ini).
        """
        suffix = hashlib.sha256(session_id.encode()).hexdigest()[:12]
        container_id = f"{PERSISTENT_CONTAINER_PREFIX}-{suffix}"
        volume_name = f"{PERSISTENT_CONTAINER_PREFIX}-vol-{suffix}"

        args = [
            "docker",
            "run",
            "-d",
            "--name",
            container_id,
            *self._hardening_flags(PERSISTENT_TMPFS_SIZE),
            "-v",
            f"{volume_name}:/work",
            "--workdir",
            "/work",
            "--user",
            "nobody",
            "--security-opt",
            "no-new-privileges",
        ]
        eff_runtime = self._effective_runtime(CONFIG)
        if eff_runtime != "runc":
            args += ["--runtime", eff_runtime]
        args += [effective_sandbox_image(SANDBOX_IMAGE), "sleep", "infinity"]

        try:
            proc = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            try:
                _, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
            except BaseException:
                await _kill_quietly(proc)
                raise
        except asyncio.TimeoutError:
            return {"ok": False, "error": "docker create_persistent melebihi timeout 30s"}
        except FileNotFoundError as e:
            raise SandboxUnavailable("Docker tidak tersedia di environment ini") from e

        if proc.returncode != 0:
            return {"ok": False, "error": stderr.decode(errors="replace")[:1000]}
        return {"ok": True, "container_id": container_id, "volume_name": volume_name}

    async def exec_persistent(self, container_id: str, code: str) -> dict:
        """Jalankan `code` di dalam container PERSISTEN yang sudah hidup
        (`docker exec`, bukan `docker run` baru) — hasil tulis-file di
        panggilan ini terlihat di panggilan `code_run` BERIKUTNYA dalam sesi
        yang sama, selama container belum di-destroy `core/sandbox_reaper.py`.

        Dua langkah: (1) tulis `code` ke `/work/script.py` di dalam container
        via `docker exec -i ... sh -c 'cat > ...'` (stdin pipe — tak ada
        argumen shell yang berisi kode arbitrer, jadi tak ada risiko shell
        injection dari isi `code`); (2) jalankan filenya. Timeout keras sama
        seperti jalur ephemeral (`SANDBOX_TIMEOUT_SEC`).
        """
        lock = self._persist_locks.setdefault(container_id, asyncio.Lock())
        run_tag = uuid.uuid4().hex[:12]
        script_path = f"/tmp/run_{run_tag}.py"
        async with lock:
            write_cmd = [
                "docker",
                "exec",
                "-i",
                container_id,
                "sh",
                "-c",
                f"cat > {script_path}",
            ]
            try:
                write_proc = await asyncio.create_subprocess_exec(
                    *write_cmd,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    _, write_err = await asyncio.wait_for(
                        write_proc.communicate(input=code.encode()), timeout=15.0
                    )
                except BaseException:
                    await _kill_quietly(write_proc)
                    raise
            except asyncio.TimeoutError:
                return {"error": "Timeout menulis kode ke sandbox persisten", "exit_code": -1}
            except FileNotFoundError as e:
                raise SandboxUnavailable("Docker tidak tersedia di environment ini") from e
            if write_proc.returncode != 0:
                return {
                    "error": f"Gagal menulis kode ke sandbox persisten: "
                    f"{write_err.decode(errors='replace')[:500]}",
                    "exit_code": -1,
                }

            run_cmd = [
                "docker",
                "exec",
                container_id,
                "timeout",
                "-k",
                "5",
                str(SANDBOX_TIMEOUT_SEC),
                "python",
                script_path,
            ]
            try:
                run_proc = await asyncio.create_subprocess_exec(
                    *run_cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
                )
                stdout, stderr = await _communicate_capped(run_proc, SANDBOX_TIMEOUT_SEC + 8)
                return {
                    "stdout": stdout.decode(errors="replace")[:4000],
                    "stderr": stderr.decode(errors="replace")[:2000],
                    "exit_code": run_proc.returncode,
                }
            except asyncio.TimeoutError:
                try:
                    kill_proc = await asyncio.create_subprocess_exec(
                        "docker",
                        "exec",
                        "-u",
                        "nobody",
                        container_id,
                        "sh",
                        "-c",
                        f"pkill -9 -f {script_path} 2>/dev/null || kill -9 -1 2>/dev/null || true",
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    await asyncio.wait_for(kill_proc.wait(), timeout=5.0)
                except Exception:  # noqa: BLE001 — best-effort cleanup
                    pass
                return {"error": "Eksekusi melebihi timeout", "exit_code": -1}
            except FileNotFoundError as e:
                raise SandboxUnavailable("Docker tidak tersedia di environment ini") from e
            finally:
                try:
                    rm_proc = await asyncio.create_subprocess_exec(
                        "docker",
                        "exec",
                        container_id,
                        "rm",
                        "-f",
                        script_path,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    await asyncio.wait_for(rm_proc.wait(), timeout=5.0)
                except Exception:  # noqa: BLE001 — best-effort cleanup
                    pass

    async def pause_persistent(self, container_id: str) -> dict:
        """`docker pause` — bekukan SEMUA proses di container (hemat CPU host)
        tanpa menghapusnya; state `/work` tetap ada, `resume_persistent`
        melanjutkan persis dari titik berhenti. Dipanggil `core/sandbox_reaper.py`
        setelah `AppConfig.sandbox_persist_idle_ttl_sec` tanpa pemakaian."""
        return await self._run_lifecycle_command(["docker", "pause", container_id])

    async def resume_persistent(self, container_id: str) -> dict:
        """`docker unpause` — kebalikan `pause_persistent`. Dipanggil otomatis
        (`AgentLoop.run()`/`core/agent_loop.py`) begitu sesi yang container-nya
        sedang paused memanggil `code_run` lagi — transparan bagi model."""
        return await self._run_lifecycle_command(["docker", "unpause", container_id])

    async def _run_lifecycle_command(self, cmd: list[str]) -> dict:
        """Helper bersama `pause_persistent`/`resume_persistent` — perintah
        Docker sederhana tanpa output yang perlu diparsing, hanya sukses/gagal."""
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
            )
            try:
                _, stderr = await asyncio.wait_for(proc.communicate(), timeout=15.0)
            except BaseException:
                await _kill_quietly(proc)
                raise
        except asyncio.TimeoutError:
            return {"ok": False, "error": f"timeout executing {' '.join(cmd)}"}
        except FileNotFoundError as e:
            raise SandboxUnavailable("Docker tidak tersedia di environment ini") from e
        if proc.returncode != 0:
            return {"ok": False, "error": stderr.decode(errors="replace")[:500]}
        return {"ok": True, "error": None}

    async def destroy_persistent(self, container_id: str, volume_name: str) -> None:
        """Hapus container + volume PERMANEN (`docker rm -f` lalu `docker
        volume rm`) — dipanggil `core/sandbox_reaper.py` setelah
        `AppConfig.sandbox_persist_destroy_ttl_sec` tanpa pemakaian.

        Fail-soft SEPENUHNYA (tak pernah raise, hanya log) — penghancuran
        pembersihan tak boleh diblokir oleh container yang sudah setengah
        rusak; caller (reaper) tetap menghapus baris DB-nya terlepas dari
        hasil ini (baris DB adalah "niat sudah di-destroy", bukan cermin
        status Docker real-time)."""
        for cmd in (["docker", "rm", "-f", container_id], ["docker", "volume", "rm", volume_name]):
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
                )
                try:
                    _, stderr = await asyncio.wait_for(proc.communicate(), timeout=15.0)
                except BaseException:
                    await _kill_quietly(proc)
                    raise
                if proc.returncode != 0:
                    log.warning(
                        "sandbox_persistent_destroy_step_failed",
                        cmd=" ".join(cmd),
                        error=stderr.decode(errors="replace")[:500],
                    )
            except FileNotFoundError:
                log.warning("sandbox_persistent_destroy_docker_missing", cmd=" ".join(cmd))
                return
            except Exception as exc:  # noqa: BLE001 — pembersihan tak boleh raise ke caller
                log.warning("sandbox_persistent_destroy_failed", cmd=" ".join(cmd), error=str(exc))


class WasmSandbox:
    """Zero-Docker lightweight Wasm sandbox runner (wasmtime, zero network).

    Fail-safe strictly (CLAUDE.md §1): never falls back to host Python.
    """

    def __init__(self, config=None):
        self._config = config if config is not None else CONFIG

    async def run_python(self, code: str) -> dict:
        raise SandboxUnavailable(
            "Wasm profile hanya menjalankan modul .wasm terisolasi; "
            "gunakan profile docker atau gvisor untuk eksekusi Python."
        )

    async def run_wasm(
        self,
        wasm_path: str,
        args: list[str] | None = None,
        workspace_root: str | None = None,
    ) -> dict:
        if workspace_root:
            from infra.workspace import WorkspaceViolation, resolve_in_workspace

            try:
                target = resolve_in_workspace(wasm_path, workspace_root)
            except WorkspaceViolation as exc:
                return {"error": str(exc), "exit_code": -1}
        else:
            target = Path(wasm_path).resolve()
        if not target.is_file():
            return {"error": f"Modul WASM tidak ditemukan: {wasm_path}", "exit_code": -1}
        cmd = [getattr(self._config, "wasm_runtime_bin", "wasmtime"), "run"]
        if workspace_root:
            root = str(Path(workspace_root).resolve())
            cmd.append(f"--dir={root}::/work")
        cmd.append(str(target))
        if args:
            cmd.extend(str(a) for a in args)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await _communicate_capped(proc, SANDBOX_TIMEOUT_SEC)
            return {
                "stdout": stdout.decode(errors="replace")[:4000],
                "stderr": stderr.decode(errors="replace")[:2000],
                "exit_code": proc.returncode,
            }
        except asyncio.TimeoutError:
            return {"error": "Eksekusi WASM melebihi timeout", "exit_code": -1}
        except FileNotFoundError as exc:
            raise SandboxUnavailable(
                "Wasm runtime (wasmtime) tidak tersedia di environment ini"
            ) from exc


def create_sandbox(config=None):
    cfg = config if config is not None else CONFIG
    if getattr(cfg, "sandbox_profile", "docker") == "wasm":
        return WasmSandbox(cfg)
    return DockerSandbox()


def sandbox_profile_info(config=None) -> dict:
    cfg = config if config is not None else CONFIG
    profile = getattr(cfg, "sandbox_profile", "docker")
    if profile == "wasm":
        runtime = getattr(cfg, "wasm_runtime_bin", "wasmtime")
    else:
        runtime = DockerSandbox._effective_runtime(cfg)
    return {
        "profile": profile,
        "runtime": runtime,
        "network_isolated": True,
        "read_only_root": (profile != "wasm"),
    }
