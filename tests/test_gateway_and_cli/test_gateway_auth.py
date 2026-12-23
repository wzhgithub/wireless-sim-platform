"""Seam S5 — the gateway's HTTP identity layer: every route names a signed-in user.

The console's rules held from the wire: a request without a session or a token is 401 before
anything else is looked at, an ordinary user's administration request is 403, another user's
records are 404 to them, a cookie that drives a state-changing request must carry the header only
the console's own pages send, and the interactive documentation belongs to the administrators.
"""

from __future__ import annotations

import json
import ssl
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from wsim.contracts import JobKind, JobRecord, JobStatus, UnauthenticatedError
from wsim.gateway import TOKEN_ENV, ASGITransport, GatewayClient, GatewayService, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import (
    TEST_PASSWORD,
    live_gateway,
    make_access_token,
    make_service,
    make_user,
    plain_link,
)

#: What an administrator resets an account's password to.
A_RESET_PASSWORD = TEST_PASSWORD + "-reset"

#: The cookie a sign-in sets, and the header the console's own pages send with state-changing
#: requests — the names the HTTP layer answers to.
SESSION_COOKIE = "wsim_session"
CSRF_HEADER = "X-CSRF-Token"


# --------------------------------------------------------------------------
# Fixtures and small helpers
# --------------------------------------------------------------------------


@pytest.fixture
def app(service: GatewayService) -> FastAPI:
    """The gateway application over the test's service."""
    return create_gateway_app(service=service)


@pytest.fixture
def raw(app: FastAPI) -> Iterator[httpx.Client]:
    """Plain HTTP over the gateway application: statuses, headers and envelopes as sent."""
    with httpx.Client(transport=ASGITransport(app), base_url="http://gateway") as client:
        yield client


@pytest.fixture
def as_user(store: SqliteArtifactStore, user: UserRecord, app: FastAPI) -> Iterator[httpx.Client]:
    """Plain HTTP presenting an ordinary signed-in user's access token."""
    headers = {"Authorization": f"Bearer {make_access_token(store, user)}"}
    with httpx.Client(
        transport=ASGITransport(app), base_url="http://gateway", headers=headers
    ) as client:
        yield client


@pytest.fixture
def as_admin(store: SqliteArtifactStore, admin: UserRecord, app: FastAPI) -> Iterator[httpx.Client]:
    """Plain HTTP presenting an administrator's access token."""
    headers = {"Authorization": f"Bearer {make_access_token(store, admin)}"}
    with httpx.Client(
        transport=ASGITransport(app), base_url="http://gateway", headers=headers
    ) as client:
        yield client


def envelope(response: httpx.Response, status: int, error_code: str) -> dict[str, Any]:
    """The error envelope a refusal answers with, at its exact status."""
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    assert set(body) == {"error_code", "message", "details"}
    assert body["error_code"] == error_code
    assert body["message"]
    return body


def sign_in(raw: httpx.Client, username: str, password: str = TEST_PASSWORD) -> httpx.Response:
    """One sign-in request, as the console's sign-in page sends it."""
    return raw.post("/api/v1/auth/sign-in", json={"username": username, "password": password})


def session_cookie(response: httpx.Response) -> str:
    """The ``wsim_session`` cookie a sign-in set, as the value of a Cookie header."""
    return response.headers["set-cookie"].split(";")[0]


def wait_for_job(client: httpx.Client, job_id: str, timeout_s: float = 120.0) -> dict[str, Any]:
    """Follow a job over HTTP until it ends, and return it as JSON."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        job: dict[str, Any] = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish in {timeout_s:g} s")


def saved_job(
    store: SqliteArtifactStore,
    job_id: str,
    key: str,
    owner: UserRecord | None,
    *,
    target_ref_id: str = "",
) -> JobRecord:
    """A job the store holds under ``owner``; ``None`` is a job of the pre-console era."""
    job = JobRecord(
        job_id=job_id,
        idempotency_key=key,
        job_kind=JobKind.SINGLE_RUN,
        target_ref_id=target_ref_id,
        status=JobStatus.PENDING,
        submitted_by_user_id=None if owner is None else owner.user_id,
    )
    store.save_job(job)
    return job


# --------------------------------------------------------------------------
# Refusals without credentials
# --------------------------------------------------------------------------


def test_a_request_without_credentials_is_refused_with_401_on_every_route(
    raw: httpx.Client,
) -> None:
    health = envelope(raw.get("/api/v1/health"), 401, "UNAUTHENTICATED")
    assert health["details"]["reason"] == "no_credentials"
    # On a job route the credentials are looked at first: no job question is answered.
    envelope(raw.get("/api/v1/jobs/job-nowhere"), 401, "UNAUTHENTICATED")
    envelope(raw.get("/api/v1/presets"), 401, "UNAUTHENTICATED")
    envelope(
        raw.post("/api/v1/validate", json={"scenario": plain_link().model_dump(mode="json")}),
        401,
        "UNAUTHENTICATED",
    )


def test_a_made_up_token_is_refused_with_401(app: FastAPI) -> None:
    with (
        GatewayClient.over_asgi(app, token="not-a-token") as client,
        pytest.raises(UnauthenticatedError) as raised,
    ):
        client.health()

    assert raised.value.http_status == 401


def test_a_wrong_password_is_refused_with_401(raw: httpx.Client, user: UserRecord) -> None:
    body = envelope(sign_in(raw, user.username, "not the password"), 401, "UNAUTHENTICATED")

    assert TEST_PASSWORD not in body["message"]


# --------------------------------------------------------------------------
# Sign-in, sign-out, me
# --------------------------------------------------------------------------


def test_sign_in_answers_the_user_and_sets_a_strict_session_cookie(
    raw: httpx.Client, user: UserRecord
) -> None:
    response = sign_in(raw, user.username)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["user"]["user_id"] == user.user_id
    assert body["user"]["username"] == user.username
    assert body["user"]["is_admin"] is False and body["user"]["is_active"] is True
    dumped = json.dumps(body)
    assert "password_hash" not in dumped and TEST_PASSWORD not in dumped
    header = response.headers["set-cookie"]
    assert header.startswith(f"{SESSION_COOKIE}=")
    attributes = header.lower()
    assert "httponly" in attributes
    assert "secure" in attributes
    assert "samesite=strict" in attributes
    assert "max-age=604800" in attributes  # seven days

    # The session answers /auth/me for its user.
    me = raw.get("/api/v1/auth/me", headers={"Cookie": session_cookie(response)})
    assert me.status_code == 200, me.text
    assert me.json()["user_id"] == user.user_id


def test_sign_out_ends_the_session_and_clears_the_cookie(
    raw: httpx.Client, user: UserRecord
) -> None:
    cookie = session_cookie(sign_in(raw, user.username))

    signed_out = raw.post(
        "/api/v1/auth/sign-out", headers={"Cookie": cookie, CSRF_HEADER: "console"}
    )

    assert signed_out.status_code == 200, signed_out.text
    assert signed_out.json()["user_id"] == user.user_id
    cleared = signed_out.headers["set-cookie"].lower()
    assert cleared.startswith(f"{SESSION_COOKIE}=") and "max-age=0" in cleared
    envelope(raw.get("/api/v1/auth/me", headers={"Cookie": cookie}), 401, "UNAUTHENTICATED")


def test_a_bearer_token_answers_me_too(
    raw: httpx.Client, store: SqliteArtifactStore, user: UserRecord
) -> None:
    token = make_access_token(store, user)

    me = raw.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert me.status_code == 200, me.text
    assert me.json()["user_id"] == user.user_id


# --------------------------------------------------------------------------
# Administration: users
# --------------------------------------------------------------------------


def test_an_ordinary_user_is_refused_on_the_administration_routes(
    as_user: httpx.Client, user: UserRecord
) -> None:
    for response in (
        as_user.get("/api/v1/users"),
        as_user.post("/api/v1/users", json={"username": "managed", "password": TEST_PASSWORD}),
        as_user.patch(f"/api/v1/users/{user.user_id}", json={"is_active": False}),
        as_user.get("/api/v1/audit"),
    ):
        envelope(response, 403, "FORBIDDEN")


def test_an_administrator_creates_and_edits_accounts(
    raw: httpx.Client, as_admin: httpx.Client
) -> None:
    created = as_admin.post(
        "/api/v1/users",
        json={"username": "managed", "password": TEST_PASSWORD, "is_admin": False},
    )

    assert created.status_code == 201, created.text
    created_body = created.json()
    assert created_body["user_id"].startswith("usr-") and created_body["username"] == "managed"
    assert "password_hash" not in json.dumps(created_body)
    listed = as_admin.get("/api/v1/users")
    assert {item["username"] for item in listed.json()} >= {"admin", "managed"}

    deactivated = as_admin.patch(
        f"/api/v1/users/{created_body['user_id']}", json={"is_active": False}
    )
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json()["is_active"] is False
    envelope(sign_in(raw, "managed"), 401, "UNAUTHENTICATED")


def test_a_taken_username_and_a_short_password_are_refused_by_the_users_route(
    as_admin: httpx.Client, user: UserRecord
) -> None:
    taken = envelope(
        as_admin.post(
            "/api/v1/users",
            json={"username": user.username, "password": TEST_PASSWORD},
        ),
        422,
        "SEMANTIC_VALIDATION_ERROR",
    )
    short = envelope(
        as_admin.post("/api/v1/users", json={"username": "someone", "password": "short"}),
        400,
        "SCHEMA_VALIDATION_ERROR",
    )

    assert taken["details"]["reason"] == "username_taken"
    assert short["details"]["reason"] == "password_too_short"


def test_a_password_reset_by_an_administrator_revokes_the_old_credentials(
    raw: httpx.Client, as_admin: httpx.Client, store: SqliteArtifactStore, user: UserRecord
) -> None:
    old_cookie = session_cookie(sign_in(raw, user.username))
    old_token = make_access_token(store, user)
    assert raw.get("/api/v1/auth/me", headers={"Cookie": old_cookie}).status_code == 200

    patched = as_admin.patch(f"/api/v1/users/{user.user_id}", json={"password": A_RESET_PASSWORD})

    assert patched.status_code == 200, patched.text
    envelope(raw.get("/api/v1/auth/me", headers={"Cookie": old_cookie}), 401, "UNAUTHENTICATED")
    envelope(
        raw.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_token}"}),
        401,
        "UNAUTHENTICATED",
    )
    fresh = sign_in(raw, user.username, A_RESET_PASSWORD)
    assert fresh.status_code == 200, fresh.text


# --------------------------------------------------------------------------
# Access tokens
# --------------------------------------------------------------------------


def test_a_user_creates_lists_and_revokes_their_own_tokens(
    as_user: httpx.Client, user: UserRecord
) -> None:
    created = as_user.post(
        f"/api/v1/users/{user.user_id}/access-tokens", json={"name": "from-the-console"}
    )

    assert created.status_code == 201, created.text
    body = created.json()
    token_id = body["token"]["token_id"]
    assert token_id.startswith("tok-") and body["token"]["name"] == "from-the-console"
    assert body["token"]["user_id"] == user.user_id and body["token"]["revoked_at"] is None
    assert body["value"] and "token_hash" not in json.dumps(body)
    me = as_user.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {body['value']}"})
    assert me.status_code == 200, me.text

    listed = as_user.get(f"/api/v1/users/{user.user_id}/access-tokens")
    assert listed.json()[0]["token_id"] == token_id  # newest first
    assert len(listed.json()) == 2  # the token this fixture's client authenticates with, and ours
    assert "token_hash" not in json.dumps(listed.json())

    revoked = as_user.delete(f"/api/v1/access-tokens/{token_id}")
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["revoked_at"] is not None
    envelope(
        as_user.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {body['value']}"}),
        401,
        "UNAUTHENTICATED",
    )


def test_another_users_tokens_are_not_found_to_an_ordinary_user(
    as_user: httpx.Client, admin: UserRecord
) -> None:
    for response in (
        as_user.post(f"/api/v1/users/{admin.user_id}/access-tokens", json={"name": "theirs"}),
        as_user.get(f"/api/v1/users/{admin.user_id}/access-tokens"),
    ):
        envelope(response, 404, "RESOURCE_NOT_FOUND")


def test_an_administrator_creates_and_lists_tokens_for_anyone(
    as_admin: httpx.Client, user: UserRecord
) -> None:
    created = as_admin.post(
        f"/api/v1/users/{user.user_id}/access-tokens", json={"name": "by-admin"}
    )

    assert created.status_code == 201, created.text
    listed = as_admin.get(f"/api/v1/users/{user.user_id}/access-tokens")
    assert [item["token_id"] for item in listed.json()] == [created.json()["token"]["token_id"]]


# --------------------------------------------------------------------------
# Audit records
# --------------------------------------------------------------------------


def test_the_audit_answers_newest_first_and_filters(
    as_admin: httpx.Client,
    store: SqliteArtifactStore,
    admin: UserRecord,
    user: UserRecord,
) -> None:
    store.record_audit(admin.user_id, "create_user", "success", {"user_id": "usr-a"})
    store.record_audit(user.user_id, "sign_in", "success", {"username": user.username})
    store.record_audit(user.user_id, "sign_in", "failure", {"username": user.username})

    # Newest first, every field the record carries; the three records just written lead the page.
    records = as_admin.get("/api/v1/audit", params={"limit": 3}).json()
    assert [record["action"] for record in records] == ["sign_in", "sign_in", "create_user"]
    assert records[0]["outcome"] == "failure" and records[0]["user_id"] == user.user_id
    assert records[0]["detail"]["username"] == user.username
    assert records[0]["occurred_at"] and isinstance(records[0]["record_id"], int)

    by_action = as_admin.get("/api/v1/audit", params={"action": "create_user"}).json()
    assert [(record["action"], record["outcome"]) for record in by_action] == [
        ("create_user", "success")
    ]
    by_user = as_admin.get("/api/v1/audit", params={"user_id": admin.user_id}).json()
    assert by_user and all(record["user_id"] == admin.user_id for record in by_user)
    page = as_admin.get("/api/v1/audit", params={"limit": 1}).json()
    assert len(page) == 1 and page[0]["record_id"] == records[0]["record_id"]
    older = as_admin.get(
        "/api/v1/audit", params={"before": records[0]["record_id"], "limit": 2}
    ).json()
    assert [record["record_id"] for record in older] == [
        records[1]["record_id"],
        records[2]["record_id"],
    ]


# --------------------------------------------------------------------------
# Whose jobs and runs are whose
# --------------------------------------------------------------------------


def test_an_ordinary_user_gets_404_for_another_users_job_and_for_a_job_without_a_user(
    as_user: httpx.Client, store: SqliteArtifactStore, user: UserRecord, admin: UserRecord
) -> None:
    mine = saved_job(store, "job-mine", "key-mine", user)
    theirs = saved_job(store, "job-theirs", "key-theirs", admin)
    pre_console = saved_job(store, "job-pre-console", "key-pre", None)

    mine_response = as_user.get(f"/api/v1/jobs/{mine.job_id}")
    assert mine_response.status_code == 200, mine_response.text
    assert mine_response.json()["submitted_by_user_id"] == user.user_id
    envelope(as_user.get(f"/api/v1/jobs/{theirs.job_id}"), 404, "RESOURCE_NOT_FOUND")
    envelope(as_user.get(f"/api/v1/jobs/{pre_console.job_id}"), 404, "RESOURCE_NOT_FOUND")
    # An unknown job and one that exists but is not theirs read exactly the same.
    envelope(as_user.get("/api/v1/jobs/job-nowhere"), 404, "RESOURCE_NOT_FOUND")


def test_an_administrator_reads_any_job_and_a_job_without_a_user(
    as_admin: httpx.Client, store: SqliteArtifactStore, user: UserRecord
) -> None:
    theirs = saved_job(store, "job-theirs", "key-theirs", user)
    pre_console = saved_job(store, "job-pre-console", "key-pre", None)

    for job in (theirs, pre_console):
        response = as_admin.get(f"/api/v1/jobs/{job.job_id}")
        assert response.status_code == 200, response.text
    assert as_admin.get(f"/api/v1/jobs/{pre_console.job_id}").json()["submitted_by_user_id"] is None


def test_a_submitted_job_names_the_user_who_submitted_it(
    as_user: httpx.Client, user: UserRecord
) -> None:
    submitted = as_user.post(
        "/api/v1/jobs",
        json={"job_kind": "single_run", "scenario": plain_link().model_dump(mode="json")},
    )

    assert submitted.status_code == 201, submitted.text
    assert submitted.json()["submitted_by_user_id"] == user.user_id


def test_a_reproduction_is_recorded_to_the_user_who_asked_for_it(
    as_user: httpx.Client, user: UserRecord
) -> None:
    submitted = as_user.post(
        "/api/v1/jobs",
        json={"job_kind": "single_run", "scenario": plain_link().model_dump(mode="json")},
    ).json()
    finished = wait_for_job(as_user, submitted["job_id"])
    assert finished["status"] == "succeeded", finished

    run = as_user.get(f"/api/v1/runs/{finished['target_ref_id']}")
    assert run.status_code == 200, run.text
    replay = as_user.post(f"/api/v1/runs/{finished['target_ref_id']}/reproduce")

    assert replay.status_code == 201, replay.text
    assert replay.json()["submitted_by_user_id"] == user.user_id


def test_another_users_run_is_not_found_to_an_ordinary_user(
    as_user: httpx.Client, store: SqliteArtifactStore, admin: UserRecord
) -> None:
    saved_job(store, "job-theirs", "key-theirs", admin, target_ref_id="run-theirs")

    for response in (
        as_user.get("/api/v1/runs/run-theirs"),
        as_user.get("/api/v1/runs/run-theirs/metrics"),
        as_user.post("/api/v1/runs/run-theirs/reproduce"),
        # An unknown run reads exactly the same, so the two cannot be told apart.
        as_user.get("/api/v1/runs/run-nowhere"),
        as_user.post("/api/v1/runs/run-nowhere/reproduce"),
    ):
        envelope(response, 404, "RESOURCE_NOT_FOUND")


# --------------------------------------------------------------------------
# Cross-site request forgery
# --------------------------------------------------------------------------


def test_a_cookie_driven_state_changing_request_needs_the_console_header(
    raw: httpx.Client, user: UserRecord
) -> None:
    cookie = session_cookie(sign_in(raw, user.username))
    payload = {"job_kind": "single_run", "scenario": plain_link().model_dump(mode="json")}

    refused = raw.post("/api/v1/jobs", json=payload, headers={"Cookie": cookie})

    body = envelope(refused, 401, "UNAUTHENTICATED")
    assert body["details"]["reason"] == "csrf_header_missing"

    accepted = raw.post(
        "/api/v1/jobs",
        json=payload,
        headers={"Cookie": cookie, CSRF_HEADER: "the value the console pages set"},
    )
    assert accepted.status_code == 201, accepted.text


def test_a_bearer_driven_state_changing_request_needs_no_console_header(
    as_user: httpx.Client,
) -> None:
    submitted = as_user.post(
        "/api/v1/jobs",
        json={"job_kind": "single_run", "scenario": plain_link().model_dump(mode="json")},
    )

    assert submitted.status_code == 201, submitted.text


# --------------------------------------------------------------------------
# The interactive documentation
# --------------------------------------------------------------------------


def test_the_documentation_pages_belong_to_the_administrators(
    raw: httpx.Client, store: SqliteArtifactStore, user: UserRecord, admin: UserRecord
) -> None:
    user_token = make_access_token(store, user)
    admin_token = make_access_token(store, admin)

    for path in ("/docs", "/redoc", "/openapi.json"):
        envelope(raw.get(path), 401, "UNAUTHENTICATED")
        envelope(raw.get(path, headers={"Authorization": f"Bearer {user_token}"}), 403, "FORBIDDEN")
        allowed = raw.get(path, headers={"Authorization": f"Bearer {admin_token}"})
        assert allowed.status_code == 200, allowed.text


# --------------------------------------------------------------------------
# Once over the real HTTPS server
# --------------------------------------------------------------------------


def test_the_console_flow_holds_over_the_real_https_server(
    store: SqliteArtifactStore,
    executor: RunExecutor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    user = make_user(store, username="researcher")
    service = make_service(store, executor=executor)
    with live_gateway(service) as live:
        # Without credentials, even health refuses.
        with (
            GatewayClient(live.url, verify=live.cert_path, timeout_s=60.0) as anonymous,
            pytest.raises(UnauthenticatedError),
        ):
            anonymous.health()

        # A browser signs in over HTTPS and stays signed in by its cookie.
        trust = ssl.create_default_context(cafile=str(live.cert_path))
        with httpx.Client(base_url=live.url, verify=trust, timeout=60.0) as browser:
            signed_in = browser.post(
                "/api/v1/auth/sign-in",
                json={"username": user.username, "password": TEST_PASSWORD},
            )
            assert signed_in.status_code == 200, signed_in.text
            me = browser.get("/api/v1/auth/me")
            assert me.status_code == 200, me.text
            assert me.json()["user_id"] == user.user_id

        # A command line presents its access token.
        token = make_access_token(store, user)
        with GatewayClient(live.url, verify=live.cert_path, token=token, timeout_s=60.0) as cli:
            assert cli.health().status == "ok"
            job = cli.submit_scenario(plain_link())
            assert job.submitted_by_user_id == user.user_id
    service.close()
