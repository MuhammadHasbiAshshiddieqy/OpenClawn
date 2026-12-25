"""Q4 2027 tests: Compliance AgBOM export, hybrid local retrieval, gVisor/Wasm sandbox profiles."""

import os
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from core.compliance import ComplianceReporter, verify_agbom_signature
from infra.config import AppConfig
from infra.database import DatabaseManager
from memory.hybrid_search import HybridMemoryIndex, cosine_similarity, local_embed, rrf_fuse
from memory.layers import MemoryManager
from security.vault import VaultStore
from tools.sandbox import (
    DockerSandbox,
    SandboxUnavailable,
    WasmSandbox,
    create_sandbox,
    sandbox_profile_info,
)


@pytest.fixture
async def q4_db(tmp_path: Path):
    cfg = AppConfig(
        db_path=str(tmp_path / "q4.db"),
        workspace_root=str(tmp_path),
        audit_anchor_path=str(tmp_path / "anchors.jsonl"),
        session_secret="compliance-signing-secret-123",
        hybrid_retrieval_enabled=True,
    )
    db = DatabaseManager(cfg)
    await db.run_migration("migrations/001_initial.sql")
    yield db, cfg
    await db.close()


@pytest.mark.asyncio
async def test_compliance_agbom_signed_and_zero_secrets(q4_db):
    db, cfg = q4_db
    os.environ["OPENCLAWN_ENCRYPTION_KEY"] = "q4-enc-key-1234567890"
    try:
        await VaultStore(db).set_secret("TOP_SECRET_KEY", "MEGA_SECRET_VALUE_999")
        reporter = ComplianceReporter(db, cfg)
        bundle = await reporter.build_agbom()
        assert bundle["schema_version"] == "openclawn.agbom.v1"
        assert verify_agbom_signature(bundle, cfg.session_secret) is True
        assert verify_agbom_signature(bundle, "wrong-secret") is False
        # Zero secret leakage check
        raw = str(bundle)
        assert "MEGA_SECRET_VALUE_999" not in raw
        assert "TOP_SECRET_KEY" not in raw

        md = await reporter.render_eu_ai_act_markdown()
        assert "EU AI Act" in md
        assert "Article 12" in md
        assert "MEGA_SECRET_VALUE_999" not in md

        import web.main as wm

        with patch.object(wm, "db", db), patch.object(wm, "CONFIG", cfg):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wm.app), base_url="http://localhost"
            ) as client:
                r_json = await client.get("/compliance/agbom")
                assert r_json.status_code == 200
                assert verify_agbom_signature(r_json.json(), cfg.session_secret) is True
                r_md = await client.get("/compliance/report")
                assert r_md.status_code == 200 and "OpenCLAWN EU AI Act" in r_md.text
    finally:
        os.environ.pop("OPENCLAWN_ENCRYPTION_KEY", None)


@pytest.mark.asyncio
async def test_hybrid_local_embeddings_rrf_and_memory_manager(q4_db):
    db, cfg = q4_db
    v1 = local_embed("database migration postgres schema")
    v2 = local_embed("postgres database schema migration")
    v3 = local_embed("baking chocolate cake oven")
    assert cosine_similarity(v1, v2) > cosine_similarity(v1, v3)

    fused = rrf_fuse([["a", "b", "c"], ["b", "c", "a"]])
    assert fused[0] in ("a", "b")

    idx = HybridMemoryIndex(db, AppConfig(hybrid_retrieval_enabled=False))
    await idx.upsert("dev", "l2", "1", "PostgreSQL migration parity uses pg_isready")
    await idx.upsert("dev", "l2", "2", "Frontend CSS bundle uses gzip compression")
    hits = await idx.search("dev", "postgres migration", top_k=2, source_kind="l2")
    assert hits and hits[0]["source_id"] == "1"

    mem = MemoryManager(
        "dev",
        "s-hyb",
        db,
        config=AppConfig(
            db_path=cfg.db_path, hybrid_retrieval_enabled=True, ollama_base="http://127.0.0.1:9"
        ),
    )
    await mem.add_fact("Use parameterized SQL queries for PostgreSQL safety", importance=3)
    await mem.add_fact("Prefer dark graphite theme in dashboard", importance=3)
    ctx = await mem.load_context("SQL PostgreSQL queries", [])
    assert ctx["l2"][0].startswith("Use parameterized SQL")


@pytest.mark.asyncio
async def test_sandbox_profiles_gvisor_and_wasm_fail_safe(tmp_path: Path):
    gvisor_cfg = AppConfig(sandbox_profile="gvisor")
    assert DockerSandbox._effective_runtime(gvisor_cfg) == "runsc"
    info_gv = sandbox_profile_info(gvisor_cfg)
    assert info_gv["profile"] == "gvisor" and info_gv["runtime"] == "runsc"
    assert isinstance(create_sandbox(gvisor_cfg), DockerSandbox)

    wasm_cfg = AppConfig(sandbox_profile="wasm", wasm_runtime_bin="nonexistent-wasmtime-bin")
    sb = create_sandbox(wasm_cfg)
    assert isinstance(sb, WasmSandbox)
    with pytest.raises(SandboxUnavailable):
        await sb.run_python("print(1)")

    fake_wasm = tmp_path / "mod.wasm"
    fake_wasm.write_bytes(b"\x00asm\x01\x00\x00\x00")
    with pytest.raises(SandboxUnavailable):
        await sb.run_wasm(str(fake_wasm))
