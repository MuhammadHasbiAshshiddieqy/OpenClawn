"""Task Graph DAG observability & replay routes."""

import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from web.runtime import get_main

router = APIRouter()


async def _list_task_graphs_for(m, request: Request, limit: int = 50) -> list[dict]:
    owner_filter = m._session_owner_filter(request)
    if owner_filter is None:
        rows = await m.db.fetchall(
            """SELECT id, goal, session_id, status, owner_user_id, created_at, finished_at
               FROM task_graphs ORDER BY created_at DESC, rowid DESC LIMIT ?""",
            (limit,),
        )
    elif m.CONFIG.strict_ownership:
        rows = await m.db.fetchall(
            """SELECT id, goal, session_id, status, owner_user_id, created_at, finished_at
               FROM task_graphs WHERE owner_user_id = ?
               ORDER BY created_at DESC, rowid DESC LIMIT ?""",
            (owner_filter, limit),
        )
    else:
        rows = await m.db.fetchall(
            """SELECT id, goal, session_id, status, owner_user_id, created_at, finished_at
               FROM task_graphs WHERE (owner_user_id IS NULL OR owner_user_id = ?)
               ORDER BY created_at DESC, rowid DESC LIMIT ?""",
            (owner_filter, limit),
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
    active_task_id = selected if any(t["task_id"] == selected for t in tasks) else ""
    if not active_task_id and tasks:
        active_task_id = tasks[0]["task_id"]
    return m.templates.TemplateResponse(
        request,
        "tasks.html",
        {
            "tasks": tasks,
            "active_task_id": active_task_id,
            **await m._ui_ctx("tasks", request),
        },
    )


@router.get("/tasks/list")
async def list_task_graphs(request: Request, limit: int = 50):
    m = get_main()
    clamped = max(1, min(200, limit))
    return {"tasks": await _list_task_graphs_for(m, request, limit=clamped)}


@router.get("/tasks/{task_id}")
async def get_task_graph(request: Request, task_id: str):
    m = get_main()
    task_row = await m.db.fetchone("SELECT * FROM task_graphs WHERE id=?", (task_id,))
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


@router.get("/tasks/{task_id}/timeline")
async def get_task_graph_timeline(request: Request, task_id: str):
    m = get_main()
    task_row = await m.db.fetchone("SELECT owner_user_id FROM task_graphs WHERE id=?", (task_id,))
    if task_row is None:
        raise StarletteHTTPException(status_code=404, detail="task not found")
    if not m._can_access_owned_resource(request, task_row["owner_user_id"]):
        raise StarletteHTTPException(status_code=403, detail="forbidden")

    routing_rows = await m.db.fetchall(
        """SELECT id, node_id, role, model_chosen, provider, complexity_label,
                  cost_usd, latency_ms, created_at
           FROM routing_events WHERE task_id=?""",
        (task_id,),
    )
    tool_rows = await m.db.fetchall(
        """SELECT id, node_id, tool_name, outcome, latency_ms, created_at
           FROM tool_invocations WHERE task_id=?""",
        (task_id,),
    )
    approval_rows = await m.db.fetchall(
        """SELECT id, node_id, tool_name, decision, created_at
           FROM approval_log WHERE task_id=?""",
        (task_id,),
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
