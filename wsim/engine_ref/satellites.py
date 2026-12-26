"""Satellites in the world: where they are built, what the ground observes of them, and when they
couple.

A ``Satellite Node`` is a node like any other once it is built — it has Radio Interfaces, it is
joined by ``Logical Link`` s and a packet sent to it is judged as every packet is — with one
difference: its place is not read off the scenario but computed, as the closed form of its
``Orbit`` (:mod:`wsim.engine_ref.orbits`), at every instant it is asked for. Nothing is integrated
from one instant to the next, so a run that resumes from a checkpoint finds every satellite where
it was, and a satellite is built whether or not anyone on the ground can see it.

Three things here are the engine's own, and each is kept apart from the adjudication of a packet
(ADR-0015, "Three milestones"):

* :class:`OrbitMobility` is built for each ``Satellite Node`` from the satellite it claims
  (:func:`orbit_mobility`);
* what a node on the ground observes of the satellites its ``Logical Link`` s reach — the
  elevation, the slant range, the one-way delay, the signed ``Carrier Doppler Shift`` and whether
  it is visible — is in the node's view for a ``Control Policy Plugin`` to read
  (:meth:`SatelliteGeometry.node_view`) and is traced against time at every refresh of the
  coupling (:meth:`SatelliteGeometry.sample`), which is how the curves of an experiment are
  written;
* a satellite enters the ``Interference Coupling`` only while a node on the ground can see it
  (:class:`SatelliteChannelAuthority`). That is a cut by geometry — the Earth stands between the
  two or it does not — and never by the ``Logical Link`` graph: a satellite above the horizon is
  judged by the pruning rules like any transmitter, and one below it is geometry alone.

Nothing here reads a clock or draws a random number: every quantity is a function of the run's
state at one virtual time.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt

from wsim.contracts import CapabilityMismatchError
from wsim.contracts.constellation import PARK_LATITUDE_DEG, PARK_LONGITUDE_DEG, Constellation
from wsim.contracts.models import GroundOrigin, HeterogeneousNodeSpec
from wsim.engine_ref.channel import ChannelAuthority
from wsim.engine_ref.dual_graph import CouplingSnapshot
from wsim.engine_ref.orbits import (
    EARTH_RADIUS_M,
    SatelliteState,
    carrier_doppler_shift_hz,
    ground_position_m,
    local_axes,
    one_way_delay_s,
)
from wsim.engine_ref.primitives import OrbitMobility

if TYPE_CHECKING:
    from wsim.engine_ref.world import SimulationWorld

__all__ = [
    "GEOMETRY_EVENT",
    "SatelliteChannelAuthority",
    "SatelliteGeometry",
    "SatelliteLink",
    "channel_authority",
    "ground_origin_of",
    "on_geometry_sample",
    "orbit_mobility",
]

#: ``event_kind`` of the engine event that carries what one node on the ground observes of one
#: satellite at one instant.
GEOMETRY_EVENT = "satellite_geometry"

#: The names of the observables, as the manifest declares them, and the key of the same quantity
#: in the payload of a :data:`GEOMETRY_EVENT`.
OBSERVABLES: dict[str, str] = {
    "satellite_elevation_deg": "elevation_deg",
    "satellite_slant_range_m": "slant_range_m",
    "satellite_one_way_delay_s": "one_way_delay_s",
    "satellite_carrier_doppler_shift_hz": "carrier_doppler_shift_hz",
    "satellite_visible": "visible",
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


class SatelliteGeometry:
    """The satellites of one world, and what each node on the ground observes of them.

    The pairs observed are those a ``Logical Link`` joins, in either direction: a node is told of
    the satellites it is linked to, and of no other. Which satellites a ``Satellite Handover``
    may choose among is a later matter (ADR-0015, "Beams").
    """

    def __init__(self, world: SimulationWorld) -> None:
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
        # The links are read the first time they are needed, and not here: a world builds its
        # nodes before it builds its links, and this is made between the two.
        self._links: dict[str, tuple[SatelliteLink, ...]] | None = None
        self._ground_ids: tuple[str, ...] | None = None

    def _read_links(self) -> None:
        """Index, by ground node, the links that join it to a satellite."""
        if self._links is not None:
            return
        world = self._world
        links: dict[str, dict[str, SatelliteLink]] = {}
        for link in sorted(world.logical.links.values(), key=lambda item: item.link_id):
            for ground_id, ground_interface, satellite_id in (
                (link.src_node_id, link.src_interface_id, link.dst_node_id),
                (link.dst_node_id, link.dst_interface_id, link.src_node_id),
            ):
                if satellite_id not in self._satellites or ground_id in self._satellites:
                    continue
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

    @property
    def has_satellites(self) -> bool:
        """True when the world holds a ``Satellite Node``."""
        return bool(self._satellites)

    @property
    def is_sampled(self) -> bool:
        """True while there is a pair whose geometry to trace: a node on the ground linked to a
        satellite."""
        self._read_links()
        assert self._ground_ids is not None
        return bool(self._ground_ids)

    def satellite_ids(self) -> tuple[str, ...]:
        """The ``Satellite Node`` s of the world, in id order."""
        return tuple(self._satellites)

    def links_of(self, node_id: str) -> tuple[SatelliteLink, ...]:
        """The links that join ``node_id`` to a satellite, by satellite id."""
        self._read_links()
        assert self._links is not None
        return self._links.get(node_id, ())

    def satellite_state(self, satellite_id: str, at_s: float) -> SatelliteState:
        return self._satellites[satellite_id].state_at(at_s)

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

    def observe(self, link: SatelliteLink, at_s: float) -> dict[str, Any]:
        """What the ground node of ``link`` sees of its satellite at ``at_s``."""
        state = self.satellite_state(link.satellite_node_id, at_s)
        offset = state.position_m - self.ground_position_m(link.ground_node_id, at_s)
        slant_range = float(np.linalg.norm(offset))
        closing = state.velocity_mps - self.ground_velocity_mps(link.ground_node_id, at_s)
        range_rate = float(offset @ closing) / slant_range
        ground = self.ground_position_m(link.ground_node_id, at_s)
        up = ground / float(np.linalg.norm(ground))
        elevation = math.degrees(math.asin(float(np.clip(offset @ up / slant_range, -1.0, 1.0))))
        in_sight = elevation >= -_AT_MASK_TOLERANCE_DEG and _segment_is_clear(
            ground, state.position_m
        )
        return {
            "satellite_node_id": link.satellite_node_id,
            "elevation_deg": elevation,
            "azimuth_deg": math.degrees(
                math.atan2(float(offset @ self._east), float(offset @ self._north))
            )
            % 360.0,
            "slant_range_m": slant_range,
            "range_rate_mps": range_rate,
            "one_way_delay_s": float(one_way_delay_s(slant_range)),
            "carrier_doppler_shift_hz": float(
                carrier_doppler_shift_hz(range_rate, link.carrier_hz)
            ),
            "visible": bool(
                in_sight and elevation >= self._min_elevation_deg - _AT_MASK_TOLERANCE_DEG
            ),
        }

    def node_view(self, owners: set[str]) -> dict[str, Any]:
        """The satellite observables of a view whose nodes are ``owners``, each by satellite id.

        A view of several nodes reports, of a satellite more than one of them is linked to, the
        geometry of the first of them in id order. A view of a satellite, or of nodes linked to no
        satellite, carries none of them.
        """
        self._read_links()
        assert self._links is not None and self._ground_ids is not None
        if not owners or not self._links:
            return {}
        observed: dict[str, dict[str, SatelliteLink]] = {}
        for node_id in sorted(owners):
            for link in self.links_of(node_id):
                observed.setdefault(link.satellite_node_id, {}).setdefault(node_id, link)
        if not observed:
            return {}
        now = self._world.now
        seen = {
            satellite_id: self.observe(next(iter(by_ground.values())), now)
            for satellite_id, by_ground in observed.items()
        }
        return {
            name: {satellite_id: values[key] for satellite_id, values in seen.items()}
            for name, key in OBSERVABLES.items()
        }

    def sample(self) -> list[tuple[str, dict[str, Any]]]:
        """What every node on the ground linked to a satellite observes of it now, as
        ``(target id, payload)`` in node and satellite order: one :data:`GEOMETRY_EVENT` each."""
        self._read_links()
        assert self._ground_ids is not None
        now = self._world.now
        return [
            (f"node:{node_id}", self.observe(link, now))
            for node_id in self._ground_ids
            for link in self.links_of(node_id)
        ]

    # -- the coupling -------------------------------------------------------------

    def line_of_sight(self, ids: tuple[str, ...]) -> npt.NDArray[np.bool_] | None:
        """Which ordered pairs of Radio Interfaces have the Earth between them.

        ``None`` when the world holds no satellite, so that a scenario on the ground prunes its
        coupling exactly as it did. Otherwise a matrix ``[source, destination]`` that is ``False``
        where a satellite and a node on the ground have the Earth between them, and where two
        satellites are paired: a satellite enters the coupling only through a node on the ground
        that sees it (ADR-0015, "Consequences").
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
        return clear

    def _seen_from(
        self,
        nodes: list[Any],
        satellites: list[int],
        grounds: list[int],
    ) -> npt.NDArray[np.bool_]:
        """``[satellite interface, ground interface]``: whether the ground node has the satellite
        above its horizon, with the Earth not between them."""
        now = self._world.now
        satellite_at = np.asarray(
            [self.satellite_state(nodes[index].node_id, now).position_m for index in satellites]
        )
        ground_at = np.asarray(
            [self.ground_position_m(nodes[index].node_id, now) for index in grounds]
        )
        offset = satellite_at[None, :, :] - ground_at[:, None, :]
        distance = np.linalg.norm(offset, axis=-1)
        up = ground_at / np.linalg.norm(ground_at, axis=-1, keepdims=True)
        with np.errstate(divide="ignore", invalid="ignore"):
            sine = np.einsum("gsd,gd->gs", offset, up) / distance
        above = np.degrees(np.arcsin(np.clip(sine, -1.0, 1.0))) >= -_AT_MASK_TOLERANCE_DEG
        # Computed by ground node and satellite; returned by satellite and ground node.
        return np.asarray(
            (above & _segments_are_clear(ground_at[:, None, :], satellite_at[None, :, :])).T,
            dtype=np.bool_,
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
    """A sampling instant was reached: trace what the ground sees of each satellite now, and arm
    the next one.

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
