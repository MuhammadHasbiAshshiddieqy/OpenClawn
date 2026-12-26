"""OpenCLAWN FastAPI entrypoint — runtime state, middleware, lifespan, and router wiring.

Semua route dipindahkan ke modul `web/routers/*.py` (yang mengakses objek runtime
secara dinamis lewat `web.runtime.get_main()`) agar kompatibel penuh dengan
`importlib.reload(web.main)` dan monkeypatching atribut `web.main.*` di test.
"""

import asyncio
import hmac
import os
from contextlib import asynccontextmanager
from typing import AsyncGenerator, AsyncIterator
from urllib.parse import quote

import structlog
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.agent_loop import AgentConfig, AgentLoop
from core.autopilot import AutopilotScheduler, AutopilotStore
from core.background_runner import BackgroundTaskRunner
from core.conversation import (  # noqa: F401 — ConversationOrchestrator diakses/di-patch lewat web.main
    ConversationControl,
    ConversationOrchestrator,
)
from core.event_bus import RUNTIME_EVENTS
from core.llm_client import check_ollama_reachable, close_shared_http_client
from core.custom_tool_registry import CustomToolRegistry
from core.mcp_registry import MCPRegistry
from core.otlp_exporter import close_otlp_client
from core.runtime_control import RUNTIME_CONTROL
from core.starter_skills import ensure_starter_skills
from core.sandbox_reaper import SandboxReaper
from infra.config import CONFIG
from infra.database import create_database_manager
from infra.i18n import translator
from infra.logging import log, sanitize_request_id, setup_logging
from infra.pg_coordinator import PostgresCoordinator
from infra.settings import SettingsStore
from infra.tenant import CURRENT_TENANT_ID, current_tenant_id
from infra.users import UserStore, role_at_least
from infra.version import APP_VERSION
from infra.workspace import default_workdir_roots
from security.agent_token import (
    is_agent_token_revoked_db,
    load_revoked_tokens,
    verify_agent_token,
)
from security.approval import ApprovalGate
from security.auth import (
    SESSION_COOKIE,
    SESSION_MAX_AGE_SEC,
    create_session_token,
    generate_csrf_token,
    is_public_path,
    token_issued_at,
    verify_session_token,
)
from security.process_hardening import harden_process
from security.question import QuestionGate
from security.rate_limit import RateLimiter
from web.security_helpers import (  # noqa: F401 — re-exported helpers
    _COMPRESSIBLE_PREFIXES,
    _CSS_BUNDLE_CACHE,
    _CSS_BUNDLE_FILES,
    _FLASH_MAX_AGE_SEC,
    _LARGE_BODY_PATHS,
    _LOCAL_HOSTS,
    _MAX_DEFAULT_BODY_BYTES,
    _MAX_LARGE_BODY_BYTES,
    _SAFE_METHODS,
    BodySizeLimitMiddleware as _BodySizeLimitMiddleware,
    PayloadTooLarge as _PayloadTooLarge,
    SseSafeGZipMiddleware as _SseSafeGZipMiddleware,
    build_css_bundle as _build_css_bundle,
    contains_payload_too_large as _contains_payload_too_large,
    is_cross_origin as _is_cross_origin,
    is_secure_request as _is_secure_request,
    request_host as _request_host,
    safe_next as _safe_next,
    sign_flash_message as _sign_flash_message_raw,
    verify_flash_message as _verify_flash_message_raw,
)
from web.routers import (
    a2a,
    approvals,
    auth,
    bots,
    chat,
    evals,
    metrics,
    openai_compat,
    ops,
    prompts,
    settings,
    skills,
    studio,
    tasks,
    tools_ui,
    triggers,
)

CSRF_COOKIE = "openclawn_csrf"
FLASH_COOKIE = "openclawn_flash"
FLASH_INFO_COOKIE = "openclawn_flash_info"
_CSRF_EXEMPT_PATHS = {
    "/chat/stream",
    "/converse/stream",
    "/converse/interject",
    "/converse/stop",
    "/answer",
    "/approve",
    "/a2a/tasks/send",
}
_RATE_LIMITED_PATHS = {
    "/chat/stream",
    "/converse/stream",
    "/converse/interject",
    "/a2a/tasks/send",
    "/v1/chat/completions",
    "/bots/generate",
    "/bots/quick-create",
    "/bots/refine",
    "/bots/test",
    "/bots/import",
    "/studio/agent-token",
    "/skills/import",
    "/evals/run",
}
_rate_limiter = RateLimiter()
_login_rate_limiter = RateLimiter(max_requests=20, window_sec=60)

db = create_database_manager(CONFIG)
approval_gate = ApprovalGate(db, CONFIG)
question_gate = QuestionGate(CONFIG)
bg_runner = BackgroundTaskRunner(max_concurrency=CONFIG.max_concurrent_bg_tasks)
bg_runner.set_db(db)
_bg_coord_tasks: set[asyncio.Task] = set()
pg_coordinator = PostgresCoordinator(db) if getattr(db, "is_postgres", False) else None


def _schedule_tools_reload(payload: dict) -> None:
    kind = str(payload.get("kind") or "all")
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _run_reload() -> None:
        try:
            if kind in ("mcp", "all"):
                await MCPRegistry(db).load_all()
            if kind in ("custom", "all"):
                await CustomToolRegistry(db).load_all()
        except Exception as exc:  # noqa: BLE001 — fail-soft peer reload
            log.warning("pg_coord_tools_reload_failed", kind=kind, error=str(exc))

    task = loop.create_task(_run_reload())
    _bg_coord_tasks.add(task)
    task.add_done_callback(_bg_coord_tasks.discard)


def _handle_conversation_control(payload: dict) -> None:
    sid = str(payload.get("session_id") or "")
    action = str(payload.get("action") or "")
    ctrl = _conversations.get(sid)
    if not ctrl:
        return
    req_tid = str(payload.get("tenant_id") or "default")
    if (_conversation_tenants.get(sid) or "default") != req_tid:
        return
    conv_owner = _conversation_owners.get(sid)
    is_admin = bool(payload.get("is_admin"))
    req_owner = payload.get("owner_user_id")
    if not is_admin:
        if conv_owner is None:
            if CONFIG.strict_ownership:
                return
        elif req_owner is None or str(req_owner) != str(conv_owner):
            return
    if action == "stop":
        ctrl.stop()
    elif action == "interject":
        msg = str(payload.get("message") or "").strip()
        if msg:
            ctrl.add_interjection(msg)


async def _on_pg_reconnect() -> None:
    if hasattr(db, "invalidate_kv_cache"):
        db.invalidate_kv_cache()
    try:
        await RUNTIME_CONTROL.is_kill_switch_active(db)
    except Exception as exc:  # noqa: BLE001 — fail-soft reconnect refresh
        log.warning("pg_reconnect_kill_switch_refresh_failed", error=str(exc))


if pg_coordinator is not None:
    RUNTIME_EVENTS.set_remote_publisher(
        lambda topic, payload, tid: pg_coordinator.publish_nowait(
            "sse_event", {"topic": topic, "payload": payload, "tenant_id": tid}
        )
    )
    pg_coordinator.register_handler(
        "sse_event",
        lambda p: RUNTIME_EVENTS.publish_local_nowait(
            str(p.get("topic") or ""),
            p.get("payload") if isinstance(p.get("payload"), dict) else {},
            tenant_id=str(p.get("tenant_id") or "default"),
        ),
    )
    approval_gate.set_coordinator(pg_coordinator)
    pg_coordinator.register_handler(
        "approval_resolved",
        lambda p: approval_gate.resolve_local(
            str(p.get("approval_id") or ""), bool(p.get("approved"))
        ),
    )
    question_gate.set_coordinator(pg_coordinator)
    pg_coordinator.register_handler(
        "question_resolved",
        lambda p: question_gate.resolve_local(
            str(p.get("question_id") or ""), str(p.get("answer") or "")
        ),
    )
    pg_coordinator.register_handler(
        "question_resolved_session",
        lambda p: question_gate.resolve_by_session_local(
            str(p.get("session_id") or ""),
            str(p.get("answer") or ""),
            tenant_id=str(p.get("tenant_id") or "default"),
            owner_user_id=p.get("owner_user_id"),
            strict_ownership=bool(p.get("strict_ownership")),
        ),
    )
    pg_coordinator.register_handler("tools_reload", _schedule_tools_reload)
    pg_coordinator.register_handler("conversation_control", _handle_conversation_control)
    pg_coordinator.register_on_reconnect(_on_pg_reconnect)
    RUNTIME_CONTROL.set_coordinator(pg_coordinator)
    pg_coordinator.register_handler(
        "runtime_control", lambda p: RUNTIME_CONTROL.apply_remote_event(p, db=db)
    )
    if hasattr(db, "set_coordinator"):
        db.set_coordinator(pg_coordinator)
        pg_coordinator.register_handler(
            "kv_cache_invalidate", lambda p: db.invalidate_kv_cache(p.get("key"))
        )

_conversations: dict[str, ConversationControl] = {}
_conversation_owners: dict[str, str | None] = {}
_conversation_tenants: dict[str, str] = {}


async def _run_autopilot(ap: dict) -> int:
    """Jalankan satu autopilot: AgentLoop mode autopilot (read-only + antrian proposal)."""
    session_id = f"autopilot-{ap['id']}"

    ap_tenant = ap.get("tenant_id") or "default"

    async def _count_proposals() -> int:
        row = await db.fetchone(
            "SELECT COUNT(*) AS n FROM approval_log "
            "WHERE session_id=? AND decision='proposal:pending' "
            "AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
            (session_id, ap_tenant, ap_tenant),
        )
        return (row or {}).get("n", 0)

    tok = CURRENT_TENANT_ID.set(ap_tenant)
    try:
        before = await _count_proposals()
        agent = AgentLoop(
            AgentConfig(
                role=ap["role"],
                session_id=session_id,
                autopilot=True,
                persist_history=False,
                workdir_roots=(),
                tenant_id=ap_tenant,
            ),
            db=db,
            approval=approval_gate,
            question_gate=question_gate,
        )
        async for _ev in agent.run(ap["prompt"]):
            pass
        after = await _count_proposals()
        return max(0, after - before)
    finally:
        CURRENT_TENANT_ID.reset(tok)


autopilot_store = AutopilotStore(db)
autopilot_scheduler = AutopilotScheduler(
    autopilot_store, runner=_run_autopilot, config=CONFIG, coordinator=pg_coordinator
)
sandbox_reaper = SandboxReaper(db, config=CONFIG, coordinator=pg_coordinator)

_ROLE_ORDER = ["pm", "dev", "qa", "data", "security"]
ROLES_META = {
    "pm": ["Product", "breakdown & prioritas"],
    "qa": ["Quality", "review & test"],
    "dev": ["Developer", "implement & fix"],
    "data": ["Data", "analisis, statistik & insight"],
    "security": ["Security & Privacy", "audit keamanan & privasi (read-only)"],
}


def available_roles() -> list[str]:
    """Daftar role dari folder roles/ yang punya soul.toml, urutan stabil."""
    from roles.registry import available_roles as _scan_roles

    found = _scan_roles()
    known = [r for r in _ROLE_ORDER if r in found]
    extra = sorted(found - set(known))
    return known + extra


def roles_metadata(roles: list[str] | None = None) -> dict[str, list[str]]:
    """Metadata `[judul, deskripsi]` gabungan role bawaan + bot kustom dari `soul.toml`."""
    from roles.registry import load_soul

    role_list = roles if roles is not None else available_roles()
    meta_map: dict[str, list[str]] = {k: list(v) for k, v in ROLES_META.items()}
    for r in role_list:
        try:
            meta = load_soul(r).get("meta") or {}
        except (OSError, ValueError):
            meta = {}
        if r in meta_map:
            title = meta.get("name") or meta_map[r][0]
            desc = meta.get("description") or meta_map[r][1]
            meta_map[r] = [title, desc]
        else:
            meta_map[r] = [meta.get("name") or r.upper(), meta.get("description") or "custom bot"]
    return meta_map


def roles_colors() -> dict[str, str]:
    """Warna aksen opsional dari `[meta].color` untuk bot kustom/bawaan."""
    from roles.registry import load_soul

    out: dict[str, str] = {}
    for r in available_roles():
        try:
            color = (load_soul(r).get("meta") or {}).get("color") or ""
        except (OSError, ValueError):
            color = ""
        if color:
            out[r] = str(color)
    return out


_HEARTBEAT_SEC = 10.0


async def _with_heartbeat(
    events: AsyncIterator[str], interval: float = _HEARTBEAT_SEC
) -> AsyncGenerator[str, None]:
    """Bungkus generator frame SSE: sisipkan `: ping` bila diam > `interval`.

    Producer dijalankan dalam satu asyncio.Task tunggal agar seluruh iterasi
    generator dan ContextVar (CURRENT_WORKSPACE_ROOT / CURRENT_WORKDIR_ROOTS)
    berada di context yang sama dari awal sampai `finally`.
    """
    queue: asyncio.Queue[tuple[str, object]] = asyncio.Queue()

    async def _pump() -> None:
        try:
            async for frame in events:
                await queue.put(("item", frame))
        except BaseException as exc:  # noqa: BLE001 — teruskan ke consumer
            await queue.put(("err", exc))
        finally:
            if hasattr(events, "aclose"):
                try:
                    await events.aclose()
                except Exception:  # noqa: BLE001 — cleanup saat disconnect
                    pass
            await queue.put(("done", None))

    task = asyncio.create_task(_pump())
    try:
        while True:
            try:
                kind, payload = await asyncio.wait_for(queue.get(), timeout=interval)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            if kind == "item":
                yield payload  # type: ignore[misc]
            elif kind == "err":
                raise payload  # type: ignore[misc]
            else:
                return
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 — cleanup saat disconnect
                pass


async def _ui_ctx(page: str = "", request: Request | None = None) -> dict:
    locale = await SettingsStore(db).get_ui_locale()
    csrf = request.cookies.get(CSRF_COOKIE, "") if request else ""
    user = getattr(request.state, "user", None) if request else None
    is_admin = (not CONFIG.auth_active) or (user is not None and user.access_role == "admin")
    can_edit = (not CONFIG.auth_active) or (
        user is not None and role_at_least(user.access_role, "member")
    )
    roles = available_roles()
    meta = roles_metadata(roles)
    cmd_roles = [
        {"slug": r, "name": meta.get(r, [r.upper(), ""])[0], "desc": meta.get(r, ["", ""])[1]}
        for r in roles
    ]
    return {
        "t": translator(locale),
        "locale": locale,
        "page": page,
        "csrf_token": csrf,
        "auth_enabled": CONFIG.auth_active,
        "is_admin": is_admin,
        "can_edit": can_edit,
        "current_user": user,
        "app_version": APP_VERSION,
        "connector_url": CONFIG.connector_url,
        "asset_v": _build_css_bundle()[0].strip('"'),
        "cmd_roles": cmd_roles,
        "kill_switch_active": await RUNTIME_CONTROL.is_kill_switch_active(db),
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    hardening = harden_process()
    if not hardening.get("skipped") and not hardening.get("pr_set_dumpable"):
        log.warning("process_hardening_failed", **hardening)
    await db.run_migration("migrations/001_initial.sql")
    if pg_coordinator is not None:
        await pg_coordinator.start()
    try:
        await load_revoked_tokens(db)
    except Exception as e:  # noqa: BLE001 — fail-soft on startup
        log.warning("revoked_tokens_load_failed", error=str(e))
    if CONFIG.seed_starter_skills:
        try:
            await ensure_starter_skills(db)
        except Exception as e:  # noqa: BLE001 — seeding gagal jangan jatuhkan startup
            log.warning("starter_skills_seed_failed", error=str(e))
    ollama_ok = await check_ollama_reachable(CONFIG.ollama_base, timeout=1.5)
    log.info(
        "startup_health",
        ollama=("up" if ollama_ok else "down"),
        anthropic_key=bool(os.environ.get("ANTHROPIC_API_KEY")),
        gemini_key=bool(os.environ.get("GOOGLE_API_KEY")),
        auth_enabled=CONFIG.auth_active,
        oidc_enabled=_oidc_configured(),
    )
    if not ollama_ok and not (
        os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    ):
        log.warning(
            "startup_no_llm_provider_reachable",
            hint="Ollama down dan tak ada API key cloud terkonfigurasi — "
            "agent tak akan bisa menjawab sampai salah satu tersedia.",
        )
    if _oidc_configured() and not (CONFIG.oidc_allowed_emails or CONFIG.oidc_allowed_domains):
        log.warning(
            "startup_oidc_no_allowlist",
            hint="OIDC aktif tanpa OPENCLAWN_OIDC_ALLOWED_EMAILS/_DOMAINS — "
            + (
                "OPENCLAWN_OIDC_OPEN_SIGNUP aktif: akun APA PUN yang lolos di provider "
                "bisa mendaftar."
                if CONFIG.oidc_open_signup
                else "pendaftaran akun baru DITUTUP (hanya user lama + bootstrap admin). "
                "Isi allowlist untuk menambah user."
            ),
        )
    if not CONFIG.auth_active:
        log.warning(
            "startup_auth_disabled",
            hint="OPENCLAWN_AUTH_TOKEN dan OIDC keduanya kosong — siapa pun "
            "yang reach port ini bisa memakai agent tanpa login. Aman HANYA "
            "di localhost/VPN.",
        )
    elif not CONFIG.auth_token and not os.environ.get("OPENCLAWN_SESSION_SECRET"):
        log.warning(
            "startup_oidc_without_session_secret",
            hint="OIDC aktif tanpa OPENCLAWN_AUTH_TOKEN atau "
            "OPENCLAWN_SESSION_SECRET — sesi ditandatangani secret ACAK yang "
            "hilang tiap restart (semua user ter-logout). Isi salah satu di "
            ".env agar sesi bertahan lintas-restart.",
        )
    try:
        mcp_summary = await MCPRegistry(db).load_all()
        if mcp_summary["servers"]:
            log.info("mcp_loaded", **mcp_summary)
    except Exception as e:  # noqa: BLE001 — MCP gagal jangan jatuhkan startup
        log.warning("mcp_load_failed", error=str(e))
    try:
        await CustomToolRegistry(db).load_all()
    except Exception as e:  # noqa: BLE001 — custom tools gagal jangan jatuhkan startup
        log.warning("custom_tools_load_failed", error=str(e))
    autopilot_scheduler.start()
    sandbox_reaper.start()
    yield
    await autopilot_scheduler.stop()
    await sandbox_reaper.stop()
    await bg_runner.shutdown()
    if pg_coordinator is not None:
        await pg_coordinator.stop()
    if _bg_coord_tasks:
        pending = list(_bg_coord_tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    await close_otlp_client()
    await close_shared_http_client()
    await db.close()


app = FastAPI(title="OpenCLAWN", version=APP_VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory="web/static"), name="static")
templates = Jinja2Templates(directory="web/templates")


def _allowed_hosts() -> frozenset[str]:
    return _LOCAL_HOSTS | frozenset(CONFIG.allowed_hosts)


@app.get("/bundle.css")
async def css_bundle(request: Request):
    """Single cached CSS bundle (mengganti 10 HTTP `@import` berantai)."""
    etag, body, gz_body = _build_css_bundle()
    headers = {"ETag": etag, "Cache-Control": "public, max-age=3600", "Vary": "Accept-Encoding"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    if "gzip" in (request.headers.get("accept-encoding") or "").lower():
        headers["Content-Encoding"] = "gzip"
        return Response(content=gz_body, media_type="text/css; charset=utf-8", headers=headers)
    return Response(content=body, media_type="text/css; charset=utf-8", headers=headers)


app.add_middleware(_SseSafeGZipMiddleware)


def _sign_flash_message(message: str) -> str:
    return _sign_flash_message_raw(message, CONFIG.session_secret)


def _verify_flash_message(cookie_val: str | None) -> str:
    return _verify_flash_message_raw(cookie_val, CONFIG.session_secret)


def _redirect_with_error(request: Request, url: str, message: str) -> RedirectResponse:
    """Redirect 303 with an HMAC-signed short-lived flash cookie instead of `?err=` spoofing."""
    resp = RedirectResponse(url=url, status_code=303)
    resp.set_cookie(
        FLASH_COOKIE,
        _sign_flash_message(message),
        max_age=_FLASH_MAX_AGE_SEC,
        httponly=True,
        samesite="lax",
        secure=_is_secure_request(request),
    )
    return resp


def _read_flash_error(request: Request) -> str:
    """Verify and consume the signed flash error cookie (marks cookie for deletion on response)."""
    raw = request.cookies.get(FLASH_COOKIE)
    if not raw:
        return ""
    request.state._clear_flash_cookie = True
    return _verify_flash_message(raw)


def _redirect_with_info(request: Request, url: str, message: str) -> RedirectResponse:
    """Redirect 303 with an HMAC-signed short-lived flash info cookie instead of query spoofing."""
    resp = RedirectResponse(url=url, status_code=303)
    resp.set_cookie(
        FLASH_INFO_COOKIE,
        _sign_flash_message(message),
        max_age=_FLASH_MAX_AGE_SEC,
        httponly=True,
        samesite="lax",
        secure=_is_secure_request(request),
    )
    return resp


def _read_flash_info(request: Request) -> str:
    """Verify and consume the signed flash info cookie (marks cookie for deletion on response)."""
    raw = request.cookies.get(FLASH_INFO_COOKIE)
    if not raw:
        return ""
    request.state._clear_flash_info_cookie = True
    return _verify_flash_message(raw)


def _apply_security_headers(response: Response, request: Request, req_id: str) -> Response:
    response.headers["X-Request-ID"] = req_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'",
    )
    if _is_secure_request(request):
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
    return response


@app.middleware("http")
async def auth_and_csrf_middleware(request: Request, call_next):
    path = request.url.path
    req_id = sanitize_request_id(request.headers.get("x-request-id"))
    request.state.request_id = req_id
    req_ctx_tokens = structlog.contextvars.bind_contextvars(request_id=req_id)
    try:
        refresh_session_cookie = False
        session_user_id: int | None = None
        request.state.user = None
        request.state.a2a_authenticated = False
        request.state.agent_token_claims = None

        # Dukungan Bearer token opsional atau Scoped NHI Agent Token (agt_...) di /a2a/* dan /v1/*.
        is_v1_path = path.startswith("/v1/")
        if path.startswith("/a2a/") or is_v1_path:
            supplied = request.headers.get("authorization", "")
            if supplied.startswith("Bearer agt_"):
                claims = verify_agent_token(supplied[7:].strip(), CONFIG.session_secret)
                if claims is not None and not await is_agent_token_revoked_db(
                    db, claims.jti, tenant_id=claims.tenant_id
                ):
                    request.state.a2a_authenticated = True
                    request.state.agent_token_claims = claims
            elif CONFIG.a2a_token:
                expected = f"Bearer {CONFIG.a2a_token}"
                if supplied and hmac.compare_digest(supplied.encode(), expected.encode()):
                    request.state.a2a_authenticated = True
            if is_v1_path and not request.state.a2a_authenticated and CONFIG.auth_token:
                expected_auth = f"Bearer {CONFIG.auth_token}"
                if supplied and hmac.compare_digest(supplied.encode(), expected_auth.encode()):
                    request.state.a2a_authenticated = True

        is_hook_path = path.startswith("/hooks/")
        if (
            not CONFIG.auth_active
            and not is_hook_path
            and _request_host(request) not in _allowed_hosts()
        ):
            return _apply_security_headers(
                JSONResponse({"ok": False, "error": "host_not_allowed"}, status_code=403),
                request,
                req_id,
            )
        if request.method not in _SAFE_METHODS and not is_hook_path and _is_cross_origin(request):
            log.warning("cross_origin_request_blocked", path=path)
            return _apply_security_headers(
                JSONResponse({"ok": False, "error": "cross_origin_blocked"}, status_code=403),
                request,
                req_id,
            )

        if (
            CONFIG.auth_active
            and path in ("/metrics/otel", "/metrics/prometheus")
            and not request.state.a2a_authenticated
        ):
            m_valid, m_uid = verify_session_token(
                request.cookies.get(SESSION_COOKIE),
                CONFIG.session_secret,
                max_age_sec=(
                    min(CONFIG.idle_timeout_sec, SESSION_MAX_AGE_SEC)
                    if CONFIG.idle_timeout_sec
                    else SESSION_MAX_AGE_SEC
                ),
            )
            if m_valid and m_uid is not None:
                request.state.user = await UserStore(db).get_by_id_any_tenant(m_uid)

        if CONFIG.auth_active and not is_public_path(path) and not request.state.a2a_authenticated:
            effective_max_age = (
                min(CONFIG.idle_timeout_sec, SESSION_MAX_AGE_SEC)
                if CONFIG.idle_timeout_sec
                else SESSION_MAX_AGE_SEC
            )
            session_valid, session_user_id = verify_session_token(
                request.cookies.get(SESSION_COOKIE),
                CONFIG.session_secret,
                max_age_sec=effective_max_age,
            )
            if not session_valid:
                if is_v1_path:
                    resp: Response = JSONResponse(
                        {
                            "error": {
                                "message": "Authentication required",
                                "type": "authentication_error",
                                "code": "unauthorized",
                            }
                        },
                        status_code=401,
                    )
                elif request.method == "GET":
                    nxt = quote(str(request.url.path))
                    resp = RedirectResponse(url=f"/login?next={nxt}", status_code=303)
                else:
                    resp = JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
                return _apply_security_headers(resp, request, req_id)

            if session_user_id is not None:
                request.state.user = await UserStore(db).get_by_id_any_tenant(session_user_id)
                if request.state.user is None:
                    if is_v1_path:
                        resp = JSONResponse(
                            {
                                "error": {
                                    "message": "Authentication required",
                                    "type": "authentication_error",
                                    "code": "unauthorized",
                                }
                            },
                            status_code=401,
                        )
                    elif request.method == "GET":
                        nxt = quote(str(request.url.path))
                        resp = RedirectResponse(url=f"/login?next={nxt}", status_code=303)
                    else:
                        resp = JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
                    resp.delete_cookie(SESSION_COOKIE, samesite="lax")
                    resp.delete_cookie(CSRF_COOKIE, samesite="lax")
                    return _apply_security_headers(resp, request, req_id)

            refresh_session_cookie = CONFIG.idle_timeout_sec is not None and path != "/logout"

            if request.method not in _SAFE_METHODS and path not in _CSRF_EXEMPT_PATHS:
                cookie_csrf = request.cookies.get(CSRF_COOKIE)
                supplied_csrf = request.headers.get("x-csrf-token")
                if not supplied_csrf and request.method == "POST":
                    try:
                        # Audit 2026-12-25 (kritis): Starlette BaseHTTPMiddleware (_CachedRequest)
                        # hanya memutar ulang body ke route handler bila request.body() dipanggil
                        # lebih dulu sebelum request.form().
                        await request.body()
                        form = await request.form()
                        raw_csrf = form.get("csrf_token")
                        supplied_csrf = raw_csrf if isinstance(raw_csrf, str) else None
                    except Exception:  # noqa: BLE001 — body bukan form (mis. JSON) → tolak
                        pass
                if (
                    not cookie_csrf
                    or not isinstance(supplied_csrf, str)
                    or not supplied_csrf
                    or not hmac.compare_digest(supplied_csrf, cookie_csrf)
                ):
                    return _apply_security_headers(
                        JSONResponse({"ok": False, "error": "csrf_failed"}, status_code=403),
                        request,
                        req_id,
                    )

        is_resume_path = path.startswith("/tasks/") and path.endswith("/resume")
        is_notif_test = path.startswith("/notifications/") and path.endswith("/test")
        if path == "/login" and request.method == "POST":
            login_key = f"login:{request.client.host if request.client else 'unknown'}"
            if not _login_rate_limiter.allow(login_key):
                return _apply_security_headers(
                    JSONResponse(
                        {"ok": False, "error": "rate_limited"},
                        status_code=429,
                        headers={"Retry-After": "60"},
                    ),
                    request,
                    req_id,
                )

        if path in _RATE_LIMITED_PATHS or is_hook_path or is_resume_path or is_notif_test:
            tenant_claims_rl = getattr(request.state, "agent_token_claims", None)
            if session_user_id is not None:
                key = f"user:{session_user_id}"
            elif tenant_claims_rl is not None:
                key = f"nhi_user:{tenant_claims_rl.tenant_id}:{tenant_claims_rl.user_id}"
            elif request.state.a2a_authenticated:
                key = f"api:{request.client.host if request.client else 'token'}"
            elif is_hook_path:
                key = f"hook:{request.client.host if request.client else 'unknown'}:{path}"
            else:
                key = request.client.host if request.client else "unknown"
            if not _rate_limiter.allow(key):
                return _apply_security_headers(
                    JSONResponse(
                        {"ok": False, "error": "rate_limited"},
                        status_code=429,
                        headers={"Retry-After": "60"},
                    ),
                    request,
                    req_id,
                )

        tenant_claims = getattr(request.state, "agent_token_claims", None)
        user_obj = getattr(request.state, "user", None)
        resolved_tenant = (
            tenant_claims.tenant_id
            if tenant_claims is not None
            else (getattr(user_obj, "tenant_id", None) or "default")
        )
        resolved_user_id = (
            tenant_claims.user_id
            if tenant_claims is not None
            else (str(user_obj.id) if user_obj is not None else "default")
        )
        request.state.tenant_id = resolved_tenant
        tenant_tok = CURRENT_TENANT_ID.set(resolved_tenant)
        ctx_tokens = structlog.contextvars.bind_contextvars(
            tenant_id=resolved_tenant,
            user_id=resolved_user_id,
        )
        try:
            response = await call_next(request)
        finally:
            structlog.contextvars.reset_contextvars(**ctx_tokens)
            CURRENT_TENANT_ID.reset(tenant_tok)

        if refresh_session_cookie:
            response.set_cookie(
                SESSION_COOKIE,
                create_session_token(
                    CONFIG.session_secret,
                    user_id=session_user_id,
                    issued_at=token_issued_at(request.cookies.get(SESSION_COOKIE)),
                ),
                max_age=SESSION_MAX_AGE_SEC,
                httponly=True,
                samesite="lax",
                secure=_is_secure_request(request),
            )

        if getattr(request.state, "_clear_flash_cookie", False):
            response.delete_cookie(FLASH_COOKIE, samesite="lax")
        if getattr(request.state, "_clear_flash_info_cookie", False):
            response.delete_cookie(FLASH_INFO_COOKIE, samesite="lax")

        return _apply_security_headers(response, request, req_id)
    finally:
        structlog.contextvars.reset_contextvars(**req_ctx_tokens)


# Register AFTER auth_and_csrf_middleware so LIFO ordering makes body limits outermost.
app.add_middleware(_BodySizeLimitMiddleware)


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == 404:
        locale = await SettingsStore(db).get_ui_locale()
        return templates.TemplateResponse(
            request,
            "404.html",
            {"t": translator(locale), "asset_v": _build_css_bundle()[0].strip('"')},
            status_code=404,
        )
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    log.error("unhandled_exception", path=request.url.path, error=str(exc))
    locale = await SettingsStore(db).get_ui_locale()
    return templates.TemplateResponse(
        request,
        "500.html",
        {"t": translator(locale), "asset_v": _build_css_bundle()[0].strip('"')},
        status_code=500,
    )


def _oidc_configured() -> bool:
    return bool(CONFIG.oidc_issuer and CONFIG.oidc_client_id and CONFIG.oidc_client_secret)


def _require_role(request: Request, minimum: str) -> None:
    if not CONFIG.auth_active:
        return
    user = getattr(request.state, "user", None)
    if user is None or not role_at_least(user.access_role, minimum):
        raise StarletteHTTPException(status_code=403, detail="insufficient_role")


def _require_host_admin(request: Request) -> None:
    _require_role(request, "admin")
    if (
        CONFIG.auth_active
        and current_tenant_id(getattr(request.state, "tenant_id", None)) != "default"
    ):
        raise StarletteHTTPException(status_code=403, detail="forbidden")


_UNAUTHENTICATED_OWNER = "__unauthenticated__"


def _session_owner_filter(request: Request) -> str | None:
    if not CONFIG.auth_active:
        return None
    user = getattr(request.state, "user", None)
    if user is None:
        return _UNAUTHENTICATED_OWNER
    if role_at_least(user.access_role, "admin"):
        return None
    return str(user.id)


def _can_access_owned_resource(request: Request, owner_user_id: str | None) -> bool:
    filt = _session_owner_filter(request)
    if filt is None:
        return True
    if owner_user_id is None:
        return not CONFIG.strict_ownership
    return filt == owner_user_id


def _workdir_roots_for(request: Request) -> tuple[str, ...]:
    if not CONFIG.auth_active:
        return default_workdir_roots(CONFIG)
    user = getattr(request.state, "user", None)
    if (
        user is None
        or not role_at_least(user.access_role, "admin")
        or current_tenant_id(getattr(user, "tenant_id", None)) != "default"
    ):
        return ()
    return tuple(CONFIG.workdir_allowed_roots)


def _access_role_of(request: Request) -> str | None:
    if not CONFIG.auth_active:
        return None
    user = getattr(request.state, "user", None)
    return user.access_role if user else None


def _issue_session_cookies(request: Request, resp: RedirectResponse, user_id: int) -> None:
    secure = _is_secure_request(request)
    resp.set_cookie(
        SESSION_COOKIE,
        create_session_token(CONFIG.session_secret, user_id=user_id),
        max_age=SESSION_MAX_AGE_SEC,
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    resp.set_cookie(
        CSRF_COOKIE,
        generate_csrf_token(),
        max_age=SESSION_MAX_AGE_SEC,
        httponly=False,
        samesite="lax",
        secure=secure,
    )


app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(approvals.router)
app.include_router(metrics.router)
app.include_router(skills.router)
app.include_router(tasks.router)
app.include_router(ops.router)
app.include_router(studio.router)
app.include_router(settings.router)
app.include_router(bots.router)
app.include_router(tools_ui.router)
app.include_router(a2a.router)
app.include_router(evals.router)
app.include_router(triggers.router)
app.include_router(prompts.router)
app.include_router(openai_compat.router)
