"""Signed inbound webhook trigger store & HMAC verifier (Q2 2027).

Security invariants (CLAUDE.md §1):
- Every inbound webhook at `/hooks/{slug}` MUST pass fail-closed HMAC-SHA256
  signature verification (`hmac.compare_digest` against a Vault-stored secret).
- Rendered prompts pass through `Shield.scan_input` before hitting AgentLoop.
- Triggered runs ALWAYS execute with `autopilot=True` (proposal-gated).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time

from infra.database import DatabaseManager
from infra.tenant import current_tenant_id
from security.shield import Shield
from security.vault import SECRET_KEY_RE

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
VALID_SOURCES = ("github", "slack", "linear", "generic")
SLACK_REPLAY_WINDOW_SEC = 300
MAX_RENDERED_PROMPT_CHARS = 4000


def verify_webhook_signature(
    raw_body: bytes, secret: str, headers: dict[str, str]
) -> tuple[bool, str]:
    """Verify HMAC-SHA256 signature from GitHub/Linear/OpenCLAWN/Slack headers.

    Fail-closed: missing secret, missing header, stale timestamp, or digest
    mismatch always returns `(False, reason)`.
    """
    if not secret:
        return False, "webhook_secret_missing"
    lower = {k.lower(): (v or "").strip() for k, v in (headers or {}).items()}
    secret_bytes = secret.encode("utf-8")

    # GitHub / Linear / generic SHA-256 header.
    sig_header = lower.get("x-hub-signature-256") or lower.get("x-openclawn-signature")
    if sig_header:
        supplied = sig_header[7:] if sig_header.lower().startswith("sha256=") else sig_header
        expected = hmac.new(secret_bytes, raw_body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(supplied.lower(), expected.lower()):
            return True, "sha256_ok"
        return False, "signature_mismatch"

    # Slack v0 signature with replay-window check.
    slack_sig = lower.get("x-slack-signature")
    slack_ts = lower.get("x-slack-request-timestamp")
    if slack_sig and slack_ts:
        if not slack_ts.isdigit():
            return False, "invalid_slack_timestamp"
        if abs(int(time.time()) - int(slack_ts)) > SLACK_REPLAY_WINDOW_SEC:
            return False, "slack_timestamp_expired"
        basestring = b"v0:" + slack_ts.encode("utf-8") + b":" + raw_body
        expected = "v0=" + hmac.new(secret_bytes, basestring, hashlib.sha256).hexdigest()
        if hmac.compare_digest(slack_sig.lower(), expected.lower()):
            return True, "slack_v0_ok"
        return False, "signature_mismatch"

    return False, "signature_header_missing"


def render_trigger_prompt(
    template: str, event_type: str, payload: dict
) -> tuple[str | None, str | None]:
    """Safely render prompt template and scan with Shield. Returns `(prompt, error)`."""
    repo = ""
    title = ""
    summary = ""
    if isinstance(payload, dict):
        repo_obj = payload.get("repository")
        if isinstance(repo_obj, dict):
            repo = str(repo_obj.get("full_name") or repo_obj.get("name") or "")
        for key in ("pull_request", "issue", "data", "event"):
            sub = payload.get(key)
            if isinstance(sub, dict):
                title = title or str(sub.get("title") or sub.get("name") or "")
                summary = summary or str(
                    sub.get("body") or sub.get("text") or sub.get("action") or ""
                )
        title = title or str(payload.get("title") or "")
        summary = summary or str(
            payload.get("summary") or payload.get("text") or payload.get("action") or ""
        )
    raw_json = json.dumps(payload, ensure_ascii=False, default=str)[:1500]
    rendered = template or "Handle webhook event {{event}}:\n{{payload}}"
    for token, val in (
        ("{{event}}", event_type),
        ("{{repo}}", repo),
        ("{{title}}", title[:300]),
        ("{{summary}}", summary[:1000]),
        ("{{payload}}", raw_json),
    ):
        rendered = rendered.replace(token, val)
    rendered = rendered.strip()[:MAX_RENDERED_PROMPT_CHARS]
    safe, reason = Shield.scan_input(rendered)
    if not safe:
        return None, reason or "prompt_injection_blocked"
    return rendered, None


class WebhookTriggerStore:
    """Tenant-scoped CRUD store for `webhook_triggers` and `webhook_events`."""

    def __init__(self, db: DatabaseManager):
        self.db = db

    async def create(
        self,
        *,
        slug: str,
        name: str,
        source_type: str,
        role: str,
        prompt_template: str,
        secret_vault_key: str,
        tenant_id: str | None = None,
    ) -> dict:
        tid = current_tenant_id(tenant_id)
        clean_slug = (slug or "").strip().lower()
        clean_name = (name or "").strip()[:120]
        clean_source = (source_type or "generic").strip().lower()
        clean_key = (secret_vault_key or "").strip().upper()
        clean_prompt = (prompt_template or "").strip()[:2000]
        if not SLUG_RE.match(clean_slug):
            return {
                "ok": False,
                "error": "Slug must be lowercase letters/numbers/hyphens (2-49 chars)",
            }
        if clean_source not in VALID_SOURCES:
            return {"ok": False, "error": f"Invalid source_type: {clean_source}"}
        if not SECRET_KEY_RE.match(clean_key):
            return {"ok": False, "error": "Vault key must match ^[A-Z][A-Z0-9_]{1,63}$"}
        from tools.web import vault_key_allowed

        if not vault_key_allowed(clean_key):
            return {
                "ok": False,
                "error": f"Vault key '{clean_key}' is not allowed for webhook triggers",
            }
        if not clean_name or not clean_prompt:
            return {"ok": False, "error": "Name and prompt template are required"}
        try:
            cur = await self.db.execute(
                """INSERT INTO webhook_triggers
                   (tenant_id, slug, name, source_type, role, prompt_template, secret_vault_key, enabled)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1)""",
                (tid, clean_slug, clean_name, clean_source, role, clean_prompt, clean_key),
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "id": cur.lastrowid, "slug": clean_slug}

    async def list_all(self, tenant_id: str | None = None) -> list[dict]:
        tid = current_tenant_id(tenant_id)
        return await self.db.fetchall(
            """SELECT id, tenant_id, slug, name, source_type, role, prompt_template,
                      secret_vault_key, enabled, last_triggered_at, created_at
               FROM webhook_triggers WHERE tenant_id=? ORDER BY id DESC""",
            (tid,),
        )

    async def get_by_slug(self, slug: str) -> dict | None:
        return await self.db.fetchone(
            """SELECT id, tenant_id, slug, name, source_type, role, prompt_template,
                      secret_vault_key, enabled, last_triggered_at, created_at
               FROM webhook_triggers WHERE slug=?""",
            ((slug or "").strip().lower(),),
        )

    async def get_by_id(self, trigger_id: int, tenant_id: str | None = None) -> dict | None:
        tid = current_tenant_id(tenant_id)
        return await self.db.fetchone(
            """SELECT id, tenant_id, slug, name, source_type, role, prompt_template,
                      secret_vault_key, enabled, last_triggered_at, created_at
               FROM webhook_triggers WHERE id=? AND tenant_id=?""",
            (trigger_id, tid),
        )

    async def set_enabled(
        self, trigger_id: int, enabled: bool, tenant_id: str | None = None
    ) -> bool:
        tid = current_tenant_id(tenant_id)
        cur = await self.db.execute(
            "UPDATE webhook_triggers SET enabled=? WHERE id=? AND tenant_id=?",
            (1 if enabled else 0, trigger_id, tid),
        )
        return cur.rowcount > 0

    async def delete(self, trigger_id: int, tenant_id: str | None = None) -> bool:
        tid = current_tenant_id(tenant_id)
        await self.db.execute(
            "DELETE FROM webhook_events WHERE trigger_id=? AND tenant_id=?",
            (trigger_id, tid),
        )
        cur = await self.db.execute(
            "DELETE FROM webhook_triggers WHERE id=? AND tenant_id=?",
            (trigger_id, tid),
        )
        return cur.rowcount > 0

    async def record_event(
        self,
        *,
        trigger_id: int,
        tenant_id: str,
        delivery_id: str,
        event_type: str,
        status: str,
        session_id: str | None = None,
        proposals: int = 0,
        error: str | None = None,
    ) -> None:
        await self.db.execute(
            """INSERT INTO webhook_events
               (trigger_id, tenant_id, delivery_id, event_type, status, session_id, proposals, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                trigger_id,
                tenant_id,
                delivery_id[:120],
                event_type[:80],
                status[:40],
                session_id,
                int(proposals),
                (error or "")[:500] if error else None,
            ),
        )
        if status == "ok":
            await self.db.execute(
                "UPDATE webhook_triggers SET last_triggered_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND tenant_id=?",
                (trigger_id, tenant_id),
            )

    async def recent_events(self, limit: int = 30, tenant_id: str | None = None) -> list[dict]:
        tid = current_tenant_id(tenant_id)
        return await self.db.fetchall(
            """SELECT e.id, e.trigger_id, t.slug, t.name, e.delivery_id, e.event_type,
                      e.status, e.session_id, e.proposals, e.error, e.created_at
               FROM webhook_events e
               LEFT JOIN webhook_triggers t ON t.id = e.trigger_id
               WHERE e.tenant_id=?
               ORDER BY e.id DESC LIMIT ?""",
            (tid, limit),
        )
