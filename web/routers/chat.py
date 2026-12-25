"""Chat, conversation streaming, session history, workdir, download, and answer routes."""

import json
import os
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.agent_loop import AgentConfig
from core.conversation import ConversationControl, make_strategy
from core.llm_client import check_ollama_reachable
from core.vision import normalize_images
from infra.chat_sessions import ChatSessionStore
from infra.logging import log
from infra.settings import SettingsStore
from infra.tenant import CURRENT_TENANT_ID, current_tenant_id
from infra.version import APP_VERSION
from infra.workspace import (
    SessionWorkspaceStore,
    WorkspaceViolation,
    isolated_workspace_root,
    resolve_in_workspace,
    validate_workdir_candidate,
)
from memory.layers import MemoryManager
from tools import TOOL_REGISTRY
from web.runtime import get_main

router = APIRouter()

_RESERVED_SESSION_PREFIXES = ("autopilot-", "a2a-", "hook-", "mcp-")


def _req_tenant(request: Request) -> str:
    return current_tenant_id(getattr(request.state, "tenant_id", None))


def _clean_session_id(raw: object) -> str:
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned:
            return cleaned
    return str(uuid.uuid4())


async def _is_reserved_orphan(store: ChatSessionStore, session_id: str) -> bool:
    if not session_id.startswith(_RESERVED_SESSION_PREFIXES):
        return False
    return await store.get_meta(session_id) is None


@router.get("/", response_class=HTMLResponse)
async def index(request: Request, role: str = "pm"):
    m = get_main()
    override = await SettingsStore(m.db).get_model_override()
    active_model = f"{override[0]} / {override[1]}" if override else None
    roles = m.available_roles()
    if role not in roles:
        role = roles[0] if roles else "pm"
    return m.templates.TemplateResponse(
        request,
        "index.html",
        {
            "role": role,
            "available_roles": roles,
            "roles_meta": m.roles_metadata(),
            "roles_colors": m.roles_colors(),
            "default_participants": list(m.CONFIG.conversation_default_participants),
            "session_id": str(uuid.uuid4()),
            "active_model": active_model,
            **await m._ui_ctx("chat", request),
        },
    )


@router.get("/health")
async def health():
    """Health check untuk monitoring self-hosted + Docker healthcheck."""
    m = get_main()
    db_ok = True
    try:
        await m.db.fetchone("SELECT 1 AS ok")
    except Exception as e:  # noqa: BLE001 — health harus melaporkan, bukan meledak
        db_ok = False
        log.warning("health_db_check_failed", error=str(e))

    ollama_ok = await check_ollama_reachable(m.CONFIG.ollama_base, timeout=1.5)

    return {
        "ok": db_ok,
        "service": "openclawn",
        "version": APP_VERSION,
        "database": "up" if db_ok else "down",
        "ollama": "up" if ollama_ok else "down",
        "cloud_keys": {
            "anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")),
            "gemini": bool(os.environ.get("GOOGLE_API_KEY")),
        },
        "auth_enabled": m.CONFIG.auth_active,
        "oidc_enabled": m._oidc_configured(),
        "tools": len(TOOL_REGISTRY),
    }


@router.post("/chat/stream")
async def chat_stream(request: Request):
    m = get_main()
    m._require_role(request, "member")
    form = await request.form()
    message = (form.get("message") or "").strip() if isinstance(form.get("message"), str) else ""
    role = form.get("role", "pm")
    session_id = _clean_session_id(form.get("session_id"))
    images_json = (
        (form.get("images_json") or "").strip() if isinstance(form.get("images_json"), str) else ""
    )
    images: list[dict] = []
    if images_json:
        try:
            raw_images = json.loads(images_json)
            images = normalize_images(raw_images)
        except (json.JSONDecodeError, ValueError) as exc:
            raise StarletteHTTPException(status_code=400, detail=str(exc)) from exc
    if not message and not images:
        return HTMLResponse("")
    if not message and images:
        message = "Analyze the attached image(s)."
    if role not in m.available_roles():
        raise StarletteHTTPException(status_code=400, detail="role tidak dikenal")
    req_tenant = _req_tenant(request)
    session_store = ChatSessionStore(m.db, tenant_id=req_tenant)
    if not await session_store.belongs_to_tenant(session_id):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    if await _is_reserved_orphan(session_store, session_id):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    existing_owner = await session_store.get_owner(session_id)
    if not m._can_access_owned_resource(request, existing_owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    existing_meta = await session_store.get_meta(session_id)
    if existing_meta and existing_meta.get("role") and existing_meta["role"] != role:
        raise StarletteHTTPException(
            status_code=409,
            detail=f"Sesi ini terikat ke role '{existing_meta['role']}', bukan '{role}'",
        )

    workdir_roots = m._workdir_roots_for(request)
    workdir, workdir_err = validate_workdir_candidate(form.get("workdir", ""), workdir_roots)
    trust_mode = (form.get("trust_mode") or "").strip().lower() in ("true", "1", "on")

    current_user = getattr(request.state, "user", None)
    owner_user_id = str(current_user.id) if current_user else None

    agent = m.AgentLoop(
        AgentConfig(
            role=role,
            session_id=session_id,
            user_id=owner_user_id or "default",
            workspace_override=workdir,
            workdir_roots=workdir_roots,
            access_role=m._access_role_of(request),
            trust_mode=trust_mode,
            tenant_id=req_tenant,
        ),
        db=m.db,
        approval=m.approval_gate,
        question_gate=m.question_gate,
    )

    async def generate():
        tenant_tok = CURRENT_TENANT_ID.set(req_tenant)
        run_stream = None
        try:
            if workdir_err:
                yield f"event: error\ndata: {json.dumps({'text': workdir_err})}\n\n"
            else:
                await ChatSessionStore(m.db, tenant_id=req_tenant).ensure_created(
                    session_id, role, owner_user_id=owner_user_id
                )
                run_stream = agent.run(message, images=images) if images else agent.run(message)
                async for event in run_stream:
                    if event.type == "token":
                        yield f"event: token\ndata: {json.dumps(event.text)}\n\n"
                    elif event.type == "thinking":
                        yield f"event: thinking\ndata: {json.dumps(event.text)}\n\n"
                    elif event.type == "status":
                        payload = json.dumps(
                            {
                                "text": event.text,
                                "detail": event.detail,
                                "approval_id": event.approval_id,
                                "preview": event.preview,
                            }
                        )
                        yield f"event: status\ndata: {payload}\n\n"
                    elif event.type == "usage":
                        yield f"event: usage\ndata: {json.dumps(event.usage)}\n\n"
                    elif event.type == "guardrail":
                        payload = json.dumps({"text": event.text, "detail": event.detail})
                        yield f"event: guardrail\ndata: {payload}\n\n"
                    elif event.type == "subagent":
                        payload = json.dumps(
                            {
                                "text": event.text,
                                "detail": event.detail,
                                "preview": event.preview,
                                "data": event.usage,
                            }
                        )
                        yield f"event: subagent\ndata: {payload}\n\n"
                    elif event.type == "file_created":
                        yield f"event: file_created\ndata: {json.dumps(event.text)}\n\n"
        except Exception as exc:  # noqa: BLE001 — laporkan ke UI, jangan diam saat macet
            log.error("chat_stream_failed", session=session_id, error=str(exc))
            msg = json.dumps({"text": str(exc)})
            yield f"event: error\ndata: {msg}\n\n"
        finally:
            if run_stream is not None:
                try:
                    await run_stream.aclose()
                except BaseException:  # noqa: BLE001 — cleanup on stream abort
                    pass
            CURRENT_TENANT_ID.reset(tenant_tok)
        yield "event: done\ndata: [DONE]\n\n"

    return StreamingResponse(
        m._with_heartbeat(generate()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _time_bucket(updated_at: str, now: datetime) -> str:
    try:
        ts = datetime.strptime(updated_at[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return "older"
    days = (now.date() - ts.date()).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days <= 7:
        return "7d"
    if days <= 30:
        return "30d"
    return "older"


@router.get("/chat-sessions")
async def list_chat_sessions(request: Request, q: str = ""):
    m = get_main()
    req_tenant = _req_tenant(request)
    sessions = await ChatSessionStore(m.db, tenant_id=req_tenant).list_active(
        owner_user_id=m._session_owner_filter(request),
        strict_ownership=m.CONFIG.strict_ownership,
        query=q,
    )
    now = datetime.now(UTC)
    for s in sessions:
        s["bucket"] = _time_bucket(s["updated_at"], now)
        s["pinned"] = bool(s.get("pinned"))
        if not s.get("title"):
            s["title"] = "New chat"
    return {"sessions": sessions}


@router.patch("/chat-sessions/{session_id}")
@router.post("/chat-sessions/{session_id}/update")
async def update_chat_session(request: Request, session_id: str):
    m = get_main()
    m._require_role(request, "member")
    store = ChatSessionStore(m.db, tenant_id=_req_tenant(request))
    if not await store.belongs_to_tenant(session_id) or await _is_reserved_orphan(
        store, session_id
    ):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    owner = await store.get_owner(session_id)
    if not m._can_access_owned_resource(request, owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
        data = body if isinstance(body, dict) else {}
    else:
        form = await request.form()
        data = dict(form)
    if "title" in data and data["title"] is not None:
        ok = await store.rename(session_id, str(data["title"]))
        if not ok:
            return JSONResponse({"ok": False, "error": "invalid title"}, status_code=400)
    if "pinned" in data and data["pinned"] is not None:
        raw_pin = data["pinned"]
        pin_val = (
            raw_pin if isinstance(raw_pin, bool) else str(raw_pin).lower() in ("1", "true", "on")
        )
        await store.set_pinned(session_id, pin_val)
    return {"ok": True, "session": await store.get_meta(session_id)}


@router.get("/chat-sessions/{session_id}/export")
async def export_chat_session(request: Request, session_id: str, format: str = "md"):
    m = get_main()
    store = ChatSessionStore(m.db, tenant_id=_req_tenant(request))
    if not await store.belongs_to_tenant(session_id) or await _is_reserved_orphan(
        store, session_id
    ):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    owner = await store.get_owner(session_id)
    if not m._can_access_owned_resource(request, owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    meta = await store.get_meta(session_id) or {
        "session_id": session_id,
        "role": "",
        "title": "Chat Export",
    }
    turns = await MemoryManager(
        role="", session_id=session_id, db=m.db, tenant_id=_req_tenant(request)
    ).load_turns(limit=500)
    safe_id = "".join(ch for ch in session_id if ch.isalnum() or ch in ("-", "_"))[:40] or "chat"
    fmt = (format or "md").strip().lower()
    if fmt == "json":
        return JSONResponse(
            {"session": meta, "turns": turns},
            headers={"Content-Disposition": f'attachment; filename="openclawn-{safe_id}.json"'},
        )
    title = meta.get("title") or "Chat Export"
    role_name = meta.get("role") or "agent"
    lines = [
        f"# {title}",
        "",
        f"- **Role:** `{role_name}`",
        f"- **Session:** `{session_id}`",
        "",
        "---",
        "",
    ]
    for turn in turns:
        speaker = "User" if turn.get("role") == "user" else f"Assistant ({role_name})"
        lines.append(f"## {speaker}")
        lines.append("")
        lines.append(str(turn.get("content") or ""))
        lines.append("")
    return PlainTextResponse(
        "\n".join(lines),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="openclawn-{safe_id}.md"'},
    )


@router.get("/chat-sessions/{session_id}/turns")
async def get_chat_session_turns(request: Request, session_id: str):
    m = get_main()
    store = ChatSessionStore(m.db, tenant_id=_req_tenant(request))
    if not await store.belongs_to_tenant(session_id) or await _is_reserved_orphan(
        store, session_id
    ):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    owner = await store.get_owner(session_id)
    if not m._can_access_owned_resource(request, owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    turns = await MemoryManager(
        role="", session_id=session_id, db=m.db, tenant_id=_req_tenant(request)
    ).load_turns(limit=500)
    return {"session_id": session_id, "turns": turns}


@router.delete("/chat-sessions/{session_id}")
async def delete_chat_session(request: Request, session_id: str):
    m = get_main()
    m._require_role(request, "member")
    store = ChatSessionStore(m.db, tenant_id=_req_tenant(request))
    if not await store.belongs_to_tenant(session_id) or await _is_reserved_orphan(
        store, session_id
    ):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    owner = await store.get_owner(session_id)
    if not m._can_access_owned_resource(request, owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    await store.soft_delete(session_id)
    return {"ok": True}


@router.post("/converse/stream")
async def converse_stream(request: Request):
    """Multi-agent conversation: beberapa role saling mengobrol, di-stream per giliran."""
    m = get_main()
    m._require_role(request, "member")
    form = await request.form()
    message = (form.get("message") or "").strip() if isinstance(form.get("message"), str) else ""
    pattern = (
        (form.get("pattern") or "pipeline").strip()
        if isinstance(form.get("pattern"), str)
        else "pipeline"
    )
    session_id = _clean_session_id(form.get("session_id"))
    try:
        rounds = max(0, min(10, int(form.get("rounds") or 0)))
    except (ValueError, TypeError):
        rounds = 0
    participants_raw = (form.get("participants") or "").strip()
    participants = [p.strip() for p in participants_raw.split(",") if p.strip()] or None
    if not message:
        return HTMLResponse("")

    workdir_roots = m._workdir_roots_for(request)
    workdir, workdir_err = validate_workdir_candidate(form.get("workdir", ""), workdir_roots)
    if workdir_err:
        return HTMLResponse(
            f"event: error\ndata: {json.dumps({'text': workdir_err})}\n\nevent: done\ndata: [DONE]\n\n"
        )

    try:
        unknown = [p for p in (participants or []) if p not in m.available_roles()]
        if unknown:
            raise ValueError(f"role tidak dikenal: {', '.join(unknown)}")
        strategy = make_strategy(pattern, participants, rounds, m.CONFIG)
    except ValueError as e:
        return HTMLResponse(f"event: error\ndata: {json.dumps({'text': str(e)})}\n\n")

    req_tenant = _req_tenant(request)
    current_user = getattr(request.state, "user", None)
    owner_user_id = str(current_user.id) if current_user else None

    session_store = ChatSessionStore(m.db, tenant_id=req_tenant)
    if not await session_store.belongs_to_tenant(session_id) or await _is_reserved_orphan(
        session_store, session_id
    ):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    existing_owner = await session_store.get_owner(session_id)
    if not m._can_access_owned_resource(request, existing_owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")

    if session_id in m._conversation_tenants and m._conversation_tenants[session_id] != req_tenant:
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    if session_id in m._conversation_owners and not m._can_access_owned_resource(
        request, m._conversation_owners[session_id]
    ):
        raise StarletteHTTPException(status_code=403, detail="forbidden")

    if strategy and hasattr(strategy, "participants") and strategy.participants:
        first_role = strategy.participants[0]
    elif participants:
        first_role = participants[0]
    else:
        first_role = m.CONFIG.conversation_default_participants[0]
    await session_store.ensure_created(session_id, first_role, owner_user_id=owner_user_id)

    control = ConversationControl(disconnect_check=request.is_disconnected)

    def agent_factory(role: str):
        return m.AgentLoop(
            AgentConfig(
                role=role,
                session_id=f"{session_id}:role:{role}",
                user_id=owner_user_id or "default",
                workspace_override=workdir,
                workdir_roots=workdir_roots,
                access_role=m._access_role_of(request),
                persist_history=False,
                trust_mode=False,
                is_inter_agent_turn=True,
                tenant_id=req_tenant,
            ),
            db=m.db,
            approval=m.approval_gate,
            question_gate=m.question_gate,
        )

    orch = m.ConversationOrchestrator(
        strategy=strategy,
        db=m.db,
        agent_factory=agent_factory,
        session_id=session_id,
        config=m.CONFIG,
        control=control,
        pattern=pattern,
        owner_user_id=owner_user_id,
        tenant_id=req_tenant,
    )

    async def generate():
        tenant_tok = CURRENT_TENANT_ID.set(req_tenant)
        m._conversations[session_id] = control
        m._conversation_owners[session_id] = owner_user_id
        m._conversation_tenants[session_id] = req_tenant
        orch_stream = None
        try:
            orch_stream = orch.run(message)
            async for ev in orch_stream:
                if ev.type == "turn":
                    payload = json.dumps({"role": ev.role, "label": ev.text, "turn": ev.turn_index})
                    yield f"event: turn\ndata: {payload}\n\n"
                elif ev.type == "token":
                    payload = json.dumps({"role": ev.role, "text": ev.text})
                    yield f"event: token\ndata: {payload}\n\n"
                elif ev.type == "thinking":
                    payload = json.dumps({"role": ev.role, "text": ev.text})
                    yield f"event: thinking\ndata: {payload}\n\n"
                elif ev.type == "status":
                    payload = json.dumps(
                        {
                            "role": ev.role,
                            "text": ev.text,
                            "detail": ev.detail,
                            "approval_id": ev.approval_id,
                            "preview": ev.preview,
                        }
                    )
                    yield f"event: status\ndata: {payload}\n\n"
                elif ev.type == "guardrail":
                    payload = json.dumps({"role": ev.role, "text": ev.text, "detail": ev.detail})
                    yield f"event: guardrail\ndata: {payload}\n\n"
                elif ev.type == "conversation_end":
                    end = {"reason": ev.detail, "usage": ev.usage}
                    yield f"event: conversation_end\ndata: {json.dumps(end)}\n\n"
                elif ev.type == "file_created":
                    payload = json.dumps({"role": ev.role, "text": ev.text})
                    yield f"event: file_created\ndata: {payload}\n\n"
        except Exception as exc:  # noqa: BLE001 — laporkan ke UI, jangan diam
            log.error("converse_stream_failed", session=session_id, error=str(exc))
            yield f"event: error\ndata: {json.dumps({'text': str(exc)})}\n\n"
        finally:
            if orch_stream is not None:
                try:
                    await orch_stream.aclose()
                except BaseException:  # noqa: BLE001 — cleanup on stream abort
                    pass
            CURRENT_TENANT_ID.reset(tenant_tok)
            if m._conversations.get(session_id) is control:
                m._conversations.pop(session_id, None)
                m._conversation_owners.pop(session_id, None)
                m._conversation_tenants.pop(session_id, None)
        yield "event: done\ndata: [DONE]\n\n"

    return StreamingResponse(
        m._with_heartbeat(generate()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/converse/interject")
async def converse_interject(request: Request):
    m = get_main()
    m._require_role(request, "member")
    form = await request.form()
    session_id = (form.get("session_id") or "").strip()
    message = (form.get("message") or "").strip()
    control = m._conversations.get(session_id)
    if not control or not message:
        pg_coord = getattr(m, "pg_coordinator", None)
        if (
            pg_coord is not None
            and getattr(pg_coord, "is_healthy", False)
            and session_id
            and message
        ):
            cur_user = getattr(request.state, "user", None)
            pg_coord.publish_nowait(
                "conversation_control",
                {
                    "action": "interject",
                    "session_id": session_id,
                    "message": message,
                    "tenant_id": _req_tenant(request),
                    "owner_user_id": (str(cur_user.id) if cur_user is not None else None),
                    "is_admin": m._session_owner_filter(request) is None,
                },
            )
            return {"ok": True, "relayed": True}
        return {"ok": False, "error": "sesi tidak aktif atau pesan kosong"}
    if (m._conversation_tenants.get(session_id) or "default") != _req_tenant(request):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    if not m._can_access_owned_resource(request, m._conversation_owners.get(session_id)):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    control.add_interjection(message)
    return {"ok": True}


@router.post("/converse/stop")
async def converse_stop(request: Request):
    m = get_main()
    m._require_role(request, "member")
    form = await request.form()
    session_id = (form.get("session_id") or "").strip()
    control = m._conversations.get(session_id)
    if not control:
        pg_coord = getattr(m, "pg_coordinator", None)
        if pg_coord is not None and getattr(pg_coord, "is_healthy", False) and session_id:
            cur_user = getattr(request.state, "user", None)
            pg_coord.publish_nowait(
                "conversation_control",
                {
                    "action": "stop",
                    "session_id": session_id,
                    "tenant_id": _req_tenant(request),
                    "owner_user_id": (str(cur_user.id) if cur_user is not None else None),
                    "is_admin": m._session_owner_filter(request) is None,
                },
            )
            return {"ok": True, "relayed": True}
        return {"ok": False, "error": "sesi tidak aktif"}
    if (m._conversation_tenants.get(session_id) or "default") != _req_tenant(request):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    if not m._can_access_owned_resource(request, m._conversation_owners.get(session_id)):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    control.stop()
    return {"ok": True}


@router.get("/workdir/check")
async def workdir_check(request: Request, path: str = ""):
    m = get_main()
    resolved, err = validate_workdir_candidate(path, m._workdir_roots_for(request))
    if err:
        return {"ok": False, "error": err}
    if resolved is None:
        return {"ok": True, "resolved": None, "default": True}
    return {"ok": True, "resolved": resolved, "default": False}


@router.get("/workspace/download")
async def workspace_download(request: Request, path: str, session_id: str = ""):
    m = get_main()
    req_tenant = _req_tenant(request)
    if m.CONFIG.auth_active:
        m._require_role(request, "member")
        if not session_id and req_tenant != "default":
            raise StarletteHTTPException(status_code=403, detail="forbidden")
    root = m.CONFIG.workspace_root
    if session_id:
        store = ChatSessionStore(m.db, tenant_id=req_tenant)
        if not await store.belongs_to_tenant(session_id) or await _is_reserved_orphan(
            store, session_id
        ):
            raise StarletteHTTPException(status_code=403, detail="forbidden")
        meta = await store.get_meta(session_id)
        if req_tenant != "default" and meta is None:
            raise StarletteHTTPException(status_code=403, detail="forbidden")
        owner = await store.get_owner(session_id)
        if not m._can_access_owned_resource(request, owner):
            raise StarletteHTTPException(status_code=403, detail="forbidden")
        if meta and (req_tenant != "default" or m.CONFIG.isolate_agent_workspaces):
            root = isolated_workspace_root(
                m.CONFIG.workspace_root,
                tenant_id=req_tenant,
                role=meta.get("role") or "default",
                isolate_agents=m.CONFIG.isolate_agent_workspaces,
            )
        custom_root = await SessionWorkspaceStore(m.db).get(
            session_id, tenant_id=req_tenant, role=(meta.get("role") if meta else None)
        )
        if custom_root:
            validated, _err = validate_workdir_candidate(custom_root, m._workdir_roots_for(request))
            if validated:
                root = validated
    try:
        safe = resolve_in_workspace(path, root)
    except WorkspaceViolation:
        raise StarletteHTTPException(status_code=404, detail="File tidak ditemukan")
    if not safe.is_file():
        raise StarletteHTTPException(status_code=404, detail="File tidak ditemukan")
    return FileResponse(safe, filename=safe.name)


@router.post("/answer")
async def answer(request: Request):
    m = get_main()
    m._require_role(request, "member")
    form = await request.form()
    session_id = (form.get("session_id") or "").strip()
    text = (form.get("answer") or "").strip()
    if not session_id or not text:
        return {"ok": False, "error": "session_id dan answer wajib"}
    req_tenant = _req_tenant(request)
    store = ChatSessionStore(m.db, tenant_id=req_tenant)
    if not await store.belongs_to_tenant(session_id) or await _is_reserved_orphan(
        store, session_id
    ):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    owner = await store.get_owner(session_id)
    if not m._can_access_owned_resource(request, owner):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    resolved = m.question_gate.resolve_by_session(
        session_id,
        text,
        tenant_id=req_tenant,
        owner_user_id=m._session_owner_filter(request),
        strict_ownership=m.CONFIG.strict_ownership,
    )
    if not resolved:
        pg_coord = getattr(m, "pg_coordinator", None)
        if pg_coord is not None and getattr(pg_coord, "is_healthy", False):
            return {"ok": True, "relayed": True}
    return {"ok": resolved}
