"""Zero-SDK OTLP/HTTP JSON span exporter using existing `httpx`."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from typing import Any
from urllib.parse import urlparse

import httpx

from infra.config import CONFIG, AppConfig
from infra.logging import log

_TIMEOUT_SEC = 5.0
_RFC7230_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_HEX_RE = re.compile(r"^[0-9a-f]+$")
_BG_TASKS: set[asyncio.Task] = set()
_SHARED_CLIENT: httpx.AsyncClient | None = None


def _get_otlp_client() -> httpx.AsyncClient:
    global _SHARED_CLIENT
    if _SHARED_CLIENT is None or _SHARED_CLIENT.is_closed:
        _SHARED_CLIENT = httpx.AsyncClient(timeout=_TIMEOUT_SEC, follow_redirects=False)
    return _SHARED_CLIENT


async def close_otlp_client() -> None:
    """Close the shared OTLP HTTP client on shutdown."""
    global _SHARED_CLIENT
    client = _SHARED_CLIENT
    _SHARED_CLIENT = None
    if client is not None and not client.is_closed:
        await client.aclose()


def _sanitize_endpoint_for_log(endpoint: str) -> str:
    try:
        parsed = urlparse(endpoint)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}{parsed.path}"[:120]
    except Exception:  # noqa: BLE001
        return "(invalid-url)"


def _scrub_error_url(msg: str) -> str:
    cleaned = re.sub(r"(https?://)[^/\s@]+@", r"\1***@", msg or "")
    cleaned = re.sub(r"(https?://[^\s?#]+)\?[^\s#]*", r"\1?[redacted]", cleaned)
    return cleaned[:300]


def _normalize_hex_id(raw: Any, length: int) -> str:
    val = str(raw or "").strip().lower()
    if len(val) == length and _HEX_RE.match(val) and any(ch != "0" for ch in val):
        return val
    generated = uuid.uuid4().hex
    return generated if length == 32 else generated[:length]


def parse_otlp_headers(raw: str) -> dict[str, str]:
    """Parse `Key=Value,Key2=Value2` into validated HTTP headers (forbids Content-Type override)."""
    headers: dict[str, str] = {}
    for pair in (raw or "").split(","):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k = k.strip()
        v = v.strip()
        if (
            k
            and _RFC7230_TOKEN_RE.match(k)
            and k.lower() != "content-type"
            and "\r" not in v
            and "\n" not in v
        ):
            headers[k] = v
    return headers


def _attr(key: str, val: Any) -> dict | None:
    if val is None:
        return None
    if isinstance(val, bool):
        return {"key": key, "value": {"boolValue": val}}
    if isinstance(val, int):
        return {"key": key, "value": {"intValue": str(val)}}
    if isinstance(val, float):
        return {"key": key, "value": {"doubleValue": val}}
    return {"key": key, "value": {"stringValue": str(val)}}


def build_otlp_span_payload(span: dict, *, service_name: str = "openclawn") -> dict:
    """Build an OTLP/HTTP JSON `resourceSpans` envelope with GenAI semantic attributes."""
    end_ns = int(time.time() * 1_000_000_000)
    latency_ms = float(span.get("latency_ms") or 0.0)
    start_ns = max(0, end_ns - int(max(0.0, latency_ms) * 1_000_000))
    trace_id = _normalize_hex_id(span.get("trace_id"), 32)
    span_id = _normalize_hex_id(span.get("span_id"), 16)

    raw_attrs = [
        _attr("gen_ai.system", span.get("provider") or "ollama"),
        _attr("gen_ai.request.model", span.get("model") or ""),
        _attr("gen_ai.usage.input_tokens", int(span.get("tokens_in") or 0)),
        _attr("gen_ai.usage.output_tokens", int(span.get("tokens_out") or 0)),
        _attr("openclawn.role", span.get("role") or ""),
        _attr("openclawn.run_id", span.get("run_id") or ""),
        _attr("openclawn.tenant_id", span.get("tenant_id") or "default"),
        _attr("openclawn.cost_usd", float(span.get("cost_usd") or 0.0)),
        _attr("openclawn.latency_ms", latency_ms),
    ]
    attrs = [a for a in raw_attrs if a is not None]
    if span.get("session_id"):
        attrs.append(_attr("openclawn.session_id", span["session_id"]))
    if span.get("request_id"):
        attrs.append(_attr("openclawn.request_id", span["request_id"]))

    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr("service.name", service_name or "openclawn"),
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "openclawn.agent_loop"},
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": span_id,
                                "name": str(span.get("name") or "agent.turn"),
                                "kind": 3,  # SPAN_KIND_CLIENT
                                "startTimeUnixNano": str(start_ns),
                                "endTimeUnixNano": str(end_ns),
                                "attributes": attrs,
                                "status": {"code": 2 if span.get("error") else 1},
                            }
                        ],
                    }
                ],
            }
        ]
    }


async def export_otlp_span(
    span: dict,
    config: AppConfig = CONFIG,
    *,
    client: httpx.AsyncClient | None = None,
) -> bool:
    """POST a single OTLP JSON span payload to `config.otlp_endpoint`. Fail-soft."""
    endpoint = (config.otlp_endpoint or "").strip()
    if not endpoint:
        return False
    parsed = urlparse(endpoint)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or any(ch.isspace() or ord(ch) < 0x20 for ch in endpoint)
    ):
        log.warning("otlp_invalid_endpoint_scheme", endpoint=_sanitize_endpoint_for_log(endpoint))
        return False

    try:
        payload = build_otlp_span_payload(span, service_name=config.otel_service_name)
        headers = {"Content-Type": "application/json", **parse_otlp_headers(config.otlp_headers)}
        http = client if client is not None else _get_otlp_client()
        resp = await http.post(endpoint, json=payload, headers=headers, timeout=_TIMEOUT_SEC)
        if resp.status_code >= 400:
            log.warning("otlp_export_http_error", status_code=resp.status_code)
            return False
        return True
    except Exception as exc:  # noqa: BLE001 — telemetry must never break agent turns
        log.warning("otlp_export_failed", error=_scrub_error_url(str(exc)))
        return False


def dispatch_otlp_span_background(span: dict, config: AppConfig = CONFIG) -> None:
    """Schedule fail-soft background OTLP span export when endpoint is configured."""
    if not (config.otlp_endpoint or "").strip():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(export_otlp_span(span, config=config))
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
