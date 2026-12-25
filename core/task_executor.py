"""Eksekusi DAG subtask (§ Task Graph, Fase 2: concurrency engine + fault
containment). Lihat `core/task_graph.py` untuk model data murni; modul ini
menjalankannya sungguhan — tiap node = satu `AgentLoop.run()` independen.

Penjadwalan EVENT-DRIVEN (bukan "wave" tetap): begitu satu node selesai,
langsung cek ulang node mana yang baru siap (dependency-nya sudah tuntas),
alih-alih menunggu SELURUH batch/wave lain — node cepat tak perlu menunggu
sibling lambat yang tak jadi dependency-nya.

Fault containment TERSTRUKTUR di titik eksekusi (`_run_node`), bukan hanya di
titik agregasi (`asyncio.gather(..., return_exceptions=True)`): satu node yang
meledak tak pernah menjalar ke `asyncio.wait` sama sekali, jadi tak mungkin
membatalkan/merusak sibling yang sedang jalan bersamaan.

`autopilot=True` WAJIB untuk tiap subtask (bukan opsional) — pelajaran langsung
dari bug `scripts/run_evals.py` sesi ini: sub-AgentLoop di sini TIDAK punya
listener SSE/UI apa pun yang mengawasi session-nya. Tool yang butuh approval
manusia lewat `ApprovalGate.request()` biasa akan menggantung sampai timeout
tanpa ada yang pernah melihat kartu approval-nya. Dengan autopilot=True, tool
semacam itu diantri sebagai proposal (`ApprovalGate.queue_proposal`, sudah
terpasang di `AgentLoop._execute_tool`) — tetap tercatat, bisa ditinjau lewat
GET /approvals nanti, TIDAK menggantung graph.
"""

import asyncio
import json
from collections.abc import Callable

from core.agent_loop import AgentConfig, AgentLoop
from core.task_graph import TaskGraph, TaskGraphError, TaskNode
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.logging import log
from infra.tenant import current_tenant_id

AgentFactory = Callable[[AgentConfig], AgentLoop]

# Batas panjang result_summary yang disimpan/dikembalikan — token-first §1.4,
# subtask lain (dependent) hanya butuh RINGKASAN, bukan transkrip penuh.
MAX_RESULT_SUMMARY_CHARS = 2000


class TaskGraphExecutor:
    """Jalankan satu `TaskGraph` sampai tuntas (semua node completed/failed/blocked).

    `agent_factory` dipanggil sekali per node PER PERCOBAAN (retry membuat
    AgentLoop baru, bukan reuse instance lama) — pola sama tiap turn AgentLoop
    dibuat baru di web layer, tak ada state instance yang perlu dipertahankan
    lintas percobaan.
    """

    def __init__(
        self,
        db: DatabaseManager,
        config: AppConfig,
        agent_factory: AgentFactory,
        *,
        workdir_roots: tuple[str, ...] | None = None,
        workspace_override: str | None = None,
        access_role: str | None = None,
        tenant_id: str | None = None,
        subagent_depth: int = 0,
        parent_allowed_tools: frozenset[str] | None = None,
        initial_taint: bool = False,
    ):
        self.db = db
        self.config = config
        self.agent_factory = agent_factory
        # Pemilik graph yang sedang dijalankan — diwariskan ke setiap subtask.
        self._owner_user_id: str | None = None
        self._workdir_roots = workdir_roots
        self._workspace_override = workspace_override
        self._access_role = access_role
        self._tenant_id = tenant_id
        self._subagent_depth = subagent_depth
        self._parent_allowed_tools = (
            (parent_allowed_tools - {"task_graph_submit"})
            if parent_allowed_tools is not None
            else None
        )
        self.private_data_read = bool(initial_taint)

    async def run(
        self,
        task_id: str,
        graph: TaskGraph,
        owner_user_id: str | None,
        parent_session_id: str,
        goal: str = "",
    ) -> dict:
        """Persist graph, jalankan sampai tuntas, return ringkasan."""
        tid = current_tenant_id(self._tenant_id)
        allowed_json = (
            json.dumps(sorted(self._parent_allowed_tools))
            if self._parent_allowed_tools is not None
            else None
        )
        await self.db.execute(
            """INSERT INTO task_graphs
               (id, tenant_id, goal, owner_user_id, session_id, status,
                allowed_tools_json, creator_access_role)
               VALUES (?, ?, ?, ?, ?, 'running', ?, ?)""",
            (
                task_id,
                tid,
                goal,
                owner_user_id,
                parent_session_id,
                allowed_json,
                self._access_role,
            ),
        )
        for node in graph.nodes.values():
            await self.db.execute(
                """INSERT INTO task_nodes
                   (task_id, node_id, role, prompt, depends_on_json, status, session_id)
                   VALUES (?, ?, ?, ?, ?, 'pending', ?)""",
                (
                    task_id,
                    node.node_id,
                    node.role,
                    node.prompt,
                    json.dumps(node.depends_on),
                    f"{task_id}:{node.node_id}",
                ),
            )

        completed: set[str] = set()
        self._owner_user_id = owner_user_id
        return await self._execute_with_cleanup(task_id, graph, completed)

    async def resume(self, task_id: str, *, already_claimed: bool = False) -> dict:
        """Lanjutkan graph `partial`/`failed` — node `completed` dipertahankan,
        hanya node non-completed yang direset ke `pending` lalu dijalankan ulang."""
        tid = current_tenant_id(self._tenant_id)
        task_row = await self.db.fetchone(
            "SELECT id, goal, owner_user_id, session_id, status, allowed_tools_json, "
            "creator_access_role FROM task_graphs "
            "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (task_id, tid, tid),
        )
        if task_row is None:
            raise TaskGraphError(f"task '{task_id}' tidak ditemukan")
        if task_row["status"] == "running":
            raise TaskGraphError(f"task '{task_id}' sedang berjalan")

        raw_allowed_json = task_row.get("allowed_tools_json")
        if raw_allowed_json is not None:
            try:
                stored_allowed = frozenset(str(t) for t in json.loads(raw_allowed_json))
            except (json.JSONDecodeError, TypeError):
                stored_allowed = frozenset()
            self._parent_allowed_tools = (
                (self._parent_allowed_tools & stored_allowed)
                if self._parent_allowed_tools is not None
                else stored_allowed
            )
        creator_role = task_row.get("creator_access_role")
        _RANK = {"viewer": 0, "member": 1, "admin": 2}
        if creator_role in _RANK:
            if self._access_role in _RANK:
                if _RANK[creator_role] < _RANK[self._access_role]:
                    self._access_role = creator_role
            else:
                self._access_role = creator_role
            if creator_role != "admin":
                self._workdir_roots = ()
        elif self._access_role == "admin":
            self._workdir_roots = ()

        node_rows = await self.db.fetchall(
            """SELECT node_id, role, prompt, depends_on_json, status, attempt_count,
                      result_summary, error
               FROM task_nodes WHERE task_id=? ORDER BY id""",
            (task_id,),
        )
        if not node_rows:
            raise TaskGraphError(f"task '{task_id}' tidak memiliki node")

        nodes = [
            TaskNode(
                node_id=r["node_id"],
                role=r["role"],
                prompt=r["prompt"],
                depends_on=json.loads(r["depends_on_json"] or "[]"),
                status=r["status"],
                attempt_count=int(r["attempt_count"] or 0),
                result_summary=r["result_summary"],
                error=r["error"],
            )
            for r in node_rows
        ]
        graph = TaskGraph(nodes)
        graph.validate()

        completed = {n.node_id for n in graph.nodes.values() if n.status == "completed"}
        to_resume = [n for n in graph.nodes.values() if n.status != "completed"]
        if not to_resume:
            fin = await self._finalize(task_id, graph)
            return {**fin, "resumed_nodes": 0, "skipped_completed": len(completed)}

        if not already_claimed:
            claim = await self.db.execute(
                "UPDATE task_graphs SET status='running', finished_at=NULL "
                "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
                "AND status IN ('failed', 'partial', 'paused', 'aborted')",
                (task_id, tid, tid),
            )
            if not claim.rowcount:
                raise TaskGraphError(f"task '{task_id}' sedang berjalan atau sudah selesai")

        for n in to_resume:
            n.status = "pending"
            n.error = None
            await self._persist_node(task_id, n)

        self._owner_user_id = task_row["owner_user_id"]
        skipped_completed = len(completed)
        result = await self._execute_with_cleanup(task_id, graph, completed)
        return {**result, "resumed_nodes": len(to_resume), "skipped_completed": skipped_completed}

    async def _execute_with_cleanup(
        self, task_id: str, graph: TaskGraph, completed: set[str]
    ) -> dict:
        running: dict[str, asyncio.Task] = {}
        try:
            await self._drive(task_id, graph, completed, running)
        except BaseException:
            # Audit 2026-09-25: executor dibatalkan (timeout tool di AgentLoop,
            # disconnect) SEBELUMNYA meninggalkan subtask tetap jalan tanpa induk
            # dan baris task_graphs macet 'running' selamanya. Batalkan anak,
            # tandai yang belum selesai 'failed', tutup graph — lalu teruskan.
            for t in running.values():
                t.cancel()
            await asyncio.gather(*running.values(), return_exceptions=True)
            for n in graph.nodes.values():
                if n.status in ("pending", "running"):
                    n.status = "failed"
                    n.error = n.error or "graph dibatalkan (timeout/cancel) sebelum node selesai"
                    await self._persist_node(task_id, n)
            tid = current_tenant_id(self._tenant_id)
            await self.db.execute(
                "UPDATE task_graphs SET status='failed', finished_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
                (task_id, tid, tid),
            )
            raise
        return await self._finalize(task_id, graph)

    async def _drive(
        self,
        task_id: str,
        graph: TaskGraph,
        completed: set[str],
        running: dict[str, asyncio.Task],
    ) -> None:
        """Loop penjadwalan DAG sampai graph terminal (dipisah dari `run` agar
        pembersihan saat dibatalkan bisa melihat `running` yang sedang jalan)."""
        while not graph.is_terminal():
            ready = [n for n in graph.ready_nodes(completed) if n.node_id not in running]
            for node in ready:
                if len(running) >= self.config.task_graph_max_concurrency:
                    break
                node.status = "running"
                running[node.node_id] = asyncio.create_task(self._run_node(task_id, node))

            if not running:
                # Tak ada yang siap DAN tak ada yang jalan → sisanya (pending)
                # tak akan pernah siap lagi (dependency-nya failed/blocked di
                # cabang lain) — tandai blocked lalu selesai, jangan berputar.
                for n in graph.nodes.values():
                    if n.status == "pending":
                        n.status = "blocked"
                        await self._persist_node(task_id, n)
                break

            done, _ = await asyncio.wait(running.values(), return_when=asyncio.FIRST_COMPLETED)
            finished_ids = [nid for nid, t in running.items() if t in done]
            for node_id in finished_ids:
                del running[node_id]
                node = graph.nodes[node_id]
                if node.status == "completed":
                    completed.add(node_id)
                elif node.status == "failed":
                    for dep_id in graph.transitive_dependents(node_id):
                        dep = graph.nodes[dep_id]
                        if dep.status == "pending":
                            dep.status = "blocked"
                            await self._persist_node(task_id, dep)

    async def _finalize(self, task_id: str, graph: TaskGraph) -> dict:
        statuses = {n.status for n in graph.nodes.values()}
        if statuses == {"completed"}:
            graph_status = "completed"
        elif "completed" in statuses:
            graph_status = "partial"
        else:
            graph_status = "failed"

        tid = current_tenant_id(self._tenant_id)
        await self.db.execute(
            "UPDATE task_graphs SET status=?, finished_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (graph_status, task_id, tid, tid),
        )

        return {
            "status": graph_status,
            "_private_data_read": self.private_data_read,
            "nodes": {
                n.node_id: {
                    "status": n.status,
                    "result_summary": n.result_summary,
                    "error": n.error,
                }
                for n in graph.nodes.values()
            },
        }

    async def _run_node(self, task_id: str, node: TaskNode) -> None:
        """Jalankan satu node sampai sukses atau kehabisan percobaan. Tak pernah
        melempar exception ke caller — kegagalan tercatat di `node.error`/`status`,
        bukan menjalar ke `asyncio.wait` (itulah yang membuat fault containment
        struktural, bukan cuma `return_exceptions=True` di titik agregasi)."""
        await self._persist_node(task_id, node)
        max_attempts = self.config.task_graph_max_node_attempts
        prior_attempts = node.attempt_count
        for attempt in range(1, max_attempts + 1):
            node.attempt_count = prior_attempts + attempt
            try:
                child_cfg = AgentConfig(
                    role=node.role,
                    session_id=f"{task_id}:{node.node_id}",
                    # Audit 2026-09-25: subtask SEBELUMNYA user_id="default" —
                    # proposal-nya tercatat tanpa owner (terlihat semua user di
                    # /autopilots) dan memori L4-nya tak ter-scope ke pemilik.
                    user_id=self._owner_user_id or "default",
                    autopilot=True,
                    persist_history=False,
                    task_id=task_id,
                    node_id=node.node_id,
                    workspace_override=self._workspace_override,
                    workdir_roots=self._workdir_roots,
                    access_role=self._access_role,
                    tenant_id=current_tenant_id(self._tenant_id),
                    subagent_depth=max(1, self._subagent_depth),
                    allowed_tools_override=self._parent_allowed_tools,
                    initial_taint=self.private_data_read,
                    is_inter_agent_turn=True,
                )
                agent = self.agent_factory(child_cfg)
                try:
                    async with asyncio.timeout(self.config.task_graph_node_timeout_sec):
                        async for _ in agent.run(node.prompt):
                            pass  # tak ada listener SSE untuk subtask — lihat docstring modul
                finally:
                    if bool(getattr(agent, "_private_data_read", False)):
                        self.private_data_read = True
                turn = agent.history[-1] if agent.history else None
                node.result_summary = (turn.content if turn else "")[:MAX_RESULT_SUMMARY_CHARS]
                node.error = None
                node.status = "completed"
                await self._persist_node(task_id, node)
                return
            except Exception as exc:  # noqa: BLE001 — subtask pihak ketiga, harus gagal anggun
                node.error = str(exc)[:MAX_RESULT_SUMMARY_CHARS]
                log.warning(
                    "task_node_attempt_failed",
                    task_id=task_id,
                    node_id=node.node_id,
                    attempt=attempt,
                    error=node.error,
                )
                if attempt < max_attempts:
                    backoff = self.config.task_graph_retry_backoff_sec * (2 ** (attempt - 1))
                    await asyncio.sleep(backoff)
                    continue
                node.status = "failed"
                await self._persist_node(task_id, node)
                return

    async def _persist_node(self, task_id: str, node: TaskNode) -> None:
        await self.db.execute(
            """UPDATE task_nodes SET status=?, attempt_count=?, result_summary=?, error=?,
               updated_at=CURRENT_TIMESTAMP WHERE task_id=? AND node_id=?""",
            (
                node.status,
                node.attempt_count,
                node.result_summary,
                node.error,
                task_id,
                node.node_id,
            ),
        )
