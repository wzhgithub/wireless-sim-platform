"""Scheduling in slots of ``Physical Resource Blocks``: the ``mac.prb_ofdma.v1`` transmit
opportunities, and the uplink a station grants by ``mac.ul_grant.v1``.

An interface that mounts ``mac.prb_ofdma.v1`` sends in slots of ``slot_duration_s``. At the start
of a slot it divides the slot's ``total_prbs`` ``Physical Resource Blocks`` among the links that
have packets waiting, and traces a ``prb_allocation`` event for every grant. The grants of a slot
are then transmitted one after another, each a transmission like any other: it goes out whole and
is adjudicated at its receiver by the Unified Per-Packet Adjudication Chain. Nothing is dropped or
delivered here.

A ``Base Station`` that mounts ``mac.ul_grant.v1`` plans its slots the same way, with one budget
of blocks for two kinds of grant: the packets of its own queue, which it sends itself as
``downlink`` grants, and the uplinks of the terminals attached to it, which it grants as
``uplink`` grants and the terminals send. A terminal that has something to send asks the station
for blocks when its packet is queued (:func:`uplink_waiting`); the station keeps the asks in the
order they came and, when it plans a slot, counts what each asking terminal still has waiting. A
terminal that mounts the MAC keeps a queue of its own per link and transmits nothing until the
station hands it a grant: the station's parameters are the cell's. The interface that mounts
``mac.prb_ofdma.v1`` schedules its own transmit queue as before: a station mounting it schedules
its downlink, a terminal its uplink, in blocks that are then the terminal's own.

One slot's blocks are a budget. A packet's demand is the share of the slot its airtime takes,
expressed in blocks, so the packets granted in a slot fit back to back into it. A link is given
whole packets, never a fraction of one: a packet is granted only if the blocks it needs are still
in the budget, and a slot ends with what no waiting packet can use.

The orders decide who is offered the budget first:

* ``rr`` — the links in turn; a link that was granted goes to the back of the line. A station that
  grants the uplink moves it there after each pass over the waiting links, and not only once the
  slot is over: where a slot has room for more packets than one pass grants, the room left goes
  to the links in turn from one slot to the next. An interface that schedules its own queue turns
  the line once a slot, as it always has.
* ``pf`` — by proportional fairness: the bits a link's recent SINR promises it, per unit of its
  moving-average throughput, largest first. A link with a good channel is served more often until
  its average catches up.
* ``priority`` — the links to the nodes named in ``priority_node_ids`` first, in turn among
  themselves, then every other link in turn. An order of ``mac.prb_ofdma.v1`` alone.

The interface that mounts ``mac.prb_ofdma.v1`` schedules its own transmit queue, kept per link
(:class:`LinkQueues`): planning a slot walks the links that have packets waiting, never the
packets themselves, so a backlog of any size costs a slot the same, whether the backlog waits at
the station or at its terminals.

A grant says who sends and in which slot, and from which budget of blocks it is paid. A link on
the ground is paid from the one budget of the interface that schedules it. In a scenario with
satellites a link between a satellite and a node on the ground is carried by the ``Beam`` of the
satellite that holds the node (ADR-0015, "Beams"), and is paid from that beam's budget whoever
schedules it: the satellite's interface sends its downlink to a terminal from the budget of the
beam holding that terminal, and the interface of a node on the ground that mounts
``mac.prb_ofdma.v1`` is granted blocks for its uplink from the budget of the beam holding the
node. A node standing in none of the satellite's beams is granted nothing and keeps its packets
waiting (:func:`cell_of`).

An interface that mounts ``mac.prb_ofdma.v1`` may declare the timing of the radio interface of
Release 17 under ``ntn_timing`` of the MAC (ADR-0015, "The timing of the radio interface";
:mod:`wsim.engine_ref.ntn_timing`). Its slots are then those of its own frame, which its timing
advance shifts against the gateway's, and a slot grants only the packets whose slot has come and
that one of its HARQ processes can carry; a signal arriving at the interface makes it give the
slot up. The timing and the uplink a station grants were built by two parts of the satellite line
at once and are joined here: a grant says who sends and in which slot, and the timing says which
packets that slot may carry.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from wsim.contracts import CapabilityMismatchError, EngineExecutionError, LinkRole, NodeRole
from wsim.contracts.twin import PrbAllocationEntry
from wsim.engine_ref import ntn_timing
from wsim.engine_ref.measurements import BASE_STATION_ROLES
from wsim.engine_ref.primitives import PrbOfdmaParams, SlotParams, UlGrantParams, orders_of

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
#: How a station names the uplink of one terminal: its target id, under a prefix that keeps it
#: apart from the links of the station's own queue, which are named by their destination.
UPLINK_PREFIX = "uplink:"


def uplink_key(transmitter: InterfaceRuntime) -> str:
    """The key a station schedules a terminal's uplink under."""
    return f"{UPLINK_PREFIX}{transmitter.target_id}"


@dataclass
class PrbGrant:
    """One packet admitted into a slot, and the blocks it was given.

    ``link`` is the line the packet waits in: a line of the scheduler's own queue for a downlink
    grant, a line of the terminal's queue for an uplink grant. ``transmitter`` is the target id
    of the Radio Interface that sends it: the scheduler's own, or the terminal of an uplink grant.
    ``start_prb`` counts from the first block of the cell that pays for the grant.
    """

    link: str  # the key of the line the packet waits in, at the interface that sends it
    node_id: str  # the node the blocks are given to
    direction: str  # "downlink" or "uplink"
    prb_count: int
    start_prb: int
    transmitter: str = ""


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
    """The run state of one interface that schedules slots of blocks."""

    #: Links in round-robin order: the front of the line first.
    rotation: list[str] = field(default_factory=list)
    history: dict[str, LinkHistory] = field(default_factory=dict)
    #: Grants of the current slot that have not been transmitted yet.
    grants: list[PrbGrant] = field(default_factory=list)
    slot_index: int = -1
    #: Blocks allocated in the slot planned last, over every cell.
    used_prbs: int = 0
    #: Blocks allocated over the run so far, and slots in which a plan was made.
    allocated_prb_slots: int = 0
    planned_slots: int = 0
    #: Under the timing of Release 17, the packets the slot planned last may carry, by link
    #: (``wsim.engine_ref.ntn_timing``); empty otherwise, and after a resume until the next slot.
    eligible: dict[str, list[QueuedPacket]] = field(default_factory=dict)
    #: The terminals that have asked for uplink blocks and may still have something to send, in
    #: the order they asked, by uplink key. An ask whose terminal has nothing left is forgotten
    #: when the next slot is planned.
    uplink_waiting: dict[str, None] = field(default_factory=dict)
    #: The terminal sending an uplink grant of the current slot, while it is on the air.
    inflight: InterfaceRuntime | None = None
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
    """Give an interface mounting ``mac.prb_ofdma.v1`` or ``mac.ul_grant.v1`` its per-link queue,
    at build time, and a station that grants the uplink its scheduler state as well."""
    interface.queue = LinkQueues()
    if schedules_slots(interface):
        interface.prb = PrbState()


def schedules_slots(interface: InterfaceRuntime) -> bool:
    """True of an interface that plans slots of blocks: one mounting ``mac.prb_ofdma.v1``, or a
    ``Base Station`` mounting ``mac.ul_grant.v1``."""
    if isinstance(interface.mac, PrbOfdmaParams):
        return True
    return isinstance(interface.mac, UlGrantParams) and interface.node.role in BASE_STATION_ROLES


def waits_for_grant(interface: InterfaceRuntime) -> bool:
    """True of a terminal that transmits on the uplink only with a grant of its station."""
    return isinstance(interface.mac, UlGrantParams) and interface.prb is None


def link_key(link: LogicalLink) -> str:
    """The link a queued packet is bound for, as the scheduler names it."""
    return f"iface:{link.dst_node_id}:{link.dst_interface_id}"


def uplink_waiting(world: SimulationWorld, terminal: InterfaceRuntime, link: LogicalLink) -> None:
    """A terminal that mounts ``mac.ul_grant.v1`` has queued a packet for ``link``: ask the station
    at its far end for blocks, which arms its next slot if it has none armed."""
    station = world.interface(link.target)
    state = station.prb
    if state is None or not isinstance(station.mac, UlGrantParams):
        raise EngineExecutionError(
            f"engine defect: Radio Interface '{terminal.target_id}' waits for an uplink grant on"
            f" Logical Link '{link.link_id}', whose far end '{station.target_id}' grants none:"
            " the Scenario Compiler refuses such a link",
            details={"terminal": terminal.target_id, "station": station.target_id},
        )
    from wsim.engine_ref import traffic

    state.uplink_waiting.setdefault(uplink_key(terminal), None)
    traffic.schedule_next(world, station)


def has_work(interface: InterfaceRuntime) -> bool:
    """Whether an interface that schedules slots has anything to plan a slot for: packets of its
    own, or terminals that have asked for uplink blocks. False while a terminal is sending an
    uplink grant of the current slot: the station arms nothing until that grant is over."""
    state = interface.prb
    if state is None or state.inflight is not None:
        return False
    return bool(interface.queue) or bool(state.uplink_waiting)


def schedule_next(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """Arm the interface's next transmit opportunity: the rest of this slot's grants, or the next
    slot. Called only when the interface is idle, has packets waiting and arms nothing yet."""
    from wsim.engine_ref.world import PRIORITY_START

    state = interface.prb
    if state is None or state.inflight is not None:
        return  # a terminal transmits only with a grant; a station waits for the grant on the air
    if state.grants:
        world.schedule(world.now, PRIORITY_START, GRANT_EVENT, interface)
    else:
        params = interface.mac
        assert isinstance(params, (PrbOfdmaParams, UlGrantParams))
        # The two parts of the satellite line, joined. A station's slots open at its offset; an
        # interface that declares the timing of Release 17 keeps the slots of its own frame, which
        # its timing advance shifts (ADR-0015). The slot planned last is not planned again when
        # the instant at hand is the one it opens at, with its grants over.
        if interface.timing is None:
            offset = getattr(params, "slot_offset_s", 0.0)
            when = next_slot_start(world.now, params.slot_duration_s, offset)
            planned_again = abs(when - (offset + state.slot_index * params.slot_duration_s)) < 1e-9
        else:
            when = ntn_timing.next_slot_start(world, interface, world.now)
            planned_again = (
                state.slot_index >= 0
                and ntn_timing.slot_index_at(world, interface, when) <= state.slot_index
            )
        if planned_again:
            # The slot planned last opens at this very instant and its grants are over: it is not
            # planned again, and the station waits for the next one. So it is too when the slot
            # granted nothing although something waits — a link whose node on the ground stands in
            # no beam of the satellite, which is looked at again when the next slot opens.
            when = (
                next_slot_start(when + params.slot_duration_s, params.slot_duration_s, offset)
                if interface.timing is None
                else ntn_timing.next_slot_start(
                    world, interface, when + params.slot_duration_s / 2.0
                )
            )
        world.schedule(when, PRIORITY_START, SLOT_EVENT, interface)
    interface.opportunity_pending = True


def next_slot_start(now_s: float, slot_s: float, offset_s: float = 0.0) -> float:
    """Start of the slot at or after ``now_s``, on the nanosecond grid.

    The grid opens at ``offset_s`` and then once every slot. A ``now_s`` exactly on a slot boundary
    belongs to the slot that starts there.
    """
    from wsim.engine_ref import traffic

    index = math.floor((now_s - offset_s) / slot_s + 1e-9)
    start = traffic.grid_instant(offset_s + index * slot_s)
    if start < now_s - 1e-12:
        start = traffic.grid_instant(offset_s + (index + 1) * slot_s)
    return start


def on_prb_slot(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """A scheduling slot opened. The interface plans its grants when it is free to send."""
    interface.opportunity_pending = False
    params = interface.mac
    state = interface.prb
    from wsim.engine_ref import traffic
    from wsim.engine_ref.world import PRIORITY_START

    assert isinstance(params, (PrbOfdmaParams, UlGrantParams))
    # The slot counts in the measures of the timing before anything gives it up (ADR-0015): a
    # transport block on the air or ready is time with a block, whether a packet longer than a
    # slot keeps the interface busy or a signal arriving at it makes the interface give the slot
    # up. It is waiting only where no HARQ process could carry a ready block. An interface that
    # declares no timing counts nothing here.
    ntn_timing.tick(interface, params.slot_duration_s)
    if interface.busy or (state is not None and state.inflight is not None):
        # A packet longer than a slot, or an uplink grant, is still on the air: nothing is
        # scheduled until it ends.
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
    # The two parts of the satellite line, joined: a slot that granted nothing while something
    # still waits — a link that no beam carries, or one whose packets the timing of Release 17
    # lets no HARQ process carry yet — arms the next slot, and not this one again, which
    # ``schedule_next`` tells by the slot planned last; a slot that opens on nothing waits for a
    # packet.
    traffic.schedule_next(world, interface)


def on_prb_grant(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """Send the next grant of the slot: the first queued packet of the link it was given to, sent
    by the station for a downlink grant and by the terminal for an uplink grant."""
    from wsim.engine_ref import mac, traffic

    state = interface.prb
    assert state is not None
    # While this opportunity runs nothing arms another: a requeue must not cut into the slot.
    interface.opportunity_pending = True
    params = interface.mac
    concurrent_ofdma = (
        isinstance(params, PrbOfdmaParams) and params.ofdma_mode == "subband_concurrent"
    )
    try:
        # The two parts of the satellite line, joined: a grant is sent by the station for a
        # downlink grant and by the terminal for an uplink grant, and where the sender declares
        # the timing of Release 17 only a packet a HARQ process can carry now is taken, the rest
        # of a slot a signal interrupts being given up.
        if concurrent_ofdma and state.grants and not interface.busy and state.inflight is None:
            assert isinstance(params, PrbOfdmaParams)
            prb_bw_hz = interface.bandwidth_hz / params.total_prbs
            low_edge_hz = interface.center_freq_hz - 0.5 * interface.bandwidth_hz
            used_prb_ranges: list[tuple[int, int]] = []
            launched = False
            while state.grants:
                if ntn_timing.blocks_transmit(world, interface):
                    state.grants.clear()
                    break
                nxt = state.grants[0]
                if nxt.direction != "downlink":
                    break
                rng_start, rng_end = nxt.start_prb, nxt.start_prb + nxt.prb_count
                if any(not (rng_end <= a or rng_start >= b) for a, b in used_prb_ranges):
                    break
                grant = state.grants.pop(0)
                lines = _lines(interface)
                packet = (
                    lines.take(grant.link)
                    if interface.timing is None
                    else _take_sendable(interface, lines, grant.link)
                )
                if packet is None:
                    continue
                reason = mac.pre_tx_failure(world, interface, packet)
                if reason is None:
                    sub_bw = grant.prb_count * prb_bw_hz
                    sub_center = low_edge_hz + (grant.start_prb + 0.5 * grant.prb_count) * prb_bw_hz
                    if mac.start_data_tx(
                        world,
                        interface,
                        packet,
                        subband_center_hz=sub_center,
                        subband_bandwidth_hz=sub_bw,
                        concurrent=True,
                    ):
                        used_prb_ranges.append((rng_start, rng_end))
                        launched = True
                    continue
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
        else:
            launched = False
        while not launched and state.grants and not interface.busy and state.inflight is None:
            if ntn_timing.blocks_transmit(world, interface):
                # A signal began arriving at the interface: the rest of the slot is given up. The
                # grants still held are dropped here, and not left to be asked for again at this
                # same instant for as long as the signal lasts; their packets stay in the queue
                # and are planned again in the next slot.
                state.grants.clear()
                break
            grant = state.grants.pop(0)
            transmitter = (
                interface if grant.direction == "downlink" else world.by_target[grant.transmitter]
            )
            if transmitter.busy:
                continue  # on the air for another station: the terminal is granted again later
            lines = _lines(transmitter)
            packet = (
                lines.take(grant.link)
                if transmitter.timing is None
                else _take_sendable(transmitter, lines, grant.link)
            )
            if packet is None:
                continue  # nothing is left for this link: the grant is given up
            if transmitter is not interface and grant.link not in _lines(transmitter).waiting:
                state.uplink_waiting.pop(uplink_key(transmitter), None)  # it asked for no more
            reason = mac.pre_tx_failure(world, transmitter, packet)
            if reason is None:
                if mac.start_data_tx(world, transmitter, packet):
                    if transmitter is not interface:
                        state.inflight = transmitter  # the station waits for this grant to be over
                    break
                # Its path was down: the attempt is recorded and queued again already, and nothing
                # is on the air for the station to wait for.
                continue
            link = packet.link
            assert link is not None
            traffic.record(
                world,
                packet,
                (transmitter.node.node_id, transmitter.interface_id),
                link.target,
                reason,
                None,
            )
            traffic.requeue_for_retry(world, transmitter, packet)
    finally:
        interface.opportunity_pending = False
    traffic.schedule_next(world, interface)


def uplink_ended(
    world: SimulationWorld, station: InterfaceRuntime, transmitter: InterfaceRuntime
) -> None:
    """The uplink grant ``station`` gave ``transmitter`` is over, delivered or not: the station
    goes on with the rest of its slot, or arms its next slot."""
    from wsim.engine_ref import traffic

    state = station.prb
    if state is None or state.inflight is not transmitter:
        return
    state.inflight = None
    traffic.schedule_next(world, station)


def plan_slot(world: SimulationWorld, interface: InterfaceRuntime) -> None:
    """Divide this slot's blocks among the queued links and the terminals that asked for uplink
    blocks, trace every grant, and keep the grants to be transmitted."""
    params = interface.mac
    state = interface.prb
    assert isinstance(params, (PrbOfdmaParams, UlGrantParams)) and state is not None
    # The two parts of the satellite line, joined. A scheduler's slot is counted from its offset;
    # an interface that declares the timing of Release 17 keeps the slots of its own frame, and
    # only the packets whose slot has come and that a HARQ process can carry may be granted in it
    # (ADR-0015). What waits for the scheduler is read once for both: its own lines — counted as
    # the timing lets them be sent — and the uplinks of the terminals that asked for blocks.
    if interface.timing is None:
        slot_index = int(
            round((world.now - getattr(params, "slot_offset_s", 0.0)) / params.slot_duration_s)
        )
        eligible = None
    else:
        slot_index = ntn_timing.slot_index_at(world, interface, world.now)
        eligible = _eligible_packets(interface, slot_index)
    waiting = _waiting_links(world, interface, eligible)

    # The slot planned last is over: fold what it granted into the throughput averages.
    for history in state.history.values():
        served_bps = history.granted_bits / params.slot_duration_s
        history.average_bps += (served_bps - history.average_bps) / PF_WINDOW_SLOTS
        history.granted_bits = 0

    # Each cell — the interface's one, or each beam of a satellite — has its own budget of blocks.
    total = params.total_prbs
    used_in_cell: dict[int, int] = {}
    used = 0  # over every cell: what the utilisation of the interface counts
    grants: list[PrbGrant] = []
    granted: dict[str, int] = {}  # packets granted so far, per link, in this slot
    # A station that grants the uplink in turn moves a link to the back of the line after each pass
    # over the waiting links, and not only once the slot is over. Where a slot has room for more
    # packets than one pass grants, the room left goes to the links in turn from one slot to the
    # next; turned once a slot, the line gives it to the first in it in every slot. An interface
    # that schedules its own queue keeps the line it has always kept.
    turning = isinstance(params, UlGrantParams) and params.scheduler == "rr"
    line = _round_robin_order(state.rotation, waiting)
    fixed_order = None if turning else _scheduling_order(world, interface, waiting, eligible)
    progress = True
    while progress:
        progress = False
        served: list[str] = []
        served_set: set[str] = set()
        # The line a station that grants the uplink in turn keeps is turned as it plans; any
        # other scheduler is ordered by its own order (hoisted once per slot since PF averages
        # update once at slot open).
        for destination in line if turning else fixed_order or ():
            count = granted.get(destination, 0)
            if count >= waiting[destination]:
                continue
            # The packets of a link are granted in the order they queued, so the next one is the
            # ``count``-th of its line; the first is asked for directly. Under the timing of
            # Release 17 the line counts only the packets the slot may carry.
            packet, transmitter = _waiting_packet(world, interface, destination, count, eligible)
            assert packet.link is not None
            cell = cell_of(world, interface, packet.link)
            if cell is None:
                # No beam of the satellite holds the node on the ground: nothing carries the link,
                # and its packets wait for a beam whatever the order would grant them.
                continue
            demand = demand_prbs(world, transmitter, packet, params)
            if used_in_cell.get(cell, 0) + demand > total:
                continue  # too few blocks are left in the cell for a whole packet: the link waits
            node_id, direction = _granted_node(interface, transmitter, packet.link)
            grants.append(
                PrbGrant(
                    link_key(packet.link),
                    node_id,
                    direction,
                    demand,
                    used_in_cell.get(cell, 0),
                    transmitter.target_id,
                )
            )
            used_in_cell[cell] = used_in_cell.get(cell, 0) + demand
            used += demand
            granted[destination] = count + 1
            served.append(destination)
            served_set.add(destination)
            history = state.history.setdefault(destination, LinkHistory())
            history.granted_bits += packet.size_bytes * 8
            progress = True
        if turning and served:
            line = [item for item in line if item not in served_set] + served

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

    if turning:
        # The line as the passes left it: the links granted last are at its back.
        state.rotation = line
    else:
        # In the round-robin line a link that was granted goes to the back, in the order it was
        # served.
        served_final = list(granted)
        served_final_set = set(served_final)
        state.rotation = [
            item
            for item in _round_robin_order(state.rotation, waiting)
            if item not in served_final_set
        ]
        state.rotation += served_final
    state.grants = grants
    state.slot_index = slot_index
    state.used_prbs = used
    state.allocated_prb_slots += used
    state.planned_slots += 1


def _waiting_links(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    eligible: dict[str, list[QueuedPacket]] | None = None,
) -> dict[str, int]:
    """The links with packets waiting for this scheduler, and how many each: the lines of its own
    queue, and the uplinks of the terminals that asked for blocks. An ask whose terminal has
    nothing left to send is forgotten here.

    Where the scheduler declares the timing of Release 17, ``eligible`` is what its own lines may
    carry in the slot (:func:`_eligible_packets`), and a line is counted by that and not by its
    length: a terminal waiting for a grant declares no timing, so its uplink is counted whole."""
    state = interface.prb
    assert state is not None
    if eligible is None:
        waiting = dict(_lines(interface).waiting)
    else:
        waiting = {link: len(packets) for link, packets in eligible.items()}
    for key in list(state.uplink_waiting):
        terminal = world.by_target[key.removeprefix(UPLINK_PREFIX)]
        count = _lines(terminal).waiting.get(interface.target_id, 0)
        if count:
            waiting[key] = count
        else:
            del state.uplink_waiting[key]
    return waiting


def _waiting_packet(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    destination: str,
    position: int,
    eligible: dict[str, list[QueuedPacket]] | None = None,
) -> tuple[QueuedPacket, InterfaceRuntime]:
    """The ``position``-th packet waiting for ``destination`` that the slot may grant, and the
    interface that sends it."""
    if destination.startswith(UPLINK_PREFIX):
        terminal = world.by_target[destination.removeprefix(UPLINK_PREFIX)]
        return _lines(terminal).packet(interface.target_id, position), terminal
    return _packet_at(_lines(interface), eligible, destination, position), interface


def note_verdict(
    world: SimulationWorld,
    interface: InterfaceRuntime,
    destination: InterfaceRuntime,
    verdict: ChainVerdict,
) -> None:
    """Remember the SINR a packet of this interface was last adjudicated with at ``destination``.

    The scheduler that sent the packet keeps it under the packet's link. A terminal that sent the
    packet on an uplink grant has no scheduler of its own: the station that granted it keeps the
    SINR under the terminal's uplink."""
    sinr_db = verdict.effective_sinr_db
    if sinr_db is None or not math.isfinite(sinr_db):
        return
    state = interface.prb
    if state is not None:
        history = state.history.setdefault(destination.target_id, LinkHistory())
    elif waits_for_grant(interface) and destination.prb is not None:
        history = destination.prb.history.setdefault(uplink_key(interface), LinkHistory())
    else:
        return
    history.sinr_db = sinr_db
    history.sinr_at_s = world.now


def set_scheduler(interface: InterfaceRuntime, scheduler: str) -> None:
    """Switch the order the interface schedules with; it applies to the next slot planned. The
    order must be one of the MAC's own."""
    params = interface.mac
    orders = orders_of(params)
    if orders is None or scheduler not in orders:
        raise CapabilityMismatchError(
            f"Control Knob 'mac.prb_scheduler' names the order {scheduler!r} on Radio Interface"
            f" '{interface.target_id}', which schedules by {', '.join(orders or ())}",
            details={"target_id": interface.target_id, "scheduler": scheduler},
        )
    if isinstance(params, UlGrantParams):
        interface.mac = UlGrantParams(
            slot_duration_s=params.slot_duration_s,
            total_prbs=params.total_prbs,
            scheduler=scheduler,
            max_tx_attempts=params.max_tx_attempts,
            slot_offset_s=params.slot_offset_s,
        )
        return
    assert isinstance(params, PrbOfdmaParams)
    interface.mac = PrbOfdmaParams(
        slot_duration_s=params.slot_duration_s,
        total_prbs=params.total_prbs,
        scheduler=scheduler,
        priority_node_ids=params.priority_node_ids,
        max_tx_attempts=params.max_tx_attempts,
        timing=params.timing,
    )


def demand_prbs(
    world: SimulationWorld,
    transmitter: InterfaceRuntime,
    packet: QueuedPacket,
    params: SlotParams | None = None,
) -> int:
    """Blocks a packet needs to be sent inside one slot: its airtime as a share of the slot.

    The airtime is the one the packet has from ``transmitter``; the slot is the scheduler's
    ``params``, which for an uplink grant is the station's and not the terminal's."""
    slot = params if params is not None else transmitter.mac
    assert isinstance(slot, (PrbOfdmaParams, UlGrantParams))
    mcs = transmitter.mcs_override if transmitter.mcs_override is not None else packet.mcs
    share = world.phy.airtime_s(packet.size_bytes, mcs) / slot.slot_duration_s
    return max(1, min(slot.total_prbs, math.ceil(share * slot.total_prbs - 1e-9)))


def _granted_node(
    interface: InterfaceRuntime, transmitter: InterfaceRuntime, link: LogicalLink
) -> tuple[str, str]:
    """The node a grant is given to, and the direction it is sent in.

    A packet of the scheduler's own queue is sent by a ``Base Station`` downlink, to the packet's
    destination, and so does a ``Satellite Node``, whose beams carry its downlink to the nodes on
    the ground in them; by anything else uplink, and the blocks are its own. A packet a terminal
    sends on an uplink grant is uplink, and the blocks are the terminal's.
    """
    if transmitter is not interface:
        return transmitter.node.node_id, "uplink"
    if interface.node.role in BASE_STATION_ROLES or interface.node.role is NodeRole.SATELLITE:
        return link.dst_node_id, "downlink"
    return interface.node.node_id, "uplink"


def cell_of(world: SimulationWorld, interface: InterfaceRuntime, link: LogicalLink) -> int | None:
    """The cell a link's blocks come from, or ``None`` when the link is given no blocks.

    A link the beams do not carry (:data:`LINKS_OUTSIDE_THE_BEAMS`) takes the interface's first
    cell, and so does a link that does not join a satellite to a node on the ground. One that does
    takes the ``Beam`` of the satellite that holds the node on the ground, at whichever end the
    link is scheduled and whoever schedules it: the satellite's interface sends downlink from the
    budget of that beam, and the interface of the node on the ground — which has the one cell of
    any interface on the ground — is granted blocks for its uplink only while a beam holds the
    node. The link is read by its own two ends, so a grant is paid from the same budget whether
    the scheduler sends the packet itself or grants its sending to a terminal. A node standing in
    none of the satellite's beams is given no block in either direction, and its packets wait for
    one.

    A terminal whose Radio Interface transmits in slots of its own (``mac.tdma.v1``,
    ``mac.csma.v1``) is not asked: it sends as its slots say, and its packets are judged by the
    Unified Per-Packet Adjudication Chain at the satellite.
    """
    state = interface.prb
    if state is None:
        return 0
    if link.link_role in LINKS_OUTSIDE_THE_BEAMS:
        return 0  # no beam says where the far end of this link stands
    sender, receiver = world.nodes[link.src_node_id], world.nodes[link.dst_node_id]
    if sender.role is NodeRole.SATELLITE and receiver.role is not NodeRole.SATELLITE:
        satellite_id, ground_node_id = sender.node_id, receiver.node_id
    elif receiver.role is NodeRole.SATELLITE and sender.role is not NodeRole.SATELLITE:
        satellite_id, ground_node_id = receiver.node_id, sender.node_id
    else:
        return 0  # the link does not join a satellite to a node on the ground
    beam = world.satellites.beam_of(satellite_id, ground_node_id, world.now)
    return None if beam is None else beam.index


def utilization(interfaces: list[InterfaceRuntime]) -> tuple[int, int, float]:
    """``(blocks used, blocks there are, share used)`` of the slot each scheduling interface
    planned last, summed over the interfaces of a view that schedule slots. A satellite's blocks
    are those of all its beams; any other interface has the one budget of its cell."""
    used = 0
    total = 0
    for item in interfaces:
        state, params = item.prb, item.mac
        if state is None or not isinstance(params, (PrbOfdmaParams, UlGrantParams)):
            continue
        used += state.used_prbs
        total += params.total_prbs * state.cells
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
    """The per-link queue of an interface that schedules slots or waits for grants."""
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
    assert isinstance(params, (PrbOfdmaParams, UlGrantParams)) and state is not None
    order = _round_robin_order(state.rotation, waiting)
    if isinstance(params, PrbOfdmaParams) and params.scheduler == "priority":
        preferred = set(params.priority_node_ids)
        first: list[str] = []
        rest: list[str] = []
        for destination in order:
            # The two parts of the satellite line, joined: the first packet of the link is the one
            # the slot may carry, and it is sent by the scheduler or by a terminal it granted.
            packet, transmitter = _waiting_packet(world, interface, destination, 0, eligible)
            assert packet.link is not None
            node_id, _ = _granted_node(interface, transmitter, packet.link)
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
    assert isinstance(params, (PrbOfdmaParams, UlGrantParams)) and state is not None

    def metric(destination: str) -> float:
        history = state.history.setdefault(destination, LinkHistory())
        # The two parts of the satellite line, joined, as in the order by priority above.
        packet, transmitter = _waiting_packet(world, interface, destination, 0, eligible)
        blocks_hz = transmitter.bandwidth_hz / params.total_prbs
        sinr_db = UNKNOWN_SINR_DB if history.sinr_db is None else history.sinr_db
        efficiency = 0.0 if sinr_db == float("-inf") else math.log2(1.0 + 10.0 ** (sinr_db / 10.0))
        promised_bps = demand_prbs(world, transmitter, packet, params) * blocks_hz * efficiency
        return promised_bps / max(history.average_bps, PF_AVG_FLOOR_BPS)

    return metric
