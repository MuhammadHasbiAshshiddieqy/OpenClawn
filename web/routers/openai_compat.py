"""OpenAI-compatible governed gateway: GET /v1/models and POST /v1/chat/completions."""

import json
import time
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from core.agent_loop import AgentConfig
from core.vision import extract_openai_content_and_images
from infra.chat_sessions import ChatSessionStore
from infra.logging import log
from infra.tenant import CURRENT_TENANT_ID, current_tenant_id
from web.runtime import get_main

router = APIRouter()


def _openai_error(
    message: str,
    status_code: int,
    err_type: str = "invalid_request_error",
    code: str | None = None,
) -> JSONResponse:
    return JSONResponse(
        {"error": {"message": message, "type": err_type, "code": code}},
        status_code=status_code,
    )


def _resolve_role_from_model(model_name: str, available_roles: list[str]) -> str | None:
    raw = (model_name or "").strip()
    if raw.startswith("openclawn/"):
        raw = raw[len("openclawn/") :].strip()
    if not raw or raw == "openclawn":
        if "pm" in available_roles:
            return "pm"
        return available_roles[0] if available_roles else None
    return raw if raw in available_roles else None


def _extract_prompt_and_images(messages: list, *, stateless: bool) -> tuple[str, list[dict]]:
    if not messages or not isinstance(messages, list):
        raise ValueError("messages must be a non-empty list")

    parsed: list[tuple[str, str, list[dict]]] = []
    for item in messages:
        if not isinstance(item, dict):
            raise ValueError("Each message must be an object")
        role = str(item.get("role") or "user").strip().lower()
        text, images = extract_openai_content_and_images(item.get("content"))
        parsed.append((role, text.strip(), images))

    # Find latest user message; fall back to final message if none has role='user'.
    last_user_idx = -1
    for i in range(len(parsed) - 1, -1, -1):
        if parsed[i][0] == "user":
            last_user_idx = i
            break
    if last_user_idx < 0:
        last_user_idx = len(parsed) - 1

    _, latest_text, latest_images = parsed[last_user_idx]

    if stateless and len(parsed) > 1:
        context_lines: list[str] = []
        for idx, (r, txt, _) in enumerate(parsed):
            if idx == last_user_idx or not txt:
                continue
            context_lines.append(f"{r}: {txt}")
        if context_lines:
            history_block = "\n".join(context_lines)
            if latest_text:
                prompt = f"[Conversation context]\n{history_block}\n\n[User]\n{latest_text}"
            else:
                prompt = f"[Conversation context]\n{history_block}"
        else:
            prompt = latest_text
    else:
        prompt = latest_text

    if not prompt and not latest_images:
        raise ValueError("Latest message content must not be empty")
    if not prompt and latest_images:
        prompt = "Analyze the attached image(s)."
    return prompt, latest_images


def _chunk_payload(
    completion_id: str,
    created: int,
    model_id: str,
    delta: dict,
    finish_reason: str | None = None,
    usage: dict | None = None,
) -> dict:
    payload: dict = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model_id,
        "choices": [
            {
                "index": 0,
                "delta": delta,
                "finish_reason": finish_reason,
            }
        ],
    }
    if usage is not None:
        payload["usage"] = usage
    return payload


@router.get("/v1/models")
async def list_models(request: Request):
    m = get_main()
    if not getattr(request.state, "a2a_authenticated", False):
        m._require_role(request, "viewer")
    claims = getattr(request.state, "agent_token_claims", None)
    roles_out = [claims.role] if (claims is not None and claims.role) else list(m.available_roles())
    return {
        "object": "list",
        "data": [
            {
                "id": f"openclawn/{role}",
                "object": "model",
                "created": 1700000000,
                "owned_by": "openclawn",
            }
            for role in roles_out
        ],
    }


@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    m = get_main()
    if not getattr(request.state, "a2a_authenticated", False):
        m._require_role(request, "member")

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — invalid JSON returns 400
        return _openai_error("Invalid JSON body", 400, code="invalid_json")
    if not isinstance(body, dict):
        return _openai_error("JSON object required", 400, code="invalid_body")

    requested_model = str(body.get("model") or "openclawn").strip()
    roles = m.available_roles()
    role = _resolve_role_from_model(requested_model, roles)
    if role is None:
        return _openai_error(
            f"Model '{requested_model}' not found",
            404,
            err_type="invalid_request_error",
            code="model_not_found",
        )

    claims = getattr(request.state, "agent_token_claims", None)
    if claims is not None and claims.role and claims.role != role:
        return _openai_error(
            f"Agent token scoped to role '{claims.role}', not '{role}'",
            403,
            err_type="permission_error",
            code="role_forbidden",
        )

    explicit_session_id = str(body.get("session_id") or "").strip()
    try:
        prompt, images = _extract_prompt_and_images(
            body.get("messages"), stateless=not bool(explicit_session_id)
        )
    except ValueError as exc:
        return _openai_error(str(exc), 400, code="invalid_messages")

    stream = bool(body.get("stream", False))
    stream_options = (
        body.get("stream_options") if isinstance(body.get("stream_options"), dict) else {}
    )
    include_usage = bool(stream_options.get("include_usage", False))

    req_tenant = current_tenant_id(getattr(request.state, "tenant_id", None))
    current_user = getattr(request.state, "user", None)
    owner_user_id = (
        claims.user_id
        if claims is not None
        else (
            str(current_user.id) if current_user else (str(body.get("user") or "").strip() or None)
        )
    )
    allowed_override = (
        frozenset(claims.allowed_tools) if (claims is not None and claims.allowed_tools) else None
    )
    session_id = explicit_session_id or f"v1-{uuid.uuid4().hex[:16]}"
    if explicit_session_id:
        session_store = ChatSessionStore(m.db, tenant_id=req_tenant)
        if (
            explicit_session_id.startswith(("autopilot-", "a2a-", "hook-", "mcp-"))
            and await session_store.get_meta(explicit_session_id) is None
        ):
            return _openai_error(
                "Session forbidden",
                403,
                err_type="permission_error",
                code="session_forbidden",
            )
        if not await session_store.belongs_to_tenant(explicit_session_id):
            return _openai_error(
                "Session forbidden for current tenant",
                403,
                err_type="permission_error",
                code="session_forbidden",
            )
        existing_meta = await session_store.get_meta(explicit_session_id)
        if existing_meta and existing_meta.get("role") and existing_meta["role"] != role:
            return _openai_error(
                f"Session bound to role '{existing_meta['role']}', not '{role}'",
                403,
                err_type="permission_error",
                code="role_forbidden",
            )
        existing_owner = await session_store.get_owner(explicit_session_id)
        if getattr(request.state, "a2a_authenticated", False):
            if claims is not None:
                allowed_owner = (
                    existing_meta is None
                    or (existing_owner is None and not m.CONFIG.strict_ownership)
                    or existing_owner == claims.user_id
                )
            else:
                allowed_owner = True
        else:
            allowed_owner = m._can_access_owned_resource(request, existing_owner)
        if not allowed_owner:
            return _openai_error(
                "Session forbidden",
                403,
                err_type="permission_error",
                code="session_forbidden",
            )
        await session_store.ensure_created(explicit_session_id, role, owner_user_id=owner_user_id)
    model_id = f"openclawn/{role}"
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())

    # SECURITY: always autopilot=True and trust_mode=False so external API callers
    # never bypass approval gates or trigger silent destructive execution.
    agent = m.AgentLoop(
        AgentConfig(
            role=role,
            session_id=session_id,
            user_id=owner_user_id or "default",
            autopilot=True,
            trust_mode=False,
            persist_history=bool(explicit_session_id),
            access_role=m._access_role_of(request),
            workdir_roots=()
            if getattr(request.state, "a2a_authenticated", False)
            else m._workdir_roots_for(request),
            allowed_tools_override=allowed_override,
            tenant_id=req_tenant,
        ),
        db=m.db,
        approval=m.approval_gate,
        question_gate=m.question_gate,
    )

    if stream:

        async def _stream():
            tenant_tok = CURRENT_TENANT_ID.set(req_tenant)
            tokens_in = 0
            tokens_out = 0
            had_error = False
            run_stream = None
            try:
                head = _chunk_payload(
                    completion_id,
                    created,
                    model_id,
                    {"role": "assistant", "content": ""},
                )
                yield f"data: {json.dumps(head)}\n\n"
                run_stream = agent.run(prompt, images=images) if images else agent.run(prompt)
                async for ev in run_stream:
                    if ev.type == "token" and ev.text:
                        chunk = _chunk_payload(
                            completion_id,
                            created,
                            model_id,
                            {"content": ev.text},
                        )
                        yield f"data: {json.dumps(chunk)}\n\n"
                    elif ev.type == "guardrail" and ev.text == "blocked":
                        chunk = _chunk_payload(
                            completion_id,
                            created,
                            model_id,
                            {"content": f"[blocked: {ev.detail or 'guardrail'}]"},
                        )
                        yield f"data: {json.dumps(chunk)}\n\n"
                    elif ev.type == "usage" and isinstance(ev.usage, dict):
                        tokens_in += int(ev.usage.get("tokens_in") or 0)
                        tokens_out += int(ev.usage.get("tokens_out") or 0)
                    elif ev.type == "error":
                        err_payload = {
                            "error": {
                                "message": ev.text or ev.detail or "agent error",
                                "type": "server_error",
                                "code": "agent_error",
                            }
                        }
                        yield f"data: {json.dumps(err_payload)}\n\n"
                        had_error = True
                        break
                if not had_error:
                    usage_obj = (
                        {
                            "prompt_tokens": tokens_in,
                            "completion_tokens": tokens_out,
                            "total_tokens": tokens_in + tokens_out,
                        }
                        if include_usage
                        else None
                    )
                    tail = _chunk_payload(
                        completion_id,
                        created,
                        model_id,
                        {},
                        finish_reason="stop",
                        usage=usage_obj,
                    )
                    yield f"data: {json.dumps(tail)}\n\n"
                yield "data: [DONE]\n\n"
            except Exception as exc:  # noqa: BLE001 — fail-safe SSE error frame
                log.error("openai_compat_stream_failed", role=role, error=str(exc))
                err_payload = {
                    "error": {
                        "message": str(exc),
                        "type": "server_error",
                        "code": "internal_error",
                    }
                }
                yield f"data: {json.dumps(err_payload)}\n\n"
                yield "data: [DONE]\n\n"
            finally:
                if run_stream is not None:
                    try:
                        await run_stream.aclose()
                    except BaseException:  # noqa: BLE001 — cleanup on stream abort
                        pass
                CURRENT_TENANT_ID.reset(tenant_tok)

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    parts: list[str] = []
    tokens_in = 0
    tokens_out = 0
    run_stream = None
    try:
        run_stream = agent.run(prompt, images=images) if images else agent.run(prompt)
        async for ev in run_stream:
            if ev.type == "token":
                parts.append(ev.text)
            elif ev.type == "guardrail" and getattr(ev, "replacement_text", None) is not None:
                parts = [ev.replacement_text or ""]
            elif ev.type == "guardrail" and ev.text == "blocked":
                parts = [f"[blocked: {ev.detail or 'guardrail'}]"]
            elif ev.type == "usage" and isinstance(ev.usage, dict):
                tokens_in += int(ev.usage.get("tokens_in") or 0)
                tokens_out += int(ev.usage.get("tokens_out") or 0)
            elif ev.type == "error":
                return _openai_error(
                    ev.text or ev.detail or "agent error",
                    500,
                    err_type="server_error",
                    code="agent_error",
                )
    except Exception as exc:  # noqa: BLE001 — fail-safe JSON error
        log.error("openai_compat_failed", role=role, error=str(exc))
        return _openai_error(str(exc), 500, err_type="server_error", code="internal_error")
    finally:
        if run_stream is not None:
            try:
                await run_stream.aclose()
            except BaseException:  # noqa: BLE001 — cleanup on abort/return
                pass

    return {
        "id": completion_id,
        "object": "chat.completion",
        "created": created,
        "model": model_id,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "".join(parts)},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": tokens_in,
            "completion_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
        },
    }
