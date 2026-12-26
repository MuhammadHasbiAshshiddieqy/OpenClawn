-- Forward idempotent migration (PostgreSQL): session_turns.meta_json & team_squads presets.
ALTER TABLE session_turns ADD COLUMN IF NOT EXISTS meta_json TEXT;
CREATE TABLE IF NOT EXISTS team_squads (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT,
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    pattern TEXT NOT NULL DEFAULT 'pipeline',
    participants_json TEXT NOT NULL DEFAULT '["pm","dev"]',
    rounds INTEGER NOT NULL DEFAULT 2,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE (tenant_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_team_squads_tenant
    ON team_squads(tenant_id, updated_at DESC);
