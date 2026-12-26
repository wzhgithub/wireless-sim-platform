"""The ``node.enabled`` knob: taking a node out of service while the run goes on (seam S2).

A node switched off is as a node in an outage: what it was sending is cut short and recorded lost
with it, no packet is sent to it or by it, no route passes through it and it no longer interferes
with anybody. Switching it back undoes exactly that.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    interface_target,
    jammer_profile,
    knob_commit,
    node_target,
)

from wsim.contracts import (
    FailureReasonCode,
    LinkRole,
    NodeRole,
    ResourceNotFoundError,
    SemanticValidationError,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter

from .support import (
    SHORT_PACKET_BYTES,
    access_profile,
    drive,
    events_of,
    hop_records,
    prepared,
    two_cell_scenario,
)

SLOT = {"frame_duration_s": 0.01, "slots_per_frame": 10}


def link_with_a_talker() -> Any:
    """``a -> b`` under traffic, with ``c -> d`` talking on the same band nearby: ``b`` then has
    couplings coming in from two transmitters."""
    builder = ScenarioBuilder("node-enabled", duration_s=0.6)
    builder.with_profiles(access_profile("pair"), access_profile("other"))
    builder.with_node("a", "pair", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "pair", position=(60.0, 0.0, 1.5))
    builder.with_node("c", "other", position=(120.0, 0.0, 1.5))
    builder.with_node("d", "other", position=(180.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_link("c", "rf0", "d", "rf0")
    builder.with_flow("ab", "a", "b", rate_pps=100.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    builder.with_flow("cd", "c", "d", rate_pps=100.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    return builder.build()


def set_enabled(
    adapter: ReferenceDiscreteEventAdapter, node_id: str, enabled: bool, at_s: float
) -> None:
    adapter.apply_knob_commit(
        knob_commit(node_target(node_id), "node.enabled", enabled, apply_at_s=at_s)
    )


def test_a_node_switched_off_is_taken_out_of_service_at_once_and_nothing_reaches_it() -> None:
    adapter = prepared(link_with_a_talker())

    drive(adapter, 0.1)
    set_enabled(adapter, "b", False, 0.1)
    drive(adapter, 0.3)
    while_off = [
        record
        for record in adapter.collect_results().packet_records
        if record.src_node_id == "a" and record.sim_time_s > 0.1 + 1e-9
    ]
    view = adapter.snapshot_views([node_target("b")])[node_target("b")]
    drive(adapter, 0.35)
    set_enabled(adapter, "b", True, 0.35)
    drive(adapter, 0.6)
    records = adapter.collect_results().packet_records
    back_on = [
        record for record in records if record.src_node_id == "a" and record.sim_time_s > 0.36
    ]

    assert while_off and all(
        record.failure_reason == FailureReasonCode.NODE_FAILED for record in while_off
    )
    assert back_on and all(record.delivered_hop for record in back_on)
    assert view.interface_state["node_failed"] == ["b"]
    assert view.extra["node_enabled"] is False
    applied = events_of(adapter.collect_trace_events(), "knob_commit_applied")
    assert [(event.sim_time_s, event.payload["value"]) for event in applied] == [
        (0.1, False),
        (0.35, True),
    ]


def test_what_a_node_was_receiving_when_it_was_switched_off_is_lost_with_it() -> None:
    """``IMMEDIATE_WITH_CHUNK_SPLIT``: the knob takes effect at the instant it falls due, even
    with a reception in flight, and that reception is cut short, never delivered."""
    airtime_s = (24 + SHORT_PACKET_BYTES) * 8 / 1e6
    adapter = prepared(link_with_a_talker())

    drive(adapter, 0.05 + airtime_s / 2.0)  # halfway through the packet a sends in its 0.05 slot
    set_enabled(adapter, "b", False, adapter.current_time_s)
    drive(adapter, 0.06)

    cut = hop_records(adapter.collect_results().packet_records, src_node_id="a", dst_node_id="b")

    in_flight = [
        record
        for record in cut
        if abs(record.sim_time_s - 0.05 - airtime_s) < 1e-9 and record.lineage.attempt_id == 1
    ]

    assert len(in_flight) == 1
    assert in_flight[0].failure_reason is not None
    assert in_flight[0].failure_reason.value == "NODE_FAILED"
    assert not in_flight[0].delivered_hop


def test_a_node_switched_off_stops_interfering_until_it_is_switched_back_on() -> None:
    adapter = prepared(link_with_a_talker())

    def incident(node_id: str) -> set[tuple[str, str]]:
        prefix = f"iface:{node_id}:"
        return {
            (edge.src_id, edge.dst_id)
            for edge in adapter.coupling_edges()
            if edge.src_id.startswith(prefix) or edge.dst_id.startswith(prefix)
        }

    drive(adapter, 0.1)
    before = incident("b")
    set_enabled(adapter, "b", False, 0.1)
    drive(adapter, 0.2)
    off = incident("b")
    set_enabled(adapter, "b", True, 0.2)
    drive(adapter, 0.3)

    assert before == {("iface:a:rf0", "iface:b:rf0"), ("iface:c:rf0", "iface:b:rf0")}
    assert off == set()
    assert incident("b") == before


def test_a_route_leaves_out_a_node_that_is_switched_off_and_returns_to_it_when_it_is_back() -> None:
    builder = ScenarioBuilder("around", duration_s=0.9)
    builder.with_profiles(
        access_profile("relay", NodeRole.RELAY, tx_power_dbm=26.0),
        access_profile("gateway", NodeRole.GATEWAY),
        access_profile("terminal"),
    )
    builder.with_node("t", "terminal", position=(0.0, 0.0, 1.5))
    builder.with_node("r1", "relay", position=(60.0, 20.0, 10.0))
    builder.with_node("r2", "relay", position=(60.0, -20.0, 10.0))
    builder.with_node("g", "gateway", position=(120.0, 0.0, 10.0))
    builder.with_link("t", "rf0", "r1", "rf0", link_id="t-r1")
    builder.with_link("t", "rf0", "r2", "rf0", link_id="t-r2")
    builder.with_link("r1", "rf0", "g", "rf0", link_id="r1-g", role=LinkRole.RELAY)
    builder.with_link("r2", "rf0", "g", "rf0", link_id="r2-g", role=LinkRole.RELAY)
    builder.with_flow("f", "t", "g", rate_pps=100.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    adapter = prepared(builder.build())

    drive(adapter, 0.1)
    set_enabled(adapter, "r1", False, 0.1)
    drive(adapter, 0.5)
    set_enabled(adapter, "r1", True, 0.5)
    drive(adapter, 0.9)
    first_hops = [
        (record.sim_time_s, record.dst_node_id)
        for record in adapter.collect_results().packet_records
        if record.src_node_id == "t"
    ]

    assert first_hops
    assert {hop for _, hop in first_hops if _ < 0.1} == {"r1"}
    assert {hop for _, hop in first_hops if 0.11 < _ < 0.5} == {"r2"}
    assert {hop for _, hop in first_hops if _ > 0.51} == {"r1"}


def test_a_jammer_node_switched_off_stops_jamming() -> None:
    builder = ScenarioBuilder("jammer-off", duration_s=0.6)
    builder.with_profiles(
        access_profile("pair"),
        jammer_profile(band=(2.4e9, 20e6)),
    )
    builder.with_node("a", "pair", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "pair", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("ab", "a", "b", rate_pps=100.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    builder.with_node("j", "jammer", position=(60.0, 30.0, 10.0))
    builder.with_jammer("barrage", "j")
    adapter = prepared(builder.build())

    drive(adapter, 0.2)
    jammed = [record for record in adapter.collect_results().packet_records]
    set_enabled(adapter, "j", False, 0.2)
    drive(adapter, 0.5)
    quiet = [
        record for record in adapter.collect_results().packet_records if record.sim_time_s > 0.21
    ]

    assert jammed and not any(record.delivered_hop for record in jammed)
    assert quiet and all(record.delivered_hop for record in quiet)
    assert all(record.interference_dbm is None for record in quiet)


def test_the_knob_refuses_a_radio_interface_as_its_target_and_an_unknown_node() -> None:
    adapter = prepared(link_with_a_talker())

    with pytest.raises(SemanticValidationError, match="node-level knob"):
        adapter.apply_knob_commit(
            knob_commit(interface_target("b"), "node.enabled", False, apply_at_s=0.0)
        )
    with pytest.raises(ResourceNotFoundError, match="unknown control target"):
        adapter.apply_knob_commit(
            knob_commit(node_target("nobody"), "node.enabled", False, apply_at_s=0.0)
        )


def test_a_node_that_is_switched_off_is_not_heard_by_its_terminal() -> None:
    from .support import two_cell_scenario

    adapter = prepared(two_cell_scenario(policy=False, traffic=False, speed_mps=0.0))

    drive(adapter, 0.1)
    set_enabled(adapter, "bs2", False, 0.1)
    drive(adapter, 0.2)
    view = adapter.snapshot_views([node_target("ue")])[node_target("ue")]

    assert set(view.extra["neighbor_rsrp_dbm"]) == {"bs1", "g0"}
    assert view.extra["serving_node_id"] == "bs1"


def test_a_station_switched_off_keeps_its_terminal_attached_until_a_handover() -> None:
    """The engine does not hand a terminal over by itself. It stays attached to the station that
    went off, although the default route now passes through the other station; a handover is a
    control policy's decision (see ``test_handover_a3.py``)."""
    adapter = prepared(two_cell_scenario(policy=False, speed_mps=0.0))

    drive(adapter, 0.2)
    set_enabled(adapter, "bs1", False, 0.2)
    drive(adapter, 0.5)
    records = [
        record
        for record in adapter.collect_results().packet_records
        if record.src_node_id == "ue" and record.sim_time_s > 0.21
    ]
    view = adapter.snapshot_views([node_target("ue")])[node_target("ue")]

    assert records and sum(record.delivered_hop for record in records) > 0.8 * len(records)
    assert {record.dst_node_id for record in records} == {"bs2"}
    assert view.extra["serving_node_id"] == "bs1"
    assert view.extra["handover_count"] == 0
