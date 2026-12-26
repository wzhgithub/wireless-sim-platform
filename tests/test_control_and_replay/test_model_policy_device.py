"""A ``Control Policy Plugin`` that computes with a model is handed the device the host has.

The inference pool is where that happens (ADR-0016, the second step): a policy that says it
computes with a model — by offering ``bind_device`` — is given, on every slot the pool builds it
on, CUDA where PyTorch reports it and the CPU elsewhere, and its batch is computed there, within
the slots the pool allows. This machine has no NVIDIA GPU, so the path to one is proved through a
stand-in for PyTorch (``torch_standin.py``); the path taken without a device is the real one.
"""

from __future__ import annotations

import importlib
import sys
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
    RunManifest,
    SimViewSnapshot,
)
from wsim.contracts.errors import WsimError
from wsim.contracts.ipc import TickBatchRequest
from wsim.contracts.models import PolicyModelRecord
from wsim.contracts.protocols import DeterministicRng, ReadOnlyBlackboard
from wsim.gpu_pool import (
    ComputeDevice,
    SharedGpuInferencePool,
    cpu_compute_device,
    model_compute_device,
)
from wsim.runtime import TickBatchedControlBridge, run_simulation

from .support import compile_plan, control_manifest, plain_link, registry, store_plan
from .test_bridge_in_process import TX_POWER, periodic
from .torch_standin import STANDIN_GPU, devices_of, standin_torch

PLUGIN = "pool.model"
KEY = (PLUGIN, "1.0.0")
OTHER = "pool.model_other"
OTHER_KEY = (OTHER, "1.0.0")
DIGEST = "a" * 64


def place_on(device: ComputeDevice, values: Any) -> Any:
    """Put ``values`` on ``device`` the way a model policy does: through the framework it names."""
    torch = importlib.import_module("torch")
    return torch.as_tensor(values, device=device.torch_device())


@dataclass
class DevicePolicy:
    """A model policy that places its batch on the device it was handed, and says so in every
    action."""

    model_sha256 = DIGEST

    def __post_init__(self) -> None:
        self.bound: ComputeDevice | None = None

    def bind_device(self, device: ComputeDevice) -> None:
        # The weights go to the device once, and every batch after them: that is the whole of
        # what a model policy does with the device it is handed. Where PyTorch is not installed
        # there is no torch device to go to, and the policy computes with NumPy on the CPU.
        if device.torch_device() is not None:
            place_on(device, [[1.0]])
        self.bound = device

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        del blackboard_in, target_rngs, params
        assert self.bound is not None, "a model policy is handed its device before any batch"
        interfaces = [target for target in target_views if target.startswith("iface:")]
        score = float(len(interfaces))
        if self.bound.torch_device() is not None:
            score = float(place_on(self.bound, [[score]])[0, 0])
        actions = {
            target_id: ControlAction(
                target_id=target_id,
                knob_writes={TX_POWER: 10.0 + score},
                reason=f"computed on {self.bound.device} with {self.bound.backend}",
            )
            for target_id in interfaces
        }
        return actions, {}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}


class PlainPolicy:
    """A policy that does not compute with a model: it offers no ``bind_device``."""

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        return {}, {}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}


@dataclass
class Gauge:
    """How many batches are being computed at once, counted from inside the policies."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    inside: int = 0
    peak: int = 0
    served: dict[str, int] = field(default_factory=dict)


GAUGE = Gauge()


def reset_gauge() -> None:
    with GAUGE.lock:
        GAUGE.inside, GAUGE.peak = 0, 0
        GAUGE.served.clear()


class PausingDevicePolicy(DevicePolicy):
    """``DevicePolicy`` that pauses inside its batch, so that batches contend for the slots."""

    def __init__(self, plugin_id: str) -> None:
        super().__init__()
        self.plugin_id = plugin_id

    def on_tick_batch(self, *args: Any, **kwargs: Any) -> Any:
        with GAUGE.lock:
            GAUGE.inside += 1
            GAUGE.peak = max(GAUGE.peak, GAUGE.inside)
            GAUGE.served[self.plugin_id] = GAUGE.served.get(self.plugin_id, 0) + 1
        try:
            time.sleep(0.02)
            return DevicePolicy.on_tick_batch(self, *args, **kwargs)
        finally:
            with GAUGE.lock:
                GAUGE.inside -= 1


def pooled_manifest(plugin_id: str = PLUGIN) -> PluginManifest:
    return control_manifest(
        plugin_id,
        stage="spectrum_control",
        writes_knobs=(TX_POWER,),
        isolation=ExecutionIsolation.SHARED_GPU_POOL,
        execution_mode=ControlExecutionMode.PER_TARGET,
    )


def request(
    request_id: str = "batch-1",
    plugin_id: str = PLUGIN,
    targets: tuple[str, ...] = ("iface:a:rf0", "iface:b:rf0"),
) -> TickBatchRequest:
    return TickBatchRequest(
        request_id=request_id,
        run_id="run-probe",
        instance_id="model",
        plugin_id=plugin_id,
        plugin_version="1.0.0",
        stage_name="spectrum_control",
        execution_mode=ControlExecutionMode.PER_TARGET,
        sim_time_s=0.0,
        target_views={
            target: SimViewSnapshot(sim_time_s=0.0, target_id=target) for target in targets
        },
        target_rng_seeds={target: 11 for target in targets},
    )


@pytest.fixture
def torch_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """PyTorch absent by default, as on a host without the extra; a test puts a stand-in there.

    The list collects what the stand-in is asked to place on a device.
    """
    monkeypatch.setitem(sys.modules, "torch", None)
    return []


def test_the_pool_hands_a_model_policy_the_cuda_device_torch_reports(
    monkeypatch: pytest.MonkeyPatch, torch_calls: list[tuple[str, Any]]
) -> None:
    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=True, calls=torch_calls))
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: DevicePolicy})
    try:
        response = pool.submit_batch(request())
    finally:
        pool.close()

    placed = devices_of(torch_calls, "as_tensor")
    assert placed == ["torch.device('cuda:0')"] * 2  # the weights, then the batch
    assert [action.reason for action in response.actions_by_target.values()] == [
        "computed on cuda:0 with torch-cuda"
    ] * 2
    binding = pool.model_policies()[KEY]
    assert (binding.device.device, binding.device.backend, binding.device.gpu_model) == (
        "cuda:0",
        "torch-cuda",
        STANDIN_GPU,
    )
    assert binding.model_sha256 == DIGEST


def test_where_torch_reports_no_device_the_same_policy_computes_on_the_cpu(
    monkeypatch: pytest.MonkeyPatch, torch_calls: list[tuple[str, Any]]
) -> None:
    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=False, calls=torch_calls))
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: DevicePolicy})
    try:
        response = pool.submit_batch(request())
    finally:
        pool.close()

    assert devices_of(torch_calls, "as_tensor") == ["torch.device('cpu')"] * 2
    assert {action.reason for action in response.actions_by_target.values()} == {
        "computed on cpu with torch-cpu"
    }
    assert pool.model_policies()[KEY].device.device == "cpu"


def test_apples_mps_is_reported_for_provenance_but_not_handed_to_a_policy(
    monkeypatch: pytest.MonkeyPatch, torch_calls: list[tuple[str, Any]]
) -> None:
    """The owner's decision names CUDA and the CPU; the accelerator of this Mac is neither."""
    standin = standin_torch(cuda=False, calls=torch_calls)
    standin.backends.mps.is_available = lambda: True
    monkeypatch.setitem(sys.modules, "torch", standin)
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: DevicePolicy})
    try:
        pool.submit_batch(request())
    finally:
        pool.close()

    assert pool.device.backend == "torch-mps"  # what the host offers, as it was always reported
    assert pool.model_policies()[KEY].device.device == "cpu"  # what the policy was handed
    assert devices_of(torch_calls, "as_tensor") == ["torch.device('cpu')"] * 2


def test_without_pytorch_a_model_policy_is_handed_the_cpu_and_no_torch_device(
    torch_calls: list[tuple[str, Any]],
) -> None:
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: DevicePolicy})
    try:
        response = pool.submit_batch(request())
    finally:
        pool.close()

    assert torch_calls == []  # nothing was placed anywhere: there is no framework to place it
    assert {action.reason for action in response.actions_by_target.values()} == {
        "computed on cpu with numpy"
    }
    assert pool.model_policies()[KEY].device.backend == "numpy"


def test_a_policy_that_does_not_compute_with_a_model_is_handed_nothing_and_recorded_as_none() -> (
    None
):
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: PlainPolicy})
    try:
        response = pool.submit_batch(request())
    finally:
        pool.close()

    assert response.actions_by_target == {}
    assert pool.model_policies() == {}


def test_a_model_policy_that_refuses_its_device_fails_the_batch_and_leaves_no_slot_held() -> None:
    class Refusing(DevicePolicy):
        def bind_device(self, device: ComputeDevice) -> None:
            raise RuntimeError("this model has no kernel for that device")

    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: Refusing})
    try:
        with pytest.raises(Exception, match="kernel for that device"):
            pool.submit_batch(request())
        stats = pool.stats()
        assert (stats.active_slots, stats.total_batches_served) == (0, 0)
        assert pool.model_policies() == {}
    finally:
        pool.close()


def test_a_policy_declaring_a_digest_that_is_not_a_sha256_is_refused_before_any_batch() -> None:
    class BadlyDeclared(DevicePolicy):
        model_sha256 = "the-latest-weights"

    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: BadlyDeclared})
    try:
        with pytest.raises(WsimError, match="not the SHA-256") as refused:
            pool.submit_batch(request())
        assert refused.value.error_code == "SCHEMA_VALIDATION_ERROR"
        assert pool.stats().total_batches_served == 0
        assert pool.model_policies() == {}
    finally:
        pool.close()


def test_reregistering_a_policy_forgets_what_the_old_one_was_bound_to() -> None:
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: DevicePolicy})
    try:
        pool.submit_batch(request())
        assert KEY in pool.model_policies()

        class Other(DevicePolicy):
            model_sha256 = "b" * 64

        pool.register_policy(*KEY, Other)
        assert KEY not in pool.model_policies()  # the binding of the previous registration
        pool.submit_batch(request("batch-2"))
        assert pool.model_policies()[KEY].model_sha256 == "b" * 64
    finally:
        pool.close()


def test_two_model_policies_sharing_the_pool_stay_within_the_slots(
    torch_calls: list[tuple[str, Any]],
) -> None:
    """The bound holds over both policies together, and whatever each computes stays its own."""
    reset_gauge()
    pool = SharedGpuInferencePool(
        max_slots=2,
        policies={
            KEY: lambda: PausingDevicePolicy(PLUGIN),
            OTHER_KEY: lambda: PausingDevicePolicy(OTHER),
        },
    )
    batches = [PLUGIN if index % 2 == 0 else OTHER for index in range(24)]
    results: dict[str, list[str]] = {}
    failures: list[BaseException] = []
    start = threading.Barrier(len(batches), timeout=60.0)

    def work(index: int, plugin_id: str) -> None:
        try:
            start.wait()  # every caller submits at the same instant
            response = pool.submit_batch(request(f"batch-{index}", plugin_id))
            reasons = [action.reason for action in response.actions_by_target.values()]
            results[f"batch-{index}"] = reasons
        except BaseException as error:  # reported on the main thread
            failures.append(error)

    try:
        workers = [
            threading.Thread(target=work, args=(index, plugin_id))
            for index, plugin_id in enumerate(batches)
        ]
        for thread in workers:
            thread.start()
        for thread in workers:
            thread.join(timeout=120.0)
        assert not any(thread.is_alive() for thread in workers)
        assert failures == []

        stats = pool.stats()
        assert stats.active_slots == 0  # nothing is left held
        assert stats.peak_concurrent_slots <= 2  # never more than the bound ...
        assert GAUGE.peak <= 2  # ... as counted from inside the policies either
        assert stats.total_batches_served == len(batches)
        assert GAUGE.served == {PLUGIN: 12, OTHER: 12}  # both were served, neither starved
        assert set(pool.model_policies()) == {KEY, OTHER_KEY}
        # Every batch was answered on the one device of the pool, by the policy that was asked for.
        for index in range(len(batches)):
            assert results[f"batch-{index}"] == ["computed on cpu with numpy"] * 2
    finally:
        pool.close()


# --------------------------------------------------------------------------
# The device reaches the manifest of the run
# --------------------------------------------------------------------------


def model_plan(
    store: Any, *, plugin_id: str = PLUGIN, seed: int = 42
) -> tuple[Any, dict[tuple[str, str], PluginManifest]]:
    """The plan of a short link under one model policy, and the registry it was compiled with."""
    manifest = pooled_manifest(plugin_id)
    builder = plain_link(duration_s=0.3, rate_pps=20.0).with_control(
        "model", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = compile_plan(builder.build(base_seed=seed), registry(manifest))
    return store_plan(plan, store), registry(manifest)


def uncontrolled_plan(store: Any) -> Any:
    return store_plan(compile_plan(plain_link(duration_s=0.1).build(), {}), store)


def test_the_manifest_of_a_run_records_the_device_its_model_policy_computed_on(
    store: Any, torch_calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=True, calls=torch_calls))
    plan, manifests = model_plan(store)
    pool = SharedGpuInferencePool(max_slots=2, policies={KEY: DevicePolicy})
    bridge = TickBatchedControlBridge(plan, manifests, gpu_pool=pool)
    try:
        from wsim.engine_ref import ReferenceDiscreteEventAdapter

        manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)
    finally:
        pool.close()

    assert manifest.model_policies == {
        f"{PLUGIN}@1.0.0": PolicyModelRecord(
            device="cuda:0", backend="torch-cuda", model_sha256=DIGEST
        )
    }
    assert store.get_run_manifest(manifest.run_id).model_policies == manifest.model_policies


def test_an_in_process_model_policy_is_handed_the_device_too(store: Any) -> None:
    from wsim.engine_ref import ReferenceDiscreteEventAdapter

    in_process = pooled_manifest().model_copy(update={"isolation": ExecutionIsolation.IN_PROCESS})
    builder = plain_link(duration_s=0.3, rate_pps=20.0).with_control(
        "model", in_process, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(in_process)), store)
    bridge = TickBatchedControlBridge(plan, registry(in_process), plugins={KEY: DevicePolicy})
    manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)

    record = manifest.model_policies[f"{PLUGIN}@1.0.0"]
    handed = model_compute_device()
    assert (record.device, record.backend) == (handed.device, handed.backend)
    assert record.model_sha256 == DIGEST
    assert manifest.metrics_summary.control_fallback_count == 0


# --------------------------------------------------------------------------
# The copy the bridge keeps for the fallbacks
# --------------------------------------------------------------------------


def builds(built: list[Any], policy: Any) -> Any:
    """A factory for the bridge that notes every policy object it builds, for the test to ask what
    each was handed."""

    def build() -> Any:
        built.append(policy())
        return built[-1]

    return build


def handed_to(policy: DevicePolicy) -> tuple[str, str]:
    """The backend and the name of the device the platform handed ``policy``."""
    assert policy.bound is not None, "a model policy is handed its device before any batch"
    return (policy.bound.backend, policy.bound.device)


def test_the_cpu_of_a_host_is_its_device_with_the_device_left_out() -> None:
    """What a copy of a policy that never computes a batch is handed: the same framework as the
    host's device, on the CPU, named as no accelerator."""
    cuda = ComputeDevice(
        backend="torch-cuda",
        device="cuda:0",
        gpu_model=STANDIN_GPU,
        torch_version="0.0-standin",
        cuda_version="99.0",
        numpy_version="2.0",
    )

    cpu = cpu_compute_device(cuda)

    assert (cpu.backend, cpu.device, cpu.gpu_model, cpu.cuda_version) == (
        "torch-cpu",
        "cpu",
        None,
        None,
    )
    assert cpu.torch_version == "0.0-standin"  # the framework is there; the device is not
    without_torch = ComputeDevice(backend="numpy", device="cpu", numpy_version="2.0")
    assert cpu_compute_device(without_torch) == without_torch
    assert cpu_compute_device(cuda) != cuda


def test_the_copy_kept_for_the_fallbacks_of_a_pooled_policy_is_handed_the_cpu(
    store: Any, torch_calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pooled policy's batches are computed by the pool's own instance, inside its slots. The
    copy the bridge builds from ``control_plugins`` only answers its fallbacks, so no weights of it
    are to go to the device — where they would sit outside the slots for the life of the run
    (ADR-0009). It is handed the CPU instead; the record of the run still names the device the
    batches were computed on."""
    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=True, calls=torch_calls))
    from wsim.engine_ref import ReferenceDiscreteEventAdapter

    plan, manifests = model_plan(store)
    built: list[DevicePolicy] = []
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: DevicePolicy})
    bridge = TickBatchedControlBridge(
        plan, manifests, plugins={KEY: builds(built, DevicePolicy)}, gpu_pool=pool
    )
    try:
        # Nothing was served yet: the one copy built is the one kept for the fallbacks.
        assert len(built) == 1
        assert handed_to(built[0]) == ("torch-cpu", "cpu")
        assert devices_of(torch_calls, "as_tensor") == ["torch.device('cpu')"]  # its weights

        manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)
    finally:
        pool.close()

    # The pool's instance took the device for its weights and for every batch; nothing else did.
    assert set(devices_of(torch_calls, "as_tensor")[1:]) == {"torch.device('cuda:0')"}
    assert manifest.model_policies == {
        f"{PLUGIN}@1.0.0": PolicyModelRecord(
            device="cuda:0", backend="torch-cuda", model_sha256=DIGEST
        )
    }
    assert manifest.metrics_summary.control_fallback_count == 0


def test_an_in_process_model_policy_is_handed_the_device_because_it_computes_the_batches(
    store: Any, torch_calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """In ``in_process`` isolation the copy the bridge builds is the policy that computes, and it
    takes the device the host has: the weights, then every batch."""
    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=True, calls=torch_calls))
    from wsim.engine_ref import ReferenceDiscreteEventAdapter

    in_process = pooled_manifest().model_copy(update={"isolation": ExecutionIsolation.IN_PROCESS})
    builder = plain_link(duration_s=0.3, rate_pps=20.0).with_control(
        "model", in_process, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(in_process)), store)
    built: list[DevicePolicy] = []
    bridge = TickBatchedControlBridge(
        plan, registry(in_process), plugins={KEY: builds(built, DevicePolicy)}
    )

    manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)

    assert handed_to(built[0]) == ("torch-cuda", "cuda:0")
    assert set(devices_of(torch_calls, "as_tensor")) == {"torch.device('cuda:0')"}
    assert manifest.model_policies[f"{PLUGIN}@1.0.0"].device == "cuda:0"
    assert manifest.metrics_summary.control_fallback_count == 0


def test_the_copy_kept_for_the_fallbacks_of_an_isolated_policy_is_handed_the_cpu_too(
    store: Any, torch_calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """In ``subprocess_ipc`` isolation the worker process computes the batches on the device it is
    handed there. The copy the bridge keeps for the fallbacks is handed the CPU, as for a pooled
    policy — here on a host whose device the stand-in reports, in the bridge's process only."""
    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=True, calls=torch_calls))
    from wsim.engine_ref import ReferenceDiscreteEventAdapter

    from .support import PLUGINS
    from .worker_plugins import WorkerModelPolicy

    manifest = pooled_manifest().model_copy(
        update={
            "isolation": ExecutionIsolation.SUBPROCESS_IPC,
            "entrypoint": f"{PLUGINS}:WorkerModelPolicy",
        }
    )
    builder = plain_link(duration_s=0.2, rate_pps=20.0).with_control(
        "model", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    built: list[WorkerModelPolicy] = []
    bridge = TickBatchedControlBridge(
        plan, registry(manifest), plugins={KEY: builds(built, WorkerModelPolicy)}
    )

    run = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)

    assert len(built) == 1 and built[0].handed == "torch-cpu:cpu:torch.device('cpu')"
    assert run.metrics_summary.control_fallback_count == 0  # the worker answered every batch
    assert run.model_policies[f"{PLUGIN}@1.0.0"].model_sha256 == "c" * 64


def test_a_run_without_a_model_policy_records_none_and_an_older_manifest_still_reads(
    store: Any,
) -> None:
    from wsim.engine_ref import ReferenceDiscreteEventAdapter

    plan = uncontrolled_plan(store)
    manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)
    assert manifest.model_policies == {}

    # A manifest written before the field existed has none of it, and reads as a run without one.
    recorded = manifest.model_dump(mode="json")
    del recorded["model_policies"]
    assert RunManifest.model_validate(recorded).model_policies == {}


def test_the_manifest_refuses_a_record_that_is_not_a_device_statement() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        PolicyModelRecord(device="cuda:0", backend="torch-cuda", model_sha256="not-a-digest")
    with pytest.raises(ValidationError):
        PolicyModelRecord(device="", backend="torch-cuda")
    with pytest.raises(ValidationError):
        PolicyModelRecord.model_validate(
            {"device": "cuda:0", "backend": "torch-cuda", "runs_on": "elsewhere"}
        )


class WrappingHook:
    """A hook around the bridge that forwards what the runner calls and says nothing of its own,
    as the hook that applies a twin session's timed edits does."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def next_decision_time(self, after_s: float, duration_s: float) -> Any:
        return self._inner.next_decision_time(after_s, duration_s)

    def execute_decision_point(self, sim_time_s: float, engine: Any) -> Any:
        return self._inner.execute_decision_point(sim_time_s, engine)

    def replay_entries(self) -> Any:
        return self._inner.replay_entries()

    def close(self) -> None:
        self._inner.close()


def test_the_record_reaches_the_manifest_through_the_executor_even_under_another_hook(
    store: Any, torch_calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command line, the scheduler and the gateway all run through ``RunExecutor``, which may
    hand the runner a hook wrapped around the bridge: the record must survive the wrapping."""
    from dataclasses import replace

    from wsim.scheduler import RunExecutor, official_plugins

    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=True, calls=torch_calls))
    manifest = pooled_manifest()
    base = official_plugins()
    executor = RunExecutor(
        plugins=replace(
            base,
            manifests={**base.manifests, KEY: manifest},
            control_plugins={**base.control_plugins, KEY: DevicePolicy},
            pool_policies={**base.pool_policies, KEY: DevicePolicy},
        )
    )
    spec = (
        plain_link(duration_s=0.3, rate_pps=20.0)
        .with_control(
            "model", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
        )
        .build()
    )
    plan = executor.compile(spec, store)
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: DevicePolicy})
    try:
        run = executor.execute_run(
            plan, store, gpu_pool=pool, extra_hook=lambda hook: WrappingHook(hook)
        )
    finally:
        pool.close()

    assert run.manifest.model_policies == {
        f"{PLUGIN}@1.0.0": PolicyModelRecord(
            device="cuda:0", backend="torch-cuda", model_sha256=DIGEST
        )
    }
    assert run.manifest.metrics_summary.control_fallback_count == 0


def test_the_record_of_a_run_is_read_from_the_gateways_pool_that_computed_the_batch(
    store: Any, torch_calls: list[tuple[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway hands each job a pool of its own that wraps a ``SharedGpuInferencePool`` and
    serves its batches on the host's slots. The record of the run is read from that pool: it names
    the device the pool handed the instance that computed the batches — here a second card, which
    the bridge would not name for the host it sees — and the digest of the weights."""
    from wsim.gateway.compute import HostGpuSlots, HostMultiplexedPool

    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=True, calls=torch_calls))
    plan, manifests = model_plan(store)
    served_on = ComputeDevice(
        backend="torch-cuda",
        device="cuda:1",
        gpu_model=STANDIN_GPU,
        torch_version="0.0-standin",
        cuda_version="99.0",
        numpy_version="2.0",
    )
    slots = HostGpuSlots(total_slots=2, policies={KEY: DevicePolicy}, device=served_on)
    with slots.job_pool(1) as served:
        assert isinstance(served, HostMultiplexedPool)  # the gateway's own wrapper
        pool = served
        assert pool.model_policies() == {}  # the pool has built no instance yet

        # Built as the executor builds it: the policy's class for the fallbacks, the pool
        # for the batches.
        bridge = TickBatchedControlBridge(
            plan, manifests, plugins={KEY: DevicePolicy}, gpu_pool=pool
        )
        from wsim.engine_ref import ReferenceDiscreteEventAdapter

        manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)
        handed = pool.model_policies()[KEY]

    assert handed.device == served_on and handed.model_sha256 == DIGEST
    assert manifest.model_policies == {
        f"{PLUGIN}@1.0.0": PolicyModelRecord(
            device="cuda:1", backend="torch-cuda", model_sha256=DIGEST
        )
    }
    # The pool's instance and its batches went to the card the pool serves on, as the stand-in saw
    # them; the copy the bridge keeps for the fallbacks went to the CPU, before any of them.
    placed = devices_of(torch_calls, "as_tensor")
    assert placed[0] == "torch.device('cpu')"
    assert placed[1:] and set(placed[1:]) == {"torch.device('cuda:1')"}


def test_an_isolated_worker_hands_the_model_policy_the_device_of_the_host(store: Any) -> None:
    """In ``subprocess_ipc`` isolation the policy is built in a process of its own: that process
    hands it the device, and the bridge records it from the policy it builds for the fallbacks."""
    from wsim.engine_ref import ReferenceDiscreteEventAdapter

    from .support import PLUGINS, read_control_log
    from .worker_plugins import WorkerModelPolicy

    manifest = pooled_manifest().model_copy(
        update={
            "isolation": ExecutionIsolation.SUBPROCESS_IPC,
            "entrypoint": f"{PLUGINS}:WorkerModelPolicy",
        }
    )
    builder = plain_link(duration_s=0.2, rate_pps=20.0).with_control(
        "model", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0)
    )
    plan = store_plan(compile_plan(builder.build(), registry(manifest)), store)
    bridge = TickBatchedControlBridge(plan, registry(manifest), plugins={KEY: WorkerModelPolicy})
    manifest_run = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)

    handed = model_compute_device()
    reasons = {
        action.reason for entry in read_control_log(manifest_run, store) for action in entry.actions
    }
    assert reasons == {f"{handed.backend}:{handed.device}:{handed.torch_device()}"}
    assert manifest_run.model_policies[f"{PLUGIN}@1.0.0"].model_sha256 == "c" * 64
    assert manifest_run.metrics_summary.control_fallback_count == 0
