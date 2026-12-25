-- Forward idempotent migration (PostgreSQL): Wave 9 per-agent isolation columns & indexes
-- for existing PostgreSQL databases upgrading from pre-Wave-9 schemas.
ALTER TABLE session_turns ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE session_turns ADD COLUMN IF NOT EXISTS agent_role TEXT NOT NULL DEFAULT '';
ALTER TABLE session_workspace ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE session_workspace ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT '';
ALTER TABLE session_sandbox_image ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE session_sandbox_image ADD COLUMN IF NOT EXISTS owner_user_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE session_sandbox_image ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT '';
ALTER TABLE session_sandbox_container ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE session_sandbox_container ADD COLUMN IF NOT EXISTS owner_user_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE session_sandbox_container ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT '';
ALTER TABLE vault_secrets ADD COLUMN IF NOT EXISTS allowed_roles_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE task_graphs ADD COLUMN IF NOT EXISTS allowed_tools_json TEXT;
ALTER TABLE task_graphs ADD COLUMN IF NOT EXISTS creator_access_role TEXT;
ALTER TABLE memory_embeddings ADD COLUMN IF NOT EXISTS user_id TEXT NOT NULL DEFAULT 'default';
ALTER TABLE revoked_agent_tokens ADD COLUMN IF NOT EXISTS tenant_id TEXT NOT NULL DEFAULT 'default';
CREATE INDEX IF NOT EXISTS idx_revoked_agent_tokens_tenant
    ON revoked_agent_tokens(tenant_id, revoked_at DESC);
CREATE INDEX IF NOT EXISTS idx_memory_embeddings_lookup
    ON memory_embeddings(tenant_id, role, source_kind);
