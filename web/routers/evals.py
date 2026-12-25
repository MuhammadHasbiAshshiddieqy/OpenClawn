"""Trajectory evaluation dashboard & runner routes (/evals)."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.trajectory_eval import (
    BUILTIN_GOLDEN_SUITE,
    TrajectoryEvaluator,
    get_eval_run,
    list_eval_runs,
    parse_eval_suite_text,
)
from web.runtime import get_main

router = APIRouter()


@router.get("/evals", response_class=HTMLResponse)
async def evals_page(request: Request):
    m = get_main()
    runs = await list_eval_runs(m.db, limit=25)
    latest = runs[0] if runs else None
    return m.templates.TemplateResponse(
        request,
        "evals.html",
        {
            "runs": runs,
            "latest": latest,
            "builtin_cases": BUILTIN_GOLDEN_SUITE,
            "roles": m.available_roles(),
            "notice": (
                request.query_params.get("notice", "")
                if request.query_params.get("notice", "") in {"passed", "failed"}
                else ""
            ),
            "error": m._read_flash_error(request),
            **await m._ui_ctx("evals", request),
        },
    )


@router.get("/evals/runs")
async def evals_runs_json(limit: int = 25):
    m = get_main()
    clamped = max(1, min(100, limit))
    return {"runs": await list_eval_runs(m.db, limit=clamped)}


@router.get("/evals/runs/{run_id}")
async def evals_run_detail_json(run_id: int):
    m = get_main()
    run = await get_eval_run(m.db, run_id)
    if run is None:
        raise StarletteHTTPException(status_code=404, detail="eval run not found")
    return {"run": run}


@router.post("/evals/run")
async def evals_run(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    want_json = "application/json" in (request.headers.get("accept") or "")
    content_type = (request.headers.get("content-type") or "").lower()

    role_filter: str | None = None
    suite_yaml = ""
    if "application/json" in content_type:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
        if isinstance(body, dict):
            role_filter = (body.get("role") or "").strip() or None
            suite_yaml = str(body.get("suite_yaml") or "").strip()
    else:
        form = await request.form()
        role_filter = (form.get("role") or "").strip() or None
        suite_yaml = str(form.get("suite_yaml") or "").strip()

    if role_filter and role_filter not in m.available_roles():
        err = f"Unknown role: {role_filter}"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/evals", err)
        )

    try:
        if suite_yaml:
            suite_name, cases = parse_eval_suite_text(suite_yaml, default_name="custom-ui-suite")
        else:
            suite_name, cases = "builtin-default-roles", list(BUILTIN_GOLDEN_SUITE)
    except Exception as exc:  # noqa: BLE001
        err = f"Invalid suite: {exc}"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/evals", err)
        )

    if len(cases) > 50:
        err = "Suite exceeds maximum of 50 cases"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/evals", err)
        )

    report = await TrajectoryEvaluator(m.db, m.CONFIG).run_suite(
        cases, suite_name=suite_name, role_filter=role_filter
    )
    if want_json:
        return JSONResponse(report, status_code=200)
    notice = "passed" if report["ok"] else "failed"
    return RedirectResponse(url=f"/evals?notice={notice}", status_code=303)
