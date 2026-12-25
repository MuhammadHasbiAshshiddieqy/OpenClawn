"""OpenCLAWN FastAPI entrypoint — runtime state, middleware, lifespan, and router wiring.

Semua route dipindahkan ke modul `web/routers/*.py` (yang mengakses objek runtime
secara dinamis lewat `web.runtime.get_main()`) agar kompatibel penuh dengan
`importlib.reload(web.main)` dan monkeypatching atribut `web.main.*` di test.
"""

import asyncio
import base64
import gzip
import hashlib
import hmac
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator, AsyncIterator
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException

from core.agent_loop import AgentConfig, AgentLoop
from core.autopilot import AutopilotScheduler, AutopilotStore
from core.conversation import (  # noqa: F401 — ConversationOrchestrator diakses/di-patch lewat web.main
    ConversationControl,
    ConversationOrchestrator,
)
from core.llm_client import check_ollama_reachable, close_shared_http_client
from core.custom_tool_registry import CustomToolRegistry
from core.mcp_registry import MCPRegistry
from core.runtime_control import RUNTIME_CONTROL
from core.starter_skills import ensure_starter_skills
from core.sandbox_reaper import SandboxReaper
from infra.config import CONFIG
from infra.database import create_database_manager
from infra.i18n import translator
from infra.logging import log, setup_logging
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
from security.question import QuestionGate
from security.rate_limit import RateLimiter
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
_FLASH_MAX_AGE_SEC = 30
_LARGE_BODY_PATHS = frozenset({"/chat/stream", "/v1/chat/completions"})
_MAX_LARGE_BODY_BYTES = 20 * 1024 * 1024  # 20 MB (4x4MB vision attachments + text)
_MAX_DEFAULT_BODY_BYTES = 2 * 1024 * 1024  # 2 MB default cap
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
    "/studio/agent-token",
    "/skills/import",
    "/evals/run",
}
_rate_limiter = RateLimiter()
_login_rate_limiter = RateLimiter(max_requests=20, window_sec=60)

db = create_database_manager(CONFIG)
approval_gate = ApprovalGate(db, CONFIG)
question_gate = QuestionGate(CONFIG)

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
autopilot_scheduler = AutopilotScheduler(autopilot_store, runner=_run_autopilot, config=CONFIG)
sandbox_reaper = SandboxReaper(db, config=CONFIG)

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
    await db.run_migration("migrations/001_initial.sql")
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
    await close_shared_http_client()
    await db.close()


app = FastAPI(title="OpenCLAWN", version=APP_VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory="web/static"), name="static")
templates = Jinja2Templates(directory="web/templates")

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _request_host(request: Request) -> str:
    raw = (request.headers.get("host") or "").strip().lower()
    if raw.startswith("["):
        return raw[1 : raw.find("]")] if "]" in raw else raw
    return raw.split(":", 1)[0]


def _allowed_hosts() -> frozenset[str]:
    return _LOCAL_HOSTS | frozenset(CONFIG.allowed_hosts)


def _is_cross_origin(request: Request) -> bool:
    site = request.headers.get("sec-fetch-site")
    if site in ("cross-site", "same-site"):
        return True
    origin = request.headers.get("origin")
    if origin is None:
        return False
    if origin == "null":
        return True
    return urlparse(origin).netloc.lower() != (request.headers.get("host") or "").lower()


_CSS_BUNDLE_FILES = (
    "base.css",
    "layout.css",
    "chat.css",
    "pages.css",
    "activity.css",
    "autopilots.css",
    "skills.css",
    "conversations.css",
    "toast.css",
    "login.css",
)
_CSS_BUNDLE_CACHE: tuple[tuple[tuple[int, int], ...], str, bytes, bytes] | None = None
_COMPRESSIBLE_PREFIXES = ("text/", "application/json", "application/javascript", "image/svg+xml")


def _build_css_bundle() -> tuple[str, bytes, bytes]:
    global _CSS_BUNDLE_CACHE
    css_dir = Path("web/static/css")
    paths = [css_dir / name for name in _CSS_BUNDLE_FILES]
    sig = tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in paths)
    if _CSS_BUNDLE_CACHE is not None and _CSS_BUNDLE_CACHE[0] == sig:
        return _CSS_BUNDLE_CACHE[1], _CSS_BUNDLE_CACHE[2], _CSS_BUNDLE_CACHE[3]
    data = b"\n".join(p.read_bytes() for p in paths)
    gz_data = gzip.compress(data, compresslevel=6)
    etag = '"' + hashlib.sha256(data).hexdigest()[:16] + '"'
    _CSS_BUNDLE_CACHE = (sig, etag, data, gz_data)
    return etag, data, gz_data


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


class _SseSafeGZipMiddleware:
    """Pure ASGI GZip + static Cache-Control middleware (tanpa buffer SSE)."""

    def __init__(self, asgi_app, minimum_size: int = 600):
        self.app = asgi_app
        self.minimum_size = minimum_size

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_headers = dict(scope.get("headers") or ())
        accept_enc = req_headers.get(b"accept-encoding", b"").decode("latin1").lower()
        want_gzip = "gzip" in accept_enc
        is_static = scope.get("path", "").startswith("/static/")

        start_msg = None
        body_chunks: list[bytes] = []
        passthrough = False

        async def _send(message):
            nonlocal start_msg, passthrough
            if message["type"] == "http.response.start":
                raw_headers = list(message.get("headers") or [])
                hmap = {k.lower(): v for k, v in raw_headers}
                if is_static and b"cache-control" not in hmap:
                    raw_headers.append((b"cache-control", b"public, max-age=3600"))
                    message = {**message, "headers": raw_headers}

                ctype = hmap.get(b"content-type", b"").decode("latin1").lower()
                can_gzip = (
                    want_gzip
                    and b"content-encoding" not in hmap
                    and not ctype.startswith("text/event-stream")
                    and any(ctype.startswith(p) for p in _COMPRESSIBLE_PREFIXES)
                )
                if not can_gzip:
                    passthrough = True
                    await send(message)
                    return
                start_msg = {**message, "headers": raw_headers}
                return

            if message["type"] == "http.response.body":
                if passthrough or start_msg is None:
                    await send(message)
                    return
                chunk = message.get("body", b"")
                if chunk:
                    body_chunks.append(chunk)
                if message.get("more_body", False):
                    return
                full_body = b"".join(body_chunks)
                raw_headers = start_msg["headers"]
                if len(full_body) >= self.minimum_size:
                    comp = gzip.compress(full_body, compresslevel=5)
                    if len(comp) < len(full_body):
                        raw_headers = [
                            (k, v) for k, v in raw_headers if k.lower() != b"content-length"
                        ]
                        raw_headers.append((b"content-encoding", b"gzip"))
                        raw_headers.append((b"content-length", str(len(comp)).encode("ascii")))
                        if not any(k.lower() == b"vary" for k, _ in raw_headers):
                            raw_headers.append((b"vary", b"Accept-Encoding"))
                        full_body = comp
                await send({**start_msg, "headers": raw_headers})
                await send({"type": "http.response.body", "body": full_body, "more_body": False})
                return

            await send(message)

        await self.app(scope, receive, _send)


app.add_middleware(_SseSafeGZipMiddleware)


class _PayloadTooLarge(BaseException):
    """Sentinel exception that cannot be swallowed by route-level `except Exception:`."""


def _contains_payload_too_large(exc: BaseException) -> bool:
    if isinstance(exc, _PayloadTooLarge):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_contains_payload_too_large(e) for e in exc.exceptions)
    return False


class _BodySizeLimitMiddleware:
    """ASGI middleware enforcing strict request body limits before handlers buffer RAM."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        max_bytes = _MAX_LARGE_BODY_BYTES if path in _LARGE_BODY_PATHS else _MAX_DEFAULT_BODY_BYTES
        headers = dict(scope.get("headers") or ())
        raw_cl = headers.get(b"content-length")
        if raw_cl:
            try:
                if int(raw_cl.decode("ascii")) > max_bytes:
                    resp = JSONResponse(
                        {"ok": False, "error": "payload_too_large"}, status_code=413
                    )
                    await resp(scope, receive, send)
                    return
            except ValueError:
                pass

        received_bytes = 0
        started = False
        too_large = False

        async def _limited_receive():
            nonlocal received_bytes, too_large
            msg = await receive()
            if msg["type"] == "http.request":
                received_bytes += len(msg.get("body", b""))
                if received_bytes > max_bytes:
                    too_large = True
                    raise _PayloadTooLarge()
            return msg

        async def _tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, _limited_receive, _tracking_send)
        except BaseException as exc:
            if not (too_large or _contains_payload_too_large(exc)):
                raise
            if not started:
                resp = JSONResponse({"ok": False, "error": "payload_too_large"}, status_code=413)
                await resp(scope, receive, send)


def _flash_sign(b64_payload: str) -> str:
    return hmac.new(
        CONFIG.session_secret.encode("utf-8"),
        b64_payload.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def _sign_flash_message(message: str) -> str:
    payload = json.dumps(
        {"m": (message or "")[:400], "exp": int(time.time()) + _FLASH_MAX_AGE_SEC},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"{b64}.{_flash_sign(b64)}"


def _verify_flash_message(cookie_val: str | None) -> str:
    if not cookie_val or "." not in cookie_val:
        return ""
    b64, sig = cookie_val.rsplit(".", 1)
    expected = _flash_sign(b64)
    if not hmac.compare_digest(sig, expected):
        return ""
    pad = "=" * ((4 - len(b64) % 4) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode((b64 + pad).encode("ascii")).decode("utf-8"))
        if int(data.get("exp") or 0) < int(time.time()):
            return ""
        return str(data.get("m") or "")
    except Exception:  # noqa: BLE001 — malformed cookie ignored
        return ""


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


@app.middleware("http")
async def auth_and_csrf_middleware(request: Request, call_next):
    path = request.url.path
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
        return JSONResponse({"ok": False, "error": "host_not_allowed"}, status_code=403)
    if request.method not in _SAFE_METHODS and not is_hook_path and _is_cross_origin(request):
        log.warning("cross_origin_request_blocked", path=path)
        return JSONResponse({"ok": False, "error": "cross_origin_blocked"}, status_code=403)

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
                return JSONResponse(
                    {
                        "error": {
                            "message": "Authentication required",
                            "type": "authentication_error",
                            "code": "unauthorized",
                        }
                    },
                    status_code=401,
                )
            if request.method == "GET":
                nxt = quote(str(request.url.path))
                return RedirectResponse(url=f"/login?next={nxt}", status_code=303)
            return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)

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
                return resp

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
                return JSONResponse({"ok": False, "error": "csrf_failed"}, status_code=403)

    is_resume_path = path.startswith("/tasks/") and path.endswith("/resume")
    is_notif_test = path.startswith("/notifications/") and path.endswith("/test")
    if path == "/login" and request.method == "POST":
        login_key = f"login:{request.client.host if request.client else 'unknown'}"
        if not _login_rate_limiter.allow(login_key):
            return JSONResponse(
                {"ok": False, "error": "rate_limited"},
                status_code=429,
                headers={"Retry-After": "60"},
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
            return JSONResponse(
                {"ok": False, "error": "rate_limited"},
                status_code=429,
                headers={"Retry-After": "60"},
            )

    tenant_claims = getattr(request.state, "agent_token_claims", None)
    user_obj = getattr(request.state, "user", None)
    resolved_tenant = (
        tenant_claims.tenant_id
        if tenant_claims is not None
        else (getattr(user_obj, "tenant_id", None) or "default")
    )
    request.state.tenant_id = resolved_tenant
    tenant_tok = CURRENT_TENANT_ID.set(resolved_tenant)
    try:
        response = await call_next(request)
    finally:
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


def _safe_next(url: str) -> str:
    url = (url or "").strip()
    if (
        not url.startswith("/")
        or url.startswith("//")
        or "\\" in url
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url)
    ):
        return "/"
    return url


def _is_secure_request(request: Request) -> bool:
    return (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )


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
