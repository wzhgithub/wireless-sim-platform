"""A digital elevation model and what the ground does to a line of sight.

Two pure functions and two frozen records. :class:`DemGrid` holds the height of the ground at the
samples of a square grid and cannot be changed once it is built; :func:`sample_elevation_m` reads
the ground between them; :func:`terrain_los_loss` follows a path from one antenna to another over
the ground and says whether the two see each other and what a ridge in the way costs, as a
:class:`TerrainLosResult`. Nothing here reads a clock, draws from a generator of random numbers or
keeps state, so a path reads the same whenever it is followed. What cannot be read — a place
outside the grid, a sample without a height, an argument that is not what a function needs — is
refused with ``ValueError`` and never guessed at.

Line of sight and the knife-edge
--------------------------------
The line of sight is the straight line between the two antennas, each at its altitude above the
same zero as the grid's heights. Over it the ground stands higher than the grid says by the bulge
of the Earth: between two points of the ground the surface rises above the line joining them by
``d1·d2 / (2·k·R)``, where ``d1`` and ``d2`` are the distances from the two ends, ``R`` the Earth's
radius and ``k`` the factor by which the Earth is taken to be effective — ``4/3`` for the standard
atmosphere, and the larger the flatter.

The path is read at ``num_samples`` evenly spaced interior points and at every interior point
where it crosses a line of the grid, for between two samples the ground can rise and fall again.
At each of them the height of the ground above the line of sight is read: positive where the
ground is above the line. The greatest of them is the obstruction in metres, and the line of sight
is clear where none is above zero.

The loss is ITU-R P.526's for a single knife-edge, in terms of ``v``, the height above the line in
units of ``sqrt(1/2)`` of the radius of the first Fresnel zone ``sqrt(λ·d1·d2 / d)``:
``v = h·sqrt(2·(d1 + d2) / (λ·d1·d2))``. The worst intrusion is the greatest ``v`` along the path.
The loss is nothing where ``v`` is at most ``-0.78``, the edge clearing 0.55 of the Fresnel zone,
and otherwise ``J(v) = 6.9 + 20·log10(sqrt((v − 0.1)² + 1) + v − 0.1)``: about 6.03 dB where the
edge just touches the line of sight.
"""

from __future__ import annotations

import hashlib
import math
import numbers
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from wsim.engine_ref.orbits import EARTH_RADIUS_M
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

NDArrayF = npt.NDArray[np.float64]

#: An intrusion no greater than this clears 0.55 of the first Fresnel zone and costs nothing
#: (ITU-R P.526).
_FULL_CLEARANCE_V = -0.78
#: An intrusion of the ground is held at this many Fresnel units: beyond it its square, which the
#: loss takes, would be more than a float holds.
_FURTHEST_INTRUSION = 1.0e150
#: A place within this fraction of the spacing of two samples is read at the sample, and a place
#: this far beyond the last of them is read at its edge: it absorbs the rounding of a position
#: computed from an origin and a spacing.
_AT_SAMPLE_TOLERANCE = 1e-9


def _number(value: Any, name: str) -> float:
    """``value`` as a finite number; ``ValueError`` when it is not one — a ``bool``, a text, or a
    number that is not finite."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} must be a number, not {type(value).__name__}")
    try:
        number = float(value)
    except OverflowError:
        raise ValueError(f"{name} must be finite, not {value}") from None
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, not {number}")
    return number


def _greater_than_zero(value: Any, name: str) -> float:
    """``value`` as a finite number above zero; ``ValueError`` otherwise."""
    number = _number(value, name)
    if number <= 0.0:
        raise ValueError(f"{name} must be greater than zero, not {number}")
    return number


def _whole(value: Any, name: str) -> int:
    """``value`` as a whole number, which a ``bool`` is not; ``ValueError`` otherwise."""
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise ValueError(f"{name} must be a whole number, not {type(value).__name__}")
    return int(value)


def _heights(value: Any) -> NDArrayF:
    """``value`` as a read-only table of ``float64`` heights: two-dimensional, with at least one
    row and one column and finite throughout; ``ValueError`` otherwise."""
    if isinstance(value, np.ma.MaskedArray):
        raise ValueError(
            "elevations_m must be a plain table of heights; a sample without one is marked with"
            " nodata"
        )
    try:
        table = np.asarray(value)
    except (TypeError, ValueError) as unreadable:
        raise ValueError("elevations_m must be a two-dimensional table of numbers") from unreadable
    if table.dtype.kind not in "iuf":
        raise ValueError(f"elevations_m must be a table of numbers, not of {table.dtype}")
    if table.ndim != 2 or table.shape[0] < 1 or table.shape[1] < 1:
        raise ValueError(
            "elevations_m must be a two-dimensional table of at least one row and one column, not"
            f" of shape {table.shape}"
        )
    heights = np.array(value, dtype=np.float64, copy=True)
    heights.setflags(write=False)
    if not bool(np.all(np.isfinite(heights))):
        missing = np.argwhere(~np.isfinite(heights))[0]
        raise ValueError(
            "elevations_m must be finite throughout, not"
            f" {heights[int(missing[0]), int(missing[1])]} at row {int(missing[0])} and column"
            f" {int(missing[1])}"
        )
    return heights


def _origin(value: Any) -> tuple[float, float]:
    """``value`` as a pair of finite numbers, the place of the grid's first sample; ``ValueError``
    otherwise."""
    try:
        first, second = value
    except (TypeError, ValueError) as unreadable:
        raise ValueError(f"origin_xy_m must be a pair of numbers, not {value!r}") from unreadable
    return _number(first, "origin_xy_m"), _number(second, "origin_xy_m")


def _missing(value: Any) -> float | None:
    """``value`` as the height that marks a sample without one, or nothing; ``ValueError`` for
    anything else."""
    if value is None:
        return None
    return _number(value, "nodata")


def _place(value_m: float, origin_m: float, step_m: float, count: int) -> tuple[int, float] | None:
    """Where ``value_m`` falls among ``count`` samples of one axis that stand ``step_m`` apart from
    ``origin_m``: the sample before it and how far it is towards the next one, from 0 to 1. A place
    outside the samples is ``None``."""
    place = (value_m - origin_m) / step_m
    last = count - 1
    if not -_AT_SAMPLE_TOLERANCE <= place <= last + _AT_SAMPLE_TOLERANCE:
        return None
    if count == 1:
        return 0, 0.0
    lower = min(max(math.floor(place), 0), last - 1)
    weight = min(max(place - lower, 0.0), 1.0)
    if weight < _AT_SAMPLE_TOLERANCE:
        weight = 0.0
    elif weight > 1.0 - _AT_SAMPLE_TOLERANCE:
        weight = 1.0
    return lower, weight


def _position(value: Any, name: str) -> tuple[float, float, float]:
    """``value`` as a place with a height: three finite numbers, ``x``, ``y`` and ``z`` in metres;
    ``ValueError`` otherwise."""
    unreadable = f"{name} must be a finite vector of three components"
    if np.iscomplexobj(value):
        raise ValueError(unreadable)
    try:
        vector = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as refused:
        raise ValueError(unreadable) from refused
    if vector.shape != (3,) or not bool(np.all(np.isfinite(vector))):
        raise ValueError(unreadable)
    return float(vector[0]), float(vector[1]), float(vector[2])


def _crossings(
    start_m: float, end_m: float, origin_m: float, step_m: float, count: int
) -> list[float]:
    """The fractions of the way from ``start_m`` to ``end_m`` at which a path crosses the lines of
    the samples along one axis of a grid, other than its first and last."""
    crossings: list[float] = []
    if start_m == end_m:
        return crossings
    for index in range(1, count - 1):
        fraction = (origin_m + index * step_m - start_m) / (end_m - start_m)
        if 0.0 < fraction < 1.0:
            crossings.append(fraction)
    return crossings


def _knife_edge_loss_db(intrusion: float) -> float:
    """The loss over a single knife-edge (ITU-R P.526), in decibels, where the ground stands
    ``intrusion`` Fresnel units above the line of sight."""
    if intrusion <= _FULL_CLEARANCE_V:
        return 0.0
    return 6.9 + 20.0 * math.log10(math.sqrt((intrusion - 0.1) ** 2 + 1.0) + intrusion - 0.1)


# ---------------------------------------------------------------------------
# The grid
# ---------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class DemGrid:
    """The height of the ground at the samples of a square grid, in metres.

    ``elevations_m[row, column]`` is the height of the sample that stands at
    ``origin_xy_m + (column, row) * step_m``: ``x`` runs along the columns and ``y`` along the
    rows. The table is a copy of the one given, of ``float64`` and read-only, so that nothing done
    afterwards to the caller's own table changes the grid. ``nodata`` names a height that marks a
    sample with no height of its own; the ground is not read at such a sample nor between it and
    its neighbours.

    Everything is checked as the grid is built, and what is not a table of finite heights with a
    positive spacing between them is refused with ``ValueError``. Two grids are equal when their
    tables and their settings are, and hash alike.
    """

    elevations_m: NDArrayF
    origin_xy_m: tuple[float, float]
    step_m: float
    nodata: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "elevations_m", _heights(self.elevations_m))
        object.__setattr__(self, "origin_xy_m", _origin(self.origin_xy_m))
        object.__setattr__(self, "step_m", _greater_than_zero(self.step_m, "step_m"))
        object.__setattr__(self, "nodata", _missing(self.nodata))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, DemGrid):
            return NotImplemented
        return (
            self.origin_xy_m == other.origin_xy_m
            and self.step_m == other.step_m
            and self.nodata == other.nodata
            and bool(np.array_equal(self.elevations_m, other.elevations_m))
        )

    def __hash__(self) -> int:
        # From the grid's content through SHA-256 alone: nothing of it is salted from one process
        # to the next, as the hash of a text or of bytes would be.
        settings = f"{self.origin_xy_m!r}:{self.step_m!r}:{self.nodata!r}".encode("ascii")
        digest = hashlib.sha256(settings + self.elevations_m.tobytes()).digest()
        return int.from_bytes(digest[:8], "big")


def sample_elevation_m(grid: DemGrid, x_m: float, y_m: float) -> float:
    """The height of the ground of ``grid`` at ``(x_m, y_m)``, in metres.

    At a sample of the grid it is the sample's height. Between four samples it is their weighted
    mean, each weighted by the share of the cell that lies beyond it in both directions: a bilinear
    interpolation. The place must lie within the samples of the grid, its edges included;
    ``ValueError`` for a place outside them — the ground is not extrapolated — for a coordinate
    that is not a finite number, and where the ground is marked as having no height there.
    """
    if not isinstance(grid, DemGrid):
        raise ValueError(f"grid must be a DemGrid, not {type(grid).__name__}")
    east_m = _number(x_m, "x_m")
    north_m = _number(y_m, "y_m")
    heights = grid.elevations_m
    origin_x_m, origin_y_m = grid.origin_xy_m
    column = _place(east_m, origin_x_m, grid.step_m, heights.shape[1])
    row = _place(north_m, origin_y_m, grid.step_m, heights.shape[0])
    if column is None or row is None:
        last_x_m = origin_x_m + (heights.shape[1] - 1) * grid.step_m
        last_y_m = origin_y_m + (heights.shape[0] - 1) * grid.step_m
        raise ValueError(
            f"({east_m}, {north_m}) is outside the grid, which covers x from {origin_x_m} to"
            f" {last_x_m} and y from {origin_y_m} to {last_y_m}, in metres"
        )

    lower_column, across = column
    lower_row, down = row
    # A grid with one row or one column has no sample beyond its only one: the neighbour looked
    # for there is that sample again, and the corner it would hold carries no weight.
    far_row_index = min(lower_row + 1, heights.shape[0] - 1)
    far_column_index = min(lower_column + 1, heights.shape[1] - 1)
    near_row = heights[lower_row]
    far_row = heights[far_row_index]
    value_m = 0.0
    for height, weight in (
        (near_row[lower_column], (1.0 - down) * (1.0 - across)),
        (near_row[far_column_index], (1.0 - down) * across),
        (far_row[lower_column], down * (1.0 - across)),
        (far_row[far_column_index], down * across),
    ):
        if weight == 0.0:
            continue
        if grid.nodata is not None and height == grid.nodata:
            raise ValueError(f"the grid has no elevation at ({east_m}, {north_m})")
        value_m += weight * float(height)
    return value_m


# ---------------------------------------------------------------------------
# A path over the ground
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TerrainLosResult:
    """What the ground does to the line of sight between two antennas."""

    is_los: bool
    """Whether the line of sight is clear: nowhere along the path does the ground stand above it."""
    max_obstruction_m: float
    """The greatest height of the ground above the line of sight along the path, in metres. It is
    positive where the ground blocks the line of sight, and below zero it is the closest the clear
    ground comes to it."""
    diffraction_loss_db: float
    """The loss in decibels over the worst intrusion of the ground, taken as a single knife-edge.
    It is 0.0 where the ground clears 0.55 of the first Fresnel zone along the whole path, less
    than 6 dB where the ground has entered the zone without reaching the line of sight, and from
    about 6 dB upwards where a ridge touches the line or rises above it."""


def terrain_los_loss(
    grid: DemGrid,
    tx_pos_m: npt.ArrayLike,
    rx_pos_m: npt.ArrayLike,
    freq_hz: float,
    *,
    num_samples: int = 64,
    k_factor: float = 4.0 / 3.0,
) -> TerrainLosResult:
    """Follow the path from ``tx_pos_m`` to ``rx_pos_m`` over ``grid`` at ``freq_hz`` and say
    whether the two antennas see each other and what the ground costs them.

    Each position is ``(x, y, z)`` in metres: the place over the grid and the antenna's altitude
    above the zero of the grid's heights. The ground is read along the path at ``num_samples``
    evenly spaced interior points — the antennas themselves are not obstacles — and at every
    interior point where the path crosses a line of the grid. Each reading is lifted by the bulge
    of an Earth ``k_factor`` times as effective as its radius.

    ``ValueError`` for a position that is not a place with a height or that lies outside the grid,
    for two antennas at the same place, for a frequency that is not above zero, for fewer than two
    samples, and for an Earth factor that is not above zero.
    """
    if not isinstance(grid, DemGrid):
        raise ValueError(f"grid must be a DemGrid, not {type(grid).__name__}")
    transmitter = _position(tx_pos_m, "tx_pos_m")
    receiver = _position(rx_pos_m, "rx_pos_m")
    frequency_hz = _greater_than_zero(freq_hz, "freq_hz")
    samples = _whole(num_samples, "num_samples")
    if samples < 2:
        raise ValueError(f"num_samples must be at least 2, not {num_samples}")
    effective_earth = _greater_than_zero(k_factor, "k_factor")

    # Both antennas stand over the ground the grid covers.
    sample_elevation_m(grid, transmitter[0], transmitter[1])
    sample_elevation_m(grid, receiver[0], receiver[1])

    east_m = receiver[0] - transmitter[0]
    north_m = receiver[1] - transmitter[1]
    length_m = math.hypot(east_m, north_m)
    spacing_m = length_m / (samples + 1)
    if spacing_m <= 0.0 or length_m - spacing_m <= 0.0:
        raise ValueError("tx_pos_m and rx_pos_m must not stand at the same place")

    fractions = [index / (samples + 1) for index in range(1, samples + 1)]
    fractions += _crossings(
        transmitter[0], receiver[0], grid.origin_xy_m[0], grid.step_m, grid.elevations_m.shape[1]
    )
    fractions += _crossings(
        transmitter[1], receiver[1], grid.origin_xy_m[1], grid.step_m, grid.elevations_m.shape[0]
    )

    wavelength_m = SPEED_OF_LIGHT_MPS / frequency_hz
    # The bulge of the effective Earth above the line between the antennas, per d1·d2.
    bulge_per_m2 = 1.0 / (2.0 * effective_earth * EARTH_RADIUS_M)
    # One Fresnel radius, inverted and squared, without the distance terms:
    # 2·(d1 + d2) / (d1·d2) = 2·(1/d1 + 1/d2).
    fresnel_per_sqrt_m = math.sqrt(2.0 / wavelength_m)
    worst_obstruction_m = -math.inf
    worst_intrusion = -math.inf
    for fraction in fractions:
        from_tx_m = fraction * length_m
        to_rx_m = length_m - from_tx_m
        if from_tx_m == 0.0 or to_rx_m == 0.0:
            # A crossing too close to an antenna to be a place of the path.
            continue
        ground_m = sample_elevation_m(
            grid, transmitter[0] + fraction * east_m, transmitter[1] + fraction * north_m
        )
        obstruction_m = (
            ground_m
            + from_tx_m * to_rx_m * bulge_per_m2
            - (transmitter[2] + fraction * (receiver[2] - transmitter[2]))
        )
        intrusion = obstruction_m * fresnel_per_sqrt_m * math.sqrt(1.0 / from_tx_m + 1.0 / to_rx_m)
        if math.isnan(intrusion):
            # The ground exactly on the line of sight where no Fresnel zone can be measured.
            intrusion = 0.0
        worst_obstruction_m = max(worst_obstruction_m, obstruction_m)
        worst_intrusion = max(worst_intrusion, min(intrusion, _FURTHEST_INTRUSION))

    return TerrainLosResult(
        is_los=worst_obstruction_m <= 0.0,
        max_obstruction_m=worst_obstruction_m,
        diffraction_loss_db=_knife_edge_loss_db(worst_intrusion),
    )
