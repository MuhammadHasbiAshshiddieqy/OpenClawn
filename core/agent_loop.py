import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import AsyncGenerator

import structlog

from core.otlp_exporter import dispatch_otlp_span_background
from core.turn_planner import (
    apply_budget_downgrade,  # noqa: F401 — re-exported helper
    build_turn_evidence,
    build_turn_otlp_span,
    maybe_compact_history,
)

from infra.chat_sessions import ChatSessionStore
from infra.config import AppConfig, CONFIG
from infra.database import DatabaseManager
from infra.logging import log
from infra.settings import SettingsStore
from infra.workspace import CURRENT_WORKSPACE_ROOT
from core.post_turn import (
    generate_session_title,
    generator_model_of,
    render_history,
    run_post_turn,
)
from core.session_env import session_runtime_context
from core.router import SmartRouter
from core.agent_identity import agent_identity
from core.audit import RoutingAuditor
from core.budget import CostBudgetGuard
from core.calibration import CalibrationStore
from core.router_config import RouterConfigStore
from core.tool_audit import ToolAudit
from core.compactor import ContextCompactor
from core.checkpoint import RunCheckpointer, make_idempotency_key
from core.crystallizer import ConfidenceCrystallizer
from core.llm_client import LLMClient
from core.notifications import dispatch_event_background
from core.runtime_control import RUNTIME_CONTROL
from core.vision import normalize_images
from infra.tenant import current_tenant_id
from memory.layers import MemoryManager, load_workspace_knowledge
from memory.skill_decay import SkillDecayManager
from memory.skill_feedback import SkillFeedback
from memory.curator import SkillCuratorManager
from memory.user_model import UserModel
from core.tool_dispatch import (
    APPROVAL_PREVIEW_MAX_CHARS,
    ToolLoopDetector,
    _EXFIL_TOOLS,
    _FILE_WRITE_TOOLS,
    _PLAN_MODE_READ_ONLY_TOOLS,
    _PRIVATE_DATA_TOOLS,
    _TRUST_MODE_EXEMPT,
    _format_tool_params,
    can_parallelize_tool_batch,
    classify_tool_category,
    _format_tool_result,
    format_tool_action_label,
    _reads_private_data,
    _soul_allows_tool,
    summarize_tool_result,
    _trust_mode_exempt,
    _validate_tool_input,
    approval_preview,
    build_approval_diff,
    truncate_tool_output,
)
from core.bot_builder import is_valid_model_pair
from tools import TOOL_REGISTRY
from security.vault import Vault
from security.approval import ApprovalGate
from security.question import QuestionGate
from security.shield import Shield
from security.guardrails import GuardrailEngine, RailStage
from security.policy_engine import PolicyEngine
from core.guardrails_config import GuardrailConfigStore
from roles.registry import load_soul


@dataclass
class AgentConfig:
    role: str
    session_id: str
    user_id: str = "default"
    # Mode autopilot (CLAUDE.md §1, §17): agent berjalan TANPA manusia di depan.
    # Tool yang butuh approval TIDAK dieksekusi — diantri sebagai proposal pending
    # ke approval_log untuk ditinjau user nanti. Default False (sesi interaktif biasa).
    autopilot: bool = False
    # Working directory adaptif per-sesi (§ user request, ala Claude Code/OpenClaw):
    # folder pilihan user untuk SESI ini, menggantikan CONFIG.workspace_root global
    # hanya selama turn ini berjalan. None (default) → pakai CONFIG.workspace_root
    # (perilaku lama, tak ada perubahan). Divalidasi ada & directory di web/main.py
    # SEBELUM sampai sini (fail-closed: path tak valid tak pernah masuk ContextVar).
    workspace_override: str | None = None
    # Audit 2026-09-25 (#1): allowlist root folder kerja untuk turn ini. None →
    # warisi ContextVar yang sudah aktif (subtask Task Graph) atau default config
    # (`infra/workspace.py::default_workdir_roots`). web/main.py mengisi ini per
    # request dari RBAC — tuple kosong = user ini tak boleh pindah folder.
    workdir_roots: tuple[str, ...] | None = None
    # Audit 2026-09-25 (#11): access_role user pemilik turn (admin/member/viewer)
    # bila auth aktif; None = auth nonaktif / caller non-web. Dipakai tool yang
    # perlu RBAC (db_query admin-only di mode multi-user).
    access_role: str | None = None
    # Persist & muat ulang riwayat percakapan per-sesi dari DB (session_turns).
    # True (default) untuk single-agent chat: request web berikutnya (AgentLoop baru)
    # memuat kembali turn sebelumnya → agent ingat konteks (§ user report). False untuk
    # multi-agent: strategy sudah membangun transkrip sendiri di turn_input, memuat DB
    # akan menduplikasi & mencampur giliran antar-role dalam satu session_id.
    persist_history: bool = True
    # Trust mode per-sesi (§ user request otonomi): manusia SEDANG hadir di chat aktif
    # (beda dari autopilot — tanpa manusia sama sekali) dan memilih melewati klik
    # Approve untuk tool yang membutuhkannya. Tool TETAP dieksekusi sungguhan (via
    # ApprovalGate.auto_approve, bukan queue_proposal), hanya tercatat berbeda di
    # audit (decision="auto:trust_mode"). `_TRUST_MODE_EXEMPT` (di bawah) tak pernah
    # bisa dilewati toggle ini — code_run tetap SELALU approval (CLAUDE.md §1, aturan
    # non-negotiable, tidak disentuh oleh fitur ini). Default False (perilaku lama).
    trust_mode: bool = False
    # § Task Graph (DAG subtask, core/task_executor.py): identitas node saat
    # AgentLoop ini menjalankan SATU subtask dalam sebuah graph, bukan turn
    # chat biasa. None (default) = turn biasa, tak ada perubahan perilaku.
    # Diteruskan ke RoutingAuditor/ApprovalGate/ToolAudit (kolom nullable,
    # pola sama agent_identity) agar audit trail subtask query-able per graph.
    task_id: str | None = None
    node_id: str | None = None
    # § Subagent delegation (tools/subagent.py): batas kedalaman rekursi &
    # pembatasan allow-list eksplisit (mis. read_only=True).
    subagent_depth: int = 0
    allowed_tools_override: frozenset[str] | None = None
    # § Durable checkpoints (Q2 2027): ID eksekusi opsional + resume dari checkpoint.
    run_id: str | None = None
    resume_from_run_id: str | None = None
    tenant_id: str | None = None
    initial_taint: bool = False
    is_inter_agent_turn: bool = False
    # § Wave 12 (T3 Code & Orca UX): plan mode, per-turn model/effort, unsaved draft soul test
    plan_mode: bool = False
    model_override: tuple[str, str] | None = None
    reasoning_effort: str = "medium"
    soul_override: dict | None = None
    ephemeral: bool = False


@dataclass
class AgentEvent:
    """Event yang di-stream ke UI.

    `type="token"` → potongan jawaban (content) yang harus ditampilkan.
    `type="thinking"` → potongan reasoning model (bila ada): <think> lokal,
    extended-thinking Anthropic, atau parts.thought Gemini. Ditampilkan di blok
    collapsible terpisah, TIDAK masuk jawaban final.
    `type="status"` → sinyal proses (routing/thinking/tool/approval/fallback)
    agar user tahu agent sedang apa, bukan diam karena macet. `text` adalah
    label singkat untuk status, `detail` opsional (mis. nama model/tool).
    `type="usage"` → ringkasan biaya turn (tokens/cost/latency) di akhir run,
    dipakai conversation untuk mengagregasi total lintas-giliran.
    `type="file_created"` → tool penulis file (`_FILE_WRITE_TOOLS`) sukses;
    `text` = path file (dalam workspace) agar UI menampilkan link download
    (`GET /workspace/download?path=...`).
    `type="status", text="approval"` → tool butuh persetujuan manusia SEDANG
    menunggu; `approval_id` dipakai UI untuk kirim `POST /approve` (Approve/Reject)
    tanpa harus menunggu `approval_timeout_sec` (dulu: tak ada cara approve dari UI
    chat, semua tool butuh-approval selalu timeout).
    """

    type: str
    text: str = ""
    detail: str = ""
    usage: dict | None = None
    approval_id: str | None = None
    # Audit 2026-09-26: input tool UTUH (dibatasi) untuk kartu approval — `detail`
    # hanya chip ringkas. Lihat approval_preview().
    preview: str = ""
    replacement_text: str | None = None
    data: dict | None = None


@dataclass
class Turn:
    role: str
    content: str = ""
    tool_calls: list = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    model_used: str = ""
    cost_usd: float = 0.0
    latency_ms: int = 0
    fallback_used: bool = False
    # Audit 2026-09-25 (#5): model yang BENAR-BENAR menghasilkan tiap hop (setelah
    # fallback), bukan cuma pilihan router. Dipakai crystallizer agar evaluator
    # dipilih terhadap generator sebenarnya.
    models_used: list = field(default_factory=list)
    thinking_ms: int = 0
    thinking_preview: str = ""
    tool_summaries: list = field(default_factory=list)


# Audit 2026-09-25: referensi kuat ke task _post_turn yang sedang berjalan. Event
# loop hanya memegang weak reference ke Task (dokumentasi asyncio.create_task) —
# tanpa ini task post-turn (tulis memori, decay, crystallize) bisa di-GC di
# tengah jalan setelah request web selesai.
_BACKGROUND_TASKS: set[asyncio.Task] = set()

# Re-export untuk kompatibilitas mundur (lihat core/tool_dispatch.py).
__all__ = [
    "APPROVAL_PREVIEW_MAX_CHARS",
    "AgentConfig",
    "AgentEvent",
    "AgentLoop",
    "Turn",
    "_EXFIL_TOOLS",
    "_FILE_WRITE_TOOLS",
    "_PRIVATE_DATA_TOOLS",
    "_TRUST_MODE_EXEMPT",
    "_format_tool_params",
    "_format_tool_result",
    "_reads_private_data",
    "_soul_allows_tool",
    "_trust_mode_exempt",
    "_validate_tool_input",
    "approval_preview",
    "generator_model_of",
]


class AgentLoop:
    def __init__(
        self,
        agent_cfg: AgentConfig,
        db: DatabaseManager,
        config: AppConfig = CONFIG,
        approval: ApprovalGate | None = None,
        question_gate: QuestionGate | None = None,
    ):
        self.cfg = agent_cfg
        self.config = config
        self.db = db
        self.vault = Vault(db=self.db)
        self.llm = LLMClient(self.vault, config, db=self.db)
        tid = current_tenant_id(agent_cfg.tenant_id)
        self.memory = MemoryManager(
            agent_cfg.role,
            agent_cfg.session_id,
            db,
            user_id=agent_cfg.user_id,
            tenant_id=tid,
            config=config,
        )
        self.decay = SkillDecayManager(agent_cfg.role, db, config, tenant_id=tid)
        # nit #2: cache soul.toml sekali, jangan baca tiap turn (dukung soul_override draft)
        self._soul = self._load_soul_once()
        self.router = SmartRouter(
            role=agent_cfg.role,
            soul=self._soul if isinstance(agent_cfg.soul_override, dict) else None,
        )
        self.auditor = RoutingAuditor(db)
        # Loop tertutup #1: offset threshold hasil kalibrasi dibaca dari DB tiap turn
        # (async), lalu di-set ke router sebelum decide(). Default 0 = router asli.
        self.calibration = CalibrationStore(db)
        # Override peta tier→model dari /router (dibaca per-turn, di-set sebelum decide()).
        self.router_config = RouterConfigStore(db)
        # Telemetri tool: dicatat di _execute_tool (titik eksekusi terpusat).
        self.tool_audit = ToolAudit(db)
        self.compactor = ContextCompactor(config.max_context_tokens)
        self.crystallizer = ConfidenceCrystallizer(agent_cfg.role, self.llm, db, tenant_id=tid)
        # Compounding (I2/I3): jembatan outcome skill antar-turn (revive + promote + refine).
        self.skill_feedback = SkillFeedback(
            agent_cfg.role, db, self.decay, self.crystallizer, config
        )
        # Compounding (I1): konsolidasi skill mirip (throttled post-turn).
        self.curator = SkillCuratorManager(agent_cfg.role, db, self.llm, config, tenant_id=tid)
        # Compounding (I5, opsional): profil user naratif (default nonaktif, per-user scoped).
        self.user_model = UserModel(
            agent_cfg.role, db, self.llm, config, user_id=agent_cfg.user_id, tenant_id=tid
        )
        # ApprovalGate & QuestionGate di-inject dari Web UI agar resolve() mengenai
        # Future yang sama (AgentLoop dibuat baru per request, tapi gate harus shared).
        self.approval = approval or ApprovalGate(db, config)
        self.question_gate = question_gate or QuestionGate(config)
        self.shield = Shield()
        self.settings = SettingsStore(db)
        # Guardrails (ala NeMo): config on/off per rail dari app_settings; engine
        # dibangun per-turn agar perubahan UI langsung berlaku tanpa restart.
        self.guardrails_config = GuardrailConfigStore(db)
        self.checkpointer = RunCheckpointer(db)
        self._active_run_id: str | None = None
        self._resumed_hop: int = 0
        self._idempotency_results: dict[str, dict] = {}
        # Metadata sidebar riwayat chat (§ user report: chat selalu ke-reset, tak
        # ada cara buka chat baru/lanjutkan/hapus riwayat). Hanya relevan single-agent
        # (persist_history) — lihat _post_turn untuk generate judul.
        self.chat_sessions = ChatSessionStore(db, tenant_id=tid)
        self.history: list[Turn] = []
        # Keputusan 2026-09-26: True setelah turn ini menjalankan tool pembaca
        # data privat (lihat _PRIVATE_DATA_TOOLS). Di-reset tiap awal turn.
        self._private_data_read = False

        # Non-Human Identity (TODO.md § Prioritas 9.2): "{role}@{hash12}" dari
        # SELURUH soul.toml efektif — dihitung sekali di sini (soul sudah
        # di-cache), sama pola dengan self._soul di atas. Config berubah →
        # AgentLoop instance BERIKUTNYA (soul.toml dibaca ulang) otomatis
        # dapat identitas baru; instance yang sedang berjalan tetap konsisten
        # dengan identitas yang dihitung di awal, bukan berubah di tengah turn.
        self.agent_identity = agent_identity(self.cfg.role, self._soul)
        # Policy Engine (TODO.md § Prioritas 3): lapisan kondisi TAMBAHAN di atas
        # allow-list [tools] dan Tool.requires_approval statis — dibaca dari
        # soul.toml [policy.<tool_name>]. Section opsional; role tanpa [policy]
        # sama sekali → semua tool ALLOW default (perilaku lama tak berubah).
        self.policy_engine = PolicyEngine(self._soul.get("policy", {}))

    def _load_soul_once(self) -> dict:
        if isinstance(self.cfg.soul_override, dict):
            return self.cfg.soul_override
        return load_soul(self.cfg.role)

    async def _maybe_compact(self, memory_ctx: dict, user_message: str) -> list[Turn]:
        """Pre-pass compaction headroom (opt-in /settings). Delegated to core.turn_planner."""
        return await maybe_compact_history(
            settings=self.settings,
            compactor=self.compactor,
            llm=self.llm,
            config=self.config,
            history=self.history,
            system_prompt=self._soul["system_prompt"]["content"],
            user_message=user_message,
            session_id=self.cfg.session_id,
        )

    async def run(
        self, user_message: str, *, images: list[dict] | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        async with session_runtime_context(self.cfg, self.db):
            async for ev in self._run(user_message, images=images):
                yield ev

    async def _run(
        self, user_message: str, *, images: list[dict] | None = None
    ) -> AsyncGenerator[AgentEvent, None]:
        start = time.monotonic()
        self._private_data_read = bool(self.cfg.initial_taint)

        # Q2 2027: Global Kill-Switch check before any LLM or tool work.
        if await RUNTIME_CONTROL.is_kill_switch_active(self.db):
            yield AgentEvent(
                type="status", text="kill_switch", detail="Global kill-switch is active"
            )
            yield AgentEvent(type="token", text="Execution halted: global kill-switch is active.")
            return

        run_id = self.cfg.run_id or self.cfg.resume_from_run_id or f"run-{uuid.uuid4().hex[:16]}"
        self._active_run_id = run_id
        self._resumed_hop = 0
        self._idempotency_results = {}
        resumed_messages: list | None = None
        resumed_turn_meta: dict = {}
        if self.cfg.resume_from_run_id:
            tid = current_tenant_id(self.cfg.tenant_id)
            cp = await self.checkpointer.load(self.cfg.resume_from_run_id, tenant_id=tid)
            if cp is not None:
                if (
                    cp.get("tenant_id") == tid
                    and cp.get("role") == self.cfg.role
                    and (cp.get("user_id") or "default") == (self.cfg.user_id or "default")
                    and cp.get("session_id") == self.cfg.session_id
                ):
                    resumed_messages = list(cp.get("messages") or []) or None
                    self._resumed_hop = int(cp.get("hop_index") or 0)
                    self._idempotency_results = dict(cp.get("idempotency_results") or {})
                    resumed_turn_meta = dict(cp.get("turn") or {})
                    if resumed_turn_meta.get("private_data_read"):
                        self._private_data_read = True
                else:
                    log.warning(
                        "checkpoint_resume_scope_mismatch",
                        run_id=self.cfg.resume_from_run_id,
                        expected_role=self.cfg.role,
                        actual_role=cp.get("role"),
                    )

        RUNTIME_CONTROL.register_run(
            run_id,
            self.cfg.session_id,
            self.cfg.role,
            user_id=self.cfg.user_id,
            tenant_id=current_tenant_id(),
        )
        checkpoint_enabled = bool(
            not self.cfg.ephemeral
            and (self.cfg.persist_history or self.cfg.run_id or self.cfg.resume_from_run_id)
        )
        ctx_tokens = structlog.contextvars.bind_contextvars(run_id=run_id)
        try:
            if checkpoint_enabled:
                await self.checkpointer.start_run(
                    run_id,
                    self.cfg.session_id,
                    self.cfg.role,
                    user_message,
                    user_id=self.cfg.user_id,
                )
            async for ev in self._run_inner(
                user_message,
                start,
                run_id=run_id,
                checkpoint_enabled=checkpoint_enabled,
                resumed_messages=resumed_messages,
                resumed_turn_meta=resumed_turn_meta,
                images=images,
            ):
                yield ev
        finally:
            structlog.contextvars.reset_contextvars(**ctx_tokens)
            RUNTIME_CONTROL.unregister_run(run_id)

    async def _run_inner(
        self,
        user_message: str,
        start: float,
        *,
        run_id: str,
        checkpoint_enabled: bool,
        resumed_messages: list | None = None,
        resumed_turn_meta: dict | None = None,
        images: list[dict] | None = None,
    ) -> AsyncGenerator[AgentEvent, None]:
        try:
            normalized_images = normalize_images(images)
        except ValueError as exc:
            yield AgentEvent(type="error", text=str(exc))
            return
        persisted_user_message = (
            f"{user_message}\n[Attached images: {', '.join(i['name'] for i in normalized_images)}]"
            if normalized_images
            else user_message
        )

        # 0. Guardrails — INPUT rails (ala NeMo). Lapisan kosmetik, BUKAN pertahanan
        # utama (container isolation tetap utama, §17). Engine dibangun per-turn dari
        # config app_settings agar perubahan on/off di UI langsung berlaku.
        guardrails = GuardrailEngine(enabled=await self.guardrails_config.get_enabled())
        in_outcome = guardrails.check_input(user_message)
        if in_outcome.blocked:
            log.warning(
                "guardrail_blocked_input",
                session=self.cfg.session_id,
                reason=in_outcome.block_reason,
            )
            yield AgentEvent(type="token", text=in_outcome.block_reason)
            return

        # 1. Deteksi koreksi user (audit feedback) [#1]
        # Audit: JANGAN gate dengan self.history — AgentLoop dibuat baru tiap request
        # web (history selalu kosong di awal), sehingga koreksi tak pernah terdeteksi.
        # check_correction aman dipanggil selalu: hanya UPDATE bila ada event sebelumnya
        # untuk session ini (turn sebelumnya), berdasarkan session_id yang persisten.
        if self.cfg.is_inter_agent_turn or self.cfg.ephemeral:
            corrected = False
        else:
            corrected = await self.auditor.check_correction(user_message, self.cfg.session_id)
            # 1b. Compounding (I2/I3): resolusi outcome skill turn SEBELUMNYA berdasarkan
            # apakah turn ini mengoreksinya. Sukses → revive/promote; dikoreksi → reset/refine.
            try:
                await self.skill_feedback.resolve_previous(
                    self.cfg.session_id,
                    corrected,
                    correction_trace=user_message if corrected else "",
                )
            except Exception as e:  # noqa: BLE001 — lihat komentar di atas
                log.warning(
                    "skill_feedback_resolve_failed", session=self.cfg.session_id, error=str(e)
                )

        # 2–5a. Batch read independen secara paralel (skill, history, profile, router cfg, override)
        need_turns = self.cfg.persist_history and not self.history and not self.cfg.ephemeral

        async def _load_past_turns() -> list[dict]:
            if not need_turns:
                return []
            return await self.memory.load_turns(limit=self.config.session_history_turns)

        if self.cfg.ephemeral:
            active_skills, past, profile = [], [], ""
            threshold_offset, model_map, override = await asyncio.gather(
                self.calibration.get_offset(),
                self.router_config.get_map(),
                self.settings.get_model_override(),
            )
            memory_ctx: dict = {}
        else:
            (
                active_skills,
                past,
                profile,
                threshold_offset,
                model_map,
                override,
            ) = await asyncio.gather(
                self.decay.get_active_skills(query=user_message),
                _load_past_turns(),
                self.user_model.get_active_profile(),
                self.calibration.get_offset(),
                self.router_config.get_map(),
                self.settings.get_model_override(),
            )
            if need_turns:
                self.history = [Turn(role=t["role"], content=t["content"]) for t in past]

            # 3. Memory context (+ profil user I5 & .openclawn/context.md bila tersedia)
            memory_ctx = await self.memory.load_context(user_message, active_skills)
            if profile:
                memory_ctx["user_model"] = profile
            active_ws = CURRENT_WORKSPACE_ROOT.get() or self.config.workspace_root
            ws_knowledge = load_workspace_knowledge(active_ws)
            if ws_knowledge:
                memory_ctx["workspace_knowledge"] = ws_knowledge

        # 4. Compaction headroom (opt-in /settings, default OFF)
        history_for_build = await self._maybe_compact(memory_ctx, user_message)

        # 4b. Build messages (or resume from saved durable checkpoint messages)
        effective_soul = (self._soul.get("system_prompt") or {}).get("content", "")
        bot_knowledge = str((self._soul.get("meta") or {}).get("knowledge_notes") or "").strip()
        if bot_knowledge:
            effective_soul += f"\n\n### Bot Knowledge\n{bot_knowledge}"
        if self.cfg.ephemeral:
            soul_check = guardrails.check_input(effective_soul)
            if soul_check.blocked:
                log.warning(
                    "guardrail_blocked_ephemeral_soul",
                    session=self.cfg.session_id,
                    reason=soul_check.block_reason,
                )
                yield AgentEvent(type="token", text=soul_check.block_reason)
                return
        if self.cfg.plan_mode:
            effective_soul += (
                "\n\n### Plan Mode (Read-Only)\n"
                "You are in READ-ONLY planning mode. Do NOT attempt to edit files, write code "
                "to disk, or run shell commands. Explore context if needed, then produce a crisp, "
                "actionable step-by-step plan that the user can review and execute."
            )
        effort = (self.cfg.reasoning_effort or "medium").strip().lower()
        if effort == "low":
            effective_soul += (
                "\n\n### Response Style\nKeep reasoning brief and answer concisely and directly."
            )
        elif effort == "high":
            effective_soul += "\n\n### Response Style\nThink deeply about edge cases, trade-offs, and verification before answering."
        if resumed_messages:
            messages = resumed_messages
        else:
            messages = self.compactor.build(
                soul=effective_soul,
                memory=memory_ctx,
                history=history_for_build,
                user_message=user_message,
            )
            if normalized_images and messages and messages[-1].get("role") == "user":
                messages[-1]["images"] = normalized_images
        # Token-first (§1.4): ukur context window terpakai untuk meter budget di UI.
        context_tokens = self.compactor.estimate_context_tokens(messages)

        # 5. Route (soul-aware) + log [#1]
        self.router.threshold_offset = threshold_offset
        self.router.model_map = model_map
        route = (
            self.router.decide(messages, user_message, has_images=True)
            if normalized_images
            else self.router.decide(messages, user_message)
        )
        soul_pref = str((self._soul.get("routing") or {}).get("preferred_model") or "").strip()
        soul_override_pair: tuple[str, str] | None = None
        if ":" in soul_pref:
            sp, sm = soul_pref.split(":", 1)
            sp_c, sm_c = sp.strip().lower(), sm.strip()
            if is_valid_model_pair(sp_c, sm_c):
                soul_override_pair = (sp_c, sm_c)
        cfg_ov = None
        if self.cfg.model_override and len(self.cfg.model_override) == 2:
            cp, cm = self.cfg.model_override
            if is_valid_model_pair(cp, cm):
                cfg_ov = (cp.strip().lower(), cm.strip())
        if self.config.auth_active:
            eff_override = override or cfg_ov or soul_override_pair
        else:
            eff_override = cfg_ov or override or soul_override_pair
        if eff_override:
            ov_provider, ov_model = eff_override
            route.reason = f"[override→{ov_provider}:{ov_model}] {route.reason}"
            route.provider = ov_provider
            route.model = ov_model
            route.cost_per_1k = 0.0  # biaya nyata model override tak dipetakan; jangan tebak
        budget_cfg = await self.settings.get_budget_config(self.config)
        if budget_cfg["daily_budget_usd"] is not None:
            try:
                budget_status = await CostBudgetGuard(self.db, self.config).check_today()
                if budget_status.hard_stopped and route.provider != "ollama":
                    local_prov, local_model = next(
                        ((p, m) for p, m in self.config.fallback_chain if p == "ollama"),
                        ("ollama", "gemma4:e4b"),
                    )
                    apply_budget_downgrade(route, budget_status, (local_prov, local_model))
                    yield AgentEvent(
                        type="status",
                        text="budget_downgrade",
                        detail=f"{local_prov}:{local_model}",
                    )
                    dispatch_event_background(
                        self.db,
                        "budget_alert",
                        "Budget hard-stop: downgraded to local model",
                        f"{local_prov}:{local_model}",
                        {
                            "daily_spend_usd": budget_status.daily_spend_usd,
                            "daily_budget_usd": budget_status.daily_budget_usd,
                            "action": "downgrade",
                        },
                        tenant_id=current_tenant_id(),
                    )
                elif budget_status.soft_warning:
                    yield AgentEvent(
                        type="status",
                        text="budget_warning",
                        detail=(
                            f"${budget_status.daily_spend_usd:.4f} / "
                            f"${budget_status.daily_budget_usd:.2f}"
                        ),
                    )
                    dispatch_event_background(
                        self.db,
                        "budget_alert",
                        "Budget soft warning threshold reached",
                        f"${budget_status.daily_spend_usd:.4f} / ${budget_status.daily_budget_usd:.2f}",
                        {
                            "daily_spend_usd": budget_status.daily_spend_usd,
                            "daily_budget_usd": budget_status.daily_budget_usd,
                            "action": "warning",
                        },
                        tenant_id=current_tenant_id(),
                    )
            except Exception as e:  # noqa: BLE001 — gagal cek budget tak boleh mematikan turn
                log.warning("budget_check_failed", session=self.cfg.session_id, error=str(e))
        event_id = (
            None
            if self.cfg.ephemeral
            else await self.auditor.log_decision(
                self.cfg.session_id,
                self.cfg.role,
                user_message,
                route,
                user_id=self.cfg.user_id,
                agent_identity=self.agent_identity,
                task_id=self.cfg.task_id,
                node_id=self.cfg.node_id,
            )
        )
        # Status: beri tahu UI model/provider yang dipilih sebelum LLM dipanggil.
        yield AgentEvent(type="status", text="routing", detail=f"{route.provider}:{route.model}")

        # 6. Iterative tool loop (audit #10: bukan rekursif)
        rt = resumed_turn_meta or {}
        turn = Turn(
            role="assistant",
            model_used=str(rt.get("model_used") or route.model),
            content=str(rt.get("content") or ""),
            tokens_in=int(rt.get("tokens_in") or 0),
            tokens_out=int(rt.get("tokens_out") or 0),
        )
        tools_schema = self._tools_for_role()

        aborted = False
        async for event in self._run_tool_loop(
            messages,
            route,
            tools_schema,
            turn,
            run_id=run_id,
            checkpoint_enabled=checkpoint_enabled,
            start_hop=self._resumed_hop,
        ):
            if event.type == "status" and event.text == "aborted":
                aborted = True
            yield event

        if checkpoint_enabled:
            await self.checkpointer.mark_finished(
                run_id,
                status="aborted" if aborted else "completed",
                tenant_id=current_tenant_id(self.cfg.tenant_id),
            )
        if aborted:
            return

        # 6b. Guardrails — OUTPUT rails (ala NeMo). Gap terbesar OpenCLAWN sebelumnya:
        # tak ada yang memeriksa respons LLM. Catatan jujur: token sudah di-stream ke
        # UI (tak bisa ditarik), jadi rail bekerja pada turn.content LENGKAP — meredaksi
        # PII / memblokir kebocoran SEBELUM disimpan ke history & memori, lalu memberi
        # tahu UI agar bisa menandai/menimpa. Deteksi + redaksi-penyimpanan tetap bernilai.
        guardrail_status = "clean"
        guardrail_detail = ""
        if turn.content:
            out_outcome = guardrails.run(RailStage.OUTPUT, turn.content)
            if out_outcome.blocked:
                log.warning(
                    "guardrail_blocked_output",
                    session=self.cfg.session_id,
                    reason=out_outcome.block_reason,
                )
                turn.content = out_outcome.text  # pesan tahanan, jangan simpan teks asli
                guardrail_status, guardrail_detail = "blocked", out_outcome.block_reason
                yield AgentEvent(
                    type="guardrail",
                    text="blocked",
                    detail=out_outcome.block_reason,
                    replacement_text=out_outcome.text,
                )
            elif out_outcome.modified:
                redactions = [f for r in out_outcome.results for f in r.findings]
                log.info(
                    "guardrail_redacted_output",
                    session=self.cfg.session_id,
                    findings=redactions,
                )
                turn.content = out_outcome.text  # versi teredaksi disimpan & ditandai
                guardrail_status, guardrail_detail = "redacted", ", ".join(redactions)
                yield AgentEvent(
                    type="guardrail",
                    text="redacted",
                    detail=", ".join(redactions),
                    replacement_text=out_outcome.text,
                )

        # 7. Finalize
        turn.latency_ms = int((time.monotonic() - start) * 1000)
        turn.cost_usd = route.cost_per_1k * (turn.tokens_in + turn.tokens_out) / 1000
        self.history.append(Turn(role="user", content=persisted_user_message))
        self.history.append(turn)
        # Persist giliran sesi INI ke DB agar request BERIKUTNYA (AgentLoop baru)
        # dapat memuatnya kembali (§ user report: konteks percakapan hilang). Simpan
        # setelah guardrail OUTPUT agar transkrip = versi teredaksi, bukan teks asli.
        # Hanya single-agent (persist_history); multi-agent kelola transkrip sendiri.
        if self.cfg.persist_history and not self.cfg.ephemeral:
            await self.memory.append_turn("user", persisted_user_message)
            turn_meta: dict | None = None
            if (
                turn.thinking_ms
                or turn.thinking_preview
                or turn.tool_summaries
                or self.cfg.plan_mode
            ):
                if guardrail_status == "blocked":
                    safe_thinking = ""
                    safe_tools = [
                        {
                            "tool": t.get("tool"),
                            "category": t.get("category"),
                            "verb": t.get("verb"),
                            "ok": t.get("ok"),
                            "duration_ms": t.get("duration_ms"),
                        }
                        for t in turn.tool_summaries[:20]
                    ]
                else:
                    th_raw = (turn.thinking_preview or "")[:2000]
                    th_out = guardrails.run(RailStage.OUTPUT, th_raw) if th_raw else None
                    safe_thinking = (
                        "" if (th_out and th_out.blocked) else (th_out.text if th_out else "")
                    )
                    safe_tools = []
                    for t in turn.tool_summaries[:20]:
                        item = dict(t)
                        for field_k in ("target", "summary"):
                            val = str(item.get(field_k) or "")
                            if val:
                                f_out = guardrails.run(RailStage.OUTPUT, val)
                                item[field_k] = "" if f_out.blocked else f_out.text
                        safe_tools.append(item)
                turn_meta = {
                    "thinking_ms": int(turn.thinking_ms or 0),
                    "thinking_preview": safe_thinking,
                    "tools": safe_tools,
                    "plan_mode": bool(self.cfg.plan_mode),
                }
            await self.memory.append_turn("assistant", turn.content, meta=turn_meta)

        if not self.cfg.ephemeral:
            evidence = build_turn_evidence(route, active_skills, guardrail_status, guardrail_detail)
            await self.auditor.finalize(event_id, turn, evidence=evidence)
            ctx_vars = structlog.contextvars.get_contextvars()
            dispatch_otlp_span_background(
                build_turn_otlp_span(
                    run_id=run_id,
                    session_id=self.cfg.session_id,
                    role=self.cfg.role,
                    tenant_id=current_tenant_id(self.cfg.tenant_id),
                    route=route,
                    turn=turn,
                    request_id=str(ctx_vars.get("request_id") or ""),
                ),
                config=self.config,
            )

        # Ringkasan biaya turn → UI (conversation mengagregasi lintas-giliran).
        # context_tokens + max → meter budget token-first (§1.4); peringatan saat
        # mendekati batas dirender frontend dari rasio ini.
        yield AgentEvent(
            type="usage",
            usage={
                "event_id": event_id,
                "tokens_in": turn.tokens_in,
                "tokens_out": turn.tokens_out,
                "cost_usd": turn.cost_usd,
                "latency_ms": turn.latency_ms,
                "model": turn.model_used,
                "context_tokens": context_tokens,
                "max_context_tokens": self.config.max_context_tokens,
            },
        )

        # 8. Post-turn dengan error handling (audit #3: bukan fire-and-forget)
        if not self.cfg.ephemeral:
            # Snapshot history sebelum create_task — hindari race condition jika history berubah
            history_snapshot = list(self.history)
            task = asyncio.create_task(
                self._post_turn(user_message, turn, active_skills, history_snapshot)
            )
            _BACKGROUND_TASKS.add(task)
            task.add_done_callback(_BACKGROUND_TASKS.discard)
            task.add_done_callback(self._post_turn_done)

    def _post_turn_done(self, task: asyncio.Task) -> None:
        """Audit #3: log error jika background task gagal, jangan hilang diam-diam."""
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            log.error("post_turn_failed", error=str(exc), session=self.cfg.session_id)

    async def _run_tool_loop(
        self,
        messages: list,
        route,
        tools_schema: list,
        turn: Turn,
        *,
        run_id: str | None = None,
        checkpoint_enabled: bool = False,
        start_hop: int = 0,
    ) -> AsyncGenerator[AgentEvent, None]:
        """Audit #10: iterative, bukan rekursif."""
        hop = start_hop
        loop_detector = ToolLoopDetector()

        # Cap output lebih longgar saat tool tersedia (§ user report: "No answer"
        # — model reasoning-heavy kehabisan giliran SAAT MASIH merencanakan tool
        # mana yang dipakai, sebelum sempat bertindak/menjawab, dengan cap lama).
        # Turn tanpa tool tetap pakai default lama (llm_max_tokens_default).
        hop_max_tokens = (
            self.config.llm_max_tokens_with_tools
            if tools_schema
            else self.config.llm_max_tokens_default
        )
        effort = (self.cfg.reasoning_effort or "medium").strip().lower()
        if effort == "low":
            hop_max_tokens = min(hop_max_tokens, 2048)
        elif effort == "high":
            op_cap = max(
                int(self.config.llm_max_tokens_with_tools),
                int(self.config.llm_max_tokens_default),
            )
            hop_max_tokens = min(max(hop_max_tokens, 8192), op_cap)
        thinking_buf: list[str] = []
        thinking_len = 0

        while hop <= self.config.max_tool_hops:
            if run_id and await RUNTIME_CONTROL.check_gate(run_id, self.db) == "aborted":
                if checkpoint_enabled:
                    cp_messages = [{k: v for k, v in m.items() if k != "images"} for m in messages]
                    await self.checkpointer.save_hop(
                        run_id,
                        hop,
                        cp_messages,
                        self._idempotency_results,
                        {
                            "content": turn.content,
                            "tokens_in": turn.tokens_in,
                            "tokens_out": turn.tokens_out,
                            "model_used": turn.model_used,
                        },
                        status="aborted",
                    )
                yield AgentEvent(type="status", text="aborted", detail=run_id)
                return
            # Audit 2026-09-25: SEMUA tool call dalam satu hop dieksekusi (dulu
            # hanya yang TERAKHIR — panggilan paralel dari Claude/Gemini dibuang
            # diam-diam, dan Anthropic menolak giliran berikut karena tool_use
            # tanpa pasangan tool_result).
            pending_tools: list = []
            hop_model = route.model
            hop_text = ""
            hop_usage: dict = {}
            think_started: float | None = None
            # Status: LLM mulai memproses (mengisi gap antara request dan token pertama).
            yield AgentEvent(type="status", text="thinking")
            async for chunk in self.llm.stream_with_fallback(
                route.provider, route.model, messages, tools_schema, hop_max_tokens
            ):
                if chunk.type == "text":
                    if think_started is not None:
                        turn.thinking_ms += int((time.monotonic() - think_started) * 1000)
                        think_started = None
                    turn.content += chunk.text
                    hop_text += chunk.text
                    yield AgentEvent(type="token", text=chunk.text)
                elif chunk.type == "thinking":
                    if think_started is None:
                        think_started = time.monotonic()
                    if thinking_len < 2000:
                        piece = chunk.text[: 2000 - thinking_len]
                        thinking_buf.append(piece)
                        thinking_len += len(piece)
                    # Reasoning model → blok terpisah di UI. JANGAN masuk turn.content
                    # (itu jawaban final yang di-crystallize/diarsipkan, bukan nalar).
                    yield AgentEvent(type="thinking", text=chunk.text)
                elif chunk.type == "tool_call":
                    pending_tools.append(chunk)
                elif chunk.type == "usage":
                    hop_usage = chunk.usage
                elif chunk.type == "fallback" and chunk.fallback_used:
                    turn.fallback_used = True
                    hop_model = chunk.fallback_model or hop_model
                    yield AgentEvent(type="status", text="fallback", detail=hop_model)
            if think_started is not None:
                turn.thinking_ms += int((time.monotonic() - think_started) * 1000)
                think_started = None
            turn.thinking_preview = "".join(thinking_buf)
            turn.tokens_in += hop_usage.get("input_tokens", 0) or 0
            turn.tokens_out += hop_usage.get("output_tokens", 0) or 0
            turn.model_used = hop_model
            turn.models_used.append(hop_model)
            if run_id:
                RUNTIME_CONTROL.update_tokens(run_id, turn.tokens_in, turn.tokens_out)

            if not pending_tools:
                break  # tidak ada tool call → selesai

            executed: list[tuple] = []  # (chunk, call_id, result)
            stop = False
            # Fast path: concurrently execute read-only tool batches when safe
            # (all allow, no approval/ask_user/subagent, no mixed private+exfil taint).
            ran_parallel = False
            if len(pending_tools) >= 2:
                batch_names = [pt.tool_name for pt in pending_tools]
                batch_decisions = [
                    self.policy_engine.evaluate(pt.tool_name, pt.tool_input) for pt in pending_tools
                ]
                batch_actions = [d.action for d in batch_decisions]
                tid = current_tenant_id(self.cfg.tenant_id)
                from tools import resolve_tool

                batch_req_appr = [
                    bool(
                        (
                            (resolved := resolve_tool(pt.tool_name, tid)) is not None
                            and resolved.requires_approval
                        )
                        or dec.action == "require_approval"
                        or self._taint_requires_approval(pt.tool_name)
                    )
                    for pt, dec in zip(pending_tools, batch_decisions)
                ]
                batch_replayed = [
                    bool(
                        self.cfg.resume_from_run_id
                        and make_idempotency_key(hop, pt.tool_name, pt.tool_input)
                        in self._idempotency_results
                    )
                    for pt in pending_tools
                ]
                if not any(batch_replayed) and can_parallelize_tool_batch(
                    batch_names, batch_actions, batch_req_appr
                ):
                    if run_id and await RUNTIME_CONTROL.check_gate(run_id, self.db) == "aborted":
                        if checkpoint_enabled:
                            await self.checkpointer.save_hop(
                                run_id,
                                hop,
                                messages,
                                self._idempotency_results,
                                {
                                    "content": turn.content,
                                    "tokens_in": turn.tokens_in,
                                    "tokens_out": turn.tokens_out,
                                    "model_used": turn.model_used,
                                },
                                status="aborted",
                            )
                        yield AgentEvent(type="status", text="aborted", detail=run_id)
                        return
                    for pt in pending_tools:
                        loop_reason, loop_count = loop_detector.check(pt.tool_name, pt.tool_input)
                        if loop_reason:
                            log.warning(
                                loop_reason,
                                tool=pt.tool_name,
                                repeat=loop_count,
                                session=self.cfg.session_id,
                            )
                            yield AgentEvent(
                                type="status", text="loop_stopped", detail=pt.tool_name
                            )
                            stop = True
                            break
                    if not stop:
                        batch_ids = [
                            pt.tool_id or f"call_{uuid.uuid4().hex[:12]}" for pt in pending_tools
                        ]
                        ws_root = CURRENT_WORKSPACE_ROOT.get() or self.config.workspace_root
                        for pt, call_id in zip(pending_tools, batch_ids):
                            cat = classify_tool_category(pt.tool_name)
                            verb, target = format_tool_action_label(pt.tool_name, pt.tool_input)
                            param_preview = _format_tool_params(pt.tool_name, pt.tool_input)
                            yield AgentEvent(type="status", text="tool", detail=param_preview)
                            yield AgentEvent(
                                type="tool_start",
                                text=pt.tool_name,
                                detail=param_preview,
                                data={
                                    "call_id": call_id,
                                    "tool": pt.tool_name,
                                    "category": cat,
                                    "verb": verb,
                                    "target": target,
                                    "trusted": False,
                                    "replayed": False,
                                },
                            )
                        sem = asyncio.Semaphore(4)

                        async def _run_parallel_tool(pt_item):
                            async with sem:
                                t0 = time.monotonic()
                                res_val = await self._execute_tool(
                                    pt_item.tool_name,
                                    pt_item.tool_input,
                                    approval_id=None,
                                    bypass_approval=False,
                                )
                                return res_val, int((time.monotonic() - t0) * 1000)

                        batch_results = await asyncio.gather(
                            *[_run_parallel_tool(pt) for pt in pending_tools]
                        )
                        for pt, call_id, (res, dur_ms) in zip(
                            pending_tools, batch_ids, batch_results
                        ):
                            if checkpoint_enabled:
                                ik = make_idempotency_key(hop, pt.tool_name, pt.tool_input)
                                self._idempotency_results[ik] = (
                                    res if isinstance(res, dict) else {"result": str(res)}
                                )
                            cat = classify_tool_category(pt.tool_name)
                            verb, target = format_tool_action_label(pt.tool_name, pt.tool_input)
                            summary = summarize_tool_result(
                                pt.tool_name,
                                res,
                                tool_input=pt.tool_input,
                                workspace_root=ws_root,
                            )
                            yield AgentEvent(
                                type="tool_done",
                                text=pt.tool_name,
                                detail=summary["summary"],
                                data={
                                    "call_id": call_id,
                                    "tool": pt.tool_name,
                                    "category": cat,
                                    "verb": verb,
                                    "target": target,
                                    "duration_ms": dur_ms,
                                    **summary,
                                },
                            )
                            if len(turn.tool_summaries) < 20:
                                turn.tool_summaries.append(
                                    {
                                        "tool": pt.tool_name,
                                        "category": cat,
                                        "verb": verb,
                                        "target": target,
                                        "ok": summary["ok"],
                                        "summary": summary["summary"],
                                        "duration_ms": dur_ms,
                                    }
                                )
                            turn.tool_calls.append({"name": pt.tool_name, "input": pt.tool_input})
                            executed.append((pt, call_id, res))
                        ran_parallel = True

            for pending_tool in [] if (ran_parallel or stop) else pending_tools:
                if run_id and await RUNTIME_CONTROL.check_gate(run_id, self.db) == "aborted":
                    if checkpoint_enabled:
                        await self.checkpointer.save_hop(
                            run_id,
                            hop,
                            messages,
                            self._idempotency_results,
                            {
                                "content": turn.content,
                                "tokens_in": turn.tokens_in,
                                "tokens_out": turn.tokens_out,
                                "model_used": turn.model_used,
                                "private_data_read": self._private_data_read,
                                "creator_access_role": self.cfg.access_role,
                            },
                            status="aborted",
                            tenant_id=current_tenant_id(self.cfg.tenant_id),
                        )
                    yield AgentEvent(type="status", text="aborted", detail=run_id)
                    return
                loop_reason, loop_count = loop_detector.check(
                    pending_tool.tool_name, pending_tool.tool_input
                )
                if loop_reason:
                    log.warning(
                        loop_reason,
                        tool=pending_tool.tool_name,
                        repeat=loop_count,
                        session=self.cfg.session_id,
                    )
                    yield AgentEvent(
                        type="status",
                        text="loop_stopped",
                        detail=pending_tool.tool_name,
                    )
                    stop = True
                    break

                # Policy Engine (TODO.md § Prioritas 3): dievaluasi DI SINI (bukan hanya
                # di _execute_tool) agar status UI & keputusan trust-mode-bypass di bawah
                # konsisten dengan apa yang benar-benar terjadi saat eksekusi — tanpa ini,
                # tool yang defaultnya requires_approval=False (mis. shell_run) tapi
                # dipaksa approval oleh policy akan salah tampil sebagai chip "tool" biasa.
                from tools import resolve_tool

                tool_obj = resolve_tool(
                    pending_tool.tool_name, current_tenant_id(self.cfg.tenant_id)
                )
                policy_decision = self.policy_engine.evaluate(
                    pending_tool.tool_name, pending_tool.tool_input
                )
                policy_forces_approval = policy_decision.action == "require_approval"
                taint_forces_approval = self._taint_requires_approval(pending_tool.tool_name)
                requires_approval_effective = (
                    bool(tool_obj and tool_obj.requires_approval)
                    or policy_forces_approval
                    or taint_forces_approval
                )

                bypass_approval = (
                    self.cfg.trust_mode
                    and not self.cfg.autopilot
                    and not _trust_mode_exempt(
                        pending_tool.tool_name,
                        pending_tool.tool_input,
                        tenant_id=current_tenant_id(self.cfg.tenant_id),
                    )
                    and not policy_forces_approval
                    and not taint_forces_approval
                )

                idem_key = make_idempotency_key(
                    hop, pending_tool.tool_name, pending_tool.tool_input
                )
                is_replayed = bool(
                    self.cfg.resume_from_run_id and idem_key in self._idempotency_results
                )
                approval_id = None
                call_id = pending_tool.tool_id or f"call_{uuid.uuid4().hex[:12]}"
                ws_root = CURRENT_WORKSPACE_ROOT.get() or self.config.workspace_root
                cat = classify_tool_category(pending_tool.tool_name)
                verb, target = format_tool_action_label(
                    pending_tool.tool_name, pending_tool.tool_input
                )
                dur_ms = 0
                precomputed_diff: str | None = None
                if is_replayed:
                    if not self._tool_allowed(pending_tool.tool_name):
                        result = {
                            "error": f"Tool '{pending_tool.tool_name}' tidak diizinkan untuk role '{self.cfg.role}'"
                        }
                    elif policy_decision.action == "deny":
                        result = {
                            "error": f"Tool '{pending_tool.tool_name}' ditolak oleh policy: {policy_decision.reason}"
                        }
                    else:
                        result = self._idempotency_results[idem_key]
                        if _reads_private_data(pending_tool.tool_name) or (
                            isinstance(result, dict) and result.get("_private_data_read")
                        ):
                            self._private_data_read = True
                    yield AgentEvent(
                        type="status",
                        text="tool",
                        detail=f"{pending_tool.tool_name}(replayed)",
                    )
                    yield AgentEvent(
                        type="tool_start",
                        text=pending_tool.tool_name,
                        detail=f"{pending_tool.tool_name}(replayed)",
                        data={
                            "call_id": call_id,
                            "tool": pending_tool.tool_name,
                            "category": cat,
                            "verb": verb,
                            "target": target,
                            "trusted": False,
                            "replayed": True,
                        },
                    )
                else:
                    tool_allowed_pre = self._tool_allowed(pending_tool.tool_name)
                    policy_denied_pre = policy_decision.action == "deny"
                    param_preview = _format_tool_params(
                        pending_tool.tool_name, pending_tool.tool_input
                    )
                    if not tool_allowed_pre or policy_denied_pre:
                        yield AgentEvent(type="status", text="tool", detail=param_preview)
                    elif pending_tool.tool_name == "ask_user":
                        question = str(pending_tool.tool_input.get("question", "")).strip()
                        raw_opts = pending_tool.tool_input.get("options")
                        clean_opts = (
                            [
                                str(o).strip()[:120]
                                for o in raw_opts
                                if isinstance(o, (str, int, float)) and str(o).strip()
                            ][:6]
                            if isinstance(raw_opts, list)
                            else []
                        )
                        yield AgentEvent(
                            type="status",
                            text="question",
                            detail=question,
                            data={"options": clean_opts} if clean_opts else None,
                        )
                    elif requires_approval_effective and bypass_approval:
                        yield AgentEvent(type="status", text="tool_trusted", detail=param_preview)
                    elif requires_approval_effective and not self.cfg.autopilot:
                        approval_id = uuid.uuid4().hex
                        yield AgentEvent(
                            type="status",
                            text="approval",
                            detail=param_preview,
                            approval_id=approval_id,
                            preview=approval_preview(
                                pending_tool.tool_input,
                                tool_name=pending_tool.tool_name,
                                workspace_root=ws_root,
                            ),
                        )
                    elif pending_tool.tool_name == "spawn_subagent":
                        sub_label = str(
                            pending_tool.tool_input.get("label")
                            or pending_tool.tool_input.get("role")
                            or f"{len(pending_tool.tool_input.get('tasks') or [])} subagents"
                        )
                        yield AgentEvent(
                            type="subagent",
                            text="start",
                            detail=sub_label,
                            preview=approval_preview(pending_tool.tool_input),
                        )
                        yield AgentEvent(
                            type="status", text="tool", detail=f"spawn_subagent({sub_label})"
                        )
                    else:
                        yield AgentEvent(type="status", text="tool", detail=param_preview)
                    yield AgentEvent(
                        type="tool_start",
                        text=pending_tool.tool_name,
                        detail=param_preview,
                        data={
                            "call_id": call_id,
                            "tool": pending_tool.tool_name,
                            "category": cat,
                            "verb": verb,
                            "target": target,
                            "trusted": bool(
                                tool_allowed_pre
                                and not policy_denied_pre
                                and requires_approval_effective
                                and bypass_approval
                            ),
                            "replayed": False,
                        },
                    )
                    if (
                        tool_allowed_pre
                        and not policy_denied_pre
                        and pending_tool.tool_name in _FILE_WRITE_TOOLS
                        and isinstance(pending_tool.tool_input, dict)
                    ):
                        precomputed_diff = build_approval_diff(
                            pending_tool.tool_name,
                            pending_tool.tool_input,
                            workspace_root=ws_root,
                        )
                    t0 = time.monotonic()
                    result = await self._execute_tool(
                        pending_tool.tool_name,
                        pending_tool.tool_input,
                        approval_id=approval_id,
                        bypass_approval=bypass_approval,
                    )
                    dur_ms = int((time.monotonic() - t0) * 1000)
                    if checkpoint_enabled:
                        self._idempotency_results[idem_key] = (
                            result if isinstance(result, dict) else {"result": str(result)}
                        )
                summary = summarize_tool_result(
                    pending_tool.tool_name,
                    result,
                    tool_input=pending_tool.tool_input,
                    workspace_root=ws_root,
                    precomputed_diff=precomputed_diff,
                )
                yield AgentEvent(
                    type="tool_done",
                    text=pending_tool.tool_name,
                    detail=summary["summary"],
                    data={
                        "call_id": call_id,
                        "tool": pending_tool.tool_name,
                        "category": cat,
                        "verb": verb,
                        "target": target,
                        "duration_ms": dur_ms,
                        **summary,
                    },
                )
                if len(turn.tool_summaries) < 20:
                    turn.tool_summaries.append(
                        {
                            "tool": pending_tool.tool_name,
                            "category": cat,
                            "verb": verb,
                            "target": target,
                            "ok": summary["ok"],
                            "summary": summary["summary"],
                            "duration_ms": dur_ms,
                        }
                    )
                if (
                    pending_tool.tool_name == "todo_write"
                    and isinstance(result, dict)
                    and result.get("ok")
                    and result.get("items")
                ):
                    yield AgentEvent(
                        type="todo_update",
                        text="todo_write",
                        data={"items": result["items"], "counts": result.get("counts") or {}},
                    )
                if pending_tool.tool_name == "spawn_subagent":
                    yield AgentEvent(
                        type="subagent",
                        text="done",
                        detail=str(
                            pending_tool.tool_input.get("label")
                            or pending_tool.tool_input.get("role")
                            or "subagents"
                        ),
                        usage=result if isinstance(result, dict) else {"summary": str(result)},
                    )
                turn.tool_calls.append(
                    {"name": pending_tool.tool_name, "input": pending_tool.tool_input}
                )
                if (
                    pending_tool.tool_name in _FILE_WRITE_TOOLS
                    and isinstance(result, dict)
                    and result.get("ok")
                    and result.get("path")
                ):
                    yield AgentEvent(type="file_created", text=str(result["path"]))
                executed.append((pending_tool, call_id, result))

            # Tulis KEMBALI giliran tool ke messages: (1) assistant yang MEMANGGIL tool,
            # (2) hasil tool. Sebelumnya HANYA hasil yang di-append — model (terutama
            # Gemma/DeepSeek lokal) tak melihat rekaman bahwa IA sendiri sudah memanggil
            # tool, jadi ia memanggil ULANG tool yang sama (§ user report: "terus menerus
            # write file"). Format internal bergaya OpenAI/Ollama; core/llm_client.py
            # menerjemahkannya per provider (tool_use/tool_result Anthropic,
            # functionCall/functionResponse Gemini). `id` memasangkan hasil ke
            # panggilannya; teks hop ini (tanpa markup tool call plain-text) ikut
            # disimpan agar penjelasan model sebelum memanggil tool tak hilang.
            if executed:
                hop_content, _ = LLMClient.parse_plaintext_tool_calls(hop_text)
                messages.append(
                    {
                        "role": "assistant",
                        "content": hop_content,
                        "tool_calls": [
                            {
                                "id": call_id,
                                "function": {
                                    "name": call.tool_name,
                                    "arguments": call.tool_input,
                                },
                                **(
                                    {"thought_signature": call.tool_signature}
                                    if call.tool_signature
                                    else {}
                                ),
                            }
                            for call, call_id, _ in executed
                        ],
                    }
                )
                for call, call_id, result in executed:
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": call.tool_name,
                            "content": _format_tool_result(call.tool_name, result),
                        }
                    )
            if stop:
                break
            hop += 1
            if checkpoint_enabled and run_id:
                cp_messages = [{k: v for k, v in m.items() if k != "images"} for m in messages]
                await self.checkpointer.save_hop(
                    run_id,
                    hop,
                    cp_messages,
                    self._idempotency_results,
                    {
                        "content": turn.content,
                        "tokens_in": turn.tokens_in,
                        "tokens_out": turn.tokens_out,
                        "model_used": turn.model_used,
                        "private_data_read": self._private_data_read,
                        "creator_access_role": self.cfg.access_role,
                    },
                    status="running",
                    tenant_id=current_tenant_id(self.cfg.tenant_id),
                )

    async def _execute_tool(
        self,
        name: str,
        input_data: dict,
        approval_id: str | None = None,
        bypass_approval: bool = False,
    ) -> dict:
        public_input = {k: v for k, v in (input_data or {}).items() if not str(k).startswith("_")}
        tid = current_tenant_id(self.cfg.tenant_id)
        from tools import resolve_tool

        tool = resolve_tool(name, tid)
        if not tool:
            return {"error": f"Tool '{name}' tidak ditemukan"}

        if not self._tool_allowed(name):
            return {"error": f"Tool '{name}' tidak diizinkan untuk role {self.cfg.role}"}

        if name == "ask_user":
            question = str(public_input.get("question", "")).strip()
            if not question:
                return {"error": "ask_user butuh field 'question'"}
            owner_uid = (
                self.cfg.user_id if self.cfg.user_id and self.cfg.user_id != "default" else None
            )
            answer = await self.question_gate.ask(
                self.cfg.session_id,
                question,
                tenant_id=tid,
                owner_user_id=owner_uid,
            )
            return {"answer": answer}

        schema_err = _validate_tool_input(tool, public_input)
        if schema_err:
            return {"error": schema_err}

        policy_decision = self.policy_engine.evaluate(name, public_input)
        if policy_decision.action == "deny":
            return {"error": f"Tool '{name}' ditolak oleh policy: {policy_decision.reason}"}
        policy_forces_approval = policy_decision.action == "require_approval"

        approval_granted = False
        if tool.requires_approval or policy_forces_approval or self._taint_requires_approval(name):
            if self.cfg.ephemeral:
                return {
                    "proposed": True,
                    "ephemeral": True,
                    "note": (
                        f"Dry-run playground: '{name}' requires approval and was not executed."
                    ),
                }
            if self.cfg.autopilot:
                await self.approval.queue_proposal(
                    self.cfg.session_id,
                    name,
                    public_input,
                    task_id=self.cfg.task_id,
                    node_id=self.cfg.node_id,
                    owner_user_id=self.cfg.user_id if self.cfg.user_id != "default" else None,
                )
                return {
                    "proposed": True,
                    "note": (
                        f"Aksi '{name}' butuh persetujuan & tidak dijalankan otomatis di "
                        "autopilot. Diantri sebagai proposal untuk ditinjau user. "
                        "Lanjutkan tanpa hasil aksi ini."
                    ),
                }
            if (
                bypass_approval
                and not _trust_mode_exempt(name, public_input, tenant_id=tid)
                and not policy_forces_approval
                and not self._taint_requires_approval(name)
            ):
                approved = await self.approval.auto_approve(
                    self.cfg.session_id,
                    name,
                    public_input,
                    agent_identity=self.agent_identity,
                    task_id=self.cfg.task_id,
                    node_id=self.cfg.node_id,
                )
            else:
                approved = await self.approval.request(
                    self.cfg.session_id,
                    name,
                    public_input,
                    approval_id=approval_id,
                    owner_user_id=self.cfg.user_id if self.cfg.user_id != "default" else None,
                    agent_identity=self.agent_identity,
                    task_id=self.cfg.task_id,
                    node_id=self.cfg.node_id,
                )
            if not approved:
                return {"error": f"Tool '{name}' ditolak oleh user"}
            approval_granted = True

        exec_input = {**public_input, "_tenant_id": tid}
        if name in (
            "todo_write",
            "report_blocker",
            "set_workdir",
            "memory_search",
            "memory_write",
            "build_sandbox_image",
            "task_graph_submit",
            "spawn_subagent",
            "sandbox_persist_enable",
        ):
            exec_input["_session_id"] = self.cfg.session_id
            exec_input["_role"] = self.cfg.role
        if name in ("task_graph_submit", "spawn_subagent", "memory_search", "memory_write"):
            exec_input["_user_id"] = self.cfg.user_id
        if name in ("spawn_subagent", "task_graph_submit"):
            exec_input["_access_role"] = self.cfg.access_role
            exec_input["_subagent_depth"] = self.cfg.subagent_depth
            exec_input["_task_id"] = self.cfg.task_id
            exec_input["_workspace_override"] = self.cfg.workspace_override
            exec_input["_workdir_roots"] = self.cfg.workdir_roots
            exec_input["_allowed_tools_override"] = self.cfg.allowed_tools_override
            exec_input["_private_data_read"] = self._private_data_read
        if name == "db_query":
            exec_input["_access_role"] = self.cfg.access_role
        if name == "http_request" or name.startswith("custom__"):
            exec_input["_role"] = self.cfg.role
        if name.startswith("mcp__"):
            exec_input["_role"] = self.cfg.role
            exec_input["_policy_engine"] = self.policy_engine
            exec_input["_allowed_tools_override"] = self.cfg.allowed_tools_override
            exec_input["_approval_granted"] = approval_granted

        started = time.monotonic()
        outcome = "ok"
        try:
            timeout = getattr(tool, "timeout_sec", None) or self.config.tool_timeout_sec
            result = await asyncio.wait_for(
                tool.execute(exec_input, vault=self.vault, db=self.db),
                timeout=timeout,
            )
            result = self._truncate_tool_output(result)
            if isinstance(result, dict) and result.pop("_private_data_read", False):
                self._private_data_read = True
            if _reads_private_data(name) and not (isinstance(result, dict) and result.get("error")):
                self._private_data_read = True
        except asyncio.TimeoutError:
            outcome = "timeout"
            log.warning("tool_timeout", tool=name, session=self.cfg.session_id)
            result = {"error": f"Tool '{name}' melebihi batas waktu {timeout}s"}
        except Exception as exc:  # noqa: BLE001 — tool pihak ketiga, kegagalan harus anggun
            outcome = "error"
            log.error("tool_failed", tool=name, error=str(exc), session=self.cfg.session_id)
            result = {"error": f"Tool '{name}' gagal: {exc}"}
        finally:
            latency_ms = int((time.monotonic() - started) * 1000)
            await self.tool_audit.record(
                self.cfg.session_id,
                self.cfg.role,
                name,
                outcome,
                latency_ms,
                user_id=self.cfg.user_id,
                task_id=self.cfg.task_id,
                node_id=self.cfg.node_id,
            )
        return result

    def _taint_requires_approval(self, name: str) -> bool:
        """True bila tool kanal-keluar dipanggil SETELAH turn ini membaca data
        privat (keputusan 2026-09-26, lihat _PRIVATE_DATA_TOOLS)."""
        if not self._private_data_read:
            return False
        return name in _EXFIL_TOOLS or name.startswith(("custom__", "mcp__"))

    def _truncate_tool_output(self, result: dict) -> dict:
        """Potong field teks panjang ke tool_max_output (token-first §1.4) secara seragam."""
        return truncate_tool_output(result, self.config.tool_max_output)

    def _tool_allowed(self, name: str) -> bool:
        cfg = getattr(self, "cfg", None)
        from tools import resolve_tool

        tid = current_tenant_id(getattr(cfg, "tenant_id", None)) if cfg is not None else None
        tool_obj = resolve_tool(name, tid)
        if tool_obj is None and cfg is not None:
            raw_obj = TOOL_REGISTRY.get(name)
            if raw_obj is not None and getattr(raw_obj, "tenant_id", None) not in (None, tid):
                return False
        tool_tenant = getattr(tool_obj, "tenant_id", None)
        if tool_tenant is not None and cfg is not None:
            if tool_tenant != current_tenant_id(getattr(cfg, "tenant_id", None)):
                return False
        if cfg is not None:
            if cfg.plan_mode and name not in _PLAN_MODE_READ_ONLY_TOOLS:
                return False
            if name == "spawn_subagent" and cfg.subagent_depth >= 2:
                return False
            if cfg.allowed_tools_override is not None and name not in cfg.allowed_tools_override:
                return False
        if _soul_allows_tool(self._soul, name):
            if name.startswith("custom__") and cfg is not None and tool_obj is not None:
                allowed_roles = getattr(tool_obj, "allowed_roles", ())
                if allowed_roles and cfg.role not in allowed_roles:
                    return False
            return True
        if name.startswith("custom__") and cfg is not None:
            allowed_roles = getattr(tool_obj, "allowed_roles", ())
            return cfg.role in allowed_roles
        return False

    def _tools_for_role(self) -> list:
        """Nit #1: hanya kirim schema tool yang diizinkan ke LLM."""
        cfg = getattr(self, "cfg", None)
        tid = current_tenant_id(getattr(cfg, "tenant_id", None)) if cfg is not None else "default"
        seen: set[str] = set()
        out: list = []
        for t in TOOL_REGISTRY.values():
            if t.name in seen:
                continue
            if getattr(t, "tenant_id", None) not in (None, tid):
                continue
            if self._tool_allowed(t.name):
                seen.add(t.name)
                out.append(t.schema())
        return out

    async def _post_turn(
        self, user_message: str, turn: Turn, active_skills: list, history_snapshot: list
    ) -> None:
        """Background: tulis memori + decay pass + crystallize jika syarat terpenuhi."""
        await run_post_turn(self, user_message, turn, active_skills, history_snapshot)

    async def _generate_session_title(self, user_message: str) -> None:
        await generate_session_title(
            self.llm, self.chat_sessions, self.config, self.cfg.session_id, user_message
        )

    @staticmethod
    def _render_history(history: list[Turn]) -> str:
        """Serialisasi history jadi teks untuk arsip L4 (full_content yang bisa di-search)."""
        return render_history(history)
