"""What the second review of T06 found, held from the wire and from the store's own door (seam S4).

Two sessions may run one and the same ``ScenarioSpec`` and differ in what is not in it, and each
must archive a run of its own; and a job that is cancelled in the instant between the gateway
reading that it is running and writing that it has finished must stay cancelled.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from wsim.contracts import JobKind, JobStatus, JobSubmitRequest, TimelineAction
from wsim.gateway import GatewayService
from wsim.gateway.job_options import JobRunOptions
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .support import open_small_session, small_scene, small_venue, wait_for_job

#: The statuses in which a job is no longer running.
ENDED = {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}

# --------------------------------------------------------------------------
# 1. Sessions that share a scenario each get a run of their own
# --------------------------------------------------------------------------


def test_sessions_that_run_one_and_the_same_scenario_each_archive_a_run_of_their_own(
    as_alice: TestClient, as_bob: TestClient
) -> None:
    """Two sessions may run one and the same ``ScenarioSpec`` and differ in what is not in it: the
    length of their statistics windows, the venue they are in, or the timed switches of their
    scene. Each must archive a run of its own with the manifest it asked for; the second must not
    be refused because the first's run has already succeeded."""
    alices = small_venue(live_site=False)
    bobs = small_venue(live_site=False).model_copy(update={"venue_id": "bobs-venue"})
    for client, venue in ((as_alice, alices), (as_bob, bobs)):
        stored = client.post("/api/v1/twin/venues", json={"venue": venue.model_dump(mode="json")})
        assert stored.status_code == 201, stored.text
    plain = small_scene(alices, duration_s=1.0)
    elsewhere = small_scene(bobs, duration_s=1.0)
    switched = plain.model_copy(
        update={
            "timeline_actions": (
                TimelineAction(
                    action_id="bs-2-off",
                    kind="station_switch",
                    at_s=0.5,
                    target_id="bs-2",
                    params={"on": False},
                ),
            )
        }
    )
    assert elsewhere.scenario == plain.scenario
    assert switched.scenario == plain.scenario
    cases = [
        ("a window of 100 ms", as_alice, plain, 100),
        ("a window of 200 ms, the same scene", as_alice, plain, 200),
        ("a window of 100 ms, in another venue", as_bob, elsewhere, 100),
        ("a station switched off by the timeline", as_alice, switched, 100),
    ]

    jobs: list[tuple[TestClient, dict[str, Any]]] = []
    for _difference, client, scene, window_ms in cases:
        opened = client.post(
            "/api/v1/twin/sessions",
            json={
                "bundle": scene.model_dump(mode="json"),
                "engine_backend": "python_ref",
                "window_ms": window_ms,
            },
        )
        assert opened.status_code == 201, opened.text
        queued = client.post(f"/api/v1/twin/sessions/{opened.json()['session_id']}/run")
        assert queued.status_code == 202, queued.text
        jobs.append((client, wait_for_job(client, queued.json()["job_id"])))

    assert [job["status"] for _client, job in jobs] == ["succeeded"] * len(cases), jobs
    run_ids = [job["result"]["run_id"] for _client, job in jobs]
    assert len(set(run_ids)) == len(cases)
    read = [
        client.get(f"/api/v1/runs/{run_id}").json()["manifest"]
        for (client, _job), run_id in zip(jobs, run_ids, strict=True)
    ]
    again = [
        client.get(f"/api/v1/runs/{run_id}").json()["manifest"]
        for (client, _job), run_id in zip(jobs, run_ids, strict=True)
    ]
    assert again == read  # each record is whole, and was not written over by a later run
    assert [manifest["runner_state"] for manifest in read] == ["succeeded"] * len(cases)
    assert [manifest["window_ms"] for manifest in read] == [100, 200, 100, 100]
    assert [manifest["venue_ref"] for manifest in read] == [
        "small-venue@1.0.0",
        "small-venue@1.0.0",
        "bobs-venue@1.0.0",
        "small-venue@1.0.0",
    ]


# --------------------------------------------------------------------------
# 2. A job cancelled as it was being recorded as finished stays cancelled
# --------------------------------------------------------------------------


def test_a_job_cancelled_as_the_gateway_was_recording_it_as_finished_stays_cancelled(
    as_alice: TestClient,
    service: GatewayService,
    store: SqliteArtifactStore,
    accounts: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gateway reads that a job is running, then writes how it ended. If a later edit cancels
    the job in between — as a twin session's edit does to the recomputations it supersedes — the
    write must not put ``succeeded`` over the cancellation: the end of a job is recorded in one
    statement that holds only while the job is still running."""
    session_id = open_small_session(as_alice, live_site=False)["session_id"]
    venue = small_venue(live_site=False)
    alice: UserRecord = accounts.alice
    # The cancellation is let in by the job itself, at the very end of its run: after this the
    # next time the gateway reads the job it is to record the job's end.
    armed = threading.Event()
    fired: list[str] = []

    def arm(_run: Any) -> dict[str, Any]:
        armed.set()
        return {}

    read_job = store.get_job

    def read_then_cancel(job_id: str) -> Any:
        snapshot = read_job(job_id)
        if armed.is_set() and snapshot.status is JobStatus.RUNNING and not fired:
            fired.append(job_id)
            store.cancel_superseded_session_jobs(session_id, before_edit_seq=2)
        return snapshot

    answers: list[bool] = []
    finish = store.finish_running_job

    def finishing(job_id: str, **fields: Any) -> bool:
        answers.append(finish(job_id, **fields))
        return answers[-1]

    monkeypatch.setattr(store, "get_job", read_then_cancel)
    monkeypatch.setattr(store, "finish_running_job", finishing)
    queued = service.submit_job(
        JobSubmitRequest(
            job_kind=JobKind.SINGLE_RUN,
            submitted_host="twin-gateway",
            scenario=small_scene(venue).scenario,
            venue_ref=f"{venue.venue_id}@{venue.version}",
            window_ms=100,
        ),
        f"twin-run:{session_id}:cancelled-as-it-finished",
        actor=alice,
        job_options=JobRunOptions(session_id=session_id, edit_seq=1, result_of=arm),
    )

    # The job is waited for through the store's own unwrapped reading: a reading of the job by
    # this thread — as following it over HTTP does — must not be the one the cancellation is let
    # in by, or it would land before the gateway came to record the job's end.
    deadline = time.monotonic() + 120.0
    while read_job(queued.job_id).status not in ENDED and time.monotonic() < deadline:
        time.sleep(0.02)
    assert read_job(queued.job_id).status in ENDED, "the job did not end"
    job = as_alice.get(f"/api/v1/jobs/{queued.job_id}").json()

    assert fired == [queued.job_id], "the cancellation did not land where the test meant it to"
    assert job["status"] == "cancelled", job
    # The gateway did come to record the job's end after its reading, and the store refused.
    assert answers == [False]
    assert job["result"]["reason"] == "superseded"
    kept = store.get_job(queued.job_id)
    assert kept.status is JobStatus.CANCELLED and not kept.target_ref_id
    # A job that has ended is never ended again, by whoever asks.
    assert not store.finish_running_job(
        queued.job_id,
        status=JobStatus.SUCCEEDED,
        error_code=None,
        result={},
        target_ref_id="run-someone-else-s",
    )
    assert store.get_job(queued.job_id) == kept


def test_the_end_of_a_job_is_recorded_in_one_statement_that_holds_only_while_it_runs(
    store: SqliteArtifactStore, accounts: Any
) -> None:
    """``finish_running_job`` is the one way a job's end is written: it takes effect only for a
    job that is running, and writes everything the end consists of."""
    from wsim.contracts import JobRecord

    def a_job(key: str, status: JobStatus) -> JobRecord:
        job_id = f"job-{key}"
        cancelled = status is JobStatus.CANCELLED
        store.save_job(
            JobRecord(
                job_id=job_id,
                idempotency_key=f"key-{key}",
                job_kind=JobKind.SINGLE_RUN,
                status=JobStatus.PENDING,
                result={"trace_id": "trace-1", "as_admitted": True},
                submitted_by_user_id=accounts.alice.user_id,
                session_id="session-1" if cancelled else None,
                edit_seq=1 if cancelled else None,
            )
        )
        if status is JobStatus.RUNNING:
            assert store.claim_pending_job(job_id)
        elif cancelled:
            store.cancel_superseded_session_jobs("session-1", before_edit_seq=2)
        elif status is JobStatus.FAILED:
            store.save_job(store.get_job(job_id).model_copy(update={"status": JobStatus.FAILED}))
        return store.get_job(job_id)

    ended = a_job("ended", JobStatus.RUNNING)
    assert store.finish_running_job(
        ended.job_id,
        status=JobStatus.SUCCEEDED,
        error_code=None,
        result={"trace_id": "trace-1", "run_id": "run-1"},
        target_ref_id="run-1",
    )
    finished = store.get_job(ended.job_id)
    assert (finished.status, finished.target_ref_id) == (JobStatus.SUCCEEDED, "run-1")
    assert finished.result == {"trace_id": "trace-1", "run_id": "run-1"}

    for key, status in (
        ("pending", JobStatus.PENDING),
        ("cancelled", JobStatus.CANCELLED),
        ("failed", JobStatus.FAILED),
    ):
        job = a_job(key, status)
        assert not store.finish_running_job(
            job.job_id,
            status=JobStatus.SUCCEEDED,
            error_code=None,
            result={"run_id": "run-other"},
            target_ref_id="run-other",
        )
        assert store.get_job(job.job_id).status is status
        assert not store.get_job(job.job_id).target_ref_id
