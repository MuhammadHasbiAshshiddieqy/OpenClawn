"""Post-turn background housekeeping extracted from `core/agent_loop.py`.

Handles session touch + title generation, L1 checkpoint, L4 session archive,
skill decay/feedback/curation, router calibration, user model updates, and
confidence-gated skill crystallization.
"""

from __future__ import annotations

from infra.chat_sessions import truncate_for_title_prompt
from infra.logging import log


def generator_model_of(turn) -> str:
    """Generator reported to crystallizer; mixed fallback turns get an unverified label."""
    distinct = list(dict.fromkeys(turn.models_used))
    if len(distinct) > 1:
        return "mixed:" + "+".join(distinct)
    return distinct[0] if distinct else turn.model_used


def render_history(history: list) -> str:
    """Serialize conversation history for searchable L4 archive storage."""
    return "\n".join(f"{t.role}: {t.content}" for t in history if t.content)


async def generate_session_title(
    llm, chat_sessions, config, session_id: str, user_message: str
) -> None:
    """Generate a concise sidebar title from head+tail words of the first prompt."""
    try:
        prov, mdl = config.compaction_local_model
        prompt = (
            "Buat judul chat SANGAT singkat (maksimal 6 kata, tanpa tanda kutip, "
            "tanpa titik di akhir) yang merangkum topik pesan berikut:\n\n"
            + truncate_for_title_prompt(user_message)
        )
        title = ""
        async for chunk in llm.stream_with_fallback(
            prov, mdl, [{"role": "user", "content": prompt}]
        ):
            if chunk.type == "text":
                title += chunk.text
        title = title.strip()
        if title:
            await chat_sessions.set_title(session_id, title)
    except Exception as exc:  # noqa: BLE001 — cosmetic title must never fail a turn
        log.warning("session_title_generation_failed", session=session_id, error=str(exc))


async def run_post_turn(
    agent, user_message: str, turn, active_skills: list, history_snapshot: list
) -> None:
    """Run all post-turn persistence, compounding, and crystallization tasks."""
    if agent.cfg.persist_history:
        await agent.chat_sessions.touch(agent.cfg.session_id)
        if not await agent.chat_sessions.has_title(agent.cfg.session_id):
            await agent._generate_session_title(user_message)

    if turn.content:
        await agent.memory.update_checkpoint(turn.content)

    if len(history_snapshot) >= agent.config.archive_after_turns:
        await agent.memory.archive_session(
            summary=turn.content[:200],
            full_content=agent._render_history(history_snapshot),
        )

    await agent.decay.maybe_run_decay_pass()

    used_ids = [s["id"] for s in active_skills if s.get("id") is not None]
    await agent.skill_feedback.record_usage(agent.cfg.session_id, used_ids)

    await agent.curator.maybe_run_curation_pass()
    await agent.calibration.maybe_auto_apply(agent.config)
    await agent.user_model.maybe_update()

    if agent.crystallizer.should_attempt(history_snapshot):
        await agent.crystallizer.crystallize(
            task=user_message,
            solution=turn.content,
            history=history_snapshot,
            generator_model=generator_model_of(turn),
        )
