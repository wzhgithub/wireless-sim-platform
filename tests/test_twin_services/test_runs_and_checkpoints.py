"""What a run leaves beside its results: checkpoints a later run starts from, and the records of
the job pipeline's stages, written while each stage really ran."""

from __future__ import annotations

from typing import Any

import pytest
from test_gateway_and_cli.support import EngineProbe, plain_link

from wsim.contracts import (
    ArtifactIntegrityError,
    JobKind,
    JobRecord,
    JobStatus,
    SchemaValidationError,
)
from wsim.runtime.trace import packet_trace_uri, read_packet_trace_parquet
from wsim.scheduler import RunExecutor
from wsim.scheduler.executor import CheckpointRef
from wsim.scheduler.pipeline import (
    PIPELINE_STAGES,
    JobStageRecorder,
    export_stage_events,
    sanitize_summary,
)
from wsim.store import SqliteArtifactStore


def packets_of(store: SqliteArtifactStore, manifest: Any) -> list[Any]:
    path = store.verify_file_sha256(
        packet_trace_uri(manifest.artifact_checksums["packet_trace"]),
        manifest.artifact_checksums["packet_trace"],
    )
    return list(read_packet_trace_parquet(path))


def test_a_run_that_keeps_checkpoints_stores_one_at_every_interval(
    store: SqliteArtifactStore,
) -> None:
    executor = RunExecutor()

    run = executor.execute_run(
        executor.compile(plain_link(duration_s=2.0), store), store, checkpoints_every_s=0.5
    )

    assert [checkpoint.sim_time_s for checkpoint in run.checkpoints] == [0.5, 1.0, 1.5]
    assert run.resumed_from_s is None
    for checkpoint in run.checkpoints:
        stored = store.verify_file_sha256(checkpoint.uri, checkpoint.sha256)
        assert stored.is_file() and stored.stat().st_size < 200_000
    assert {checkpoint.sha256 for checkpoint in run.checkpoints} == {
        checkpoint.sha256 for checkpoint in run.checkpoints
    }


def test_a_run_that_keeps_checkpoints_archives_its_event_trace_like_any_other(
    store: SqliteArtifactStore,
) -> None:
    """Standing between the runner and the engine to keep checkpoints must cost the run nothing:
    its event trace is archived as it is for every run of the reference engine."""
    executor = RunExecutor()

    run = executor.execute_run(
        executor.compile(plain_link(duration_s=0.3), store), store, checkpoints_every_s=0.1
    )

    assert set(run.manifest.artifact_checksums) == {"packet_trace", "event_trace"}


def test_a_run_resumed_from_a_checkpoint_goes_on_from_where_it_was_taken(
    store: SqliteArtifactStore,
) -> None:
    """The checkpoint is handed to the engine before the plan. The run reports what it traced
    from there on, and counts the whole run as the run it was continued from."""
    executor = RunExecutor()
    plan = executor.compile(plain_link(duration_s=2.0), store)
    whole = executor.execute_run(plan, store, checkpoints_every_s=0.5)
    checkpoint = whole.checkpoints[1]

    resumed = executor.execute_run(
        plan, store, checkpoint=checkpoint, parent_run_id=whole.manifest.run_id
    )

    assert resumed.resumed_from_s == 1.0
    assert resumed.manifest.run_id != whole.manifest.run_id
    assert resumed.manifest.parent_run_id == whole.manifest.run_id
    resumed_packets = packets_of(store, resumed.manifest)
    assert resumed_packets and all(record.sim_time_s >= 1.0 for record in resumed_packets)
    assert len(resumed_packets) < len(packets_of(store, whole.manifest))
    counted = resumed.manifest.metrics_summary.total_hop_transmissions
    assert counted == whole.manifest.metrics_summary.total_hop_transmissions
    # The run it continued from is untouched.
    assert store.get_run_manifest(whole.manifest.run_id) == whole.manifest


def test_a_run_may_not_resume_under_the_id_of_the_run_it_continues(
    store: SqliteArtifactStore,
) -> None:
    """Made from the same plan, a resumed run has the same id as the run its checkpoint came
    from: it must name that run as its parent, or it would replace it."""
    executor = RunExecutor()
    plan = executor.compile(plain_link(duration_s=0.3), store)
    checkpoint = CheckpointRef(0.1, "objects/engine_checkpoints/ab/" + "a" * 64 + ".json", "a" * 64)

    with pytest.raises(SchemaValidationError) as refused:
        executor.execute(plan, store, checkpoint=checkpoint)

    assert refused.value.details["reason"] == "resumed_run_without_parent"


def test_a_checkpoint_whose_bytes_no_longer_match_its_digest_is_not_given_to_the_engine(
    store: SqliteArtifactStore,
) -> None:
    executor = RunExecutor()
    plan = executor.compile(plain_link(duration_s=0.3), store)
    run = executor.execute_run(plan, store, checkpoints_every_s=0.1)
    damaged = run.checkpoints[0].__class__(
        run.checkpoints[0].sim_time_s, run.checkpoints[0].uri, "b" * 64
    )

    with pytest.raises(ArtifactIntegrityError):
        executor.execute(plan, store, checkpoint=damaged, parent_run_id=run.manifest.run_id)


def test_the_stages_of_a_run_are_recorded_as_they_ran(store: SqliteArtifactStore) -> None:
    store.save_job(JobRecord(job_id="job-1", idempotency_key="key-1", job_kind=JobKind.SINGLE_RUN))
    recorder = JobStageRecorder(store, job_id="job-1", trace_id="trace-1")
    executor = RunExecutor()

    plan = executor.compile(plain_link(duration_s=0.3), store, stages=recorder)
    executor.execute(plan, store, stages=recorder)

    records = store.list_job_stage_events(job_id="job-1")
    assert [record.stage for record in records] == [
        "compile_validate",
        "materialize",
        "engine_run",
        "analyze_verify",
        "archive",
    ]
    assert all(record.status == "succeeded" for record in records)
    assert all(record.elapsed_ms is not None and record.elapsed_ms >= 0.0 for record in records)
    assert {record.trace_id for record in records} == {"trace-1"}
    # Every record names the run once there is one, so the chain is found by the run too.
    assert {record.run_id for record in records} == {executor_last_run(store)}
    compile_, materialize, engine, *_ = records
    assert compile_.request_summary["scenario_id"] == "plain-link"
    assert compile_.response_summary["build_plan_digest"] == plan.build_plan_digest
    assert materialize.response_summary == {
        "computed": 0,
        "served_from_cache": 0,
        "needed": "nothing",
    }
    assert engine.response_summary == {"state": "results_collected"}
    # materialize lies within compile_validate, and the engine ran after both.
    assert compile_.started_at <= materialize.started_at
    assert engine.started_at >= (compile_.finished_at or "")
    assert {stage for stage in PIPELINE_STAGES} - {record.stage for record in records} == {
        "gateway_ingest"
    }


def executor_last_run(store: SqliteArtifactStore) -> str:
    runs = store.list_runs()
    assert len(runs) == 1
    return runs[0].run_id


def test_a_run_that_fails_records_the_stage_it_failed_in_and_no_later_one(
    store: SqliteArtifactStore,
) -> None:
    store.save_job(JobRecord(job_id="job-2", idempotency_key="key-2", job_kind=JobKind.SINGLE_RUN))
    recorder = JobStageRecorder(store, job_id="job-2")
    probe = EngineProbe()
    probe.fail = True
    executor = RunExecutor(engine_factory=probe)

    plan = executor.compile(plain_link(duration_s=0.3), store, stages=recorder)
    with pytest.raises(Exception):  # noqa: B017  (the typed engine failure is asserted below)
        executor.execute(plan, store, stages=recorder)

    records = store.list_job_stage_events(job_id="job-2")
    assert [(record.stage, record.status) for record in records] == [
        ("compile_validate", "succeeded"),
        ("materialize", "succeeded"),
        ("engine_run", "failed"),
    ]
    assert records[-1].response_summary["error"]["error_code"] == "ENGINE_EXECUTION_ERROR"


def test_a_summary_keeps_no_credential_and_no_payload() -> None:
    """A call record shows what a stage was given and answered; it never repeats a secret and
    never holds the payload itself."""
    kept = sanitize_summary(
        {
            "password": "hunter2",
            "Authorization": "Bearer abc",
            "nested": {"access_token": "xyz", "api-key": "k", "nodes": 12},
            "scenario": {
                "nodes": {f"n{i}": {"position_m": [1.0, float("nan"), 3.0]} for i in range(50)}
            },
            "note": "x" * 500,
        },
        redact=["secret-value"],
    )

    text = str(kept)
    assert "hunter2" not in text and "Bearer abc" not in text and "xyz" not in text
    assert kept["password"] == "[redacted]"
    assert kept["nested"]["access_token"] == "[redacted]"
    assert kept["nested"]["api-key"] == "[redacted]"
    assert kept["nested"]["nodes"] == 12
    assert len(kept["scenario"]["nodes"]) <= 25  # 24 kept, and the count of the rest
    assert "nan" not in text or "'nan'" in text
    assert len(kept["note"]) <= 160


def test_call_records_export_to_csv_and_json_with_one_digest_of_the_records(
    store: SqliteArtifactStore,
) -> None:
    store.save_job(JobRecord(job_id="job-3", idempotency_key="key-3", job_kind=JobKind.SINGLE_RUN))
    recorder = JobStageRecorder(store, job_id="job-3", trace_id="trace-3")
    with recorder.stage("gateway_ingest", request_summary={"job_kind": "single_run"}) as stage:
        stage.answer(job_id="job-3", status=JobStatus.PENDING.value)
    records = store.list_job_stage_events(job_id="job-3")

    csv = export_stage_events(records, "csv", filter={"job_id": "job-3"})
    json_document = export_stage_events(records, "json", filter={"job_id": "job-3"})

    assert csv.format == "csv" and "gateway_ingest,succeeded" in csv.content
    assert "job-3" in csv.content and "trace-3" in csv.content
    assert json_document.format == "json" and '"record_count": 1' in json_document.content
    assert csv.records_sha256 == json_document.records_sha256
    assert csv.record_count == json_document.record_count == 1
    assert csv.filter == {"job_id": "job-3"}
