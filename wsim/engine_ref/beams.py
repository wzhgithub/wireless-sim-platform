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
"""

from __future__ import annotations

import math
from dataclasses import dataclass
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
    "layout_of",
    "nearest_tabulated_orbit",
    "satellite_axes",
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


def _directions(uv: npt.ArrayLike) -> NDArrayF:
    """The unit vector of each ``(u, v)`` row in the frame ``(u, v, zenith)`` of the satellite."""
    points = np.asarray(uv, dtype=np.float64).reshape(-1, 2)
    squared = np.einsum("nd,nd->n", points, points)
    return np.concatenate((points, -np.sqrt(np.maximum(1.0 - squared, 0.0))[:, None]), axis=1)


def _direction(u: float, v: float) -> NDArrayF:
    """The unit vector of the direction ``(u, v)`` of the UV plane in the frame ``(u, v, zenith)``
    of the satellite."""
    return np.asarray((u, v, -math.sqrt(max(1.0 - u * u - v * v, 0.0))), dtype=np.float64)
