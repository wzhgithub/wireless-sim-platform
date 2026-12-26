"""MAC layer: TDMA and CSMA transmit opportunities, and the completion of a transmission.

* ``mac.tdma.v1`` — the Radio Interface may start a transmission at the beginning of one of its
  TX slots; a transmission then runs for its whole airtime.
* ``mac.csma.v1`` — after a random backoff the Radio Interface senses the carrier through the
  ``Interference Coupling`` graph and transmits if the medium is clear, or backs off further.

Once a packet is on the air its fate belongs to the Unified Per-Packet Adjudication Chain at the
receiver. The MAC layer only records what stopped an attempt *before* it could be transmitted
(``NODE_FAILED``, ``LINK_OUTAGE``) or made reception impossible by construction
(``HALF_DUPLEX_BLOCKED``: the receiver was itself transmitting), and requeues lost attempts for
ARQ retransmission up to the MAC's ``max_tx_attempts``.
"""

from __future__ import annotations

from dataclasses import replace

from wsim.contracts import FailureReasonCode
from wsim.engine_ref import interference, knob_runtime, prb, traffic
from wsim.engine_ref.adjudication import ChainVerdict
from wsim.engine_ref.primitives import CsmaParams
from wsim.engine_ref.world import (
    PRIORITY_COMPLETION,
    PRIORITY_START,
    InterfaceRuntime,
    QueuedPacket,
    Reception,
    SimulationWorld,
    Transmission,
)


def on_tx_opportunity(world: SimulationWorld, payload: tuple[InterfaceRuntime, int]) -> None:
    """A TDMA TX slot of ``interface`` opened: transmit, then arm the next slot."""
    interface, epoch = payload
    interface.opportunity_pending = False
    if epoch != interface.slot_table_epoch:
        # Armed on a slot table that has since been replaced: re-arm on the current one.
        traffic.schedule_next(world, interface)
        return
    if interface.busy:
        traffic.schedule_next(world, interface)
        return
    if not interface.tx_slots:
        # The slot table changed since this opportunity was armed.
        traffic.schedule_next(world, interface)
        return
    drain_queue(world, interface)
    traffic.schedule_next(world, interface)


def on_csma_attempt(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """A CSMA backoff of ``interface`` expired: sense the carrier, then transmit or back off."""
    interface.opportunity_pending = False
    if interface.busy:
        traffic.schedule_next(world, interface)
        return
    params = interface.mac
    assert isinstance(params, CsmaParams)
    if interference.channel_busy(world, interface):
        # The medium stays busy: wait longer each time, up to the MAC's maximum backoff.
        wait_s = min(max(interface.busy_wait_s, params.slot_s) * 2.0, params.max_backoff_s)
        interface.busy_wait_s = wait_s
        world.schedule(world.now + wait_s, PRIORITY_START, "csma_attempt", interface)
        interface.opportunity_pending = True
        return
    interface.busy_wait_s = 0.0
    drain_queue(world, interface)
    traffic.schedule_next(world, interface)


def drain_queue(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """Start the head-of-queue transmission, recording every attempt the MAC stops before it."""
    for _ in range(len(interface.queue)):
        if interface.busy:
            return
        packet = interface.queue.pop(0)
        reason = pre_tx_failure(world, interface, packet)
        if reason is None:
            start_data_tx(world, interface, packet)
            return
        link = packet.link
        assert link is not None
        traffic.record(
            world,
            packet,
            (interface.node.node_id, interface.interface_id),
            link.target,
            reason,
            None,
        )
        traffic.requeue_for_retry(world, interface, packet)


def pre_tx_failure(
    world: SimulationWorld, interface: InterfaceRuntime, packet: QueuedPacket
) -> FailureReasonCode | None:
    """The MAC/topology condition that forbids transmitting ``packet`` now, if any."""
    if not interface.node.in_service:
        return FailureReasonCode.NODE_FAILED
    link = packet.link
    if link is not None and link.outage:
        return FailureReasonCode.LINK_OUTAGE
    if link is not None and not world.nodes[link.dst_node_id].in_service:
        return FailureReasonCode.NODE_FAILED
    return None


def start_data_tx(
    world: SimulationWorld, interface: InterfaceRuntime, packet: QueuedPacket
) -> None:
    """Put ``packet`` on the air from ``interface`` towards the next hop of its ``Logical Link``."""
    link = packet.link
    assert link is not None
    destination = world.interface(link.target)
    mcs = interface.mcs_override if interface.mcs_override is not None else packet.mcs
    tx = Transmission(
        kind="data",
        src=interface,
        start_s=world.now,
        end_s=world.now + world.phy.airtime_s(packet.size_bytes, mcs),
        dst=destination,
        packet=packet,
        mcs=mcs,
    )
    interface.current_tx = tx
    world.active.append(tx)
    # A half-duplex Radio Interface that is transmitting cannot receive at the same time.
    busy_receiver = FailureReasonCode.HALF_DUPLEX_BLOCKED if destination.busy else None
    reception = Reception(tx, destination, busy_receiver, receives=busy_receiver is None)
    if reception.receives:
        destination.receptions += 1
    tx.reception = reception
    world.receptions.append(reception)
    interference.register_reception(world, reception)
    interference.register_transmission(world, tx)
    world.schedule(tx.end_s, PRIORITY_COMPLETION, "tx_end", tx)


def on_tx_end(world: SimulationWorld, tx: Transmission) -> None:
    """A transmission reached the end of its airtime."""
    if tx.finished:
        # It was cut short before this, by its node leaving service, and everything it had to
        # do was done then. In particular it must not end whatever the node is sending now.
        return
    interface = tx.src
    interference.end_transmission(world, tx)
    interface.current_tx = None
    if tx.kind == "data":
        # Adjudicate with the state that applied while the packet was on the air: a Control Knob
        # commit waiting for this TX boundary is applied only afterwards, so the packet that
        # ended here is never evaluated with a value it was not sent with.
        complete_data_tx(world, tx)
    knob_runtime.on_interface_idle(world, interface)
    traffic.schedule_next(world, interface)


def cut_transmission(world: SimulationWorld, tx: Transmission, reason: FailureReasonCode) -> None:
    """End a data transmission before its airtime is over, as lost with ``reason``.

    A node that leaves service stops emitting at once, whatever it has on the air. The
    transmission is taken off the air now: the interference it was causing in other receptions
    stops here, and its own receiver stops receiving it. Its packet is recorded now, once, as an
    attempt that failed with the node, and is queued again for ARQ like any lost attempt. So every
    packet that goes on the air reaches exactly one terminal record, whatever the run does next:
    even a run that ends before the airtime would have. The record is dated at the end of that
    airtime, as every attempt is dated at the end of its own.

    The transmission's own ``tx_end`` event may still be waiting in the queue; when it fires it
    finds the transmission finished and changes nothing.
    """
    interface, packet, reception = tx.src, tx.packet, tx.reception
    interference.end_transmission(world, tx)
    tx.finished = True
    if interface.current_tx is tx:
        interface.current_tx = None
    if packet is None or reception is None:
        return
    if reception.receives:
        reception.receives = False
        reception.dst.receptions -= 1
    world.tracker.note_transmission()
    source = (interface.node.node_id, interface.interface_id)
    target = (reception.dst.node.node_id, reception.dst.interface_id)
    # Dated at the end of the airtime the transmission would have had, as every attempt is dated
    # at the end of its airtime; written now, so that it exists whatever the run does next.
    traffic.record(world, packet, source, target, reason, None, at_s=tx.end_s)
    traffic.requeue_for_retry(world, interface, packet)
    knob_runtime.on_interface_idle(world, interface)
    traffic.schedule_next(world, interface)
    if reception.dst.prb is not None:
        # The packet was an uplink grant the station gave: its slot goes on from here.
        prb.uplink_ended(world, reception.dst, interface)


def complete_data_tx(world: SimulationWorld, tx: Transmission) -> None:
    """Adjudicate a data transmission at its receiver through the Unified Per-Packet Chain."""
    packet, reception = tx.packet, tx.reception
    assert packet is not None and reception is not None
    interface, destination = tx.src, reception.dst
    if reception.receives:
        destination.receptions -= 1
    # Counted here, not at start: a transmission the end of the scenario cuts short is no attempt.
    world.tracker.note_transmission()
    source = (interface.node.node_id, interface.interface_id)
    target = (destination.node.node_id, destination.interface_id)
    if reception.mac_failure is not None:
        traffic.record(world, packet, source, target, reception.mac_failure, None)
        traffic.requeue_for_retry(world, interface, packet)
        if destination.prb is not None:
            # The receiver may be a station that left service while an uplink grant it gave was on
            # the air. The grant is over all the same, and the station's slot must go on from
            # here: kept waiting for it, the station would plan no slot for the rest of the run.
            prb.uplink_ended(world, destination, interface)
        return
    assert destination.chain is not None
    wanted = world.channel.wanted_channel(interface, destination, tx.start_s)
    interferers = [
        replace(interval, start_s=interval.start_s - tx.start_s, end_s=interval.end_s - tx.start_s)
        for interval in reception.interferers.values()
    ]
    lineage = packet.lineage
    verdict = destination.chain.adjudicate(
        wanted,
        interferers,
        payload_bytes=packet.size_bytes,
        mcs=tx.mcs,
        crc_stream_key=f"crc/{lineage.transmission_id}/a{lineage.attempt_id}",
    )
    _observe(world, destination, verdict)
    prb.note_verdict(world, interface, destination, verdict)
    world.edges_evaluated += verdict.interferer_count
    delivered_e2e = verdict.delivered and traffic.deliver(world, packet, destination.node)
    traffic.record(
        world, packet, source, target, verdict.failure_reason, verdict, delivered_e2e=delivered_e2e
    )
    world.emit(
        "packet_adjudicated",
        destination.target_id,
        transmission_id=lineage.transmission_id,
        flow_packet_id=lineage.flow_packet_id,
        tx_start_s=tx.start_s,
        tx_end_s=tx.end_s,
        effective_sinr_db=verdict.effective_sinr_db,
        header_sinr_db=verdict.header_sinr_db,
        chunk_count=verdict.chunk_count,
        interferer_count=verdict.interferer_count,
        jamming_dominant=verdict.jamming_dominant,
        outcome="delivered" if verdict.delivered else str(verdict.failure_reason),
    )
    knob_runtime.on_interface_idle(world, destination)
    if not verdict.delivered:
        traffic.requeue_for_retry(world, interface, packet)
    if destination.prb is not None:
        # The packet was an uplink grant the station gave: its slot goes on from here.
        prb.uplink_ended(world, destination, interface)


def _observe(world: SimulationWorld, destination: InterfaceRuntime, verdict: ChainVerdict) -> None:
    """Keep the receiver's most recent adjudication for ``Control Policy Plugin`` snapshots."""
    destination.adjudicated += 1
    destination.failed_adjudications += int(not verdict.delivered)
    destination.last_sinr_db = verdict.effective_sinr_db
    destination.last_interference_dbm = verdict.interference_dbm
    destination.last_noise_dbm = verdict.noise_dbm
    destination.last_rx_power_dbm = verdict.rx_power_dbm
    destination.last_sinr_time_s = world.now
