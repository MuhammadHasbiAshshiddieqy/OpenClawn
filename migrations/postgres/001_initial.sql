-- migrations/postgres/001_initial.sql
-- PostgreSQL parity schema matching migrations/001_initial.sql (41 tables).

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ===================== MEMORY =====================
CREATE TABLE IF NOT EXISTS memory_l1 (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    role TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(tenant_id, role, key)
);

CREATE TABLE IF NOT EXISTS memory_l2 (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    role TEXT NOT NULL,
    user_id TEXT DEFAULT 'default',
    fact TEXT NOT NULL,
    importance INTEGER DEFAULT 1,
    locale TEXT DEFAULT 'neutral',
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_l2_role ON memory_l2(tenant_id, role, importance DESC);
CREATE INDEX IF NOT EXISTS idx_memory_l2_role_user ON memory_l2(role, user_id, importance DESC);

CREATE TABLE IF NOT EXISTS session_turns (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    session_id TEXT NOT NULL,
    agent_role TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    meta_json TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_session_turns ON session_turns(session_id, id);

CREATE TABLE IF NOT EXISTS session_workspace (
    session_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL DEFAULT '',
    workdir TEXT NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS session_sandbox_image (
    session_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL DEFAULT '',
    image_tag TEXT NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS session_sandbox_container (
    session_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL DEFAULT '',
    container_id TEXT NOT NULL,
    volume_name TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'running',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    last_used_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS chat_sessions (
    session_id TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    title TEXT,
    pinned INTEGER NOT NULL DEFAULT 0,
    tenant_id TEXT DEFAULT 'default',
    owner_user_id TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    deleted_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_chat_sessions_tenant_active
    ON chat_sessions(tenant_id, deleted_at, updated_at DESC);

-- ===================== SKILLS + DECAY =====================
CREATE TABLE IF NOT EXISTS skills (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    role TEXT NOT NULL,
    skill_name TEXT NOT NULL,
    trigger_pattern TEXT,
    skill_content TEXT NOT NULL,
    visibility TEXT DEFAULT 'private',
    status TEXT DEFAULT 'active',
    confidence DOUBLE PRECISION DEFAULT 0.0,
    generator_model TEXT,
    use_count INTEGER DEFAULT 0,
    last_used_at TIMESTAMPTZ,
    decay_score DOUBLE PRECISION DEFAULT 1.0,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    merged_into BIGINT REFERENCES skills(id),
    version INTEGER NOT NULL DEFAULT 1,
    draft_success_count INTEGER NOT NULL DEFAULT 0,
    UNIQUE(tenant_id, role, skill_name)
);
CREATE INDEX IF NOT EXISTS idx_skills_active
    ON skills(tenant_id, role, status, decay_score DESC);

-- ===================== SESSION ARCHIVE (tsvector + GIN) =====================
CREATE TABLE IF NOT EXISTS memory_l4 (
    id BIGSERIAL PRIMARY KEY,
    role TEXT NOT NULL,
    session_id TEXT NOT NULL,
    summary TEXT NOT NULL,
    full_content TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    search_vec TSVECTOR GENERATED ALWAYS AS (
        to_tsvector('simple', COALESCE(summary, '') || ' ' || COALESCE(full_content, ''))
    ) STORED
);
CREATE INDEX IF NOT EXISTS idx_memory_l4_search ON memory_l4 USING GIN(search_vec);
CREATE INDEX IF NOT EXISTS idx_memory_l4_role_session ON memory_l4(role, session_id);

-- ===================== ROUTING AUDIT =====================
CREATE TABLE IF NOT EXISTS routing_events (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    user_id TEXT DEFAULT 'default',
    actor_is_agent INTEGER DEFAULT 1,
    tenant_id TEXT DEFAULT 'default',
    query_text TEXT NOT NULL,
    dim_query_tokens INTEGER,
    dim_has_tech_kw INTEGER,
    dim_needs_multistep INTEGER,
    dim_history_len INTEGER,
    dim_role TEXT,
    dim_has_urgency INTEGER,
    dim_needs_stream INTEGER,
    dim_is_continuation INTEGER,
    dim_soul_upgrade_hit INTEGER,
    dim_has_code_signal INTEGER,
    dim_query_script TEXT,
    dim_language_bumped INTEGER,
    complexity_score INTEGER,
    complexity_label TEXT,
    model_chosen TEXT,
    provider TEXT,
    routing_reason TEXT,
    fallback_used INTEGER DEFAULT 0,
    tokens_in INTEGER,
    tokens_out INTEGER,
    cost_usd DOUBLE PRECISION,
    latency_ms INTEGER,
    had_correction INTEGER DEFAULT 0,
    correction_detail TEXT,
    evidence_json TEXT,
    human_feedback INTEGER,
    agent_identity TEXT,
    task_id TEXT,
    node_id TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_routing_label ON routing_events(complexity_label, had_correction);
CREATE INDEX IF NOT EXISTS idx_routing_agent_identity ON routing_events(role, agent_identity);

-- ===================== ROLE HANDOFFS =====================
CREATE TABLE IF NOT EXISTS role_handoffs (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    session_id TEXT NOT NULL,
    from_role TEXT NOT NULL,
    to_role TEXT NOT NULL,
    task_input TEXT NOT NULL,
    contract_name TEXT NOT NULL,
    output_json TEXT,
    validation_ok INTEGER DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_role_handoffs_tenant ON role_handoffs(tenant_id, id DESC);

-- ===================== APPROVAL LOG =====================
CREATE TABLE IF NOT EXISTS approval_log (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    tool_input TEXT,
    decision TEXT,
    approval_id TEXT,
    tenant_id TEXT DEFAULT 'default',
    owner_user_id TEXT,
    agent_identity TEXT,
    task_id TEXT,
    node_id TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_approval_id ON approval_log(approval_id);

-- ===================== AUDIT CHAIN (append-only) =====================
CREATE TABLE IF NOT EXISTS audit_chain (
    id BIGSERIAL PRIMARY KEY,
    entry_type TEXT NOT NULL,
    ref_table TEXT,
    ref_id BIGINT,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    record_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_chain_ref ON audit_chain(ref_table, ref_id);

CREATE OR REPLACE FUNCTION fn_block_audit_chain_update()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_chain append-only: UPDATE not permitted';
END;
$$;

DROP TRIGGER IF EXISTS trg_append_only_audit_chain ON audit_chain;
CREATE TRIGGER trg_append_only_audit_chain
BEFORE UPDATE ON audit_chain
FOR EACH ROW EXECUTE FUNCTION fn_block_audit_chain_update();

CREATE OR REPLACE FUNCTION fn_enforce_retention_180d()
RETURNS TRIGGER LANGUAGE plpgsql AS $$
BEGIN
    IF (EXTRACT(EPOCH FROM (NOW() - OLD.created_at::timestamptz)) / 86400.0) < 180 THEN
        RAISE EXCEPTION 'retention: row is < 180 days old (EU AI Act Article 12)';
    END IF;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS trg_retention_routing_events ON routing_events;
CREATE TRIGGER trg_retention_routing_events
BEFORE DELETE ON routing_events
FOR EACH ROW EXECUTE FUNCTION fn_enforce_retention_180d();

DROP TRIGGER IF EXISTS trg_retention_approval_log ON approval_log;
CREATE TRIGGER trg_retention_approval_log
BEFORE DELETE ON approval_log
FOR EACH ROW EXECUTE FUNCTION fn_enforce_retention_180d();

DROP TRIGGER IF EXISTS trg_retention_audit_chain ON audit_chain;
CREATE TRIGGER trg_retention_audit_chain
BEFORE DELETE ON audit_chain
FOR EACH ROW EXECUTE FUNCTION fn_enforce_retention_180d();

-- ===================== APP SETTINGS / CALIBRATION / TELEMETRY =====================
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS calibration_log (
    id BIGSERIAL PRIMARY KEY,
    old_offset INTEGER NOT NULL,
    new_offset INTEGER NOT NULL,
    reason TEXT,
    source TEXT DEFAULT 'manual',
    active INTEGER DEFAULT 1,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_calibration_active ON calibration_log(active);

CREATE TABLE IF NOT EXISTS tool_invocations (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    user_id TEXT DEFAULT 'default',
    actor_is_agent INTEGER DEFAULT 1,
    tenant_id TEXT DEFAULT 'default',
    tool_name TEXT NOT NULL,
    outcome TEXT NOT NULL,
    latency_ms INTEGER,
    task_id TEXT,
    node_id TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_tool_invocations ON tool_invocations(tool_name, outcome);

CREATE TABLE IF NOT EXISTS crystallization_log (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    role TEXT NOT NULL,
    skill_name TEXT NOT NULL,
    generator_model TEXT,
    evaluator_model TEXT,
    confidence INTEGER,
    critical_gaps INTEGER,
    status TEXT NOT NULL,
    reasoning TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_crystallization_role ON crystallization_log(role, status);
CREATE INDEX IF NOT EXISTS idx_crystallization_tenant ON crystallization_log(tenant_id, id DESC);

CREATE TABLE IF NOT EXISTS conversations (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    session_id TEXT NOT NULL,
    pattern TEXT NOT NULL,
    participants TEXT,
    initial_message TEXT,
    transcript_json TEXT NOT NULL,
    turns INTEGER DEFAULT 0,
    end_reason TEXT,
    cost_usd DOUBLE PRECISION DEFAULT 0.0,
    owner_user_id TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_conversations_session ON conversations(session_id);
CREATE INDEX IF NOT EXISTS idx_conversations_tenant_id ON conversations(tenant_id, id DESC);

CREATE TABLE IF NOT EXISTS agent_todos (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    content TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_agent_todos_session ON agent_todos(session_id, position);

CREATE TABLE IF NOT EXISTS task_graphs (
    id TEXT PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    goal TEXT,
    owner_user_id TEXT,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    allowed_tools_json TEXT,
    creator_access_role TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_task_graphs_tenant_created ON task_graphs(tenant_id, created_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS task_nodes (
    id BIGSERIAL PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES task_graphs(id),
    node_id TEXT NOT NULL,
    role TEXT NOT NULL,
    prompt TEXT NOT NULL,
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    result_summary TEXT,
    error TEXT,
    session_id TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(task_id, node_id)
);
CREATE INDEX IF NOT EXISTS idx_task_nodes_task ON task_nodes(task_id);

CREATE TABLE IF NOT EXISTS agent_blockers (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    summary TEXT NOT NULL,
    detail TEXT,
    severity TEXT NOT NULL DEFAULT 'medium',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    resolved_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_agent_blockers_status ON agent_blockers(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_agent_blockers_tenant_status ON agent_blockers(tenant_id, status, id DESC);

CREATE TABLE IF NOT EXISTS autopilots (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    prompt TEXT NOT NULL,
    interval_sec INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_run_at TIMESTAMPTZ,
    next_run_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_autopilots_due ON autopilots(enabled, next_run_at);
CREATE INDEX IF NOT EXISTS idx_autopilots_tenant ON autopilots(tenant_id, id DESC);

CREATE TABLE IF NOT EXISTS autopilot_runs (
    id BIGSERIAL PRIMARY KEY,
    autopilot_id BIGINT NOT NULL,
    session_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    output TEXT,
    proposals INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_autopilot_runs ON autopilot_runs(autopilot_id, id DESC);

CREATE TABLE IF NOT EXISTS curation_log (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    role TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'applied',
    winner_id BIGINT,
    loser_ids TEXT,
    similarity DOUBLE PRECISION,
    judge_confidence INTEGER,
    merged_content TEXT,
    reasoning TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_curation_role ON curation_log(role, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_curation_tenant ON curation_log(tenant_id, id DESC);

CREATE TABLE IF NOT EXISTS skill_versions (
    id BIGSERIAL PRIMARY KEY,
    skill_id BIGINT NOT NULL REFERENCES skills(id),
    version INTEGER NOT NULL,
    skill_content TEXT NOT NULL,
    reason TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_skill_versions_skill ON skill_versions(skill_id, version DESC);

CREATE TABLE IF NOT EXISTS skill_usage_pending (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    skill_ids TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_skill_usage_pending ON skill_usage_pending(session_id, resolved, id DESC);

CREATE TABLE IF NOT EXISTS user_model (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT DEFAULT 'default',
    role TEXT NOT NULL,
    user_id TEXT DEFAULT 'default',
    version INTEGER NOT NULL DEFAULT 1,
    profile TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_user_model_role ON user_model(role, active, version DESC);
CREATE INDEX IF NOT EXISTS idx_user_model_role_user ON user_model(role, user_id, active, version DESC);
CREATE INDEX IF NOT EXISTS idx_user_model_tenant_role_user ON user_model(tenant_id, role, user_id, active, version DESC);

CREATE TABLE IF NOT EXISTS mcp_servers (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    transport TEXT NOT NULL,
    command TEXT,
    url TEXT,
    env TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(tenant_id, name)
);
CREATE INDEX IF NOT EXISTS idx_mcp_servers_tenant ON mcp_servers(tenant_id, id DESC);

CREATE TABLE IF NOT EXISTS agent_events (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_agent_events_session ON agent_events(session_id, turn_index);

CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    subject TEXT NOT NULL,
    email TEXT,
    name TEXT,
    access_role TEXT NOT NULL DEFAULT 'member',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    last_login_at TIMESTAMPTZ,
    UNIQUE(tenant_id, subject)
);
CREATE INDEX IF NOT EXISTS idx_users_tenant ON users(tenant_id);

CREATE TABLE IF NOT EXISTS custom_tools (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    method TEXT NOT NULL DEFAULT 'GET',
    url_template TEXT NOT NULL,
    headers_json TEXT NOT NULL DEFAULT '{}',
    body_template TEXT DEFAULT '',
    params_schema_json TEXT NOT NULL DEFAULT '{"type":"object","properties":{}}',
    allowed_roles_json TEXT NOT NULL DEFAULT '["dev"]',
    timeout_sec INTEGER NOT NULL DEFAULT 20,
    requires_approval INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(tenant_id, name)
);
CREATE INDEX IF NOT EXISTS idx_custom_tools_tenant ON custom_tools(tenant_id, id DESC);

CREATE TABLE IF NOT EXISTS vault_secrets (
    tenant_id TEXT NOT NULL DEFAULT 'default',
    key_name TEXT NOT NULL,
    ciphertext TEXT NOT NULL,
    description TEXT DEFAULT '',
    allowed_roles_json TEXT NOT NULL DEFAULT '[]',
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (tenant_id, key_name)
);

-- ===================== TRAJECTORY EVAL RUNS (Q1 2027) =====================
CREATE TABLE IF NOT EXISTS eval_runs (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    suite_name TEXT NOT NULL,
    total_cases INTEGER NOT NULL DEFAULT 0,
    passed_cases INTEGER NOT NULL DEFAULT 0,
    pass_rate DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    avg_latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    total_cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    results_json TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_eval_runs_tenant ON eval_runs(tenant_id, id DESC);

-- ===================== DURABLE RUN CHECKPOINTS (Q2 2027) =====================
CREATE TABLE IF NOT EXISTS run_checkpoints (
    run_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL DEFAULT 'default',
    prompt TEXT NOT NULL,
    hop_index INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    messages_json TEXT NOT NULL DEFAULT '[]',
    idempotency_keys_json TEXT NOT NULL DEFAULT '{}',
    turn_json TEXT NOT NULL DEFAULT '{}',
    error TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_run_checkpoints_status ON run_checkpoints(tenant_id, status, updated_at DESC);

-- ===================== SIGNED WEBHOOK TRIGGERS (Q2 2027) =====================
CREATE TABLE IF NOT EXISTS webhook_triggers (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'generic',
    role TEXT NOT NULL,
    prompt_template TEXT NOT NULL,
    secret_vault_key TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_triggered_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_webhook_triggers_tenant ON webhook_triggers(tenant_id, enabled);

CREATE TABLE IF NOT EXISTS webhook_events (
    id BIGSERIAL PRIMARY KEY,
    trigger_id BIGINT NOT NULL REFERENCES webhook_triggers(id),
    tenant_id TEXT NOT NULL DEFAULT 'default',
    delivery_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    status TEXT NOT NULL,
    session_id TEXT,
    proposals INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_webhook_events_trigger ON webhook_events(trigger_id, id DESC);

-- ===================== HYBRID LOCAL MEMORY EMBEDDINGS (Q4 2027) =====================
CREATE TABLE IF NOT EXISTS memory_embeddings (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    role TEXT NOT NULL,
    user_id TEXT NOT NULL DEFAULT 'default',
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    text_preview TEXT NOT NULL,
    vector_json TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(tenant_id, role, user_id, source_kind, source_id)
);
CREATE INDEX IF NOT EXISTS idx_memory_embeddings_lookup ON memory_embeddings(tenant_id, role, source_kind);

-- ===================== REVOKED NHI AGENT TOKENS (Q3 2027) =====================
CREATE TABLE IF NOT EXISTS revoked_agent_tokens (
    jti TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    role TEXT,
    revoked_by TEXT,
    expires_at INTEGER,
    revoked_at TIMESTAMPTZ DEFAULT NOW(),
    PRIMARY KEY (tenant_id, jti)
);
CREATE INDEX IF NOT EXISTS idx_revoked_agent_tokens_tenant
    ON revoked_agent_tokens(tenant_id, revoked_at DESC);

-- ===================== COMPOSITE PERFORMANCE INDEXES (Loop 7/10) =====================
CREATE INDEX IF NOT EXISTS idx_routing_tenant_created
    ON routing_events(tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_routing_tenant_id
    ON routing_events(tenant_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_routing_task_id
    ON routing_events(task_id);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_tenant_id
    ON tool_invocations(tenant_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_tool_invocations_task_id
    ON tool_invocations(task_id);
CREATE INDEX IF NOT EXISTS idx_approval_tenant_decision_id
    ON approval_log(tenant_id, decision, id DESC);
CREATE INDEX IF NOT EXISTS idx_approval_task_id
    ON approval_log(task_id);
CREATE INDEX IF NOT EXISTS idx_task_graphs_owner_created
    ON task_graphs(owner_user_id, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_conversations_owner_id
    ON conversations(owner_user_id, id DESC);

-- ===================== SAVED PROMPT TEMPLATES (v1.1) =====================
CREATE TABLE IF NOT EXISTS prompt_templates (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    owner_user_id TEXT,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(tenant_id, slug)
);
CREATE INDEX IF NOT EXISTS idx_prompt_templates_tenant
    ON prompt_templates(tenant_id, updated_at DESC);

-- ===================== OUTBOUND NOTIFICATION WEBHOOKS (v1.1) =====================
CREATE TABLE IF NOT EXISTS notification_webhooks (
    id BIGSERIAL PRIMARY KEY,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    name TEXT NOT NULL,
    channel_type TEXT NOT NULL DEFAULT 'generic',
    url TEXT NOT NULL,
    events_json TEXT NOT NULL DEFAULT '["approval_pending","kill_switch","budget_alert","autopilot_proposal"]',
    secret_vault_key TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    last_status TEXT,
    last_error TEXT,
    last_sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_notification_webhooks_tenant
    ON notification_webhooks(tenant_id, id DESC);

-- ===================== VERSIONED FORWARD MIGRATIONS (v1.1.0) =====================
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ===================== BACKGROUND JOBS & WEBHOOK DEDUP (v1.1.1) =====================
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

-- ===================== TEAM SQUADS (v1.2.0) =====================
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
