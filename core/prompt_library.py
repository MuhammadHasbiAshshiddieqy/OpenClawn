"""Saved prompt template library with tenant scoping and Shield injection check."""

import re

from infra.database import DatabaseManager
from infra.tenant import current_tenant_id
from security.shield import Shield

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
MAX_TITLE_CHARS = 80
MAX_CONTENT_CHARS = 8000


class PromptTemplateStore:
    """Tenant-scoped CRUD store for reusable chat prompt templates."""

    def __init__(self, db: DatabaseManager, tenant_id: str | None = None):
        self.db = db
        self.tenant_id = current_tenant_id(tenant_id)

    async def list_all(
        self,
        limit: int = 100,
        owner_user_id: str | None = None,
        strict_ownership: bool = False,
    ) -> list[dict]:
        clauses = ["tenant_id=?"]
        params: list[object] = [self.tenant_id]
        if owner_user_id is not None:
            if strict_ownership:
                clauses.append("owner_user_id=?")
                params.append(owner_user_id)
            else:
                clauses.append("(owner_user_id IS NULL OR owner_user_id=?)")
                params.append(owner_user_id)
        params.append(limit)
        sql = (
            "SELECT id, tenant_id, owner_user_id, slug, title, role, content, "
            f"created_at, updated_at FROM prompt_templates WHERE {' AND '.join(clauses)} "
            "ORDER BY updated_at DESC, id DESC LIMIT ?"
        )
        rows = await self.db.fetchall(sql, tuple(params))
        return [dict(r) for r in rows]

    async def get_by_slug(self, slug: str) -> dict | None:
        clean = (slug or "").strip().lower()
        row = await self.db.fetchone(
            "SELECT id, tenant_id, owner_user_id, slug, title, role, content, "
            "created_at, updated_at FROM prompt_templates WHERE tenant_id=? AND slug=?",
            (self.tenant_id, clean),
        )
        return dict(row) if row else None

    async def create(
        self,
        slug: str,
        title: str,
        content: str,
        role: str = "",
        owner_user_id: str | None = None,
    ) -> dict:
        clean_slug = (slug or "").strip().lower()
        if not SLUG_RE.match(clean_slug):
            raise ValueError("Slug must match [a-z0-9][a-z0-9_-]{1,39}")
        clean_title = (title or "").strip()[:MAX_TITLE_CHARS]
        if not clean_title:
            raise ValueError("Title is required")
        clean_content = (content or "").strip()
        if not clean_content:
            raise ValueError("Prompt content is required")
        if len(clean_content) > MAX_CONTENT_CHARS:
            raise ValueError(f"Prompt content exceeds {MAX_CONTENT_CHARS} chars")
        ok, reason = Shield.scan_input(clean_content)
        if not ok:
            raise ValueError(reason or "Prompt blocked by Shield")
        clean_role = (role or "").strip().lower()[:32]
        if await self.get_by_slug(clean_slug) is not None:
            raise ValueError(f"Prompt slug '{clean_slug}' already exists")
        try:
            cur = await self.db.execute(
                "INSERT INTO prompt_templates (tenant_id, owner_user_id, slug, title, role, content) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (self.tenant_id, owner_user_id, clean_slug, clean_title, clean_role, clean_content),
            )
        except Exception as exc:
            if "unique" in str(exc).lower():
                raise ValueError(f"Prompt slug '{clean_slug}' already exists") from exc
            raise
        row = await self.db.fetchone(
            "SELECT id, tenant_id, owner_user_id, slug, title, role, content, "
            "created_at, updated_at FROM prompt_templates WHERE id=? AND tenant_id=?",
            (cur.lastrowid, self.tenant_id),
        )
        return dict(row) if row else {}

    async def delete(
        self,
        template_id: int,
        owner_user_id: str | None = None,
        is_admin: bool = True,
        strict_ownership: bool = False,
    ) -> bool:
        row = await self.db.fetchone(
            "SELECT id, owner_user_id FROM prompt_templates WHERE id=? AND tenant_id=?",
            (template_id, self.tenant_id),
        )
        if row is None:
            return False
        if not is_admin:
            row_owner = row.get("owner_user_id")
            if strict_ownership and row_owner != owner_user_id:
                return False
            if row_owner not in (None, owner_user_id):
                return False
        await self.db.execute(
            "DELETE FROM prompt_templates WHERE id=? AND tenant_id=?",
            (template_id, self.tenant_id),
        )
        return True
