"""Pure mathematics of orbits: where a satellite is, and what a place on Earth sees of it.

Every function here is a pure function of its arguments and of the simulation time. Nothing in
the module reads a clock, draws from a generator of random numbers or keeps state, so a
satellite's place sampled at any instant is the same whenever and wherever it is sampled, and a
run that resumes finds every satellite where it was (ADR-0015).

Frames
------
* *Inertial frame*: Earth-centred, ``z`` along the Earth's axis. The right ascension of an
  orbital plane is counted in it from its ``x`` axis.
* *Earth-fixed frame*: ``z`` along the same axis and ``x`` through the Greenwich meridian. It
  turns with the Earth about ``z``, once in a sidereal day of 86,164.0905 s. At simulation time
  zero the two frames coincide, which fixes what the right ascension of a plane means: it is
  counted from the Greenwich meridian as it stands at the start of the simulation. The place of
  a satellite is given in this frame, in metres, and its velocity in it too.
* *The frame of a place*: metres from a place on the ground, ``x`` to the east, ``y`` to the
  north and ``z`` up. It is the frame of a ``Twin Venue``, and the one the engine reads a node's
  ``position_m`` in: its antennas take ``z`` as up and count an azimuth from ``x`` towards ``y``.

The Earth is a sphere of 6,371 km, as in TR 38.811. A satellite's `Orbit` is a circle of radius
``R_E + h`` about the centre of the Earth, in a plane of one inclination, travelled at the
constant speed of a circular orbit. Where a satellite is on its orbit at the start of the
simulation follows from the numbers of its `Orbital Shell` alone (:func:`initial_phase_deg`).

The `Carrier Doppler Shift` is signed: it is the shift of the carrier's frequency at the
receiver, positive while the range closes and negative while it opens.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt

from wsim.contracts.constellation import OrbitalShell
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS, NDArrayF

#: The radius of the Earth, which the model takes to be a sphere (TR 38.811), in metres.
EARTH_RADIUS_M = 6_371_000.0
#: The sidereal day: the time in which the Earth turns once on its axis, in seconds.
EARTH_SIDEREAL_DAY_S = 86_164.0905
#: The Earth's gravitational parameter ``G·M``, in m³/s².
EARTH_GRAVITATIONAL_PARAMETER_M3_S2 = 398_600_441_800_000.0
#: The angular velocity of the Earth's turning, in rad/s.
EARTH_ANGULAR_VELOCITY_RADPS = 2.0 * math.pi / EARTH_SIDEREAL_DAY_S
#: WGS-84 Earth equatorial radius (semi-major axis), flattening, and J2 zonal harmonic.
WGS84_SEMI_MAJOR_M = 6_378_137.0
WGS84_FLATTENING = 1.0 / 298.257223563
WGS84_ECCENTRICITY_SQ = WGS84_FLATTENING * (2.0 - WGS84_FLATTENING)
EARTH_J2 = 1.08262668e-3

#: An elevation at the mask is visible: this absorbs the rounding of a floating-point sum.
_AT_MASK_TOLERANCE_DEG = 1e-9


# ---------------------------------------------------------------------------
# The two circular quantities of an orbit
# ---------------------------------------------------------------------------


def orbital_speed_mps(altitude_m: npt.ArrayLike) -> Any:
    """The speed of a satellite on a circular orbit ``altitude_m`` above the ground."""
    radius = EARTH_RADIUS_M + np.asarray(altitude_m, dtype=np.float64)
    return np.sqrt(EARTH_GRAVITATIONAL_PARAMETER_M3_S2 / radius)


def orbital_period_s(altitude_m: npt.ArrayLike) -> Any:
    """The time a satellite on a circular orbit ``altitude_m`` above the ground takes to go
    round once."""
    radius = EARTH_RADIUS_M + np.asarray(altitude_m, dtype=np.float64)
    return 2.0 * math.pi * np.sqrt(radius**3 / EARTH_GRAVITATIONAL_PARAMETER_M3_S2)


def mean_motion_radps(altitude_m: float) -> float:
    """The rate at which a satellite on a circular orbit ``altitude_m`` above the ground travels
    round its orbit, in radians per second."""
    radius = EARTH_RADIUS_M + altitude_m
    return math.sqrt(EARTH_GRAVITATIONAL_PARAMETER_M3_S2 / radius**3)


# ---------------------------------------------------------------------------
# The place of a satellite
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SatelliteState:
    """A satellite's place and motion at one instant, in the frame fixed to the Earth: its
    position in metres and its velocity in metres per second."""

    position_m: NDArrayF
    velocity_mps: NDArrayF


def _rotate_about_z(vector: NDArrayF, angle_rad: float) -> NDArrayF:
    """``vector`` turned about ``z`` by ``angle_rad``, clockwise seen from ``+z``: the way a
    direction fixed in the sky turns in the frame fixed to the Earth, as the Earth turns eastwards
    under it."""
    cosine, sine = math.cos(angle_rad), math.sin(angle_rad)
    return np.array(
        [
            cosine * vector[0] + sine * vector[1],
            cosine * vector[1] - sine * vector[0],
            vector[2],
        ]
    )


def earth_rotation_angle_rad(sim_time_s: float) -> float:
    """The angle the Earth has turned through at ``sim_time_s``, in radians: zero at the start of
    the simulation."""
    return EARTH_ANGULAR_VELOCITY_RADPS * sim_time_s


def inertial_to_earth_fixed(vector_m: NDArrayF, sim_time_s: float) -> NDArrayF:
    """A vector of the inertial frame as the Earth-fixed frame reads it at ``sim_time_s``."""
    return _rotate_about_z(vector_m, earth_rotation_angle_rad(sim_time_s))


def earth_fixed_to_inertial(vector_m: NDArrayF, sim_time_s: float) -> NDArrayF:
    """A vector of the Earth-fixed frame as the inertial frame reads it at ``sim_time_s``."""
    return _rotate_about_z(vector_m, -earth_rotation_angle_rad(sim_time_s))


def circular_orbit_state(
    altitude_m: float,
    inclination_deg: float,
    raan_deg: float,
    phase_deg: float,
    sim_time_s: float,
) -> SatelliteState:
    """The state at ``sim_time_s`` of a satellite on a circular orbit.

    The orbit is ``altitude_m`` above the ground, in a plane inclined ``inclination_deg`` to the
    equator whose right ascension of its ascending node is ``raan_deg``, both counted in the
    inertial frame at the start of the simulation. The satellite is ``phase_deg`` along its orbit
    from the ascending node at the start, and travels on from there at the mean motion of the
    orbit.
    """
    radius_m = EARTH_RADIUS_M + altitude_m
    mean_motion = mean_motion_radps(altitude_m)
    argument_of_latitude = math.radians(phase_deg) + mean_motion * sim_time_s
    node, inclination = math.radians(raan_deg), math.radians(inclination_deg)
    cos_node, sin_node = math.cos(node), math.sin(node)
    cos_inclination, sin_inclination = math.cos(inclination), math.sin(inclination)
    cos_argument, sin_argument = (
        math.cos(argument_of_latitude),
        math.sin(argument_of_latitude),
    )
    # In the inertial frame the position is of length ``radius_m`` and the velocity, at right
    # angles to it, of length ``radius_m`` times the mean motion.
    position_inertial = radius_m * np.array(
        [
            cos_node * cos_argument - sin_node * sin_argument * cos_inclination,
            sin_node * cos_argument + cos_node * sin_argument * cos_inclination,
            sin_argument * sin_inclination,
        ]
    )
    velocity_inertial = (
        radius_m
        * mean_motion
        * np.array(
            [
                -cos_node * sin_argument - sin_node * cos_argument * cos_inclination,
                -sin_node * sin_argument + cos_node * cos_argument * cos_inclination,
                cos_argument * sin_inclination,
            ]
        )
    )
    angle = earth_rotation_angle_rad(sim_time_s)
    position = _rotate_about_z(position_inertial, angle)
    # The Earth-fixed frame turns with the Earth, so a point at rest in it moves in the inertial
    # frame; a satellite's Earth-fixed velocity is its inertial one less that of the ground
    # beneath it, which is the turning of the Earth carried by where the satellite is.
    velocity = _rotate_about_z(velocity_inertial, angle) - EARTH_ANGULAR_VELOCITY_RADPS * np.array(
        [-position[1], position[0], 0.0]
    )
    return SatelliteState(position_m=position, velocity_mps=velocity)


def plane_raan_deg(shell: OrbitalShell, plane_index: int) -> float:
    """The right ascension of plane ``plane_index`` of ``shell`` at the start of the simulation."""
    _check_index(plane_index, shell.plane_count, "plane_index")
    return shell.raan_offset_deg + 360.0 * plane_index / shell.plane_count


def initial_phase_deg(shell: OrbitalShell, plane_index: int, satellite_index: int) -> float:
    """Where along its orbit satellite ``satellite_index`` of plane ``plane_index`` of ``shell``
    is at the start of the simulation, in degrees from the ascending node.

    The satellites of one plane are a full turn apart in ``satellites_per_plane`` equal steps
    from ``phase_offset_deg``; and from each plane to the next the pattern is turned by
    ``phasing_factor_f`` steps of a full turn divided by the satellites of the whole shell — the
    Walker delta pattern. Nothing but the shell's own numbers enters.
    """
    _check_index(plane_index, shell.plane_count, "plane_index")
    _check_index(satellite_index, shell.satellites_per_plane, "satellite_index")
    step_deg = 360.0 / shell.satellites_per_plane
    pattern_step_deg = 360.0 / shell.satellite_count
    return (
        shell.phase_offset_deg
        + satellite_index * step_deg
        + plane_index * shell.phasing_factor_f * pattern_step_deg
    )


def j2_orbit_state(
    altitude_m: float,
    inclination_deg: float,
    raan_deg: float,
    phase_deg: float,
    sim_time_s: float,
) -> SatelliteState:
    """Circular orbit state with first-order J2 secular RAAN precession and nodal-rate drift.

    Opt-in higher-fidelity propagator (:math:`J_2 = 1.08262668 \\times 10^{-3}`) over the WGS-84
    equatorial radius. At ``sim_time_s = 0`` the position matches :func:`circular_orbit_state`.
    """
    radius_m = EARTH_RADIUS_M + altitude_m
    mean_motion = mean_motion_radps(altitude_m)
    inclination = math.radians(inclination_deg)
    cos_i, sin_i = math.cos(inclination), math.sin(inclination)
    re_over_r_sq = (WGS84_SEMI_MAJOR_M / radius_m) ** 2
    # Secular RAAN precession rate dOmega/dt and argument-of-latitude drift du/dt (Vallado).
    raan_rate_radps = -1.5 * EARTH_J2 * mean_motion * re_over_r_sq * cos_i
    u_rate_radps = mean_motion * (
        1.0
        + 0.75 * EARTH_J2 * re_over_r_sq * (4.0 * cos_i * cos_i - 1.0 + 3.0 * cos_i * cos_i - 1.0)
    )
    node = math.radians(raan_deg) + raan_rate_radps * sim_time_s
    argument_of_latitude = math.radians(phase_deg) + u_rate_radps * sim_time_s
    cos_node, sin_node = math.cos(node), math.sin(node)
    cos_arg, sin_arg = math.cos(argument_of_latitude), math.sin(argument_of_latitude)
    position_inertial = radius_m * np.array(
        [
            cos_node * cos_arg - sin_node * sin_arg * cos_i,
            sin_node * cos_arg + cos_node * sin_arg * cos_i,
            sin_arg * sin_i,
        ]
    )
    # Time derivative of position_inertial including both u_rate and raan_rate.
    vel_from_u = (
        radius_m
        * u_rate_radps
        * np.array(
            [
                -cos_node * sin_arg - sin_node * cos_arg * cos_i,
                -sin_node * sin_arg + cos_node * cos_arg * cos_i,
                cos_arg * sin_i,
            ]
        )
    )
    vel_from_node = (
        radius_m
        * raan_rate_radps
        * np.array(
            [
                -sin_node * cos_arg - cos_node * sin_arg * cos_i,
                cos_node * cos_arg - sin_node * sin_arg * cos_i,
                0.0,
            ]
        )
    )
    velocity_inertial = vel_from_u + vel_from_node
    angle = earth_rotation_angle_rad(sim_time_s)
    position = _rotate_about_z(position_inertial, angle)
    velocity = _rotate_about_z(velocity_inertial, angle) - EARTH_ANGULAR_VELOCITY_RADPS * np.array(
        [-position[1], position[0], 0.0]
    )
    return SatelliteState(position_m=position, velocity_mps=velocity)


def j2_satellite_state(
    shell: OrbitalShell, plane_index: int, satellite_index: int, sim_time_s: float
) -> SatelliteState:
    """J2-perturbed state at ``sim_time_s`` of one satellite of an ``OrbitalShell``."""
    return j2_orbit_state(
        shell.altitude_km * 1000.0,
        shell.inclination_deg,
        plane_raan_deg(shell, plane_index),
        initial_phase_deg(shell, plane_index, satellite_index),
        sim_time_s,
    )


def wgs84_ground_position_m(
    latitude_deg: float, longitude_deg: float, altitude_m: float = 0.0
) -> NDArrayF:
    """Geodetic ``(lat, lon, alt)`` converted to WGS-84 ECEF Cartesian coordinates in metres."""
    lat, lon = math.radians(latitude_deg), math.radians(longitude_deg)
    sin_lat, cos_lat = math.sin(lat), math.cos(lat)
    sin_lon, cos_lon = math.sin(lon), math.cos(lon)
    prime_vertical = WGS84_SEMI_MAJOR_M / math.sqrt(1.0 - WGS84_ECCENTRICITY_SQ * sin_lat * sin_lat)
    return np.asarray(
        [
            (prime_vertical + altitude_m) * cos_lat * cos_lon,
            (prime_vertical + altitude_m) * cos_lat * sin_lon,
            (prime_vertical * (1.0 - WGS84_ECCENTRICITY_SQ) + altitude_m) * sin_lat,
        ],
        dtype=np.float64,
    )


def satellite_state(
    shell: OrbitalShell, plane_index: int, satellite_index: int, sim_time_s: float
) -> SatelliteState:
    """The state at ``sim_time_s`` of one satellite of an `Orbital Shell`, named by its plane and
    its place in that plane, both counted from zero."""
    return circular_orbit_state(
        shell.altitude_km * 1000.0,
        shell.inclination_deg,
        plane_raan_deg(shell, plane_index),
        initial_phase_deg(shell, plane_index, satellite_index),
        sim_time_s,
    )


def _check_index(index: int, count: int, name: str) -> None:
    if not 0 <= index < count:
        raise IndexError(f"{name} is {index}, and counts from 0 to {count - 1}")


# ---------------------------------------------------------------------------
# A place on Earth, and the frame of a place
# ---------------------------------------------------------------------------


def ground_position_m(
    latitude_deg: float, longitude_deg: float, altitude_m: float = 0.0
) -> NDArrayF:
    """Where a place at ``latitude_deg`` north and ``longitude_deg`` east stands, in the frame
    fixed to the Earth and in metres, ``altitude_m`` above the ground."""
    latitude, longitude = math.radians(latitude_deg), math.radians(longitude_deg)
    radius = EARTH_RADIUS_M + altitude_m
    return radius * np.asarray(
        [
            math.cos(latitude) * math.cos(longitude),
            math.cos(latitude) * math.sin(longitude),
            math.sin(latitude),
        ],
        dtype=np.float64,
    )


def local_axes(latitude_deg: float, longitude_deg: float) -> tuple[NDArrayF, NDArrayF, NDArrayF]:
    """The unit vectors east, north and up at a place, in the frame fixed to the Earth.

    Up leaves the surface of the Earth at the place; east is the direction in which longitude
    grows, and north the direction in which latitude grows. At a pole, where every direction is
    south or north, the north vector vanishes and an azimuth means nothing.
    """
    latitude, longitude = math.radians(latitude_deg), math.radians(longitude_deg)
    cos_latitude, sin_latitude = math.cos(latitude), math.sin(latitude)
    cos_longitude, sin_longitude = math.cos(longitude), math.sin(longitude)
    east = np.array([-sin_longitude, cos_longitude, 0.0])
    north = np.array([-sin_latitude * cos_longitude, -sin_latitude * sin_longitude, cos_latitude])
    up = np.array([cos_latitude * cos_longitude, cos_latitude * sin_longitude, sin_latitude])
    return east, north, up


def to_local_frame(
    position_m: npt.ArrayLike, latitude_deg: float, longitude_deg: float
) -> NDArrayF:
    """A position of the frame fixed to the Earth, in metres, as the place at ``latitude_deg``
    and ``longitude_deg`` reads it: metres from the place, ``x`` to the east, ``y`` to the north
    and ``z`` up — the ``position_m`` the engine gives a node."""
    east, north, up = local_axes(latitude_deg, longitude_deg)
    offset = np.asarray(position_m, dtype=np.float64) - ground_position_m(
        latitude_deg, longitude_deg
    )
    return np.array([offset @ east, offset @ north, offset @ up])


# ---------------------------------------------------------------------------
# What a place sees of a satellite
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LinkGeometry:
    """What a place on the ground and a satellite are to each other at one instant."""

    position_m: NDArrayF
    """The satellite in the frame of the place: metres east, north and up."""
    elevation_deg: float
    """The angle the satellite stands above the horizon of the place; negative when it is below."""
    azimuth_deg: float
    """The direction of the satellite from the place, in degrees clockwise from north, in
    ``[0, 360)``.

    The engine points an antenna by another convention: an azimuth counted from ``+x`` towards
    ``+y`` (:func:`wsim.engine_ref.physics.boresight_vector`). In the frame of a place, where ``x``
    is east and ``y`` is north, that angle is ``(90 − azimuth_deg) mod 360``: a satellite to the
    east is at 90° here and at 0° for the engine, and one to the north at 0° here and at 90° for
    the engine.
    """
    slant_range_m: float
    """The length of the line of sight from the place to the satellite."""
    range_rate_mps: float
    """The rate at which the slant range changes: negative while it closes, positive while it
    opens."""
    one_way_delay_s: float
    """The time a signal takes from the place to the satellite or back: the range over the speed
    of light."""


def elevation_deg(position_m: npt.ArrayLike, latitude_deg: float, longitude_deg: float) -> float:
    """The elevation of a satellite at ``position_m`` — in the frame fixed to the Earth, in
    metres — as the place at ``latitude_deg`` and ``longitude_deg`` sees it."""
    return link_geometry(
        SatelliteState(np.asarray(position_m, dtype=np.float64), np.zeros(3)),
        latitude_deg,
        longitude_deg,
    ).elevation_deg


def slant_range_m(position_m: npt.ArrayLike, latitude_deg: float, longitude_deg: float) -> float:
    """The length of the line of sight from a place on the ground to a satellite at
    ``position_m``."""
    return link_geometry(
        SatelliteState(np.asarray(position_m, dtype=np.float64), np.zeros(3)),
        latitude_deg,
        longitude_deg,
    ).slant_range_m


def link_geometry(
    state: SatelliteState,
    latitude_deg: float,
    longitude_deg: float,
    *,
    terminal_velocity_mps: npt.ArrayLike | None = None,
) -> LinkGeometry:
    """What the place at ``latitude_deg`` and ``longitude_deg`` sees of a satellite in ``state``.

    The place stands still on the ground unless ``terminal_velocity_mps`` gives the velocity of a
    terminal there, in the frame fixed to the Earth; the rate at which the range changes is then
    the rate at which the two move apart or together.
    """
    offset = state.position_m - ground_position_m(latitude_deg, longitude_deg)
    slant_range = float(np.linalg.norm(offset))
    if terminal_velocity_mps is None:
        closing = state.velocity_mps
    else:
        closing = state.velocity_mps - np.asarray(terminal_velocity_mps, dtype=np.float64)
    range_rate = float(offset @ closing) / slant_range
    east, north, up = local_axes(latitude_deg, longitude_deg)
    return LinkGeometry(
        position_m=np.array([offset @ east, offset @ north, offset @ up]),
        elevation_deg=math.degrees(math.asin(float(np.clip(offset @ up / slant_range, -1.0, 1.0)))),
        azimuth_deg=math.degrees(math.atan2(float(offset @ east), float(offset @ north))) % 360.0,
        slant_range_m=slant_range,
        range_rate_mps=range_rate,
        one_way_delay_s=one_way_delay_s(slant_range),
    )


def slant_range_m_at_elevation(altitude_m: float, elevation_deg: float) -> float:
    """The length of the line of sight from a place on the ground to a satellite ``altitude_m``
    above the ground that the place sees at ``elevation_deg``.

    It is the closed form of the triangle of the place, the centre of the Earth and the
    satellite: ``sqrt((R_E + h)² − (R_E·cos ε)²) − R_E·sin ε``.
    """
    radius = EARTH_RADIUS_M + altitude_m
    elevation = math.radians(elevation_deg)
    return math.sqrt(
        radius**2 - (EARTH_RADIUS_M * math.cos(elevation)) ** 2
    ) - EARTH_RADIUS_M * math.sin(elevation)


def line_of_sight_is_clear(from_m: npt.ArrayLike, to_m: npt.ArrayLike) -> bool:
    """Whether the Earth stands between two points: it does not when the straight line from one
    to the other stays clear of the sphere of 6,371 km, which it does wherever it does not pass
    through the Earth's interior."""
    start = np.asarray(from_m, dtype=np.float64)
    end = np.asarray(to_m, dtype=np.float64)
    segment = end - start
    turn = float(np.clip(-(start @ segment) / float(segment @ segment), 0.0, 1.0))
    closest = float(np.linalg.norm(start + turn * segment))
    # A point on the ground is on the sphere; the line from it leaves the sphere at once unless
    # it cuts back in.
    return closest >= EARTH_RADIUS_M * (1.0 - 1e-9)


def is_visible(
    state: SatelliteState,
    latitude_deg: float,
    longitude_deg: float,
    *,
    min_elevation_deg: float,
) -> bool:
    """Whether the place at ``latitude_deg`` and ``longitude_deg`` sees a satellite in ``state``:
    it stands at least ``min_elevation_deg`` above the place's horizon, and the Earth is not
    between the two."""
    geometry = link_geometry(state, latitude_deg, longitude_deg)
    above_the_mask = geometry.elevation_deg >= min_elevation_deg - _AT_MASK_TOLERANCE_DEG
    return above_the_mask and line_of_sight_is_clear(
        ground_position_m(latitude_deg, longitude_deg), state.position_m
    )


# ---------------------------------------------------------------------------
# Delay and Doppler of a link
# ---------------------------------------------------------------------------


def one_way_delay_s(slant_range_m: npt.ArrayLike) -> Any:
    """The time a signal takes to cross ``slant_range_m``: the range over the speed of light."""
    return np.asarray(slant_range_m, dtype=np.float64) / SPEED_OF_LIGHT_MPS


def transparent_payload_round_trip_s(
    service_slant_range_m: float, feeder_slant_range_m: float
) -> float:
    """The round trip of a `Transparent Payload`: its `Service Link` and its `Feeder Link` are one
    radio path from the terminal to the station on the ground, and the answer comes back the same
    way, so the round trip is that path twice."""
    return 2.0 * float(
        one_way_delay_s(service_slant_range_m) + one_way_delay_s(feeder_slant_range_m)
    )


def carrier_doppler_shift_hz(range_rate_mps: npt.ArrayLike, carrier_hz: npt.ArrayLike) -> Any:
    """The `Carrier Doppler Shift` of a link whose range changes at ``range_rate_mps``, for a
    carrier at ``carrier_hz``: the shift of the carrier's frequency at the receiver, positive
    while the range closes and negative while it opens."""
    return (
        -np.asarray(range_rate_mps, dtype=np.float64)
        * np.asarray(carrier_hz, dtype=np.float64)
        / SPEED_OF_LIGHT_MPS
    )
