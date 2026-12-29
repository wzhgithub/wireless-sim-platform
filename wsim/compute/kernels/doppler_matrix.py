"""The batched Doppler matrix kernel: the ``Carrier Doppler Shift`` of every pair of two sets of
nodes.

For every transmitter of one set and every receiver of another the kernel gives the rate at which
the range between the two changes, the shift of the carrier that rate causes, the time a signal
takes to cross the range, and the rate at which the carrier's phase turns.

What is computed
----------------
A transmitter ``t`` at ``p_t`` moving at ``v_t`` and a receiver ``r`` at ``p_r`` moving at ``v_r``
are ``d`` apart, with ``d`` the length of ``p_r - p_t``.

* ``radial_velocity_mps[t, r]`` is the rate at which the range grows: the velocity of the receiver
  relative to the transmitter, ``v_r - v_t``, along the line of sight from one to the other. It is
  negative while the two approach and positive while they move apart.
* ``doppler_shift_hz[t, r]`` is ``(-v_rel / c) · f_c``, the shift of the carrier: positive while
  the two approach, negative while they move apart.
* ``delay_s[t, r]`` is ``d / c``, the propagation delay.
* ``phase_rate_rad_s[t, r]`` is ``2π · f_d``, the rate at which the received carrier's phase turns.

A transmitter and a receiver on the same spot have no line of sight to measure a velocity along
and no range to cross: their radial velocity, shift, delay and phase rate are all ``0``.

The range of a pair changes at the same rate seen from either end, so the shift, the radial
velocity and the delay are the same when the two sets change places, and a velocity that every
node shares changes none of them.

Arguments
---------
``tx_pos_m`` holds ``N_tx`` transmitters and ``rx_pos_m`` ``N_rx`` receivers, each as ``(N, 3)``
positions in metres. ``tx_vel_mps`` and ``rx_vel_mps`` hold their velocities in metres per second,
one row for every position. ``carrier_freq_hz`` is the carrier frequency of every pair. Every array
of the result has the shape ``(N_tx, N_rx)``.

What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
anything is computed: a set of positions or of velocities that is not ``(N, 3)``; velocities
without one row for every position; a coordinate or a velocity that is not a finite number (a
boolean is not taken for one); and a carrier frequency that is not a finite number strictly above
zero. A set with no node is no error: the arrays of the result have a side of length zero. The
arrays the caller gave are never touched.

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
from wsim.contracts.errors import EngineUnavailableError, SchemaValidationError
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

__all__ = ["DopplerMatrixResult", "compute_doppler_matrix"]

NDArrayF = npt.NDArray[np.float64]


@dataclass(frozen=True)
class DopplerMatrixResult:
    """The Doppler matrix of every ``transmitter -> receiver`` pair, each array ``[tx, rx]``.

    ``doppler_shift_hz`` is the shift of the carrier, positive while a pair approaches.
    ``radial_velocity_mps`` is the rate at which the range of the pair grows. ``delay_s`` is the
    propagation delay, and ``phase_rate_rad_s`` the rate at which the received carrier's phase
    turns. A pair on one spot has ``0`` for all four.
    """

    doppler_shift_hz: NDArrayF
    radial_velocity_mps: NDArrayF
    delay_s: NDArrayF
    phase_rate_rad_s: NDArrayF


# -- The array libraries -------------------------------------------------------------------------


@dataclass(frozen=True)
class _ArrayLibrary:
    """One array library as the formulas use it.

    The operators — ``-``, ``*``, ``/``, the comparisons, indexing and broadcasting — mean the
    same in NumPy and in PyTorch, so every formula below is written once. These are the few
    operations the two name differently, with ``enter`` and ``leave`` moving an array in and out.
    """

    enter: Callable[[npt.NDArray[Any]], Any]
    leave: Callable[[Any], Any]
    norm: Callable[[Any], Any]
    where: Callable[[Any, Any, float], Any]
    sum_last: Callable[[Any], Any]


_NUMPY = _ArrayLibrary(
    enter=lambda array: array,
    leave=lambda array: array,
    norm=lambda offsets: np.linalg.norm(offsets, axis=-1),
    where=lambda mask, array, fill: np.where(mask, array, fill),
    sum_last=lambda values: values.sum(axis=-1),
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
        # PyTorch takes a tensor for what it writes where the mask is clear, never a bare number.
        where=lambda mask, array, fill: torch.where(mask, array, torch.full_like(array, fill)),
        sum_last=lambda values: values.sum(dim=-1),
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


def _places(field: str, values: npt.ArrayLike) -> NDArrayF:
    """``N`` nodes, each at three coordinates in metres: an ``(N, 3)`` array of finite numbers."""
    array = _numbers(field, values)
    if array.ndim != 2 or array.shape[1] != 3:
        raise SchemaValidationError(
            f"{field} must have the shape (N, 3), not {array.shape}",
            details={"reason": "invalid_shape", "field": field, "actual_shape": list(array.shape)},
        )
    if not bool(np.isfinite(array).all()):
        raise SchemaValidationError(
            f"{field} must hold finite numbers", details={"reason": "non_finite", "field": field}
        )
    return array


def _speeds(field: str, values: npt.ArrayLike, places: NDArrayF, place_field: str) -> NDArrayF:
    """The velocities of the nodes of ``places``: one row of three finite numbers for each."""
    array = _places(field, values)
    if array.shape != places.shape:
        raise SchemaValidationError(
            f"{field} must have one row for every node of {place_field}, the shape {places.shape},"
            f" not {array.shape}",
            details={"reason": "invalid_shape", "field": field, "actual_shape": list(array.shape)},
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


def _kept(array: Any) -> NDArrayF:
    """A result as the caller receives it: a float64 array that no one can write to."""
    result = np.array(array, dtype=np.float64, copy=None)
    result.setflags(write=False)
    return result


# -- The kernel ------------------------------------------------------------------------------------


def compute_doppler_matrix(
    tx_pos_m: npt.ArrayLike,
    tx_vel_mps: npt.ArrayLike,
    rx_pos_m: npt.ArrayLike,
    rx_vel_mps: npt.ArrayLike,
    carrier_freq_hz: npt.ArrayLike,
    *,
    compute_backend: str | None = None,
) -> DopplerMatrixResult:
    """The Doppler matrix of every ``transmitter -> receiver`` pair, as
    :class:`DopplerMatrixResult` describes.

    ``tx_pos_m`` holds ``N_tx`` transmitters and ``rx_pos_m`` ``N_rx`` receivers, each as ``(N, 3)``
    positions in metres; ``tx_vel_mps`` and ``rx_vel_mps`` hold their velocities in metres per
    second. ``carrier_freq_hz`` is the carrier frequency of every pair.

    What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
    anything is computed, as this module's docstring lists.

    ``compute_backend`` is the compute backend that computes, by its name. Left unset, it is the
    host's.
    """
    transmitters = _places("tx_pos_m", tx_pos_m)
    receivers = _places("rx_pos_m", rx_pos_m)
    transmitter_velocities = _speeds("tx_vel_mps", tx_vel_mps, transmitters, "tx_pos_m")
    receiver_velocities = _speeds("rx_vel_mps", rx_vel_mps, receivers, "rx_pos_m")
    carrier_freq_hz = _number("carrier_freq_hz", carrier_freq_hz)
    if carrier_freq_hz <= 0.0:
        raise SchemaValidationError(
            "carrier_freq_hz must be strictly positive", details={"reason": "invalid_frequency"}
        )

    library = _library(compute_backend)
    with np.errstate(divide="ignore", invalid="ignore"):
        offset = library.enter(receivers)[None, :, :] - library.enter(transmitters)[:, None, :]
        distance_m = library.norm(offset)
        apart = distance_m > 0.0
        # A pair on one spot has no line of sight to measure a velocity along: its unit vector is
        # zero, so it has no radial velocity whatever either of them does.
        length = library.where(apart, distance_m, 1.0)
        line_of_sight = library.where(apart[..., None], offset / length[..., None], 0.0)
        motion = (
            library.enter(receiver_velocities)[None, :, :]
            - library.enter(transmitter_velocities)[:, None, :]
        )
        radial_velocity_mps = library.where(apart, library.sum_last(motion * line_of_sight), 0.0)
        # A zero is written ``0.0`` and never ``-0.0``: adding zero to a result leaves every other
        # number as it is and turns a negative zero into a positive one.
        radial_velocity_mps = radial_velocity_mps + 0.0
        doppler_shift_hz = (-radial_velocity_mps / SPEED_OF_LIGHT_MPS) * carrier_freq_hz + 0.0
        delay_s = distance_m / SPEED_OF_LIGHT_MPS
        phase_rate_rad_s = 2.0 * math.pi * doppler_shift_hz
    return DopplerMatrixResult(
        doppler_shift_hz=_kept(library.leave(doppler_shift_hz)),
        radial_velocity_mps=_kept(library.leave(radial_velocity_mps)),
        delay_s=_kept(library.leave(delay_s)),
        phase_rate_rad_s=_kept(library.leave(phase_rate_rad_s)),
    )
