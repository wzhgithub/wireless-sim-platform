"""The delay of propagation in the adjudication of a packet (ADR-0015, "Delay and Doppler"; Q30).

In a scenario that names a ``Constellation`` every link carries its delay: a reception begins when
its signal arrives, at the instant of its departure plus the range over the speed of light, and
ends at the end of the transmission moved by the same delay. The interferers are judged at the
instants of their arrival, the rule of half duplex is decided at the instant of arrival, the
carrier sense of a CSMA Radio Interface hears what has arrived, the record of a packet is dated
by its arrival, and a Control Knob committed for the next transmission of an interface takes
effect when its reception ends, on the same clock. A scenario that names no
constellation keeps the engine's present behaviour: the same scenario with and without the
constellation shows both. Nothing is scheduled in the past, and a run resumed from a checkpoint
goes on as one never interrupted.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    free_space_path_loss_db,
    interface,
    interface_target,
    knob_commit,
    profile,
)

from wsim.contracts import FailureReasonCode, NodeRole, ScenarioSpec
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.orbits import satellite_state, to_local_frame

from .support import (
    S_BAND,
    TEST_CONSTELLATION_REF,
    bent_pipe_scenario,
    orbiting_constellation,
    park_link_scenario,
)
from .test_satellite_node import compile_satellite_plan, prepared

SPEED_OF_LIGHT_MPS = 299_792_458.0
AIRTIME_S = PhyConfig().airtime_s(64, 0)
SIGNAL_ARRIVED = "signal_arrived"
#: How far the talker of the carrier sense stands from the listener: its signal takes 200 µs to
#: arrive there.
TALKER_DISTANCE_M = 60_000.0


def delay_over(distance_m: float) -> float:
    return distance_m / SPEED_OF_LIGHT_MPS


def records_of(adapter: ReferenceDiscreteEventAdapter, src: str = "a") -> list[Any]:
    return [
        record for record in adapter.collect_results().packet_records if record.src_node_id == src
    ]


def events_of(adapter: ReferenceDiscreteEventAdapter, kind: str) -> list[Any]:
    return [event for event in adapter.collect_trace_events() if event.event_kind == kind]


# ---------------------------------------------------------------------------
# A reception begins one delay after its departure
# ---------------------------------------------------------------------------


def test_a_reception_begins_one_delay_after_its_departure_and_not_before() -> None:
    """``a`` is 300 m from ``b``: its signal reaches ``b`` a microsecond after it is sent. The
    packet is recorded when its reception ends — the end of its airtime moved by that delay — and
    the arrival is traced at the departure plus the delay, and at no instant before."""
    travelled = prepared(park_link_scenario())
    travelled.step_until(0.05)
    immediate = prepared(park_link_scenario(with_constellation=False))
    immediate.step_until(0.05)

    delay_s = delay_over(300.0)
    (record,) = records_of(travelled)[:1]
    (plain,) = records_of(immediate)[:1]
    assert record.sim_time_s == pytest.approx(AIRTIME_S + delay_s, abs=1e-12)
    assert plain.sim_time_s == pytest.approx(AIRTIME_S, abs=1e-12)
    assert record.effective_sinr_db == pytest.approx(plain.effective_sinr_db, rel=1e-9)

    arrived = events_of(travelled, SIGNAL_ARRIVED)
    assert [event.sim_time_s for event in arrived[:1]] == [pytest.approx(delay_s, abs=1e-12)]
    assert arrived[0].target_id == interface_target("b")
    assert arrived[0].payload["received"] is True
    assert arrived[0].payload["delay_s"] == pytest.approx(delay_s, abs=1e-12)
    assert arrived[0].payload["tx_start_s"] == 0.0
    assert events_of(immediate, SIGNAL_ARRIVED) == []


def test_a_signal_that_has_a_longer_way_is_dated_by_its_own_delay() -> None:
    """The delay is the range between the two ends: a sender 60 km away is heard 200 µs later
    than one 300 m away, and the record of each says so."""
    far = prepared(
        park_link_scenario(
            sender_position_m=(0.0, -60_000.0, 1.5), receiver_position_m=(0.0, 0.0, 1.5)
        )
    )
    far.step_until(0.05)

    record = records_of(far)[0]

    assert record.sim_time_s == pytest.approx(AIRTIME_S + delay_over(60_000.0), abs=1e-12)
    assert events_of(far, SIGNAL_ARRIVED)[0].sim_time_s == pytest.approx(
        delay_over(60_000.0), abs=1e-12
    )


# ---------------------------------------------------------------------------
# The interferers are judged at the instants of their arrival
# ---------------------------------------------------------------------------


def test_an_interferer_arriving_after_the_wanted_signal_splits_the_reception() -> None:
    """``a`` is 300 m from ``b`` and ``x`` 900 m: both radiate at the same instant, and the
    interference of ``x`` arrives at ``b`` two microseconds after the wanted signal does. The
    reception is cut where that interference begins — two chunks — where a scenario on the ground,
    which judges at the departure, has one."""
    travelled = prepared(park_link_scenario(interferer_position_m=(0.0, 1200.0, 1.5)))
    travelled.step_until(0.05)
    immediate = prepared(
        park_link_scenario(with_constellation=False, interferer_position_m=(0.0, 1200.0, 1.5))
    )
    immediate.step_until(0.05)

    (judged,) = [
        event
        for event in events_of(travelled, "packet_adjudicated")
        if event.target_id == interface_target("b")
    ][:1]
    (at_departure,) = [
        event
        for event in events_of(immediate, "packet_adjudicated")
        if event.target_id == interface_target("b")
    ][:1]
    assert judged.payload["chunk_count"] == 2
    assert judged.payload["interferer_count"] == 1
    assert at_departure.payload["chunk_count"] == 1
    # Two chunks of one reception weigh as one: the interference covers all but two microseconds.
    assert judged.payload["effective_sinr_db"] == pytest.approx(
        at_departure.payload["effective_sinr_db"], abs=1e-3
    )


def test_an_interferer_whose_radiation_is_over_before_the_signal_arrives_is_not_heard() -> None:
    """``a`` is 60 km from ``b`` and its signal arrives 200 µs after it is sent. ``x``, 100 m from
    ``b``, puts a short packet on the air at the same instant: its interference has reached ``b``
    and passed 8 µs before the wanted signal comes. Judged at the arrivals, ``b`` hears none of
    it; a scenario on the ground, which judges at the departure, hears it."""
    heard = prepared(
        park_link_scenario(
            sender_position_m=(0.0, -60_000.0, 1.5),
            receiver_position_m=(0.0, 0.0, 1.5),
            interferer_position_m=(0.0, 100.0, 1.5),
            interferer_bytes=1,
            interferer_mcs=7,
        )
    )
    heard.step_until(0.05)
    at_departure = prepared(
        park_link_scenario(
            with_constellation=False,
            sender_position_m=(0.0, -60_000.0, 1.5),
            receiver_position_m=(0.0, 0.0, 1.5),
            interferer_position_m=(0.0, 100.0, 1.5),
            interferer_bytes=1,
            interferer_mcs=7,
        )
    )
    at_departure.step_until(0.05)

    record = records_of(heard)[0]
    plain = records_of(at_departure)[0]
    assert record.interference_dbm is None
    assert plain.interference_dbm is not None
    (judged,) = [
        event
        for event in events_of(heard, "packet_adjudicated")
        if event.target_id == interface_target("b")
    ][:1]
    assert judged.payload["interferer_count"] == 0
    assert judged.payload["chunk_count"] == 1


# ---------------------------------------------------------------------------
# An interferer that has left the air before the wanted signal leaves
# ---------------------------------------------------------------------------

#: The TDMA slot of the scenarios below, in seconds.
SLOT_S = 200e-6
#: What the talker puts on the air: one byte at MCS 7, 192 µs of header and little more.
TALKER_AIRTIME_S = PhyConfig().airtime_s(1, 7)


def talker_scenario(
    *,
    talker_slot: int,
    talker_distance_m: float,
    talker_tx_power_dbm: float = 20.0,
    wanted_slot: int = 1,
    with_constellation: bool = True,
) -> ScenarioSpec:
    """The link ``a -> b`` of the park under free space, with a talker ``x -> y`` beside it.

    ``a`` sends one 64-byte packet at MCS 0 in TDMA slot ``wanted_slot`` of 200 µs — 704 µs on the
    air — and ``x``, standing ``talker_distance_m`` north of ``b``, one byte at MCS 7 in slot
    ``talker_slot`` at ``talker_tx_power_dbm``; ``y`` is 100 m north of ``x``. What reaches ``b``,
    and when, follows from the distances alone: ``b`` is 300 m from ``a``.
    """
    slot = {"frame_duration_s": 0.002, "slots_per_frame": 10, "max_tx_attempts": 1}
    builder = ScenarioBuilder("talker", duration_s=0.002)
    builder.with_propagation("prop.free_space.v1")
    builder.with_profiles(
        profile(
            "sender",
            NodeRole.TERMINAL,
            interface("rf0", S_BAND, stack_params={**slot, "tx_slots": [wanted_slot]}),
        ),
        profile(
            "talker",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                S_BAND,
                tx_power_dbm=talker_tx_power_dbm,
                stack_params={**slot, "tx_slots": [talker_slot]},
            ),
        ),
        profile(
            "hearer",
            NodeRole.TERMINAL,
            interface("rf0", S_BAND, stack_params={**slot, "tx_slots": []}),
        ),
    )
    builder.with_node("a", "sender", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "hearer", position=(0.0, 300.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=500.0, packet_size_bytes=64, mcs=0, stop_s=0.001)
    # The talker's reach into ``b`` is kept however far it stands: the pruning rule is not what
    # these scenarios are about.
    builder.with_pruning(min_i_over_n_db=-40.0)
    builder.with_node("x", "talker", position=(0.0, 300.0 + talker_distance_m, 1.5))
    builder.with_node("y", "hearer", position=(0.0, 400.0 + talker_distance_m, 1.5))
    builder.with_link("x", "rf0", "y", "rf0")
    builder.with_flow("talk", "x", "y", rate_pps=500.0, packet_size_bytes=1, mcs=7, stop_s=0.001)
    spec = builder.build()
    return (
        spec.model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})
        if with_constellation
        else spec
    )


def judged_at_b(adapter: ReferenceDiscreteEventAdapter) -> Any:
    """The event of the wanted packet's adjudication at ``b``."""
    (event,) = [
        event
        for event in events_of(adapter, "packet_adjudicated")
        if event.target_id == interface_target("b")
    ]
    return event


def talker_power_at_b_dbm(distance_m: float, tx_power_dbm: float = 20.0) -> float:
    """The power the talker delivers to ``b`` while its signal is there, under free space."""
    return tx_power_dbm - free_space_path_loss_db(distance_m, S_BAND[0])


def test_an_interferer_off_the_air_before_the_wanted_left_is_heard_while_it_still_arrives() -> None:
    """``x`` is 9 km from ``b``: its signal reaches ``b`` 30 µs after it is radiated. It sends in
    slot 0 and stops 8 µs before ``a`` sends in slot 1, but what it radiated arrives at ``b`` until
    222 µs, and the wanted signal from 201 µs: ``b`` hears the talker over the first 21 µs of the
    reception. The reception has two chunks and one interferer. A scenario on the ground judges at
    the departure, when the talker is off the air, and hears nothing."""
    heard = prepared(talker_scenario(talker_slot=0, talker_distance_m=9000.0))
    heard.step_until(0.002)
    at_departure = prepared(
        talker_scenario(talker_slot=0, talker_distance_m=9000.0, with_constellation=False)
    )
    at_departure.step_until(0.002)

    judged = judged_at_b(heard)
    assert judged.payload["interferer_count"] == 1
    assert judged.payload["chunk_count"] == 2
    overlap_s = TALKER_AIRTIME_S + delay_over(9000.0) - SLOT_S - delay_over(300.0)
    assert overlap_s == pytest.approx(21e-6, abs=1e-6)
    record = records_of(heard)[0]
    assert record.interference_dbm == pytest.approx(
        talker_power_at_b_dbm(9000.0) + 10.0 * math.log10(overlap_s / AIRTIME_S), abs=1e-9
    )
    assert (
        judged.payload["effective_sinr_db"] < judged_at_b(at_departure).payload["effective_sinr_db"]
    )

    plain = judged_at_b(at_departure)
    assert plain.payload["interferer_count"] == 0
    assert plain.payload["chunk_count"] == 1
    assert records_of(at_departure)[0].interference_dbm is None


def test_a_talker_in_the_slot_before_is_judged_as_one_on_the_air_with_the_wanted_signal() -> None:
    """What reaches the receiver decides, not when it left its source. A talker 90 km away sends
    in the slot before the wanted one, and a talker 30 km away in the wanted's own slot: their
    radiation reaches ``b`` over the same 192 µs, from 300 µs on, and the second transmits 9.5 dB
    less, so that what reaches ``b`` is the same. The talker that has left the air before ``a``
    sends is given the same count, the same chunks, the same interference power and the same
    effective SINR as the one on the air with ``a``."""
    before = prepared(talker_scenario(talker_slot=0, talker_distance_m=90_000.0))
    before.step_until(0.002)
    nearer = 90_000.0 - SLOT_S * SPEED_OF_LIGHT_MPS
    with_wanted = prepared(
        talker_scenario(
            talker_slot=1,
            talker_distance_m=nearer,
            talker_tx_power_dbm=20.0 - 20.0 * math.log10(90_000.0 / nearer),
        )
    )
    with_wanted.step_until(0.002)

    left = judged_at_b(before)
    radiating = judged_at_b(with_wanted)
    assert left.payload["interferer_count"] == radiating.payload["interferer_count"] == 1
    assert left.payload["chunk_count"] == radiating.payload["chunk_count"] == 3
    assert records_of(before)[0].interference_dbm == pytest.approx(
        records_of(with_wanted)[0].interference_dbm, abs=1e-9
    )
    assert left.payload["effective_sinr_db"] == pytest.approx(
        radiating.payload["effective_sinr_db"], abs=1e-9
    )
    # Counted over the part of the reception the talker's radiation covers.
    assert records_of(before)[0].interference_dbm == pytest.approx(
        talker_power_at_b_dbm(90_000.0) + 10.0 * math.log10(TALKER_AIRTIME_S / AIRTIME_S), abs=1e-9
    )


def test_a_talker_switched_off_and_on_again_couples_again_while_its_signal_is_still_there() -> None:
    """``x`` sends in slot 0, 9 km from ``b``. It is switched off at 195 µs, with nothing on the
    air, and on again at 210 µs, while its radiation is still arriving at ``b`` and the wanted
    signal is there: from then the two couple again, and the reception hears the talker from 210 µs
    until its radiation has passed at 222 µs: a clean chunk, the talker's, then a clean one."""
    heard = prepared(talker_scenario(talker_slot=0, talker_distance_m=9000.0))
    heard.apply_knob_commit(knob_commit("node:x", "node.enabled", False, apply_at_s=195e-6))
    heard.apply_knob_commit(knob_commit("node:x", "node.enabled", True, apply_at_s=210e-6))
    heard.step_until(0.002)

    judged = judged_at_b(heard)
    assert judged.payload["interferer_count"] == 1
    assert judged.payload["chunk_count"] == 3
    heard_for_s = TALKER_AIRTIME_S + delay_over(9000.0) - 210e-6
    assert records_of(heard)[0].interference_dbm == pytest.approx(
        talker_power_at_b_dbm(9000.0) + 10.0 * math.log10(heard_for_s / AIRTIME_S), abs=1e-9
    )


def test_a_talker_switched_on_again_after_its_radiation_has_passed_is_not_heard() -> None:
    """The same, with ``x`` switched on again at 230 µs: its radiation passed ``b`` at 222 µs, so
    nothing of it arrives while the two couple, and the reception is as if there were no talker."""
    heard = prepared(talker_scenario(talker_slot=0, talker_distance_m=9000.0))
    heard.apply_knob_commit(knob_commit("node:x", "node.enabled", False, apply_at_s=195e-6))
    heard.apply_knob_commit(knob_commit("node:x", "node.enabled", True, apply_at_s=230e-6))
    heard.step_until(0.002)

    judged = judged_at_b(heard)
    assert judged.payload["interferer_count"] == 0
    assert judged.payload["chunk_count"] == 1
    assert records_of(heard)[0].interference_dbm is None


@pytest.mark.parametrize(
    "cut_at_s", [195e-6, 500e-6], ids=["before-the-wanted-leaves", "while-both-signals-are-there"]
)
def test_a_talker_still_travelling_at_the_cut_is_heard_after_the_resume(
    tmp_path: Path, cut_at_s: float
) -> None:
    """The run is cut at 195 µs, after the talker has left the air and before ``a`` sends, and at
    500 µs, with the talker's signal passed and the wanted one still arriving. The checkpoint
    keeps what travels, so the resumed run hears the talker as the uninterrupted run did."""
    spec = talker_scenario(talker_slot=0, talker_distance_m=9000.0)
    whole = prepared(spec)
    whole.step_until(0.002)
    cut = prepared(spec)
    cut.step_until(cut_at_s)
    path = tmp_path / "cut.json"
    time_s, sha256 = cut.save_checkpoint(path)

    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, sha256)
    resumed.prepare(compile_satellite_plan(spec), {}, 42)
    resumed.step_until(0.002)

    assert time_s == pytest.approx(cut_at_s)
    before = len(cut.collect_results().packet_records)
    assert (
        list(resumed.collect_results().packet_records)
        == list(whole.collect_results().packet_records)[before:]
    )
    assert (
        list(resumed.collect_trace_events())
        == list(whole.collect_trace_events())[len(cut.collect_trace_events()) :]
    )
    assert judged_at_b(resumed).payload["interferer_count"] == 1


# ---------------------------------------------------------------------------
# Half duplex at the instant of arrival
# ---------------------------------------------------------------------------


def bent_pipe_delays_s(at_s: float = 0.0) -> tuple[float, float]:
    """The delay of each leg of the bent pipe at ``at_s``: the satellite of 550 km over the park
    as its orbit places it then, the terminal a metre and a half up and the gateway twenty."""
    sky = orbiting_constellation()
    satellite = to_local_frame(satellite_state(sky.shells[0], 0, 0, at_s).position_m, 30.0, 120.0)
    uplink = float(np.linalg.norm(satellite - np.array([0.0, 0.0, 1.5]))) / SPEED_OF_LIGHT_MPS
    downlink = float(np.linalg.norm(satellite - np.array([0.0, 0.0, 20.0]))) / SPEED_OF_LIGHT_MPS
    return uplink, downlink


def uplink_records(adapter: ReferenceDiscreteEventAdapter) -> list[Any]:
    return [
        record for record in adapter.collect_results().packet_records if record.src_node_id == "ue"
    ]


def test_an_interface_transmitting_when_the_signal_arrives_loses_the_packet_by_half_duplex() -> (
    None
):
    """The terminal's packet leaves at 0 and reaches the gateway 3.67 ms later, the two legs of the
    bent pipe together. The gateway transmits in the TDMA slot from 3 ms to 4 ms: it is on the air
    when the signal arrives, and the attempt fails with ``HALF_DUPLEX_BLOCKED``."""
    uplink, downlink = bent_pipe_delays_s()
    busy = prepared(
        bent_pipe_scenario(
            propagation="prop.log_distance.v1", uplink_pps=100.0, downlink_pps=100.0, gateway_slot=3
        )
    )
    busy.step_until(0.05)

    record = uplink_records(busy)[0]
    assert record.failure_reason is FailureReasonCode.HALF_DUPLEX_BLOCKED
    assert record.rx_power_dbm is None
    # Dated by the arrival: the end of the airtime moved by the delay of both legs.
    assert record.sim_time_s == pytest.approx(AIRTIME_S + uplink + downlink, abs=1e-12)
    arrived = [
        event
        for event in events_of(busy, SIGNAL_ARRIVED)
        if event.target_id == interface_target("gw")
    ]
    assert arrived[0].sim_time_s == pytest.approx(uplink + downlink, abs=1e-12)
    assert arrived[0].payload["received"] is False


def test_an_interface_free_when_the_signal_arrives_receives_the_packet() -> None:
    """The same run with the gateway transmitting in the slot from 6 ms: it is free at 3.67 ms,
    and the packet goes through the chain."""
    uplink, downlink = bent_pipe_delays_s()
    free = prepared(
        bent_pipe_scenario(
            propagation="prop.log_distance.v1", uplink_pps=100.0, downlink_pps=100.0, gateway_slot=6
        )
    )
    free.step_until(0.05)

    record = uplink_records(free)[0]
    assert record.failure_reason is not FailureReasonCode.HALF_DUPLEX_BLOCKED
    assert record.rx_power_dbm is not None
    assert record.sim_time_s == pytest.approx(AIRTIME_S + uplink + downlink, abs=1e-12)


def test_a_terminal_that_listens_before_it_sends_hears_what_has_arrived() -> None:
    """The gateway's packet leaves at 6 ms and reaches the terminal at 9.67 ms, inside the
    terminal's slot from 0 to 1 ms of the next frame at 10 ms: the terminal is free when the
    signal arrives, hears it, and sends in its own good time."""
    uplink, downlink = bent_pipe_delays_s()
    both = prepared(
        bent_pipe_scenario(
            propagation="prop.log_distance.v1", uplink_pps=100.0, downlink_pps=100.0, gateway_slot=6
        )
    )
    both.step_until(0.05)

    downlink_records = [
        record for record in both.collect_results().packet_records if record.src_node_id == "gw"
    ]
    first = downlink_records[0]
    assert first.sim_time_s == pytest.approx(0.006 + AIRTIME_S + uplink + downlink, abs=1e-9)
    assert first.failure_reason is not FailureReasonCode.HALF_DUPLEX_BLOCKED
    assert [
        event.sim_time_s
        for event in events_of(both, SIGNAL_ARRIVED)
        if event.target_id == interface_target("ue")
    ][:1] == [pytest.approx(0.006 + uplink + downlink, abs=1e-9)]


# ---------------------------------------------------------------------------
# The carrier sense of a terminal that listens before it sends
# ---------------------------------------------------------------------------


def carrier_sense_scenario(
    *, listener_packet_at_s: float, with_constellation: bool = True
) -> ScenarioSpec:
    """A talker ``t`` that sends one packet of 500 bytes — 4.19 ms on the air — to ``r``, 100 m
    north of it, at 40 dBm under free space; and a listener ``x``, 60 km north of ``t``, that
    senses the carrier before it sends (``mac.csma.v1``) and has one packet, for ``y`` 100 m
    north of it, which arrives at ``listener_packet_at_s``.

    The talker's signal reaches ``x`` 200 µs after it leaves ``t``, at 2 dB over the noise of
    ``x``. The listener's contention window is one slot of 50 µs, so it senses the carrier at
    ``listener_packet_at_s`` or 50 µs later; each time it finds the medium busy it waits 100 µs,
    then 200 µs, then twice again. With ``with_constellation`` the scenario names the test
    constellation and declares no satellite, so every link carries its delay of propagation.
    """
    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "max_tx_attempts": 1}
    builder = ScenarioBuilder("carrier-sense", duration_s=0.05)
    builder.with_propagation("prop.free_space.v1")
    builder.with_profiles(
        profile(
            "talker",
            NodeRole.TERMINAL,
            interface("rf0", S_BAND, tx_power_dbm=40.0, stack_params={**slot, "tx_slots": [0]}),
        ),
        profile(
            "hearer",
            NodeRole.TERMINAL,
            interface("rf0", S_BAND, stack_params={**slot, "tx_slots": []}),
        ),
        profile(
            "listener",
            NodeRole.TERMINAL,
            interface(
                "rf0",
                S_BAND,
                stack="mac.csma.v1",
                stack_params={"contention_window_slots": 1, "max_tx_attempts": 1},
            ),
        ),
    )
    builder.with_node("t", "talker", position=(0.0, 0.0, 1.5))
    builder.with_node("r", "hearer", position=(0.0, 100.0, 1.5))
    builder.with_node("x", "listener", position=(0.0, TALKER_DISTANCE_M, 1.5))
    builder.with_node("y", "hearer", position=(0.0, TALKER_DISTANCE_M + 100.0, 1.5))
    builder.with_link("t", "rf0", "r", "rf0")
    builder.with_link("x", "rf0", "y", "rf0")
    builder.with_flow("talk", "t", "r", rate_pps=100.0, packet_size_bytes=500, mcs=0, stop_s=0.005)
    builder.with_flow(
        "sense",
        "x",
        "y",
        rate_pps=1000.0,
        packet_size_bytes=64,
        mcs=0,
        start_s=listener_packet_at_s,
        stop_s=listener_packet_at_s + 0.0005,
    )
    # The talker's reach into ``x`` is kept whatever its strength: the pruning rule is not what
    # this scenario is about.
    builder.with_pruning(min_i_over_n_db=-40.0)
    spec = builder.build()
    if with_constellation:
        return spec.model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})
    return spec


def listener_judged_at(adapter: ReferenceDiscreteEventAdapter) -> float:
    """When the listener's one packet is judged at ``y``: the end of its airtime moved by the
    delay of 100 m, after the instant the listener sent it."""
    (record,) = records_of(adapter, "x")
    return float(record.sim_time_s)


def test_a_listener_hears_a_signal_still_arriving_after_its_sender_has_stopped() -> None:
    """The talker's packet is 4.19 ms on the air, and its signal keeps arriving at the listener
    for 200 µs more. The listener has a packet at 4.25 ms, when the talker is off the air: it
    hears what has arrived, finds the medium busy and waits, and sends once the signal has
    passed. On the ground, where nothing travels, the medium is clear at 4.25 ms and the listener
    sends at once."""
    airtime = PhyConfig().airtime_s(500, 0)
    judged_after_sending = AIRTIME_S + delay_over(100.0)
    arrived = delay_over(TALKER_DISTANCE_M)
    heard = prepared(carrier_sense_scenario(listener_packet_at_s=airtime + 60e-6))
    heard.step_until(0.05)
    clear = prepared(
        carrier_sense_scenario(listener_packet_at_s=airtime + 60e-6, with_constellation=False)
    )
    clear.step_until(0.05)

    sent = listener_judged_at(heard) - judged_after_sending
    # Not before the talker's signal has passed, and within three backoffs of the packet's arrival.
    assert airtime + arrived - 1e-12 <= sent <= airtime + 400e-6 + 1e-12
    # On the ground the listener sends at its first attempt.
    assert listener_judged_at(clear) - judged_after_sending <= airtime + 110e-6 + 1e-12


def test_a_listener_does_not_hear_a_signal_before_it_arrives() -> None:
    """The talker goes on the air at 0 and its signal reaches the listener 200 µs later. The
    listener has a packet at 60 µs: nothing has reached it, the medium is clear and it sends
    then. On the ground, where the talker's radiation is heard as it is sent, the listener finds
    the medium busy and waits for the talker to go off the air."""
    airtime = PhyConfig().airtime_s(500, 0)
    judged_after_sending = AIRTIME_S + delay_over(100.0)
    heard = prepared(carrier_sense_scenario(listener_packet_at_s=60e-6))
    heard.step_until(0.05)
    busy = prepared(carrier_sense_scenario(listener_packet_at_s=60e-6, with_constellation=False))
    busy.step_until(0.05)

    sent = listener_judged_at(heard) - judged_after_sending
    assert 60e-6 - 1e-12 <= sent <= 110e-6 + 1e-12
    assert listener_judged_at(busy) - judged_after_sending >= airtime - 1e-12


def test_a_signal_travelling_towards_a_listener_at_the_cut_is_heard_after_the_resume(
    tmp_path: Path,
) -> None:
    """The run is cut 30 µs after the talker went off the air, with its signal between the talker
    and the listener and before the listener's packet has arrived. The resumed run keeps what is
    travelling: the listener hears the signal as it arrives and waits for it, as in the
    uninterrupted run."""
    airtime = PhyConfig().airtime_s(500, 0)
    spec = carrier_sense_scenario(listener_packet_at_s=airtime + 60e-6)
    whole = prepared(spec)
    whole.step_until(0.05)
    cut = prepared(spec)
    cut.step_until(airtime + 30e-6)
    path = tmp_path / "cut.json"
    time_s, sha256 = cut.save_checkpoint(path)

    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, sha256)
    resumed.prepare(compile_satellite_plan(spec), {}, 42)
    resumed.step_until(0.05)

    assert time_s == pytest.approx(airtime + 30e-6)
    assert listener_judged_at(resumed) == pytest.approx(listener_judged_at(whole), abs=1e-12)
    before = cut.collect_results().packet_records
    assert (
        list(resumed.collect_results().packet_records)
        == list(whole.collect_results().packet_records)[len(before) :]
    )


# ---------------------------------------------------------------------------
# The clock of a Control Knob, and of a node leaving service
# ---------------------------------------------------------------------------


def test_a_knob_waiting_for_a_receivers_next_transmission_applies_when_its_reception_ends() -> None:
    """A commit of ``radio.center_freq_hz`` on ``b`` falls due while ``a``'s signal is still
    arriving. It takes effect when ``b`` is free — at the end of the reception, the end of the
    airtime moved by the delay — and not before; on the ground it takes effect at the end of the
    airtime."""
    travelled = prepared(park_link_scenario())
    travelled.apply_knob_commit(
        knob_commit(interface_target("b"), "radio.center_freq_hz", 2.001e9, apply_at_s=0.0005)
    )
    travelled.step_until(0.05)
    immediate = prepared(park_link_scenario(with_constellation=False))
    immediate.apply_knob_commit(
        knob_commit(interface_target("b"), "radio.center_freq_hz", 2.001e9, apply_at_s=0.0005)
    )
    immediate.step_until(0.05)

    (applied,) = events_of(travelled, "knob_commit_applied")
    (at_once,) = events_of(immediate, "knob_commit_applied")
    assert applied.sim_time_s == pytest.approx(AIRTIME_S + delay_over(300.0), abs=1e-12)
    assert applied.payload["waited_for_boundary"] is True
    assert at_once.sim_time_s == pytest.approx(AIRTIME_S, abs=1e-12)


def test_a_signal_already_travelled_is_judged_where_it_arrives_even_if_the_receiver_leaves() -> (
    None
):
    """The gateway is switched off at 2 ms, while the terminal's packet is between the satellite
    and the ground: the signal arrives at a node out of service, and the attempt fails there with
    ``NODE_FAILED``, dated by its arrival."""
    uplink, downlink = bent_pipe_delays_s()
    adapter = prepared(bent_pipe_scenario(propagation="prop.log_distance.v1", uplink_pps=100.0))
    adapter.apply_knob_commit(knob_commit("node:gw", "node.enabled", False, apply_at_s=0.002))
    adapter.step_until(0.05)

    record = uplink_records(adapter)[0]

    assert record.failure_reason is FailureReasonCode.NODE_FAILED
    assert record.sim_time_s == pytest.approx(AIRTIME_S + uplink + downlink, abs=1e-12)


def test_a_packet_is_judged_with_the_channel_it_was_sent_over_not_with_a_knob_applied_since() -> (
    None
):
    """A commit of ``radio.tx_power_dbm`` on the terminal takes effect at the end of its airtime,
    before its packet is judged at the gateway. The packet is judged with the power it was sent
    with."""
    before = prepared(bent_pipe_scenario(propagation="prop.log_distance.v1", uplink_pps=100.0))
    before.step_until(0.05)
    after = prepared(bent_pipe_scenario(propagation="prop.log_distance.v1", uplink_pps=100.0))
    after.apply_knob_commit(
        knob_commit(interface_target("ue"), "radio.tx_power_dbm", 40.0, apply_at_s=0.0005)
    )
    after.step_until(0.05)

    (raised,) = [event for event in events_of(after, "knob_commit_applied")][:1]
    assert raised.sim_time_s == pytest.approx(AIRTIME_S, abs=1e-12)
    assert uplink_records(after)[0].rx_power_dbm == pytest.approx(
        uplink_records(before)[0].rx_power_dbm, abs=1e-9
    )
    assert uplink_records(after)[1].rx_power_dbm == pytest.approx(
        uplink_records(before)[1].rx_power_dbm + 20.0, abs=1e-9
    )


# ---------------------------------------------------------------------------
# Resumed from a checkpoint
# ---------------------------------------------------------------------------


def test_a_run_with_a_signal_in_flight_resumed_from_a_checkpoint_goes_on_as_one_never_interrupted(
    tmp_path: Path,
) -> None:
    """The run is cut at 2 ms, with the terminal's packet between the satellite and the gateway.
    What the resumed run reports from the cut on is what the uninterrupted run reported after it
    had traced as far. Nothing was judged before the cut, so its metrics summary equals the whole
    run's; where packets were judged before the cut, the records and the events are still the
    same, and the means agree to the rounding of floating-point arithmetic."""
    whole = prepared(bent_pipe_scenario(duration_s=0.06, uplink_pps=100.0))
    whole.step_until(0.06)
    cut = prepared(bent_pipe_scenario(duration_s=0.06, uplink_pps=100.0))
    cut.step_until(0.002)
    path = tmp_path / "cut.json"
    time_s, sha256 = cut.save_checkpoint(path)
    assert cut.collect_results().packet_records == ()  # nothing has arrived yet

    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, sha256)
    resumed.prepare(
        compile_satellite_plan(bent_pipe_scenario(duration_s=0.06, uplink_pps=100.0)), {}, 42
    )
    resumed.step_until(0.06)

    before = len(cut.collect_results().packet_records)
    records = resumed.collect_results().packet_records
    assert time_s == pytest.approx(0.002)
    assert all(record.sim_time_s >= 0.002 - 1e-9 for record in records)
    assert list(records) == list(whole.collect_results().packet_records)[before:]
    events = resumed.collect_trace_events()
    assert all(event.sim_time_s >= 0.002 - 1e-9 for event in events)
    assert list(events) == list(whole.collect_trace_events())[len(cut.collect_trace_events()) :]
    assert resumed.collect_results().metrics_summary == whole.collect_results().metrics_summary


def test_no_event_is_scheduled_in_the_past_over_a_pass_of_the_satellite() -> None:
    """Over a pass the range, and so the delay of every signal, changes from one packet to the
    next. The engine refuses to schedule an event before the instant it stands at, so a run that
    reaches its end has scheduled none; and every arrival is traced in its order."""
    adapter = prepared(bent_pipe_scenario(duration_s=300.0, uplink_pps=50.0, downlink_pps=50.0))

    adapter.step_until(300.0)

    arrivals = [event.sim_time_s for event in events_of(adapter, SIGNAL_ARRIVED)]
    assert 100 < len(arrivals) < 4000
    assert arrivals == sorted(arrivals)
    assert uplink_records(adapter)
