"""Zero-SDK OTLP/HTTP JSON span exporter using existing `httpx`."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx

from infra.config import CONFIG, AppConfig
from infra.logging import log

_TIMEOUT_SEC = 5.0


def parse_otlp_headers(raw: str) -> dict[str, str]:
    """Parse `Key=Value,Key2=Value2` into HTTP headers dict."""
    headers: dict[str, str] = {}
    for pair in (raw or "").split(","):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k and "\r" not in k and "\n" not in k and "\r" not in v and "\n" not in v:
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
    trace_id = (str(span.get("trace_id") or "") or uuid.uuid4().hex).ljust(32, "0")[:32]
    span_id = (str(span.get("span_id") or "") or uuid.uuid4().hex[:16]).ljust(16, "0")[:16]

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
    if not endpoint.startswith(("http://", "https://")):
        log.warning("otlp_invalid_endpoint_scheme", endpoint=endpoint[:64])
        return False

    payload = build_otlp_span_payload(span, service_name=config.otel_service_name)
    headers = {"Content-Type": "application/json", **parse_otlp_headers(config.otlp_headers)}
    try:
        if client is not None:
            resp = await client.post(endpoint, json=payload, headers=headers, timeout=_TIMEOUT_SEC)
        else:
            async with httpx.AsyncClient(timeout=_TIMEOUT_SEC, follow_redirects=False) as http:
                resp = await http.post(endpoint, json=payload, headers=headers)
        if resp.status_code >= 400:
            log.warning("otlp_export_http_error", status_code=resp.status_code)
            return False
        return True
    except Exception as exc:  # noqa: BLE001 — telemetry must never break agent turns
        log.warning("otlp_export_failed", error=str(exc))
        return False


def dispatch_otlp_span_background(span: dict, config: AppConfig = CONFIG) -> None:
    """Schedule fail-soft background OTLP span export when endpoint is configured."""
    if not (config.otlp_endpoint or "").strip():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(export_otlp_span(span, config=config))
