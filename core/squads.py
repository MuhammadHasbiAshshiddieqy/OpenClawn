"""Saved multi-agent Squad Presets (Orca-style reusable Pipeline/Debate/Orchestrator teams)."""

from __future__ import annotations

import json
import re

from infra.database import DatabaseManager
from infra.tenant import current_tenant_id
from roles.registry import available_roles

SQUAD_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
VALID_PATTERNS = frozenset({"pipeline", "debate", "orchestrator"})

BUILTIN_SQUADS: tuple[dict, ...] = (
    {
        "slug": "feature-delivery",
        "name": "Feature Delivery",
        "description": "PM breaks down requirements, Dev implements, QA verifies.",
        "pattern": "pipeline",
        "participants": ["pm", "dev", "qa"],
        "rounds": 1,
        "is_builtin": True,
    },
    {
        "slug": "security-review",
        "name": "Security Review",
        "description": "Dev & Security debate threat models and mitigations.",
        "pattern": "debate",
        "participants": ["dev", "security"],
        "rounds": 2,
        "is_builtin": True,
    },
    {
        "slug": "architecture-council",
        "name": "Architecture Council",
        "description": "PM coordinates Dev, Data, and Security specialists.",
        "pattern": "orchestrator",
        "participants": ["pm", "dev", "data", "security"],
        "rounds": 1,
        "is_builtin": True,
    },
)
_BUILTIN_SLUGS = frozenset(s["slug"] for s in BUILTIN_SQUADS)


def _slugify(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower())
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-_")
    return cleaned[:32]


class SquadStore:
    """Tenant-scoped CRUD store for reusable multi-agent squads."""

    def __init__(self, db: DatabaseManager, tenant_id: str | None = None):
        self.db = db
        self._tenant_id = tenant_id

    def _tid(self, tenant_id: str | None = None) -> str:
        return current_tenant_id(tenant_id if tenant_id is not None else self._tenant_id)

    async def list_squads(self, tenant_id: str | None = None) -> list[dict]:
        tid = self._tid(tenant_id)
        out = [dict(s, participants=list(s["participants"])) for s in BUILTIN_SQUADS]
        try:
            rows = await self.db.fetchall(
                "SELECT slug, name, description, pattern, participants_json, rounds "
                "FROM team_squads WHERE tenant_id=? ORDER BY updated_at DESC, slug ASC",
                (tid,),
            )
        except Exception:  # noqa: BLE001 — fail-soft if legacy DB lacks table
            return out
        for r in rows:
            try:
                parts = json.loads(r.get("participants_json") or "[]")
                if not isinstance(parts, list):
                    parts = []
            except (TypeError, json.JSONDecodeError):
                parts = []
            out.append(
                {
                    "slug": str(r["slug"]),
                    "name": str(r["name"]),
                    "description": str(r.get("description") or ""),
                    "pattern": str(r.get("pattern") or "pipeline"),
                    "participants": [str(p) for p in parts if str(p).strip()],
                    "rounds": max(1, min(5, int(r.get("rounds") or 1))),
                    "is_builtin": False,
                }
            )
        return out

    async def save_squad(
        self,
        *,
        name: str,
        slug: str = "",
        description: str = "",
        pattern: str = "pipeline",
        participants: list[str],
        rounds: int = 2,
        tenant_id: str | None = None,
        owner_user_id: str | None = None,
        is_admin: bool = True,
    ) -> dict:
        tid = self._tid(tenant_id)
        clean_name = (name or "").strip()[:48]
        if not clean_name:
            raise ValueError("Squad name is required")
        clean_slug = _slugify(slug or clean_name)
        if not SQUAD_SLUG_RE.match(clean_slug):
            raise ValueError("Invalid squad slug (use 2-32 lowercase letters, digits, '-' or '_')")
        if clean_slug in _BUILTIN_SLUGS:
            raise ValueError(f"Built-in squad '{clean_slug}' cannot be overwritten")
        clean_pattern = (pattern or "pipeline").strip().lower()
        if clean_pattern not in VALID_PATTERNS:
            raise ValueError(f"Invalid pattern '{clean_pattern}'")
        allowed_roles = available_roles()
        clean_parts: list[str] = []
        for p in participants or []:
            role = str(p).strip().lower()
            if role and role in allowed_roles and role not in clean_parts:
                clean_parts.append(role)
        min_parts = 2 if clean_pattern in ("debate", "orchestrator") else 1
        if len(clean_parts) < min_parts:
            raise ValueError(
                f"Pattern '{clean_pattern}' requires at least {min_parts} valid role(s)"
            )
        clean_rounds = max(1, min(5, int(rounds or 1)))
        clean_desc = (description or "").strip()[:140]
        existing = await self.db.fetchone(
            "SELECT owner_user_id FROM team_squads WHERE tenant_id=? AND slug=?",
            (tid, clean_slug),
        )
        if existing is not None and not is_admin:
            existing_owner = existing.get("owner_user_id")
            if existing_owner is None or not owner_user_id or str(existing_owner) != owner_user_id:
                raise PermissionError(f"Forbidden: cannot overwrite squad '{clean_slug}'")
        await self.db.execute(
            """INSERT INTO team_squads
                   (tenant_id, owner_user_id, slug, name, description, pattern, participants_json, rounds, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(tenant_id, slug) DO UPDATE SET
                   owner_user_id=COALESCE(team_squads.owner_user_id, excluded.owner_user_id),
                   name=excluded.name,
                   description=excluded.description,
                   pattern=excluded.pattern,
                   participants_json=excluded.participants_json,
                   rounds=excluded.rounds,
                   updated_at=CURRENT_TIMESTAMP""",
            (
                tid,
                owner_user_id,
                clean_slug,
                clean_name,
                clean_desc,
                clean_pattern,
                json.dumps(clean_parts),
                clean_rounds,
            ),
        )
        return {
            "slug": clean_slug,
            "name": clean_name,
            "description": clean_desc,
            "pattern": clean_pattern,
            "participants": clean_parts,
            "rounds": clean_rounds,
            "is_builtin": False,
        }

    async def delete_squad(
        self,
        slug: str,
        tenant_id: str | None = None,
        *,
        owner_user_id: str | None = None,
        is_admin: bool = True,
    ) -> bool:
        tid = self._tid(tenant_id)
        clean_slug = (slug or "").strip().lower()
        if clean_slug in _BUILTIN_SLUGS:
            raise ValueError(f"Built-in squad '{clean_slug}' cannot be deleted")
        if not SQUAD_SLUG_RE.match(clean_slug):
            return False
        existing = await self.db.fetchone(
            "SELECT owner_user_id FROM team_squads WHERE tenant_id=? AND slug=?",
            (tid, clean_slug),
        )
        if existing is None:
            return False
        if not is_admin:
            existing_owner = existing.get("owner_user_id")
            if existing_owner is None or not owner_user_id or str(existing_owner) != owner_user_id:
                raise PermissionError(f"Forbidden: cannot delete squad '{clean_slug}'")
        cur = await self.db.execute(
            "DELETE FROM team_squads WHERE tenant_id=? AND slug=?",
            (tid, clean_slug),
        )
        return bool(cur.rowcount)
