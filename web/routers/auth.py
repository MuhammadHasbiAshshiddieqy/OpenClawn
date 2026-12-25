"""Auth & OIDC routes: /login, /login/oidc, /auth/callback, /logout."""

import hmac
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from infra.i18n import translator
from infra.logging import log
from infra.settings import SettingsStore
from infra.users import SHARED_SECRET_SUBJECT, UserStore
from security.auth import SESSION_COOKIE, verify_login_token
from security.oidc import (
    OIDCError,
    build_authorize_url,
    code_challenge_s256,
    exchange_code,
    generate_code_verifier,
    generate_nonce,
    generate_state,
    is_login_allowed,
    verify_id_token,
)
from web.runtime import get_main

router = APIRouter()

_OIDC_STATE_COOKIE = "openclawn_oidc_state"
_OIDC_NONCE_COOKIE = "openclawn_oidc_nonce"
_OIDC_VERIFIER_COOKIE = "openclawn_oidc_verifier"
_OIDC_FLOW_MAX_AGE_SEC = 600


def _clear_oidc_cookies(resp: RedirectResponse) -> RedirectResponse:
    resp.delete_cookie(_OIDC_STATE_COOKIE)
    resp.delete_cookie(_OIDC_NONCE_COOKIE)
    resp.delete_cookie(_OIDC_VERIFIER_COOKIE)
    return resp


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str = "/", error: bool = False):
    m = get_main()
    if not m.CONFIG.auth_active:
        return RedirectResponse(url="/", status_code=303)
    locale = await SettingsStore(m.db).get_ui_locale()
    return m.templates.TemplateResponse(
        request,
        "login.html",
        {
            "t": translator(locale),
            "next": m._safe_next(next),
            "error": error,
            "shared_secret_enabled": bool(m.CONFIG.auth_token),
            "oidc_enabled": m._oidc_configured(),
            "asset_v": m._build_css_bundle()[0].strip('"'),
        },
    )


@router.post("/login")
async def login_submit(request: Request):
    m = get_main()
    form = await request.form()
    raw_token = form.get("token")
    token = raw_token.strip() if isinstance(raw_token, str) else ""
    raw_next = form.get("next")
    next_url = m._safe_next(raw_next if isinstance(raw_next, str) else "/")

    if not m.CONFIG.auth_token or not verify_login_token(token, m.CONFIG.auth_token):
        log.warning("login_failed", ip=request.client.host if request.client else "unknown")
        return RedirectResponse(url=f"/login?error=true&next={quote(next_url)}", status_code=303)

    log.info("login_ok", ip=request.client.host if request.client else "unknown")
    user = await UserStore(m.db).upsert_on_login(SHARED_SECRET_SUBJECT)
    resp = RedirectResponse(url=next_url, status_code=303)
    m._issue_session_cookies(request, resp, user_id=user.id)
    return resp


@router.get("/login/oidc")
async def login_oidc_start(request: Request, next: str = "/"):
    """Mulai alur OIDC: redirect ke authorization_endpoint provider dengan state/nonce baru."""
    m = get_main()
    if not m._oidc_configured():
        return RedirectResponse(url="/login", status_code=303)
    next = m._safe_next(next)

    state = generate_state()
    nonce = generate_nonce()
    code_verifier = generate_code_verifier()
    redirect_uri = f"{m.CONFIG.oidc_redirect_base.rstrip('/')}/auth/callback"
    try:
        authorize_url = await build_authorize_url(
            m.CONFIG.oidc_issuer,
            m.CONFIG.oidc_client_id,
            redirect_uri,
            state,
            nonce,
            code_challenge=code_challenge_s256(code_verifier),
        )
    except OIDCError as e:
        log.error("oidc_authorize_url_failed", error=str(e))
        return RedirectResponse(url="/login?error=true", status_code=303)

    resp = RedirectResponse(url=authorize_url, status_code=303)
    secure = m._is_secure_request(request)
    resp.set_cookie(
        _OIDC_STATE_COOKIE,
        f"{state}:{next}",
        max_age=_OIDC_FLOW_MAX_AGE_SEC,
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    resp.set_cookie(
        _OIDC_NONCE_COOKIE,
        nonce,
        max_age=_OIDC_FLOW_MAX_AGE_SEC,
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    resp.set_cookie(
        _OIDC_VERIFIER_COOKIE,
        code_verifier,
        max_age=_OIDC_FLOW_MAX_AGE_SEC,
        httponly=True,
        samesite="lax",
        secure=secure,
    )
    return resp


@router.get("/auth/callback")
async def oidc_callback(request: Request, code: str = "", state: str = ""):
    """Kembalian dari provider OIDC: tukar code → id_token, verifikasi, buat sesi."""
    m = get_main()
    if not m._oidc_configured():
        return RedirectResponse(url="/login", status_code=303)

    cookie_state_raw = request.cookies.get(_OIDC_STATE_COOKIE, "")
    cookie_nonce = request.cookies.get(_OIDC_NONCE_COOKIE, "")
    cookie_verifier = request.cookies.get(_OIDC_VERIFIER_COOKIE, "") or None
    cookie_state, _, next_url = cookie_state_raw.partition(":")
    next_url = m._safe_next(next_url or "/")

    if (
        not code
        or not state
        or not cookie_state
        or not cookie_nonce
        or not hmac.compare_digest(state, cookie_state)
    ):
        log.warning("oidc_state_mismatch", ip=request.client.host if request.client else "unknown")
        return _clear_oidc_cookies(RedirectResponse(url="/login?error=true", status_code=303))

    redirect_uri = f"{m.CONFIG.oidc_redirect_base.rstrip('/')}/auth/callback"
    try:
        id_token = await exchange_code(
            m.CONFIG.oidc_issuer,
            m.CONFIG.oidc_client_id,
            m.CONFIG.oidc_client_secret,
            redirect_uri,
            code,
            code_verifier=cookie_verifier,
        )
        claims = await verify_id_token(
            m.CONFIG.oidc_issuer, m.CONFIG.oidc_client_id, id_token, expected_nonce=cookie_nonce
        )
    except OIDCError as e:
        log.warning("oidc_login_failed", error=str(e))
        return _clear_oidc_cookies(RedirectResponse(url="/login?error=true", status_code=303))

    allowed, why = is_login_allowed(
        claims, m.CONFIG.oidc_allowed_emails, m.CONFIG.oidc_allowed_domains
    )
    if not allowed:
        log.warning("oidc_login_denied", subject=claims.subject, email=claims.email, reason=why)
        return _clear_oidc_cookies(RedirectResponse(url="/login?error=true", status_code=303))

    existing = await UserStore(m.db).get_by_subject_any_tenant(claims.subject)
    if existing is not None:
        user = await UserStore(m.db, tenant_id=existing.tenant_id).upsert_on_login(
            claims.subject, email=claims.email, name=claims.name
        )
    else:
        allow_signup = bool(
            m.CONFIG.oidc_allowed_emails
            or m.CONFIG.oidc_allowed_domains
            or m.CONFIG.oidc_open_signup
        )
        user = await UserStore(m.db).upsert_on_login_if_allowed(
            claims.subject,
            email=claims.email,
            name=claims.name,
            allow_new_after_first=allow_signup,
        )
        if user is None:
            log.warning("oidc_signup_closed", subject=claims.subject, email=claims.email)
            return _clear_oidc_cookies(RedirectResponse(url="/login?error=true", status_code=303))

    log.info("oidc_login_ok", subject=claims.subject, email=claims.email)
    resp = RedirectResponse(url=next_url, status_code=303)
    m._issue_session_cookies(request, resp, user_id=user.id)
    return _clear_oidc_cookies(resp)


@router.post("/logout")
async def logout():
    m = get_main()
    resp = RedirectResponse(url="/login", status_code=303)
    resp.delete_cookie(SESSION_COOKIE)
    resp.delete_cookie(m.CSRF_COOKIE)
    return resp
