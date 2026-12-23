-- Authoritative SQLite Schema (12 tables, ADR-0003, ADR-0007 & ADR-0009)
--
-- Applied with CREATE TABLE IF NOT EXISTS on every store open, so new tables and
-- indexes also reach databases created by earlier schema releases. New *columns* on
-- existing tables (jobs.submitted_by_user_id, assets.owner_user_id) are added by the
-- store's idempotent upgrade step instead, which also creates those columns' indexes;
-- see wsim/store/identity.py.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS assets (
    asset_id TEXT NOT NULL,
    version TEXT NOT NULL,
    kind TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    uri TEXT NOT NULL,
    schema_version TEXT NOT NULL DEFAULT '1.0',
    has_ref_signal_s INTEGER NOT NULL DEFAULT 0,
    has_noise_plus_interference INTEGER NOT NULL DEFAULT 0,
    has_full_psd INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL,
    -- The user the asset belongs to (the Web Console's uploader); NULL for an asset
    -- ingested from the command line, which belongs to the Administrators. Added to
    -- databases from earlier schema releases by the store's upgrade step, like
    -- jobs.submitted_by_user_id.
    owner_user_id TEXT REFERENCES users(user_id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (asset_id, version)
);

CREATE TABLE IF NOT EXISTS presets (
    preset_id TEXT NOT NULL,
    version TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    spec_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (preset_id, version)
);

CREATE TABLE IF NOT EXISTS plugins (
    plugin_id TEXT NOT NULL,
    version TEXT NOT NULL,
    kind TEXT NOT NULL,
    engine_cap_api TEXT NOT NULL,
    deps_lock_hash TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (plugin_id, version)
);

CREATE TABLE IF NOT EXISTS materialization_cache (
    cache_key_sha256 TEXT PRIMARY KEY,
    plugin_id TEXT NOT NULL,
    plugin_version TEXT NOT NULL,
    ir_id TEXT NOT NULL,
    ir_kind TEXT NOT NULL,
    ir_schema_version TEXT NOT NULL DEFAULT '1.0',
    artifact_sha256 TEXT NOT NULL,
    uri TEXT NOT NULL,
    hardware_profile TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (plugin_id, plugin_version) REFERENCES plugins(plugin_id, version)
);

CREATE TABLE IF NOT EXISTS build_plans (
    build_plan_digest TEXT PRIMARY KEY,
    scenario_id TEXT NOT NULL,
    scenario_digest TEXT NOT NULL,
    engine_cap_api TEXT NOT NULL,
    confidence_level TEXT NOT NULL,
    plan_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS experiments (
    experiment_id TEXT PRIMARY KEY,
    scenario_ref TEXT NOT NULL,
    status TEXT NOT NULL,
    baseline_run_id TEXT,
    spec_json TEXT NOT NULL,
    -- The user the experiment belongs to (whose job produced it); NULL for an
    -- experiment recorded before the console existed, which belongs to the
    -- Administrators. Added to databases from earlier schema releases by the
    -- store's upgrade step, like jobs.submitted_by_user_id.
    submitted_by_user_id TEXT REFERENCES users(user_id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    build_plan_digest TEXT NOT NULL,
    experiment_id TEXT,
    parent_run_id TEXT,
    cpu_arch TEXT NOT NULL,
    gpu_model TEXT,
    cuda_version TEXT,
    replay_mode TEXT NOT NULL,
    status TEXT NOT NULL,
    termination_reason TEXT NOT NULL,
    confidence_level TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (build_plan_digest) REFERENCES build_plans(build_plan_digest),
    FOREIGN KEY (experiment_id) REFERENCES experiments(experiment_id),
    FOREIGN KEY (parent_run_id) REFERENCES runs(run_id)
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    job_kind TEXT NOT NULL,
    target_ref_id TEXT NOT NULL DEFAULT '',
    submitted_host TEXT NOT NULL DEFAULT 'local',
    status TEXT NOT NULL,
    error_code TEXT,
    result_json TEXT NOT NULL DEFAULT '{}',
    submitted_by_user_id TEXT REFERENCES users(user_id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Identity for the authenticated Web Console (ADR-0010). Accounts are created by an
-- Administrator; usernames are unique without regard to case. Records are never
-- deleted: users are deactivated, tokens and sessions are revoked.
CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS access_tokens (
    token_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    last_used_at TEXT,
    revoked_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    FOREIGN KEY (user_id) REFERENCES users(user_id)
);

-- Append-only log of security-relevant actions. Enforced by the two triggers below.
-- user_id deliberately has no foreign key: a failed sign-in may name the user that
-- was tried, which need not exist (or name no user at all).
CREATE TABLE IF NOT EXISTS audit_records (
    record_id INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    user_id TEXT,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TRIGGER IF NOT EXISTS audit_records_no_update
BEFORE UPDATE ON audit_records
BEGIN
    SELECT RAISE(ABORT, 'audit_records is append-only: UPDATE is not permitted');
END;

CREATE TRIGGER IF NOT EXISTS audit_records_no_delete
BEFORE DELETE ON audit_records
BEGIN
    SELECT RAISE(ABORT, 'audit_records is append-only: DELETE is not permitted');
END;

CREATE INDEX IF NOT EXISTS idx_runs_experiment_id ON runs(experiment_id);
CREATE INDEX IF NOT EXISTS idx_runs_build_plan ON runs(build_plan_digest);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_mat_cache_plugin ON materialization_cache(plugin_id, plugin_version);
CREATE INDEX IF NOT EXISTS idx_access_tokens_user_id ON access_tokens(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_audit_records_user_id ON audit_records(user_id);
CREATE INDEX IF NOT EXISTS idx_audit_records_action ON audit_records(action);
