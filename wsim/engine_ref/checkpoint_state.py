"""The run state of a :class:`~wsim.engine_ref.world.SimulationWorld` as a checkpoint holds it.

:func:`export_state` writes what a run needs to go on; :func:`import_state` reads it back into a
world freshly built from the same plan. A world restored that way continues exactly where the
saved one stopped: the same packets are adjudicated with the same verdicts, the same random numbers
are drawn and the same events are traced, because it holds the same queues, the same transmissions
on the air, the same event heap and the same generator states.

What is derived — the nodes and Radio Interfaces, the primitives, the channel authority, the
antenna grids and the fading phasor tables — is rebuilt from the plan and the files and is not
written to the checkpoint. The channel a packet was sent over, where the signal travels, is not
derived: a ``Control Knob`` may change the state it was read from before the packet is judged, so
the wanted channel is written with the reception it belongs to.

A transmission that travels carries its delay of propagation, and its arrival and its end are
events of the queue like any other (ADR-0015, "Delay and Doppler"). A Radio Interface that
declares the timing of Release 17 carries besides the HARQ processes it keeps for each destination
it sends to, the instants its last transmission and its last reception ended, and the time it
waited for a feedback; a packet waiting at it carries the first slot it may be sent in
(ADR-0015, "The timing of the radio interface"). What has left the air and
is still travelling towards the Radio Interfaces that may hear it is written too, so that the
carrier sense of a resumed run hears what a listener would hear were the run unbroken, and a
reception that begins after the resume is interfered with by what is still arriving.

What the run produced is not written either, except as counts and sums. A run resumed from a
checkpoint holds the packet records, the engine events, the ``Physical Resource Block`` allocations
and the ``Cell Handover`` records it makes from the checkpoint on; what came before is kept in its
:attr:`~wsim.engine_ref.world.SimulationWorld.resume_tally`, so that its metrics still describe
the whole run. A checkpoint therefore stays small however long the run already was: its size
follows the number of nodes, of Radio Interfaces and of transmissions in flight, and nothing else.

Runtime objects refer to each other (a transmission to its reception, a queued event to the
interface it will fire on). They are written by number or by id and joined again on reading:
``{"$ref:tx": n}`` is the ``n``-th transmission written, ``{"$ref:rx": n}`` the ``n``-th reception,
``{"$ref:iface": id}``, ``{"$ref:flow": id}`` and ``{"$ref:jammer": id}`` name a Radio Interface, a
traffic flow and a jammer by id, and ``{"$ref:event": id}`` names an event of the
``DISCRETE_EVENT_STREAM``.

A state is read in two steps. It is first read and checked whole, and a world is changed only once
all of it has been read: a reference to something the checkpoint does not hold, an id the plan
does not know, or a time that contradicts the checkpoint's header refuses the file with
:class:`~wsim.contracts.errors.SchemaValidationError` and leaves the world as it was.
"""

from __future__ import annotations

import heapq
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np
import numpy.typing as npt

from wsim.contracts import (
    ChannelAuthorityMode,
    FailureReasonCode,
    PacketLineage,
    ScheduledKnobCommit,
    SchemaValidationError,
    WsimError,
)
from wsim.engine_ref.adjudication import WantedChannel
from wsim.engine_ref.dual_graph import CouplingEdge
from wsim.engine_ref.knobs import KnobCommitState, PendingKnobCommit
from wsim.engine_ref.measurements import MeasurementRun, NeighborTable
from wsim.engine_ref.ntn_timing import (
    NTN_TIMING,
    SentTiming,
    TimingParams,
    TimingRoute,
    parse_timing,
)
from wsim.engine_ref.physics import InterfererInterval
from wsim.engine_ref.prb import (
    GRANT_EVENT as PRB_GRANT_EVENT,
)
from wsim.engine_ref.prb import (
    SLOT_EVENT as PRB_SLOT_EVENT,
)
from wsim.engine_ref.prb import LinkHistory, PrbGrant, PrbState
from wsim.engine_ref.primitives import (
    CsmaParams,
    PrbOfdmaParams,
    TdmaParams,
    TxOnlyParams,
    UlGrantParams,
)
from wsim.store.rng import SeededRng

if TYPE_CHECKING:
    from wsim.engine_ref.world import (
        InterfaceRuntime,
        QueuedPacket,
        Reception,
        RunTally,
        SimulationWorld,
        Transmission,
    )

#: What a checkpoint's ``state`` says it is, so that a state written in another layout is refused.
STATE_FORMAT = "wsim.engine_ref.world/4"

#: Fields of a state in which an infinite number is what the engine computes: an interval with no
#: end, a signal that is absent. Everywhere else, and everywhere for ``NaN``, such a number
#: refuses the checkpoint.
INFINITE_ALLOWED = frozenset(
    {
        "end_s",
        "rx_power_dbm",
        "effective_sinr_db",
        "sinr_db",
        "noise_dbm",
        "interference_dbm",
        "last_sinr_db",
        "last_rx_power_dbm",
        "last_noise_dbm",
        "last_interference_dbm",
        "floor_dbm",
        # The instants a half-duplex interface last transmitted and last received, before it has
        # done either (wsim.engine_ref.ntn_timing).
        "last_tx_end_s",
        "last_rx_end_s",
    }
)

NDArrayF = npt.NDArray[np.float64]


def _transmission_events() -> frozenset[str]:
    """The event kinds whose payload is a transmission, from the world's module, which this module
    does not import as a whole: the world's handlers are resolved through its readers."""
    from wsim.engine_ref.world import TRANSMISSION_EVENTS

    return TRANSMISSION_EVENTS


# Reference marks, and the event kinds whose payload is a reference of each kind.
_TX = "$ref:tx"
_RX = "$ref:rx"
_IFACE = "$ref:iface"
_FLOW = "$ref:flow"
_JAMMER = "$ref:jammer"
_EVENT = "$ref:event"
_INTERFACE_EVENTS = frozenset({"csma_attempt", PRB_SLOT_EVENT, PRB_GRANT_EVENT})
_SLOT_TABLE_EVENTS = frozenset({"tx_opportunity"})  # (interface, slot-table epoch)
_PENDING_EVENTS = frozenset({"knob_due", "knob_frame"})
_PLAIN_EVENTS = frozenset(  # no payload
    {"graph_refresh", "neighbor_measurement", "satellite_geometry", "satellite_routing"}
)

#: Tables of the lineage tracker, by the names it keeps them under. The tracker publishes counts
#: from them and no way to read or set them; a checkpoint compacts them to what is still needed.
_SEQUENCE = "_sequence"
_GENERATED_AT = "_generated_at"
_DELIVERED_AT = "_delivered_at"
_HOPS_DELIVERED = "_hops_delivered"


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def export_state(world: SimulationWorld) -> dict[str, Any]:
    """What a run needs to go on, as plain data, with what it produced so far counted."""
    transmissions, receptions, tx_ref, rx_ref = _numbered(world)
    # The beam target of each satellite given one (wsim.engine_ref.satellites), written only where
    # one is set: a run without a target writes the state it wrote before targets were kept.
    beam_targets = world.satellites.export_beam_targets()
    return {
        "format": STATE_FORMAT,
        "now": world.now,
        "sequence": world._sequence,
        "edges_evaluated": world.edges_evaluated,
        "needs_refresh": world._needs_refresh,
        "state_epoch": world.state_epoch,
        "measurement_interval_s": world.measurement_interval_s,
        "tally": _tally(world),
        "tracker": _tracker_state(world),
        # What the run remembers of each terminal in a satellite network: its service, its beam and
        # its two counts of handovers (wsim.engine_ref.satellites).
        "satellite_service": world.satellites.export_service(),
        # The instant at which the rule of routing of a Regenerative Payload was last read, written
        # only where there is one; the table itself is read again there by a run that resumes
        # (wsim.engine_ref.inter_satellite).
        **(
            {"satellite_routing": world.satellite_routing.export_state()}
            if world.satellite_routing is not None
            else {}
        ),
        # Where the beams of each satellite given a beam target point, written only where one is
        # set (wsim.engine_ref.satellites): the beams that say where a grant goes and those that
        # judge a packet are steered alike in a run that resumes.
        **({"satellite_beam_targets": beam_targets} if beam_targets else {}),
        "nodes": [
            [
                node.node_id,
                {
                    "failed": node.failed,
                    "enabled": node.enabled,
                    "next_hop_overrides": dict(node.next_hop_overrides),
                    "handover_count": node.handover_count,
                },
            ]
            for node in world.nodes.values()
        ],
        "links_in_outage": [link.link_id for link in world.logical.links.values() if link.outage],
        "logical_recomputations": world.logical.recomputations,
        "interfaces": [
            [interface.target_id, _write_interface(interface, tx_ref)]
            for interface in world.interfaces
        ],
        "jammers": [
            [
                jammer.jammer_id,
                {
                    "window_open": jammer.window_open,
                    "forced_enabled": jammer.forced_enabled,
                    "transmission": tx_ref(jammer.transmission),
                },
            ]
            for jammer in world.jammers
        ],
        "flows": [
            [
                flow.spec.flow_id,
                {"emitted": flow.emitted, "rng": rng_state(flow.rng)},
            ]
            for flow in world.flows.values()
        ],
        "transmissions": [_write_transmission(tx, tx_ref, rx_ref) for tx in transmissions],
        "on_air": len(world.active),
        "receptions": [_write_reception(reception, tx_ref) for reception in receptions],
        "in_flight": len(world.receptions),
        # What has left the air and is still travelling: the carrier sense hears it, and so does
        # a reception that begins while it still arrives.
        "travelling": [
            [source_id, [tx_ref(tx) for tx in recent]]
            for source_id, recent in world.travelling.items()
        ],
        "knob_waiters": [_write_pending(pending) for pending in world.knob_waiters],
        "queue": [
            [time_s, priority, sequence, kind, _write_event_payload(kind, payload, tx_ref)]
            for time_s, priority, sequence, kind, payload in sorted(world._queue)
        ],
        "coupling": {
            "edges": [
                [
                    edge.src_id,
                    edge.dst_id,
                    edge.coupling_db,
                    edge.rx_gain_db,
                    edge.low_hz,
                    edge.high_hz,
                ]
                for edge in world.coupling.edges()
            ],
            "evaluations": world.coupling.evaluations,
        },
        # Neighbour measurements are kept only when they are taken on a period: a view then
        # reports the last ones taken, which are not those of the current instant. On demand they
        # are those of the instant a view is asked at, and are taken again when first asked.
        "measurements": _measurement_state(world),
    }


def _numbered(
    world: SimulationWorld,
) -> tuple[
    list[Transmission],
    list[Reception],
    Callable[[Transmission | None], dict[str, int] | None],
    Callable[[Reception | None], dict[str, int] | None],
]:
    """Number the transmissions and receptions a checkpoint refers to, and give the two writers
    of references.

    They are numbered as they are first met. Those on the air and in flight come first; a
    transmission that was cut short and is still owed its ``tx_end`` event is written after them.
    Every place a reference can come from is walked — the interfaces, the jammers, the
    receptions, the transmissions, and the queued events — until one pass adds nothing, so that no
    reference is written before the object it names has a number.
    """
    transmissions: list[Transmission] = []
    receptions: list[Reception] = []
    tx_number: dict[int, int] = {}
    rx_number: dict[int, int] = {}

    def tx_ref(tx: Transmission | None) -> dict[str, int] | None:
        if tx is None:
            return None
        if id(tx) not in tx_number:
            tx_number[id(tx)] = len(transmissions)
            transmissions.append(tx)
        return {_TX: tx_number[id(tx)]}

    def rx_ref(reception: Reception | None) -> dict[str, int] | None:
        if reception is None:
            return None
        if id(reception) not in rx_number:
            rx_number[id(reception)] = len(receptions)
            receptions.append(reception)
        return {_RX: rx_number[id(reception)]}

    for tx in world.active:
        tx_ref(tx)
    for recent in world.travelling.values():
        for tx in recent:
            tx_ref(tx)
    for reception in world.receptions:
        rx_ref(reception)
    size = -1
    while size != len(transmissions) + len(receptions):
        size = len(transmissions) + len(receptions)
        for tx in list(transmissions):
            rx_ref(tx.reception)
        for reception in list(receptions):
            for interferer in reception.interferers:
                tx_ref(interferer)
        for interface in world.interfaces:
            tx_ref(interface.current_tx)
        for jammer in world.jammers:
            tx_ref(jammer.transmission)
        for _time_s, _priority, _sequence, kind, payload in world._queue:
            if kind in _transmission_events():
                tx_ref(payload)
    return transmissions, receptions, tx_ref, rx_ref


def _tally(world: SimulationWorld) -> dict[str, Any]:
    """What the run produced so far over its whole length: what came before a checkpoint it was
    resumed from, added to what it produced since."""
    tally = world.resume_tally
    failures = Counter(tally.failure_reasons)
    failures.update(
        record.failure_reason.value for record in world.records if record.failure_reason is not None
    )
    sinrs = [
        float(record.effective_sinr_db)
        for record in world.records
        if record.effective_sinr_db is not None
    ]
    return {
        "packet_records": tally.packet_records + len(world.records),
        "engine_events": tally.engine_events + len(world.events),
        "failure_reasons": dict(sorted(failures.items())),
        "sinr_sum_db": tally.sinr_sum_db + sum(sinrs),
        "sinr_count": tally.sinr_count + len(sinrs),
        "handovers": tally.handovers + len(world.handovers),
        "prb_allocations": tally.prb_allocations + len(world.prb_allocations),
    }


def _tracker_state(world: SimulationWorld) -> dict[str, Any]:
    """The lineage tracker, compacted to what a resumed run still needs.

    The tracker keeps a table over every flow packet a run ever generated. Only two things in it
    can still matter later: the next sequence number of each flow, and the entries for the packets
    still in flight, which may yet be delivered and must not be counted twice. Everything else is
    written as counts: how many packets were generated, delivered and delivered at a hop, and the
    sum of their delays.
    """
    tables = vars(world.tracker)
    try:
        sequence = tables[_SEQUENCE]
        generated_at = tables[_GENERATED_AT]
        delivered_at = tables[_DELIVERED_AT]
        hops_delivered = tables[_HOPS_DELIVERED]
    except KeyError as error:
        raise WsimError(
            f"the lineage tracker keeps no table {error}, so its state cannot be checkpointed",
            details={"reason": "tracker_state_unavailable"},
        ) from error
    in_flight = _packets_in_flight(world)
    tally = world.resume_tally
    return {
        "sequence": {str(flow_id): int(count) for flow_id, count in sorted(sequence.items())},
        "hop_transmissions": int(tables["hop_transmissions"]),
        "generated": tally.packets_generated + len(generated_at),
        "delivered": tally.packets_delivered + len(delivered_at),
        "hop_successes": tally.hop_successes + len(hops_delivered),
        "latency_sum_s": tally.latency_sum_s
        + sum(at - generated_at[packet] for packet, at in delivered_at.items()),
        "generated_at": {
            packet: float(generated_at[packet])
            for packet in sorted(in_flight)
            if packet in generated_at
        },
        "delivered_at": {
            packet: float(delivered_at[packet])
            for packet in sorted(in_flight)
            if packet in delivered_at
        },
        "hops_delivered": sorted(
            [packet, hop] for packet, hop in hops_delivered if packet in in_flight
        ),
    }


def _measurement_state(world: SimulationWorld) -> dict[str, Any]:
    """The neighbour measurements as a resumed run needs them."""
    run = world.measurements
    if world.measurement_interval_s is None:
        return {"taken_at_s": -1.0, "epoch": run.epoch, "tables": []}
    return {
        "taken_at_s": run.taken_at_s,
        "epoch": run.epoch,
        "tables": [[node_id, vars(table)] for node_id, table in run.tables.items()],
    }


def _packets_in_flight(world: SimulationWorld) -> dict[str, QueuedPacket]:
    """The flow packets that are queued somewhere, on the air, or whose signal travels, by flow
    packet id.

    Where the signal travels (ADR-0015, "Delay and Doppler") a packet leaves the air before its
    reception ends: between the two it is neither queued nor on the air, and only its reception
    holds it. Its generation time is kept with the others, or a delivery after a resume would have
    none to measure its delay from.
    """
    packets: dict[str, QueuedPacket] = {}
    for interface in world.interfaces:
        for packet in interface.queue:
            packets[packet.lineage.flow_packet_id] = packet
    for tx in world.active:
        if tx.packet is not None:
            packets[tx.packet.lineage.flow_packet_id] = tx.packet
    for reception in world.receptions:
        travelling = reception.transmission.packet
        if travelling is not None:
            packets[travelling.lineage.flow_packet_id] = travelling
    return packets


def _write_interface(
    interface: InterfaceRuntime, tx_ref: Callable[[Transmission | None], dict[str, int] | None]
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "center_freq_hz": interface.center_freq_hz,
        "tx_power_dbm": interface.tx_power_dbm,
        "mcs_override": interface.mcs_override,
        "pointing_az_deg": interface.pointing_az_deg,
        "pointing_el_deg": interface.pointing_el_deg,
        "tx_slots": interface.tx_slots,
        "queue": [_write_packet(packet) for packet in interface.queue],
        "current_tx": tx_ref(interface.current_tx),
        "receptions": interface.receptions,
        "opportunity_pending": interface.opportunity_pending,
        "slot_table_epoch": interface.slot_table_epoch,
        "busy_wait_s": interface.busy_wait_s,
        "rng": None if interface.rng is None else rng_state(interface.rng),
        "last_sinr_db": interface.last_sinr_db,
        "last_interference_dbm": interface.last_interference_dbm,
        "last_noise_dbm": interface.last_noise_dbm,
        "last_rx_power_dbm": interface.last_rx_power_dbm,
        "last_sinr_time_s": interface.last_sinr_time_s,
        "adjudicated": interface.adjudicated,
        "failed_adjudications": interface.failed_adjudications,
        "mac": _write_mac(interface.mac),
    }
    if interface.timing is not None:
        state["timing"] = _write_timing(interface)
    scheduler = interface.prb
    if scheduler is not None:
        state["prb"] = {
            "rotation": list(scheduler.rotation),
            "history": [[key, vars(item)] for key, item in scheduler.history.items()],
            "grants": [vars(grant) for grant in scheduler.grants],
            "slot_index": scheduler.slot_index,
            "used_prbs": scheduler.used_prbs,
            "allocated_prb_slots": scheduler.allocated_prb_slots,
            "planned_slots": scheduler.planned_slots,
            "uplink_waiting": list(scheduler.uplink_waiting),
            "inflight": None if scheduler.inflight is None else scheduler.inflight.target_id,
        }
    return state


def _write_timing(interface: InterfaceRuntime) -> dict[str, Any]:
    """What the timing of Release 17 keeps for one interface: its HARQ processes by destination,
    the instants of its last transmission and reception, and its two measures per destination."""
    timing = interface.timing
    assert timing is not None
    return {
        "route": None
        if timing.route is None
        else [
            timing.route.uplink,
            timing.route.satellite_id,
            timing.route.terminal_id,
            timing.route.gateway_id,
        ],
        "last_tx_end_s": timing.last_tx_end_s,
        "last_rx_end_s": timing.last_rx_end_s,
        "links": [
            [
                destination,
                {
                    "uplink": link.uplink,
                    "processes": [
                        [process.index, process.free_at_slot, process.holding]
                        for process in link.processes
                    ],
                    "has_packets_s": link.has_packets_s,
                    "wait_s": link.wait_s,
                },
            ]
            for destination, link in sorted(timing.links.items())
        ],
    }


def _read_timing(state: Any, where: str) -> dict[str, Any]:
    """A timing state as it was written, checked: what is not sound refuses the checkpoint."""
    table = _table(state, where)
    route = _field(table, "route")
    if route is not None:
        route = _list(route, f"{where}.route")
        if len(route) != 4:
            raise _invalid(f"{where}.route is not a route over a Transparent Payload")
        route = [
            _flag(route[0], f"{where}.route[0]"),
            *(_text(item, f"{where}.route[{i}]") for i, item in enumerate(route[1:], 1)),
        ]
    links = []
    for position, entry in enumerate(_list(_field(table, "links"), f"{where}.links")):
        at = f"{where}.links[{position}]"
        destination, fields = _list(entry, at)
        fields = _table(fields, at)
        processes = []
        for item in _list(_field(fields, "processes"), f"{at}.processes"):
            index, free_at, holding = _list(item, f"{at}.processes")
            processes.append(
                (
                    _whole(index, f"{at}.processes"),
                    None if free_at is None else _whole(free_at, f"{at}.processes"),
                    None if holding is None else _text(holding, f"{at}.processes"),
                )
            )
        links.append(
            (
                _text(destination, at),
                _flag(_field(fields, "uplink"), f"{at}.uplink"),
                processes,
                _number(_field(fields, "has_packets_s"), f"{at}.has_packets_s"),
                _number(_field(fields, "wait_s"), f"{at}.wait_s"),
            )
        )
    return {
        "route": route,
        "last_tx_end_s": _number(_field(table, "last_tx_end_s"), f"{where}.last_tx_end_s"),
        "last_rx_end_s": _number(_field(table, "last_rx_end_s"), f"{where}.last_rx_end_s"),
        "links": links,
    }


def _write_mac(params: Any) -> dict[str, Any]:
    kind = {
        TdmaParams: "tdma",
        CsmaParams: "csma",
        TxOnlyParams: "tx_only",
        PrbOfdmaParams: "prb_ofdma",
        UlGrantParams: "ul_grant",
    }[type(params)]
    written = dict(vars(params))
    timing = written.get("timing")
    if isinstance(timing, TimingParams):
        written["timing"] = {
            name: list(value) if isinstance(value, tuple) else value
            for name, value in vars(timing).items()
        }
    return {"kind": kind, **written}


def _write_packet(packet: QueuedPacket) -> dict[str, Any]:
    return {
        "lineage": packet.lineage.model_dump(mode="json"),
        "dst_node_id": packet.dst_node_id,
        "size_bytes": packet.size_bytes,
        "mcs": packet.mcs,
        "generated_at_s": packet.generated_at_s,
        "link": None if packet.link is None else packet.link.link_id,
        "earliest_slot": packet.earliest_slot,
    }


def _write_transmission(
    tx: Transmission,
    tx_ref: Callable[[Transmission | None], dict[str, int] | None],
    rx_ref: Callable[[Reception | None], dict[str, int] | None],
) -> dict[str, Any]:
    return {
        "kind": tx.kind,
        "src": {_IFACE: tx.src.target_id},
        "start_s": tx.start_s,
        "end_s": tx.end_s,
        "dst": None if tx.dst is None else {_IFACE: tx.dst.target_id},
        "packet": None if tx.packet is None else _write_packet(tx.packet),
        "mcs": tx.mcs,
        "is_jammer": tx.is_jammer,
        "reception": rx_ref(tx.reception),
        "finished": tx.finished,
        "delay_s": tx.delay_s,
        "stopped_s": tx.stopped_s,
        "timing": _write_sent_timing(tx.timing),
    }


def _write_sent_timing(sent: SentTiming | None) -> dict[str, int | float | bool] | None:
    """The timing of Release 17 a transmission was sent under, as plain data."""
    if sent is None:
        return None
    return {
        "slot": sent.slot,
        "offset": sent.offset,
        "k_offset": sent.k_offset,
        "round_trip_s": sent.round_trip_s,
        "uplink": sent.uplink,
        # Whether the block left on a process whose feedback is switched off: no process then
        # waits for its verdict, and a lost block is asked for again after the round trip.
        "feedback_off": sent.feedback_off,
    }


def _write_reception(
    reception: Reception, tx_ref: Callable[[Transmission | None], dict[str, int] | None]
) -> dict[str, Any]:
    return {
        "transmission": tx_ref(reception.transmission),
        "dst": {_IFACE: reception.dst.target_id},
        "mac_failure": None if reception.mac_failure is None else reception.mac_failure.value,
        "receives": reception.receives,
        "interferers": [
            [tx_ref(tx), vars(interval)] for tx, interval in reception.interferers.items()
        ],
        "wanted": _write_wanted(reception.wanted),
    }


def _write_wanted(wanted: WantedChannel | None) -> dict[str, Any] | None:
    """The channel a packet was sent over, as plain data; ``None`` where the signal does not
    travel and the channel is read where the packet is judged."""
    if wanted is None:
        return None
    return {
        "mode": wanted.mode.value,
        "thermal_noise_dbm": wanted.thermal_noise_dbm,
        "unavailable": wanted.unavailable,
        "rx_power_dbm": wanted.rx_power_dbm,
        "noise_dbm": wanted.noise_dbm,
        "sinr_db": wanted.sinr_db,
        "floor_dbm": wanted.floor_dbm,
        "signal_psd": _write_array(wanted.signal_psd_dbm_per_hz),
        "floor_psd": _write_array(wanted.floor_psd_dbm_per_hz),
        "psd_edges": _write_array(wanted.psd_bin_edges_hz),
    }


def _write_array(values: NDArrayF | None) -> list[float] | None:
    return None if values is None else [float(value) for value in values]


def _write_pending(pending: PendingKnobCommit) -> dict[str, Any]:
    return {
        "commit": pending.commit.model_dump(mode="json"),
        "state": pending.state.value,
        "applied_at_s": pending.applied_at_s,
    }


def _write_event_payload(
    kind: str,
    payload: Any,
    tx_ref: Callable[[Transmission | None], dict[str, int] | None],
) -> Any:
    if kind in _transmission_events():
        return tx_ref(payload)
    if kind in _INTERFACE_EVENTS or kind in _SLOT_TABLE_EVENTS:
        if isinstance(payload, tuple):
            return [{_IFACE: payload[0].target_id}, payload[1]]
        return {_IFACE: payload.target_id}
    if kind == "traffic_arrival":
        return {_FLOW: payload.spec.flow_id}
    if kind == "jammer_edge":
        jammer, on = payload
        return [{_JAMMER: jammer.jammer_id}, on]
    if kind == "ir_event":
        return {_EVENT: payload.event_id}
    if kind in _PENDING_EVENTS:
        return _write_pending(payload)
    if kind in _PLAIN_EVENTS:
        return None
    return payload  # a fault edge carries plain data


def rng_state(rng: SeededRng) -> dict[str, Any]:
    """Where a seeded stream stands: the state of its generator, drawn numbers included.

    ``SeededRng`` publishes no other way to ask, and its module is outside this change.
    """
    return dict(rng._generator.bit_generator.state)


def restore_rng(rng: SeededRng, state: dict[str, Any]) -> None:
    """Put a seeded stream back where a checkpoint found it."""
    rng._generator.bit_generator.state = dict(state)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


@dataclass
class _NodeState:
    failed: bool
    enabled: bool
    next_hop_overrides: dict[str, str | None]
    handover_count: int


@dataclass
class _InterfaceState:
    values: dict[str, Any]
    queue: list[QueuedPacket]
    current_tx: int | None
    rng: dict[str, Any] | None
    mac: Any
    prb: PrbState | None
    timing: dict[str, Any] | None = None


@dataclass
class _Restored:
    """A state read whole and found sound, ready to be installed in a world."""

    now: float
    sequence: int
    edges_evaluated: int
    needs_refresh: bool
    state_epoch: int
    tally: RunTally
    tracker: dict[str, Any]
    nodes: dict[str, _NodeState]
    links_in_outage: list[str]
    logical_recomputations: int
    interfaces: dict[str, _InterfaceState]
    jammers: list[tuple[str, bool, Any, int | None]]
    flows: dict[str, tuple[int, dict[str, Any]]]
    transmissions: list[Transmission]
    on_air: int
    receptions: list[Reception]
    in_flight: int
    travelling: list[tuple[str, list[int]]]
    knob_waiters: list[PendingKnobCommit]
    queue: list[tuple[float, int, int, str, Any]]
    coupling: list[CouplingEdge]
    evaluations: int
    measurements: MeasurementRun
    satellite_service: dict[str, Any] | None
    satellite_routing: dict[str, Any] | None
    satellite_beam_targets: dict[str, Any] | None


def check_state_header(state: dict[str, Any], *, sim_time_s: float) -> None:
    """Check what can be checked about a state before any plan is at hand: that it is written in
    this engine's layout, and that it stands at the virtual time its checkpoint names.

    A checkpoint staged on an engine before the engine is prepared is checked here when it is
    staged, so that a file whose state contradicts its own header is refused at once; what
    depends on the plan is checked when the run is resumed from it.
    """
    if not isinstance(state, dict):
        raise _invalid("the state is not an object")
    if state.get("format") != STATE_FORMAT:
        raise _invalid(
            f"the state is written in the layout {state.get('format')!r}, not {STATE_FORMAT!r}"
        )
    now = _number(_field(state, "now"), "now")
    if abs(now - sim_time_s) > 1e-9:
        raise _invalid(
            f"the state is at virtual time {now!r}, while the checkpoint says {sim_time_s!r}"
        )


def measurement_period(state: dict[str, Any]) -> float | None:
    """The period a checkpoint's run measured its nodes' neighbours on: ``None`` for on demand.

    The period is part of how the engine was set up, not of the run's state, so it is read before
    a world is built: the engine has to be set up the same way to resume the run exactly.
    """
    period = _field(state, "measurement_interval_s")
    if period is None:
        return None
    seconds = _number(period, "measurement_interval_s")
    if seconds <= 0.0:
        raise _invalid("measurement_interval_s is not a positive number")
    return seconds


def import_state(world: SimulationWorld, state: dict[str, Any], *, sim_time_s: float) -> None:
    """Make a world freshly built from a plan hold the run state a checkpoint saved.

    The state is read and checked whole first: if any of it is not sound, a
    :class:`~wsim.contracts.errors.SchemaValidationError` is raised and the world is left as it
    was. ``sim_time_s`` is the virtual time the checkpoint's header names, which the state has to
    agree with.
    """
    check_state_header(state, sim_time_s=sim_time_s)
    restored = _read_state(state, world, sim_time_s)
    _install(world, restored)


def _read_state(state: dict[str, Any], world: SimulationWorld, sim_time_s: float) -> _Restored:
    """Read ``state`` into what a world will be given, checking all of it."""
    if not isinstance(state, dict):
        raise _invalid("the state is not an object")
    if state.get("format") != STATE_FORMAT:
        raise _invalid(
            f"the state is written in the layout {state.get('format')!r}, not {STATE_FORMAT!r}"
        )
    now = _number(_field(state, "now"), "now")
    if abs(now - sim_time_s) > 1e-9:
        raise _invalid(
            f"the state is at virtual time {now!r}, while the checkpoint says {sim_time_s!r}"
        )
    nodes = _read_nodes(_list(_field(state, "nodes"), "nodes"), world)
    links = [
        _text(item, f"links_in_outage[{index}]")
        for index, item in enumerate(_list(_field(state, "links_in_outage"), "links_in_outage"))
    ]
    unknown = [link for link in links if link not in world.logical.links]
    if unknown:
        raise _invalid(f"links_in_outage names links the plan does not hold: {', '.join(unknown)}")
    interfaces = _read_interfaces(_list(_field(state, "interfaces"), "interfaces"), world)
    jammers = _read_jammers(_list(_field(state, "jammers"), "jammers"), world)
    flows = _read_flows(_list(_field(state, "flows"), "flows"), world)
    written_transmissions = _list(_field(state, "transmissions"), "transmissions")
    transmissions, on_air = _read_transmissions(
        written_transmissions, _whole(_field(state, "on_air"), "on_air"), world
    )
    receptions, in_flight = _read_receptions(
        _list(_field(state, "receptions"), "receptions"),
        _whole(_field(state, "in_flight"), "in_flight"),
        transmissions,
        written_transmissions,
        world,
    )
    for interface_state in interfaces.values():
        reference = interface_state.values["current_tx"]
        interface_state.current_tx = (
            None if reference is None else _index(reference, _TX, len(transmissions), "current_tx")
        )
    for _jammer_id, _window_open, _forced_enabled, tx_index in jammers:
        if tx_index is not None and tx_index >= len(transmissions):
            raise _invalid("a jammer names a transmission that is not written")
    waiters = [
        _read_pending(item, f"knob_waiters[{index}]")
        for index, item in enumerate(_list(_field(state, "knob_waiters"), "knob_waiters"))
    ]
    queue = _read_queue(_list(_field(state, "queue"), "queue"), world, transmissions)
    coupling = _read_coupling(_table(_field(state, "coupling"), "coupling"), interfaces)
    # The beam targets of the satellites, checked here like the rest of the state and not as they
    # are installed: a table that is not sound refuses the checkpoint before the world is touched.
    # Written only where a satellite has one; written as anything but a table, it is refused.
    if "satellite_beam_targets" in state:
        world.satellites.check_beam_targets(state["satellite_beam_targets"])
    return _Restored(
        now=now,
        sequence=_whole(_field(state, "sequence"), "sequence"),
        edges_evaluated=_whole(_field(state, "edges_evaluated"), "edges_evaluated"),
        needs_refresh=_flag(_field(state, "needs_refresh"), "needs_refresh"),
        state_epoch=_whole(_field(state, "state_epoch"), "state_epoch"),
        tally=_read_tally(_table(_field(state, "tally"), "tally")),
        tracker=_read_tracker(_table(_field(state, "tracker"), "tracker")),
        nodes=nodes,
        links_in_outage=links,
        logical_recomputations=_whole(
            _field(state, "logical_recomputations"), "logical_recomputations"
        ),
        interfaces=interfaces,
        jammers=jammers,
        flows=flows,
        transmissions=transmissions,
        on_air=on_air,
        receptions=receptions,
        in_flight=in_flight,
        travelling=_read_travelling(
            _list(_field(state, "travelling"), "travelling"), transmissions, world
        ),
        knob_waiters=waiters,
        queue=queue,
        coupling=coupling,
        evaluations=_whole(
            _field(_table(_field(state, "coupling"), "coupling"), "evaluations"),
            "coupling.evaluations",
        ),
        measurements=_read_measurements(
            _table(_field(state, "measurements"), "measurements"), nodes
        ),
        # Written since the beams and the handover between satellites; absent before, and then the
        # resumed run starts its measures of service afresh.
        satellite_service=_field(state, "satellite_service", optional=True),
        # Written since the Regenerative Payload; absent before and for a transparent
        # constellation, whose rule of routing is not read.
        satellite_routing=_field(state, "satellite_routing", optional=True),
        # The beam targets of the satellites; written since they were kept, and absent for a run
        # in which no satellite has one.
        satellite_beam_targets=state.get("satellite_beam_targets"),
    )


def _read_nodes(items: list[Any], world: SimulationWorld) -> dict[str, _NodeState]:
    nodes: dict[str, _NodeState] = {}
    for index, item in enumerate(items):
        where = f"nodes[{index}]"
        entry = _list(item, where)
        if len(entry) != 2:
            raise _invalid(f"{where} is not a pair of a node and its state")
        node_id = _text(entry[0], f"{where}[0]")
        if node_id in nodes:
            raise _invalid(f"{where} names node {node_id!r} a second time")
        if node_id not in world.nodes:
            raise _invalid(f"{where} names node {node_id!r}, which the plan does not hold")
        table = _table(entry[1], f"{where}[1]")
        overrides: dict[str, str | None] = {}
        for destination, next_hop in _table(
            _field(table, "next_hop_overrides"), f"{where}.next_hop_overrides"
        ).items():
            overrides[_text(destination, f"{where}.next_hop_overrides")] = (
                None if next_hop is None else _text(next_hop, f"{where}.next_hop_overrides")
            )
        nodes[node_id] = _NodeState(
            failed=_flag(_field(table, "failed"), f"{where}.failed"),
            enabled=_flag(_field(table, "enabled"), f"{where}.enabled"),
            next_hop_overrides=overrides,
            handover_count=_whole(_field(table, "handover_count"), f"{where}.handover_count"),
        )
    _same_names(nodes, world.nodes, "nodes")
    return nodes


def _read_interfaces(items: list[Any], world: SimulationWorld) -> dict[str, _InterfaceState]:
    interfaces: dict[str, _InterfaceState] = {}
    for index, item in enumerate(items):
        where = f"interfaces[{index}]"
        entry = _list(item, where)
        if len(entry) != 2:
            raise _invalid(f"{where} is not a pair of a Radio Interface and its state")
        target_id = _text(entry[0], f"{where}[0]")
        interface = world.by_target.get(target_id)
        if interface is None:
            raise _invalid(
                f"{where} names Radio Interface {target_id!r}, which the plan does not hold"
            )
        if target_id in interfaces:
            raise _invalid(f"{where} names Radio Interface {target_id!r} a second time")
        table = _table(entry[1], f"{where}[1]")
        queue = [
            _read_packet(written, f"{where}.queue[{position}]", world)
            for position, written in enumerate(_list(_field(table, "queue"), f"{where}.queue"))
        ]
        rng = _field(table, "rng")
        interfaces[target_id] = _InterfaceState(
            values=table,
            queue=queue,
            current_tx=None,  # joined to its transmission once those are read
            rng=None if rng is None else _table(rng, f"{where}.rng"),
            mac=_read_mac(_table(_field(table, "mac"), f"{where}.mac"), f"{where}.mac"),
            # The two parts of the satellite line, joined: the scheduler's state is read with the
            # world and the interface, as a grant names the terminal that sends it, and the timing
            # of Release 17 is read beside it.
            prb=_read_scheduler(
                _field(table, "prb", optional=True), f"{where}.prb", world, target_id
            ),
            # Written since the timing of the radio interface of Release 17; absent before, and
            # then the interface declares no timing.
            timing=(
                None
                if _field(table, "timing", optional=True) is None
                else _read_timing(table["timing"], f"{where}.timing")
            ),
        )
    _same_names(interfaces, world.by_target, "interfaces")
    return interfaces


def _read_scheduler(
    state: Any, where: str, world: SimulationWorld, target_id: str
) -> PrbState | None:
    """The scheduler state of Radio Interface ``target_id`` as a checkpoint holds it. A grant's
    transmitter and the uplink asks are absent from a checkpoint written before a station could
    grant an uplink, and are read as none."""
    if state is None:
        return None
    table = _table(state, where)
    history: dict[str, LinkHistory] = {}
    for position, entry in enumerate(_list(_field(table, "history"), f"{where}.history")):
        at = f"{where}.history[{position}]"
        key, fields = _list(entry, at)
        fields = _table(fields, at)
        sinr = _field(fields, "sinr_db")
        history[_text(key, at)] = LinkHistory(
            average_bps=_number(_field(fields, "average_bps"), f"{at}.average_bps"),
            sinr_db=None if sinr is None else _number(sinr, f"{at}.sinr_db"),
            sinr_at_s=_number(_field(fields, "sinr_at_s"), f"{at}.sinr_at_s"),
            granted_bits=_whole(_field(fields, "granted_bits"), f"{at}.granted_bits"),
        )
    grants: list[PrbGrant] = []
    for position, item in enumerate(_list(_field(table, "grants"), f"{where}.grants")):
        at = f"{where}.grants[{position}]"
        fields = _table(item, at)
        grants.append(
            PrbGrant(
                link=_text(_field(fields, "link"), f"{at}.link"),
                node_id=_text(_field(fields, "node_id"), f"{at}.node_id"),
                direction=_text(_field(fields, "direction"), f"{at}.direction"),
                prb_count=_whole(_field(fields, "prb_count"), f"{at}.prb_count"),
                start_prb=_whole(_field(fields, "start_prb"), f"{at}.start_prb"),
                transmitter=_text(
                    _field(fields, "transmitter", optional=True) or target_id, f"{at}.transmitter"
                ),
            )
        )
    inflight = _field(table, "inflight", optional=True)
    on_the_air = (
        None if inflight is None else world.by_target.get(_text(inflight, f"{where}.inflight"))
    )
    if inflight is not None and on_the_air is None:
        raise _invalid(f"{where}.inflight names a Radio Interface the plan does not hold")
    return PrbState(
        rotation=[
            _text(item, f"{where}.rotation")
            for item in _list(_field(table, "rotation"), f"{where}.rotation")
        ],
        history=history,
        grants=grants,
        slot_index=_whole(_field(table, "slot_index"), f"{where}.slot_index"),
        used_prbs=_whole(_field(table, "used_prbs"), f"{where}.used_prbs"),
        allocated_prb_slots=_whole(
            _field(table, "allocated_prb_slots"), f"{where}.allocated_prb_slots"
        ),
        planned_slots=_whole(_field(table, "planned_slots"), f"{where}.planned_slots"),
        uplink_waiting={
            _text(item, f"{where}.uplink_waiting"): None
            for item in _list(
                _field(table, "uplink_waiting", optional=True) or [], f"{where}.uplink_waiting"
            )
        },
        inflight=on_the_air,
    )


def _read_mac(state: dict[str, Any], where: str) -> Any:
    kind = _text(_field(state, "kind"), f"{where}.kind")
    fields = {name: value for name, value in state.items() if name != "kind"}
    if kind in {"tdma", "prb_ofdma"}:
        fields["timing"] = _read_timing_declaration(fields.get("timing"), where)
    else:
        fields.pop("timing", None)
    try:
        if kind == "tdma":
            slots = fields["tx_slots"]
            fields["tx_slots"] = None if slots is None else tuple(int(s) for s in slots)
            return TdmaParams(**fields)
        if kind == "csma":
            return CsmaParams(**fields)
        if kind == "tx_only":
            return TxOnlyParams(**fields)
        if kind == "prb_ofdma":
            return PrbOfdmaParams(
                slot_duration_s=_number(fields["slot_duration_s"], f"{where}.slot_duration_s"),
                total_prbs=_whole(fields["total_prbs"], f"{where}.total_prbs"),
                scheduler=_text(fields["scheduler"], f"{where}.scheduler"),
                priority_node_ids=tuple(
                    _text(node, f"{where}.priority_node_ids")
                    for node in _list(fields["priority_node_ids"], f"{where}.priority_node_ids")
                ),
                max_tx_attempts=_whole(fields["max_tx_attempts"], f"{where}.max_tx_attempts"),
                timing=fields["timing"],
            )
        if kind == "ul_grant":
            return UlGrantParams(
                slot_duration_s=_number(fields["slot_duration_s"], f"{where}.slot_duration_s"),
                total_prbs=_whole(fields["total_prbs"], f"{where}.total_prbs"),
                scheduler=_text(fields["scheduler"], f"{where}.scheduler"),
                max_tx_attempts=_whole(fields["max_tx_attempts"], f"{where}.max_tx_attempts"),
                # Absent from a checkpoint written before a station's grid could be offset.
                slot_offset_s=float(fields.get("slot_offset_s", 0.0)),
            )
    except KeyError as error:
        raise _invalid(f"{where} is missing {error.args[0]!r}") from error
    except (TypeError, ValueError) as error:
        raise _invalid(f"{where} does not describe a MAC this engine mounts: {error}") from error
    raise _invalid(f"{where} names the MAC {kind!r}, which this engine does not mount")


def _read_timing_declaration(state: Any, where: str) -> TimingParams | None:
    """The timing a MAC declares, as it was written: a declaration of Release 17 or nothing."""
    if state is None:
        return None
    table = _table(state, f"{where}.timing")
    written: dict[str, Any] = {}
    for name in ("k_offset_slots", "harq_processes", "half_duplex_guard_s"):
        value = _field(table, name, optional=True)
        written[name] = None if value is None else value
    for name in ("k1_slots", "k2_slots", "feedback_disabled_processes"):
        value = _field(table, name, optional=True)
        written[name] = None if value is None else tuple(_list(value, f"{where}.timing.{name}"))
    timing = parse_timing({NTN_TIMING: written})
    if timing is None:
        raise _invalid(f"{where}.timing is not a declaration of the timing")
    return timing


def _read_packet(state: Any, where: str, world: SimulationWorld) -> QueuedPacket:
    from wsim.engine_ref.world import QueuedPacket

    table = _table(state, where)
    link_id = _field(table, "link")
    try:
        lineage = PacketLineage.model_validate(table["lineage"])
    except (KeyError, ValueError) as error:
        raise _invalid(f"{where} carries no sound lineage") from error
    link = None
    if link_id is not None:
        link_id = _text(link_id, f"{where}.link")
        link = world.logical.links.get(link_id)
        if link is None:
            raise _invalid(f"{where} is bound for link {link_id!r}, which the plan does not hold")
    return QueuedPacket(
        lineage=lineage,
        dst_node_id=_text(_field(table, "dst_node_id"), f"{where}.dst_node_id"),
        size_bytes=_whole(_field(table, "size_bytes"), f"{where}.size_bytes"),
        mcs=_whole(_field(table, "mcs"), f"{where}.mcs"),
        generated_at_s=_number(_field(table, "generated_at_s"), f"{where}.generated_at_s"),
        link=link,
        earliest_slot=(
            None
            if _field(table, "earliest_slot", optional=True) is None
            else _whole(table["earliest_slot"], f"{where}.earliest_slot")
        ),
    )


def _read_jammers(
    items: list[Any], world: SimulationWorld
) -> list[tuple[str, bool, Any, int | None]]:
    known = {jammer.jammer_id: jammer for jammer in world.jammers}
    read: dict[str, tuple[str, bool, Any, int | None]] = {}
    for index, item in enumerate(items):
        where = f"jammers[{index}]"
        entry = _list(item, where)
        if len(entry) != 2:
            raise _invalid(f"{where} is not a pair of a jammer and its state")
        jammer_id = _text(entry[0], f"{where}[0]")
        if jammer_id not in known:
            raise _invalid(f"{where} names jammer {jammer_id!r}, which the plan does not hold")
        table = _table(entry[1], f"{where}[1]")
        reference = _field(table, "transmission")
        read[jammer_id] = (
            jammer_id,
            _flag(_field(table, "window_open"), f"{where}.window_open"),
            _field(table, "forced_enabled"),
            None
            if reference is None
            else _whole(_ref(reference, _TX, f"{where}.transmission"), where),
        )
    _same_names(read, known, "jammers")
    return list(read.values())


def _read_travelling(
    items: list[Any], transmissions: list[Transmission], world: SimulationWorld
) -> list[tuple[str, list[int]]]:
    """The transmissions kept while their radiation still travels, by the ``target_id`` of their
    source."""
    kept: list[tuple[str, list[int]]] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        where = f"travelling[{index}]"
        entry = _list(item, where)
        if len(entry) != 2:
            raise _invalid(f"{where} is not a pair of a source and its transmissions")
        source_id = _text(entry[0], f"{where}[0]")
        if source_id not in world.by_target:
            raise _invalid(f"{where} names source {source_id!r}, which the plan does not hold")
        if source_id in seen:
            raise _invalid(f"{where} names source {source_id!r} a second time")
        seen.add(source_id)
        references = _list(entry[1], f"{where}[1]")
        kept.append(
            (
                source_id,
                [
                    _index(reference, _TX, len(transmissions), f"{where}[1][{position}]")
                    for position, reference in enumerate(references)
                ],
            )
        )
    return kept


def _read_flows(items: list[Any], world: SimulationWorld) -> dict[str, tuple[int, dict[str, Any]]]:
    flows: dict[str, tuple[int, dict[str, Any]]] = {}
    for index, item in enumerate(items):
        where = f"flows[{index}]"
        entry = _list(item, where)
        if len(entry) != 2:
            raise _invalid(f"{where} is not a pair of a traffic flow and its state")
        flow_id = _text(entry[0], f"{where}[0]")
        if flow_id not in world.flows:
            raise _invalid(f"{where} names traffic flow {flow_id!r}, which the plan does not hold")
        table = _table(entry[1], f"{where}[1]")
        flows[flow_id] = (
            _whole(_field(table, "emitted"), f"{where}.emitted"),
            _table(_field(table, "rng"), f"{where}.rng"),
        )
    _same_names(flows, world.flows, "flows")
    return flows


def _read_transmissions(
    items: list[Any], on_air: int, world: SimulationWorld
) -> tuple[list[Transmission], int]:
    from wsim.engine_ref.world import Transmission

    transmissions: list[Transmission] = []
    for index, item in enumerate(items):
        where = f"transmissions[{index}]"
        table = _table(item, where)
        destination = _field(table, "dst")
        packet = _field(table, "packet")
        transmissions.append(
            Transmission(
                kind=_text(_field(table, "kind"), f"{where}.kind"),
                src=world.by_target[_ref(_field(table, "src"), _IFACE, f"{where}.src")],
                start_s=_number(_field(table, "start_s"), f"{where}.start_s"),
                end_s=_number(_field(table, "end_s"), f"{where}.end_s"),
                dst=(
                    None
                    if destination is None
                    else world.by_target[_ref(destination, _IFACE, f"{where}.dst")]
                ),
                packet=None if packet is None else _read_packet(packet, f"{where}.packet", world),
                mcs=_whole(_field(table, "mcs"), f"{where}.mcs"),
                is_jammer=_flag(_field(table, "is_jammer"), f"{where}.is_jammer"),
                finished=_flag(_field(table, "finished"), f"{where}.finished"),
                delay_s=_number(_field(table, "delay_s"), f"{where}.delay_s"),
                stopped_s=_optional_number(_field(table, "stopped_s"), f"{where}.stopped_s"),
                timing=_read_sent_timing(_field(table, "timing", optional=True), where),
            )
        )
    if on_air > len(transmissions):
        raise _invalid(f"on_air is {on_air}, but {len(transmissions)} transmissions are written")
    return transmissions, on_air


def _read_sent_timing(state: Any, where: str) -> SentTiming | None:
    """The timing a transmission was sent under, as it was written."""
    if state is None:
        return None
    table = _table(state, f"{where}.timing")
    return SentTiming(
        slot=_whole(_field(table, "slot"), f"{where}.timing.slot"),
        offset=_whole(_field(table, "offset"), f"{where}.timing.offset"),
        k_offset=_whole(_field(table, "k_offset"), f"{where}.timing.k_offset"),
        round_trip_s=_number(_field(table, "round_trip_s"), f"{where}.timing.round_trip_s"),
        uplink=_flag(_field(table, "uplink"), f"{where}.timing.uplink"),
        # Absent in a state written before it was kept: the feedback was on.
        feedback_off=_flag(_field(table, "feedback_off", optional=True) or False, where),
    )


def _read_receptions(
    items: list[Any],
    in_flight: int,
    transmissions: list[Transmission],
    written_transmissions: list[Any],
    world: SimulationWorld,
) -> tuple[list[Reception], int]:
    from wsim.engine_ref.world import Reception

    if in_flight > len(items):
        raise _invalid(f"in_flight is {in_flight}, but {len(items)} receptions are written")
    receptions: list[Reception] = []
    for index, item in enumerate(items):
        where = f"receptions[{index}]"
        table = _table(item, where)
        failure = _field(table, "mac_failure")
        if failure is not None:
            failure = _failure_reason(_text(failure, f"{where}.mac_failure"), where)
        reception = Reception(
            transmission=transmissions[
                _index(
                    _field(table, "transmission"),
                    _TX,
                    len(transmissions),
                    f"{where}.transmission",
                )
            ],
            dst=world.by_target[_ref(_field(table, "dst"), _IFACE, f"{where}.dst")],
            mac_failure=failure,
            receives=_flag(_field(table, "receives"), f"{where}.receives"),
        )
        interferers: dict[Transmission, InterfererInterval] = {}
        for position, entry in enumerate(
            _list(_field(table, "interferers"), f"{where}.interferers")
        ):
            at = f"{where}.interferers[{position}]"
            reference, fields = _list(entry, at)
            fields = _table(fields, at)
            interferers[transmissions[_index(reference, _TX, len(transmissions), at)]] = (
                InterfererInterval(
                    start_s=_number(_field(fields, "start_s"), f"{at}.start_s"),
                    end_s=_number(_field(fields, "end_s"), f"{at}.end_s"),
                    psd_dbm_hz=_number(_field(fields, "psd_dbm_hz"), f"{at}.psd_dbm_hz"),
                    rx_gain_db=_number(_field(fields, "rx_gain_db"), f"{at}.rx_gain_db"),
                    low_hz=_number(_field(fields, "low_hz"), f"{at}.low_hz"),
                    high_hz=_number(_field(fields, "high_hz"), f"{at}.high_hz"),
                    is_jammer=_flag(_field(fields, "is_jammer"), f"{at}.is_jammer"),
                )
            )
        reception.interferers = interferers
        reception.wanted = _read_wanted(_field(table, "wanted"), f"{where}.wanted")
        receptions.append(reception)
    if len(written_transmissions) != len(transmissions):
        raise _invalid("the transmissions are not all written")
    for index, written in enumerate(written_transmissions):
        reference = _field(_table(written, f"transmissions[{index}]"), "reception")
        if reference is not None:
            transmissions[index].reception = receptions[
                _index(reference, _RX, len(receptions), f"transmissions[{index}].reception")
            ]
    return receptions, in_flight


def _read_pending(state: Any, where: str) -> PendingKnobCommit:
    table = _table(state, where)
    try:
        commit = ScheduledKnobCommit.model_validate(table["commit"])
    except (KeyError, ValueError) as error:
        raise _invalid(f"{where} carries no sound Control Knob commit") from error
    state_name = _text(_field(table, "state"), f"{where}.state")
    try:
        state = KnobCommitState(state_name)
    except ValueError as error:
        raise _invalid(
            f"{where} is in the state {state_name!r}, which is no commit state"
        ) from error
    applied = _field(table, "applied_at_s")
    return PendingKnobCommit(
        commit=commit,
        state=state,
        applied_at_s=None if applied is None else _number(applied, f"{where}.applied_at_s"),
    )


def _read_wanted(state: Any, where: str) -> WantedChannel | None:
    """The channel a packet was sent over, as it was written; ``None`` where there is none."""
    if state is None:
        return None
    table = _table(state, where)
    try:
        mode = ChannelAuthorityMode(_text(_field(table, "mode"), f"{where}.mode"))
    except ValueError as error:
        raise _invalid(
            f"{where} names the mode {state['mode']!r}, which is no authority"
        ) from error
    return WantedChannel(
        mode,
        _number(_field(table, "thermal_noise_dbm"), f"{where}.thermal_noise_dbm"),
        unavailable=_flag(_field(table, "unavailable"), f"{where}.unavailable"),
        rx_power_dbm=_optional_number(_field(table, "rx_power_dbm"), f"{where}.rx_power_dbm"),
        noise_dbm=_optional_number(_field(table, "noise_dbm"), f"{where}.noise_dbm"),
        sinr_db=_optional_number(_field(table, "sinr_db"), f"{where}.sinr_db"),
        floor_dbm=_optional_number(_field(table, "floor_dbm"), f"{where}.floor_dbm"),
        signal_psd_dbm_per_hz=_read_array(_field(table, "signal_psd"), f"{where}.signal_psd"),
        floor_psd_dbm_per_hz=_read_array(_field(table, "floor_psd"), f"{where}.floor_psd"),
        psd_bin_edges_hz=_read_array(_field(table, "psd_edges"), f"{where}.psd_edges"),
    )


def _optional_number(value: Any, where: str) -> float | None:
    return None if value is None else _number(value, where)


def _read_array(state: Any, where: str) -> NDArrayF | None:
    if state is None:
        return None
    return np.asarray([_number(item, where) for item in _list(state, where)], dtype=np.float64)


def _read_queue(
    items: list[Any],
    world: SimulationWorld,
    transmissions: list[Transmission],
) -> list[tuple[float, int, int, str, Any]]:
    from wsim.engine_ref.world import _handlers

    kinds = set(_handlers())
    jammers = {jammer.jammer_id: jammer for jammer in world.jammers}
    events = {event.event_id: event for event in world.irs.events}
    queue: list[tuple[float, int, int, str, Any]] = []
    for index, item in enumerate(items):
        where = f"queue[{index}]"
        entry = _list(item, where)
        if len(entry) != 5:
            raise _invalid(f"{where} is not a queued event of time, priority, order, kind, payload")
        kind = _text(entry[3], f"{where}[3]")
        if kind not in kinds:
            raise _invalid(f"{where} is of kind {kind!r}, which this engine does not handle")
        payload = entry[4]
        if kind in _transmission_events():
            payload = transmissions[_index(payload, _TX, len(transmissions), where)]
        elif kind in _INTERFACE_EVENTS or kind in _SLOT_TABLE_EVENTS:
            payload = _read_interface_event(kind, payload, where, world)
        elif kind == "traffic_arrival":
            flow_id = _ref(payload, _FLOW, where)
            if flow_id not in world.flows:
                raise _invalid(
                    f"{where} names traffic flow {flow_id!r}, which the plan does not hold"
                )
            payload = world.flows[flow_id]
        elif kind == "jammer_edge":
            reference, on = _list(payload, where)
            jammer_id = _ref(reference, _JAMMER, where)
            if jammer_id not in jammers:
                raise _invalid(f"{where} names jammer {jammer_id!r}, which the plan does not hold")
            payload = (jammers[jammer_id], _flag(on, where))
        elif kind == "ir_event":
            event_id = _ref(payload, _EVENT, where)
            if event_id not in events:
                raise _invalid(
                    f"{where} names stream event {event_id!r}, which the plan does not hold"
                )
            payload = events[event_id]
        elif kind in _PENDING_EVENTS:
            payload = _read_pending(payload, where)
        elif kind in _PLAIN_EVENTS:
            payload = None
        else:
            payload = _read_fault_edge(payload, where)
        queue.append(
            (
                _number(entry[0], f"{where}[0]"),
                _whole(entry[1], f"{where}[1]"),
                _whole(entry[2], f"{where}[2]"),
                kind,
                payload,
            )
        )
    return queue


def _read_interface_event(kind: str, payload: Any, where: str, world: SimulationWorld) -> Any:
    """The payload of an event that fires on a Radio Interface: the interface alone, or with its
    slot-table epoch."""
    if kind in _SLOT_TABLE_EVENTS:
        reference, epoch = _list(payload, where)
        return (
            world.by_target[_ref(reference, _IFACE, where)],
            _whole(epoch, where),
        )
    return world.by_target[_ref(payload, _IFACE, where)]


def _read_fault_edge(payload: Any, where: str) -> Any:
    rule, targets, active = _list(payload, where)
    return (
        _text(rule, where),
        [_text(target, where) for target in _list(targets, where)],
        _flag(active, where),
    )


def _read_coupling(
    state: dict[str, Any], interfaces: dict[str, _InterfaceState]
) -> list[CouplingEdge]:
    edges: list[CouplingEdge] = []
    for index, item in enumerate(_list(_field(state, "edges"), "coupling.edges")):
        where = f"coupling.edges[{index}]"
        entry = _list(item, where)
        if len(entry) != 6:
            raise _invalid(f"{where} is not an edge of source, receiver and four numbers")
        source, receiver = _text(entry[0], where), _text(entry[1], where)
        if source not in interfaces or receiver not in interfaces:
            raise _invalid(f"{where} joins Radio Interfaces the plan does not hold")
        edges.append(
            CouplingEdge(
                src_id=source,
                dst_id=receiver,
                coupling_db=_number(entry[2], where),
                rx_gain_db=_number(entry[3], where),
                low_hz=_number(entry[4], where),
                high_hz=_number(entry[5], where),
            )
        )
    return edges


def _read_measurements(state: dict[str, Any], nodes: dict[str, _NodeState]) -> MeasurementRun:
    tables: dict[str, NeighborTable] = {}
    for index, item in enumerate(_list(_field(state, "tables"), "measurements.tables")):
        where = f"measurements.tables[{index}]"
        node_id, fields = _list(item, where)
        node_id = _text(node_id, where)
        if node_id not in nodes:
            raise _invalid(f"{where} names node {node_id!r}, which the plan does not hold")
        table = _table(fields, where)
        tables[node_id] = NeighborTable(
            rsrp_dbm={
                station: _number(level, where)
                for station, level in _table(_field(table, "rsrp_dbm"), where).items()
            },
            rsrq_db={
                station: _number(level, where)
                for station, level in _table(_field(table, "rsrq_db"), where).items()
            },
            doppler_hz={
                station: _number(level, where)
                for station, level in _table(_field(table, "doppler_hz"), where).items()
            },
        )
    return MeasurementRun(
        tables=tables,
        taken_at_s=_number(_field(state, "taken_at_s"), "measurements.taken_at_s"),
        epoch=_whole(_field(state, "epoch"), "measurements.epoch"),
    )


def _read_tally(state: dict[str, Any]) -> RunTally:
    from wsim.engine_ref.world import RunTally

    failures = {
        _text(reason, "tally.failure_reasons"): _whole(count, "tally.failure_reasons")
        for reason, count in _table(
            _field(state, "failure_reasons"), "tally.failure_reasons"
        ).items()
    }
    return RunTally(
        packet_records=_whole(_field(state, "packet_records"), "tally.packet_records"),
        engine_events=_whole(_field(state, "engine_events"), "tally.engine_events"),
        failure_reasons=failures,
        sinr_sum_db=_number(_field(state, "sinr_sum_db"), "tally.sinr_sum_db"),
        sinr_count=_whole(_field(state, "sinr_count"), "tally.sinr_count"),
        packets_generated=0,  # of the tracker: filled in when the tracker is read
        packets_delivered=0,
        hop_successes=0,
        latency_sum_s=0.0,
        handovers=_whole(_field(state, "handovers"), "tally.handovers"),
        prb_allocations=_whole(_field(state, "prb_allocations"), "tally.prb_allocations"),
    )


def _read_tracker(state: dict[str, Any]) -> dict[str, Any]:
    """The tracker's tables as the resumed world will hold them: the next sequence number of each
    flow, and an entry for each flow packet still in flight and no other."""
    generated = _times(_field(state, "generated_at"), "tracker.generated_at")
    delivered = _times(_field(state, "delivered_at"), "tracker.delivered_at")
    unknown = sorted(set(delivered) - set(generated))
    if unknown:
        raise _invalid(
            f"tracker.delivered_at names flow packets with no generation time: {', '.join(unknown)}"
        )
    hops: set[tuple[str, int]] = set()
    for index, entry in enumerate(_list(_field(state, "hops_delivered"), "tracker.hops_delivered")):
        at = f"tracker.hops_delivered[{index}]"
        packet, hop = _list(entry, at)
        hops.add((_text(packet, at), _whole(hop, at)))
    for packet, _hop in hops:
        if packet not in generated:
            raise _invalid(f"tracker.hops_delivered names flow packet {packet!r} with no entry")
    return {
        "sequence": {
            _text(flow_id, "tracker.sequence"): _whole(count, "tracker.sequence")
            for flow_id, count in _table(_field(state, "sequence"), "tracker.sequence").items()
        },
        "hop_transmissions": _whole(
            _field(state, "hop_transmissions"), "tracker.hop_transmissions"
        ),
        "generated": _whole(_field(state, "generated"), "tracker.generated"),
        "delivered": _whole(_field(state, "delivered"), "tracker.delivered"),
        "hop_successes": _whole(_field(state, "hop_successes"), "tracker.hop_successes"),
        "latency_sum_s": _number(_field(state, "latency_sum_s"), "tracker.latency_sum_s"),
        "generated_at": generated,
        "delivered_at": delivered,
        "hops_delivered": hops,
    }


def _times(state: Any, where: str) -> dict[str, float]:
    return {_text(packet, where): _number(at, where) for packet, at in _table(state, where).items()}


# ---------------------------------------------------------------------------
# Installing
# ---------------------------------------------------------------------------


def _install(world: SimulationWorld, restored: _Restored) -> None:
    """Give a freshly built world the run state that was read whole and found sound."""
    # Building the fresh world traced one event of its own, the graph it computed before the
    # checkpoint's graph replaced it. A resumed run holds what it traces from the checkpoint on.
    world.events.clear()
    world.records.clear()
    world.now = restored.now
    world._sequence = restored.sequence
    world.edges_evaluated = restored.edges_evaluated
    world._needs_refresh = restored.needs_refresh
    world.state_epoch = restored.state_epoch
    for node_id, state in restored.nodes.items():
        node = world.nodes[node_id]
        node.failed = state.failed
        node.enabled = state.enabled
        node.next_hop_overrides = dict(state.next_hop_overrides)
        node.handover_count = state.handover_count
    for link_id in restored.links_in_outage:
        world.logical.links[link_id].outage = True
    world.logical.mark_dirty()
    world.logical.recomputations = restored.logical_recomputations
    if restored.satellite_service is not None:
        world.satellites.import_service(restored.satellite_service)
    if restored.satellite_routing is not None:
        if world.satellite_routing is None:
            raise _invalid("satellite_routing is written, but the plan has no Regenerative Payload")
        world.satellite_routing.restore_state(restored.satellite_routing)
    if restored.satellite_beam_targets is not None:
        world.satellites.import_beam_targets(restored.satellite_beam_targets)

    world.active = restored.transmissions[: restored.on_air]
    world.receptions = restored.receptions[: restored.in_flight]
    world.travelling = {
        source_id: [restored.transmissions[index] for index in indices]
        for source_id, indices in restored.travelling
    }
    for target_id, interface_state in restored.interfaces.items():
        _give_interface(world.by_target[target_id], interface_state, restored.transmissions)
    jammers = {jammer.jammer_id: jammer for jammer in world.jammers}
    for jammer_id, window_open, forced_enabled, tx_index in restored.jammers:
        jammer = jammers[jammer_id]
        jammer.window_open = window_open
        jammer.forced_enabled = forced_enabled
        jammer.transmission = None if tx_index is None else restored.transmissions[tx_index]
    for flow_id, (emitted, stream) in restored.flows.items():
        flow = world.flows[flow_id]
        flow.emitted = emitted
        restore_rng(flow.rng, stream)
    world.knob_waiters = restored.knob_waiters
    world._queue = list(restored.queue)
    heapq.heapify(world._queue)
    world.coupling.replace_edges(restored.coupling)
    world.coupling.evaluations = restored.evaluations
    world.measurements = restored.measurements

    tracker = vars(world.tracker)
    from wsim.engine_ref.world import RunTally

    kept = restored.tracker
    tracker[_SEQUENCE] = dict(kept["sequence"])
    tracker[_GENERATED_AT] = dict(kept["generated_at"])
    tracker[_DELIVERED_AT] = dict(kept["delivered_at"])
    tracker[_HOPS_DELIVERED] = set(kept["hops_delivered"])
    tracker["hop_transmissions"] = kept["hop_transmissions"]
    generated_at = tracker[_GENERATED_AT]
    tally = restored.tally
    world.resume_tally = RunTally(
        packet_records=tally.packet_records,
        engine_events=tally.engine_events,
        failure_reasons=dict(tally.failure_reasons),
        sinr_sum_db=tally.sinr_sum_db,
        sinr_count=tally.sinr_count,
        packets_generated=kept["generated"] - len(tracker[_GENERATED_AT]),
        packets_delivered=kept["delivered"] - len(tracker[_DELIVERED_AT]),
        hop_successes=kept["hop_successes"] - len(tracker[_HOPS_DELIVERED]),
        latency_sum_s=kept["latency_sum_s"]
        - sum(at - generated_at[packet] for packet, at in tracker[_DELIVERED_AT].items()),
        handovers=tally.handovers,
        prb_allocations=tally.prb_allocations,
    )


def _give_interface(
    interface: InterfaceRuntime, state: _InterfaceState, transmissions: list[Transmission]
) -> None:
    values = state.values
    interface.center_freq_hz = float(values["center_freq_hz"])
    interface.tx_power_dbm = float(values["tx_power_dbm"])
    interface.mcs_override = values["mcs_override"]
    interface.pointing_az_deg = float(values["pointing_az_deg"])
    interface.pointing_el_deg = float(values["pointing_el_deg"])
    interface.tx_slots = tuple(int(slot) for slot in values["tx_slots"])
    interface.queue.clear()
    interface.queue.extend(state.queue)
    interface.current_tx = None if state.current_tx is None else transmissions[state.current_tx]
    interface.receptions = int(values["receptions"])
    interface.opportunity_pending = bool(values["opportunity_pending"])
    interface.slot_table_epoch = int(values["slot_table_epoch"])
    interface.busy_wait_s = float(values["busy_wait_s"])
    if interface.rng is not None and state.rng is not None:
        restore_rng(interface.rng, state.rng)
    interface.last_sinr_db = values["last_sinr_db"]
    interface.last_interference_dbm = values["last_interference_dbm"]
    interface.last_noise_dbm = values["last_noise_dbm"]
    interface.last_rx_power_dbm = values["last_rx_power_dbm"]
    interface.last_sinr_time_s = float(values["last_sinr_time_s"])
    interface.adjudicated = int(values["adjudicated"])
    interface.failed_adjudications = int(values["failed_adjudications"])
    interface.mac = state.mac
    if state.timing is not None and interface.timing is not None:
        _give_timing(interface, state.timing)
    if state.prb is not None and interface.prb is not None:
        # How many cells an interface schedules is a property of the plan — one, or one per beam
        # of a satellite (ADR-0015, "Beams") — set when the world is built; the checkpoint does not
        # carry it, so the scheduler's state put back keeps the count the plan gives.
        state.prb.cells = interface.prb.cells
    interface.prb = state.prb


def _give_timing(interface: InterfaceRuntime, written: dict[str, Any]) -> None:
    """Put back the timing of Release 17 an interface keeps: its HARQ processes, its measures and
    the instants of its guard."""
    timing = interface.timing
    assert timing is not None
    route = written["route"]
    timing.route = (
        None if route is None else TimingRoute(bool(route[0]), route[1], route[2], route[3])
    )
    timing.last_tx_end_s = float(written["last_tx_end_s"])
    timing.last_rx_end_s = float(written["last_rx_end_s"])
    timing.links.clear()
    for destination, uplink, processes, has_s, wait_s in written["links"]:
        link = timing.link_of(destination, uplink)
        link.has_packets_s = has_s
        link.wait_s = wait_s
        for index, free_at, holding in processes:
            found = next((item for item in link.processes if item.index == index), None)
            if found is None:
                raise _invalid(
                    f"a HARQ process names number {index}, which the interface does not keep"
                )
            found.free_at_slot = free_at
            found.holding = holding


# ---------------------------------------------------------------------------
# Refusals and small readers
# ---------------------------------------------------------------------------


def _invalid(message: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"the state of the checkpoint does not fit this engine: {message}",
        details={"reason": "checkpoint_state_invalid"},
    )


def _field(table: dict[str, Any], name: str, *, optional: bool = False) -> Any:
    if name not in table:
        if optional:
            return None
        raise _invalid(f"a state section is missing {name!r}")
    return table[name]


def _table(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _invalid(f"{where} is not an object")
    return value


def _list(value: Any, where: str) -> list[Any]:
    """A sequence, as a list: what was written as a list, or as a tuple and read back as one."""
    if isinstance(value, tuple):
        return list(value)
    if not isinstance(value, list):
        raise _invalid(f"{where} is not a list")
    return value


def _failure_reason(name: str, where: str) -> FailureReasonCode:
    """The failure reason a state names by its code."""
    try:
        return FailureReasonCode(name)
    except ValueError as error:
        raise _invalid(f"{where} failed for {name!r}, which is no failure reason") from error


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str):
        raise _invalid(f"{where} is not text")
    return value


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{where} is not a number")
    return float(value)


def _whole(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise _invalid(f"{where} is not a whole number")
    return int(value)


def _flag(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"{where} is not true or false")
    return value


def _ref(value: Any, mark: str, where: str) -> Any:
    if not isinstance(value, dict) or list(value) != [mark]:
        raise _invalid(f"{where} is not a reference {mark!r}")
    return value[mark]


def _index(value: Any, mark: str, size: int, where: str) -> int:
    """The number a reference names, which has to be one of the ``size`` written."""
    index = _whole(_ref(value, mark, where), where)
    if not 0 <= index < size:
        raise _invalid(f"{where} names number {index} of only {size} written")
    return index


def _same_names(read: dict[str, Any], known: dict[str, Any], what: str) -> None:
    """Every id of the plan is written once, and no other: nothing may be left out or added."""
    missing = sorted(set(known) - set(read))
    if missing:
        raise _invalid(f"{what} is missing {', '.join(missing)}")
    extra = sorted(set(read) - set(known))
    if extra:
        raise _invalid(f"{what} names what the plan does not hold: {', '.join(extra)}")
