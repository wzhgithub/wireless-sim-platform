"""``mac.prb_ofdma.v1``: Physical Resource Blocks scheduled slot by slot (seams S1 and S2).

One base station serves six terminals that together ask for more than a slot holds. What each
terminal is given is read from the ``prb_allocation`` events the engine traces, one per grant.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from typing import Any

import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    interface_target,
    knob_commit,
    node_target,
)

from wsim.contracts import NodeRole, SchemaValidationError
from wsim.engine_ref import ReferenceDiscreteEventAdapter

from .support import SHORT_PACKET_BYTES, access_profile, drive, events_of, prepared

TOTAL_PRBS = 50
#: Sixteen bytes at MCS 1 take 0.256 ms of a 1 ms slot: 13 of the 50 blocks, three packets a slot.
PACKET_BYTES = 16
PACKET_MCS = 1
NEAR = {"t0": (30.0, 0.0, 1.5), "t1": (0.0, 30.0, 1.5), "t2": (-30.0, 0.0, 1.5)}
FAR = {"t3": (110.0, 0.0, 1.5), "t4": (0.0, 110.0, 1.5), "t5": (-110.0, 0.0, 1.5)}
TERMINALS = {**NEAR, **FAR}


def cell(*, scheduler: str, rate_pps: float = 2000.0, duration_s: float = 0.3, **mac: Any) -> Any:
    """A base station that schedules its downlink with ``mac.prb_ofdma.v1`` over six terminals."""
    builder = ScenarioBuilder("prb-cell", duration_s=duration_s)
    builder.with_profiles(
        access_profile(
            "station",
            NodeRole.GATEWAY,
            stack="mac.prb_ofdma.v1",
            stack_params={"scheduler": scheduler, **mac},
        ),
        access_profile("terminal"),
    )
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    for terminal, position in TERMINALS.items():
        builder.with_node(terminal, "terminal", position=position)
        builder.with_link("bs", "rf0", terminal, "rf0", link_id=f"bs-{terminal}")
        builder.with_flow(
            f"to-{terminal}",
            "bs",
            terminal,
            rate_pps=rate_pps,
            packet_size_bytes=PACKET_BYTES,
            mcs=PACKET_MCS,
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


def blocks_per_node_after(events: list[dict[str, Any]], slot_index: int) -> dict[str, int]:
    return blocks_per_node([event for event in events if event["slot_index"] >= slot_index])


def run_cell(**options: Any) -> ReferenceDiscreteEventAdapter:
    adapter = prepared(cell(**options))
    drive(adapter, options.get("duration_s", 0.3))
    return adapter


def test_a_congested_station_never_gives_out_more_blocks_than_a_slot_holds() -> None:
    adapter = run_cell(scheduler="rr")

    events = allocations(adapter)
    by_slot: dict[int, int] = defaultdict(int)
    lowest: dict[int, int] = {}
    for event in events:
        by_slot[event["slot_index"]] += event["prb_count"]
        start = event["start_prb"]
        lowest[event["slot_index"]] = min(lowest.get(event["slot_index"], start), start)
        assert 0 < event["prb_count"] <= TOTAL_PRBS

    assert len(by_slot) > 200
    assert max(by_slot.values()) <= TOTAL_PRBS
    # Once the backlog has formed a station uses most of every slot. (Slot 0 opens with only the
    # first packet of each flow in the queue.)
    assert min(used for slot, used in by_slot.items() if slot >= 2) > 0.7 * TOTAL_PRBS
    assert set(lowest.values()) == {0}  # the blocks of a slot are handed out from the first one


def test_every_grant_is_traced_with_the_fields_of_a_prb_allocation_entry() -> None:
    adapter = run_cell(scheduler="rr")

    events = allocations(adapter)
    kinds = {event.event_kind for event in adapter.collect_trace_events()}

    assert "prb_allocation" in kinds
    assert events
    for event in events[:40]:
        assert set(event) >= {"slot_index", "node_id", "link_direction", "start_prb", "prb_count"}
        assert event["node_id"] in TERMINALS
        assert event["link_direction"] == "downlink"
        assert isinstance(event["slot_index"], int) and event["slot_index"] >= 0
        assert isinstance(event["prb_count"], int)
    assert [entry.model_dump() for entry in adapter.prb_allocations()] == [
        {
            key: event[key]
            for key in ("slot_index", "node_id", "link_direction", "start_prb", "prb_count")
        }
        for event in events
    ]


def test_round_robin_divides_a_congested_slot_evenly() -> None:
    totals = blocks_per_node(allocations(run_cell(scheduler="rr")))

    assert set(totals) == set(TERMINALS)
    assert max(totals.values()) - min(totals.values()) <= TOTAL_PRBS


def test_proportional_fair_favours_the_terminals_with_the_better_channel() -> None:
    totals = blocks_per_node(allocations(run_cell(scheduler="pf")))

    near = sum(totals[terminal] for terminal in NEAR) / len(NEAR)
    far = sum(totals[terminal] for terminal in FAR) / len(FAR)
    assert near > 1.3 * far


def test_the_priority_scheduler_serves_the_named_nodes_first() -> None:
    totals = blocks_per_node(
        allocations(run_cell(scheduler="priority", priority_node_ids=["t4", "t5"]))
    )

    assert min(totals["t4"], totals["t5"]) > 1.5 * max(
        totals[terminal] for terminal in TERMINALS if terminal not in ("t4", "t5")
    )


def test_the_three_schedulers_hand_out_the_blocks_differently() -> None:
    rr = blocks_per_node(allocations(run_cell(scheduler="rr")))
    pf = blocks_per_node(allocations(run_cell(scheduler="pf")))
    priority = blocks_per_node(
        allocations(run_cell(scheduler="priority", priority_node_ids=["t0"]))
    )

    vectors = {tuple(sorted(table.items())) for table in (rr, pf, priority)}

    assert len(vectors) == 3


def test_without_congestion_everything_is_delivered_and_the_slot_is_left_partly_idle() -> None:
    adapter = run_cell(scheduler="pf", rate_pps=100.0)

    records = adapter.collect_results().packet_records
    view = adapter.snapshot_views(["node:bs"])["node:bs"].extra

    assert len(records) == 6 * 30  # six terminals at 100 packets a second over 0.3 s
    assert all(record.delivered_hop for record in records)
    assert view["prb_total"] == TOTAL_PRBS
    assert view["prb_used"] <= 3 * 13
    assert view["prb_utilization"] == view["prb_used"] / TOTAL_PRBS


def test_a_view_reports_the_blocks_an_interface_used_and_how_busy_its_slot_was() -> None:
    adapter = run_cell(scheduler="rr")

    node = adapter.snapshot_views(["node:bs"])["node:bs"]
    interface = adapter.snapshot_views(["iface:bs:rf0"])["iface:bs:rf0"]
    terminal = adapter.snapshot_views([node_target("t0")])["node:t0"]

    assert (
        node.extra["prb_used"] == interface.extra["prb_used"] == interface.node_metrics["prb_used"]
    )
    assert interface.extra["prb_total"] == TOTAL_PRBS
    assert interface.extra["prb_utilization"] == pytest.approx(
        interface.node_metrics["prb_utilization"]
    )
    assert 0.0 < interface.extra["prb_utilization"] <= 1.0
    # A terminal that mounts no PRB MAC has no blocks to use.
    assert terminal.extra["prb_used"] == 0 and terminal.extra["prb_total"] == 0
    assert "prb_used" not in terminal.node_metrics


def test_a_terminal_mounting_the_mac_schedules_its_uplink() -> None:
    builder = ScenarioBuilder("prb-uplink", duration_s=0.2)
    builder.with_profiles(
        access_profile("station", NodeRole.GATEWAY),
        access_profile("terminal", stack="mac.prb_ofdma.v1", stack_params={"scheduler": "rr"}),
    )
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    builder.with_node("ue", "terminal", position=(40.0, 0.0, 1.5))
    builder.with_link("ue", "rf0", "bs", "rf0")
    builder.with_flow(
        "up", "ue", "bs", rate_pps=1500.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0
    )
    adapter = prepared(builder.build())

    drive(adapter, 0.2)
    events = allocations(adapter)

    assert events
    assert {event["node_id"] for event in events} == {"ue"}
    assert {event["link_direction"] for event in events} == {"uplink"}
    assert {event["prb_count"] for event in events} == {36}  # 0.704 ms of a 1 ms slot: 36 blocks
    records = adapter.collect_results().packet_records
    assert records and all(record.delivered_hop for record in records)


def test_the_scheduler_switches_at_the_next_frame_boundary() -> None:
    """``mac.prb_scheduler``: ``NEXT_FRAME_BOUNDARY``. Until the boundary the interface schedules
    round-robin; from it on, the two named terminals come first."""
    adapter = prepared(cell(scheduler="rr", duration_s=0.5, priority_node_ids=["t4", "t5"]))
    drive(adapter, 0.2)
    adapter.apply_knob_commit(
        knob_commit(interface_target("bs"), "mac.prb_scheduler", "priority", apply_at_s=0.204)
    )
    drive(adapter, 0.5)

    applied = events_of(adapter.collect_trace_events(), "knob_commit_applied")
    events = allocations(adapter)
    assert [event.sim_time_s for event in applied] == [pytest.approx(0.21)]  # the frame at 0.21 s
    before = blocks_per_node([event for event in events if event["slot_index"] < 210])
    after = blocks_per_node([event for event in events if event["slot_index"] >= 210])

    assert max(before.values()) - min(before.values()) <= TOTAL_PRBS
    assert min(after["t4"], after["t5"]) > 1.5 * max(
        after[terminal] for terminal in ("t0", "t1", "t2")
    )


def test_a_scheduler_the_engine_does_not_know_is_refused() -> None:
    adapter = prepared(cell(scheduler="rr"))

    with pytest.raises(SchemaValidationError, match="failed JSON Schema validation"):
        adapter.apply_knob_commit(
            knob_commit(interface_target("bs"), "mac.prb_scheduler", "fifo", apply_at_s=0.0)
        )


# -- what a slot costs under a backlog


def backlogged_cell(rate_pps: float = 4000.0) -> Any:
    """The six-terminal cell with every terminal asking for four times what it can be given, so
    that a backlog grows without bound while the run lasts."""
    return cell(scheduler="pf", rate_pps=rate_pps)


def cpu_seconds_to_run(duration_s: float) -> float:
    """Processor time a station needs to schedule ``duration_s`` of a backlogged run: the best of
    two attempts, so that another process on the host does not count against it."""
    best = math.inf
    for _ in range(2):
        adapter = prepared(backlogged_cell())
        started = time.process_time()
        adapter.step_until(duration_s)
        best = min(best, time.process_time() - started)
    return best


def test_planning_a_slot_costs_the_same_however_large_the_backlog_grows() -> None:
    """A slot is planned by walking the links that wait, never the packets. Doubling the run
    doubles the backlog a station carries and the packets it sends, so it may cost twice as much;
    a scheduler that walked the backlog at every slot would cost four times as much."""
    short = cpu_seconds_to_run(0.5)
    long = cpu_seconds_to_run(1.0)

    assert short > 0.0
    assert long < 2.6 * short, (short, long)


def test_a_backlogged_station_serves_its_links_from_the_front_of_each_line() -> None:
    """However long a link's line has grown, the packet it is granted is the one that has waited
    longest, and no packet is granted twice."""
    adapter = prepared(backlogged_cell())
    drive(adapter, 0.3)

    records = adapter.collect_results().packet_records
    for terminal in TERMINALS:
        attempts = [r for r in records if r.src_node_id == "bs" and r.dst_node_id == terminal]
        sent = [r.lineage.flow_packet_id for r in attempts]
        assert sent == sorted(sent), terminal  # in the order the flow numbered them
        assert len(sent) == len(set(sent)), terminal
    queued = adapter.snapshot_views(["iface:bs:rf0"])["iface:bs:rf0"].queue_depth
    assert queued > 5000  # the backlog the scheduler worked under
