"""Outbound alert/notification webhooks (Slack, Discord, Generic) with SSRF guard."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from infra.logging import log
from infra.tenant import current_tenant_id
from security.vault import Vault
from tools.web import _outbound_client, _ssrf_guard, vault_key_allowed

VALID_CHANNEL_TYPES = ("slack", "discord", "generic")
VALID_EVENT_TYPES = (
    "approval_pending",
    "kill_switch",
    "budget_alert",
    "autopilot_proposal",
)

_BG_TASKS: set[asyncio.Task] = set()


def _event_color(event_type: str) -> int:
    if event_type == "kill_switch":
        return 0xEF4444  # red
    if event_type == "budget_alert":
        return 0xF59E0B  # amber
    if event_type == "approval_pending":
        return 0x3B82F6  # blue
    return 0x10B981  # green


def validate_webhook_url(url: str) -> str | None:
    """Return an error string if the webhook URL is invalid or blocked by SSRF guard."""
    candidate = (url or "").strip()
    if not candidate:
        return "Webhook URL is required"
    parsed = urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return "Webhook URL must be a valid http:// or https:// URL"
    return _ssrf_guard(candidate)


def format_notification_payload(
    channel_type: str,
    event_type: str,
    title: str,
    detail: str,
    meta: dict | None = None,
) -> dict:
    """Format an alert into Slack Block Kit, Discord Embed, or Generic JSON."""
    ctype = (channel_type or "generic").strip().lower()
    ts = datetime.now(UTC).isoformat()
    meta_dict = meta if isinstance(meta, dict) else {}

    if ctype == "slack":
        meta_lines = "\n".join(f"• *{k}*: `{v}`" for k, v in meta_dict.items())
        body = f"*{title}*\n{detail}" + (f"\n{meta_lines}" if meta_lines else "")
        return {
            "text": f"[OpenCLAWN · {event_type}] {title}",
            "blocks": [
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": body},
                }
            ],
        }

    if ctype == "discord":
        fields = [
            {"name": str(k)[:100], "value": str(v)[:500], "inline": True}
            for k, v in list(meta_dict.items())[:8]
        ]
        return {
            "content": f"[OpenCLAWN · {event_type}] {title}",
            "embeds": [
                {
                    "title": title[:256],
                    "description": detail[:2048],
                    "color": _event_color(event_type),
                    "fields": fields,
                    "timestamp": ts,
                }
            ],
        }

    return {
        "source": "openclawn",
        "event_type": event_type,
        "title": title,
        "detail": detail,
        "meta": meta_dict,
        "timestamp": ts,
    }


def _parse_events(raw_events: str | list[str] | None) -> list[str]:
    if isinstance(raw_events, str):
        try:
            loaded = json.loads(raw_events)
            items = loaded if isinstance(loaded, list) else []
        except json.JSONDecodeError:
            items = []
    elif isinstance(raw_events, list):
        items = raw_events
    else:
        items = []
    return [str(e).strip() for e in items if str(e).strip() in VALID_EVENT_TYPES]


def _hydrate_row(row: dict) -> dict:
    return {**row, "events": _parse_events(row.get("events_json"))}


class NotificationWebhookStore:
    """Tenant-scoped CRUD store for outbound alert/notification webhooks."""

    def __init__(self, db):
        self.db = db

    async def list_all(self, tenant_id: str | None = None) -> list[dict]:
        tid = current_tenant_id(tenant_id)
        rows = await self.db.fetchall(
            """SELECT id, tenant_id, name, channel_type, url, events_json,
                      secret_vault_key, enabled, last_status, last_error,
                      last_sent_at, created_at, updated_at
               FROM notification_webhooks
               WHERE tenant_id=?
               ORDER BY id DESC""",
            (tid,),
        )
        return [_hydrate_row(r) for r in rows]

    async def list_enabled_for_event(
        self, event_type: str, tenant_id: str | None = None
    ) -> list[dict]:
        if event_type not in VALID_EVENT_TYPES:
            return []
        tid = current_tenant_id(tenant_id)
        rows = await self.db.fetchall(
            """SELECT id, tenant_id, name, channel_type, url, events_json,
                      secret_vault_key, enabled, last_status, last_error,
                      last_sent_at, created_at, updated_at
               FROM notification_webhooks
               WHERE tenant_id=? AND enabled=1
               ORDER BY id DESC""",
            (tid,),
        )
        return [h for h in (_hydrate_row(r) for r in rows) if event_type in h["events"]]

    async def get_by_id(self, hook_id: int, tenant_id: str | None = None) -> dict | None:
        tid = current_tenant_id(tenant_id)
        row = await self.db.fetchone(
            """SELECT id, tenant_id, name, channel_type, url, events_json,
                      secret_vault_key, enabled, last_status, last_error,
                      last_sent_at, created_at, updated_at
               FROM notification_webhooks
               WHERE id=? AND tenant_id=?""",
            (hook_id, tid),
        )
        return _hydrate_row(row) if row else None

    async def create(
        self,
        *,
        name: str,
        channel_type: str,
        url: str,
        events: list[str] | None = None,
        secret_vault_key: str = "",
        tenant_id: str | None = None,
    ) -> dict:
        clean_name = (name or "").strip()[:120]
        if not clean_name:
            return {"ok": False, "error": "Name is required"}
        clean_channel = (channel_type or "generic").strip().lower()
        if clean_channel not in VALID_CHANNEL_TYPES:
            return {"ok": False, "error": f"Invalid channel_type: {clean_channel}"}
        ssrf_err = await asyncio.to_thread(validate_webhook_url, url)
        if ssrf_err:
            return {"ok": False, "error": ssrf_err}
        chosen_events = _parse_events(events) if events is not None else list(VALID_EVENT_TYPES)
        if not chosen_events:
            return {"ok": False, "error": "Select at least one valid event"}
        clean_secret_key = (secret_vault_key or "").strip()[:120]
        if clean_secret_key and not vault_key_allowed(clean_secret_key):
            return {
                "ok": False,
                "error": f"Vault key '{clean_secret_key}' is restricted and cannot be used for webhooks",
            }
        tid = current_tenant_id(tenant_id)
        cur = await self.db.execute(
            """INSERT INTO notification_webhooks
               (tenant_id, name, channel_type, url, events_json, secret_vault_key, enabled)
               VALUES (?, ?, ?, ?, ?, ?, 1)""",
            (
                tid,
                clean_name,
                clean_channel,
                url.strip(),
                json.dumps(chosen_events),
                clean_secret_key,
            ),
        )
        return {"ok": True, "id": cur.lastrowid}

    async def set_enabled(self, hook_id: int, enabled: bool, tenant_id: str | None = None) -> bool:
        tid = current_tenant_id(tenant_id)
        cur = await self.db.execute(
            """UPDATE notification_webhooks
               SET enabled=?, updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND tenant_id=?""",
            (1 if enabled else 0, hook_id, tid),
        )
        return cur.rowcount > 0

    async def delete(self, hook_id: int, tenant_id: str | None = None) -> bool:
        tid = current_tenant_id(tenant_id)
        cur = await self.db.execute(
            "DELETE FROM notification_webhooks WHERE id=? AND tenant_id=?",
            (hook_id, tid),
        )
        return cur.rowcount > 0

    async def record_delivery(
        self,
        hook_id: int,
        ok: bool,
        status_text: str,
        error: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        tid = current_tenant_id(tenant_id)
        await self.db.execute(
            """UPDATE notification_webhooks
               SET last_status=?, last_error=?, last_sent_at=CURRENT_TIMESTAMP,
                   updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND tenant_id=?""",
            (
                status_text if ok else (status_text or "error"),
                (error or "")[:300] or None,
                hook_id,
                tid,
            ),
        )


async def send_notification(
    db,
    hook: dict,
    event_type: str,
    title: str,
    detail: str,
    meta: dict | None = None,
    *,
    dry_run: bool = False,
    http_client: httpx.AsyncClient | None = None,
) -> dict:
    """Send or dry-run test one outbound notification webhook."""
    url = str(hook.get("url") or "").strip()
    ssrf_err = await asyncio.to_thread(validate_webhook_url, url)
    if ssrf_err:
        if not dry_run and hook.get("id") is not None:
            await NotificationWebhookStore(db).record_delivery(
                int(hook["id"]), False, "blocked", ssrf_err, tenant_id=hook.get("tenant_id")
            )
        return {"ok": False, "dry_run": dry_run, "ssrf_ok": False, "error": ssrf_err}

    payload = format_notification_payload(
        str(hook.get("channel_type") or "generic"),
        event_type,
        title,
        detail,
        meta,
    )
    raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "User-Agent": "OpenCLAWN-Webhook/1.0"}

    secret_configured = False
    signature_present = False
    secret_key = str(hook.get("secret_vault_key") or "").strip()
    if secret_key:
        if not vault_key_allowed(secret_key):
            return {
                "ok": False,
                "dry_run": dry_run,
                "ssrf_ok": True,
                "error": f"Vault key '{secret_key}' is restricted",
            }
        try:
            secret = await Vault(db=db, tenant_id=hook.get("tenant_id")).get(secret_key)
            secret_configured = True
            sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
            headers["X-OpenCLAWN-Signature"] = f"sha256={sig}"
            signature_present = True
        except ValueError:
            secret_configured = False
            if dry_run:
                return {
                    "ok": False,
                    "dry_run": True,
                    "ssrf_ok": True,
                    "secret_configured": False,
                    "signature_header_present": False,
                    "error": "Vault secret not configured",
                    "payload": payload,
                }
            if hook.get("id") is not None:
                await NotificationWebhookStore(db).record_delivery(
                    int(hook["id"]),
                    False,
                    "error",
                    "secret_not_configured",
                    tenant_id=hook.get("tenant_id"),
                )
            return {
                "ok": False,
                "status_code": None,
                "error": "secret_not_configured",
            }

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "ssrf_ok": True,
            "secret_configured": secret_configured,
            "signature_header_present": signature_present,
            "payload": payload,
        }

    own_client = http_client is None
    client = http_client or _outbound_client()
    try:
        from tools.web import _stream_capped

        status_code, body_text, _trunc = await asyncio.wait_for(
            _stream_capped(
                client,
                "POST",
                url,
                8192,
                content=raw_body,
                headers=headers,
                timeout=10.0,
            ),
            timeout=15.0,
        )
        ok = 200 <= status_code < 300
        status_text = f"HTTP {status_code}"
        err = None if ok else (body_text[:200] or status_text)
        if hook.get("id") is not None:
            await NotificationWebhookStore(db).record_delivery(
                int(hook["id"]), ok, status_text, err, tenant_id=hook.get("tenant_id")
            )
        return {"ok": ok, "status_code": status_code, "error": err}
    except Exception as exc:  # noqa: BLE001 — fail-soft webhook delivery
        err_msg = str(exc)[:300]
        if hook.get("id") is not None:
            await NotificationWebhookStore(db).record_delivery(
                int(hook["id"]), False, "error", err_msg, tenant_id=hook.get("tenant_id")
            )
        return {"ok": False, "status_code": None, "error": err_msg}
    finally:
        if own_client:
            await client.aclose()


async def dispatch_event(
    db,
    event_type: str,
    title: str,
    detail: str,
    meta: dict | None = None,
    *,
    tenant_id: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> int:
    """Broadcast an event to all enabled tenant-scoped notification webhooks (fail-soft)."""
    if db is None:
        return 0
    try:
        hooks = await NotificationWebhookStore(db).list_enabled_for_event(
            event_type, tenant_id=tenant_id
        )
    except Exception as exc:  # noqa: BLE001 — mock DBs without table must never fail callers
        log.debug("notification_lookup_skipped", event_type=event_type, error=str(exc))
        return 0
    if not hooks:
        return 0
    results = await asyncio.gather(
        *(
            send_notification(
                db, h, event_type, title, detail, meta, dry_run=False, http_client=http_client
            )
            for h in hooks
        ),
        return_exceptions=True,
    )
    ok_count = 0
    for r in results:
        if isinstance(r, dict) and r.get("ok"):
            ok_count += 1
        elif isinstance(r, Exception):
            log.warning("notification_send_exception", event_type=event_type, error=str(r))
    return ok_count


def _bg_done(task: asyncio.Task) -> None:
    _BG_TASKS.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc:
        log.warning("notification_dispatch_failed", error=str(exc))


def dispatch_event_background(
    db,
    event_type: str,
    title: str,
    detail: str,
    meta: dict | None = None,
    *,
    tenant_id: str | None = None,
) -> asyncio.Task | None:
    """Schedule non-blocking notification dispatch if an event loop is running."""
    if db is None:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    task = loop.create_task(
        dispatch_event(db, event_type, title, detail, meta, tenant_id=tenant_id)
    )
    _BG_TASKS.add(task)
    task.add_done_callback(_bg_done)
    return task
