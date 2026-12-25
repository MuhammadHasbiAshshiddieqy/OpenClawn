import asyncio
import json
import uuid
from dataclasses import dataclass, field

from core.audit_chain import (
    ENTRY_APPROVAL_AUTO,
    ENTRY_APPROVAL_DECIDED,
    ENTRY_APPROVAL_REQUESTED,
    AuditChain,
)
from core.event_bus import RUNTIME_EVENTS
from core.notifications import dispatch_event_background
from infra.database import DatabaseManager
from infra.config import AppConfig
from infra.logging import log
from infra.tenant import current_tenant_id


@dataclass
class PendingApproval:
    """Permintaan approval yang menunggu keputusan user dari Web UI."""

    approval_id: str
    session_id: str
    tool_name: str
    tool_input: dict
    # Audit produksi 2026-07-29: SEBELUMNYA tak ada kepemilikan sama sekali —
    # user manapun yang login (termasuk role rendah) bisa lihat & approve/reject
    # approval milik user lain via GET /approvals (tanpa session_id) + POST
    # /approve (approval_id apa pun, tanpa cek kepemilikan). None = tak ada
    # owner tercatat (auth nonaktif, atau caller tak menyertakan) — tetap
    # terlihat semua (graceful, bukan fail-closed total untuk kasus ini),
    # enforcement ownership sungguhan ada di web/main.py (lapisan endpoint).
    owner_user_id: str | None = None
    # Non-Human Identity (§ Prioritas 9.2): "{role}@{hash12}" — identitas agent
    # yang menyertakan versi KONFIGURASI (soul.toml efektif) saat approval ini
    # dibuat, bukan cuma nama role. None = caller belum menghitungnya.
    agent_identity: str | None = None
    # § Task Graph (core/task_executor.py): diisi bila approval ini dipicu dari
    # eksekusi satu subtask DAG. None untuk turn chat biasa.
    task_id: str | None = None
    node_id: str | None = None
    tenant_id: str = "default"
    future: asyncio.Future = field(default_factory=lambda: asyncio.get_event_loop().create_future())


class ApprovalGate:
    """
    Human-in-the-loop approval untuk tool destruktif (mis. code_run).

    Interaktif: `request()` membuat Future dan menunggu user
    menekan approve/reject di Web UI (via `resolve()`). Jika user tidak
    merespons dalam approval_timeout_sec → fail-safe DENY (keamanan dulu,
    CLAUDE.md §1.1). Tool destruktif tidak pernah jalan tanpa persetujuan
    eksplisit.
    """

    def __init__(self, db: DatabaseManager, config: AppConfig):
        self.db = db
        self.config = config
        self._pending: dict[str, PendingApproval] = {}
        self._coordinator = None
        # Tamper-evident audit trail (§ Prioritas 9.1). Checkpoint manusia adalah
        # bukti audit paling penting di produk ini — "apakah manusia benar-benar
        # menyetujui aksi destruktif ini, atau dilewati?" harus bisa dibuktikan,
        # bukan cuma dipercaya dari baris DB yang bisa diubah belakangan.
        self.chain = AuditChain(db)

    def set_coordinator(self, coord) -> None:
        self._coordinator = coord

    async def request(
        self,
        session_id: str,
        tool_name: str,
        tool_input: dict,
        approval_id: str | None = None,
        owner_user_id: str | None = None,
        agent_identity: str | None = None,
        task_id: str | None = None,
        node_id: str | None = None,
        tenant_id: str | None = None,
    ) -> bool:
        """`approval_id` opsional — caller (AgentLoop) bisa pre-generate & emit ke UI
        SEBELUM memanggil ini, agar user tahu ID-nya sementara request() masih menunggu
        (§ chat approval UI). Default None → generate seperti sebelumnya (tak ada
        perubahan perilaku untuk caller lama).

        `owner_user_id` (audit produksi 2026-07-29): identitas user yang memicu
        approval ini, dipakai web/main.py untuk menggerbangi GET /approvals dan
        POST /approve agar user lain tak bisa lihat/putuskan approval ini.
        None (default) bila auth nonaktif atau caller tak menyertakan.

        `agent_identity` (§ Prioritas 9.2, Non-Human Identity): identitas agent
        (role + hash konfigurasi) yang memicu approval ini — melengkapi
        `owner_user_id` (siapa MANUSIA-nya) dengan "agent versi mana".

        `task_id`/`node_id` (§ Task Graph): diisi bila caller adalah eksekusi
        subtask DAG. CATATAN: subtask DAG SELALU `autopilot=True` (lihat
        `core/task_executor.py`), jadi jalur normalnya adalah `queue_proposal`
        di bawah, bukan `request()` ini — parameter di sini disediakan untuk
        caller masa depan yang mungkin menjalankan subtask non-autopilot."""
        approval_id = approval_id or uuid.uuid4().hex
        tid = current_tenant_id(tenant_id)
        pending = PendingApproval(
            approval_id=approval_id,
            session_id=session_id,
            tool_name=tool_name,
            tool_input=tool_input,
            owner_user_id=owner_user_id,
            agent_identity=agent_identity,
            task_id=task_id,
            node_id=node_id,
            tenant_id=tid,
        )
        self._pending[approval_id] = pending
        decision = "cancelled"
        approved = False
        inserted = False
        try:
            cursor = await self.db.execute(
                """INSERT INTO approval_log
                   (session_id, tool_name, tool_input, decision, approval_id, tenant_id,
                    owner_user_id, agent_identity, task_id, node_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    session_id,
                    tool_name,
                    json.dumps(tool_input),
                    "pending",
                    approval_id,
                    tid,
                    owner_user_id,
                    agent_identity,
                    task_id,
                    node_id,
                ),
            )
            inserted = True
            await self.chain.append(
                ENTRY_APPROVAL_REQUESTED,
                {
                    "approval_id": approval_id,
                    "session_id": session_id,
                    "tool_name": tool_name,
                    "agent_identity": agent_identity,
                    "owner_user_id": owner_user_id,
                    "tenant_id": tid,
                },
                ref_table="approval_log",
                ref_id=cursor.lastrowid,
            )
            dispatch_event_background(
                self.db,
                "approval_pending",
                f"Approval required: {tool_name}",
                f"session={session_id}",
                {"approval_id": approval_id, "tool_name": tool_name, "session_id": session_id},
                tenant_id=tid,
            )
            RUNTIME_EVENTS.publish_nowait(
                "approval_changed",
                {"action": "pending", "approval_id": approval_id, "tool_name": tool_name},
                tenant_id=tid,
            )
            try:
                approved = await asyncio.wait_for(
                    pending.future, timeout=self.config.approval_timeout_sec
                )
                decision = "approved" if approved else "rejected"
            except asyncio.TimeoutError:
                # Fail-safe: tidak ada respons → tolak. code_run tidak boleh jalan diam-diam.
                approved = False
                decision = "timeout"
                log.warning(
                    "approval_timeout", session=session_id, tool=tool_name, approval_id=approval_id
                )
        except asyncio.CancelledError:
            decision = "cancelled"
            if inserted:
                try:
                    await asyncio.shield(
                        self._record_decision(approval_id, "cancelled", tenant_id=tid)
                    )
                except Exception:  # noqa: BLE001 — loop shutdown
                    pass
            raise
        finally:
            self._pending.pop(approval_id, None)

        recorded = await self._record_decision(approval_id, decision, tenant_id=tid)
        # Fail-closed: if another worker/orphan already won the atomic DB claim,
        # never execute the destructive tool a second time.
        return bool(approved and recorded)

    async def _record_decision(
        self, approval_id: str, decision: str, tenant_id: str | None = None
    ) -> bool:
        """Update baris pending menjadi keputusan final, dicari via kolom approval_id."""
        tid = current_tenant_id(tenant_id)
        cursor = await self.db.execute(
            "UPDATE approval_log SET decision=? "
            "WHERE approval_id=? AND decision='pending' "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (decision, approval_id, tid, tid),
        )
        if cursor.rowcount <= 0:
            return False
        await self.chain.append(
            ENTRY_APPROVAL_DECIDED,
            {"approval_id": approval_id, "decision": decision, "tenant_id": tid},
            ref_table="approval_log",
            ref_id=None,
        )
        RUNTIME_EVENTS.publish_nowait(
            "approval_changed",
            {"action": "decided", "approval_id": approval_id, "decision": decision},
            tenant_id=tid,
        )
        return True

    async def finalize_orphan(self, approval_id: str, decision: str) -> bool:
        """Selesaikan approval 'pending' YATIM (dibuat sebelum restart server
        terakhir — tak ada `asyncio.Future` in-memory lagi untuk di-resolve lewat
        `resolve()`) — § Durable execution, TODO.md Prioritas 8.1.

        Dipanggil `core/late_execute.py`: langsung untuk reject, atau SEBELUM
        tool dieksekusi mandiri untuk approve (`decision` `"approved:late"` agar
        audit trail membedakan dari approve langsung saat sesi masih live).
        Return True HANYA untuk satu pemenang (rowcount>0), False bila sudah
        diputuskan lebih dulu. Audit 2026-09-25: approve SEBELUMNYA diklaim
        SETELAH tool jalan — dua klik/request bersamaan menjalankan tool
        destruktif DUA kali; kini klaim dulu, eksekusi hanya oleh pemenang."""
        if approval_id in self._pending:
            # Ada Future hidup — bukan orphan. Caller salah jalur (seharusnya
            # `resolve()`), tolak agar tak ada dua sumber kebenaran untuk satu
            # approval yang sama.
            return False
        # Audit 2026-09-25: klaim ATOMIK lewat `UPDATE ... WHERE decision='pending'`
        # (rowcount) — sebelumnya SELECT lalu UPDATE terpisah, dua caller bersamaan
        # sama-sama lolos SELECT dan sama-sama menganggap dirinya pemenang.
        return await self._record_decision(approval_id, decision)

    async def pending_list_with_orphans(
        self,
        session_id: str | None = None,
        owner_user_id: str | None = None,
        tenant_id: str | None = None,
        strict_ownership: bool = False,
    ) -> list[dict]:
        """`pending_list()` (in-memory, live) DIGABUNG baris `approval_log` yatim."""
        tid = current_tenant_id(tenant_id)
        live = self.pending_list(
            session_id,
            owner_user_id,
            tenant_id=tid,
            strict_ownership=strict_ownership,
        )
        live_ids = {p["approval_id"] for p in live}
        query = (
            "SELECT approval_id, session_id, tool_name, tool_input, owner_user_id "
            "FROM approval_log WHERE decision='pending' "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))"
        )
        params: list[str] = [tid, tid]
        if session_id is not None:
            query += " AND session_id=?"
            params.append(session_id)
        rows = await self.db.fetchall(query, tuple(params))
        orphans = []
        for row in rows:
            approval_id = row["approval_id"]
            if not approval_id or approval_id in live_ids:
                continue
            row_owner = row["owner_user_id"]
            if owner_user_id is not None:
                if strict_ownership and row_owner != owner_user_id:
                    continue
                if not strict_ownership and row_owner is not None and row_owner != owner_user_id:
                    continue
            orphans.append(
                {
                    "approval_id": approval_id,
                    "session_id": row["session_id"],
                    "tool_name": row["tool_name"],
                    "tool_input": json.loads(row["tool_input"]) if row["tool_input"] else {},
                    "orphan": True,
                }
            )
        return live + orphans

    async def auto_approve(
        self,
        session_id: str,
        tool_name: str,
        tool_input: dict,
        agent_identity: str | None = None,
        task_id: str | None = None,
        node_id: str | None = None,
        tenant_id: str | None = None,
    ) -> bool:
        """Setuju otomatis untuk "Trust mode" per-sesi (§ user request otonomi).

        BEDA dari `queue_proposal` (autopilot — tanpa manusia, TIDAK dieksekusi,
        jadi proposal): trust mode berarti manusia SEDANG hadir di sesi chat aktif
        dan secara sadar memilih melewati klik Approve — tool tetap DIEKSEKUSI
        sungguhan. Tetap tercatat di approval_log (decision="auto:trust_mode",
        bukan "approved" biasa) agar audit trail membedakan keputusan manual vs
        toggle trust mode. Selalu return True — caller (AgentLoop) yang memutuskan
        tool mana yang boleh lewat sini (code_run TIDAK PERNAH, CLAUDE.md §1).

        `agent_identity` (§ Prioritas 9.2) — dicatat SEKALIGUS penting di jalur ini:
        approval yang MELEWATI klik manusia adalah tepat jalur yang paling perlu
        bisa dijawab "agent versi mana yang melakukannya".
        """
        tid = current_tenant_id(tenant_id)
        cursor = await self.db.execute(
            """INSERT INTO approval_log
               (session_id, tool_name, tool_input, decision, tenant_id, agent_identity, task_id, node_id)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                session_id,
                tool_name,
                json.dumps(tool_input),
                "auto:trust_mode",
                tid,
                agent_identity,
                task_id,
                node_id,
            ),
        )
        # DIRANTAI justru karena ini MELEWATI klik manusia — "aksi butuh-approval
        # mana yang dijalankan tanpa persetujuan eksplisit" adalah pertanyaan
        # pertama auditor, dan jawabannya harus tak bisa dihapus diam-diam.
        await self.chain.append(
            ENTRY_APPROVAL_AUTO,
            {"session_id": session_id, "tool_name": tool_name, "agent_identity": agent_identity},
            ref_table="approval_log",
            ref_id=cursor.lastrowid,
        )
        return True

    async def queue_proposal(
        self,
        session_id: str,
        tool_name: str,
        tool_input: dict,
        task_id: str | None = None,
        node_id: str | None = None,
        owner_user_id: str | None = None,
        tenant_id: str | None = None,
    ) -> None:
        """Antri aksi destruktif dari autopilot sebagai PROPOSAL (tanpa Future hidup).

        Berbeda dari `request()`: tidak ada manusia menunggu, jadi tidak ada Future &
        tidak memblokir. Hanya mencatat baris pending bertanda `proposal:` di
        approval_log agar user bisa meninjau nanti. Eksekusi nyata TIDAK terjadi di
        sini — keputusan tetap di tangan user (CLAUDE.md §17). Fail-soft: kegagalan
        tulis hanya di-log, tidak menjatuhkan run autopilot.

        `task_id`/`node_id` (§ Task Graph): jalur INI yang sebenarnya dipakai
        proposal dari subtask DAG — `core/task_executor.py` SELALU menjalankan
        subtask dengan `autopilot=True`, jadi tool butuh-approval di dalam
        subtask berakhir di sini, bukan di `request()`/`auto_approve()`.
        """
        tid = current_tenant_id(tenant_id)
        try:
            await self.db.execute(
                """INSERT INTO approval_log
                   (session_id, tool_name, tool_input, decision, tenant_id, task_id, node_id,
                    owner_user_id)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    session_id,
                    tool_name,
                    json.dumps(tool_input),
                    "proposal:pending",
                    tid,
                    task_id,
                    node_id,
                    owner_user_id,
                ),
            )
            dispatch_event_background(
                self.db,
                "autopilot_proposal",
                f"Proposal queued: {tool_name}",
                f"session={session_id}",
                {"tool_name": tool_name, "session_id": session_id, "task_id": task_id},
                tenant_id=tid,
            )
            RUNTIME_EVENTS.publish_nowait(
                "approval_changed",
                {"action": "proposal", "tool_name": tool_name, "session_id": session_id},
                tenant_id=tid,
            )
        except Exception as e:  # noqa: BLE001 — antrian proposal bukan jalur kritis
            log.error("proposal_queue_failed", session=session_id, tool=tool_name, error=str(e))

    def resolve_local(self, approval_id: str, approved: bool) -> bool:
        """Resolve an in-process pending approval future without broadcasting remotely."""
        pending = self._pending.get(approval_id)
        if pending and not pending.future.done():
            pending.future.set_result(approved)
            RUNTIME_EVENTS.publish_local_nowait(
                "approval_changed",
                {"action": "resolved", "approval_id": approval_id, "approved": approved},
                tenant_id=pending.tenant_id,
            )
            return True
        return False

    def resolve(self, approval_id: str, approved: bool) -> bool:
        """
        Dipanggil dari Web UI saat user klik approve/reject.
        Return True jika approval_id valid dan berhasil di-resolve.

        Cek kepemilikan TIDAK dilakukan di sini secara sengaja — dilakukan
        caller (web/main.py, via `find_pending`) SEBELUM memanggil ini, sama
        pola dengan `_require_role` yang digerbangi di lapisan endpoint,
        bukan di service layer. `resolve()` tetap mekanisme murni.
        """
        resolved = self.resolve_local(approval_id, approved)
        if self._coordinator is not None:
            if resolved:
                pending = self._pending.get(approval_id)
                tid = pending.tenant_id if pending is not None else current_tenant_id()
                self._coordinator.publish_nowait(
                    "sse_event",
                    {
                        "topic": "approval_changed",
                        "payload": {
                            "action": "resolved",
                            "approval_id": approval_id,
                            "approved": bool(approved),
                        },
                        "tenant_id": tid,
                    },
                )
            self._coordinator.publish_nowait(
                "approval_resolved",
                {"approval_id": approval_id, "approved": bool(approved)},
            )
        return resolved

    def find_pending(self, approval_id: str) -> PendingApproval | None:
        """Cari satu pending approval by ID — dipakai web/main.py untuk cek
        kepemilikan (`owner_user_id`) SEBELUM memanggil `resolve()`."""
        return self._pending.get(approval_id)

    def pending_list(
        self,
        session_id: str | None = None,
        owner_user_id: str | None = None,
        tenant_id: str | None = None,
        strict_ownership: bool = False,
    ) -> list[dict]:
        """Daftar approval yang masih menunggu — untuk ditampilkan di Web UI."""
        tid = current_tenant_id(tenant_id)
        return [
            {
                "approval_id": p.approval_id,
                "session_id": p.session_id,
                "tool_name": p.tool_name,
                "tool_input": p.tool_input,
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
