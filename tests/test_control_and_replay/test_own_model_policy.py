"""The guide for the owner, ``docs/guide/接入自己的模型.md``, shows a policy of the owner's own.

The class here is the one the guide shows, with its weights written to a directory of the test.
It is run the way the guide says to run it: registered on a catalog of the host, through
``RunExecutor``, on a pool. If the interface the guide describes were to change, this would fail.
"""

from __future__ import annotations

import importlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from plugins_examples.control_policies import MCS_KNOB
from plugins_examples.train_trained_mcs import TrainedWeights, weights_document, write_weights
from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    ControlScope,
    PluginKind,
    PluginManifest,
    SimViewSnapshot,
    StagePlacement,
    sha256_bytes,
)
from wsim.contracts.enums import ExecutionIsolation
from wsim.contracts.protocols import DeterministicRng, ReadOnlyBlackboard
from wsim.gpu_pool import (
    ComputeDevice,
    SharedGpuInferencePool,
    model_compute_device,
    stack_observations,
)
from wsim.scheduler import RunExecutor, official_plugins

from .support import plain_link, read_control_log
from .test_bridge_in_process import periodic

MY_MCS = "my_models.my_mcs"
OBSERVABLES = ("sinr_db", "interference_dbm", "packet_error_ratio", "queue_depth")
MCS_CHOICES = 5
KEY = (MY_MCS, "1.0.0")


def my_mcs_manifest() -> PluginManifest:
    return PluginManifest(
        plugin_id=MY_MCS,
        version="1.0.0",
        kind=PluginKind.CONTROL_POLICY,
        entrypoint="tests.test_control_and_replay.test_own_model_policy:MyMcsPolicy",
        dependencies_lock_hash="lock-my-model",
        isolation=ExecutionIsolation.SHARED_GPU_POOL,
        execution_mode=ControlExecutionMode.CENTRALIZED,
        stage=StagePlacement(stage_name="spectrum_control"),
        requires_observables=OBSERVABLES,
        requires_knobs=(MCS_KNOB,),
        writes_knobs=(MCS_KNOB,),
        requires_gpu=False,
    )


class MyMcsPolicy:
    """The policy of the guide, as it is written there."""

    model_sha256: str | None = None  # set by the factory below, to the digest it was written under

    def __init__(self, weights_dir: Path, digest: str) -> None:
        self.model_sha256 = digest
        self._weights = _load_my_weights(digest, weights_dir)
        self._torch: Any = None
        self._on_device: dict[str, Any] = {}

    def bind_device(self, device: ComputeDevice) -> None:
        torch_device = device.torch_device()
        if torch_device is None:
            self._torch, self._on_device = None, {}
            return
        torch = importlib.import_module("torch")
        self._torch = torch
        self._on_device = {
            name: torch.as_tensor(array, dtype=torch.float64, device=torch_device)
            for name, array in self._weights.items()
        }

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        del blackboard_in, target_rngs, params, target_states
        interfaces = {key: view for key, view in target_views.items() if key.startswith("iface:")}
        if not interfaces:
            return {}, {}, {}
        observations, mask = stack_observations(interfaces, OBSERVABLES)
        scores = self._evaluate(observations * mask)
        actions: dict[str, ControlAction] = {}
        for row, target_id in enumerate(sorted(interfaces)):
            if not mask[row, 0]:
                continue
            mcs = int(np.argmax(scores[row]))
            actions[target_id] = ControlAction(
                target_id=target_id, knob_writes={MCS_KNOB: mcs}, reason=f"mcs={mcs}"
            )
        return actions, {}, {}

    def _evaluate(self, features: Any) -> Any:
        if self._torch is None:
            hidden = np.tanh(features @ self._weights["w0"] + self._weights["b0"])
            return hidden @ self._weights["w1"] + self._weights["b1"]
        torch = self._torch
        weights = self._on_device
        with torch.no_grad():
            inputs = torch.as_tensor(features, dtype=torch.float64, device=weights["b1"].device)
            hidden = torch.tanh(inputs @ weights["w0"] + weights["b0"])
            return (hidden @ weights["w1"] + weights["b1"]).cpu().numpy()

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}


def _load_my_weights(digest: str, directory: Path) -> dict[str, np.ndarray]:
    """The guide's rule, done by hand: find the file by its digest, and check the bytes."""
    data = (directory / f"{digest}.json").read_bytes()
    if sha256_bytes(data) != digest:
        raise ValueError("the weights do not hash to their digest")
    document = json.loads(data)
    return {
        name: np.asarray(values, dtype=np.float64)
        for name, values in document["parameters"].items()
    }


def drawn(seed: int) -> TrainedWeights:
    rng = np.random.default_rng(seed)
    shapes = {"w0": (5, 16), "b0": (16,), "w1": (16, MCS_CHOICES), "b1": (MCS_CHOICES,)}
    return TrainedWeights(
        parameters={name: rng.standard_normal(shape) / 4.0 for name, shape in shapes.items()},
        seed=seed,
        steps=0,
        batch_size=0,
        learning_rate=0.0,
        samples=0,
        observation_noise_db=0.0,
        framework="none",
    )


def test_a_model_of_the_owners_own_runs_through_the_executor_on_a_pool(
    store: Any, tmp_path: Path
) -> None:
    """As the guide says: the manifest and the class on the catalog, the class as the pool's
    factory and as the bridge's source, and ``RunExecutor`` with that catalog."""
    from plugins_examples.train_trained_mcs import weights_document

    _, digest = write_weights(weights_document(drawn(5)), tmp_path)

    def factory() -> MyMcsPolicy:
        return MyMcsPolicy(tmp_path, digest)

    base = official_plugins()
    executor = RunExecutor(
        plugins=replace(
            base,
            manifests={**base.manifests, KEY: my_mcs_manifest()},
            control_plugins={**base.control_plugins, KEY: factory},
            pool_policies={**base.pool_policies, KEY: factory},
        )
    )
    manifest = my_mcs_manifest()
    spec = (
        plain_link(duration_s=0.3, rate_pps=50.0)
        .with_control("mcs", manifest, scope=ControlScope(all_nodes=True), trigger=periodic(100.0))
        .build()
    )
    plan = executor.compile(spec, store)
    pool = SharedGpuInferencePool(max_slots=1, policies={KEY: factory})
    try:
        run = executor.execute_run(plan, store, gpu_pool=pool)
    finally:
        pool.close()

    entries = read_control_log(run.manifest, store)
    assert [entry.sim_time_s for entry in entries] == [0.0, 0.1, 0.2]
    assert all(
        set(action.knob_writes) == {MCS_KNOB} for entry in entries for action in entry.actions
    )
    handed = model_compute_device()
    record = run.manifest.model_policies[f"{MY_MCS}@1.0.0"]
    assert (record.device, record.backend, record.model_sha256) == (
        handed.device,
        handed.backend,
        digest,
    )


def test_the_weights_of_the_owners_own_are_refused_when_they_do_not_hash_to_their_digest(
    tmp_path: Path,
) -> None:
    path, digest = write_weights(weights_document(drawn(6)), tmp_path)
    path.write_bytes(path.read_bytes() + b" ")

    with pytest.raises(ValueError, match="hash to their digest"):
        MyMcsPolicy(tmp_path, digest)
