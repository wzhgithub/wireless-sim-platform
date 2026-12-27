"""``TrainedMcsPolicy``: a ``Control Policy Plugin`` that computes with a model trained beforehand.

This is the example of the second step of ADR-0016 (Q46 of the owner's interview): a small
network, trained offline by :mod:`plugins_examples.train_trained_mcs`, for one decision the
platform already makes by policy — which MCS a Radio Interface transmits with.

* **The model.** A network of ``5 -> 16 -> 5``: for every Radio Interface of a batch, the four
  observables ``sinr_db``, ``interference_dbm``, ``packet_error_ratio`` and ``queue_depth`` as the
  engine reported them, and whether the SINR was reported at all, give a score for each of the
  ``5`` MCS indices. The interface is told the index with the highest score.
* **The weights.** Stored by content digest under ``policy_weights/<sha256>.json`` and loaded by
  it: a file that changes is another digest, and a file that does not hash to its digest is
  refused. :data:`SHIPPED_WEIGHTS_SHA256` names the weights this version of the policy runs.
* **The device.** The policy says it computes with a model by offering ``bind_device``, and the
  platform hands it the device the host has (ADR-0016): CUDA where PyTorch reports it, the CPU
  elsewhere — with PyTorch where it is installed, with NumPy where it is not. Until it is handed
  one it computes with NumPy on the CPU. The weights go to the device once, each batch after them.
* **Quantised actions.** The features are rounded to a fixed grid, so that every device is handed
  the same numbers, and the action is an integer MCS index. The last bits of a matrix product may
  differ between a CPU and an accelerator; two scores that differ by no more than that could
  therefore pick another index, and a run that must repeat exactly across hosts replays its
  action log (ADR-0009).

Determinism: the policy reads no clock and no generator. It keeps no state between batches: its
decision is a function of the batch and of its weights alone.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import numpy as np

from plugins_examples.control_policies import DEPENDENCIES, MCS_KNOB, PLUGIN_VERSION
from wsim.contracts import (
    ArtifactIntegrityError,
    ControlAction,
    ControlExecutionMode,
    PluginKind,
    PluginManifest,
    ResourceNotFoundError,
    SchemaValidationError,
    SimViewSnapshot,
    StagePlacement,
    sha256_bytes,
    sha256_canonical,
)
from wsim.contracts.enums import ExecutionIsolation
from wsim.contracts.protocols import DeterministicRng, ReadOnlyBlackboard
from wsim.gpu_pool import ComputeDevice, stack_observations

__all__ = [
    "FEATURE_DECIMALS",
    "FEATURE_SCALE",
    "HIDDEN_UNITS",
    "MCS_CHOICES",
    "OBSERVABLES",
    "SHIPPED_WEIGHTS_SHA256",
    "TRAINED_MCS",
    "WEIGHTS_ASSET_ID",
    "WEIGHTS_DIR",
    "WEIGHTS_FORMAT",
    "TrainedMcsPolicy",
    "features_of",
    "load_weights",
    "trained_mcs_manifest",
    "weights_path",
]

#: ``plugin_id`` of the policy, for the manifest and the plugin registry.
TRAINED_MCS = "plugins_examples.trained_mcs"
#: What the policy reads of every Radio Interface, in the order the network takes them.
OBSERVABLES = ("sinr_db", "interference_dbm", "packet_error_ratio", "queue_depth")
#: The MCS indices the policy chooses among.
MCS_CHOICES = 5
#: Units of the network's hidden layer.
HIDDEN_UNITS = 16
#: Each feature is divided by its scale before it is given to the network: the four observables,
#: then whether the SINR was reported.
FEATURE_SCALE = (30.0, 100.0, 1.0, 10.0, 1.0)
#: Decimals a feature is rounded to after scaling: the grid every device is handed.
FEATURE_DECIMALS = 4

#: The form of a file of weights: what :func:`load_weights` reads.
WEIGHTS_FORMAT = "wsim.policy_weights/1"
#: The id of the weights asset: one id, one version per digest.
WEIGHTS_ASSET_ID = "plugins_examples.trained_mcs_weights"
#: Where the weights the platform ships are kept, each under its digest.
WEIGHTS_DIR = Path(__file__).resolve().parent / "policy_weights"
#: The content digest of the weights this version of the policy runs.
SHIPPED_WEIGHTS_SHA256 = "a53b4294f98aae99b18116d8f7cceaed08d2fca9847044676fb41539f6e94217"


def features_of(observations: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """``(targets, 5)``: what the network is given for a batch, on a fixed grid.

    ``observations`` and ``mask`` are as :func:`wsim.gpu_pool.stack_observations` builds them for
    :data:`OBSERVABLES`. A feature is the observable divided by its scale, or ``0`` where the
    interface did not report it; the fifth says whether the SINR was reported, so that an
    interface that has adjudicated no reception is told apart from one at exactly 0 dB.
    """
    scaled = np.concatenate([observations * mask, mask[:, 0:1]], axis=1)
    scaled = scaled / np.asarray(FEATURE_SCALE)
    return np.asarray(np.round(scaled, FEATURE_DECIMALS))


def weights_path(sha256: str, directory: Path | None = None) -> Path:
    """Where the weights of digest ``sha256`` are: ``<directory>/<sha256>.json``."""
    return (WEIGHTS_DIR if directory is None else Path(directory)) / f"{sha256}.json"


def load_weights(sha256: str, directory: Path | None = None) -> dict[str, Any]:
    """The weights stored under ``sha256``, read and checked against that digest.

    @raises ResourceNotFoundError: when no file of that digest is kept in ``directory``.
    @raises ArtifactIntegrityError: when the file kept under that digest does not hash to it.
    """
    path = weights_path(sha256, directory)
    if not path.is_file():
        raise ResourceNotFoundError(
            f"no weights of digest {sha256} are kept under"
            f" {(WEIGHTS_DIR if directory is None else directory)}",
            details={"reason": "weights_not_found", "model_sha256": sha256},
        )
    data = path.read_bytes()
    found = sha256_bytes(data)
    if found != sha256:
        raise ArtifactIntegrityError(
            f"the weights kept as {path.name} hash to {found}: they were changed after they were"
            " written, or placed under a digest that is not theirs",
            details={
                "reason": "weights_digest_mismatch",
                "model_sha256": sha256,
                "found_sha256": found,
            },
        )
    document = json.loads(data)
    if not isinstance(document, dict) or document.get("format") != WEIGHTS_FORMAT:
        raise SchemaValidationError(
            f"the weights kept as {path.name} are not in the {WEIGHTS_FORMAT} form",
            details={"reason": "unknown_weights_format", "model_sha256": sha256},
        )
    return document


def _parameters_of(document: dict[str, Any]) -> dict[str, np.ndarray]:
    """The weights of a document as float64 arrays, checked against the network's shape."""
    sizes = {
        "w0": (len(OBSERVABLES) + 1, HIDDEN_UNITS),
        "b0": (HIDDEN_UNITS,),
        "w1": (HIDDEN_UNITS, MCS_CHOICES),
        "b1": (MCS_CHOICES,),
    }
    given = document.get("parameters")
    parameters: dict[str, np.ndarray] = {}
    for name, shape in sizes.items():
        try:
            array = np.asarray(given[name], dtype=np.float64)  # type: ignore[index]
        except (KeyError, TypeError, ValueError) as error:
            raise SchemaValidationError(
                f"the weights declare no usable '{name}': {error}",
                details={"reason": "weights_shape_mismatch", "parameter": name},
            ) from error
        if array.shape != shape or not np.isfinite(array).all():
            raise SchemaValidationError(
                f"the weights declare '{name}' with shape {array.shape}, not {shape}, or hold a"
                " value that is not a finite number",
                details={"reason": "weights_shape_mismatch", "parameter": name},
            )
        parameters[name] = array
    return parameters


def _scores_with_numpy(parameters: dict[str, np.ndarray], features: np.ndarray) -> np.ndarray:
    """``(targets, MCS_CHOICES)``: one pass of the network over the whole batch, with NumPy."""
    hidden = np.tanh(features @ parameters["w0"] + parameters["b0"])
    return np.asarray(hidden @ parameters["w1"] + parameters["b1"])


class TrainedMcsPolicy:
    """``spectrum_control``: tells every Radio Interface of its batch which MCS to transmit with.

    The network's scores for the MCS indices are computed for the whole batch at once, on the
    device the platform handed the policy. An interface whose view reports no SINR — nothing was
    adjudicated at it yet — is left alone. The policy keeps no state: it is ``centralized``, and
    the state the platform holds for it stays empty.
    """

    model_sha256: str
    """The content digest of the weights this policy computes with; the manifest records it."""

    def __init__(
        self, weights_sha256: str | None = None, *, weights_dir: Path | None = None
    ) -> None:
        """The policy on the weights of digest ``weights_sha256`` — the shipped ones when not given.

        ``weights_dir`` is where to find them, for weights of the host's own; the platform looks
        in :data:`WEIGHTS_DIR`. A host that wants other weights registers a factory that names
        them, as any other policy implementation.
        """
        self.model_sha256 = SHIPPED_WEIGHTS_SHA256 if weights_sha256 is None else weights_sha256
        self._parameters = _parameters_of(load_weights(self.model_sha256, weights_dir))
        self._device = ComputeDevice(backend="numpy", device="cpu")
        self._torch: Any = None
        self._on_device: dict[str, Any] = {}

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(weights={self.model_sha256[:12]}, on={self._device.device},"
            f" with={self.computes_with})"
        )

    @property
    def device(self) -> ComputeDevice:
        """The device the platform handed the policy: the CPU until it hands one."""
        return self._device

    @property
    def computes_with(self) -> str:
        """``"torch"`` when the batch is computed with PyTorch on the device, else ``"numpy"``."""
        return "torch" if self._torch is not None else "numpy"

    def bind_device(self, device: ComputeDevice) -> None:
        """Take the device the host has: the weights go there once, with PyTorch when it has a
        torch device (``device.torch_device()``); without one, the batch is computed with NumPy
        on the CPU. A device the policy already has is not taken twice.
        """
        if device == self._device:
            return
        self._device = device
        torch_device = device.torch_device()
        if torch_device is None:
            self._torch, self._on_device = None, {}
            return
        torch = importlib.import_module("torch")
        self._torch = torch
        self._on_device = {
            name: torch.as_tensor(array, dtype=torch.float64, device=torch_device)
            for name, array in self._parameters.items()
        }

    def scores(self, features: np.ndarray) -> np.ndarray:
        """The network's scores, ``(targets, MCS_CHOICES)``, for features on the grid of
        :func:`features_of` — the whole batch in one pass, on the device the policy holds."""
        if self._torch is None:
            return _scores_with_numpy(self._parameters, features)
        torch = self._torch
        weights = self._on_device
        with torch.no_grad():
            inputs = torch.as_tensor(features, dtype=torch.float64, device=weights["b1"].device)
            hidden = torch.tanh(inputs @ weights["w0"] + weights["b0"])
            scores = (hidden @ weights["w1"] + weights["b1"]).cpu().numpy()
            return np.asarray(scores)

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        del blackboard_in, sim_time_s, target_states, target_rngs, params
        interfaces = {key: view for key, view in target_views.items() if key.startswith("iface:")}
        if not interfaces:
            return {}, {}, {}
        observations, mask = stack_observations(interfaces, OBSERVABLES)
        scores = self.scores(features_of(observations, mask))
        actions: dict[str, ControlAction] = {}
        for row, (target_id, _) in enumerate(sorted(interfaces.items())):
            if not mask[row, 0]:
                continue  # nothing was adjudicated at this interface yet: there is nothing to go on
            mcs = int(np.argmax(scores[row]))
            sinr_db = round(float(observations[row, 0]), 3)
            actions[target_id] = ControlAction(
                target_id=target_id,
                knob_writes={MCS_KNOB: mcs},
                reason=f"mcs={mcs} sinr_db={sinr_db} model={self.model_sha256[:12]}"
                f" on={self._device.device}",
            )
        return actions, {}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        """A missed decision keeps every interface on the MCS it has: change nothing."""
        del sim_time_s, target_ids, reason
        return {}


def trained_mcs_manifest(
    *, isolation: ExecutionIsolation = ExecutionIsolation.SHARED_GPU_POOL
) -> PluginManifest:
    """The manifest of the trained MCS policy; ``shared_gpu_pool`` by default.

    Its first batch on a device pays for moving the weights there, so it is given a longer
    budget than a decision needs once they are in place.
    """
    return PluginManifest(
        plugin_id=TRAINED_MCS,
        version=PLUGIN_VERSION,
        kind=PluginKind.CONTROL_POLICY,
        entrypoint="plugins_examples.trained_mcs_policy:TrainedMcsPolicy",
        dependencies_lock_hash=sha256_canonical(DEPENDENCIES),
        config_schema={"type": "object", "additionalProperties": False},
        requires_observables=OBSERVABLES,
        requires_knobs=(MCS_KNOB,),
        isolation=isolation,
        execution_mode=ControlExecutionMode.CENTRALIZED,
        stage=StagePlacement(stage_name="spectrum_control"),
        writes_knobs=(MCS_KNOB,),
        requires_gpu=False,  # it computes on the CPU wherever the host has no device
        timeout_ms=5000,
    )
