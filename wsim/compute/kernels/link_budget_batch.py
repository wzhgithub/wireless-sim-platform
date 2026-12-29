"""The batched link budget kernel: the budget of many links computed together.

For every link the kernel gives, from its distance, its frequency and its transmit power, the
free-space loss at a reference distance, the loss of the log-distance model, the power that reaches
the receiver, the thermal noise in the band, and the signal-to-noise and the
signal-to-noise-and-interference ratios. The mathematics is that of :mod:`wsim.engine_ref.physics`,
link by link: the free-space loss and the log-distance loss of the reference engine, and the
thermal noise it integrates over a band. What the kernel adds is that many links are computed
together.

What is computed
----------------
For a link of distance ``d``, frequency ``f``, transmit power ``P`` and reference distance ``d0``:

* ``fspl_db`` is the free-space loss at the reference distance, ``20·log10(4π·d0·f/c)``;
* ``path_loss_db`` is ``fspl_db + 10·n·log10(max(d, d0)/d0) + extra_loss_db``, with ``n`` the path
  loss exponent: a link no longer than ``d0`` loses what a link of ``d0`` loses;
* ``rx_power_dbm`` is ``tx_power_dbm + tx_gain_db + rx_gain_db - path_loss_db``;
* ``noise_power_dbm`` is the thermal noise of the band, ``-174 + 10·log10(bandwidth_hz) +
  noise_figure_db``, with ``-174`` dBm per hertz the density the platform assumes;
* ``snr_db`` is ``rx_power_dbm - noise_power_dbm``;
* ``sinr_db`` is ``rx_power_dbm`` less the noise and the interference added as powers. Where no
  interference is given it is ``snr_db``, to the bit.

The noise and the interference are added relative to the louder of the two, so that no
interference, however strong, overflows the power it is named in.

Arguments
---------
Every argument is a number, which stands for every link, or an array with one entry per link. The
arrays given must have one length, the number of links; where every argument is a number there is
one link. Every array of the result has that length. A batch of no links is no error: the arrays
of the result are empty.

What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
anything is computed: an argument that is not a number (a boolean is not taken for one, alone or in
an array) or not finite; an array of another length or of more than one axis; a distance, a
frequency, a bandwidth or a reference distance that is not strictly positive; and an exponent
below 1. The arrays the caller gave are never touched.

Compute backends
----------------
Every number is float64 on every compute backend. The formula is written once; the compute backend
only names the array library that evaluates it, NumPy or PyTorch.

A compute backend that is not there is never stood in for. ``None`` resolves the host's compute
backend, as every other caller of :func:`wsim.compute.resolve_backend` does. A caller that names a
PyTorch compute backend (``"cuda"`` or ``"torch_cpu"``) on a host that cannot import PyTorch, or
names ``"cuda"`` where PyTorch reports no CUDA, gets
:class:`~wsim.contracts.errors.EngineUnavailableError`: nothing is computed on NumPy in its place.

No clock is read and no random number is drawn: the same arguments give the same result, however
often they are asked.
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from wsim.compute.backend import ComputeBackend, resolve_backend
from wsim.contracts.errors import EngineUnavailableError, SchemaValidationError
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

__all__ = [
    "THERMAL_NOISE_DENSITY_DBM_HZ",
    "LinkBudgetBatchResult",
    "compute_link_budget_batch",
]

#: The thermal noise density at the input of a receiver, in dBm per hertz: the ambient density
#: an ``EnvironmentSpec`` assumes.
THERMAL_NOISE_DENSITY_DBM_HZ = -174.0

NDArrayF = npt.NDArray[np.float64]


@dataclass(frozen=True)
class LinkBudgetBatchResult:
    """The link budget of every link, each array holding one entry per link.

    ``fspl_db`` is the free-space loss at the reference distance, the constant term of the
    log-distance model. ``path_loss_db`` is the whole loss of the link. ``rx_power_dbm`` is the
    power that reaches the receiver, and ``noise_power_dbm`` the thermal noise in the band.
    ``snr_db`` is the first over the second in decibels, and ``sinr_db`` the same with the
    interference, where there is any, added to the noise.
    """

    fspl_db: NDArrayF
    path_loss_db: NDArrayF
    rx_power_dbm: NDArrayF
    noise_power_dbm: NDArrayF
    snr_db: NDArrayF
    sinr_db: NDArrayF


# -- The array libraries -------------------------------------------------------------------------


@dataclass(frozen=True)
class _ArrayLibrary:
    """One array library as the formulas use it.

    The operators — ``+``, ``-``, ``*``, ``/``, the comparisons, ``**`` and broadcasting — mean
    the same in NumPy and in PyTorch, so every formula below is written once. These are the few
    operations the two name differently, with ``enter`` and ``leave`` moving an array in and out.
    """

    enter: Callable[[npt.NDArray[Any]], Any]
    leave: Callable[[Any], Any]
    maximum: Callable[[Any, Any], Any]
    log10: Callable[[Any], Any]


_NUMPY = _ArrayLibrary(
    enter=lambda array: array,
    leave=lambda array: array,
    maximum=np.maximum,
    log10=np.log10,
)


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
        # A boolean array stays boolean: PyTorch will not AND a float64 tensor with a boolean one.
        # An array is made contiguous first, for PyTorch refuses one of a negative stride, as a
        # view read backwards is, where NumPy reads it.
        return torch.tensor(
            np.ascontiguousarray(array),
            dtype=torch.bool if array.dtype == np.bool_ else torch.float64,
            device=device,
        )

    return _ArrayLibrary(
        enter=enter,
        leave=lambda tensor: tensor.cpu().numpy(),
        maximum=torch.maximum,
        log10=torch.log10,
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

    A boolean is not taken for the number it is in Python, alone or in an array; neither is a
    string, however numeric it reads. Anything NumPy cannot read as numbers is refused the same way.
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
            f"{field} must hold numbers, not {plain.dtype.name}",
            details={"reason": "not_a_number", "field": field},
        )
    return array


def _finite(field: str, array: NDArrayF) -> None:
    """A number that is NaN or infinite lies nowhere on a link and is refused."""
    if not bool(np.isfinite(array).all()):
        raise SchemaValidationError(
            f"{field} must hold finite numbers", details={"reason": "non_finite", "field": field}
        )


def _one_length(arrays: Mapping[str, NDArrayF]) -> int:
    """The number of links: the one length every array given has.

    A number stands for every link. An array must have one entry per link, so every array given
    must have the same length and none may have more than one axis. Where every argument is a
    number there is one link.
    """
    for field, array in arrays.items():
        if array.ndim > 1:
            raise SchemaValidationError(
                f"{field} must be a number or a one-dimensional array, not an array of shape"
                f" {array.shape}",
                details={
                    "reason": "invalid_shape",
                    "field": field,
                    "actual_shape": list(array.shape),
                },
            )
    lengths = {field: array.shape[0] for field, array in arrays.items() if array.ndim == 1}
    if len(set(lengths.values())) > 1:
        raise SchemaValidationError(
            "these arguments must have one length, the number of links: "
            + ", ".join(f"{field} has {length}" for field, length in lengths.items()),
            details={"reason": "invalid_shape", "lengths": lengths},
        )
    return next(iter(lengths.values()), 1)


def _kept(array: Any, *, copy: bool = False) -> NDArrayF:
    """A result as the caller receives it: a float64 array that no one can write to."""
    result = np.array(array, dtype=np.float64, copy=copy or None)
    result.setflags(write=False)
    return result


# -- The kernel ------------------------------------------------------------------------------------


def compute_link_budget_batch(
    distance_m: npt.ArrayLike,
    freq_hz: npt.ArrayLike,
    tx_power_dbm: npt.ArrayLike,
    *,
    tx_gain_db: npt.ArrayLike = 0.0,
    rx_gain_db: npt.ArrayLike = 0.0,
    bandwidth_hz: npt.ArrayLike = 20e6,
    noise_figure_db: npt.ArrayLike = 5.0,
    extra_loss_db: npt.ArrayLike = 0.0,
    interference_dbm: npt.ArrayLike | None = None,
    exponent: npt.ArrayLike = 2.0,
    reference_distance_m: npt.ArrayLike = 1.0,
    compute_backend: str | None = None,
) -> LinkBudgetBatchResult:
    """The link budget of every link, as :class:`LinkBudgetBatchResult` describes.

    ``distance_m``, ``freq_hz`` and ``tx_power_dbm`` give the links. Every other argument is a
    number that stands for every link or an array with one entry per link, and so may each of
    those three be. ``interference_dbm`` is the power one interferer delivers to each receiver, or
    ``None`` where there is none.

    What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
    anything is computed, as this module's docstring lists.

    ``compute_backend`` is the compute backend that computes, by its name. Left unset, it is the
    host's.
    """
    given: dict[str, npt.ArrayLike] = {
        "distance_m": distance_m,
        "freq_hz": freq_hz,
        "tx_power_dbm": tx_power_dbm,
        "tx_gain_db": tx_gain_db,
        "rx_gain_db": rx_gain_db,
        "bandwidth_hz": bandwidth_hz,
        "noise_figure_db": noise_figure_db,
        "extra_loss_db": extra_loss_db,
        "exponent": exponent,
        "reference_distance_m": reference_distance_m,
    }
    if interference_dbm is not None:
        given["interference_dbm"] = interference_dbm
    arrays = {field: _numbers(field, value) for field, value in given.items()}
    count = _one_length(arrays)
    for field, array in arrays.items():
        _finite(field, array)
    distance_m, freq_hz = arrays["distance_m"], arrays["freq_hz"]
    bandwidth_hz, exponent, reference_distance_m = (
        arrays[name] for name in ("bandwidth_hz", "exponent", "reference_distance_m")
    )
    if np.any(distance_m <= 0.0):
        raise SchemaValidationError(
            "distance_m must be strictly positive", details={"reason": "invalid_distance"}
        )
    if np.any(freq_hz <= 0.0):
        raise SchemaValidationError(
            "freq_hz must be strictly positive", details={"reason": "invalid_frequency"}
        )
    if np.any(bandwidth_hz <= 0.0):
        raise SchemaValidationError(
            "bandwidth_hz must be strictly positive", details={"reason": "invalid_bandwidth"}
        )
    if np.any(reference_distance_m <= 0.0):
        raise SchemaValidationError(
            "reference_distance_m must be strictly positive",
            details={"reason": "invalid_reference_distance"},
        )
    if np.any(exponent < 1.0):
        raise SchemaValidationError(
            "exponent must be at least 1.0", details={"reason": "invalid_exponent"}
        )

    library = _library(compute_backend)
    links = {
        field: library.enter(np.broadcast_to(array, (count,))) for field, array in arrays.items()
    }
    distance, d0 = links["distance_m"], links["reference_distance_m"]
    # The free-space loss at the reference distance, and the log-distance loss beyond it: the same
    # operations, in the same order, as the reference engine's own two functions.
    fspl_db = 20.0 * library.log10(4.0 * math.pi * d0 * links["freq_hz"] / SPEED_OF_LIGHT_MPS)
    beyond = 10.0 * links["exponent"] * library.log10(library.maximum(distance, d0) / d0)
    path_loss_db = fspl_db + beyond + links["extra_loss_db"]
    rx_power_dbm = links["tx_power_dbm"] + links["tx_gain_db"] + links["rx_gain_db"] - path_loss_db
    noise_power_dbm = (
        THERMAL_NOISE_DENSITY_DBM_HZ
        + 10.0 * library.log10(links["bandwidth_hz"])
        + links["noise_figure_db"]
    )
    snr_db = rx_power_dbm - noise_power_dbm
    interference_dbm = links.get("interference_dbm")
    if interference_dbm is None:
        # Nothing interferes: the ratio against noise and interference is the one against noise.
        sinr_db = snr_db
    else:
        # The two powers are added relative to the louder, so that neither is ever a power too
        # large for a float64 to hold.
        louder = library.maximum(noise_power_dbm, interference_dbm)
        noise_and_interference_dbm = louder + 10.0 * library.log10(
            10.0 ** ((noise_power_dbm - louder) / 10.0)
            + 10.0 ** ((interference_dbm - louder) / 10.0)
        )
        sinr_db = rx_power_dbm - noise_and_interference_dbm
    return LinkBudgetBatchResult(
        fspl_db=_kept(library.leave(fspl_db)),
        path_loss_db=_kept(library.leave(path_loss_db)),
        rx_power_dbm=_kept(library.leave(rx_power_dbm)),
        noise_power_dbm=_kept(library.leave(noise_power_dbm)),
        snr_db=_kept(library.leave(snr_db)),
        # Where nothing interferes the two ratios are one array computed once, and are given as two.
        sinr_db=_kept(library.leave(sinr_db), copy=True),
    )
