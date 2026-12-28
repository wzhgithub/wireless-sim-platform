"""Satellites in the world: where they are built, what the ground observes of them, when they
couple, and the beams they carry.

A ``Satellite Node`` is a node like any other once it is built — it has Radio Interfaces, it is
joined by ``Logical Link`` s and a packet sent to it is judged as every packet is — with one
difference: its place is not read off the scenario but computed, as the closed form of its
``Orbit`` (:mod:`wsim.engine_ref.orbits`), at every instant it is asked for. Nothing is integrated
from one instant to the next, so a run that resumes from a checkpoint finds every satellite where
it was, and a satellite is built whether or not anyone on the ground can see it.

What is the engine's own here, and each part kept apart from the adjudication of a packet
(ADR-0015, "Three milestones"):

* :class:`OrbitMobility` is built for each ``Satellite Node`` from the satellite it claims
  (:func:`orbit_mobility`).
* What a node on the ground observes of the satellites it may use — the elevation, the slant
  range, the one-way delay, the signed ``Carrier Doppler Shift``, whether it is visible, the
  ``Beam`` of the satellite it stands in and the power it receives on the downlink — is in the
  node's view for a ``Control Policy Plugin`` to read (:meth:`SatelliteGeometry.node_view`), and
  what it observes of the satellites it is linked to is traced against time at every refresh of
  the coupling (:meth:`SatelliteGeometry.sample`), which is how the curves of an experiment are
  written. The satellites observed are the linked ones and, beyond them, the ones visible from
  the node, found by the rule in "Which satellites are observed" below.
* A satellite has ``beam_count`` ``Beam`` s that move with it (:mod:`wsim.engine_ref.beams`); the
  beam a terminal stands in follows from its place, and its passage from one beam to the next is
  a ``Cell Handover`` by beam — counted and traced on its own, apart from a ``Satellite
  Handover``, which a ``Control Policy Plugin`` decides by writing ``routing.next_hop`` on the
  terminal (:func:`note_route_change` in :mod:`wsim.engine_ref.measurements`). An interface of the
  satellite that schedules ``mac.prb_ofdma.v1`` keeps a budget of ``Physical Resource Block`` s
  for each beam when its beams serve the links it carries, and the one cell of any interface
  otherwise (:data:`wsim.engine_ref.prb.LINKS_OUTSIDE_THE_BEAMS`).
* Whether each terminal had service — a serving satellite it can see, with one of its beams over
  it — is kept over the run, and with the two counts of handovers goes into the run's results
  (:func:`terminal_service_records`).
* A satellite enters the ``Interference Coupling`` only while a node on the ground can see it
  (:class:`SatelliteChannelAuthority`). That is a cut by geometry — the Earth stands between the
  two or it does not — and never by the ``Logical Link`` graph: a satellite above the horizon is
  judged by the pruning rules like any transmitter, and one below it is geometry alone.

Which satellites are observed
-----------------------------

A policy of handover needs the candidates beyond the satellite of the moment, and a scenario may
declare a whole shell of satellites as nodes: 4,408 satellites under 200 terminals are not to be
examined pairwise ten times a second. The rule keeps the work where the geometry is:

1. The ground nodes are filed in cells of a grid over the Earth, half a degree of latitude by half
   a degree of longitude — about 55 km at the park. Once per sampling instant and per cell, the
   sky is scanned: every satellite's elevation from the centre of the cell is computed at once,
   and those standing within ``CANDIDATE_MARGIN_DEG`` of the constellation's minimum elevation —
   below it as well as above, so that no node at the rim of the cell misses a satellite the
   centre does not see — are the cell's candidates. The cost of this step is one per satellite
   per cell, whatever the number of nodes in the cell; the park's 200 terminals lie in one.
2. A node's candidates are its cell's candidates together with the satellites it is linked to,
   which are observed whether or not they are visible. Each of those is observed exactly, from
   the node's own place.

So the pairs examined per instant are at most (cells × satellites) + Σ over nodes of (linked +
candidates), and not nodes × satellites. :attr:`SatelliteGeometry.sky_scans` and
:attr:`SatelliteGeometry.pair_samples` count the two, for a test and for a budget.

Nothing here reads a clock or draws a random number: every quantity is a function of the run's
state at one virtual time.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, NamedTuple

import numpy as np
import numpy.typing as npt
from pydantic import Field, ValidationError

from wsim.compute.backend import ComputeBackend, resolve_backend
from wsim.contracts import (
    CapabilityMismatchError,
    FrozenModel,
    SchemaValidationError,
)
from wsim.contracts.constellation import PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG, Constellation
from wsim.contracts.models import GroundOrigin, HeterogeneousNodeSpec, TerminalServiceRecord
from wsim.engine_ref.beams import (
    BeamLayout,
    BeamPosition,
    layout_of,
    nearest_tabulated_orbit,
    satellite_axes,
    uv_coordinates,
)
from wsim.engine_ref.channel import ChannelAuthority
from wsim.engine_ref.dual_graph import CouplingSnapshot
from wsim.engine_ref.ntn_channel import (
    BAND_FREQUENCIES,
    PayloadParameters,
    SatelliteParameterSet,
    TerminalKind,
    TerminalParameters,
    atmospheric_gas_attenuation_db,
    ionospheric_scintillation_db,
    payload_parameters,
    terminal_parameters,
    tropospheric_scintillation_db,
)
from wsim.engine_ref.ntn_timing import measures_of
from wsim.engine_ref.orbits import (
    EARTH_RADIUS_M,
    SatelliteState,
    carrier_doppler_shift_hz,
    ground_position_m,
    initial_phase_deg,
    line_of_sight_is_clear,
    local_axes,
    one_way_delay_s,
    plane_raan_deg,
)
from wsim.engine_ref.physics import NDArrayF
from wsim.engine_ref.prb import LINKS_OUTSIDE_THE_BEAMS
from wsim.engine_ref.primitives import OrbitMobility

if TYPE_CHECKING:
    from wsim.compute.kernels.orbit_visibility import OrbitArrays
    from wsim.engine_ref.world import SimulationWorld

__all__ = [
    "BEAM_HANDOVER_EVENT",
    "CANDIDATE_MARGIN_DEG",
    "GEOMETRY_EVENT",
    "SATELLITE_HANDOVER_EVENT",
    "SCAN_CELL_DEG",
    "BeamHandoverRecord",
    "SatelliteChannelAuthority",
    "SatelliteGeometry",
    "SatelliteHandoverRecord",
    "SatelliteLink",
    "SamplingBudget",
    "ServiceState",
    "channel_authority",
    "ground_origin_of",
    "on_geometry_sample",
    "orbit_mobility",
    "received_power_dbm",
]

#: ``event_kind`` of the engine event that carries what one node on the ground observes of one
#: satellite at one instant.
GEOMETRY_EVENT = "satellite_geometry"
#: ``event_kind`` of the engine event that carries one terminal's passage from one ``Beam`` of a
#: satellite to the next: a ``Cell Handover`` by beam.
BEAM_HANDOVER_EVENT = "beam_handover"
#: ``event_kind`` of the engine event that carries one ``Satellite Handover``.
SATELLITE_HANDOVER_EVENT = "satellite_handover"

#: The side of a cell of the grid over which the sky is scanned, in degrees of latitude and of
#: longitude: about 55 km at the park's latitude.
SCAN_CELL_DEG = 0.5
#: How far below the constellation's minimum elevation a satellite may stand at the centre of a
#: cell and still be a candidate of every node in it. From the centre of a cell to its far corner
#: is about 39 km, over which the elevation of a satellite at 550 km changes by less than 0.6°
#: near the horizon, and less the higher the satellite.
CANDIDATE_MARGIN_DEG = 2.0

#: The names of the observables, as the manifest declares them, and the key of the same quantity
#: in the payload of a :data:`GEOMETRY_EVENT`.
OBSERVABLES: dict[str, str] = {
    "satellite_elevation_deg": "elevation_deg",
    "satellite_slant_range_m": "slant_range_m",
    "satellite_one_way_delay_s": "one_way_delay_s",
    "satellite_carrier_doppler_shift_hz": "carrier_doppler_shift_hz",
    "satellite_visible": "visible",
    "satellite_rx_power_dbm": "rx_power_dbm",
    "satellite_beam_index": "beam_index",
}

#: An elevation at the mask is visible: this absorbs the rounding of a floating-point sum.
_AT_MASK_TOLERANCE_DEG = 1e-9


# ---------------------------------------------------------------------------
# Built
# ---------------------------------------------------------------------------


def ground_origin_of(spec: Any) -> tuple[float, float]:
    """Where the origin of ``spec``'s positions stands on Earth, as ``(latitude, longitude)`` in
    degrees: what the scenario says, or the assumed place of the park when it says nothing."""
    origin: GroundOrigin | None = spec.ground_origin
    if origin is None:
        return PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG
    return origin.latitude_deg, origin.longitude_deg


def orbit_mobility(
    node_id: str,
    node: HeterogeneousNodeSpec,
    constellation: Constellation | None,
    origin: tuple[float, float],
) -> OrbitMobility:
    """The mobility of the ``Satellite Node`` ``node``: the satellite it claims, on its orbit.

    The compiler has already checked that the claim names a satellite the constellation has
    (:func:`wsim.compiler.semantics.check_satellites`); what is checked again here is that the
    world was given a constellation to build the satellite from, which is what a plan carries.
    """
    if constellation is None:
        raise CapabilityMismatchError(
            f"Satellite Node '{node_id}' cannot be built: the BuildPlan carries no Constellation,"
            " and a satellite's place follows from the constellation it claims a satellite of",
            details={"node_id": node_id, "reason": "plan_without_constellation"},
        )
    orbit = node.orbit
    if orbit is None:
        raise CapabilityMismatchError(
            f"Satellite Node '{node_id}' claims no satellite of constellation"
            f" '{constellation.ref}'",
            details={"node_id": node_id, "constellation_ref": constellation.ref},
        )
    shell = next((item for item in constellation.shells if item.shell_id == orbit.shell_id), None)
    if shell is None:
        raise CapabilityMismatchError(
            f"Satellite Node '{node_id}' claims a satellite of orbital shell '{orbit.shell_id}',"
            f" which constellation '{constellation.ref}' does not have",
            details={"node_id": node_id, "shell_id": orbit.shell_id},
        )
    return OrbitMobility(
        shell=shell,
        plane_index=orbit.plane_index,
        satellite_index=orbit.satellite_index,
        latitude_deg=origin[0],
        longitude_deg=origin[1],
    )


# ---------------------------------------------------------------------------
# What the ground observes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SatelliteLink:
    """A ``Logical Link`` that joins a node on the ground to a ``Satellite Node``.

    ``carrier_hz`` is the carrier of the ground node's Radio Interface on the link: the ``Carrier
    Doppler Shift`` of a terminal's view is the shift of the carrier it transmits and receives on.
    """

    ground_node_id: str
    ground_interface_id: str
    satellite_node_id: str
    carrier_hz: float


class SamplingBudget(NamedTuple):
    """What a run has spent on observing the satellites, by the rule the module sets out:
    ``sky_scans`` is the number of satellite elevations the scans of the sky have computed, and
    ``pair_samples`` the number of (node, satellite) pairs observed exactly."""

    sky_scans: int
    pair_samples: int


@dataclass
class ServiceState:
    """What the run remembers of one node on the ground that is linked to a satellite.

    The two counts and the two sums of seconds cover the whole run, across a checkpoint; the
    rest says where the node stood at the sampling instant last taken, so that the interval to the
    next one is counted on the right side.
    """

    beam_index: int | None = None
    """The ``Beam`` of the node's serving satellite it stood in at the last sample, if any."""
    served: bool | None = None
    """Whether the node had service at the last sample: a serving satellite it can see, with a
    beam over it."""
    sampled_at_s: float = -1.0
    """The instant of the last sample; negative before the first."""
    served_s: float = 0.0
    unserved_s: float = 0.0
    beam_handover_count: int = 0
    satellite_handover_count: int = 0


class ServiceStateTable(FrozenModel):
    """What a checkpoint keeps of the run's memory of one node on the ground: a
    :class:`ServiceState` as plain data. It is read back with the same checks wherever it is
    read, so a number that is not finite, a negative count or a field that is not declared refuses
    the checkpoint."""

    beam_index: int | None = Field(default=None, ge=0)
    served: bool | None = None
    sampled_at_s: float = Field(default=-1.0, allow_inf_nan=False)
    served_s: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    unserved_s: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    beam_handover_count: int = Field(default=0, ge=0)
    satellite_handover_count: int = Field(default=0, ge=0)


@dataclass(frozen=True)
class Observation:
    """What one node on the ground sees of one satellite at one instant."""

    satellite_node_id: str
    elevation_deg: float
    azimuth_deg: float
    slant_range_m: float
    range_rate_mps: float
    one_way_delay_s: float
    carrier_doppler_shift_hz: float
    visible: bool
    beam: BeamPosition | None
    rx_power_dbm: float | None

    def payload(self) -> dict[str, Any]:
        """As the payload of a :data:`GEOMETRY_EVENT`."""
        return {
            "satellite_node_id": self.satellite_node_id,
            "elevation_deg": self.elevation_deg,
            "azimuth_deg": self.azimuth_deg,
            "slant_range_m": self.slant_range_m,
            "range_rate_mps": self.range_rate_mps,
            "one_way_delay_s": self.one_way_delay_s,
            "carrier_doppler_shift_hz": self.carrier_doppler_shift_hz,
            "visible": self.visible,
            "rx_power_dbm": self.rx_power_dbm,
            "beam_index": None if self.beam is None else self.beam.index,
        }

    def value(self, key: str) -> Any:
        """The value of one observable, by its key in :data:`OBSERVABLES`."""
        if key == "beam_index":
            return None if self.beam is None else self.beam.index
        return getattr(self, key)


@dataclass(frozen=True)
class BeamHandoverRecord:
    """One ``Cell Handover`` by beam: a terminal's passage from one ``Beam`` of a satellite to the
    next, as its beams sweep over it."""

    sim_time_s: float
    node_id: str
    satellite_node_id: str
    previous_beam_index: int
    target_beam_index: int


@dataclass(frozen=True)
class SatelliteHandoverRecord:
    """One ``Satellite Handover``: a terminal's service passing from one ``Satellite Node`` to
    another, as a ``Control Policy Plugin`` decided."""

    sim_time_s: float
    node_id: str
    previous_satellite_node_id: str | None
    target_satellite_node_id: str
    reason: str = ""


def received_power_dbm(
    *,
    eirp_density_dbw_per_mhz: float,
    bandwidth_hz: float,
    downlink_hz: float,
    terminal_rx_gain_db: float,
    slant_range_m: float,
    elevation_deg: float,
    latitude_deg: float,
    beam_gain_db: float = 0.0,
) -> float:
    """The power a terminal receives on the downlink from a satellite's beam, in dBm, under a clear
    sky and in line of sight, by the functions of :mod:`wsim.engine_ref.ntn_channel`.

    The satellite emits in the beam the terminal stands in the EIRP density of TR 38.821 Tables
    6.1.1.1-1 and 6.1.1.1-2 — per beam, and holding the gain of the satellite's antenna, as an EIRP
    does — over the channel the terminal receives in. ``beam_gain_db`` is the gain of the beam
    towards the terminal *about its greatest gain*, by the antenna pattern of TR 38.811 clause
    6.4.1: nothing at the axis of the beam, about 3 dB less at a corner of its cell. The gain of
    the satellite's antenna is in the EIRP density and is not added a second time. The terminal's
    own antenna gain is added; the free space loss at the slant range, the attenuation of the gases
    and the scintillations at the elevation — the ionosphere in S band, the troposphere elsewhere,
    as the link budget of TR 38.821 Table 6.1.3.3-1 takes them — are taken. No shadowing is drawn:
    this is the median figure a policy compares candidates by, the one
    :func:`~wsim.engine_ref.ntn_channel.calibration_link_budget` gives the terminal at the axis of
    a beam under a clear sky.
    """
    eirp_dbm = eirp_density_dbw_per_mhz + 10.0 * math.log10(bandwidth_hz / 1e6) + 30.0
    frequency_hz = downlink_hz
    if frequency_hz < 6e9:
        scintillation_db = ionospheric_scintillation_db(frequency_hz, latitude_deg=latitude_deg)
    else:
        scintillation_db = tropospheric_scintillation_db(frequency_hz, elevation_deg)
    loss_db = (
        32.45
        + 20.0 * math.log10(frequency_hz / 1e9)
        + 20.0 * math.log10(slant_range_m)
        + atmospheric_gas_attenuation_db(frequency_hz, elevation_deg)
        + scintillation_db
    )
    return eirp_dbm + beam_gain_db + terminal_rx_gain_db - loss_db


class SatelliteGeometry:
    """The satellites of one world, their beams, and what each node on the ground observes of
    them.

    The pairs observed are those a ``Logical Link`` joins, in either direction, and — for a node on
    the ground — the satellites visible from it, found by the rule the module sets out. Which of
    them a ``Satellite Handover`` may choose among is the policy's to say; a target must be one
    the node is linked to, as its next hop must be.

    The satellites are placed, and the sight of the ground and between satellites judged, by the
    kernel of :mod:`wsim.compute.kernels.orbit_visibility`, all of them at once and in chunks. The
    kernel computes with ``backend`` where one is given, and otherwise with the compute backend of
    the host (:func:`wsim.compute.resolve_backend`): NumPy on a host without NVIDIA CUDA, which
    imports no PyTorch to scan the sky. The host is asked the first time the kernel is to compute,
    and once: a world without satellites never asks.
    """

    def __init__(self, world: SimulationWorld, backend: ComputeBackend | None = None) -> None:
        self._world = world
        self._origin = ground_origin_of(world.scenario)
        self._east, self._north, self._up = local_axes(*self._origin)
        self._origin_m = ground_position_m(*self._origin)
        constellation = world.plan.constellation
        self._min_elevation_deg = 10.0 if constellation is None else constellation.min_elevation_deg
        self._satellites: dict[str, OrbitMobility] = {
            node_id: node.mobility
            for node_id, node in sorted(world.nodes.items())
            if isinstance(node.mobility, OrbitMobility)
        }
        self._altitudes_km: dict[str, float] = {
            node_id: mobility.shell.altitude_km for node_id, mobility in self._satellites.items()
        }
        #: The satellites by id, and the row each has among them.
        self._satellite_ids: tuple[str, ...] = tuple(sorted(self._satellites))
        self._satellite_rows: dict[str, int] = {
            node_id: row for row, node_id in enumerate(self._satellite_ids)
        }
        #: The four numbers of each satellite's ``Orbit``, read once from its ``Orbital Shell``:
        #: the kernel places every satellite of an instant from them, together.
        self._orbits: OrbitArrays = self._orbits_of_the_satellites()
        #: Where the kernel last placed the satellites, with the instant: one computation of the
        #: places serves every scan of the sky and every cut of the coupling made at that instant.
        self._placed: tuple[float, npt.NDArray[np.float64]] | None = None
        #: What the kernel computes with: the compute backend given, or else the host's own,
        #: looked for the first time the kernel is to compute with it.
        self._backend: ComputeBackend | None = backend
        self._constellation = constellation
        self._layouts: dict[float, BeamLayout | None] = {}
        # The links are read the first time they are needed, and not here: a world builds its
        # nodes before it builds its links, and this is made between the two.
        self._links: dict[str, tuple[SatelliteLink, ...]] | None = None
        self._ground_ids: tuple[str, ...] | None = None
        #: What the run remembers of each node on the ground linked to a satellite.
        self._service: dict[str, ServiceState] = {}
        #: ``Cell Handover`` s by beam and ``Satellite Handover`` s since the run started or was
        #: resumed, in virtual-time order.
        self.beam_handovers: list[BeamHandoverRecord] = []
        self.satellite_handovers: list[SatelliteHandoverRecord] = []
        #: How many satellite elevations the scans of the sky have computed, and how many
        #: (node, satellite) pairs have been observed exactly: the two costs of the rule above.
        self.sky_scans = 0
        self.pair_samples = 0
        self._scans: dict[tuple[int, int], tuple[float, tuple[str, ...]]] = {}
        self._axes: dict[str, tuple[float, tuple[NDArrayF, NDArrayF, NDArrayF]]] = {}
        self._payloads: dict[str, PayloadParameters] = {}
        self._terminal: TerminalParameters | None = None

    def _read_links(self) -> None:
        """Index, by ground node, the links that join it to a satellite and that the satellite's
        beams carry — its ``Service Link`` s, through which the node is served — and give each of a
        satellite's scheduling interfaces its cells: a budget of blocks for each beam when its beams
        serve the links the interface carries, and the one cell of any interface otherwise.

        A link the beams do not carry (:data:`LINKS_OUTSIDE_THE_BEAMS`) joins a ``Feeder Station``
        or another satellite to the satellite. Such a node is not served through the beams, is not
        observed or measured as a terminal, and its link is granted the interface's own cell."""
        if self._links is not None:
            return
        world = self._world
        links: dict[str, dict[str, SatelliteLink]] = {}
        served_by_beams: set[tuple[str, str]] = set()
        for link in sorted(world.logical.links.values(), key=lambda item: item.link_id):
            carried = link.link_role not in LINKS_OUTSIDE_THE_BEAMS
            for ground_id, ground_interface, satellite_id, satellite_interface in (
                (link.src_node_id, link.src_interface_id, link.dst_node_id, link.dst_interface_id),
                (link.dst_node_id, link.dst_interface_id, link.src_node_id, link.src_interface_id),
            ):
                if satellite_id not in self._satellites or ground_id in self._satellites:
                    continue
                if not carried:
                    continue
                served_by_beams.add((satellite_id, satellite_interface))
                interface = world.interface((ground_id, ground_interface))
                links.setdefault(ground_id, {}).setdefault(
                    satellite_id,
                    SatelliteLink(
                        ground_node_id=ground_id,
                        ground_interface_id=ground_interface,
                        satellite_node_id=satellite_id,
                        carrier_hz=interface.center_freq_hz,
                    ),
                )
        self._links = {
            node_id: tuple(sorted(by_id.values(), key=lambda item: item.satellite_node_id))
            for node_id, by_id in links.items()
        }
        self._ground_ids = tuple(sorted(links))
        for satellite_id in self._satellites:
            for interface in world.nodes[satellite_id].interfaces.values():
                if interface.prb is not None:
                    key = (satellite_id, interface.interface_id)
                    interface.prb.cells = self.beam_count if key in served_by_beams else 1

    @property
    def has_satellites(self) -> bool:
        """True when the world holds a ``Satellite Node``."""
        return bool(self._satellites)

    @property
    def is_sampled(self) -> bool:
        """True while there is a node on the ground linked to a satellite."""
        self._read_links()
        assert self._ground_ids is not None
        return bool(self._ground_ids)

    @property
    def beam_count(self) -> int:
        """How many beams each satellite has."""
        return self._constellation.beam_count if self._constellation is not None else 1

    def links_of(self, node_id: str) -> tuple[SatelliteLink, ...]:
        """The links that join ``node_id`` to a satellite, by satellite id."""
        self._read_links()
        assert self._links is not None
        return self._links.get(node_id, ())

    def service_state(self, node_id: str) -> ServiceState:
        """What the run remembers of the ground node ``node_id``."""
        return self._service.setdefault(node_id, ServiceState())

    def satellite_state(self, satellite_id: str, at_s: float) -> SatelliteState:
        return self._satellites[satellite_id].state_at(at_s)

    def altitude_of(self, satellite_id: str) -> float:
        """The altitude above the ground of ``satellite_id``'s orbital shell, in kilometres."""
        return self._altitudes_km[satellite_id]

    def ground_position_m(self, node_id: str, at_s: float) -> npt.NDArray[np.float64]:
        """Where the node ``node_id`` stands in the frame fixed to the Earth at ``at_s``: the
        origin of the scenario's positions carried by the node's ``position_m`` in the frame of
        that place."""
        node = self._world.nodes[node_id]
        east, north, up = node.position_at(at_s)
        return np.asarray(
            self._origin_m + east * self._east + north * self._north + up * self._up,
            dtype=np.float64,
        )

    def ground_velocity_mps(self, node_id: str, at_s: float) -> npt.NDArray[np.float64]:
        """How the node ``node_id`` moves, in the frame fixed to the Earth."""
        east, north, up = self._world.nodes[node_id].velocity_at(at_s)
        return np.asarray(east * self._east + north * self._north + up * self._up, dtype=np.float64)

    def latitude_longitude(self, node_id: str, at_s: float) -> tuple[float, float]:
        """Where the node ``node_id`` stands on Earth at ``at_s``, as ``(latitude, longitude)``
        in degrees."""
        return self._to_lat_lon(self.ground_position_m(node_id, at_s))

    # -- the beams ---------------------------------------------------------------

    def layout_of(self, satellite_id: str) -> BeamLayout | None:
        """The beams of ``satellite_id`` as its shell and the constellation lay them out; ``None``
        when the world was built without a constellation, which no satellite can be."""
        if self._constellation is None:
            return None
        altitude_km = self._altitudes_km[satellite_id]
        if altitude_km not in self._layouts:
            self._layouts[altitude_km] = layout_of(
                self._constellation, altitude_km, band=self._constellation.service_band
            )
        return self._layouts[altitude_km]

    def payload_of(self, satellite_id: str) -> PayloadParameters:
        """The antenna parameters of ``satellite_id``'s beams, per beam, as TR 38.821 tabulates
        them for the set and orbit the constellation names."""
        constellation = self._constellation
        assert constellation is not None
        orbit = constellation.antenna_orbit or nearest_tabulated_orbit(
            self._altitudes_km[satellite_id]
        )
        return payload_parameters(
            SatelliteParameterSet(constellation.antenna_parameter_set),
            orbit,
            constellation.service_band,
        )

    def axes_of(self, satellite_id: str, at_s: float) -> tuple[NDArrayF, NDArrayF, NDArrayF]:
        """The axes of ``satellite_id``'s UV plane at ``at_s``, kept for the instant: every node
        observed at the same instant sees the satellite in the same frame."""
        cached = self._axes.get(satellite_id)
        if cached is not None and cached[0] == at_s:
            return cached[1]
        axes = satellite_axes(self.satellite_state(satellite_id, at_s))
        if self._axes and next(iter(self._axes.values()))[0] != at_s:
            self._axes.clear()
        self._axes[satellite_id] = (at_s, axes)
        return axes

    def beam_of(self, satellite_id: str, ground_node_id: str, at_s: float) -> BeamPosition | None:
        """The ``Beam`` of ``satellite_id`` whose cell holds the node ``ground_node_id`` at
        ``at_s``; ``None`` when the node stands in none of its beams."""
        layout = self.layout_of(satellite_id)
        if layout is None:
            return None
        position = self.satellite_state(satellite_id, at_s).position_m
        ground = self.ground_position_m(ground_node_id, at_s)
        if not _is_above_the_horizon(position, ground):
            return None  # the Earth is between the two: a beam cannot hold the node
        axes = self.axes_of(satellite_id, at_s)
        u, v = uv_coordinates(position, axes, ground)
        return layout.beam_at(float(u), float(v))

    def serving_satellite(self, node_id: str) -> str | None:
        """The ``Satellite Node`` that serves the ground node ``node_id``: the one a
        ``routing.next_hop`` override on the node names and a ``Logical Link`` joins it to, or,
        without one, the first satellite its links name. ``None`` when it is linked to none."""
        node = self._world.nodes[node_id]
        linked = tuple(link.satellite_node_id for link in self.links_of(node_id))
        for destination in ("*", *sorted(key for key in node.next_hop_overrides if key != "*")):
            next_hop = node.next_hop_overrides.get(destination)
            if next_hop in linked:
                return next_hop
        return linked[0] if linked else None

    def sampling_budget(self) -> SamplingBudget:
        """The two costs of the rule above, as the run stands."""
        return SamplingBudget(sky_scans=self.sky_scans, pair_samples=self.pair_samples)

    # -- the rule: which satellites are observed ----------------------------------

    @staticmethod
    def _to_lat_lon(position_m: npt.NDArray[np.float64]) -> tuple[float, float]:
        radius = float(np.linalg.norm(position_m))
        return (
            math.degrees(math.asin(float(position_m[2]) / radius)),
            math.degrees(math.atan2(float(position_m[1]), float(position_m[0]))),
        )

    def _cell_of(self, position_m: npt.NDArray[np.float64]) -> tuple[int, int]:
        latitude, longitude = self._to_lat_lon(position_m)
        return (
            math.floor(latitude / SCAN_CELL_DEG),
            math.floor(longitude / SCAN_CELL_DEG),
        )

    def _orbits_of_the_satellites(self) -> OrbitArrays:
        """The ``Orbit`` of every satellite as the kernel takes them, in the order of
        :attr:`_satellite_ids`: where a satellite stands at the start follows from the numbers of
        its ``Orbital Shell`` alone, and is read here once and not at every scan of the sky.

        The kernel is imported where it is first used, and not with the module's other imports:
        it reads the constants of the orbits from this package, so importing it here at the top
        would lead back to this module before it had finished loading whenever the kernel is
        imported first.
        """
        from wsim.compute.kernels.orbit_visibility import OrbitArrays

        orbits = [self._satellites[node_id] for node_id in self._satellite_ids]
        return OrbitArrays(
            altitude_m=np.array([orbit.shell.altitude_km * 1000.0 for orbit in orbits]),
            inclination_deg=np.array([orbit.shell.inclination_deg for orbit in orbits]),
            raan_deg=np.array([plane_raan_deg(orbit.shell, orbit.plane_index) for orbit in orbits]),
            phase_deg=np.array(
                [
                    initial_phase_deg(orbit.shell, orbit.plane_index, orbit.satellite_index)
                    for orbit in orbits
                ]
            ),
        )

    def _places_at(self, at_s: float) -> npt.NDArray[np.float64]:
        """Where every satellite stands at ``at_s``, by its row: computed by the kernel once for
        an instant, and kept until another instant is asked for."""
        placed = self._placed
        if placed is None or placed[0] != at_s:
            from wsim.compute.kernels.orbit_visibility import compute_walker_positions

            if self._backend is None:
                self._backend = resolve_backend()
            placed = (
                at_s,
                compute_walker_positions(self._orbits, at_s, backend=self._backend)[0],
            )
            self._placed = placed
        return placed[1]

    def _cell_candidates(self, cell: tuple[int, int], at_s: float) -> tuple[str, ...]:
        """The satellites that may be visible from anywhere in ``cell`` at ``at_s``, found by one
        scan of the sky from the centre of the cell."""
        cached = self._scans.get(cell)
        if cached is not None and cached[0] == at_s:
            return cached[1]
        if self._scans and next(iter(self._scans.values()))[0] != at_s:
            self._scans.clear()  # the scans of the instant before are of no use now
        from wsim.compute.kernels.orbit_visibility import compute_visibility_matrix

        latitude = (cell[0] + 0.5) * SCAN_CELL_DEG
        longitude = (cell[1] + 0.5) * SCAN_CELL_DEG
        elevation = compute_visibility_matrix(
            ground_position_m(latitude, longitude)[None, :],
            self._places_at(at_s),
            min_elevation_deg=self._min_elevation_deg - CANDIDATE_MARGIN_DEG,
            backend=self._backend,
        ).elevation_deg[0]
        self.sky_scans += len(self._satellite_ids)
        found = tuple(
            satellite_id
            for satellite_id, value in zip(self._satellite_ids, elevation, strict=True)
            if value >= self._min_elevation_deg - CANDIDATE_MARGIN_DEG
        )
        self._scans[cell] = (at_s, found)
        return found

    def candidates_of(self, node_id: str, at_s: float) -> tuple[str, ...]:
        """The satellites ``node_id`` observes at ``at_s``: those it is linked to, and the
        candidates of the cell of the grid it stands in, by satellite id."""
        self._read_links()
        linked = {link.satellite_node_id for link in self.links_of(node_id)}
        cell = self._cell_of(self.ground_position_m(node_id, at_s))
        return tuple(sorted(linked | set(self._cell_candidates(cell, at_s))))

    # -- observing ----------------------------------------------------------------

    def _carrier_hz(self, node_id: str) -> tuple[float, float]:
        """``(centre frequency, bandwidth)`` of the ground node's Radio Interface on its first link
        to a satellite."""
        links = self.links_of(node_id)
        if not links:
            return (0.0, 0.0)
        interface = self._world.interface((node_id, links[0].ground_interface_id))
        return interface.center_freq_hz, interface.bandwidth_hz

    def observe(self, ground_node_id: str, satellite_id: str, at_s: float) -> Observation:
        """What the ground node ``ground_node_id`` sees of ``satellite_id`` at ``at_s``.

        The pair is one of :attr:`pair_samples`: this is the observation of a sampling instant or of
        a view, which is what the rule above costs. Whether a satellite is visible from a node, as
        a departure over a ``Transparent Payload`` asks under a propagation model other than the
        channel of TR 38.811, is :meth:`is_visible`, which costs the budget nothing.
        """
        self.pair_samples += 1
        return self.observation_of(ground_node_id, satellite_id, at_s)

    def observation_of(self, ground_node_id: str, satellite_id: str, at_s: float) -> Observation:
        """What the ground node ``ground_node_id`` sees of ``satellite_id`` at ``at_s``, counted
        nowhere."""
        self._read_links()
        state = self.satellite_state(satellite_id, at_s)
        ground = self.ground_position_m(ground_node_id, at_s)
        offset = state.position_m - ground
        slant_range = float(np.linalg.norm(offset))
        closing = state.velocity_mps - self.ground_velocity_mps(ground_node_id, at_s)
        range_rate = float(offset @ closing) / slant_range
        up = ground / float(np.linalg.norm(ground))
        elevation = math.degrees(math.asin(float(np.clip(offset @ up / slant_range, -1.0, 1.0))))
        # Above the horizon the Earth never stands between a node and a satellite; below it the
        # segment is looked at as it always was, for the curves of a pass.
        in_sight = elevation >= 0.0 or _segment_is_clear(ground, state.position_m)
        layout = self.layout_of(satellite_id)
        beam: BeamPosition | None = None
        if layout is not None and elevation >= 0.0:
            u, v = uv_coordinates(state.position_m, self.axes_of(satellite_id, at_s), ground)
            beam = layout.beam_at(float(u), float(v))
        carrier_hz, bandwidth_hz = self._carrier_hz(ground_node_id)
        power: float | None = None
        if beam is not None and self._constellation is not None and bandwidth_hz > 0.0:
            payload = self._payloads.get(satellite_id)
            if payload is None:
                payload = self._payloads[satellite_id] = self.payload_of(satellite_id)
            if self._terminal is None:
                self._terminal = terminal_parameters(
                    TerminalKind(self._constellation.terminal_in(self._constellation.service_band))
                )
            power = received_power_dbm(
                eirp_density_dbw_per_mhz=payload.eirp_density_dbw_per_mhz,
                bandwidth_hz=bandwidth_hz,
                # The EIRP density holds the beam's greatest gain: what the beam adds off its
                # axis is its pattern about that gain.
                beam_gain_db=beam.gain_db - payload.tx_max_gain_db,
                downlink_hz=BAND_FREQUENCIES[self._constellation.service_band].downlink_hz,
                terminal_rx_gain_db=self._terminal.rx_gain_db(
                    BAND_FREQUENCIES[self._constellation.service_band].downlink_hz
                ),
                slant_range_m=slant_range,
                elevation_deg=elevation,
                latitude_deg=self._to_lat_lon(ground)[0],
            )
        links = {link.satellite_node_id: link for link in self.links_of(ground_node_id)}
        link = links.get(satellite_id)
        if link is not None:
            carrier_hz = link.carrier_hz
        return Observation(
            satellite_node_id=satellite_id,
            elevation_deg=elevation,
            azimuth_deg=math.degrees(
                math.atan2(float(offset @ self._east), float(offset @ self._north))
            )
            % 360.0,
            slant_range_m=slant_range,
            range_rate_mps=range_rate,
            one_way_delay_s=float(one_way_delay_s(slant_range)),
            carrier_doppler_shift_hz=float(carrier_doppler_shift_hz(range_rate, carrier_hz)),
            visible=bool(
                in_sight and elevation >= self._min_elevation_deg - _AT_MASK_TOLERANCE_DEG
            ),
            beam=beam,
            rx_power_dbm=power,
        )

    def is_visible(self, ground_node_id: str, satellite_id: str, at_s: float) -> bool:
        """Whether ``satellite_id`` is visible from the ground node ``ground_node_id`` at ``at_s``:
        what :meth:`observe` says of it, and none of the cost of a sample of the budget.

        A leg of a radio path over a ``Transparent Payload`` is asked this at every departure of a
        packet, under a propagation model other than the channel of TR 38.811
        (:meth:`wsim.engine_ref.channel.ChannelAuthority.leg_is_up`). That is no sampling instant
        and no view a policy reads, so the rule above is not charged for it."""
        return self.observation_of(ground_node_id, satellite_id, at_s).visible

    def node_view(self, owners: set[str]) -> dict[str, Any]:
        """The satellite observables of a view whose nodes are ``owners``, each by satellite id.

        A view of several nodes reports, of a satellite more than one of them observes, the
        geometry of the first of them in id order. A view of a satellite, or of nodes linked to no
        satellite, carries none of them. Besides the observables by satellite, a view of one node
        says which satellite serves it and how many ``Cell Handover`` s by beam and ``Satellite
        Handover`` s it has had.
        """
        self._read_links()
        assert self._links is not None and self._ground_ids is not None
        observed: dict[str, dict[str, Observation]] = {}
        for node_id in sorted(owners):
            if node_id in self._satellites or not self.links_of(node_id):
                continue
            now = self._world.now
            for satellite_id in self.candidates_of(node_id, now):
                observed.setdefault(satellite_id, {}).setdefault(
                    node_id, self.observe(node_id, satellite_id, now)
                )
        if not observed:
            return {}
        seen = {
            satellite_id: next(iter(by_ground.values()))
            for satellite_id, by_ground in observed.items()
        }
        view: dict[str, Any] = {
            name: {
                satellite_id: observation.value(key)
                for satellite_id, observation in seen.items()
                if observation.value(key) is not None
            }
            for name, key in OBSERVABLES.items()
        }
        routing = self._world.satellite_routing
        if routing is not None:
            # The rule of routing of a Regenerative Payload, read for each satellite the node is
            # linked to: how many Inter-Satellite Links its best route to a Feeder Station crosses
            # and the time a signal takes over it. A satellite that reaches none is left out.
            hops: dict[str, int] = {}
            delay: dict[str, float] = {}
            for node_id in sorted(owners):
                for link in self.links_of(node_id):
                    satellite_id = link.satellite_node_id
                    count = routing.hops_to_feeder(satellite_id)
                    if satellite_id in hops or count is None:
                        continue
                    hops[satellite_id] = count
                    delay[satellite_id] = routing.route_delay_s(satellite_id) or 0.0
            view["satellite_feeder_hops"] = hops
            view["satellite_route_delay_s"] = delay
        if len(owners) == 1:
            node_id = next(iter(owners))
            state = self.service_state(node_id)
            view["serving_satellite_node_id"] = self.serving_satellite(node_id)
            view["beam_handover_count"] = state.beam_handover_count
            view["satellite_handover_count"] = state.satellite_handover_count
        return view

    def sample(self) -> list[tuple[str, dict[str, Any]]]:
        """Take the sampling instant: observe every node on the ground linked to a satellite, keep
        its service and its beam, trace what it sees of the satellites it is linked to and of the
        one that serves it.

        Returns the traced ``(target id, payload)`` in node and satellite order: one
        :data:`GEOMETRY_EVENT` each. Between two instants the node is taken to have had the service
        it had at the earlier one, so the seconds of service and of no service are counted.

        A node has service when the satellite serving it is in sight of it and one of its beams
        holds it: that is when the satellite's scheduler grants the node blocks and the node
        receives its power. A satellite in sight of a node that stands in none of its beams gives
        it neither, and the node has no service, however long the satellite stays visible.
        """
        self._read_links()
        assert self._ground_ids is not None
        now = self._world.now
        traced: list[tuple[str, dict[str, Any]]] = []
        for node_id in self._ground_ids:
            state = self.service_state(node_id)
            observations = {
                satellite_id: self.observe(node_id, satellite_id, now)
                for satellite_id in self.candidates_of(node_id, now)
            }
            serving = self.serving_satellite(node_id)
            reached = None if serving is None else observations[serving]
            served = reached is not None and reached.visible and reached.beam is not None
            self._account_service(state, served, now)
            if serving is not None:
                self._follow_the_beam(state, node_id, serving, observations[serving].beam, now)
            for satellite_id, observation in observations.items():
                if satellite_id == serving or any(
                    link.satellite_node_id == satellite_id for link in self.links_of(node_id)
                ):
                    traced.append((f"node:{node_id}", observation.payload()))
        return traced

    def _account_service(self, state: ServiceState, served: bool, now: float) -> None:
        """Count the interval since the last sample on the side of the service the node had then,
        and keep what it has now."""
        if state.served is not None and now > state.sampled_at_s:
            interval = now - state.sampled_at_s
            if state.served:
                state.served_s += interval
            else:
                state.unserved_s += interval
        state.served = served
        state.sampled_at_s = now

    def _follow_the_beam(
        self,
        state: ServiceState,
        node_id: str,
        satellite_id: str,
        beam: BeamPosition | None,
        now: float,
    ) -> None:
        """A passage from one ``Beam`` of the serving satellite to the next is a ``Cell Handover``
        by beam: counted and traced. Coming into a first beam, or leaving the last one, is not
        one."""
        index = None if beam is None else beam.index
        previous = state.beam_index
        state.beam_index = index
        if index is None or previous is None or index == previous:
            return
        state.beam_handover_count += 1
        self.beam_handovers.append(
            BeamHandoverRecord(
                sim_time_s=now,
                node_id=node_id,
                satellite_node_id=satellite_id,
                previous_beam_index=previous,
                target_beam_index=index,
            )
        )
        self._world.emit(
            BEAM_HANDOVER_EVENT,
            f"node:{node_id}",
            satellite_node_id=satellite_id,
            previous_beam_index=previous,
            target_beam_index=index,
            handover_count=state.beam_handover_count,
        )

    def note_satellite_handover(
        self,
        node_id: str,
        previous: str | None,
        target: str | None,
        reason: str,
    ) -> None:
        """Record a ``Satellite Handover`` when a routing change moved a terminal from one satellite
        to another.

        As for a ``Cell Handover`` between stations, coming to a first satellite is not a
        handover, and neither is a change that leaves the terminal with none: the terminal then has
        no service, which the seconds without service count.
        """
        if previous is None or target is None or previous == target:
            return
        state = self.service_state(node_id)
        state.satellite_handover_count += 1
        state.beam_index = None  # the beam remembered belongs to the satellite left
        self.satellite_handovers.append(
            SatelliteHandoverRecord(
                sim_time_s=self._world.now,
                node_id=node_id,
                previous_satellite_node_id=previous,
                target_satellite_node_id=target,
                reason=reason,
            )
        )
        self._world.emit(
            SATELLITE_HANDOVER_EVENT,
            f"node:{node_id}",
            previous_satellite_node_id=previous,
            target_satellite_node_id=target,
            reason=reason,
            handover_count=state.satellite_handover_count,
        )

    # -- results ------------------------------------------------------------------

    def terminal_service_records(self) -> tuple[TerminalServiceRecord, ...]:
        """The measures of each node on the ground that a ``Service Link`` joins to a satellite, for
        the run's results: its share of time with service, its seconds without, its two counts of
        handovers kept apart, and its traffic over the flows it is an end of. A ``Feeder Station``,
        joined by a ``Feeder Link``, is not a terminal and is not measured."""
        world = self._world
        now = world.now
        flows_of: dict[str, set[str]] = {}
        for flow_id, flow in world.scenario.traffic_flows.items():
            flows_of.setdefault(flow.src_node_id, set()).add(flow_id)
            flows_of.setdefault(flow.dst_node_id, set()).add(flow_id)
        records: list[TerminalServiceRecord] = []
        for node_id in sorted(self._service):
            state = self._service[node_id]
            served_s, unserved_s = state.served_s, state.unserved_s
            if state.served is not None and now > state.sampled_at_s:
                # The run went on after the last sample: count that interval on the side of the
                # service the node had at the sample.
                if state.served:
                    served_s += now - state.sampled_at_s
                else:
                    unserved_s += now - state.sampled_at_s
            total_s = served_s + unserved_s
            sent = delivered = 0
            delay_sum_s = 0.0
            payload_bytes = 0
            for flow_id in sorted(flows_of.get(node_id, ())):
                outcomes = world.tracker.outcomes_of_flows(frozenset({flow_id}))
                size = world.scenario.traffic_flows[flow_id].packet_size_bytes
                for generated_at_s, delivered_at_s in outcomes:
                    sent += 1
                    if delivered_at_s is not None:
                        delivered += 1
                        delay_sum_s += delivered_at_s - generated_at_s
                        payload_bytes += size
            records.append(
                TerminalServiceRecord(
                    node_id=node_id,
                    service_share=served_s / total_s if total_s > 0.0 else 0.0,
                    served_s=served_s,
                    no_service_s=unserved_s,
                    beam_handover_count=state.beam_handover_count,
                    satellite_handover_count=state.satellite_handover_count,
                    packets_sent=sent,
                    packets_delivered=delivered,
                    loss_ratio=1.0 - delivered / sent if sent else 0.0,
                    throughput_bps=payload_bytes * 8 / now if now > 0.0 else 0.0,
                    mean_delay_ms=1000.0 * delay_sum_s / delivered if delivered else None,
                    # The time the terminal waited for a HARQ feedback, where its Radio Interface
                    # declares the timing of Release 17 (ADR-0015, "The timing of the radio
                    # interface").
                    **measures_of(world, node_id),
                )
            )
        return tuple(records)

    # -- the coupling -------------------------------------------------------------

    def line_of_sight(self, ids: tuple[str, ...]) -> npt.NDArray[np.bool_] | None:
        """Which ordered pairs of Radio Interfaces have the Earth between them.

        ``None`` when the world holds no satellite, so that a scenario on the ground prunes its
        coupling exactly as it did. Otherwise a matrix ``[source, destination]`` that is ``False``
        where a satellite and a node on the ground have the Earth between them, and where two
        satellites are paired: a satellite enters the coupling only through a node on the ground
        that sees it (ADR-0015, "Consequences") — unless the constellation declares its
        ``Inter-Satellite Link`` s, and then two satellites are a pair where they see each other,
        and no pair where the Earth stands between them. The cut is by sight alone: two satellites
        that see each other are candidates whether or not a ``Logical Link`` joins them, and are
        judged by the overlap of their bands and by ``I/N`` like any pair.
        """
        if not self._satellites:
            return None
        world = self._world
        nodes = [world.by_target[target_id].node for target_id in ids]
        satellites = [index for index, node in enumerate(nodes) if node.node_id in self._satellites]
        grounds = [
            index for index, node in enumerate(nodes) if node.node_id not in self._satellites
        ]
        size = len(ids)
        clear = np.ones((size, size), dtype=np.bool_)
        if satellites and grounds:
            seen = self._seen_from(nodes, satellites, grounds)
            clear[np.ix_(satellites, grounds)] = seen
            clear[np.ix_(grounds, satellites)] = seen.T
        if satellites:
            clear[np.ix_(satellites, satellites)] = False
            if (
                self._constellation is not None
                and self._constellation.inter_satellite_links is not None
            ):
                from wsim.compute.kernels.orbit_visibility import compute_inter_satellite_los

                rows = [self._satellite_rows[nodes[index].node_id] for index in satellites]
                seen = compute_inter_satellite_los(
                    self._places_at(world.now)[rows], backend=self._backend
                )
                clear[np.ix_(satellites, satellites)] = seen
        return clear

    def see_each_other(self, first: str, second: str, at_s: float) -> bool:
        """Whether the satellites ``first`` and ``second`` see each other at ``at_s``: the Earth
        does not stand between them."""
        return line_of_sight_is_clear(
            self.satellite_state(first, at_s).position_m,
            self.satellite_state(second, at_s).position_m,
        )

    def _seen_from(
        self,
        nodes: list[Any],
        satellites: list[int],
        grounds: list[int],
    ) -> npt.NDArray[np.bool_]:
        """``[satellite interface, ground interface]``: whether the ground node has the satellite
        above its horizon, with the Earth not between them."""
        from wsim.compute.kernels.orbit_visibility import compute_visibility_matrix

        now = self._world.now
        rows = [self._satellite_rows[nodes[index].node_id] for index in satellites]
        satellite_at = self._places_at(now)[rows]
        ground_at = np.asarray(
            [self.ground_position_m(nodes[index].node_id, now) for index in grounds]
        )
        # An elevation at the mask is visible; the kernel is given the mask with the tolerance
        # folded in, so that a satellite at the horizon counts as above it.
        # Computed by ground node and satellite; returned by satellite and ground node.
        return compute_visibility_matrix(
            ground_at,
            satellite_at,
            min_elevation_deg=-_AT_MASK_TOLERANCE_DEG,
            backend=self._backend,
        ).clear_los.T

    # -- the state a checkpoint keeps ---------------------------------------------

    def export_service(self) -> dict[str, dict[str, Any]]:
        """What the run remembers of each node on the ground, as plain data by node id."""
        return {
            node_id: {
                "beam_index": state.beam_index,
                "served": state.served,
                "sampled_at_s": state.sampled_at_s,
                "served_s": state.served_s,
                "unserved_s": state.unserved_s,
                "beam_handover_count": state.beam_handover_count,
                "satellite_handover_count": state.satellite_handover_count,
            }
            for node_id, state in sorted(self._service.items())
        }

    def import_service(self, tables: Any) -> None:
        """Take back what :meth:`export_service` wrote.

        Nothing of this state exists in a checkpoint written before it did, and then the run
        starts its measures afresh. Anything written that is not sound is a typed refusal, as the
        rest of a checkpoint's state is.
        """
        self._service.clear()
        if not isinstance(tables, dict):
            raise _unsound("satellite_service is not an object")
        for node_id, table in tables.items():
            if node_id not in self._world.nodes:
                raise _unsound(
                    f"satellite_service names node {node_id!r}, which the plan does not hold"
                )
            try:
                written = ServiceStateTable.model_validate(table)
            except ValidationError as error:
                raise _unsound(f"satellite_service[{node_id!r}] is not sound: {error}") from error
            self._service[node_id] = ServiceState(
                beam_index=written.beam_index,
                served=written.served,
                sampled_at_s=written.sampled_at_s,
                served_s=written.served_s,
                unserved_s=written.unserved_s,
                beam_handover_count=written.beam_handover_count,
                satellite_handover_count=written.satellite_handover_count,
            )


def _is_above_the_horizon(
    satellite_position_m: npt.NDArray[np.float64], ground_position_m: npt.NDArray[np.float64]
) -> bool:
    """Whether a place on the ground stands on the near side of the Earth for a satellite: the
    angle between the two, seen from the centre of the Earth, is less than a right angle. A ray
    sent down the nadir leaves the Earth at the point beneath the satellite and would meet the
    antipode of it behind the Earth, so a place is in a beam only when the satellite sees it."""
    cosine = float(
        satellite_position_m
        @ ground_position_m
        / (np.linalg.norm(satellite_position_m) * np.linalg.norm(ground_position_m))
    )
    return cosine > 0.0


def _unsound(message: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"the state of the checkpoint does not fit this engine: {message}",
        details={"reason": "checkpoint_state_invalid"},
    )


def _segment_is_clear(from_m: npt.ArrayLike, to_m: npt.ArrayLike) -> bool:
    """Whether the straight line from ``from_m`` to ``to_m`` passes through the Earth."""
    start = np.asarray(from_m, dtype=np.float64)
    end = np.asarray(to_m, dtype=np.float64)
    return bool(_segments_are_clear(start[None, None, :], end[None, None, :])[0, 0])


def _segments_are_clear(
    from_m: npt.NDArray[np.float64], to_m: npt.NDArray[np.float64]
) -> npt.NDArray[np.bool_]:
    """Element-wise: whether the straight segment between the two points stays out of the Earth.

    The closest approach of the segment to the centre of the Earth is found over the whole segment,
    clamped to its ends; a segment whose end lies on the sphere leaves it at once unless it cuts
    back in. Mirrors :func:`wsim.engine_ref.orbits.line_of_sight_is_clear`, for many pairs at once.
    """
    segment = to_m - from_m
    length_squared = np.einsum("...d,...d->...", segment, segment)
    with np.errstate(divide="ignore", invalid="ignore"):
        turn = np.clip(-np.einsum("...d,...d->...", from_m, segment) / length_squared, 0.0, 1.0)
    closest = np.linalg.norm(from_m + turn[..., None] * segment, axis=-1)
    return np.asarray(closest >= EARTH_RADIUS_M * (1.0 - 1e-9), dtype=np.bool_)


def on_geometry_sample(world: SimulationWorld, payload: Any) -> None:
    """A sampling instant was reached: observe the ground's satellites now, and arm the next one.

    The period is the engine's coupling refresh interval: the geometry of a satellite is traced
    each time the engine looks at it again to refresh the coupling.
    """
    del payload
    for target_id, observed in world.satellites.sample():
        world.emit(GEOMETRY_EVENT, target_id, **observed)
    world.schedule(
        world.now + world.coupling_refresh_interval_s,
        0,
        GEOMETRY_EVENT,
        None,
    )


# ---------------------------------------------------------------------------
# The coupling
# ---------------------------------------------------------------------------


class SatelliteChannelAuthority(ChannelAuthority):
    """The channel authority of a world that holds satellites.

    Everything is as :class:`~wsim.engine_ref.channel.ChannelAuthority` decides, except that a
    satellite enters the coupling only while a node on the ground has it above its horizon with the
    Earth not between them: the pairs the Earth hides are taken out of the snapshot's candidates
    before the pruning rules — the overlap of bands and ``I/N`` or the floor of received power —
    judge the rest. Two satellites do not couple in this tier.
    """

    def __init__(self, world: SimulationWorld) -> None:
        super().__init__(world)
        self._geometry = world.satellites

    def coupling_snapshot(self) -> CouplingSnapshot:
        snapshot = super().coupling_snapshot()
        in_sight = self._geometry.line_of_sight(snapshot.ids)
        if in_sight is None:
            return snapshot
        return replace(snapshot, candidate=snapshot.candidate & in_sight)


def channel_authority(world: SimulationWorld) -> ChannelAuthority:
    """The channel authority for ``world``: one that knows the satellites, when it holds any."""
    if world.satellites.has_satellites:
        return SatelliteChannelAuthority(world)
    return ChannelAuthority(world)
