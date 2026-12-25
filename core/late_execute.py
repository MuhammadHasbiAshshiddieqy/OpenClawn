"""Eksekusi mandiri satu approval 'pending' YATIM (§ Durable execution, TODO.md
Prioritas 8.1) — dipanggil `web/main.py::POST /approve` saat approval_id yang
di-approve/reject sudah tak punya `asyncio.Future` in-memory (`ApprovalGate._pending`)
lagi, yaitu dibuat SEBELUM restart server terakhir.

Keputusan desain (dipilih owner, bukan resume percakapan penuh): `AgentLoop.run()`
untuk turn ASLI yang menunggu approval itu sudah selesai/hilang begitu proses lama
mati — tak ada tool loop untuk di-resume. Yang MASIH bisa & berguna: approval yang
tersangkut dibuat terlihat lagi (`ApprovalGate.pending_list_with_orphans`) dan
tool-nya BENAR-BENAR dijalankan mandiri saat user approve — bukan cuma dicatat lalu
didiamkan. Hasil dikembalikan langsung ke respons `POST /approve`, BUKAN dikirim ke
sesi chat asli (SSE turn itu sudah tak ada) — user perlu tanya ulang di chat bila
ingin agent melanjutkan dari hasil ini.

Fail-closed di setiap langkah (§1): role/soul/policy yang tak bisa diverifikasi
ulang → tolak eksekusi, jangan asumsikan aman hanya karena baris ini pernah lolos
requires_approval check saat pertama diminta (soul.toml/policy bisa berubah selama
approval tersangkut, kadang berbulan-bulan)."""

import asyncio
import json
import time
import tomllib

from core.agent_loop import _soul_allows_tool, _validate_tool_input
from core.tool_audit import ToolAudit
from infra.config import AppConfig
from infra.database import DatabaseManager
from infra.logging import log
from infra.tenant import current_tenant_id
from infra.workspace import (
    CURRENT_WORKSPACE_ROOT,
    SessionWorkspaceStore,
    validate_workdir_candidate,
)
from roles.registry import available_roles
from security.approval import ApprovalGate
from security.policy_engine import PolicyEngine
from security.vault import Vault
from tools import TOOL_REGISTRY, resolve_tool


async def execute_orphan_approval(
    db: DatabaseManager,
    config: AppConfig,
    approval_gate: ApprovalGate,
    approval_id: str,
    workdir_roots: tuple[str, ...] | None = None,
) -> dict:
    """Jalankan tool dari satu approval yatim yang baru user approve.

    Return `{"ok": bool, "executed": bool, "result"?: dict, "error"?: str}`.
    `ok=False` berarti eksekusi TIDAK terjadi (approval sudah diputuskan lebih
    dulu, atau ditolak fail-closed) — beda dari `result={"error": ...}` yang
    berarti tool DIEKSEKUSI tapi gagal (mis. timeout tool itu sendiri).

    `workdir_roots`: allowlist folder kerja milik user yang MENYETUJUI (web/main.py
    § `_workdir_roots_for`) — None → default config (audit 2026-09-25 #1).
    """
    tid = current_tenant_id()
    row = await db.fetchone(
        """SELECT session_id, tool_name, tool_input
           FROM approval_log
           WHERE approval_id=? AND decision='pending'
             AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))""",
        (approval_id, tid, tid),
    )
    if row is None:
        return {"ok": False, "error": "approval tidak ditemukan atau sudah diputuskan"}
    if approval_gate.find_pending(approval_id) is not None:
        return {"ok": False, "error": "approval ini masih live di sesi aktif — pakai alur biasa"}

    session_id = row["session_id"]
    tool_name = row["tool_name"]
    raw_in = json.loads(row["tool_input"]) if row["tool_input"] else {}
    tool_input = (
        {k: v for k, v in raw_in.items() if not str(k).startswith("_")}
        if isinstance(raw_in, dict)
        else {}
    )

    session_row = await db.fetchone(
        "SELECT role FROM chat_sessions "
        "WHERE session_id=? AND (tenant_id=? OR (?='default' AND tenant_id IS NULL))",
        (session_id, tid, tid),
    )
    if session_row is None:
        await approval_gate.finalize_orphan(approval_id, "rejected")
        return {
            "ok": False,
            "error": "sesi sumber approval ini tidak ditemukan — ditolak (fail-closed)",
        }
    role = session_row["role"]

    # Audit produksi 2026-09-18 (kritis, privilege escalation): `role` disimpan
    # MENTAH dari form field `/chat/stream` ke `chat_sessions.role` tanpa
    # validasi apa pun — string traversal ("../../../tmp/evil") bisa memuat
    # soul.toml ARBITRER dari luar roles/ di sini juga. Cek keanggotaan
    # (bukan sekadar exists()) SEBELUM open() — lihat roles/registry.py.
    if role not in available_roles():
        await approval_gate.finalize_orphan(approval_id, "rejected")
        return {
            "ok": False,
            "error": f"role '{role}' tidak dikenal — ditolak (fail-closed)",
        }

    try:
        with open(f"roles/{role}/soul.toml", "rb") as f:
            soul = tomllib.load(f)
    except OSError:
        await approval_gate.finalize_orphan(approval_id, "rejected")
        return {
            "ok": False,
            "error": f"soul.toml role '{role}' tidak ditemukan — ditolak (fail-closed)",
        }

    tool = resolve_tool(tool_name, tid, registry=TOOL_REGISTRY)
    if not tool:
        await approval_gate.finalize_orphan(approval_id, "rejected")
        return {"ok": False, "error": f"tool '{tool_name}' tidak dikenal"}
    if not _soul_allows_tool(soul, tool_name):
        await approval_gate.finalize_orphan(approval_id, "rejected")
        return {"ok": False, "error": f"tool '{tool_name}' tidak diizinkan untuk role '{role}'"}

    schema_err = _validate_tool_input(tool, tool_input)
    if schema_err:
        await approval_gate.finalize_orphan(approval_id, "rejected")
        return {"ok": False, "error": schema_err}

    # Policy bisa saja berubah SELAMA approval ini tersangkut (kadang berbulan-
    # bulan) — evaluasi ULANG deny di sini, jangan percaya keputusan lama.
    policy_engine = PolicyEngine(soul.get("policy", {}))
    policy_decision = policy_engine.evaluate(tool_name, tool_input)
    if policy_decision.action == "deny":
        await approval_gate.finalize_orphan(approval_id, "rejected")
        return {"ok": False, "error": f"ditolak oleh policy: {policy_decision.reason}"}

    # Folder kerja sesi (§ working directory adaptif) — dipulihkan dari DB
    # (session_workspace), sama mekanisme AgentLoop.run() memulai turn baru.
    # None bila sesi tak pernah pindah folder → tool jatuh ke CONFIG.workspace_root
    # (perilaku default, lihat infra/workspace.py::effective_workspace_root).
    workdir = await SessionWorkspaceStore(db).get(session_id)
    # Audit 2026-09-25 (#1): folder tersimpan divalidasi ULANG — baris lama (mis.
    # "/" dari sebelum allowlist ada) tak boleh jadi root tool destruktif yang
    # dieksekusi di sini tanpa AgentLoop.
    if workdir:
        validated, err = validate_workdir_candidate(workdir, workdir_roots)
        if err:
            log.warning(
                "orphan_workdir_rejected", approval_id=approval_id, workdir=workdir, reason=err
            )
        workdir = validated

    # Audit 2026-09-25: klaim approval SEBELUM eksekusi — hanya satu pemenang
    # bila dua POST /approve balapan (sebelumnya keduanya menjalankan tool).
    if not await approval_gate.finalize_orphan(approval_id, "approved:late"):
        return {"ok": False, "error": "approval tidak ditemukan atau sudah diputuskan"}

    token = CURRENT_WORKSPACE_ROOT.set(workdir)
    outcome = "ok"
    started = time.monotonic()
    exec_input = {**tool_input, "_tenant_id": tid}
    if tool_name.startswith("mcp__"):
        exec_input["_role"] = role
        exec_input["_policy_engine"] = policy_engine
    try:
        result = await asyncio.wait_for(
            tool.execute(exec_input, vault=Vault(db=db, tenant_id=tid), db=db),
            timeout=config.tool_timeout_sec,
        )
    except asyncio.TimeoutError:
        outcome = "timeout"
        result = {"error": f"Tool '{tool_name}' melebihi batas waktu {config.tool_timeout_sec}s"}
    except Exception as exc:  # noqa: BLE001 — tool pihak ketiga, kegagalan harus anggun
        outcome = "error"
        log.error("orphan_tool_failed", tool=tool_name, error=str(exc), session=session_id)
        result = {"error": f"Tool '{tool_name}' gagal: {exc}"}
    finally:
        CURRENT_WORKSPACE_ROOT.reset(token)
        latency_ms = int((time.monotonic() - started) * 1000)
        await ToolAudit(db).record(session_id, role, tool_name, outcome, latency_ms)

    log.info(
        "orphan_approval_executed",
        approval_id=approval_id,
        tool=tool_name,
        session=session_id,
        outcome=outcome,
    )
    return {"ok": True, "executed": True, "result": result}
