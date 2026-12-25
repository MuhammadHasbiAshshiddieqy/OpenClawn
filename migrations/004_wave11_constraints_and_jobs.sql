-- Forward idempotent migration (SQLite): background_jobs table & webhook delivery dedup index.
CREATE TABLE IF NOT EXISTS background_jobs (
    job_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    result_json TEXT,
    error TEXT,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_background_jobs_tenant_created
    ON background_jobs(tenant_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_webhook_events_delivery
    ON webhook_events(trigger_id, delivery_id)
    WHERE status != 'rejected';
