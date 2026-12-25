"""Short-lived scoped Non-Human Identity (NHI) agent tokens (Q3 2027).

Tokens use HMAC-SHA256 over a compact canonical JSON payload (stdlib only):
`agt_<base64url(payload)>.<hmac_hex>`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass

AGENT_TOKEN_PREFIX = "agt_"
MIN_TTL_SEC = 30
MAX_TTL_SEC = 3600

# In-memory revocation cache: (tenant_id, jti) -> expires_at epoch seconds.
_REVOKED_JTIS: dict[tuple[str, str], int] = {}
_PRUNE_THRESHOLD = 1024


def _prune_revoked_cache(now: int | None = None) -> None:
    ts = int(time.time()) if now is None else now
    expired = [k for k, exp in _REVOKED_JTIS.items() if exp < ts]
    for k in expired:
        _REVOKED_JTIS.pop(k, None)


def _is_cached_revoked(tenant_id: str, jti: str, now: int) -> bool:
    for key in ((tenant_id, jti), ("*", jti)):
        exp = _REVOKED_JTIS.get(key)
        if exp is not None:
            if exp >= now:
                return True
            _REVOKED_JTIS.pop(key, None)
    return False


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


def verify_agent_token_signature(token: str | None, secret: str) -> AgentTokenClaims | None:
    """Verify HMAC signature and parse claims without rejecting expired or revoked tokens."""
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
    if not jti:
        return None
    try:
        iat = int(data.get("iat") or 0)
        exp = int(data.get("exp") or 0)
    except (TypeError, ValueError):
        return None
    return AgentTokenClaims(
        jti=jti,
        user_id=str(data.get("user_id") or "default"),
        tenant_id=str(data.get("tenant_id") or "default").strip() or "default",
        role=str(data.get("role") or ""),
        agent_identity=str(data.get("agent_identity") or ""),
        allowed_tools=tuple(str(t) for t in (data.get("allowed_tools") or [])),
        iat=iat,
        exp=exp,
    )


def verify_agent_token(
    token: str | None,
    secret: str,
    *,
    required_role: str | None = None,
    required_tool: str | None = None,
) -> AgentTokenClaims | None:
    """Verify signature, expiry, revocation, and optional role/tool scope."""
    claims = verify_agent_token_signature(token, secret)
    if claims is None:
        return None
    now = int(time.time())
    if _is_cached_revoked(claims.tenant_id, claims.jti, now):
        return None
    if claims.exp <= now or claims.iat > now + 60:
        return None
    if required_role and claims.role != required_role:
        return None
    if required_tool and claims.allowed_tools and required_tool not in claims.allowed_tools:
        return None
    return claims


def revoke_agent_token(jti: str, *, tenant_id: str = "*", expires_at: int | None = None) -> None:
    if jti:
        now = int(time.time())
        if len(_REVOKED_JTIS) >= _PRUNE_THRESHOLD:
            _prune_revoked_cache(now)
        exp = int(expires_at) if expires_at is not None else now + MAX_TTL_SEC
        tid = (tenant_id or "*").strip() or "*"
        _REVOKED_JTIS[(tid, jti)] = exp


def clear_revoked_tokens() -> None:
    _REVOKED_JTIS.clear()


_JTI_RE = re.compile(r"^[a-zA-Z0-9_-]{6,64}$")


def extract_jti(raw_value: str) -> tuple[str, int | None, str]:
    """Extract (jti, expires_at, role) from either a full agt_ token or bare JTI."""
    val = (raw_value or "").strip()
    if not val:
        return "", None, ""
    if val.startswith(AGENT_TOKEN_PREFIX):
        raw = val[len(AGENT_TOKEN_PREFIX) :]
        if "." not in raw:
            return "", None, ""
        b64 = raw.split(".", 1)[0]
        try:
            padded = b64 + "=" * (-len(b64) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception:  # noqa: BLE001 — malformed token
            return "", None, ""
        if not isinstance(data, dict):
            return "", None, ""
        jti = str(data.get("jti") or "").strip()
        if not _JTI_RE.match(jti):
            return "", None, ""
        raw_exp = data.get("exp")
        try:
            exp = int(raw_exp) if raw_exp is not None else None
        except (TypeError, ValueError):
            exp = None
        return jti, exp, str(data.get("role") or "").strip()
    if _JTI_RE.match(val):
        return val, None, ""
    return "", None, ""


async def revoke_agent_token_db(
    db,
    jti: str,
    *,
    tenant_id: str = "default",
    role: str = "",
    revoked_by: str = "",
    expires_at: int | None = None,
) -> bool:
    """Persist an NHI agent token revocation across server restarts."""
    clean_jti = (jti or "").strip()
    if not _JTI_RE.match(clean_jti):
        return False
    now = int(time.time())
    tid = (tenant_id or "default").strip() or "default"
    effective_exp = (
        min(int(expires_at), now + MAX_TTL_SEC) if expires_at is not None else now + MAX_TTL_SEC
    )
    if len(_REVOKED_JTIS) >= _PRUNE_THRESHOLD:
        _prune_revoked_cache(now)
    _REVOKED_JTIS[(tid, clean_jti)] = effective_exp
    await db.execute(
        """INSERT INTO revoked_agent_tokens
           (jti, tenant_id, role, revoked_by, expires_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(tenant_id, jti) DO NOTHING""",
        (clean_jti, tid, role, revoked_by, effective_exp),
    )
    return True


async def is_agent_token_revoked_db(db, jti: str, *, tenant_id: str = "default") -> bool:
    """Check in-memory tenant-scoped revocation cache first, then persistent DB (fail-closed)."""
    if not jti:
        return True
    now = int(time.time())
    tid = (tenant_id or "default").strip() or "default"
    if _is_cached_revoked(tid, jti, now):
        return True
    try:
        row = await db.fetchone(
            "SELECT expires_at FROM revoked_agent_tokens WHERE jti=? AND tenant_id=?",
            (jti, tid),
        )
    except Exception as exc:  # noqa: BLE001 — fail-closed except unmigrated table
        return "no such table" not in str(exc).lower()
    if row:
        raw_exp = row.get("expires_at")
        exp = int(raw_exp) if raw_exp is not None else now + MAX_TTL_SEC
        _REVOKED_JTIS[(tid, jti)] = exp
        return True
    return False


async def load_revoked_tokens(db) -> int:
    """Purge expired revocations and warm the in-memory revocation cache at startup."""
    now = int(time.time())
    try:
        await db.execute(
            "DELETE FROM revoked_agent_tokens WHERE expires_at IS NOT NULL AND expires_at < ?",
            (now,),
        )
        rows = await db.fetchall("SELECT tenant_id, jti, expires_at FROM revoked_agent_tokens")
    except Exception:  # noqa: BLE001 — fail-soft on unmigrated DB
        return 0
    for r in rows:
        jti = str(r.get("jti") or "").strip()
        if jti:
            tid = str(r.get("tenant_id") or "default").strip() or "default"
            raw_exp = r.get("expires_at")
            exp = int(raw_exp) if raw_exp is not None else now + MAX_TTL_SEC
            _REVOKED_JTIS[(tid, jti)] = exp
    return len(rows)


async def list_revoked_tokens(db, *, tenant_id: str = "default", limit: int = 30) -> list[dict]:
    """List recently revoked NHI agent tokens for one tenant."""
    tid = (tenant_id or "default").strip() or "default"
    try:
        rows = await db.fetchall(
            """SELECT jti, role, revoked_by, expires_at, revoked_at
               FROM revoked_agent_tokens
               WHERE tenant_id=?
               ORDER BY revoked_at DESC LIMIT ?""",
            (tid, limit),
        )
        return [dict(r) for r in rows]
    except Exception:  # noqa: BLE001 — fail-soft on unmigrated DB
        return []
