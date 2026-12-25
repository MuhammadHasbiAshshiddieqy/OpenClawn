"""Test per-user Memory L2 & UserModel I5 isolation (P1 #7)."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from core.llm_client import LLMChunk
from infra.config import AppConfig
from infra.database import DatabaseManager
from memory.layers import MemoryManager
from memory.user_model import UserModel


@pytest.fixture
async def db():
    manager = DatabaseManager(AppConfig(db_path=":memory:"))
    await manager.run_migration("migrations/001_initial.sql")
    yield manager
    await manager.close()


def _stream(text):
    async def s(*args, **kwargs):
        yield LLMChunk(type="text", text=text)

    return s


@pytest.mark.asyncio
async def test_memory_l2_isolates_facts_per_user(db):
    alice = MemoryManager("dev", "s-a", db, user_id="101")
    bob = MemoryManager("dev", "s-b", db, user_id="202")
    await alice.add_fact("Alice prefers Rust", importance=4)
    await bob.add_fact("Bob prefers Go", importance=3)

    ctx_a = await alice.load_context("hi", [])
    ctx_b = await bob.load_context("hi", [])
    assert ctx_a["l2"] == ["Alice prefers Rust"]
    assert ctx_b["l2"] == ["Bob prefers Go"]

    alice_facts = await alice.list_facts()
    assert len(alice_facts) == 1
    assert await bob.delete_fact(alice_facts[0]["id"]) is False
    assert await alice.delete_fact(alice_facts[0]["id"]) is True


@pytest.mark.asyncio
async def test_user_model_scoped_per_user_when_auth_active(db):
    cfg = AppConfig(db_path=":memory:", user_model_enabled=True, auth_token="secret")
    llm = AsyncMock()

    # Unscoped user_id="default" tetap diblokir saat auth aktif.
    unscoped = UserModel("dev", db, llm, cfg, user_id="default")
    assert (await unscoped.maybe_update())["skipped"] is True

    # User terautentikasi konkret terisolasi satu sama lain.
    alice_mem = MemoryManager("dev", "s-a", db, user_id="101")
    bob_mem = MemoryManager("dev", "s-b", db, user_id="202")
    await alice_mem.add_fact("Alice builds compilers")
    await bob_mem.add_fact("Bob builds mobile apps")

    llm.stream_with_fallback = _stream("Alice is a compiler engineer.")
    alice_um = UserModel("dev", db, llm, cfg, user_id="101")
    assert (await alice_um.maybe_update())["skipped"] is False

    llm.stream_with_fallback = _stream("Bob is a mobile engineer.")
    bob_um = UserModel("dev", db, llm, cfg, user_id="202")
    assert (await bob_um.maybe_update())["skipped"] is False

    assert "compiler" in await alice_um.get_active_profile()
    assert "mobile" in await bob_um.get_active_profile()

    await alice_um.clear()
    assert await alice_um.get_active_profile() == ""
    assert "mobile" in await bob_um.get_active_profile()


def test_memory_endpoints_isolate_users_and_enforce_csrf(tmp_path, monkeypatch):
    from tests.test_rbac_web import _bootstrap_admin_and_get_id, _login_via_oidc, _make_client_oidc

    with _make_client_oidc(tmp_path, monkeypatch) as c:
        asyncio.run(_bootstrap_admin_and_get_id())
        _login_via_oidc(c, "user-alice-admin")
        csrf_a = c.cookies.get("openclawn_csrf")
        assert (
            c.post(
                "/memory/facts",
                data={"role": "dev", "fact": "Admin fact", "importance": "5", "csrf_token": csrf_a},
                headers={"Accept": "application/json"},
            ).status_code
            == 200
        )

        # Bob hanya melihat faktanya sendiri, bukan admin.
        c.cookies.clear()
        _login_via_oidc(c, "user-bob")
        csrf_b = c.cookies.get("openclawn_csrf")
        bob_facts = c.get("/memory/facts").json()["facts"]
        assert bob_facts == []

        assert (
            c.post(
                "/memory/facts",
                data={"role": "dev", "fact": "Bob fact", "importance": "3", "csrf_token": csrf_b},
                headers={"Accept": "application/json"},
            ).status_code
            == 200
        )
        assert len(c.get("/memory/facts").json()["facts"]) == 1
        assert c.get("/skills").status_code == 200
