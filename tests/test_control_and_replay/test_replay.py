"""GC-5 — dual-track reproduction through Seam S2: ``LIVE_REEXEC`` and ``ACTION_LOG_REPLAY``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    ControlScope,
    ExecutionIsolation,
    PluginManifest,
    ReplayMode,
    ResourceNotFoundError,
    RunnerState,
    SemanticValidationError,
)
from wsim.contracts.protocols import ControlStepHook
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.gpu_pool import SharedGpuInferencePool
from wsim.runtime import (
    ActionLogReplayHook,
    TickBatchedControlBridge,
    reproduce_run,
    run_simulation,
)
from wsim.store import SqliteArtifactStore

from .support import (
    PLUGINS,
    compile_plan,
    control_manifest,
    plain_link,
    read_control_log,
    read_trace,
    store_plan,
)
from .test_bridge_in_process import TX_POWER, periodic
from .worker_plugins import NoisyPowerPolicy, SteppedPowerPolicy

POWER = "gc5.power"
KEY = (POWER, "1.0.0")
ISOLATIONS = [
    pytest.param(ExecutionIsolation.IN_PROCESS, id="in_process"),
    pytest.param(ExecutionIsolation.SUBPROCESS_IPC, id="subprocess_ipc"),
    pytest.param(ExecutionIsolation.SHARED_GPU_POOL, id="shared_gpu_pool"),
]


def power_manifest(
    isolation: ExecutionIsolation = ExecutionIsolation.IN_PROCESS,
    *,
    entrypoint: str = f"{PLUGINS}:SteppedPowerPolicy",
    decision_delay_s: float = 0.02,
) -> PluginManifest:
    return control_manifest(
        POWER,
        stage="spectrum_control",
        writes_knobs=(TX_POWER,),
        isolation=isolation,
        entrypoint=entrypoint,
        decision_delay_s=decision_delay_s,
    )


def registered_plan(
    store: SqliteArtifactStore, manifest: PluginManifest, *, duration_s: float = 0.4
) -> BuildPlan:
    """Register the plugin, then compile *from the store* — the authoritative flow of a gateway."""
    store.register_plugin(manifest)
    builder = plain_link(duration_s=duration_s).with_control(
        "power", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    return store_plan_via_store(builder.build(), store)


def store_plan_via_store(spec: Any, store: SqliteArtifactStore) -> BuildPlan:
    plan = compile_scenario(spec, reference_capability_manifest(), store=store)
    store.save_build_plan(plan)
    return plan


def live_hook(
    plan: BuildPlan, manifest: PluginManifest, pool: SharedGpuInferencePool | None = None
) -> TickBatchedControlBridge:
    """A bridge for the manifest's isolation: the reference policy, run where that isolation needs."""
    if manifest.isolation is ExecutionIsolation.IN_PROCESS:
        return TickBatchedControlBridge(plan, {KEY: manifest}, plugins={KEY: SteppedPowerPolicy()})
    if manifest.isolation is ExecutionIsolation.SHARED_GPU_POOL:
        assert pool is not None
        return TickBatchedControlBridge(plan, {KEY: manifest}, gpu_pool=pool)
    return TickBatchedControlBridge(plan, {KEY: manifest})


def assert_bit_exact(parent: Any, child: Any, store: SqliteArtifactStore) -> None:
    """Level 1 reproduction: same metrics, same packet trace bytes, same control log bytes."""
    assert child.metrics_summary == parent.metrics_summary
    assert child.artifact_checksums == parent.artifact_checksums
    assert read_trace(child, store) == read_trace(parent, store)
    assert [
        (e.actions, e.blackboard_writes, e.fallback_triggered)
        for e in read_control_log(child, store)
    ] == [
        (e.actions, e.blackboard_writes, e.fallback_triggered)
        for e in read_control_log(parent, store)
    ]


def live_parent(store: SqliteArtifactStore, isolation: ExecutionIsolation) -> Any:
    manifest = power_manifest(isolation)
    plan = registered_plan(store, manifest)
    pool = SharedGpuInferencePool(max_slots=2, policies={KEY: SteppedPowerPolicy})
    try:
        return run_simulation(
            plan,
            ReferenceDiscreteEventAdapter(),
            store,
            control_hook=live_hook(plan, manifest, pool),
        )
    finally:
        pool.close()


# --------------------------------------------------------------------------
# LIVE_REEXEC
# --------------------------------------------------------------------------


def test_repeating_a_live_run_reproduces_metrics_packet_trace_and_control_log_bit_for_bit(
    store: SqliteArtifactStore,
) -> None:
    manifest = power_manifest()
    plan = registered_plan(store, manifest)

    first = run_simulation(
        plan, ReferenceDiscreteEventAdapter(), store, control_hook=live_hook(plan, manifest)
    )
    second = run_simulation(
        plan, ReferenceDiscreteEventAdapter(), store, control_hook=live_hook(plan, manifest)
    )

    assert_bit_exact(first, second, store)
    assert first.run_id == second.run_id
    assert first.replay_mode is ReplayMode.LIVE_REEXEC
    assert read_control_log(first, store)  # the run really was controlled
    assert first.metrics_summary.control_decisions_count == 4


def test_live_reexec_reproduces_the_parent_and_records_its_lineage(
    store: SqliteArtifactStore,
) -> None:
    parent = live_parent(store, ExecutionIsolation.IN_PROCESS)

    def factory(plan: BuildPlan) -> ControlStepHook:
        return live_hook(plan, power_manifest())

    child = reproduce_run(
        parent.run_id,
        ReferenceDiscreteEventAdapter(),
        store,
        replay_mode=ReplayMode.LIVE_REEXEC,
        control_hook_factory=factory,
    )

    assert_bit_exact(parent, child, store)
    assert child.replay_mode is ReplayMode.LIVE_REEXEC
    assert child.parent_run_id == parent.run_id
    assert child.run_id != parent.run_id
    assert child.runner_state is RunnerState.SUCCEEDED
    assert [item.run_id for item in store.list_runs()] == [parent.run_id, child.run_id]


def test_live_reexec_of_a_controlled_run_without_a_hook_factory_is_refused(
    store: SqliteArtifactStore,
) -> None:
    """Re-running the engine alone would silently drop every control decision of the parent."""
    parent = live_parent(store, ExecutionIsolation.IN_PROCESS)

    with pytest.raises(SemanticValidationError, match="control_hook_factory"):
        reproduce_run(
            parent.run_id,
            ReferenceDiscreteEventAdapter(),
            store,
            replay_mode=ReplayMode.LIVE_REEXEC,
        )


# --------------------------------------------------------------------------
# ACTION_LOG_REPLAY
# --------------------------------------------------------------------------


@pytest.mark.parametrize("isolation", ISOLATIONS)
def test_action_log_replay_reproduces_a_run_bit_for_bit_without_the_live_plugin(
    store: SqliteArtifactStore, isolation: ExecutionIsolation
) -> None:
    """No plugin implementation, no bridge, no pool and no worker: only the archived log."""
    parent = live_parent(store, isolation)

    child = reproduce_run(parent.run_id, ReferenceDiscreteEventAdapter(), store)

    assert_bit_exact(parent, child, store)
    assert child.replay_mode is ReplayMode.ACTION_LOG_REPLAY
    assert child.parent_run_id == parent.run_id
    assert child.run_id != parent.run_id
    assert (
        child.metrics_summary.control_decisions_count
        == parent.metrics_summary.control_decisions_count
    )
    assert child.control_replay_log_uri == parent.control_replay_log_uri


def test_replay_does_not_even_need_the_plugin_to_still_exist(
    store: SqliteArtifactStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The live plugin is deleted after the run: re-execution now fails, replay is still exact."""
    module = tmp_path / "gc5_vanishing.py"
    module.write_text(
        "from tests.test_control_and_replay.worker_plugins import SteppedPowerPolicy\n"
        "class Policy(SteppedPowerPolicy):\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    manifest = power_manifest(ExecutionIsolation.SUBPROCESS_IPC, entrypoint="gc5_vanishing:Policy")
    plan = registered_plan(store, manifest)
    parent = run_simulation(
        plan, ReferenceDiscreteEventAdapter(), store, control_hook=live_hook(plan, manifest)
    )
    module.unlink()  # the implementation is gone

    with pytest.raises(ResourceNotFoundError, match="gc5_vanishing"):
        reproduce_run(
            parent.run_id,
            ReferenceDiscreteEventAdapter(),
            store,
            replay_mode=ReplayMode.LIVE_REEXEC,
            control_hook_factory=lambda plan: live_hook(plan, manifest),
        )
    assert_bit_exact(
        parent, reproduce_run(parent.run_id, ReferenceDiscreteEventAdapter(), store), store
    )


def test_replay_is_exact_even_when_the_live_plugin_has_become_non_deterministic(
    store: SqliteArtifactStore,
) -> None:
    parent = live_parent(store, ExecutionIsolation.IN_PROCESS)

    def noisy(plan: BuildPlan) -> ControlStepHook:
        return TickBatchedControlBridge(
            plan, {KEY: power_manifest()}, plugins={KEY: NoisyPowerPolicy()}
        )

    noisy_child = reproduce_run(
        parent.run_id,
        ReferenceDiscreteEventAdapter(),
        store,
        replay_mode=ReplayMode.LIVE_REEXEC,
        control_hook_factory=noisy,
    )
    replayed = reproduce_run(parent.run_id, ReferenceDiscreteEventAdapter(), store)

    assert (
        noisy_child.artifact_checksums != parent.artifact_checksums
    )  # the noise really changed it
    assert_bit_exact(parent, replayed, store)


@pytest.mark.parametrize("damage", ["flip-a-byte", "truncate"], ids=["flip", "truncate"])
def test_a_tampered_control_replay_log_is_an_integrity_error(
    store: SqliteArtifactStore, damage: str
) -> None:
    parent = live_parent(store, ExecutionIsolation.IN_PROCESS)
    assert parent.control_replay_log_uri is not None
    path = store.root / parent.control_replay_log_uri
    data = path.read_bytes()
    path.write_bytes(
        data[:-8] if damage == "truncate" else bytes([data[len(data) // 2] ^ 0xFF]) + data[1:]
    )

    with pytest.raises(ArtifactIntegrityError) as exc_info:
        reproduce_run(parent.run_id, ReferenceDiscreteEventAdapter(), store)

    assert exc_info.value.http_status == 409
    assert exc_info.value.error_code == "ARTIFACT_INTEGRITY_ERROR"
    assert [item.run_id for item in store.list_runs()] == [parent.run_id]  # nothing was reproduced


def test_replay_restores_the_control_blackboard_state_of_the_live_run(
    store: SqliteArtifactStore,
) -> None:
    sensing = control_manifest(
        "gc5.sensing", stage="sensing", writes_topics=("spectrum_occupancy",)
    )
    consumer = power_manifest().model_copy(
        update={"reads_blackboard_topics": ("spectrum_occupancy",)}
    )
    store.register_plugin(sensing)
    store.register_plugin(consumer)
    builder = plain_link(duration_s=0.3)
    builder.with_control(
        "sense", sensing, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    builder.with_control(
        "power", consumer, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan_via_store(builder.build(), store)
    from .test_bridge_in_process import RecordingPolicy

    def sense(batch: Any) -> Any:
        return (
            {},
            {},
            {
                t: {"spectrum_occupancy": {"at": batch.sim_time_s}}
                for t in batch.targets
                if t.startswith("iface:")
            },
        )

    live = run_simulation(
        plan,
        ReferenceDiscreteEventAdapter(),
        store,
        control_hook=TickBatchedControlBridge(
            plan,
            {("gc5.sensing", "1.0.0"): sensing, KEY: consumer},
            plugins={
                ("gc5.sensing", "1.0.0"): RecordingPolicy(answer=sense),
                KEY: SteppedPowerPolicy(),
            },
        ),
    )
    hook = ActionLogReplayHook(read_control_log(live, store), plan, manifests={KEY: consumer})
    run_simulation(
        plan,
        ReferenceDiscreteEventAdapter(),
        store,
        replay_mode=ReplayMode.ACTION_LOG_REPLAY,
        parent_run_id=live.run_id,
        control_hook=hook,
    )

    assert hook.blackboard.get("iface:a:rf0", "spectrum_occupancy") == {"at": 0.2}
    assert hook.blackboard.get("iface:b:rf0", "spectrum_occupancy") == {"at": 0.2}
    assert hook.decision_times == (0.0, 0.1, 0.2)
    assert hook.replay_entries() == list(read_control_log(live, store))


def test_replay_needs_the_plan_time_manifest_of_every_plugin_that_wrote_a_knob(
    store: SqliteArtifactStore,
) -> None:
    """The log records *what* was written; *when* it takes effect is the plugin's declared Δt."""
    manifest = power_manifest()
    # Compiled from an in-memory manifest mapping and never registered in the store.
    plan = _unregistered_plan(store, manifest)
    parent = run_simulation(
        plan, ReferenceDiscreteEventAdapter(), store, control_hook=live_hook(plan, manifest)
    )

    with pytest.raises(ResourceNotFoundError, match=POWER) as exc_info:
        reproduce_run(parent.run_id, ReferenceDiscreteEventAdapter(), store)
    assert exc_info.value.details["reason"] == "missing_locked_manifest"
    # Registering the plan-time manifest is all it takes: the replay is then exact.
    store.register_plugin(manifest)
    assert_bit_exact(
        parent, reproduce_run(parent.run_id, ReferenceDiscreteEventAdapter(), store), store
    )


def _unregistered_plan(store: SqliteArtifactStore, manifest: PluginManifest) -> BuildPlan:
    builder = plain_link(duration_s=0.4).with_control(
        "power", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    return store_plan(compile_plan(builder.build(), {KEY: manifest}), store)


def test_replaying_an_uncontrolled_run_reproduces_it_as_well(store: SqliteArtifactStore) -> None:
    built = store_plan_via_store(plain_link(duration_s=0.2).build(), store)
    parent = run_simulation(built, ReferenceDiscreteEventAdapter(), store)

    child = reproduce_run(parent.run_id, ReferenceDiscreteEventAdapter(), store)

    assert child.metrics_summary == parent.metrics_summary
    assert child.artifact_checksums == parent.artifact_checksums
    assert child.control_replay_log_uri is None
    assert child.parent_run_id == parent.run_id


def test_an_unknown_parent_is_not_found(store: SqliteArtifactStore) -> None:
    with pytest.raises(ResourceNotFoundError):
        reproduce_run("run-nobody", ReferenceDiscreteEventAdapter(), store)


def test_a_replay_log_that_names_an_instance_the_plan_does_not_schedule_is_refused(
    store: SqliteArtifactStore,
) -> None:
    manifest = power_manifest()
    plan = registered_plan(store, manifest)
    parent = run_simulation(
        plan, ReferenceDiscreteEventAdapter(), store, control_hook=live_hook(plan, manifest)
    )
    log = read_control_log(parent, store)
    forged = log[0].model_copy(update={"instance_id": "ghost"})

    with pytest.raises(ArtifactIntegrityError, match="ghost"):
        ActionLogReplayHook([forged, *log[1:]], plan, manifests={KEY: manifest})
