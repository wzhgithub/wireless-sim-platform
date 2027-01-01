"""Wave 2 M5 tests: compute arbitration, warm GPU pool, partitioned dispatch, recovery & lena."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from wsim.compute.arbiter import (
    GpuArbiterRegistry,
    GpuBudgetArbiter,
    acquire_host_gpu_lease,
    set_default_gpu_arbiter,
)
from wsim.compute.kernels.coverage_batch import compute_coverage_batch
from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    DeterministicRng,
    EngineUnavailableError,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    JobKind,
    JobRecord,
    JobStatus,
    JobSubmitRequest,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ReadOnlyBlackboard,
    ResourceNotFoundError,
    ScenarioSpec,
    SchedulerControlPatch,
    SimViewSnapshot,
    TrafficFlowSpec,
)
from wsim.contracts.ipc import TickBatchRequest
from wsim.engine_lena.adapter import LenaContainerEngineAdapter
from wsim.engine_lena.backend import LenaBackendConfig
from wsim.engine_ref import reference_capability_manifest
from wsim.gateway import GatewayService
from wsim.gateway.compute import HostGpuSlots
from wsim.gateway.dispatch import JobDispatcher
from wsim.gpu_pool import ComputeDevice
from wsim.scheduler import ExperimentScheduler, MaterializationLocks, RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.identity import create_user
from wsim.store.sqlite_store import RESTART_INTERRUPTED


def _model(kind: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=kind, version="1.0.0", params=params)


def _tiny_scenario(scenario_id: str = "w2-tiny") -> ScenarioSpec:
    iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=_model("mac.tdma.v1"),
    )
    return ScenarioSpec(
        scenario_id=scenario_id,
        duration_s=0.1,
        environment=EnvironmentSpec(propagation=_model("prop.free_space.v1")),
        node_profiles={
            "t": NodeProfile(
                profile_id="t",
                role=NodeRole.TERMINAL,
                mobility=_model("mob.static.v1"),
                interfaces=(iface,),
            )
        },
        nodes={
            "a": HeterogeneousNodeSpec(node_id="a", profile_id="t", position_m=(0.0, 0.0, 1.5)),
            "b": HeterogeneousNodeSpec(node_id="b", profile_id="t", position_m=(20.0, 0.0, 1.5)),
        },
        logical_links={
            "l1": LogicalLinkSpec(
                link_id="l1",
                src_node_id="a",
                src_interface_id="rf0",
                dst_node_id="b",
                dst_interface_id="rf0",
            )
        },
        traffic_flows={
            "f1": TrafficFlowSpec(
                flow_id="f1",
                src_node_id="a",
                dst_node_id="b",
                model=_model("traffic.cbr.v1", rate_pps=20.0),
                start_s=0.0,
                stop_s=0.1,
            )
        },
    )


def test_gpu_arbiter_registry_balances_multi_gpu_and_host_lease_works() -> None:
    reg = GpuArbiterRegistry(
        devices=("cuda:0", "cuda:1"),
        max_slots_per_device=1,
        max_vram_bytes_per_device=1024,
    )
    dev1, lease1 = reg.acquire(512)
    try:
        dev2, lease2 = reg.acquire(512)
        try:
            assert {dev1, dev2} == {"cuda:0", "cuda:1"}
        finally:
            lease2.release()
    finally:
        lease1.release()

    custom = GpuBudgetArbiter(max_slots=1, max_vram_bytes=2048)
    prev = set_default_gpu_arbiter(custom)
    try:
        with acquire_host_gpu_lease(1024, active=True) as lease:
            assert lease is not None
            assert custom.stats().active_slots == 1
        assert custom.stats().active_slots == 0
        with acquire_host_gpu_lease(1024, active=False) as noop:
            assert noop is None
            assert custom.stats().total_acquired == 1
    finally:
        set_default_gpu_arbiter(prev)


def test_host_gpu_slots_keeps_warm_pool_and_reuses_policy_across_jobs() -> None:
    builds = 0

    class CountingPolicy:
        def __init__(self) -> None:
            nonlocal builds
            builds += 1

        def on_tick_batch(
            self,
            sim_time_s: float,
            target_views: dict[str, SimViewSnapshot],
            target_states: dict[str, Any],
            blackboard_in: ReadOnlyBlackboard,
            target_rngs: dict[str, DeterministicRng],
            params: dict[str, Any],
        ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
            del sim_time_s, target_views, blackboard_in, target_rngs, params
            return {}, dict(target_states), {}

        def fallback_batch(
            self,
            sim_time_s: float,
            target_ids: tuple[str, ...],
            reason: str,
        ) -> dict[str, ControlAction]:
            del sim_time_s, target_ids, reason
            return {}

    key = ("test.warm_policy", "1.0.0")
    slots = HostGpuSlots(
        total_slots=1,
        policies={key: CountingPolicy},
        device=ComputeDevice(backend="numpy", device="cpu"),
    )
    req = TickBatchRequest(
        request_id="r1",
        run_id="run-1",
        instance_id="inst",
        plugin_id=key[0],
        plugin_version=key[1],
        stage_name="s",
        sim_time_s=0.0,
        timeout_ms=500,
        execution_mode=ControlExecutionMode.CENTRALIZED,
        target_views={},
        target_rng_seeds={"central": 1},
    )
    try:
        with slots.job_pool(1) as pool1:
            pool1.submit_batch(req)
        with slots.job_pool(1) as pool2:
            pool2.submit_batch(req.model_copy(update={"request_id": "r2"}))
        assert builds == 1
        assert slots.slots_in_use() == 0
    finally:
        slots.close()


def test_job_dispatcher_partitions_pools_counts_beyond_32_and_enforces_backpressure() -> None:
    dispatcher = JobDispatcher(max_job_workers=1, max_queue_depth=40)
    blocker = threading.Event()
    lena_started = threading.Event()
    cpu_ran = threading.Event()

    def _lena_job() -> None:
        lena_started.set()
        blocker.wait(timeout=5.0)

    def _cpu_job() -> None:
        cpu_ran.set()

    try:
        # Saturate lena_io pool; cpu_sim must NOT be head-of-line blocked.
        f_lena = dispatcher.submit(
            _lena_job,
            on_refused=lambda: None,
            pool="lena_io",
        )
        assert lena_started.wait(timeout=2.0)
        f_cpu = dispatcher.submit(
            _cpu_job,
            on_refused=lambda: None,
            pool="cpu_sim",
        )
        assert cpu_ran.wait(timeout=2.0)
        f_cpu.result(timeout=2.0)

        # Pause and enqueue 40 items (>32): exact waiting count is 40, and 41st triggers queue_full.
        dispatcher.set_limits(paused=True)
        for _ in range(40):
            dispatcher.submit(lambda: None, on_refused=lambda: None, pool="cpu_sim")
        assert dispatcher.state().waiting == 40
        with pytest.raises(EngineUnavailableError) as exc_info:
            dispatcher.submit(lambda: None, on_refused=lambda: None, pool="cpu_sim")
        assert exc_info.value.details["reason"] == "queue_full"
    finally:
        blocker.set()
        dispatcher.shutdown()
    assert f_lena.done()


def test_materialization_locks_evict_idle_entries_and_create_flock(tmp_path: Path) -> None:
    locks = MaterializationLocks(lock_dir=tmp_path / "locks")
    with locks.hold("plugin@1.0.0:deadbeef"):
        assert len(locks._locks) == 1
    assert len(locks._locks) == 0
    assert any((tmp_path / "locks").glob("mat-*.lock"))


def test_gateway_recovers_pending_jobs_fails_legacy_orphans_and_persists_scheduler(
    tmp_path: Path,
) -> None:
    store_root = tmp_path / "store"
    store1 = SqliteArtifactStore(store_root)
    admin = create_user(store1._conn, "admin", "pass-hash", is_admin=True)
    svc1 = GatewayService(store1, max_job_workers=2)
    # Persist paused scheduler + max_job_workers=4, then submit a recoverable job while paused.
    svc1.control_scheduler(admin, SchedulerControlPatch(max_job_workers=4, paused=True))
    sub = svc1.submit_job(
        JobSubmitRequest(job_kind=JobKind.SINGLE_RUN, scenario=_tiny_scenario("recover-me")),
        idempotency_key="rec-1",
        actor=admin,
    )
    assert sub.status is JobStatus.PENDING
    # Simulate crash: do NOT call svc1.close() (which cancels queued futures), just close DB.
    # Also insert a legacy unrecoverable PENDING job with NULL request_json.
    store1.save_job(
        JobRecord(
            job_id="job-legacy-orphan",
            idempotency_key="orphan-key",
            job_kind=JobKind.SINGLE_RUN,
            status=JobStatus.PENDING,
            submitted_by_user_id=admin.user_id,
        )
    )
    svc1._dispatcher.set_limits(paused=True)
    store1.close()

    # Restart a brand-new gateway over the same store.
    store2 = SqliteArtifactStore(store_root)
    svc2 = GatewayService(store2, max_job_workers=2)
    try:
        # Persisted scheduler limits restored across restart.
        assert svc2.scheduler_status().max_job_workers == 4
        assert svc2.scheduler_status().paused is True
        # Legacy orphan PENDING job is immediately marked RESTART_INTERRUPTED (no zombie!).
        orphan = svc2.get_job("job-legacy-orphan")
        assert orphan.status is JobStatus.FAILED
        assert orphan.error_code == RESTART_INTERRUPTED
        # Unpause: recovered job executes to SUCCEEDED!
        svc2.control_scheduler(admin, SchedulerControlPatch(paused=False))
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            cur = svc2.get_job(sub.job_id)
            if cur.status in {JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED}:
                break
            time.sleep(0.05)
        assert svc2.get_job(sub.job_id).status is JobStatus.SUCCEEDED
    finally:
        svc2.close()
        store2.close()


def test_gateway_cancel_job_enforces_visibility_and_stops_pending_job(tmp_path: Path) -> None:
    store = SqliteArtifactStore(tmp_path / "store")
    admin = create_user(store._conn, "admin", "h", is_admin=True)
    alice = create_user(store._conn, "alice", "h", is_admin=False)
    bob = create_user(store._conn, "bob", "h", is_admin=False)
    svc = GatewayService(store, max_job_workers=1)
    try:
        svc.control_scheduler(admin, SchedulerControlPatch(paused=True))
        job = svc.submit_job(
            JobSubmitRequest(job_kind=JobKind.SINGLE_RUN, scenario=_tiny_scenario("cancel-me")),
            actor=alice,
        )
        with pytest.raises(ResourceNotFoundError):
            svc.cancel_job(bob, job.job_id)
        cancelled = svc.cancel_job(alice, job.job_id)
        assert cancelled.status is JobStatus.CANCELLED
        svc.control_scheduler(admin, SchedulerControlPatch(paused=False))
        time.sleep(0.1)
        assert svc.get_job(job.job_id).status is JobStatus.CANCELLED
    finally:
        svc.close()
        store.close()


def test_lena_adapter_reuses_injected_manifest_and_executor_hardware_tag() -> None:
    manifest = reference_capability_manifest()
    cfg = LenaBackendConfig.binary(Path("/nonexistent/wsim-lena-runner"))
    adapter = LenaContainerEngineAdapter(cfg, manifest=manifest)
    # Must return the injected manifest immediately without spawning any process.
    assert adapter.capability_manifest() == manifest

    executor = RunExecutor()
    hw_tag = executor._hardware_profile_tag()
    assert "sionna=" in hw_tag
    assert hw_tag != "cpu-generic"


def test_coverage_batch_on_device_mask_and_auto_scheduler_model() -> None:
    res = compute_coverage_batch(
        np.array([[0.0, 0.0], [100.0, 0.0]], dtype=np.float64),
        np.array([[0.0, 0.0, 10.0], [100.0, 0.0, 10.0]], dtype=np.float64),
        np.array([30.0, 30.0], dtype=np.float64),
        np.array([2.4e9, 2.4e9], dtype=np.float64),
    )
    assert res.best_server_index.tolist() == [0, 1]
    assert np.all(np.isfinite(res.sinr_db))

    sched = ExperimentScheduler(worker_model="auto")
    assert sched.worker_model == "auto"
