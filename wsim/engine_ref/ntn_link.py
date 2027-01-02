"""The channel of TR 38.811 in the engine: what a link between a satellite and the ground costs.

:mod:`wsim.engine_ref.ntn_channel` holds the mathematics as pure functions and judges nothing. This
module reads it for one run: for a ``Satellite Node`` and a node on the ground at one instant it
gives the loss of the link, the gain of the satellite's antenna towards the ground node, whether
the satellite serves the ground node, and — for a ``Transparent Payload`` — the wanted channel of
the whole radio path, judged once at the ground (ADR-0015, "Two payloads, the transparent one
first" and "Delay and Doppler"; N3b).

Where each figure comes from:

* The loss is that of TR 38.811 clause 6.6: the free space loss at the slant range, the clutter
  loss when the link is out of line of sight, one value of the shadow fading, the attenuation of
  the gases, and the rain and the scintillations where the scenario's ``prop.ntn_38_811.v1``
  switches them on. The state of line of sight follows the probability of Table 6.6.1-1 at the
  elevation of the instant: one uniform draw per link decides it, so a link turns to line of
  sight as its satellite rises and keeps it while it stays up. The shadow fading is one unit-normal
  draw per link, scaled by the deviation the report gives for the elevation of the instant and the
  state of the link. Both are drawn from a ``DeterministicRng`` of the run, keyed by the link, so
  the same run draws the same values in whatever order the links are asked for.
* The band is the one the constellation names for the link: the service band on a ``Service Link``
  and the feeder band on a ``Feeder Link``. The satellite antenna is the one the constellation
  names — its set of TR 38.821, read at its orbit or at the tabulated orbit nearest the satellite's
  altitude, and its count of beams — laid out as :mod:`wsim.engine_ref.beams` lays it out for the
  geometry: the beams whose loss and gain judge a packet are the beams that say where a grant goes
  and whether a terminal is served. With 19 beams of Set 1 they lie in the hexagonal layout of
  Table 6.1.1.1-4 about the nadir (TR 38.821 Table 6.1.1.1-6).
* The gain of the satellite towards a node on the ground is that of the beam whose boresight is
  nearest to it — the beam that serves it — at its angle off that boresight: a node at the centre
  of a beam gets the beam's greatest gain and one on its half-power contour 3 dB less. A node
  farther than that from every beam is outside the satellite's pattern, and the satellite does
  not serve it. The satellite serves a node on the ground while it stands at or above the
  constellation's minimum elevation as the node sees it, with the Earth not between them, and
  inside the pattern.
* The beams lie where the constellation lays them, about the nadir, unless a beam target is set for
  a satellite (:meth:`NtnLinks.set_beam_target`) — opt-in, and for that satellite of that
  ``NtnLinks`` alone. The layout is then moved at each reading so that its central beam points at
  the target, as far as the greatest angle off the nadir allows, and the gain, the loss and whether
  the satellite serves a node are read from the beams as moved; a target taken away again leaves
  every reading as it was. The gain of a ``Feeder Station``'s dish that follows a satellite is
  :meth:`NtnLinks.feeder_tracking_gain_db`, read on request and by no link of the run.

An ``Inter-Satellite Link`` — a pair of two ``Satellite Node`` s of a constellation that declares
its links — takes the channel of TR 38.811 as the links are ideal (the convention of the record's
fourth round): the free space loss at the range and the frequency of the interface that transmits,
no fading, no gases — there is no atmosphere between two satellites — and the gain of the antenna
the constellation gives each end, in place of the scenario's antenna for that Radio Interface. The
pair is a link only while the two satellites see each other and lie within the constellation's
range limit (:meth:`NtnLinks.inter_satellite_link_is_up`); the routing over the links is
:mod:`wsim.engine_ref.inter_satellite`.

A ``Transparent Payload`` receives on one link and transmits on the other, and its two links are
one radio path: the wanted channel of a packet sent over it is read at the ground end, once. Its
signal is the satellite's own transmission on the second link — the power its Radio Interface on
that link declares, at the gain of its beam towards the receiver, less the loss of that link — and
its noise is the receiver's own added to the noise the first link carried into the satellite,
forwarded with the signal: the first link's carrier-to-noise ratio at the satellite, by its G/T,
sets how much that is. Nothing is adjudicated at the satellite.
"""

from __future__ import annotations

import math
import numbers
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import numpy as np
import numpy.typing as npt

from wsim.contracts import ChannelAuthorityMode, EngineExecutionError, LinkRole
from wsim.contracts.constellation import FrequencyBand
from wsim.engine_ref.adjudication import WantedChannel
from wsim.engine_ref.beams import (
    BeamLayout,
    beam_layout,
    ground_tracking_gain_db,
    layout_of,
    steer_uv_toward,
    steered_layout,
)
from wsim.engine_ref.ntn_channel import (
    BOLTZMANN_W_PER_K_HZ,
    Environment,
    SatelliteParameterSet,
    atmospheric_gas_attenuation_db,
    basic_path_loss_db,
    beam_gain_db,
    free_space_path_loss_db_38_811,
    ionospheric_scintillation_db,
    large_scale_parameters,
    rain_attenuation_db,
    total_path_loss_db,
    tropospheric_scintillation_db,
)
from wsim.engine_ref.orbits import (
    EARTH_RADIUS_M,
    SatelliteState,
    ground_position_m,
    line_of_sight_is_clear,
)
from wsim.engine_ref.physics import NDArrayF, band_of, band_overlap_hz
from wsim.engine_ref.primitives import NtnPropagation, OrbitMobility
from wsim.store.rng import SeededRng

if TYPE_CHECKING:
    from wsim.engine_ref.world import InterfaceRuntime, NodeRuntime, SimulationWorld

__all__ = [
    "NtnLinks",
    "RadioLeg",
    "feeder_station_in_sight",
    "in_band_db",
    "is_satellite",
]

#: Boltzmann's constant in dBm per kelvin per hertz: ``10·log10(k) + 30``.
_BOLTZMANN_DBM_PER_K_HZ = 10.0 * math.log10(BOLTZMANN_W_PER_K_HZ) + 30.0
#: Above this frequency TR 38.811 clause 6.6.5 counts the rain.
_RAIN_MINIMUM_HZ = 6e9
#: Below this frequency TR 38.811 clause 6.6.6 counts the ionospheric scintillation alone.
_SCINTILLATION_CROSSOVER_HZ = 6e9
#: An angle is at the half-power contour to within this tolerance.
_AT_CONTOUR_TOLERANCE_DEG = 1e-9


def is_satellite(node: NodeRuntime) -> bool:
    """Whether ``node`` is a ``Satellite Node``: its place is the closed form of an ``Orbit``."""
    return isinstance(node.mobility, OrbitMobility)


@dataclass(frozen=True)
class RadioLeg:
    """One leg of a radio path: a transmission from one Radio Interface to another."""

    transmitter: InterfaceRuntime
    receiver: InterfaceRuntime


@dataclass(frozen=True)
class _Geometry:
    """A node on the ground as a satellite sees it at one instant."""

    slant_range_m: float
    elevation_deg: float
    #: Unit vector from the satellite towards the ground node, in the frame fixed to the Earth.
    direction: npt.NDArray[np.float64]
    state: SatelliteState


@dataclass(frozen=True)
class _Pattern:
    """The beams of a satellite of one altitude in one band: as unit vectors in the frame of its UV
    plane — the first two components the ``u`` and ``v`` of a beam, the third its part along the
    zenith — and as the layout they are read from."""

    boresights: npt.NDArray[np.float64]
    half_power_beamwidth_deg: float
    tx_max_gain_db: float
    rx_max_gain_db: float
    g_over_t_db_per_k: float
    #: The beams as ``(u, v)`` rows on the UV plane: what a beam target moves.
    layout: BeamLayout


def feeder_station_in_sight(
    world: SimulationWorld, satellite: InterfaceRuntime, at_s: float
) -> bool:
    """Whether the satellite has a ``Feeder Station`` of the constellation in its sight at
    ``at_s``: the satellite stands at or above the constellation's minimum elevation as the
    station sees it, with the Earth not between them. A ``Transparent Payload`` with none carries
    nothing (ADR-0015, "The ground")."""
    constellation = world.plan.constellation
    if constellation is None:
        return False
    state = world.satellites.satellite_state(satellite.node.node_id, at_s)
    for station in constellation.feeder_stations:
        place = ground_position_m(station.latitude_deg, station.longitude_deg)
        offset = state.position_m - place
        slant_range = float(np.linalg.norm(offset))
        up = place / float(np.linalg.norm(place))
        elevation = math.degrees(
            math.asin(float(np.clip(float(offset @ up) / slant_range, -1.0, 1.0)))
        )
        if elevation >= constellation.min_elevation_deg - _AT_CONTOUR_TOLERANCE_DEG:
            return True
    return False


class NtnLinks:
    """What the channel of TR 38.811 gives the links between the satellites of one world and the
    ground, read from the constellation the world was built under and the parameters of its
    ``prop.ntn_38_811.v1``."""

    def __init__(self, world: SimulationWorld, model: NtnPropagation) -> None:
        self._world = world
        self._model = model
        from wsim.engine_ref.satellites import ground_origin_of

        self._origin = ground_origin_of(world.scenario)
        self._min_elevation_deg = (
            10.0 if world.plan.constellation is None else world.plan.constellation.min_elevation_deg
        )
        # The bands are read the first time they are needed: a world builds its channel before
        # it builds its links.
        self._bands: dict[tuple[str, str], FrequencyBand] | None = None
        self._draws: dict[tuple[str, str], tuple[float, float]] = {}
        self._patterns: dict[tuple[float, FrequencyBand], _Pattern] = {}
        # The Inter-Satellite Links of the constellation, which only a Regenerative Payload
        # declares; ``None`` without them.
        constellation = world.plan.constellation
        self._inter_satellite = (
            None if constellation is None else constellation.inter_satellite_links
        )
        self._regenerative_feeder: dict[tuple[str, str], bool] = {}
        self._isl_pairs: frozenset[frozenset[str]] | None = None
        # The place on the ground the beams of each satellite given a beam target point at, with
        # the greatest angle off the nadir they may be tilted by: ``(a position in metres, an angle
        # in degrees)``. No satellite has one until :meth:`set_beam_target` is called for it, and
        # one without is read by the beams the constellation lays out about the nadir.
        self._beam_targets: dict[str, tuple[NDArrayF, float]] = {}

    # -- configuration ------------------------------------------------------

    def _read_bands(self) -> dict[tuple[str, str], FrequencyBand]:
        if self._bands is not None:
            return self._bands
        constellation = self._world.plan.constellation
        bands_of_role = {
            LinkRole.SERVICE: constellation.service_band if constellation else "S",
            LinkRole.FEEDER: constellation.feeder_band if constellation else "Ka",
        }
        bands: dict[tuple[str, str], FrequencyBand] = {}
        for link in self._world.logical.links.values():
            if link.link_role not in bands_of_role:
                continue
            for node_id, interface_id in (
                (link.src_node_id, link.src_interface_id),
                (link.dst_node_id, link.dst_interface_id),
            ):
                if node_id in self._world.nodes and is_satellite(self._world.nodes[node_id]):
                    bands[(node_id, interface_id)] = bands_of_role[link.link_role]
        self._bands = bands
        return bands

    def band_of(self, satellite: InterfaceRuntime) -> FrequencyBand:
        """The band a satellite's Radio Interface works in: that of the links it is on, and the
        service band when it is on none."""
        constellation = self._world.plan.constellation
        default = constellation.service_band if constellation else "S"
        return self._read_bands().get((satellite.node.node_id, satellite.interface_id), default)

    def _pattern(self, satellite: InterfaceRuntime, band: FrequencyBand) -> _Pattern:
        """The beams of the satellite in ``band``, as the layout of beams the geometry reads
        (:func:`wsim.engine_ref.beams.layout_of`): the antenna the constellation names — its set
        of TR 38.821, read at its orbit or at the tabulated orbit nearest the satellite's altitude,
        and its count of beams. So the beams whose loss and gain judge a packet are the beams that
        say where a grant goes and whether a terminal is served: one antenna, read alike."""
        altitude_km = float(satellite.node.mobility.shell.altitude_km)  # type: ignore[union-attr]
        key = (altitude_km, band)
        pattern = self._patterns.get(key)
        if pattern is None:
            constellation = self._world.plan.constellation
            layout = (
                layout_of(constellation, altitude_km, band=band)
                if constellation is not None
                # A Satellite Node is built only under a constellation; this is the layout the
                # constellation's defaults name, should one ever stand without.
                else beam_layout(altitude_km, parameter_set=SatelliteParameterSet.SET_1, band=band)
            )
            pattern = _Pattern(
                boresights=np.asarray(layout.directions, dtype=np.float64),
                half_power_beamwidth_deg=layout.half_power_beamwidth_deg,
                tx_max_gain_db=layout.tx_max_gain_db,
                rx_max_gain_db=layout.rx_max_gain_db,
                g_over_t_db_per_k=layout.g_over_t_db_per_k,
                layout=layout,
            )
            self._patterns[key] = pattern
        return pattern

    def set_beam_target(
        self,
        satellite_node_id: str,
        target_ground_position_m: npt.ArrayLike | None,
        *,
        max_off_nadir_deg: float = 60.0,
    ) -> None:
        """Point the beams of the ``Satellite Node`` ``satellite_node_id`` at
        ``target_ground_position_m``, a place on the ground in metres in the frame fixed to the
        Earth, from the next reading on; for ``None``, let them go back to where the constellation
        lays them, about the nadir.

        The beams are moved as a whole, their central beam pointing at the target at each instant
        as far as ``max_off_nadir_deg`` lets them — a finite angle from 0 to below 90 degrees
        (:func:`wsim.engine_ref.beams.steer_uv_toward`). What cannot be read is refused with
        ``ValueError`` and changes nothing: a target that is not a finite vector of three
        components, or a greatest angle outside that range.

        This is opt-in. No satellite has a beam target until one is set here, for that satellite of
        this ``NtnLinks`` alone, and one without is read exactly as it always was. The target is
        this object's alone: a run resumed from a checkpoint has none until one is set again.
        """
        if target_ground_position_m is None:
            self._beam_targets.pop(satellite_node_id, None)
            return
        limit = max_off_nadir_deg
        if isinstance(limit, bool) or not isinstance(limit, numbers.Real):
            raise ValueError(f"max_off_nadir_deg must be a number, not {limit!r}")
        angle = float(limit)
        if not math.isfinite(angle) or angle < 0.0 or angle >= 90.0:
            raise ValueError(
                "max_off_nadir_deg must be a finite angle from 0 to below 90 degrees, not"
                f" {max_off_nadir_deg!r}"
            )
        unreadable = "target_ground_position_m must be a finite vector of three components"
        try:
            target = np.asarray(target_ground_position_m, dtype=np.float64)
        except (TypeError, ValueError) as refused:
            raise ValueError(unreadable) from refused
        if target.shape != (3,) or not bool(np.all(np.isfinite(target))):
            raise ValueError(unreadable)
        self._beam_targets[satellite_node_id] = (
            np.array(target, dtype=np.float64, copy=True),
            angle,
        )

    # -- geometry -----------------------------------------------------------

    def _geometry(
        self, ground: InterfaceRuntime, satellite: InterfaceRuntime, at_s: float
    ) -> _Geometry:
        state = self._world.satellites.satellite_state(satellite.node.node_id, at_s)
        ground_at = self._world.satellites.ground_position_m(ground.node.node_id, at_s)
        return self._geometry_from_positions(ground_at, state)

    @staticmethod
    def _geometry_from_positions(ground_at: NDArrayF, state: SatelliteState) -> _Geometry:
        offset = state.position_m - ground_at
        slant_range = float(np.linalg.norm(offset))
        up = ground_at / float(np.linalg.norm(ground_at))
        elevation = math.degrees(
            math.asin(float(np.clip(float(offset @ up) / slant_range, -1.0, 1.0)))
        )
        return _Geometry(
            slant_range_m=slant_range,
            elevation_deg=elevation,
            # From the satellite towards the ground node: the way its beams point.
            direction=np.asarray(-offset / slant_range, dtype=np.float64),
            state=state,
        )

    def coupling_pair_overlay(
        self,
        ground: InterfaceRuntime,
        satellite: InterfaceRuntime,
        ground_at: NDArrayF,
        sat_state: SatelliteState,
    ) -> tuple[float, float, float | None, float | None]:
        """Compute ``(loss_s_to_g, loss_g_to_s, sat_tx_gain_db, sat_rx_gain_db)`` in one pass.

        Reuses precomputed ``ground_at`` and ``sat_state``, short-circuits immediately when the
        satellite is at or below the ground node's horizon or outside its beam pattern, and
        evaluates off-axis beam angles once instead of four times per pair.
        """
        geometry = self._geometry_from_positions(ground_at, sat_state)
        if geometry.elevation_deg <= 0.0:
            return float("inf"), float("inf"), None, None
        is_regen_feeder = self.is_regenerative_feeder(ground, satellite)
        off_axis, pattern = self._off_axis_deg(satellite, geometry, self.band_of(satellite))
        min_off_axis = float(np.min(off_axis))
        if (
            not is_regen_feeder
            and min_off_axis > pattern.half_power_beamwidth_deg / 2.0 + _AT_CONTOUR_TOLERANCE_DEG
        ):
            return float("inf"), float("inf"), None, None
        sat_freq = satellite.center_freq_hz
        ground_freq = ground.center_freq_hz
        self._check_frequency(sat_freq)
        loss_s_to_g = float(
            total_path_loss_db(
                free_space_path_loss_db_38_811(geometry.slant_range_m, sat_freq),
                atmospheric_loss_db=atmospheric_gas_attenuation_db(
                    sat_freq, geometry.elevation_deg
                ),
            )
        )
        if ground_freq == sat_freq:
            loss_g_to_s = loss_s_to_g
        else:
            self._check_frequency(ground_freq)
            loss_g_to_s = float(
                total_path_loss_db(
                    free_space_path_loss_db_38_811(geometry.slant_range_m, ground_freq),
                    atmospheric_loss_db=atmospheric_gas_attenuation_db(
                        ground_freq, geometry.elevation_deg
                    ),
                )
            )
        tx_gain = (
            None
            if is_regen_feeder
            else float(
                beam_gain_db(
                    min_off_axis,
                    max_gain_db=pattern.tx_max_gain_db,
                    half_power_beamwidth_deg=pattern.half_power_beamwidth_deg,
                )
            )
        )
        rx_gain = float(
            beam_gain_db(
                min_off_axis,
                max_gain_db=pattern.rx_max_gain_db,
                half_power_beamwidth_deg=pattern.half_power_beamwidth_deg,
            )
        )
        return loss_s_to_g, loss_g_to_s, tx_gain, rx_gain

    def _off_axis_deg(
        self, satellite: InterfaceRuntime, geometry: _Geometry, band: FrequencyBand
    ) -> tuple[npt.NDArray[np.float64], _Pattern]:
        """The angle of the ground node off the boresight of every beam of the satellite, and the
        pattern they make."""
        pattern = self._pattern(satellite, band)
        # A satellite given a beam target has its layout moved so that its central beam points at
        # the target's place on the UV plane at this instant (opt-in steering,
        # :meth:`set_beam_target`), and is read below in the same frame as any other. A satellite
        # without one — every satellite, until a target is set — keeps the pattern it was given.
        target = self._beam_targets.get(satellite.node.node_id)
        if target is not None:
            target_m, max_off_nadir_deg = target
            center = steer_uv_toward(geometry.state, target_m, max_off_nadir_deg=max_off_nadir_deg)
            steered = steered_layout(pattern.layout, center)
            pattern = replace(pattern, boresights=steered.directions)
        # The axes of the UV plane are those the geometry reads the beams in
        # (:func:`wsim.engine_ref.beams.satellite_axes`): ``u`` along ``v × zenith``, ``v`` along
        # the satellite's motion. The same frame here keeps the beams that judge a packet over the
        # beams that say where a grant goes; a pattern laid out about a point off the nadir, as the
        # geostationary orbit's is, would otherwise stand mirrored.
        state = geometry.state
        z_axis = state.position_m / float(np.linalg.norm(state.position_m))
        # The orbit is circular, so the satellite's velocity is at right angles to its radius:
        # the axis along the orbit is the velocity itself, wherever the satellite stands.
        v_axis = state.velocity_mps / float(np.linalg.norm(state.velocity_mps))
        u_axis = np.cross(v_axis, z_axis)
        u, v = pattern.boresights[:, 0], pattern.boresights[:, 1]
        towards = (
            u[:, None] * u_axis[None, :]
            + v[:, None] * v_axis[None, :]
            + pattern.boresights[:, 2, None] * z_axis[None, :]
        )
        cosine = np.clip(towards @ geometry.direction, -1.0, 1.0)
        return np.degrees(np.arccos(cosine)), pattern

    def is_regenerative_feeder(self, ground: InterfaceRuntime, satellite: InterfaceRuntime) -> bool:
        """Whether the pair is the ``Feeder Link`` of a ``Regenerative Payload``: the satellite
        carries its base station on board and hands a packet on to the ground over a radio of its
        own on that link. A ``Transparent Payload`` is not one: its feeder transmission is the
        transponder's output, radiated through the beams that serve the ground."""
        if not satellite.node.regenerative_payload or is_satellite(ground.node):
            return False
        key = (ground.target_id, satellite.target_id)
        known = self._regenerative_feeder.get(key)
        if known is None:
            known = any(
                link.link_role is LinkRole.FEEDER
                and link.source == (satellite.node.node_id, satellite.interface_id)
                and link.target == (ground.node.node_id, ground.interface_id)
                for link in self._world.logical.links.values()
            )
            self._regenerative_feeder[key] = known
        return known

    def serves(self, ground: InterfaceRuntime, satellite: InterfaceRuntime, at_s: float) -> bool:
        """Whether the satellite serves the node of ``ground`` at ``at_s``: it stands at or above
        the constellation's minimum elevation as the node sees it, with the Earth not between
        them, and inside the pattern of its beams. Over the ``Feeder Link`` of a ``Regenerative
        Payload`` the station needs only to be in sight: the link is read by the radio the
        scenario mounts on the satellite for it, and not by the beams."""
        geometry = self._geometry(ground, satellite, at_s)
        if geometry.elevation_deg < self._min_elevation_deg - _AT_CONTOUR_TOLERANCE_DEG:
            return False
        if self.is_regenerative_feeder(ground, satellite):
            return True
        return self._in_pattern(satellite, geometry)

    def _in_pattern(self, satellite: InterfaceRuntime, geometry: _Geometry) -> bool:
        """Whether the ground node of ``geometry`` lies within the half-power contour of one of
        the satellite's beams."""
        off_axis, pattern = self._off_axis_deg(satellite, geometry, self.band_of(satellite))
        return float(np.min(off_axis)) <= pattern.half_power_beamwidth_deg / 2.0 + (
            _AT_CONTOUR_TOLERANCE_DEG
        )

    def _above_horizon_in_pattern(
        self, ground: InterfaceRuntime, satellite: InterfaceRuntime, at_s: float
    ) -> _Geometry | None:
        """The geometry of the link when the channel of the report can be read: the satellite is
        above the ground node's horizon and the node is inside the pattern of its beams. ``None``
        otherwise, when the link has no loss but an infinite one."""
        geometry = self._geometry(ground, satellite, at_s)
        if geometry.elevation_deg <= 0.0:
            return None
        if self.is_regenerative_feeder(ground, satellite):
            return geometry
        return geometry if self._in_pattern(satellite, geometry) else None

    # -- draws ------------------------------------------------------------

    def _draw(self, ground: InterfaceRuntime, satellite: InterfaceRuntime) -> tuple[float, float]:
        """The two draws of the link, ``(a uniform in [0, 1) for its state of line of sight, a
        unit-normal for its shadow fading)``, from streams of the run keyed by the link alone."""
        first, second = sorted((ground.node.node_id, satellite.node.node_id))
        key = (first, second)
        drawn = self._draws.get(key)
        if drawn is None:
            seed = self._world.seed
            drawn = (
                float(SeededRng(seed, f"ntn/line_of_sight/{first}/{second}").random()),
                float(SeededRng(seed, f"ntn/shadow_fading/{first}/{second}").gauss(0.0, 1.0)),
            )
            self._draws[key] = drawn
        return drawn

    # -- the loss ----------------------------------------------------------

    def in_line_of_sight(
        self, ground: InterfaceRuntime, satellite: InterfaceRuntime, at_s: float
    ) -> bool:
        """Whether the link is in line of sight at ``at_s``, by the probability of TR 38.811
        Table 6.6.1-1 at the elevation of the instant and the link's own draw."""
        geometry = self._geometry(ground, satellite, at_s)
        if not 0.0 <= geometry.elevation_deg <= 90.0:
            return False
        probability = large_scale_parameters(
            Environment(self._model.environment),
            satellite.center_freq_hz,
            band=self.band_of(satellite),
            los=True,
            elevation_deg=geometry.elevation_deg,
        ).los_probability
        return self._draw(ground, satellite)[0] < probability

    def coupling_loss_db(
        self,
        ground: InterfaceRuntime,
        satellite: InterfaceRuntime,
        at_s: float,
        *,
        frequency_hz: float,
    ) -> float:
        """The large-scale loss of the link at ``at_s`` for ``frequency_hz``, as the coupling of
        interference is read: the free space loss and the gases, with no shadowing. Infinite when
        the satellite has the node below its horizon or outside the pattern of its beams."""
        geometry = self._above_horizon_in_pattern(ground, satellite, at_s)
        if geometry is None:
            return float("inf")
        self._check_frequency(frequency_hz)
        return total_path_loss_db(
            free_space_path_loss_db_38_811(geometry.slant_range_m, frequency_hz),
            atmospheric_loss_db=atmospheric_gas_attenuation_db(
                frequency_hz, geometry.elevation_deg
            ),
        )

    def loss_db(
        self,
        ground: InterfaceRuntime,
        satellite: InterfaceRuntime,
        at_s: float,
        *,
        frequency_hz: float,
    ) -> float:
        """The loss of the link at ``at_s`` for ``frequency_hz``: TR 38.811 clause 6.6 in full,
        with the state of line of sight and the shadow fading drawn for the link. Infinite when
        the satellite has the node below its horizon or outside the pattern of its beams."""
        geometry = self._above_horizon_in_pattern(ground, satellite, at_s)
        if geometry is None:
            return float("inf")
        self._check_frequency(frequency_hz)
        los = self.in_line_of_sight(ground, satellite, at_s)
        parameters = large_scale_parameters(
            Environment(self._model.environment),
            frequency_hz,
            band=self.band_of(satellite),
            los=los,
            elevation_deg=geometry.elevation_deg,
        )
        if self.is_regenerative_feeder(ground, satellite):
            # The Feeder Link of a Regenerative Payload is a radio of the satellite's own, aimed
            # at a station whose antenna is aimed at it: a link in line of sight under a clear sky,
            # with no shadowing and no clutter drawn for it.
            basic = free_space_path_loss_db_38_811(geometry.slant_range_m, frequency_hz)
        else:
            basic = basic_path_loss_db(
                geometry.slant_range_m,
                frequency_hz,
                clutter_loss_db=parameters.clutter_loss_db,
                shadow_fading_db=parameters.shadow_fading_std_db * self._draw(ground, satellite)[1],
            )
        loss = total_path_loss_db(
            basic,
            atmospheric_loss_db=atmospheric_gas_attenuation_db(
                frequency_hz, geometry.elevation_deg
            ),
        )
        elevation = geometry.elevation_deg
        if (
            self._model.rain_rate_mm_h > 0.0
            and frequency_hz >= _RAIN_MINIMUM_HZ
            and elevation >= 5.0
        ):
            loss += rain_attenuation_db(
                frequency_hz,
                elevation,
                rain_rate_mm_h=self._model.rain_rate_mm_h,
                latitude_deg=self._origin[0],
            )
        if self._model.scintillation:
            loss += (
                ionospheric_scintillation_db(frequency_hz, latitude_deg=self._origin[0])
                if frequency_hz < _SCINTILLATION_CROSSOVER_HZ
                else tropospheric_scintillation_db(frequency_hz, elevation)
            )
        return float(loss)

    def satellite_gain_db(
        self,
        ground: InterfaceRuntime,
        satellite: InterfaceRuntime,
        at_s: float,
        *,
        receiving: bool,
    ) -> float:
        """The gain of the satellite's antenna towards the ground node: that of the beam whose
        boresight is nearest to it, on receive (``receiving``) or on transmit."""
        geometry = self._geometry(ground, satellite, at_s)
        off_axis, pattern = self._off_axis_deg(satellite, geometry, self.band_of(satellite))
        return float(
            beam_gain_db(
                float(np.min(off_axis)),
                max_gain_db=pattern.rx_max_gain_db if receiving else pattern.tx_max_gain_db,
                half_power_beamwidth_deg=pattern.half_power_beamwidth_deg,
            )
        )

    def feeder_tracking_gain_db(
        self,
        ground: InterfaceRuntime,
        satellite: InterfaceRuntime,
        at_s: float,
        *,
        max_gain_db: float,
        half_power_beamwidth_deg: float,
        pointing_error_deg: float = 0.0,
    ) -> float:
        """The gain in dBi of the dish of the node ``ground`` on the ground — a ``Feeder Station``
        that follows the ``Satellite Node`` of ``satellite`` — towards the satellite at ``at_s``:
        its greatest gain ``max_gain_db`` where it points exactly, and less by the pattern of a beam
        ``half_power_beamwidth_deg`` wide where its pointing is out by ``pointing_error_deg``
        (:func:`wsim.engine_ref.beams.ground_tracking_gain_db`). The places of the two are the
        world's own. A satellite the node sees below the constellation's minimum elevation is not
        followed, and the gain is ``-inf``.

        Read on request: this is opt-in, and changes no loss and no gain that a link of the run is
        judged by.
        """
        return ground_tracking_gain_db(
            self._world.satellites.ground_position_m(ground.node.node_id, at_s),
            self._world.satellites.satellite_state(satellite.node.node_id, at_s).position_m,
            max_gain_db=max_gain_db,
            half_power_beamwidth_deg=half_power_beamwidth_deg,
            pointing_error_deg=pointing_error_deg,
            min_elevation_deg=self._min_elevation_deg,
        )

    @staticmethod
    def _check_frequency(frequency_hz: float) -> None:
        if not 1e9 <= frequency_hz <= 54e9:
            raise EngineExecutionError(
                "the channel of TR 38.811 is read at a frequency from 1 to 54 GHz (ITU-R P.676),"
                f" and a Radio Interface of a satellite link is at {frequency_hz / 1e9:g} GHz",
                details={"frequency_hz": frequency_hz},
            )

    # -- an Inter-Satellite Link -------------------------------------------

    def is_inter_satellite(self, src: InterfaceRuntime, dst: InterfaceRuntime) -> bool:
        """Whether the pair is an ``Inter-Satellite Link``: two ``Satellite Node`` s of a
        constellation that declares its links — a ``Regenerative Payload`` alone uses them —
        joined by one of the links the scenario declares."""
        return self._inter_satellite is not None and self.on_an_inter_satellite_link(src, dst)

    def on_an_inter_satellite_link(self, src: InterfaceRuntime, dst: InterfaceRuntime) -> bool:
        """Whether a declared ``Inter-Satellite Link`` joins ``src`` to ``dst``, in either
        direction: the antenna the constellation gives the link points at its other end."""
        if not (is_satellite(src.node) and is_satellite(dst.node)):
            return False
        if self._isl_pairs is None:
            self._isl_pairs = frozenset(
                frozenset(
                    (
                        f"iface:{link.src_node_id}:{link.src_interface_id}",
                        f"iface:{link.dst_node_id}:{link.dst_interface_id}",
                    )
                )
                for link in self._world.logical.links.values()
                if link.link_role is LinkRole.INTER_SATELLITE
            )
        return frozenset((src.target_id, dst.target_id)) in self._isl_pairs

    def inter_satellite_link_is_up(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float
    ) -> bool:
        """Whether the ``Inter-Satellite Link`` from ``src`` to ``dst`` stands at ``at_s``: the
        two satellites see each other — the Earth is not between them — and lie within the
        constellation's range limit."""
        if not self.is_inter_satellite(src, dst):
            return False
        assert self._inter_satellite is not None
        first = self._world.satellites.satellite_state(src.node.node_id, at_s).position_m
        second = self._world.satellites.satellite_state(dst.node.node_id, at_s).position_m
        if not line_of_sight_is_clear(first, second):
            return False
        return bool(np.linalg.norm(first - second) <= 1000.0 * self._inter_satellite.range_limit_km)

    def inter_satellite_loss_db(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float
    ) -> float:
        """The loss of the ``Inter-Satellite Link`` from ``src`` to ``dst`` at ``at_s``, at the
        frequency of ``src``: the free space loss of TR 38.811 clause 6.6.2 at the range between
        the two, and nothing else. Infinite when the Earth stands between them."""
        first = self._world.satellites.satellite_state(src.node.node_id, at_s).position_m
        second = self._world.satellites.satellite_state(dst.node.node_id, at_s).position_m
        if not line_of_sight_is_clear(first, second):
            return float("inf")
        self._check_frequency(src.center_freq_hz)
        return free_space_path_loss_db_38_811(
            float(np.linalg.norm(first - second)), src.center_freq_hz
        )

    def inter_satellite_power_dbm(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float
    ) -> float:
        """The power an ``Inter-Satellite Link`` delivers at ``dst``: the transmitter's power, the
        gain of the antenna the constellation gives each end, the free space loss and the share of
        the transmitter's band the receiver accepts."""
        assert self._inter_satellite is not None
        in_band = in_band_db(src, dst)
        if in_band == float("-inf"):
            return float("-inf")
        return float(
            src.tx_power_dbm
            + 2.0 * self._inter_satellite.antenna_gain_db
            - self.inter_satellite_loss_db(src, dst, at_s)
            + in_band
        )

    def inter_satellite_antenna_gain_db(self) -> float:
        """The gain of the antenna at each end of an ``Inter-Satellite Link``, in dBi."""
        assert self._inter_satellite is not None
        return self._inter_satellite.antenna_gain_db

    def inter_satellite_loss_matrix(
        self, interfaces: Sequence[InterfaceRuntime], at_s: float
    ) -> NDArrayF:
        """The free space loss of TR 38.811 between every pair of ``interfaces`` at ``at_s``, as
        ``[source, destination]``, at the source's frequency; infinite where the Earth stands
        between the two satellites or where both are the same satellite's. The places of the
        satellites are read once, and every pair is computed at once: the coupling is refreshed ten
        times a second over every pair."""
        assert self._inter_satellite is not None
        places: dict[str, NDArrayF] = {}
        for interface in interfaces:
            if interface.node.node_id not in places:
                places[interface.node.node_id] = self._world.satellites.satellite_state(
                    interface.node.node_id, at_s
                ).position_m
        at = np.asarray([places[interface.node.node_id] for interface in interfaces])
        owners = np.asarray([interface.node.node_id for interface in interfaces])
        segment = at[None, :, :] - at[:, None, :]
        with np.errstate(divide="ignore", invalid="ignore"):
            turn = np.clip(
                -np.einsum("sc,sdc->sd", at, segment) / np.einsum("sdc,sdc->sd", segment, segment),
                0.0,
                1.0,
            )
        closest = np.linalg.norm(at[:, None, :] + turn[..., None] * segment, axis=-1)
        clear = (closest >= EARTH_RADIUS_M * (1.0 - 1e-9)) & (owners[:, None] != owners[None, :])
        frequencies = np.asarray([item.center_freq_hz for item in interfaces])
        for frequency in frequencies:
            self._check_frequency(float(frequency))
        with np.errstate(divide="ignore", invalid="ignore"):
            loss = (
                32.45
                + 20.0 * np.log10(frequencies[:, None] / 1e9)
                + 20.0 * np.log10(np.linalg.norm(segment, axis=-1))
            )
        return np.asarray(np.where(clear, loss, float("inf")), dtype=np.float64)

    # -- a Transparent Payload -------------------------------------------

    def path_channel(self, legs: tuple[RadioLeg, RadioLeg], at_s: float) -> WantedChannel:
        """The wanted channel of a packet sent over a ``Transparent Payload``: judged once, at
        the ground end of ``legs``, from the two links.

        The signal is the satellite's transmission on the second link as the ground receiver gets
        it. Its noise is the receiver's own thermal noise and the noise the first link carried
        into the satellite, forwarded with the signal: the carrier-to-noise ratio of the first
        link at the satellite — by the satellite's G/T on that link — sets how much of it there
        is. The model of the report names the satellite's receiver by its G/T alone.
        """
        first, second = legs
        receiving_satellite, transmitting_satellite = first.receiver, second.transmitter
        band = self.band_of(receiving_satellite)
        pattern = self._pattern(receiving_satellite, band)
        # The first link, as the satellite receives it: a receiver named by its G/T alone has a
        # unit-gain antenna and the noise temperature its G/T implies (TR 38.821 clause 6.1.3).
        source = first.transmitter
        uplink_dbm = (
            source.tx_power_dbm
            + self._world.gains(source, receiving_satellite, at_s)[0]
            + in_band_db(source, receiving_satellite)
            - self.loss_db(source, receiving_satellite, at_s, frequency_hz=source.center_freq_hz)
        )
        satellite_noise_dbm = (
            _BOLTZMANN_DBM_PER_K_HZ
            - pattern.g_over_t_db_per_k
            + 10.0 * math.log10(source.bandwidth_hz)
        )
        # The second link, as the ground node receives the satellite's transmission.
        sender = transmitting_satellite
        receiver = second.receiver
        signal_dbm = (
            sender.tx_power_dbm
            + self.satellite_gain_db(receiver, sender, at_s, receiving=False)
            + in_band_db(sender, receiver)
            - self.loss_db(receiver, sender, at_s, frequency_hz=sender.center_freq_hz)
            + self._world.gains(sender, receiver, at_s)[1]
        )
        thermal = receiver.noise_dbm
        if not math.isfinite(signal_dbm):
            return _uniform_channel(receiver, signal_dbm, thermal)
        forwarded_dbm = signal_dbm - (uplink_dbm - satellite_noise_dbm)
        noise_dbm = 10.0 * math.log10(10.0 ** (thermal / 10.0) + 10.0 ** (forwarded_dbm / 10.0))
        return _uniform_channel(receiver, signal_dbm, noise_dbm)

    def touches_a_satellite(self, src: InterfaceRuntime, dst: InterfaceRuntime) -> bool:
        """Whether one end of the pair is a ``Satellite Node``."""
        return is_satellite(src.node) or is_satellite(dst.node)

    def direct_channel_power_dbm(
        self, src: InterfaceRuntime, dst: InterfaceRuntime, at_s: float
    ) -> float:
        """The wanted power at ``dst`` of a transmission from ``src`` over one link with a
        satellite at an end: the budget of the engine with the loss of TR 38.811 and the gain of
        the satellite's beam in place of the scenario's antenna. Between two satellites of a
        constellation that declares its links it is the ideal ``Inter-Satellite Link``."""
        if self.is_inter_satellite(src, dst):
            return self.inter_satellite_power_dbm(src, dst, at_s)
        own_radio = is_satellite(src.node) and self.is_regenerative_feeder(dst, src)
        if is_satellite(src.node) and not own_radio:
            tx_gain = self.satellite_gain_db(dst, src, at_s, receiving=False)
        else:
            tx_gain = self._world.gains(src, dst, at_s)[0]
        if is_satellite(dst.node):
            rx_gain = self.satellite_gain_db(src, dst, at_s, receiving=True)
        else:
            rx_gain = self._world.gains(src, dst, at_s)[1]
        in_band = in_band_db(src, dst)
        if in_band == float("-inf"):
            return float("-inf")
        ground, satellite = (dst, src) if is_satellite(src.node) else (src, dst)
        loss = self.loss_db(ground, satellite, at_s, frequency_hz=src.center_freq_hz)
        return float(src.tx_power_dbm + tx_gain + in_band - loss + rx_gain)


def in_band_db(transmitter: InterfaceRuntime, receiver: InterfaceRuntime) -> float:
    """The share of the transmitter's band the receiver accepts, in dB; ``-inf`` when it shares
    none of it."""
    low, high = band_of(transmitter.center_freq_hz, transmitter.bandwidth_hz)
    receiver_low, receiver_high = band_of(receiver.center_freq_hz, receiver.bandwidth_hz)
    overlap = float(band_overlap_hz(low, high, receiver_low, receiver_high))
    if overlap <= 0.0:
        return float("-inf")
    return 10.0 * math.log10(overlap / transmitter.bandwidth_hz)


def _uniform_channel(
    receiver: InterfaceRuntime, rx_power_dbm: float, noise_dbm: float
) -> WantedChannel:
    """The wanted channel of a reception at ``receiver`` under the physical model, from a signal
    and a noise floor in dBm."""
    return WantedChannel(
        ChannelAuthorityMode.PHYSICAL_MODEL,
        receiver.noise_dbm,
        rx_power_dbm=rx_power_dbm,
        noise_dbm=noise_dbm,
    )
