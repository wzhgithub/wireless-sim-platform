"""``TrainedMcsPolicy``: a policy whose decision comes from a network trained beforehand.

The example of ADR-0016's second step (Q46 of the owner's interview): a small network for one
decision the platform makes by policy — which MCS a Radio Interface transmits with — trained
offline by ``plugins_examples.train_trained_mcs`` from a seed, its weights stored by content digest,
and run in batch on the device the host has. The same weights give the same actions on two runs,
with PyTorch and with NumPy, and a file of weights that changes is another digest.

Only the tests that train, or that compute with a real PyTorch, are left out where the extra is
not installed; the policy itself runs on the CPU with NumPy there, and so do its tests.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from plugins_examples import official_manifests
from plugins_examples.control_policies import MCS_KNOB
from plugins_examples.train_trained_mcs import (
    TrainedWeights,
    held_out_metrics,
    label_for,
    weights_document,
    write_weights,
)
from plugins_examples.trained_mcs_policy import (
    MCS_CHOICES,
    OBSERVABLES,
    SHIPPED_WEIGHTS_SHA256,
    TRAINED_MCS,
    WEIGHTS_ASSET_ID,
    TrainedMcsPolicy,
    features_of,
    load_weights,
    trained_mcs_manifest,
    weights_path,
)
from wsim.contracts import (
    ArtifactIntegrityError,
    ControlScope,
    ExecutionIsolation,
    PluginKind,
    ResourceNotFoundError,
    SimViewSnapshot,
)
from wsim.contracts.models import PolicyModelRecord
from wsim.gpu_pool import ComputeDevice, SharedGpuInferencePool, model_compute_device
from wsim.runtime import TickBatchedControlBridge, run_simulation

from .support import compile_plan, plain_link, read_control_log, registry, store_plan
from .test_bridge_in_process import periodic
from .torch_standin import devices_of, standin_torch

KEY = (TRAINED_MCS, "1.0.0")
HIDDEN_UNITS = 16


def views(*sinrs: float | None) -> dict[str, SimViewSnapshot]:
    """One Radio Interface per SINR given; ``None`` for one that has adjudicated no reception."""
    return {
        f"iface:n{index:02d}:rf0": SimViewSnapshot(
            sim_time_s=0.1,
            target_id=f"iface:n{index:02d}:rf0",
            node_metrics={} if sinr is None else {"sinr_db": sinr, "queue_depth": 3.0},
        )
        for index, sinr in enumerate(sinrs)
    }


def nothing(*args: Any, **kwargs: Any) -> Any:
    """A blackboard the policy never reads."""
    return None


def decided(policy: TrainedMcsPolicy, batch: dict[str, SimViewSnapshot]) -> dict[str, int]:
    found, _, _ = policy.on_tick_batch(0.1, batch, {}, nothing(), {}, {})
    return {target: action.knob_writes[MCS_KNOB] for target, action in found.items()}


def drawn(seed: int) -> TrainedWeights:
    """Weights of the policy's shape drawn from a seeded generator, as documents in tests need."""
    rng = np.random.default_rng(seed)
    sizes = {
        "w0": (len(OBSERVABLES) + 1, HIDDEN_UNITS),
        "b0": (HIDDEN_UNITS,),
        "w1": (HIDDEN_UNITS, MCS_CHOICES),
        "b1": (MCS_CHOICES,),
    }
    parameters = {name: rng.standard_normal(size) / 4.0 for name, size in sizes.items()}
    return TrainedWeights(
        parameters=parameters,
        seed=seed,
        steps=0,
        batch_size=0,
        learning_rate=0.0,
        samples=0,
        observation_noise_db=0.0,
        framework="none",
    )


# --------------------------------------------------------------------------
# The weights, by digest
# --------------------------------------------------------------------------


def test_the_shipped_weights_are_found_by_their_digest_and_hash_to_it(tmp_path: Path) -> None:
    shipped = weights_path(SHIPPED_WEIGHTS_SHA256)
    assert shipped.is_file() and shipped.name == f"{SHIPPED_WEIGHTS_SHA256}.json"

    document = load_weights(SHIPPED_WEIGHTS_SHA256)
    assert document["asset_id"] == WEIGHTS_ASSET_ID
    assert TrainedMcsPolicy().model_sha256 == SHIPPED_WEIGHTS_SHA256

    # Found in the directory they were written to as well, and nowhere else.
    (tmp_path / shipped.name).write_bytes(shipped.read_bytes())
    assert load_weights(SHIPPED_WEIGHTS_SHA256, tmp_path)["asset_id"] == WEIGHTS_ASSET_ID
    with pytest.raises(ResourceNotFoundError, match="no weights"):
        load_weights(SHIPPED_WEIGHTS_SHA256, tmp_path / "elsewhere")


def test_a_file_of_weights_that_changed_is_another_digest(tmp_path: Path) -> None:
    first = weights_document(drawn(1))
    second = weights_document(drawn(1))
    second["parameters"]["b1"][0] += 1e-9  # the smallest change of the weights
    path_first, digest_first = write_weights(first, tmp_path)
    path_second, digest_second = write_weights(second, tmp_path)

    assert path_first.name == f"{digest_first}.json"
    assert path_second.name == f"{digest_second}.json" and digest_second != digest_first
    assert load_weights(digest_first, tmp_path)["parameters"] == first["parameters"]
    assert load_weights(digest_second, tmp_path)["parameters"] == second["parameters"]
    # Writing the same document again changes nothing: an object is its content.
    assert write_weights(first, tmp_path) == (path_first, digest_first)
    with pytest.raises(ResourceNotFoundError):
        load_weights("0" * 64, tmp_path)


def test_weights_whose_bytes_do_not_hash_to_their_digest_are_refused(tmp_path: Path) -> None:
    path, digest = write_weights(weights_document(drawn(2)), tmp_path)
    changed = json.loads(path.read_text())
    changed["parameters"]["b1"][0] += 1.0
    path.write_text(json.dumps(changed), encoding="utf-8")

    with pytest.raises(ArtifactIntegrityError, match=digest):
        load_weights(digest, tmp_path)


def test_a_host_may_pin_other_weights_by_registering_a_factory_that_names_them(
    tmp_path: Path,
) -> None:
    _, digest = write_weights(weights_document(drawn(3)), tmp_path)

    pinned = TrainedMcsPolicy(digest, weights_dir=tmp_path)

    assert pinned.model_sha256 == digest
    with pytest.raises(ResourceNotFoundError):
        TrainedMcsPolicy("f" * 64, weights_dir=tmp_path)


# --------------------------------------------------------------------------
# The decision, on any host
# --------------------------------------------------------------------------


def test_the_policy_computes_the_same_actions_from_the_same_weights_on_every_run() -> None:
    batch = views(-5.0, 0.0, 4.0, 9.0, 14.0, 20.0, 30.0, None, 12.3)

    first = decided(TrainedMcsPolicy(), batch)

    assert first == decided(TrainedMcsPolicy(), batch)
    assert first == decided(TrainedMcsPolicy(SHIPPED_WEIGHTS_SHA256), batch)
    assert len(first) == 8  # the interface that adjudicated no reception is left alone
    assert "iface:n07:rf0" not in first
    assert all(isinstance(mcs, int) and 0 <= mcs < MCS_CHOICES for mcs in first.values())


def test_the_policy_chooses_a_higher_mcs_on_a_better_channel_and_writes_nothing_else() -> None:
    policy = TrainedMcsPolicy()
    found, states, writes = policy.on_tick_batch(0.1, views(-20.0, 40.0), {}, nothing(), {}, {})

    assert (
        found["iface:n01:rf0"].knob_writes[MCS_KNOB] > found["iface:n00:rf0"].knob_writes[MCS_KNOB]
    )
    assert {action.knob_writes[MCS_KNOB] for action in found.values()} == {0, MCS_CHOICES - 1}
    assert all(set(action.knob_writes) == {MCS_KNOB} for action in found.values())
    assert (states, writes) == ({}, {})
    assert policy.fallback_batch(0.1, ("iface:n00:rf0",), "x") == {}


def test_the_features_are_quantised_so_every_device_is_handed_the_same_numbers() -> None:
    values = np.array([[12.3456789, -97.5, 0.25, 3.0]])

    features = features_of(values, np.ones((1, 4)))

    assert features.tolist() == [[round(12.3456789 / 30.0, 4), -0.975, 0.25, 0.3, 1.0]]
    # An interface that reported no SINR is told apart from one that reported a SINR of zero.
    unreported = features_of(values, np.zeros((1, 4)))
    assert unreported.tolist() == [[0.0, 0.0, 0.0, 0.0, 0.0]]
    assert features_of(np.zeros((1, 4)), np.ones((1, 4))).tolist() == [[0.0, 0.0, 0.0, 0.0, 1.0]]


def test_the_labels_are_the_mcs_of_the_highest_expected_rate_under_the_engines_own_model() -> None:
    from wsim.engine_ref.adjudication import PhyConfig

    phy = PhyConfig()
    rates = [phy.rate_bps(mcs) * (1.0 - phy.default_per(mcs, 10.0)) for mcs in range(MCS_CHOICES)]

    assert label_for(10.0) == rates.index(max(rates))
    assert label_for(-30.0) == 0  # everything is lost: the most robust MCS loses least
    assert label_for(40.0) == MCS_CHOICES - 1  # nothing is lost: the fastest MCS


def test_the_shipped_weights_were_trained_and_not_drawn() -> None:
    """On states it never saw, the shipped network picks the MCS of the highest expected rate
    almost always, and loses almost none of the throughput an oracle knowing the channel had."""
    metrics = held_out_metrics(TrainedMcsPolicy().scores, seed=99)

    assert metrics["held_out_accuracy"] >= 0.9
    assert metrics["throughput_ratio"] >= 0.97
    assert metrics["states"] > 0


def test_a_manifest_declares_what_the_policy_reads_writes_and_needs() -> None:
    manifest = trained_mcs_manifest()

    assert (manifest.plugin_id, manifest.version, manifest.kind) == (
        TRAINED_MCS,
        "1.0.0",
        PluginKind.CONTROL_POLICY,
    )
    assert manifest.isolation is ExecutionIsolation.SHARED_GPU_POOL
    assert manifest.requires_gpu is False  # it computes on the CPU where there is no device
    assert manifest.writes_knobs == (MCS_KNOB,) and manifest.requires_knobs == (MCS_KNOB,)
    assert manifest.requires_observables == OBSERVABLES
    assert manifest.config_schema.get("additionalProperties") is False  # nothing to configure


def test_the_platforms_own_registry_offers_no_control_policy_it_cannot_run() -> None:
    """A manifest offered without the implementation that runs it lets a scenario compile and then
    finish with every decision answered by a fallback action: a run that looks done and was never
    controlled. The registry the command line, the scheduler and the gateway share therefore
    offers a control policy's manifest only together with its implementation — in
    ``control_plugins`` always, and in ``pool_policies`` too when the policy runs through the
    inference pool."""
    from wsim.scheduler import official_plugins

    catalog = official_plugins()
    offered = [
        manifest
        for manifest in catalog.manifests.values()
        if manifest.kind is PluginKind.CONTROL_POLICY
    ]
    unbuildable = sorted(
        f"{manifest.plugin_id}@{manifest.version}"
        for manifest in offered
        if (manifest.plugin_id, manifest.version) not in catalog.control_plugins
    )
    unpooled = sorted(
        f"{manifest.plugin_id}@{manifest.version}"
        for manifest in offered
        if manifest.isolation is ExecutionIsolation.SHARED_GPU_POOL
        and (manifest.plugin_id, manifest.version) not in catalog.pool_policies
    )

    assert (unbuildable, unpooled) == ([], [])
    assert offered, "the registry offers control policies: the check above is not an empty one"


def test_the_weights_document_says_what_it_was_trained_for() -> None:
    document = load_weights(SHIPPED_WEIGHTS_SHA256)

    assert document["observables"] == list(OBSERVABLES)
    assert document["layer_sizes"] == [len(OBSERVABLES) + 1, HIDDEN_UNITS, MCS_CHOICES]
    assert set(document["parameters"]) == {"w0", "b0", "w1", "b1"}
    assert {"seed", "steps", "held_out_accuracy", "throughput_ratio"} <= set(document["training"])


def test_a_run_under_the_trained_policy_writes_quantised_mcs_and_records_its_model(
    store: Any,
) -> None:
    manifest = trained_mcs_manifest()
    plan = store_plan(compile_plan(scenario_under(manifest, seed=42), registry(manifest)), store)
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: TrainedMcsPolicy})
    bridge = TickBatchedControlBridge(plan, registry(manifest), gpu_pool=pool)
    try:
        from wsim.engine_ref import ReferenceDiscreteEventAdapter

        run = run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=bridge)
    finally:
        pool.close()

    entries = read_control_log(run, store)
    assert [entry.sim_time_s for entry in entries] == [0.0, 0.1, 0.2]
    writes = [action.knob_writes for entry in entries for action in entry.actions]
    assert writes and all(set(write) == {MCS_KNOB} for write in writes)
    assert all(
        isinstance(write[MCS_KNOB], int) and 0 <= write[MCS_KNOB] < MCS_CHOICES for write in writes
    )
    assert run.metrics_summary.control_fallback_count == 0
    handed = model_compute_device()
    assert run.model_policies == {
        f"{TRAINED_MCS}@1.0.0": PolicyModelRecord(
            device=handed.device, backend=handed.backend, model_sha256=SHIPPED_WEIGHTS_SHA256
        )
    }


def scenario_under(manifest: Any, *, seed: int) -> Any:
    return (
        plain_link(duration_s=0.3, rate_pps=50.0)
        .with_control("mcs", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0))
        .build(base_seed=seed)
    )


def test_two_runs_under_the_trained_policy_take_the_same_decisions(store: Any) -> None:
    def run_once(seed: int) -> list[Any]:
        manifest = trained_mcs_manifest()
        plan = store_plan(
            compile_plan(scenario_under(manifest, seed=seed), registry(manifest)), store
        )
        pool = SharedGpuInferencePool(max_slots=1, policies={KEY: TrainedMcsPolicy})
        try:
            from wsim.engine_ref import ReferenceDiscreteEventAdapter

            run = run_simulation(
                plan,
                ReferenceDiscreteEventAdapter(),
                store,
                control_hook=TickBatchedControlBridge(plan, registry(manifest), gpu_pool=pool),
            )
        finally:
            pool.close()
        return [(entry.sim_time_s, entry.actions) for entry in read_control_log(run, store)]

    decisions = run_once(42)

    assert [time for time, _ in decisions] == [0.0, 0.1, 0.2]  # something was decided at all
    assert decisions == run_once(42)


def test_the_shipped_policy_is_registered_so_the_scheduler_runs_it_on_the_platforms_own_registry(
    store: Any,
) -> None:
    """The shipped policy reaches the command line, the scheduler and the gateway through the
    platform's own registry: its manifest is offered there, and its implementation is registered
    both as a control policy and as a factory for the inference pool. An experiment on that
    registry — nothing registered by the test — compiles the scenario, the scheduler builds its
    pool from the registry's ``pool_policies``, and every batch is served there: the run is
    controlled throughout, no decision answered by a fallback, and its manifest records the model
    and the device the batches were computed on."""
    from wsim.contracts import ExperimentSpec
    from wsim.scheduler import EXPERIMENT_SUCCEEDED, run_experiment

    report = run_experiment(
        ExperimentSpec(
            experiment_id="trained-mcs",
            scenario=scenario_under(trained_mcs_manifest(), seed=42),
            seed_list=(42,),
            gpu_worker_slots=1,
        ),
        store,
    )

    assert report.status == EXPERIMENT_SUCCEEDED
    assert report.gpu_pool_stats is not None
    assert report.gpu_pool_stats.total_batches_served == 3  # one per decision: 0.0 s, 0.1 s, 0.2 s
    (variant,) = report.variants
    assert variant.run_id is not None
    assert variant.metrics_summary is not None
    assert variant.metrics_summary.control_decisions_count == 3
    assert variant.metrics_summary.control_fallback_count == 0
    handed = model_compute_device()
    assert store.get_run_manifest(variant.run_id).model_policies == {
        f"{TRAINED_MCS}@1.0.0": PolicyModelRecord(
            device=handed.device, backend=handed.backend, model_sha256=SHIPPED_WEIGHTS_SHA256
        )
    }
    assert KEY in official_manifests()  # offered, because the implementation is registered too


def test_the_shipped_policy_runs_through_the_executor_on_a_pool_built_from_the_registry(
    store: Any,
) -> None:
    """A run compiled and executed by ``RunExecutor`` on the platform's own registry, served by a
    pool of the registry's factories — the pool a gateway hands a job, or a host of its own: the
    run is controlled throughout, every batch served by the pool, none answered by a fallback, and
    its manifest records the model and the device."""
    from wsim.scheduler import RunExecutor

    executor = RunExecutor()
    plan = executor.compile(scenario_under(trained_mcs_manifest(), seed=42), store)
    pool = SharedGpuInferencePool(max_slots=1, policies=dict(executor.plugins.pool_policies))
    try:
        run = executor.execute_run(plan, store, gpu_pool=pool)
    finally:
        pool.close()

    handed = model_compute_device()
    assert run.manifest.metrics_summary.control_decisions_count == 3
    assert run.manifest.metrics_summary.control_fallback_count == 0
    assert pool.stats().total_batches_served == 3  # one per decision: 0.0 s, 0.1 s, 0.2 s
    assert run.manifest.model_policies == {
        f"{TRAINED_MCS}@1.0.0": PolicyModelRecord(
            device=handed.device, backend=handed.backend, model_sha256=SHIPPED_WEIGHTS_SHA256
        )
    }


def test_a_host_without_the_extra_runs_the_platform_and_the_policy_on_the_cpu_with_numpy() -> None:
    """Where PyTorch is not installed the platform imports none, and the policy still decides."""
    program = """
import sys
sys.modules["torch"] = None
from wsim.contracts import SimViewSnapshot
from wsim.gpu_pool import detect_compute_device, model_compute_device
from wsim.scheduler import official_plugins
from plugins_examples import official_manifests
from plugins_examples.trained_mcs_policy import TrainedMcsPolicy

assert detect_compute_device().backend == "numpy"
handed = model_compute_device()
assert (handed.backend, handed.device, handed.torch_device()) == ("numpy", "cpu", None)
official_plugins(); official_manifests()
policy = TrainedMcsPolicy()
policy.bind_device(handed)
actions, _, _ = policy.on_tick_batch(
    0.0, {"iface:a:rf0": SimViewSnapshot(sim_time_s=0.0, target_id="iface:a:rf0",
                                         node_metrics={"sinr_db": 20.0})}, {}, None, {}, {})
assert "torch" not in {name for name, module in sys.modules.items() if module is not None}
print(actions["iface:a:rf0"].knob_writes["radio.mcs"], policy.computes_with)
"""
    done = subprocess.run(
        [sys.executable, "-c", program],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "WSIM_STORE_ROOT": tempfile.mkdtemp(prefix="wsim-d10-")},
    )

    assert done.returncode == 0, done.stderr
    mcs, backend = done.stdout.split()
    assert (backend, 0 <= int(mcs) < MCS_CHOICES) == ("numpy", True)


# --------------------------------------------------------------------------
# PyTorch: the device, and the training
# --------------------------------------------------------------------------


def test_the_batch_is_computed_on_the_cuda_device_the_policy_is_handed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through a stand-in for PyTorch that reports CUDA: this machine has no NVIDIA GPU."""
    calls: list[tuple[str, Any]] = []
    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=True, calls=calls))
    policy = TrainedMcsPolicy()
    assert policy.computes_with == "numpy"  # until the platform hands it a device
    policy.bind_device(model_compute_device())

    found, _, _ = policy.on_tick_batch(0.1, views(1.0, 2.0), {}, nothing(), {}, {})

    # Five tensors made on the device: the four of the weights when it took it, then the batch.
    assert devices_of(calls, "as_tensor") == ["torch.device('cuda:0')"] * 5
    assert policy.computes_with == "torch"
    assert {action.reason.rsplit(" on=", 1)[1] for action in found.values()} == {"cuda:0"}


def test_a_policy_that_is_handed_the_device_it_already_has_takes_it_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, Any]] = []
    monkeypatch.setitem(sys.modules, "torch", standin_torch(cuda=True, calls=calls))
    policy = TrainedMcsPolicy()
    policy.bind_device(model_compute_device())
    policy.bind_device(model_compute_device())

    assert len(devices_of(calls, "as_tensor")) == 4  # the weights went to the device once


def test_pytorch_and_numpy_give_the_same_actions_for_the_same_weights() -> None:
    pytest.importorskip("torch", reason="computing the batch with a real PyTorch needs it")
    batch = views(*[-15.0 + index * 0.37 for index in range(256)])

    with_torch = TrainedMcsPolicy()
    with_torch.bind_device(model_compute_device())  # PyTorch is installed here: its path
    with_numpy = TrainedMcsPolicy()
    with_numpy.bind_device(ComputeDevice(backend="numpy", device="cpu"))

    assert (with_torch.computes_with, with_numpy.computes_with) == ("torch", "numpy")
    assert decided(with_torch, batch) == decided(with_numpy, batch)


def test_the_trainer_gives_the_same_weights_from_one_seed_and_another_from_another() -> None:
    pytest.importorskip("torch", reason="training needs PyTorch")
    from plugins_examples.train_trained_mcs import train

    first = train(seed=7, steps=12)
    again = train(seed=7, steps=12)
    other = train(seed=8, steps=12)

    assert set(first.parameters) == {"w0", "b0", "w1", "b1"}
    assert all(array.dtype == np.float64 for array in first.parameters.values())
    for name, array in first.parameters.items():
        assert np.array_equal(array, again.parameters[name])
        assert not np.array_equal(array, other.parameters[name])
    assert weights_document(first)["parameters"] == weights_document(again)["parameters"]
    assert (first.steps, first.seed) == (12, 7)
    assert 0.0 <= first.metrics["held_out_accuracy"] <= 1.0
