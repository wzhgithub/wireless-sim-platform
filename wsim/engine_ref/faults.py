"""Jammers, faults and ``DISCRETE_EVENT_STREAM`` events: the scheduled disturbances of a run.

* A ``JAMMER`` emits its waveform over its Radio Interface inside ``[start_s, stop_s)``.
  ``jammer.barrage.v1`` emits continuously; ``jammer.pulsed.v1`` alternates on and off every
  pulse period. A jammer never carries packets: it exists only as interference in the
  ``Interference Coupling`` graph.
* ``fault.node_outage.v1`` fails the nodes of its ``Control Scope`` during its window: they stop
  transmitting and every hop attempt they take or receive fails with ``NODE_FAILED``.
  ``fault.link_outage.v1`` takes the ``Logical Links`` whose two endpoints are both in scope out
  of service: hop attempts over them fail with ``LINK_OUTAGE``.
* A ``DISCRETE_EVENT_STREAM`` ``Materialized IR`` schedules the same disturbances — and traffic
  packets — through self-describing events addressed to canonical target ids.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any

from wsim.compiler import expand_control_scope
from wsim.contracts import FailureReasonCode, SemanticValidationError
from wsim.engine_ref import interference, knob_runtime, traffic
from wsim.engine_ref.dual_graph import LogicalLink
from wsim.engine_ref.ir_readers import StreamEvent
from wsim.engine_ref.primitives import (
    OUTAGE_PRIMITIVE_IDS,
    WAVEFORM_PRIMITIVE_IDS,
    BarrageWaveform,
    PulsedWaveform,
    build_outage_rule,
    build_waveform,
)
from wsim.engine_ref.world import (
    PRIORITY_STATE,
    InterfaceRuntime,
    JammerRuntime,
    NodeRuntime,
    SimulationWorld,
    Transmission,
)

#: Upper bound on the pulse edges one jammer may schedule over a run.
MAX_PULSES = 2_000_000

_EVENT_KINDS = frozenset(
    {
        "node_outage.start",
        "node_outage.stop",
        "link_outage.start",
        "link_outage.stop",
        "jammer.start",
        "jammer.stop",
        "traffic.packet",
    }
)


def build_jammers(world: SimulationWorld) -> None:
    """Mount every jammer of the scenario and schedule its emission edges."""
    spec = world.scenario
    horizon_s = spec.duration_s + 1.0
    for jammer_id in sorted(spec.jammers):
        entry = spec.jammers[jammer_id]
        interface = world.by_target.get(f"iface:{entry.node_id}:{entry.interface_id}")
        if interface is None:
            raise SemanticValidationError(
                f"jammer '{jammer_id}' names unknown Radio Interface"
                f" '{entry.node_id}/{entry.interface_id}'",
                details={"jammer_id": jammer_id},
            )
        scheduled = entry.waveform.type in WAVEFORM_PRIMITIVE_IDS
        runtime = JammerRuntime(
            jammer_id=jammer_id,
            interface=interface,
            # A plugin waveform has no primitive: its event stream opens and closes the emission.
            waveform=build_waveform(entry.waveform) if scheduled else BarrageWaveform(),
            start_s=entry.start_s,
            stop_s=horizon_s if entry.stop_s is None else min(entry.stop_s, horizon_s),
            window_open=not scheduled,
            forced_enabled=False if not scheduled else None,
        )
        interface.jammer = runtime
        interface.may_transmit = True
        world.jammers.append(runtime)
        waveform = runtime.waveform
        if isinstance(waveform, PulsedWaveform) and scheduled:
            pulses = int(
                math.ceil(max(runtime.stop_s - runtime.start_s, 0.0) / waveform.pulse_period_s)
            )
            if pulses > MAX_PULSES:
                raise SemanticValidationError(
                    f"jammer '{jammer_id}' has a pulse period of {waveform.pulse_period_s} s,"
                    f" which schedules {pulses} pulses over the run (limit {MAX_PULSES})",
                    details={"jammer_id": jammer_id, "pulses": pulses},
                )
            for index in range(pulses):
                pulse_start = runtime.start_s + index * waveform.pulse_period_s
                world.schedule(pulse_start, PRIORITY_STATE, "jammer_edge", (runtime, True))
                world.schedule(
                    min(pulse_start + waveform.on_duration_s, runtime.stop_s),
                    PRIORITY_STATE,
                    "jammer_edge",
                    (runtime, False),
                )
        elif scheduled:
            world.schedule(runtime.start_s, PRIORITY_STATE, "jammer_edge", (runtime, True))
            world.schedule(runtime.stop_s, PRIORITY_STATE, "jammer_edge", (runtime, False))


def build_faults(world: SimulationWorld) -> None:
    """Schedule the start and end of every fault window of the scenario."""
    spec = world.scenario
    for fault_id in sorted(spec.faults):
        entry = spec.faults[fault_id]
        if entry.rule.type not in OUTAGE_PRIMITIVE_IDS:
            continue  # a Materialized Plugin schedules this fault through its event stream
        window = build_outage_rule(entry.rule)
        targets = _fault_targets(world, entry.rule.type, entry.target_scope)
        world.schedule(
            window.start_s, PRIORITY_STATE, "fault_edge", (entry.rule.type, targets, True)
        )
        if window.end_s is not None:
            world.schedule(
                window.end_s, PRIORITY_STATE, "fault_edge", (entry.rule.type, targets, False)
            )


def _fault_targets(world: SimulationWorld, rule_type: str, scope: Any) -> list[str]:
    """Node ids (node outage) or link ids (link outage) that a fault's ``Control Scope`` covers."""
    covered = expand_control_scope(scope, world.scenario)
    interfaces = {
        (world.by_target[target].node.node_id, world.by_target[target].interface_id)
        for target in covered
        if target.startswith("iface:")
    }
    if rule_type == "fault.node_outage.v1":
        return sorted(target[len("node:") :] for target in covered if target.startswith("node:"))
    return [
        link.link_id
        for link in world.logical.links.values()
        if link.source in interfaces and link.target in interfaces
    ]


def build_event_stream(world: SimulationWorld) -> None:
    """Schedule every event of the plan's ``DISCRETE_EVENT_STREAM`` Materialized IR."""
    for event in world.irs.events:
        if event.event_kind not in _EVENT_KINDS:
            raise SemanticValidationError(
                f"Materialized IR event '{event.event_id}' has unknown event_kind"
                f" '{event.event_kind}'",
                details={"event_id": event.event_id, "event_kind": event.event_kind},
            )
        world.schedule(event.sim_time_s, PRIORITY_STATE, "ir_event", event)


def on_jammer_edge(world: SimulationWorld, payload: tuple[JammerRuntime, bool]) -> None:
    """A jammer's emission window or pulse opened (``True``) or closed."""
    jammer, on = payload
    jammer.window_open = on
    sync_jammer(world, jammer)


def sync_jammer(world: SimulationWorld, jammer: JammerRuntime) -> None:
    """Start or stop the jammer's emission so that it matches its window and knob state."""
    active = jammer.window_open and (jammer.forced_enabled is None or jammer.forced_enabled)
    interface = jammer.interface
    if active and jammer.transmission is None:
        tx = Transmission("jam", interface, world.now, float("inf"), is_jammer=True)
        interface.current_tx = tx
        jammer.transmission = tx
        world.active.append(tx)
        interference.register_transmission(world, tx)
        world.emit("jammer_state", interface.target_id, jammer_id=jammer.jammer_id, active=True)
    elif not active and jammer.transmission is not None:
        interference.end_transmission(world, jammer.transmission)
        jammer.transmission = None
        interface.current_tx = None
        knob_runtime.on_interface_idle(world, interface)
        world.emit("jammer_state", interface.target_id, jammer_id=jammer.jammer_id, active=False)


def on_fault_edge(world: SimulationWorld, payload: tuple[str, list[str], bool]) -> None:
    """A fault window started (``active=True``) or ended."""
    rule_type, targets, active = payload
    if rule_type == "fault.node_outage.v1":
        for node_id in targets:
            set_node_failed(world, node_id, active)
    else:
        for link_id in targets:
            link = world.logical.links.get(link_id)
            if link is not None:
                set_link_outage(world, link, active)


def on_ir_event(world: SimulationWorld, event: StreamEvent) -> None:
    """Apply one ``DISCRETE_EVENT_STREAM`` event."""
    kind = event.event_kind
    if kind == "traffic.packet":
        flow = world.flows.get(str(event.payload.get("flow_id", "")))
        if flow is None:
            raise SemanticValidationError(
                f"Materialized IR event '{event.event_id}' names unknown traffic flow"
                f" '{event.payload.get('flow_id')}'",
                details={"event_id": event.event_id},
            )
        traffic.generate_packet(world, flow)
        return
    interfaces = world.interfaces_under(event.target_id)
    if kind in {"jammer.start", "jammer.stop"}:
        for interface in interfaces:
            if interface.jammer is not None:
                interface.jammer.forced_enabled = kind == "jammer.start"
                sync_jammer(world, interface.jammer)
    elif kind.startswith("node_outage."):
        for node_id in sorted({item.node.node_id for item in interfaces}):
            set_node_failed(world, node_id, kind == "node_outage.start")
    elif kind.startswith("link_outage."):
        for link in _links_of(world, interfaces, event.payload):
            set_link_outage(world, link, kind == "link_outage.start")


def _links_of(
    world: SimulationWorld, interfaces: Iterable[InterfaceRuntime], payload: dict[str, Any]
) -> list[LogicalLink]:
    """``Logical Links`` leaving ``interfaces``; a payload naming a receiver selects one of them."""
    sources = {(item.node.node_id, item.interface_id) for item in interfaces}
    receiver = payload.get("dst_node_id"), payload.get("dst_interface_id")
    return [
        link
        for link in world.logical.links.values()
        if link.source in sources
        and (receiver == (None, None) or (link.dst_node_id, link.dst_interface_id) == receiver)
    ]


def set_node_failed(world: SimulationWorld, node_id: str, failed: bool) -> None:
    """Put a node into, or back into service from, a node outage."""
    node = world.nodes.get(node_id)
    if node is None or node.failed == failed:
        return
    node.failed = failed
    _service_changed(world, node)
    world.emit("node_state", f"node:{node_id}", node_id=node_id, failed=failed)


def set_node_enabled(world: SimulationWorld, node_id: str, enabled: bool) -> None:
    """Bring a node into service, or take it out of it, through the ``node.enabled`` knob.

    Out of service, a node is as a node in outage is: it stops emitting at once, no route passes
    through it and it can no longer receive what is in flight. Bringing it back undoes exactly
    that; nothing else about it changed.
    """
    node = world.nodes[node_id]
    if node.enabled == enabled:
        return
    node.enabled = enabled
    _service_changed(world, node)
    world.emit("node_enabled", f"node:{node_id}", node_id=node_id, enabled=enabled)


def _service_changed(world: SimulationWorld, node: NodeRuntime) -> None:
    """Apply a change of a node's service state to what depends on it."""
    from wsim.engine_ref import mac

    world.touch()
    world.logical.mark_dirty()
    if node.in_service:
        # Back in service, a jammer on the node emits again if its window is open.
        for jammer in world.jammers:
            if jammer.interface.node is node:
                sync_jammer(world, jammer)
        return
    # A node out of service stops emitting at once: what it has on the air is cut here and
    # now, so that nothing of it outlives the node's absence (see mac.cut_transmission).
    for tx in list(world.active):
        if tx.src.node is not node:
            continue
        for jammer in world.jammers:
            if jammer.transmission is tx:
                # The jammer holds nothing on the air; sync_jammer starts it again when the
                # node is back and its window is still open.
                jammer.transmission = None
                world.emit(
                    "jammer_state",
                    tx.src.target_id,
                    jammer_id=jammer.jammer_id,
                    active=False,
                )
        if tx.kind == "data":
            mac.cut_transmission(world, tx, FailureReasonCode.NODE_FAILED)
        else:
            interference.end_transmission(world, tx)
            tx.finished = True
            if tx.src.current_tx is tx:
                tx.src.current_tx = None
    # It can no longer receive what other nodes have in flight towards it.
    for reception in world.receptions:
        if reception.dst.node is node:
            reception.mac_failure = FailureReasonCode.NODE_FAILED


def set_link_outage(world: SimulationWorld, link: LogicalLink, outage: bool) -> None:
    """Take a ``Logical Link`` out of service, or back into service."""
    if link.outage == outage:
        return
    link.outage = outage
    world.logical.mark_dirty()
    world.emit(
        "link_state",
        f"iface:{link.src_node_id}:{link.src_interface_id}",
        link_id=link.link_id,
        outage=outage,
    )
