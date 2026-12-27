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
schedules its downlink, a terminal its uplink. That queue is kept per link (:class:`LinkQueues`):
planning a slot walks the links that have packets waiting, never the packets themselves, so a
backlog of any size costs a slot the same.

In a scenario with satellites a link between a satellite and a node on the ground is carried by
the ``Beam`` of the satellite that holds the node (ADR-0015, "Beams"): whichever end schedules
the link, its blocks come from that beam's budget, and a node standing in none of the satellite's
beams is granted nothing and keeps its packets waiting (:func:`cell_of`).
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from wsim.contracts import LinkRole, NodeRole
from wsim.contracts.twin import PrbAllocationEntry
from wsim.engine_ref import ntn_timing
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
#: The links the beams of a ``Satellite Node`` do not carry (ADR-0015, "Beams"). Its beams are
#: laid out for the service band and say where a node on the ground served by them stands: a
#: ``Feeder Link`` reaches a ``Feeder Station`` that may stand far outside them while the satellite
#: is high over it, and an ``Inter-Satellite Link`` reaches no node on the ground at all. A link of
#: either kind takes its interface's first cell, and an interface that carries none but such links
#: has that one cell.
LINKS_OUTSIDE_THE_BEAMS: frozenset[LinkRole] = frozenset(
    {LinkRole.FEEDER, LinkRole.INTER_SATELLITE}
)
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
    #: Under the timing of Release 17, the packets the slot planned last may carry, by link
    #: (``wsim.engine_ref.ntn_timing``); empty otherwise, and after a resume until the next slot.
    eligible: dict[str, list[QueuedPacket]] = field(default_factory=dict)
    #: How many cells the interface schedules, each with its own budget of ``total_prbs`` blocks:
    #: one, or one per ``Beam`` of a ``Satellite Node`` (ADR-0015, "Beams") when its beams serve
    #: the links the interface carries; set when the world is built. Which cell a link's blocks
    #: come from is :func:`cell_of`'s to say.
    cells: int = 1


class LinkQueues:
    """The packets waiting at a PRB interface, kept in one line per link.

    A packet joins the end of its link's line when it is queued, and leaves from the front of
    that line when its link is granted. Both take constant time however many packets wait. The
    scheduler asks for the links that have packets waiting and for the first packet of each, so
    planning a slot costs time in the number of those links and in none of the backlog.
    """

    __slots__ = ("_lines", "_count")

    def __init__(self) -> None:
        self._lines: dict[str, deque[QueuedPacket]] = {}
        self._count = 0

    def append(self, packet: QueuedPacket) -> None:
        link = packet.link
        if link is None:  # unreachable: a packet is queued only once it has a link to go by
            raise ValueError("a packet reaches a transmit queue only with its Logical Link chosen")
        self._lines.setdefault(link_key(link), deque()).append(packet)
        self._count += 1

    def take(self, link: str) -> QueuedPacket | None:
        """Take the first packet waiting for ``link``, or ``None`` when none is."""
        line = self._lines.get(link)
        if not line:
            return None
        packet = line.popleft()
        self._count -= 1
        if not line:
            del self._lines[link]
        return packet

    def packet(self, link: str, position: int) -> QueuedPacket:
        """The ``position``-th packet waiting for ``link``, counting the first as zero."""
        return self._lines[link][position]

    def take_packet(self, packet: QueuedPacket) -> QueuedPacket:
        """Take ``packet`` itself out of the line of its link, wherever it waits in it."""
        link = packet.link
        if link is None:  # unreachable: a packet is queued only once it has a link to go by
            raise ValueError("a packet reaches a transmit queue only with its Logical Link chosen")
        line = self._lines[link_key(link)]
        line.remove(packet)
        self._count -= 1
        if not line:
            del self._lines[link_key(link)]
        return packet

    @property
    def waiting(self) -> dict[str, int]:
        """How many packets wait for each link, by link, in link order."""
        return {link: len(line) for link, line in sorted(self._lines.items())}

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Iterator[QueuedPacket]:
        for link in sorted(self._lines):
            yield from self._lines[link]

    def __bool__(self) -> bool:
        return self._count > 0

    def clear(self) -> None:
        self._lines.clear()
        self._count = 0

    def extend(self, packets: Iterable[QueuedPacket]) -> None:
        for packet in packets:
            self.append(packet)

    def pop(self, index: int = 0) -> QueuedPacket:
        """Take the ``index``-th waiting packet in queue order; the scheduler itself uses
        :meth:`take`."""
        packet = next(
            (item for position, item in enumerate(self) if position == index),
            None,
        )
        if packet is None or packet.link is None:
            raise IndexError("pop index out of range")
        found = self.take(link_key(packet.link))
        assert found is packet
        return packet


def attach(interface: InterfaceRuntime) -> None:
    """Give an interface mounting ``mac.prb_ofdma.v1`` its scheduler state and its per-link
    queue, at build time."""
    interface.prb = PrbState()
    interface.queue = LinkQueues()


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
        if interface.timing is None:
            when = next_slot_start(world.now, params.slot_duration_s)
        else:
            # The slots are those of the interface's own frame, which its timing advance shifts
            # where it declares the timing of Release 17 (ADR-0015).
            when = ntn_timing.next_slot_start(world, interface, world.now)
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
    from wsim.engine_ref.world import PRIORITY_START

    interface.opportunity_pending = False
    params = interface.mac
    assert isinstance(params, PrbOfdmaParams)
    # The slot counts in the measures of the timing before anything gives it up (ADR-0015): a
    # transport block on the air or ready is time with a block, whether a packet longer than a
    # slot keeps the interface busy or a signal arriving at it makes the interface give the slot
    # up. It is waiting only where no HARQ process could carry a ready block.
    ntn_timing.tick(interface, params.slot_duration_s)
    if interface.busy:
        # A packet longer than a slot is still on the air: nothing is scheduled until it ends.
        traffic.schedule_next(world, interface)
        return
    if ntn_timing.blocks_transmit(world, interface):
        # Under the timing of Release 17 a signal is arriving at an interface that does not
        # transmit and receive at once: this slot is given up and the next one is looked at.
        world.schedule(
            ntn_timing.next_slot_start(world, interface, world.now + params.slot_duration_s / 2.0),
            PRIORITY_START,
            SLOT_EVENT,
            interface,
        )
        interface.opportunity_pending = True
        return
    plan_slot(world, interface)
    state = interface.prb
    assert state is not None
    if not state.grants and interface.queue:
        # Something waits that cannot be sent in this slot — a service link whose node on the
        # ground stands in no beam of the satellite. The next slot is looked at when it opens, and
        # not this one again. An empty queue plans no further slot: the packet it waited for left
        # the queue before the slot, and the chain ends here as it did before packets could wait
        # for a beam (traffic.schedule_next returns at once).
        params = interface.mac
        assert isinstance(params, PrbOfdmaParams)
        later = world.now + params.slot_duration_s / 2.0
        when = (
            next_slot_start(later, params.slot_duration_s)
            if interface.timing is None
            else ntn_timing.next_slot_start(world, interface, later)
        )
        world.schedule(when, PRIORITY_START, SLOT_EVENT, interface)
        interface.opportunity_pending = True
        return
    traffic.schedule_next(world, interface)


def on_prb_grant(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """Send the next grant of the slot: the first queued packet of the link it was given to."""
    from wsim.engine_ref import mac, traffic

    state = interface.prb
    assert state is not None
    queued = _lines(interface)
    # While this opportunity runs nothing arms another: a requeue must not cut into the slot.
    interface.opportunity_pending = True
    try:
        while state.grants and not interface.busy:
            if ntn_timing.blocks_transmit(world, interface):
                break  # a signal began arriving at the interface: the rest of the slot is given up
            grant = state.grants.pop(0)
            packet = (
                queued.take(grant.link)
                if interface.timing is None
                else _take_sendable(interface, queued, grant.link)
            )
            if packet is None:
                continue  # nothing is left for this link: the grant is given up
            reason = mac.pre_tx_failure(world, interface, packet)
            if reason is None:
                if mac.start_data_tx(world, interface, packet):
                    break
                continue  # its path was down: the attempt is recorded and queued again already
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
    if interface.timing is None:
        slot_index = int(round(world.now / params.slot_duration_s))
        eligible = None
    else:
        # The slot is one of the interface's own frame, and only the packets whose slot has come
        # and that a HARQ process can carry may be granted in it (ADR-0015, the timing of
        # Release 17).
        slot_index = ntn_timing.slot_index_at(world, interface, world.now)
        eligible = _eligible_packets(interface, slot_index)
    queued_lines = _lines(interface)
    if eligible is None:
        waiting = queued_lines.waiting  # the links with packets waiting, and how many each
    else:
        waiting = {link: len(packets) for link, packets in eligible.items()}

    # The slot planned last is over: fold what it granted into the throughput averages.
    for history in state.history.values():
        served_bps = history.granted_bits / params.slot_duration_s
        history.average_bps += (served_bps - history.average_bps) / PF_WINDOW_SLOTS
        history.granted_bits = 0

    total = params.total_prbs
    # Each cell — the interface's one, or each beam of a satellite — has its own budget of blocks.
    used_in_cell: dict[int, int] = {}
    used = 0
    grants: list[PrbGrant] = []
    granted: dict[str, int] = {}  # packets granted so far, per link, in this slot
    progress = True
    while progress:
        progress = False
        for destination in _scheduling_order(world, interface, waiting, eligible):
            count = granted.get(destination, 0)
            if count >= waiting[destination]:
                continue
            # The packets of a link are granted in the order they queued, so the next one is the
            # ``count``-th of its line; the first is asked for directly. Under the timing of
            # Release 17 the line counts only the packets the slot may carry.
            packet = _packet_at(queued_lines, eligible, destination, count)
            assert packet.link is not None
            cell = cell_of(world, interface, packet.link)
            if cell is None:
                # No beam of the satellite holds the node on the ground: nothing carries the link.
                continue
            demand = demand_prbs(world, interface, packet)
            if used_in_cell.get(cell, 0) + demand > total:
                continue  # not enough blocks left in the cell for a whole packet: the link waits
            node_id, direction = granted_node(interface, packet.link)
            grants.append(
                PrbGrant(destination, node_id, direction, demand, used_in_cell.get(cell, 0))
            )
            used_in_cell[cell] = used_in_cell.get(cell, 0) + demand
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
        item for item in _round_robin_order(state.rotation, waiting) if item not in served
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
        timing=params.timing,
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

    A ``Base Station`` sends downlink, to the packet's destination, and so does a ``Satellite
    Node``, whose beams carry its downlink to the terminals in them. Anything else sends uplink,
    and the blocks are its own.
    """
    if interface.node.role in BASE_STATION_ROLES or interface.node.role is NodeRole.SATELLITE:
        return link.dst_node_id, "downlink"
    return interface.node.node_id, "uplink"


def cell_of(world: SimulationWorld, interface: InterfaceRuntime, link: LogicalLink) -> int | None:
    """The cell a link's blocks come from, or ``None`` when the link is given no blocks.

    A link the beams do not carry (:data:`LINKS_OUTSIDE_THE_BEAMS`) takes the interface's first
    cell, and so does a link that does not join a satellite to a node on the ground. One that does
    takes the ``Beam`` of the satellite that holds the node on the ground, at whichever end the
    link is scheduled: the satellite sends downlink from the budget of that beam, and the node's
    own interface — which has the one cell of any interface on the ground — is granted blocks for
    its uplink only while a beam holds it. A node standing in none of the satellite's beams is
    given no block in either direction, and its packets wait for one.

    A terminal whose Radio Interface transmits in slots of its own (``mac.tdma.v1``,
    ``mac.csma.v1``) is not asked: it sends as its slots say, and its packets are judged by the
    Unified Per-Packet Adjudication Chain at the satellite.
    """
    state = interface.prb
    if state is None:
        return 0
    if link.link_role in LINKS_OUTSIDE_THE_BEAMS:
        return 0  # no beam says where the far end of this link stands
    sender, receiver = interface.node, world.nodes[link.dst_node_id]
    if sender.role is NodeRole.SATELLITE and receiver.role is not NodeRole.SATELLITE:
        satellite_id, ground_node_id = sender.node_id, receiver.node_id
    elif receiver.role is NodeRole.SATELLITE and sender.role is not NodeRole.SATELLITE:
        satellite_id, ground_node_id = receiver.node_id, sender.node_id
    else:
        return 0  # the link does not join a satellite to a node on the ground
    beam = world.satellites.beam_of(satellite_id, ground_node_id, world.now)
    return None if beam is None else beam.index


def utilization(interfaces: list[InterfaceRuntime]) -> tuple[int, int, float]:
    """``(blocks used, blocks there are, share used)`` of the slot each PRB interface planned
    last, summed over the PRB interfaces of a view. A satellite's blocks are those of all its
    beams."""
    used = sum(item.prb.used_prbs for item in interfaces if item.prb is not None)
    total = 0
    for item in interfaces:
        if isinstance(item.mac, PrbOfdmaParams) and item.prb is not None:
            total += item.mac.total_prbs * item.prb.cells
    return used, total, used / total if total else 0.0


def _eligible_packets(interface: InterfaceRuntime, slot: int) -> dict[str, list[QueuedPacket]]:
    """The packets waiting at ``interface`` that the slot ``slot`` of its frame may carry, by link,
    a transport block waiting to be repeated before a new one: those whose slot has come, as many
    new ones of each destination as its free HARQ processes can carry in the slot, and the ones its
    processes hold and wait to repeat.

    The queue is walked only as far as the slot can need: a terminal with a long backlog and no free
    process costs one look, not one per packet."""
    timing = interface.timing
    assert timing is not None
    eligible: dict[str, list[QueuedPacket]] = {}
    free: dict[str, int] = {}
    held: dict[str, int] = {}
    found: dict[str, int] = {}
    for packet in interface.queue:
        assert packet.link is not None
        destination = packet.dst_node_id
        if destination not in free:
            processes = timing.link_of(destination, _uplink(packet)).processes
            free[destination] = sum(1 for process in processes if process.free_in(slot))
            held[destination] = sum(1 for process in processes if process.holding is not None)
            found[destination] = 0
        process = ntn_timing.process_for(interface, packet, slot)
        if process is None:
            continue
        if process.holding is None:
            if free[destination] <= 0:
                continue
            free[destination] -= 1
        else:
            found[destination] += 1
        eligible.setdefault(link_key(packet.link), []).append(packet)
        if free[destination] == 0 and found[destination] == held[destination]:
            # Nothing more of this destination can be carried in the slot.
            free[destination] = -1
        if all(count < 0 for count in free.values()) and all(
            found[destination] == held[destination] for destination in held
        ):
            break
    for packets in eligible.values():
        packets.sort(key=lambda packet: not ntn_timing.is_repeated(interface, packet))
    if interface.prb is not None:
        interface.prb.eligible = eligible
    return eligible


def _uplink(packet: QueuedPacket) -> bool:
    link = packet.link
    return link is not None and link.link_role is LinkRole.SERVICE


def _packet_at(
    queued: LinkQueues,
    eligible: dict[str, list[QueuedPacket]] | None,
    destination: str,
    position: int,
) -> QueuedPacket:
    """The ``position``-th packet of ``destination`` the slot may grant."""
    return (
        queued.packet(destination, position)
        if eligible is None
        else eligible[destination][position]
    )


def _take_sendable(
    interface: InterfaceRuntime, queued: LinkQueues, link: str
) -> QueuedPacket | None:
    """Take out of the line of ``link`` its first packet that a HARQ process can carry now."""
    state = interface.prb
    assert state is not None
    planned = state.eligible.get(link)
    while planned:
        packet = planned[0]
        if ntn_timing.process_for(interface, packet) is not None:
            return queued.take_packet(planned.pop(0))
        planned.pop(0)  # planned a moment ago, but its process was taken since
    sendable = [
        packet
        for packet in queued
        if packet.link is not None
        and link_key(packet.link) == link
        and ntn_timing.process_for(interface, packet) is not None
    ]
    if not sendable:
        return None
    chosen = next(
        (packet for packet in sendable if ntn_timing.is_repeated(interface, packet)), sendable[0]
    )
    return queued.take_packet(chosen)


def _lines(interface: InterfaceRuntime) -> LinkQueues:
    """The per-link queue of a PRB interface."""
    queued = interface.queue
    assert isinstance(queued, LinkQueues)
    return queued


def _round_robin_order(rotation: list[str], waiting: dict[str, int]) -> list[str]:
    """The round-robin line as it stands for this slot: the links it already knows that still wait
    first, then the links that newly wait, in target-id order."""
    known = [item for item in rotation if item in waiting]
    return known + sorted(waiting.keys() - set(known))


def _scheduling_order(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    waiting: dict[str, int],
    eligible: dict[str, list[QueuedPacket]] | None = None,
) -> list[str]:
    """The links with packets waiting, the first to be offered the slot's blocks first."""
    params = interface.mac
    state = interface.prb
    assert isinstance(params, PrbOfdmaParams) and state is not None
    order = _round_robin_order(state.rotation, waiting)
    if params.scheduler == "priority":
        preferred = set(params.priority_node_ids)
        first: list[str] = []
        rest: list[str] = []
        for destination in order:
            link = _packet_at(_lines(interface), eligible, destination, 0).link
            assert link is not None
            node_id, _ = granted_node(interface, link)
            (first if node_id in preferred else rest).append(destination)
        return first + rest
    if params.scheduler == "pf":
        metric = _proportional_fair_metric(world, interface, eligible)
        return sorted(waiting, key=lambda destination: (-metric(destination), destination))
    return order


def _proportional_fair_metric(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    eligible: dict[str, list[QueuedPacket]] | None = None,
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
        packet = _packet_at(_lines(interface), eligible, destination, 0)
        sinr_db = UNKNOWN_SINR_DB if history.sinr_db is None else history.sinr_db
        efficiency = 0.0 if sinr_db == float("-inf") else math.log2(1.0 + 10.0 ** (sinr_db / 10.0))
        promised_bps = demand_prbs(world, interface, packet) * blocks_hz * efficiency
        return promised_bps / max(history.average_bps, PF_AVG_FLOOR_BPS)

    return metric
