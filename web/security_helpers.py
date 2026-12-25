"""Security, middleware, CSS bundle, and signed flash helpers extracted from `web/main.py`."""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_LARGE_BODY_PATHS = frozenset({"/chat/stream", "/v1/chat/completions"})
_MAX_LARGE_BODY_BYTES = 20 * 1024 * 1024
_MAX_DEFAULT_BODY_BYTES = 2 * 1024 * 1024
_FLASH_MAX_AGE_SEC = 30
_COMPRESSIBLE_PREFIXES = ("text/", "application/json", "application/javascript", "image/svg+xml")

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
_CSS_BUNDLE_CACHE: dict[Path, tuple[tuple[tuple[int, int], ...], str, bytes, bytes]] = {}


def request_host(request: Request) -> str:
    raw = (request.headers.get("host") or "").strip().lower()
    if raw.startswith("["):
        return raw[1 : raw.find("]")] if "]" in raw else raw
    return raw.split(":", 1)[0]


def is_cross_origin(request: Request) -> bool:
    site = request.headers.get("sec-fetch-site")
    if site in ("cross-site", "same-site"):
        return True
    origin = request.headers.get("origin")
    if origin is None:
        return False
    if origin == "null":
        return True
    return urlparse(origin).netloc.lower() != (request.headers.get("host") or "").lower()


def safe_next(url: str) -> str:
    url = (url or "").strip()
    if (
        not url.startswith("/")
        or url.startswith("//")
        or "\\" in url
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url)
    ):
        return "/"
    return url


def is_secure_request(request: Request) -> bool:
    return (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )


def build_css_bundle(css_dir: Path | None = None) -> tuple[str, bytes, bytes]:
    target_dir = (css_dir or Path("web/static/css")).resolve()
    paths = [target_dir / name for name in _CSS_BUNDLE_FILES]
    sig = tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in paths)
    cached = _CSS_BUNDLE_CACHE.get(target_dir)
    if cached is not None and cached[0] == sig:
        return cached[1], cached[2], cached[3]
    data = b"\n".join(p.read_bytes() for p in paths)
    gz_data = gzip.compress(data, compresslevel=6)
    etag = '"' + hashlib.sha256(data).hexdigest()[:16] + '"'
    _CSS_BUNDLE_CACHE[target_dir] = (sig, etag, data, gz_data)
    return etag, data, gz_data


def _flash_sign(b64_payload: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        b64_payload.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def sign_flash_message(message: str, secret: str) -> str:
    payload = json.dumps(
        {"m": (message or "")[:400], "exp": int(time.time()) + _FLASH_MAX_AGE_SEC},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    return f"{b64}.{_flash_sign(b64, secret)}"


def verify_flash_message(cookie_val: str | None, secret: str) -> str:
    if not cookie_val or "." not in cookie_val:
        return ""
    b64, sig = cookie_val.rsplit(".", 1)
    expected = _flash_sign(b64, secret)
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


class SseSafeGZipMiddleware:
    """Pure ASGI GZip + static Cache-Control middleware (never buffers SSE streams)."""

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


class PayloadTooLarge(BaseException):
    """Sentinel exception that cannot be swallowed by route-level `except Exception:`."""


def contains_payload_too_large(exc: BaseException) -> bool:
    if isinstance(exc, PayloadTooLarge):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(contains_payload_too_large(e) for e in exc.exceptions)
    return False


class BodySizeLimitMiddleware:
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
        from infra.logging import sanitize_request_id

        raw_rid = headers.get(b"x-request-id")
        req_id = sanitize_request_id(raw_rid.decode("latin1") if raw_rid else None)
        raw_cl = headers.get(b"content-length")
        if raw_cl:
            try:
                if int(raw_cl.decode("ascii")) > max_bytes:
                    resp = JSONResponse(
                        {"ok": False, "error": "payload_too_large"},
                        status_code=413,
                        headers={"X-Request-ID": req_id},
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
                    raise PayloadTooLarge()
            return msg

        async def _tracking_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, _limited_receive, _tracking_send)
        except BaseException as exc:
            if not (too_large or contains_payload_too_large(exc)):
                raise
            if not started:
                resp = JSONResponse(
                    {"ok": False, "error": "payload_too_large"},
                    status_code=413,
                    headers={"X-Request-ID": req_id},
                )
                await resp(scope, receive, send)
