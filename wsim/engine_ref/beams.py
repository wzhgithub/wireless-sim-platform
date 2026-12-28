"""The beams of a satellite: where each one lies, and which of them holds a place on the ground.

A ``Satellite Node`` has several ``Beam`` s — 19 by default — laid out as TR 38.821 lays them out
for its evaluation (Tables 6.1.1.1-4 and 6.1.1.1-6): a central beam, then whole tiers of beams
about it on a hexagonal lattice, each beam pointed by its boresight on the satellite's UV plane.
The layout itself is :func:`wsim.engine_ref.ntn_channel.beam_boresights`; this module places the
satellite's UV plane in the world and finds the beam a place on the ground stands in.

The beams move with the satellite — the owner's choice over beams held on the ground (Q51,
ADR-0015 "Beams") — so the beam a terminal is in follows from where the satellite and the terminal
both are at the instant, and from nothing else. That is what lets a terminal's passage from beam
to beam be computed, not decided.

Every function is a pure function of its arguments. Nothing reads a clock, keeps state or draws a
random number.

Frames. The Earth is the sphere of 6,371 km of :mod:`wsim.engine_ref.orbits`, positions are in
metres in the frame fixed to the Earth. A satellite's UV plane is perpendicular to the line from
the satellite to the centre of the Earth: ``v`` points along the satellite's track — its motion
relative to the ground, which is what the engine gives as a satellite's velocity, and which the
Earth's turning tilts a few degrees from its orbital tangent — and ``u`` across it, to the east
of a satellite that travels north, so that ``u × v = zenith``. A direction from the satellite is
``(u, v)`` on that plane, the direction cosines of the direction about the nadir; the nadir is
the origin, and a beam pointed at ``(u_b, v_b)`` is sent along
``u_b·ê_u + v_b·ê_v − sqrt(1 − u_b² − v_b²)·ê_zenith``. The angle of a direction off the nadir is
``asin(sqrt(u² + v²))``.

The cell of a beam is its Voronoi cell in the lattice of beams: a hexagon about the boresight
whose corners stand at ``sin(HPBW/2)`` from it, on the half-power contour. A place is in the beam
whose boresight is nearest to it, when that boresight is within ``sin(HPBW/2)``; a place farther
from every boresight than that is in no beam of the satellite. (The circumcircle of a cell is a
little wider than the hexagon, by a seventh of its radius at the corners; the difference is taken
only at the rim of the outermost beams.)

Steering is opt-in. A beam lies where the layout lays it until a caller asks otherwise:
:func:`steer_uv_toward` finds the place on the UV plane a beam points at to reach a target,
:func:`steered_layout` moves a whole layout of beams to that place, and
:func:`ground_tracking_gain_db` gives the gain of a dish on the ground that follows a satellite.
None of the three changes what the functions above give, and the engine steers no beam unless a
target is set for its satellite (:meth:`wsim.engine_ref.ntn_link.NtnLinks.set_beam_target`).
"""

from __future__ import annotations

import math
import numbers
from dataclasses import dataclass, replace
from typing import Any

import numpy as np
import numpy.typing as npt

from wsim.contracts.constellation import (
    DEFAULT_BEAM_COUNT,
    AntennaOrbit,
    AntennaParameterSet,
    Constellation,
    FrequencyBand,
)
from wsim.engine_ref.ntn_channel import (
    CALIBRATION_ORBIT_ALTITUDES_KM,
    SatelliteParameterSet,
    beam_boresights,
    beam_gain_db,
    payload_parameters,
)
from wsim.engine_ref.orbits import SatelliteState
from wsim.engine_ref.physics import NDArrayF

__all__ = [
    "BeamLayout",
    "BeamPosition",
    "beam_layout",
    "ground_tracking_gain_db",
    "layout_of",
    "nearest_tabulated_orbit",
    "satellite_axes",
    "steer_uv_toward",
    "steered_layout",
    "uv_coordinates",
]


@dataclass(frozen=True)
class BeamPosition:
    """Where a place on the ground stands among the beams of one satellite at one instant.

    ``index`` is the beam the place is in, the central beam being 0 and the tiers following; it is
    ``None`` when the place is in no beam of the satellite. ``off_axis_deg`` is the angle between
    the direction to the place and the axis of its beam, and ``gain_db`` the gain of the beam
    towards the place on the downlink, by the pattern of TR 38.811 clause 6.4.1.
    """

    index: int | None
    off_axis_deg: float = 0.0
    gain_db: float = 0.0

    def rx_gain_db(self, layout: BeamLayout) -> float:
        """The gain of the beam towards the place on the uplink: the same pattern about the
        greatest gain the satellite receives with."""
        return self.gain_db - layout.tx_max_gain_db + layout.rx_max_gain_db


@dataclass(frozen=True)
class BeamLayout:
    """The beams of the satellites of one ``Orbital Shell`` in one band: their boresights on the
    UV plane, the central beam first, and the antenna they are made with.

    The layout is read twice, alike: by the geometry, for the beam a terminal stands in — which
    says where a grant goes and whether the terminal is served — and by the channel of TR 38.811
    (:mod:`wsim.engine_ref.ntn_link`), for the loss and the gain with which a packet is judged.
    """

    boresights: NDArrayF
    """``(count, 2)``: the ``(u, v)`` boresight of each beam, the central beam first."""
    half_power_beamwidth_deg: float
    tx_max_gain_db: float
    """The greatest gain of a beam on the downlink, in dBi (TR 38.821, per beam)."""
    rx_max_gain_db: float
    """The greatest gain of a beam on the uplink, in dBi."""
    cell_radius: float
    """The distance, on the UV plane, from a boresight to the corners of its cell:
    ``sin(HPBW/2)``."""
    parameter_set: SatelliteParameterSet
    """The set of satellite parameters of TR 38.821 the antenna is (Tables 6.1.1.1-1 and -2)."""
    orbit: str
    """The orbit of TR 38.821 the set is read at, one of its three tabulated altitudes."""
    g_over_t_db_per_k: float
    """The satellite's figure of merit on the uplink, the gain over the noise temperature in
    dB/K, per beam (TR 38.821)."""

    @property
    def count(self) -> int:
        """How many beams the layout holds."""
        return int(self.boresights.shape[0])

    @property
    def directions(self) -> NDArrayF:
        """The unit vector of each beam's axis in the frame ``(u, v, zenith)`` of the satellite:
        ``(u, v, −sqrt(1 − u² − v²))``, a ``(count, 3)`` array."""
        return _directions(self.boresights)

    def beam_at(self, u: float, v: float) -> BeamPosition | None:
        """The beam the direction ``(u, v)`` of the UV plane stands in, or ``None`` when it stands
        in none: the beam whose boresight is nearest, when that is within a cell's radius."""
        nearest, best = -1, math.inf
        for index, (u_b, v_b) in enumerate(self.boresights):
            distance = (u - u_b) ** 2 + (v - v_b) ** 2
            if distance < best:
                nearest, best = index, distance
        if best > self.cell_radius**2 * (1.0 + 1e-12):
            return None
        cosine = float(_direction(u, v) @ _direction(*self.boresights[nearest]))
        off_axis_deg = math.degrees(math.acos(max(-1.0, min(1.0, cosine))))
        return BeamPosition(nearest, off_axis_deg, self.gain_towards(off_axis_deg))

    def gain_towards(self, off_axis_deg: float) -> float:
        """The gain of a beam towards a direction ``off_axis_deg`` from its axis on the downlink,
        by the one pattern of :func:`wsim.engine_ref.ntn_channel.beam_gain_db`, as
        :meth:`beams_at` finds it for many directions at once."""
        return float(
            beam_gain_db(
                off_axis_deg,
                max_gain_db=self.tx_max_gain_db,
                half_power_beamwidth_deg=self.half_power_beamwidth_deg,
            )
        )

    def beams_at(self, uv: npt.ArrayLike) -> tuple[npt.NDArray[np.int64], NDArrayF, NDArrayF]:
        """For many directions of the UV plane at once, as rows of ``uv``: ``(index, off-axis angle
        in degrees, gain in dB on the downlink)``, each an array of one entry per row. The index is
        ``-1`` for a direction in no beam, whose angle and gain are 0."""
        points = np.asarray(uv, dtype=np.float64).reshape(-1, 2)
        offsets = points[:, None, :] - self.boresights[None, :, :]
        distances = np.einsum("nbd,nbd->nb", offsets, offsets)
        nearest = np.argmin(distances, axis=1)
        within = distances[np.arange(points.shape[0]), nearest] <= self.cell_radius**2 * (
            1.0 + 1e-12
        )
        index = np.where(within, nearest, -1).astype(np.int64)
        cosine = np.clip(
            np.einsum("nd,bd->nb", _directions(points), self.directions)[
                np.arange(points.shape[0]), nearest
            ],
            -1.0,
            1.0,
        )
        off_axis_deg = np.where(within, np.degrees(np.arccos(cosine)), 0.0)
        gains = np.asarray(
            beam_gain_db(
                off_axis_deg,
                max_gain_db=self.tx_max_gain_db,
                half_power_beamwidth_deg=self.half_power_beamwidth_deg,
            ),
            dtype=np.float64,
        )
        return index, off_axis_deg, np.where(within, gains, 0.0)


def nearest_tabulated_orbit(altitude_km: float) -> AntennaOrbit:
    """The orbit of TR 38.821 whose altitude is nearest to ``altitude_km``: one of the three it
    tabulates satellite parameters for."""
    return min(
        CALIBRATION_ORBIT_ALTITUDES_KM,
        key=lambda name: abs(CALIBRATION_ORBIT_ALTITUDES_KM[name] - altitude_km),
    )


def beam_layout(
    altitude_km: float,
    *,
    parameter_set: AntennaParameterSet | SatelliteParameterSet,
    band: FrequencyBand,
    beam_count: int = DEFAULT_BEAM_COUNT,
    orbit: AntennaOrbit | None = None,
) -> BeamLayout:
    """The beams of a satellite at ``altitude_km`` whose antenna is the set ``parameter_set`` of
    TR 38.821, read at the orbit ``orbit`` — or at the tabulated orbit nearest the altitude when
    none is named — serving in ``band``.

    The boresights are those of :func:`wsim.engine_ref.ntn_channel.beam_boresights` at that orbit:
    the central beam at the nadir for a low orbit, and at the elevation of 45° for the
    geostationary orbit. The width of a beam and its greatest gains are those of the set.
    """
    parameter_set = SatelliteParameterSet(parameter_set)
    named = nearest_tabulated_orbit(altitude_km) if orbit is None else orbit
    tabulated_km = CALIBRATION_ORBIT_ALTITUDES_KM[named]
    payload = payload_parameters(parameter_set, named, band)
    boresights = np.asarray(
        beam_boresights(
            tabulated_km, parameter_set=parameter_set, band=band, beam_count=beam_count
        ),
        dtype=np.float64,
    )
    return BeamLayout(
        boresights=boresights,
        half_power_beamwidth_deg=payload.hpbw_deg,
        tx_max_gain_db=payload.tx_max_gain_db,
        rx_max_gain_db=payload.rx_max_gain_db,
        cell_radius=math.sin(math.radians(payload.hpbw_deg / 2.0)),
        parameter_set=parameter_set,
        orbit=named,
        g_over_t_db_per_k=payload.g_over_t_db_per_k,
    )


def layout_of(
    constellation: Constellation, altitude_km: float, *, band: FrequencyBand
) -> BeamLayout:
    """The beams the satellites at ``altitude_km`` of ``constellation`` have in ``band``, as the
    constellation says: its count of beams and the set and orbit of its antenna."""
    return beam_layout(
        altitude_km,
        parameter_set=constellation.antenna_parameter_set,
        band=band,
        beam_count=constellation.beam_count,
        orbit=constellation.antenna_orbit,
    )


def satellite_axes(
    state_or_position_m: SatelliteState | npt.ArrayLike, velocity_mps: npt.ArrayLike | None = None
) -> tuple[NDArrayF, NDArrayF, NDArrayF]:
    """The axes ``(u, v, zenith)`` of a satellite's UV plane in the frame fixed to the Earth, from
    the satellite's ``SatelliteState`` or from its position and velocity.

    ``zenith`` points from the centre of the Earth through the satellite; ``v`` along the
    satellite's motion relative to the ground, perpendicular to the zenith; ``u`` completes a
    right-handed triad, so a direction ``(u, v)`` on the plane is
    ``u·ê_u + v·ê_v − sqrt(1 − u² − v²)·ê_zenith``.
    """
    if isinstance(state_or_position_m, SatelliteState):
        position = np.asarray(state_or_position_m.position_m, dtype=np.float64)
        velocity = np.asarray(state_or_position_m.velocity_mps, dtype=np.float64)
    else:
        if velocity_mps is None:
            raise TypeError("give a SatelliteState, or a position and a velocity")
        position = np.asarray(state_or_position_m, dtype=np.float64)
        velocity = np.asarray(velocity_mps, dtype=np.float64)
    zenith = position / np.linalg.norm(position)
    along = velocity - float(velocity @ zenith) * zenith
    norm = float(np.linalg.norm(along))
    if norm <= 0.0:
        raise ValueError("a satellite's UV plane needs a satellite in motion")
    v_axis = along / norm
    return np.cross(v_axis, zenith), v_axis, zenith


def uv_coordinates(
    satellite_position_m: npt.ArrayLike,
    axes: tuple[npt.ArrayLike, npt.ArrayLike, npt.ArrayLike],
    places_m: npt.ArrayLike,
) -> Any:
    """Where one place, or many, on the ground stand on the UV plane of a satellite.

    ``axes`` is what :func:`satellite_axes` gives for the satellite at ``satellite_position_m``;
    ``places_m`` is one position in the frame fixed to the Earth, giving ``(u, v)``, or an array of
    them, giving one ``(u, v)`` row each.
    """
    satellite = np.asarray(satellite_position_m, dtype=np.float64)
    places = np.asarray(places_m, dtype=np.float64)
    single = places.ndim == 1
    directions = np.atleast_2d(places) - satellite
    directions /= np.linalg.norm(directions, axis=-1, keepdims=True)
    u_axis, v_axis, _ = (np.asarray(axis, dtype=np.float64) for axis in axes)
    uv = np.stack((directions @ u_axis, directions @ v_axis), axis=-1)
    return uv[0] if single else uv


# ---------------------------------------------------------------------------
# A beam steered towards a target, and a dish on the ground that follows a satellite
# ---------------------------------------------------------------------------

#: How far inside the rim of the UV plane a beam of a steered layout stands, ``u² + v²`` lying
#: below 1 by at least this. At the rim a direction has no component towards the Earth left, and is
#: no direction a beam can be sent along.
_INSIDE_THE_RIM = 1e-12


def steer_uv_toward(
    state: SatelliteState,
    target_position_m: npt.ArrayLike,
    *,
    max_off_nadir_deg: float = 60.0,
) -> tuple[float, float]:
    """The ``(u, v)`` of the UV plane of the satellite in ``state`` that a beam points at to reach
    ``target_position_m``, a position in metres in the frame fixed to the Earth.

    The target must be a finite place apart from the satellite's own and on the Earth's side of it —
    towards the nadir from the satellite, not at or above the plane of its horizon. Anything else is
    refused with ``ValueError``, as is a greatest angle that is not a finite number from 0 to below
    90 degrees.

    A beam is tilted no further than ``max_off_nadir_deg`` from the nadir. A target farther off is
    approached only to that angle, along its own azimuth, so ``sqrt(u² + v²)`` never exceeds the
    sine of it; within the angle the result is the target's own place on the UV plane, as
    :func:`uv_coordinates` gives it.
    """
    max_sin = math.sin(math.radians(_greatest_off_nadir_deg(max_off_nadir_deg)))
    target = _finite_vector(target_position_m, "target_position_m")
    position = np.asarray(state.position_m, dtype=np.float64)
    distance = float(np.linalg.norm(position))
    if not math.isfinite(distance) or distance <= 0.0:
        raise ValueError("the satellite must stand away from the centre of the Earth")
    zenith = position / distance
    offset = target - position
    slant_range = float(np.linalg.norm(offset))
    if slant_range <= 0.0:
        raise ValueError("target_position_m must stand apart from the satellite")
    direction = offset / slant_range
    if float(direction @ (-zenith)) <= 0.0:
        raise ValueError(
            "target_position_m must stand towards the nadir from the satellite, not at or above"
            " the plane of its horizon"
        )
    u, v = (float(value) for value in uv_coordinates(position, satellite_axes(state), target))
    norm = math.hypot(u, v)
    if norm > max_sin:
        scale = max_sin / norm
        u, v = u * scale, v * scale
    return (float(u), float(v))


def steered_layout(layout: BeamLayout, center_uv: tuple[float, float]) -> BeamLayout:
    """A new ``BeamLayout`` with its central beam pointed at ``center_uv`` of the UV plane and its
    other beams where the layout holds them about its central beam.

    ``center_uv`` must be a finite place inside the unit disc, ``sqrt(u² + v²) < 1``; anything else
    is refused with ``ValueError``. The central beam stands wherever inside the disc it is asked to.
    Another beam is kept only while it stands strictly inside the disc: one that the move would
    carry to the rim or beyond is left out. The layout given is not changed.
    """
    center = _inside_the_disc(center_uv)
    return replace(layout, boresights=_boresights_about(layout.boresights, center))


def ground_tracking_gain_db(
    ground_position_m: npt.ArrayLike,
    satellite_position_m: npt.ArrayLike,
    *,
    max_gain_db: float,
    half_power_beamwidth_deg: float,
    pointing_error_deg: float = 0.0,
    min_elevation_deg: float = 0.0,
) -> float:
    """The gain in dBi of the dish of a station on the ground that follows a satellite, the station
    at ``ground_position_m`` and the satellite at ``satellite_position_m``, both in metres in the
    frame fixed to the Earth.

    The dish gives its greatest gain ``max_gain_db`` towards the satellite, and less by the pattern
    of a beam ``half_power_beamwidth_deg`` wide (:func:`wsim.engine_ref.ntn_channel.beam_gain_db`)
    where its pointing is out by ``pointing_error_deg``. The elevation of the satellite as the
    station sees it is read exactly, and a satellite below ``min_elevation_deg`` — the station's
    horizon by default — is not followed: the gain is then ``-inf``.

    What cannot be read is refused with ``ValueError``: a place that is not a finite vector of
    three components, the satellite standing at the station or the station at the centre of the
    Earth, a beamwidth that is not positive and below 180 degrees, a negative pointing error, and a
    gain, an error or an elevation that is not finite.
    """
    gain = _finite_number(max_gain_db, "max_gain_db")
    beamwidth = _finite_number(half_power_beamwidth_deg, "half_power_beamwidth_deg")
    if beamwidth <= 0.0 or beamwidth >= 180.0:
        raise ValueError(f"half_power_beamwidth_deg must be above 0 and below 180, not {beamwidth}")
    error = _finite_number(pointing_error_deg, "pointing_error_deg")
    if error < 0.0:
        raise ValueError(f"pointing_error_deg must not be negative, not {error}")
    least_elevation = _finite_number(min_elevation_deg, "min_elevation_deg")
    ground = _finite_vector(ground_position_m, "ground_position_m")
    satellite = _finite_vector(satellite_position_m, "satellite_position_m")
    distance = float(np.linalg.norm(ground))
    if distance <= 0.0:
        raise ValueError("ground_position_m must stand away from the centre of the Earth")
    offset = satellite - ground
    slant_range = float(np.linalg.norm(offset))
    if slant_range <= 0.0:
        raise ValueError("satellite_position_m must stand apart from ground_position_m")
    elevation_deg = math.degrees(
        math.asin(float(np.clip(float(offset @ (ground / distance)) / slant_range, -1.0, 1.0)))
    )
    if elevation_deg < least_elevation:
        return float("-inf")
    return float(beam_gain_db(error, max_gain_db=gain, half_power_beamwidth_deg=beamwidth))


def _directions(uv: npt.ArrayLike) -> NDArrayF:
    """The unit vector of each ``(u, v)`` row in the frame ``(u, v, zenith)`` of the satellite."""
    points = np.asarray(uv, dtype=np.float64).reshape(-1, 2)
    squared = np.einsum("nd,nd->n", points, points)
    return np.concatenate((points, -np.sqrt(np.maximum(1.0 - squared, 0.0))[:, None]), axis=1)


def _direction(u: float, v: float) -> NDArrayF:
    """The unit vector of the direction ``(u, v)`` of the UV plane in the frame ``(u, v, zenith)``
    of the satellite."""
    return np.asarray((u, v, -math.sqrt(max(1.0 - u * u - v * v, 0.0))), dtype=np.float64)


def _finite_number(value: Any, name: str) -> float:
    """``value`` as a finite number; ``ValueError`` when it is not one — a ``bool``, a text, or a
    number that is not finite."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"{name} must be a number, not {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, not {number}")
    return number


def _greatest_off_nadir_deg(max_off_nadir_deg: float) -> float:
    """``max_off_nadir_deg`` as a finite angle from 0 to below 90 degrees, the furthest a beam may
    be tilted from the nadir; ``ValueError`` otherwise."""
    limit = _finite_number(max_off_nadir_deg, "max_off_nadir_deg")
    if limit < 0.0 or limit >= 90.0:
        raise ValueError(f"max_off_nadir_deg must lie from 0 to below 90 degrees, not {limit}")
    return limit


def _finite_vector(value: npt.ArrayLike, name: str) -> NDArrayF:
    """``value`` as a vector of three finite components; ``ValueError`` when it is not one."""
    try:
        vector = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as unreadable:
        raise ValueError(f"{name} must be a vector of three components") from unreadable
    if vector.shape != (3,):
        raise ValueError(
            f"{name} must be a vector of three components, not of shape {vector.shape}"
        )
    if not bool(np.all(np.isfinite(vector))):
        raise ValueError(f"{name} must be finite, not {vector.tolist()}")
    return vector


def _inside_the_disc(center_uv: tuple[float, float]) -> NDArrayF:
    """``center_uv`` as a finite point strictly inside the unit disc of the UV plane."""
    try:
        first, second = center_uv
    except (TypeError, ValueError) as unreadable:
        raise ValueError("center_uv must be a pair of numbers") from unreadable
    center = np.asarray(
        (_finite_number(first, "center_uv"), _finite_number(second, "center_uv")),
        dtype=np.float64,
    )
    radius = math.hypot(float(center[0]), float(center[1]))
    if radius >= 1.0:
        raise ValueError(
            f"center_uv must lie inside the unit disc, not at {radius} from its centre"
        )
    return center


def _boresights_about(boresights: npt.ArrayLike, center: NDArrayF) -> NDArrayF:
    """``boresights`` — ``(count, 2)`` rows on the UV plane, the central beam first — moved so that
    the central beam stands at ``center``, the other beams keeping their places about it. A beam
    other than the central one is left out when it does not stand strictly inside the unit disc."""
    rows = np.asarray(boresights, dtype=np.float64)
    if rows.ndim != 2 or rows.shape[1] != 2 or rows.shape[0] < 1:
        raise ValueError("a layout of beams is (count, 2) rows of (u, v), the central beam first")
    moved = rows - rows[0] + center
    inside = np.einsum("nd,nd->n", moved, moved) < 1.0 - _INSIDE_THE_RIM
    inside[0] = True  # the central beam stands wherever inside the disc it was asked to
    return np.asarray(moved[inside], dtype=np.float64)
