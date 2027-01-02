"""MAC layer: TDMA and CSMA transmit opportunities, and the completion of a transmission.

* ``mac.tdma.v1`` — the Radio Interface may start a transmission at the beginning of one of its
  TX slots; a transmission then runs for its whole airtime.
* ``mac.csma.v1`` — after a random backoff the Radio Interface senses the carrier through the
  ``Interference Coupling`` graph and transmits if the medium is clear, or backs off further.

Once a packet is on the air its fate belongs to the Unified Per-Packet Adjudication Chain at the
receiver. The MAC layer only records what stopped an attempt *before* it could be transmitted
(``NODE_FAILED``, ``LINK_OUTAGE``, ``NO_ROUTE``) or made reception impossible by construction
(``HALF_DUPLEX_BLOCKED``: the receiver was itself transmitting), and requeues lost attempts for
ARQ retransmission up to the MAC's ``max_tx_attempts``.

In a scenario that names a ``Constellation`` a transmission splits into a departure and an
arrival (ADR-0015, "Delay and Doppler"). The signal reaches the Radio Interface it is sent to
one delay of propagation later — the range over the speed of light — and the reception begins
there, with the rule of half duplex decided at that instant, and ends where the end of the
transmission arrives. The packet is then judged with the channel it was sent over, read at the
departure, and its record is dated by its arrival. A ``Transparent Payload`` is one radio path:
a packet sent through its satellite is judged once, at the ground node the satellite forwards
it to, and its delay is the sum of the two links'. A satellite that has no ``Feeder Station`` in
its sight carries nothing, and the attempt fails with ``LINK_OUTAGE`` before it goes on the air.
A scenario on the ground has no delay: a signal arrives as it is sent, and nothing changes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Literal

from wsim.contracts import FailureReasonCode
from wsim.engine_ref import interference, knob_runtime, ntn_timing, prb, traffic
from wsim.engine_ref.adjudication import ChainVerdict
from wsim.engine_ref.ntn_link import RadioLeg, is_satellite
from wsim.engine_ref.primitives import CsmaParams, PrbOfdmaParams, TdmaParams, UlGrantParams
from wsim.engine_ref.world import (
    PRIORITY_COMPLETION,
    PRIORITY_SIGNAL,
    PRIORITY_START,
    RX_BEGIN_EVENT,
    RX_END_EVENT,
    SIGNAL_ARRIVED_EVENT,
    InterfaceRuntime,
    QueuedPacket,
    Reception,
    SimulationWorld,
    Transmission,
)


@dataclass(frozen=True)
class Departure:
    """Where a packet goes on the air to: the Radio Interface that receives it, how long its
    signal travels, and the legs of its path — one, or the two of a ``Transparent Payload``."""

    destination: InterfaceRuntime
    delay_s: float
    legs: tuple[RadioLeg, RadioLeg] | None = None


def on_tx_opportunity(world: SimulationWorld, payload: tuple[InterfaceRuntime, int]) -> None:
    """A TDMA TX slot of ``interface`` opened: transmit, then arm the next slot."""
    interface, epoch = payload
    interface.opportunity_pending = False
    if interface.timing is not None:
        # One frame of the interface went by: it counts in the measures of the timing (ADR-0015).
        params = interface.mac
        assert isinstance(params, TdmaParams)
        ntn_timing.tick(interface, params.frame_duration_s)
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
        if params.enable_beb and interface.rng is not None:
            cw = min(
                params.contention_window_slots * (2**interface.backoff_stage), params.cw_max_slots
            )
            interface.backoff_stage = min(interface.backoff_stage + 1, 10)
            slots = int(interface.rng.random() * cw) + 1
            wait_s = min(slots * params.slot_s, params.max_backoff_s)
        else:
            # The medium stays busy: wait longer each time, up to the MAC's maximum backoff.
            wait_s = min(max(interface.busy_wait_s, params.slot_s) * 2.0, params.max_backoff_s)
        interface.busy_wait_s = wait_s
        world.schedule(world.now + wait_s, PRIORITY_START, "csma_attempt", interface)
        interface.opportunity_pending = True
        return
    interface.busy_wait_s = 0.0
    if params.enable_beb:
        interface.backoff_stage = 0
    drain_queue(world, interface)
    traffic.schedule_next(world, interface)


def drain_queue(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """Start the head-of-queue transmission, recording every attempt the MAC stops before it.

    Where the interface declares the timing of Release 17, the head of the queue is the first
    packet its slot has come for and a HARQ process can carry, and nothing is sent while a signal
    is arriving at an interface that does not transmit and receive at once (ADR-0015, "The timing
    of the radio interface").
    """
    for _ in range(len(interface.queue)):
        if interface.busy or ntn_timing.blocks_transmit(world, interface):
            return
        sendable = 0 if interface.timing is None else ntn_timing.first_sendable(interface)
        if sendable is None:
            return
        packet = interface.queue.pop(sendable)
        reason = pre_tx_failure(world, interface, packet)
        if reason is None:
            if start_data_tx(world, interface, packet):
                return
            continue  # the path was down: the attempt is recorded and queued again already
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


def _leaves_on_a_service_link(packet: QueuedPacket) -> bool:
    """Whether ``packet``'s next hop is over its sender's ``Service Link``: an uplink of a terminal
    towards a satellite, as against a gateway's downlink over its ``Feeder Link``."""
    link = packet.link
    return link is not None and link.link_role.value == "service"


def pre_tx_failure(
    world: SimulationWorld, interface: InterfaceRuntime, packet: QueuedPacket
) -> FailureReasonCode | None:
    """The MAC/topology condition that forbids transmitting ``packet`` now, if any."""
    if not interface.node.in_service:
        return FailureReasonCode.NODE_FAILED
    if (
        interface.node.handover_resume_s > 0.0
        and world.now < interface.node.handover_resume_s - 1e-12
    ):
        return FailureReasonCode.LINK_OUTAGE
    link = packet.link
    if link is not None and link.outage:
        return FailureReasonCode.LINK_OUTAGE
    if link is not None and not world.nodes[link.dst_node_id].in_service:
        return FailureReasonCode.NODE_FAILED
    return None


def departure_of(
    world: SimulationWorld, interface: InterfaceRuntime, packet: QueuedPacket
) -> Departure | FailureReasonCode:
    """Where ``packet`` leaves ``interface`` for: the next hop of its ``Logical Link``, or — over
    a ``Transparent Payload`` — the node on the ground the satellite forwards it to.

    The delay is the range over the speed of light at the departure, summed over the legs. A
    path that cannot be taken is the failure its record carries.
    """
    link = packet.link
    assert link is not None
    next_hop = world.nodes[link.dst_node_id]
    routing = world.satellite_routing
    if routing is not None:
        # A Regenerative Payload judges the packet where it arrives and sends it on. A satellite
        # that reaches no Feeder Station, directly or over the Inter-Satellite Links, carries
        # nothing for its terminals (ADR-0015).
        if (
            next_hop.regenerative_payload
            and next_hop.node_id != packet.dst_node_id
            and not routing.reaches(next_hop.node_id, packet.dst_node_id)
        ):
            return FailureReasonCode.LINK_OUTAGE
        destination = world.interface(link.target)
        if (is_satellite(next_hop) or is_satellite(interface.node)) and not (
            world.channel.leg_is_up(RadioLeg(interface, destination), world.now)
        ):
            # Every leg with a satellite at an end is asked whether it stands at the departure:
            # the satellite serves the node on the ground — it stands in one of its beams — or the
            # Inter-Satellite Link still joins the two. The rule's table was made at its last
            # update; a link is asked at each departure over it.
            return FailureReasonCode.LINK_OUTAGE
    if not next_hop.transparent_payload:
        destination = world.interface(link.target)
        return Departure(destination, world.propagation_delay_s(interface, destination))
    second = traffic.route_or_reason(world, next_hop, packet.dst_node_id)
    if isinstance(second, FailureReasonCode):
        return second
    if is_satellite(world.nodes[second.dst_node_id]):
        # A Transparent Payload forwards to the ground; a chain through two satellites is not
        # one radio path.
        return FailureReasonCode.NO_ROUTE
    if not world.channel.satellite_is_fed(world.interface(link.target), world.now):
        # The satellite serves the terminal but has no Feeder Station in its sight: it carries
        # nothing for it.
        return FailureReasonCode.LINK_OUTAGE
    legs = (
        RadioLeg(interface, world.interface(link.target)),
        RadioLeg(world.interface(second.source), world.interface(second.target)),
    )
    if not all(world.channel.leg_is_up(leg, world.now) for leg in legs):
        return FailureReasonCode.LINK_OUTAGE
    delay_s = sum(
        world.propagation_delay_s(leg.transmitter, leg.receiver, world.now) for leg in legs
    )
    return Departure(legs[-1].receiver, delay_s, legs)


def start_data_tx(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    packet: QueuedPacket,
    *,
    subband_center_hz: float | None = None,
    subband_bandwidth_hz: float | None = None,
    concurrent: bool = False,
) -> bool:
    """Put ``packet`` on the air from ``interface`` towards the next hop of its ``Logical Link``.

    Returns whether it went on the air. A packet whose path is down — a satellite with no
    ``Feeder Station`` in its sight, or none serving a node on the ground — is recorded as
    ``LINK_OUTAGE`` and queued again, as an attempt the MAC stops, and nothing radiates.
    """
    link = packet.link
    assert link is not None
    departure = departure_of(world, interface, packet)
    if isinstance(departure, FailureReasonCode):
        source = (interface.node.node_id, interface.interface_id)
        traffic.record(world, packet, source, link.target, departure, None)
        traffic.requeue_for_retry(world, interface, packet)
        return False
    destination = departure.destination
    mcs = interface.mcs_override if interface.mcs_override is not None else packet.mcs
    timing = None
    if interface.timing is not None:
        route: ntn_timing.TimingRoute | None = None
        if departure.legs is not None:
            route = ntn_timing.route_of(
                world, departure.legs, uplink=_leaves_on_a_service_link(packet)
            )
        elif destination.node.regenerative_payload or interface.node.regenerative_payload:
            # Opt-in Release 17 timing over a Regenerative Payload single service hop:
            # RTT = 2 * service_delay_s (gateway_id == satellite_id signals zero feeder leg).
            uplink = _leaves_on_a_service_link(packet)
            sat_id = (
                destination.node.node_id
                if destination.node.regenerative_payload
                else interface.node.node_id
            )
            term_id = (
                interface.node.node_id
                if destination.node.regenerative_payload
                else destination.node.node_id
            )
            route = ntn_timing.TimingRoute(uplink, sat_id, term_id, sat_id)
        if route is not None:
            interface.timing.route = route
            timing = ntn_timing.timing_of_departure(
                world,
                interface,
                route,
                ntn_timing.slot_index_at(world, interface, world.now),
                world.now,
            )
            try:
                process = ntn_timing.take_process(interface, packet)
            except AssertionError:
                # No process can carry it after all: it waits, as one whose slot has not come.
                traffic.enqueue(world, interface.node, packet, admitted=False)
                return False
            if process.index in interface.timing.declaration.feedback_disabled:
                timing = replace(timing, feedback_off=True)
    effective_bw = (
        subband_bandwidth_hz if subband_bandwidth_hz is not None else interface.bandwidth_hz
    )
    phy_for_tx = destination.chain._phy if destination.chain is not None else world.phy
    tx = Transmission(
        kind="data",
        src=interface,
        start_s=world.now,
        end_s=world.now + phy_for_tx.airtime_s(packet.size_bytes, mcs, bandwidth_hz=effective_bw),
        dst=destination,
        packet=packet,
        mcs=mcs,
        delay_s=departure.delay_s,
        timing=timing,
        subband_center_hz=subband_center_hz,
        subband_bandwidth_hz=subband_bandwidth_hz,
    )
    if concurrent:
        interface.concurrent_txs.append(tx)
    else:
        interface.current_tx = tx
    world.active.append(tx)
    if not world.delays_propagation:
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
        return True
    # The signal travels: the reception begins where it arrives, and the packet is judged then
    # with the channel it was sent over, read now.
    reception = Reception(
        tx,
        destination,
        None,
        receives=False,
        wanted=world.channel.wanted_channel(interface, destination, world.now, legs=departure.legs),
    )
    tx.reception = reception
    world.receptions.append(reception)
    interference.register_reception(world, reception)
    interference.register_transmission(world, tx)
    world.schedule(tx.end_s, PRIORITY_COMPLETION, "tx_end", tx)
    world.schedule(tx.arrival_s, PRIORITY_SIGNAL, RX_BEGIN_EVENT, tx)
    world.schedule(tx.arrival_end_s, PRIORITY_COMPLETION, RX_END_EVENT, tx)
    return True


def on_tx_end(world: SimulationWorld, tx: Transmission) -> None:
    """A transmission reached the end of its airtime: its source is free to send again."""
    if tx.finished:
        # It was cut short before this, by its node leaving service, and everything it had to
        # do was done then. In particular it must not end whatever the node is sending now.
        return
    interface = tx.src
    interference.end_transmission(world, tx)
    if tx in interface.concurrent_txs:
        interface.concurrent_txs.remove(tx)
    if interface.current_tx is tx:
        interface.current_tx = None
    ntn_timing.note_transmission_end(interface, tx.end_s)
    if tx.kind == "data" and not world.delays_propagation:
        # Adjudicate with the state that applied while the packet was on the air: a Control Knob
        # commit waiting for this TX boundary is applied only afterwards, so the packet that
        # ended here is never evaluated with a value it was not sent with.
        complete_data_tx(world, tx)
    knob_runtime.on_interface_idle(world, interface)
    traffic.schedule_next(world, interface)


def on_rx_begin(world: SimulationWorld, tx: Transmission) -> None:
    """The signal of ``tx`` reached the Radio Interface it was sent to: its reception begins.

    The rule of half duplex is decided at this instant — an interface transmitting now receives
    nothing, one free now receives — unless its node has left service while the signal travelled,
    which has already failed the reception.
    """
    if tx.finished:
        return  # cut short before its signal arrived; nothing is judged
    reception = tx.reception
    assert reception is not None
    destination = reception.dst
    if reception.mac_failure is None:
        blocked = (
            FailureReasonCode.HALF_DUPLEX_BLOCKED
            if destination.busy or ntn_timing.blocks_receive(world, destination)
            else None
        )
        reception.mac_failure = blocked
        reception.receives = blocked is None
        if reception.receives:
            destination.receptions += 1
        else:
            reception.interferers.clear()
    packet = tx.packet
    world.emit(
        SIGNAL_ARRIVED_EVENT,
        destination.target_id,
        transmission_id="" if packet is None else packet.lineage.transmission_id,
        flow_packet_id="" if packet is None else packet.lineage.flow_packet_id,
        tx_start_s=tx.start_s,
        arrival_s=tx.arrival_s,
        delay_s=tx.delay_s,
        received=reception.receives,
    )


def on_rx_end(world: SimulationWorld, tx: Transmission) -> None:
    """The signal of ``tx`` has passed the Radio Interface it was sent to: the packet is judged."""
    if tx.finished:
        return  # cut short: its attempt was recorded where it was cut
    complete_data_tx(world, tx)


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
    finds the transmission finished and changes nothing. Where the signal has not arrived yet,
    its arrival finds the same and judges nothing.
    """
    interface, packet, reception = tx.src, tx.packet, tx.reception
    tx.finished = True
    interference.end_transmission(world, tx)
    ntn_timing.note_transmission_end(interface, world.now)
    if tx in interface.concurrent_txs:
        interface.concurrent_txs.remove(tx)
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
    """Adjudicate a data transmission at its receiver through the Unified Per-Packet Chain.

    Where the signal travels, this runs where the reception ends — the end of the transmission
    moved by its delay — and the record is dated by that arrival.
    """
    packet, reception = tx.packet, tx.reception
    assert packet is not None and reception is not None
    interface, destination = tx.src, reception.dst
    if world.delays_propagation and reception in world.receptions:
        world.receptions.remove(reception)
    if reception.receives:
        destination.receptions -= 1
    # Counted here, not at start: a transmission the end of the scenario cuts short is no attempt.
    world.tracker.note_transmission()
    source = (interface.node.node_id, interface.interface_id)
    target = (destination.node.node_id, destination.interface_id)
    if reception.mac_failure is not None:
        traffic.record(world, packet, source, target, reception.mac_failure, None)
        # The two parts of the satellite line, joined: the packet goes back to its queue bound for
        # the slot the timing of Release 17 lets it be sent in, or for any slot where the interface
        # declares none; and a packet an uplink grant carried has ended, so the station's slot goes
        # on from here.
        traffic.requeue_for_retry(
            world, interface, packet, earliest_slot=_released(interface, tx, False)
        )
        if destination.prb is not None:
            # The receiver may be a station that left service while an uplink grant it gave was on
            # the air. The grant is over all the same, and the station's slot must go on from
            # here: kept waiting for it, the station would plan no slot for the rest of the run.
            prb.uplink_ended(world, destination, interface)
        return
    assert destination.chain is not None
    wanted = (
        reception.wanted
        if reception.wanted is not None
        else world.channel.wanted_channel(interface, destination, tx.start_s)
    )
    if (
        tx.subband_bandwidth_hz is not None
        and tx.subband_bandwidth_hz < interface.bandwidth_hz
        and wanted.rx_power_dbm is not None
        and wanted.noise_dbm is not None
    ):
        bw_ratio_db = 10.0 * math.log10(tx.subband_bandwidth_hz / interface.bandwidth_hz)
        wanted = replace(
            wanted,
            rx_power_dbm=wanted.rx_power_dbm + bw_ratio_db,
            noise_dbm=wanted.noise_dbm + bw_ratio_db,
        )
    interferers = [
        replace(
            interval,
            start_s=interval.start_s - tx.arrival_s,
            end_s=interval.end_s - tx.arrival_s,
        )
        for interval in reception.interferers.values()
    ]
    lineage = packet.lineage
    harq_mode: Literal["none", "chase", "ir"] = (
        interface.mac.harq_combining
        if isinstance(interface.mac, (TdmaParams, CsmaParams, PrbOfdmaParams, UlGrantParams))
        else "none"
    )
    prior_linear, prior_attempts = (
        destination.harq_buffer.get(lineage.flow_packet_id, (0.0, 0))
        if harq_mode != "none"
        else (0.0, 0)
    )
    verdict = destination.chain.adjudicate(
        wanted,
        interferers,
        payload_bytes=packet.size_bytes,
        mcs=tx.mcs,
        crc_stream_key=f"crc/{lineage.transmission_id}/a{lineage.attempt_id}",
        harq_combining=harq_mode,
        harq_prior_sinr_linear=prior_linear,
        harq_attempt=prior_attempts + 1,
        bandwidth_hz=tx.subband_bandwidth_hz,
    )
    if harq_mode != "none":
        if verdict.delivered or lineage.attempt_id >= interface.max_tx_attempts:
            destination.harq_buffer.pop(lineage.flow_packet_id, None)
        elif verdict.effective_sinr_db is not None and math.isfinite(verdict.effective_sinr_db):
            # Store accumulated linear SINR for soft combining on the next HARQ attempt.
            destination.harq_buffer[lineage.flow_packet_id] = (
                10.0 ** (verdict.effective_sinr_db / 10.0),
                prior_attempts + 1,
            )
    if isinstance(interface.mac, CsmaParams) and interface.mac.enable_beb:
        if verdict.delivered:
            interface.backoff_stage = 0
        else:
            interface.backoff_stage = min(interface.backoff_stage + 1, 10)
    _observe(world, destination, verdict)
    ntn_timing.note_reception_end(destination, tx.arrival_end_s)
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
    # The two parts of the satellite line, joined: the HARQ process that carried the block is kept
    # as the timing of Release 17 times it and the packet goes back to its queue bound for the slot
    # it may be sent in; and, whether the block was delivered or not, a packet an uplink grant
    # carried has ended, so the station's slot goes on from here.
    if not verdict.delivered:
        traffic.requeue_for_retry(
            world, interface, packet, earliest_slot=_released(interface, tx, False)
        )
    else:
        _released(interface, tx, True)
    if destination.prb is not None:
        prb.uplink_ended(world, destination, interface)


def _released(interface: InterfaceRuntime, tx: Transmission, delivered: bool) -> int | None:
    """Keep the HARQ process that carried the transport block of ``tx`` as Release 17 times it
    after the verdict ``delivered``, and give the slot its retransmission may be sent in when the
    verdict was negative; ``None`` where the interface declares no timing or the block was
    acknowledged."""
    if interface.timing is None or tx.timing is None:
        return None
    return ntn_timing.on_verdict(interface.timing.world, interface, tx, delivered)


def _observe(world: SimulationWorld, destination: InterfaceRuntime, verdict: ChainVerdict) -> None:
    """Keep the receiver's most recent adjudication for ``Control Policy Plugin`` snapshots."""
    destination.adjudicated += 1
    destination.failed_adjudications += int(not verdict.delivered)
    destination.last_sinr_db = verdict.effective_sinr_db
    destination.last_interference_dbm = verdict.interference_dbm
    destination.last_noise_dbm = verdict.noise_dbm
    destination.last_rx_power_dbm = verdict.rx_power_dbm
    destination.last_sinr_time_s = world.now
