"""What a node measures of the stations around it, and which of them serves it.

The reference engine measures a node's neighbours without waiting for packets: a terminal's view
(``SimViewSnapshot.extra``) carries the reference-signal power and quality of every ``Base
Station`` it hears, its ``Serving Base Station`` and how many ``Cell Handover`` it has had. The
numbers come from the engine's own channel authority (propagation, antennas, traced losses, fast
fading), so the power a station shows is the power a packet from it is adjudicated with.

Two ways of taking the measurements exist. On demand (the default), a view is computed for the
virtual time it is asked at. On a period, the world measures every node at each multiple of the
interval and traces what it measured, and a view reports the last measurement taken: that is how
a real terminal works, which measures on its own period and not when something asks.

A terminal's ``Serving Base Station`` is the first station its ``Logical Links`` name, until a
``routing.next_hop`` commit on the terminal names another station as the next hop. That change is
the ``Cell Handover``: it is counted for the terminal, traced, and kept as a
``HandoverEventRecord``. A station that goes out of service does not move a terminal by itself:
the terminal stays attached to it, and the handover is left to a control policy.

Nothing here reads a clock or draws a random number: a measurement is a function of the run's
state at one virtual time.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np

from wsim.contracts import NodeRole
from wsim.contracts.twin import HandoverEventRecord
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS, db_to_linear

if TYPE_CHECKING:
    from wsim.engine_ref.world import InterfaceRuntime, SimulationWorld

#: Roles of the nodes that measure the stations around them.
MEASURING_ROLES = (NodeRole.TERMINAL, NodeRole.PASSIVE_MONITOR)
#: Roles of the nodes that are a ``Base Station``: a cell a terminal accesses the network through.
BASE_STATION_ROLES = (NodeRole.RELAY, NodeRole.GATEWAY)
#: The role of the nodes a ``Cell Handover`` moves between stations.
HANDOVER_ROLE = NodeRole.TERMINAL
#: ``event_kind`` of the engine event that carries one node's periodic measurement.
MEASUREMENT_EVENT = "neighbor_measurement"
#: ``event_kind`` of the engine event that carries one ``Cell Handover``.
HANDOVER_EVENT = "handover"
#: Event priority of a measurement instant: the world's ``PRIORITY_STATE``, so that a measurement
#: is settled before anything starts or arrives at the same instant.
_STATE_PRIORITY = 0


@dataclass(frozen=True)
class NeighborTable:
    """What one node measures of the stations around it, each by station node id."""

    rsrp_dbm: dict[str, float]
    rsrq_db: dict[str, float]
    doppler_hz: dict[str, float]


@dataclass
class MeasurementRun:
    """The measurements taken so far in a run and the instant and state they belong to."""

    tables: dict[str, NeighborTable] = field(default_factory=dict)
    taken_at_s: float = -1.0
    epoch: int = -1


def is_base_station(world: SimulationWorld, node_id: str) -> bool:
    return world.nodes[node_id].role in BASE_STATION_ROLES


def _measures_neighbors(world: SimulationWorld, node_id: str) -> bool:
    """Whether ``node_id`` collects neighbor station measurements.

    Terminals and passive monitors always measure. A ``RELAY`` or ``GATEWAY`` also measures peer
    stations when it participates in peer base-station links (e.g. multi-hop MANET / peer
    backhaul), excluding itself so single-station scenes stay unchanged.
    """
    role = world.nodes[node_id].role
    if role in MEASURING_ROLES:
        return True
    if role in BASE_STATION_ROLES:
        return any(
            peer != node_id and is_base_station(world, peer)
            for peer in world.logical.adjacent_nodes(node_id)
        )
    return False


def measure(world: SimulationWorld) -> dict[str, NeighborTable]:
    """Measure every station at every node that measures, at the current virtual time."""
    stations = [
        interface
        for node_id in sorted(world.nodes)
        if is_base_station(world, node_id) and world.nodes[node_id].in_service
        for interface in world.nodes[node_id].interfaces.values()
    ]
    measuring_nodes = [
        node_id for node_id in sorted(world.nodes) if _measures_neighbors(world, node_id)
    ]
    probes = [
        interface
        for node_id in measuring_nodes
        for interface in world.nodes[node_id].interfaces.values()
    ]
    tables = {node_id: NeighborTable({}, {}, {}) for node_id in measuring_nodes}
    if not stations or not probes:
        return tables

    power_dbm = world.channel.wanted_power_matrix(stations, probes, world.now)
    with np.errstate(divide="ignore", invalid="ignore"):
        power = np.power(10.0, power_dbm / 10.0)
    power[~np.isfinite(power_dbm)] = 0.0
    # A station does not count its own transmitter as a neighbor signal or self-interference.
    station_nodes = [station.node.node_id for station in stations]
    for column, probe in enumerate(probes):
        probe_node = probe.node.node_id
        for row, station_id in enumerate(station_nodes):
            if station_id == probe_node:
                power[row, column] = 0.0
    noise = np.asarray([db_to_linear(interface.noise_dbm) for interface in probes])
    other = np.asarray([_other_interference_linear(world, interface) for interface in probes])
    received = power.sum(axis=0) + noise + other
    with np.errstate(divide="ignore", invalid="ignore"):
        quality = 10.0 * np.log10(np.where(power > 0.0, power, np.nan) / received)
    # The Doppler shift of each link: how fast its ends close, times the carrier over c.
    velocity = {node_id: world.nodes[node_id].velocity_at(world.now) for node_id in world.nodes}
    station_speed = np.asarray([velocity[item.node.node_id] for item in stations], dtype=np.float64)
    probe_speed = np.asarray([velocity[item.node.node_id] for item in probes], dtype=np.float64)
    closing = np.linalg.norm(station_speed[:, None, :] - probe_speed[None, :, :], axis=-1)
    carriers = np.asarray([item.center_freq_hz for item in stations], dtype=np.float64)
    doppler = closing * carriers[:, None] / SPEED_OF_LIGHT_MPS
    for column, probe in enumerate(probes):
        probe_node = probe.node.node_id
        existing = tables[probe_node]
        rsrp = dict(existing.rsrp_dbm)
        rsrq = dict(existing.rsrq_db)
        shifts = dict(existing.doppler_hz)
        for row, station_id in enumerate(station_nodes):
            if station_id == probe_node:
                continue
            value = float(power_dbm[row, column])
            if not math.isfinite(value):
                continue  # not heard: another band, or no loss authority for the pair
            if station_id not in rsrp or value > rsrp[station_id]:
                # Of a station's Radio Interfaces, the one the node hears best stands for it.
                rsrp[station_id] = value
                rsrq[station_id] = float(quality[row, column])
                shifts[station_id] = float(doppler[row, column])
        tables[probe_node] = NeighborTable(rsrp, rsrq, shifts)
    return tables


def _other_interference_linear(world: SimulationWorld, probe: InterfaceRuntime) -> float:
    """Power, linear, that transmitters other than stations have on the air at ``probe``.

    A station's reference signal is counted whether or not it is sending a packet; anything else
    counts only while it is transmitting.
    """
    total = 0.0
    for edge in world.coupling.edges_into(probe.target_id):
        source = world.by_target[edge.src_id]
        if source.current_tx is None or is_base_station(world, source.node.node_id):
            continue
        if edge.overlap_hz > 0.0:
            total += db_to_linear(
                source.tx_psd_dbm_hz
                + edge.coupling_db
                + edge.rx_gain_db
                + 10.0 * math.log10(edge.overlap_hz)
            )
    return total


def refresh(world: SimulationWorld) -> None:
    """Take the measurements of the current virtual time and keep them."""
    world.measurements = MeasurementRun(measure(world), world.now, world.state_epoch)


def current_tables(world: SimulationWorld) -> dict[str, NeighborTable]:
    """The measurements a view reports now: the last ones taken on a period, or the ones of this
    instant when measurements are on demand."""
    run = world.measurements
    if world.measurement_interval_s is not None and run.taken_at_s >= 0.0:
        return run.tables
    if run.epoch != world.state_epoch or run.taken_at_s != world.now:
        refresh(world)
    return world.measurements.tables


def on_measure(world: SimulationWorld, payload: Any) -> None:
    """A periodic measurement instant was reached: measure, trace, and arm the next one."""
    del payload
    refresh(world)
    for node_id, table in world.measurements.tables.items():
        if world.nodes[node_id].role not in MEASURING_ROLES:
            continue
        world.emit(
            MEASUREMENT_EVENT,
            f"node:{node_id}",
            serving_node_id=serving_station(world, node_id),
            neighbor_rsrp_dbm=table.rsrp_dbm,
            neighbor_rsrq_db=table.rsrq_db,
        )
    interval_s = world.measurement_interval_s
    assert interval_s is not None  # a measurement instant is scheduled only on a period
    world.schedule(world.now + interval_s, _STATE_PRIORITY, MEASUREMENT_EVENT, None)


def station_peers(world: SimulationWorld, node_id: str) -> tuple[str, ...]:
    """Base stations linked to ``node_id`` by a ``Logical Link`` in either direction, in the order
    the links name them."""
    return tuple(
        peer for peer in world.logical.adjacent_nodes(node_id) if is_base_station(world, peer)
    )


def serving_station(world: SimulationWorld, node_id: str) -> str | None:
    """The node's ``Serving Base Station``, or ``None`` when no station serves it.

    A ``routing.next_hop`` override on the node that names a station it is linked to serves it:
    the one for every destination first, then the others in destination order. Without one, the
    first station its ``Logical Links`` name does.
    """
    node = world.nodes[node_id]
    peers = station_peers(world, node_id)
    for destination in ("*", *sorted(key for key in node.next_hop_overrides if key != "*")):
        next_hop = node.next_hop_overrides.get(destination)
        if next_hop in peers:
            return next_hop
    return peers[0] if peers else None


def note_route_change(
    world: SimulationWorld, node_id: str, previous: str | None, reason: str
) -> None:
    """Record a ``Cell Handover`` when a routing change moved a terminal to another station."""
    node = world.nodes[node_id]
    current = serving_station(world, node_id)
    if node.role is not HANDOVER_ROLE or current == previous or current is None:
        return
    if previous is None:
        return  # attaching to a first station is not a handover
    node.handover_count += 1
    world.handovers.append(
        HandoverEventRecord(
            sim_time_s=world.now,
            node_id=node_id,
            previous_station_id=previous,
            target_station_id=current,
            reason=reason,
        )
    )
    world.emit(
        HANDOVER_EVENT,
        f"node:{node_id}",
        previous_station_id=previous,
        target_station_id=current,
        reason=reason,
        handover_count=node.handover_count,
    )


def node_view(world: SimulationWorld, owners: set[str]) -> dict[str, Any]:
    """What a view of one node carries about the node itself: where it is and how it moves."""
    if len(owners) != 1:
        return {}
    node = world.nodes[next(iter(owners))]
    position = node.position_at(world.now)
    velocity = node.velocity_at(world.now)
    return {
        "position_m": [float(value) for value in position],
        "velocity_mps": [float(value) for value in velocity],
    }


def neighbor_view(world: SimulationWorld, owners: set[str]) -> dict[str, Any]:
    """What a view carries about the stations its nodes hear and the one that serves them.

    A view of several nodes reports the strongest reading of each station among them.
    """
    tables = current_tables(world)
    rsrp: dict[str, float] = {}
    rsrq: dict[str, float] = {}
    doppler: dict[str, float] = {}
    for node_id in sorted(owners):
        table = tables.get(node_id)
        if table is None:
            continue  # a node that measures nothing
        for station, value in table.rsrp_dbm.items():
            if station not in rsrp or value > rsrp[station]:
                rsrp[station] = value
                rsrq[station] = table.rsrq_db[station]
                doppler[station] = table.doppler_hz[station]
    if len(owners) == 1:
        node_id = next(iter(owners))
        serving: str | None = serving_station(world, node_id)
        handovers = world.nodes[node_id].handover_count
        enabled = world.nodes[node_id].enabled
    else:
        serving = None
        handovers = sum(world.nodes[node_id].handover_count for node_id in owners)
        enabled = all(world.nodes[node_id].enabled for node_id in owners)
    return {
        "neighbor_rsrp_dbm": rsrp,
        "neighbor_rsrq_db": rsrq,
        "neighbor_doppler_hz": doppler,
        "serving_node_id": serving,
        "handover_count": handovers,
        "node_enabled": enabled,
        "measurement_time_s": world.measurements.taken_at_s,
    }
