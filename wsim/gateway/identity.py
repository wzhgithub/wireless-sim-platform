"""Identity of the Remote Job Gateway: sign-in, sessions, access tokens, administration, audit.

This module is the behaviour behind :class:`~wsim.gateway.GatewayService`'s identity methods —
the service delegates here so its own module stays about jobs. Every function works on the
gateway's single authoritative :class:`~wsim.store.SqliteArtifactStore`, which is also why the
``wsim gateway create-administrator`` command can bootstrap a host before the gateway ever runs.

Sign-in
    A sign-in names a username and a password. The username is matched without regard to case; an
    unknown name and a wrong password are refused with the same :class:`UnauthenticatedError`
    through the same deliberate password check, so one cannot be told from the other by its
    answer or its timing. Five consecutive failures lock the account for
    :data:`LOCKOUT_WINDOW`; a success clears the count. A deactivated account refuses outright.
    Every attempt leaves an audit record through :func:`record_audit` — that it failed, never
    the password that was tried.

Sessions and tokens are stored only as digests
    The session identifier handed to a browser and the access token handed to a command line are
    generated here with ``secrets`` and never stored: only their SHA-256 digest reaches the
    store, and lookups digest what was presented the same way. A copy of the store's contents
    therefore lets nobody hijack a session or forge a token.

Lock-out
    The failure count is derived from the account's own sign-in audit records — append-only and
    shared, so it survives a gateway restart. A sign-in refused because the account is locked is
    itself recorded as a failure, which keeps the lock until :data:`LOCKOUT_WINDOW` passes with
    no further attempt.

Administration
    Every administration action is audited with the administrator as its actor. Resetting a
    password or deactivating an account revokes every session and token of that account, so a
    locked-out or disabled user loses the credentials they already hold. An administrator never
    loses their own role, so the host always has one.

The audit action vocabulary this module writes: ``sign_in``, ``sign_out``, ``create_user``,
``set_user_password``, ``set_user_active``, ``set_user_admin``, ``create_access_token``,
``revoke_access_token``, ``bootstrap_administrator``; the service adds ``submit_job``. Later
stages write their own actions through :func:`record_audit`.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from wsim.contracts import (
    JobRecord,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
    UnauthenticatedError,
)
from wsim.gateway.passwords import hash_password, verify_password
from wsim.store import SqliteArtifactStore
from wsim.store.identity import AccessTokenRecord, AuditRecord, UserRecord

__all__ = [
    "ACTION_BOOTSTRAP_ADMINISTRATOR",
    "ACTION_CREATE_ACCESS_TOKEN",
    "ACTION_CREATE_USER",
    "ACTION_REVOKE_ACCESS_TOKEN",
    "ACTION_SET_USER_ACTIVE",
    "ACTION_SET_USER_ADMIN",
    "ACTION_SET_USER_PASSWORD",
    "ACTION_SIGN_IN",
    "ACTION_SIGN_OUT",
    "LOCKOUT_THRESHOLD",
    "LOCKOUT_WINDOW",
    "MIN_PASSWORD_LENGTH",
    "OUTCOME_FAILURE",
    "OUTCOME_SUCCESS",
    "SESSION_LIFETIME",
    "SignedInSession",
    "authenticate",
    "bootstrap_administrator",
    "create_access_token",
    "create_user",
    "job_visible_to",
    "list_audit",
    "record_audit",
    "revoke_access_token",
    "run_visible_to",
    "set_user_active",
    "set_user_admin",
    "set_user_password",
    "sign_in",
    "sign_out",
    # re-exported so tests can intercept the deliberate password check sign-in runs
    "verify_password",
]

#: How long a signed-in console session stays valid.
SESSION_LIFETIME = timedelta(days=7)
#: Consecutive failed sign-ins that lock an account.
LOCKOUT_THRESHOLD = 5
#: How long an account refuses sign-in after that many consecutive failures.
LOCKOUT_WINDOW = timedelta(minutes=15)
#: Smallest password the gateway accepts.
MIN_PASSWORD_LENGTH = 8

#: The audit actions this module writes, as their records carry them.
ACTION_SIGN_IN = "sign_in"
ACTION_SIGN_OUT = "sign_out"
ACTION_CREATE_USER = "create_user"
ACTION_SET_USER_PASSWORD = "set_user_password"
ACTION_SET_USER_ACTIVE = "set_user_active"
ACTION_SET_USER_ADMIN = "set_user_admin"
ACTION_CREATE_ACCESS_TOKEN = "create_access_token"
ACTION_REVOKE_ACCESS_TOKEN = "revoke_access_token"
ACTION_BOOTSTRAP_ADMINISTRATOR = "bootstrap_administrator"

#: What an audit record says about how the action went.
OUTCOME_SUCCESS = "success"
OUTCOME_FAILURE = "failure"

#: A hash no password verifies against: an unknown username runs the same deliberate password
#: check a real account gets, so the two attempts cannot be told apart by their timing. The
#: digest is of a throwaway secret, and the answer is discarded anyway.
_UNVERIFIABLE_HASH = (
    "scrypt$16384$8$1$246515b2bf8584f7eab87b577c68b93f"
    "$9f329a39c29edff4205d96bf956d08b6afe308b89783372f05dca3fa28f92326"
)

#: The one refusal sign-in gives, whatever stopped it: the answer reveals nothing about which
#: usernames exist, which accounts are locked, or which of the two credentials was wrong.
_SIGN_IN_REFUSED = "sign-in failed: the username and password do not name an active account"

#: How many of a user's jobs one visibility scan reads at a time.
_RUN_SCAN_PAGE = 200


@dataclass(frozen=True)
class SignedInSession:
    """A successful sign-in: the user, and the opaque session identifier for their cookie.

    ``session_id`` travels to the browser and back; only its digest is stored, so a copy of the
    store's contents cannot hijack the session.
    """

    user: UserRecord
    session_id: str
    expires_at: datetime


# ---------------------------------------------------------------------------
# sign-in, sessions, tokens
# ---------------------------------------------------------------------------


def sign_in(store: SqliteArtifactStore, username: str, password: str) -> SignedInSession:
    """Sign a user in, or refuse with one :class:`UnauthenticatedError` for every reason.

    The username matches without regard to case. An unknown username and a wrong password run
    the same password check and get the same answer; a locked-out account refuses even the
    correct password until :data:`LOCKOUT_WINDOW` has passed with no further attempt; a
    deactivated account refuses outright. Every attempt is audited.
    """
    user = store.get_user_by_username(username)
    if user is None:
        verify_password(password, _UNVERIFIABLE_HASH)  # the same check a real account gets
        _audit_sign_in_failure(store, None, username, "unknown_username")
        raise UnauthenticatedError(_SIGN_IN_REFUSED)
    if _locked_until(store, user) is not None:
        _audit_sign_in_failure(store, user.user_id, username, "locked_out")
        raise UnauthenticatedError(_SIGN_IN_REFUSED)
    if not user.is_active:
        _audit_sign_in_failure(store, user.user_id, username, "user_disabled")
        raise UnauthenticatedError(_SIGN_IN_REFUSED)
    if not verify_password(password, user.password_hash):
        _audit_sign_in_failure(store, user.user_id, username, "wrong_password")
        raise UnauthenticatedError(_SIGN_IN_REFUSED)
    record_audit(store, user.user_id, ACTION_SIGN_IN, OUTCOME_SUCCESS, {"username": user.username})
    session_id = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + SESSION_LIFETIME
    store.create_session(_digest(session_id), user.user_id, expires_at)
    return SignedInSession(user=user, session_id=session_id, expires_at=expires_at)


def sign_out(store: SqliteArtifactStore, session_id: str, actor: UserRecord) -> None:
    """End one console session: it stops authenticating at once."""
    store.revoke_session(_digest(session_id))
    record_audit(store, actor.user_id, ACTION_SIGN_OUT, OUTCOME_SUCCESS, {})


def authenticate(
    store: SqliteArtifactStore, *, session_id: str | None = None, token: str | None = None
) -> UserRecord | None:
    """The user the presented credentials name, or ``None``.

    A bearer token answers before a session does. Both stop working the moment their user is
    deactivated, and a token stamps that it was used.
    """
    if token is not None:
        found = store.find_access_token(_digest(token))
        if found is None:
            return None
        store.touch_access_token(found.token_id)
        return _active_user(store, found.user_id)
    if session_id is not None:
        session = store.get_session(_digest(session_id))
        if session is None:  # unknown, revoked, or expired
            return None
        return _active_user(store, session.user_id)
    return None


def _active_user(store: SqliteArtifactStore, user_id: str) -> UserRecord | None:
    user = store.get_user(user_id)
    return user if user.is_active else None


def _locked_until(store: SqliteArtifactStore, user: UserRecord) -> datetime | None:
    """When the account's lock-out ends, or ``None`` while it is not locked.

    The consecutive failures are the account's newest sign-in audit records: a success among
    them breaks the run, and the account stays locked until :data:`LOCKOUT_WINDOW` after its
    newest failure, so attempts made while locked extend the lock.
    """
    recent = store.list_audit(user_id=user.user_id, action=ACTION_SIGN_IN, limit=LOCKOUT_THRESHOLD)
    if len(recent) < LOCKOUT_THRESHOLD or any(r.outcome == OUTCOME_SUCCESS for r in recent):
        return None
    newest_failure = datetime.fromisoformat(recent[0].occurred_at)
    end = newest_failure + LOCKOUT_WINDOW
    return end if datetime.now(UTC) < end else None


def _audit_sign_in_failure(
    store: SqliteArtifactStore, user_id: str | None, username: str, reason: str
) -> None:
    """Record one refused sign-in: that it failed, and why for the audit page — never a password."""
    record_audit(
        store,
        user_id,
        ACTION_SIGN_IN,
        OUTCOME_FAILURE,
        {"username": username, "reason": reason},
    )


def _digest(value: str) -> str:
    """The SHA-256 hex digest a session identifier or token is stored and looked up by."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# administration
# ---------------------------------------------------------------------------


def create_user(
    store: SqliteArtifactStore, actor: UserRecord, username: str, password: str, *, is_admin: bool
) -> UserRecord:
    """Create an account as ``actor`` (422 for a taken username, 400 for a short password)."""
    _check_password(password)
    user = store.create_user(username, hash_password(password), is_admin=is_admin)
    record_audit(
        store,
        actor.user_id,
        ACTION_CREATE_USER,
        OUTCOME_SUCCESS,
        {"user_id": user.user_id, "username": user.username, "is_admin": is_admin},
    )
    return user


def set_user_password(
    store: SqliteArtifactStore, actor: UserRecord, user_id: str, password: str
) -> None:
    """Reset one account's password as ``actor``: every session and token of the user is revoked."""
    _check_password(password)
    store.set_user_password(user_id, hash_password(password))
    store.revoke_sessions_of_user(user_id)
    store.revoke_access_tokens_of_user(user_id)
    record_audit(
        store, actor.user_id, ACTION_SET_USER_PASSWORD, OUTCOME_SUCCESS, {"user_id": user_id}
    )


def set_user_active(
    store: SqliteArtifactStore, actor: UserRecord, user_id: str, is_active: bool
) -> None:
    """Activate or deactivate an account as ``actor``; deactivating revokes its credentials.

    An administrator never deactivates their own account: they would be locked out at once,
    with no session and no token left to undo it, and if they were the host's only active
    administrator nobody could administer the host again. Another administrator may deactivate
    them — the same rule that keeps an administrator from withdrawing their own role.
    """
    if not is_active and user_id == actor.user_id:
        raise SemanticValidationError(
            "an administrator cannot deactivate their own account:"
            " another administrator must do it",
            details={"reason": "cannot_deactivate_own_account", "user_id": user_id},
        )
    store.set_user_active(user_id, is_active)
    if not is_active:
        store.revoke_sessions_of_user(user_id)
        store.revoke_access_tokens_of_user(user_id)
    record_audit(
        store,
        actor.user_id,
        ACTION_SET_USER_ACTIVE,
        OUTCOME_SUCCESS,
        {"user_id": user_id, "is_active": is_active},
    )


def set_user_admin(
    store: SqliteArtifactStore, actor: UserRecord, user_id: str, is_admin: bool
) -> None:
    """Grant or withdraw the administrator role as ``actor``.

    An administrator never loses their own role, so the host always has one; another
    administrator may withdraw anyone else's.
    """
    if not is_admin and user_id == actor.user_id:
        raise SemanticValidationError(
            "an administrator cannot remove their own administrator role:"
            " the host must always have one",
            details={"reason": "cannot_remove_own_administrator_role", "user_id": user_id},
        )
    store.set_user_admin(user_id, is_admin)
    record_audit(
        store,
        actor.user_id,
        ACTION_SET_USER_ADMIN,
        OUTCOME_SUCCESS,
        {"user_id": user_id, "is_admin": is_admin},
    )


def create_access_token(
    store: SqliteArtifactStore, actor: UserRecord, user_id: str, name: str
) -> tuple[AccessTokenRecord, str]:
    """One access token of ``user_id``, created as ``actor``.

    Returns the record and the token text; the text is returned once and never stored, so the
    caller must show it now or lose it.
    """
    value = secrets.token_urlsafe(32)
    record = store.create_access_token(user_id, _digest(value), name)
    record_audit(
        store,
        actor.user_id,
        ACTION_CREATE_ACCESS_TOKEN,
        OUTCOME_SUCCESS,
        {"token_id": record.token_id, "user_id": user_id, "name": name},
    )
    return record, value


def revoke_access_token(
    store: SqliteArtifactStore, actor: UserRecord, token_id: str
) -> AccessTokenRecord:
    """Revoke one access token as ``actor``, returning the record as it stands revoked.

    A user may revoke only their own token: another user's is 404 to them, exactly as an
    unknown one is.
    """
    token = store.get_access_token(token_id)
    if not actor.is_admin and token.user_id != actor.user_id:
        raise ResourceNotFoundError(
            f"access token token_id={token_id!r} is not registered",
            details={"token_id": token_id},
        )
    store.revoke_access_token(token_id)
    record_audit(
        store,
        actor.user_id,
        ACTION_REVOKE_ACCESS_TOKEN,
        OUTCOME_SUCCESS,
        {"token_id": token_id, "user_id": token.user_id},
    )
    return store.get_access_token(token_id)


def bootstrap_administrator(store: SqliteArtifactStore, username: str, password: str) -> UserRecord:
    """Create the first administrator — only while the store holds no user.

    The administrator receives every job that predates any user, so the records a host gathered
    before the console existed belong to somebody. Once a user exists this refuses (422).
    """
    if store.count_users() > 0:
        raise SemanticValidationError(
            "the store already holds a user: the first administrator can be created only before"
            " any user exists",
            details={"reason": "users_exist"},
        )
    _check_password(password)
    user = store.create_user(username, hash_password(password), is_admin=True)
    assigned = store.assign_unowned_jobs_to_user(user.user_id)
    record_audit(
        store,
        user.user_id,
        ACTION_BOOTSTRAP_ADMINISTRATOR,
        OUTCOME_SUCCESS,
        {"user_id": user.user_id, "username": user.username, "assigned_jobs": assigned},
    )
    return user


def _check_password(password: str) -> None:
    """A password the gateway accepts: at least :data:`MIN_PASSWORD_LENGTH` characters."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise SchemaValidationError(
            f"a password must be at least {MIN_PASSWORD_LENGTH} characters long",
            details={"reason": "password_too_short", "minimum": MIN_PASSWORD_LENGTH},
        )


# ---------------------------------------------------------------------------
# audit
# ---------------------------------------------------------------------------


def record_audit(
    store: SqliteArtifactStore,
    actor_id: str | None,
    action: str,
    outcome: str,
    detail: Mapping[str, Any],
) -> None:
    """The one door every part of the gateway writes an audit record through.

    ``actor_id`` is the acting user's id, or ``None`` where there is none — a sign-in that named
    an account nobody holds. The records are append-only: nobody changes or removes one.
    """
    store.record_audit(actor_id, action, outcome, dict(detail))


def list_audit(
    store: SqliteArtifactStore,
    *,
    user_id: str | None = None,
    action: str | None = None,
    limit: int,
    before: int | None = None,
) -> list[AuditRecord]:
    """Audit records newest first, filtered, up to ``limit``; ``before`` pages past the last one."""
    return store.list_audit(user_id=user_id, action=action, limit=limit, before=before)


# ---------------------------------------------------------------------------
# access policy over records
# ---------------------------------------------------------------------------


def job_visible_to(user: UserRecord, submitted_by_user_id: str | None) -> bool:
    """Whether ``user`` may read a job: an administrator any job, a user only their own.

    A job that predates any user — ``submitted_by_user_id`` is ``None`` — belongs to the
    administrators alone. The check answers only visibility: what the job does not exist for
    the user is a 404 at the route, never a 403.
    """
    if user.is_admin:
        return True
    return submitted_by_user_id == user.user_id


def run_visible_to(store: SqliteArtifactStore, user: UserRecord, run_id: str) -> bool:
    """Whether ``user`` may read a run: an administrator any run, a user one their job produced.

    The user's own jobs are scanned for the reference — a run's job names it as its target, as
    the run it archived, or as one experiment variant's run. A run nobody's job of theirs
    produced is invisible to them, whatever the host holds.
    """
    if user.is_admin:
        return True
    before: str | None = None
    while True:
        page = store.list_jobs(user.user_id, limit=_RUN_SCAN_PAGE, before=before)
        if any(_job_references_run(job, run_id) for job in page):
            return True
        if len(page) < _RUN_SCAN_PAGE:
            return False
        before = page[-1].job_id


def _job_references_run(job: JobRecord, run_id: str) -> bool:
    """Whether ``job`` names ``run_id``: as its target, in its result, or in a variant's result."""
    if job.target_ref_id == run_id:
        return True
    return run_id in _string_values(job.result)


def _string_values(value: Any) -> Iterator[str]:
    """Every string leaf of a JSON-like structure."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _string_values(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_values(item)
