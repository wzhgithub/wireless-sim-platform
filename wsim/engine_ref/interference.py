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
and it is registered only if it arrives while the reception lasts. The carrier sense of a CSMA
Radio Interface is on the same clock: it hears what has arrived at it, from a transmission's
arrival until a delay after its source stops radiating it, so a transmission that has left the
air is kept (``SimulationWorld.travelling``) while its radiation still travels — and a reception
that begins meanwhile picks it up too, from what arrives at it until the radiation has passed.
A scenario on the ground has no delay, and its intervals are dated as they always were.

The coupling graph itself is (re)built here: in full after a mobility or trace update, and only
around the Radio Interfaces a Control Knob has changed otherwise.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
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


def _subband_overlap(
    tx: Transmission, rx_tx: Transmission | None, edge: CouplingEdge
) -> tuple[float, float] | None:
    """Intersect optional OFDMA sub-bands of ``tx`` and ``rx_tx`` with ``edge``'s overlap band."""
    low_hz = edge.low_hz
    high_hz = edge.high_hz
    if tx.subband_center_hz is not None and tx.subband_bandwidth_hz is not None:
        half = 0.5 * tx.subband_bandwidth_hz
        low_hz = max(low_hz, tx.subband_center_hz - half)
        high_hz = min(high_hz, tx.subband_center_hz + half)
    if (
        rx_tx is not None
        and rx_tx.subband_center_hz is not None
        and rx_tx.subband_bandwidth_hz is not None
    ):
        half = 0.5 * rx_tx.subband_bandwidth_hz
        low_hz = max(low_hz, rx_tx.subband_center_hz - half)
        high_hz = min(high_hz, rx_tx.subband_center_hz + half)
    if high_hz <= low_hz:
        return None
    return low_hz, high_hz


def interval_of(
    world: SimulationWorld,
    tx: Transmission,
    edge: CouplingEdge,
    start_s: float,
    *,
    rx_tx: Transmission | None = None,
) -> InterfererInterval | None:
    """The interference ``tx`` delivers through ``edge`` from ``start_s`` until further notice."""
    overlap = _subband_overlap(tx, rx_tx, edge)
    if overlap is None:
        return None
    low_hz, high_hz = overlap
    return InterfererInterval(
        start_s=start_s,
        end_s=float("inf"),
        psd_dbm_hz=tx.src.tx_psd_dbm_hz + edge.coupling_db,
        rx_gain_db=edge.rx_gain_db,
        low_hz=low_hz,
        high_hz=high_hz,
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


def _stops_radiating_at(tx: Transmission) -> float:
    """When the source of ``tx`` stops, or stopped, radiating it: the end of its airtime, or the
    instant it was cut short. What it radiated last reaches a receiver a delay after this."""
    return tx.end_s if tx.stopped_s is None else tx.stopped_s


def _arrives_during(
    world: SimulationWorld, tx: Transmission, reception: Reception, start_s: float
) -> bool:
    """Whether interference from ``tx`` reaching the receiver of ``reception`` from ``start_s``
    arrives while the reception lasts: it has not stopped arriving before the wanted signal
    comes, nor started after that signal has passed. Where its source has stopped radiating it,
    what stopped is what arrives; on the air, it is what is still to be radiated."""
    window = reception.transmission
    return (
        start_s < window.arrival_end_s
        and reached_at(world, tx, reception.dst, _stops_radiating_at(tx)) > window.arrival_s
    )


def _prune_travelling_for(world: SimulationWorld, source_id: str) -> list[Transmission]:
    """Return unexpired travelling transmissions for ``source_id``, pruning stale entries."""
    items = world.travelling.get(source_id)
    if not items:
        return []
    horizon = world.now - world.longest_delay_s
    if all(item.stopped_s is not None and item.stopped_s > horizon for item in items):
        return items
    recent = [item for item in items if item.stopped_s is not None and item.stopped_s > horizon]
    if recent:
        world.travelling[source_id] = recent
    else:
        world.travelling.pop(source_id, None)
    return recent


def _coupling_into(
    world: SimulationWorld, receiver: InterfaceRuntime
) -> Iterator[tuple[Transmission, CouplingEdge]]:
    """Every transmission that may deliver interference to ``receiver``, with the edge it travels
    by: those on the air whose source couples into it, then — where the signal travels — those
    their source has stopped radiating and whose radiation has not finished arriving everywhere."""
    target_id = receiver.target_id
    incoming = world.coupling.edges_into(target_id)
    if not incoming:
        return
    if len(world.active) <= len(incoming):
        for tx in world.active:
            edge = world.coupling.edge(tx.src.target_id, target_id)
            if edge is not None:
                yield tx, edge
    else:
        by_target = world.by_target
        for edge in incoming:
            src_iface = by_target[edge.src_id]
            if src_iface.concurrent_txs:
                for tx in src_iface.concurrent_txs:
                    yield tx, edge
            elif src_iface.current_tx is not None:
                yield src_iface.current_tx, edge
    if world.travelling:
        for edge in incoming:
            for tx in _prune_travelling_for(world, edge.src_id):
                yield tx, edge


def _interval_from(
    world: SimulationWorld,
    tx: Transmission,
    edge: CouplingEdge,
    receiver: InterfaceRuntime,
    start_s: float,
    *,
    rx_tx: Transmission | None = None,
) -> InterfererInterval | None:
    """The interference ``tx`` delivers to ``receiver`` through ``edge`` from ``start_s``: until
    further notice while its source is still on the air, and until its radiation has finished
    arriving once its source has stopped radiating it and its ``tx_end`` has already run."""
    interval = interval_of(world, tx, edge, start_s, rx_tx=rx_tx)
    if interval is None:
        return None
    if tx.stopped_s is None:
        return interval
    return replace(interval, end_s=reached_at(world, tx, receiver, tx.stopped_s))


def register_transmission(world: SimulationWorld, tx: Transmission) -> None:
    """Couple a transmission that just went on the air into every in-flight reception."""
    if not tx.is_jammer and world.jammers:
        from wsim.engine_ref import faults

        faults.on_signal_detected(world, tx)
    outgoing = world.coupling.edges_out_of(tx.src.target_id)
    if not outgoing or not world.receptions:
        return
    for reception in world.receptions:
        if reception.transmission is tx or reception.mac_failure is not None:
            continue
        edge = outgoing.get(reception.dst.target_id)
        if edge is not None:
            start = max(
                reception.transmission.arrival_s, reached_at(world, tx, reception.dst, world.now)
            )
            if _arrives_during(world, tx, reception, start):
                iv = interval_of(world, tx, edge, start, rx_tx=reception.transmission)
                if iv is not None:
                    reception.interferers[tx] = iv


def register_reception(world: SimulationWorld, reception: Reception) -> None:
    """Pick up, for a reception that just started, every transmission whose signal is at its
    receiver or still to arrive there: those on the air, and those that have left it while their
    radiation travels."""
    if reception.mac_failure is not None:
        return
    for tx, edge in _coupling_into(world, reception.dst):
        if tx is reception.transmission:
            continue
        start = max(
            reception.transmission.arrival_s, reached_at(world, tx, reception.dst, tx.start_s)
        )
        if _arrives_during(world, tx, reception, start):
            iv = _interval_from(world, tx, edge, reception.dst, start, rx_tx=reception.transmission)
            if iv is not None:
                reception.interferers[tx] = iv


def end_transmission(world: SimulationWorld, tx: Transmission) -> None:
    """Take a transmission off the air: close the intervals it causes and drop its reception.

    The interference it causes stops at each receiver when its last radiation reaches it, a
    delay later. Its reception is dropped with it — unless the signal is still travelling, when
    the reception ends where the signal arrives and nothing cut the transmission short. Where
    the signal travels, the transmission is kept while its radiation may still be arriving
    somewhere: for the carrier sense, and for the receptions that begin meanwhile.
    """
    tx.stopped_s = world.now
    for reception in world.receptions:
        interval = reception.interferers.get(tx)
        if interval is not None:
            reception.interferers[tx] = replace(
                interval, end_s=reached_at(world, tx, reception.dst, world.now)
            )
    if tx in world.active:
        world.active.remove(tx)
    if world.delays_propagation:
        _keep_travelling(world, tx)
    if (
        tx.reception is not None
        and tx.reception in world.receptions
        and (tx.finished or not world.delays_propagation)
    ):
        world.receptions.remove(tx.reception)


def _keep_travelling(world: SimulationWorld, tx: Transmission) -> None:
    """Keep a transmission that has left the air while its radiation may still be arriving at a
    Radio Interface, with those of its source that are in the same case; let go of those whose
    radiation has arrived everywhere by now."""
    source_id = tx.src.target_id
    horizon = world.now - world.longest_delay_s
    recent = [
        item
        for item in (*world.travelling.get(source_id, ()), tx)
        if item.stopped_s is not None and item.stopped_s > horizon
    ]
    if recent:
        world.travelling[source_id] = recent
    else:
        world.travelling.pop(source_id, None)


def resync_receptions(world: SimulationWorld) -> None:
    """Re-match in-flight receptions with the coupling graph after an immediate knob commit.

    A coupling that appeared starts contributing now; one that disappeared stops now. Both cut
    the affected receptions into new time chunks. A transmission that has left the air couples
    by what is still arriving from it: from now until its radiation has passed.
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
        for tx, edge in _coupling_into(world, reception.dst):
            if tx is reception.transmission or tx in reception.interferers:
                continue
            if tx.stopped_s is None:
                # On the air: what it radiates from now on reaches the receiver a delay later.
                start = max(
                    reception.transmission.arrival_s,
                    reached_at(world, tx, reception.dst, world.now),
                )
            else:
                # Off the air: what arrives from now on is what it radiated before it stopped, and
                # nothing does once its radiation has passed the receiver.
                start = max(reception.transmission.arrival_s, world.now)
                if reached_at(world, tx, reception.dst, tx.stopped_s) <= start:
                    continue
            if _arrives_during(world, tx, reception, start):
                iv = _interval_from(
                    world, tx, edge, reception.dst, start, rx_tx=reception.transmission
                )
                if iv is not None:
                    reception.interferers[tx] = iv


def channel_busy(world: SimulationWorld, interface: InterfaceRuntime) -> bool:
    """Carrier sense of a CSMA Radio Interface, taken through the ``Interference Coupling`` graph.

    The medium is busy when the power coupled from the signals that reach the Radio Interface at
    this instant, summed inside its band, reaches the clear-channel threshold. Where the signal
    travels (ADR-0015, "Delay and Doppler") a transmission is heard from the instant its signal
    arrives until a delay after its source stops radiating it: a terminal that listens before it
    sends hears what has arrived at it, not what is being radiated elsewhere.
    """
    params = interface.mac
    assert isinstance(params, CsmaParams)
    threshold_dbm = interface.noise_dbm + params.cca_threshold_i_over_n_db
    power = 0.0
    for edge in world.coupling.edges_into(interface.target_id):
        source = world.by_target[edge.src_id]
        if edge.overlap_hz <= 0.0 or not _reaching(world, source, interface):
            continue
        power += db_to_linear(
            source.tx_psd_dbm_hz
            + edge.coupling_db
            + edge.rx_gain_db
            + 10.0 * math.log10(edge.overlap_hz)
        )
    return linear_to_db(power) >= threshold_dbm


def _reaching(world: SimulationWorld, source: InterfaceRuntime, receiver: InterfaceRuntime) -> bool:
    """Whether a signal of ``source`` is reaching ``receiver`` at this instant: from what it has
    on the air, or from what it has stopped radiating and is still travelling."""
    if source.current_tx is not None and _arrives_now(world, source.current_tx, receiver):
        return True
    if not world.travelling:
        return False
    return any(
        _arrives_now(world, tx, receiver) for tx in _prune_travelling_for(world, source.target_id)
    )


def _arrives_now(world: SimulationWorld, tx: Transmission, receiver: InterfaceRuntime) -> bool:
    """Whether the signal of ``tx`` is at ``receiver`` at the instant the world stands at: it
    began to arrive there a delay after its departure, and stops a delay after its source stopped
    radiating it."""
    stopped_s = tx.end_s if tx.stopped_s is None else tx.stopped_s
    delay_s = world.propagation_delay_s(tx.src, receiver, tx.start_s)
    return tx.start_s + delay_s <= world.now < stopped_s + delay_s


def refresh_coupling(world: SimulationWorld, interfaces: tuple[str, ...] | None) -> GraphDelta:
    """(Re)build the ``Interference Coupling`` graph and trace what changed.

    ``interfaces`` names the Radio Interfaces a Control Knob changed: only their incident pairs
    are re-evaluated and every other edge is kept. ``None`` rebuilds every edge.
    """
    snapshot = world.channel.coupling_snapshot_for(interfaces)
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
