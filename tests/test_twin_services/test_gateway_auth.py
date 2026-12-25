"""Seam S4: who may call the routes of the Digital Twin, and what each is answered.

The rules hold from the wire. A request without credentials is 401 before anything else is looked
at. A state-changing request that relies on the session cookie must carry the console's
``X-CSRF-Token``, and its absence is 403. A route for Administrators answers 403 to everyone else.
Another user's records — a session, a snapshot, a scene, a run, a realtime stream — are 404,
byte for byte as an unknown one is, so that nothing says whose they are; a WebSocket is refused
with the same status before it is accepted.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import open_small_session

CSRF_HEADER = "X-CSRF-Token"

#: A route of each group that anyone signed in may read.
READ_ROUTES = (
    "/api/v1/twin/venues",
    "/api/v1/twin/scenes",
    "/api/v1/twin/sessions",
    "/api/v1/twin/terminology",
    "/api/v1/twin/engines",
    "/api/v1/twin/algorithms",
    "/api/v1/twin/data-dictionary",
    "/api/v1/twin/pipeline/events",
    "/api/v1/realtime/streams",
    "/api/v1/admin/scheduler",
)


def test_a_request_without_credentials_is_unauthenticated_on_every_route(
    client: TestClient,
) -> None:
    for route in READ_ROUTES:
        body = client.get(route)
        assert body.status_code == 401, (route, body.text)
        assert body.json()["error_code"] == "UNAUTHENTICATED"
        assert body.json()["details"]["reason"] == "no_credentials"
    for route in ("/api/v1/twin/runs/run-x/playback/meta", "/api/v1/realtime/streams/s-x/snapshot"):
        assert client.get(route).status_code == 401


def test_a_websocket_without_credentials_is_refused_with_401_before_it_is_accepted(
    client: TestClient,
) -> None:
    for socket in ("ingest", "subscribe"):
        with (
            pytest.raises(WebSocketDenialResponse) as refused,
            client.websocket_connect(f"/api/v1/realtime/streams/any/{socket}"),
        ):
            pass
        assert refused.value.status_code == 401


def test_credentials_that_identify_nobody_are_unauthenticated(client: TestClient) -> None:
    refused = client.get("/api/v1/twin/venues", headers={"Authorization": "Bearer not-a-token"})

    assert refused.status_code == 401
    assert refused.json()["error_code"] == "UNAUTHENTICATED"


def _cookie_of(client: TestClient, store: SqliteArtifactStore, user: UserRecord) -> str:
    """Sign ``user`` in over HTTP and return the session cookie the answer set."""
    from test_gateway_and_cli.support import TEST_PASSWORD

    signed_in = client.post(
        "/api/v1/auth/sign-in", json={"username": user.username, "password": TEST_PASSWORD}
    )
    assert signed_in.status_code == 200, signed_in.text
    return str(signed_in.headers["set-cookie"].split(";")[0])


def test_a_cookie_driven_change_without_the_console_header_is_forbidden(
    client: TestClient, store: SqliteArtifactStore, accounts: Any
) -> None:
    """The request is identified by its cookie; what it lacks is the token only the console's own
    pages send, and that is a 403 — on the twin, the realtime and the scheduler routes alike."""
    cookie = _cookie_of(client, store, accounts.alice)
    small = {"config": {"stream_id": "cookie-stream"}}

    for refused in (
        client.post("/api/v1/realtime/streams", json=small, headers={"Cookie": cookie}),
        client.post("/api/v1/twin/venues", json={"venue": {"x": 1}}, headers={"Cookie": cookie}),
    ):
        assert refused.status_code == 403, refused.text
        assert refused.json()["error_code"] == "FORBIDDEN"
        assert refused.json()["details"]["reason"] == "csrf_header_missing"
    admin_cookie = _cookie_of(client, store, accounts.admin)
    refused = client.patch(
        "/api/v1/admin/scheduler", json={"paused": True}, headers={"Cookie": admin_cookie}
    )
    assert (refused.status_code, refused.json()["details"]["reason"]) == (
        403,
        "csrf_header_missing",
    )

    # With the header the same request is taken: it is identified, and now vouched for.
    accepted = client.post(
        "/api/v1/realtime/streams", json=small, headers={"Cookie": cookie, CSRF_HEADER: "console"}
    )
    assert accepted.status_code == 201, accepted.text
    paused = client.patch(
        "/api/v1/admin/scheduler",
        json={"paused": True},
        headers={"Cookie": admin_cookie, CSRF_HEADER: "console"},
    )
    assert paused.status_code == 200 and paused.json()["paused"] is True
    client.patch(
        "/api/v1/admin/scheduler",
        json={"paused": False},
        headers={"Cookie": admin_cookie, CSRF_HEADER: "console"},
    )


def test_an_administrators_route_answers_403_to_an_ordinary_user(as_alice: TestClient) -> None:
    """Reading the scheduler's state, changing it, running a diagnostic job, and setting up or
    listing pollers are an Administrator's alone."""
    for refused in (
        as_alice.get("/api/v1/admin/scheduler"),
        as_alice.patch("/api/v1/admin/scheduler", json={"max_job_workers": 3}),
        as_alice.patch("/api/v1/admin/scheduler", json={"paused": True}),
        as_alice.post("/api/v1/admin/scheduler/diagnostic-step"),
        as_alice.get("/api/v1/realtime/pollers"),
        as_alice.post(
            "/api/v1/realtime/pollers",
            json={"config": {"poller_id": "p", "stream_id": "s", "url": "https://example.com/x"}},
        ),
        as_alice.delete("/api/v1/realtime/pollers/p"),
    ):
        assert refused.status_code == 403, refused.text
        assert refused.json()["error_code"] == "FORBIDDEN"
    assert (
        as_alice.get("/api/v1/admin/scheduler").json()["details"]["reason"]
        == "administrator_required"
    )


def test_another_users_records_are_not_found_exactly_as_unknown_ones_are(
    as_alice: TestClient, as_bob: TestClient
) -> None:
    """Alice's session, snapshot, scene, run and realtime stream do not exist as far as Bob is
    concerned: each is a 404 whose body says no more than a 404 for an id that was never used."""
    session = open_small_session(as_alice)
    session_id = session["session_id"]
    snapshot = as_alice.post(
        "/api/v1/twin/snapshots",
        json={"session_id": session_id, "name": "first", "sim_time_s": 1.0, "state": {"x": 1}},
    )
    snapshot_id = snapshot.json()["snapshot"]["snapshot_id"]
    run = as_alice.post(f"/api/v1/twin/sessions/{session_id}/run").json()
    from .support import wait_for_job

    job = wait_for_job(as_alice, run["job_id"])
    run_id = job["result"]["run_id"]
    private = as_alice.post(
        "/api/v1/twin/scenes",
        json={
            "bundle": {
                **as_alice.get("/api/v1/twin/scenes/small-scene").json()["bundle"],
                "bundle_id": "alices-private",
                "name": "Alice's",
            }
        },
    )
    assert private.status_code == 201, private.text
    scene = private.json()["bundle"]
    as_alice.post("/api/v1/realtime/streams", json={"config": {"stream_id": "alices-stream"}})

    for not_found, unknown in (
        (f"/api/v1/twin/sessions/{session_id}", "/api/v1/twin/sessions/twin-nowhere"),
        (f"/api/v1/twin/snapshots/{snapshot_id}", "/api/v1/twin/snapshots/snap-nowhere"),
        (f"/api/v1/twin/scenes/{scene['bundle_id']}", "/api/v1/twin/scenes/nowhere"),
        (
            f"/api/v1/twin/runs/{run_id}/playback/meta",
            "/api/v1/twin/runs/run-nowhere/playback/meta",
        ),
        (
            f"/api/v1/twin/runs/{run_id}/playback/frames",
            "/api/v1/twin/runs/run-nowhere/playback/frames",
        ),
        (
            f"/api/v1/twin/runs/{run_id}/export?format=json",
            "/api/v1/twin/runs/run-nowhere/export?format=json",
        ),
        ("/api/v1/realtime/streams/alices-stream", "/api/v1/realtime/streams/nowhere"),
        (
            "/api/v1/realtime/streams/alices-stream/snapshot",
            "/api/v1/realtime/streams/nowhere/snapshot",
        ),
    ):
        theirs, nobody = as_bob.get(not_found), as_bob.get(unknown)
        assert theirs.status_code == 404, (not_found, theirs.text)
        assert nobody.status_code == 404
        assert theirs.json()["error_code"] == "RESOURCE_NOT_FOUND"
    # A change to another user's record is refused the same way, and changes nothing.
    edit = {
        "session_id": session_id,
        "edit_seq": 1,
        "base_run_id": run_id,
        "edit_time_s": 0.5,
        "delta_patch": [
            {"target_kind": "node", "target_id": "bs-2", "field": "enabled", "value": False}
        ],
    }
    assert as_bob.post(f"/api/v1/twin/sessions/{session_id}/estimate", json=edit).status_code == 404
    assert (
        as_bob.post(f"/api/v1/twin/sessions/{session_id}/recompute", json=edit).status_code == 404
    )
    assert as_bob.delete(f"/api/v1/twin/snapshots/{snapshot_id}").status_code == 404
    assert as_alice.get(f"/api/v1/twin/snapshots/{snapshot_id}").status_code == 200
    push = {
        "event_id": "e",
        "seq": 1,
        "timestamp_utc": "2026-12-25T10:00:00Z",
        "object_id": "x",
        "event_type": "kinematics",
        "payload": {"position_m": [1, 1, 1]},
    }
    assert (
        as_bob.post("/api/v1/realtime/streams/alices-stream/events", json=push).status_code == 404
    )
    assert as_alice.get("/api/v1/realtime/streams/alices-stream/snapshot").json()["received"] == 0
    # A listing never shows them either.
    assert [item["session_id"] for item in as_bob.get("/api/v1/twin/sessions").json()] == []
    assert [
        item["config"]["stream_id"]
        for item in as_bob.get("/api/v1/realtime/streams").json()["streams"]
    ] == []
    assert scene["bundle_id"] not in {
        item["bundle_id"] for item in as_bob.get("/api/v1/twin/scenes").json()["bundles"]
    }


def test_another_users_stream_is_refused_to_a_websocket_before_it_is_accepted(
    as_alice: TestClient, as_bob: TestClient
) -> None:
    as_alice.post("/api/v1/realtime/streams", json={"config": {"stream_id": "alices-stream"}})

    for socket in ("subscribe", "ingest"):
        with (
            pytest.raises(WebSocketDenialResponse) as refused,
            as_bob.websocket_connect(f"/api/v1/realtime/streams/alices-stream/{socket}"),
        ):
            pass
        assert refused.value.status_code == 404
