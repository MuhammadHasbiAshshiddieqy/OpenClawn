-- Forward idempotent migration (PostgreSQL): owner_user_id column & index on team_squads.
ALTER TABLE team_squads ADD COLUMN IF NOT EXISTS owner_user_id TEXT;
CREATE INDEX IF NOT EXISTS idx_team_squads_owner ON team_squads(tenant_id, owner_user_id);
