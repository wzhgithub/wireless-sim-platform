"""Train the weights of ``TrainedMcsPolicy`` beforehand, on the CPU, from a seed (ADR-0016).

The second step of ADR-0016 asks for a policy trained beforehand whose weights are stored by
content digest, so that a run repeats. This module trains the example: a network of ``5 -> 16 ->
5`` that says which MCS a Radio Interface should transmit with.

What it learns
--------------
The decision the platform already makes by policy, from the engine's own error model. For a true
SINR ``s`` the expected payload rate of MCS ``m`` is ``rate(m) · (1 − PER(m, s))``, with
``rate`` and ``PER`` the reference engine's built-in curve (``PhyConfig``); the label of ``s`` is
the ``m`` that maximises it (:func:`label_for`).

What the policy will see at run time is the SINR of the interface's *most recent* reception, not
that of the packet it is about to send: the two differ by the fading between them. The trainer
therefore draws a true SINR, shows the network that SINR perturbed by Gaussian noise of
``observation_noise_db``, and labels it with the best MCS for the true one. The network cannot be
right everywhere — near a threshold the noise hides which side the channel is on — so the held-out
figures it reports are the share of states on which it picks the label, and the throughput it
obtains as a share of what an oracle knowing the true SINR would obtain.

Determinism
-----------
Every random number comes from ``numpy.random.default_rng(seed)`` — the initial weights, the
states, the minibatches — and PyTorch computes on the CPU with one thread. The same seed on the
same host with the same PyTorch build gives the same weights, and so the same digest; another
seed gives others. The weights are written in a canonical JSON document whose digest is taken of
its bytes, so a file that changes is another digest.

Run ``python -m plugins_examples.train_trained_mcs`` to train with the shipped seed and write the
weights under ``plugins_examples/policy_weights/``; the printed digest is what
``TrainedMcsPolicy.SHIPPED_WEIGHTS_SHA256`` names.
"""

from __future__ import annotations

import argparse
import importlib
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from plugins_examples.trained_mcs_policy import (
    HIDDEN_UNITS,
    MCS_CHOICES,
    OBSERVABLES,
    SHIPPED_WEIGHTS_SHA256,
    TRAINED_MCS,
    WEIGHTS_ASSET_ID,
    WEIGHTS_DIR,
    WEIGHTS_FORMAT,
    features_of,
    weights_path,
)
from wsim.contracts import sha256_bytes
from wsim.contracts.models import canonical_json_bytes
from wsim.engine_ref.adjudication import PhyConfig

__all__ = [
    "OBSERVATION_NOISE_DB",
    "SHIPPED_SEED",
    "SINR_RANGE_DB",
    "TrainedWeights",
    "held_out_metrics",
    "label_for",
    "main",
    "states",
    "train",
    "weights_document",
    "write_weights",
]

#: The seed the weights shipped with the platform were trained from.
SHIPPED_SEED = 2026_1226
#: The true SINR of a state is drawn uniformly from this range, in dB.
SINR_RANGE_DB = (-15.0, 40.0)
#: Standard deviation of the noise between the SINR a policy observes and the true one, in dB.
OBSERVATION_NOISE_DB = 1.5
#: States of the set every held-out figure is measured on.
HELD_OUT_STATES = 8192

_PHY = PhyConfig()


@dataclass(frozen=True)
class TrainedWeights:
    """What one training leaves: the weights, and how they were trained and how they fare."""

    parameters: dict[str, np.ndarray]
    seed: int
    steps: int
    batch_size: int
    learning_rate: float
    samples: int
    observation_noise_db: float
    framework: str
    metrics: dict[str, float] = field(default_factory=dict)


def label_for(sinr_db: float) -> int:
    """The MCS of the highest expected payload rate at a true SINR, under the engine's model."""
    rates = [
        _PHY.rate_bps(mcs) * (1.0 - _PHY.default_per(mcs, sinr_db)) for mcs in range(MCS_CHOICES)
    ]
    return rates.index(max(rates))


def _expected_rates(true_sinr_db: np.ndarray) -> np.ndarray:
    """``(MCS_CHOICES, states)``: the payload rate each MCS is expected to deliver at each SINR."""
    rates = np.array([_PHY.rate_bps(mcs) for mcs in range(MCS_CHOICES)])
    sinrs = [float(sinr) for sinr in true_sinr_db]
    per = np.array([[_PHY.default_per(mcs, sinr) for sinr in sinrs] for mcs in range(MCS_CHOICES)])
    return np.asarray(rates[:, None] * (1.0 - per))


def labels_for(true_sinr_db: np.ndarray) -> np.ndarray:
    """:func:`label_for` for every true SINR of an array."""
    return np.argmax(_expected_rates(true_sinr_db), axis=0)


def states(
    rng: np.random.Generator, count: int, *, noise_db: float = OBSERVATION_NOISE_DB
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """``(features, labels, true_sinr_db)`` of ``count`` states drawn from ``rng``.

    Each state is what a Radio Interface's view would hold — the SINR of its most recent reception,
    an interference level it may not report, an error ratio and a queue depth — beside the true
    SINR the next packet will meet and the label that goes with it. The three other observables
    carry nothing about the label under the engine's built-in curve: they are there so that the
    network is trained on the whole of what it will be shown, and learns what to leave aside.
    """
    low, high = SINR_RANGE_DB
    true_sinr_db = np.asarray(rng.uniform(low, high, size=count))
    observed_db = true_sinr_db + rng.normal(0.0, noise_db, size=count)
    interference_dbm = np.asarray(rng.uniform(-110.0, -80.0, size=count))
    error_ratio = np.asarray(rng.uniform(0.0, 1.0, size=count))
    queue_depth = rng.integers(0, 40, size=count).astype(np.float64)
    observations = np.stack([observed_db, interference_dbm, error_ratio, queue_depth], axis=1)
    mask = np.ones_like(observations)
    mask[:, 1] = rng.random(count) < 0.8  # one interface in five reports no interference
    return features_of(observations, mask), labels_for(true_sinr_db), true_sinr_db


def held_out_metrics(
    scores: Callable[[np.ndarray], np.ndarray], *, seed: int, count: int = HELD_OUT_STATES
) -> dict[str, float]:
    """How a policy fares on states it was not trained on: the share on which it picks the label,
    and the throughput it obtains as a share of an oracle's that knows the true SINR.

    The states come from a stream of their own, split from ``seed`` as in :func:`train`.
    """
    features, labels, true_sinr_db = states(_held_out_rng(seed), count)
    chosen = np.argmax(scores(features), axis=1)
    expected = _expected_rates(true_sinr_db).T  # (states, MCS)
    obtained = expected[np.arange(count), chosen]
    oracle = expected[np.arange(count), labels]
    return {
        "states": float(count),
        "held_out_accuracy": float(np.mean(chosen == labels)),
        "throughput_ratio": float(obtained.sum() / oracle.sum()),
    }


def _held_out_rng(seed: int) -> np.random.Generator:
    """The stream of the held-out states: the second of the two ``seed`` is split into, the first
    being the one ``train`` draws from."""
    return np.random.default_rng(np.random.SeedSequence(seed).spawn(2)[1])


def train(
    *,
    seed: int,
    steps: int = 1500,
    batch_size: int = 256,
    learning_rate: float = 0.01,
    samples: int = 16384,
    observation_noise_db: float = OBSERVATION_NOISE_DB,
) -> TrainedWeights:
    """Train the network from ``seed`` with Adam on minibatches, on the CPU with one thread.

    PyTorch is imported here, and only here: a host without it runs the policy with NumPy and
    never comes this way. The weights come back as float64 arrays with the held-out figures of
    :func:`held_out_metrics`.
    """
    torch = importlib.import_module("torch")
    rng = np.random.default_rng(np.random.SeedSequence(seed).spawn(2)[0])
    features, labels, _ = states(rng, samples, noise_db=observation_noise_db)
    inputs = torch.as_tensor(features)
    targets = torch.as_tensor(labels)
    bound = 1.0 / math.sqrt(features.shape[1])
    names = ("w0", "b0", "w1", "b1")
    shapes = {
        "w0": (features.shape[1], HIDDEN_UNITS),
        "b0": (HIDDEN_UNITS,),
        "w1": (HIDDEN_UNITS, MCS_CHOICES),
        "b1": (MCS_CHOICES,),
    }
    weights = {
        name: torch.as_tensor(rng.uniform(-bound, bound, size=shapes[name])).requires_grad_(True)
        for name in names
    }
    optimizer = torch.optim.Adam(list(weights.values()), lr=learning_rate)
    threads = torch.get_num_threads()
    torch.set_num_threads(1)  # one thread: the same arithmetic on every run
    try:
        for _ in range(steps):
            rows = torch.as_tensor(rng.integers(0, samples, size=batch_size))
            logits = torch.tanh(inputs[rows] @ weights["w0"] + weights["b0"]) @ weights["w1"]
            logits = logits + weights["b1"]
            loss = torch.nn.functional.cross_entropy(logits, targets[rows])
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
    finally:
        torch.set_num_threads(threads)
    parameters = {name: weights[name].detach().numpy().astype(np.float64) for name in names}
    if not all(np.isfinite(array).all() for array in parameters.values()):
        raise RuntimeError("the training left a weight that is not a finite number")

    def scores(batch: np.ndarray) -> np.ndarray:
        hidden = np.tanh(batch @ parameters["w0"] + parameters["b0"])
        return np.asarray(hidden @ parameters["w1"] + parameters["b1"])

    return TrainedWeights(
        parameters=parameters,
        seed=seed,
        steps=steps,
        batch_size=batch_size,
        learning_rate=learning_rate,
        samples=samples,
        observation_noise_db=observation_noise_db,
        framework=f"torch {torch.__version__}",
        metrics=held_out_metrics(scores, seed=seed),
    )


def weights_document(weights: TrainedWeights) -> dict[str, Any]:
    """The weights as they are stored: a document whose canonical bytes are what the digest names.

    Besides the parameters it says what they were trained for — the policy, the observables, the
    network's shape, the seed and the rest of the recipe, the framework, and how the weights fare
    on held-out states — so that a digest stands for all of that.
    """
    recipe = asdict(weights)
    metrics = recipe.pop("metrics")
    parameters = recipe.pop("parameters")
    return {
        "format": WEIGHTS_FORMAT,
        "asset_id": WEIGHTS_ASSET_ID,
        "policy_id": TRAINED_MCS,
        "layer_sizes": [len(OBSERVABLES) + 1, HIDDEN_UNITS, MCS_CHOICES],
        "observables": list(OBSERVABLES),
        "parameters": {name: values.tolist() for name, values in parameters.items()},
        "training": {**recipe, **metrics},
    }


def write_weights(document: dict[str, Any], directory: Path | None = None) -> tuple[Path, str]:
    """Write ``document`` under its digest — ``<directory>/<sha256>.json`` — and name both.

    The digest is of the document's canonical bytes. A file of that digest that is already there
    is checked to hold the same bytes and left alone: nothing under a digest ever changes.
    """
    directory = WEIGHTS_DIR if directory is None else Path(directory)
    data = canonical_json_bytes(document)
    digest = sha256_bytes(data)
    path = weights_path(digest, directory)
    if path.is_file():
        if path.read_bytes() != data:
            raise RuntimeError(f"{path} is kept under its digest but holds other bytes")
    else:
        directory.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return path, digest


def main(argv: Sequence[str] | None = None) -> int:
    """The command line: train with the shipped seed and write the weights under their digest."""
    parser = argparse.ArgumentParser(
        prog="python -m plugins_examples.train_trained_mcs",
        description="Train the weights of the trained MCS policy beforehand, on the CPU.",
    )
    parser.add_argument("--seed", type=int, default=SHIPPED_SEED)
    parser.add_argument("--steps", type=int, default=1500)
    parser.add_argument("--batch-size", type=int, default=256)
    parser.add_argument("--learning-rate", type=float, default=0.01)
    parser.add_argument("--samples", type=int, default=16384)
    parser.add_argument("--out", type=Path, default=WEIGHTS_DIR)
    options = parser.parse_args(list(argv) if argv is not None else None)
    started = time.perf_counter()
    weights = train(
        seed=options.seed,
        steps=options.steps,
        batch_size=options.batch_size,
        learning_rate=options.learning_rate,
        samples=options.samples,
    )
    path, digest = write_weights(weights_document(weights), options.out)
    print(f"weights: {path}")
    print(f"digest:  {digest}")
    print(f"trained in {time.perf_counter() - started:.1f} s with {weights.framework}")
    for name, value in weights.metrics.items():
        print(f"{name}: {value:.4f}" if isinstance(value, float) else f"{name}: {value}")
    if digest == SHIPPED_WEIGHTS_SHA256:
        print("these are the weights the platform ships")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
