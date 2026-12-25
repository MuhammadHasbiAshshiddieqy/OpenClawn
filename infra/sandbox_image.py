"""Sandbox image aktif per-sesi (§ Prioritas 8.3, sandbox proyek besar/kompleks).

Sama pola `infra/workspace.py` (`CURRENT_WORKSPACE_ROOT`/`SessionWorkspaceStore`):
`tools/sandbox.py::DockerSandbox` selalu membaca `SANDBOX_IMAGE` dasar via modul
ini, TANPA perlu tahu `session_id` — `ContextVar` diisi `AgentLoop.run()` di awal
turn (dipulihkan dari DB via `SessionSandboxImageStore`, lintas turn maupun
restart server), sama arsitektur dengan folder kerja adaptif. Menghindari
mengubah signature `Tool.execute()` demi ini (alasan sama persis, lihat
docstring modul `infra/workspace.py`).
"""

import contextvars

from infra.database import DatabaseManager
from infra.tenant import current_tenant_id

# None → pakai SANDBOX_IMAGE dasar (perilaku lama, tak ada perubahan). Diisi
# AgentLoop.run() dari session_sandbox_image (kalau sesi ini pernah sukses
# menjalankan tool build_sandbox_image, § Prioritas 8.3) sebelum tool loop berjalan.
CURRENT_SANDBOX_IMAGE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "CURRENT_SANDBOX_IMAGE", default=None
)


def effective_sandbox_image(default_image: str) -> str:
    """`CURRENT_SANDBOX_IMAGE` bila diset (image proyek untuk sesi ini, dari
    `build_sandbox_image`), kalau tidak `default_image` (`SANDBOX_IMAGE` dasar)."""
    override = CURRENT_SANDBOX_IMAGE.get()
    return override if override else default_image


class SessionSandboxImageStore:
    """Image sandbox proyek AKTIF per-sesi, tersimpan di DB (bukan cuma
    ContextVar yang mati begitu turn selesai) — pola sama `SessionWorkspaceStore`.
    Satu baris per `session_id` (UPSERT): image aktif SEKARANG, bukan riwayat build.
    """

    def __init__(self, db: DatabaseManager):
        self.db = db

    async def get(
        self,
        session_id: str,
        *,
        tenant_id: str | None = None,
        owner_user_id: str | None = None,
        role: str | None = None,
    ) -> str | None:
        tid = current_tenant_id(tenant_id)
        row = await self.db.fetchone(
            "SELECT image_tag, tenant_id, owner_user_id, role FROM session_sandbox_image WHERE session_id=?",
            (session_id,),
        )
        if not row:
            return None
        row_tid = (row.get("tenant_id") or "default").strip() or "default"
        if row_tid != tid:
            return None
        row_owner = (row.get("owner_user_id") or "default").strip() or "default"
        if owner_user_id and row_owner != "default" and row_owner != owner_user_id:
            return None
        row_role = (row.get("role") or "").strip()
        if role and row_role and row_role != role:
            return None
        return row["image_tag"]

    async def set(
        self,
        session_id: str,
        image_tag: str,
        *,
        tenant_id: str | None = None,
        owner_user_id: str = "default",
        role: str = "",
    ) -> None:
        tid = current_tenant_id(tenant_id)
        await self.db.execute(
            """INSERT INTO session_sandbox_image
               (session_id, tenant_id, owner_user_id, role, image_tag)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(session_id) DO UPDATE SET
                   image_tag=excluded.image_tag,
                   tenant_id=excluded.tenant_id,
                   owner_user_id=excluded.owner_user_id,
                   role=CASE WHEN session_sandbox_image.role='' THEN excluded.role ELSE session_sandbox_image.role END,
                   updated_at=CURRENT_TIMESTAMP
               WHERE session_sandbox_image.tenant_id=excluded.tenant_id""",
            (session_id, tid, (owner_user_id or "default"), (role or ""), image_tag),
        )

    async def delete(self, session_id: str, *, tenant_id: str | None = None) -> None:
        if tenant_id is not None:
            await self.db.execute(
                "DELETE FROM session_sandbox_image WHERE session_id=? AND tenant_id=?",
                (session_id, current_tenant_id(tenant_id)),
            )
            return
        await self.db.execute("DELETE FROM session_sandbox_image WHERE session_id=?", (session_id,))
