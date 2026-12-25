"""Thin OpenTelemetry GenAI semantic conventions adapter (zero dependencies).

Menyajikan snapshot JSON kompatibel dengan semantik `gen_ai.*` OpenTelemetry
(status: development) di atas tabel `routing_events` yang sudah ada — tanpa
menambah `opentelemetry-sdk` ke `pyproject.toml`.
"""

from infra.database import DatabaseManager
from infra.tenant import current_tenant_id

OTEL_GENAI_SCHEMA_URL = "https://opentelemetry.io/schemas/1.28.0"


async def build_otel_genai_snapshot(
    db: DatabaseManager,
    service_name: str = "openclawn",
    limit: int = 50,
    tenant_id: str | None = None,
) -> dict:
    """Bangun snapshot JSON OTel GenAI (metrics agregat + recent spans)."""
    tid = current_tenant_id(tenant_id)
    rows = await db.fetchall(
        """SELECT id, session_id, role, provider, model_chosen, complexity_label,
                  tokens_in, tokens_out, latency_ms, fallback_used, had_correction,
                  agent_identity, created_at
           FROM routing_events
           WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
           ORDER BY id DESC
           LIMIT ?""",
        (tid, tid, limit),
    )

    recent_spans: list[dict] = []
    agg: dict[tuple[str, str], dict] = {}
    for r in rows:
        system = r["provider"] or "unknown"
        model = r["model_chosen"] or "unknown"
        tin = int(r["tokens_in"] or 0)
        tout = int(r["tokens_out"] or 0)
        latency_ms = float(r["latency_ms"] or 0.0)

        recent_spans.append(
            {
                "name": f"chat {model}",
                "kind": "CLIENT",
                "timestamp": r["created_at"],
                "attributes": {
                    "gen_ai.system": system,
                    "gen_ai.operation.name": "chat",
                    "gen_ai.request.model": model,
                    "gen_ai.usage.input_tokens": tin,
                    "gen_ai.usage.output_tokens": tout,
                    "openclawn.event_id": r["id"],
                    "openclawn.session_id": r["session_id"],
                    "openclawn.role": r["role"],
                    "openclawn.complexity": r["complexity_label"],
                    "openclawn.agent_identity": r["agent_identity"],
                    "openclawn.fallback_used": bool(r["fallback_used"]),
                    "openclawn.had_correction": bool(r["had_correction"]),
                    "openclawn.latency_ms": latency_ms,
                },
            }
        )

        key = (system, model)
        bucket = agg.setdefault(
            key,
            {
                "system": system,
                "model": model,
                "count": 0,
                "tokens_in": 0,
                "tokens_out": 0,
                "duration_ms": 0.0,
            },
        )
        bucket["count"] += 1
        bucket["tokens_in"] += tin
        bucket["tokens_out"] += tout
        bucket["duration_ms"] += latency_ms

    token_points = []
    duration_points = []
    for b in agg.values():
        token_points.append(
            {
                "attributes": {
                    "gen_ai.system": b["system"],
                    "gen_ai.request.model": b["model"],
                    "gen_ai.token.type": "input",
                },
                "value": b["tokens_in"],
            }
        )
        token_points.append(
            {
                "attributes": {
                    "gen_ai.system": b["system"],
                    "gen_ai.request.model": b["model"],
                    "gen_ai.token.type": "output",
                },
                "value": b["tokens_out"],
            }
        )
        duration_points.append(
            {
                "attributes": {
                    "gen_ai.system": b["system"],
                    "gen_ai.request.model": b["model"],
                },
                "count": b["count"],
                "sum": round(b["duration_ms"] / 1000.0, 4),
            }
        )

    return {
        "schema_url": OTEL_GENAI_SCHEMA_URL,
        "stability": "development",
        "resource": {"service.name": service_name},
        "metrics": [
            {
                "name": "gen_ai.client.token.usage",
                "unit": "{token}",
                "data_points": token_points,
            },
            {
                "name": "gen_ai.client.operation.duration",
                "unit": "s",
                "data_points": duration_points,
            },
        ],
        "recent_spans": recent_spans,
    }
