"""Where the satellites of a ``Constellation`` stand, which of them the ground sees, and which see
each other: computed in chunks, on the compute backend of the host.

Three functions, each a pure function of what it is given and of the simulation time. None reads
a clock, draws a random number or keeps anything from one call to the next (ADR-0005, ADR-0009):

* :func:`compute_walker_positions` — the place and the velocity of every satellite of a set of
  circular orbits at one instant, in the frame fixed to the Earth.
* :func:`compute_visibility_matrix` — for every place on the ground and every satellite, the
  elevation of the satellite, the slant range, and whether the place has it in sight.
* :func:`compute_inter_satellite_los` — for every pair of satellites, whether the Earth stands
  between them.

The mathematics is that of :mod:`wsim.engine_ref.orbits`, satellite by satellite. What the kernel
adds is that thousands of satellites, and the pairs they make with places on the ground or with
one another, are computed together.

Chunks
------
Work is streamed in chunks of ``chunk_size``: the satellites are taken ``chunk_size`` at a time,
and a matrix of pairs as tiles of at most ``chunk_size`` rows by ``chunk_size`` columns. What is
held at any moment is bounded by the chunk and never by the size of the ``Constellation``, however
many pairs the result has. The chunk divides the work and changes nothing else: the result is the
same, to the bit, for every ``chunk_size``.

Compute backends
----------------
The ``ComputeBackend`` names where the arithmetic runs: NumPy, or PyTorch on the device it names,
in float64 in either case. PyTorch is imported when a kernel is first asked to compute with it
and never otherwise, so a host without it pays nothing. A kernel that is asked to compute with
PyTorch where it cannot be imported, or with CUDA where PyTorch reports that the host has none,
refuses (:class:`~wsim.contracts.errors.EngineUnavailableError`); it does not compute with NumPy
in its
place, since the caller asked for one device and would not be told that another had answered.

What is exact and what is not
-----------------------------
The place and the velocity of a satellite are the same to the bit on every compute backend and on
every host, and the same that :func:`wsim.engine_ref.orbits.circular_orbit_state` gives. That
needed a choice. The sine and the cosine of each angle of an orbit are taken on the host by its C
library, the library that function uses, and only the arithmetic that combines them is left to
the device. A device has a sine of its own, which differs from the library's in its last digit:
at the radius of a geostationary orbit that digit is 9 nanometres, more than the 1e-9 m the
kernel is held to, and two hosts would place one satellite nanometres apart. The arithmetic
itself is exact in IEEE 754, so the same operations in the same order give the same bits wherever
they run.

The elevation of a satellite passes through an arcsine, which is left to the device, so it can
differ from the NumPy result in about the twelfth decimal place of a degree: far below the ``1e-9``
the two are held to. Whether the Earth stands between two points follows from arithmetic alone.
"""

from __future__ import annotations

import importlib
import math
import numbers
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import numpy as np
import numpy.typing as npt

from wsim.compute.backend import ComputeBackend, resolve_backend
from wsim.contracts.errors import EngineUnavailableError, SchemaValidationError
from wsim.engine_ref.orbits import (
    EARTH_ANGULAR_VELOCITY_RADPS,
    EARTH_GRAVITATIONAL_PARAMETER_M3_S2,
    EARTH_RADIUS_M,
)

__all__ = [
    "OrbitArrays",
    "VisibilityResult",
    "compute_inter_satellite_los",
    "compute_visibility_matrix",
    "compute_walker_positions",
]

_ORBIT_COLUMNS = ("altitude_m", "inclination_deg", "raan_deg", "phase_deg")


@dataclass(frozen=True)
class OrbitArrays:
    """The ``Orbit`` of each of ``S`` satellites, column by column.

    Each field is an array of the same length ``S``: the altitude above the ground in metres, and
    the inclination, the right ascension of the ascending node and the phase at the start of the
    simulation in degrees — the four numbers :func:`wsim.engine_ref.orbits.circular_orbit_state`
    takes for one orbit. For the satellites of a Walker delta ``Orbital Shell`` the last two are
    given by :func:`wsim.engine_ref.orbits.plane_raan_deg` and
    :func:`wsim.engine_ref.orbits.initial_phase_deg`.

    What is given for a field becomes an array of float64. Nothing else is checked here: a kernel
    that reads the orbits refuses what is not sound, before it computes anything.
    """

    altitude_m: npt.NDArray[np.float64]
    inclination_deg: npt.NDArray[np.float64]
    raan_deg: npt.NDArray[np.float64]
    phase_deg: npt.NDArray[np.float64]

    def __post_init__(self) -> None:
        for name in _ORBIT_COLUMNS:
            object.__setattr__(self, name, np.asarray(getattr(self, name), dtype=np.float64))


@dataclass(frozen=True)
class VisibilityResult:
    """What ``G`` places on the ground see of ``S`` satellites at one instant, each array
    ``[ground, satellite]``."""

    elevation_deg: npt.NDArray[np.float64]
    """The angle the satellite stands above the horizon of the place, in degrees; negative below
    it, and ``-90`` where no direction is given to measure the angle."""
    slant_range_m: npt.NDArray[np.float64]
    """The length of the line from the place to the satellite, in metres."""
    clear_los: npt.NDArray[np.bool_]
    """Whether the place has the satellite in sight: above the horizon by the minimum elevation,
    with the Earth not between the two."""


# ---------------------------------------------------------------------------
# What is refused
# ---------------------------------------------------------------------------


def _refused(field: str, problem: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"{field} {problem}", details={"reason": "invalid_kernel_input", "field": field}
    )


def _chunk_size(value: int) -> int:
    """``chunk_size`` as the kernels take it: a whole number of rows, one or more."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise _refused("chunk_size", f"must be a whole number of rows of at least 1, not {value!r}")
    return value


def _finite(field: str, value: float) -> float:
    """A number of seconds or of degrees that is a finite number."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real) or not math.isfinite(value):
        raise _refused(field, f"must be a finite number, not {value!r}")
    return float(value)


def _numbers(field: str, value: npt.ArrayLike) -> npt.NDArray[np.float64]:
    """``value`` as an array of float64, whatever it was given as."""
    try:
        return np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as error:
        raise _refused(field, f"must hold numbers, not what it was given: {error}") from error


def _positions(field: str, positions: npt.ArrayLike) -> npt.NDArray[np.float64]:
    """``N`` places, each of three coordinates in metres in the frame fixed to the Earth, as an
    array ``(N, 3)`` of finite numbers."""
    array = _numbers(field, positions)
    if array.ndim != 2 or array.shape[1] != 3:
        raise _refused(field, f"must have the shape (N, 3), not {array.shape}")
    if not np.isfinite(array).all():
        raise _refused(field, "must hold finite numbers")
    return array


def _orbit_columns(orbits: OrbitArrays) -> tuple[npt.NDArray[np.float64], ...]:
    """The four arrays of ``orbits``, checked: each of one dimension and of finite numbers, all of
    one length, with an altitude that is a height above the ground."""
    if not isinstance(orbits, OrbitArrays):
        raise _refused("orbits", f"must be OrbitArrays, not {type(orbits).__name__}")
    columns = []
    for name in _ORBIT_COLUMNS:
        column = _numbers(f"orbits.{name}", getattr(orbits, name))
        if column.ndim != 1:
            raise _refused(
                f"orbits.{name}", f"must be an array of one dimension, not {column.ndim}"
            )
        if not np.isfinite(column).all():
            raise _refused(f"orbits.{name}", "must hold finite numbers")
        columns.append(column)
    lengths = {column.size for column in columns}
    if len(lengths) > 1:
        raise _refused("orbits", f"must have four arrays of one length, not of {sorted(lengths)}")
    if (columns[0] < 0.0).any():
        raise _refused("orbits.altitude_m", "must be a height above the ground, zero or more")
    return tuple(columns)


# ---------------------------------------------------------------------------
# Computing on the backend in use
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Math:
    """The functions of the geometry, as the backend in use names them.

    Each takes and gives arrays of float64 on that backend, so a formula written with them is
    computed by NumPy and by PyTorch alike: the same operations in the same order.
    """

    stack: Callable[[list[Any]], Any]
    """Columns of equal length as one array whose last axis holds a column's place: ``(S, 3)``."""
    norm: Callable[[Any], Any]
    """The length of each row of an array ``(..., 3)``: ``(...)``."""
    dot: Callable[[Any, Any], Any]
    """For each pair of rows of two arrays ``(..., 3)`` that broadcast together, the sum of the
    products of their coordinates: ``(...)``."""
    clip: Callable[[Any, float, float], Any]
    arcsin: Callable[[Any], Any]
    degrees: Callable[[Any], Any]
    nadir: Callable[[Any], Any]
    """Elevations with the undefined ones — where no direction is given to measure an angle —
    taken as ``-90``, so that every value returned is a number."""


def _to_nadir(elevations: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    return np.where(np.isnan(elevations), -90.0, elevations)


_NUMPY = _Math(
    stack=lambda columns: np.stack(columns, axis=-1),
    norm=lambda vectors: np.sqrt(np.sum(vectors * vectors, axis=-1)),
    dot=lambda first, second: np.sum(first * second, axis=-1),
    clip=np.clip,
    arcsin=np.arcsin,
    degrees=np.degrees,
    nadir=_to_nadir,
)


@dataclass(frozen=True)
class _Engine:
    """Where a kernel computes: the functions to compute with, and the way to the device."""

    math: _Math
    device: str
    torch: ModuleType | None
    """The PyTorch the device computes with; ``None`` where NumPy computes."""

    def array(self, values: npt.NDArray[np.float64]) -> Any:
        """``values`` on the device, in float64."""
        if self.torch is None:
            return values
        return self.torch.as_tensor(values, dtype=self.torch.float64, device=self.device)

    def host(self, values: Any) -> npt.NDArray[np.float64]:
        """A result of the device as an array on the host."""
        if isinstance(values, np.ndarray):
            return values
        brought_back: npt.NDArray[np.float64] = values.cpu().numpy()
        return brought_back


def _torch_math(torch: ModuleType) -> _Math:
    """The functions of the geometry as PyTorch names them.

    A length and a sum of products are the plain sum of the products of the coordinates, in their
    order: the same operations as the NumPy ones, so that the two backends agree on the arithmetic
    they share.
    """

    def dot(first: Any, second: Any) -> Any:
        return torch.sum(first * second, dim=-1)

    return _Math(
        stack=lambda columns: torch.stack(columns, dim=-1),
        norm=lambda vectors: torch.sqrt(dot(vectors, vectors)),
        dot=dot,
        clip=torch.clamp,
        arcsin=torch.arcsin,
        degrees=torch.rad2deg,
        nadir=lambda elevations: elevations.masked_fill(torch.isnan(elevations), -90.0),
    )


def _engine(backend: ComputeBackend | None) -> _Engine:
    """Where a kernel computes: the device of ``backend``, or of the compute backend the host
    resolves to where none is given.

    PyTorch is imported here and only here, when a compute backend that computes with it is
    asked for. Where it cannot be imported the kernel refuses: it was asked for a device, and
    computing with NumPy in its place would answer the caller's question with another one's. The
    CUDA compute backend is refused the same way where PyTorch reports no NVIDIA CUDA, so that
    the device is never asked for and found missing in the middle of a computation.
    """
    backend = resolve_backend() if backend is None else backend
    if backend.backend_kind == "numpy":
        return _Engine(_NUMPY, "cpu", None)
    try:
        torch = importlib.import_module("torch")
    except Exception as error:
        raise EngineUnavailableError(
            f"The compute backend {backend.backend_kind!r} computes with PyTorch, which this host"
            f" cannot import: {error}",
            details={"reason": "pytorch_unavailable", "backend_kind": backend.backend_kind},
        ) from error
    # Asked gently: a PyTorch build without ``torch.cuda`` reports no device as well as one does.
    is_available = getattr(getattr(torch, "cuda", None), "is_available", None)
    if backend.backend_kind == "cuda" and not (callable(is_available) and is_available()):
        raise EngineUnavailableError(
            "The compute backend 'cuda' needs an NVIDIA CUDA device, and PyTorch reports that this"
            f" host has none: its device {backend.device!r} cannot compute",
            details={
                "reason": "cuda_unavailable",
                "backend_kind": backend.backend_kind,
                "device": backend.device,
            },
        )
    return _Engine(_torch_math(torch), backend.device, torch)


def _rows(count: int, chunk_size: int) -> Iterator[slice]:
    """The rows of ``count``, ``chunk_size`` at a time."""
    for first in range(0, count, chunk_size):
        yield slice(first, min(first + chunk_size, count))


# ---------------------------------------------------------------------------
# The place of a satellite
# ---------------------------------------------------------------------------


def _orbit_angles(
    orbits: tuple[npt.NDArray[np.float64], ...], rows: slice, sim_time_s: float
) -> tuple[npt.NDArray[np.float64], ...]:
    """What the state of a satellite is built from, for the satellites of ``rows`` at
    ``sim_time_s``: the radius of the orbit, the speed of a body on it, and the sines and cosines
    of the node, the inclination and the argument of latitude.

    Every angle is taken one satellite at a time by the C library of the host, through the
    functions and the operations of :func:`wsim.engine_ref.orbits.circular_orbit_state` in its
    order, so the two agree to the bit whatever compute backend combines them later.
    """
    altitude_m, inclination_deg, raan_deg, phase_deg = orbits
    radii = [EARTH_RADIUS_M + altitude for altitude in altitude_m[rows].tolist()]
    motions = [math.sqrt(EARTH_GRAVITATIONAL_PARAMETER_M3_S2 / radius**3) for radius in radii]
    nodes = [math.radians(value) for value in raan_deg[rows].tolist()]
    inclinations = [math.radians(value) for value in inclination_deg[rows].tolist()]
    arguments = [
        math.radians(phase) + motion * sim_time_s
        for phase, motion in zip(phase_deg[rows].tolist(), motions, strict=True)
    ]
    count = len(radii)
    return (
        np.asarray(radii, dtype=np.float64),
        np.asarray(
            [radius * motion for radius, motion in zip(radii, motions, strict=True)],
            dtype=np.float64,
        ),
        np.fromiter(map(math.cos, nodes), dtype=np.float64, count=count),
        np.fromiter(map(math.sin, nodes), dtype=np.float64, count=count),
        np.fromiter(map(math.cos, inclinations), dtype=np.float64, count=count),
        np.fromiter(map(math.sin, inclinations), dtype=np.float64, count=count),
        np.fromiter(map(math.cos, arguments), dtype=np.float64, count=count),
        np.fromiter(map(math.sin, arguments), dtype=np.float64, count=count),
    )


def _state(
    angles: tuple[Any, ...], sim_time_s: float, stack: Callable[[list[Any]], Any]
) -> tuple[Any, Any]:
    """The state of each satellite at ``sim_time_s``, in the frame fixed to the Earth, from what
    :func:`_orbit_angles` gives: the same products and sums, in the same order, as
    :func:`wsim.engine_ref.orbits.circular_orbit_state`."""
    radius, speed = angles[0], angles[1]
    cos_node, sin_node, cos_inclination, sin_inclination, cos_argument, sin_argument = angles[2:]
    angle = EARTH_ANGULAR_VELOCITY_RADPS * sim_time_s
    cosine, sine = math.cos(angle), math.sin(angle)

    def turned(x: Any, y: Any) -> tuple[Any, Any]:
        """``x`` and ``y`` turned about ``z`` by the angle the Earth has turned through, clockwise
        seen from above: the way a direction fixed in the sky turns in the frame fixed to the
        Earth."""
        return cosine * x + sine * y, cosine * y - sine * x

    # In the inertial frame the position is of length ``radius`` and the velocity, at right
    # angles to it, of length ``radius`` times the mean motion.
    x, y = turned(
        radius * (cos_node * cos_argument - sin_node * sin_argument * cos_inclination),
        radius * (sin_node * cos_argument + cos_node * sin_argument * cos_inclination),
    )
    position = [x, y, radius * (sin_argument * sin_inclination)]
    # The Earth-fixed frame turns with the Earth, so a point at rest in it moves in the inertial
    # frame; a satellite's Earth-fixed velocity is its inertial one less that of the ground
    # beneath it, which is the turning of the Earth carried by where the satellite is.
    west, north = turned(
        speed * (-cos_node * sin_argument - sin_node * cos_argument * cos_inclination),
        speed * (-sin_node * sin_argument + cos_node * cos_argument * cos_inclination),
    )
    velocity = [
        west - EARTH_ANGULAR_VELOCITY_RADPS * (-y),
        north - EARTH_ANGULAR_VELOCITY_RADPS * x,
        speed * (cos_argument * sin_inclination),
    ]
    return stack(position), stack(velocity)


def compute_walker_positions(
    orbits: OrbitArrays,
    sim_time_s: float,
    *,
    chunk_size: int = 1024,
    backend: ComputeBackend | None = None,
) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]:
    """The state at ``sim_time_s`` of every satellite of ``orbits``: its position in metres and its
    velocity in metres per second, in the frame fixed to the Earth, as two arrays ``(S, 3)``.

    The satellites are taken ``chunk_size`` at a time. The result is the one
    :func:`wsim.engine_ref.orbits.circular_orbit_state` gives for each satellite, and is the same
    for every ``chunk_size`` and every compute backend.

    What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
    anything is computed: a ``chunk_size`` that is not a whole number of one or more, an instant
    that is not a finite number, orbits whose four arrays are not of one length or do not hold
    finite numbers, and an altitude below the ground.
    """
    columns = _orbit_columns(orbits)
    sim_time_s = _finite("sim_time_s", sim_time_s)
    chunk_size = _chunk_size(chunk_size)
    engine = _engine(backend)
    count = columns[0].size
    positions_m = np.empty((count, 3), dtype=np.float64)
    velocities_mps = np.empty((count, 3), dtype=np.float64)
    for rows in _rows(count, chunk_size):
        angles = _orbit_angles(columns, rows, sim_time_s)
        position, velocity = _state(
            tuple(engine.array(column) for column in angles), sim_time_s, engine.math.stack
        )
        positions_m[rows], velocities_mps[rows] = engine.host(position), engine.host(velocity)
    return positions_m, velocities_mps


# ---------------------------------------------------------------------------
# What the Earth stands between
# ---------------------------------------------------------------------------


def _outside_the_earth(functions: _Math, start: Any, end: Any) -> Any:
    """For each pair of a point of ``start`` and a point of ``end`` that broadcast together:
    whether the straight line from one to the other stays out of the Earth's interior.

    The closest approach of each line to the centre of the Earth is found over the whole line,
    clamped to its ends — as :func:`wsim.engine_ref.orbits.line_of_sight_is_clear` finds it for
    one pair. A line whose end lies on the sphere leaves it at once unless it cuts back in.
    """
    segment = end - start
    with np.errstate(divide="ignore", invalid="ignore"):
        turn = functions.clip(
            -functions.dot(start, segment) / functions.dot(segment, segment), 0.0, 1.0
        )
    closest = functions.norm(start + turn[..., None] * segment)
    earth_clear = closest >= EARTH_RADIUS_M * (1.0 - 1e-9)
    return earth_clear


# ---------------------------------------------------------------------------
# What a place on the ground sees of a satellite
# ---------------------------------------------------------------------------


def _visibility(
    functions: _Math, ground: Any, up: Any, satellites: Any, min_elevation_deg: float
) -> tuple[Any, Any, Any]:
    """One tile of places ``ground`` — each with the direction ``up`` from it — and satellites:
    the elevation of each satellite in degrees, the slant range in metres, and whether the place
    has the satellite in sight, as arrays ``[place, satellite]``.

    In sight is to stand at least ``min_elevation_deg`` above the horizon of the place, with the
    Earth not between the two: the rule by which the engine judged the sight of the ground before
    this kernel.
    """
    offset = satellites - ground[:, None, :]
    slant_range_m = functions.norm(offset)
    with np.errstate(divide="ignore", invalid="ignore"):
        sine = functions.dot(offset, up[:, None, :]) / slant_range_m
    elevation_deg = functions.nadir(
        functions.degrees(functions.arcsin(functions.clip(sine, -1.0, 1.0)))
    )
    above_the_mask = elevation_deg >= min_elevation_deg
    return (
        elevation_deg,
        slant_range_m,
        above_the_mask & _outside_the_earth(functions, ground[:, None, :], satellites),
    )


def compute_visibility_matrix(
    ground_positions_m: npt.NDArray[np.float64],
    satellite_positions_m: npt.NDArray[np.float64],
    *,
    min_elevation_deg: float = 0.0,
    chunk_size: int = 1024,
    backend: ComputeBackend | None = None,
) -> VisibilityResult:
    """What each place on the ground sees of each satellite at one instant.

    ``ground_positions_m`` is ``G`` places and ``satellite_positions_m`` ``S`` satellites, in metres
    in the frame fixed to the Earth. For every pair the result holds, as arrays ``[ground,
    satellite]``:

    * ``elevation_deg`` — the angle the satellite stands above the horizon of the place, measured
      from the direction away from the centre of the Earth; ``-90`` where the place or the
      satellite's direction from it is undefined, as when the two coincide;
    * ``slant_range_m`` — the length of the line from the place to the satellite;
    * ``clear_los`` — whether the place has the satellite in sight: it stands at least
      ``min_elevation_deg`` above the horizon, and the Earth is not between the two.

    The pairs are computed tile by tile, of at most ``chunk_size`` places by ``chunk_size``
    satellites, so what is held at once never grows with ``G`` or ``S``. The result is the same
    for every ``chunk_size`` and every compute backend.

    What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
    anything is computed: a ``chunk_size`` that is not a whole number of one or more, a minimum
    elevation that is not a finite number, and positions not given as ``(N, 3)`` finite numbers.
    """
    grounds = _positions("ground_positions_m", ground_positions_m)
    satellites = _positions("satellite_positions_m", satellite_positions_m)
    min_elevation_deg = _finite("min_elevation_deg", min_elevation_deg)
    chunk_size = _chunk_size(chunk_size)
    engine = _engine(backend)
    place_count, satellite_count = len(grounds), len(satellites)
    elevation_deg = np.empty((place_count, satellite_count), dtype=np.float64)
    slant_range_m = np.empty((place_count, satellite_count), dtype=np.float64)
    clear_los = np.empty((place_count, satellite_count), dtype=np.bool_)
    with np.errstate(divide="ignore", invalid="ignore"):
        for ground_rows in _rows(place_count, chunk_size):
            ground = grounds[ground_rows]
            # The horizon of a place is its plane tangent to the sphere: an elevation is measured
            # from the direction away from the centre of the Earth at the place.
            up = ground / np.linalg.norm(ground, axis=-1, keepdims=True)
            ground, up = engine.array(ground), engine.array(up)
            for satellite_rows in _rows(satellite_count, chunk_size):
                tile = _visibility(
                    engine.math,
                    ground,
                    up,
                    engine.array(satellites[satellite_rows]),
                    min_elevation_deg,
                )
                rows = ground_rows, satellite_rows
                elevation_deg[rows], slant_range_m[rows], clear_los[rows] = (
                    engine.host(value) for value in tile
                )
    return VisibilityResult(
        elevation_deg=elevation_deg, slant_range_m=slant_range_m, clear_los=clear_los
    )


# ---------------------------------------------------------------------------
# Whether two satellites see each other
# ---------------------------------------------------------------------------


def compute_inter_satellite_los(
    positions_m: npt.NDArray[np.float64],
    *,
    chunk_size: int = 1024,
    backend: ComputeBackend | None = None,
) -> npt.NDArray[np.bool_]:
    """Whether each pair of satellites sees each other at one instant: a square, symmetric array
    ``[satellite, satellite]`` that is ``True`` where the Earth does not stand between the two.

    ``positions_m`` gives ``S`` satellites in metres in the frame fixed to the Earth. A satellite
    is never in sight of itself: the diagonal is ``False``.

    The pairs are computed tile by tile, of at most ``chunk_size`` satellites by ``chunk_size``
    satellites. The result has ``S²`` entries and is returned whole, but nothing else of that size
    is ever held: the work stays bounded by the chunk for a constellation of any size.

    What is not sound is refused with :class:`~wsim.contracts.errors.SchemaValidationError` before
    anything is computed: a ``chunk_size`` that is not a whole number of one or more, and positions
    not given as ``(N, 3)`` finite numbers.
    """
    positions = _positions("positions_m", positions_m)
    chunk_size = _chunk_size(chunk_size)
    engine = _engine(backend)
    count = len(positions)
    clear_los = np.empty((count, count), dtype=np.bool_)
    with np.errstate(divide="ignore", invalid="ignore"):
        for rows in _rows(count, chunk_size):
            start = engine.array(positions[rows])[:, None, :]
            for columns in _rows(count, chunk_size):
                end = engine.array(positions[columns])[None, :, :]
                clear_los[rows, columns] = engine.host(_outside_the_earth(engine.math, start, end))
    np.fill_diagonal(clear_los, False)
    return clear_los
