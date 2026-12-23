"""Seam S5 — gateway identity: sign-in, sessions, access tokens, administration and audit.

The rules the console lives by, held from the service's own seam: one refusal for every failed
sign-in, sessions and tokens that stop the moment an account is deactivated, administrators who
cannot un-administer themselves, and an audit record for every security-relevant action.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from wsim.contracts import (
    JobKind,
    JobRecord,
    JobStatus,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
    UnauthenticatedError,
)
from wsim.gateway import GatewayService, identity
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import TEST_PASSWORD, make_access_token

A_PASSWORD = TEST_PASSWORD + "-reset"  # the password an administrator resets an account to


# --------------------------------------------------------------------------
# Sign-in
# --------------------------------------------------------------------------


def test_sign_in_returns_a_session_that_names_the_user_and_lasts_seven_days(
    service: GatewayService, user: UserRecord
) -> None:
    signed_in = service.sign_in(user.username, TEST_PASSWORD)

    assert signed_in.user.user_id == user.user_id
    assert signed_in.session_id
    remaining = signed_in.expires_at - datetime.now(UTC)
    assert timedelta(days=6, hours=23) < remaining < timedelta(days=7, hours=1)


def test_the_session_identifier_is_not_in_the_store(
    service: GatewayService, user: UserRecord
) -> None:
    signed_in = service.sign_in(user.username, TEST_PASSWORD)

    # The store holds digests: the identifier itself is nowhere, yet it authenticates.
    assert service.store.get_session(signed_in.session_id) is None
    assert service.authenticate(session_id=signed_in.session_id) == user


def test_a_wrong_password_and_an_unknown_username_take_the_same_password_check(
    service: GatewayService, user: UserRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked: list[tuple[str, str]] = []
    real = identity.verify_password

    def counted(password: str, stored: str) -> bool:
        checked.append((password, stored))
        return real(password, stored)

    monkeypatch.setattr(identity, "verify_password", counted)

    with pytest.raises(UnauthenticatedError):
        service.sign_in(user.username, "not the password")
    with pytest.raises(UnauthenticatedError):
        service.sign_in("no-such-user", "not the password")

    # Both attempts ran the same deliberate password check; neither shortcut it.
    assert [password for password, _ in checked] == ["not the password", "not the password"]


def test_sign_in_leaves_an_audit_record_of_success_and_of_failure(
    service: GatewayService, store: SqliteArtifactStore, user: UserRecord
) -> None:
    with pytest.raises(UnauthenticatedError):
        service.sign_in(user.username, "not the password")
    service.sign_in(user.username, TEST_PASSWORD)

    records = store.list_audit(user_id=user.user_id, action="sign_in", limit=10)
    assert [record.outcome for record in records] == ["success", "failure"]
    for record in records:
        assert TEST_PASSWORD not in json.dumps(record.detail)  # the password is never recorded


def test_an_unknown_username_is_refused_and_audited_without_an_actor(
    service: GatewayService, store: SqliteArtifactStore
) -> None:
    with pytest.raises(UnauthenticatedError):
        service.sign_in("no-such-user", "not the password")

    records = store.list_audit(action="sign_in", limit=10)
    assert [(record.user_id, record.outcome) for record in records] == [(None, "failure")]
    assert records[0].detail["username"] == "no-such-user"


def test_five_consecutive_failures_lock_the_account_until_the_window_passes(
    service: GatewayService, user: UserRecord, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(identity, "LOCKOUT_WINDOW", timedelta(seconds=1))

    for _ in range(5):
        with pytest.raises(UnauthenticatedError):
            service.sign_in(user.username, "not the password")

    # Locked: even the correct password is refused while the window runs.
    with pytest.raises(UnauthenticatedError):
        service.sign_in(user.username, TEST_PASSWORD)

    time.sleep(1.2)  # the window passes with no further attempt
    signed_in = service.sign_in(user.username, TEST_PASSWORD)
    assert signed_in.user.user_id == user.user_id


def test_a_successful_sign_in_clears_the_failure_count(
    service: GatewayService, user: UserRecord
) -> None:
    for _ in range(4):
        with pytest.raises(UnauthenticatedError):
            service.sign_in(user.username, "not the password")
    service.sign_in(user.username, TEST_PASSWORD)  # the success clears the count

    for _ in range(4):  # four more failures are still short of the threshold
        with pytest.raises(UnauthenticatedError):
            service.sign_in(user.username, "not the password")

    signed_in = service.sign_in(user.username, TEST_PASSWORD)
    assert signed_in.user.user_id == user.user_id


def test_a_disabled_user_cannot_sign_in(
    service: GatewayService, user: UserRecord, admin: UserRecord
) -> None:
    service.set_user_active(admin, user.user_id, False)

    with pytest.raises(UnauthenticatedError):
        service.sign_in(user.username, TEST_PASSWORD)


# --------------------------------------------------------------------------
# Sessions and access tokens
# --------------------------------------------------------------------------


def test_sign_out_ends_the_session(service: GatewayService, user: UserRecord) -> None:
    signed_in = service.sign_in(user.username, TEST_PASSWORD)

    service.sign_out(signed_in.session_id, user)

    assert service.authenticate(session_id=signed_in.session_id) is None


def test_a_revoked_session_and_a_missing_credential_refuse(
    service: GatewayService, user: UserRecord
) -> None:
    signed_in = service.sign_in(user.username, TEST_PASSWORD)
    service.sign_out(signed_in.session_id, user)

    assert service.authenticate(session_id=signed_in.session_id) is None
    assert service.authenticate() is None
    assert service.authenticate(session_id="not-a-session") is None
    assert service.authenticate(token="not-a-token") is None


def test_a_disabled_users_session_and_token_stop_working(
    service: GatewayService, store: SqliteArtifactStore, user: UserRecord, admin: UserRecord
) -> None:
    signed_in = service.sign_in(user.username, TEST_PASSWORD)
    token = make_access_token(store, user)
    assert service.authenticate(session_id=signed_in.session_id) is not None
    assert service.authenticate(token=token) is not None

    service.set_user_active(admin, user.user_id, False)

    assert service.authenticate(session_id=signed_in.session_id) is None
    assert service.authenticate(token=token) is None


def test_a_token_authenticates_and_is_not_found_by_its_text_in_the_store(
    service: GatewayService, store: SqliteArtifactStore, user: UserRecord
) -> None:
    token = make_access_token(store, user)

    assert service.authenticate(token=token) == user
    assert store.find_access_token(token) is None  # only the digest is stored, never the text


def test_using_a_token_stamps_that_it_was_used(
    service: GatewayService, store: SqliteArtifactStore, user: UserRecord
) -> None:
    token = make_access_token(store, user)

    assert service.authenticate(token=token) is not None

    (record,) = store.list_access_tokens(user.user_id)
    assert record.last_used_at is not None


# --------------------------------------------------------------------------
# Administration
# --------------------------------------------------------------------------


def test_creating_a_user_refuses_a_taken_username_and_a_short_password(
    service: GatewayService, admin: UserRecord, user: UserRecord
) -> None:
    created = service.create_user(admin, "managed", TEST_PASSWORD, is_admin=False)
    assert created.username == "managed"

    with pytest.raises(SemanticValidationError) as taken:  # the same name, any case
        service.create_user(admin, user.username.upper(), TEST_PASSWORD, is_admin=False)
    with pytest.raises(SchemaValidationError) as short:
        service.create_user(admin, "someone-else", "short", is_admin=False)

    assert taken.value.details["reason"] == "username_taken"
    assert short.value.details["reason"] == "password_too_short"


def test_resetting_a_password_revokes_every_session_and_token(
    service: GatewayService, store: SqliteArtifactStore, user: UserRecord, admin: UserRecord
) -> None:
    signed_in = service.sign_in(user.username, TEST_PASSWORD)
    token = make_access_token(store, user)

    service.set_user_password(admin, user.user_id, A_PASSWORD)

    assert service.authenticate(session_id=signed_in.session_id) is None
    assert service.authenticate(token=token) is None
    assert service.sign_in(user.username, A_PASSWORD).user.user_id == user.user_id
    with pytest.raises(UnauthenticatedError):
        service.sign_in(user.username, TEST_PASSWORD)  # the old password no longer works


def test_deactivating_a_user_revokes_every_session_and_token(
    service: GatewayService, store: SqliteArtifactStore, user: UserRecord, admin: UserRecord
) -> None:
    signed_in = service.sign_in(user.username, TEST_PASSWORD)
    token = make_access_token(store, user)

    service.set_user_active(admin, user.user_id, False)

    assert service.authenticate(session_id=signed_in.session_id) is None
    assert service.authenticate(token=token) is None


def test_an_administrator_cannot_remove_their_own_administrator_role(
    service: GatewayService, admin: UserRecord
) -> None:
    with pytest.raises(SemanticValidationError) as refused:
        service.set_user_admin(admin, admin.user_id, False)

    assert refused.value.details["reason"] == "cannot_remove_own_administrator_role"
    assert service.get_user(admin.user_id).is_admin  # the host still has its administrator


def test_another_administrator_may_remove_one(service: GatewayService, admin: UserRecord) -> None:
    second = service.create_user(admin, "second-admin", TEST_PASSWORD, is_admin=True)

    service.set_user_admin(second, admin.user_id, False)

    assert service.get_user(admin.user_id).is_admin is False
    assert service.get_user(second.user_id).is_admin  # the host still has one


def test_an_administrator_cannot_deactivate_their_own_account(
    service: GatewayService, store: SqliteArtifactStore, admin: UserRecord
) -> None:
    """An administrator who deactivated themselves would be locked out with no way back, and
    the last one to do it would leave the host with nobody who may administer it."""
    with pytest.raises(SemanticValidationError) as refused:
        service.set_user_active(admin, admin.user_id, False)

    assert refused.value.details["reason"] == "cannot_deactivate_own_account"
    assert service.get_user(admin.user_id).is_active
    # The refusal changed nothing and left no trace as if it had succeeded.
    assert service.authenticate(token=make_access_token(store, admin)) is not None


def test_another_administrator_may_deactivate_one(
    service: GatewayService, admin: UserRecord
) -> None:
    second = service.create_user(admin, "second-admin", TEST_PASSWORD, is_admin=True)

    service.set_user_active(second, admin.user_id, False)

    assert service.get_user(admin.user_id).is_active is False
    assert service.get_user(second.user_id).is_active
    assert service.get_user(second.user_id).is_admin  # the host still has an administrator


def test_the_host_is_never_left_without_an_active_administrator(
    service: GatewayService, admin: UserRecord
) -> None:
    """Deactivating every administrator but one is possible; the last one stays.

    The rule that an administrator does not deactivate themselves covers the ordinary way
    this could happen. This is the other way: one administrator deactivates the others one
    after the other, and must be stopped before the last active one is gone.
    """
    second = service.create_user(admin, "second-admin", TEST_PASSWORD, is_admin=True)
    third = service.create_user(admin, "third-admin", TEST_PASSWORD, is_admin=True)

    service.set_user_active(admin, second.user_id, False)
    service.set_user_active(admin, third.user_id, False)

    assert service.get_user(admin.user_id).is_active is True
    assert service.get_user(admin.user_id).is_admin is True


def test_every_administration_action_leaves_its_audit_record(
    service: GatewayService, store: SqliteArtifactStore, admin: UserRecord
) -> None:
    created = service.create_user(admin, "managed", TEST_PASSWORD, is_admin=False)
    service.set_user_password(admin, created.user_id, A_PASSWORD)
    service.set_user_active(admin, created.user_id, False)
    service.set_user_admin(admin, created.user_id, True)
    service.create_access_token(admin, created.user_id, "from-admin")

    records = store.list_audit(user_id=admin.user_id, limit=50)
    assert [record.action for record in records] == [
        "create_access_token",
        "set_user_admin",
        "set_user_active",
        "set_user_password",
        "create_user",
    ]  # newest first
    assert all(record.outcome == "success" for record in records)
    assert all(record.detail.get("user_id") == created.user_id for record in records)


def test_revoking_a_token_of_another_user_is_not_found_to_an_ordinary_user(
    service: GatewayService, store: SqliteArtifactStore, user: UserRecord, admin: UserRecord
) -> None:
    other = service.create_user(admin, "other-user", TEST_PASSWORD, is_admin=False)
    foreign = service.create_access_token(admin, other.user_id, "theirs")[0]
    mine = service.create_access_token(user, user.user_id, "mine")[0]

    with pytest.raises(ResourceNotFoundError):
        service.revoke_access_token(user, foreign.token_id)
    service.revoke_access_token(user, mine.token_id)  # one's own token is revocable
    assert store.get_access_token(mine.token_id).revoked_at is not None
    assert store.get_access_token(foreign.token_id).revoked_at is None


# --------------------------------------------------------------------------
# The first administrator
# --------------------------------------------------------------------------


def test_bootstrap_administrator_claims_the_jobs_that_predate_any_user(
    service: GatewayService, store: SqliteArtifactStore
) -> None:
    pre_console = _job_without_user(store)

    admin = service.bootstrap_administrator("root", TEST_PASSWORD)

    assert admin.is_admin
    assert store.get_job(pre_console.job_id).submitted_by_user_id == admin.user_id


def test_bootstrap_administrator_refuses_once_a_user_exists(
    service: GatewayService,
) -> None:
    service.bootstrap_administrator("root", TEST_PASSWORD)

    with pytest.raises(SemanticValidationError) as refused:
        service.bootstrap_administrator("root-2", TEST_PASSWORD)

    assert refused.value.details["reason"] == "users_exist"


def test_the_first_administrator_is_audited(
    service: GatewayService, store: SqliteArtifactStore
) -> None:
    service.bootstrap_administrator("root", TEST_PASSWORD)

    records = store.list_audit(action="bootstrap_administrator", limit=10)
    assert len(records) == 1
    assert records[0].outcome == "success"


def _job_without_user(store: SqliteArtifactStore) -> JobRecord:
    """A job of the pre-console era: the store holds it before anyone signed in."""
    job = JobRecord(
        job_id="job-pre-console",
        idempotency_key="pre-console",
        job_kind=JobKind.SINGLE_RUN,
        status=JobStatus.PENDING,
    )
    store.save_job(job)
    return job


# --------------------------------------------------------------------------
# Access policy over records
# --------------------------------------------------------------------------


def test_a_job_without_a_user_is_visible_to_an_administrator_and_to_nobody_else(
    admin: UserRecord, user: UserRecord
) -> None:
    assert identity.job_visible_to(admin, None) is True
    assert identity.job_visible_to(user, None) is False
    assert identity.job_visible_to(user, user.user_id) is True
    assert identity.job_visible_to(user, admin.user_id) is False


def test_a_run_is_visible_to_the_user_whose_job_produced_it(
    store: SqliteArtifactStore, user: UserRecord, admin: UserRecord
) -> None:
    _job_that_produced(store, "job-mine", "key-mine", "run-mine", user.user_id)
    _job_that_produced(store, "job-theirs", "key-theirs", "run-theirs", admin.user_id)
    _job_that_produced(
        store, "job-sweep", "key-sweep", "run-in-variant", user.user_id, via_variant=True
    )

    assert identity.run_visible_to(store, user, "run-mine") is True
    assert identity.run_visible_to(store, user, "run-in-variant") is True
    assert identity.run_visible_to(store, user, "run-theirs") is False
    assert identity.run_visible_to(store, user, "run-nowhere") is False
    assert identity.run_visible_to(store, admin, "run-theirs") is True


def _job_that_produced(
    store: SqliteArtifactStore,
    job_id: str,
    key: str,
    run_id: str,
    user_id: str,
    *,
    via_variant: bool = False,
) -> JobRecord:
    """A finished job of ``user_id`` that names ``run_id`` the way a run's job does."""
    result: dict[str, Any] = (
        {"variants": [{"variant_id": "v1", "run_id": run_id}]}
        if via_variant
        else {"run_id": run_id}
    )
    job = JobRecord(
        job_id=job_id,
        idempotency_key=key,
        job_kind=JobKind.EXPERIMENT if via_variant else JobKind.SINGLE_RUN,
        target_ref_id="" if via_variant else run_id,
        status=JobStatus.SUCCEEDED,
        result=result,
        submitted_by_user_id=user_id,
    )
    store.save_job(job)
    return job
