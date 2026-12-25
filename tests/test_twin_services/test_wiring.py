"""What the later waves left for this one to wire: compile-time refusals, what a run records,
and what the store keeps of a job."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder
from test_gateway_and_cli.support import make_user, plain_link

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BuildPlan,
    EngineBackendKind,
    EngineCapabilityManifest,
    JobKind,
    JobRecord,
    JobStageEvent,
    JobStatus,
    RunManifest,
    SchemaValidationError,
)
from wsim.contracts.enums import CpuArch
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore


@pytest.mark.parametrize(
    "params",
    [
        {"exponent": float("nan")},
        {"exponent": float("inf")},
        {"exponent": float("-inf")},
        {"exponent": 3.0, "reference_distance_m": [1.0, float("nan")]},
    ],
)
def test_a_number_that_is_not_finite_is_refused_where_the_scenario_compiles(
    params: dict[str, Any],
) -> None:
    """A parameter that is NaN or infinite compares with nothing, so it is refused before a plan
    is made of it — as a 400 that names where the number was written."""
    scenario = (
        ScenarioBuilder("not-finite", duration_s=0.1)
        .with_propagation("prop.log_distance.v1", **params)
        .build()
    )

    with pytest.raises(SchemaValidationError) as refused:
        compile_scenario(scenario, reference_capability_manifest())

    assert refused.value.http_status == 400
    assert refused.value.details["reason"] == "not_finite_number"
    assert (
        "exponent" in refused.value.details["path"]
        or "reference_distance_m" in (refused.value.details["path"])
    )


# --------------------------------------------------------------------------
# What a run records
# --------------------------------------------------------------------------


class _ContainerEngine(ReferenceDiscreteEventAdapter):
    """The reference engine standing in for the containerized one: it says which backend it is
    and publishes the architecture of the image it would run in."""

    engine_backend = EngineBackendKind.NS3_5G_LENA

    def capability_manifest(self) -> EngineCapabilityManifest:
        return reference_capability_manifest().model_copy(update={"cpu_arch": CpuArch.LINUX_AMD64})


def test_a_run_records_the_backend_that_ran_it_and_the_architecture_that_engine_publishes(
    store: SqliteArtifactStore,
) -> None:
    """A job that asked for the containerized engine must not read as one the Python engine ran:
    the manifest says which adapter ran the run and the architecture that adapter's engine
    declared, which is the container's and not this host's."""
    executor = RunExecutor(engine_factory=_ContainerEngine)

    manifest = executor.run_scenario(plain_link(duration_s=0.2), store)

    assert manifest.engine_backend is EngineBackendKind.NS3_5G_LENA
    assert manifest.cpu_arch is CpuArch.LINUX_AMD64
    assert store.get_run_manifest(manifest.run_id) == manifest


def test_a_run_of_the_reference_engine_records_that_engine_and_its_own_architecture(
    store: SqliteArtifactStore,
) -> None:
    manifest = RunExecutor().run_scenario(plain_link(duration_s=0.2), store)

    assert manifest.engine_backend is EngineBackendKind.PYTHON_REF
    assert manifest.cpu_arch is reference_capability_manifest().cpu_arch


# --------------------------------------------------------------------------
# What the store keeps of a job
# --------------------------------------------------------------------------


def _job(job_id: str, **fields: Any) -> JobRecord:
    return JobRecord(
        job_id=job_id,
        idempotency_key=f"key-{job_id}",
        job_kind=JobKind.SINGLE_RUN,
        **fields,
    )


def test_the_store_keeps_the_backend_the_session_and_the_edit_of_a_job(
    store: SqliteArtifactStore,
) -> None:
    job = _job(
        "job-edit",
        engine_backend=EngineBackendKind.NS3_5G_LENA,
        session_id="twin-session",
        edit_seq=7,
        result={"run_id": "run-1"},
    )

    store.save_job(job)

    kept = store.get_job("job-edit")
    assert (kept.engine_backend, kept.session_id, kept.edit_seq) == (
        EngineBackendKind.NS3_5G_LENA,
        "twin-session",
        7,
    )
    # A job saved again keeps what it was saved with, as every lifecycle upsert does.
    store.save_job(kept.model_copy(update={"status": JobStatus.RUNNING}))
    assert store.get_job("job-edit").edit_seq == 7


def test_a_job_recorded_before_the_columns_existed_reads_as_a_job_outside_any_session(
    store: SqliteArtifactStore,
) -> None:
    """The schema file creates tables and the store's upgrade step adds columns: a database from
    an earlier release has the job without the three columns, and it reads with their defaults."""
    with sqlite3.connect(store.db_path) as earlier:
        earlier.execute(
            """INSERT INTO jobs (job_id, idempotency_key, job_kind, status)
               VALUES ('job-old', 'key-old', 'single_run', 'succeeded')"""
        )

    old = store.get_job("job-old")

    assert (old.engine_backend, old.session_id, old.edit_seq) == (
        EngineBackendKind.PYTHON_REF,
        None,
        None,
    )


def _stage(event_id: int, stage: str, status: str, **fields: Any) -> JobStageEvent:
    return JobStageEvent(
        event_id=event_id,
        job_id="job-1",
        stage=stage,  # type: ignore[arg-type]
        status=status,  # type: ignore[arg-type]
        started_at="2026-12-25T10:00:00.000000Z",
        **fields,
    )


def test_a_call_record_of_the_pipeline_is_appended_and_then_replaced_by_how_it_ended(
    store: SqliteArtifactStore,
) -> None:
    """A stage that started is one record; when it ends, that same record says how it ended."""
    store.save_job(_job("job-1"))

    started = store.record_job_stage_event(
        _stage(999, "gateway_ingest", "started", trace_id="trace-1", api_path="/api/v1/jobs"),
        append=True,
    )
    ended = store.record_job_stage_event(
        started.model_copy(
            update={
                "status": "succeeded",
                "finished_at": "2026-12-25T10:00:00.012000Z",
                "elapsed_ms": 12.0,
                "request_summary": {"job_kind": "single_run"},
                "response_summary": {"job_id": "job-1", "status": "pending"},
            }
        )
    )

    assert started.event_id != 999  # the store gives a record its own id
    assert ended.event_id == started.event_id
    records = store.list_job_stage_events(job_id="job-1")
    assert [(record.stage, record.status, record.elapsed_ms) for record in records] == [
        ("gateway_ingest", "succeeded", 12.0)
    ]
    assert records[0].request_summary == {"job_kind": "single_run"}
    assert records[0].response_summary == {"job_id": "job-1", "status": "pending"}
    assert (records[0].trace_id, records[0].api_path) == ("trace-1", "/api/v1/jobs")


def test_call_records_are_found_by_their_job_their_run_or_their_trace(
    store: SqliteArtifactStore,
) -> None:
    store.save_job(_job("job-1"))
    store.save_job(_job("job-2"))
    for job_id, run_id, trace_id in (("job-1", "run-1", "trace-1"), ("job-2", "run-2", "trace-2")):
        _register_run(store, run_id)
        store.record_job_stage_event(
            _stage(
                999,
                "engine_run",
                "succeeded",
                run_id=run_id,
                trace_id=trace_id,
                finished_at="2026-12-25T10:00:01.000000Z",
                elapsed_ms=1000.0,
            ).model_copy(update={"job_id": job_id}),
            append=True,
        )

    def ids(records: list[JobStageEvent]) -> list[str]:
        return [record.job_id for record in records]

    assert ids(store.list_job_stage_events(job_id="job-2")) == ["job-2"]
    assert ids(store.list_job_stage_events(run_id="run-1")) == ["job-1"]
    assert ids(store.list_job_stage_events(trace_id="trace-2")) == ["job-2"]
    assert ids(store.list_job_stage_events()) == ["job-1", "job-2"]


def test_call_records_are_read_only_by_who_may_read_their_job(store: SqliteArtifactStore) -> None:
    alice = make_user(store, username="alice")
    bob = make_user(store, username="bob")
    store.save_job(_job("job-alice", submitted_by_user_id=alice.user_id))
    store.save_job(_job("job-bob", submitted_by_user_id=bob.user_id))
    store.save_job(_job("job-platform"))
    for job_id in ("job-alice", "job-bob", "job-platform"):
        store.record_job_stage_event(
            _stage(
                1, "gateway_ingest", "succeeded", finished_at="2026-12-25T10:00:00Z", elapsed_ms=1.0
            ).model_copy(update={"job_id": job_id}),
            append=True,
        )

    mine = store.list_job_stage_events(submitted_by_user_id=alice.user_id)
    everyones = store.list_job_stage_events()

    assert [record.job_id for record in mine] == ["job-alice"]
    assert [record.job_id for record in everyones] == ["job-alice", "job-bob", "job-platform"]


def _register_run(store: SqliteArtifactStore, run_id: str) -> None:
    """Put a run on record the way a finished job leaves one, for a record to name."""
    manifest = RunManifest(
        run_id=run_id,
        scenario_id="wiring",
        engine_image_digest="sha256:" + "0" * 64,
        ns3_baseline_id="wsim-reference-python-1.0.0",
        engine_capability_api="1.0.0",
        sdk_version="0.1.0",
        cpu_arch=CpuArch.DARWIN_ARM64,
        scenario_canonical_digest="1" * 64,
        build_plan_digest="2" * 64,
    )
    store.save_build_plan(
        BuildPlan.model_validate(
            {
                "build_plan_digest": "2" * 64,
                "scenario_canonical_digest": "1" * 64,
                "engine_capability_api": "1.0.0",
                "expanded_scenario": plain_link(duration_s=0.1).model_dump(mode="json"),
                "creation_order": [],
            }
        )
    )
    store.save_run_manifest(manifest)


def _session_job(job_id: str, edit_seq: int, status: JobStatus) -> JobRecord:
    return _job(job_id, status=status, session_id="twin-session", edit_seq=edit_seq)


def test_cancelling_the_jobs_an_edit_supersedes_ends_them_together_and_leaves_the_rest(
    store: SqliteArtifactStore,
) -> None:
    """An edit makes the recomputations of earlier edits unnecessary: those still pending or
    running are cancelled in one step, and no other job is touched."""
    store.save_job(_session_job("job-1", 1, JobStatus.SUCCEEDED))
    store.save_job(_session_job("job-2", 2, JobStatus.PENDING))
    store.save_job(_session_job("job-3", 3, JobStatus.RUNNING))
    store.save_job(_session_job("job-5", 5, JobStatus.PENDING))  # a later edit: not superseded
    store.save_job(_job("job-other", session_id="twin-other", edit_seq=1))
    store.save_job(_job("job-plain", status=JobStatus.PENDING))

    cancelled = store.cancel_superseded_session_jobs("twin-session", before_edit_seq=5)

    assert sorted(job.job_id for job in cancelled) == ["job-2", "job-3"]
    assert [store.get_job(job_id).status for job_id in ("job-2", "job-3")] == [
        JobStatus.CANCELLED,
        JobStatus.CANCELLED,
    ]
    assert store.get_job("job-2").result["superseded_by_edit_seq"] == 5
    for untouched, status in (
        ("job-1", JobStatus.SUCCEEDED),
        ("job-5", JobStatus.PENDING),
        ("job-other", JobStatus.PENDING),
        ("job-plain", JobStatus.PENDING),
    ):
        assert store.get_job(untouched).status is status


def test_cancelling_under_rapid_edits_leaves_exactly_the_newest_recompute_standing(
    store: SqliteArtifactStore,
) -> None:
    """Edits arrive together, each superseding the ones before it: whichever order the
    cancellations run in, every recompute but the newest ends cancelled, once each."""
    edits = 12
    barrier = threading.Barrier(edits)

    def admit(edit_seq: int) -> list[JobRecord]:
        store.save_job(_session_job(f"job-{edit_seq}", edit_seq, JobStatus.PENDING))
        barrier.wait(timeout=30.0)
        return store.cancel_superseded_session_jobs("twin-session", before_edit_seq=edit_seq)

    with ThreadPoolExecutor(max_workers=edits) as pool:
        lists_of_cancelled = list(pool.map(admit, range(1, edits + 1)))

    statuses = {store.get_job(f"job-{edit}").status for edit in range(1, edits)}
    assert statuses == {JobStatus.CANCELLED}
    assert store.get_job(f"job-{edits}").status is JobStatus.PENDING
    cancelled_once = sorted(
        int(job.job_id.removeprefix("job-"))
        for cancelled in lists_of_cancelled
        for job in cancelled
    )
    assert cancelled_once == list(range(1, edits))
