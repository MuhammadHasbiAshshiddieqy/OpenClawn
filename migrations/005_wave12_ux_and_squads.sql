-- Forward idempotent migration (SQLite): team_squads table for saved multi-agent presets.
-- Note: session_turns.meta_json is handled via _COLUMN_MIGRATIONS in infra/database.py.
CREATE TABLE IF NOT EXISTS team_squads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    pattern TEXT NOT NULL DEFAULT 'pipeline',
    participants_json TEXT NOT NULL DEFAULT '["pm","dev"]',
    rounds INTEGER NOT NULL DEFAULT 2,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (tenant_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_team_squads_tenant
    ON team_squads(tenant_id, updated_at DESC);
