"""Tool `sandbox_persist_enable` — hidupkan sandbox PERSISTEN untuk sesi ini
(§ IMPROVEMENT-Sandbox-Isolation-Parallelization.md Fase 3, sandbox lifecycle —
owner disetujui EKSPLISIT setelah trade-off keamanan dijelaskan lewat
`AskUserQuestion`, bukan inisiatif agent).

Trade-off yang diterima owner, JUJUR dicatat di sini (§1/§17 — jangan beri
rasa aman palsu): `/work` jadi writable+persisten per sesi lewat named Docker
volume, menggantikan mount temp-dir read-only sekali-pakai. Kode berbahaya di
satu panggilan `code_run` BISA meninggalkan jejak yang bertahan sampai
container di-recycle `core/sandbox_reaper.py`. `--network none`, non-root,
`no-new-privileges` TETAP tak berubah — HANYA persistensi filesystem yang
dilonggarkan, tak ada lagi.

Setelah tool ini sukses, `code_run` (HANYA `code_run` — TIDAK `shell_run`,
lihat `infra/sandbox_lifecycle.py`) OTOMATIS exec ke container yang sama untuk
SISA sesi ini (`CURRENT_PERSISTENT_SANDBOX`, dipulihkan lintas turn/restart
dari `session_sandbox_container` — pola sama `build_sandbox_image`/
`CURRENT_SANDBOX_IMAGE`) — model tidak perlu memanggil tool lain untuk
"memakai" sandbox persisten setelah mengaktifkannya.
"""

from infra.config import CONFIG
from infra.sandbox_lifecycle import SessionSandboxContainerStore
from infra.tenant import current_tenant_id
from tools.base import Tool
from tools.sandbox import DockerSandbox, SandboxUnavailable


class SandboxPersistEnableTool(Tool):
    """Aktifkan sandbox persisten untuk sesi ini.

    SELALU butuh approval (CLAUDE.md §1, non-negotiable) — SEKALIGUS lebih
    sensitif dari `build_sandbox_image`: membuat state WRITABLE yang bertahan
    lintas panggilan, bukan cuma network sesaat saat build (lihat
    `AgentLoop._TRUST_MODE_EXEMPT`, tak bisa dilewati trust mode).
    """

    name = "sandbox_persist_enable"
    requires_approval = True

    def __init__(self):
        self.sandbox = DockerSandbox()

    async def execute(self, input_data: dict, vault, db=None) -> dict:
        session_id = input_data.get("_session_id")
        if not session_id:
            return {"error": "sandbox_persist_enable butuh konteks sesi (internal)"}
        if db is None:
            return {"error": "sandbox_persist_enable butuh database"}

        tid = current_tenant_id(input_data.get("_tenant_id"))
        user_id = str(input_data.get("_user_id") or "default")
        role = str(input_data.get("_role") or "")
        store = SessionSandboxContainerStore(db)

        # Idempoten: sesi ini sudah punya sandbox persisten aktif → no-op sukses,
        # jangan buat container kedua untuk sesi yang sama.
        existing = await store.get(session_id, tenant_id=tid, owner_user_id=user_id, role=role)
        if existing is not None:
            from infra.sandbox_lifecycle import CURRENT_PERSISTENT_SANDBOX

            CURRENT_PERSISTENT_SANDBOX.set(existing["container_id"])
            return {
                "ok": True,
                "already_enabled": True,
                "container_id": existing["container_id"],
            }

        active = await store.count_active()
        if active >= CONFIG.sandbox_persist_max_containers:
            return {
                "error": (
                    f"Batas sandbox persisten aktif tercapai ({active}/"
                    f"{CONFIG.sandbox_persist_max_containers}). Tunggu salah satu "
                    "di-recycle karena idle, atau lanjutkan tanpa sandbox persisten."
                )
            }
        if tid != "default":
            tenant_cap = max(1, min(2, CONFIG.sandbox_persist_max_containers))
            tenant_active = await store.count_active(tenant_id=tid)
            if tenant_active >= tenant_cap:
                return {
                    "error": (
                        f"Batas sandbox persisten tenant tercapai ({tenant_active}/{tenant_cap}). "
                        "Tunggu sandbox aktif sebelumnya di-recycle."
                    )
                }

        scope_key = f"{tid}:{user_id}:{role}:{session_id}"
        try:
            result = await self.sandbox.create_persistent(scope_key)
        except SandboxUnavailable as e:
            return {"error": f"{e}. sandbox_persist_enable butuh Docker."}

        if not result["ok"]:
            return {"error": f"Gagal membuat sandbox persisten: {result['error']}"}

        try:
            await store.create(
                session_id,
                result["container_id"],
                result["volume_name"],
                tenant_id=tid,
                owner_user_id=user_id,
                role=role,
            )
        except Exception as exc:  # noqa: BLE001 — avoid leaking orphan container/volume
            await self.sandbox.destroy_persistent(result["container_id"], result["volume_name"])
            return {"error": f"Gagal menyimpan state sandbox persisten: {exc}"}

        from infra.sandbox_lifecycle import CURRENT_PERSISTENT_SANDBOX

        CURRENT_PERSISTENT_SANDBOX.set(result["container_id"])
        return {"ok": True, "already_enabled": False, "container_id": result["container_id"]}

    def schema(self) -> dict:
        return {
            "name": "sandbox_persist_enable",
            "description": (
                "Hidupkan sandbox PERSISTEN untuk sesi ini — file & package yang "
                "diinstall lewat code_run akan BERTAHAN antar panggilan code_run "
                "berikutnya (tidak lagi dihapus tiap panggilan). Container di-pause "
                "otomatis saat idle, di-recycle setelah lama tak dipakai. Pakai HANYA "
                "bila proyek benar-benar butuh iterasi kode berulang dengan state yang "
                "harus bertahan (mis. install package sekali, pakai berkali-kali) — "
                "jangan pakai untuk eksekusi kode sekali-jalan biasa."
            ),
            "input_schema": {"type": "object", "properties": {}, "required": []},
        }
