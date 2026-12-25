-- Authoritative SQLite Schema (20 tables, ADR-0003, ADR-0007, ADR-0009 & ADR-0013)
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

-- The Digital Twin (ADR-0013): eight more tables, created like the twelve above so that a
-- database from an earlier release gains them the next time the store opens it. Each document
-- they hold (venue, scene, snapshot, stream configuration, terminology profile) is a frozen
-- contract model written as JSON; its columns beside it are what the store searches by.
-- owner_user_id is NULL for what the platform ships (the built-in venues and terminology
-- profiles), which belongs to the Administrators, as with assets ingested from the command line.

-- A Twin Venue, kept once per version and once per content: sha256 is the canonical digest of
-- venue_json, so two versions that differ in nothing are refused.
CREATE TABLE IF NOT EXISTS venues (
    venue_id TEXT NOT NULL,
    version TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    venue_json TEXT NOT NULL,
    owner_user_id TEXT REFERENCES users(user_id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (venue_id, version)
);

-- A twin session: the workbench a user has open, working on a scene. It holds one stored
-- version of a venue together with the scenario being worked on, and nothing is kept here that
-- a user meant to keep: a session is working state, and the scene library is the table below.
-- scene_json holds the session's TwinSceneBundle. latest_edit_seq is the number of the newest
-- edit the session has accepted (edits are counted from one); NULL before the first, which is
-- also what tells an edit that arrives with a smaller number that it was superseded.
CREATE TABLE IF NOT EXISTS twin_sessions (
    session_id TEXT PRIMARY KEY,
    venue_id TEXT NOT NULL,
    venue_version TEXT NOT NULL,
    scenario_id TEXT NOT NULL,
    owner_user_id TEXT REFERENCES users(user_id),
    engine_backend TEXT NOT NULL DEFAULT 'python_ref',
    window_ms INTEGER NOT NULL DEFAULT 100,
    latest_edit_seq INTEGER,
    base_run_id TEXT REFERENCES runs(run_id),
    scene_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (venue_id, venue_version) REFERENCES venues(venue_id, version)
);

-- The scene library: a scene saved under a name, to be opened again, exported or imported.
-- This is where a scene is kept for good, where twin_sessions holds only the sessions working
-- on one. A saved scene belongs to a version of a venue that the store holds, and to the user who
-- saved it, or to the platform when the platform ships it. sha256 is the canonical digest of
-- scene_json. It is indexed and not unique: the index lets a save tell whether the same scene is
-- already stored, and the same scene may be kept under more than one name.
CREATE TABLE IF NOT EXISTS twin_scene_bundles (
    bundle_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    venue_id TEXT NOT NULL,
    venue_version TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    owner_user_id TEXT REFERENCES users(user_id),
    scene_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (venue_id, venue_version) REFERENCES venues(venue_id, version)
);

-- A Twin Snapshot: the state of one session at one virtual time, saved to be restored or
-- downloaded. It may name the Run that was playing; before the first Run there is none.
CREATE TABLE IF NOT EXISTS twin_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES twin_sessions(session_id),
    run_id TEXT REFERENCES runs(run_id),
    name TEXT NOT NULL,
    sim_time_s REAL NOT NULL,
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- A realtime stream through which Realtime Events enter the platform. config_json holds the
-- RealtimeStreamConfig, including the Binding Map that ties each raw object to a canonical node.
CREATE TABLE IF NOT EXISTS realtime_streams (
    stream_id TEXT PRIMARY KEY,
    owner_user_id TEXT REFERENCES users(user_id),
    source_kind TEXT NOT NULL,
    config_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- A poller: the gateway fetches a stream's events from target_url on a period. It is created by
-- an Administrator, after the address has passed the gateway's check for a public host.
-- headers_json carries the request headers, authorization headers among them: its values are
-- secrets, and are never written into an answer, an Audit Record or a call record.
CREATE TABLE IF NOT EXISTS realtime_pollers (
    poller_id TEXT PRIMARY KEY,
    stream_id TEXT NOT NULL REFERENCES realtime_streams(stream_id),
    created_by_user_id TEXT REFERENCES users(user_id),
    target_url TEXT NOT NULL,
    poll_interval_ms REAL NOT NULL,
    timeout_ms INTEGER NOT NULL,
    headers_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- A terminology profile: what a subject's vocabulary calls each canonical term. Kept once per
-- version and once per content, like a venue.
CREATE TABLE IF NOT EXISTS terminology_profiles (
    profile_id TEXT NOT NULL,
    version TEXT NOT NULL,
    name TEXT NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    profile_json TEXT NOT NULL,
    owner_user_id TEXT REFERENCES users(user_id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (profile_id, version)
);

-- One call record of the job pipeline: a stage of one job, when it ran and for how long, and
-- what it was given and answered. The summaries are redacted: no credential and no payload
-- beyond what the pipeline page shows. A job is never deleted, so its records never outlive it;
-- a stage may be recorded more than once for one job, as a retried call is.
CREATE TABLE IF NOT EXISTS job_stage_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    run_id TEXT REFERENCES runs(run_id),
    trace_id TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    api_path TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    elapsed_ms REAL,
    request_json TEXT NOT NULL DEFAULT '{}',
    response_json TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_venues_owner ON venues(owner_user_id);
CREATE INDEX IF NOT EXISTS idx_twin_sessions_owner ON twin_sessions(owner_user_id);
CREATE INDEX IF NOT EXISTS idx_twin_sessions_venue ON twin_sessions(venue_id, venue_version);
CREATE INDEX IF NOT EXISTS idx_twin_sessions_base_run ON twin_sessions(base_run_id);
CREATE INDEX IF NOT EXISTS idx_twin_scene_bundles_venue ON twin_scene_bundles(venue_id, venue_version);
CREATE INDEX IF NOT EXISTS idx_twin_scene_bundles_owner ON twin_scene_bundles(owner_user_id);
CREATE INDEX IF NOT EXISTS idx_twin_scene_bundles_sha256 ON twin_scene_bundles(sha256);
CREATE INDEX IF NOT EXISTS idx_twin_snapshots_session ON twin_snapshots(session_id);
CREATE INDEX IF NOT EXISTS idx_twin_snapshots_run ON twin_snapshots(run_id);
CREATE INDEX IF NOT EXISTS idx_realtime_streams_owner ON realtime_streams(owner_user_id);
CREATE INDEX IF NOT EXISTS idx_realtime_pollers_stream ON realtime_pollers(stream_id);
CREATE INDEX IF NOT EXISTS idx_realtime_pollers_creator ON realtime_pollers(created_by_user_id);
CREATE INDEX IF NOT EXISTS idx_terminology_profiles_owner ON terminology_profiles(owner_user_id);
CREATE INDEX IF NOT EXISTS idx_job_stage_events_job ON job_stage_events(job_id, event_id);
CREATE INDEX IF NOT EXISTS idx_job_stage_events_run ON job_stage_events(run_id);
