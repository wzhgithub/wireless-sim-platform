"""``SharedGpuInferencePool`` (Seam S4): bounded slots, accurate stats, no cross-run corruption."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any

import pytest

from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    ControlScope,
    ExecutionIsolation,
    PluginManifest,
    SimViewSnapshot,
)
from wsim.contracts.errors import ControlTimeoutError, ResourceNotFoundError, WsimError
from wsim.contracts.ipc import TickBatchRequest
from wsim.contracts.models import RunManifest
from wsim.contracts.protocols import DeterministicRng, ReadOnlyBlackboard
from wsim.gpu_pool import ComputeDevice, SharedGpuInferencePool, detect_compute_device
from wsim.runtime import FallbackKind, TickBatchedControlBridge

from .support import compile_plan, control_manifest, plain_link, registry, store_plan
from .test_bridge_in_process import TX_POWER, periodic

PLUGIN = "pool.power"
KEY = (PLUGIN, "1.0.0")


@dataclass
class GaugePolicy:
    """A per-target policy that reports how many batches are inside the pool at once.

    ``inside`` / ``peak_inside`` are process-wide: they observe the pool from *within* the
    backend, independently of what the pool reports about itself.
    """

    pause_s: float = 0.0
    instance: int = 0
    identities: set[int] = field(default_factory=set)

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        del blackboard_in, params
        with GAUGE.lock:
            GAUGE.inside += 1
            GAUGE.peak = max(GAUGE.peak, GAUGE.inside)
            GAUGE.concurrent_ids.add(self.instance)
            GAUGE.max_ids = max(GAUGE.max_ids, len(GAUGE.concurrent_ids))
        try:
            if self.pause_s:  # hold the slot long enough for other runners to contend for one
                time.sleep(self.pause_s)
            states: dict[str, Any] = {}
            actions: dict[str, ControlAction] = {}
            for target_id, rng in target_rngs.items():
                state = dict(target_states[target_id])
                state["ticks"] = state.get("ticks", 0) + 1
                state["draws"] = state.get("draws", 0.0) + rng.random()
                states[target_id] = state
                if target_id.startswith("iface:"):
                    actions[target_id] = ControlAction(
                        target_id=target_id,
                        knob_writes={TX_POWER: 15.0 + 5.0 * state["draws"]},
                        reason="gauge",
                    )
            return actions, states, {}
        finally:
            with GAUGE.lock:
                GAUGE.inside -= 1
                GAUGE.concurrent_ids.discard(self.instance)

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        raise AssertionError("a healthy policy must never fall back")


@dataclass
class Gauge:
    lock: threading.Lock = field(default_factory=threading.Lock)
    inside: int = 0
    peak: int = 0
    concurrent_ids: set[int] = field(default_factory=set)
    max_ids: int = 0
    created: int = 0


GAUGE = Gauge()


def factory() -> GaugePolicy:
    with GAUGE.lock:
        GAUGE.created += 1
        number = GAUGE.created
    return GaugePolicy(instance=number)


def reset_gauge() -> None:
    with GAUGE.lock:
        GAUGE.inside, GAUGE.peak, GAUGE.max_ids, GAUGE.created = 0, 0, 0, 0
        GAUGE.concurrent_ids.clear()


def pooled_manifest(**kwargs: Any) -> PluginManifest:
    return control_manifest(
        PLUGIN,
        stage="spectrum_control",
        writes_knobs=(TX_POWER,),
        isolation=ExecutionIsolation.SHARED_GPU_POOL,
        execution_mode=ControlExecutionMode.PER_TARGET,
        **kwargs,
    )


def request(
    request_id: str = "batch-1", targets: tuple[str, ...] = ("iface:a:rf0", "iface:b:rf0")
) -> TickBatchRequest:
    return TickBatchRequest(
        request_id=request_id,
        run_id="run-probe",
        instance_id="power",
        plugin_id=PLUGIN,
        plugin_version="1.0.0",
        stage_name="spectrum_control",
        execution_mode=ControlExecutionMode.PER_TARGET,
        sim_time_s=0.0,
        target_views={
            target: SimViewSnapshot(sim_time_s=0.0, target_id=target) for target in targets
        },
        target_rng_seeds={target: 11 for target in targets},
    )


# --------------------------------------------------------------------------
# The pool on its own
# --------------------------------------------------------------------------


def test_the_pool_serves_a_whole_batch_through_one_vectorized_policy_call() -> None:
    reset_gauge()
    pool = SharedGpuInferencePool(max_slots=2, policies={KEY: factory})
    try:
        response = pool.submit_batch(request(targets=tuple(f"iface:n{i}:rf0" for i in range(64))))

        assert response.request_id == "batch-1"
        assert len(response.actions_by_target) == 64  # 64 targets, one policy invocation
        assert set(response.updated_states_by_target) == set(response.actions_by_target)
        assert response.worker_slot_id.startswith("slot-")
        stats = pool.stats()
        assert (stats.max_slots, stats.active_slots, stats.peak_concurrent_slots) == (2, 0, 1)
        assert (stats.total_batches_served, stats.total_targets_served) == (1, 64)
        assert GAUGE.peak == 1
    finally:
        pool.close()


def test_stats_track_every_batch_and_target_and_the_peak_of_concurrency() -> None:
    reset_gauge()
    pool = SharedGpuInferencePool(max_slots=3, policies={KEY: factory})
    try:
        for index in range(5):
            pool.submit_batch(request(f"batch-{index}", targets=("iface:a:rf0",)))
        pool.submit_batch(request("batch-5", targets=("iface:a:rf0", "iface:b:rf0")))

        stats = pool.stats()
        assert stats.total_batches_served == 6
        assert stats.total_targets_served == 7
        assert stats.active_slots == 0
        assert stats.peak_concurrent_slots == 1
        health = pool.health()
        assert health.ready and health.device and health.active_requests == 0
    finally:
        pool.close()


def test_each_slot_holds_its_own_policy_instance_so_concurrent_runs_never_share_one() -> None:
    reset_gauge()
    barrier = threading.Barrier(2, timeout=20.0)
    real_factory = factory

    def meeting_factory() -> GaugePolicy:
        policy = real_factory()

        def meet(sim_time_s: float, *args: Any, **kwargs: Any) -> Any:
            with GAUGE.lock:  # counted from before the rendezvous, so overlap is certain
                GAUGE.concurrent_ids.add(policy.instance)
                GAUGE.max_ids = max(GAUGE.max_ids, len(GAUGE.concurrent_ids))
            try:
                barrier.wait()  # returns only once a second batch holds the other slot
                return GaugePolicy.on_tick_batch(policy, sim_time_s, *args, **kwargs)
            finally:
                with GAUGE.lock:
                    GAUGE.concurrent_ids.discard(policy.instance)

        policy.on_tick_batch = meet  # type: ignore[method-assign]
        return policy

    pool = SharedGpuInferencePool(max_slots=2, policies={KEY: meeting_factory})
    try:
        with_pool = [
            threading.Thread(target=pool.submit_batch, args=(request(f"batch-{i}"),))
            for i in range(4)
        ]
        for thread in with_pool:
            thread.start()
        for thread in with_pool:
            thread.join(timeout=60.0)
        assert not any(thread.is_alive() for thread in with_pool)
        assert not barrier.broken  # two slots really were held at once
        assert GAUGE.max_ids == 2  # by two *different* policy objects
        assert GAUGE.created == 2  # one object per slot, however many batches follow
    finally:
        pool.close()


def test_a_saturated_pool_refuses_a_batch_that_cannot_get_a_slot_in_time() -> None:
    release = threading.Event()

    class Blocking(GaugePolicy):
        def on_tick_batch(self, *args: Any, **kwargs: Any) -> Any:
            release.wait(timeout=30.0)
            return super().on_tick_batch(*args, **kwargs)

    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: Blocking})
    holder = threading.Thread(target=pool.submit_batch, args=(request("holder"),))
    holder.start()
    deadline = time.monotonic() + 30.0
    while pool.stats().active_slots < 1 and time.monotonic() < deadline:
        time.sleep(0.001)  # wait until the only slot is taken
    try:
        with pytest.raises(ControlTimeoutError) as exc_info:
            pool.submit_batch(request("refused"), timeout_s=0.05)
        assert exc_info.value.http_status == 504
    finally:
        release.set()
        holder.join(timeout=30.0)
        pool.close()
    assert pool.stats().active_slots == 0
    assert pool.stats().total_batches_served == 1  # the refused batch was not served


def test_an_unknown_policy_is_not_found_and_changes_no_stat() -> None:
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: factory})
    try:
        unknown = request().model_copy(update={"plugin_id": "pool.nobody", "request_id": "unknown"})
        with pytest.raises(ResourceNotFoundError, match="pool.nobody") as exc_info:
            pool.submit_batch(unknown)
        assert exc_info.value.http_status == 404
        stats = pool.stats()
        assert stats.total_batches_served == 0 and stats.active_slots == 0
    finally:
        pool.close()


def test_a_malformed_request_is_refused_before_it_takes_a_slot() -> None:
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: factory})
    try:
        no_seed = request().model_copy(update={"target_rng_seeds": {}})
        with pytest.raises(WsimError, match="RNG seed"):
            pool.submit_batch(no_seed)
        stats = pool.stats()
        assert stats.total_batches_served == 0 and stats.active_slots == 0
    finally:
        pool.close()


def test_close_is_idempotent_and_a_closed_pool_refuses_batches() -> None:
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: factory})
    pool.close()
    pool.close()

    assert all(callable(getattr(pool, name)) for name in ("submit_batch", "stats", "close"))
    with pytest.raises(WsimError, match="closed"):
        pool.submit_batch(request())
    assert pool.health().ready is False


def test_slots_must_be_a_positive_number() -> None:
    with pytest.raises(ValueError):
        SharedGpuInferencePool(max_slots=0)
    assert SharedGpuInferencePool(max_slots=1).stats().max_slots == 1


def test_registering_a_policy_later_serves_new_plugins() -> None:
    reset_gauge()
    pool = SharedGpuInferencePool(max_slots=2)
    try:
        pool.register_policy(*KEY, factory)
        assert len(pool.submit_batch(request()).actions_by_target) == 2
    finally:
        pool.close()


# --------------------------------------------------------------------------
# Concurrent Runners multiplexed over bounded slots (the anti-flake case)
# --------------------------------------------------------------------------


def runner_plan(store: Any, seed: int) -> Any:
    manifest = pooled_manifest()
    builder = plain_link(duration_s=0.3, rate_pps=20.0).with_control(
        "power", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    spec = builder.build(base_seed=seed)
    plan = store_plan(compile_plan(spec, registry(manifest)), store)
    return plan


def run_pooled(store: Any, seed: int, pool: SharedGpuInferencePool) -> RunManifest:
    from wsim.engine_ref import ReferenceDiscreteEventAdapter
    from wsim.runtime import run_simulation

    plan = runner_plan(store, seed)
    bridge = TickBatchedControlBridge(plan, registry(pooled_manifest()), gpu_pool=pool)
    return run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)


def run_local(store: Any, seed: int) -> RunManifest:
    from wsim.engine_ref import ReferenceDiscreteEventAdapter
    from wsim.runtime import run_simulation

    manifest = pooled_manifest().model_copy(update={"isolation": ExecutionIsolation.IN_PROCESS})
    builder = plain_link(duration_s=0.3, rate_pps=20.0).with_control(
        "power", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(base_seed=seed), registry(manifest)), store)
    bridge = TickBatchedControlBridge(plan, registry(manifest), plugins={KEY: factory()})
    return run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)


def test_a_pooled_runner_reproduces_the_in_process_run_exactly(store: Any) -> None:
    reset_gauge()
    pool = SharedGpuInferencePool(max_slots=2, policies={KEY: factory})
    try:
        pooled = run_pooled(store, 42, pool)
    finally:
        pool.close()
    local = run_local(store, 42)

    assert pooled.metrics_summary == local.metrics_summary
    assert pooled.artifact_checksums == local.artifact_checksums
    assert pooled.metrics_summary.control_fallback_count == 0


def test_12_concurrent_runners_share_two_slots_without_corruption_or_lost_stats(store: Any) -> None:
    reset_gauge()
    seeds = list(range(100, 112))
    reference = {seed: run_local(store, seed) for seed in seeds}
    pool = SharedGpuInferencePool(max_slots=2, policies={KEY: factory})
    results: dict[int, RunManifest] = {}
    failures: list[BaseException] = []
    start = threading.Barrier(len(seeds), timeout=60.0)

    def work(seed: int) -> None:
        try:
            start.wait()  # every runner submits at the same instant
            results[seed] = run_pooled(store, seed, pool)
        except BaseException as error:  # reported on the main thread
            failures.append(error)

    try:
        workers = [threading.Thread(target=work, args=(seed,)) for seed in seeds]
        for thread in workers:
            thread.start()
        for thread in workers:
            thread.join(timeout=120.0)
        assert not any(thread.is_alive() for thread in workers)
        assert failures == []

        stats = pool.stats()
        assert stats.active_slots == 0  # nothing is left held
        assert stats.peak_concurrent_slots <= 2  # never more than the bound ...
        assert GAUGE.peak <= 2  # ... as seen from inside the backend either
        assert GAUGE.max_ids <= 2
        assert stats.total_batches_served == len(seeds) * 3  # 3 decision instants per runner
        assert stats.total_targets_served == len(seeds) * 3 * 5
        # Zero cross-run corruption: every runner got exactly its own reference result.
        for seed in seeds:
            assert results[seed].metrics_summary == reference[seed].metrics_summary
            assert results[seed].artifact_checksums == reference[seed].artifact_checksums
    finally:
        pool.close()


def test_a_saturated_pool_makes_the_bridge_fall_back_instead_of_hanging(store: Any) -> None:
    """A runner that cannot get a slot within ``timeout_ms`` is answered by the fallback, like a
    plugin that did not answer in time."""
    reset_gauge()
    release = threading.Event()

    class Blocking(GaugePolicy):
        def on_tick_batch(self, *args: Any, **kwargs: Any) -> Any:
            release.wait(timeout=30.0)
            return super().on_tick_batch(*args, **kwargs)

    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: Blocking})
    holder = threading.Thread(target=pool.submit_batch, args=(request("holder"),))
    holder.start()
    deadline = time.monotonic() + 30.0
    while pool.stats().active_slots < 1 and time.monotonic() < deadline:
        time.sleep(0.001)
    try:
        manifest = pooled_manifest(timeout_ms=80)
        builder = plain_link(duration_s=0.15).with_control(
            "power", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
        )
        plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
        bridge = TickBatchedControlBridge(plan, registry(manifest), gpu_pool=pool)

        from wsim.engine_ref import ReferenceDiscreteEventAdapter
        from wsim.runtime import run_simulation

        manifest_run = run_simulation(
            plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge
        )
        assert manifest_run.metrics_summary.control_fallback_count == 2
        assert [item.kind for item in bridge.fallbacks] == [FallbackKind.TIMEOUT] * 2
    finally:
        release.set()
        holder.join(timeout=30.0)
        pool.close()


# --------------------------------------------------------------------------
# Optional GPU detection
# --------------------------------------------------------------------------


def test_compute_device_detection_never_fails_and_names_a_numpy_fallback() -> None:
    device = detect_compute_device()

    assert isinstance(device, ComputeDevice)
    assert device.backend in {"numpy", "torch-cpu", "torch-cuda", "torch-mps"}
    assert device.device
    assert device.numpy_version


def test_the_pool_reports_its_compute_device() -> None:
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: factory})
    try:
        assert pool.device.backend in {"numpy", "torch-cpu", "torch-cuda", "torch-mps"}
        assert pool.health().device == pool.device.device
    finally:
        pool.close()
