"""Enterprise OS process hardening (best-effort, zero new dependencies)."""

from __future__ import annotations

import ctypes
import sys

PR_SET_DUMPABLE = 4


def harden_process() -> dict:
    """Disable core dumps and ptrace attach on Linux via `prctl(PR_SET_DUMPABLE, 0)`.

    Safe no-op on macOS/Windows or restricted environments.
    """
    if not sys.platform.startswith("linux"):
        return {"platform": sys.platform, "pr_set_dumpable": False, "skipped": True}
    try:
        libc = ctypes.CDLL(None)
        rc = int(libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0))
        return {
            "platform": sys.platform,
            "pr_set_dumpable": rc == 0,
            "skipped": False,
            "rc": rc,
        }
    except Exception as exc:  # noqa: BLE001 — best-effort hardening must never block boot
        return {
            "platform": sys.platform,
            "pr_set_dumpable": False,
            "skipped": False,
            "error": str(exc),
        }
