"""The ``Regenerative Payload`` in the engine: the ``Inter-Satellite Link`` s and the routing over
them (ADR-0015, "Two payloads", "Inter-satellite links and their routing"; Q28, Q29, Q44, Q45).

A satellite of a constellation whose payload is regenerative carries the ``Base Station`` on
board: it is the end of the ``Service Link`` for what the stack does there. A packet sent to it is
judged once, over the service link, where it arrives — by the ``Unified Per-Packet Adjudication
Chain``, as every packet is — and the satellite then hands it to its next leg, where it is judged
again. Each leg carries its own delay of propagation, so the delay of the path is the sum of the
legs'. Nothing is carried as one radio path to the ground, as a ``Transparent Payload`` carries it
(:mod:`wsim.engine_ref.ntn_link`).

The ``Inter-Satellite Link`` s form the grid the owner chose (Q44): a link to each of a
satellite's two neighbours in its own orbital plane and to one in each adjacent plane. The
constellation declares the pattern (:class:`wsim.contracts.constellation.InterSatelliteLinks`),
the compiler checks that every link a scenario declares joins two satellites that are neighbours
in it, and the engine decides at each instant whether a link stands: only while the two
satellites can see each other — the Earth is not between them — and lie within the range limit.
The links are ideal (the convention of the record's fourth round): no fading, the delay of their
range, and the free space loss of TR 38.811 in the band the constellation names, between the two
antenna the constellation gives them. They enter the ``Interference Coupling`` as the service
links do, by sight and by band and never by the graph of ``Logical Link`` s
(:class:`wsim.engine_ref.satellites.SatelliteChannelAuthority`).

The routing is a rule of the constellation and never a ``Control Policy Plugin``
(:class:`InterSatelliteRouting`): from the ephemerides alone, each satellite's next hop towards
each ``Feeder Station`` is the first link of the best path over the grid at that instant — the
one with the fewest hops, and among equal counts the least delay, as the owner chose (Q45); a
tie is broken by the identifiers of the satellites along the path, so the same ephemerides give
the same route whatever order the nodes were declared in. A satellite that can reach no ``Feeder
Station``, directly or through the grid, carries nothing for its terminals: the attempt is refused
before the air. The rule is computed again at a cadence the scenario names — a second by default,
and not at every slot — and the table it gives is state of the run, apart from every other run's.

Nothing here reads a clock or draws a number: the table at an instant is a function of the
constellation, the links the scenario declares and the simulation time.
"""

from __future__ import annotations

import heapq
import math
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt

from wsim.contracts import LinkRole
from wsim.contracts.errors import SchemaValidationError
from wsim.engine_ref.dual_graph import LogicalLink
from wsim.engine_ref.ntn_link import RadioLeg
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

if TYPE_CHECKING:
    from wsim.engine_ref.world import SimulationWorld

__all__ = [
    "DEFAULT_ROUTING_INTERVAL_S",
    "SATELLITE_ROUTE_EVENT",
    "SATELLITE_ROUTING_EVENT",
    "InterSatelliteRouting",
    "is_inter_satellite_link",
    "next_routing_instant",
    "on_routing_update",
]

#: How often the rule of routing is computed again when the scenario names no cadence: a second.
#: The ephemerides of a low orbit change the grid slowly — a link stands or falls over minutes —
#: so the table need not be made at every slot.
DEFAULT_ROUTING_INTERVAL_S = 1.0

#: Event kind of the heap that carries the rule's cadence; its payload is ``None``.
SATELLITE_ROUTING_EVENT = "satellite_routing"
#: ``event_kind`` of the engine event that carries, for one satellite, the route the rule gave it
#: at one update: traced so that a run shows which way its packets were sent, and when that
#: changed.
SATELLITE_ROUTE_EVENT = "satellite_route"

#: One edge of the grid as the rule reads it at an instant: where it leads, how many ``Inter-
#: Satellite Link`` s it counts as, the time a signal takes over it, and the link itself.
_Edge = tuple[str, int, float, LogicalLink]


def is_inter_satellite_link(link: LogicalLink) -> bool:
    """Whether ``link`` is an ``Inter-Satellite Link``: declared with that role."""
    return link.link_role is LinkRole.INTER_SATELLITE


def next_routing_instant(now: float, interval_s: float) -> float:
    """The first instant after ``now`` at which the rule of routing is computed again: the next
    whole multiple of ``interval_s``, on the grid of nanoseconds the engine keeps its instants
    on, so that a run resumed from a checkpoint finds the same instants as one never interrupted."""
    steps = math.floor(now / interval_s + 1e-9) + 1
    return round(steps * interval_s, 9)


class InterSatelliteRouting:
    """The routing over the ``Inter-Satellite Link`` s of one world with a ``Regenerative
    Payload``: the rule of the constellation, read for one run.

    The table is made at :meth:`update` and kept until the next one. Between two updates a link
    may fall — a packet is then refused at its departure over it, as any packet over a link that
    is down — and the table takes the other way at the next update. A constellation that declares
    no ``Inter-Satellite Link`` has the rule still: each satellite's only way to a ``Feeder
    Station`` is then its own ``Feeder Link``.
    """

    def __init__(self, world: SimulationWorld) -> None:
        constellation = world.plan.constellation
        if constellation is None or not constellation.is_regenerative:
            raise ValueError("the rule of routing is read for a Regenerative Payload alone")
        self._world = world
        self._links = constellation.inter_satellite_links
        named = world.scenario.satellite_routing_interval_s
        self.interval_s = DEFAULT_ROUTING_INTERVAL_S if named is None else named
        self._satellites = frozenset(
            node_id for node_id, node in world.nodes.items() if node.is_satellite
        )
        links = sorted(world.logical.links.values(), key=lambda link: link.link_id)
        self._isl: tuple[LogicalLink, ...] = tuple(
            link for link in links if is_inter_satellite_link(link)
        )
        # The ``Feeder Link`` s that lead down from a satellite to a node on the ground.
        self._feeder: tuple[LogicalLink, ...] = tuple(
            link
            for link in links
            if link.link_role is LinkRole.FEEDER
            and link.src_node_id in self._satellites
            and link.dst_node_id not in self._satellites
        )
        #: The nodes on the ground the ``Feeder Link`` s of the scenario lead down to, by id.
        self._stations: tuple[str, ...] = tuple(sorted({link.dst_node_id for link in self._feeder}))
        #: Whether each ``Inter-Satellite Link`` stood at the last update.
        self._up: dict[str, bool] = {}
        #: For each satellite and station, the first link of its best route and what the route
        #: costs: its hops over the ``Inter-Satellite Link`` s and the sum of its legs' delays.
        self._next: dict[tuple[str, str], LogicalLink] = {}
        self._cost: dict[tuple[str, str], tuple[int, float]] = {}
        #: The edges of the grid as they stand, by the node they lead to, for a route to a
        #: satellite.
        self._over_the_grid: dict[str, list[_Edge]] = {}
        #: The satellites the rule has been read towards on demand since the last update.
        self._targets_made: set[str] = set()
        #: The instant of the last update; negative before the first.
        self.updated_at_s = -1.0
        #: How many updates this world has made, for a test and for a budget.
        self.updates = 0

    # -- the links ---------------------------------------------------------------

    def _positions(self, link: LogicalLink, at_s: float) -> list[npt.NDArray[np.float64]]:
        return [
            self._world.satellites.satellite_state(node_id, at_s).position_m
            for node_id in (link.src_node_id, link.dst_node_id)
        ]

    def isl_is_up(self, link: LogicalLink, at_s: float) -> bool:
        """Whether the ``Inter-Satellite Link`` ``link`` stands at ``at_s``: its two satellites see
        each other — the Earth is not between them — and lie within the constellation's range
        limit."""
        if self._links is None:
            return False
        world = self._world
        return world.channel.inter_satellite_link_is_up(
            world.interface(link.source), world.interface(link.target), at_s
        )

    def isl_delay_s(self, link: LogicalLink, at_s: float) -> float:
        """The time a signal takes over ``link`` at ``at_s``: the range over the speed of light."""
        first, second = self._positions(link, at_s)
        return float(np.linalg.norm(first - second)) / SPEED_OF_LIGHT_MPS

    def _feeder_leg_is_up(self, link: LogicalLink, at_s: float) -> bool:
        """Whether a packet can travel the ``Feeder Link`` ``link`` at ``at_s``: the satellite
        serves the station at its far end, as the channel of TR 38.811 reads it."""
        world = self._world
        leg = RadioLeg(world.interface(link.source), world.interface(link.target))
        return world.channel.leg_is_up(leg, at_s)

    # -- the rule ----------------------------------------------------------------

    def update(self, at_s: float) -> None:
        """Compute the rule at ``at_s`` and keep its table until the next update."""
        world = self._world
        self._up = {link.link_id: self.isl_is_up(link, at_s) for link in self._isl}
        self._next.clear()
        self._cost.clear()
        self._targets_made.clear()
        # The edges of the grid as the rule reads them: an ``Inter-Satellite Link`` that stands,
        # and is not in outage by a fault, counts as one hop and is kept for a route to a satellite
        # as well as to a station.
        self._over_the_grid = {}
        for link in self._isl:
            if link.outage or not self._up[link.link_id]:
                continue
            self._over_the_grid.setdefault(link.dst_node_id, []).append(
                (link.src_node_id, 1, self.isl_delay_s(link, at_s), link)
            )
        # A ``Feeder Link`` whose leg is up — the station is in sight of the satellite, over the
        # radio the scenario mounts for it — counts as no hop, and leads down to a station.
        reversed_edges = {node: list(edges) for node, edges in self._over_the_grid.items()}
        for link in self._feeder:
            if link.outage or not self._feeder_leg_is_up(link, at_s):
                continue
            delay = world.propagation_delay_s(
                world.interface(link.source), world.interface(link.target), at_s
            )
            reversed_edges.setdefault(link.dst_node_id, []).append(
                (link.src_node_id, 0, delay, link)
            )
        for station in self._stations:
            self._towards(station, reversed_edges)
        self.updated_at_s = at_s
        self.updates += 1

    def _towards(self, target: str, reversed_edges: dict[str, list[_Edge]]) -> None:
        """The best route from every satellite to ``target`` over the grid, by the rule the owner
        chose: the fewest hops, and among equal counts the least delay; a tie is broken by the
        identifiers along the path from the satellite to the target. The table of a target that is
        no station — a satellite another sends to over the grid — is made when it is asked for.

        The search runs from the station over the edges reversed, so that one pass gives every
        satellite's route to it. A label is ``(hops, delay, the ids along the forward path)``: the
        first two never fall along a path, so the first label settled for a satellite is the best,
        and among labels equal in both the third — compared as the path runs from the satellite —
        orders the heap.
        """
        settled: dict[str, tuple[int, float]] = {}
        next_link: dict[str, LogicalLink] = {}
        heap: list[tuple[int, float, tuple[str, ...], str, LogicalLink | None]] = [
            (0, 0.0, (target,), target, None)
        ]
        while heap:
            hops, delay, path, node, link = heapq.heappop(heap)
            if node in settled:
                continue
            settled[node] = (hops, delay)
            if link is not None:
                next_link[node] = link
            for source, hop_cost, leg, source_link in reversed_edges.get(node, ()):
                if source in settled:
                    continue
                heapq.heappush(
                    heap, (hops + hop_cost, delay + leg, (source, *path), source, source_link)
                )
        for satellite, cost in settled.items():
            if satellite in self._satellites and satellite in next_link:
                self._next[(satellite, target)] = next_link[satellite]
                self._cost[(satellite, target)] = cost

    # -- what the rule says ------------------------------------------------------

    @property
    def satellite_ids(self) -> frozenset[str]:
        """The ``Satellite Node`` s of the world, by id."""
        return self._satellites

    @property
    def stations(self) -> tuple[str, ...]:
        """The nodes on the ground the ``Feeder Link`` s of the scenario lead down to, by id."""
        return self._stations

    @property
    def has_inter_satellite_links(self) -> bool:
        """True when the scenario declares at least one ``Inter-Satellite Link``."""
        return bool(self._isl)

    def isl_edges_snapshot(
        self, at_s: float, *, queue_penalty_s_per_packet: float = 0.0
    ) -> list[dict[str, Any]]:
        """Current ISL + feeder link snapshot as ``IslEdge``-compatible dicts."""
        world = self._world
        default_cap_mbps = 100.0
        edges: list[dict[str, Any]] = []
        for link in self._isl:
            up = (not link.outage) and self._up.get(link.link_id, self.isl_is_up(link, at_s))
            src_iface = world.interface(link.source)
            delay_s = self.isl_delay_s(link, at_s)
            if queue_penalty_s_per_packet > 0.0:
                delay_s += queue_penalty_s_per_packet * len(src_iface.queue)
            edges.append(
                {
                    "src_id": link.src_node_id,
                    "dst_id": link.dst_node_id,
                    "delay_s": delay_s,
                    "capacity_mbps": max(src_iface.bandwidth_hz / 1e6, default_cap_mbps),
                    "link_up": bool(up),
                }
            )
        for link in self._feeder:
            up = (not link.outage) and self._feeder_leg_is_up(link, at_s)
            src_iface = world.interface(link.source)
            delay_s = world.propagation_delay_s(src_iface, world.interface(link.target), at_s)
            if queue_penalty_s_per_packet > 0.0:
                delay_s += queue_penalty_s_per_packet * len(src_iface.queue)
            edges.append(
                {
                    "src_id": link.src_node_id,
                    "dst_id": link.dst_node_id,
                    "delay_s": delay_s,
                    "capacity_mbps": max(src_iface.bandwidth_hz / 1e6, 1.0),
                    "link_up": bool(up),
                }
            )
        return edges

    def stations_reached(self, satellite_id: str) -> tuple[str, ...]:
        """The ``Feeder Station`` s ``satellite_id`` reaches over the grid at the last update, by
        id."""
        return tuple(station for station in self._stations if (satellite_id, station) in self._next)

    def _ranked(self, satellite_id: str) -> tuple[str, ...]:
        """The stations ``satellite_id`` reaches, best first: the fewest hops, then the least
        delay, then the id."""
        return tuple(
            sorted(
                self.stations_reached(satellite_id),
                key=lambda station: (*self._cost[(satellite_id, station)], station),
            )
        )

    def nearest_station(self, satellite_id: str) -> str | None:
        """The ``Feeder Station`` the rule ranks first from ``satellite_id``, or ``None`` when it
        reaches none."""
        ranked = self._ranked(satellite_id)
        return ranked[0] if ranked else None

    def reaches(self, satellite_id: str, dst_node_id: str) -> bool:
        """Whether ``satellite_id`` can carry a packet for ``dst_node_id`` at the last update: it
        reaches that node, when the destination is a station or a satellite, and otherwise at least
        one ``Feeder Station``, from which the ground routes the packet on as it does any
        relay's."""
        return self.next_link(satellite_id, dst_node_id) is not None

    def next_link(self, satellite_id: str, dst_node_id: str) -> LogicalLink | None:
        """The first link of the satellite's route towards ``dst_node_id``: towards that node when
        the destination is a station or another satellite of the grid, and otherwise towards the
        ``Feeder Station`` the rule ranks first. ``None`` when it reaches none."""
        if dst_node_id in self._stations:
            return self._next.get((satellite_id, dst_node_id))
        if dst_node_id in self._satellites:
            if dst_node_id not in self._targets_made:
                self._targets_made.add(dst_node_id)
                self._towards(dst_node_id, self._over_the_grid)
            return self._next.get((satellite_id, dst_node_id))
        station = self.nearest_station(satellite_id)
        return None if station is None else self._next[(satellite_id, station)]

    def route_is_declared(self, satellite_id: str, dst_node_id: str) -> bool:
        """Whether a path to ``dst_node_id`` is declared from ``satellite_id``, over the links the
        scenario gives it and whatever stands at this instant: a packet the rule cannot carry is
        then stopped by a link that is down, and not by the absence of a route."""
        targets: tuple[str, ...]
        if dst_node_id in self._satellites or dst_node_id in self._stations:
            targets = (dst_node_id,)
        else:
            targets = self._stations
        seen = {satellite_id}
        queue = [satellite_id]
        while queue:
            node = queue.pop()
            for link in (*self._isl, *self._feeder):
                if link.src_node_id != node or link.dst_node_id in seen:
                    continue
                if link.dst_node_id in targets:
                    return True
                seen.add(link.dst_node_id)
                queue.append(link.dst_node_id)
        return False

    def hops_to_feeder(self, satellite_id: str) -> int | None:
        """How many ``Inter-Satellite Link`` s the best route from ``satellite_id`` to a ``Feeder
        Station`` crosses — nought when it has one in sight — or ``None`` when it reaches none."""
        station = self.nearest_station(satellite_id)
        return None if station is None else self._cost[(satellite_id, station)][0]

    def route_delay_s(self, satellite_id: str) -> float | None:
        """The time a signal takes from ``satellite_id`` to the ``Feeder Station`` the rule ranks
        first: the sum of the delays of the legs of its route, or ``None`` when it reaches none."""
        station = self.nearest_station(satellite_id)
        return None if station is None else self._cost[(satellite_id, station)][1]

    # -- what a checkpoint keeps -------------------------------------------------

    def export_state(self) -> dict[str, Any]:
        """The instant of the last update, as plain data: the table itself is the rule read at
        that instant, and a run that resumes reads it again there."""
        return {"updated_at_s": self.updated_at_s}

    def restore_state(self, state: Any) -> None:
        """Take back what :meth:`export_state` wrote: read the rule again at the instant the
        checkpoint's table was made at, so that the run goes on from the table it had.

        Anything written that is not sound is a typed refusal, as the rest of a checkpoint's state
        is.
        """
        if not isinstance(state, dict) or set(state) != {"updated_at_s"}:
            raise _unsound("satellite_routing is not an object with the one field updated_at_s")
        written = state["updated_at_s"]
        if (
            isinstance(written, bool)
            or not isinstance(written, (int, float))
            or not (math.isfinite(written) and written >= 0.0)
        ):
            raise _unsound("satellite_routing.updated_at_s is not a finite instant of the run")
        self.update(float(written))


def _unsound(message: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"the state of the checkpoint does not fit this engine: {message}",
        details={"reason": "checkpoint_state_invalid"},
    )


def on_routing_update(world: SimulationWorld, payload: Any) -> None:
    """The cadence of the rule was reached: compute it again, trace what it gave each satellite,
    and arm the next update.

    One :data:`SATELLITE_ROUTE_EVENT` is traced per ``Satellite Node`` of the world: the ``Feeder
    Station`` it heads for and over which next hop, at the cost of how many hops and what delay —
    and that it reaches none, when it does. Two consecutive events of a satellite say whether its
    route changed between them. ``update`` is the index of the update on the cadence, counted from
    the start of the run, so that a run resumed from a checkpoint traces what one never
    interrupted traces.
    """
    from wsim.engine_ref.world import PRIORITY_STATE

    del payload
    routing = world.satellite_routing
    assert routing is not None
    routing.update(world.now)
    step = round(world.now / routing.interval_s)
    for node_id in sorted(routing.satellite_ids):
        station = routing.nearest_station(node_id)
        link = None if station is None else routing.next_link(node_id, station)
        world.emit(
            SATELLITE_ROUTE_EVENT,
            f"node:{node_id}",
            feeder_station_node_id=station,
            next_hop_node_id=None if link is None else link.dst_node_id,
            hops=routing.hops_to_feeder(node_id),
            delay_s=routing.route_delay_s(node_id),
            update=step,
        )
    world.schedule(
        next_routing_instant(world.now, routing.interval_s),
        PRIORITY_STATE,
        SATELLITE_ROUTING_EVENT,
        None,
    )
