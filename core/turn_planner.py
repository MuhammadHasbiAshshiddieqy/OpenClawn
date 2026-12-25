"""Cohesive turn-planning helpers extracted from `core/agent_loop.py`.

Handles history compaction, evidence payload building, OTLP span construction,
and tool-output/parameter formatting re-exported by `core.agent_loop`.
"""

from __future__ import annotations

from typing import Any

from core.tool_dispatch import _format_tool_params, _format_tool_result
from infra.logging import log

__all__ = [
    "_format_tool_params",
    "_format_tool_result",
    "apply_budget_downgrade",
    "build_turn_evidence",
    "build_turn_otlp_span",
    "maybe_compact_history",
]


def build_turn_evidence(
    route: Any,
    active_skills: list[dict],
    guardrail_status: str,
    guardrail_detail: str,
) -> dict:
    """Build Evidence-Based Response snapshot persisted with `routing_events`."""
    return {
        "policy": {
            "provider": route.provider,
            "model": route.model,
            "complexity": route.complexity.value,
            "reason": route.reason,
        },
        "memory": [s.get("skill_name", "") for s in active_skills if s.get("skill_name")],
        "guardrail": {"status": guardrail_status, "detail": guardrail_detail},
    }


def build_turn_otlp_span(
    *,
    run_id: str,
    session_id: str,
    role: str,
    tenant_id: str,
    route: Any,
    turn: Any,
    request_id: str = "",
) -> dict:
    """Build a normalized GenAI span dictionary for `core.otlp_exporter`."""
    return {
        "name": "agent.turn",
        "run_id": run_id,
        "session_id": session_id,
        "request_id": request_id,
        "role": role,
        "tenant_id": tenant_id,
        "provider": route.provider,
        "model": turn.model_used or route.model,
        "tokens_in": turn.tokens_in,
        "tokens_out": turn.tokens_out,
        "cost_usd": turn.cost_usd,
        "latency_ms": turn.latency_ms,
    }


def apply_budget_downgrade(route: Any, budget_status: Any, fallback_model: tuple[str, str]) -> Any:
    """Downgrade non-local route to local fallback model when `BudgetStatus.hard_stopped`."""
    if (
        getattr(budget_status, "hard_stopped", False)
        and getattr(route, "provider", None) != "ollama"
    ):
        local_prov, local_model = fallback_model
        route.reason = f"[budget_downgrade→{local_prov}:{local_model}] {route.reason}"
        route.provider = local_prov
        route.model = local_model
        route.cost_per_1k = 0.0
    return route


async def maybe_compact_history(
    *,
    settings: Any,
    compactor: Any,
    llm: Any,
    config: Any,
    history: list,
    system_prompt: str,
    user_message: str,
    session_id: str,
) -> list:
    """Headroom compaction pre-pass (fail-safe to original history)."""
    mode = await settings.get_compaction_mode(config.compaction_default_mode)
    if mode == "off" or len(history) <= config.compaction_keep_recent:
        return history

    async def _summarize(joined: str) -> str:
        prompt = (
            "Ringkas percakapan agent berikut menjadi catatan padat yang menyimpan "
            "fakta, keputusan, dan konteks penting untuk melanjutkan. Jangan menambah "
            "informasi baru. Maksimal beberapa kalimat.\n\n" + joined[:8000]
        )
        if mode == "local":
            prov, mdl = config.compaction_local_model
        else:
            prov, mdl = config.fallback_chain[-1]
        text = ""
        async for chunk in llm.stream_with_fallback(
            prov, mdl, [{"role": "user", "content": prompt}]
        ):
            if chunk.type == "text":
                text += chunk.text
        return text

    reserve = compactor.estimate_context_tokens(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]
    )
    try:
        return await compactor.compact(
            history,
            _summarize,
            keep_recent=config.compaction_keep_recent,
            min_old_turns=config.compaction_min_old_turns,
            reserve_tokens=reserve,
        )
    except Exception as e:  # noqa: BLE001 — compaction gagal → truncation aman
        log.warning("compaction_failed", session=session_id, error=str(e))
        return history
