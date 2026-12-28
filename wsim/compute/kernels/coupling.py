"""The batched ``Interference Coupling`` kernel: pairwise geometry, band overlap and pruning.

The channel authority of the reference engine computes the geometry and the band overlaps of its
coupling snapshot with this module. Everything is four pure tensor functions, each a function of
the arrays and the thresholds it is given: no clock, no random source, no global state and, as
ADR-0004 requires of the pruning, no ``Logical Link`` graph.

Every number is float64 on every compute backend. Each formula is written once; the compute
backend only names the array library that evaluates it, NumPy or PyTorch.

A compute backend that is not there is never stood in for. ``None`` resolves the host's compute
backend, as every other caller of :func:`wsim.compute.resolve_backend` does. A caller that names a
PyTorch compute backend (``"cuda"`` or ``"torch_cpu"``) on a host that cannot import PyTorch, or
names ``"cuda"`` where PyTorch reports no CUDA, gets
:class:`~wsim.contracts.errors.EngineUnavailableError`: nothing is computed on NumPy in its place.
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

NDArrayF = npt.NDArray[np.float64]
NDArrayB = npt.NDArray[np.bool_]


@dataclass(frozen=True)
class PairwiseGeometry:
    """Where every receiver stands as seen from every source.

    ``offsets_m[src, dst]`` is the position of receiver ``dst`` less that of source ``src``, and
    ``distance_m[src, dst]`` is its Euclidean length.
    """

    offsets_m: NDArrayF
    distance_m: NDArrayF


@dataclass(frozen=True)
class BandOverlapResult:
    """The band a source and a receiver share, for every ordered pair.

    Where they share one, ``low_hz`` and ``high_hz`` are its edges and ``overlap_hz`` its width.
    Where they share none, ``overlapping`` is ``False`` and the three numbers are ``0.0``.
    """

    low_hz: NDArrayF
    high_hz: NDArrayF
    overlap_hz: NDArrayF
    overlapping: NDArrayB


# -- The array libraries -------------------------------------------------------------------------


@dataclass(frozen=True)
class _ArrayLibrary:
    """One array library as the formulas use it.

    The operators — ``-``, ``+``, ``*``, the comparisons, ``&``, indexing and broadcasting — mean
    the same in NumPy and in PyTorch, so every formula below is written once. These are the few
    operations the two name differently, with ``enter`` and ``leave`` moving an array in and out.
    """

    enter: Callable[[NDArrayF], Any]
    leave: Callable[[Any], Any]
    norm: Callable[[Any], Any]
    maximum: Callable[[Any, Any], Any]
    minimum: Callable[[Any, Any], Any]
    where: Callable[[Any, Any, float], Any]
    log10: Callable[[Any], Any]


_NUMPY = _ArrayLibrary(
    enter=lambda array: array,
    leave=lambda array: array,
    norm=lambda offsets: np.linalg.norm(offsets, axis=-1),
    maximum=np.maximum,
    minimum=np.minimum,
    where=lambda mask, array, fill: np.where(mask, array, fill),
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
        return torch.tensor(
            array,
            dtype=torch.bool if array.dtype == np.bool_ else torch.float64,
            device=device,
        )

    return _ArrayLibrary(
        enter=enter,
        leave=lambda tensor: tensor.cpu().numpy(),
        norm=lambda offsets: torch.linalg.vector_norm(offsets, dim=-1),
        maximum=torch.maximum,
        minimum=torch.minimum,
        where=lambda mask, array, fill: torch.where(mask, array, torch.full_like(array, fill)),
        log10=torch.log10,
    )


def _library(backend: ComputeBackend | None) -> _ArrayLibrary:
    """The array library that computes for ``backend``: the host's, where none is given."""
    if backend is None:
        backend = resolve_backend()
    return _NUMPY if backend.backend_kind == "numpy" else _pytorch(backend)


# -- What the kernel accepts ---------------------------------------------------------------------


def _floats(values: npt.ArrayLike, shape: tuple[int | str, ...], field: str) -> NDArrayF:
    """``values`` as a float64 array shaped like ``shape``, or ``SchemaValidationError``.

    An ``int`` in ``shape`` is a length to match exactly; a name such as ``"N"`` is any length.
    """
    try:
        array = np.asarray(values, dtype=np.float64)
    except (TypeError, ValueError) as error:
        raise SchemaValidationError(
            f"{field} must hold numbers", details={"field": field}
        ) from error
    if array.ndim != len(shape) or any(
        isinstance(want, int) and got != want for got, want in zip(array.shape, shape, strict=True)
    ):
        wanted = "(" + ", ".join(str(want) for want in shape) + ")"
        raise SchemaValidationError(
            f"{field} must have shape {wanted}, not {array.shape}",
            details={
                "field": field,
                "expected_shape": list(shape),
                "actual_shape": list(array.shape),
            },
        )
    return array


def _threshold(value: float, field: str) -> float:
    """A threshold that is a finite number: anything else is refused."""
    if not np.isfinite(_floats(value, (), field)):
        raise SchemaValidationError(
            f"{field} must be a finite number, not {value!r}", details={"field": field}
        )
    return float(value)


# -- The kernel ----------------------------------------------------------------------------------


def _in_band(
    library: _ArrayLibrary, tx_psd: Any, coupling_db: Any, rx_gain_db: Any, overlap_hz: Any
) -> tuple[Any, Any]:
    """Whether each pair shares band, and the power the shared band carries where it does.

    The power is ``nan`` where a pair shares no band, as a sum with the logarithm of nothing is.
    """
    shared = overlap_hz > 0.0
    integrated = 10.0 * library.log10(library.where(shared, overlap_hz, math.nan))
    return shared, tx_psd[:, None] + coupling_db + rx_gain_db + integrated


def pairwise_geometry(
    source_positions_m: npt.ArrayLike,
    receiver_positions_m: npt.ArrayLike,
    *,
    backend: ComputeBackend | None = None,
) -> PairwiseGeometry:
    """Offsets and distances between every ``source -> receiver`` pair of positions.

    Positions are ``(N, 3)`` arrays in metres. A source and a receiver at the same position are
    ``[0, 0, 0]`` apart, never ``nan``. Any other shape, or anything that is not numbers, is
    refused with ``SchemaValidationError``.
    """
    sources = _floats(source_positions_m, ("N", 3), "source_positions_m")
    receivers = _floats(receiver_positions_m, ("N", 3), "receiver_positions_m")
    library = _library(backend)
    source, receiver = library.enter(sources), library.enter(receivers)
    offsets_m = receiver[None, :, :] - source[:, None, :]
    return PairwiseGeometry(
        offsets_m=np.asarray(library.leave(offsets_m), dtype=np.float64),
        distance_m=np.asarray(library.leave(library.norm(offsets_m)), dtype=np.float64),
    )


def compute_band_overlap(
    src_centers_hz: npt.ArrayLike,
    src_bandwidths_hz: npt.ArrayLike,
    dst_centers_hz: npt.ArrayLike,
    dst_bandwidths_hz: npt.ArrayLike,
    *,
    backend: ComputeBackend | None = None,
) -> BandOverlapResult:
    """The band every source shares with every receiver.

    A radio occupies ``[center - bandwidth / 2, center + bandwidth / 2)``. Bands that are
    disjoint, or that merely touch at one edge, share nothing: two bands of zero width share
    nothing with anyone.

    Each bandwidths array must be non-negative and as long as its centres' array. Anything else
    is refused with ``SchemaValidationError``.
    """
    src_centers = _floats(src_centers_hz, ("S",), "src_centers_hz")
    src_widths = _floats(src_bandwidths_hz, src_centers.shape, "src_bandwidths_hz")
    dst_centers = _floats(dst_centers_hz, ("R",), "dst_centers_hz")
    dst_widths = _floats(dst_bandwidths_hz, dst_centers.shape, "dst_bandwidths_hz")
    for field, widths in (("src_bandwidths_hz", src_widths), ("dst_bandwidths_hz", dst_widths)):
        if not (widths >= 0.0).all():
            raise SchemaValidationError(f"{field} must not be negative", details={"field": field})
    library = _library(backend)
    source_low = library.enter(src_centers - src_widths / 2.0)
    source_high = library.enter(src_centers + src_widths / 2.0)
    receiver_low = library.enter(dst_centers - dst_widths / 2.0)
    receiver_high = library.enter(dst_centers + dst_widths / 2.0)
    low_hz = library.maximum(source_low[:, None], receiver_low[None, :])
    high_hz = library.minimum(source_high[:, None], receiver_high[None, :])
    overlapping = high_hz > low_hz
    low_hz = library.where(overlapping, low_hz, 0.0)
    high_hz = library.where(overlapping, high_hz, 0.0)
    return BandOverlapResult(
        low_hz=np.asarray(library.leave(low_hz), dtype=np.float64),
        high_hz=np.asarray(library.leave(high_hz), dtype=np.float64),
        overlap_hz=np.asarray(library.leave(high_hz - low_hz), dtype=np.float64),
        overlapping=np.asarray(library.leave(overlapping), dtype=np.bool_),
    )


def compute_in_band_power_dbm(
    tx_psd_dbm_hz: npt.ArrayLike,
    coupling_db: npt.ArrayLike,
    rx_gain_db: npt.ArrayLike,
    overlap_hz: npt.ArrayLike,
    *,
    backend: ComputeBackend | None = None,
) -> NDArrayF:
    """Power in dBm a receiver gets from a transmitter through the band they share.

    ``tx_psd_dbm_hz`` is per source, ``[S]``; ``coupling_db``, ``rx_gain_db`` and ``overlap_hz``
    are per pair, ``[S, R]``. The power is the transmit PSD shifted by the coupling and the
    receive gain and integrated over the overlap:
    ``tx_psd + coupling + rx_gain + 10 * log10(overlap_hz)``.

    A pair with ``overlap_hz <= 0`` gets ``-inf``. Where the band is shared, a non-finite coupling
    gives what the sum gives: ``-inf``, or ``nan``.
    """
    coupling = _floats(coupling_db, ("S", "R"), "coupling_db")
    shape = coupling.shape
    tx_psd = _floats(tx_psd_dbm_hz, (shape[0],), "tx_psd_dbm_hz")
    rx_gain = _floats(rx_gain_db, shape, "rx_gain_db")
    overlap = _floats(overlap_hz, shape, "overlap_hz")
    library = _library(backend)
    # NumPy would warn where the sums meet ``inf`` or ``nan``; PyTorch never does.
    with np.errstate(divide="ignore", invalid="ignore"):
        shared, carried = _in_band(
            library,
            library.enter(tx_psd),
            library.enter(coupling),
            library.enter(rx_gain),
            library.enter(overlap),
        )
        power = library.where(shared, carried, -math.inf)
    return np.asarray(library.leave(power), dtype=np.float64)


def coupling_prune_mask(
    candidate: npt.ArrayLike,
    overlap_hz: npt.ArrayLike,
    tx_psd_dbm_hz: npt.ArrayLike,
    noise_dbm: npt.ArrayLike,
    coupling_db: npt.ArrayLike,
    rx_gain_db: npt.ArrayLike,
    distance_m: npt.ArrayLike,
    *,
    min_i_over_n_db: float,
    min_rx_interference_dbm: float | None = None,
    max_distance_m: float | None = None,
    backend: ComputeBackend | None = None,
) -> NDArrayB:
    """Which candidate ``(transmitter, receiver)`` pairs are ``Interference Coupling`` s.

    A pair is kept when all of these hold:

    * it is a ``candidate``;
    * the two share band: ``overlap_hz > 0``;
    * its in-band power over the receiver's noise reaches ``min_i_over_n_db``;
    * where ``min_rx_interference_dbm`` is given, its in-band power reaches that floor;
    * where ``max_distance_m`` is given, the pair is no farther apart than that.

    A comparison with ``nan`` on either side keeps nothing, so a pair with a non-finite coupling
    is pruned however low the thresholds are.

    The rules read physics alone. Whether a ``Logical Link`` joins the two radios is not an input
    and prunes nothing (ADR-0004): a co-channel transmitter linked to nobody still interferes.

    ``tx_psd_dbm_hz`` is per transmitter, ``[S]``; ``noise_dbm`` per receiver, ``[R]``; the other
    arrays are per pair, ``[S, R]``. A threshold must be a finite number and ``max_distance_m``
    must not be negative; anything else is refused with ``SchemaValidationError``.
    """
    coupling = _floats(coupling_db, ("S", "R"), "coupling_db")
    shape = coupling.shape
    candidate = _floats(candidate, shape, "candidate").astype(np.bool_)
    overlap = _floats(overlap_hz, shape, "overlap_hz")
    tx_psd = _floats(tx_psd_dbm_hz, (shape[0],), "tx_psd_dbm_hz")
    noise = _floats(noise_dbm, (shape[1],), "noise_dbm")
    rx_gain = _floats(rx_gain_db, shape, "rx_gain_db")
    distance = _floats(distance_m, shape, "distance_m")
    i_over_n = _threshold(min_i_over_n_db, "min_i_over_n_db")
    floor = (
        None
        if min_rx_interference_dbm is None
        else _threshold(min_rx_interference_dbm, "min_rx_interference_dbm")
    )
    reach = None if max_distance_m is None else _threshold(max_distance_m, "max_distance_m")
    if reach is not None and reach < 0.0:
        raise SchemaValidationError(
            "max_distance_m must not be negative", details={"field": "max_distance_m"}
        )
    library = _library(backend)
    # NumPy would warn where the sums meet ``inf`` or ``nan``; PyTorch never does.
    with np.errstate(divide="ignore", invalid="ignore"):
        shared, carried = _in_band(
            library,
            library.enter(tx_psd),
            library.enter(coupling),
            library.enter(rx_gain),
            library.enter(overlap),
        )
        keep = library.enter(candidate) & shared
        keep &= carried - library.enter(noise)[None, :] >= i_over_n
        if floor is not None:
            keep &= carried >= floor
        if reach is not None:
            keep &= library.enter(distance) <= reach
    return np.asarray(library.leave(keep), dtype=np.bool_)
