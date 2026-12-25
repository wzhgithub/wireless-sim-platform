"""The run state of a :class:`~wsim.engine_ref.world.SimulationWorld` as a checkpoint holds it.

:func:`export_state` writes everything a run carries that is not derived from its ``BuildPlan``
and its ``Materialized IR`` files; :func:`import_state` reads it back into a world freshly built
from the same plan. A world restored that way continues exactly where the saved one stopped: the
same packets are adjudicated with the same verdicts, the same random numbers are drawn and the
same events are traced, because it holds the same queues, the same transmissions on the air, the
same event heap and the same generator states.

What is derived — the nodes and Radio Interfaces, the primitives, the channel authority, the
antenna grids and the fading phasor tables — is rebuilt from the plan and the files and is not
written to the checkpoint. What the run produced — every packet record, every engine event, every
``Physical Resource Block`` allocation and every ``Cell Handover`` — is written whole, so that the
results a resumed run reports are the results of the whole run.

Runtime objects refer to each other (a transmission to its reception, a queued event to the
interface it will fire on). They are written by number or by id and joined again on reading:
``{"$ref:tx": n}`` is the ``n``-th transmission on the air, ``{"$ref:rx": n}`` the ``n``-th
reception, ``{"$ref:iface": id}``, ``{"$ref:flow": id}`` and ``{"$ref:jammer": id}`` name a Radio
Interface, a traffic flow and a jammer by id, and ``{"$ref:event": id}`` names an event of the
``DISCRETE_EVENT_STREAM``.
"""

from __future__ import annotations

import copy
import heapq
from typing import TYPE_CHECKING, Any

from wsim.contracts import (
    FailureReasonCode,
    PacketEventRecord,
    PacketLineage,
    ScheduledKnobCommit,
    WsimError,
)
from wsim.contracts.twin import HandoverEventRecord, PrbAllocationEntry
from wsim.engine_ref.dual_graph import CouplingEdge
from wsim.engine_ref.knobs import KnobCommitState, PendingKnobCommit
from wsim.engine_ref.measurements import MeasurementRun, NeighborTable
from wsim.engine_ref.physics import InterfererInterval
from wsim.engine_ref.prb import GRANT_EVENT as PRB_GRANT_EVENT
from wsim.engine_ref.prb import SLOT_EVENT as PRB_SLOT_EVENT
from wsim.engine_ref.prb import (
    LinkHistory,
    PrbGrant,
    PrbState,
)
from wsim.engine_ref.primitives import CsmaParams, PrbOfdmaParams, TdmaParams, TxOnlyParams
from wsim.runtime.trace import TraceEvent
from wsim.store.rng import SeededRng

if TYPE_CHECKING:
    from wsim.engine_ref.world import (
        InterfaceRuntime,
        QueuedPacket,
        Reception,
        SimulationWorld,
        Transmission,
    )

#: What a checkpoint's ``state`` says it is, so that a state written by something else is refused.
STATE_FORMAT = "wsim.engine_ref.world/1"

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


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def export_state(world: SimulationWorld) -> dict[str, Any]:
    """Everything a run carries that is not derived from its plan, as plain data."""
    # Transmissions and receptions are numbered as they are first met. Those on the air and in
    # flight come first; a transmission cut short by an outage is still owed its ``tx_end`` event
    # and is written after them.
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

    on_air = len(world.active)
    for tx in world.active:
        tx_ref(tx)
    in_flight = len(world.receptions)
    for reception in world.receptions:
        rx_ref(reception)
    # A reception keeps the interferers that stopped during it, and a transmission cut short
    # keeps its reception: every object either kind refers to is numbered before anything is
    # written, until one pass adds nothing.
    size = -1
    while size != len(transmissions) + len(receptions):
        size = len(transmissions) + len(receptions)
        for tx in list(transmissions):
            rx_ref(tx.reception)
        for reception in list(receptions):
            for interferer in reception.interferers:
                tx_ref(interferer)
    written_receptions = [_write_reception(reception, tx_ref) for reception in receptions]
    written_transmissions = [_write_transmission(tx, tx_ref, rx_ref) for tx in transmissions]

    def event_payload(kind: str, payload: Any) -> Any:
        if kind == "tx_end":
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
        return payload  # a fault edge carries plain data; a refresh or a measurement carries none

    return {
        "format": STATE_FORMAT,
        "now": world.now,
        "sequence": world._sequence,
        "edges_evaluated": world.edges_evaluated,
        "needs_refresh": world._needs_refresh,
        "state_epoch": world.state_epoch,
        "packet_records": [record.model_dump(mode="json") for record in world.records],
        "engine_events": [
            {
                "sim_time_s": event.sim_time_s,
                "event_kind": event.event_kind,
                "target_id": event.target_id,
                "payload": event.payload,
            }
            for event in world.events
        ],
        # The lineage tracker's own counters: a flow's next sequence number, which flow packets
        # reached their destination and when. ``vars`` is used because the tracker publishes
        # counts from them and no way to read or set them.
        "tracker": dict(vars(world.tracker)),
        "nodes": [
            [
                node.node_id,
                {
                    "failed": node.failed,
                    "enabled": node.enabled,
                    "next_hop_overrides": node.next_hop_overrides,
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
            [flow.spec.flow_id, {"emitted": flow.emitted, "rng": rng_state(flow.rng)}]
            for flow in world.flows.values()
        ],
        "transmissions": written_transmissions,
        "on_air": on_air,
        "receptions": written_receptions,
        "in_flight": in_flight,
        "knob_waiters": [_write_pending(pending) for pending in world.knob_waiters],
        "queue": [
            [time_s, priority, sequence, kind, event_payload(kind, payload)]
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
        "handovers": [record.model_dump(mode="json") for record in world.handovers],
        "prb_allocations": [entry.model_dump(mode="json") for entry in world.prb_allocations],
        "measurements": {
            "taken_at_s": world.measurements.taken_at_s,
            "epoch": world.measurements.epoch,
            "tables": [
                [node_id, vars(table)] for node_id, table in world.measurements.tables.items()
            ],
        },
    }


def _write_interface(interface: InterfaceRuntime, tx_ref: Any) -> dict[str, Any]:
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
    scheduler = interface.prb
    if scheduler is not None:
        state["prb"] = {
            **vars(scheduler),
            "history": [[key, vars(item)] for key, item in scheduler.history.items()],
            "grants": [vars(grant) for grant in scheduler.grants],
        }
    return state


def _write_mac(params: Any) -> dict[str, Any]:
    kind = {
        TdmaParams: "tdma",
        CsmaParams: "csma",
        TxOnlyParams: "tx_only",
        PrbOfdmaParams: "prb_ofdma",
    }[type(params)]
    return {"kind": kind, **vars(params)}


def _write_packet(packet: QueuedPacket) -> dict[str, Any]:
    return {
        "lineage": packet.lineage.model_dump(mode="json"),
        "dst_node_id": packet.dst_node_id,
        "size_bytes": packet.size_bytes,
        "mcs": packet.mcs,
        "generated_at_s": packet.generated_at_s,
        "link": None if packet.link is None else packet.link.link_id,
    }


def _write_transmission(tx: Transmission, tx_ref: Any, rx_ref: Any) -> dict[str, Any]:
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
    }


def _write_reception(reception: Reception, tx_ref: Any) -> dict[str, Any]:
    return {
        "transmission": tx_ref(reception.transmission),
        "dst": {_IFACE: reception.dst.target_id},
        "mac_failure": (None if reception.mac_failure is None else reception.mac_failure.value),
        "receives": reception.receives,
        "interferers": [
            [tx_ref(tx), vars(interval)] for tx, interval in reception.interferers.items()
        ],
    }


def _write_pending(pending: PendingKnobCommit) -> dict[str, Any]:
    return {
        "commit": pending.commit.model_dump(mode="json"),
        "state": pending.state.value,
        "applied_at_s": pending.applied_at_s,
    }


def rng_state(rng: SeededRng) -> dict[str, Any]:
    """Where a seeded stream stands: the state of its generator, drawn numbers included.

    ``SeededRng`` publishes no other way to ask, and its module is outside this change.
    """
    return dict(rng._generator.bit_generator.state)


def restore_rng(rng: SeededRng, state: dict[str, Any]) -> None:
    """Put a seeded stream back where a checkpoint found it."""
    rng._generator.bit_generator.state = dict(state)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def import_state(world: SimulationWorld, state: dict[str, Any]) -> None:
    """Make a world freshly built from a plan hold the run state a checkpoint saved."""
    if state.get("format") != STATE_FORMAT:
        raise WsimError(
            "the checkpoint holds a run state this engine cannot read",
            details={"reason": "unknown_state_format", "format": state.get("format")},
        )
    world.now = float(state["now"])
    world._sequence = int(state["sequence"])
    world.edges_evaluated = int(state["edges_evaluated"])
    world._needs_refresh = bool(state["needs_refresh"])
    world.state_epoch = int(state["state_epoch"])
    world.records = [PacketEventRecord.model_validate(record) for record in state["packet_records"]]
    world.events = [
        TraceEvent(
            float(item["sim_time_s"]),
            str(item["event_kind"]),
            str(item["target_id"]),
            dict(item["payload"]),
        )
        for item in state["engine_events"]
    ]
    vars(world.tracker).clear()
    vars(world.tracker).update(copy.deepcopy(state["tracker"]))
    for node_id, node_state in state["nodes"]:
        node = world.nodes[str(node_id)]
        node.failed = bool(node_state["failed"])
        node.enabled = bool(node_state["enabled"])
        node.next_hop_overrides = {
            str(key): value for key, value in node_state["next_hop_overrides"].items()
        }
        node.handover_count = int(node_state["handover_count"])
    for link_id in state["links_in_outage"]:
        world.logical.links[str(link_id)].outage = True
    world.logical.mark_dirty()
    world.logical.recomputations = int(state["logical_recomputations"])

    # Transmissions and receptions refer to each other and to the Radio Interfaces; the
    # interfaces refer back to them. Everything is built first and joined afterwards.
    transmissions = [_read_transmission(world, item) for item in state["transmissions"]]
    receptions = [_read_reception(world, item, transmissions) for item in state["receptions"]]
    for tx, written in zip(transmissions, state["transmissions"], strict=True):
        reference = written["reception"]
        tx.reception = None if reference is None else receptions[reference[_RX]]
    world.active = transmissions[: int(state["on_air"])]
    world.receptions = receptions[: int(state["in_flight"])]

    interfaces = {item[0]: item[1] for item in state["interfaces"]}
    assert list(interfaces) == [item.target_id for item in world.interfaces]
    for interface in world.interfaces:
        _read_interface(world, interface, interfaces[interface.target_id], transmissions)

    jammers = {jammer.jammer_id: jammer for jammer in world.jammers}
    for jammer_id, jammer_state in state["jammers"]:
        jammer = jammers[str(jammer_id)]
        jammer.window_open = bool(jammer_state["window_open"])
        jammer.forced_enabled = jammer_state["forced_enabled"]
        reference = jammer_state["transmission"]
        jammer.transmission = None if reference is None else transmissions[reference[_TX]]
    for flow_id, flow_state in state["flows"]:
        flow = world.flows[str(flow_id)]
        flow.emitted = int(flow_state["emitted"])
        restore_rng(flow.rng, flow_state["rng"])
    world.knob_waiters = [_read_pending(item) for item in state["knob_waiters"]]

    def payload_of(kind: str, payload: Any) -> Any:
        if kind == "tx_end":
            return transmissions[payload[_TX]]
        if kind in _INTERFACE_EVENTS or kind in _SLOT_TABLE_EVENTS:
            if isinstance(payload, list):
                return (world.by_target[payload[0][_IFACE]], int(payload[1]))
            return world.by_target[payload[_IFACE]]
        if kind == "traffic_arrival":
            return world.flows[payload[_FLOW]]
        if kind == "jammer_edge":
            return (jammers[payload[0][_JAMMER]], bool(payload[1]))
        if kind == "ir_event":
            return next(event for event in world.irs.events if event.event_id == payload[_EVENT])
        if kind in _PENDING_EVENTS:
            return _read_pending(payload)
        return payload

    world._queue = [
        (
            float(time_s),
            int(priority),
            int(sequence),
            str(kind),
            payload_of(str(kind), payload),
        )
        for time_s, priority, sequence, kind, payload in state["queue"]
    ]
    heapq.heapify(world._queue)
    world.coupling.replace_edges(
        CouplingEdge(
            src_id=str(src_id),
            dst_id=str(dst_id),
            coupling_db=float(coupling_db),
            rx_gain_db=float(rx_gain_db),
            low_hz=float(low_hz),
            high_hz=float(high_hz),
        )
        for src_id, dst_id, coupling_db, rx_gain_db, low_hz, high_hz in state["coupling"]["edges"]
    )
    world.coupling.evaluations = int(state["coupling"]["evaluations"])
    world.handovers = [HandoverEventRecord.model_validate(record) for record in state["handovers"]]
    world.prb_allocations = [
        PrbAllocationEntry.model_validate(entry) for entry in state["prb_allocations"]
    ]
    measurement = state["measurements"]
    world.measurements = MeasurementRun(
        tables={
            str(node_id): NeighborTable(
                rsrp_dbm=dict(table["rsrp_dbm"]),
                rsrq_db=dict(table["rsrq_db"]),
                doppler_hz=dict(table["doppler_hz"]),
            )
            for node_id, table in measurement["tables"]
        },
        taken_at_s=float(measurement["taken_at_s"]),
        epoch=int(measurement["epoch"]),
    )


def _read_transmission(world: SimulationWorld, state: dict[str, Any]) -> Transmission:
    from wsim.engine_ref.world import Transmission

    dst = state["dst"]
    return Transmission(
        kind=str(state["kind"]),
        src=world.by_target[state["src"][_IFACE]],
        start_s=float(state["start_s"]),
        end_s=float(state["end_s"]),
        dst=None if dst is None else world.by_target[dst[_IFACE]],
        packet=None if state["packet"] is None else _read_packet(world, state["packet"]),
        mcs=int(state["mcs"]),
        is_jammer=bool(state["is_jammer"]),
    )


def _read_reception(
    world: SimulationWorld, state: dict[str, Any], transmissions: list[Transmission]
) -> Reception:
    from wsim.engine_ref.world import Reception

    failure = state["mac_failure"]
    reception = Reception(
        transmission=transmissions[state["transmission"][_TX]],
        dst=world.by_target[state["dst"][_IFACE]],
        mac_failure=None if failure is None else FailureReasonCode(str(failure)),
        receives=bool(state["receives"]),
    )
    reception.interferers = {
        transmissions[reference[_TX]]: InterfererInterval(**dict(fields))
        for reference, fields in state["interferers"]
    }
    return reception


def _read_interface(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    state: dict[str, Any],
    transmissions: list[Transmission],
) -> None:
    interface.center_freq_hz = float(state["center_freq_hz"])
    interface.tx_power_dbm = float(state["tx_power_dbm"])
    interface.mcs_override = state["mcs_override"]
    interface.pointing_az_deg = float(state["pointing_az_deg"])
    interface.pointing_el_deg = float(state["pointing_el_deg"])
    interface.tx_slots = tuple(int(slot) for slot in state["tx_slots"])
    interface.queue = [_read_packet(world, item) for item in state["queue"]]
    reference = state["current_tx"]
    interface.current_tx = None if reference is None else transmissions[reference[_TX]]
    interface.receptions = int(state["receptions"])
    interface.opportunity_pending = bool(state["opportunity_pending"])
    interface.slot_table_epoch = int(state["slot_table_epoch"])
    interface.busy_wait_s = float(state["busy_wait_s"])
    if interface.rng is not None and state["rng"] is not None:
        restore_rng(interface.rng, state["rng"])
    interface.last_sinr_db = state["last_sinr_db"]
    interface.last_interference_dbm = state["last_interference_dbm"]
    interface.last_noise_dbm = state["last_noise_dbm"]
    interface.last_rx_power_dbm = state["last_rx_power_dbm"]
    interface.last_sinr_time_s = float(state["last_sinr_time_s"])
    interface.adjudicated = int(state["adjudicated"])
    interface.failed_adjudications = int(state["failed_adjudications"])
    interface.mac = _read_mac(state["mac"])
    scheduler = state.get("prb")
    if scheduler is None:
        interface.prb = None
        return
    interface.prb = PrbState(
        rotation=[str(item) for item in scheduler["rotation"]],
        history={str(key): LinkHistory(**dict(item)) for key, item in scheduler["history"]},
        grants=[PrbGrant(**dict(grant)) for grant in scheduler["grants"]],
        slot_index=int(scheduler["slot_index"]),
        used_prbs=int(scheduler["used_prbs"]),
        allocated_prb_slots=int(scheduler["allocated_prb_slots"]),
        planned_slots=int(scheduler["planned_slots"]),
    )


def _read_mac(state: dict[str, Any]) -> Any:
    kind = str(state["kind"])
    fields = {name: value for name, value in state.items() if name != "kind"}
    if kind == "tdma":
        slots = fields["tx_slots"]
        fields["tx_slots"] = None if slots is None else tuple(int(slot) for slot in slots)
        return TdmaParams(**fields)
    if kind == "csma":
        return CsmaParams(**fields)
    if kind == "tx_only":
        return TxOnlyParams(**fields)
    if kind == "prb_ofdma":
        return PrbOfdmaParams(
            slot_duration_s=float(fields["slot_duration_s"]),
            total_prbs=int(fields["total_prbs"]),
            scheduler=str(fields["scheduler"]),
            priority_node_ids=tuple(str(node) for node in fields["priority_node_ids"]),
            max_tx_attempts=int(fields["max_tx_attempts"]),
        )
    raise WsimError(
        f"the checkpoint names a MAC '{kind}' this engine does not mount",
        details={"reason": "unknown_mac", "mac": kind},
    )


def _read_packet(world: SimulationWorld, state: dict[str, Any]) -> QueuedPacket:
    from wsim.engine_ref.world import QueuedPacket

    link_id = state["link"]
    return QueuedPacket(
        lineage=PacketLineage.model_validate(state["lineage"]),
        dst_node_id=str(state["dst_node_id"]),
        size_bytes=int(state["size_bytes"]),
        mcs=int(state["mcs"]),
        generated_at_s=float(state["generated_at_s"]),
        link=None if link_id is None else world.logical.links[str(link_id)],
    )


def _read_pending(state: dict[str, Any]) -> PendingKnobCommit:
    applied = state["applied_at_s"]
    return PendingKnobCommit(
        commit=ScheduledKnobCommit.model_validate(state["commit"]),
        state=KnobCommitState(str(state["state"])),
        applied_at_s=None if applied is None else float(applied),
    )
