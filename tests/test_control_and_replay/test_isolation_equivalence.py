"""One policy, three isolations: in a process, behind a pipe, on a shared pool — same results."""

from __future__ import annotations

from typing import Any

import pytest

from wsim.contracts import BuildPlan, ControlScope, ExecutionIsolation, PluginManifest, ReplayMode
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.gpu_pool import SharedGpuInferencePool
from wsim.runtime import TickBatchedControlBridge, reproduce_run, run_simulation
from wsim.store import SqliteArtifactStore

from .support import (
    PLUGINS,
    compile_plan,
    control_manifest,
    jammed_link,
    read_control_log,
    registry,
)
from .test_bridge_in_process import TX_POWER, periodic
from .worker_plugins import RngPowerPolicy

MODES = [
    pytest.param(ExecutionIsolation.IN_PROCESS, id="in_process"),
    pytest.param(ExecutionIsolation.SUBPROCESS_IPC, id="subprocess_ipc"),
    pytest.param(ExecutionIsolation.SHARED_GPU_POOL, id="shared_gpu_pool"),
]


def plugin_id(isolation: ExecutionIsolation) -> str:
    """One plugin id per isolation: a store holds one manifest per ``(plugin_id, version)``."""
    return f"isolated.rng_power.{isolation.value}"


def manifest_for(isolation: ExecutionIsolation) -> PluginManifest:
    return control_manifest(
        plugin_id(isolation),
        stage="spectrum_control",
        writes_knobs=(TX_POWER,),
        isolation=isolation,
        entrypoint=f"{PLUGINS}:RngPowerPolicy",
    )


def plan_for(store: SqliteArtifactStore, isolation: ExecutionIsolation) -> BuildPlan:
    manifest = manifest_for(isolation)
    store.register_plugin(manifest)
    builder = jammed_link(duration_s=0.4).with_control(
        "power", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = compile_plan(builder.build(), registry(manifest))
    store.save_build_plan(plan)
    return plan


def hook_for(plan: BuildPlan, manifest: PluginManifest, pool: SharedGpuInferencePool | None) -> Any:
    if manifest.isolation is ExecutionIsolation.SHARED_GPU_POOL:
        return TickBatchedControlBridge(plan, registry(manifest), gpu_pool=pool)
    if manifest.isolation is ExecutionIsolation.IN_PROCESS:
        key = (manifest.plugin_id, manifest.version)
        return TickBatchedControlBridge(plan, registry(manifest), plugins={key: RngPowerPolicy()})
    return TickBatchedControlBridge(plan, registry(manifest))


@pytest.mark.parametrize("isolation", MODES)
def test_every_isolation_draws_the_same_random_numbers_and_leaves_the_same_trace(
    store: SqliteArtifactStore, isolation: ExecutionIsolation
) -> None:
    """The RNG power policy puts its draws into the packet trace: equal traces mean equal draws."""
    manifest = manifest_for(isolation)
    plan = plan_for(store, isolation)
    key = (manifest.plugin_id, manifest.version)
    pool = SharedGpuInferencePool(max_slots=2, policies={key: RngPowerPolicy})
    try:
        isolated = run_simulation(
            plan,
            ReferenceDiscreteEventAdapter(),
            store,
            control_hook=hook_for(plan, manifest, pool),
        )
    finally:
        pool.close()
    local_plan = plan_for(store, ExecutionIsolation.IN_PROCESS)
    local = run_simulation(
        local_plan,
        ReferenceDiscreteEventAdapter(),
        store,
        control_hook=hook_for(local_plan, manifest_for(ExecutionIsolation.IN_PROCESS), None),
    )

    assert isolated.artifact_checksums == local.artifact_checksums  # packets, events, control log
    assert isolated.metrics_summary == local.metrics_summary


def test_action_log_replay_of_a_windowed_event_run_pauses_the_engine_at_the_same_instants(
    store: SqliteArtifactStore,
) -> None:
    """A windowed trigger fires at some instants only; the replay must walk the same grid."""
    from wsim.contracts import TriggerKind, TriggerPolicy

    manifest = control_manifest(
        "isolated.windowed",
        stage="spectrum_control",
        writes_knobs=(TX_POWER,),
        isolation=ExecutionIsolation.SUBPROCESS_IPC,
        entrypoint=f"{PLUGINS}:RngPowerPolicy",
    )
    store.register_plugin(manifest)
    builder = jammed_link(duration_s=0.8).with_control(
        "react",
        manifest,
        scope=ControlScope(node_ids=("b",)),
        trigger=TriggerPolicy(
            kind=TriggerKind.WINDOWED_EVENT, event_kind="jamming_detected", min_cooldown_ms=250.0
        ),
    )
    plan = compile_plan(builder.build(), registry(manifest))
    store.save_build_plan(plan)
    parent = run_simulation(
        plan,
        ReferenceDiscreteEventAdapter(),
        store,
        control_hook=TickBatchedControlBridge(plan, registry(manifest)),
    )

    child = reproduce_run(parent.run_id, ReferenceDiscreteEventAdapter(), store)

    assert child.replay_mode is ReplayMode.ACTION_LOG_REPLAY
    assert child.metrics_summary == parent.metrics_summary
    assert child.artifact_checksums == parent.artifact_checksums
    # Three of the four instants produced a decision; the t = 0 poll did not, and is still counted.
    assert parent.metrics_summary.control_decisions_count == 4
    assert len(read_control_log(parent, store)) == 3
