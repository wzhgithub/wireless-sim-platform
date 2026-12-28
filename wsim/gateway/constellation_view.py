"""The data of the Constellation View: where a constellation's satellites, orbits, stations and
beams are over a span of simulation time, for the console to draw (ADR-0015, "in the twin"; Q21).

Every place here is computed by :mod:`wsim.engine_ref.orbits` and by nothing else, so the view
cannot disagree with a run: a satellite is drawn where the engine will find it at the same
simulation time. Positions are in the frame fixed to the Earth, in metres — ``z`` along the
Earth's axis and ``x`` through the Greenwich meridian — and are answered to the metre, which is
finer than any view of the Earth can show.

What the route answers
----------------------
* the instants sampled: ``from_s``, then every ``step_s`` up to ``to_s``;
* for every satellite, its position at each of those instants. Between two instants a view
  interpolates; the step is the view's to choose, and an answer is bounded (``MAX_POSITIONS``) so
  that a view of the first Starlink generation cannot ask for the impossible. The size of an
  answer is found by arithmetic before any instant is built, so a step too small for its span is
  refused without the instants having been made;
* every orbital plane of every shell as one line of positions, drawn as it stands at ``from_s``.
  A plane turns with the Earth's turning in the frame fixed to the Earth, and nothing else
  moves it, so ``earth_rotation_rad`` gives the angle to turn a line by at each later instant;
* the places of the ``Feeder Station`` s and of the park — the park's place is an assumption
  (``wsim.contracts.constellation.PARK_LATITUDE_DEG``), and the answer says so;
* the ``Beam`` s of a satellite of each shell: how many there are, how wide each is and where
  each points, until the task of the channel defines them (see :func:`beam_pattern`).

Everything here is a pure function of the constellation and of the span asked for. Nothing reads
a clock or a file, so the same request is answered with the same document on every host; a view
built once is kept to be answered again, as it cannot change, in a cache that is small by what it
holds and not by how many views it counts (:class:`ConstellationViewCache`).
"""

from __future__ import annotations

import gzip
import math
import threading
from collections import OrderedDict
from collections.abc import Hashable
from fractions import Fraction
from typing import NamedTuple

from pydantic import Field

from presets_examples.constellations import build_builtin_constellations
from wsim.contracts.constellation import (
    PARK_LATITUDE_DEG,
    PARK_LONGITUDE_DEG,
    Constellation,
    FeederStation,
    FrequencyBand,
    OrbitalShell,
    PayloadKind,
)
from wsim.contracts.errors import (
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.contracts.twin import TwinFrozenModel
from wsim.engine_ref.orbits import (
    EARTH_ANGULAR_VELOCITY_RADPS,
    EARTH_GRAVITATIONAL_PARAMETER_M3_S2,
    EARTH_RADIUS_M,
    earth_rotation_angle_rad,
    ground_position_m,
    orbital_period_s,
)
from wsim.engine_ref.physics import NDArrayF

__all__ = [
    "BEAM_BASIS_ASSUMED",
    "BEAM_COUNT_DEFAULT",
    "BEAM_REACH_MIN_ELEVATION_DEG",
    "BUILTIN_CONSTELLATIONS",
    "ConstellationSummary",
    "ConstellationView",
    "ConstellationViewCache",
    "ConstellationViewCacheInfo",
    "MAX_CACHED_POSITIONS",
    "MAX_POSITIONS",
    "ORBIT_LINE_POINTS",
    "THE_STEPS_A_VIEW_ASKS_BY",
    "beam_pattern",
    "built_in_constellation",
    "constellation_view",
    "constellation_view_cache_clear",
    "constellation_view_cache_info",
    "constellation_view_payload",
    "list_constellations",
    "satellite_id",
]

#: How many ``Beam`` s a satellite carries unless a constellation says otherwise: the default of
#: ADR-0015, as in the evaluation of TR 38.821.
BEAM_COUNT_DEFAULT = 19

#: The lowest elevation at which a place on the ground is still reached by a satellite's beams:
#: the reach a shell's altitude gives is drawn down to this angle, until the task of the channel
#: defines the width of a beam. It is an assumption, and every pattern names it.
BEAM_REACH_MIN_ELEVATION_DEG = 10.0

#: What a beam pattern's ``basis`` says while its width is the one above: taken from the shell's
#: altitude alone, and not from a channel model.
BEAM_BASIS_ASSUMED = "assumed_from_altitude"

#: The most positions one answer holds: a view of thousands of satellites over a long span asks
#: for a longer step rather than for an answer no browser can take in.
MAX_POSITIONS = 400_000

#: The most positions the views kept in cache hold in all: no more than one answer may. A view
#: of the first Starlink generation retains about 39 MB, and one near the bound of an answer about
#: twice that, so a cache that counted views and not their size would hold a gigabyte for whoever
#: asked for enough spans of the largest constellation.
MAX_CACHED_POSITIONS = MAX_POSITIONS

#: The steps, in seconds, a view asks by — the ones a person reads on a control of time. The
#: refusal of an answer that would be too large names the least of these that fits.
THE_STEPS_A_VIEW_ASKS_BY: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 15.0, 30.0, 60.0, 120.0, 300.0)

#: How many points draw one orbit.
ORBIT_LINE_POINTS = 120

#: The constellations the platform ships, by how a run names them.
BUILTIN_CONSTELLATIONS: dict[str, Constellation] = {
    constellation.ref: constellation for constellation in build_builtin_constellations()
}


# ---------------------------------------------------------------------------
# The documents
# ---------------------------------------------------------------------------


class GroundPlace(TwinFrozenModel):
    """A place on the ground, where it stands on the spherical Earth."""

    place_id: str
    name: str
    latitude_deg: float
    longitude_deg: float
    position_m: tuple[int, int, int]
    """In the frame fixed to the Earth, in metres."""
    assumed: bool = False
    """Whether the place is an assumption the platform makes rather than a position given to it."""


class SatelliteTrack(TwinFrozenModel):
    """One satellite: where it is at each sampled instant."""

    satellite_id: str
    shell_id: str
    plane_index: int
    satellite_index: int
    positions_m: tuple[tuple[int, int, int], ...]
    """One position per instant of ``ConstellationView.times_s``, in the frame fixed to the
    Earth and in metres."""


class OrbitLine(TwinFrozenModel):
    """One orbital plane of a shell, as the line its satellites travel."""

    shell_id: str
    plane_index: int
    points_m: tuple[tuple[int, int, int], ...]
    """The line as it stands at the first instant of the span; turn it by
    ``ConstellationView.earth_rotation_rad`` for a later one."""


class BeamPattern(TwinFrozenModel):
    """The ``Beam`` s of a satellite of one shell: how many, how wide, and where each points.

    An axis is a unit vector in the frame of the satellite: ``x`` towards the ground (nadir),
    ``y`` along the satellite's motion and ``z`` across it. A beam reaches the ground within the
    cone of ``half_angle_deg`` about its axis. While ``basis`` is
    :data:`BEAM_BASIS_ASSUMED` the width is drawn from the shell's altitude alone
    (:func:`beam_pattern`); the task of the channel replaces it with its own.
    """

    shell_id: str
    beam_count: int
    half_angle_deg: float
    axes: tuple[tuple[float, float, float], ...]
    basis: str
    min_elevation_deg: float


class ConstellationView(TwinFrozenModel):
    """What the Constellation View draws of one constellation over one span of time."""

    constellation_ref: str
    constellation: Constellation
    earth_radius_m: float
    from_s: float
    to_s: float
    step_s: float
    times_s: tuple[float, ...]
    """The instants sampled, from ``from_s`` upwards, each ``step_s`` after the one before."""
    earth_rotation_rad: tuple[float, ...]
    """How far the Earth has turned through at each sampled instant."""
    satellites: tuple[SatelliteTrack, ...]
    orbits: tuple[OrbitLine, ...]
    feeder_stations: tuple[GroundPlace, ...]
    park: GroundPlace
    """Where the park of the twin is taken to stand: an assumption, and said to be one."""
    beams: tuple[BeamPattern, ...]


class ShellSummary(TwinFrozenModel):
    """What a view chooses a constellation by, for one of its shells."""

    shell_id: str
    altitude_km: float
    inclination_deg: float
    plane_count: int
    satellites_per_plane: int
    satellite_count: int
    orbit_period_s: float
    """The time a satellite of the shell takes to go round once, as the engine computes it."""


class ConstellationSummary(TwinFrozenModel):
    """One constellation as the list of them names it."""

    ref: str
    constellation_id: str
    version: str
    name: str
    description: str = ""
    payload: PayloadKind
    service_band: FrequencyBand
    feeder_band: FrequencyBand
    satellite_count: int = Field(ge=1)
    shells: tuple[ShellSummary, ...]
    feeder_stations: tuple[FeederStation, ...]


def _metres(position: NDArrayF) -> tuple[int, int, int]:
    """A position in metres, to the metre."""
    return (round(float(position[0])), round(float(position[1])), round(float(position[2])))


def satellite_id(shell_id: str, plane_index: int, satellite_index: int) -> str:
    """How the view names one satellite: its shell, its plane and its place in that plane."""
    return f"{shell_id}/{plane_index}/{satellite_index}"


def list_constellations() -> tuple[ConstellationSummary, ...]:
    """The constellations the platform ships, in the order it lists them."""
    return tuple(_summary_of(constellation) for constellation in BUILTIN_CONSTELLATIONS.values())


def _summary_of(constellation: Constellation) -> ConstellationSummary:
    return ConstellationSummary(
        ref=constellation.ref,
        constellation_id=constellation.constellation_id,
        version=constellation.version,
        name=constellation.name,
        description=constellation.description,
        payload=constellation.payload,
        service_band=constellation.service_band,
        feeder_band=constellation.feeder_band,
        satellite_count=constellation.satellite_count,
        shells=tuple(_shell_summary_of(shell) for shell in constellation.shells),
        feeder_stations=constellation.feeder_stations,
    )


def _shell_summary_of(shell: OrbitalShell) -> ShellSummary:
    return ShellSummary(
        shell_id=shell.shell_id,
        altitude_km=shell.altitude_km,
        inclination_deg=shell.inclination_deg,
        plane_count=shell.plane_count,
        satellites_per_plane=shell.satellites_per_plane,
        satellite_count=shell.satellite_count,
        orbit_period_s=float(orbital_period_s(shell.altitude_km * 1000.0)),
    )


def built_in_constellation(ref: str) -> Constellation:
    """The shipped constellation a run names as ``ref``, or the typed refusal when there is
    none."""
    found = BUILTIN_CONSTELLATIONS.get(ref)
    if found is None:
        raise ResourceNotFoundError(
            f"the platform ships no constellation named {ref}: the ones it ships are"
            f" {', '.join(BUILTIN_CONSTELLATIONS)}",
            details={"constellation_ref": ref, "shipped": sorted(BUILTIN_CONSTELLATIONS)},
        )
    return found


def instant_count(from_s: float, to_s: float, step_s: float) -> int:
    """How many instants :func:`sampled_times` holds for a span — ``from_s``, then one every
    ``step_s`` up to ``to_s`` — found by arithmetic, without building any of them.

    A caller that bounds the size of its answer asks this first, so that a step too small for the
    span is refused before the first instant exists rather than after the instants were built.

    A bound or a step that is not a finite number is a 400
    :class:`~wsim.contracts.errors.SchemaValidationError`: ``nan``, ``inf`` and ``-inf`` are read as
    numbers of the parameter's type, and no comparison with ``nan`` is true, so they are looked
    for before anything is compared. So is a span that holds no instant: one that ends where it
    begins, one before the start of the simulation, or one sampled at a step that is not positive.
    A span so many steps long that their quotient overflows a float is counted exactly instead;
    it is then more instants than any answer holds, and only that it is refused matters.
    """
    for name, value in (("from_s", from_s), ("to_s", to_s), ("step_s", step_s)):
        if not math.isfinite(value):
            raise SchemaValidationError(
                f"{name} is a number of seconds of the simulation time and must be finite:"
                f" {name} is {value}",
                details={"reason": "value_not_finite", "parameter": name, "value": str(value)},
            )
    if step_s <= 0.0:
        raise SchemaValidationError(
            f"step_s is the time between two instants of the view and is above zero: {step_s}",
            details={"reason": "step_not_positive", "step_s": step_s},
        )
    if from_s < 0.0:
        raise SchemaValidationError(
            f"simulation time starts at zero, and from_s is {from_s}",
            details={"reason": "time_before_the_start", "from_s": from_s},
        )
    if to_s <= from_s:
        raise SchemaValidationError(
            f"the span of the view ends where it begins: from_s is {from_s} and to_s is {to_s}",
            details={"reason": "empty_span", "from_s": from_s, "to_s": to_s},
        )
    steps = (to_s - from_s) / step_s
    if math.isfinite(steps):
        return math.floor(steps + 1e-9) + 1
    return math.floor(Fraction(to_s - from_s) / Fraction(step_s)) + 1


def sampled_times(from_s: float, to_s: float, step_s: float) -> tuple[float, ...]:
    """The instants from ``from_s`` upwards, each ``step_s`` after the one before, up to ``to_s``;
    ``to_s`` itself when the span is a whole number of steps.

    The span is refused as :func:`instant_count` refuses it. The number of instants is
    :func:`instant_count`, which a caller bounds its answer by before any instant is built.
    """
    return tuple(from_s + index * step_s for index in range(instant_count(from_s, to_s, step_s)))


def positions_of(constellation: Constellation, instants: int) -> int:
    """How many positions an answer holds for ``constellation`` at ``instants`` sampled instants."""
    return constellation.satellite_count * instants


def least_step_that_fits(constellation: Constellation, from_s: float, to_s: float) -> float | None:
    """The least of the steps a view asks by whose answer over the span fits
    :data:`MAX_POSITIONS`; ``None`` when even the longest does not.

    The size of each candidate's answer is found by arithmetic; no instant is built."""
    for step in THE_STEPS_A_VIEW_ASKS_BY:
        if positions_of(constellation, instant_count(from_s, to_s, step)) <= MAX_POSITIONS:
            return step
    return None


def beam_pattern(shell: OrbitalShell) -> BeamPattern:
    """The ``Beam`` s of a satellite of ``shell``, until the task of the channel defines them.

    A satellite carries :data:`BEAM_COUNT_DEFAULT` beams in a hexagonal pattern about the
    nadir: one looking straight down, a ring of six one beam's width from it and a ring of twelve
    two widths from it, each ring at its angular distance from the nadir and not at its distance
    on a flat plane. Their width follows from the shell's altitude alone: the pattern is drawn as
    reaching every place on the ground that sees the satellite at
    :data:`BEAM_REACH_MIN_ELEVATION_DEG` above its horizon or more, and a beam is a cone a third
    as wide as the angle at which the satellite sees the nearest of those places — so the
    outermost beams end at that angle, and fall a little short of it between them. The task of the
    channel is to replace this with the width and the directions its antenna model gives, per
    altitude; the pattern says by its ``basis`` that it is the assumption.
    """
    altitude_m = shell.altitude_km * 1000.0
    radius_m = EARTH_RADIUS_M + altitude_m
    elevation = math.radians(BEAM_REACH_MIN_ELEVATION_DEG)
    # The angle at the satellite between the nadir and a place on the ground that sees it at the
    # least elevation, from the triangle of the satellite, that place and the centre of the Earth.
    reach = math.degrees(math.asin(EARTH_RADIUS_M * math.cos(elevation) / radius_m))
    spacing_deg = reach / 3.0
    spacing = math.radians(spacing_deg)
    points: list[tuple[int, float, tuple[float, float, float]]] = []
    # The points of the hexagonal lattice within two steps of its centre: 1, then 6, then 12.
    for row in range(-2, 3):
        for column in range(-2, 3):
            ring = (abs(row) + abs(column) + abs(row + column)) // 2
            if ring > 2:
                continue
            # Where a point stands in the lattice gives the direction it looks in from the nadir,
            # and its ring gives how far from the nadir it looks. Given as an angle, the cone of
            # the outermost ring ends ``ring + 1`` widths from the nadir: at the reach.
            along = column + row / 2.0
            across = (math.sqrt(3.0) / 2.0) * row
            bearing = math.atan2(across, along)
            turn = ring * spacing
            points.append(
                (
                    ring,
                    bearing,
                    (
                        math.cos(turn),
                        math.sin(turn) * math.cos(bearing),
                        math.sin(turn) * math.sin(bearing),
                    ),
                )
            )
    # The centre of the pattern first, then each ring outwards, around from one bearing.
    axes = tuple(axis for _, _, axis in sorted(points, key=lambda point: (point[0], point[1])))
    return BeamPattern(
        shell_id=shell.shell_id,
        beam_count=BEAM_COUNT_DEFAULT,
        half_angle_deg=spacing_deg,
        axes=tuple(axes),
        basis=BEAM_BASIS_ASSUMED,
        min_elevation_deg=BEAM_REACH_MIN_ELEVATION_DEG,
    )


def _orbit_lines(constellation: Constellation, at_s: float) -> tuple[OrbitLine, ...]:
    angle_e = EARTH_ANGULAR_VELOCITY_RADPS * at_s
    cos_e = math.cos(angle_e)
    sin_e = math.sin(angle_e)
    cos = math.cos
    sin = math.sin
    radians = math.radians
    lines: list[OrbitLine] = []
    for shell in constellation.shells:
        radius_m = EARTH_RADIUS_M + shell.altitude_km * 1000.0
        mean_motion = math.sqrt(EARTH_GRAVITATIONAL_PARAMETER_M3_S2 / radius_m**3)
        phase_shift = mean_motion * at_s
        inc = radians(shell.inclination_deg)
        cos_inc = cos(inc)
        sin_inc = sin(inc)
        ring = [
            (
                cos(radians(360.0 * point / ORBIT_LINE_POINTS) + phase_shift),
                sin(radians(360.0 * point / ORBIT_LINE_POINTS) + phase_shift),
            )
            for point in range(ORBIT_LINE_POINTS)
        ]
        for plane_index in range(shell.plane_count):
            node = radians(shell.raan_offset_deg + 360.0 * plane_index / shell.plane_count)
            cos_node = cos(node)
            sin_node = sin(node)
            points: list[tuple[int, int, int]] = []
            for cos_arg, sin_arg in ring:
                px_i = radius_m * (cos_node * cos_arg - sin_node * sin_arg * cos_inc)
                py_i = radius_m * (sin_node * cos_arg + cos_node * sin_arg * cos_inc)
                pz_i = radius_m * (sin_arg * sin_inc)
                points.append(
                    (
                        round(cos_e * px_i + sin_e * py_i),
                        round(cos_e * py_i - sin_e * px_i),
                        round(pz_i),
                    )
                )
            lines.append(
                OrbitLine.model_construct(
                    shell_id=shell.shell_id, plane_index=plane_index, points_m=tuple(points)
                )
            )
    return tuple(lines)


def _satellites(
    constellation: Constellation, times_s: tuple[float, ...]
) -> tuple[SatelliteTrack, ...]:
    cos = math.cos
    sin = math.sin
    radians = math.radians
    earth_trig = [
        (
            cos(EARTH_ANGULAR_VELOCITY_RADPS * instant),
            sin(EARTH_ANGULAR_VELOCITY_RADPS * instant),
        )
        for instant in times_s
    ]
    tracks: list[SatelliteTrack] = []
    for shell in constellation.shells:
        radius_m = EARTH_RADIUS_M + shell.altitude_km * 1000.0
        mean_motion = math.sqrt(EARTH_GRAVITATIONAL_PARAMETER_M3_S2 / radius_m**3)
        inc = radians(shell.inclination_deg)
        cos_inc = cos(inc)
        sin_inc = sin(inc)
        step_deg = 360.0 / shell.satellites_per_plane
        pattern_step_deg = 360.0 / shell.satellite_count
        instant_data = [
            (mean_motion * instant, cos_e, sin_e)
            for instant, (cos_e, sin_e) in zip(times_s, earth_trig, strict=True)
        ]
        shell_id = shell.shell_id
        for plane_index in range(shell.plane_count):
            node = radians(shell.raan_offset_deg + 360.0 * plane_index / shell.plane_count)
            cos_node = cos(node)
            sin_node = sin(node)
            plane_phase = (
                shell.phase_offset_deg + plane_index * shell.phasing_factor_f * pattern_step_deg
            )
            for satellite_index in range(shell.satellites_per_plane):
                phase_rad = radians(plane_phase + satellite_index * step_deg)
                positions: list[tuple[int, int, int]] = []
                for phase_shift, cos_e, sin_e in instant_data:
                    arg = phase_rad + phase_shift
                    cos_arg = cos(arg)
                    sin_arg = sin(arg)
                    px_i = radius_m * (cos_node * cos_arg - sin_node * sin_arg * cos_inc)
                    py_i = radius_m * (sin_node * cos_arg + cos_node * sin_arg * cos_inc)
                    pz_i = radius_m * (sin_arg * sin_inc)
                    positions.append(
                        (
                            round(cos_e * px_i + sin_e * py_i),
                            round(cos_e * py_i - sin_e * px_i),
                            round(pz_i),
                        )
                    )
                tracks.append(
                    SatelliteTrack.model_construct(
                        satellite_id=satellite_id(shell_id, plane_index, satellite_index),
                        shell_id=shell_id,
                        plane_index=plane_index,
                        satellite_index=satellite_index,
                        positions_m=tuple(positions),
                    )
                )
    return tuple(tracks)


def _ground_place(
    place_id: str, name: str, latitude_deg: float, longitude_deg: float, *, assumed: bool
) -> GroundPlace:
    return GroundPlace(
        place_id=place_id,
        name=name,
        latitude_deg=latitude_deg,
        longitude_deg=longitude_deg,
        position_m=_metres(ground_position_m(latitude_deg, longitude_deg)),
        assumed=assumed,
    )


def _positions_held(view: ConstellationView) -> int:
    """How many positions a built view holds: one to a satellite at each of its instants."""
    return len(view.satellites) * len(view.times_s)


class ConstellationViewCacheInfo(NamedTuple):
    """What a :class:`ConstellationViewCache` holds and has been asked, as
    :func:`functools.lru_cache` reports a cache of its own."""

    hits: int
    """Asks answered by a view already kept."""
    misses: int
    """Asks no kept view answered."""
    currsize: int
    """The views kept."""
    positions: int
    """The positions the views kept hold in all."""
    budget: int
    """The most positions the views kept may hold in all."""


class ConstellationViewCache:
    """The views built once, kept to be answered again without being built.

    Together the views kept hold no more positions than ``budget``. A view of thousands of
    satellites over a long span is tens of megabytes, so the cache is bounded by what it holds
    and not by how many views it counts: when keeping a view would take it past its budget, the
    view asked for longest ago is given up first, and as many more as it takes. A view that does
    not fit in the whole budget is not kept.

    A view is asked for by the key it was kept under: anything hashable that names the
    constellation and the span. Asking for a view is asking for it — a view asked for again is
    the last to go. The cache may be used from several threads at once; a view is built outside
    it, and two threads that ask for the same view at the same time may both build it, and the
    first built is the one kept.
    """

    def __init__(self, budget: int) -> None:
        self.budget = budget
        self._lock = threading.Lock()
        self._views: OrderedDict[Hashable, ConstellationView] = OrderedDict()
        self._encoded: dict[Hashable, tuple[bytes, bytes]] = {}
        self._positions = 0
        self._hits = 0
        self._misses = 0

    def get(self, key: Hashable) -> ConstellationView | None:
        """The view kept under ``key``, or ``None`` when none is; asking for one marks it as
        asked for now."""
        with self._lock:
            view = self._views.get(key)
            if view is None:
                self._misses += 1
                return None
            self._views.move_to_end(key)
            self._hits += 1
            return view

    def get_encoded(self, key: Hashable) -> tuple[bytes, bytes] | None:
        """Cached ``(json_bytes, gzip_bytes)`` for ``key``, if already serialized."""
        with self._lock:
            return self._encoded.get(key)

    def keep_encoded(self, key: Hashable, json_bytes: bytes, gz_bytes: bytes) -> None:
        """Caches serialized payloads only while ``key`` remains in the bounded view cache."""
        with self._lock:
            if key in self._views:
                self._encoded[key] = (json_bytes, gz_bytes)

    def keep(self, key: Hashable, view: ConstellationView) -> None:
        """Keeps ``view`` under ``key``, giving up views asked for longest ago until what is
        kept holds within the budget; a view already kept under ``key`` is left as it is."""
        with self._lock:
            if key in self._views:
                return
            self._views[key] = view
            self._positions += _positions_held(view)
            while self._positions > self.budget and self._views:
                evicted_key, given_up = self._views.popitem(last=False)
                self._encoded.pop(evicted_key, None)
                self._positions -= _positions_held(given_up)

    def clear(self) -> None:
        """Lets go of every view kept, and counts the asks from again."""
        with self._lock:
            self._views.clear()
            self._encoded.clear()
            self._positions = 0
            self._hits = 0
            self._misses = 0

    def info(self) -> ConstellationViewCacheInfo:
        """What the cache holds and has been asked."""
        with self._lock:
            return ConstellationViewCacheInfo(
                hits=self._hits,
                misses=self._misses,
                currsize=len(self._views),
                positions=self._positions,
                budget=self.budget,
            )


#: The views the gateway keeps, for :func:`constellation_view`.
_VIEWS_KEPT = ConstellationViewCache(MAX_CACHED_POSITIONS)


def constellation_view_cache_clear() -> None:
    """Lets go of every view :func:`constellation_view` kept."""
    _VIEWS_KEPT.clear()


def constellation_view_cache_info() -> ConstellationViewCacheInfo:
    """What the views :func:`constellation_view` kept hold, and how often they answered."""
    return _VIEWS_KEPT.info()


def constellation_view(
    constellation: Constellation, from_s: float, to_s: float, step_s: float
) -> ConstellationView:
    """The Constellation View's data for ``constellation`` from ``from_s`` to ``to_s``, sampled
    every ``step_s``.

    An answer that would hold more than :data:`MAX_POSITIONS` is a 422
    :class:`~wsim.contracts.errors.SemanticValidationError` that names how many positions were
    asked for and the least step a view asks by whose answer fits. The size of the answer is
    found by arithmetic before any instant is built, so a step too small to sample the span is
    refused at once. The document is a pure function of its arguments, so a view built once is
    answered again from :class:`ConstellationViewCache`, which keeps views together worth no more
    positions than :data:`MAX_CACHED_POSITIONS`.
    """
    instants = instant_count(from_s, to_s, step_s)
    positions = positions_of(constellation, instants)
    if positions > MAX_POSITIONS:
        least = least_step_that_fits(constellation, from_s, to_s)
        raise SemanticValidationError(
            f"the view would hold {positions} positions over {instants} instants for"
            f" {constellation.satellite_count} satellites, and an answer holds at most"
            f" {MAX_POSITIONS}: ask for a longer step"
            + (f", {least} seconds or more" if least is not None else "")
            + ", or for a shorter span",
            details={
                "reason": "answer_too_large",
                "positions": positions,
                "max_positions": MAX_POSITIONS,
                "satellites": constellation.satellite_count,
                "instants": instants,
                "least_step_s": least,
            },
        )
    key: Hashable = (constellation, from_s, to_s, step_s)
    kept = _VIEWS_KEPT.get(key)
    if kept is not None:
        return kept
    times_s = sampled_times(from_s, to_s, step_s)
    view = ConstellationView.model_construct(
        constellation_ref=constellation.ref,
        constellation=constellation,
        earth_radius_m=EARTH_RADIUS_M,
        from_s=from_s,
        to_s=to_s,
        step_s=step_s,
        times_s=times_s,
        earth_rotation_rad=tuple(earth_rotation_angle_rad(instant) for instant in times_s),
        satellites=_satellites(constellation, times_s),
        orbits=_orbit_lines(constellation, from_s),
        feeder_stations=tuple(
            _ground_place(
                station.station_id,
                station.name or station.station_id,
                station.latitude_deg,
                station.longitude_deg,
                assumed=False,
            )
            for station in constellation.feeder_stations
        ),
        park=_ground_place(
            "park",
            "园区",
            PARK_LATITUDE_DEG,
            PARK_LONGITUDE_DEG,
            assumed=True,
        ),
        beams=tuple(beam_pattern(shell) for shell in constellation.shells),
    )
    _VIEWS_KEPT.keep(key, view)
    return view


def constellation_view_payload(
    constellation: Constellation, from_s: float, to_s: float, step_s: float
) -> tuple[bytes, bytes]:
    """Return cached ``(json_bytes, gzip_bytes)`` for ``constellation_view`` without
    re-serializing on repeat requests."""
    view = constellation_view(constellation, from_s, to_s, step_s)
    key: Hashable = (constellation, from_s, to_s, step_s)
    encoded = _VIEWS_KEPT.get_encoded(key)
    if encoded is not None:
        return encoded
    json_bytes = view.model_dump_json().encode("utf-8")
    gz_bytes = gzip.compress(json_bytes, compresslevel=5)
    _VIEWS_KEPT.keep_encoded(key, json_bytes, gz_bytes)
    return json_bytes, gz_bytes
