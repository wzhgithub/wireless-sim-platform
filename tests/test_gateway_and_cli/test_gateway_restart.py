"""What the gateway does about the jobs that were running when it stopped (ADR-0016).

The gateway runs jobs on workers of its own process. When the process stops — the pod is evicted,
the node loses power, the image is replaced — a job that was running can never end by its own
hand: nothing is left to record how it ended. So the gateway that starts after it marks every job
still recorded as running as interrupted by a restart. Such a job has ended, can be submitted
again, and may be resumed from the last checkpoint a run of its own saved. What was pending when
the gateway stopped, and what had already ended, is not touched: a pending job is still queued.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from wsim.contracts import ExperimentSpec, JobKind, JobRecord, JobStatus, JobSubmitRequest
from wsim.gateway import GatewayService
from wsim.scheduler import EXPERIMENT_FAILED, EXPERIMENT_RUNNING, RunExecutor
from wsim.store import RESTART_INTERRUPTED, SqliteArtifactStore

from .support import lenient_plugins, make_service, plain_link


def _job(job_id: str, status: JobStatus, *, kind: JobKind = JobKind.SINGLE_RUN) -> JobRecord:
    return JobRecord(
        job_id=job_id,
        idempotency_key=f"key-{job_id}",
        job_kind=kind,
        target_ref_id="exp-1" if kind is JobKind.EXPERIMENT else "",
        status=status,
    )


def _persist_recoverable_pending(store: SqliteArtifactStore, job_id: str) -> None:
    store.save_job(_job(job_id, JobStatus.PENDING))
    payload = JobSubmitRequest(
        job_kind=JobKind.SINGLE_RUN,
        scenario=plain_link(),
    ).model_dump_json()
    store.save_job_request_payload(job_id, payload)
    store.save_scheduler_settings(paused=True)


@pytest.fixture
def stopped_store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """A store as a gateway that stopped left it: a job in every state, and an experiment whose
    job was running. The gateway that wrote it is gone; nothing holds the store open."""
    root = tmp_path / "store"
    with SqliteArtifactStore(root) as store:
        for job_id, status in (
            ("running-1", JobStatus.RUNNING),
            ("running-2", JobStatus.RUNNING),
            ("succeeded-1", JobStatus.SUCCEEDED),
            ("failed-1", JobStatus.FAILED),
            ("cancelled-1", JobStatus.CANCELLED),
        ):
            store.save_job(_job(job_id, status))
        _persist_recoverable_pending(store, "pending-1")
        store.save_job(_job("experiment-running", JobStatus.RUNNING, kind=JobKind.EXPERIMENT))
        store.save_experiment(
            ExperimentSpec(experiment_id="exp-1", scenario=plain_link()), EXPERIMENT_RUNNING
        )
        store.save_experiment(
            ExperimentSpec(experiment_id="exp-finished", scenario=plain_link()), "succeeded"
        )
    with SqliteArtifactStore(root) as store:
        yield store


@pytest.fixture
def executor() -> RunExecutor:
    return RunExecutor(plugins=lenient_plugins())


def test_the_jobs_that_were_running_when_the_gateway_stopped_are_marked_interrupted_at_its_start(
    stopped_store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    GatewayService(stopped_store, executor=executor).close()

    for job_id in ("running-1", "running-2", "experiment-running"):
        job = stopped_store.get_job(job_id)
        assert job.status is JobStatus.FAILED, job
        assert job.error_code == RESTART_INTERRUPTED, job
    # What the job's record held of its result and of its target is left as it was.
    assert stopped_store.get_job("running-1").result == {}
    assert stopped_store.get_job("experiment-running").target_ref_id == "exp-1"


def test_the_jobs_that_were_pending_or_finished_when_the_gateway_stopped_are_not_marked(
    stopped_store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    before = {
        job_id: stopped_store.get_job(job_id)
        for job_id in ("pending-1", "succeeded-1", "failed-1", "cancelled-1")
    }

    service = GatewayService(stopped_store, executor=executor)
    try:
        for job_id, job in before.items():
            assert stopped_store.get_job(job_id) == job
    finally:
        service.close()


def test_an_experiment_whose_job_was_interrupted_is_marked_failed_and_a_finished_one_is_left(
    stopped_store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    GatewayService(stopped_store, executor=executor).close()

    assert stopped_store.get_experiment("exp-1")[1] == EXPERIMENT_FAILED
    assert stopped_store.get_experiment("exp-finished")[1] == "succeeded"


def test_after_the_mark_no_job_is_running_and_the_pending_one_is_still_queued(
    stopped_store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    service = make_service(stopped_store, executor=executor)
    try:
        status = service.host_status()
    finally:
        service.close()

    assert status.jobs_running == 0
    assert status.jobs_pending == 1


def test_a_gateway_that_starts_over_a_store_with_no_running_job_marks_nothing(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    _persist_recoverable_pending(store, "pending-1")

    service = GatewayService(store, executor=executor)
    try:
        assert store.get_job("pending-1").status is JobStatus.PENDING
        assert store.get_job("pending-1").error_code is None
    finally:
        service.close()


def test_an_unrecoverable_pending_job_without_payload_is_marked_interrupted(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    store.save_job(_job("orphan-pending", JobStatus.PENDING))

    GatewayService(store, executor=executor).close()

    job = store.get_job("orphan-pending")
    assert job.status is JobStatus.FAILED
    assert job.error_code == RESTART_INTERRUPTED
