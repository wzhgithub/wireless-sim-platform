"""``Interference Coupling`` bookkeeping: who interferes with which reception, and when.

Interference is registered when it starts, not looked up when a reception ends:

* a transmission that goes on the air couples into every in-flight reception whose receiver it
  reaches in the ``Interference Coupling`` graph;
* a reception that starts picks up every transmission already on the air that couples into it.

Each registration is one :class:`~wsim.engine_ref.physics.InterfererInterval` holding the
interference density the transmitter delivers to the receiver over the bands' overlap. When the
interferer stops — or when a Control Knob removes the coupling mid-flight
  (``IMMEDIATE_WITH_CHUNK_SPLIT``) — the interval is closed, which is exactly what splits a
reception into time chunks.

In a scenario that names a ``Constellation`` every interval is dated where the interference
arrives at the receiver (ADR-0015, "Delay and Doppler"): it begins when what the interferer
radiates has travelled the range between the two, it ends a delay after the interferer stops,
and it is registered only if it arrives while the reception lasts. A scenario on the ground has
no delay, and its intervals are dated as they always were.

The coupling graph itself is (re)built here: in full after a mobility or trace update, and only
around the Radio Interfaces a Control Knob has changed otherwise.
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

from wsim.engine_ref.dual_graph import CouplingEdge, GraphDelta
from wsim.engine_ref.physics import InterfererInterval, db_to_linear, linear_to_db
from wsim.engine_ref.primitives import CsmaParams
from wsim.engine_ref.world import (
    PRIORITY_STATE,
    InterfaceRuntime,
    Reception,
    SimulationWorld,
    Transmission,
)


def interval_of(
    world: SimulationWorld, tx: Transmission, edge: CouplingEdge, start_s: float
) -> InterfererInterval:
    """The interference ``tx`` delivers through ``edge`` from ``start_s`` until further notice."""
    return InterfererInterval(
        start_s=start_s,
        end_s=float("inf"),
        psd_dbm_hz=tx.src.tx_psd_dbm_hz + edge.coupling_db,
        rx_gain_db=edge.rx_gain_db,
        low_hz=edge.low_hz,
        high_hz=edge.high_hz,
        is_jammer=tx.is_jammer,
    )


def reached_at(
    world: SimulationWorld,
    tx: Transmission,
    receiver: InterfaceRuntime,
    radiated_from_s: float,
) -> float:
    """When what ``tx`` radiates at ``radiated_from_s`` reaches ``receiver``: the delay of the path
    from its transmitter to ``receiver`` later. In a scenario that names no ``Constellation`` a
    signal arrives as it radiates, and this is ``radiated_from_s``."""
    return radiated_from_s + world.propagation_delay_s(tx.src, receiver, tx.start_s)


def _arrives_during(
    world: SimulationWorld, tx: Transmission, reception: Reception, start_s: float
) -> bool:
    """Whether interference from ``tx`` reaching the receiver of ``reception`` from ``start_s``
    arrives while the reception lasts: it has not stopped arriving before the wanted signal
    comes, nor started after that signal has passed."""
    window = reception.transmission
    return (
        start_s < window.arrival_end_s
        and reached_at(world, tx, reception.dst, tx.end_s) > window.arrival_s
    )


def register_transmission(world: SimulationWorld, tx: Transmission) -> None:
    """Couple a transmission that just went on the air into every in-flight reception."""
    for reception in world.receptions:
        if reception.transmission is tx or reception.mac_failure is not None:
            continue
        edge = world.coupling.edge(tx.src.target_id, reception.dst.target_id)
        if edge is not None:
            start = max(
                reception.transmission.arrival_s, reached_at(world, tx, reception.dst, world.now)
            )
            if _arrives_during(world, tx, reception, start):
                reception.interferers[tx] = interval_of(world, tx, edge, start)


def register_reception(world: SimulationWorld, reception: Reception) -> None:
    """Pick up, for a reception that just started, every transmission already on the air."""
    if reception.mac_failure is not None:
        return
    dst_id = reception.dst.target_id
    for tx in world.active:
        if tx is reception.transmission:
            continue
        edge = world.coupling.edge(tx.src.target_id, dst_id)
        if edge is not None:
            start = max(
                reception.transmission.arrival_s,
                reached_at(world, tx, reception.dst, tx.start_s),
            )
            if _arrives_during(world, tx, reception, start):
                reception.interferers[tx] = interval_of(world, tx, edge, start)


def end_transmission(world: SimulationWorld, tx: Transmission) -> None:
    """Take a transmission off the air: close the intervals it causes and drop its reception.

    The interference it causes stops at each receiver when its last radiation reaches it, a
    delay later. Its reception is dropped with it — unless the signal is still travelling, when
    the reception ends where the signal arrives and nothing cut the transmission short.
    """
    for reception in world.receptions:
        interval = reception.interferers.get(tx)
        if interval is not None:
            reception.interferers[tx] = replace(
                interval, end_s=reached_at(world, tx, reception.dst, world.now)
            )
    if tx in world.active:
        world.active.remove(tx)
    if (
        tx.reception is not None
        and tx.reception in world.receptions
        and (tx.finished or not world.delays_propagation)
    ):
        world.receptions.remove(tx.reception)


def resync_receptions(world: SimulationWorld) -> None:
    """Re-match in-flight receptions with the coupling graph after an immediate knob commit.

    A coupling that appeared starts contributing now; one that disappeared stops now. Both cut
    the affected receptions into new time chunks.
    """
    for reception in world.receptions:
        if reception.mac_failure is not None:
            continue
        dst_id = reception.dst.target_id
        for tx, interval in list(reception.interferers.items()):
            still_open = math.isinf(interval.end_s)
            if still_open and not world.coupling.has_edge(tx.src.target_id, dst_id):
                reception.interferers[tx] = replace(
                    interval, end_s=reached_at(world, tx, reception.dst, world.now)
                )
        for tx in world.active:
            if tx is reception.transmission or tx in reception.interferers:
                continue
            edge = world.coupling.edge(tx.src.target_id, dst_id)
            if edge is not None:
                start = max(
                    reception.transmission.arrival_s,
                    reached_at(world, tx, reception.dst, world.now),
                )
                if _arrives_during(world, tx, reception, start):
                    reception.interferers[tx] = interval_of(world, tx, edge, start)


def channel_busy(world: SimulationWorld, interface: InterfaceRuntime) -> bool:
    """Carrier sense of a CSMA Radio Interface, taken through the ``Interference Coupling`` graph.

    The medium is busy when the power coupled from the transmitters currently on the air, summed
    inside this Radio Interface's band, reaches the clear-channel threshold.
    """
    params = interface.mac
    assert isinstance(params, CsmaParams)
    threshold_dbm = interface.noise_dbm + params.cca_threshold_i_over_n_db
    power = 0.0
    for edge in world.coupling.edges_into(interface.target_id):
        source = world.by_target[edge.src_id]
        if source.current_tx is None or edge.overlap_hz <= 0.0:
            continue
        power += db_to_linear(
            source.tx_psd_dbm_hz
            + edge.coupling_db
            + edge.rx_gain_db
            + 10.0 * math.log10(edge.overlap_hz)
        )
    return linear_to_db(power) >= threshold_dbm


def refresh_coupling(world: SimulationWorld, interfaces: tuple[str, ...] | None) -> GraphDelta:
    """(Re)build the ``Interference Coupling`` graph and trace what changed.

    ``interfaces`` names the Radio Interfaces a Control Knob changed: only their incident pairs
    are re-evaluated and every other edge is kept. ``None`` rebuilds every edge.
    """
    snapshot = world.channel.coupling_snapshot()
    policy = world.scenario.interference_pruning
    if interfaces is None:
        delta = world.coupling.rebuild(snapshot, policy)
    else:
        delta = world.coupling.recompute(snapshot, policy, interfaces)
    world.emit(
        "interference_graph_recomputed",
        "global" if interfaces is None else interfaces[0],
        scope="all" if interfaces is None else "interfaces",
        interfaces=[] if interfaces is None else list(interfaces),
        added=[list(pair) for pair in delta.added],
        removed=[list(pair) for pair in delta.removed],
        edge_count=delta.edge_count,
        pairs_evaluated=delta.pairs_evaluated,
    )
    return delta


def on_graph_refresh(world: SimulationWorld, payload: Any) -> None:
    """Periodic full rebuild while nodes move or traced coupling losses change over time."""
    refresh_coupling(world, None)
    world.schedule(world.now + world.coupling_refresh_interval_s, PRIORITY_STATE, "graph_refresh")
