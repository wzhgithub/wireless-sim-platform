"""The batched ray-AABB kernel: where every one of a set of segments meets every one of a set of
boxes.

The built-in ray caster of a venue (:mod:`plugins_examples.geometry_propagation`) finds what a
segment crosses by testing each body's own shape. Before that, it asks this kernel which bodies
the segment can reach at all: a body is held by a box whose walls lie along the venue's axes, and a
segment that misses the box crosses nothing of the body inside it. One call judges every segment
against every box, which is what a device computes well.

A segment meets a box as the ray caster's own test for a box says: where it is inside the box on
every axis at once, for more than none of the way from its start to its end. Along an axis the
segment does not move, it has to lie within the box; along any other, the part of it inside the
box is found by division. A segment that only touches a box, at a face, an edge or a corner, does
not meet it. A segment of no length meets nothing, wherever it lies.

Every number is float64 on every compute backend. The formula is written once; the compute backend
only names the array library that evaluates it, NumPy or PyTorch.

A compute backend that is not there is never stood in for. ``None`` resolves the host's compute
backend, as every other caller of :func:`wsim.compute.resolve_backend` does. A caller that names a
PyTorch compute backend (``"cuda"`` or ``"torch_cpu"``) on a host that cannot import PyTorch, or
names ``"cuda"`` where PyTorch reports no CUDA, gets
:class:`~wsim.contracts.errors.EngineUnavailableError`: nothing is computed on NumPy in its place.

The segments are judged ``chunk_size`` at a time, so that the arrays the formula needs are as large
as one chunk and not as large as the whole set of segments. The chunk size changes no number of
the result. No clock is read and no random number is drawn: the same arrays give the same result,
however often they are asked and in chunks of any size.
"""

from __future__ import annotations

import importlib
import math
import numbers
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
class AabbArrays:
    """Boxes whose walls lie along the three axes, each as its two corners.

    ``min_m[b]`` and ``max_m[b]`` are the corners of box ``b`` on the near side and on the far
    side, in metres. No coordinate of ``min_m[b]`` is above the one facing it in ``max_m[b]``.
    """

    min_m: NDArrayF
    max_m: NDArrayF


@dataclass(frozen=True)
class RayAabbResult:
    """Where every segment meets every box.

    ``hit[r, b]`` says whether the segment from ``ray_starts_m[r]`` to ``ray_ends_m[r]`` meets box
    ``b``. Where it does, ``t_enter[r, b]`` and ``t_exit[r, b]`` are where the segment is inside
    the box from and until, as fractions of the way from its start to its end: ``t_enter`` is
    ``0.0`` where the segment starts inside the box, and ``t_exit`` is ``1.0`` where it ends
    inside it. Where the segment does not meet the box, both are ``nan``, on every compute backend.
    """

    hit: NDArrayB
    t_enter: NDArrayF
    t_exit: NDArrayF


# -- The array libraries -------------------------------------------------------------------------


@dataclass(frozen=True)
class _ArrayLibrary:
    """One array library as the formula uses it.

    The operators — ``-``, ``/``, the comparisons, ``&``, ``|``, ``~`` and broadcasting — mean the
    same in NumPy and in PyTorch, so the formula is written once. These are the operations the two
    name differently. ``enter`` and ``leave`` move an array in and out of the library, ``least``
    and ``most`` take the least and the greatest value along the last axis, ``any_last`` and
    ``all_last`` ask whether any value along it is set and whether every one is, and ``where``
    keeps an array where a mask is set and writes a number everywhere else.
    """

    enter: Callable[[NDArrayF], Any]
    leave: Callable[[Any], Any]
    minimum: Callable[[Any, Any], Any]
    maximum: Callable[[Any, Any], Any]
    where: Callable[[Any, Any, float], Any]
    least: Callable[[Any], Any]
    most: Callable[[Any], Any]
    any_last: Callable[[Any], Any]
    all_last: Callable[[Any], Any]


_NUMPY = _ArrayLibrary(
    enter=lambda array: array,
    leave=lambda array: array,
    minimum=np.minimum,
    maximum=np.maximum,
    where=np.where,  # keeps the array where the mask is set, and writes the number elsewhere
    least=lambda values: values.min(axis=-1),
    most=lambda values: values.max(axis=-1),
    any_last=lambda mask: mask.any(axis=-1),
    all_last=lambda mask: mask.all(axis=-1),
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
        return torch.tensor(array, dtype=torch.float64, device=device)

    return _ArrayLibrary(
        enter=enter,
        leave=lambda tensor: tensor.cpu().numpy(),
        minimum=torch.minimum,
        maximum=torch.maximum,
        # PyTorch takes a tensor for what it writes where the mask is clear, never a bare number.
        where=lambda mask, array, fill: torch.where(mask, array, torch.full_like(array, fill)),
        least=lambda values: values.amin(dim=-1),
        most=lambda values: values.amax(dim=-1),
        any_last=lambda mask: mask.any(dim=-1),
        all_last=lambda mask: mask.all(dim=-1),
    )


def _library(backend: ComputeBackend | None) -> _ArrayLibrary:
    """The array library that computes for ``backend``: the host's, where none is given."""
    if backend is None:
        backend = resolve_backend()
    return _NUMPY if backend.backend_kind == "numpy" else _pytorch(backend)


# -- What the kernel accepts ---------------------------------------------------------------------


def _floats(values: npt.ArrayLike, shape: tuple[int | str, ...], field: str) -> NDArrayF:
    """``values`` as a float64 array shaped like ``shape``, or ``SchemaValidationError``.

    An ``int`` in ``shape`` is a length to match exactly; a name such as ``"R"`` is any length.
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


def _finite(array: NDArrayF, field: str) -> None:
    """A coordinate that is NaN or infinite lies nowhere and is refused."""
    if not bool(np.isfinite(array).all()):
        raise SchemaValidationError(f"{field} must hold finite numbers", details={"field": field})


def _chunk_size(value: object) -> int:
    """The number of segments judged at a time: a whole number of them, one or more.

    A ``bool`` is not taken for the number it is in Python, and neither is a fraction.
    """
    if isinstance(value, bool) or not isinstance(value, numbers.Integral) or value < 1:
        raise SchemaValidationError(
            f"chunk_size must be an integer of at least 1, not {value!r}",
            details={"field": "chunk_size"},
        )
    return int(value)


# -- The kernel ----------------------------------------------------------------------------------


def _slab(
    library: _ArrayLibrary, start: Any, end: Any, lower: Any, upper: Any
) -> tuple[Any, Any, Any]:
    """Where the segments from ``start`` to ``end`` meet the boxes from ``lower`` to ``upper``.

    ``start`` and ``end`` are ``(R, 1, 3)`` and the two corners of the boxes ``(1, B, 3)``, so that
    every array the formula makes is ``(R, B, 3)``: one value for each segment, each box and each
    axis. What is returned is ``hit``, ``t_enter`` and ``t_exit``, each ``(R, B)``.
    """
    direction = end - start
    # Along an axis a segment moves along, the division below says where it enters the box and
    # where it leaves. Along one it does not move along, the segment has to lie within the box.
    moves = direction != 0.0
    within = (start >= lower) & (start <= upper)
    inside = library.all_last(moves | within)
    # No division is made along an axis the segment does not move along: the box reaches there
    # from before the segment until after it.
    divisor = library.where(moves, direction, 1.0)
    near = library.where(moves, (lower - start) / divisor, -math.inf)
    far = library.where(moves, (upper - start) / divisor, math.inf)
    # A segment is inside the box from the latest of its entrances until the earliest of its exits,
    # and for no longer than the segment lasts.
    entered = library.most(library.minimum(near, far))
    left = library.least(library.maximum(near, far))
    t_enter = library.where(entered > 0.0, entered, 0.0)
    t_exit = library.where(left < 1.0, left, 1.0)
    # A segment of no length lies in a box without meeting it, as the ray caster counts it.
    hit = inside & library.any_last(moves)
    hit = hit & (t_enter < t_exit)
    return (
        hit,
        library.where(hit, t_enter, math.nan),
        library.where(hit, t_exit, math.nan),
    )


def intersect_rays_aabbs(
    ray_starts_m: npt.ArrayLike,
    ray_ends_m: npt.ArrayLike,
    aabbs: AabbArrays,
    *,
    chunk_size: int = 1024,
    backend: ComputeBackend | None = None,
) -> RayAabbResult:
    """Where every segment meets every axis-aligned box.

    ``ray_starts_m`` and ``ray_ends_m`` are the ends of ``R`` segments, ``(R, 3)`` arrays in
    metres; ``aabbs`` holds ``B`` boxes as their two corners. Each segment is judged against each
    box, ``chunk_size`` segments at a time.

    The result holds ``hit``, ``t_enter`` and ``t_exit``, each ``(R, B)``, as
    :class:`RayAabbResult` describes. A segment that meets no box, and a scene with no box or no
    segment, is no error: the arrays are empty and of the shapes the result always has.

    Every coordinate must be a finite number, each array must have its shape, and no coordinate of
    ``min_m`` may be above the one facing it in ``max_m``: a segment through a point that is NaN
    lies nowhere, and would meet boxes a hundred metres away. ``chunk_size`` must be an integer of
    at least ``1``. Anything else is refused with ``SchemaValidationError``, and the arrays the
    caller gave are not touched.

    ``backend`` is the compute backend that computes. Left unset, it is the host's.
    """
    chunk = _chunk_size(chunk_size)
    starts = _floats(ray_starts_m, ("R", 3), "ray_starts_m")
    ends = _floats(ray_ends_m, starts.shape, "ray_ends_m")
    if not isinstance(aabbs, AabbArrays):
        raise SchemaValidationError(
            f"aabbs must be AabbArrays, not {type(aabbs).__name__}", details={"field": "aabbs"}
        )
    lower = _floats(aabbs.min_m, ("B", 3), "aabbs.min_m")
    upper = _floats(aabbs.max_m, lower.shape, "aabbs.max_m")
    for field, array in (
        ("ray_starts_m", starts),
        ("ray_ends_m", ends),
        ("aabbs.min_m", lower),
        ("aabbs.max_m", upper),
    ):
        _finite(array, field)
    if bool((lower > upper).any()):
        raise SchemaValidationError(
            "aabbs.min_m must not be above aabbs.max_m on any axis", details={"field": "aabbs"}
        )
    rays, count = starts.shape[0], lower.shape[0]
    hit = np.empty((rays, count), dtype=np.bool_)
    t_enter, t_exit = (np.empty((rays, count), dtype=np.float64) for _ in range(2))

    library = _library(backend)
    if rays == 0 or count == 0:
        return RayAabbResult(hit, t_enter, t_exit)
    boxes_lower, boxes_upper = library.enter(lower[None, :, :]), library.enter(upper[None, :, :])
    # NumPy would warn where a difference or a quotient of two finite numbers overflows.
    with np.errstate(over="ignore"):
        for first in range(0, rays, chunk):
            rows = slice(first, first + chunk)
            met, enter, leave = _slab(
                library,
                library.enter(starts[rows, None, :]),
                library.enter(ends[rows, None, :]),
                boxes_lower,
                boxes_upper,
            )
            hit[rows] = np.asarray(library.leave(met), dtype=np.bool_)
            t_enter[rows] = library.leave(enter)
            t_exit[rows] = library.leave(leave)
    return RayAabbResult(hit, t_enter, t_exit)
