"""``mac.ul_grant.v1``: an uplink the station grants, slot by slot (seams S1 and S2).

A station that mounts ``mac.ul_grant.v1`` divides each slot's ``Physical Resource Blocks`` among
the terminals attached to it that have something to send, and a terminal that mounts it puts
nothing on the uplink without a grant. The numbers of the scene here can be counted by hand: a
64-byte packet at MCS 0 is on the air for 0.704 ms, so in a slot of 1 ms and 50 blocks it takes
36 of them, and one such packet fits in a slot.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    interface_target,
    knob_commit,
    node_target,
)

from wsim.compiler import compile_scenario
from wsim.contracts import (
    ControlScope,
    FailureReasonCode,
    NodeRole,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest

from .support import SHORT_PACKET_BYTES, access_profile, drive, events_of, prepared

MAC = "mac.ul_grant.v1"
#: A slot of 1 ms and 50 blocks, and a 64-byte packet at MCS 0 taking 36 of them.
SLOT_S = 0.001
TOTAL_PRBS = 50
BLOCKS_PER_PACKET = 36
PACKET_MCS = 0
#: One packet in every slot: the most a station can grant a terminal with packets of this size.
ONE_PER_SLOT_PPS = 1000.0
NEAR = (30.0, 0.0, 1.5)
FAR = (0.0, 150.0, 1.5)


def granted_cell(
    *,
    scheduler: str = "rr",
    rates: dict[str, float] | None = None,
    duration_s: float = 0.3,
    positions: dict[str, tuple[float, float, float]] | None = None,
    stop_s: float | None = None,
    poisson: bool = False,
    packet_bytes: int = SHORT_PACKET_BYTES,
    mcs: int = PACKET_MCS,
    outage: tuple[float, float] | None = None,
    **mac: Any,
) -> Any:
    """A base station that grants its uplink with ``mac.ul_grant.v1`` over two terminals, each
    sending to the station at the rate its name maps to in ``rates`` (none without an entry). With
    ``outage``, the station is out of service between those two instants."""
    builder = ScenarioBuilder("granted-cell", duration_s=duration_s)
    params = {"scheduler": scheduler, "total_prbs": TOTAL_PRBS, "slot_duration_s": SLOT_S, **mac}
    builder.with_profiles(
        access_profile("station", NodeRole.GATEWAY, stack=MAC, stack_params=params),
        access_profile("terminal", stack=MAC, stack_params={}),
    )
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    for terminal, position in (positions or {"ue-a": NEAR, "ue-b": FAR}).items():
        builder.with_node(terminal, "terminal", position=position)
        builder.with_link(terminal, "rf0", "bs", "rf0", link_id=f"{terminal}-up")
        rate_pps = (rates or {}).get(terminal)
        if rate_pps is not None:
            builder.with_flow(
                f"{terminal}-up",
                terminal,
                "bs",
                rate_pps=rate_pps,
                stop_s=duration_s if stop_s is None else stop_s,
                packet_size_bytes=packet_bytes,
                mcs=mcs,
                traffic="traffic.poisson.v1" if poisson else "traffic.cbr.v1",
            )
    if outage is not None:
        builder.with_fault(
            "bs-outage",
            ControlScope(node_ids=("bs",)),
            "fault.node_outage.v1",
            start_s=outage[0],
            end_s=outage[1],
        )
    return builder.build()


def allocations(adapter: ReferenceDiscreteEventAdapter) -> list[dict[str, Any]]:
    """The ``prb_allocation`` events as the engine traced them."""
    return [event.payload for event in events_of(adapter.collect_trace_events(), "prb_allocation")]


def blocks_per_node(events: list[dict[str, Any]]) -> dict[str, int]:
    totals: dict[str, int] = defaultdict(int)
    for event in events:
        totals[event["node_id"]] += event["prb_count"]
    return dict(totals)


def packets_sent_by(adapter: ReferenceDiscreteEventAdapter) -> dict[str, int]:
    """How many packets each terminal put on the air, by terminal."""
    counts: dict[str, int] = defaultdict(int)
    for record in adapter.collect_results().packet_records:
        counts[record.src_node_id] += 1
    return dict(counts)


def run_cell(**options: Any) -> ReferenceDiscreteEventAdapter:
    adapter = prepared(granted_cell(**options))
    drive(adapter, options.get("duration_s", 0.3))
    return adapter


# -- who is granted, and when --------------------------------------------------------------


def test_a_station_grants_its_blocks_to_the_terminals_that_have_something_to_send() -> None:
    """One terminal sends a packet in every slot for 0.1 s and then nothing; the other sends
    nothing at all. The first is granted 36 blocks in each of the 100 slots its packets arrive
    in, and nothing is granted once it has nothing left."""
    adapter = run_cell(rates={"ue-a": ONE_PER_SLOT_PPS}, stop_s=0.1, duration_s=0.2)

    events = allocations(adapter)
    assert [event["slot_index"] for event in events] == list(range(100))
    assert {event["node_id"] for event in events} == {"ue-a"}
    assert {event["link_direction"] for event in events} == {"uplink"}
    assert {event["prb_count"] for event in events} == {BLOCKS_PER_PACKET}
    assert {event["start_prb"] for event in events} == {0}
    assert [entry.model_dump() for entry in adapter.prb_allocations()] == [
        {
            key: event[key]
            for key in ("slot_index", "node_id", "link_direction", "start_prb", "prb_count")
        }
        for event in events
    ]
    records = adapter.collect_results().packet_records
    assert len(records) == 100 and all(record.delivered_hop for record in records)


def test_a_terminal_puts_nothing_on_the_uplink_without_a_grant() -> None:
    """A terminal offered three packets in every slot puts one on the air for each grant the
    station gives it, and no more: the other two wait for the slots that follow."""
    adapter = run_cell(rates={"ue-a": 3 * ONE_PER_SLOT_PPS}, duration_s=0.1)

    events = allocations(adapter)
    records = [
        record
        for record in adapter.collect_results().packet_records
        if record.src_node_id == "ue-a"
    ]
    # A slot holds one packet, so at most one grant is made in each slot, in every slot of the
    # run; the grant of the slot that opens at the run's last instant is still on the air there.
    assert [event["slot_index"] for event in events] == list(range(len(events)))
    assert len(events) - len(records) in (0, 1)
    assert len(records) == 100
    # Each transmission is the grant of the slot it ends in: 0.704 ms into a slot of 1 ms.
    for record in records:
        slot = int(record.sim_time_s / SLOT_S)
        granted = [event for event in events if event["slot_index"] == slot]
        assert len(granted) == 1 and granted[0]["node_id"] == "ue-a", record
    # 300 packets were generated. Each one left the terminal only when a grant took it, so the
    # ones still waiting are the generated less the granted, to within the grant on the air.
    waiting = adapter.snapshot_views([node_target("ue-a")])["node:ue-a"].queue_depth
    assert waiting == 300 - len(events)
    assert waiting == 199
    assert all(record.delivered_hop for record in records)


def test_a_station_shows_its_slot_s_blocks_and_a_terminal_shows_none() -> None:
    """The station's view carries the blocks of the slot it planned last, as a station that
    schedules its own queue does; the terminal has no blocks of its own."""
    adapter = run_cell(rates={"ue-a": ONE_PER_SLOT_PPS})

    station = adapter.snapshot_views(["iface:bs:rf0"])["iface:bs:rf0"]
    terminal = adapter.snapshot_views(["iface:ue-a:rf0"])["iface:ue-a:rf0"]

    assert station.extra["prb_total"] == TOTAL_PRBS
    assert station.extra["prb_used"] == BLOCKS_PER_PACKET
    assert station.extra["prb_utilization"] == station.node_metrics["prb_utilization"]
    assert station.extra["prb_utilization"] == pytest.approx(BLOCKS_PER_PACKET / TOTAL_PRBS)
    assert terminal.extra["prb_total"] == 0 and terminal.extra["prb_used"] == 0
    assert "prb_utilization" not in terminal.node_metrics


# -- the order the station grants in --------------------------------------------------------


def test_the_round_robin_order_gives_each_terminal_its_turn_whatever_it_has_waiting() -> None:
    """A slot holds one packet. Over the 200 slots of the run a terminal asking for a packet in
    every four slots is granted each of its 50, and the terminal asking for four in every slot is
    granted the 150 slots that are left: the two take turns, and the one with less to send is
    given all of it."""
    adapter = run_cell(scheduler="rr", rates={"ue-a": 4000.0, "ue-b": 250.0}, duration_s=0.2)

    sent = packets_sent_by(adapter)
    assert sent == {"ue-a": 150, "ue-b": 50}
    # Each packet of the terminal that sends little — they arrive in slots 0, 4, 8, ... — is
    # granted within two slots of arrival: it is never made to wait longer than a turn.
    for record in adapter.collect_results().packet_records:
        if record.src_node_id == "ue-b":
            arrived = (int(record.lineage.flow_packet_id.rpartition("#")[2]) - 1) * 4 * SLOT_S
            granted_in = int(record.sim_time_s / SLOT_S)
            assert granted_in - int(arrived / SLOT_S) <= 2, record


def test_the_round_robin_order_offers_a_slot_s_spare_room_to_the_terminals_in_turn() -> None:
    """A slot of 4 ms holds five packets: a 64-byte packet at MCS 0 takes 9 of its 50 blocks. From
    the second slot on both terminals are backlogged, so each pass over them grants two and the
    slot has room for a fifth. That one goes to the first terminal in the line in one slot and to
    the other in the next. Slot 0 grants the one packet queued when it is planned; each of the
    nine slots after it grants five, so over the run the terminals are granted 24 and 22 packets.
    A line turned only once a slot gives the first in it the fifth packet of every slot: 28 and
    18. The run ends between two slots, and the grants of slot 9 are all on the air before it
    does."""
    adapter = run_cell(
        scheduler="rr",
        rates={"ue-a": 2000.0, "ue-b": 2000.0},
        duration_s=0.0396,
        slot_duration_s=0.004,
    )

    events = allocations(adapter)
    assert {event["prb_count"] for event in events} == {9}
    assert {event["slot_index"] for event in events} == set(range(10))
    per_slot = [
        blocks_per_node([event for event in events if event["slot_index"] == slot])
        for slot in range(10)
    ]
    assert per_slot[0] == {"ue-a": 9}
    assert per_slot[1] == {"ue-a": 27, "ue-b": 18}
    assert per_slot[2] == {"ue-a": 18, "ue-b": 27}
    assert all(sum(slot.values()) == 45 for slot in per_slot[1:])
    assert blocks_per_node(events) == {"ue-a": 216, "ue-b": 198}


def test_the_proportionally_fair_order_grants_more_to_the_terminal_with_the_better_channel() -> (
    None
):
    """A slot holds one packet, so the order decides which terminal is granted in each slot. By
    proportional fairness the terminal the station hears better is granted more slots, until the
    average throughput of the other catches up with its own; the equal round robin grants the two
    the same number of slots."""
    options: dict[str, Any] = {"rates": {"ue-a": 4000.0, "ue-b": 4000.0}}

    fair_blocks = blocks_per_node(allocations(run_cell(scheduler="pf", **options)))
    equal_blocks = blocks_per_node(allocations(run_cell(scheduler="rr", **options)))
    assert fair_blocks["ue-a"] > 1.2 * fair_blocks["ue-b"]
    assert equal_blocks["ue-a"] == pytest.approx(equal_blocks["ue-b"], rel=0.05)


def test_the_station_switches_its_order_at_the_next_frame_boundary() -> None:
    """``mac.prb_scheduler``: the station grants round-robin until the frame boundary after the
    commit, and by proportional fairness from it on."""
    adapter = prepared(
        granted_cell(
            scheduler="rr",
            rates={"ue-a": 4000.0, "ue-b": 4000.0},
            duration_s=0.5,
        )
    )
    drive(adapter, 0.2)
    adapter.apply_knob_commit(
        knob_commit(interface_target("bs"), "mac.prb_scheduler", "pf", apply_at_s=0.204)
    )
    drive(adapter, 0.5)

    events = allocations(adapter)
    applied = events_of(adapter.collect_trace_events(), "knob_commit_applied")
    assert [event.sim_time_s for event in applied] == [pytest.approx(0.21)]
    before = blocks_per_node([event for event in events if event["slot_index"] < 210])
    after = blocks_per_node([event for event in events if event["slot_index"] >= 220])
    assert before["ue-a"] == pytest.approx(before["ue-b"], rel=0.05)
    assert after["ue-a"] > 1.2 * after["ue-b"]


def test_an_order_the_station_does_not_have_is_refused() -> None:
    """The station grants by an equal round robin or by proportional fairness; the priority
    order of a station that schedules its own queue is not one of its orders."""
    adapter = prepared(granted_cell(scheduler="rr", rates={"ue-a": ONE_PER_SLOT_PPS}))

    with pytest.raises(SemanticValidationError, match="does not schedule by"):
        adapter.apply_knob_commit(
            knob_commit(interface_target("bs"), "mac.prb_scheduler", "priority", apply_at_s=0.0)
        )
    with pytest.raises(SchemaValidationError):
        compile_scenario(
            granted_cell(scheduler="priority", rates={"ue-a": ONE_PER_SLOT_PPS}),
            reference_capability_manifest(),
        )


# -- the same run twice, and a run cut in two ------------------------------------------------


def test_two_runs_with_one_seed_give_the_same_results() -> None:
    """Two terminals sending Poisson traffic are granted the same blocks, packet for packet, in
    two runs of one seed."""
    options: dict[str, Any] = {
        "rates": {"ue-a": 600.0, "ue-b": 400.0},
        "poisson": True,
        "duration_s": 0.5,
    }
    first = run_cell(**options)
    second = run_cell(**options)

    assert first.collect_results() == second.collect_results()
    assert first.collect_trace_events() == second.collect_trace_events()
    assert first.prb_allocations() == second.prb_allocations()


def test_a_run_resumed_from_a_checkpoint_grants_what_the_uninterrupted_run_grants(
    tmp_path: Path,
) -> None:
    """The run is cut at 0.2503 s, while the grant of slot 250 is on the air, and at 0.3 s, the
    instant at which slot 300 is planned. From either cut the resumed run grants and delivers what
    the uninterrupted run does after the checkpoint, record for record, and its metrics describe
    the whole run."""
    options: dict[str, Any] = {
        "rates": {"ue-a": 2 * ONE_PER_SLOT_PPS, "ue-b": ONE_PER_SLOT_PPS},
        "poisson": True,
        "duration_s": 0.6,
    }
    plan = compile_scenario(granted_cell(**options), reference_capability_manifest())
    seed = plan.expanded_scenario.base_seed
    whole = ReferenceDiscreteEventAdapter()
    whole.prepare(plan, {}, seed)
    drive(whole, 0.6)
    whole_records = whole.collect_results().packet_records
    whole_events = whole.collect_trace_events()

    for cut_s in (0.2503, 0.3):
        stopped = ReferenceDiscreteEventAdapter()
        stopped.prepare(plan, {}, seed)
        drive(stopped, cut_s)
        path = tmp_path / f"cut-{cut_s}.json"
        _, digest = stopped.save_checkpoint(path)
        resumed = ReferenceDiscreteEventAdapter()
        resumed.load_checkpoint(path, digest)
        resumed.prepare(plan, {}, seed)
        drive(resumed, 0.6)

        # What the resumed run traces starts where the engine that saved the checkpoint had got to.
        records_before = len(stopped.collect_results().packet_records)
        events_before = len(stopped.collect_trace_events())
        assert (
            list(resumed.collect_results().packet_records) == list(whole_records)[records_before:]
        )
        assert list(resumed.collect_trace_events()) == list(whole_events)[events_before:]
        for name, value in whole.collect_results().metrics_summary.model_dump().items():
            other = resumed.collect_results().metrics_summary.model_dump()[name]
            if name.startswith("mean_"):
                assert other == pytest.approx(value, rel=1e-12, abs=1e-12), name
            else:
                assert other == value, name


# -- a station that leaves service while a grant is on the air -------------------------------


def test_a_station_that_leaves_service_during_a_grant_grants_again_once_it_is_back() -> None:
    """The station is out of service from 0.0105 s to 0.0115 s, while the grant of slot 10 is on the
    air, from 0.010 s to 0.010704 s. The terminal's packet runs its whole airtime and is judged at
    its end: lost with the station. Its retry, and the packet the terminal generates at 0.011 s,
    are refused at once, as any packet bound for a node out of service is, so no slot is asked for
    while the station is away. From slot 12 the station is back: it goes on granting one packet in
    each of the 88 slots that are left, and the terminal's packets are delivered."""
    adapter = run_cell(rates={"ue-a": ONE_PER_SLOT_PPS}, duration_s=0.1, outage=(0.0105, 0.0115))

    assert [event["slot_index"] for event in allocations(adapter)] == [*range(11), *range(12, 100)]
    records = adapter.collect_results().packet_records
    lost = [record for record in records if not record.delivered_hop]
    assert [round(record.sim_time_s, 6) for record in lost] == [0.010704, 0.010704, 0.011]
    assert {record.failure_reason for record in lost} == {FailureReasonCode.NODE_FAILED}
    delivered_after = [
        record for record in records if record.delivered_hop and record.sim_time_s > 0.0115
    ]
    # Ten packets were delivered before the outage, three attempts were lost in it, and the 88 of
    # the slots after it were delivered: 101 attempts in all.
    assert len(delivered_after) == 88 and len(records) == 101
    # Every packet the terminal generated since the station came back was granted and delivered:
    # nothing of it waits for a slot at the end of the run.
    assert adapter.snapshot_views([node_target("ue-a")])["node:ue-a"].queue_depth == 0


# -- where a station's slots fall -----------------------------------------------------------


def test_a_station_s_slots_may_start_at_an_offset_into_the_grid() -> None:
    """``slot_offset_s`` moves a station's slot grid: with an offset of 0.5 ms its first slot opens
    0.5 ms into the run and the others follow every millisecond, numbered from the first. Cells
    that share a channel stagger their grids by it, so that the grants of one do not all begin on
    the same symbols as the grants of another."""
    adapter = run_cell(rates={"ue-a": ONE_PER_SLOT_PPS}, duration_s=0.1, slot_offset_s=0.0005)

    events = events_of(adapter.collect_trace_events(), "prb_allocation")
    assert [round(event.sim_time_s, 6) for event in events[:4]] == [0.0005, 0.0015, 0.0025, 0.0035]
    assert [event.payload["slot_index"] for event in events[:4]] == [0, 1, 2, 3]
    records = adapter.collect_results().packet_records
    assert records[0].sim_time_s == pytest.approx(0.0005 + 0.000704, abs=1e-9)

    # An offset is a place inside the slot: one as long as the slot is refused when the engine
    # builds the MAC, since the relation between two parameters is not one a schema can state.
    with pytest.raises(SchemaValidationError, match="slot_offset_s"):
        prepared(granted_cell(rates={"ue-a": ONE_PER_SLOT_PPS}, slot_offset_s=SLOT_S))
