"""Chat, conversation streaming, session history, workdir, download, and answer routes."""

import asyncio
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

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
from core.bot_builder import (
    _clean_avatar,
    _clean_preferred_model,
    _clean_starter_prompts,
    is_valid_model_pair,
)
from core.conversation import ConversationControl, make_strategy
from core.llm_client import check_ollama_reachable
from core.squads import SquadStore
from core.vision import normalize_images
from infra.chat_sessions import ChatSessionStore
from infra.logging import log
from infra.model_registry import ModelRegistry
from infra.settings import KNOWN_MODELS, SettingsStore
from infra.tenant import CURRENT_TENANT_ID, current_tenant_id
from infra.version import APP_VERSION
from infra.workspace import (
    SessionWorkspaceStore,
    WorkspaceViolation,
    _within,
    isolated_workspace_root,
    is_sensitive_name,
    is_sensitive_path,
    resolve_in_workspace,
    validate_workdir_candidate,
)
from memory.layers import MemoryManager
from roles.registry import load_soul
from tools import TOOL_REGISTRY
from web.runtime import get_main

router = APIRouter()

_RESERVED_SESSION_PREFIXES = ("autopilot-", "a2a-", "hook-", "mcp-", "playground-")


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
    roles_starter_prompts: dict[str, list[str]] = {}
    roles_avatars: dict[str, str] = {}
    roles_preferred_models: dict[str, str] = {}
    for r in roles:
        try:
            soul = load_soul(r)
        except (OSError, ValueError):
            soul = {}
        meta = soul.get("meta") or {}
        routing = soul.get("routing") or {}
        roles_starter_prompts[r] = _clean_starter_prompts(meta.get("starter_prompts"))
        roles_avatars[r] = _clean_avatar(meta.get("avatar"))
        roles_preferred_models[r] = _clean_preferred_model(routing.get("preferred_model"))
    return m.templates.TemplateResponse(
        request,
        "index.html",
        {
            "role": role,
            "available_roles": roles,
            "roles_meta": m.roles_metadata(),
            "roles_colors": m.roles_colors(),
            "roles_starter_prompts": roles_starter_prompts,
            "roles_avatars": roles_avatars,
            "roles_preferred_models": roles_preferred_models,
            "known_models": KNOWN_MODELS,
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
    plan_mode = (form.get("plan_mode") or "").strip().lower() in ("true", "1", "on")
    raw_effort = str(form.get("reasoning_effort") or "medium").strip().lower()
    reasoning_effort = raw_effort if raw_effort in ("low", "medium", "high") else "medium"
    raw_model_ov = str(form.get("model_override") or "").strip()
    model_override: tuple[str, str] | None = None
    if raw_model_ov:
        if ":" not in raw_model_ov:
            return JSONResponse({"ok": False, "error": "Invalid model_override"}, status_code=400)
        ov_p, ov_m = raw_model_ov.split(":", 1)
        ov_p = ov_p.strip().lower()
        ov_m = ov_m.strip()
        if not is_valid_model_pair(ov_p, ov_m):
            return JSONResponse({"ok": False, "error": "Invalid model_override"}, status_code=400)
        allowed_models = {
            (prov.lower(), mdl) for prov, mdl, _lbl in await ModelRegistry(m.db).all_models()
        }
        if (ov_p, ov_m) not in allowed_models:
            return JSONResponse(
                {"ok": False, "error": f"Unknown model_override: {ov_p}:{ov_m}"}, status_code=400
            )
        if m.CONFIG.auth_active and m._access_role_of(request) != "admin" and ov_p != "ollama":
            raise StarletteHTTPException(
                status_code=403, detail="Cloud model override requires admin role"
            )
        model_override = (ov_p, ov_m)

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
            plan_mode=plan_mode,
            model_override=model_override,
            reasoning_effort=reasoning_effort,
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
                        status_obj: dict = {
                            "text": event.text,
                            "detail": event.detail,
                            "approval_id": event.approval_id,
                            "preview": event.preview,
                        }
                        if event.data:
                            status_obj["data"] = event.data
                        yield f"event: status\ndata: {json.dumps(status_obj)}\n\n"
                    elif event.type == "tool_start":
                        payload = json.dumps(
                            event.data or {"tool": event.text, "detail": event.detail}
                        )
                        yield f"event: tool_start\ndata: {payload}\n\n"
                    elif event.type == "tool_done":
                        payload = json.dumps(
                            event.data or {"tool": event.text, "summary": event.detail}
                        )
                        yield f"event: tool_done\ndata: {payload}\n\n"
                    elif event.type == "todo_update":
                        payload = json.dumps(event.data or {"items": []})
                        yield f"event: todo_update\ndata: {payload}\n\n"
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
    ).load_turns(limit=500, include_meta=True)
    return {"session_id": session_id, "turns": turns}


@router.post("/chat-sessions/{session_id}/fork")
async def fork_chat_session(request: Request, session_id: str):
    m = get_main()
    m._require_role(request, "member")
    req_tenant = _req_tenant(request)
    store = ChatSessionStore(m.db, tenant_id=req_tenant)
    if not await store.belongs_to_tenant(session_id) or await _is_reserved_orphan(
        store, session_id
    ):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    owner = await store.get_owner(session_id)
    if not m._can_access_owned_resource(request, owner):
        raise StarletteHTTPException(status_code=403, detail="forbidden")
    up_to: int | None = None
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
            if isinstance(body, dict) and body.get("up_to_turn_index") is not None:
                up_to = int(body["up_to_turn_index"])
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
    if up_to is not None and up_to < 0:
        return JSONResponse(
            {"ok": False, "error": "up_to_turn_index must be >= 0"}, status_code=400
        )
    current_user = getattr(request.state, "user", None)
    new_owner = str(current_user.id) if current_user else None
    new_sid = f"sess-fork-{uuid.uuid4().hex[:12]}"
    try:
        forked = await store.fork_session(
            session_id, new_sid, up_to_turn_index=up_to, owner_user_id=new_owner
        )
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    if forked is None:
        return JSONResponse({"ok": False, "error": "session not found"}, status_code=404)
    return {"ok": True, "session": forked}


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
                    status_obj = {
                        "role": ev.role,
                        "text": ev.text,
                        "detail": ev.detail,
                        "approval_id": ev.approval_id,
                        "preview": ev.preview,
                    }
                    if getattr(ev, "data", None):
                        status_obj["data"] = ev.data
                    yield f"event: status\ndata: {json.dumps(status_obj)}\n\n"
                elif ev.type == "tool_start":
                    payload = dict(getattr(ev, "data", None) or {"tool": ev.text})
                    payload["role"] = ev.role
                    yield f"event: tool_start\ndata: {json.dumps(payload)}\n\n"
                elif ev.type == "tool_done":
                    payload = dict(
                        getattr(ev, "data", None) or {"tool": ev.text, "summary": ev.detail}
                    )
                    payload["role"] = ev.role
                    yield f"event: tool_done\ndata: {json.dumps(payload)}\n\n"
                elif ev.type == "todo_update":
                    payload = dict(getattr(ev, "data", None) or {"items": []})
                    payload["role"] = ev.role
                    yield f"event: todo_update\ndata: {json.dumps(payload)}\n\n"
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


_MENTION_SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", "data"})
_MENTION_SCAN_LIMIT = 5000


def _walk_mention_files(base: Path, needle: str) -> list[str]:
    files: list[str] = []
    if not base.is_dir():
        return files
    scanned = 0
    for cur_dir, dirs, filenames in os.walk(base, followlinks=False):
        try:
            cur_resolved = Path(cur_dir).resolve()
            if not _within(cur_resolved, base):
                dirs[:] = []
                continue
            rel_dir = cur_resolved.relative_to(base)
        except (OSError, ValueError, RuntimeError):
            dirs[:] = []
            continue
        depth = 0 if str(rel_dir) == "." else len(rel_dir.parts)
        safe_dirs = []
        for d in sorted(dirs):
            if d in _MENTION_SKIP_DIRS or d.startswith("."):
                continue
            dp = Path(cur_dir) / d
            if dp.is_symlink():
                continue
            safe_dirs.append(d)
        dirs[:] = [] if depth >= 4 else safe_dirs
        for fname in sorted(filenames):
            scanned += 1
            if scanned > _MENTION_SCAN_LIMIT or len(files) >= 25:
                return files
            if fname.startswith(".") or is_sensitive_name(fname):
                continue
            if fname.lower().endswith((".db", ".db-wal", ".db-shm", ".db-journal")):
                continue
            raw_fp = Path(cur_dir) / fname
            try:
                resolved_fp = raw_fp.resolve()
                if not resolved_fp.is_file():
                    continue
                if not _within(resolved_fp, base) or is_sensitive_path(resolved_fp):
                    continue
            except (OSError, ValueError, RuntimeError):
                continue
            rel = (rel_dir / fname).as_posix() if str(rel_dir) != "." else fname
            if not needle or needle in rel.lower():
                files.append(rel)
    return files


@router.get("/context/mentions")
async def context_mentions(request: Request, q: str = "", session_id: str = "", workdir: str = ""):
    """Return safe workspace files, active skills, and bots matching `@` mention query."""
    m = get_main()
    if m.CONFIG.auth_active:
        m._require_role(request, "member")
    req_tenant = _req_tenant(request)
    needle = (q or "").strip().lower()[:80]

    # Resolve workspace root strictly without creating directories on GET
    root_path: str | None = m.CONFIG.workspace_root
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
            root_path = isolated_workspace_root(
                m.CONFIG.workspace_root,
                tenant_id=req_tenant,
                role=meta.get("role") or "default",
                isolate_agents=m.CONFIG.isolate_agent_workspaces,
                create=False,
            )
        elif req_tenant != "default" or m.CONFIG.isolate_agent_workspaces:
            root_path = None
        saved_root = await SessionWorkspaceStore(m.db).get(
            session_id, tenant_id=req_tenant, role=(meta.get("role") if meta else None)
        )
        if saved_root:
            validated, _err = validate_workdir_candidate(saved_root, m._workdir_roots_for(request))
            if validated:
                root_path = validated
    elif req_tenant != "default" or m.CONFIG.isolate_agent_workspaces:
        root_path = None
    if workdir:
        validated_w, _err = validate_workdir_candidate(workdir, m._workdir_roots_for(request))
        if validated_w:
            root_path = validated_w

    files: list[str] = []
    if root_path:
        base = Path(root_path).resolve()
        files = await asyncio.to_thread(_walk_mention_files, base, needle)

    skills: list[dict] = []
    try:
        if needle:
            escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            rows = await m.db.fetchall(
                "SELECT DISTINCT skill_name, role FROM skills "
                "WHERE status='active' AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
                "AND LOWER(skill_name) LIKE ? ESCAPE '\\' "
                "ORDER BY skill_name LIMIT 12",
                (req_tenant, req_tenant, f"%{escaped}%"),
            )
        else:
            rows = await m.db.fetchall(
                "SELECT DISTINCT skill_name, role FROM skills "
                "WHERE status='active' AND (tenant_id=? OR (?='default' AND tenant_id IS NULL)) "
                "ORDER BY skill_name LIMIT 12",
                (req_tenant, req_tenant),
            )
        for r in rows:
            sname = str(r.get("skill_name") or "")
            if sname:
                skills.append({"name": sname, "role": str(r.get("role") or "")})
    except Exception:  # noqa: BLE001 — fail-soft skill mentions
        pass

    meta_map = m.roles_metadata()
    bots = []
    for r in m.available_roles():
        title = meta_map.get(r, [r.upper(), ""])[0]
        if not needle or needle in r.lower() or needle in title.lower():
            bots.append({"slug": r, "name": title})
    return {"files": files, "skills": skills, "bots": bots[:12]}


@router.get("/squads")
async def list_squads(request: Request):
    m = get_main()
    squads = await SquadStore(m.db, tenant_id=_req_tenant(request)).list_squads()
    return {"squads": squads}


@router.post("/squads")
async def create_squad(request: Request):
    m = get_main()
    m._require_role(request, "member")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "JSON object required"}, status_code=400)
    parts = body.get("participants") or []
    if isinstance(parts, str):
        parts = [p.strip() for p in parts.split(",") if p.strip()]
    cur_user = getattr(request.state, "user", None)
    owner_uid = str(cur_user.id) if cur_user is not None else None
    is_admin = (not m.CONFIG.auth_active) or (m._access_role_of(request) == "admin")
    try:
        squad = await SquadStore(m.db, tenant_id=_req_tenant(request)).save_squad(
            name=str(body.get("name") or ""),
            slug=str(body.get("slug") or ""),
            description=str(body.get("description") or ""),
            pattern=str(body.get("pattern") or "pipeline"),
            participants=parts if isinstance(parts, list) else [],
            rounds=int(body.get("rounds") or 2),
            owner_user_id=owner_uid,
            is_admin=is_admin,
        )
    except PermissionError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=403)
    except (ValueError, TypeError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return {"ok": True, "squad": squad}


@router.delete("/squads/{slug}")
async def remove_squad(request: Request, slug: str):
    m = get_main()
    m._require_role(request, "member")
    cur_user = getattr(request.state, "user", None)
    owner_uid = str(cur_user.id) if cur_user is not None else None
    is_admin = (not m.CONFIG.auth_active) or (m._access_role_of(request) == "admin")
    try:
        deleted = await SquadStore(m.db, tenant_id=_req_tenant(request)).delete_squad(
            slug, owner_user_id=owner_uid, is_admin=is_admin
        )
    except PermissionError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": deleted}, status_code=200 if deleted else 404)
