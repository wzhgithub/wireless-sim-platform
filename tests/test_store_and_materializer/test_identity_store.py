"""Boundary tests for the identity records of the authoritative store: users, access
tokens, sessions, append-only audit records, and the submitting user carried by jobs.

Also proves that a database created from the previous 8-table schema is upgraded in
place: it gains the identity tables and the job's submitting-user column, and its old
rows keep reading back unchanged.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from wsim.contracts import (
    JobStatus,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.store import (
    AccessTokenRecord,
    SqliteArtifactStore,
    UserRecord,
)

from .conftest import build_job

# Opaque to the store: only the gateway hashes and verifies real passwords.
PASSWORD_HASH = "argon2id$v=19$m=65536$test-only"

# The schema as it stood before the Web Console work: eight tables, no users, no
# submitting user on jobs. A database built from exactly this text must keep working.
_OLD_SCHEMA = """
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
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_runs_experiment_id ON runs(experiment_id);
CREATE INDEX IF NOT EXISTS idx_runs_build_plan ON runs(build_plan_digest);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_mat_cache_plugin ON materialization_cache(plugin_id, plugin_version);
"""

IDENTITY_TABLES = {"users", "access_tokens", "sessions", "audit_records"}


def _user(
    store: SqliteArtifactStore, username: str = "alice", *, is_admin: bool = False
) -> UserRecord:
    """Create one account with a placeholder password hash."""
    return store.create_user(username, PASSWORD_HASH, is_admin=is_admin)


def _token(store: SqliteArtifactStore, user: UserRecord, name: str = "cli") -> AccessTokenRecord:
    """Create one access token for ``user`` from a fresh random token value."""
    token_value = "wsim_" + secrets.token_hex(32)
    return store.create_access_token(
        user.user_id, hashlib.sha256(token_value.encode()).hexdigest(), name
    )


# ---------------------------------------------------------------------------
# upgrading a database created by the previous schema
# ---------------------------------------------------------------------------


def test_database_from_the_previous_schema_gains_the_identity_tables_and_column(
    store_root: Path,
) -> None:
    store_root.mkdir(parents=True)
    with closing(sqlite3.connect(store_root / "authority.sqlite3")) as raw:
        raw.executescript(_OLD_SCHEMA)
        raw.execute(
            "INSERT INTO jobs (job_id, idempotency_key, job_kind, status)"
            " VALUES ('legacy-1', 'idem-legacy-1', 'single_run', 'pending')"
        )
        raw.commit()

    with SqliteArtifactStore(store_root) as store:
        with closing(sqlite3.connect(store.db_path)) as raw:
            tables = {
                row[0] for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            job_columns = {row[1] for row in raw.execute("PRAGMA table_info(jobs)")}
        assert tables >= IDENTITY_TABLES
        assert "submitted_by_user_id" in job_columns

        legacy = store.get_job("legacy-1")
        assert legacy.submitted_by_user_id is None

        admin = store.create_user("admin", PASSWORD_HASH, is_admin=True)
        store.save_job(build_job("fresh", "idem-fresh", submitted_by_user_id=admin.user_id))
        assert store.get_job("fresh").submitted_by_user_id == admin.user_id

    with SqliteArtifactStore(store_root) as reopened:
        assert reopened.get_job("legacy-1").submitted_by_user_id is None
        assert reopened.get_job("fresh").submitted_by_user_id == admin.user_id


# ---------------------------------------------------------------------------
# users
# ---------------------------------------------------------------------------


def test_created_user_round_trips_with_flags_and_timestamp(store: SqliteArtifactStore) -> None:
    admin = store.create_user("root", PASSWORD_HASH, is_admin=True)
    assert admin.username == "root"
    assert admin.is_admin is True
    assert admin.is_active is True
    assert admin.user_id
    assert admin.created_at

    assert store.get_user(admin.user_id) == admin
    assert store.get_user_by_username("root") == admin


def test_username_lookup_is_case_insensitive_and_missing_user_is_none(
    store: SqliteArtifactStore,
) -> None:
    user = _user(store, "Alice")

    assert store.get_user_by_username("aLiCe") == user
    assert store.get_user_by_username("nobody") is None
    with pytest.raises(ResourceNotFoundError) as excinfo:
        store.get_user("usr-missing")
    assert excinfo.value.http_status == 404


def test_usernames_are_unique_without_regard_to_case(store: SqliteArtifactStore) -> None:
    _user(store, "Alice")

    with pytest.raises(SemanticValidationError) as excinfo:
        _user(store, "ALICE")
    assert excinfo.value.http_status == 422
    assert excinfo.value.details["reason"] == "username_taken"


def test_blank_username_is_rejected(store: SqliteArtifactStore) -> None:
    with pytest.raises(SchemaValidationError):
        store.create_user("   ", PASSWORD_HASH, is_admin=False)


def test_setters_update_the_user_and_a_missing_user_raises_404(
    store: SqliteArtifactStore,
) -> None:
    user = _user(store, "bob")
    store.set_user_password(user.user_id, "new-hash")
    store.set_user_active(user.user_id, False)
    store.set_user_admin(user.user_id, True)

    updated = store.get_user(user.user_id)
    assert updated.password_hash == "new-hash"
    assert updated.is_active is False
    assert updated.is_admin is True

    missing = "usr-missing"
    with pytest.raises(ResourceNotFoundError):
        store.set_user_password(missing, "h")
    with pytest.raises(ResourceNotFoundError):
        store.set_user_active(missing, True)
    with pytest.raises(ResourceNotFoundError):
        store.set_user_admin(missing, True)


def test_list_users_is_sorted_by_username_and_count_users_counts(
    store: SqliteArtifactStore,
) -> None:
    _user(store, "carol")
    _user(store, "Alice")
    _user(store, "dave")

    assert [user.username for user in store.list_users()] == ["Alice", "carol", "dave"]
    assert store.count_users() == 3


# ---------------------------------------------------------------------------
# access tokens
# ---------------------------------------------------------------------------


def test_access_token_stores_only_its_hash(store: SqliteArtifactStore) -> None:
    user = _user(store)
    token_value = "wsim_" + secrets.token_hex(32)
    token_hash = hashlib.sha256(token_value.encode()).hexdigest()

    record = store.create_access_token(user.user_id, token_hash, "cli on laptop")
    assert record.token_hash == token_hash
    assert record.name == "cli on laptop"
    assert record.last_used_at is None
    assert record.revoked_at is None

    database_bytes = store.db_path.read_bytes()
    assert token_value.encode() not in database_bytes
    assert token_hash.encode() in database_bytes

    assert store.find_access_token(token_hash) == record
    assert store.find_access_token("f" * 64) is None


def test_touch_access_token_records_last_use(store: SqliteArtifactStore) -> None:
    user = _user(store)
    token = _token(store, user)

    store.touch_access_token(token.token_id)
    touched = store.find_access_token(token.token_hash)
    assert touched is not None
    assert touched.last_used_at is not None

    with pytest.raises(ResourceNotFoundError):
        store.touch_access_token("tok-missing")


def test_revoked_token_is_not_found_but_still_listed(store: SqliteArtifactStore) -> None:
    user = _user(store)
    token = _token(store, user)

    store.revoke_access_token(token.token_id)
    assert store.find_access_token(token.token_hash) is None

    listed = store.list_access_tokens(user.user_id)
    assert [entry.token_id for entry in listed] == [token.token_id]
    assert listed[0].revoked_at is not None

    store.revoke_access_token(token.token_id)  # revoking twice changes nothing
    with pytest.raises(ResourceNotFoundError):
        store.revoke_access_token("tok-missing")


def test_revoking_all_tokens_of_a_user_spares_other_users(store: SqliteArtifactStore) -> None:
    alice = _user(store, "alice")
    bob = _user(store, "bob")
    hers = [_token(store, alice), _token(store, alice)]
    his = _token(store, bob)

    store.revoke_access_tokens_of_user(alice.user_id)

    assert all(store.find_access_token(token.token_hash) is None for token in hers)
    assert store.find_access_token(his.token_hash) == his
    with pytest.raises(ResourceNotFoundError):
        store.revoke_access_tokens_of_user("usr-missing")


def test_access_tokens_require_an_existing_user(store: SqliteArtifactStore) -> None:
    with pytest.raises(ResourceNotFoundError):
        store.create_access_token("usr-missing", "h" * 64, "name")


# ---------------------------------------------------------------------------
# sessions
# ---------------------------------------------------------------------------


def test_live_session_is_found_until_revoked(store: SqliteArtifactStore) -> None:
    user = _user(store)
    expires = datetime.now(UTC) + timedelta(days=7)

    store.create_session("sess-1", user.user_id, expires)
    found = store.get_session("sess-1")
    assert found is not None
    assert found.user_id == user.user_id
    assert found.revoked_at is None
    assert found.created_at

    store.revoke_session("sess-1")
    assert store.get_session("sess-1") is None
    assert store.get_session("sess-missing") is None


def test_expired_session_is_not_found(store: SqliteArtifactStore) -> None:
    user = _user(store)

    store.create_session("sess-old", user.user_id, datetime.now(UTC) - timedelta(minutes=1))

    assert store.get_session("sess-old") is None


def test_revoking_all_sessions_of_a_user_spares_other_users(store: SqliteArtifactStore) -> None:
    alice = _user(store, "alice")
    bob = _user(store, "bob")
    later = datetime.now(UTC) + timedelta(hours=1)
    store.create_session("sess-a", alice.user_id, later)
    store.create_session("sess-b", bob.user_id, later)

    store.revoke_sessions_of_user(alice.user_id)

    assert store.get_session("sess-a") is None
    assert store.get_session("sess-b") is not None


# ---------------------------------------------------------------------------
# audit records
# ---------------------------------------------------------------------------


def test_audit_records_come_back_newest_first(store: SqliteArtifactStore) -> None:
    for action in ("sign_in", "submit_job", "import_asset"):
        store.record_audit(None, action, "success", {"step": action})

    records = store.list_audit(limit=10)
    assert [record.action for record in records] == ["import_asset", "submit_job", "sign_in"]
    newest = records[0]
    assert newest.user_id is None
    assert newest.outcome == "success"
    assert newest.detail == {"step": "import_asset"}
    assert newest.occurred_at


def test_audit_records_filter_by_user_and_action(store: SqliteArtifactStore) -> None:
    alice = _user(store, "alice")
    bob = _user(store, "bob")
    store.record_audit(alice.user_id, "sign_in", "success", {})
    store.record_audit(bob.user_id, "sign_in", "failure", {})
    store.record_audit(alice.user_id, "submit_job", "success", {})

    hers = store.list_audit(user_id=alice.user_id, limit=10)
    assert [record.user_id for record in hers] == [alice.user_id, alice.user_id]
    sign_ins = store.list_audit(action="sign_in", limit=10)
    assert [record.action for record in sign_ins] == ["sign_in", "sign_in"]
    both = store.list_audit(user_id=alice.user_id, action="submit_job", limit=10)
    assert [record.action for record in both] == ["submit_job"]


def test_audit_records_paginate_by_before(store: SqliteArtifactStore) -> None:
    for index in range(5):
        store.record_audit(None, f"action-{index}", "success", {})

    first_page = store.list_audit(limit=2)
    assert [record.action for record in first_page] == ["action-4", "action-3"]
    second_page = store.list_audit(limit=2, before=first_page[-1].record_id)
    assert [record.action for record in second_page] == ["action-2", "action-1"]
    last_page = store.list_audit(limit=2, before=second_page[-1].record_id)
    assert [record.action for record in last_page] == ["action-0"]
    assert store.list_audit(limit=2, before=last_page[-1].record_id) == []

    with pytest.raises(ResourceNotFoundError):
        store.list_audit(limit=2, before=999_999)


def test_audit_records_cannot_be_changed_or_removed(store: SqliteArtifactStore) -> None:
    store.record_audit(None, "sign_in", "failure", {"username": "ghost"})

    with closing(sqlite3.connect(store.db_path)) as raw:
        row_id = raw.execute("SELECT record_id FROM audit_records").fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            raw.execute("UPDATE audit_records SET outcome='success' WHERE record_id=?", (row_id,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            raw.execute("DELETE FROM audit_records WHERE record_id=?", (row_id,))
        assert raw.execute("SELECT outcome FROM audit_records").fetchone()[0] == "failure"


def test_other_store_writes_never_touch_audit_records(store: SqliteArtifactStore) -> None:
    store.record_audit(None, "before", "success", {})
    before = store.list_audit(limit=10)

    user = _user(store)
    store.set_user_active(user.user_id, False)
    store.save_job(build_job("job-1", "idem-1"))

    after = store.list_audit(limit=10)
    assert [record.record_id for record in after] == [record.record_id for record in before]


# ---------------------------------------------------------------------------
# jobs with a submitting user
# ---------------------------------------------------------------------------


def test_job_carries_its_submitting_user(store: SqliteArtifactStore) -> None:
    alice = _user(store, "alice")

    store.save_job(build_job("job-a", "idem-a", submitted_by_user_id=alice.user_id))

    assert store.get_job("job-a").submitted_by_user_id == alice.user_id
    with pytest.raises(ResourceNotFoundError):
        store.save_job(build_job("job-x", "idem-x", submitted_by_user_id="usr-missing"))


def test_list_jobs_returns_only_that_users_jobs(store: SqliteArtifactStore) -> None:
    alice = _user(store, "alice")
    bob = _user(store, "bob")
    store.save_job(build_job("job-a1", "k1", submitted_by_user_id=alice.user_id))
    store.save_job(build_job("job-a2", "k2", submitted_by_user_id=alice.user_id))
    store.save_job(build_job("job-b1", "k3", submitted_by_user_id=bob.user_id))

    assert [job.job_id for job in store.list_jobs(alice.user_id, limit=10)] == [
        "job-a2",
        "job-a1",
    ]
    assert [job.job_id for job in store.list_jobs(bob.user_id, limit=10)] == ["job-b1"]


def test_list_jobs_filters_by_status_and_paginates(store: SqliteArtifactStore) -> None:
    user = _user(store)
    store.save_job(
        build_job("job-1", "k1", status=JobStatus.RUNNING, submitted_by_user_id=user.user_id)
    )
    store.save_job(build_job("job-2", "k2", submitted_by_user_id=user.user_id))
    store.save_job(
        build_job("job-3", "k3", status=JobStatus.RUNNING, submitted_by_user_id=user.user_id)
    )

    running = store.list_jobs(user.user_id, status=JobStatus.RUNNING, limit=10)
    assert [job.job_id for job in running] == ["job-3", "job-1"]

    first_page = store.list_jobs(user.user_id, limit=2)
    assert [job.job_id for job in first_page] == ["job-3", "job-2"]
    rest = store.list_jobs(user.user_id, limit=2, before=first_page[-1].job_id)
    assert [job.job_id for job in rest] == ["job-1"]


def test_count_jobs_counts_by_status_and_user(store: SqliteArtifactStore) -> None:
    alice = _user(store, "alice")
    bob = _user(store, "bob")
    store.save_job(
        build_job("a1", "k1", status=JobStatus.RUNNING, submitted_by_user_id=alice.user_id)
    )
    store.save_job(build_job("a2", "k2", submitted_by_user_id=alice.user_id))
    store.save_job(
        build_job("b1", "k3", status=JobStatus.RUNNING, submitted_by_user_id=bob.user_id)
    )

    assert store.count_jobs(status=JobStatus.RUNNING) == 2
    assert store.count_jobs(status=JobStatus.PENDING) == 1
    assert store.count_jobs() == 3
    assert store.count_jobs(user_id=alice.user_id) == 2
    assert store.count_jobs(status=JobStatus.RUNNING, user_id=alice.user_id) == 1


def test_assign_unowned_jobs_to_user_claims_legacy_jobs_once(
    store: SqliteArtifactStore,
) -> None:
    first_admin = _user(store, "root", is_admin=True)
    store.save_job(build_job("legacy-1", "k1"))
    store.save_job(build_job("legacy-2", "k2"))
    owner = _user(store, "owner")
    store.save_job(build_job("owned", "k3", submitted_by_user_id=owner.user_id))

    assert store.assign_unowned_jobs_to_user(first_admin.user_id) == 2
    assert store.get_job("legacy-1").submitted_by_user_id == first_admin.user_id
    assert store.get_job("legacy-2").submitted_by_user_id == first_admin.user_id
    assert store.get_job("owned").submitted_by_user_id == owner.user_id
    assert store.assign_unowned_jobs_to_user(first_admin.user_id) == 0

    with pytest.raises(ResourceNotFoundError):
        store.assign_unowned_jobs_to_user("usr-missing")


def test_job_records_reject_an_empty_submitting_user_id(store: SqliteArtifactStore) -> None:
    with pytest.raises(ValueError, match="submitted_by_user_id"):
        build_job("job-empty", "k1", submitted_by_user_id="")
