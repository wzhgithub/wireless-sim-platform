"""Runtime side of Control Knob commits (see :mod:`wsim.engine_ref.knobs` for the contract).

The world's event loop drives the lifecycle of a commit:

1. :func:`schedule_knob_commit` validates the commit against the ``Engine Capability Manifest``
   and schedules it at ``apply_at_s`` — the ``Δt`` decision delay.
2. When that time is reached, :func:`on_knob_due` honours the knob's ``apply_boundary``:
   immediately, at the next instant the target Radio Interfaces are idle
   (``NEXT_TX_BOUNDARY``), or at the next frame boundary (``NEXT_FRAME_BOUNDARY``).
3. :func:`_apply_commit` writes the value, recomputes every graph the knob declares dirty —
   incrementally, around the target only — and, for an immediate commit, re-synchronises the
   receptions in flight so their chunks split exactly where the coupling changed.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from wsim.compiler import target_level_of
from wsim.contracts import (
    ApplyBoundary,
    DirtyGraphKind,
    ResourceNotFoundError,
    ScheduledKnobCommit,
    SemanticValidationError,
)
from wsim.engine_ref import interference, measurements, prb, traffic
from wsim.engine_ref.capability import (
    BEAM_TARGET_KNOB,
    CENTER_FREQ_KNOB,
    CONTROL_FRAME_DURATION_S,
    JAMMER_ENABLED_KNOB,
    MCS_KNOB,
    NEXT_HOP_KNOB,
    NODE_ENABLED_KNOB,
    POINTING_EL_KNOB,
    POINTING_KNOB,
    PRB_SCHEDULER_KNOB,
    SLOT_TABLE_KNOB,
    TX_POWER_KNOB,
)
from wsim.engine_ref.faults import set_node_enabled, sync_jammer
from wsim.engine_ref.knobs import (
    KnobCommitState,
    PendingKnobCommit,
    dirty_graphs_of,
    next_frame_boundary,
    validate_knob_commit,
)
from wsim.engine_ref.primitives import PrbOfdmaParams, TdmaParams, UlGrantParams, orders_of
from wsim.engine_ref.world import PRIORITY_STATE, InterfaceRuntime, SimulationWorld


def schedule_knob_commit(world: SimulationWorld, commit: ScheduledKnobCommit) -> None:
    """Validate a ``ScheduledKnobCommit`` and start its lifecycle at ``apply_at_s``."""
    targets = world.interfaces_under(commit.target_id)  # the target must exist
    spec = validate_knob_commit(
        commit,
        knobs=world.knobs,
        current_time_s=world.now,
        target_level=target_level_of(commit.target_id),
    )
    if commit.knob_id == PRB_SCHEDULER_KNOB:
        # The order must be one of the MAC's own: a station that grants the uplink has no
        # ``priority`` order. Refused here, before the commit is scheduled.
        for interface in targets:
            orders = orders_of(interface.mac)
            if orders is not None and str(commit.value) not in orders:
                raise SemanticValidationError(
                    f"Control Knob 'mac.prb_scheduler' names the order {commit.value!r}, which"
                    f" Radio Interface '{interface.target_id}' does not schedule by: it schedules"
                    f" by {', '.join(orders)}",
                    details={
                        "target_id": interface.target_id,
                        "scheduler": str(commit.value),
                        "known_schedulers": list(orders),
                    },
                )
    world.emit(
        "knob_commit_scheduled",
        commit.target_id,
        knob_id=commit.knob_id,
        apply_at_s=commit.apply_at_s,
        apply_boundary=commit.apply_boundary.value,
        source_instance_id=commit.source_instance_id,
        dirty_graphs=[graph.value for graph in dirty_graphs_of(commit, spec)],
    )
    world.schedule(commit.apply_at_s, PRIORITY_STATE, "knob_due", PendingKnobCommit(commit))


def on_knob_due(world: SimulationWorld, pending: PendingKnobCommit) -> None:
    """``apply_at_s`` was reached: apply now, or wait for the knob's ``apply_boundary``."""
    commit = pending.commit
    boundary = commit.apply_boundary
    if boundary is ApplyBoundary.IMMEDIATE_WITH_CHUNK_SPLIT:
        apply_commit(world, pending)
        return
    pending.state = KnobCommitState.WAITING_FOR_BOUNDARY
    if boundary is ApplyBoundary.NEXT_TX_BOUNDARY:
        world.knob_waiters.append(pending)
        on_interface_idle(world, None)
        return
    frame_s = _frame_duration_of(world, world.interfaces_under(commit.target_id))
    when = next_frame_boundary(max(commit.apply_at_s, world.now), frame_s)
    if when <= world.now + 1e-9:
        apply_commit(world, pending)
    else:
        world.schedule(when, PRIORITY_STATE, "knob_frame", pending)


def on_knob_frame(world: SimulationWorld, pending: PendingKnobCommit) -> None:
    """The frame boundary a ``NEXT_FRAME_BOUNDARY`` commit was waiting for was reached."""
    apply_commit(world, pending)


def on_interface_idle(world: SimulationWorld, interface: InterfaceRuntime | None) -> None:
    """A Radio Interface stopped transmitting or receiving: re-check the commits waiting for it."""
    if not world.knob_waiters:
        return
    still_waiting: list[PendingKnobCommit] = []
    for pending in world.knob_waiters:
        if pending.state is KnobCommitState.APPLIED:
            continue  # applied by a re-entrant idle notification meanwhile
        targets = world.interfaces_under(pending.commit.target_id)
        if all(item.idle for item in targets):
            apply_commit(world, pending)
        else:
            still_waiting.append(pending)
    world.knob_waiters = still_waiting


def apply_commit(world: SimulationWorld, pending: PendingKnobCommit) -> None:
    """Write the knob value on its target and recompute the graphs it makes dirty."""
    commit = pending.commit
    if pending.state is KnobCommitState.APPLIED:
        return  # never applied twice, whatever re-entrant path reaches it
    pending.state = KnobCommitState.APPLIED
    targets = world.interfaces_under(commit.target_id)
    spec = world.knobs[commit.knob_id]
    if commit.knob_id == JAMMER_ENABLED_KNOB and any(item.jammer is None for item in targets):
        raise ResourceNotFoundError(
            f"jammer.enabled targets '{commit.target_id}', which hosts no jammer",
            details={"target_id": commit.target_id},
        )
    if commit.knob_id == SLOT_TABLE_KNOB:
        for interface in targets:
            _check_slot_table(interface, commit.value)
    if commit.knob_id == NODE_ENABLED_KNOB:
        set_node_enabled(world, commit.target_id[len("node:") :], bool(commit.value))
    elif commit.knob_id == BEAM_TARGET_KNOB:
        node_id = commit.target_id[len("node:") :]
        value = commit.value
        if value is None:
            world.satellites._beam_targets.pop(node_id, None)
            world.channel.set_beam_target(node_id, None)
        else:
            pos = value["target_position_m"]
            max_off = float(value.get("max_off_nadir_deg", 45.0))
            world.satellites.set_beam_target(node_id, pos, max_off_nadir_deg=max_off)
            world.channel.set_beam_target(node_id, pos, max_off_nadir_deg=max_off)
    elif commit.knob_id == NEXT_HOP_KNOB:
        node_id = commit.target_id[len("node:") :]
        previous = measurements.serving_station(world, node_id)
        previous_satellite = world.satellites.serving_satellite(node_id)
        node = world.nodes[node_id]
        value = commit.value
        node.next_hop_overrides[str(value["dst_node_id"])] = value["next_hop_node_id"]
        # A new Serving Base Station is a Cell Handover: counted and traced as it takes effect.
        measurements.note_route_change(
            world, node_id, previous, str(value.get("reason", "routing.next_hop"))
        )
        # So, between satellites, a new serving satellite is a Satellite Handover (ADR-0015).
        new_satellite = world.satellites.serving_satellite(node_id)
        world.satellites.note_satellite_handover(
            node_id,
            previous_satellite,
            new_satellite,
            str(value.get("reason", "routing.next_hop")),
        )
        if (
            previous_satellite is not None
            and new_satellite is not None
            and new_satellite != previous_satellite
            and world.channel.handover_interruption_s > 0.0
        ):
            node.handover_resume_s = world.now + world.channel.handover_interruption_s
        # What the node has not sent yet follows its new next hops.
        traffic.reroute_queued(world, node)
    for interface in targets:
        _write_knob(world, interface, commit.knob_id, commit.value)
    dirty = dirty_graphs_of(commit, spec)
    if DirtyGraphKind.INTERFERENCE_GRAPH in dirty:
        interference.refresh_coupling(world, tuple(item.target_id for item in targets))
        interference.resync_receptions(world)
    if DirtyGraphKind.LOGICAL_GRAPH in dirty:
        world.logical.mark_dirty()
    world.touch()
    pending.applied_at_s = world.now
    world.emit(
        "knob_commit_applied",
        commit.target_id,
        knob_id=commit.knob_id,
        source_instance_id=commit.source_instance_id,
        apply_at_s=commit.apply_at_s,
        applied_at_s=world.now,
        waited_for_boundary=world.now > commit.apply_at_s + 1e-9,
        value=commit.value,
    )


def _frame_duration_of(world: SimulationWorld, targets: list[InterfaceRuntime]) -> float:
    """TDMA frame of the target; the control frame when the target mounts no TDMA MAC."""
    for interface in targets:
        if isinstance(interface.mac, (TdmaParams, PrbOfdmaParams, UlGrantParams)):
            return interface.mac.frame_duration_s
    return CONTROL_FRAME_DURATION_S


def _check_slot_table(interface: InterfaceRuntime, table: dict[str, Any]) -> None:
    count = int(table["slots_per_frame"])
    if any(int(slot) >= count for slot in table["tx_slots"]):
        raise SemanticValidationError(
            f"tdma.slot_table on '{interface.target_id}' declares TX slots beyond the frame"
            f" ({count} slots)",
            details={"target_id": interface.target_id, "slots_per_frame": count},
        )


def _write_knob(
    world: SimulationWorld, interface: InterfaceRuntime, knob_id: str, value: Any
) -> None:
    """Write one knob value on one Radio Interface."""
    if knob_id == CENTER_FREQ_KNOB:
        interface.center_freq_hz = float(value)
    elif knob_id == TX_POWER_KNOB:
        interface.tx_power_dbm = float(value)
    elif knob_id == MCS_KNOB:
        interface.mcs_override = int(value)
    elif knob_id == POINTING_KNOB:
        interface.pointing_az_deg = float(value) % 360.0
    elif knob_id == POINTING_EL_KNOB:
        interface.pointing_el_deg = float(value)
    elif knob_id == SLOT_TABLE_KNOB:
        assert isinstance(interface.mac, TdmaParams)
        interface.mac = replace(
            interface.mac,
            frame_duration_s=float(value["frame_duration_s"]),
            slots_per_frame=int(value["slots_per_frame"]),
        )
        interface.tx_slots = tuple(sorted(int(slot) for slot in value["tx_slots"]))
        interface.slot_table_epoch += 1
    elif knob_id == PRB_SCHEDULER_KNOB:
        if orders_of(interface.mac) is None or interface.prb is None:
            raise ResourceNotFoundError(
                f"mac.prb_scheduler targets Radio Interface '{interface.target_id}', which"
                " schedules no slots of blocks",
                details={"target_id": interface.target_id},
            )
        prb.set_scheduler(interface, str(value))
    elif knob_id == JAMMER_ENABLED_KNOB:
        if interface.jammer is None:
            raise ResourceNotFoundError(
                f"jammer.enabled targets Radio Interface '{interface.target_id}', which hosts"
                " no jammer",
                details={"target_id": interface.target_id},
            )
        interface.jammer.forced_enabled = bool(value)
        sync_jammer(world, interface.jammer)
