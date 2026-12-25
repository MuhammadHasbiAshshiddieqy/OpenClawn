"""Single source of truth for the OpenCLAWN application version."""

from importlib.metadata import PackageNotFoundError, version as pkg_version
from pathlib import Path
import tomllib

_PYPROJECT_PATH = Path(__file__).resolve().parent.parent / "pyproject.toml"


def get_app_version() -> str:
    """Resolve version from pyproject.toml first, then package metadata."""
    try:
        if _PYPROJECT_PATH.exists():
            data = tomllib.loads(_PYPROJECT_PATH.read_text(encoding="utf-8"))
            ver = str((data.get("project") or {}).get("version") or "").strip()
            if ver:
                return ver
    except Exception:  # noqa: BLE001 — fall through to installed package metadata
        pass
    try:
        return pkg_version("openclawn")
    except PackageNotFoundError:
        return "0.0.0-dev"


APP_VERSION = get_app_version()
