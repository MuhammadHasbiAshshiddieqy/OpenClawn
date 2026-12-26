-- Forward idempotent migration (SQLite): owner_user_id index on team_squads.
-- Note: team_squads.owner_user_id column is added via _ADDED_COLUMNS in infra/database.py.
CREATE INDEX IF NOT EXISTS idx_team_squads_owner ON team_squads(tenant_id, owner_user_id);
