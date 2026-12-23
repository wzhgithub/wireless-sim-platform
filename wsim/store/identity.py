"""Identity for the authoritative store: users, access tokens, sessions, and audit
records, plus the submitting user that jobs carry and the owner that collected data
assets carry for the authenticated Web Console.

Called only by :class:`~wsim.store.sqlite_store.SqliteArtifactStore`, whose public
methods wrap these SQL helpers in the store's transaction and locking discipline. The
record types are frozen contract-style models; timestamp fields hold the UTC ISO-8601
text exactly as stored.

Audit records are append-only
    The store issues only ``INSERT`` and ``SELECT`` statements against
    ``audit_records``: no ``UPDATE`` or ``DELETE`` code path exists in this module or
    in the store. The database enforces the same rule itself through the
    ``audit_records_no_update`` and ``audit_records_no_delete`` triggers of
    ``wsim/contracts/db_schema.sql``, which abort any such statement, including ones
    issued by other writers or tools that applied the schema. This does not protect
    against a writer that drops those triggers or the table itself, or that edits the
    database file outside SQLite.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import Field

from wsim.contracts.enums import DataAssetKind, JobStatus
from wsim.contracts.errors import (
    ArtifactIntegrityError,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.contracts.models import FrozenModel, canonical_json_bytes

NOW_SQL = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"


class UserRecord(FrozenModel):
    """One platform account; ``password_hash`` is sensitive and never echoed to a UI."""

    user_id: str = Field(min_length=1)
    username: str = Field(min_length=1)
    password_hash: str = Field(min_length=1)
    is_admin: bool
    is_active: bool
    created_at: str


class AccessTokenRecord(FrozenModel):
    """One command-line access token; only its ``token_hash`` is ever stored."""

    token_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    token_hash: str = Field(min_length=1)
    name: str
    created_at: str
    last_used_at: str | None = None
    revoked_at: str | None = None


class SessionRecord(FrozenModel):
    """One signed-in browser session; expiry is judged when it is read."""

    session_id: str = Field(min_length=1)
    user_id: str = Field(min_length=1)
    created_at: str
    expires_at: str
    revoked_at: str | None = None


class AuditRecord(FrozenModel):
    """One append-only entry of who did which security-relevant action, and when."""

    record_id: int
    occurred_at: str
    user_id: str | None = None
    action: str
    outcome: str
    detail: dict[str, Any] = Field(default_factory=dict)


class AssetRecord(FrozenModel):
    """One registered Collected Data Asset as the store holds it, beside its owner.

    The owner is access metadata the Web Console consults: the uploader of the asset, or
    ``None`` for an asset ingested from the command line, which belongs to the
    administrators. It lives beside the frozen :class:`~wsim.contracts.CollectedDataAsset`
    (the asset's canonical identity) rather than inside it, so ``wsim ingest`` — which
    knows no users — keeps producing exactly the records it always has.
    """

    asset_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    kind: DataAssetKind
    sha256: str = Field(min_length=64, max_length=64)
    uri: str = Field(min_length=1)
    owner_user_id: str | None = None
    created_at: str
    has_reference_signal_power_s: bool = False
    has_noise_plus_interference: bool = False
    has_full_psd: bool = False


# ---------------------------------------------------------------------------
# schema upgrade
# ---------------------------------------------------------------------------


def upgrade_schema(conn: sqlite3.Connection) -> None:
    """Bring a database from an earlier schema release up to the current one.

    The schema file only creates missing tables, so a column added to an existing
    table needs this step. It runs after the schema file on every store open and is a
    no-op once the column exists; later upgrades append further guarded steps here.
    """
    job_columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    if "submitted_by_user_id" not in job_columns:
        conn.execute(
            "ALTER TABLE jobs ADD COLUMN submitted_by_user_id TEXT REFERENCES users(user_id)"
        )
    # An upgrade step touches only the tables its schema release knows: a database from
    # an even earlier release may not hold this one's table yet (the schema file creates
    # missing tables on the next real store open).
    if (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='assets'").fetchone()
        is not None
    ):
        asset_columns = {row[1] for row in conn.execute("PRAGMA table_info(assets)")}
        if "owner_user_id" not in asset_columns:
            conn.execute(
                "ALTER TABLE assets ADD COLUMN owner_user_id TEXT REFERENCES users(user_id)"
            )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_assets_owner ON assets(owner_user_id)")
    experiment_columns = {row[1] for row in conn.execute("PRAGMA table_info(experiments)")}
    if "submitted_by_user_id" not in experiment_columns:
        conn.execute(
            "ALTER TABLE experiments ADD COLUMN submitted_by_user_id TEXT REFERENCES users(user_id)"
        )
    # These indexes live here and not in the schema file: on a database from an earlier
    # release the column exists only after the ALTER TABLE above.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_submitted_by ON jobs(submitted_by_user_id)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_experiments_submitted_by"
        " ON experiments(submitted_by_user_id)"
    )


# ---------------------------------------------------------------------------
# users
# ---------------------------------------------------------------------------


def create_user(
    conn: sqlite3.Connection, username: str, password_hash: str, *, is_admin: bool
) -> UserRecord:
    """Insert one account with a fresh ``user_id`` (422 when the username is taken)."""
    if not username.strip():
        raise SchemaValidationError(
            "a username must not be blank",
            details={"reason": "blank_username"},
        )
    user_id = f"usr-{secrets.token_hex(8)}"
    try:
        conn.execute(
            "INSERT INTO users (user_id, username, password_hash, is_admin, is_active)"
            " VALUES (?, ?, ?, ?, 1)",
            (user_id, username, password_hash, int(is_admin)),
        )
    except sqlite3.IntegrityError as exc:
        raise SemanticValidationError(
            f"username {username!r} is already taken (usernames are unique without regard to case)",
            details={"reason": "username_taken", "username": username},
        ) from exc
    return get_user(conn, user_id)


def get_user(conn: sqlite3.Connection, user_id: str) -> UserRecord:
    """Return one account (404 when unknown)."""
    row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
    if row is None:
        raise _missing("user", user_id=user_id)
    return UserRecord(
        user_id=row["user_id"],
        username=row["username"],
        password_hash=row["password_hash"],
        is_admin=bool(row["is_admin"]),
        is_active=bool(row["is_active"]),
        created_at=row["created_at"],
    )


def get_user_by_username(conn: sqlite3.Connection, username: str) -> UserRecord | None:
    """Return the account with this username, matched without regard to case."""
    row = conn.execute(
        "SELECT * FROM users WHERE username = ? COLLATE NOCASE", (username,)
    ).fetchone()
    return None if row is None else _user_from_row(row)


def set_user_password(conn: sqlite3.Connection, user_id: str, password_hash: str) -> None:
    """Replace one account's password hash (404 when unknown)."""
    _update_user_field(conn, "password_hash", password_hash, user_id)


def set_user_active(conn: sqlite3.Connection, user_id: str, is_active: bool) -> None:
    """Activate or deactivate one account (404 when unknown)."""
    _update_user_field(conn, "is_active", int(is_active), user_id)


def set_user_admin(conn: sqlite3.Connection, user_id: str, is_admin: bool) -> None:
    """Grant or withdraw the administrator role (404 when unknown)."""
    _update_user_field(conn, "is_admin", int(is_admin), user_id)


def list_users(conn: sqlite3.Connection) -> list[UserRecord]:
    """Return every account, ordered by username without regard to case."""
    rows = conn.execute("SELECT * FROM users ORDER BY username").fetchall()
    return [_user_from_row(row) for row in rows]


def count_users(conn: sqlite3.Connection) -> int:
    """Return how many accounts exist."""
    return int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def _user_from_row(row: sqlite3.Row) -> UserRecord:
    return UserRecord(
        user_id=row["user_id"],
        username=row["username"],
        password_hash=row["password_hash"],
        is_admin=bool(row["is_admin"]),
        is_active=bool(row["is_active"]),
        created_at=row["created_at"],
    )


def _update_user_field(
    conn: sqlite3.Connection, column: str, value: str | int, user_id: str
) -> None:
    changed = conn.execute(f"UPDATE users SET {column}=? WHERE user_id=?", (value, user_id))
    if changed.rowcount == 0:
        raise _missing("user", user_id=user_id)


# ---------------------------------------------------------------------------
# access tokens
# ---------------------------------------------------------------------------


def create_access_token(
    conn: sqlite3.Connection, user_id: str, token_hash: str, name: str
) -> AccessTokenRecord:
    """Record one access token by its hash (404 when the user is unknown).

    The token value itself is chosen by the caller and never stored.
    """
    _require_user(conn, user_id)
    token_id = f"tok-{secrets.token_hex(8)}"
    try:
        conn.execute(
            "INSERT INTO access_tokens (token_id, user_id, token_hash, name) VALUES (?, ?, ?, ?)",
            (token_id, user_id, token_hash, name),
        )
    except sqlite3.IntegrityError as exc:
        # The user was verified above under the write lock, so only the UNIQUE
        # token_hash can have failed: one hash denotes one token.
        raise ArtifactIntegrityError(
            f"an access token with hash {token_hash!r} is already registered;"
            " one token value is one token",
            details={"reason": "token_hash_already_registered", "user_id": user_id},
        ) from exc
    return get_access_token(conn, token_id)


def find_access_token(conn: sqlite3.Connection, token_hash: str) -> AccessTokenRecord | None:
    """Return the unrevoked token with this hash, else ``None``."""
    row = conn.execute(
        "SELECT * FROM access_tokens WHERE token_hash=? AND revoked_at IS NULL",
        (token_hash,),
    ).fetchone()
    return None if row is None else _access_token_from_row(row)


def touch_access_token(conn: sqlite3.Connection, token_id: str) -> None:
    """Record that the token was just used, by stamping ``last_used_at`` (404 unknown)."""
    changed = conn.execute(
        f"UPDATE access_tokens SET last_used_at={NOW_SQL} WHERE token_id=?", (token_id,)
    )
    if changed.rowcount == 0:
        raise _missing("access token", token_id=token_id)


def revoke_access_token(conn: sqlite3.Connection, token_id: str) -> None:
    """Revoke one token (idempotent for an already-revoked one, 404 when unknown)."""
    changed = conn.execute(
        f"UPDATE access_tokens SET revoked_at={NOW_SQL} WHERE token_id=? AND revoked_at IS NULL",
        (token_id,),
    )
    if changed.rowcount == 0:
        _require_token(conn, token_id)


def list_access_tokens(conn: sqlite3.Connection, user_id: str) -> list[AccessTokenRecord]:
    """Return all of a user's tokens, revoked ones included, newest first."""
    _require_user(conn, user_id)
    rows = conn.execute(
        "SELECT * FROM access_tokens WHERE user_id=? ORDER BY created_at DESC, token_id DESC",
        (user_id,),
    ).fetchall()
    return [_access_token_from_row(row) for row in rows]


def revoke_access_tokens_of_user(conn: sqlite3.Connection, user_id: str) -> None:
    """Revoke every unrevoked token of a user (404 when the user is unknown)."""
    _require_user(conn, user_id)
    conn.execute(
        f"UPDATE access_tokens SET revoked_at={NOW_SQL} WHERE user_id=? AND revoked_at IS NULL",
        (user_id,),
    )


def get_access_token(conn: sqlite3.Connection, token_id: str) -> AccessTokenRecord:
    """Return one token regardless of revocation (404 when unknown)."""
    row = conn.execute("SELECT * FROM access_tokens WHERE token_id=?", (token_id,)).fetchone()
    if row is None:
        raise _missing("access token", token_id=token_id)
    return _access_token_from_row(row)


def _access_token_from_row(row: sqlite3.Row) -> AccessTokenRecord:
    return AccessTokenRecord(
        token_id=row["token_id"],
        user_id=row["user_id"],
        token_hash=row["token_hash"],
        name=row["name"],
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
        revoked_at=row["revoked_at"],
    )


def _require_token(conn: sqlite3.Connection, token_id: str) -> None:
    if conn.execute("SELECT 1 FROM access_tokens WHERE token_id=?", (token_id,)).fetchone() is None:
        raise _missing("access token", token_id=token_id)


# ---------------------------------------------------------------------------
# sessions
# ---------------------------------------------------------------------------


def create_session(
    conn: sqlite3.Connection, session_id: str, user_id: str, expires_at: datetime
) -> None:
    """Record one signed-in session expiring at ``expires_at`` (404 when user unknown).

    A naive ``expires_at`` is taken as UTC.
    """
    _require_user(conn, user_id)
    conn.execute(
        "INSERT INTO sessions (session_id, user_id, expires_at) VALUES (?, ?, ?)",
        (session_id, user_id, _expiry_text(expires_at)),
    )


def get_session(conn: sqlite3.Connection, session_id: str) -> SessionRecord | None:
    """Return the session only while it is neither revoked nor expired."""
    row = conn.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()
    if row is None or row["revoked_at"] is not None:
        return None
    if _as_utc(row["expires_at"]) <= datetime.now(UTC):
        return None
    return SessionRecord(
        session_id=row["session_id"],
        user_id=row["user_id"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        revoked_at=row["revoked_at"],
    )


def revoke_session(conn: sqlite3.Connection, session_id: str) -> None:
    """Revoke one session (idempotent for an already-revoked one, 404 when unknown)."""
    changed = conn.execute(
        f"UPDATE sessions SET revoked_at={NOW_SQL} WHERE session_id=? AND revoked_at IS NULL",
        (session_id,),
    )
    if changed.rowcount == 0:
        _require_session(conn, session_id)


def revoke_sessions_of_user(conn: sqlite3.Connection, user_id: str) -> None:
    """Revoke every unrevoked session of a user (404 when the user is unknown)."""
    _require_user(conn, user_id)
    conn.execute(
        f"UPDATE sessions SET revoked_at={NOW_SQL} WHERE user_id=? AND revoked_at IS NULL",
        (user_id,),
    )


def _expiry_text(expires_at: datetime) -> str:
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at.astimezone(UTC).isoformat()


def _as_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _require_session(conn: sqlite3.Connection, session_id: str) -> None:
    if conn.execute("SELECT 1 FROM sessions WHERE session_id=?", (session_id,)).fetchone() is None:
        raise _missing("session", session_id=session_id)


# ---------------------------------------------------------------------------
# audit records (append-only; see the module docstring)
# ---------------------------------------------------------------------------


def record_audit(
    conn: sqlite3.Connection,
    user_id: str | None,
    action: str,
    outcome: str,
    detail: Mapping[str, Any],
) -> None:
    """Append one audit record; ``user_id`` may name a user that was tried, or nobody.

    No foreign key applies, so a failed sign-in may name a user that does not exist.
    """
    conn.execute(
        "INSERT INTO audit_records (user_id, action, outcome, detail_json) VALUES (?, ?, ?, ?)",
        (user_id, action, outcome, canonical_json_bytes(dict(detail)).decode("utf-8")),
    )


def list_audit(
    conn: sqlite3.Connection,
    *,
    user_id: str | None = None,
    action: str | None = None,
    limit: int,
    before: int | None = None,
) -> list[AuditRecord]:
    """Return audit records newest first, filtered, up to ``limit`` of them.

    ``before`` is the ``record_id`` of the last record of the previous page; only
    records older than it come back (404 when it names no record).
    """
    if before is not None and (
        conn.execute("SELECT 1 FROM audit_records WHERE record_id=?", (before,)).fetchone() is None
    ):
        raise _missing("audit record", record_id=before, hint="before names an existing record")
    rows = conn.execute(
        """SELECT * FROM audit_records
           WHERE (:user_id IS NULL OR user_id = :user_id)
             AND (:action IS NULL OR action = :action)
             AND (:before IS NULL OR record_id < :before)
           ORDER BY record_id DESC
           LIMIT :limit""",
        {"user_id": user_id, "action": action, "before": before, "limit": limit},
    ).fetchall()
    return [
        AuditRecord(
            record_id=row["record_id"],
            occurred_at=row["occurred_at"],
            user_id=row["user_id"],
            action=row["action"],
            outcome=row["outcome"],
            detail=json.loads(row["detail_json"]),
        )
        for row in rows
    ]


# ---------------------------------------------------------------------------
# jobs and their submitting user
# ---------------------------------------------------------------------------


def list_jobs(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    status: JobStatus | None = None,
    limit: int,
    before: str | None = None,
) -> list[sqlite3.Row]:
    """Return the rows of one user's jobs, newest first, for the store to map.

    ``before`` is the ``job_id`` of the last job of the previous page (404 when it
    names no job). Only jobs submitted by ``user_id`` come back.
    """
    if before is not None:
        cursor = conn.execute("SELECT created_at FROM jobs WHERE job_id=?", (before,)).fetchone()
        if cursor is None:
            raise _missing("job", job_id=before, hint="before names an existing job")
        rows = conn.execute(
            """SELECT * FROM jobs
               WHERE submitted_by_user_id = :user_id
                 AND (:status IS NULL OR status = :status)
                 AND (created_at < :cursor OR (created_at = :cursor AND job_id < :job_id))
               ORDER BY created_at DESC, job_id DESC
               LIMIT :limit""",
            {
                "user_id": user_id,
                "status": None if status is None else status.value,
                "cursor": cursor["created_at"],
                "job_id": before,
                "limit": limit,
            },
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT * FROM jobs
               WHERE submitted_by_user_id = :user_id
                 AND (:status IS NULL OR status = :status)
               ORDER BY created_at DESC, job_id DESC
               LIMIT :limit""",
            {
                "user_id": user_id,
                "status": None if status is None else status.value,
                "limit": limit,
            },
        ).fetchall()
    return rows


def count_jobs(
    conn: sqlite3.Connection,
    *,
    status: JobStatus | None = None,
    user_id: str | None = None,
) -> int:
    """Count jobs host-wide or of one user, optionally restricted to one status."""
    row = conn.execute(
        """SELECT COUNT(*) FROM jobs
           WHERE (:status IS NULL OR status = :status)
             AND (:user_id IS NULL OR submitted_by_user_id = :user_id)""",
        {"status": None if status is None else status.value, "user_id": user_id},
    ).fetchone()
    return int(row[0])


def assign_unowned_jobs_to_user(conn: sqlite3.Connection, user_id: str) -> int:
    """Give every job with no submitting user to ``user_id``; return how many.

    The gateway calls this once, when the first administrator is created, so jobs that
    predate any user belong to that administrator. Jobs saved later without a user are
    claimed by a later call, which is why the caller must invoke it only for the first
    administrator.
    """
    _require_user(conn, user_id)
    changed = conn.execute(
        "UPDATE jobs SET submitted_by_user_id=? WHERE submitted_by_user_id IS NULL",
        (user_id,),
    )
    return int(changed.rowcount)


def list_all_jobs(
    conn: sqlite3.Connection,
    *,
    status: JobStatus | None = None,
    limit: int,
    before: str | None = None,
) -> list[sqlite3.Row]:
    """Return the rows of every job of the host, newest first, for the store to map.

    This is the administrator's view of the jobs listing: every user's jobs, and the
    jobs that predate any user. ``before`` is the ``job_id`` of the last job of the
    previous page (404 when it names no job).
    """
    if before is not None:
        cursor = conn.execute("SELECT created_at FROM jobs WHERE job_id=?", (before,)).fetchone()
        if cursor is None:
            raise _missing("job", job_id=before, hint="before names an existing job")
        return conn.execute(
            """SELECT * FROM jobs
               WHERE (:status IS NULL OR status = :status)
                 AND (created_at < :cursor OR (created_at = :cursor AND job_id < :job_id))
               ORDER BY created_at DESC, job_id DESC
               LIMIT :limit""",
            {
                "status": None if status is None else status.value,
                "cursor": cursor["created_at"],
                "job_id": before,
                "limit": limit,
            },
        ).fetchall()
    return conn.execute(
        """SELECT * FROM jobs
           WHERE (:status IS NULL OR status = :status)
           ORDER BY created_at DESC, job_id DESC
           LIMIT :limit""",
        {"status": None if status is None else status.value, "limit": limit},
    ).fetchall()


def newest_experiment_job(conn: sqlite3.Connection, experiment_id: str) -> sqlite3.Row | None:
    """The newest job of kind ``experiment`` whose target is this experiment, or ``None``.

    A job's result records what its experiment produced — per variant the run id, the
    swept values, the seed, the status and the error — which is the only place that
    mapping is written down. The console's experiment detail reads it from here.
    """
    row: sqlite3.Row | None = conn.execute(
        """SELECT * FROM jobs
           WHERE job_kind = 'experiment' AND target_ref_id = ?
           ORDER BY created_at DESC, job_id DESC
           LIMIT 1""",
        (experiment_id,),
    ).fetchone()
    return row


def set_experiment_owner(conn: sqlite3.Connection, experiment_id: str, user_id: str) -> None:
    """Attribute the experiment to the user whose job produced it; a no-op with no row.

    The gateway calls this once the job's scheduler has saved the experiment's row —
    which it does before the job ends, whatever the experiment made of its runs. A row
    that is not there yet (the scheduler refused the experiment before saving one)
    leaves nothing to attribute, so the update matches nothing and changes nothing.
    """
    conn.execute(
        "UPDATE experiments SET submitted_by_user_id=? WHERE experiment_id=?",
        (user_id, experiment_id),
    )


def _require_user(conn: sqlite3.Connection, user_id: str) -> None:
    if conn.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,)).fetchone() is None:
        raise _missing("user", user_id=user_id)


def _missing(entity: str, *, hint: str = "", **keys: Any) -> ResourceNotFoundError:
    described = ", ".join(f"{key}={value!r}" for key, value in keys.items())
    message = f"{entity} {described} is not registered"
    return ResourceNotFoundError(f"{message}; {hint}" if hint else message, details=keys)
