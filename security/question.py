import asyncio
import uuid
from dataclasses import dataclass, field

from infra.config import AppConfig
from infra.logging import log
from infra.tenant import current_tenant_id


@dataclass
class PendingQuestion:
    """Pertanyaan klarifikasi dari agent yang menunggu jawaban user dari Web UI."""

    question_id: str
    session_id: str
    question: str
    future: asyncio.Future = field(default_factory=lambda: asyncio.get_event_loop().create_future())
    tenant_id: str = "default"
    owner_user_id: str | None = None


class QuestionGate:
    """
    Klarifikasi human-in-the-loop untuk tool `ask_user`.

    Analog `ApprovalGate` tapi untuk pertanyaan terbuka (bukan ya/tidak):
    `ask()` membuat Future dan menunggu user mengetik jawaban di Web UI
    (via `resolve()`). Bila user tidak menjawab dalam `approval_timeout_sec`
    → kembalikan penanda "tidak dijawab" sehingga agent bisa melanjutkan
    dengan asumsi, bukan menggantung.

    Ephemeral by design: tidak ada tabel DB — jawaban klarifikasi tidak punya
    nilai audit seperti keputusan approval (CLAUDE.md §6, jangan tambah skema
    tanpa kebutuhan). State hanya Future in-memory + registry per session.
    """

    NO_ANSWER = "[user tidak menjawab dalam batas waktu]"

    def __init__(self, config: AppConfig):
        self.config = config
        self._pending: dict[str, PendingQuestion] = {}
        self._coordinator = None

    def set_coordinator(self, coord) -> None:
        self._coordinator = coord

    async def ask(
        self,
        session_id: str,
        question: str,
        *,
        tenant_id: str | None = None,
        owner_user_id: str | None = None,
    ) -> str:
        """Ajukan pertanyaan & tunggu jawaban user. Timeout → NO_ANSWER (fail-soft)."""
        question_id = uuid.uuid4().hex
        tid = current_tenant_id(tenant_id)
        pending = PendingQuestion(
            question_id=question_id,
            session_id=session_id,
            question=question,
            tenant_id=tid,
            owner_user_id=owner_user_id,
        )
        self._pending[question_id] = pending
        try:
            answer = await asyncio.wait_for(
                pending.future, timeout=self.config.approval_timeout_sec
            )
        except asyncio.TimeoutError:
            # Fail-soft: beda dari approval (yang fail-safe DENY). Pertanyaan tak
            # dijawab tidak berbahaya — biarkan agent lanjut dengan asumsi.
            log.warning("question_timeout", session=session_id, question_id=question_id)
            answer = self.NO_ANSWER
        finally:
            self._pending.pop(question_id, None)
        return answer

    def resolve_local(self, question_id: str, answer: str) -> bool:
        """Resolve a local pending question future without remote broadcast."""
        pending = self._pending.get(question_id)
        if pending and not pending.future.done():
            pending.future.set_result(answer)
            return True
        return False

    def resolve(self, question_id: str, answer: str) -> bool:
        """Dipanggil dari Web UI saat user submit jawaban. Return True bila valid."""
        resolved = self.resolve_local(question_id, answer)
        if self._coordinator is not None:
            self._coordinator.publish_nowait(
                "question_resolved",
                {"question_id": question_id, "answer": answer},
            )
        return resolved

    def resolve_by_session_local(
        self,
        session_id: str,
        answer: str,
        *,
        tenant_id: str | None = None,
        owner_user_id: str | None = None,
        strict_ownership: bool = False,
    ) -> bool:
        """Resolve oldest pending question for a session in local memory only."""
        tid = current_tenant_id(tenant_id)
        for p in self._pending.values():
            if p.session_id != session_id or p.future.done():
                continue
            if p.tenant_id != tid:
                continue
            if owner_user_id is not None:
                if strict_ownership and p.owner_user_id != owner_user_id:
                    continue
                if (
                    not strict_ownership
                    and p.owner_user_id is not None
                    and p.owner_user_id != owner_user_id
                ):
                    continue
            p.future.set_result(answer)
            return True
        return False

    def resolve_by_session(
        self,
        session_id: str,
        answer: str,
        *,
        tenant_id: str | None = None,
        owner_user_id: str | None = None,
        strict_ownership: bool = False,
    ) -> bool:
        """Resolve pertanyaan pending TERTUA untuk sebuah session (relay lintas worker PG)."""
        resolved = self.resolve_by_session_local(
            session_id,
            answer,
            tenant_id=tenant_id,
            owner_user_id=owner_user_id,
            strict_ownership=strict_ownership,
        )
        if not resolved and self._coordinator is not None:
            self._coordinator.publish_nowait(
                "question_resolved_session",
                {
                    "session_id": session_id,
                    "answer": answer,
                    "tenant_id": current_tenant_id(tenant_id),
                    "owner_user_id": owner_user_id,
                    "strict_ownership": bool(strict_ownership),
                },
            )
        return resolved

    def pending_list(
        self,
        session_id: str | None = None,
        *,
        tenant_id: str | None = None,
        owner_user_id: str | None = None,
        strict_ownership: bool = False,
    ) -> list[dict]:
        """Pertanyaan yang masih menunggu jawaban — untuk Web UI."""
        tid = current_tenant_id(tenant_id)
        return [
            {
                "question_id": p.question_id,
                "session_id": p.session_id,
                "question": p.question,
            }
            for p in self._pending.values()
            if p.tenant_id == tid
            and (session_id is None or p.session_id == session_id)
            and (
                owner_user_id is None
                or p.owner_user_id == owner_user_id
                or (not strict_ownership and p.owner_user_id is None)
            )
        ]
