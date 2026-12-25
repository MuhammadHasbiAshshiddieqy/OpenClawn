"""Test end-to-end untuk RBAC (TODO.md § Prioritas 5, revisi eksplisit CLAUDE.md
§7) — role akses admin/member/viewer menggerbangi endpoint config sistem
(/settings, /skills/import, /mcp/*, /router, /autopilots/delete, /admin/users).

Shared-secret login SELALU bootstrap admin (satu-satunya user shared-secret).
OIDC: user pertama per tenant → admin; berikutnya → member (default).
"""

import os
import time
import warnings
from unittest.mock import MagicMock, patch

import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey

warnings.filterwarnings("ignore", category=DeprecationWarning)

ISSUER = "https://accounts.example.com"
CLIENT_ID = "test-client-id"
_TEST_KEY = RSAKey.generate_key(2048, private=True)


@pytest.fixture(autouse=True)
def _clear_oidc_caches():
    """`security/oidc.py` men-cache discovery/JWKS in-process per issuer (TTL 1
    jam) — test file lain (test_oidc.py, test_oidc_web.py) memakai ISSUER yang
    SAMA tapi RSA key BERBEDA. Tanpa dibersihkan, JWKS milik file lain yang
    jalan lebih dulu dalam sesi pytest yang sama bisa ter-cache dan membuat
    verifikasi signature di sini gagal (bad_signature) — bug isolasi test yang
    nyata ditemukan saat full-suite run (lolos saat file ini dijalankan sendiri)."""
    from security.oidc import _discovery_cache, _jwks_cache

    _discovery_cache.clear()
    _jwks_cache.clear()
    yield
    _discovery_cache.clear()
    _jwks_cache.clear()


def _make_client_auth(tmp_path, monkeypatch, auth_token: str = "test-secret-token"):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("OPENCLAWN_DB", str(db_file))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("OPENCLAWN_AUTH_TOKEN", auth_token)
    monkeypatch.delenv("OPENCLAWN_OIDC_ISSUER", raising=False)

    import importlib

    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)

    from fastapi.testclient import TestClient

    return TestClient(web_main.app)


def _make_client_oidc(tmp_path, monkeypatch, allowlist: bool = True):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("OPENCLAWN_DB", str(db_file))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("OPENCLAWN_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("OPENCLAWN_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("OPENCLAWN_OIDC_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("OPENCLAWN_OIDC_CLIENT_SECRET", "test-client-secret")
    monkeypatch.setenv("OPENCLAWN_OIDC_REDIRECT_BASE", "https://myapp.example.com")
    monkeypatch.setenv("OPENCLAWN_SESSION_SECRET", "test-session-secret")
    # Keputusan 2026-09-26: tanpa allowlist, pendaftaran OIDC baru ditutup. Test
    # multi-user memakai allowlist domain (email token test: <sub>@example.com).
    if allowlist and not os.environ.get("OPENCLAWN_OIDC_ALLOWED_DOMAINS"):
        monkeypatch.setenv("OPENCLAWN_OIDC_ALLOWED_DOMAINS", "example.com")
    elif not allowlist:
        monkeypatch.delenv("OPENCLAWN_OIDC_ALLOWED_DOMAINS", raising=False)

    import importlib

    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)

    from fastapi.testclient import TestClient

    return TestClient(web_main.app)


@pytest.fixture
def client_shared_secret(tmp_path, monkeypatch):
    with _make_client_auth(tmp_path, monkeypatch) as c:
        yield c


@pytest.fixture
def client_oidc(tmp_path, monkeypatch):
    with _make_client_oidc(tmp_path, monkeypatch) as c:
        yield c


def _login_shared_secret(client, token="test-secret-token"):
    return client.post("/login", data={"token": token, "next": "/"}, follow_redirects=False)


def _make_discovery_doc():
    return {
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "jwks_uri": f"{ISSUER}/jwks",
    }


def _make_jwks_dict():
    public_key = RSAKey.import_key(_TEST_KEY.as_dict(private=False))
    return {"keys": [public_key.as_dict(kid="test-key-1")]}


def _make_id_token(subject: str, nonce: str) -> str:
    header = {"alg": "RS256", "kid": "test-key-1"}
    claims = {
        "iss": ISSUER,
        "aud": CLIENT_ID,
        "sub": subject,
        "email": f"{subject}@example.com",
        "email_verified": True,
        "name": subject,
        "exp": int(time.time()) + 3600,
        "nonce": nonce,
    }
    signing_key = RSAKey.import_key(
        _TEST_KEY.as_dict(private=True), parameters={"kid": "test-key-1"}
    )
    return jwt.encode(header, claims, signing_key)


class _FakeResponse:
    def __init__(self, json_data):
        self._json = json_data

    def json(self):
        return self._json

    def raise_for_status(self):
        return None


def _fake_async_client(get_map, post_map=None):
    client_obj = MagicMock()

    async def _get(url, **kwargs):
        for suffix, data in get_map.items():
            if url.endswith(suffix):
                return _FakeResponse(data)
        raise AssertionError(f"unexpected GET {url}")

    async def _post(url, **kwargs):
        for suffix, data in (post_map or {}).items():
            if url.endswith(suffix):
                return _FakeResponse(data)
        raise AssertionError(f"unexpected POST {url}")

    client_obj.get = _get
    client_obj.post = _post
    ctx = MagicMock()

    async def _aenter(_self):
        return client_obj

    async def _aexit(_self, *args):
        return None

    ctx.__aenter__ = _aenter
    ctx.__aexit__ = _aexit
    return MagicMock(return_value=ctx)


def _login_via_oidc(client, subject: str):
    """Jalankan alur OIDC penuh (mocked network) untuk satu subject, return client
    yang sudah login (cookie tersimpan otomatis oleh TestClient)."""
    fake_client_cls = _fake_async_client(
        {".well-known/openid-configuration": _make_discovery_doc()}
    )
    with patch("security.oidc.httpx.AsyncClient", fake_client_cls):
        start_resp = client.get("/login/oidc", follow_redirects=False)
    state = start_resp.cookies["openclawn_oidc_state"].strip('"').split(":", 1)[0]
    nonce = start_resp.cookies["openclawn_oidc_nonce"].strip('"')

    id_token = _make_id_token(subject, nonce)
    fake_client_cls = _fake_async_client(
        {".well-known/openid-configuration": _make_discovery_doc(), "jwks": _make_jwks_dict()},
        post_map={"token": {"id_token": id_token, "access_token": "at-1"}},
    )
    with patch("security.oidc.httpx.AsyncClient", fake_client_cls):
        return client.get(f"/auth/callback?code=abc&state={state}", follow_redirects=False)


# ── Shared-secret login → bootstrap admin ────────────────────────────────────


def test_shared_secret_login_grants_admin_access_to_settings(client_shared_secret):
    _login_shared_secret(client_shared_secret)
    resp = client_shared_secret.get("/settings")
    assert resp.status_code == 200


def test_shared_secret_login_can_post_settings(client_shared_secret):
    _login_shared_secret(client_shared_secret)
    csrf = client_shared_secret.cookies.get("openclawn_csrf")
    resp = client_shared_secret.post(
        "/settings",
        data={
            "csrf_token": csrf,
            "model_choice": "auto",
            "compaction_mode": "off",
            "ui_locale": "en",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303  # bukan 403 — admin diizinkan


def test_shared_secret_login_can_access_admin_users_page(client_shared_secret):
    _login_shared_secret(client_shared_secret)
    resp = client_shared_secret.get("/admin/users")
    assert resp.status_code == 200


# ── OIDC: user pertama admin, kedua member (di-gate) ─────────────────────────


def test_oidc_first_user_is_admin_can_post_settings(client_oidc):
    _login_via_oidc(client_oidc, "user-alice")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        "/settings",
        data={
            "csrf_token": csrf,
            "model_choice": "auto",
            "compaction_mode": "off",
            "ui_locale": "en",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303


async def _bootstrap_first_user_directly():
    """Buat user OIDC PERTAMA langsung via UserStore (bukan lewat HTTP) —
    menghindari spin up TestClient/app kedua yang bentrok dengan lifespan
    AutopilotScheduler (event loop berbeda). Cukup untuk memastikan user
    BERIKUTNYA yang login via HTTP tidak dapat bootstrap admin lagi."""
    from infra.database import DatabaseManager
    from infra.config import CONFIG
    from infra.users import UserStore

    db = DatabaseManager(CONFIG)
    await db.run_migration("migrations/001_initial.sql")
    await UserStore(db).upsert_on_login("user-alice-bootstrap")
    await db.close()


def test_oidc_second_user_is_member_forbidden_from_settings(client_oidc):
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())

    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        "/settings",
        data={
            "csrf_token": csrf,
            "model_choice": "auto",
            "compaction_mode": "off",
            "ui_locale": "en",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 403


def test_oidc_second_user_member_can_still_use_chat(client_oidc):
    """RBAC hanya menggerbangi admin-config endpoint — member tetap bisa chat/lihat skills."""
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get("/skills")
    assert resp.status_code == 200


def test_oidc_second_user_member_forbidden_from_admin_users_page(client_oidc):
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get("/admin/users")
    assert resp.status_code == 403


# ── Audit produksi 2026-07-29: 5 endpoint system-config yang sebelumnya tak
# digate sama sekali — role apa pun yang login bisa geser offset router,
# expose skill privat lintas-role, atau buat/toggle autopilot orang lain. ──


def test_member_forbidden_from_calibration_apply(client_oidc):
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        "/calibration/apply",
        data={"csrf_token": csrf, "delta": "1", "reason": "uji"},
        follow_redirects=False,
    )
    assert resp.status_code == 403


def test_member_forbidden_from_calibration_revert(client_oidc):
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        "/calibration/revert", data={"csrf_token": csrf}, follow_redirects=False
    )
    assert resp.status_code == 403


def test_member_forbidden_from_audit_verify(client_oidc):
    """§ Prioritas 9.1: verifikasi rantai audit mengungkap ada/tidaknya
    manipulasi riwayat — informasi sensitif, admin-only."""
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get("/audit/verify")
    assert resp.status_code == 403


def test_member_forbidden_from_audit_anchor(client_oidc):
    """§ Prioritas 9.1 follow-up: menulis anchor adalah config sistem sensitif
    (mengubah file di luar database), admin-only."""
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post("/audit/anchor", data={"csrf_token": csrf}, follow_redirects=False)
    assert resp.status_code == 403


def test_member_forbidden_from_skills_set_visibility(client_oidc):
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        "/skills/set-visibility",
        data={"csrf_token": csrf, "skill_id": "1", "visibility": "shared"},
        follow_redirects=False,
    )
    assert resp.status_code == 403


def test_member_forbidden_from_autopilots_create(client_oidc):
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        "/autopilots",
        data={
            "csrf_token": csrf,
            "name": "x",
            "role": "pm",
            "prompt": "y",
            "every": "1",
            "unit": "hour",
        },
        follow_redirects=False,
    )
    assert resp.status_code == 403


def test_member_forbidden_from_autopilots_toggle(client_oidc):
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        "/autopilots/toggle",
        data={"csrf_token": csrf, "autopilot_id": "1", "enabled": "1"},
        follow_redirects=False,
    )
    assert resp.status_code == 403


# ── Role change via /admin/users/set-role ────────────────────────────────────


def test_admin_can_promote_member_to_admin(client_oidc):
    import asyncio
    from infra.database import DatabaseManager
    from infra.config import CONFIG
    from infra.users import UserStore

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")

    # Verifikasi langsung via DB bahwa bob memang 'member' sebelum di-promote.
    async def _check_and_promote():
        db = DatabaseManager(CONFIG)
        store = UserStore(db)
        bob = await store.get_by_subject("user-bob")
        assert bob.access_role == "member"
        await store.set_access_role(bob.id, "admin")
        await db.close()

    asyncio.run(_check_and_promote())

    # bob sekarang admin — sesi lama sudah punya user_id di cookie, request baru
    # harus refleksikan role baru (dimuat ulang dari DB tiap request, bukan cache).
    resp = client_oidc.get("/settings")
    assert resp.status_code == 200


# ── Auth nonaktif: RBAC tak berlaku (perilaku lama tak berubah) ──────────────


def test_no_auth_settings_accessible_without_rbac(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("OPENCLAWN_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("OPENCLAWN_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("OPENCLAWN_OIDC_ISSUER", raising=False)

    import importlib

    import infra.config as config_mod

    importlib.reload(config_mod)
    import web.main as web_main

    importlib.reload(web_main)

    from fastapi.testclient import TestClient

    with TestClient(web_main.app) as client:
        resp = client.get("/settings")
        assert resp.status_code == 200  # RBAC tak menghalangi saat auth nonaktif


# ── Audit produksi 2026-07-29: chat_sessions & approval sebelumnya tak punya
# isolasi per-user (hanya per-tenant) — user manapun yang login bisa baca/hapus
# chat user lain, atau lihat/putuskan approval milik user lain. ──────────────


async def _bootstrap_admin_and_get_id() -> int:
    """Sama pola _bootstrap_first_user_directly, tapi mengembalikan id user
    admin yang dibuat (dipakai untuk seed data owner_user_id di test ownership)."""
    from infra.database import DatabaseManager
    from infra.config import CONFIG
    from infra.users import UserStore

    db = DatabaseManager(CONFIG)
    await db.run_migration("migrations/001_initial.sql")
    user = await UserStore(db).upsert_on_login("user-alice-admin")
    await db.close()
    return user.id


def test_member_cannot_see_other_users_chat_session_in_list(client_oidc):
    """GET /chat-sessions HANYA menampilkan sesi milik user ini (+ tanpa owner)."""
    import asyncio
    from infra.chat_sessions import ChatSessionStore

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    asyncio.run(
        ChatSessionStore(web_main.db).ensure_created(
            "s-alice-private", "pm", owner_user_id=str(alice_id)
        )
    )

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get("/chat-sessions")
    session_ids = [s["session_id"] for s in resp.json()["sessions"]]
    assert "s-alice-private" not in session_ids


def test_member_forbidden_from_reading_other_users_chat_turns(client_oidc):
    import asyncio
    from infra.chat_sessions import ChatSessionStore

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    asyncio.run(
        ChatSessionStore(web_main.db).ensure_created(
            "s-alice-private", "pm", owner_user_id=str(alice_id)
        )
    )

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get("/chat-sessions/s-alice-private/turns")
    assert resp.status_code == 403


def test_member_forbidden_from_deleting_other_users_chat_session(client_oidc):
    import asyncio
    from infra.chat_sessions import ChatSessionStore

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    asyncio.run(
        ChatSessionStore(web_main.db).ensure_created(
            "s-alice-private", "pm", owner_user_id=str(alice_id)
        )
    )

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.delete("/chat-sessions/s-alice-private")
    assert resp.status_code == 403
    # Sesi tetap ada — tak terhapus oleh percobaan yang ditolak.
    row = asyncio.run(
        web_main.db.fetchone(
            "SELECT deleted_at FROM chat_sessions WHERE session_id='s-alice-private'"
        )
    )
    assert row["deleted_at"] is None


def test_member_can_still_access_own_chat_session(client_oidc):
    """Isolasi per-user tak berarti user tak bisa akses sesi MILIKNYA SENDIRI.

    Seed langsung via ChatSessionStore (bukan lewat /chat/stream sungguhan) —
    CLAUDE.md §5 test tak boleh memanggil LLM sungguhan; endpoint itu akan
    coba hubungi Ollama/Claude/Gemini asli lewat TestClient tanpa mock."""
    import asyncio
    from infra.chat_sessions import ChatSessionStore
    from infra.users import UserStore

    asyncio.run(_bootstrap_admin_and_get_id())
    _login_via_oidc(client_oidc, "user-bob")

    import web.main as web_main

    async def _seed_bob_session():
        bob = await UserStore(web_main.db).get_by_subject("user-bob")
        await ChatSessionStore(web_main.db).ensure_created(
            "s-bob-own", "pm", owner_user_id=str(bob.id)
        )

    asyncio.run(_seed_bob_session())

    resp = client_oidc.get("/chat-sessions/s-bob-own/turns")
    assert resp.status_code == 200


def _seed_pending_approval(owner_user_id: str | None, tool_input: dict) -> str:
    """Masukkan PendingApproval langsung ke `approval_gate._pending` GLOBAL milik
    app — TIDAK lewat `request()` (yang blocking sampai di-resolve/timeout).
    TestClient (starlette) menjalankan tiap call di portal/event-loop terpisah
    dari test sync ini, jadi Task/coroutine tak bisa dibagi lintas panggilan —
    manipulasi dict langsung menghindari itu sekaligus lebih sederhana untuk
    menguji logika filter/gate murni (bukan alur blocking request() itu sendiri,
    yang sudah diuji terpisah di tests/test_security.py).

    Dibungkus asyncio.run() semata agar `PendingApproval.future` (default_factory
    butuh running loop, Python 3.12 tak lagi auto-create) berhasil dibuat — Future
    itu sendiri tak pernah di-await lintas test ini, hanya `resolve()`/`.done()`
    yang disentuh (aman dipanggil dari loop lain selama tak ada callback
    terdaftar padanya, yang memang tak pernah terjadi di sini)."""
    import asyncio

    import web.main as web_main
    from security.approval import PendingApproval

    approval_id = f"test-{owner_user_id}-{len(web_main.approval_gate._pending)}"

    async def _build() -> PendingApproval:
        return PendingApproval(
            approval_id=approval_id,
            session_id="s-test",
            tool_name="code_run",
            tool_input=tool_input,
            owner_user_id=owner_user_id,
        )

    web_main.approval_gate._pending[approval_id] = asyncio.run(_build())
    return approval_id


def test_member_cannot_see_other_users_pending_approval(client_oidc):
    """GET /approvals tanpa session_id HANYA menampilkan approval milik user ini
    — SEBELUMNYA bocor approval SEMUA user (hijack lintas-user)."""
    import asyncio

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())
    _seed_pending_approval(str(alice_id), {"code": "rm -rf /"})

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get("/approvals")
    tool_inputs = [p["tool_input"] for p in resp.json()["pending"]]
    assert {"code": "rm -rf /"} not in tool_inputs


def test_member_forbidden_from_approving_other_users_approval(client_oidc):
    """POST /approve dengan approval_id milik user lain harus ditolak 403 —
    SEBELUMNYA approval_id APA PUN bisa diputuskan siapa pun (approval hijack)."""
    import asyncio

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())
    approval_id = _seed_pending_approval(str(alice_id), {"code": "x"})

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.post("/approve", data={"approval_id": approval_id, "decision": "approve"})
    assert resp.status_code == 403

    import web.main as web_main

    # Approval tetap pending — bob tak berhasil resolve.
    assert any(p["approval_id"] == approval_id for p in web_main.approval_gate.pending_list())


def test_admin_can_see_and_resolve_member_approval(client_oidc):
    """Admin (oversight) TETAP bisa lihat & putuskan approval milik user lain —
    isolasi hanya untuk role non-admin."""
    import asyncio

    asyncio.run(_bootstrap_admin_and_get_id())
    approval_id = _seed_pending_approval("999", {"code": "bob-action"})

    # Login sebagai alice (admin) — subject sama dengan yang dibootstrap.
    _login_via_oidc(client_oidc, "user-alice-admin")
    resp = client_oidc.get("/approvals")
    tool_inputs = [p["tool_input"] for p in resp.json()["pending"]]
    assert {"code": "bob-action"} in tool_inputs

    resp = client_oidc.post("/approve", data={"approval_id": approval_id, "decision": "approve"})
    assert resp.json()["ok"] is True


# ── Audit 2026-08-27: POST /answer tanpa cek kepemilikan sama sekali —
# satu-satunya endpoint session-scoped yang lolos dari audit 2026-07-29
# (QuestionGate sendiri tak menyimpan owner_user_id, kepemilikan dicek via
# chat_sessions.owner_user_id, sama tabel yang dipakai endpoint sesi lain). ──


def _seed_pending_question(session_id: str, question: str = "lanjutkan?"):
    """Masukkan PendingQuestion langsung ke `question_gate._pending` GLOBAL
    milik app — pola sama `_seed_pending_approval` (Future butuh running loop,
    dibungkus asyncio.run(), tak pernah di-await lintas test ini)."""
    import asyncio

    import web.main as web_main
    from security.question import PendingQuestion

    question_id = f"q-{session_id}"

    async def _build() -> PendingQuestion:
        return PendingQuestion(question_id=question_id, session_id=session_id, question=question)

    web_main.question_gate._pending[question_id] = asyncio.run(_build())
    return question_id


def test_member_forbidden_from_answering_other_users_question(client_oidc):
    """POST /answer dengan session_id milik user lain harus ditolak 403 —
    SEBELUMNYA session_id APA PUN bisa dijawab siapa pun (injeksi jawaban ke
    turn agent orang lain, kelas bug sama dengan approval hijack)."""
    import asyncio

    from infra.chat_sessions import ChatSessionStore

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    asyncio.run(
        ChatSessionStore(web_main.db).ensure_created(
            "s-alice-question", "pm", owner_user_id=str(alice_id)
        )
    )
    question_id = _seed_pending_question("s-alice-question")

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.post(
        "/answer", data={"session_id": "s-alice-question", "answer": "jawaban jahat dari bob"}
    )
    assert resp.status_code == 403

    # Pertanyaan tetap belum terjawab — bob tak berhasil resolve.
    pending = web_main.question_gate._pending[question_id]
    assert not pending.future.done()


def test_member_can_still_answer_own_question(client_oidc):
    """Isolasi kepemilikan tak berarti user tak bisa jawab pertanyaan
    klarifikasi di SESI MILIKNYA SENDIRI."""
    import asyncio

    from infra.chat_sessions import ChatSessionStore
    from infra.users import UserStore

    asyncio.run(_bootstrap_admin_and_get_id())
    _login_via_oidc(client_oidc, "user-bob")

    import web.main as web_main

    async def _seed_bob_session():
        bob = await UserStore(web_main.db).get_by_subject("user-bob")
        await ChatSessionStore(web_main.db).ensure_created(
            "s-bob-question", "pm", owner_user_id=str(bob.id)
        )

    asyncio.run(_seed_bob_session())
    question_id = _seed_pending_question("s-bob-question")

    resp = client_oidc.post(
        "/answer", data={"session_id": "s-bob-question", "answer": "jawaban bob sendiri"}
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    pending = web_main.question_gate._pending[question_id]
    assert pending.future.done()
    assert pending.future.result() == "jawaban bob sendiri"


# ── § Task Graph, TODO.md Prioritas 12 Fase 4: GET /tasks/{id} + /timeline —
# kepemilikan digerbangi sejak endpoint pertama kali dibuat (bukan gap yang
# ditambal belakangan seperti kasus lain di atas), pola sama chat-sessions. ──


async def _seed_task_graph(db, task_id: str, owner_user_id: str | None):
    await db.execute(
        """INSERT INTO task_graphs (id, goal, owner_user_id, session_id, status)
           VALUES (?, 'goal', ?, 'parent-s', 'completed')""",
        (task_id, owner_user_id),
    )
    await db.execute(
        """INSERT INTO task_nodes
           (task_id, node_id, role, prompt, depends_on_json, status, session_id)
           VALUES (?, 'A', 'dev', 'x', '[]', 'completed', ?)""",
        (task_id, f"{task_id}:A"),
    )


def test_member_forbidden_from_reading_other_users_task(client_oidc):
    import asyncio

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    asyncio.run(_seed_task_graph(web_main.db, "task-alice", owner_user_id=str(alice_id)))

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get("/tasks/task-alice")
    assert resp.status_code == 403


def test_member_forbidden_from_reading_other_users_task_timeline(client_oidc):
    import asyncio

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    asyncio.run(_seed_task_graph(web_main.db, "task-alice2", owner_user_id=str(alice_id)))

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get("/tasks/task-alice2/timeline")
    assert resp.status_code == 403


def test_member_can_still_read_own_task(client_oidc):
    import asyncio

    from infra.users import UserStore

    asyncio.run(_bootstrap_admin_and_get_id())
    _login_via_oidc(client_oidc, "user-bob")

    import web.main as web_main

    async def _seed_bob_task():
        bob = await UserStore(web_main.db).get_by_subject("user-bob")
        await _seed_task_graph(web_main.db, "task-bob", owner_user_id=str(bob.id))

    asyncio.run(_seed_bob_task())

    resp = client_oidc.get("/tasks/task-bob")
    assert resp.status_code == 200
    assert resp.json()["task_id"] == "task-bob"

    resp2 = client_oidc.get("/tasks/task-bob/timeline")
    assert resp2.status_code == 200


def test_admin_can_read_member_task(client_oidc):
    import asyncio

    asyncio.run(_bootstrap_admin_and_get_id())
    import web.main as web_main

    asyncio.run(_seed_task_graph(web_main.db, "task-999", owner_user_id="999"))

    # Login sebagai alice (admin) — subject sama dengan yang dibootstrap.
    _login_via_oidc(client_oidc, "user-alice-admin")
    resp = client_oidc.get("/tasks/task-999")
    assert resp.status_code == 200


# ── Audit produksi 2026-07-30: GET /workspace/download tanpa cek kepemilikan
# saat session_id diberikan — user manapun bisa unduh file sesi orang lain. ──


def test_member_forbidden_from_downloading_other_users_session_file(client_oidc, tmp_path):
    import asyncio

    from infra.chat_sessions import ChatSessionStore

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    (tmp_path / "alice-secret.txt").write_text("rahasia alice")
    asyncio.run(
        ChatSessionStore(web_main.db).ensure_created(
            "s-alice-file", "pm", owner_user_id=str(alice_id)
        )
    )

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get(
        "/workspace/download",
        params={"path": "alice-secret.txt", "session_id": "s-alice-file"},
    )
    assert resp.status_code == 403


def test_member_can_download_own_session_file(client_oidc, tmp_path):
    import asyncio

    from infra.chat_sessions import ChatSessionStore
    from infra.users import UserStore

    asyncio.run(_bootstrap_admin_and_get_id())
    _login_via_oidc(client_oidc, "user-bob")

    import web.main as web_main

    (tmp_path / "bob-file.txt").write_text("milik bob")

    async def _seed_bob_session():
        bob = await UserStore(web_main.db).get_by_subject("user-bob")
        await ChatSessionStore(web_main.db).ensure_created(
            "s-bob-file", "pm", owner_user_id=str(bob.id)
        )

    asyncio.run(_seed_bob_session())

    # workspace test client diarahkan ke tmp_path (lihat OPENCLAWN_WORKSPACE di
    # client_oidc), jadi tanpa custom workdir sesi, fallback ke root itu — cukup
    # untuk membuktikan kepemilikan LOLOS (403 tak muncul), bukan salah folder.
    resp = client_oidc.get(
        "/workspace/download",
        params={"path": "bob-file.txt", "session_id": "s-bob-file"},
    )
    assert resp.status_code == 200
    assert resp.text == "milik bob"


# ── Audit produksi 2026-09-18: web/main.py re-audit (§13 core/ selesai, web/
# tumbuh besar sejak audit 2026-07-29) — beberapa endpoint yang ditambahkan
# BELAKANGAN drift dari pola kepemilikan/RBAC yang sudah ditegakkan di atas. ──


def test_converse_stream_threads_requesting_user_id_into_agent_config(client_oidc):
    """`/converse/stream` SEBELUMNYA tak mengisi `AgentConfig.user_id` sama
    sekali — approval dari tool butuh-approval di percakapan multi-agent
    SELALU tercatat `owner_user_id=None`, yang oleh `_can_access_owned_resource`
    diperlakukan "terlihat semua orang" (fail-safe untuk resource lama tanpa
    owner, BUKAN dimaksudkan untuk resource yang seharusnya punya owner) —
    melumpuhkan HITL untuk seluruh jalur percakapan multi-agent. Di sini
    `AgentLoop` di-mock (bukan `ConversationOrchestrator`, agar `agent_factory`
    beneran dieksekusi) untuk menangkap `AgentConfig` yang dibangun, tanpa
    memanggil LLM sungguhan (CLAUDE.md §5)."""
    import asyncio

    from core.agent_loop import AgentEvent
    from infra.users import UserStore

    asyncio.run(_bootstrap_admin_and_get_id())
    _login_via_oidc(client_oidc, "user-bob")

    import web.main as web_main

    bob = asyncio.run(UserStore(web_main.db).get_by_subject("user-bob"))
    captured_configs: list = []

    class FakeAgentLoop:
        def __init__(self, agent_cfg, db=None, config=None, approval=None, question_gate=None):
            captured_configs.append(agent_cfg)

        async def run(self, message):
            yield AgentEvent(type="token", text="ok")

    original = web_main.AgentLoop
    web_main.AgentLoop = FakeAgentLoop
    try:
        resp = client_oidc.post(
            "/converse/stream",
            data={"message": "halo", "pattern": "pipeline", "participants": "dev"},
        )
        assert resp.status_code == 200
    finally:
        web_main.AgentLoop = original

    assert len(captured_configs) >= 1
    assert captured_configs[0].user_id == str(bob.id)


def test_member_forbidden_from_interjecting_other_users_conversation(client_oidc):
    """`/converse/interject` SEBELUMNYA tak digerbangi kepemilikan sama sekali
    — user login mana pun bisa menyuntik pesan palsu ke percakapan multi-agent
    user lain hanya dengan menebak/mengetahui `session_id` (pola bug sama
    `/answer` sebelum diaudit 2026-08-27)."""
    import asyncio

    from core.conversation import ConversationControl

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    control = ConversationControl()
    web_main._conversations["s-alice-conv"] = control
    web_main._conversation_owners["s-alice-conv"] = str(alice_id)
    try:
        _login_via_oidc(client_oidc, "user-bob")
        resp = client_oidc.post(
            "/converse/interject", data={"session_id": "s-alice-conv", "message": "halo palsu"}
        )
        assert resp.status_code == 403
        assert control.pop_interjection() is None
    finally:
        web_main._conversations.pop("s-alice-conv", None)
        web_main._conversation_owners.pop("s-alice-conv", None)


def test_member_forbidden_from_stopping_other_users_conversation(client_oidc):
    """`/converse/stop` — sama bug & fix dengan interject di atas."""
    import asyncio

    from core.conversation import ConversationControl

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    control = ConversationControl()
    web_main._conversations["s-alice-conv2"] = control
    web_main._conversation_owners["s-alice-conv2"] = str(alice_id)
    try:
        _login_via_oidc(client_oidc, "user-bob")
        resp = client_oidc.post("/converse/stop", data={"session_id": "s-alice-conv2"})
        assert resp.status_code == 403
        assert control._stopped is False
    finally:
        web_main._conversations.pop("s-alice-conv2", None)
        web_main._conversation_owners.pop("s-alice-conv2", None)


def test_member_can_still_interject_and_stop_own_conversation(client_oidc):
    """Isolasi kepemilikan tak berarti user tak bisa mengontrol percakapan
    MILIKNYA SENDIRI."""
    import asyncio

    from core.conversation import ConversationControl
    from infra.users import UserStore

    asyncio.run(_bootstrap_admin_and_get_id())
    _login_via_oidc(client_oidc, "user-bob")

    import web.main as web_main

    bob = asyncio.run(UserStore(web_main.db).get_by_subject("user-bob"))
    control = ConversationControl()
    web_main._conversations["s-bob-conv"] = control
    web_main._conversation_owners["s-bob-conv"] = str(bob.id)
    try:
        resp = client_oidc.post(
            "/converse/interject", data={"session_id": "s-bob-conv", "message": "fokus"}
        )
        assert resp.status_code == 200
        assert control.pop_interjection() == "fokus"

        resp2 = client_oidc.post("/converse/stop", data={"session_id": "s-bob-conv"})
        assert resp2.status_code == 200
        assert control._stopped is True
    finally:
        web_main._conversations.pop("s-bob-conv", None)
        web_main._conversation_owners.pop("s-bob-conv", None)


def _seed_approval_log_row(db, approval_id: str, owner_user_id: str | None) -> None:
    asyncio_run = __import__("asyncio").run
    asyncio_run(
        db.execute(
            """INSERT INTO approval_log (session_id, tool_name, tool_input, decision, approval_id, owner_user_id)
               VALUES ('s-test', 'code_run', '{"code": "x"}', 'pending', ?, ?)""",
            (approval_id, owner_user_id),
        )
    )


def test_member_forbidden_from_reading_other_users_approval_status(client_oidc):
    """`GET /approval/{approval_id}` SEBELUMNYA tak digerbangi kepemilikan sama
    sekali (beda dari `POST /approve`, diaudit 2026-07-29) walau `approval_log`
    sudah punya kolom `owner_user_id` sejak itu."""
    import asyncio

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    _seed_approval_log_row(web_main.db, "appr-alice", str(alice_id))

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get("/approval/appr-alice")
    assert resp.status_code == 403


def test_member_can_still_read_own_approval_status(client_oidc):
    import asyncio

    from infra.users import UserStore

    asyncio.run(_bootstrap_admin_and_get_id())
    _login_via_oidc(client_oidc, "user-bob")

    import web.main as web_main

    bob = asyncio.run(UserStore(web_main.db).get_by_subject("user-bob"))
    _seed_approval_log_row(web_main.db, "appr-bob", str(bob.id))

    resp = client_oidc.get("/approval/appr-bob")
    assert resp.status_code == 200
    assert resp.json()["approval_id"] == "appr-bob"


def _seed_routing_event_row(db, session_id: str, user_id: str | None) -> int:
    asyncio_run = __import__("asyncio").run
    cursor = asyncio_run(
        db.execute(
            """INSERT INTO routing_events (session_id, role, user_id, query_text, evidence_json)
               VALUES (?, 'dev', ?, 'test query', '{}')""",
            (session_id, user_id),
        )
    )
    return cursor.lastrowid


def test_member_forbidden_from_reading_other_users_evidence(client_oidc):
    """`GET /evidence/{event_id}` SEBELUMNYA tak digerbangi kepemilikan sama
    sekali, DAN `event_id` adalah integer autoincrement berurutan — trivial
    dienumerasi untuk membaca evidence (policy/skill/guardrail) lintas user."""
    import asyncio

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    event_id = _seed_routing_event_row(web_main.db, "s-alice-evidence", str(alice_id))

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get(f"/evidence/{event_id}")
    assert resp.status_code == 403


def test_member_can_still_read_own_evidence(client_oidc):
    import asyncio

    from infra.users import UserStore

    asyncio.run(_bootstrap_admin_and_get_id())
    _login_via_oidc(client_oidc, "user-bob")

    import web.main as web_main

    bob = asyncio.run(UserStore(web_main.db).get_by_subject("user-bob"))
    event_id = _seed_routing_event_row(web_main.db, "s-bob-evidence", str(bob.id))

    resp = client_oidc.get(f"/evidence/{event_id}")
    assert resp.status_code == 200
    assert resp.json()["event_id"] == event_id


def test_evidence_with_unrecorded_owner_stays_visible(client_oidc):
    """Regresi negatif: event lama/tak terautentikasi (`user_id='default'`,
    perilaku SEBELUM audit produksi 2026-07-29 mengisi ini) TETAP terlihat
    semua orang — fail-safe untuk resource TANPA owner tercatat, beda dari
    resource yang SEHARUSNYA punya owner tapi lupa diisi (bug yang diperbaiki
    di atas)."""
    import asyncio

    asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    event_id = _seed_routing_event_row(web_main.db, "s-legacy", "default")

    _login_via_oidc(client_oidc, "user-bob")
    resp = client_oidc.get(f"/evidence/{event_id}")
    assert resp.status_code == 200


def test_member_forbidden_from_applying_skill_merge(client_oidc):
    """`POST /skills/apply-merge` SEBELUMNYA tak digerbangi admin — drift dari
    `/skills/set-visibility` (kelas mutasi sama, corpus skill bersama satu role)."""
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        "/skills/apply-merge",
        data={"csrf_token": csrf, "role": "dev", "curation_id": "1"},
        follow_redirects=False,
    )
    assert resp.status_code == 403


def test_member_forbidden_from_reverting_skill_merge(client_oidc):
    """`POST /skills/revert-merge` — sama bug & fix dengan apply-merge di atas."""
    import asyncio

    asyncio.run(_bootstrap_first_user_directly())
    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        "/skills/revert-merge",
        data={"csrf_token": csrf, "role": "dev"},
        follow_redirects=False,
    )
    assert resp.status_code == 403


# ── Audit 2026-09-25 (#1, kritis): folder kerja di mode multi-user ──────────


def test_member_cannot_pick_workdir(client_oidc):
    """SEBELUMNYA user login mana pun bisa mengisi workdir="/" lalu membaca file
    host (mis. /proc/self/environ) lewat file_read tanpa approval."""
    _login_via_oidc(client_oidc, "user-admin")  # user pertama = admin
    client_oidc.cookies.clear()
    _login_via_oidc(client_oidc, "user-member")
    resp = client_oidc.get("/workdir/check", params={"path": "/"})
    assert resp.json()["ok"] is False
    # Kosong (pakai default server) tetap boleh.
    assert client_oidc.get("/workdir/check", params={"path": ""}).json()["ok"] is True


def test_admin_workdir_limited_to_configured_roots(tmp_path, monkeypatch):
    allowed = tmp_path / "projects"
    (allowed / "app").mkdir(parents=True)
    monkeypatch.setenv("OPENCLAWN_WORKDIR_ROOTS", str(allowed))
    with _make_client_auth(tmp_path, monkeypatch) as client:
        _login_shared_secret(client)  # shared-secret = admin
        ok = client.get("/workdir/check", params={"path": str(allowed / "app")}).json()
        assert ok["ok"] is True
        bad = client.get("/workdir/check", params={"path": "/"}).json()
        assert bad["ok"] is False


def test_download_ignores_saved_workdir_outside_allowlist(client_oidc, tmp_path):
    """Baris session_workspace berisi "/" (dibuat sebelum perbaikan) tak boleh
    menjadi root /workspace/download — sebelumnya: unduh file host mana pun."""
    import asyncio

    import web.main as web_main
    from infra.chat_sessions import ChatSessionStore
    from infra.users import UserStore
    from infra.workspace import SessionWorkspaceStore

    _login_via_oidc(client_oidc, "user-owner")

    async def _seed():
        owner = await UserStore(web_main.db).get_by_subject("user-owner")
        await ChatSessionStore(web_main.db).ensure_created(
            "s-legacy", "pm", owner_user_id=str(owner.id)
        )
        await SessionWorkspaceStore(web_main.db).set("s-legacy", "/")

    asyncio.run(_seed())
    resp = client_oidc.get(
        "/workspace/download", params={"path": "/etc/hosts", "session_id": "s-legacy"}
    )
    assert resp.status_code == 404


# ── Audit 2026-09-25 (#11): viewer read-only & kepemilikan session_id ───────


def _set_access_role(subject: str, access_role: str) -> None:
    import asyncio

    import web.main as web_main
    from infra.users import UserStore

    async def _go():
        store = UserStore(web_main.db)
        user = await store.get_by_subject(subject)
        await store.set_access_role(user.id, access_role)

    asyncio.run(_go())


def test_viewer_cannot_chat_or_approve(client_oidc):
    """SEBELUMNYA role viewer tak ditegakkan di mana pun (bisa chat & approve)."""
    _login_via_oidc(client_oidc, "user-admin")
    client_oidc.cookies.clear()
    _login_via_oidc(client_oidc, "user-viewer")
    _set_access_role("user-viewer", "viewer")

    assert (
        client_oidc.post("/chat/stream", data={"message": "halo", "role": "pm"}).status_code == 403
    )
    assert client_oidc.post("/approve", data={"approval_id": "x"}).status_code == 403
    assert client_oidc.post("/answer", data={"session_id": "x", "answer": "y"}).status_code == 403
    # Membaca tetap boleh.
    assert client_oidc.get("/chat-sessions").status_code == 200


def test_chat_stream_rejects_other_users_session_id(client_oidc):
    """Tahu UUID sesi user lain SEBELUMNYA cukup untuk memuat riwayatnya ke agent."""
    import asyncio

    import web.main as web_main
    from infra.chat_sessions import ChatSessionStore
    from infra.users import UserStore

    _login_via_oidc(client_oidc, "user-admin")
    client_oidc.cookies.clear()
    _login_via_oidc(client_oidc, "user-alice")
    client_oidc.cookies.clear()
    _login_via_oidc(client_oidc, "user-mallory")

    async def _seed():
        alice = await UserStore(web_main.db).get_by_subject("user-alice")
        await ChatSessionStore(web_main.db).ensure_created(
            "s-alice", "pm", owner_user_id=str(alice.id)
        )

    asyncio.run(_seed())
    resp = client_oidc.post(
        "/chat/stream", data={"message": "ringkas chat kita", "role": "pm", "session_id": "s-alice"}
    )
    assert resp.status_code == 403


# ── Audit 2026-09-25 (#12): allowlist OIDC ──────────────────────────────────


def test_oidc_login_outside_allowlist_denied(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_OIDC_ALLOWED_DOMAINS", "corp.example")
    with _make_client_oidc(tmp_path, monkeypatch) as client:
        resp = _login_via_oidc(client, "random-internet-user")
        assert resp.status_code == 303
        assert "error=true" in resp.headers["location"]
        assert client.get("/settings", follow_redirects=False).status_code in (303, 401)


# ── Keputusan 2026-09-26: OIDC tanpa allowlist = pendaftaran baru ditutup ────


@pytest.fixture
def client_oidc_no_allowlist(tmp_path, monkeypatch):
    with _make_client_oidc(tmp_path, monkeypatch, allowlist=False) as c:
        yield c


def test_oidc_without_allowlist_closes_new_signups(client_oidc_no_allowlist):
    client_oidc = client_oidc_no_allowlist
    """Akun pertama tetap bootstrap admin; akun BARU berikutnya ditolak bila tak
    ada allowlist (dulu: akun apa pun di IdP publik otomatis jadi member)."""
    first = _login_via_oidc(client_oidc, "user-first")
    assert "error" not in first.headers["location"]
    client_oidc.cookies.clear()
    stranger = _login_via_oidc(client_oidc, "random-internet-user")
    assert "error=true" in stranger.headers["location"]


def test_oidc_existing_user_can_still_login_without_allowlist(client_oidc_no_allowlist):
    client_oidc = client_oidc_no_allowlist
    _login_via_oidc(client_oidc, "user-first")
    client_oidc.cookies.clear()
    again = _login_via_oidc(client_oidc, "user-first")
    assert "error" not in again.headers["location"]


def test_oidc_open_signup_opt_in_restores_old_behaviour(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCLAWN_OIDC_OPEN_SIGNUP", "true")
    with _make_client_oidc(tmp_path, monkeypatch, allowlist=False) as client:
        _login_via_oidc(client, "user-first")
        client.cookies.clear()
        other = _login_via_oidc(client, "someone-else")
        assert "error" not in other.headers["location"]


def test_conversations_archive_scoped_to_owner(client_oidc):
    """Audit 2026-09-26: /conversations SEBELUMNYA menampilkan transkrip lengkap
    percakapan multi-agent SEMUA user ke siapa pun yang login."""
    import asyncio

    import web.main as web_main
    from infra.users import UserStore

    _login_via_oidc(client_oidc, "user-admin")
    client_oidc.cookies.clear()
    _login_via_oidc(client_oidc, "user-alice")
    client_oidc.cookies.clear()
    _login_via_oidc(client_oidc, "user-bob")

    async def _seed():
        alice = await UserStore(web_main.db).get_by_subject("user-alice")
        await web_main.db.execute(
            "INSERT INTO conversations (session_id, pattern, participants, initial_message, "
            "transcript_json, turns, end_reason, cost_usd, owner_user_id) "
            "VALUES ('c1','pipeline','pm,dev','RAHASIA-ALICE','[]',1,'done',0,?)",
            (str(alice.id),),
        )

    asyncio.run(_seed())
    resp = client_oidc.get("/conversations")
    assert resp.status_code == 200
    assert "RAHASIA-ALICE" not in resp.text
    assert "RAHASIA-ALICE" not in client_oidc.get("/activity").text


# ── Audit 2026-12-25: IDOR / calibration poisoning di POST /feedback/{event_id} ──


def test_member_forbidden_from_rating_other_users_event(client_oidc):
    """Member lain tak boleh memberi rating ke routing_events milik user lain."""
    import asyncio

    alice_id = asyncio.run(_bootstrap_admin_and_get_id())

    import web.main as web_main

    event_id = _seed_routing_event_row(web_main.db, "s-alice-fb", str(alice_id))

    _login_via_oidc(client_oidc, "user-bob")
    csrf = client_oidc.cookies.get("openclawn_csrf")
    resp = client_oidc.post(
        f"/feedback/{event_id}",
        data={"rating": "1", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 403
    row = asyncio.run(
        web_main.db.fetchone("SELECT human_feedback FROM routing_events WHERE id=?", (event_id,))
    )
    assert row["human_feedback"] is None


def test_member_and_admin_can_rate_authorized_events(client_oidc):
    """Pemilik (member) dan admin tetap bisa memberi rating."""
    import asyncio

    from infra.users import UserStore

    asyncio.run(_bootstrap_admin_and_get_id())
    _login_via_oidc(client_oidc, "user-bob")

    import web.main as web_main

    bob = asyncio.run(UserStore(web_main.db).get_by_subject("user-bob"))
    bob_event_id = _seed_routing_event_row(web_main.db, "s-bob-fb", str(bob.id))
    csrf_bob = client_oidc.cookies.get("openclawn_csrf")
    resp_own = client_oidc.post(
        f"/feedback/{bob_event_id}",
        data={"rating": "5", "csrf_token": csrf_bob},
        follow_redirects=False,
    )
    assert resp_own.status_code == 200
    assert resp_own.json()["rating"] == 5

    # Admin dapat memberi rating ke event member.
    client_oidc.cookies.clear()
    _login_via_oidc(client_oidc, "user-alice-admin")
    csrf_admin = client_oidc.cookies.get("openclawn_csrf")
    resp_admin = client_oidc.post(
        f"/feedback/{bob_event_id}",
        data={"rating": "4", "csrf_token": csrf_admin},
        follow_redirects=False,
    )
    assert resp_admin.status_code == 200
    assert resp_admin.json()["rating"] == 4


def test_strict_ownership_denies_ownerless_rows_for_member(tmp_path, monkeypatch):
    """Opt-in OPENCLAWN_STRICT_OWNERSHIP=true: non-admin tidak boleh melihat
    resource dengan owner_user_id IS NULL."""
    import asyncio

    monkeypatch.setenv("OPENCLAWN_STRICT_OWNERSHIP", "true")
    with _make_client_oidc(tmp_path, monkeypatch) as c:
        import web.main as web_main

        asyncio.run(_bootstrap_admin_and_get_id())
        _login_via_oidc(c, "user-bob")
        ownerless_event_id = _seed_routing_event_row(web_main.db, "s-ownerless", None)
        assert c.get(f"/evidence/{ownerless_event_id}").status_code == 403

        # Admin tetap boleh melihat.
        c.cookies.clear()
        _login_via_oidc(c, "user-alice-admin")
        assert c.get(f"/evidence/{ownerless_event_id}").status_code == 200
