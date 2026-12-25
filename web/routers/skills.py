"""Skills management & export/import routes."""

from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.skill_pack import SkillPack
from infra.logging import log
from infra.users import role_at_least
from memory.curator import SkillCuratorManager
from memory.layers import MemoryManager
from memory.user_model import UserModel
from web.runtime import get_main

router = APIRouter()


def _caller_user_id(m, request: Request) -> str:
    if not m.CONFIG.auth_active:
        return "default"
    user = getattr(request.state, "user", None)
    return str(user.id) if user is not None else "__unauthenticated__"


async def _load_user_profiles(m, uid: str) -> list[dict]:
    if uid == "default":
        rows = await m.db.fetchall(
            """SELECT role, version, profile, created_at FROM user_model
               WHERE (user_id='default' OR user_id IS NULL) AND active=1
               ORDER BY role, version DESC"""
        )
    else:
        rows = await m.db.fetchall(
            """SELECT role, version, profile, created_at FROM user_model
               WHERE user_id=? AND active=1 ORDER BY role, version DESC""",
            (uid,),
        )
    return [dict(r) for r in rows]


@router.get("/skills", response_class=HTMLResponse)
async def skills_page(request: Request):
    m = get_main()
    rows = await m.db.fetchall(
        """SELECT id, role, skill_name, status, confidence, generator_model,
                  use_count, last_used_at, decay_score, created_at, visibility,
                  julianday('now') - julianday(COALESCE(last_used_at, created_at)) AS days_idle
           FROM skills
           ORDER BY status='archived', role, decay_score DESC, skill_name"""
    )
    base = m.CONFIG.skill_decay_base
    threshold = m.CONFIG.skill_archive_threshold
    skills = []
    counts = {"active": 0, "draft": 0, "archived": 0}
    for r in rows:
        days = max(0.0, r["days_idle"] or 0.0)
        if r["status"] == "active":
            projected = (r["decay_score"] or 0.0) * (base**days)
        else:
            projected = r["decay_score"] or 0.0
        projected = max(0.0, min(1.0, projected))
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        skills.append(
            {
                **r,
                "days_idle": round(days, 1),
                "projected_score": round(projected, 3),
                "score_pct": round(projected * 100),
                "near_archive": r["status"] == "active" and projected < threshold * 1.5,
            }
        )
    crystallization = await m.db.fetchall(
        """SELECT role, skill_name, generator_model, evaluator_model,
                  confidence, critical_gaps, status, reasoning, created_at
           FROM crystallization_log ORDER BY id DESC LIMIT 20"""
    )
    curation = await m.db.fetchall(
        """SELECT id, role, action, status, winner_id, loser_ids, similarity, judge_confidence,
                  reasoning, created_at
           FROM curation_log ORDER BY id DESC LIMIT 20"""
    )
    uid = _caller_user_id(m, request)
    memory_facts = await MemoryManager(role="", session_id="", db=m.db, user_id=uid).list_facts()
    user_profiles = await _load_user_profiles(m, uid)
    return m.templates.TemplateResponse(
        request,
        "skills.html",
        {
            "skills": skills,
            "counts": counts,
            "threshold": threshold,
            "threshold_pct": round(threshold * 100),
            "decay_base": base,
            "crystallization": crystallization,
            "curation": curation,
            "confidence_threshold": m.CONFIG.confidence_threshold,
            "roles": m.available_roles(),
            "import_msg": request.query_params.get("import_msg"),
            "memory_facts": memory_facts,
            "user_profiles": user_profiles,
            "user_model_enabled": m.CONFIG.user_model_enabled,
            **await m._ui_ctx("skills", request),
        },
    )


@router.post("/skills/revert-merge")
async def skills_revert_merge(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    role = (form.get("role") or "").strip()
    if role in m.available_roles():
        result = await SkillCuratorManager(role, m.db, None, m.CONFIG).revert_last_merge()
        log.info(
            "skill_merge_reverted",
            role=role,
            **{k: v for k, v in result.items() if k != "restored"},
        )
    return RedirectResponse(url="/skills", status_code=303)


@router.post("/skills/apply-merge")
async def skills_apply_merge(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    role = (form.get("role") or "").strip()
    curation_id_raw = (form.get("curation_id") or "").strip()
    if role in m.available_roles() and curation_id_raw.isdigit():
        result = await SkillCuratorManager(role, m.db, None, m.CONFIG).apply_pending_merge(
            int(curation_id_raw)
        )
        log.info("skill_merge_applied", role=role, **result)
    return RedirectResponse(url="/skills", status_code=303)


@router.post("/skills/set-visibility")
async def skills_set_visibility(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    try:
        skill_id = int(form.get("skill_id") or 0)
    except (ValueError, TypeError):
        skill_id = 0
    visibility = (form.get("visibility") or "").strip()
    if skill_id and visibility in ("private", "shared"):
        cursor = await m.db.execute(
            "UPDATE skills SET visibility=? WHERE id=? AND visibility != 'inherited'",
            (visibility, skill_id),
        )
        if cursor.rowcount:
            log.info("skill_visibility_changed", skill_id=skill_id, visibility=visibility)
    return RedirectResponse(url="/skills", status_code=303)


@router.get("/skills/export")
async def skills_export(role: str | None = None):
    m = get_main()
    active_role = role if role in m.available_roles() else None
    pack = await SkillPack(m.db, m.CONFIG).export_skills(role=active_role)
    suffix = active_role or "all"
    return PlainTextResponse(
        pack or "# (tidak ada skill aktif untuk diekspor)\n",
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="openclawn-skills-{suffix}.md"'},
    )


@router.post("/skills/import")
async def skills_import(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    pack_text = (form.get("pack_text") or "").strip()
    url = (form.get("url") or "").strip()
    target_role = (form.get("target_role") or "").strip() or None
    if target_role and target_role not in m.available_roles():
        target_role = None

    pack = SkillPack(m.db, m.CONFIG)
    if url:
        result = await pack.import_url(url, target_role)
    elif pack_text:
        result = await pack.import_pack(pack_text, target_role)
    else:
        result = {"error": "tempel teks pack atau isi URL"}

    if "error" in result:
        msg = f"Gagal: {result['error']}"
    else:
        msg = f"Impor selesai: {result['imported']} skill (draft), {result['skipped']} dilewati."
    log.info("skill_import", **{k: v for k, v in result.items() if k != "reasons"})
    return RedirectResponse(url=f"/skills?import_msg={quote(msg)}", status_code=303)


@router.get("/memory/facts")
async def list_memory_facts(request: Request, role: str | None = None):
    m = get_main()
    uid = _caller_user_id(m, request)
    active_role = role if role in m.available_roles() else None
    facts = await MemoryManager(
        role=active_role or "", session_id="", db=m.db, user_id=uid
    ).list_facts(role=active_role)
    profiles = await _load_user_profiles(m, uid)
    if active_role:
        profiles = [p for p in profiles if p["role"] == active_role]
    return {"user_id": uid, "facts": facts, "profiles": profiles}


@router.post("/memory/facts")
async def add_memory_fact(request: Request):
    m = get_main()
    m._require_role(request, "member")
    uid = _caller_user_id(m, request)
    form = await request.form()
    role = (form.get("role") or "").strip()
    fact = (form.get("fact") or "").strip()[:500]
    try:
        importance = max(1, min(5, int(form.get("importance") or 1)))
    except (ValueError, TypeError):
        importance = 1
    want_json = "application/json" in (request.headers.get("accept") or "")
    if role not in m.available_roles() or not fact:
        if want_json:
            return JSONResponse({"ok": False, "error": "role dan fact wajib"}, status_code=400)
        return RedirectResponse(url="/skills", status_code=303)
    await MemoryManager(role=role, session_id="", db=m.db, user_id=uid).add_fact(
        fact, importance=importance
    )
    if want_json:
        return JSONResponse({"ok": True, "role": role, "fact": fact, "importance": importance})
    return RedirectResponse(url="/skills", status_code=303)


@router.post("/memory/facts/delete")
async def delete_memory_fact(request: Request):
    m = get_main()
    m._require_role(request, "member")
    uid = _caller_user_id(m, request)
    user = getattr(request.state, "user", None)
    is_admin = (not m.CONFIG.auth_active) or (
        user is not None and role_at_least(user.access_role, "admin")
    )
    form = await request.form()
    try:
        fact_id = int(form.get("fact_id") or 0)
    except (ValueError, TypeError):
        fact_id = 0
    want_json = "application/json" in (request.headers.get("accept") or "")
    if not fact_id:
        if want_json:
            return JSONResponse({"ok": False, "error": "fact_id wajib"}, status_code=400)
        return RedirectResponse(url="/skills", status_code=303)
    deleted = await MemoryManager(role="", session_id="", db=m.db, user_id=uid).delete_fact(
        fact_id, allow_any_owner=is_admin
    )
    if want_json:
        if not deleted:
            raise StarletteHTTPException(status_code=404, detail="fact not found or forbidden")
        return JSONResponse({"ok": True, "fact_id": fact_id})
    return RedirectResponse(url="/skills", status_code=303)


@router.post("/memory/profile/clear")
async def clear_memory_profile(request: Request):
    m = get_main()
    m._require_role(request, "member")
    uid = _caller_user_id(m, request)
    form = await request.form()
    role = (form.get("role") or "").strip()
    want_json = "application/json" in (request.headers.get("accept") or "")
    if role not in m.available_roles():
        if want_json:
            return JSONResponse({"ok": False, "error": "role tidak dikenal"}, status_code=400)
        return RedirectResponse(url="/skills", status_code=303)
    await UserModel(role, m.db, None, m.CONFIG, user_id=uid).clear()
    if want_json:
        return JSONResponse({"ok": True, "role": role})
    return RedirectResponse(url="/skills", status_code=303)
