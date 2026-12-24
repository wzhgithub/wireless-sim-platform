"""Seam S5 — the Remote Job Gateway's dual-host flow, from submission to reproduction.

The client is the authoring host (a DGX Spark workstation); the gateway owns the store and is the
x64 + RTX 5090 compute host. Everything goes through ``/api/v1`` with ``GatewayClient``.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any

import pytest

from wsim.contracts import (
    EngineCapabilityManifest,
    ExperimentSpec,
    JobKind,
    JobResponse,
    JobStatus,
    JobSubmitRequest,
    PresetSummary,
    ReplayMode,
    ResourceNotFoundError,
    RunnerState,
    ScenarioPreset,
    SemanticValidationError,
    WsimError,
    sha256_canonical,
)
from wsim.engine_ref import reference_capability_manifest
from wsim.gateway import GatewayClient, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import (
    ANALYZER,
    SLOT,
    EngineProbe,
    ScenarioBuilder,
    control_binding,
    jammed_link,
    lenient_hop,
    lenient_plugins,
    lenient_sensing,
    make_access_token,
    make_service,
    make_user,
    patch_link,
    plain_link,
    terminal_profile,
    victims_scope,
    wait_until,
    with_control,
)

#: ``submitted_host`` the authoring workstation names itself by.
AUTHORING_HOST = "dgx-spark"
#: Control knobs the MARL power policy of the reference plugins writes.
MARL_KNOBS = {"radio.tx_power_dbm", "radio.mcs"}


def submitted(gateway: GatewayClient, scenario: Any, key: str | None = None) -> JobResponse:
    """Submit one run of ``scenario`` from the authoring host, under ``key`` when given."""
    job = gateway.submit_job(
        JobSubmitRequest(
            job_kind=JobKind.SINGLE_RUN, submitted_host=AUTHORING_HOST, scenario=scenario
        ),
        idempotency_key=key,
    )
    return gateway.wait_for_job(job.job_id)


# --------------------------------------------------------------------------
# What a gateway built with nothing runs
# --------------------------------------------------------------------------


def test_a_gateway_built_without_an_executor_runs_the_reference_engine(
    store: SqliteArtifactStore,
) -> None:
    """``wsim gateway serve`` builds the service with no executor of its own: the host then
    compiles every scenario against, and runs every job on, its reference engine, and says so
    in the capabilities it reports to remote clients."""
    from wsim.gateway import GatewayService

    service = GatewayService(store)
    try:
        assert service.capabilities() == reference_capability_manifest()
    finally:
        service.close()


# --------------------------------------------------------------------------
# The happy path, end to end
# --------------------------------------------------------------------------


def test_the_dual_host_flow_from_an_authoring_workstation_to_the_compute_host(
    gateway: GatewayClient, store: SqliteArtifactStore
) -> None:
    # What the compute host is, and what it can execute.
    health = gateway.health()
    assert (health.status, health.host_arch.value) == ("ok", "linux/amd64")
    assert (health.gpu_model, health.gpu_worker_slots) == ("NVIDIA GeForce RTX 5090", 2)
    manifest = gateway.capabilities()
    assert isinstance(manifest, EngineCapabilityManifest)
    assert manifest == reference_capability_manifest()
    assert {knob.knob_id for knob in manifest.knobs} >= MARL_KNOBS

    # Scenario Presets are registered once and listed for every author afterwards.
    preset = ScenarioPreset(
        preset_id="tests.link-terminal",
        version="1.0.0",
        node_profiles={"terminal": terminal_profile("terminal", stack_params=SLOT)},
    )
    assert gateway.list_presets() == []
    summary = gateway.register_preset(preset)
    assert summary == PresetSummary(
        preset_id="tests.link-terminal", version="1.0.0", sha256=sha256_canonical(preset)
    )
    assert gateway.register_preset(preset) == summary  # the same content again changes nothing
    assert gateway.list_presets() == [summary]
    scenario = (
        ScenarioBuilder("preset-link", duration_s=0.5)
        .with_preset(preset)
        .with_node("a", "terminal", (0.0, 0.0, 1.5))
        .with_node("b", "terminal", (60.0, 0.0, 1.5))
        .with_link("a", "b")
        .with_flow("f", "a", "b")
        .build()
    )

    # Dry-run compilation on the compute host, before any compute is spent.
    validated = gateway.validate(scenario)
    assert validated.valid and validated.error is None
    assert validated.build_plan is not None
    assert validated.build_plan.expanded_scenario.node_profiles == preset.node_profiles

    # One run, claimed under an idempotency key and recorded against the authoring host.
    job = gateway.submit_job(
        JobSubmitRequest(
            job_kind=JobKind.SINGLE_RUN, submitted_host=AUTHORING_HOST, scenario=scenario
        ),
        idempotency_key="dgx-spark/link-1",
    )
    assert job.status in (JobStatus.PENDING, JobStatus.RUNNING)
    assert (job.job_kind, job.submitted_host) == (JobKind.SINGLE_RUN, AUTHORING_HOST)

    done = gateway.wait_for_job(job.job_id)

    assert done.job_id == job.job_id and done.status is JobStatus.SUCCEEDED
    assert done.error_code is None and done.target_ref_id
    run_id = done.target_ref_id
    assert store.get_job(job.job_id).status is JobStatus.SUCCEEDED
    assert done.result["run_id"] == run_id
    assert done.result["metrics"]["total_e2e_packets_delivered"] == 5

    # What the run recorded, then what it measured.
    recorded = gateway.get_run(run_id)
    assert recorded.run_id == run_id and recorded.runner_state is RunnerState.SUCCEEDED
    assert recorded == store.get_run_manifest(run_id)
    metrics = gateway.get_run_metrics(run_id)
    assert metrics.run_id == run_id
    assert metrics.confidence_level == recorded.confidence_level.value
    assert metrics.metrics == recorded.metrics_summary
    assert metrics.analysis_reports[ANALYZER]["metrics"]["packets_delivered"] == 5

    # Reproduction from the recorded decisions: the same metrics, the same trace bytes.
    replay = gateway.wait_for_job(gateway.reproduce(run_id).job_id)
    assert (replay.job_kind, replay.target_ref_id) == (JobKind.REPRODUCE, run_id)
    assert replay.status is JobStatus.SUCCEEDED and replay.result["run_id"] != run_id
    reproduction = gateway.get_run(replay.result["run_id"])
    assert reproduction.parent_run_id == run_id
    assert reproduction.replay_mode is ReplayMode.ACTION_LOG_REPLAY
    assert reproduction.metrics_summary == recorded.metrics_summary
    assert reproduction.artifact_checksums == recorded.artifact_checksums
    assert reproduction.build_plan_digest == recorded.build_plan_digest


def test_an_experiment_job_runs_the_whole_sweep_on_the_gateway(
    gateway: GatewayClient, store: SqliteArtifactStore
) -> None:
    spec = ExperimentSpec(
        experiment_id="remote-sweep",
        scenario=patch_link(),
        sweep_params={"duration_s": [0.3, 0.35], "traffic_flows.f.model.params.rate_pps": [10, 20]},
        seed_list=(42, 43),
        max_cpu_workers=4,
        gpu_worker_slots=2,
    )

    job = gateway.wait_for_job(gateway.submit_experiment(spec, idempotency_key="dgx-sweep").job_id)

    assert job.status is JobStatus.SUCCEEDED and job.target_ref_id == "remote-sweep"
    report = job.result
    assert (report["run_count"], report["succeeded"], report["failed"]) == (8, 8, 0)
    assert report["gpu_pool_stats"]["max_slots"] == 2
    # Validating the submission compiled the base scenario once; of the eight runs only the other
    # seed still had to materialize.
    assert (report["materialization_cache_hits"], report["materialization_cache_misses"]) == (7, 1)
    assert [v["seed"] for v in report["variants"]] == [42, 43] * 4
    for variant in report["variants"]:
        manifest = gateway.get_run(variant["run_id"])
        assert manifest.experiment_id == "remote-sweep"
        assert (
            manifest.artifact_checksums
            == store.get_run_manifest(variant["run_id"]).artifact_checksums
        )
    assert store.get_experiment("remote-sweep") == (spec, "succeeded")
    assert len(store.list_runs("remote-sweep")) == 8


def test_a_partly_failed_experiment_ends_its_job_failed_with_every_success_archived(
    gateway: GatewayClient, store: SqliteArtifactStore
) -> None:
    spec = ExperimentSpec(
        experiment_id="remote-partial",
        scenario=patch_link(),
        sweep_params={"environment.propagation.params.exponent": [3.0, "three"]},
        seed_list=(42,),
    )

    job = gateway.wait_for_job(gateway.submit_experiment(spec).job_id)

    assert job.status is JobStatus.FAILED
    assert job.error_code == "SCHEMA_VALIDATION_ERROR"
    assert (job.result["succeeded"], job.result["failed"]) == (1, 1)
    failed = job.result["variants"][1]
    assert failed["run_id"] is None
    assert failed["error"]["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert len(store.list_runs("remote-partial")) == 1  # the good sweep point is archived
    assert store.get_experiment("remote-partial") == (spec, "failed")


# --------------------------------------------------------------------------
# Background execution and failure
# --------------------------------------------------------------------------


def test_a_job_executes_in_the_background_and_reports_its_progress(
    store: SqliteArtifactStore,
) -> None:
    probe = EngineProbe()
    probe.gate = threading.Event()  # the run cannot finish until the test lets it
    service = make_service(store, executor=RunExecutor(engine_factory=probe))
    token = make_access_token(store, make_user(store))
    with GatewayClient.over_asgi(create_gateway_app(service=service), token=token) as gateway:
        job = gateway.submit_scenario(plain_link())

        # Submission returned while the run was still going on.
        assert job.status in (JobStatus.PENDING, JobStatus.RUNNING)
        wait_until(lambda: gateway.get_job(job.job_id).status is JobStatus.RUNNING)
        assert store.list_runs() == []  # nothing is archived until the run ends
        probe.gate.set()

        done = gateway.wait_for_job(job.job_id)
    service.close()

    assert done.status is JobStatus.SUCCEEDED and probe.snapshot()["started"] == 1


def test_a_run_that_fails_ends_its_job_with_the_typed_error_and_leaves_the_run_inspectable(
    store: SqliteArtifactStore,
) -> None:
    probe = EngineProbe()
    probe.fail = True
    service = make_service(store, executor=RunExecutor(engine_factory=probe))
    token = make_access_token(store, make_user(store))
    with GatewayClient.over_asgi(create_gateway_app(service=service), token=token) as gateway:
        job = gateway.wait_for_job(gateway.submit_scenario(plain_link()).job_id)
        failed = gateway.get_run(job.target_ref_id)
        metrics = gateway.get_run_metrics(job.target_ref_id)
    service.close()

    assert job.status is JobStatus.FAILED and job.error_code == "ENGINE_EXECUTION_ERROR"
    assert job.result["error"]["error_code"] == "ENGINE_EXECUTION_ERROR"
    assert "engine probe was asked to fail" in job.result["error"]["message"]
    assert job.result["run_id"] == job.target_ref_id
    assert failed.runner_state is RunnerState.RUN_FAILED
    assert failed.run_id == store.list_runs()[0].run_id
    assert metrics.metrics == failed.metrics_summary and metrics.analysis_reports == {}


def test_closing_the_gateway_cancels_queued_jobs_and_lets_running_ones_finish(
    store: SqliteArtifactStore,
) -> None:
    probe = EngineProbe()
    probe.gate = threading.Event()
    service = make_service(store, executor=RunExecutor(engine_factory=probe), max_job_workers=1)
    token = make_access_token(store, make_user(store))
    with GatewayClient.over_asgi(create_gateway_app(service=service), token=token) as gateway:
        running = gateway.submit_scenario(plain_link(), idempotency_key="running")
        wait_until(lambda: gateway.get_job(running.job_id).status is JobStatus.RUNNING)
        queued = gateway.submit_scenario(plain_link(), idempotency_key="queued")
        assert queued.status is JobStatus.PENDING  # one worker: it waits for the first job

        closer = threading.Thread(target=service.close)
        closer.start()
        wait_until(lambda: store.get_job(queued.job_id).status is JobStatus.CANCELLED)
        probe.gate.set()
        closer.join(timeout=60.0)
        assert not closer.is_alive()

        # A closed gateway admits nothing, and says so instead of leaving a job pending forever.
        with pytest.raises(WsimError, match="shutting down"):
            gateway.submit_scenario(plain_link(), idempotency_key="too-late")
        too_late = store.get_job_by_idempotency_key("too-late")
        assert too_late is not None and too_late.status is JobStatus.CANCELLED
    assert store.get_job(running.job_id).status is JobStatus.SUCCEEDED
    assert store.get_job(queued.job_id).status is JobStatus.CANCELLED


# --------------------------------------------------------------------------
# Reproduction
# --------------------------------------------------------------------------


def test_action_log_replay_reproduces_a_controlled_run_where_no_live_policy_is_available(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    """``ACTION_LOG_REPLAY`` runs no plugin: a host without the policies reproduces the run."""
    controlled = with_control(
        jammed_link(),
        control_binding("sensing", lenient_sensing(), scope=victims_scope()),
        control_binding("hop", lenient_hop(), scope=victims_scope()),
    )
    parent = executor.run_scenario(controlled, store)
    assert parent.metrics_summary.control_decisions_count == 6
    assert parent.control_replay_log_uri is not None
    without_policies = replace(lenient_plugins(), control_plugins={}, pool_policies={})
    service = make_service(store, executor=RunExecutor(plugins=without_policies))
    # The parent run was archived by the executor alone, so it predates any user and belongs to
    # the administrators: the reproducing client presents one.
    token = make_access_token(store, make_user(store, username="admin", admin=True))
    with GatewayClient.over_asgi(create_gateway_app(service=service), token=token) as gateway:
        live = gateway.wait_for_job(
            gateway.reproduce(parent.run_id, replay_mode=ReplayMode.LIVE_REEXEC).job_id
        )
        replay = gateway.wait_for_job(gateway.reproduce(parent.run_id).job_id)
        reproduced = gateway.get_run(replay.result["run_id"])
    service.close()

    # Live, the decisions need the policies this host does not have.
    assert live.status is JobStatus.FAILED and live.error_code == "RESOURCE_NOT_FOUND"
    # From the action log, nothing is consulted but the record.
    assert replay.status is JobStatus.SUCCEEDED
    assert reproduced.replay_mode is ReplayMode.ACTION_LOG_REPLAY
    assert reproduced.artifact_checksums == parent.artifact_checksums
    assert reproduced.metrics_summary == parent.metrics_summary


def test_reproducing_an_unknown_run_is_not_found(gateway: GatewayClient) -> None:
    with pytest.raises(ResourceNotFoundError, match="run-nowhere"):
        gateway.reproduce("run-nowhere")


def test_live_reexec_reruns_the_control_policies_and_matches_the_original_run(
    admin_gateway: GatewayClient, executor: RunExecutor, store: SqliteArtifactStore
) -> None:
    """The parent run was archived by the executor alone, so it predates any user: an
    administrator reproduces it."""
    controlled = with_control(
        jammed_link(),
        control_binding("sensing", lenient_sensing(), scope=victims_scope()),
        control_binding("hop", lenient_hop(), scope=victims_scope()),
    )
    parent = executor.run_scenario(controlled, store)

    live = admin_gateway.wait_for_job(
        admin_gateway.reproduce(parent.run_id, replay_mode=ReplayMode.LIVE_REEXEC).job_id
    )

    assert live.status is JobStatus.SUCCEEDED
    rerun = admin_gateway.get_run(live.result["run_id"])
    assert rerun.replay_mode is ReplayMode.LIVE_REEXEC
    assert rerun.artifact_checksums == parent.artifact_checksums


def test_a_parent_that_did_not_succeed_is_refused_with_the_reason(
    store: SqliteArtifactStore,
) -> None:
    probe = EngineProbe()
    probe.fail = True
    service = make_service(store, executor=RunExecutor(engine_factory=probe))
    token = make_access_token(store, make_user(store))
    with GatewayClient.over_asgi(create_gateway_app(service=service), token=token) as gateway:
        failed = gateway.wait_for_job(gateway.submit_scenario(plain_link()).job_id)
        with pytest.raises(SemanticValidationError) as refused:
            gateway.reproduce(failed.target_ref_id)
    service.close()

    assert refused.value.details["reason"] == "parent_not_succeeded"
    assert refused.value.http_status == 422


def test_every_job_is_recorded_in_the_authoritative_store(
    gateway: GatewayClient, store: SqliteArtifactStore
) -> None:
    job = submitted(gateway, plain_link(), key="recorded-1")
    again = gateway.submit_scenario(plain_link(), idempotency_key="recorded-1")
    preset = ScenarioPreset(preset_id="tests.empty", version="1.0.0")
    gateway.register_preset(preset)

    assert again.job_id == job.job_id
    record = store.get_job(job.job_id)
    assert (record.idempotency_key, record.status) == ("recorded-1", JobStatus.SUCCEEDED)
    assert store.get_job_by_idempotency_key("recorded-1") == record
    assert record.job_kind is JobKind.SINGLE_RUN and record.target_ref_id == job.target_ref_id
    assert store.list_presets() == [("tests.empty", "1.0.0", sha256_canonical(preset))]
