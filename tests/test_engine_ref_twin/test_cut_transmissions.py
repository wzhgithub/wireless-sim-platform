"""A node that leaves service while it has a transmission on the air (seam S2).

What it was sending is cut short at that instant: taken off the air and recorded once as lost with
the node. Nothing of the cut transmission lingers to disturb what the node sends after it comes
back, a jammer on the node emits again once it is back inside its window, and a checkpoint taken
right after the cut carries the cut exactly.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest
from test_engine_and_golden_phy.support import ScenarioBuilder, jammer_profile

from wsim.contracts import ControlScope, FailureReasonCode
from wsim.engine_ref import ReferenceDiscreteEventAdapter

from .support import (
    SHORT_PACKET_BYTES,
    access_profile,
    drive,
    events_of,
    knob_commit,
    node_target,
    prepared,
)

SLOT = {"frame_duration_s": 0.01, "slots_per_frame": 10}
#: A 512-byte packet at MCS 2 is 1.216 ms on the air: longer than a slot, so a node switched off
#: and back on inside that time has a new transmission on the air when the old one would have ended.
LONG_PACKET_BYTES = 512
AIRTIME_S = 24 * 8 / 1e6 + LONG_PACKET_BYTES * 8 / 4e6
CUT_S = 0.0003
BACK_S = 0.0004


#: A frame of a single 1 ms slot: ``a`` may start a transmission every millisecond, so its
#: next one is on the air before the one that was cut would have ended.
EVERY_MILLISECOND = {"frame_duration_s": 0.001, "slots_per_frame": 1}


def long_packet_link(*, duration_s: float = 0.2, frame: dict[str, Any] = SLOT) -> Any:
    """``a -> b`` over a clean link, with packets long enough to outlast a slot."""
    builder = ScenarioBuilder("cut", duration_s=duration_s)
    builder.with_profiles(access_profile("pair", stack_params=frame))
    builder.with_node("a", "pair", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "pair", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=100.0, packet_size_bytes=LONG_PACKET_BYTES, mcs=2)
    return builder.build()


def switch(adapter: ReferenceDiscreteEventAdapter, node_id: str, enabled: bool) -> None:
    adapter.apply_knob_commit(
        knob_commit(
            node_target(node_id), "node.enabled", enabled, apply_at_s=adapter.current_time_s
        )
    )


def test_a_packet_cut_short_is_recorded_once_as_lost_with_its_node() -> None:
    adapter = prepared(long_packet_link())

    drive(adapter, CUT_S)  # halfway through the packet a put on the air at 0.0 s
    switch(adapter, "a", False)
    drive(adapter, 0.001)  # before the cut packet's original airtime would have ended

    records = adapter.collect_results().packet_records

    assert len(records) == 1
    (record,) = records
    assert record.lineage.flow_packet_id == "f#000001" and record.lineage.attempt_id == 1
    assert record.failure_reason == FailureReasonCode.NODE_FAILED
    assert not record.delivered_hop
    # Written at the cut, and dated at the end of the airtime the packet would have had.
    assert record.sim_time_s == pytest.approx(AIRTIME_S)
    assert adapter.current_time_s < record.sim_time_s
    # Nothing of it is left on the air: a is free, and its receiver is no longer receiving it.
    view = adapter.snapshot_views(["iface:a:rf0", "iface:b:rf0"])
    assert view["iface:a:rf0"].interface_state["transmitting"] == []
    assert (
        adapter.snapshot_views(["iface:b:rf0"])["iface:b:rf0"].interface_state["transmitting"] == []
    )


def test_a_cut_packet_is_recorded_even_when_the_run_ends_before_its_airtime_would_have() -> None:
    adapter = prepared(long_packet_link(duration_s=CUT_S + 0.0001))

    drive(adapter, CUT_S)
    switch(adapter, "a", False)
    drive(adapter, CUT_S + 0.0001)

    records = adapter.collect_results().packet_records

    assert len(records) == 1
    assert records[0].failure_reason == FailureReasonCode.NODE_FAILED
    assert records[0].lineage.flow_packet_id == "f#000001"
    assert records[0].sim_time_s == pytest.approx(AIRTIME_S)


def test_a_node_back_in_service_inside_the_cut_transmissions_airtime_sends_cleanly() -> None:
    """The cut transmission's own end event is still waiting when the node starts its next
    transmission. It must not end that one early, nor let a second one start beside it."""
    adapter = prepared(long_packet_link(frame=EVERY_MILLISECOND))

    drive(adapter, CUT_S)
    switch(adapter, "a", False)
    drive(adapter, BACK_S)
    switch(adapter, "a", True)
    drive(adapter, 0.2)

    records = adapter.collect_results().packet_records
    lost = [record for record in records if not record.delivered_hop]
    by_packet: dict[str, list[Any]] = {}
    for record in records:
        by_packet.setdefault(record.lineage.flow_packet_id, []).append(record)

    # The cut packet has two records: the cut attempt, and the retry that got through.
    assert [(r.lineage.attempt_id, r.failure_reason) for r in by_packet["f#000001"]] == [
        (1, FailureReasonCode.NODE_FAILED),
        (2, None),
    ]
    assert by_packet["f#000001"][1].sim_time_s == pytest.approx(0.001 + AIRTIME_S)
    assert by_packet["f#000001"][0].sim_time_s == pytest.approx(AIRTIME_S)
    # Every other packet went through on its first attempt: nothing overlapped, nothing was torn.
    assert all(
        len(attempts) == 1 and attempts[0].delivered_hop
        for packet, attempts in by_packet.items()
        if packet != "f#000001"
    )
    assert len(lost) == 1
    assert len(by_packet) == 20  # 100 packets a second for 0.2 s
    # One transmission at a time, each on the air for exactly its airtime and no longer.
    on_the_air = [
        (event.payload["tx_start_s"], event.payload["tx_end_s"])
        for event in events_of(adapter.collect_trace_events(), "packet_adjudicated")
    ]
    assert len(on_the_air) == 20
    assert all(end - start == pytest.approx(AIRTIME_S) for start, end in on_the_air)
    assert all(
        later[0] >= earlier[1] for earlier, later in zip(on_the_air, on_the_air[1:], strict=False)
    )


def test_a_receiver_switched_off_mid_reception_gets_nothing_and_its_sender_tries_again() -> None:
    adapter = prepared(long_packet_link())

    drive(adapter, CUT_S)
    switch(adapter, "b", False)
    drive(adapter, AIRTIME_S + 1e-6)

    # The sender is in service, so its transmission runs its whole airtime and is judged at the
    # end: lost with the receiver. The retry is then refused at once, because the packet's
    # destination is out of service; that is how the engine treats any packet bound there.
    records = adapter.collect_results().packet_records
    assert [(r.lineage.attempt_id, r.failure_reason) for r in records] == [
        (1, FailureReasonCode.NODE_FAILED),
        (2, FailureReasonCode.NODE_FAILED),
    ]
    assert all(record.sim_time_s == pytest.approx(AIRTIME_S) for record in records)
    assert records[0].dst_interface_id == "rf0" and records[1].dst_interface_id == ""

    switch(adapter, "b", True)
    drive(adapter, 0.05)

    after = [
        record
        for record in adapter.collect_results().packet_records
        if record.sim_time_s > AIRTIME_S + 1e-5
    ]
    assert after and all(record.delivered_hop for record in after)


def test_a_jammer_switched_off_and_on_inside_its_window_jams_again_each_time_it_is_back() -> None:
    builder = ScenarioBuilder("jammer-back", duration_s=0.9)
    builder.with_profiles(access_profile("pair", stack_params=SLOT), jammer_profile())
    builder.with_node("a", "pair", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "pair", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=100.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    builder.with_node("j", "jammer", position=(60.0, 30.0, 10.0))
    builder.with_jammer("barrage", "j")
    adapter = prepared(builder.build())

    drive(adapter, 0.2)
    switch(adapter, "j", False)
    drive(adapter, 0.4)
    switch(adapter, "j", True)
    drive(adapter, 0.6)
    switch(adapter, "j", False)
    drive(adapter, 0.8)
    records = adapter.collect_results().packet_records

    def outcomes(low: float, high: float) -> Counter[str]:
        return Counter(
            "lost" if not record.delivered_hop else "delivered"
            for record in records
            if low < record.sim_time_s < high
        )

    jammed = outcomes(0.0, 0.19) + outcomes(0.41, 0.59)
    quiet = outcomes(0.21, 0.39) + outcomes(0.61, 0.79)
    assert jammed["lost"] > 0 and jammed["delivered"] == 0
    assert quiet["delivered"] > 0 and quiet["lost"] == 0
    states = [
        (event.sim_time_s, event.payload["active"])
        for event in events_of(adapter.collect_trace_events(), "jammer_state")
    ]
    assert states == [(0.0, True), (0.2, False), (0.4, True), (0.6, False)]


def test_a_jammer_node_in_and_out_of_outage_jams_again_once_the_outage_is_over() -> None:
    builder = ScenarioBuilder("jammer-outage", duration_s=0.7)
    builder.with_profiles(access_profile("pair", stack_params=SLOT), jammer_profile())
    builder.with_node("a", "pair", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "pair", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=100.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0)
    builder.with_node("j", "jammer", position=(60.0, 30.0, 10.0))
    builder.with_jammer("barrage", "j")
    builder.with_fault(
        "j-down",
        ControlScope(node_ids=("j",)),
        "fault.node_outage.v1",
        start_s=0.2,
        end_s=0.4,
    )
    adapter = prepared(builder.build())

    drive(adapter, 0.7)
    records = adapter.collect_results().packet_records

    def lost_between(low: float, high: float) -> int:
        return sum(1 for r in records if low < r.sim_time_s < high and not r.delivered_hop)

    assert lost_between(0.0, 0.19) > 0
    assert lost_between(0.41, 0.7) > 0  # the outage over, the jammer emits again
    assert lost_between(0.21, 0.39) == 0
