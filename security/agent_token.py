"""Short-lived scoped Non-Human Identity (NHI) agent tokens (Q3 2027).

Tokens use HMAC-SHA256 over a compact canonical JSON payload (stdlib only):
`agt_<base64url(payload)>.<hmac_hex>`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

AGENT_TOKEN_PREFIX = "agt_"
MIN_TTL_SEC = 30
MAX_TTL_SEC = 3600

_REVOKED_JTIS: set[str] = set()


@dataclass(frozen=True)
class AgentTokenClaims:
    jti: str
    user_id: str
    tenant_id: str
    role: str
    agent_identity: str
    allowed_tools: tuple[str, ...]
    iat: int
    exp: int

    def to_dict(self) -> dict:
        return {
            "jti": self.jti,
            "user_id": self.user_id,
            "tenant_id": self.tenant_id,
            "role": self.role,
            "agent_identity": self.agent_identity,
            "allowed_tools": list(self.allowed_tools),
            "iat": self.iat,
            "exp": self.exp,
        }


def _sign(body: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()


def issue_agent_token(
    secret: str,
    *,
    user_id: str,
    role: str,
    agent_identity: str,
    tenant_id: str = "default",
    allowed_tools: list[str] | tuple[str, ...] = (),
    ttl_sec: int = 300,
) -> tuple[str, AgentTokenClaims]:
    """Mint a short-lived scoped NHI agent token."""
    if not secret:
        raise ValueError("secret is required to issue an agent token")
    now = int(time.time())
    clamped_ttl = max(MIN_TTL_SEC, min(MAX_TTL_SEC, int(ttl_sec)))
    claims = AgentTokenClaims(
        jti=secrets.token_hex(12),
        user_id=str(user_id or "default"),
        tenant_id=str(tenant_id or "default").strip() or "default",
        role=str(role or "").strip(),
        agent_identity=str(agent_identity or role),
        allowed_tools=tuple(str(t).strip() for t in allowed_tools if str(t).strip()),
        iat=now,
        exp=now + clamped_ttl,
    )
    payload_bytes = json.dumps(claims.to_dict(), sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    b64 = base64.urlsafe_b64encode(payload_bytes).decode("ascii").rstrip("=")
    sig = _sign(b64, secret)
    return f"{AGENT_TOKEN_PREFIX}{b64}.{sig}", claims


def verify_agent_token(
    token: str | None,
    secret: str,
    *,
    required_role: str | None = None,
    required_tool: str | None = None,
) -> AgentTokenClaims | None:
    """Verify signature, expiry, revocation, and optional role/tool scope."""
    if not token or not secret or not token.startswith(AGENT_TOKEN_PREFIX):
        return None
    raw = token[len(AGENT_TOKEN_PREFIX) :]
    if "." not in raw:
        return None
    b64, sig = raw.split(".", 1)
    expected = _sign(b64, secret)
    if not hmac.compare_digest(sig.lower(), expected.lower()):
        return None
    try:
        padded = b64 + "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    jti = str(data.get("jti") or "")
    if not jti or jti in _REVOKED_JTIS:
        return None
    try:
        iat = int(data.get("iat") or 0)
        exp = int(data.get("exp") or 0)
    except (TypeError, ValueError):
        return None
    now = int(time.time())
    if exp <= now or iat > now + 60:
        return None
    claims = AgentTokenClaims(
        jti=jti,
        user_id=str(data.get("user_id") or "default"),
        tenant_id=str(data.get("tenant_id") or "default"),
        role=str(data.get("role") or ""),
        agent_identity=str(data.get("agent_identity") or ""),
        allowed_tools=tuple(str(t) for t in (data.get("allowed_tools") or [])),
        iat=iat,
        exp=exp,
    )
    if required_role and claims.role != required_role:
        return None
    if required_tool and claims.allowed_tools and required_tool not in claims.allowed_tools:
        return None
    return claims


def revoke_agent_token(jti: str) -> None:
    if jti:
        _REVOKED_JTIS.add(jti)


def clear_revoked_tokens() -> None:
    _REVOKED_JTIS.clear()
