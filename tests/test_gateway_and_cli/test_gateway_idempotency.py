"""Seam S5 — ``Idempotency-Key`` on the Remote Job Gateway: deduplication, conflict, and the race.

A key stands for exactly one request. These tests hold the gateway to that from every side: the
same request again, a different request under the same key, sixteen threads at once, a job that
failed, and reproductions.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from wsim.contracts import (
    IdempotencyConflictError,
    JobKind,
    JobStatus,
    JobSubmitRequest,
    ReplayMode,
    SchemaValidationError,
)
from wsim.gateway import ASGITransport, GatewayClient, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import (
    EngineProbe,
    make_access_token,
    make_service,
    make_user,
    patch_link,
    plain_link,
)

RACERS = 16


def single_run(**changes: Any) -> JobSubmitRequest:
    """A single-run job from the authoring host; ``changes`` make it a different request."""
    fields: dict[str, Any] = {
        "job_kind": JobKind.SINGLE_RUN,
        "submitted_host": "dgx-spark",
        "scenario": patch_link(),
    }
    return JobSubmitRequest(**{**fields, **changes})


class Gateway:
    """A gateway on a probing engine, served to a typed client and a raw HTTP client alike,
    both presenting one signed-in user's access token."""

    def __init__(self, store: SqliteArtifactStore, probe: EngineProbe) -> None:
        self.probe = probe
        self.service = make_service(store, executor=RunExecutor(engine_factory=probe))
        self.app = create_gateway_app(service=self.service)
        token = make_access_token(store, make_user(store))
        self.raw = httpx.Client(
            transport=ASGITransport(self.app),
            base_url="http://gateway",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.client = GatewayClient(client=self.raw, token=token)

    def close(self) -> None:
        self.raw.close()
        self.service.close()


@pytest.fixture
def rig(store: SqliteArtifactStore) -> Iterator[Gateway]:
    """A gateway whose engine is a probe; its store is the test's ``store``."""
    opened = Gateway(store, EngineProbe())
    yield opened
    opened.close()


def race(action: Any, count: int) -> tuple[list[Any], list[BaseException]]:
    """Run ``action(i)`` on ``count`` threads that all start together; return results and errors."""
    start = threading.Barrier(count)
    results: list[Any] = []
    errors: list[BaseException] = []

    def attempt(index: int) -> None:
        start.wait(timeout=60.0)
        try:
            results.append(action(index))
        except BaseException as error:  # reported by the test, never swallowed silently
            errors.append(error)

    threads = [threading.Thread(target=attempt, args=(index,)) for index in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120.0)
    assert not any(thread.is_alive() for thread in threads)
    return results, errors


# --------------------------------------------------------------------------
# Deduplication and conflict
# --------------------------------------------------------------------------


def test_resending_the_same_payload_under_the_same_key_returns_the_same_job_without_rerunning(
    rig: Gateway,
) -> None:
    request = single_run()
    first = rig.client.submit_job(request, idempotency_key="dgx-spark/1")
    done = rig.client.wait_for_job(first.job_id)

    again = rig.client.submit_job(request, idempotency_key="dgx-spark/1")

    assert again == done  # the job as it stands now, not a new submission
    assert again.job_id == first.job_id and again.status is JobStatus.SUCCEEDED
    assert rig.probe.snapshot()["started"] == 1
    # A payload that differs only in key order or in fields left at their default is the same one.
    reordered = rig.client.submit_job(
        request.model_copy(update={"no_cache": False}), idempotency_key="dgx-spark/1"
    )
    assert reordered.job_id == first.job_id and rig.probe.snapshot()["started"] == 1


@pytest.mark.parametrize(
    "other",
    [
        single_run(scenario=plain_link()),
        single_run(submitted_host="another-workstation"),
        single_run(no_cache=True),
        JobSubmitRequest(
            job_kind=JobKind.REPRODUCE, submitted_host="dgx-spark", parent_run_id="run-x"
        ),
    ],
    ids=["other-scenario", "other-host", "other-flag", "other-kind"],
)
def test_the_same_key_with_a_different_payload_is_a_conflict(
    rig: Gateway, other: JobSubmitRequest
) -> None:
    request = single_run()
    claimed = rig.client.submit_job(request, idempotency_key="dgx-spark/1")
    rig.client.wait_for_job(claimed.job_id)

    with pytest.raises(IdempotencyConflictError) as conflict:
        rig.client.submit_job(other, idempotency_key="dgx-spark/1")

    assert conflict.value.http_status == 409
    assert conflict.value.details["idempotency_key"] == "dgx-spark/1"
    assert conflict.value.details["claimed_by_job_id"] == claimed.job_id
    assert rig.probe.snapshot()["started"] == 1
    # The refused request left no job behind, and the claimed one is untouched.
    assert rig.client.get_job(claimed.job_id).job_id == claimed.job_id


def test_the_conflict_is_a_409_error_envelope_on_the_wire(rig: Gateway) -> None:
    rig.client.submit_job(single_run(), idempotency_key="dgx-spark/1")

    response = rig.raw.post(
        "/api/v1/jobs",
        json=single_run(scenario=plain_link()).model_dump(mode="json"),
        headers={"Idempotency-Key": "dgx-spark/1"},
    )

    assert response.status_code == 409
    envelope = response.json()
    assert set(envelope) == {"error_code", "message", "details"}
    assert envelope["error_code"] == "IDEMPOTENCY_CONFLICT"
    assert envelope["details"]["reason"] == "payload_mismatch"


def test_without_a_key_every_submission_is_its_own_job(rig: Gateway) -> None:
    request = single_run()

    first = rig.client.submit_job(request)
    second = rig.client.submit_job(request)
    rig.client.wait_for_job(first.job_id)
    rig.client.wait_for_job(second.job_id)

    assert first.job_id != second.job_id
    assert rig.probe.snapshot()["started"] == 2


def test_a_blank_key_is_not_a_key(rig: Gateway) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        rig.client.submit_job(single_run(), idempotency_key="   ")

    assert refused.value.details["reason"] == "blank_idempotency_key"
    assert rig.probe.snapshot()["started"] == 0


# --------------------------------------------------------------------------
# The race
# --------------------------------------------------------------------------


def test_sixteen_concurrent_submissions_of_one_key_admit_exactly_one_execution(
    rig: Gateway,
) -> None:
    request = single_run()
    rig.probe.gate = threading.Event()  # the first execution stays in flight while others arrive

    submitted, errors = race(
        lambda _: rig.client.submit_job(request, idempotency_key="dgx-spark/race"), RACERS
    )
    in_flight = {job.status for job in submitted}
    rig.probe.gate.set()
    finished = rig.client.wait_for_job(submitted[0].job_id)

    assert errors == []
    assert len(submitted) == RACERS
    # One job for sixteen submissions: whichever thread won, every answer names that job.
    assert len({job.job_id for job in submitted}) == 1
    assert all(job.idempotency_key == "dgx-spark/race" for job in submitted)
    assert in_flight <= {JobStatus.PENDING, JobStatus.RUNNING}
    assert finished.status is JobStatus.SUCCEEDED
    assert rig.probe.snapshot()["started"] == 1


def test_concurrent_submissions_under_different_keys_are_distinct_jobs(rig: Gateway) -> None:
    request = single_run()

    submitted, errors = race(
        lambda index: rig.client.submit_job(request, idempotency_key=f"dgx-spark/{index}"), 4
    )
    for job in submitted:
        rig.client.wait_for_job(job.job_id)

    assert errors == []
    assert len({job.job_id for job in submitted}) == 4
    assert rig.probe.snapshot()["started"] == 4


def test_a_failed_job_is_returned_as_it_stands_and_never_run_again(rig: Gateway) -> None:
    rig.probe.fail = True
    request = single_run()
    first = rig.client.submit_job(request, idempotency_key="dgx-spark/failing")
    failed = rig.client.wait_for_job(first.job_id)
    rig.probe.fail = False

    again = rig.client.submit_job(request, idempotency_key="dgx-spark/failing")

    assert failed.status is JobStatus.FAILED
    assert again == failed
    assert rig.probe.snapshot()["started"] == 1  # a replay does not "retry" a failed job


# --------------------------------------------------------------------------
# Reproduction
# --------------------------------------------------------------------------


def test_a_reproduction_claimed_under_a_key_is_submitted_once(rig: Gateway) -> None:
    parent = rig.client.wait_for_job(rig.client.submit_scenario(plain_link()).job_id)
    run_id = parent.target_ref_id

    first = rig.client.reproduce(run_id, idempotency_key="replay-1")
    again = rig.client.reproduce(run_id, idempotency_key="replay-1")
    done = rig.client.wait_for_job(first.job_id)

    assert first.job_id == again.job_id == done.job_id
    assert done.status is JobStatus.SUCCEEDED
    # One run, one reproduction: the parent and its replay are the only two engine starts.
    assert rig.probe.snapshot()["started"] == 2
    with pytest.raises(IdempotencyConflictError):
        rig.client.reproduce(run_id, replay_mode=ReplayMode.LIVE_REEXEC, idempotency_key="replay-1")
