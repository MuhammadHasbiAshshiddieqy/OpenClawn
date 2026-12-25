"""Task Graph DAG observability & replay routes."""

import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.agent_loop import AgentConfig
from core.background_runner import BackgroundQueueFull, wants_async_request
from core.checkpoint import RunCheckpointer
from core.task_executor import TaskGraphExecutor
from core.task_graph import TaskGraphError
from infra.tenant import current_tenant_id
from web.runtime import get_main

router = APIRouter()
_RESUMING_CHECKPOINTS: set[str] = set()


async def _list_task_graphs_for(m, request: Request, limit: int = 50) -> list[dict]:
    owner_filter = m._session_owner_filter(request)
    tid = current_tenant_id()
    if owner_filter is None:
        rows = await m.db.fetchall(
            """SELECT id, goal, session_id, status, owner_user_id, created_at, finished_at
               FROM task_graphs
               WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
               ORDER BY created_at DESC, id DESC LIMIT ?""",
            (tid, tid, limit),
        )
    elif m.CONFIG.strict_ownership:
        rows = await m.db.fetchall(
            """SELECT id, goal, session_id, status, owner_user_id, created_at, finished_at
               FROM task_graphs
               WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                 AND owner_user_id = ?
               ORDER BY created_at DESC, id DESC LIMIT ?""",
            (tid, tid, owner_filter, limit),
        )
    else:
        rows = await m.db.fetchall(
            """SELECT id, goal, session_id, status, owner_user_id, created_at, finished_at
               FROM task_graphs
               WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
                 AND (owner_user_id IS NULL OR owner_user_id = ?)
               ORDER BY created_at DESC, id DESC LIMIT ?""",
            (tid, tid, owner_filter, limit),
        )

    if not rows:
        return []

    task_ids = [r["id"] for r in rows]
    placeholders = ",".join("?" for _ in task_ids)
    counts_rows = await m.db.fetchall(
        f"""SELECT task_id, status, COUNT(*) AS n
            FROM task_nodes
            WHERE task_id IN ({placeholders})
            GROUP BY task_id, status""",
        tuple(task_ids),
    )
    by_task: dict[str, dict[str, int]] = {}
    for cr in counts_rows:
        bucket = by_task.setdefault(
            cr["task_id"],
            {"pending": 0, "running": 0, "completed": 0, "failed": 0, "blocked": 0},
        )
        bucket[cr["status"]] = cr["n"]

    tasks: list[dict] = []
    for r in rows:
        counts = by_task.get(
            r["id"],
            {"pending": 0, "running": 0, "completed": 0, "failed": 0, "blocked": 0},
        )
        total_nodes = sum(counts.values())
        tasks.append(
            {
                "task_id": r["id"],
                "goal": r["goal"],
                "session_id": r["session_id"],
                "status": r["status"],
                "created_at": r["created_at"],
                "finished_at": r["finished_at"],
                "node_counts": counts,
                "total_nodes": total_nodes,
            }
        )
    return tasks


@router.get("/tasks", response_class=HTMLResponse)
async def tasks_page(request: Request, selected: str = ""):
    m = get_main()
    tasks = await _list_task_graphs_for(m, request)
    checkpoints = await RunCheckpointer(m.db).list_runs(
        limit=25,
        user_id=m._session_owner_filter(request),
        strict_ownership=m.CONFIG.strict_ownership,
    )
    active_task_id = selected if any(t["task_id"] == selected for t in tasks) else ""
    if not active_task_id and tasks:
        active_task_id = tasks[0]["task_id"]
    return m.templates.TemplateResponse(
        request,
        "tasks.html",
        {
            "tasks": tasks,
            "checkpoints": checkpoints,
            "active_task_id": active_task_id,
            **await m._ui_ctx("tasks", request),
        },
    )


@router.get("/tasks/checkpoints")
async def list_checkpoints(request: Request, limit: int = 30, resumable_only: bool = False):
    m = get_main()
    clamped = max(1, min(100, limit))
    user_filter = m._session_owner_filter(request)
    strict = bool(m.CONFIG.strict_ownership or (m.CONFIG.auth_active and user_filter is not None))
    runs = await RunCheckpointer(m.db).list_runs(
        limit=clamped,
        resumable_only=resumable_only,
        user_id=user_filter,
        strict_ownership=strict,
    )
    sanitized = [
        {k: v for k, v in r.items() if k not in ("messages", "idempotency_results")} for r in runs
    ]
    return {"checkpoints": sanitized}


@router.post("/tasks/checkpoints/{run_id}/resume")
async def resume_checkpoint(request: Request, run_id: str):
    m = get_main()
    m._require_role(request, "member")
    want_json = "application/json" in (request.headers.get("accept") or "")
    tid = current_tenant_id()
    cp = await RunCheckpointer(m.db).load(run_id, tenant_id=tid)
    if cp is None:
        return (
            JSONResponse({"ok": False, "error": "checkpoint not found"}, status_code=404)
            if want_json
            else RedirectResponse(url="/tasks", status_code=303)
        )
    owner = cp["user_id"] if cp.get("user_id") and cp["user_id"] != "default" else None
    if not m._can_access_owned_resource(request, owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    if cp.get("role") not in m.available_roles():
        return (
            JSONResponse({"ok": False, "error": "unknown checkpoint role"}, status_code=400)
            if want_json
            else RedirectResponse(url="/tasks", status_code=303)
        )
    if cp.get("status") not in ("paused", "aborted", "failed", "running"):
        return (
            JSONResponse(
                {"ok": False, "error": f"checkpoint status '{cp.get('status')}' cannot be resumed"},
                status_code=409,
            )
            if want_json
            else RedirectResponse(url="/tasks", status_code=303)
        )
    from core.runtime_control import RUNTIME_CONTROL

    if run_id in _RESUMING_CHECKPOINTS or run_id in RUNTIME_CONTROL._runs:
        return (
            JSONResponse({"ok": False, "error": "checkpoint already running"}, status_code=409)
            if want_json
            else RedirectResponse(url="/tasks", status_code=303)
        )
    _RESUMING_CHECKPOINTS.add(run_id)
    pg_coord = getattr(m, "pg_coordinator", None)
    try:
        lock_ctx = (
            pg_coord.advisory_lock(f"checkpoint:{run_id}")
            if pg_coord is not None and getattr(pg_coord, "is_postgres", False)
            else None
        )
        if lock_ctx is not None:
            async with lock_ctx as acquired:
                if not acquired:
                    return (
                        JSONResponse(
                            {"ok": False, "error": "checkpoint already running"}, status_code=409
                        )
                        if want_json
                        else RedirectResponse(url="/tasks", status_code=303)
                    )
                claim = await m.db.execute(
                    "UPDATE run_checkpoints SET status='running', updated_at=CURRENT_TIMESTAMP "
                    "WHERE run_id=? AND tenant_id=? AND status IN ('paused', 'aborted', 'failed', 'running')",
                    (run_id, tid),
                )
                if not claim.rowcount:
                    return (
                        JSONResponse(
                            {"ok": False, "error": "checkpoint already running"}, status_code=409
                        )
                        if want_json
                        else RedirectResponse(url="/tasks", status_code=303)
                    )
                caller_role = m._access_role_of(request)
                creator_role = (cp.get("turn") or {}).get("creator_access_role")
                _RANK = {"viewer": 0, "member": 1, "admin": 2}
                eff_role = caller_role
                eff_roots = m._workdir_roots_for(request)
                if (
                    creator_role in _RANK
                    and eff_role in _RANK
                    and _RANK[creator_role] < _RANK[eff_role]
                ):
                    eff_role = creator_role
                    eff_roots = ()
                elif creator_role != "admin" and eff_role == "admin":
                    eff_roots = ()
                agent = m.AgentLoop(
                    AgentConfig(
                        role=cp["role"],
                        session_id=cp["session_id"],
                        user_id=cp.get("user_id") or "default",
                        autopilot=True,
                        run_id=run_id,
                        resume_from_run_id=run_id,
                        workdir_roots=eff_roots,
                        access_role=eff_role,
                        tenant_id=tid,
                    ),
                    db=m.db,
                    approval=m.approval_gate,
                    question_gate=m.question_gate,
                )
                tokens: list[str] = []
                err_msg: str | None = None
                async for ev in agent.run(cp["prompt"]):
                    if ev.type == "token":
                        tokens.append(ev.text)
                    elif ev.type == "guardrail" and ev.replacement_text is not None:
                        tokens = [ev.replacement_text]
                    elif ev.type == "error":
                        err_msg = ev.text or ev.detail or "checkpoint resume failed"
        else:
            claim = await m.db.execute(
                "UPDATE run_checkpoints SET status='running', updated_at=CURRENT_TIMESTAMP "
                "WHERE run_id=? AND tenant_id=? AND status IN ('paused', 'aborted', 'failed', 'running')",
                (run_id, tid),
            )
            if not claim.rowcount:
                return (
                    JSONResponse(
                        {"ok": False, "error": "checkpoint already running"}, status_code=409
                    )
                    if want_json
                    else RedirectResponse(url="/tasks", status_code=303)
                )

            caller_role = m._access_role_of(request)
            creator_role = (cp.get("turn") or {}).get("creator_access_role")
            _RANK = {"viewer": 0, "member": 1, "admin": 2}
            eff_role = caller_role
            eff_roots = m._workdir_roots_for(request)
            if (
                creator_role in _RANK
                and eff_role in _RANK
                and _RANK[creator_role] < _RANK[eff_role]
            ):
                eff_role = creator_role
                eff_roots = ()
            elif creator_role != "admin" and eff_role == "admin":
                eff_roots = ()

            agent = m.AgentLoop(
                AgentConfig(
                    role=cp["role"],
                    session_id=cp["session_id"],
                    user_id=cp.get("user_id") or "default",
                    autopilot=True,
                    run_id=run_id,
                    resume_from_run_id=run_id,
                    workdir_roots=eff_roots,
                    access_role=eff_role,
                    tenant_id=tid,
                ),
                db=m.db,
                approval=m.approval_gate,
                question_gate=m.question_gate,
            )
            tokens = []
            err_msg = None
            async for ev in agent.run(cp["prompt"]):
                if ev.type == "token":
                    tokens.append(ev.text)
                elif ev.type == "guardrail" and ev.replacement_text is not None:
                    tokens = [ev.replacement_text]
                elif ev.type == "error":
                    err_msg = ev.text or ev.detail or "checkpoint resume failed"
    finally:
        _RESUMING_CHECKPOINTS.discard(run_id)
    if want_json:
        if err_msg:
            return JSONResponse({"ok": False, "run_id": run_id, "error": err_msg}, status_code=500)
        return JSONResponse({"ok": True, "run_id": run_id, "output": "".join(tokens)[:2000]})
    return RedirectResponse(url="/tasks", status_code=303)


@router.get("/tasks/list")
async def list_task_graphs(request: Request, limit: int = 50):
    m = get_main()
    clamped = max(1, min(200, limit))
    return {"tasks": await _list_task_graphs_for(m, request, limit=clamped)}


@router.get("/tasks/{task_id}")
async def get_task_graph(request: Request, task_id: str):
    m = get_main()
    tid = current_tenant_id()
    task_row = await m.db.fetchone(
        "SELECT * FROM task_graphs WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (task_id, tid, tid),
    )
    if task_row is None:
        raise StarletteHTTPException(status_code=404, detail="task not found")
    if not m._can_access_owned_resource(request, task_row["owner_user_id"]):
        raise StarletteHTTPException(status_code=403, detail="forbidden")

    node_rows = await m.db.fetchall(
        """SELECT node_id, role, prompt, depends_on_json, status, attempt_count,
                  result_summary, error, session_id, created_at, updated_at
           FROM task_nodes WHERE task_id=? ORDER BY id""",
        (task_id,),
    )
    return {
        "task_id": task_row["id"],
        "goal": task_row["goal"],
        "session_id": task_row["session_id"],
        "status": task_row["status"],
        "created_at": task_row["created_at"],
        "finished_at": task_row["finished_at"],
        "nodes": [
            {
                "node_id": r["node_id"],
                "role": r["role"],
                "prompt": r["prompt"],
                "depends_on": json.loads(r["depends_on_json"]),
                "status": r["status"],
                "attempt_count": r["attempt_count"],
                "result_summary": r["result_summary"],
                "error": r["error"],
                "session_id": r["session_id"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in node_rows
        ],
    }


@router.post("/tasks/{task_id}/resume")
async def resume_task_graph(request: Request, task_id: str):
    m = get_main()
    m._require_role(request, "member")
    want_json = "application/json" in (request.headers.get("accept") or "")
    tid = current_tenant_id()
    task_row = await m.db.fetchone(
        "SELECT id, owner_user_id, status FROM task_graphs "
        "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (task_id, tid, tid),
    )
    if task_row is None:
        return (
            JSONResponse({"ok": False, "error": "task not found"}, status_code=404)
            if want_json
            else RedirectResponse(url="/tasks", status_code=303)
        )
    if not m._can_access_owned_resource(request, task_row["owner_user_id"]):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    if task_row["status"] == "running":
        return (
            JSONResponse({"ok": False, "error": "task is already running"}, status_code=409)
            if want_json
            else RedirectResponse(url=f"/tasks?selected={task_id}", status_code=303)
        )
    executor = TaskGraphExecutor(
        m.db,
        m.CONFIG,
        lambda child_cfg: m.AgentLoop(
            child_cfg,
            db=m.db,
            approval=m.approval_gate,
            question_gate=m.question_gate,
        ),
        workdir_roots=m._workdir_roots_for(request),
        access_role=m._access_role_of(request),
        tenant_id=current_tenant_id(),
    )
    if wants_async_request(request):
        claim = await m.db.execute(
            "UPDATE task_graphs SET status='running', finished_at=NULL "
            "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
            "AND status IN ('failed', 'partial', 'paused', 'aborted')",
            (task_id, tid, tid),
        )
        if not claim.rowcount:
            return (
                JSONResponse(
                    {"ok": False, "error": "task is already running or completed"}, status_code=409
                )
                if want_json
                else RedirectResponse(url=f"/tasks?selected={task_id}", status_code=303)
            )
        owner_uid = (
            str(getattr(request.state, "user", None).id)
            if getattr(request.state, "user", None) is not None
            else None
        )

        async def _resume_bg():
            try:
                return await executor.resume(task_id, already_claimed=True)
            except Exception:
                await m.db.execute(
                    "UPDATE task_graphs SET status='failed', finished_at=CURRENT_TIMESTAMP "
                    "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
                    "AND status='running'",
                    (task_id, tid, tid),
                )
                raise

        async def _on_cancel_resume():
            await m.db.execute(
                "UPDATE task_graphs SET status='failed', finished_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
                "AND status='running'",
                (task_id, tid, tid),
            )

        try:
            job = m.bg_runner.submit(
                "task_resume",
                _resume_bg,
                tenant_id=tid,
                owner_user_id=owner_uid,
                meta={"task_id": task_id},
                on_cancel=_on_cancel_resume,
            )
        except BackgroundQueueFull:
            await m.db.execute(
                "UPDATE task_graphs SET status=?, finished_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
                (task_row["status"], task_id, tid, tid),
            )
            return JSONResponse({"ok": False, "error": "queue_full"}, status_code=503)
        return JSONResponse(
            {
                "ok": True,
                "accepted": True,
                "task_id": task_id,
                "job_id": job["job_id"],
                "status_url": f"/jobs/{job['job_id']}",
            },
            status_code=202,
        )
    try:
        result = await executor.resume(task_id)
    except TaskGraphError as exc:
        return (
            JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
            if want_json
            else RedirectResponse(url="/tasks", status_code=303)
        )
    if want_json:
        return JSONResponse({"ok": True, "task_id": task_id, **result})
    return RedirectResponse(url=f"/tasks?selected={task_id}", status_code=303)


@router.get("/tasks/{task_id}/timeline")
async def get_task_graph_timeline(request: Request, task_id: str):
    m = get_main()
    tid = current_tenant_id()
    task_row = await m.db.fetchone(
        "SELECT owner_user_id FROM task_graphs "
        "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (task_id, tid, tid),
    )
    if task_row is None:
        raise StarletteHTTPException(status_code=404, detail="task not found")
    if not m._can_access_owned_resource(request, task_row["owner_user_id"]):
        raise StarletteHTTPException(status_code=403, detail="forbidden")

    routing_rows = await m.db.fetchall(
        """SELECT id, node_id, role, model_chosen, provider, complexity_label,
                  cost_usd, latency_ms, created_at
           FROM routing_events
           WHERE task_id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
        (task_id, tid, tid),
    )
    tool_rows = await m.db.fetchall(
        """SELECT id, node_id, tool_name, outcome, latency_ms, created_at
           FROM tool_invocations
           WHERE task_id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
        (task_id, tid, tid),
    )
    approval_rows = await m.db.fetchall(
        """SELECT id, node_id, tool_name, decision, created_at
           FROM approval_log
           WHERE task_id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
        (task_id, tid, tid),
    )

    timeline = (
        [
            {
                "kind": "routing",
                "node_id": r["node_id"],
                "created_at": r["created_at"],
                "role": r["role"],
                "model": r["model_chosen"],
                "provider": r["provider"],
                "complexity": r["complexity_label"],
                "cost_usd": r["cost_usd"],
                "latency_ms": r["latency_ms"],
            }
            for r in routing_rows
        ]
        + [
            {
                "kind": "tool",
                "node_id": r["node_id"],
                "created_at": r["created_at"],
                "tool_name": r["tool_name"],
                "outcome": r["outcome"],
                "latency_ms": r["latency_ms"],
            }
            for r in tool_rows
        ]
        + [
            {
                "kind": "approval",
                "node_id": r["node_id"],
                "created_at": r["created_at"],
                "tool_name": r["tool_name"],
                "decision": r["decision"],
            }
            for r in approval_rows
        ]
    )
    timeline.sort(key=lambda e: e["created_at"])
    return {"task_id": task_id, "timeline": timeline}


@router.get("/jobs")
async def list_background_jobs(request: Request, limit: int = 50):
    m = get_main()
    m._require_role(request, "viewer")
    tid = current_tenant_id()
    clamped = max(1, min(200, limit))
    owner_filter = m._session_owner_filter(request)
    jobs = await m.bg_runner.list_jobs_async(
        tenant_id=tid,
        owner_user_id=owner_filter,
        strict_ownership=bool(m.CONFIG.strict_ownership or m.CONFIG.auth_active),
        limit=clamped,
    )
    return {"jobs": jobs}


@router.get("/jobs/{job_id}")
async def get_background_job(request: Request, job_id: str):
    m = get_main()
    m._require_role(request, "viewer")
    tid = current_tenant_id()
    job = await m.bg_runner.get_async(job_id, tenant_id=tid)
    if job is None:
        raise StarletteHTTPException(status_code=404, detail="job not found")
    job_owner = job.get("owner_user_id")
    if m.CONFIG.auth_active and job_owner is None:
        m._require_role(request, "admin")
    elif not m._can_access_owned_resource(request, job_owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    if m.CONFIG.auth_active and job.get("kind") == "webhook" and job.get("error"):
        user = getattr(request.state, "user", None)
        if user is None or user.access_role != "admin":
            job = {**job, "error": "execution_failed"}
    return job
