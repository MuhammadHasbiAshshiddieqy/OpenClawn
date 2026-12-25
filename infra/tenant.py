"""Per-request / per-task multi-tenant context propagation (ContextVar)."""

from contextvars import ContextVar

DEFAULT_TENANT_ID = "default"

CURRENT_TENANT_ID: ContextVar[str] = ContextVar("openclawn_tenant_id", default=DEFAULT_TENANT_ID)


def current_tenant_id(explicit: str | None = None) -> str:
    """Resolve effective tenant_id: explicit arg > ContextVar > 'default'."""
    raw = explicit if explicit is not None else CURRENT_TENANT_ID.get()
    cleaned = (raw or "").strip()
    return cleaned or DEFAULT_TENANT_ID
