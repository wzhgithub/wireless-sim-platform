"""The batched coverage kernel: what every point of a grid receives from a set of stations.

For every point of a grid and every ``Base Station`` the kernel gives the power the station
delivers there. From those powers it names, for every point, the ``Serving Base Station``, the
power received from it, and the ratio of that power to the thermal noise of the band with the
interference added. Every other station whose band overlaps the band of the station served is
heard at the point, with the share of its power that lies in the served band.

What is computed
----------------
A grid point stands at ``(x, y, grid_height_m)``. Over the distance ``d`` to a station, a station
delivers at the point

    ``RSRP[p, s] = power[s] + gain[s] - 20·log10(4π·f[s]/c) - 10·n·log10(max(d, 1 m))``,

the free-space loss at one metre and the log-distance loss beyond it, with ``n`` the path loss
exponent: a point no farther than one metre loses what a point one metre away loses.

* ``best_rsrp_dbm[p]`` is the greatest of these powers at the point, and ``best_server_index[p]``
  the station that delivers it, the first of them where two are equally strong.
* ``sinr_db[p]`` is that power over the noise and the interference, in decibels. The noise is
  ``-174 + 10·log10(bandwidth_hz) + noise_figure_db``, the thermal noise of the band. A station
  interferes at a point where its band overlaps the band of the station served there; a band that
  merely touches it shares nothing. An interferer is heard with the share of its band that lies
  in the served band, so one on the same band is heard in full.

The interference of a point is summed relative to its strongest interferer, and with the noise
relative to the louder of the two, so that no power, however strong, overflows the float64 it is
named in.

Arguments
---------
``grid_xy_m`` holds ``M`` points as ``(M, 2)``, ``station_pos_m`` ``S`` stations as ``(S, 3)``, in
metres. ``station_tx_power_dbm``, ``station_freq_hz`` and ``station_tx_gain_db`` are each a number
that stands for every station or an array with one entry per station. A station that is not given
a gain has none.

What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
anything is computed: a grid that is not ``(M, 2)`` or stations that are not ``(S, 3)``; no
station at all, since with none no point has one to serve it; a coordinate or an argument that is
not a finite number (a boolean is not taken for one); a per-station array of another length; a
frequency or a bandwidth that is not strictly positive; and an exponent below 1. A grid of no
points is no error: the arrays of the result are empty. The arrays the caller gave are never
touched.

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
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from wsim.compute.backend import ComputeBackend, resolve_backend
from wsim.compute.kernels.link_budget_batch import THERMAL_NOISE_DENSITY_DBM_HZ
from wsim.contracts.errors import EngineUnavailableError, SchemaValidationError
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

__all__ = ["CoverageBatchResult", "compute_coverage_batch"]

NDArrayF = npt.NDArray[np.float64]
NDArrayI = npt.NDArray[np.int64]


@dataclass(frozen=True)
class CoverageBatchResult:
    """What every point of a grid receives, each per-point array holding one entry per point.

    ``grid_xy_m`` is the grid as it was given. ``best_rsrp_dbm`` is the greatest power a station
    delivers at the point, and ``best_server_index`` the station that delivers it, by its place in
    ``station_pos_m``. ``sinr_db`` is that power over the thermal noise of the band with the power
    of every interfering station added.
    """

    grid_xy_m: NDArrayF
    best_rsrp_dbm: NDArrayF
    best_server_index: NDArrayI
    sinr_db: NDArrayF


# -- The array libraries -------------------------------------------------------------------------


@dataclass(frozen=True)
class _ArrayLibrary:
    """One array library as the formulas use it.

    The operators — ``+``, ``-``, ``*``, ``/``, ``**``, the comparisons, ``&``, ``~``, indexing
    and broadcasting — mean the same in NumPy and in PyTorch, so every formula below is written
    once. These are the few operations the two name differently, with ``enter`` and ``leave``
    moving an array in and out, and ``most_rows``, ``best_rows`` and ``sum_rows`` taking a value
    along the stations of every point.
    """

    enter: Callable[[npt.NDArray[Any]], Any]
    leave: Callable[[Any], Any]
    norm: Callable[[Any], Any]
    maximum: Callable[[Any, Any], Any]
    minimum: Callable[[Any, Any], Any]
    where: Callable[[Any, Any, float], Any]
    log10: Callable[[Any], Any]
    most_rows: Callable[[Any], Any]
    best_rows: Callable[[Any], Any]
    sum_rows: Callable[[Any], Any]
    index_1d: Callable[[Any, Any], Any]
    serving_mask: Callable[[Any, int], Any]


_NUMPY = _ArrayLibrary(
    enter=lambda array: array,
    leave=lambda array: array,
    norm=lambda offsets: np.linalg.norm(offsets, axis=-1),
    maximum=np.maximum,
    minimum=np.minimum,
    where=lambda mask, array, fill: np.where(mask, array, fill),
    log10=np.log10,
    most_rows=lambda values: values.max(axis=1),
    best_rows=lambda values: values.argmax(axis=1),
    sum_rows=lambda values: values.sum(axis=1),
    index_1d=lambda values, indices: values[indices],
    serving_mask=lambda indices, count: indices[:, None] == np.arange(count)[None, :],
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
        norm=lambda offsets: torch.linalg.vector_norm(offsets, dim=-1),
        maximum=torch.maximum,
        minimum=torch.minimum,
        # PyTorch takes a tensor for what it writes where the mask is clear, never a bare number.
        where=lambda mask, array, fill: torch.where(mask, array, torch.full_like(array, fill)),
        log10=torch.log10,
        most_rows=lambda values: values.amax(dim=1),
        best_rows=lambda values: values.argmax(dim=1),
        sum_rows=lambda values: values.sum(dim=1),
        index_1d=lambda values, indices: values[indices],
        serving_mask=lambda indices, count: (
            indices[:, None] == torch.arange(count, device=device)[None, :]
        ),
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
    """A number that is NaN or infinite lies nowhere and is refused."""
    if not bool(np.isfinite(array).all()):
        raise SchemaValidationError(
            f"{field} must hold finite numbers", details={"reason": "non_finite", "field": field}
        )


def _shaped(field: str, values: npt.ArrayLike, shape: tuple[str | int, ...]) -> NDArrayF:
    """``values`` as a float64 array shaped like ``shape``.

    A ``str`` in ``shape``, such as ``"M"``, is a length of any size; an ``int`` is matched exactly.
    """
    array = _numbers(field, values)
    if array.ndim != len(shape) or any(
        isinstance(want, int) and got != want for got, want in zip(array.shape, shape, strict=True)
    ):
        wanted = "(" + ", ".join(str(want) for want in shape) + ")"
        raise SchemaValidationError(
            f"{field} must have the shape {wanted}, not {array.shape}",
            details={
                "reason": "invalid_shape",
                "field": field,
                "expected_shape": list(shape),
                "actual_shape": list(array.shape),
            },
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


def _per_station(field: str, values: npt.ArrayLike, station_count: int) -> NDArrayF:
    """``values`` as one number for every station.

    A number stands for every station. An array must hold exactly one entry for each.
    """
    array = _numbers(field, values)
    if array.ndim == 0:
        return np.full((station_count,), float(array))
    if array.shape != (station_count,):
        raise SchemaValidationError(
            f"{field} must be a number or an array of {station_count} entries, one per station, not"
            f" an array of shape {array.shape}",
            details={
                "reason": "invalid_shape",
                "field": field,
                "expected_shape": [station_count],
                "actual_shape": list(array.shape),
            },
        )
    return array


def _kept(array: Any) -> NDArrayF:
    """A result as the caller receives it: a float64 array that no one can write to."""
    result = np.array(array, dtype=np.float64, copy=None)
    result.setflags(write=False)
    return result


def _kept_index(array: Any) -> NDArrayI:
    """An index of a result as the caller receives it: an int64 array no one can write to."""
    result = np.array(array, dtype=np.int64, copy=None)
    result.setflags(write=False)
    return result


# -- The kernel ------------------------------------------------------------------------------------


def compute_coverage_batch(
    grid_xy_m: npt.ArrayLike,
    station_pos_m: npt.ArrayLike,
    station_tx_power_dbm: npt.ArrayLike,
    station_freq_hz: npt.ArrayLike,
    *,
    station_tx_gain_db: npt.ArrayLike | None = None,
    grid_height_m: npt.ArrayLike = 1.5,
    exponent: npt.ArrayLike = 3.0,
    bandwidth_hz: npt.ArrayLike = 20e6,
    noise_figure_db: npt.ArrayLike = 5.0,
    compute_backend: str | None = None,
) -> CoverageBatchResult:
    """What every point of a grid receives, as :class:`CoverageBatchResult` describes.

    ``grid_xy_m`` holds ``M`` points as ``(M, 2)`` and ``station_pos_m`` ``S`` stations as
    ``(S, 3)``, in metres; there must be at least one station. ``station_tx_power_dbm`` and
    ``station_freq_hz`` give each station its power and its frequency; each is a number that stands
    for every station or an array with one entry per station, as is ``station_tx_gain_db``, which
    is no gain where it is left unset. Every station transmits on a band of ``bandwidth_hz`` about
    its frequency.

    What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
    anything is computed, as this module's docstring lists.

    ``compute_backend`` is the compute backend that computes, by its name. Left unset, it is the
    host's.
    """
    grid = _shaped("grid_xy_m", grid_xy_m, ("M", 2))
    stations = _shaped("station_pos_m", station_pos_m, ("S", 3))
    _finite("grid_xy_m", grid)
    _finite("station_pos_m", stations)
    points, station_count = len(grid), len(stations)
    if station_count == 0:
        raise SchemaValidationError(
            "station_pos_m must hold at least one station: with none, no point has one to serve it",
            details={"reason": "empty_stations", "field": "station_pos_m"},
        )
    power = _per_station("station_tx_power_dbm", station_tx_power_dbm, station_count)
    frequency = _per_station("station_freq_hz", station_freq_hz, station_count)
    gain = _per_station(
        "station_tx_gain_db",
        0.0 if station_tx_gain_db is None else station_tx_gain_db,
        station_count,
    )
    for field, array in (
        ("station_tx_power_dbm", power),
        ("station_freq_hz", frequency),
        ("station_tx_gain_db", gain),
    ):
        _finite(field, array)
    if np.any(frequency <= 0.0):
        raise SchemaValidationError(
            "station_freq_hz must be strictly positive", details={"reason": "invalid_frequency"}
        )
    height = _number("grid_height_m", grid_height_m)
    exponent = _number("exponent", exponent)
    if exponent < 1.0:
        raise SchemaValidationError(
            "exponent must be at least 1.0", details={"reason": "invalid_exponent"}
        )
    bandwidth_hz = _number("bandwidth_hz", bandwidth_hz)
    if bandwidth_hz <= 0.0:
        raise SchemaValidationError(
            "bandwidth_hz must be strictly positive", details={"reason": "invalid_bandwidth"}
        )
    noise_figure_db = _number("noise_figure_db", noise_figure_db)

    library = _library(compute_backend)
    # The grid is the caller's array as long as it is float64: the result holds a copy of its own,
    # sealed, and the caller's stays as it was.
    grid_kept = _kept(np.array(grid, dtype=np.float64, copy=True))
    if points == 0:
        return CoverageBatchResult(
            grid_xy_m=grid_kept,
            best_rsrp_dbm=_kept(np.zeros(0)),
            best_server_index=_kept_index(np.zeros(0, dtype=np.int64)),
            sinr_db=_kept(np.zeros(0)),
        )

    # A point of the grid stands at (x, y, grid_height_m).
    standing = np.concatenate((grid, np.broadcast_to(height, (points, 1))), axis=1)
    # A radio occupies [center - bandwidth / 2, center + bandwidth / 2).
    low_hz = frequency - bandwidth_hz / 2.0
    high_hz = frequency + bandwidth_hz / 2.0
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        one_metre = library.enter(np.full((1, station_count), 1.0))
        offset = library.enter(stations)[None, :, :] - library.enter(standing)[:, None, :]
        distance_m = library.norm(offset)
        station_frequency = library.enter(frequency)[None, :]
        path_loss_db = 20.0 * library.log10(4.0 * math.pi * station_frequency / SPEED_OF_LIGHT_MPS)
        path_loss_db = path_loss_db + 10.0 * exponent * library.log10(
            library.maximum(distance_m, one_metre)
        )
        rsrp_dbm = library.enter(power)[None, :] + library.enter(gain)[None, :] - path_loss_db
        best_rsrp_dbm = library.most_rows(rsrp_dbm)
        served_dev = library.best_rows(rsrp_dbm)
        # Keep band overlap & serving mask wholly on-device (no mid-kernel GPU->CPU->GPU ping-pong).
        low_dev = library.enter(low_hz)
        high_dev = library.enter(high_hz)
        served_low = library.index_1d(low_dev, served_dev)[:, None]
        served_high = library.index_1d(high_dev, served_dev)[:, None]
        overlap_hz = library.minimum(served_high, high_dev[None, :]) - library.maximum(
            served_low, low_dev[None, :]
        )
        overlapping = overlap_hz > 0.0
        serving = library.serving_mask(served_dev, station_count)
        interferes = overlapping & ~serving
        # An interferer is heard with the share of its band that lies in the served band.
        share = library.where(overlapping, overlap_hz / bandwidth_hz, 1.0)
        in_band_dbm = rsrp_dbm + 10.0 * library.log10(library.minimum(share, one_metre))
        # What is written where a mask is clear is a number, never an array: a device takes a
        # number there, where NumPy would take either.
        heard_dbm = library.where(interferes, in_band_dbm, -math.inf)
        # Summed relative to the strongest interferer at a point, so that no power overflows.
        strongest_dbm = library.most_rows(heard_dbm)
        loudest_dbm = library.where(strongest_dbm > -math.inf, strongest_dbm, 0.0)
        relative = 10.0 ** ((heard_dbm - loudest_dbm[:, None]) / 10.0)
        interference_dbm = loudest_dbm + 10.0 * library.log10(library.sum_rows(relative))
        # The noise and the interference are added relative to the louder of the two, the same way.
        noise_dbm = float(
            THERMAL_NOISE_DENSITY_DBM_HZ + 10.0 * np.log10(bandwidth_hz) + noise_figure_db
        )
        noise_power_dbm = library.enter(np.full((points,), noise_dbm))
        louder = library.maximum(noise_power_dbm, interference_dbm)
        noise_and_interference_dbm = louder + 10.0 * library.log10(
            10.0 ** ((noise_power_dbm - louder) / 10.0)
            + 10.0 ** ((interference_dbm - louder) / 10.0)
        )
        sinr_db = best_rsrp_dbm - noise_and_interference_dbm
    served = np.asarray(library.leave(served_dev), dtype=np.int64)
    return CoverageBatchResult(
        grid_xy_m=grid_kept,
        best_rsrp_dbm=_kept(library.leave(best_rsrp_dbm)),
        best_server_index=_kept_index(served),
        sinr_db=_kept(library.leave(sinr_db)),
    )
