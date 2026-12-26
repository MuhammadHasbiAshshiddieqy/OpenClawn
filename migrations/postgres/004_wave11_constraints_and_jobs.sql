-- Forward idempotent migration (PostgreSQL): background_jobs table, webhook dedup index,
-- and legacy PK/UNIQUE constraint upgrades for pre-Wave-9 / pre-Wave-5 databases.
CREATE TABLE IF NOT EXISTS background_jobs (
    job_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    created_at DOUBLE PRECISION NOT NULL,
    started_at DOUBLE PRECISION,
    finished_at DOUBLE PRECISION,
    result_json TEXT,
    error TEXT,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_background_jobs_tenant_created
    ON background_jobs(tenant_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_webhook_events_delivery
    ON webhook_events(trigger_id, delivery_id)
    WHERE status != 'rejected';

-- Upgrade legacy revoked_agent_tokens PK (jti) -> (tenant_id, jti)
DO $$
DECLARE
    pk_name text;
    pk_cols text[];
BEGIN
    SELECT c.conname, array_agg(a.attname::text ORDER BY k.ord)
      INTO pk_name, pk_cols
      FROM pg_constraint c
      JOIN pg_class t ON t.oid = c.conrelid
      JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
      JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
     WHERE t.relname = 'revoked_agent_tokens' AND c.contype = 'p' AND pg_table_is_visible(t.oid)
     GROUP BY c.conname;
    IF pk_name IS NOT NULL AND pk_cols IS DISTINCT FROM ARRAY['tenant_id', 'jti'] THEN
        EXECUTE format('ALTER TABLE revoked_agent_tokens DROP CONSTRAINT %I', pk_name);
        ALTER TABLE revoked_agent_tokens ADD PRIMARY KEY (tenant_id, jti);
    END IF;
END $$;

-- Upgrade legacy memory_embeddings UNIQUE without user_id -> with user_id
DO $$
DECLARE
    uq_name text;
    has_new boolean := false;
    rec record;
BEGIN
    FOR rec IN
        SELECT c.conname, array_agg(a.attname::text ORDER BY k.ord) AS cols
          FROM pg_constraint c
          JOIN pg_class t ON t.oid = c.conrelid
          JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
          JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
         WHERE t.relname = 'memory_embeddings' AND c.contype = 'u' AND pg_table_is_visible(t.oid)
         GROUP BY c.conname
    LOOP
        IF rec.cols = ARRAY['tenant_id', 'role', 'user_id', 'source_kind', 'source_id'] THEN
            has_new := true;
        ELSIF rec.cols = ARRAY['tenant_id', 'role', 'source_kind', 'source_id'] THEN
            uq_name := rec.conname;
        END IF;
    END LOOP;
    IF uq_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE memory_embeddings DROP CONSTRAINT %I', uq_name);
    END IF;
    IF NOT has_new THEN
        ALTER TABLE memory_embeddings
            ADD CONSTRAINT memory_embeddings_tenant_role_user_source_key
            UNIQUE (tenant_id, role, user_id, source_kind, source_id);
    END IF;
END $$;

-- Upgrade legacy vault_secrets PK (key_name) -> (tenant_id, key_name)
ALTER TABLE vault_secrets ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
DO $$
DECLARE
    pk_name text;
    pk_cols text[];
BEGIN
    SELECT c.conname, array_agg(a.attname::text ORDER BY k.ord)
      INTO pk_name, pk_cols
      FROM pg_constraint c
      JOIN pg_class t ON t.oid = c.conrelid
      JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
      JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
     WHERE t.relname = 'vault_secrets' AND c.contype = 'p' AND pg_table_is_visible(t.oid)
     GROUP BY c.conname;
    IF pk_name IS NOT NULL AND pk_cols IS DISTINCT FROM ARRAY['tenant_id', 'key_name'] THEN
        EXECUTE format('ALTER TABLE vault_secrets DROP CONSTRAINT %I', pk_name);
        ALTER TABLE vault_secrets ADD PRIMARY KEY (tenant_id, key_name);
    END IF;
END $$;

-- Upgrade legacy mcp_servers UNIQUE (name) -> (tenant_id, name)
ALTER TABLE mcp_servers ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
DO $$
DECLARE
    uq_name text;
    has_new boolean := false;
    rec record;
BEGIN
    FOR rec IN
        SELECT c.conname, array_agg(a.attname::text ORDER BY k.ord) AS cols
          FROM pg_constraint c
          JOIN pg_class t ON t.oid = c.conrelid
          JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
          JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
         WHERE t.relname = 'mcp_servers' AND c.contype = 'u' AND pg_table_is_visible(t.oid)
         GROUP BY c.conname
    LOOP
        IF rec.cols = ARRAY['tenant_id', 'name'] THEN
            has_new := true;
        ELSIF rec.cols = ARRAY['name'] THEN
            uq_name := rec.conname;
        END IF;
    END LOOP;
    IF uq_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE mcp_servers DROP CONSTRAINT %I', uq_name);
    END IF;
    IF NOT has_new THEN
        ALTER TABLE mcp_servers
            ADD CONSTRAINT mcp_servers_tenant_name_key UNIQUE (tenant_id, name);
    END IF;
END $$;

-- Upgrade legacy custom_tools UNIQUE (name) -> (tenant_id, name)
ALTER TABLE custom_tools ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
DO $$
DECLARE
    uq_name text;
    has_new boolean := false;
    rec record;
BEGIN
    FOR rec IN
        SELECT c.conname, array_agg(a.attname::text ORDER BY k.ord) AS cols
          FROM pg_constraint c
          JOIN pg_class t ON t.oid = c.conrelid
          JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
          JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
         WHERE t.relname = 'custom_tools' AND c.contype = 'u' AND pg_table_is_visible(t.oid)
         GROUP BY c.conname
    LOOP
        IF rec.cols = ARRAY['tenant_id', 'name'] THEN
            has_new := true;
        ELSIF rec.cols = ARRAY['name'] THEN
            uq_name := rec.conname;
        END IF;
    END LOOP;
    IF uq_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE custom_tools DROP CONSTRAINT %I', uq_name);
    END IF;
    IF NOT has_new THEN
        ALTER TABLE custom_tools
            ADD CONSTRAINT custom_tools_tenant_name_key UNIQUE (tenant_id, name);
    END IF;
END $$;
