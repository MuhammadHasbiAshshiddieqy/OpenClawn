"""Skills management & export/import routes."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.skill_pack import SkillPack
from core.starter_skills import ensure_starter_skills
from infra.logging import log
from infra.tenant import current_tenant_id
from infra.users import role_at_least
from memory.curator import SkillCuratorManager
from memory.layers import MemoryManager
from memory.user_model import UserModel
from security.shield import Shield
from security.skill_scanner import scan_skill
from web.runtime import get_main

router = APIRouter()


def _caller_user_id(m, request: Request) -> str:
    if not m.CONFIG.auth_active:
        return "default"
    user = getattr(request.state, "user", None)
    return str(user.id) if user is not None else "__unauthenticated__"


async def _load_user_profiles(m, uid: str, tenant_id: str | None = None) -> list[dict]:
    tid = current_tenant_id(tenant_id)
    if uid == "default":
        rows = await m.db.fetchall(
            """SELECT role, version, profile, created_at FROM user_model
               WHERE (user_id='default' OR user_id IS NULL) AND active=1
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
               ORDER BY role, version DESC""",
            (tid, tid),
        )
    else:
        rows = await m.db.fetchall(
            """SELECT role, version, profile, created_at FROM user_model
               WHERE user_id=? AND active=1
                 AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))
               ORDER BY role, version DESC""",
            (uid, tid, tid),
        )
    return [dict(r) for r in rows]


@router.get("/skills", response_class=HTMLResponse)
async def skills_page(request: Request):
    m = get_main()
    tid = current_tenant_id()
    rows = await m.db.fetchall(
        """SELECT id, role, skill_name, trigger_pattern, skill_content, status,
                  confidence, generator_model, version,
                  use_count, last_used_at, decay_score, created_at, visibility,
                  julianday('now') - julianday(COALESCE(last_used_at, created_at)) AS days_idle
           FROM skills
           WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
           ORDER BY status='archived', role, decay_score DESC, skill_name""",
        (tid, tid),
    )
    base = m.CONFIG.skill_decay_base
    threshold = m.CONFIG.skill_archive_threshold
    skills = []
    counts = {"active": 0, "draft": 0, "archived": 0}
    for r in rows:
        days = max(0.0, float(r["days_idle"] or 0.0))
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
           FROM crystallization_log
           WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
           ORDER BY id DESC LIMIT 20""",
        (tid, tid),
    )
    curation = await m.db.fetchall(
        """SELECT id, role, action, status, winner_id, loser_ids, similarity, judge_confidence,
                  reasoning, created_at
           FROM curation_log
           WHERE (tenant_id=? OR (?='default' AND tenant_id IS NULL))
           ORDER BY id DESC LIMIT 20""",
        (tid, tid),
    )
    uid = _caller_user_id(m, request)
    memory_facts = await MemoryManager(
        role="", session_id="", db=m.db, user_id=uid, tenant_id=tid
    ).list_facts()
    user_profiles = await _load_user_profiles(m, uid, tenant_id=tid)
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
            "import_msg": m._read_flash_info(request),
            "msg": (
                request.query_params.get("msg")
                if request.query_params.get("msg")
                in {"created", "updated", "status", "deleted", "seeded"}
                else ""
            ),
            "error": m._read_flash_error(request),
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
        result = await SkillCuratorManager(
            role, m.db, None, m.CONFIG, tenant_id=current_tenant_id()
        ).revert_last_merge()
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
        result = await SkillCuratorManager(
            role, m.db, None, m.CONFIG, tenant_id=current_tenant_id()
        ).apply_pending_merge(int(curation_id_raw))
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
        tid = current_tenant_id()
        cursor = await m.db.execute(
            "UPDATE skills SET visibility=? WHERE id=? AND visibility != 'inherited' "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (visibility, skill_id, tid, tid),
        )
        if cursor.rowcount:
            log.info("skill_visibility_changed", skill_id=skill_id, visibility=visibility)
    return RedirectResponse(url="/skills", status_code=303)


@router.get("/skills/export")
async def skills_export(role: str | None = None, format: str = "pack"):
    m = get_main()
    active_role = role if role in m.available_roles() else None
    fmt = "skillmd" if format == "skillmd" else "pack"
    pack = await SkillPack(m.db, m.CONFIG).export_skills(role=active_role, fmt=fmt)
    suffix = active_role or "all"
    filename = f"SKILL-{suffix}.md" if fmt == "skillmd" else f"openclawn-skills-{suffix}.md"
    return PlainTextResponse(
        pack or "# (tidak ada skill aktif untuk diekspor)\n",
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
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
    return m._redirect_with_info(request, "/skills", msg)


def _scan_skill_safety(name: str, content: str) -> str | None:
    safe_in, shield_reason = Shield.scan_input(f"{name}\n{content}")
    if not safe_in:
        return shield_reason
    scan = scan_skill(name, content)
    if scan.blocked:
        findings = ", ".join(scan.findings[:5])
        return f"Skill ditolak oleh security scanner ({scan.score}): {findings}"
    return None


@router.post("/skills/create")
async def skills_create(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    role = (form.get("role") or "").strip()
    name = (form.get("skill_name") or "").strip()
    trigger = (form.get("trigger_pattern") or "").strip()[:200]
    content = (form.get("skill_content") or "").strip()
    status = (form.get("status") or "draft").strip()
    visibility = (form.get("visibility") or "private").strip()
    if status not in ("active", "draft", "archived"):
        status = "draft"
    if visibility not in ("private", "shared"):
        visibility = "private"

    if role not in m.available_roles() or not name or not content:
        err = "Role valid, nama skill, dan isi skill wajib diisi"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/skills", err)
        )
    sec_err = _scan_skill_safety(name, content)
    if sec_err:
        return (
            JSONResponse({"ok": False, "error": sec_err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/skills", sec_err)
        )
    tid = current_tenant_id()
    try:
        await m.db.execute(
            """INSERT INTO skills
               (tenant_id, role, skill_name, trigger_pattern, skill_content, visibility, status,
                confidence, generator_model, decay_score, version)
               VALUES (?, ?, ?, ?, ?, ?, ?, 5.0, 'manual:ui', 1.0, 1)""",
            (tid, role, name[:120], trigger, content, visibility, status),
        )
    except Exception as exc:  # noqa: BLE001 — UNIQUE(tenant_id, role, skill_name)
        err = f"Gagal menyimpan skill: {exc}"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/skills", err)
        )
    row = await m.db.fetchone(
        "SELECT id, role, skill_name, status, visibility, version FROM skills "
        "WHERE tenant_id=? AND role=? AND skill_name=?",
        (tid, role, name[:120]),
    )
    log.info("skill_created_ui", role=role, skill_name=name[:120], status=status)
    if want_json:
        return JSONResponse({"ok": True, "skill": dict(row) if row else None})
    return RedirectResponse(url="/skills?msg=created", status_code=303)


@router.get("/skills/{skill_id}")
async def skills_get(skill_id: int):
    m = get_main()
    tid = current_tenant_id()
    row = await m.db.fetchone(
        """SELECT id, role, skill_name, trigger_pattern, skill_content, status,
                  visibility, confidence, decay_score, version, created_at
           FROM skills
           WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
        (skill_id, tid, tid),
    )
    if not row:
        raise StarletteHTTPException(status_code=404, detail="skill not found")
    return JSONResponse({"ok": True, "skill": dict(row)})


@router.post("/skills/{skill_id}/update")
async def skills_update(request: Request, skill_id: int):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    tid = current_tenant_id()
    existing = await m.db.fetchone(
        "SELECT id, role, skill_name FROM skills "
        "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (skill_id, tid, tid),
    )
    if not existing:
        err = "Skill tidak ditemukan"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=404)
            if want_json
            else m._redirect_with_error(request, "/skills", err)
        )
    role = (form.get("role") or existing["role"]).strip()
    name = (form.get("skill_name") or existing["skill_name"]).strip()
    trigger = (form.get("trigger_pattern") or "").strip()[:200]
    content = (form.get("skill_content") or "").strip()
    status = (form.get("status") or "draft").strip()
    visibility = (form.get("visibility") or "private").strip()
    if role not in m.available_roles():
        role = existing["role"]
    if status not in ("active", "draft", "archived"):
        status = "draft"
    if visibility not in ("private", "shared"):
        visibility = "private"
    if not name or not content:
        err = "Nama dan isi skill wajib diisi"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/skills", err)
        )
    sec_err = _scan_skill_safety(name, content)
    if sec_err:
        return (
            JSONResponse({"ok": False, "error": sec_err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/skills", sec_err)
        )
    try:
        await m.db.execute(
            """UPDATE skills
               SET role=?, skill_name=?, trigger_pattern=?, skill_content=?,
                   status=?, visibility=?, version=version+1,
                   decay_score=CASE WHEN ?='active' THEN 1.0 ELSE decay_score END
               WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
            (role, name[:120], trigger, content, status, visibility, status, skill_id, tid, tid),
        )
    except Exception as exc:  # noqa: BLE001
        err = f"Gagal memperbarui skill: {exc}"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/skills", err)
        )
    log.info("skill_updated_ui", skill_id=skill_id, status=status)
    if want_json:
        return JSONResponse({"ok": True, "skill_id": skill_id})
    return RedirectResponse(url="/skills?msg=updated", status_code=303)


@router.post("/skills/{skill_id}/status")
async def skills_set_status(request: Request, skill_id: int):
    m = get_main()
    m._require_role(request, "admin")
    form = await request.form()
    want_json = "application/json" in (request.headers.get("accept") or "")
    status = (form.get("status") or "").strip()
    if status not in ("active", "draft", "archived"):
        err = "Status harus active, draft, atau archived"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/skills", err)
        )
    tid = current_tenant_id()
    if status == "active":
        row = await m.db.fetchone(
            "SELECT skill_name, skill_content FROM skills "
            "WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (skill_id, tid, tid),
        )
        if not row:
            return (
                JSONResponse({"ok": False, "error": "skill not found"}, status_code=404)
                if want_json
                else m._redirect_with_error(request, "/skills", "Skill tidak ditemukan")
            )
        from security.skill_scanner import scan_skill_content_safe

        safe, reason = scan_skill_content_safe(
            row.get("skill_name") or "", row.get("skill_content") or ""
        )
        if not safe:
            return (
                JSONResponse({"ok": False, "error": reason}, status_code=400)
                if want_json
                else m._redirect_with_error(request, "/skills", reason)
            )
    cursor = await m.db.execute(
        """UPDATE skills
           SET status=?, decay_score=CASE WHEN ?='active' THEN 1.0 ELSE decay_score END
           WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
        (status, status, skill_id, tid, tid),
    )
    if not cursor.rowcount:
        return (
            JSONResponse({"ok": False, "error": "skill not found"}, status_code=404)
            if want_json
            else m._redirect_with_error(request, "/skills", "Skill tidak ditemukan")
        )
    log.info("skill_status_changed_ui", skill_id=skill_id, status=status)
    if want_json:
        return JSONResponse({"ok": True, "skill_id": skill_id, "status": status})
    return RedirectResponse(url="/skills?msg=status", status_code=303)


@router.post("/skills/{skill_id}/delete")
async def skills_delete(request: Request, skill_id: int):
    m = get_main()
    m._require_role(request, "admin")
    want_json = "application/json" in (request.headers.get("accept") or "")
    tid = current_tenant_id()
    await m.db.execute(
        "UPDATE skills SET merged_into=NULL "
        "WHERE merged_into=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (skill_id, tid, tid),
    )
    cursor = await m.db.execute(
        "DELETE FROM skills WHERE id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (skill_id, tid, tid),
    )
    if want_json:
        if not cursor.rowcount:
            return JSONResponse({"ok": False, "error": "skill not found"}, status_code=404)
        return JSONResponse({"ok": True, "skill_id": skill_id})
    return RedirectResponse(url="/skills?msg=deleted", status_code=303)


@router.post("/skills/seed-starters")
async def skills_seed_starters(request: Request):
    m = get_main()
    m._require_role(request, "admin")
    res = await ensure_starter_skills(m.db, force=True)
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"ok": True, **res})
    return RedirectResponse(url="/skills?msg=seeded", status_code=303)


@router.get("/memory/facts")
async def list_memory_facts(request: Request, role: str | None = None):
    m = get_main()
    uid = _caller_user_id(m, request)
    active_role = role if role in m.available_roles() else None
    tid = current_tenant_id()
    facts = await MemoryManager(
        role=active_role or "", session_id="", db=m.db, user_id=uid, tenant_id=tid
    ).list_facts(role=active_role)
    profiles = await _load_user_profiles(m, uid, tenant_id=tid)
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
    from security.guardrails import PIIRail
    from security.shield import Shield

    safe, reason = Shield.scan_input(fact)
    if not safe:
        err = f"Fakta ditolak scanner keamanan: {reason}"
        return (
            JSONResponse({"ok": False, "error": err}, status_code=400)
            if want_json
            else m._redirect_with_error(request, "/skills", err)
        )
    fact = PIIRail().check(fact).text
    await MemoryManager(
        role=role, session_id="", db=m.db, user_id=uid, tenant_id=current_tenant_id()
    ).add_fact(fact, importance=importance)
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
    deleted = await MemoryManager(
        role="", session_id="", db=m.db, user_id=uid, tenant_id=current_tenant_id()
    ).delete_fact(fact_id, allow_any_owner=is_admin)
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
    await UserModel(role, m.db, None, m.CONFIG, user_id=uid, tenant_id=current_tenant_id()).clear()
    if want_json:
        return JSONResponse({"ok": True, "role": role})
    return RedirectResponse(url="/skills", status_code=303)
