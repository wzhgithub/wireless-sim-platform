"""Seam S2 — ``SimulationRunner`` / ``run_simulation``: lifecycle, provenance, failures."""

from __future__ import annotations

import re
from typing import Any

import pytest

from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    ControlTimeoutError,
    EngineCapabilityManifest,
    EngineExecutionError,
    ReplayMode,
    ResourceNotFoundError,
    RunnerState,
    WsimError,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.runtime import (
    RunnerLifecycle,
    SimulationRunner,
    read_control_replay_parquet,
    run_simulation,
)
from wsim.store import SqliteArtifactStore

from .support import (
    RecordingEngine,
    ScriptedHook,
    compile_plan,
    interface_target,
    knob_commit,
    read_events,
    read_trace,
    run,
    single_link_scenario,
    store_plan,
)

SHA256 = re.compile(r"[0-9a-f]{64}")
HAPPY_PATH = (
    RunnerState.CREATED,
    RunnerState.VALIDATING,
    RunnerState.BUILDING_SCENARIO,
    RunnerState.READY,
    RunnerState.RUNNING,
    RunnerState.FINALIZING,
    RunnerState.SUCCEEDED,
)


def single_link_plan(store: SqliteArtifactStore) -> BuildPlan:
    return store_plan(compile_plan(single_link_scenario()), store)


# --------------------------------------------------------------------------
# Lifecycle and provenance
# --------------------------------------------------------------------------


def test_runner_walks_the_lifecycle_in_order_and_archives_the_run(
    store: SqliteArtifactStore,
) -> None:
    plan = single_link_plan(store)
    runner = SimulationRunner()

    manifest = runner(plan, ReferenceDiscreteEventAdapter(), store)

    assert runner.history == HAPPY_PATH
    assert manifest.runner_state is RunnerState.SUCCEEDED
    assert manifest.termination_reason == "completed"
    assert manifest.scenario_id == "single-link"
    assert manifest.build_plan_digest == plan.build_plan_digest
    assert manifest.scenario_canonical_digest == plan.scenario_canonical_digest
    assert manifest.replay_mode is ReplayMode.LIVE_REEXEC
    assert manifest.experiment_id is None and manifest.parent_run_id is None
    assert manifest.engine_image_digest == ReferenceDiscreteEventAdapter().engine_image_digest()
    assert manifest.base_seed == 42
    assert manifest.rng_allocation_rule == "sha256(base_seed:stream_key)"
    assert manifest.pruning_threshold_snapshot == plan.expanded_scenario.interference_pruning
    assert manifest.confidence_level == plan.confidence_level
    assert manifest.cpu_arch.value in {
        "darwin/arm64",
        "darwin/x86_64",
        "linux/arm64",
        "linux/amd64",
    }
    assert store.get_run_manifest(manifest.run_id) == manifest
    assert [item.run_id for item in store.list_runs()] == [manifest.run_id]


def test_archived_artifacts_are_checksummed_and_readable(store: SqliteArtifactStore) -> None:
    manifest = run(single_link_plan(store), store)

    checksums = manifest.artifact_checksums

    assert set(checksums) == {"packet_trace", "event_trace"}
    assert all(SHA256.fullmatch(digest) for digest in checksums.values())
    records = read_trace(manifest, store)
    # One hop transmission on air per record, whether delivered, lost or retransmitted.
    assert len(records) == manifest.metrics_summary.total_hop_transmissions
    assert manifest.metrics_summary.total_e2e_packets_sent == 20
    assert len(read_events(manifest, store)) > 0
    assert manifest.control_replay_log_uri is None  # no hook ran


def test_repeating_a_run_reproduces_metrics_and_traces_bit_for_bit(
    store: SqliteArtifactStore,
) -> None:
    """Level 1 deterministic reproduction: same plan and seed, same results and same bytes."""
    plan = single_link_plan(store)

    first = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)
    second = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)

    assert first.metrics_summary == second.metrics_summary
    assert first.artifact_checksums == second.artifact_checksums
    assert first.run_id == second.run_id
    assert read_trace(first, store) == read_trace(second, store)
    assert [item.run_id for item in store.list_runs()] == [first.run_id]


def test_a_different_seed_changes_the_run_identity(store: SqliteArtifactStore) -> None:
    first_plan = store_plan(compile_plan(single_link_scenario(base_seed=7)), store)
    second_plan = store_plan(compile_plan(single_link_scenario(base_seed=8)), store)

    first = run(first_plan, store)
    second = run(second_plan, store)

    assert first.run_id != second.run_id
    assert [item.run_id for item in store.list_runs()] == [first.run_id, second.run_id]


def test_runner_is_single_use_and_refuses_a_second_run(store: SqliteArtifactStore) -> None:
    runner = SimulationRunner()
    plan = single_link_plan(store)
    runner(plan, ReferenceDiscreteEventAdapter(), store)

    with pytest.raises(WsimError, match="exactly one run"):
        runner(plan, ReferenceDiscreteEventAdapter(), store)
    assert runner.history[-1] is RunnerState.SUCCEEDED


def test_experiment_and_parent_run_are_recorded_in_the_manifest(store: SqliteArtifactStore) -> None:
    plan = single_link_plan(store)
    from wsim.contracts import ExperimentSpec

    store.save_experiment(
        ExperimentSpec(experiment_id="exp-1", scenario=plan.expanded_scenario), "ready"
    )

    parent = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)
    child = run_simulation(
        plan,
        ReferenceDiscreteEventAdapter(),
        store,
        parent_run_id=parent.run_id,
        experiment_id="exp-1",
        replay_mode=ReplayMode.ACTION_LOG_REPLAY,
    )

    assert child.parent_run_id == parent.run_id
    assert child.experiment_id == "exp-1"
    assert child.replay_mode is ReplayMode.ACTION_LOG_REPLAY
    assert child.run_id != parent.run_id
    assert [item.run_id for item in store.list_runs("exp-1")] == [child.run_id]


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def test_validation_fails_when_the_store_does_not_hold_the_build_plan(
    store: SqliteArtifactStore,
) -> None:
    plan = compile_plan(single_link_scenario())
    runner = SimulationRunner()

    with pytest.raises(ResourceNotFoundError):
        runner(plan, RecordingEngine(), store)

    assert runner.history[-1] is RunnerState.VALIDATION_FAILED


def test_validation_fails_when_the_plan_differs_from_the_stored_one(
    store: SqliteArtifactStore,
) -> None:
    plan = single_link_plan(store)
    tampered = plan.model_copy(
        update={"expanded_scenario": plan.expanded_scenario.model_copy(update={"duration_s": 99.0})}
    )
    runner = SimulationRunner()
    engine = RecordingEngine()

    with pytest.raises(ArtifactIntegrityError):
        runner(tampered, engine, store)

    assert runner.history[-1] is RunnerState.VALIDATION_FAILED
    assert engine.calls == ["close"]  # nothing was built


def test_validation_fails_when_the_engine_cannot_serve_the_plan(store: SqliteArtifactStore) -> None:
    plan = single_link_plan(store)
    other_engine = RecordingEngine(
        manifest=EngineCapabilityManifest.model_validate(
            {**RecordingEngine().manifest.model_dump(mode="json"), "engine_capability_api": "2.0.0"}
        )
    )
    runner = SimulationRunner()

    with pytest.raises(CapabilityMismatchError):
        runner(plan, other_engine, store)

    assert runner.history[-1] is RunnerState.VALIDATION_FAILED


def test_validation_fails_for_an_unknown_experiment_or_parent_run(
    store: SqliteArtifactStore,
) -> None:
    plan = single_link_plan(store)

    with pytest.raises(ResourceNotFoundError):
        run_simulation(plan, RecordingEngine(), store, experiment_id="missing-experiment")
    with pytest.raises(ResourceNotFoundError):
        run_simulation(plan, RecordingEngine(), store, parent_run_id="run-missing")
    assert store.list_runs() == []


# --------------------------------------------------------------------------
# Control hook orchestration
# --------------------------------------------------------------------------


def test_decision_points_settle_the_engine_and_schedule_delayed_commits(
    store: SqliteArtifactStore,
) -> None:
    plan = single_link_plan(store)
    hook = ScriptedHook(
        plan={
            0.3: [knob_commit(interface_target("a"), "radio.tx_power_dbm", 26.0, apply_at_s=0.0)]
        },
        decision_delay_s=0.2,
        targets=("iface:a:rf0",),
    )

    manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=hook)

    assert hook.decision_times == [0.3]
    assert hook.views[0.3]["iface:a:rf0"].sim_time_s == 0.3
    assert hook.closed
    assert manifest.metrics_summary.control_decisions_count == 1
    assert manifest.metrics_summary.control_fallback_count == 0
    assert set(manifest.artifact_checksums) == {"packet_trace", "event_trace", "control_replay_log"}
    log_uri = manifest.control_replay_log_uri
    assert log_uri is not None
    entries = read_control_replay_parquet(
        store.verify_file_sha256(log_uri, manifest.artifact_checksums["control_replay_log"])
    )
    assert [(entry.sim_time_s, entry.instance_id) for entry in entries] == [(0.3, "stub-policy")]
    applied = [
        event for event in read_events(manifest, store) if event.event_kind == "knob_commit_applied"
    ]
    assert [
        (event.sim_time_s, event.payload["knob_id"], event.payload["value"]) for event in applied
    ] == [(0.5, "radio.tx_power_dbm", 26.0)]


def test_commits_are_handed_to_the_engine_in_decision_order(store: SqliteArtifactStore) -> None:
    plan = single_link_plan(store)
    commits = [
        knob_commit(interface_target("a"), "radio.tx_power_dbm", 10.0, apply_at_s=0.0),
        knob_commit(interface_target("a"), "radio.mcs", 0, apply_at_s=0.0),
    ]
    hook = ScriptedHook(plan={0.1: commits[:1], 0.2: commits[1:]})
    engine = RecordingEngine()

    SimulationRunner()(plan, engine, store, control_hook=hook)

    assert hook.decision_times == [0.1, 0.2]
    order = engine.calls.index
    assert order("step_until:0.1") < order("apply_knob_commit:radio.tx_power_dbm@0.1")
    assert order("apply_knob_commit:radio.tx_power_dbm@0.1") < order("step_until:0.2")
    assert order("step_until:0.2") < order("apply_knob_commit:radio.mcs@0.2")
    assert order("apply_knob_commit:radio.mcs@0.2") < order("collect_results") < order("close")
    assert [commit.apply_at_s for commit in engine.commits] == [0.1, 0.2]
    assert engine.calls.count("close") == 1 and hook.closed


def test_hook_failures_and_a_hook_that_never_advances_time_fail_the_run(
    store: SqliteArtifactStore,
) -> None:
    plan = single_link_plan(store)

    class StuckHook(ScriptedHook):
        def next_decision_time(self, after_s: float, duration_s: float) -> float:
            return 0.5

    stuck = StuckHook()
    with pytest.raises(ControlTimeoutError, match="does not advance"):
        SimulationRunner()(plan, RecordingEngine(), store, control_hook=stuck)
    assert stuck.closed

    failing = ScriptedHook(plan={0.1: []}, fail_at=0.1)
    with pytest.raises(ControlTimeoutError, match="did not answer"):
        SimulationRunner()(plan, RecordingEngine(), store, control_hook=failing)
    assert failing.closed


# --------------------------------------------------------------------------
# Failure states
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fail_in", "expected_state"),
    [
        ("prepare", RunnerState.BUILD_FAILED),
        ("step_until", RunnerState.RUN_FAILED),
        ("collect_results", RunnerState.RUN_FAILED),
    ],
)
def test_engine_exceptions_reach_the_matching_failed_state_and_always_close(
    store: SqliteArtifactStore, fail_in: str, expected_state: RunnerState
) -> None:
    plan = single_link_plan(store)
    engine = RecordingEngine(fail_in=fail_in)
    runner = SimulationRunner()

    with pytest.raises(EngineExecutionError, match="engine exploded"):
        runner(plan, engine, store)

    assert runner.history[-1] is expected_state
    assert engine.calls.count("close") == 1
    assert engine.calls.index("close") == len(engine.calls) - 1
    failed = store.get_run_manifest(str(runner.run_id))
    assert failed.runner_state is expected_state
    assert failed.artifact_checksums == {}
    assert failed.termination_reason.startswith(expected_state.value + ":")


def test_a_failed_run_leaves_no_half_written_artifacts(store: SqliteArtifactStore) -> None:
    plan = single_link_plan(store)

    class ExplodingEngine(RecordingEngine):
        def step_until(self, target_time_s: float) -> None:
            raise RuntimeError("engine exploded while advancing virtual time")

    with pytest.raises(EngineExecutionError):
        SimulationRunner()(plan, ExplodingEngine(fail_in="step_until"), store)

    objects = list((store.root / "objects").rglob("*")) if (store.root / "objects").exists() else []
    assert [path for path in objects if path.is_file()] == []


def test_nothing_is_persisted_for_a_validation_failure(store: SqliteArtifactStore) -> None:
    plan = compile_plan(single_link_scenario())

    with pytest.raises(ResourceNotFoundError):
        SimulationRunner()(plan, RecordingEngine(), store)

    assert store.list_runs() == []


def test_hook_and_engine_are_closed_even_when_the_hook_fails(store: SqliteArtifactStore) -> None:
    plan = single_link_plan(store)
    hook = ScriptedHook(plan={0.1: []}, fail_at=0.1)
    engine = RecordingEngine()

    with pytest.raises(ControlTimeoutError):
        SimulationRunner()(plan, engine, store, control_hook=hook)

    assert engine.calls[-1] == "close"
    assert hook.closed


def test_wall_clock_timeout_ends_in_TIMEOUT_without_archiving(store: SqliteArtifactStore) -> None:
    plan = single_link_plan(store)
    runner = SimulationRunner(timeout_s=1e-9)

    with pytest.raises(EngineExecutionError, match="wall-clock budget"):
        runner(plan, ReferenceDiscreteEventAdapter(), store)

    assert runner.history[-1] is RunnerState.TIMEOUT
    assert store.get_run_manifest(str(runner.run_id)).runner_state is RunnerState.TIMEOUT


def test_cancellation_ends_in_CANCELLED(store: SqliteArtifactStore) -> None:
    plan = single_link_plan(store)
    runner = SimulationRunner()

    class CancellingHook(ScriptedHook):
        def execute_decision_point(self, sim_time_s: float, engine: Any) -> list[Any]:
            runner.cancel()
            return super().execute_decision_point(sim_time_s, engine)

    hook = CancellingHook(plan={0.1: []})

    with pytest.raises(WsimError, match="cancelled"):
        runner(plan, ReferenceDiscreteEventAdapter(), store, control_hook=hook)

    assert runner.history[-1] is RunnerState.CANCELLED
    assert hook.closed


def test_artifact_store_failures_end_in_ARTIFACT_FAILED(store: SqliteArtifactStore) -> None:
    plan = single_link_plan(store)

    class FullStore(SqliteArtifactStore):
        def put_bytes(self, category: str, data: bytes, suffix: str = ".bin") -> tuple[str, str]:
            raise WsimError("disk full", details={"reason": "disk_full"})

    with FullStore(store.root) as full:
        runner = SimulationRunner()
        with pytest.raises(WsimError, match="disk full"):
            runner(plan, ReferenceDiscreteEventAdapter(), full)
        assert runner.history[-1] is RunnerState.ARTIFACT_FAILED


def test_close_failures_do_not_mask_the_run_outcome(store: SqliteArtifactStore) -> None:
    plan = single_link_plan(store)

    class LeakyEngine(RecordingEngine):
        def close(self) -> None:
            raise RuntimeError("close failed")

    with pytest.raises(EngineExecutionError, match="failed to close"):
        SimulationRunner()(plan, LeakyEngine(), store)

    with pytest.raises(EngineExecutionError, match="engine exploded") as exc_info:
        SimulationRunner()(plan, LeakyEngine(fail_in="step_until"), store)
    assert any("failed to close" in note for note in getattr(exc_info.value, "__notes__", []))


def test_run_simulation_conforms_to_the_run_simulator_protocol() -> None:
    import inspect

    parameters = inspect.signature(run_simulation).parameters

    assert list(parameters) == [
        "build_plan",
        "engine_adapter",
        "store",
        "replay_mode",
        "parent_run_id",
        "experiment_id",
        "control_hook",
    ]
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for name, parameter in parameters.items()
        if name in {"replay_mode", "parent_run_id", "experiment_id", "control_hook"}
    )


@pytest.mark.parametrize(
    ("state", "allowed"),
    [
        (RunnerState.CREATED, (RunnerState.VALIDATING,)),
        (RunnerState.VALIDATING, (RunnerState.VALIDATION_FAILED, RunnerState.BUILDING_SCENARIO)),
        (RunnerState.BUILDING_SCENARIO, (RunnerState.BUILD_FAILED, RunnerState.READY)),
        (RunnerState.READY, (RunnerState.RUNNING, RunnerState.CANCELLED)),
        (
            RunnerState.RUNNING,
            (
                RunnerState.FINALIZING,
                RunnerState.TIMEOUT,
                RunnerState.CANCELLED,
                RunnerState.RUN_FAILED,
            ),
        ),
        (
            RunnerState.FINALIZING,
            (RunnerState.SUCCEEDED, RunnerState.ARTIFACT_FAILED, RunnerState.RUN_FAILED),
        ),
    ],
)
def test_lifecycle_graph_admits_exactly_the_documented_transitions(
    state: RunnerState, allowed: tuple[RunnerState, ...]
) -> None:
    for target in RunnerState:
        lifecycle = RunnerLifecycle()
        lifecycle.state = state
        lifecycle.history = [state]
        if target in allowed:
            lifecycle.move(target)  # the documented edge
            assert lifecycle.history == [state, target]
        else:
            with pytest.raises(WsimError, match="cannot move"):
                lifecycle.move(target)


@pytest.mark.parametrize(
    "state",
    [
        RunnerState.VALIDATION_FAILED,
        RunnerState.BUILD_FAILED,
        RunnerState.TIMEOUT,
        RunnerState.CANCELLED,
        RunnerState.RUN_FAILED,
        RunnerState.ARTIFACT_FAILED,
        RunnerState.SUCCEEDED,
    ],
)
def test_a_terminal_runner_state_admits_no_further_transition(state: RunnerState) -> None:
    lifecycle = RunnerLifecycle()
    lifecycle.state = state
    lifecycle.history = [state]

    for target in (RunnerState.RUNNING, RunnerState.SUCCEEDED, RunnerState.VALIDATING):
        with pytest.raises(WsimError, match="cannot move"):
            lifecycle.move(target)
