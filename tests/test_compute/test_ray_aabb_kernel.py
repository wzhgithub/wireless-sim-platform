"""The batched ray-AABB kernel (seam: ``wsim.compute.kernels.ray_aabb``) and the broad phase it
gives the built-in ray caster (seams: ``trace_ray_occlusion``, ``GeometryPropagationMaterializer``).

The kernel is judged against a reference written here in plain Python, segment by segment and
axis by axis: the slab method as the built-in ray caster's own test for a box states it. A segment
that does not move along an axis has to lie within the box on that axis, and one that only touches
the box does not cross it. The ray caster itself (:mod:`plugins_examples.geometry_propagation`)
agrees with the kernel on every segment cast at an axis-aligned box.

The caster's broad phase decides nothing about what a segment crosses: it only sets aside the
bodies whose bounds the segment misses, and each body left is tested by its own shape. So a caster
from which nothing is set aside, and one from which everything is, bound what the real caster
does. The first is the reference for every segment of seeded venues of turned boxes, turned
cylinders and concave polygons — among them segments that graze a body within a rounding error,
and segments that pass through the notch of a concave polygon.

Six properties of the kernel, each a falsifiable sentence, and the tests that hold it:

* State — finite float64 endpoints ``(R, 3)`` and boxes ``(B, 3)`` with ``min_m <= max_m``, and an
  integer ``chunk_size >= 1``: the tests under *What the kernel accepts*.
* Transitions — segments of every orientation, boxes behind, overlapping, inside and beyond,
  segments of no length, and every chunk size: ``test_kernel_where_a_segment_meets_a_box`` and
  ``test_kernel_the_chunk_size_changes_nothing``.
* Preconditions — a wrong shape, an inverted box, a coordinate that is not finite or a chunk size
  that is not a positive integer is refused with ``SchemaValidationError``, and the caller's
  arrays are left as they were: ``test_kernel_what_cannot_be_computed_with_is_refused``,
  ``test_kernel_a_coordinate_that_is_not_a_finite_number_is_refused`` and
  ``test_kernel_a_refusal_leaves_the_caller_s_arrays_as_they_were``.
* Postconditions — shapes ``(R, B)``; a segment of no length hits nothing; where a pair hits,
  ``t_enter < t_exit`` inside ``[0, 1]``: ``test_kernel_postconditions_hold_on_every_pair``.
* Invariants — the chunk size changes nothing; a segment cast backwards meets the same boxes; the
  reference agrees on every pair of a seeded scene: the three tests of those names.
* Liveness — n/a: the kernel is a pure function of its arrays, and ends after
  ``ceil(R / chunk_size)`` steps.

Nothing here depends on the machine. Where a number is judged, the kernel is given the NumPy
compute backend by name, so a host with a GPU runs the same assertions. PyTorch is imported by one
parity test alone, which skips where it is not installed; the stand-ins for it only show the
kernel refusing a compute backend that is not there.
"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import numpy as np
import numpy.typing as npt
import pyarrow.parquet as pq
import pytest

import plugins_examples.geometry_propagation as geometry
import wsim.compute.kernels.ray_aabb as ray_aabb
from plugins_examples.geometry_propagation import (
    METHOD_METADATA_KEY,
    OCCLUSIONS_METADATA_KEY,
    GeometryPropagationMaterializer,
    RayOcclusionResult,
    trace_ray_occlusion,
)
from wsim.compute import ComputeBackend, ComputeBackendKind, resolve_backend
from wsim.compute.kernels.ray_aabb import AabbArrays, RayAabbResult, intersect_rays_aabbs
from wsim.contracts import MaterializedIrKind, VenueObstacle
from wsim.contracts.errors import EngineUnavailableError, SchemaValidationError
from wsim.materializer import read_ir_parquet

#: What a result may differ from a reference by, in absolute terms.
TOLERANCE = 1e-12
Point = Sequence[float]
Array = npt.NDArray[Any]


def backend_of(kind: ComputeBackendKind, device: str = "cpu") -> ComputeBackend:
    """A compute backend named by the test, whatever the host would resolve to."""
    return ComputeBackend(
        backend_kind=kind,
        device=device,
        gpu_model=None,
        cuda_version=None,
        torch_version=None,
        numpy_version=np.__version__,
        fallback_reason=None if kind == "cuda" else "named by the test",
        deterministic_flags={},
        cache_tag=f"{kind}:test",
    )


NUMPY = backend_of("numpy")
#: The two compute backends that compute with PyTorch.
PYTORCH = [backend_of("torch_cpu"), backend_of("cuda", "cuda:0")]


def points(*rows: Sequence[float]) -> Array:
    """The rows as a float64 array, one ``(x, y, z)`` position a row."""
    return np.asarray(rows, dtype=np.float64).reshape(-1, 3)


def boxes(lower: Sequence[Sequence[float]], upper: Sequence[Sequence[float]]) -> AabbArrays:
    """Boxes from the corners on the near side and those on the far side, one box a row."""
    return AabbArrays(min_m=points(*lower), max_m=points(*upper))


#: One box, from ``(1, 1, 1)`` to ``(3, 3, 3)``: every number around it is exact in float64.
THE_BOX = boxes([(1.0, 1.0, 1.0)], [(3.0, 3.0, 3.0)])
STARTS = points((0.0, 2.0, 2.0), (0.0, 2.0, 2.0), (0.0, 5.0, 2.0))
ENDS = points((4.0, 2.0, 2.0), (2.0, 5.0, 2.0), (4.0, 5.0, 2.0))


def one(start: Point, end: Point, box: AabbArrays = THE_BOX) -> RayAabbResult:
    """The segment from ``start`` to ``end`` against ``box``, by the NumPy compute backend."""
    return intersect_rays_aabbs(points(start), points(end), box, backend=NUMPY)


def rows_of(values: Array) -> list[list[Any]]:
    """An ``(R, B)`` array as a list of rows of plain Python values."""
    return [[value.item() for value in row] for row in values]


# -- The reference: the slab method in plain Python ----------------------------------------------


def slab(start: Point, end: Point, lower: Point, upper: Point) -> tuple[bool, float, float]:
    """Where the segment from ``start`` to ``end`` meets the box from ``lower`` to ``upper``.

    Axis by axis, as the ray caster tests a box: a segment that does not move along an axis has to
    lie within the box on it; along any other, the part of it inside the slab is found by division.
    A segment meets the box where it is inside every slab at once, for more than none of the way. A
    segment of no length meets nothing, wherever it lies.
    """
    if all(near == far for near, far in zip(start, end, strict=True)):
        return False, math.nan, math.nan
    enter, leave = 0.0, 1.0
    for axis in range(3):
        step = end[axis] - start[axis]
        if step == 0.0:
            if not lower[axis] <= start[axis] <= upper[axis]:
                return False, math.nan, math.nan
            continue
        near = (lower[axis] - start[axis]) / step
        far = (upper[axis] - start[axis]) / step
        enter = max(enter, min(near, far))
        leave = min(leave, max(near, far))
        if enter >= leave:
            return False, math.nan, math.nan
    return True, enter, leave


def assert_same_spans(actual: RayAabbResult, expected: RayAabbResult, *, what: str) -> None:
    """Two results say the same of every pair: the same hits; where a pair hits, the same two
    numbers within the parity bound; where it does not, ``nan`` in both."""
    np.testing.assert_array_equal(actual.hit, expected.hit, err_msg=what)
    hit = actual.hit
    for name, values, wanted in (
        ("t_enter", actual.t_enter, expected.t_enter),
        ("t_exit", actual.t_exit, expected.t_exit),
    ):
        np.testing.assert_allclose(
            values[hit], wanted[hit], rtol=0.0, atol=TOLERANCE, err_msg=f"{what}: {name}"
        )
        assert bool(np.isnan(values[~hit]).all()), f"{what}: {name} is not nan where nothing hits"
        assert bool(np.isnan(wanted[~hit]).all()), f"{what}: {name} of the expected is not nan"


def assert_typed(result: RayAabbResult, shape: tuple[int, int]) -> None:
    """A result of ``shape``, of the three types the kernel always gives."""
    assert result.hit.shape == result.t_enter.shape == result.t_exit.shape == shape
    assert result.hit.dtype == np.bool_
    assert result.t_enter.dtype == result.t_exit.dtype == np.float64


# -- What the kernel accepts ---------------------------------------------------------------------


def test_kernel_no_segment_gives_no_row_of_the_types_the_result_always_has(
    recwarn: pytest.WarningsRecorder,
) -> None:
    starts, ends = points()[0:0], points()[0:0]

    result = intersect_rays_aabbs(starts, ends, THE_BOX, backend=NUMPY)

    assert_typed(result, (0, 1))
    assert len(recwarn) == 0


def test_kernel_no_box_gives_no_column_of_the_types_the_result_always_has(
    recwarn: pytest.WarningsRecorder,
) -> None:
    result = intersect_rays_aabbs(STARTS, ENDS, boxes([], []), backend=NUMPY)

    assert_typed(result, (3, 0))
    assert len(recwarn) == 0


def test_kernel_nothing_at_all_gives_a_result_of_no_size(recwarn: pytest.WarningsRecorder) -> None:
    starts = np.empty((0, 3), dtype=np.float64)

    result = intersect_rays_aabbs(starts, starts, boxes([], []), backend=NUMPY)

    assert_typed(result, (0, 0))
    assert len(recwarn) == 0


def with_chunk_size(chunk_size: Any) -> RayAabbResult:
    """The kernel asked for ``chunk_size``, whatever kind of value it is."""
    return intersect_rays_aabbs(STARTS, ENDS, THE_BOX, chunk_size=chunk_size)


REFUSED: dict[str, Callable[[], RayAabbResult]] = {
    "chunk_size 0": lambda: with_chunk_size(0),
    "chunk_size -1": lambda: with_chunk_size(-1),
    "chunk_size True": lambda: with_chunk_size(True),
    "chunk_size False": lambda: with_chunk_size(False),
    "chunk_size 1.5": lambda: with_chunk_size(1.5),
    "chunk_size None": lambda: with_chunk_size(None),
    "chunk_size of a word": lambda: with_chunk_size("7"),
    "starts that are one point": lambda: intersect_rays_aabbs((0.0, 2.0, 2.0), ENDS, THE_BOX),
    "starts of two coordinates": lambda: intersect_rays_aabbs(np.zeros((2, 2)), ENDS, THE_BOX),
    "starts of four coordinates": lambda: intersect_rays_aabbs(np.zeros((3, 4)), ENDS, THE_BOX),
    "starts with a third axis": lambda: intersect_rays_aabbs(np.zeros((3, 1, 3)), ENDS, THE_BOX),
    "starts of no axis": lambda: intersect_rays_aabbs(5.0, ENDS, THE_BOX),
    "ends for another number of segments": lambda: intersect_rays_aabbs(STARTS, ENDS[:2], THE_BOX),
    "ends that are not numbers": lambda: intersect_rays_aabbs(
        STARTS, cast(Any, np.full((3, 3), "lossless")), THE_BOX
    ),
    "boxes as a pair of arrays": lambda: intersect_rays_aabbs(
        STARTS, ENDS, cast(AabbArrays, (THE_BOX.min_m, THE_BOX.max_m))
    ),
    "boxes that are nothing": lambda: intersect_rays_aabbs(STARTS, ENDS, cast(AabbArrays, None)),
    "min_m of two coordinates": lambda: intersect_rays_aabbs(
        STARTS, ENDS, AabbArrays(np.zeros((1, 2)), np.ones((1, 3)))
    ),
    "max_m of two coordinates": lambda: intersect_rays_aabbs(
        STARTS, ENDS, AabbArrays(np.zeros((1, 3)), np.ones((1, 2)))
    ),
    "max_m for another number of boxes": lambda: intersect_rays_aabbs(
        STARTS, ENDS, AabbArrays(np.zeros((1, 3)), np.ones((2, 3)))
    ),
    "a box above itself on x": lambda: intersect_rays_aabbs(
        STARTS, ENDS, boxes([(4.0, 0.0, 0.0)], [(3.0, 1.0, 1.0)])
    ),
    "a box above itself on y": lambda: intersect_rays_aabbs(
        STARTS, ENDS, boxes([(0.0, 4.0, 0.0)], [(1.0, 3.0, 1.0)])
    ),
    "a box above itself on z": lambda: intersect_rays_aabbs(
        STARTS, ENDS, boxes([(0.0, 0.0, 4.0)], [(1.0, 1.0, 3.0)])
    ),
}


@pytest.mark.parametrize("what", sorted(REFUSED))
def test_kernel_what_cannot_be_computed_with_is_refused(what: str) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        REFUSED[what]()

    assert refused.value.http_status == 400


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("field", ["ray_starts_m", "ray_ends_m", "min_m", "max_m"])
def test_kernel_a_coordinate_that_is_not_a_finite_number_is_refused(
    field: str, value: float
) -> None:
    arrays = {
        "ray_starts_m": STARTS.copy(),
        "ray_ends_m": ENDS.copy(),
        "min_m": THE_BOX.min_m.copy(),
        "max_m": THE_BOX.max_m.copy(),
    }
    arrays[field][0, 1] = value

    with pytest.raises(SchemaValidationError, match=field):
        intersect_rays_aabbs(
            arrays["ray_starts_m"],
            arrays["ray_ends_m"],
            AabbArrays(arrays["min_m"], arrays["max_m"]),
        )


def test_kernel_a_refusal_leaves_the_caller_s_arrays_as_they_were() -> None:
    starts, ends, lower, upper = (
        STARTS.copy(),
        ENDS.copy(),
        THE_BOX.min_m.copy(),
        THE_BOX.max_m.copy(),
    )
    kept = [array.tobytes() for array in (starts, ends, lower, upper)]

    intersect_rays_aabbs(starts, ends, AabbArrays(lower, upper), chunk_size=2, backend=NUMPY)
    for chunk_size in (0, -1, True, 1.5):
        with pytest.raises(SchemaValidationError):
            with_chunk_size(chunk_size)
    with pytest.raises(SchemaValidationError):
        intersect_rays_aabbs(starts, ends, AabbArrays(upper, lower), backend=NUMPY)  # inverted

    assert [array.tobytes() for array in (starts, ends, lower, upper)] == kept


def test_kernel_a_box_may_be_as_flat_as_a_slab() -> None:
    """``min_m == max_m`` on an axis leaves a slab. A segment moving along the other axes crosses
    it where it lies within the slab, as the caster counts a segment on the face of a box."""

    plate = boxes([(1.0, 1.0, 2.0)], [(3.0, 3.0, 2.0)])

    through, beside = (
        one((0.0, 2.0, 2.0), (4.0, 2.0, 2.0), plate),
        one((0.0, 5.0, 2.0), (4.0, 5.0, 2.0), plate),
    )
    assert rows_of(through.hit) == [[True]]
    assert rows_of(through.t_enter) == [[0.25]] and rows_of(through.t_exit) == [[0.75]]
    assert rows_of(beside.hit) == [[False]]


def test_kernel_boxes_given_as_lists_are_read_as_the_arrays_they_hold() -> None:
    result = intersect_rays_aabbs(
        [[0.0, 2.0, 2.0]],
        [[4.0, 2.0, 2.0]],
        AabbArrays(cast(Any, [[1.0, 1.0, 1.0]]), cast(Any, [[3.0, 3.0, 3.0]])),
        backend=NUMPY,
    )

    assert rows_of(result.hit) == [[True]]


# -- Where a segment meets a box ------------------------------------------------------------------

#: A segment from ``start`` to ``end`` against ``THE_BOX``, what the slab method makes of it, and
#: what the segment is. ``None`` is ``nan``, the number of a pair that does not meet.
Case = tuple[Point, Point, bool, float | None, float | None, str]
CASES: tuple[Case, ...] = (
    ((0.0, 2.0, 2.0), (4.0, 2.0, 2.0), True, 0.25, 0.75, "through the middle, along x"),
    ((4.0, 2.0, 2.0), (0.0, 2.0, 2.0), True, 0.25, 0.75, "through the middle, backwards"),
    ((2.0, 0.0, 2.0), (2.0, 4.0, 2.0), True, 0.25, 0.75, "through the middle, along y"),
    ((0.0, 0.0, 0.0), (4.0, 4.0, 4.0), True, 0.25, 0.75, "along a diagonal"),
    ((0.0, 5.0, 2.0), (4.0, 5.0, 2.0), False, None, None, "clear of the box"),
    ((1.5, 2.0, 2.0), (4.0, 2.0, 2.0), True, 0.0, 0.6, "from inside the box, going out"),
    ((0.0, 2.0, 2.0), (2.5, 2.0, 2.0), True, 0.4, 1.0, "from outside, ending inside the box"),
    ((1.5, 1.5, 1.5), (2.5, 2.5, 2.5), True, 0.0, 1.0, "inside the box from end to end"),
    ((2.0, 2.0, 2.0), (2.0, 2.0, 2.0), False, None, None, "of no length, inside the box"),
    ((5.0, 5.0, 5.0), (5.0, 5.0, 5.0), False, None, None, "of no length, outside the box"),
    ((0.0, 2.0, 2.0), (1.0, 2.0, 2.0), False, None, None, "ending on the near face"),
    ((3.0, 2.0, 2.0), (5.0, 2.0, 2.0), False, None, None, "setting out from the far face"),
    ((2.0, 0.0, 2.0), (2.0, 2.0, 0.0), False, None, None, "touching an edge and no more"),
    ((2.0, 2.0, 0.0), (4.0, 0.0, 2.0), False, None, None, "touching a corner and no more"),
    ((0.0, 2.0, 3.0), (4.0, 2.0, 3.0), True, 0.25, 0.75, "in the plane of the top face"),
    ((0.0, 2.0, 3.5), (4.0, 2.0, 3.5), False, None, None, "above the top face"),
    ((4.0, 2.0, 2.0), (6.0, 2.0, 2.0), False, None, None, "a box behind the start"),
    ((-2.0, 2.0, 2.0), (0.0, 2.0, 2.0), False, None, None, "a box beyond the end"),
    ((0.0, 2.0, 2.0), (0.5, 2.0, 2.0), False, None, None, "stopping short of the box"),
    ((-0.0, 2.0, 2.0), (4.0, 2.0, 2.0), True, 0.25, 0.75, "from a coordinate of negative zero"),
)


def the_case(case: Case) -> str:
    """The name of a case: what its segment is."""
    return case[-1]


@pytest.mark.parametrize("case", CASES, ids=the_case)
def test_kernel_where_a_segment_meets_a_box(case: Case) -> None:
    """The cases of the box from ``(1, 1, 1)`` to ``(3, 3, 3)``, each worked out by hand."""
    start, end, hit, enter, leave, what = case

    result = one(start, end)

    assert rows_of(result.hit) == [[hit]], what
    if hit:
        assert rows_of(result.t_enter) == [[pytest.approx(enter, abs=TOLERANCE, rel=0.0)]], what
        assert rows_of(result.t_exit) == [[pytest.approx(leave, abs=TOLERANCE, rel=0.0)]], what
    else:
        assert [math.isnan(value) for value in rows_of(result.t_enter)[0]] == [True], what
        assert [math.isnan(value) for value in rows_of(result.t_exit)[0]] == [True], what


# -- Seeded scenes -------------------------------------------------------------------------------


def scene(
    seed: int, rays: int, count: int, *, exact: bool = False
) -> tuple[Array, Array, AabbArrays]:
    """``rays`` segments and ``count`` boxes, drawn from a seed.

    Every third segment is special: one that does not move at all, one that moves along a single
    axis, or one that starts on a corner of a box, exactly, so that it touches it or grazes it.
    With ``exact``, the corners of every box are multiples of a quarter metre, so that its centre
    and its size are exact too.
    """
    rng = np.random.default_rng(seed)
    centres = np.asarray(rng.uniform(-4.0, 4.0, (count, 3)), dtype=np.float64)
    half = np.asarray(rng.uniform(0.25, 2.0, (count, 3)), dtype=np.float64)
    if exact:
        centres, half = np.round(centres * 4.0) / 4.0, (np.round(half * 4.0) + 1.0) / 4.0
    starts = np.asarray(rng.uniform(-6.0, 6.0, (rays, 3)), dtype=np.float64)
    ends = np.asarray(rng.uniform(-6.0, 6.0, (rays, 3)), dtype=np.float64)
    signs = np.asarray(
        [[-1.0, -1.0, -1.0], [1.0, 1.0, 1.0], [-1.0, 1.0, 1.0], [1.0, -1.0, -1.0]],
        dtype=np.float64,
    )
    corners = centres[:, None, :] + signs[None, :, :] * half[:, None, :]
    for ray in range(rays):
        if ray % 3 == 0:
            ends[ray] = starts[ray]  # of no length
        elif ray % 3 == 1:
            ends[ray], ends[ray, int(rng.integers(0, 3))] = starts[ray], rng.uniform(-6.0, 6.0)
        else:
            starts[ray] = corners[int(rng.integers(0, count)), int(rng.integers(0, 4))]
    return starts, ends, AabbArrays(centres - half, centres + half)


def reference(starts: Array, ends: Array, box: AabbArrays) -> RayAabbResult:
    """The slab method of this file, pair by pair."""
    hit = np.zeros((len(starts), len(box.min_m)), dtype=np.bool_)
    enter, leave = (np.full(hit.shape, math.nan, dtype=np.float64) for _ in range(2))
    for ray, start in enumerate(starts.tolist()):
        for index, (lower, upper) in enumerate(
            zip(box.min_m.tolist(), box.max_m.tolist(), strict=True)
        ):
            hit[ray, index], enter[ray, index], leave[ray, index] = slab(
                start, ends.tolist()[ray], lower, upper
            )
    return RayAabbResult(hit, enter, leave)


def test_kernel_the_reference_agrees_on_every_pair_of_a_seeded_scene() -> None:
    for seed in range(12):
        starts, ends, box = scene(seed, rays=40, count=7)

        result = intersect_rays_aabbs(starts, ends, box, chunk_size=9, backend=NUMPY)

        assert_same_spans(result, reference(starts, ends, box), what=f"seed {seed}")


@pytest.mark.parametrize("seed", range(4))
def test_kernel_the_chunk_size_changes_nothing(seed: int) -> None:
    starts, ends, box = scene(seed, rays=65, count=5)
    whole = intersect_rays_aabbs(starts, ends, box, chunk_size=65, backend=NUMPY)

    for chunk in (1, 7, 64, 65, 66, 1000):
        again = intersect_rays_aabbs(starts, ends, box, chunk_size=chunk, backend=NUMPY)
        for name, values, whole_values in (
            ("hit", again.hit, whole.hit),
            ("t_enter", again.t_enter, whole.t_enter),
            ("t_exit", again.t_exit, whole.t_exit),
        ):
            # The very bytes, so that not even a negative zero differs from one chunk to the next.
            assert values.tobytes() == whole_values.tobytes(), (name, chunk)


def test_kernel_a_segment_cast_backwards_meets_the_same_boxes() -> None:
    starts, ends, box = scene(3, rays=200, count=6)

    backwards = intersect_rays_aabbs(ends, starts, box, chunk_size=32, backend=NUMPY)

    forward = reference(starts, ends, box)
    np.testing.assert_array_equal(backwards.hit, forward.hit)
    both = forward.hit
    np.testing.assert_allclose(
        backwards.t_enter[both], 1.0 - forward.t_exit[both], rtol=0.0, atol=TOLERANCE
    )
    np.testing.assert_allclose(
        backwards.t_exit[both], 1.0 - forward.t_enter[both], rtol=0.0, atol=TOLERANCE
    )
    assert bool(np.isnan(backwards.t_enter[~both]).all())
    assert bool(np.isnan(backwards.t_exit[~both]).all())


def test_kernel_postconditions_hold_on_every_pair_of_a_seeded_scene() -> None:
    for seed in range(8):
        starts, ends, box = scene(seed, rays=50, count=4)

        result = intersect_rays_aabbs(starts, ends, box, chunk_size=16, backend=NUMPY)

        assert_typed(result, (len(starts), len(box.min_m)))
        still = ~(ends != starts).any(axis=1)
        assert not result.hit[still].any(), seed
        hit = result.hit
        inside = (result.t_enter[hit] >= 0.0) & (result.t_exit[hit] <= 1.0)
        assert bool(inside.all()), seed
        assert bool((result.t_enter[hit] < result.t_exit[hit]).all()), seed
        assert bool(np.isnan(result.t_enter[~hit]).all())
        assert bool(np.isnan(result.t_exit[~hit]).all())


def test_kernel_the_builtin_caster_agrees_on_every_segment_at_an_axis_aligned_box() -> None:
    """The ray caster crosses an axis-aligned box exactly where the kernel says the segment meets
    the box around it: on the cases above, and on a seeded scene."""
    obstacle = VenueObstacle(obstacle_id="box", position_m=(2.0, 2.0, 2.0), size_m=(2.0, 2.0, 2.0))
    for start, end, _, _, _, what in CASES:
        assert one(start, end).hit[0, 0] == trace_ray_occlusion(start, end, [obstacle]).occluded, (
            what
        )

    starts, ends, box = scene(11, rays=300, count=1, exact=True)
    lower, upper = box.min_m[0], box.max_m[0]
    seeded = VenueObstacle(
        obstacle_id="box", position_m=tuple((lower + upper) / 2.0), size_m=tuple(upper - lower)
    )
    caster = [
        trace_ray_occlusion(start, end, [seeded]).occluded
        for start, end in zip(starts, ends, strict=True)
    ]

    np.testing.assert_array_equal(
        intersect_rays_aabbs(starts, ends, box, backend=NUMPY).hit[:, 0], caster
    )


# -- The compute backend -------------------------------------------------------------------------


@pytest.fixture
def without_torch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Makes ``import torch`` fail, as on a host where PyTorch is not installed."""
    monkeypatch.setitem(sys.modules, "torch", cast(ModuleType, None))


@pytest.fixture
def torch_without_cuda(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``torch`` that imports, and answers the kernel's question about CUDA with no."""
    cuda = ModuleType("torch.cuda")
    cuda.is_available = lambda: False  # type: ignore[attr-defined]
    torch = ModuleType("torch")
    torch.cuda = cuda  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torch", torch)


@pytest.mark.parametrize("backend", PYTORCH, ids=lambda backend: backend.backend_kind)
@pytest.mark.parametrize("empty", [False, True], ids=["with segments", "without segments"])
def test_kernel_a_pytorch_backend_without_pytorch_refuses_to_compute(
    without_torch: None, backend: ComputeBackend, empty: bool
) -> None:
    starts, ends = (points()[0:0], points()[0:0]) if empty else (STARTS, ENDS)

    with pytest.raises(EngineUnavailableError) as refused:
        intersect_rays_aabbs(starts, ends, THE_BOX, backend=backend)

    assert refused.value.http_status == 503
    assert refused.value.details["backend_kind"] == backend.backend_kind


def test_kernel_cuda_without_a_cuda_device_refuses_to_compute(torch_without_cuda: None) -> None:
    with pytest.raises(EngineUnavailableError) as refused:
        intersect_rays_aabbs(STARTS, ENDS, THE_BOX, backend=backend_of("cuda", "cuda:0"))

    assert refused.value.http_status == 503


def test_kernel_the_backend_left_unset_gives_the_numpy_numbers(without_torch: None) -> None:
    assert_same_spans(
        intersect_rays_aabbs(STARTS, ENDS, THE_BOX),
        intersect_rays_aabbs(STARTS, ENDS, THE_BOX, backend=NUMPY),
        what="the host's compute backend",
    )


@pytest.mark.parametrize("backend", PYTORCH, ids=lambda backend: backend.backend_kind)
def test_kernel_pytorch_gives_the_numpy_numbers_where_pytorch_is_installed(
    backend: ComputeBackend,
) -> None:
    """Runs where PyTorch is installed.

    It covers PyTorch's CPU compute backend, and its CUDA one where the host has NVIDIA CUDA.
    """
    torch = pytest.importorskip("torch")
    if backend.backend_kind == "cuda" and not torch.cuda.is_available():
        pytest.skip("NVIDIA CUDA is not available on this host")
    for seed, (rays, count) in enumerate([(1, 1), (1, 5), (5, 1), (65, 7), (300, 3)]):
        starts, ends, box = scene(seed, rays=rays, count=count)

        assert_same_spans(
            intersect_rays_aabbs(starts, ends, box, chunk_size=7, backend=backend),
            reference(starts, ends, box),
            what=f"seed {seed} on {backend.backend_kind}",
        )
    for start, end, _, _, _, what in CASES:
        assert (
            one(start, end).hit[0, 0]
            == intersect_rays_aabbs(points(start), points(end), THE_BOX, backend=backend).hit[0, 0]
        ), what


# -- The broad phase of the built-in ray caster --------------------------------------------------


def turned(degrees: Sequence[float]) -> Array:
    """Rotation about x, then y, then z, by the angles in degrees: the convention of a venue."""
    rx, ry, rz = (math.radians(float(angle)) for angle in degrees)
    around_x = np.array(
        [[1.0, 0.0, 0.0], [0.0, math.cos(rx), -math.sin(rx)], [0.0, math.sin(rx), math.cos(rx)]]
    )
    around_y = np.array(
        [[math.cos(ry), 0.0, math.sin(ry)], [0.0, 1.0, 0.0], [-math.sin(ry), 0.0, math.cos(ry)]]
    )
    around_z = np.array(
        [[math.cos(rz), -math.sin(rz), 0.0], [math.sin(rz), math.cos(rz), 0.0], [0.0, 0.0, 1.0]]
    )
    return np.asarray(around_z @ around_y @ around_x, dtype=np.float64)


KINDS = ("box", "cylinder", "polygon")


def body_of(index: int, kind: str, rng: np.random.Generator) -> VenueObstacle:
    """One body of a venue, of ``kind``: a box or a cylinder set down anywhere and turned by any
    angle, or a polygon with a notch cut into it from its north side, which makes it concave."""
    x, y = (float(value) for value in rng.uniform(40.0, 160.0, 2))
    height, size = (
        float(rng.uniform(2.0, 10.0)),
        np.asarray(rng.uniform(2.0, 8.0, 3), dtype=np.float64),
    )
    loss_db = float(rng.uniform(0.0, 30.0))
    if kind == "polygon":
        width, depth, north = float(size[0] * 2.0), float(size[1] * 2.0), y + float(size[1] * 2.0)
        west, east = x + 0.4 * width, x + 0.6 * width
        return VenueObstacle(
            obstacle_id=f"body-{index}",
            shape="polygon",
            position_m=(0.0, 0.0, height),
            size_m=(1.0, 1.0, float(size[2])),
            footprint_m=(
                (x, y),
                (x + width, y),
                (x + width, north),
                (east, north),
                (east, y + 0.5 * depth),
                (west, y + 0.5 * depth),
                (west, north),
                (x, north),
            ),
            attenuation_db=loss_db,
        )
    turn = rng.uniform(0.0, 360.0, 3)
    return VenueObstacle(
        obstacle_id=f"body-{index}",
        shape=cast(Any, kind),
        position_m=(x, y, height),
        size_m=(float(size[0]), float(size[1]), float(size[2])),
        rotation_deg=(float(turn[0]), float(turn[1]), float(turn[2])),
        attenuation_db=loss_db,
    )


#: How many bodies a venue of these tests holds, so that one segment against it is worth a call of
#: the ray-AABB kernel: a third again as many as the caster needs to set bodies aside for a lone
#: segment.
MANY = 30


def venue(seed: int, count: int = MANY) -> list[VenueObstacle]:
    """``count`` bodies of every kind, drawn from a seed."""
    rng = np.random.default_rng(seed)
    return [body_of(index, KINDS[index % len(KINDS)], rng) for index in range(count)]


def outline_of(body: VenueObstacle) -> Sequence[Sequence[float]]:
    """The footprint of a polygon, which a polygon always has."""
    assert body.footprint_m is not None
    return body.footprint_m


def inside(body: VenueObstacle, rng: np.random.Generator) -> Array:
    """A point well inside ``body``, far enough from its surface that no rounding can put it
    outside: every segment through the point crosses the body."""
    centre = np.asarray(body.position_m, dtype=np.float64)
    size = np.asarray(body.size_m, dtype=np.float64)
    if body.shape == "polygon":
        corner, east, north = (np.asarray(vertex) for vertex in outline_of(body)[:3])
        across, up = float(east[0] - corner[0]), float(north[1] - corner[1])
        return np.asarray(
            (
                corner[0] + rng.uniform(0.08, 0.32) * across,
                corner[1] + rng.uniform(0.1, 0.9) * up,
                centre[2] + rng.uniform(0.2, 0.8) * size[2],
            )
        )
    local = rng.uniform(-0.6, 0.6, 3) * size / 2.0
    if body.shape == "cylinder":
        local[:2] = rng.uniform(-0.6, 0.6, 2) * float(min(size[0], size[1])) / 2.0
    return centre + turned(body.rotation_deg) @ local


def through(middle: Array, rng: np.random.Generator) -> tuple[Array, Array]:
    """A segment with ``middle`` well inside it, of a random direction and two random lengths."""
    heading = np.asarray(rng.normal(size=3), dtype=np.float64)
    heading /= np.linalg.norm(heading)
    return (
        middle - rng.uniform(1.0, 40.0) * heading,
        middle + rng.uniform(1.0, 40.0) * heading,
    )


def grazing(bodies: Sequence[VenueObstacle], rng: np.random.Generator) -> list[tuple[Array, Array]]:
    """Segments that start on a corner or a rim of a body, run along an edge or a face of one, or
    leave one along a tangent. Each meets its body by a rounding error at most, or lies on its
    surface: where the broad phase and the body's own test can least be allowed to disagree."""
    segments: list[tuple[Array, Array]] = []
    for body in bodies:
        centre = np.asarray(body.position_m, dtype=np.float64)
        size = np.asarray(body.size_m, dtype=np.float64)
        if body.shape == "polygon":
            outline = outline_of(body)
            base = float(centre[2])
            for (x, y), (next_x, next_y) in zip(outline, (*outline[1:], outline[0]), strict=True):
                here, following = (
                    np.asarray((x, y, base + size[2])),
                    np.asarray((next_x, next_y, base)),
                )
                segments += [
                    (here, following),  # a diagonal of a wall
                    (here, here + 2.0 * (following - here)),  # on, and out of, the top edge
                    (here, here + (following - here) + np.asarray((0.0, 0.0, 1.0))),  # off the edge
                ]
            continue
        turn = turned(body.rotation_deg)
        if body.shape == "cylinder":
            radius = float(min(size[0], size[1])) / 2.0
            rim = [
                centre
                + turn
                @ np.asarray((radius * math.cos(angle), radius * math.sin(angle), size[2] / 2.0))
                for angle in (0.0, math.pi / 2.0, math.pi, 5.0 * math.pi / 4.0)
            ]
            a, b = rim[0], rim[1]
            segments += [
                (a, b),  # a chord of the top face
                (a, a + 10.0 * (a - centre)),  # away from the top rim, outwards
                (a, a + 10.0 * (b - centre)),  # along a tangent of the top rim
                (a, a - 3.0 * (turn @ np.asarray((0.0, 0.0, size[2])))),  # down the wall
            ]
            continue
        low, high = [], []
        for signs in ((-1.0, -1.0, -1.0), (1.0, -1.0, -1.0), (-1.0, 1.0, -1.0), (1.0, 1.0, -1.0)):
            corner = centre + turn @ (np.asarray(signs) * size / 2.0)
            low.append(corner)
            high.append(corner + turn @ np.asarray((0.0, 0.0, size[2])))
        a, b, c, d = low
        segments += [
            (a, b),  # along a bottom edge
            (a, d),  # along the diagonal of the bottom face
            (a, high[3]),  # along the diagonal of the box
            (a, a + 2.0 * (a - centre)),  # away from a corner, out of the box
            (a, 3.0 * b - 2.0 * a),  # along a bottom edge, and on beyond its end
            (0.5 * (a + d), 0.5 * (a + d) + (high[0] - a)),  # from the floor straight up, inside
            (a, high[1]),  # along the diagonal of a side face
            (high[0], high[2]),  # along the diagonal of the top face
        ]
    return segments


@contextmanager
def broad_phase(answer: bool | None) -> Iterator[list[tuple[int, int]]]:
    """Stands in for the ray-AABB kernel wherever the caster asks for it.

    ``answer`` is what the stand-in says of every segment and body: that the segment meets the
    body's bounds (``True``) or that it does not (``False``). With ``None`` the kernel itself
    answers, through the stand-in. Each call is recorded as the number of segments and of bodies it
    was asked about.
    """
    asked: list[tuple[int, int]] = []
    kernel = intersect_rays_aabbs

    def stand_in(starts: Array, ends: Array, aabbs: AabbArrays, **options: Any) -> RayAabbResult:
        shape = (len(starts), len(aabbs.min_m))
        asked.append(shape)
        if answer is None:
            return kernel(starts, ends, aabbs, **options)
        return RayAabbResult(
            np.full(shape, answer, dtype=np.bool_),
            np.full(shape, math.nan, dtype=np.float64),
            np.full(shape, math.nan, dtype=np.float64),
        )

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(ray_aabb, "intersect_rays_aabbs", stand_in)
        yield asked


def cast_all(
    segments: Sequence[tuple[Array, Array]], bodies: Sequence[VenueObstacle], *, diffraction: bool
) -> list[RayOcclusionResult]:
    return [
        trace_ray_occlusion(start, end, bodies, frequency_hz=2.4e9, diffraction=diffraction)
        for start, end in segments
    ]


def test_caster_the_broad_phase_changes_what_no_segment_meets() -> None:
    """Whatever the broad phase sets aside, every segment meets the same bodies at the same cost:
    a caster from which nothing is set aside is the reference, in a venue where much is."""
    for seed in range(3):
        bodies = venue(seed)
        rng = np.random.default_rng(1000 + seed)
        segments = [through(inside(body, rng), rng) for body in bodies for _ in range(3)]
        segments += [(rng.uniform(30.0, 170.0, 3), rng.uniform(30.0, 170.0, 3)) for _ in range(60)]
        segments += grazing(bodies, rng)[::4]
        for diffraction in (True, False):
            with broad_phase(True):
                reference = cast_all(segments, bodies, diffraction=diffraction)
            with broad_phase(None) as asked:
                traced = cast_all(segments, bodies, diffraction=diffraction)

            assert asked and all(boxes == len(bodies) for _, boxes in asked)
            assert traced == reference, (seed, diffraction)


def test_caster_a_segment_through_each_kind_of_body_crosses_it_and_is_charged_for_it() -> None:
    """A segment through a point well inside a body crosses that body: it is named, and the wave is
    charged its attenuation — through, or around by the knife edge, whichever is cheaper."""
    for seed in range(4):
        rng = np.random.default_rng(2000 + seed)
        for body in venue(seed):
            start, end = through(inside(body, rng), rng)

            result = trace_ray_occlusion(start, end, [body], frequency_hz=2.4e9)

            assert result.occluded is True, body.obstacle_id
            assert result.occluding_obstacle_ids == (body.obstacle_id,)
            assert result.penetration_db == body.attenuation_db
            assert result.diffraction_db >= 0.0
            assert result.total_attenuation_db == min(body.attenuation_db, result.diffraction_db)


def test_caster_a_segment_through_the_notch_of_a_concave_polygon_meets_nothing() -> None:
    """The notch of a concave polygon lies within the bounds of the body, so the broad phase lets
    the body through; the body's own shape then says the segment crosses none of it."""
    body = next(item for item in venue(0) if item.shape == "polygon")
    corner, east, north = (np.asarray(vertex) for vertex in outline_of(body)[:3])
    across, up = float(east[0] - corner[0]), float(north[1] - corner[1])
    in_the_notch = np.asarray(
        (corner[0] + 0.5 * across, corner[1] + 0.75 * up, body.position_m[2] + 0.5 * body.size_m[2])
    )
    across_the_notch = (
        in_the_notch - np.asarray((0.04 * across, 0.0, 0.0)),
        in_the_notch + np.asarray((0.04 * across, 0.0, 0.0)),
    )

    with broad_phase(True) as asked:
        passed = trace_ray_occlusion(*across_the_notch, [body], frequency_hz=2.4e9)
    assert asked == []  # one body is not worth a call: the shape alone decides
    assert passed.occluded is False
    assert trace_ray_occlusion(*across_the_notch, venue(0, count=MANY)).occluded is False


def test_caster_a_body_whose_bounds_a_segment_misses_is_not_tested() -> None:
    """A wall on the segment's way and a venue of bodies far from it: the wall is crossed, and no
    body of the venue is tested for its shape, since the segment misses all their bounds."""
    wall = VenueObstacle(
        obstacle_id="wall",
        position_m=(50.0, 0.0, 5.0),
        size_m=(4.0, 40.0, 10.0),
        attenuation_db=20.0,
    )
    start, end = points((0.0, 0.0, 1.5))[0], points((100.0, 0.0, 1.5))[0]
    bodies = [wall, *venue(7)]

    with broad_phase(False) as asked:
        set_aside = trace_ray_occlusion(start, end, bodies, frequency_hz=2.4e9)

    assert asked == [(1, MANY + 1)]
    assert set_aside.occluded is False
    assert trace_ray_occlusion(start, end, bodies, frequency_hz=2.4e9) == trace_ray_occlusion(
        start, end, [wall], frequency_hz=2.4e9
    )


def test_caster_a_lone_segment_through_a_few_bodies_is_tested_against_each_of_them() -> None:
    """One call of the ray-AABB kernel costs more than the exact tests of a few bodies. A lone
    segment is set against their bounds only where there are enough of them."""
    start, end = points((0.0, 0.0, 1.5))[0], points((100.0, 0.0, 1.5))[0]

    with broad_phase(None) as asked:
        few = trace_ray_occlusion(start, end, venue(1, count=3), frequency_hz=2.4e9)
    with broad_phase(True):
        as_is = trace_ray_occlusion(start, end, venue(1, count=3), frequency_hz=2.4e9)

    assert asked == []
    assert few == as_is


def test_caster_a_lone_segment_asks_nothing_of_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Left unset, the compute backend of a lone segment's broad phase is NumPy: one segment is too
    small a batch to be worth a device, and the host is not asked what it has."""

    def asked_the_host(*arguments: Any, **options: Any) -> ComputeBackend:
        raise AssertionError("a lone segment asked the host for a compute backend")

    monkeypatch.setattr(geometry, "resolve_backend", asked_the_host)

    start, end = points((0.0, 0.0, 1.5))[0], points((100.0, 0.0, 1.5))[0]
    with broad_phase(None) as asked:
        result = trace_ray_occlusion(start, end, venue(2), frequency_hz=2.4e9)

    assert asked == [(1, MANY)]
    assert result.occluded is False


BACKENDS = [None, NUMPY, *PYTORCH]


def name_of(backend: ComputeBackend | None) -> str:
    return "unset" if backend is None else backend.backend_kind


@pytest.mark.parametrize("backend", BACKENDS, ids=name_of)
def test_caster_a_segment_meets_the_same_bodies_on_every_compute_backend(
    backend: ComputeBackend | None,
) -> None:
    """The broad phase only sets bodies aside, so it decides nothing: the compute backend it runs
    on, the host's included, changes no number of what a segment meets."""
    if backend is not None and backend.backend_kind != "numpy":
        torch = pytest.importorskip("torch")
        if backend.backend_kind == "cuda" and not torch.cuda.is_available():
            pytest.skip("NVIDIA CUDA is not available on this host")
    rng = np.random.default_rng(5)
    bodies = venue(9)
    segments = [through(inside(body, rng), rng) for body in bodies] + grazing(bodies, rng)[:40]

    for start, end in segments:
        traced = trace_ray_occlusion(start, end, bodies, frequency_hz=2.4e9, backend=backend)
        assert traced == trace_ray_occlusion(start, end, bodies, frequency_hz=2.4e9, backend=NUMPY)


def test_caster_a_trace_sets_all_its_segments_against_the_bounds_in_one_call(
    tmp_path: Path,
) -> None:
    """A trace is one call of the kernel: every segment of every link at every sample time against
    every body, whatever the compute backend. The trace is the same when nothing is set aside."""
    parameters = trace_parameters()

    with broad_phase(None) as asked:
        rows, metadata, written = traced(parameters, tmp_path / "real")
    with broad_phase(True) as asked_whole:
        whole_rows, whole_metadata, whole = traced(parameters, tmp_path / "whole")

    # Two links whose ends stand still are two segments; the walking one is cast at each of the
    # five sample times.
    assert asked == [(2 + 5, MANY + 1)] and asked_whole == [(2 + 5, MANY + 1)]
    assert metadata[METHOD_METADATA_KEY] == "builtin_ray_caster"
    assert rows == whole_rows and metadata == whole_metadata and written == whole
    # Every link has its loss at every sample time, the two that are cast once included.
    moments = [0.0, 1.0, 2.0, 3.0, 4.0]
    assert len(rows) == 3 * len(moments)
    for target in ("still", "clear", "walker"):
        assert [row["sim_time_s"] for row in rows if row["dst_node_id"] == target] == moments


def test_caster_a_trace_whose_bodies_are_all_set_aside_is_not_the_trace(tmp_path: Path) -> None:
    """What the kernel answers reaches the trace: with every body set aside, no link is blocked, so
    the real trace's blocked samples are the broad phase's doing."""
    parameters = trace_parameters()

    rows, metadata, _ = traced(parameters, tmp_path / "real")
    with broad_phase(False):
        empty_rows, empty_metadata, _ = traced(parameters, tmp_path / "empty")

    blocked = [row["path_loss_db"] for row in rows if row["dst_node_id"] == "still"]
    assert len({round(loss, 6) for loss in blocked}) == 1
    clear = [row["path_loss_db"] for row in empty_rows if row["dst_node_id"] == "still"]
    assert all(loss < blocked[0] for loss in clear)
    assert OCCLUSIONS_METADATA_KEY in metadata and OCCLUSIONS_METADATA_KEY not in empty_metadata


def test_caster_a_trace_on_a_backend_that_is_not_there_is_refused(tmp_path: Path) -> None:
    """A trace asked for on PyTorch's compute backend, on a host without PyTorch, is not computed
    with NumPy in its place."""
    if torch_installed():
        pytest.skip("PyTorch is installed on this host")
    with pytest.raises(EngineUnavailableError) as refused:
        traced(trace_parameters(), tmp_path / "refused", backend=backend_of("torch_cpu"))

    assert refused.value.http_status == 503


@pytest.mark.parametrize("backend", BACKENDS, ids=name_of)
def test_caster_a_trace_is_the_same_file_on_every_compute_backend(
    tmp_path: Path, backend: ComputeBackend | None
) -> None:
    """The trace a materializer writes is one file whatever computes its broad phase: the rows, the
    metadata that says who computed it and what each blocked sample met, and the very bytes."""
    if backend is not None and backend.backend_kind != "numpy":
        torch = pytest.importorskip("torch")
        if backend.backend_kind == "cuda" and not torch.cuda.is_available():
            pytest.skip("NVIDIA CUDA is not available on this host")
    parameters = trace_parameters()

    rows, metadata, written = traced(parameters, tmp_path / "one")
    again_rows, again_metadata, again = traced(parameters, tmp_path / "two", backend=backend)

    assert rows == again_rows and metadata == again_metadata
    assert written == again


def test_caster_a_trace_asks_the_host_for_its_compute_backend_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A trace takes the host's compute backend, and asks for it once however many segments it
    casts. Where there is too little to judge for a call of the kernel, it does not ask."""
    asked: list[int] = []
    resolve = resolve_backend  # the one the caster asks, before it is replaced here

    def counting() -> ComputeBackend:
        asked.append(1)
        return resolve()

    monkeypatch.setattr(geometry, "resolve_backend", counting)

    traced(trace_parameters(), tmp_path / "many")
    assert len(asked) == 1
    traced(trace_parameters(bodies=1), tmp_path / "few")  # seven segments, two bodies
    assert len(asked) == 1


def torch_installed() -> bool:
    return importlib.util.find_spec("torch") is not None


#: The walk of a receiver that leaves the wall's shadow: 40 m north in four seconds.
WALK = {
    "type": "mob.waypoints.v1",
    "version": "1.0.0",
    "params": {
        "waypoints_m": [[0.0, 0.0, 0.0], [0.0, 40.0, 0.0]],
        "speed_mps": 10.0,
        "closed_loop": False,
    },
}


def link(
    source: str, target: str, start: Sequence[float], end: Sequence[float], **more: Any
) -> dict[str, Any]:
    return {
        "src_node_id": source,
        "src_interface_id": "rf0",
        "dst_node_id": target,
        "dst_interface_id": "rf0",
        "src_position_m": list(start),
        "dst_position_m": list(end),
        **more,
    }


def trace_parameters(bodies: int = MANY) -> dict[str, Any]:
    """A trace of three links from ``a``, past a wall and ``bodies`` of a venue none reaches.

    ``still`` ends behind the wall and ``clear`` beside it; ``walker`` starts where ``still`` ends
    and walks north until the ray from ``a`` passes north of the wall, which it does at 4 s.
    """
    wall = VenueObstacle(
        obstacle_id="wall",
        position_m=(50.0, 6.0, 5.0),
        size_m=(4.0, 24.0, 10.0),
        attenuation_db=20.0,
    )
    return {
        "frequency_hz": 2.4e9,
        "sample_times_s": [0.0, 1.0, 2.0, 3.0, 4.0],
        "links": [
            link("a", "still", (0.0, 0.0, 1.5), (100.0, 0.0, 1.5)),
            link("a", "clear", (0.0, 0.0, 1.5), (0.0, 60.0, 1.5)),
            link("a", "walker", (0.0, 0.0, 1.5), (100.0, 0.0, 1.5), dst_mobility=WALK),
        ],
        "obstacles": [body.model_dump(mode="json") for body in (wall, *venue(4, count=bodies))],
    }


def traced(
    parameters: dict[str, Any], out: Path, *, backend: ComputeBackend | None = None
) -> tuple[list[dict[str, Any]], dict[str, str], bytes]:
    """The trace the materializer writes for ``parameters`` into ``out``: its rows, its file
    metadata and its bytes. Where ``backend`` is given, the host is told to have it."""
    out.mkdir(parents=True, exist_ok=True)
    with pytest.MonkeyPatch.context() as patched:
        if backend is not None:
            patched.setattr(geometry, "resolve_backend", lambda: backend)
        kind, path, version = GeometryPropagationMaterializer().materialize_into(parameters, out)

    assert kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR and version == "1.0"
    table = read_ir_parquet(path=path, expected_kind=kind, expected_schema_version=version)
    metadata = {
        key.decode(): value.decode() for key, value in (pq.read_schema(path).metadata or {}).items()
    }
    return table.to_pylist(), metadata, path.read_bytes()


def free_space_loss_db(distance_m: float) -> float:
    """The loss of the distance alone, at the frequency of these traces."""
    return 20.0 * math.log10(4.0 * math.pi * distance_m * 2.4e9 / 299_792_458.0)


@pytest.mark.parametrize("diffraction", [False, True], ids=["no way around", "around the edge"])
@pytest.mark.parametrize("venue_size", [0, MANY], ids=["the wall alone", "in a venue"])
def test_caster_a_trace_crosses_a_body_the_venue_names_twice_once(
    tmp_path: Path, diffraction: bool, venue_size: int
) -> None:
    """A venue may name a body twice. A trace crosses the body once and charges its attenuation
    once, as a lone ray does: with too few bodies for the broad phase to be worth a call, and in a
    venue where it is called, with no way around the body and around its edge."""
    wall = VenueObstacle(
        obstacle_id="wall", position_m=(5.0, 0.0, 2.0), size_m=(1.0, 10.0, 6.0), attenuation_db=3.0
    )
    start, end = (0.0, 0.0, 2.0), (10.0, 0.0, 2.0)

    def parameters_of(obstacles: Sequence[VenueObstacle]) -> dict[str, Any]:
        return {
            "frequency_hz": 2.4e9,
            "sample_times_s": [0.0, 1.0],
            "links": [link("a", "b", start, end)],
            "obstacles": [body.model_dump(mode="json") for body in obstacles],
            "diffraction": diffraction,
        }

    once = [wall, *venue(6, count=venue_size)]
    twice = [*once, wall]
    rows, metadata, written = traced(parameters_of(twice), tmp_path / "twice")
    once_rows, once_metadata, once_written = traced(parameters_of(once), tmp_path / "once")
    ray = trace_ray_occlusion(start, end, twice, frequency_hz=2.4e9, diffraction=diffraction)

    # The trace of a venue that names the body once, to the byte.
    assert rows == once_rows and metadata == once_metadata and written == once_written
    # What each sample met is what the lone ray meets: the body once, at its attenuation once.
    blocked = json.loads(metadata[OCCLUSIONS_METADATA_KEY])
    assert len(blocked) == 2
    for met in blocked.values():
        assert met["occluding_obstacle_ids"] == ["wall"] == list(ray.occluding_obstacle_ids)
        assert met["penetration_db"] == ray.penetration_db == 3.0
        assert met["diffraction_db"] == ray.diffraction_db
        assert met["total_attenuation_db"] == ray.total_attenuation_db
    assert [row["path_loss_db"] for row in rows] == pytest.approx(
        [free_space_loss_db(10.0) + ray.total_attenuation_db] * 2, abs=1e-9
    )
