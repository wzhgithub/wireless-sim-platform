"""The Monte Carlo sweep kernel: the SINR of many trials of one link under shadowing.

The SINR of a link stands around its mean and moves with the shadowing of its channel, which a
normal distribution about the mean models. The kernel draws as many trials of the SINR as are
asked for, all from one seed, and reports what the trials say: their mean, their 5th, 50th and
95th percentiles, and the share of them that lies below an outage threshold.

A trial is ``mean_sinr_db + shadowing_std_db · z``, with ``z`` a standard normal draw. A trial
whose SINR lies below ``outage_threshold_db`` is an outage; one exactly at the threshold is not.

Repeatability
-------------
The draws come from ``numpy.random.default_rng(seed)``, taken in one call and in the order the
generator gives them. No global random source is read or moved: the same seed gives the same
trials to the bit, and two seeds give two sweeps. The statistics are those NumPy takes over the
trials.

Compute backends
----------------
The trials are combined on the compute backend that is named, in float64. The draws themselves,
and the statistics over them, are taken on the host by NumPy whatever compute backend is named:
a device has a random source of its own, which would draw other numbers for the same seed, and
the trials of a sweep are the same to the bit on every backend.

A compute backend that is not there is never stood in for. ``None`` resolves the host's compute
backend, as every other caller of :func:`wsim.compute.resolve_backend` does. A caller that names a
PyTorch compute backend (``"cuda"`` or ``"torch_cpu"``) on a host that cannot import PyTorch, or
names ``"cuda"`` where PyTorch reports no CUDA, gets
:class:`~wsim.contracts.errors.EngineUnavailableError`: nothing is computed on NumPy in its place.
"""

from __future__ import annotations

import importlib
import numbers
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from wsim.compute.backend import ComputeBackend, resolve_backend
from wsim.contracts.errors import EngineUnavailableError, SchemaValidationError

__all__ = ["MAX_TRIALS", "MonteCarloSweepResult", "run_monte_carlo_sweep"]

#: The most trials one sweep draws. A sweep is one call that holds every trial it draws.
MAX_TRIALS = 200_000

NDArrayF = npt.NDArray[np.float64]


@dataclass(frozen=True)
class MonteCarloSweepResult:
    """What the trials of one sweep say.

    ``sample_sinr_db`` is the SINR of every trial, in the order it was drawn. The other five
    values are taken over the trials: their mean, their 5th, 50th and 95th percentiles, and
    ``outage_probability``, the share of the trials whose SINR lies below the outage threshold.
    """

    sample_sinr_db: NDArrayF
    mean_sinr_db: float
    p05_sinr_db: float
    p50_sinr_db: float
    p95_sinr_db: float
    outage_probability: float


# -- The array libraries -------------------------------------------------------------------------


@dataclass(frozen=True)
class _ArrayLibrary:
    """One array library as the formulas use it.

    The operators — ``+`` and ``*`` — mean the same in NumPy and in PyTorch, so the one formula
    of this kernel is written once. ``enter`` and ``leave`` move an array in and out of it.
    """

    enter: Callable[[npt.NDArray[Any]], Any]
    leave: Callable[[Any], Any]


_NUMPY = _ArrayLibrary(enter=lambda array: array, leave=lambda array: array)


def _pytorch(backend: ComputeBackend) -> _ArrayLibrary:
    """PyTorch in float64, on the device ``backend`` names.

    ``torch`` is imported here and nowhere else in this module, so a host without it never loads
    it. Where it cannot be loaded, or where it reports no CUDA for the ``"cuda"`` compute backend,
    the caller is told so, and nothing is computed in its place.
    """
    try:
        torch = importlib.import_module("torch")
    except Exception as error:
        raise EngineUnavailableError(
            f"The {backend.backend_kind!r} compute backend computes with PyTorch, which this host"
            f" cannot import: {error}",
            details={"backend_kind": backend.backend_kind, "device": backend.device},
        ) from error
    if backend.backend_kind == "cuda" and not torch.cuda.is_available():
        raise EngineUnavailableError(
            "The 'cuda' compute backend needs NVIDIA CUDA, and PyTorch reports that this host has"
            f" none: its device {backend.device!r} cannot compute",
            details={"backend_kind": backend.backend_kind, "device": backend.device},
        )
    device = torch.device(backend.device)

    def enter(array: npt.NDArray[Any]) -> Any:
        # An array is made contiguous first, for PyTorch refuses one of a negative stride, as a
        # view read backwards is, where NumPy reads it.
        return torch.tensor(np.ascontiguousarray(array), dtype=torch.float64, device=device)

    return _ArrayLibrary(
        enter=enter,
        leave=lambda tensor: tensor.cpu().numpy(),
    )


def _library(compute_backend: str | None) -> _ArrayLibrary:
    """The array library that computes for ``compute_backend``: the host's, where none is given.

    The compute backend is resolved by :func:`wsim.compute.resolve_backend` and never chosen here.
    One named ``"numpy"`` computes with NumPy on every host. One named ``"cuda"`` is held to CUDA:
    where the host has none, the resolution itself refuses. One named ``"torch_cpu"`` computes
    with PyTorch on the CPU of every host, one with CUDA included, where the host can import it,
    and is refused where it cannot, since the caller named a compute backend and would not be told
    that another had answered.
    """
    if compute_backend is None:
        backend = resolve_backend()
    elif compute_backend == "numpy":
        backend = resolve_backend(prefer_cuda=False)
    elif compute_backend == "cuda":
        backend = resolve_backend(require_cuda=True)
    elif compute_backend == "torch_cpu":
        # CUDA is not preferred here: with it preferred, a host that has it answers "cuda".
        backend = resolve_backend(prefer_cuda=False, allow_torch_cpu=True)
        if backend.backend_kind != "torch_cpu":
            raise EngineUnavailableError(
                "The 'torch_cpu' compute backend computes with PyTorch, which this host cannot"
                " import, so it cannot compute",
                details={
                    "backend_kind": "torch_cpu",
                    "fallback_reason": backend.fallback_reason,
                },
            )
    else:
        raise SchemaValidationError(
            "compute_backend must be one of 'numpy', 'torch_cpu' or 'cuda', or None for the host's"
            f" compute backend, not {compute_backend!r}",
            details={"reason": "invalid_compute_backend", "field": "compute_backend"},
        )
    return _NUMPY if backend.backend_kind == "numpy" else _pytorch(backend)


# -- What the kernel accepts ----------------------------------------------------------------------


def _hides_a_boolean(values: object) -> bool:
    """Whether ``values`` is a number, or a sequence of them, written with a boolean among them.

    NumPy reads ``(1.0, True)`` as the numbers ``1.0`` and ``1.0``, so a boolean in a sequence is
    looked for before the sequence is read.
    """
    if isinstance(values, (bool, np.bool_)):
        return True
    if isinstance(values, (list, tuple)):
        return any(_hides_a_boolean(item) for item in values)
    return False


def _numbers(field: str, values: npt.ArrayLike) -> NDArrayF:
    """``values`` as an array of float64, or ``SchemaValidationError``.

    A boolean is not taken for the number it is in Python; neither is a string, however numeric it
    reads. Anything NumPy cannot read as numbers is refused the same way.
    """
    unreadable = SchemaValidationError(
        f"{field} must hold numbers", details={"reason": "not_a_number", "field": field}
    )
    if _hides_a_boolean(values):
        raise unreadable
    try:
        plain = np.asarray(values)
        array = np.asarray(values, dtype=np.float64)
    except (TypeError, ValueError, OverflowError) as error:
        raise unreadable from error
    if plain.dtype.kind not in "iuf":
        raise SchemaValidationError(
            f"{field} must be a number, not {plain.dtype.name}",
            details={"reason": "not_a_number", "field": field},
        )
    return array


def _number(field: str, value: npt.ArrayLike) -> float:
    """``value`` as one finite number. An array, a boolean or a non-finite number is refused."""
    array = _numbers(field, value)
    if array.ndim != 0:
        raise SchemaValidationError(
            f"{field} must be a single number, not an array of shape {array.shape}",
            details={
                "reason": "invalid_shape",
                "field": field,
                "actual_shape": list(array.shape),
            },
        )
    if not bool(np.isfinite(array)):
        raise SchemaValidationError(
            f"{field} must be a finite number", details={"reason": "non_finite", "field": field}
        )
    return float(array)


def _count(value: object) -> int:
    """``num_trials`` as the kernel takes it: a whole number of trials from one to the most."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Integral):
        raise SchemaValidationError(
            f"num_trials must be a whole number of trials, not {value!r}",
            details={"reason": "invalid_num_trials", "field": "num_trials"},
        )
    trials = int(value)
    if not 1 <= trials <= MAX_TRIALS:
        raise SchemaValidationError(
            f"num_trials must be from 1 to {MAX_TRIALS}, not {value!r}",
            details={"reason": "invalid_num_trials", "field": "num_trials"},
        )
    return trials


def _seed(value: object) -> int:
    """``seed`` as the kernel takes it: a whole number of zero or more.

    ``None`` is refused as well: it would ask the generator for entropy, and the sweep would
    differ from one call to the next.
    """
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Integral):
        raise SchemaValidationError(
            f"seed must be a non-negative whole number, not {value!r}",
            details={"reason": "invalid_seed", "field": "seed"},
        )
    seed = int(value)
    if seed < 0:
        raise SchemaValidationError(
            f"seed must be a non-negative whole number, not {value!r}",
            details={"reason": "invalid_seed", "field": "seed"},
        )
    return seed


# -- The kernel ------------------------------------------------------------------------------------


def run_monte_carlo_sweep(
    mean_sinr_db: npt.ArrayLike,
    shadowing_std_db: npt.ArrayLike,
    *,
    num_trials: int = 1024,
    outage_threshold_db: npt.ArrayLike = 0.0,
    seed: int = 42,
    compute_backend: str | None = None,
) -> MonteCarloSweepResult:
    """The trials of one sweep and what they say, as :class:`MonteCarloSweepResult` describes.

    ``mean_sinr_db`` is the mean SINR of the link and ``shadowing_std_db`` the standard deviation
    of its shadowing, both in decibels. ``num_trials`` trials are drawn, from 1 to
    :data:`MAX_TRIALS`.

    What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
    anything is drawn: a mean, a standard deviation or a threshold that is not a finite number (a
    boolean is not taken for one); a negative standard deviation; a number of trials that is not a
    whole number from 1 to :data:`MAX_TRIALS`; and a seed that is not a whole number of zero or
    more.

    ``compute_backend`` is the compute backend that computes, by its name. Left unset, it is the
    host's.
    """
    mean = _number("mean_sinr_db", mean_sinr_db)
    spread = _number("shadowing_std_db", shadowing_std_db)
    if spread < 0.0:
        raise SchemaValidationError(
            "shadowing_std_db must not be negative", details={"reason": "invalid_shadowing_std"}
        )
    threshold = _number("outage_threshold_db", outage_threshold_db)
    trials = _count(num_trials)
    stream = _seed(seed)
    library = _library(compute_backend)
    # The generator is NumPy's own and is made from the seed alone. It is asked for every draw at
    # once, so that the trials of a sweep do not depend on how the kernel splits its work.
    draws = np.asarray(np.random.default_rng(stream).standard_normal(trials), dtype=np.float64)
    with np.errstate(over="ignore", invalid="ignore"):
        sample = library.leave(mean + library.enter(draws) * spread)
    sample_sinr_db = np.array(sample, dtype=np.float64, copy=None)
    sample_sinr_db.setflags(write=False)
    return MonteCarloSweepResult(
        sample_sinr_db=sample_sinr_db,
        mean_sinr_db=float(np.mean(sample_sinr_db)),
        p05_sinr_db=float(np.percentile(sample_sinr_db, 5.0)),
        p50_sinr_db=float(np.percentile(sample_sinr_db, 50.0)),
        p95_sinr_db=float(np.percentile(sample_sinr_db, 95.0)),
        outage_probability=float(np.count_nonzero(sample_sinr_db < threshold) / trials),
    )
