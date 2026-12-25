"""Seam S4: the administrator's control of the job scheduler, and the Realtime Ingest's routes.

The scheduler is controlled for real. Pausing it leaves new jobs pending; resuming it starts the
waiting jobs in the order they were submitted; widening the limit lets more jobs run at once, at
once. Each change is written down. A diagnostic job passes through all six stages of the pipeline,
and its call records are found by the job, by the run and by the trace.

The realtime routes take events in over HTTP and over a WebSocket, read a stream only for whoever
may read it, and refuse a poller pointed at anything but a public host.
"""

from __future__ import annotations

import csv
import io
import json
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_gateway_and_cli.support import EngineProbe, make_access_token, plain_link

from wsim.gateway import GatewayService, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import envelope, wait_for_job

STAGES = [
    "gateway_ingest",
    "compile_validate",
    "materialize",
    "engine_run",
    "analyze_verify",
    "archive",
]
SCHEDULER = "/api/v1/admin/scheduler"


def submit(client: TestClient, scenario_id: str = "plain-link") -> str:
    response = client.post(
        "/api/v1/jobs",
        json={
            "job_kind": "single_run",
            "scenario": plain_link(duration_s=0.3, scenario_id=scenario_id).model_dump(mode="json"),
        },
    )
    assert response.status_code == 201, response.text
    return str(response.json()["job_id"])


def wait_until(condition: Any, *, timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("the gateway did not reach the expected state in time")
        time.sleep(0.01)


# --------------------------------------------------------------------------
# The scheduler
# --------------------------------------------------------------------------


def test_a_paused_scheduler_leaves_new_jobs_pending_and_resuming_backfills_them(
    as_alice: TestClient, as_admin: TestClient
) -> None:
    """Two jobs submitted while the scheduler is paused wait as ``pending``. Resuming starts both,
    the one submitted first first, and both end succeeded."""
    assert as_admin.patch(SCHEDULER, json={"paused": True}).json()["paused"] is True
    try:
        first = submit(as_alice, "paused-1")
        second = submit(as_alice, "paused-2")
        time.sleep(0.4)
        status = as_admin.get(SCHEDULER).json()
        assert (
            status["paused"] is True and status["jobs_pending"] == 2 and status["jobs_running"] == 0
        )
        assert as_alice.get(f"/api/v1/jobs/{first}").json()["status"] == "pending"
        assert as_alice.get(f"/api/v1/jobs/{second}").json()["status"] == "pending"
    finally:
        resumed = as_admin.patch(SCHEDULER, json={"paused": False})

    assert resumed.json()["paused"] is False
    assert wait_for_job(as_alice, first)["status"] == "succeeded"
    assert wait_for_job(as_alice, second)["status"] == "succeeded"
    # One worker ran them one after the other, in the order they were submitted.
    assert as_admin.patch(SCHEDULER, json={"max_job_workers": 1}).status_code == 200
    third = submit(as_alice, "queued-3")
    fourth = submit(as_alice, "queued-4")
    wait_for_job(as_alice, third)
    wait_for_job(as_alice, fourth)
    started = {}
    for job_id in (third, fourth):
        records = as_alice.get("/api/v1/twin/pipeline/events", params={"job_id": job_id}).json()
        started[job_id] = next(r["started_at"] for r in records if r["stage"] == "engine_run")
    assert started[third] <= started[fourth]


def test_the_limit_on_running_jobs_is_enFORCED_AND_TAKES_EFFECT_AT_ONCE(
    store: SqliteArtifactStore, accounts: Any
) -> None:
    """With one worker one job runs however many wait; raising the limit to three lets three run
    together, without waiting for the ones running to finish."""
    probe = EngineProbe()
    probe.gate = threading.Event()
    service = GatewayService(store, executor=RunExecutor(engine_factory=probe), max_job_workers=1)
    app = create_gateway_app(service=service)
    try:
        with (
            TestClient(
                app, headers={"Authorization": "Bearer " + make_access_token(store, accounts.alice)}
            ) as alice,
            TestClient(
                app, headers={"Authorization": "Bearer " + make_access_token(store, accounts.admin)}
            ) as admin,
        ):
            jobs = [submit(alice, f"scale-{index}") for index in range(3)]
            wait_until(lambda: probe.snapshot()["running"] == 1)
            time.sleep(0.2)
            assert probe.snapshot()["peak_running"] == 1
            assert admin.get(SCHEDULER).json()["active_workers"] == 1

            widened = admin.patch(SCHEDULER, json={"max_job_workers": 3})

            assert widened.status_code == 200 and widened.json()["max_job_workers"] == 3
            wait_until(lambda: probe.snapshot()["running"] == 3)
            assert probe.snapshot()["peak_running"] == 3
            probe.gate.set()
            for job_id in jobs:
                assert wait_for_job(alice, job_id)["status"] == "succeeded", job_id
    finally:
        probe.gate.set()
        service.close()


def test_a_limit_outside_its_range_changes_nothing(as_admin: TestClient) -> None:
    before = as_admin.get(SCHEDULER).json()["max_job_workers"]

    refused = as_admin.patch(SCHEDULER, json={"max_job_workers": 33})
    body = envelope(refused, 400, "SCHEMA_VALIDATION_ERROR")
    assert body["details"]["reason"] == "limit_out_of_range"
    assert as_admin.get(SCHEDULER).json()["max_job_workers"] == before
    # A limit that is not a positive number is refused by the contract itself, before the gateway.
    for limit in (0, -1):
        envelope(
            as_admin.patch(SCHEDULER, json={"max_job_workers": limit}),
            400,
            "SCHEMA_VALIDATION_ERROR",
        )
        assert as_admin.get(SCHEDULER).json()["max_job_workers"] == before
    # The ends of the range are within it.
    for limit in (32, 1):
        assert (
            as_admin.patch(SCHEDULER, json={"max_job_workers": limit}).json()["max_job_workers"]
            == limit
        )
    as_admin.patch(SCHEDULER, json={"max_job_workers": before})
    envelope(as_admin.patch(SCHEDULER, json={}), 400, "SCHEMA_VALIDATION_ERROR")


def test_every_change_to_the_scheduler_is_written_down(as_admin: TestClient) -> None:
    before = as_admin.get(SCHEDULER).json()

    as_admin.patch(SCHEDULER, json={"max_job_workers": before["max_job_workers"] + 1})
    as_admin.patch(SCHEDULER, json={"paused": True})
    unchanged = as_admin.patch(SCHEDULER, json={"paused": True})  # nothing changes: nothing written

    records = [
        record
        for record in as_admin.get("/api/v1/audit", params={"action": "scheduler_control"}).json()
        if record["outcome"] == "success"
    ]
    assert unchanged.status_code == 200
    # The audit is read newest first.
    assert [record["detail"]["changes"] for record in records] == [
        {"paused": {"from": False, "to": True}},
        {
            "max_job_workers": {
                "from": before["max_job_workers"],
                "to": before["max_job_workers"] + 1,
            }
        },
    ]
    as_admin.patch(SCHEDULER, json={"paused": False, "max_job_workers": before["max_job_workers"]})


def test_a_diagnostic_job_passes_through_all_six_stages_and_its_records_are_found(
    as_admin: TestClient, as_alice: TestClient
) -> None:
    queued = as_admin.post(f"{SCHEDULER}/diagnostic-step")

    assert queued.status_code == 202, queued.text
    job_id = queued.json()["job_id"]
    job = wait_for_job(as_admin, job_id)
    run_id = job["result"]["run_id"]
    assert job["status"] == "succeeded", job
    records = as_admin.get("/api/v1/twin/pipeline/events", params={"job_id": job_id}).json()
    assert [record["stage"] for record in records] == STAGES
    assert all(record["status"] == "succeeded" for record in records)
    assert all(record["elapsed_ms"] >= 0.0 and record["finished_at"] for record in records)
    assert {record["run_id"] for record in records} == {run_id}
    assert {record["trace_id"] for record in records} == {job["result"]["trace_id"]}
    # The chain is found by the run and by the trace as well as by the job.
    by_run = as_admin.get("/api/v1/twin/pipeline/events", params={"run_id": run_id}).json()
    by_trace = as_admin.get(
        "/api/v1/twin/pipeline/events", params={"trace_id": job["result"]["trace_id"]}
    ).json()
    assert (
        [record["event_id"] for record in by_run]
        == [record["event_id"] for record in by_trace]
        == [record["event_id"] for record in records]
    )
    # What each stage was given and answered is a redacted summary, never the scenario itself.
    ingest = records[0]
    assert ingest["api_path"] == "/api/v1/admin/scheduler/diagnostic-step"
    assert ingest["request_summary"]["scenario_id"] == "pipeline-diagnostic"
    assert "scenario" not in ingest["request_summary"]
    assert records[1]["response_summary"]["build_plan_digest"] == job["result"]["build_plan_digest"]
    assert records[-1]["response_summary"]["run_id"] == run_id


def test_pipeline_records_are_exported_as_csv_and_json(
    as_admin: TestClient, as_alice: TestClient
) -> None:
    job_id = submit(as_alice, "exported")
    finished = wait_for_job(as_alice, job_id)
    run_id = finished["result"]["run_id"]

    csv_document = as_admin.get(
        "/api/v1/twin/pipeline/events/export", params={"format": "csv", "job_id": job_id}
    )
    json_document = as_admin.get(
        "/api/v1/twin/pipeline/events/export", params={"format": "json", "run_id": run_id}
    )

    assert csv_document.status_code == 200 and csv_document.headers["content-type"].startswith(
        "text/csv"
    )
    rows = list(csv.DictReader(io.StringIO(csv_document.text)))
    assert [row["stage"] for row in rows] == STAGES
    assert all(row["job_id"] == job_id and row["run_id"] == run_id for row in rows)
    assert csv_document.headers["etag"] and json_document.headers["etag"]
    document = json_document.json()
    assert document["format"] == "json" and document["record_count"] == 6
    assert document["records"][0]["job_id"] == job_id
    assert (
        document["records_sha256"]
        == json.loads(
            as_admin.get(
                "/api/v1/twin/pipeline/events/export", params={"format": "json", "job_id": job_id}
            ).text
        )["records_sha256"]
    )
    # Another user's pipeline is not found to an ordinary user: not by its job, and not by
    # the trace its records are found by.
    theirs = wait_for_job(as_admin, submit(as_admin, "the-administrators"))
    for parameters in ({"job_id": theirs["job_id"]}, {"trace_id": theirs["result"]["trace_id"]}):
        envelope(
            as_alice.get("/api/v1/twin/pipeline/events", params=parameters),
            404,
            "RESOURCE_NOT_FOUND",
        )


# --------------------------------------------------------------------------
# Realtime Ingest
# --------------------------------------------------------------------------


def event(seq: int, at: str | None = None, **payload: Any) -> dict[str, Any]:
    """One kinematics event of a probe, stamped now unless a moment is given: whether an event is
    current is judged against the platform's clock."""
    from datetime import UTC, datetime

    return {
        "event_id": f"e-{seq}",
        "seq": seq,
        "timestamp_utc": at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        "object_id": "DOG-01",
        "event_type": "kinematics",
        "payload": {"position_m": [1.0 + seq / 10.0, 2.0, 0.5], **payload},
    }


@pytest.fixture
def stream(as_alice: TestClient) -> str:
    created = as_alice.post(
        "/api/v1/realtime/streams",
        json={
            "config": {
                "stream_id": "lab-stream",
                "binding_map": {"raw_to_node_id": {"DOG-01": "dog-01"}},
            }
        },
    )
    assert created.status_code == 201, created.text
    return "lab-stream"


def test_events_are_pushed_as_a_batch_an_array_one_event_or_ndjson(
    as_alice: TestClient, stream: str
) -> None:
    now = None
    batch = {"schema_version": "1.0", "stream_id": stream, "events": [event(1, now), event(2, now)]}
    array = [event(3, now)]
    single = event(4, now)
    ndjson = "\n".join(json.dumps(event(seq, now)) for seq in (5, 6))

    answers = [
        as_alice.post(f"/api/v1/realtime/streams/{stream}/events", json=batch),
        as_alice.post(f"/api/v1/realtime/streams/{stream}/events", json=array),
        as_alice.post(f"/api/v1/realtime/streams/{stream}/events", json=single),
        as_alice.post(
            f"/api/v1/realtime/streams/{stream}/events",
            content=ndjson,
            headers={"content-type": "application/x-ndjson"},
        ),
    ]

    assert [answer.status_code for answer in answers] == [200, 200, 200, 200], [
        a.text for a in answers
    ]
    assert answers[0].json()["live"] == 2 and answers[0].json()["received"] == 2
    assert answers[3].json()["live"] == 2
    snapshot = as_alice.get(f"/api/v1/realtime/streams/{stream}/snapshot").json()
    assert (snapshot["received"], snapshot["live"], snapshot["rejected"]) == (6, 6, 0)
    assert [(entity["node_id"], entity["position_m"]) for entity in snapshot["entities"]] == [
        ("dog-01", [1.6, 2.0, 0.5])
    ]
    recent = as_alice.get(f"/api/v1/realtime/streams/{stream}/events", params={"limit": 2}).json()
    assert [record["event"]["seq"] for record in recent] == [5, 6]


def test_a_malformed_event_is_refused_on_its_own_and_the_rest_are_taken_in(
    as_alice: TestClient, stream: str
) -> None:
    broken = {**event(1), "payload": {"position_m": [float("nan"), 1.0, 1.0]}}
    text = "\n".join(
        [json.dumps(event(1)), "not json at all", json.dumps(broken), json.dumps(event(2))]
    )

    answer = as_alice.post(
        f"/api/v1/realtime/streams/{stream}/events",
        content=text,
        headers={"content-type": "application/x-ndjson"},
    )

    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert (body["received"], body["live"], body["rejected"]) == (4, 2, 2)
    assert sorted(refusal["index"] for refusal in body["rejections"]) == [1, 2]
    refused = as_alice.get(f"/api/v1/realtime/streams/{stream}/rejections").json()
    assert len(refused) == 2 and all(item["reason"] for item in refused)


def test_a_push_larger_than_eight_mebIBYTES_is_refused_whole(
    as_alice: TestClient, stream: str
) -> None:
    oversized = b"x" * (8 * 1024 * 1024 + 1)

    refused = as_alice.post(
        f"/api/v1/realtime/streams/{stream}/events",
        content=oversized,
        headers={"content-type": "application/x-ndjson"},
    )

    body = envelope(refused, 400, "SCHEMA_VALIDATION_ERROR")
    assert body["details"]["reason"] == "too_many_bytes"
    assert as_alice.get(f"/api/v1/realtime/streams/{stream}/snapshot").json()["received"] == 0


def test_events_reach_a_subscriber_over_a_websocket(as_alice: TestClient, stream: str) -> None:
    with as_alice.websocket_connect(f"/api/v1/realtime/streams/{stream}/subscribe") as subscriber:
        pushed = as_alice.post(f"/api/v1/realtime/streams/{stream}/events", json=[event(1)])

        received = json.loads(subscriber.receive_text())

    assert pushed.status_code == 200
    assert received["event"]["seq"] == 1 and received["node_id"] == "dog-01"
    assert received["stream_id"] == stream and received["status"] == "live"


def test_a_collector_pushes_over_a_websocket_and_is_answered_for_each_push(
    as_alice: TestClient, stream: str
) -> None:
    with as_alice.websocket_connect(f"/api/v1/realtime/streams/{stream}/ingest") as collector:
        collector.send_text(json.dumps([event(1), event(2)]))
        first = json.loads(collector.receive_text())
        collector.send_text("this is not a push")
        refused = json.loads(collector.receive_text())
        collector.send_text(json.dumps(event(3)))
        second = json.loads(collector.receive_text())

    assert (first["received"], first["live"]) == (2, 2)
    assert (refused["received"], refused["rejected"]) == (1, 1)
    assert (second["received"], second["live"]) == (1, 1)
    # The line that could not be read was received too, and counted as refused.
    assert as_alice.get(f"/api/v1/realtime/streams/{stream}/snapshot").json()["received"] == 4


def test_a_stream_is_listed_read_and_written_again_only_by_its_owner(
    as_alice: TestClient, as_bob: TestClient
) -> None:
    created = as_alice.post(
        "/api/v1/realtime/streams", json={"config": {"stream_id": "mine", "stale_after_ms": 5000.0}}
    )

    assert created.status_code == 201 and created.json()["config"]["stale_after_ms"] == 5000.0
    listed = as_alice.get("/api/v1/realtime/streams").json()["streams"]
    assert [item["config"]["stream_id"] for item in listed] == ["mine"]
    rewritten = as_alice.post(
        "/api/v1/realtime/streams", json={"config": {"stream_id": "mine", "stale_after_ms": 1000.0}}
    )
    assert rewritten.status_code == 201 and rewritten.json()["config"]["stale_after_ms"] == 1000.0
    assert as_bob.get("/api/v1/realtime/streams").json()["streams"] == []
    envelope(
        as_bob.post("/api/v1/realtime/streams", json={"config": {"stream_id": "mine"}}),
        404,
        "RESOURCE_NOT_FOUND",
    )
    assert (
        as_alice.get("/api/v1/realtime/streams/mine").json()["config"]["stale_after_ms"] == 1000.0
    )


def test_a_push_naming_another_stream_in_its_envelope_is_refused(
    as_alice: TestClient, stream: str
) -> None:
    batch = {"schema_version": "1.0", "stream_id": "another-stream", "events": [event(1)]}

    refused = as_alice.post(f"/api/v1/realtime/streams/{stream}/events", json=batch)

    body = envelope(refused, 400, "SCHEMA_VALIDATION_ERROR")
    assert body["details"]["reason"] == "another_stream"


# --------------------------------------------------------------------------
# Pollers
# --------------------------------------------------------------------------


def poller(url: str, **headers: str) -> dict[str, Any]:
    return {
        "config": {
            "poller_id": "collector",
            "stream_id": "lab-stream",
            "url": url,
            "headers": headers,
            "poll_interval_ms": 250.0,
        }
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9/events",
        "http://localhost:9/events",
        "http://10.0.0.1/events",
        "http://192.168.1.10/events",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/events",
        "ftp://example.com/events",
        "https://user:secret@example.com/events",
    ],
)
def test_a_poller_pointed_at_anything_but_a_public_host_is_refused_and_never_stored(
    as_admin: TestClient, stream: str, url: str
) -> None:
    refused = as_admin.post("/api/v1/realtime/pollers", json=poller(url))

    envelope(refused, 400, "SCHEMA_VALIDATION_ERROR")
    assert as_admin.get("/api/v1/realtime/pollers").json()["pollers"] == []


def test_a_poller_for_a_public_host_is_stored_and_its_secrets_are_never_repeated(
    as_admin: TestClient, stream: str
) -> None:
    stored = as_admin.post(
        "/api/v1/realtime/pollers",
        json=poller(
            "https://93.184.216.34/events",
            **{"Authorization": "Bearer s3cr3t-token", "X-Api-Key": "k3y"},
        ),
    )

    assert stored.status_code == 201, stored.text
    body = stored.json()
    assert body["header_names"] == ["Authorization", "X-Api-Key"]
    assert body["poll_interval_ms"] == 250.0 and body["enabled"] is True
    listed = as_admin.get("/api/v1/realtime/pollers").json()["pollers"]
    assert [item["poller_id"] for item in listed] == ["collector"]
    audit = as_admin.get("/api/v1/audit", params={"action": "realtime_pollers"}).json()
    assert audit and audit[0]["detail"]["header_names"] == ["Authorization", "X-Api-Key"]
    for text in (stored.text, json.dumps(listed), json.dumps(audit)):
        assert "s3cr3t-token" not in text and "k3y" not in text

    removed = as_admin.delete("/api/v1/realtime/pollers/collector")

    assert removed.status_code == 200 and removed.json()["poller_id"] == "collector"
    assert as_admin.get("/api/v1/realtime/pollers").json()["pollers"] == []
    envelope(as_admin.delete("/api/v1/realtime/pollers/collector"), 404, "RESOURCE_NOT_FOUND")
    # The stream the poller fetched for stays configured.
    assert as_admin.get("/api/v1/realtime/streams/lab-stream").status_code == 200


def test_a_poller_is_refUSED_FOR_A_STREAM_THE_ADMINISTRATOR_CANNOT_SEE_AS_NOBODY(
    as_admin: TestClient, as_alice: TestClient
) -> None:
    as_alice.post("/api/v1/realtime/streams", json={"config": {"stream_id": "alices-stream"}})

    refused = as_admin.post(
        "/api/v1/realtime/pollers",
        json={
            "config": {"poller_id": "p", "stream_id": "nowhere", "url": "https://93.184.216.34/x"}
        },
    )

    envelope(refused, 404, "RESOURCE_NOT_FOUND")
    assert as_admin.get("/api/v1/realtime/pollers").json()["pollers"] == []
