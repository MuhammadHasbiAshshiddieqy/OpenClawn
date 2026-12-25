"""Enterprise OS process hardening (best-effort, zero new dependencies)."""

from __future__ import annotations

import ctypes
import sys

PR_SET_DUMPABLE = 4


def _disable_core_dumps() -> bool:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        return True
    except Exception:  # noqa: BLE001 — restricted containers/platforms may disallow setrlimit
        return False


def harden_process() -> dict:
    """Disable core dumps and ptrace attach on Linux via `prctl(PR_SET_DUMPABLE, 0)`.

    Safe no-op on macOS/Windows or restricted environments.
    """
    if not sys.platform.startswith("linux"):
        return {
            "platform": sys.platform,
            "pr_set_dumpable": False,
            "rlimit_core_zero": _disable_core_dumps(),
            "skipped": True,
        }
    rlimit_ok = _disable_core_dumps()
    try:
        libc = ctypes.CDLL(None)
        libc.prctl.argtypes = (
            ctypes.c_int,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
        )
        libc.prctl.restype = ctypes.c_int
        rc = int(libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0))
        return {
            "platform": sys.platform,
            "pr_set_dumpable": rc == 0,
            "rlimit_core_zero": rlimit_ok,
            "skipped": False,
            "rc": rc,
        }
    except Exception as exc:  # noqa: BLE001 — best-effort hardening must never block boot
        return {
            "platform": sys.platform,
            "pr_set_dumpable": False,
            "rlimit_core_zero": rlimit_ok,
            "skipped": False,
            "error": str(exc),
        }
