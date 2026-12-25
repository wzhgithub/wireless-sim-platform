"""PRB / OFDMA scheduling: the ``mac.prb_ofdma.v1`` transmit opportunities.

An interface that mounts ``mac.prb_ofdma.v1`` sends in slots of ``slot_duration_s``. At the start
of a slot it divides the slot's ``total_prbs`` ``Physical Resource Blocks`` among the links that
have packets waiting, and traces a ``prb_allocation`` event for every grant. The grants of a slot
are then transmitted one after another, each a transmission like any other: it goes out whole and
is adjudicated at its receiver by the Unified Per-Packet Adjudication Chain. Nothing is dropped or
delivered here.

One slot's blocks are a budget. A packet's demand is the share of the slot its airtime takes,
expressed in blocks, so the packets granted in a slot fit back to back into it. A link is given
whole packets, never a fraction of one: a packet is granted only if the blocks it needs are still
in the budget, and a slot ends with what no waiting packet can use.

Three orders decide who is offered the budget first:

* ``rr`` — the links in turn; a link that was granted goes to the back of the line.
* ``pf`` — by proportional fairness: the bits a link's recent SINR promises it, per unit of its
  moving-average throughput, largest first. A link with a good channel is served more often until
  its average catches up.
* ``priority`` — the links to the nodes named in ``priority_node_ids`` first, in turn among
  themselves, then every other link in turn.

The interface that mounts the MAC schedules its own transmit queue: a station mounting it
schedules its downlink, a terminal its uplink.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from wsim.contracts.twin import PrbAllocationEntry
from wsim.engine_ref.measurements import BASE_STATION_ROLES
from wsim.engine_ref.primitives import PrbOfdmaParams

if TYPE_CHECKING:
    from wsim.engine_ref.adjudication import ChainVerdict
    from wsim.engine_ref.dual_graph import LogicalLink
    from wsim.engine_ref.world import InterfaceRuntime, QueuedPacket, SimulationWorld

#: ``event_kind`` of the engine event that opens a scheduling slot.
SLOT_EVENT = "prb_slot"
#: ``event_kind`` of the engine event that sends the next grant of a slot.
GRANT_EVENT = "prb_grant"
#: ``event_kind`` of the engine event that records one grant, as a ``PrbAllocationEntry``.
ALLOCATION_EVENT = "prb_allocation"
#: Slots the proportional-fair throughput average reaches over.
PF_WINDOW_SLOTS = 20
#: Smallest average throughput, in bits per second, a link is credited with, so that the metric
#: of a link never served divides by this rather than by zero.
PF_AVG_FLOOR_BPS = 1.0
#: SINR, in dB, a link is taken at until one of its packets has been adjudicated.
UNKNOWN_SINR_DB = 0.0


@dataclass
class PrbGrant:
    """One packet of a link admitted into a slot, and the blocks it was given."""

    link: str  # target id of the destination Radio Interface
    node_id: str  # the node the blocks are given to
    direction: str  # "downlink" or "uplink"
    prb_count: int
    start_prb: int


@dataclass
class LinkHistory:
    """What the scheduler remembers of one link: its average throughput and its recent SINR."""

    average_bps: float = PF_AVG_FLOOR_BPS
    sinr_db: float | None = None
    sinr_at_s: float = -1.0
    #: Bits granted in the slot being planned; folded into the average when the next is planned.
    granted_bits: int = 0


@dataclass
class PrbState:
    """The run state of one PRB scheduling interface."""

    #: Links (destination target ids) in round-robin order: the front of the line first.
    rotation: list[str] = field(default_factory=list)
    history: dict[str, LinkHistory] = field(default_factory=dict)
    #: Grants of the current slot that have not been transmitted yet.
    grants: list[PrbGrant] = field(default_factory=list)
    slot_index: int = -1
    #: Blocks allocated in the slot planned last.
    used_prbs: int = 0
    #: Blocks allocated over the run so far, and slots in which a plan was made.
    allocated_prb_slots: int = 0
    planned_slots: int = 0


def attach(interface: InterfaceRuntime) -> None:
    """Give an interface mounting ``mac.prb_ofdma.v1`` its scheduler state, at build time."""
    interface.prb = PrbState()


def link_key(link: LogicalLink) -> str:
    """The link a queued packet is bound for, as the scheduler names it."""
    return f"iface:{link.dst_node_id}:{link.dst_interface_id}"


def schedule_next(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """Arm the interface's next transmit opportunity: the rest of this slot's grants, or the next
    slot. Called only when the interface is idle, has packets waiting and arms nothing yet."""
    from wsim.engine_ref.world import PRIORITY_START

    if interface.prb is not None and interface.prb.grants:
        world.schedule(world.now, PRIORITY_START, GRANT_EVENT, interface)
    else:
        params = interface.mac
        assert isinstance(params, PrbOfdmaParams)
        when = next_slot_start(world.now, params.slot_duration_s)
        world.schedule(when, PRIORITY_START, SLOT_EVENT, interface)
    interface.opportunity_pending = True


def next_slot_start(now_s: float, slot_s: float) -> float:
    """Start of the slot at or after ``now_s``, on the nanosecond grid.

    A ``now_s`` exactly on a slot boundary belongs to the slot that starts there.
    """
    from wsim.engine_ref import traffic

    index = math.floor(now_s / slot_s + 1e-9)
    start = traffic.grid_instant(index * slot_s)
    if start < now_s - 1e-12:
        start = traffic.grid_instant((index + 1) * slot_s)
    return start


def on_prb_slot(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """A scheduling slot opened. The interface plans its grants when it is free to send."""
    from wsim.engine_ref import traffic

    interface.opportunity_pending = False
    if interface.busy:
        # A packet longer than a slot is still on the air: nothing is scheduled until it ends.
        traffic.schedule_next(world, interface)
        return
    plan_slot(world, interface)
    traffic.schedule_next(world, interface)


def on_prb_grant(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """Send the next grant of the slot: the first queued packet of the link it was given to."""
    from wsim.engine_ref import mac, traffic

    state = interface.prb
    assert state is not None
    # While this opportunity runs nothing arms another: a requeue must not cut into the slot.
    interface.opportunity_pending = True
    try:
        while state.grants and not interface.busy:
            grant = state.grants.pop(0)
            packet = _queued_packet(interface, grant.link)
            if packet is None:
                continue  # nothing is left for this link: the grant is given up
            interface.queue.remove(packet)
            reason = mac.pre_tx_failure(world, interface, packet)
            if reason is None:
                mac.start_data_tx(world, interface, packet)
                break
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
    finally:
        interface.opportunity_pending = False
    traffic.schedule_next(world, interface)


def plan_slot(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """Divide this slot's blocks among the queued links, trace every grant, and keep the grants
    to be transmitted."""
    params = interface.mac
    state = interface.prb
    assert isinstance(params, PrbOfdmaParams) and state is not None
    slot_index = int(round(world.now / params.slot_duration_s))
    links: dict[str, list[int]] = {}
    for index, packet in enumerate(interface.queue):
        if packet.link is not None:
            links.setdefault(link_key(packet.link), []).append(index)

    # The slot planned last is over: fold what it granted into the throughput averages.
    for history in state.history.values():
        served_bps = history.granted_bits / params.slot_duration_s
        history.average_bps += (served_bps - history.average_bps) / PF_WINDOW_SLOTS
        history.granted_bits = 0

    total = params.total_prbs
    used = 0
    grants: list[PrbGrant] = []
    granted: dict[str, int] = {}  # packets granted so far, per link, in this slot
    progress = True
    while progress:
        progress = False
        for destination in _scheduling_order(world, interface, links):
            queue = links.get(destination, ())
            count = granted.get(destination, 0)
            if count >= len(queue):
                continue
            packet = interface.queue[queue[count]]
            assert packet.link is not None
            demand = demand_prbs(world, interface, packet)
            if used + demand > total:
                continue  # not enough blocks are left for a whole packet: the link waits
            node_id, direction = granted_node(interface, packet.link)
            grants.append(PrbGrant(destination, node_id, direction, demand, used))
            used += demand
            granted[destination] = count + 1
            history = state.history.setdefault(destination, LinkHistory())
            history.granted_bits += packet.size_bytes * 8
            progress = True

    for grant in grants:
        entry = PrbAllocationEntry(
            slot_index=slot_index,
            node_id=grant.node_id,
            link_direction="downlink" if grant.direction == "downlink" else "uplink",
            start_prb=grant.start_prb,
            prb_count=grant.prb_count,
        )
        world.prb_allocations.append(entry)
        world.emit(
            ALLOCATION_EVENT, interface.target_id, scheduler=params.scheduler, **entry.model_dump()
        )

    # In the round-robin line a link that was granted goes to the back, in the order it was served.
    served = list(dict.fromkeys(grant.link for grant in grants))
    state.rotation = [
        item for item in _round_robin_order(state.rotation, links) if item not in served
    ]
    state.rotation += served
    state.grants = grants
    state.slot_index = slot_index
    state.used_prbs = used
    state.allocated_prb_slots += used
    state.planned_slots += 1


def note_verdict(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    destination: InterfaceRuntime,
    verdict: ChainVerdict,
) -> None:
    """Remember the SINR a packet of this interface was last adjudicated with at ``destination``."""
    state = interface.prb
    sinr_db = verdict.effective_sinr_db
    if state is None or sinr_db is None or not math.isfinite(sinr_db):
        return
    history = state.history.setdefault(destination.target_id, LinkHistory())
    history.sinr_db = sinr_db
    history.sinr_at_s = world.now


def set_scheduler(interface: InterfaceRuntime, scheduler: str) -> None:
    """Switch the strategy the interface schedules with; it applies to the next slot planned."""
    params = interface.mac
    assert isinstance(params, PrbOfdmaParams)
    interface.mac = PrbOfdmaParams(
        slot_duration_s=params.slot_duration_s,
        total_prbs=params.total_prbs,
        scheduler=scheduler,
        priority_node_ids=params.priority_node_ids,
        max_tx_attempts=params.max_tx_attempts,
    )


def demand_prbs(world: SimulationWorld, interface: InterfaceRuntime, packet: QueuedPacket) -> int:
    """Blocks a packet needs to be sent inside one slot: its airtime as a share of the slot."""
    params = interface.mac
    assert isinstance(params, PrbOfdmaParams)
    mcs = interface.mcs_override if interface.mcs_override is not None else packet.mcs
    share = world.phy.airtime_s(packet.size_bytes, mcs) / params.slot_duration_s
    return max(1, min(params.total_prbs, math.ceil(share * params.total_prbs - 1e-9)))


def granted_node(interface: InterfaceRuntime, link: LogicalLink) -> tuple[str, str]:
    """The node a grant is given to, and the direction it is sent in.

    A ``Base Station`` sends downlink, to the packet's destination. Anything else sends uplink,
    and the blocks are its own.
    """
    if interface.node.role in BASE_STATION_ROLES:
        return link.dst_node_id, "downlink"
    return interface.node.node_id, "uplink"


def utilization(interfaces: list[InterfaceRuntime]) -> tuple[int, int, float]:
    """``(blocks used, blocks there are, share used)`` of the slot each PRB interface planned
    last, summed over the PRB interfaces of a view."""
    used = sum(item.prb.used_prbs for item in interfaces if item.prb is not None)
    params = [item.mac for item in interfaces if isinstance(item.mac, PrbOfdmaParams)]
    total = sum(item.total_prbs for item in params)
    return used, total, used / total if total else 0.0


def _queued_packet(interface: InterfaceRuntime, link: str) -> QueuedPacket | None:
    return next(
        (
            packet
            for packet in interface.queue
            if packet.link is not None and link_key(packet.link) == link
        ),
        None,
    )


def _round_robin_order(rotation: list[str], links: dict[str, list[int]]) -> list[str]:
    """The round-robin line as it stands for this slot: the links it already knows that still wait
    first, then the links that newly wait, in target-id order."""
    known = [item for item in rotation if item in links]
    return known + sorted(set(links) - set(known))


def _scheduling_order(
    world: SimulationWorld, interface: InterfaceRuntime, links: dict[str, list[int]]
) -> list[str]:
    """The links with packets waiting, the first to be offered the slot's blocks first."""
    params = interface.mac
    state = interface.prb
    assert isinstance(params, PrbOfdmaParams) and state is not None
    order = _round_robin_order(state.rotation, links)
    if params.scheduler == "priority":
        preferred = set(params.priority_node_ids)
        first: list[str] = []
        rest: list[str] = []
        for destination in order:
            node_id, _ = granted_node(interface, _link_of(interface, links, destination))
            (first if node_id in preferred else rest).append(destination)
        return first + rest
    if params.scheduler == "pf":
        metric = _proportional_fair_metric(world, interface, links)
        return sorted(links, key=lambda destination: (-metric(destination), destination))
    return order


def _link_of(
    interface: InterfaceRuntime, links: dict[str, list[int]], destination: str
) -> LogicalLink:
    link = interface.queue[links[destination][0]].link
    assert link is not None
    return link


def _proportional_fair_metric(
    world: SimulationWorld, interface: InterfaceRuntime, links: dict[str, list[int]]
) -> Callable[[str], float]:
    """``bits a link would be sent with now, per unit of its average throughput``.

    The bits are those its next packet would be granted at the spectral efficiency its recent SINR
    supports, per hertz of its blocks. A link none of whose packets was adjudicated yet is taken
    at :data:`UNKNOWN_SINR_DB`.
    """
    params = interface.mac
    state = interface.prb
    assert isinstance(params, PrbOfdmaParams) and state is not None
    blocks_hz = interface.bandwidth_hz / params.total_prbs

    def metric(destination: str) -> float:
        history = state.history.setdefault(destination, LinkHistory())
        packet = interface.queue[links[destination][0]]
        sinr_db = UNKNOWN_SINR_DB if history.sinr_db is None else history.sinr_db
        efficiency = 0.0 if sinr_db == float("-inf") else math.log2(1.0 + 10.0 ** (sinr_db / 10.0))
        promised_bps = demand_prbs(world, interface, packet) * blocks_hz * efficiency
        return promised_bps / max(history.average_bps, PF_AVG_FLOOR_BPS)

    return metric
