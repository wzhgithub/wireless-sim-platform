"""Deterministic batched inference primitives: one vectorised pass over every target of a batch.

A tick batch is already a matrix: one row per target, one column per observable. The primitives
here let a policy evaluate all rows in a single array operation — which is what makes a batch worth
sending to an accelerator — while staying a pure function of its inputs:

* :func:`stack_observations` builds ``(targets x observables)`` from the ``SimViewSnapshot`` views
  of a batch, with a mask for the observables a target did not report;
* :class:`DeterministicMlp` is a small fixed-weight network whose weights are derived, not
  trained: they come from a named ``SeededRng`` stream, so the same seed gives the same network on
  every host. It is the stand-in for a trained checkpoint in the reference policies;
* :func:`array_backend` hands out the array module to compute with: ``numpy`` everywhere, ``cupy``
  where it is installed. The same code runs on either.

Cross-host note: floating-point results of a matmul or ``tanh`` may differ in the last bits between
CPUs and accelerators. A policy whose *actions* must be identical everywhere therefore quantises
its output (an integer index, a value on a fixed grid) instead of publishing raw floats, and a
GPU-backed policy reaches Level 1 reproduction through ``ACTION_LOG_REPLAY`` (ADR-0009).

These primitives compute with NumPy or CuPy and ask for no device. A policy that computes with a
model on the device the host has says so through :mod:`wsim.gpu_pool.model_policy` and is handed
that device by the pool (ADR-0016); ``plugins_examples.trained_mcs_policy`` is the example.
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Mapping, Sequence
from types import ModuleType
from typing import Any

import numpy as np

from wsim.contracts import SchemaValidationError, SemanticValidationError, SimViewSnapshot
from wsim.store.rng import SeededRng

#: Array backends :func:`array_backend` accepts.
ARRAY_BACKENDS = ("numpy", "cupy")


def array_backend(name: str = "numpy") -> ModuleType:
    """The array module ``name`` (``numpy`` or ``cupy``), which share the API these kernels use.

    ``cupy`` is optional: asking for it where it is not installed is a validation error rather
    than a silent fallback to another numerics library, because that would change the result of
    whatever is computed with it.
    """
    if name == "numpy":
        return np
    if name == "cupy":
        try:
            return importlib.import_module("cupy")
        except ImportError as error:
            raise SemanticValidationError(
                "array backend 'cupy' is not installed on this host; install CuPy or compute"
                " with the 'numpy' backend",
                details={"reason": "array_backend_unavailable", "backend": name},
            ) from error
    raise SchemaValidationError(
        f"unknown array backend {name!r}; expected one of {', '.join(ARRAY_BACKENDS)}",
        details={"reason": "unknown_array_backend", "backend": name},
    )


def stack_observations(
    views: Mapping[str, SimViewSnapshot], observables: Sequence[str]
) -> tuple[Any, Any]:
    """``(values, mask)`` of a batch: one row per target in target-id order.

    ``values`` is ``(targets, observables)``; ``mask`` is ``1`` where the target reported that
    observable in ``node_metrics`` and ``0`` where it did not (``values`` is ``0`` there). An
    unreported metric is therefore distinguishable from a reported ``0.0``.
    """
    if not observables:
        raise SchemaValidationError(
            "stack_observations needs at least one observable",
            details={"reason": "no_observables"},
        )
    targets = sorted(views)
    values = np.zeros((len(targets), len(observables)), dtype=np.float64)
    mask = np.zeros((len(targets), len(observables)), dtype=np.float64)
    for row, target_id in enumerate(targets):
        metrics = views[target_id].node_metrics
        for column, name in enumerate(observables):
            reported = metrics.get(name)
            if reported is not None:
                values[row, column] = float(reported)
                mask[row, column] = 1.0
    return values, mask


class DeterministicMlp:
    """A fixed-weight multilayer perceptron evaluated in one vectorised pass.

    ``layer_sizes`` counts units per layer, inputs first: ``(3, 16, 4)`` maps 3 features to 4
    outputs through a hidden layer of 16 ``tanh`` units. Weights are drawn from the stream
    ``stream_key`` of ``base_seed`` and scaled to ``1/sqrt(fan-in)``; the output layer is linear.
    """

    def __init__(
        self,
        layer_sizes: Sequence[int],
        *,
        base_seed: int,
        stream_key: str,
        backend: str = "numpy",
    ) -> None:
        if len(layer_sizes) < 2 or any(size < 1 for size in layer_sizes):
            raise SchemaValidationError(
                "layer_sizes must name at least an input and an output size, each at least 1",
                details={"reason": "invalid_layer_sizes", "layer_sizes": list(layer_sizes)},
            )
        self._xp = array_backend(backend)
        self.layer_sizes = tuple(int(size) for size in layer_sizes)
        self._weights: list[Any] = []
        self._biases: list[Any] = []
        # consecutive layers: the second sequence is one shorter by design
        shapes = zip(layer_sizes, layer_sizes[1:], strict=False)
        for index, (fan_in, fan_out) in enumerate(shapes):
            rng = SeededRng(base_seed, f"{stream_key}/layer-{index}")
            bound = 1.0 / math.sqrt(fan_in)
            weights = np.asarray(
                [[rng.uniform(-bound, bound) for _ in range(fan_out)] for _ in range(fan_in)],
                dtype=np.float64,
            )
            self._weights.append(self._xp.asarray(weights))
            self._biases.append(self._xp.zeros(fan_out))

    @property
    def backend(self) -> str:
        """Name of the array module this network computes with."""
        return "cupy" if self._xp is not np else "numpy"

    @property
    def parameter_count(self) -> int:
        """Number of weights in the network (biases are zero and not counted)."""
        pairs = zip(self.layer_sizes, self.layer_sizes[1:], strict=False)
        return sum(fan_in * fan_out for fan_in, fan_out in pairs)

    def __call__(self, inputs: Any) -> Any:
        """Evaluate every row of ``inputs`` — shape ``(rows, layer_sizes[0])`` — at once."""
        hidden = self._xp.asarray(inputs, dtype=self._xp.float64)
        layers = zip(self._weights, self._biases, strict=True)
        for index, (weights, biases) in enumerate(layers):
            hidden = self._xp.matmul(hidden, weights) + biases
            if index < len(self._weights) - 1:
                hidden = self._xp.tanh(hidden)
        return hidden
