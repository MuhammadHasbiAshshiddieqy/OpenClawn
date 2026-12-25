"""OAuth2/OIDC login (TODO.md § Prioritas 5) — mode auth TAMBAHAN di samping
shared-secret (`security/auth.py`), bukan penggantinya. Operator pilih SATU
provider generik yang kompatibel Google/Microsoft/Okta/dsb via discovery
document standar (`{issuer}/.well-known/openid-configuration`) — bukan
integrasi vendor-spesifik.

Alur (Authorization Code + state/nonce, tanpa PKCE — client_secret confidential
client sudah cukup untuk server-side self-host, PKCE penting untuk public client
seperti SPA/mobile yang tak bisa simpan secret):
1. `build_authorize_url()` — redirect user ke provider dengan `state` (anti-CSRF)
   dan `nonce` (anti-replay ID token) acak, disimpan di cookie sementara.
2. Provider redirect balik ke `/auth/callback?code=...&state=...`.
3. `exchange_code()` — tukar `code` → `id_token`+`access_token` (network, POST
   ke token_endpoint).
4. `verify_id_token()` — verifikasi signature (JWKS provider) + klaim standar
   (iss/aud/exp/nonce) sebelum dipercaya. Gagal di titik manapun → login ditolak,
   BUKAN fail-open (beda dari auth_token kosong yang sengaja fail-open).

Setelah verifikasi sukses, sesi yang diterbitkan SAMA PERSIS dengan shared-secret
(`create_session_token`, cookie `openclawn_session`) — OIDC hanya mengganti CARA
membuktikan identitas di titik login, bukan mekanisme sesi setelahnya. Tetap
single-user secara internal (§7): OIDC memverifikasi SIAPA yang login, bukan
membuka multi-akun/RBAC (itu Prioritas 5 sub-item terpisah).

Discovery document & JWKS provider di-cache in-process (TTL) — dipanggil di
JALUR LOGIN (jarang dibanding tiap request), bukan di middleware tiap request.
"""

import base64
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass

import httpx
from joserfc import jwt
from joserfc.jwk import KeySet

DISCOVERY_CACHE_TTL_SEC = 3600
_discovery_cache: dict[str, tuple[float, dict]] = {}
_jwks_cache: dict[str, tuple[float, KeySet]] = {}


class OIDCError(Exception):
    """Kegagalan di jalur OIDC (discovery/exchange/verifikasi) — pesan jelas
    untuk log operator, BUKAN fail-open. Login ditolak, bukan diloloskan."""


@dataclass(frozen=True)
class OIDCClaims:
    """Klaim ID token yang relevan setelah verifikasi berhasil."""

    subject: str
    email: str | None
    name: str | None
    # Audit 2026-09-25 (#12): allowlist email hanya bermakna bila provider
    # menjamin email itu milik pemegang akun.
    email_verified: bool = False


def generate_state() -> str:
    """Token anti-CSRF untuk alur redirect — dibandingkan saat callback."""
    return secrets.token_urlsafe(32)


def generate_nonce() -> str:
    """Token anti-replay untuk ID token — provider menyertakannya balik di klaim `nonce`."""
    return secrets.token_urlsafe(32)


def generate_code_verifier() -> str:
    """PKCE code_verifier (RFC 7636) — 43+ char URL-safe random string."""
    return secrets.token_urlsafe(48)


def code_challenge_s256(verifier: str) -> str:
    """PKCE S256 code_challenge derived from code_verifier."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


async def _get_discovery(issuer: str) -> dict:
    """Ambil `.well-known/openid-configuration`, cache in-process (TTL 1 jam).

    Dipanggil di jalur login (redirect awal + callback) — jarang dibanding
    request biasa, tapi tetap di-cache agar tak network-call tiap login.
    """
    now = time.monotonic()
    cached = _discovery_cache.get(issuer)
    if cached and now - cached[0] < DISCOVERY_CACHE_TTL_SEC:
        return cached[1]
    url = issuer.rstrip("/") + "/.well-known/openid-configuration"
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            doc = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise OIDCError(f"gagal ambil discovery document dari {url}: {e}") from e
    if not isinstance(doc, dict):
        raise OIDCError(f"discovery document dari {url} bukan JSON object")
    _discovery_cache[issuer] = (now, doc)
    return doc


async def _get_jwks(jwks_uri: str, *, force_refresh: bool = False) -> KeySet:
    """Ambil JWKS provider (public key untuk verifikasi signature ID token), cache TTL 1 jam."""
    now = time.monotonic()
    cached = _jwks_cache.get(jwks_uri)
    if not force_refresh and cached and now - cached[0] < DISCOVERY_CACHE_TTL_SEC:
        return cached[1]
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(jwks_uri)
            resp.raise_for_status()
            jwks_dict = resp.json()
        keyset = KeySet.import_key_set(jwks_dict)
    except Exception as e:  # noqa: BLE001 — invalid JSON/JWKS must fail closed as OIDCError
        raise OIDCError(f"gagal ambil/parse JWKS dari {jwks_uri}: {e}") from e
    _jwks_cache[jwks_uri] = (now, keyset)
    return keyset


async def build_authorize_url(
    issuer: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    nonce: str,
    *,
    code_challenge: str | None = None,
) -> str:
    """Bangun URL redirect ke provider (authorization_endpoint dari discovery doc)."""
    doc = await _get_discovery(issuer)
    endpoint = doc.get("authorization_endpoint")
    if not endpoint:
        raise OIDCError(f"discovery document {issuer} tak punya authorization_endpoint")
    q = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
    }
    if code_challenge:
        q["code_challenge"] = code_challenge
        q["code_challenge_method"] = "S256"
    params = httpx.QueryParams(q)
    return f"{endpoint}?{params}"


async def exchange_code(
    issuer: str,
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    code: str,
    *,
    code_verifier: str | None = None,
) -> str:
    """Tukar authorization code → id_token mentah (belum diverifikasi) via token_endpoint."""
    doc = await _get_discovery(issuer)
    endpoint = doc.get("token_endpoint")
    if not endpoint:
        raise OIDCError(f"discovery document {issuer} tak punya token_endpoint")
    form_data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    }
    if code_verifier:
        form_data["code_verifier"] = code_verifier
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(endpoint, data=form_data)
            resp.raise_for_status()
            token_response = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise OIDCError(f"gagal tukar authorization code: {e}") from e
    if not isinstance(token_response, dict):
        raise OIDCError("response token_endpoint bukan JSON object")
    id_token = token_response.get("id_token")
    if not id_token or not isinstance(id_token, str):
        raise OIDCError("response token_endpoint tak menyertakan id_token")
    return id_token


async def verify_id_token(
    issuer: str, client_id: str, id_token: str, expected_nonce: str
) -> OIDCClaims:
    """Verifikasi signature (JWKS provider) + klaim standar (iss/aud/azp/exp/nbf/nonce)."""
    if not expected_nonce:
        raise OIDCError("expected_nonce kosong — verifikasi ditolak")
    doc = await _get_discovery(issuer)
    jwks_uri = doc.get("jwks_uri")
    if not jwks_uri:
        raise OIDCError(f"discovery document {issuer} tak punya jwks_uri")
    was_cached = jwks_uri in _jwks_cache
    keyset = await _get_jwks(jwks_uri)

    try:
        token = jwt.decode(id_token, keyset, algorithms=["RS256", "ES256"])
    except Exception as e:  # noqa: BLE001 — retry once on cache miss/key rotation
        if was_cached:
            keyset = await _get_jwks(jwks_uri, force_refresh=True)
            try:
                token = jwt.decode(id_token, keyset, algorithms=["RS256", "ES256"])
            except Exception as e2:  # noqa: BLE001
                raise OIDCError(f"verifikasi signature ID token gagal: {e2}") from e2
        else:
            raise OIDCError(f"verifikasi signature ID token gagal: {e}") from e

    claims = token.claims
    iss = claims.get("iss")
    if not isinstance(iss, str) or iss.rstrip("/") != issuer.rstrip("/"):
        raise OIDCError("klaim 'iss' tak cocok dengan issuer terkonfigurasi")
    aud = claims.get("aud")
    aud_list = aud if isinstance(aud, list) else [aud]
    if client_id not in aud_list:
        raise OIDCError("klaim 'aud' tak menyertakan client_id kita")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != client_id:
        raise OIDCError("klaim 'azp' wajib cocok client_id saat aud lebih dari satu")
    now = time.time()
    exp = claims.get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)) or now > exp:
        raise OIDCError("ID token kedaluwarsa")
    nbf = claims.get("nbf")
    if nbf is not None and (
        isinstance(nbf, bool) or not isinstance(nbf, (int, float)) or now + 60 < nbf
    ):
        raise OIDCError("ID token belum aktif (nbf)")
    raw_nonce = claims.get("nonce")
    if not isinstance(raw_nonce, str) or not hmac.compare_digest(raw_nonce, expected_nonce):
        raise OIDCError("klaim 'nonce' tak cocok — kemungkinan replay attack")

    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise OIDCError("ID token tak punya klaim 'sub'")
    verified = claims.get("email_verified")
    return OIDCClaims(
        subject=subject,
        email=claims.get("email"),
        name=claims.get("name"),
        email_verified=verified is True or str(verified).lower() == "true",
    )


def is_login_allowed(
    claims: OIDCClaims, allowed_emails: tuple, allowed_domains: tuple
) -> tuple[bool, str]:
    """Apakah akun OIDC ini boleh masuk ke deployment ini."""
    if not allowed_emails and not allowed_domains:
        return True, ""
    email = (claims.email or "").strip().lower()
    if not email or not claims.email_verified:
        return False, "email tidak ada atau belum terverifikasi oleh provider"
    if email in allowed_emails:
        return True, ""
    if "@" in email and email.rsplit("@", 1)[-1] in allowed_domains:
        return True, ""
    return False, "email di luar allowlist"
