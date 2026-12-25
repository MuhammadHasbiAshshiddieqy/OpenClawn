-- Forward idempotent migration (PostgreSQL): ensure index on schema_migrations(applied_at).
CREATE INDEX IF NOT EXISTS idx_schema_migrations_applied
    ON schema_migrations(applied_at);
