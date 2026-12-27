"""The timing of the radio interface in a scenario with satellites, as Release 17 defines it for a
non-terrestrial network (ADR-0015, "The timing of the radio interface"; N4).

Three things are built, and each is held here by what a run makes and not by anything private:

* the timing advance: a terminal that a ``Transparent Payload`` serves transmits its uplink slot
  ``k`` early by the round trip of its path — the terminal's own component over the service link
  and the common one over the feeder link — so that the gateway hears every terminal of a beam in
  the same slot timing, whatever its distance (TS 38.211 clause 4.3.1; TS 38.213 clause 4.2);
* the timing of the schedule and of HARQ: the slot a grant names is ``n + K2 + K_offset``
  (TS 38.214,
  the clause on PUSCH timing), the feedback on a transport block comes back after the round trip,
  and a retransmission waits for it; a terminal holds as many transport blocks in flight as its
  declared HARQ processes (TS 38.214 clauses 5.1 and 6.1; TS 38.331);
* the guard a half-duplex terminal keeps between a reception and a transmission (TS 38.211 clause
  4.3.2, Table 4.3.2-3; TS 38.213 clause 17.2).

Nothing of this exists unless a scenario names a ``Constellation`` and the interface declares it
under ``ntn_timing``: a scenario on the ground gives the results it gave, and a satellite scenario
that declares nothing reads none of the timing. Every figure below is either a number of Release 17
or a function of the geometry, computed in the test from the ephemeris and never taken from the
engine.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pytest
from test_engine_and_golden_phy.support import interface_target, node_target, single_link_scenario
from test_engine_ref_twin.support import prepared as prepared_on_the_ground

from wsim.contracts import ScenarioSpec
from wsim.contracts.enums import FailureReasonCode
from wsim.contracts.errors import (
    CapabilityMismatchError,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, ntn_timing, reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.orbits import satellite_state, slant_range_m
from wsim.engine_ref.physics import SPEED_OF_LIGHT_MPS

from .support import (
    FR1_OFFSET_TC,
    NTN_TIMING,
    SLOT_S,
    TC_S,
    bent_pipe_scenario,
    geostationary_constellation,
    ground_point_of_beam,
    orbiting_constellation,
    satellite_node,
    timed_uplink_scenario,
)
from .test_a_terrestrial_scenario_is_unchanged import digest_of
from .test_satellite_node import compile_satellite_plan, prepared

SIGNAL_ARRIVED = "signal_arrived"
ALLOCATION = "prb_allocation"
#: ``N_TA,offset`` of FR1 in seconds: ``25600·T_c`` (TS 38.211 clause 4.3.1).
NTA_OFFSET_S = FR1_OFFSET_TC * TC_S
#: The guard a half-duplex terminal keeps between a reception and a transmission in FR1:
#: ``N_Rx-Tx·T_c = N_Tx-Rx·T_c = 25600·T_c`` (TS 38.211 Table 4.3.2-3).
GUARD_S = FR1_OFFSET_TC * TC_S
#: The PUSCH preparation and the PDSCH decoding of UE processing capability 1 at 15 kHz, in
#: symbols of the fourteen a slot has (TS 38.214 Tables 6.4-1 and 5.3-1). Ten symbols make ``j``,
#: the least ``K2`` of Table 6.1.2.1.1-2, one slot.
N2_SYMBOLS = 10
SYMBOLS_PER_SLOT = 14
#: Airtime of the 64-byte packet of the scenarios at MCS 0.
AIRTIME_S = PhyConfig().airtime_s(64, 0)
#: The digest of the bent-pipe scenario of N3c — traffic over a ``Transparent Payload`` whose
#: interfaces declare no timing, run for 6.0 s — on the engine after the timing of Release 17 was
#: built. An interface that declares nothing shares the correction of the frame the beams that
#: judge a packet are read in, which the engine of N3c did not have: of the 60 records, 11 are
#: refused with ``LINK_OUTAGE`` at the edge of the pattern of beams, where that engine refused 5.
UNTIMED_BENT_PIPE_DIGEST = "49974046cb6006cf0b33d3d9782613c772f1ca85866a1d410c542423e14eb0ef"


# ---------------------------------------------------------------------------
# Helpers that read a run
# ---------------------------------------------------------------------------


def run(spec: ScenarioSpec, *, constellation: Any = None) -> ReferenceDiscreteEventAdapter:
    adapter = prepared(spec, constellation=constellation)
    adapter.step_until(spec.duration_s)
    return adapter


def records_of(adapter: ReferenceDiscreteEventAdapter) -> list[Any]:
    return list(adapter.collect_results().packet_records)


def events_of(adapter: ReferenceDiscreteEventAdapter, kind: str) -> list[Any]:
    return [event for event in adapter.collect_trace_events() if event.event_kind == kind]


def uplink_grants_of(adapter: ReferenceDiscreteEventAdapter, node_id: str) -> dict[int, int]:
    """The uplink slots granted to ``node_id``, by slot, from the ``prb_allocation`` events of the
    terminal's own interface."""
    grants: dict[int, int] = {}
    for event in events_of(adapter, ALLOCATION):
        payload = event.payload
        if event.target_id == interface_target(node_id) and payload["link_direction"] == "uplink":
            grants[payload["slot_index"]] = grants.get(payload["slot_index"], 0) + 1
    return grants


def transmissions_from(adapter: ReferenceDiscreteEventAdapter, src_node_id: str) -> list[Any]:
    """The ``signal_arrived`` events of the packets ``src_node_id`` sent, in arrival order: each
    carries the departure, the arrival and whether the reception began."""
    sent = {
        record.lineage.transmission_id
        for record in adapter.collect_results().packet_records
        if record.src_node_id == src_node_id
    }
    found = [
        event
        for event in events_of(adapter, SIGNAL_ARRIVED)
        if event.payload["transmission_id"] in sent
    ]
    return sorted(
        found, key=lambda event: (event.payload["arrival_s"], event.payload["transmission_id"])
    )


def slot_of(arrival_s: float) -> int:
    """The slot of the gateway's frame a signal arrives in: the gateway hears a terminal at
    ``N_TA,offset`` before the slot's start."""
    return round((arrival_s + NTA_OFFSET_S) / SLOT_S)


def view_of(adapter: ReferenceDiscreteEventAdapter, node_id: str) -> Any:
    return adapter.snapshot_views([node_target(node_id)])[node_target(node_id)]


def round_trip_at_zenith_s(altitude_m: float) -> float:
    """The round trip of a path over a satellite for two nodes both beneath it."""
    return 4.0 * altitude_m / SPEED_OF_LIGHT_MPS


def k2_of(round_trip_s: float, k_offset: int) -> int:
    """The least ``K2`` of the default set with which a terminal meets its preparation time."""
    return min(
        k2
        for k2 in ntn_timing.DEFAULT_K2_SLOTS
        if (k2 + k_offset) * SLOT_S >= round_trip_s + N2_SYMBOLS / SYMBOLS_PER_SLOT * SLOT_S
    )


# ---------------------------------------------------------------------------
# The sets of Release 17, and the manifest
# ---------------------------------------------------------------------------


def test_the_timing_declares_the_sets_release_17_tabulates() -> None:
    """Every set is the one the specifications print: the scheduling offset and the HARQ timing of
    Release 17 for a non-terrestrial network, and the counts of HARQ processes."""
    assert ntn_timing.K_OFFSET_RANGE_SLOTS == (1, 1023)  # cellSpecificKoffset-r17, TS 38.331
    # dl-DataToUL-ACK, 0 to 15, and dl-DataToUL-ACK-v1700, 16 to 31: the two sets a non-terrestrial
    # network is configured with. dl-DataToUL-ACK-r17, −1 to 127, is for FR2-2 (TS 38.331).
    assert ntn_timing.K1_RANGE_SLOTS == (0, 31)
    assert ntn_timing.K1_MAX_VALUES == 8
    assert ntn_timing.K2_RANGE_SLOTS == (0, 32)
    assert ntn_timing.DEFAULT_K2_SLOTS == (1, 2, 3, 4)  # TS 38.214 Table 6.1.2.1.1-2, j = 1
    assert ntn_timing.HARQ_PROCESS_COUNTS == (2, 4, 6, 10, 12, 16, 32)  # nrofHARQ-Processes*
    assert ntn_timing.DEFAULT_DOWNLINK_PROCESSES == 8  # TS 38.214 clause 5.1
    assert ntn_timing.DEFAULT_UPLINK_PROCESSES == 16  # TS 38.214 clause 6.1
    assert ntn_timing.N_TA_OFFSET_TC == 25600  # TS 38.211 clause 4.3.1, FR1
    assert ntn_timing.RX_TX_TRANSITION_TC == 25600  # TS 38.211 Table 4.3.2-3, FR1
    assert ntn_timing.PDSCH_DECODE_SYMBOLS == 8  # TS 38.214 Table 5.3-1, mu = 0
    assert ntn_timing.PUSCH_PREPARE_SYMBOLS == 10  # TS 38.214 Table 6.4-1, mu = 0
    assert pytest.approx(1.0 / (480e3 * 4096.0)) == ntn_timing.TC_S


def test_the_manifest_declares_the_timing_parameter_and_its_observables() -> None:
    manifest = reference_capability_manifest()
    schemas = {item.primitive_id: item.params_json_schema for item in manifest.primitives}

    for primitive in ("mac.prb_ofdma.v1", "mac.tdma.v1"):
        assert NTN_TIMING in schemas[primitive]["properties"], primitive
    # A carrier-sense interface has no frame to time.
    assert NTN_TIMING not in schemas["mac.csma.v1"]["properties"]
    for name in (
        "satellite_timing_advance_s",
        "satellite_timing_advance_common_s",
        "satellite_timing_advance_specific_s",
        "satellite_timing_advance_residual_s",
        "satellite_k_offset_slots",
        "harq_processes_busy",
        "harq_feedback_wait_s",
    ):
        assert name in manifest.observables, name


# ---------------------------------------------------------------------------
# (1) The timing advance
# ---------------------------------------------------------------------------


def test_an_uplink_with_its_timing_advance_arrives_in_the_slot_its_grant_named() -> None:
    """Two terminals send to the gateway over the satellite: one beneath it and one 80 km north,
    in the outer tier of its beams, whose service link is the longer. Each uplink grant names a
    slot; the signal of either terminal reaches the gateway at the start of that slot less
    ``N_TA,offset·T_c``, although their delays differ: the terminal's own timing advance, computed
    where it stands, brings its uplink into the gateway's frame."""
    adapter = run(
        timed_uplink_scenario(
            terminals={"ue": (0.0, 0.0, 1.5), "ue-far": (0.0, 80_000.0, 1.5)},
            duration_s=0.03,
            terminal_timing={},
        )
    )

    delays: dict[str, float] = {}
    for node_id in ("ue", "ue-far"):
        grants = uplink_grants_of(adapter, node_id)
        assert grants, f"{node_id} was granted no uplink slot"
        transmissions = transmissions_from(adapter, node_id)
        assert transmissions
        for event in transmissions:
            arrival_s = event.payload["arrival_s"]
            slot = slot_of(arrival_s)
            assert slot in grants, f"{node_id}: arrived in slot {slot}, which no grant named"
            # Aligned to the frame of the gateway, to well within a cyclic prefix.
            assert abs(arrival_s - (slot * SLOT_S - NTA_OFFSET_S)) < 1e-7
            delays[node_id] = event.payload["delay_s"]
    # Heard in the same timing although their paths are not of the same length.
    assert delays["ue-far"] - delays["ue"] > 10e-6


def test_the_timing_advance_is_computed_from_the_geometry_and_read_by_a_policy() -> None:
    """The advance of a terminal beneath the satellite is twice its path — the service link and
    the feeder link — over the speed of light, with ``N_TA,offset``: the common component is the
    round trip of the feeder link and the terminal's own that of the service link. A policy reads
    all three, the residual the scenario declares, and the scheduling offset of the beam."""
    adapter = run(timed_uplink_scenario(terminal_timing={}, duration_s=0.01))
    extra = view_of(adapter, "ue").extra

    altitude_m = orbiting_constellation().shells[0].altitude_km * 1e3
    one_way = altitude_m / SPEED_OF_LIGHT_MPS
    # To within a microsecond: the gateway of the scenario stands twenty metres above the park.
    assert extra["satellite_timing_advance_specific_s"]["sat-1"] == pytest.approx(
        2 * one_way, abs=1e-6
    )
    assert extra["satellite_timing_advance_common_s"]["sat-1"] == pytest.approx(
        2 * one_way, abs=1e-6
    )
    assert extra["satellite_timing_advance_s"]["sat-1"] == pytest.approx(
        4 * one_way + NTA_OFFSET_S, abs=2e-6
    )
    assert extra["satellite_timing_advance_residual_s"]["sat-1"] == 0.0
    assert extra["satellite_k_offset_slots"]["sat-1"] == math.ceil(
        round_trip_at_zenith_s(altitude_m) / SLOT_S
    )


def test_a_residual_of_the_timing_advance_moves_the_arrival_by_what_it_is() -> None:
    """What remains of the advance after the terminal's compensation is the scenario's: the
    gateway hears the terminal that much away from its frame."""
    exact = run(timed_uplink_scenario(terminal_timing={}, duration_s=0.02))
    off_by = run(timed_uplink_scenario(terminal_timing={}, duration_s=0.02, residual_s=300e-6))

    def first_arrival(adapter: ReferenceDiscreteEventAdapter) -> float:
        return float(transmissions_from(adapter, "ue")[0].payload["arrival_s"])

    assert first_arrival(off_by) - first_arrival(exact) == pytest.approx(300e-6, abs=1e-9)


# ---------------------------------------------------------------------------
# (2) The timing of the schedule and of HARQ
# ---------------------------------------------------------------------------


def test_a_grant_names_a_slot_after_the_round_trip_and_the_preparation_time() -> None:
    """A packet queued at the terminal at ``t`` reaches the gateway as a request at ``t`` plus the
    delay of the path; the grant is made in the next slot of the gateway and names the uplink slot
    ``n + K2 + K_offset``, where ``K_offset`` covers the round trip at the beam's reference point
    and ``K2`` the terminal's preparation time (TS 38.214, the clause on PUSCH timing)."""
    altitude_m = orbiting_constellation().shells[0].altitude_km * 1e3
    adapter = run(timed_uplink_scenario(terminal_timing={}, duration_s=0.03, uplink_pps=100.0))

    k_offset = math.ceil(round_trip_at_zenith_s(altitude_m) / SLOT_S)
    # The request reaches the gateway over the whole path: the service link and the feeder link.
    grant_slot = math.ceil((2.0 * altitude_m / SPEED_OF_LIGHT_MPS) / SLOT_S - 1e-12)
    assert (
        min(uplink_grants_of(adapter, "ue"))
        == grant_slot + k2_of(round_trip_at_zenith_s(altitude_m), k_offset) + k_offset
    )


def test_a_retransmission_waits_the_number_of_slots_the_offset_declares_and_not_one_less() -> None:
    """A terminal whose every transmission fails retransmits on the same HARQ process. The gateway
    judges the transport block in the slot it arrived in, sends its feedback in the next slot, and
    the retransmission is granted for ``K2 + K_offset`` slots after that: the terminal sends
    nothing on that process before that slot."""
    altitude_m = orbiting_constellation().shells[0].altitude_km * 1e3
    adapter = run(
        timed_uplink_scenario(
            terminal_timing={},
            duration_s=0.06,
            uplink_pps=50.0,
            terminal_tx_power_dbm=-100.0,
        )
    )
    records = [
        record for record in adapter.collect_results().packet_records if record.src_node_id == "ue"
    ]
    assert records
    by_packet: dict[str, dict[int, int]] = {}
    for record in records:
        by_packet.setdefault(record.lineage.flow_packet_id, {})[record.lineage.attempt_id] = (
            slot_of(record.sim_time_s - AIRTIME_S)
        )
    k_offset = math.ceil(round_trip_at_zenith_s(altitude_m) / SLOT_S)
    for attempts in by_packet.values():
        slots = [attempts[attempt] for attempt in sorted(attempts)]
        for earlier, later in zip(slots, slots[1:], strict=False):
            assert (
                later - earlier
                == 1 + k2_of(round_trip_at_zenith_s(altitude_m), k_offset) + k_offset
            )


def test_a_terminal_under_geostationary_and_under_leo_satellites_get_different_offsets() -> None:
    """The same terminal and the same traffic: under a satellite at 600 km its retransmissions
    come ``1 + K2 + K_offset`` slots apart with the ``K_offset`` of that orbit; under a
    geostationary satellite the offset is the one the geostationary round trip needs, within the
    larger range Release 17 keeps for it."""
    low = orbiting_constellation(altitude_km=600.0)
    low_adapter = run(
        timed_uplink_scenario(
            terminal_timing={}, duration_s=0.2, uplink_pps=100.0, terminal_tx_power_dbm=-100.0
        ),
        constellation=low,
    )
    low_offset = view_of(low_adapter, "ue").extra["satellite_k_offset_slots"]["sat-1"]
    assert low_offset == math.ceil(round_trip_at_zenith_s(600e3) / SLOT_S)
    assert low_offset < 32
    low_waits = _retransmission_waits(low_adapter)
    assert low_waits == {1 + k2_of(round_trip_at_zenith_s(600e3), low_offset) + low_offset}

    geo = geostationary_constellation()
    geo_adapter = run(
        timed_uplink_scenario(
            terminal_timing={},
            # Long enough for a retransmission over the geostationary orbit to be judged: its
            # feedback takes five hundred slots to come back and as many to be answered.
            duration_s=1.7,
            uplink_pps=100.0,
            terminal_tx_power_dbm=-100.0,
            ground_origin=ground_point_of_beam(geo, 0),
            satellite=satellite_node(shell_id="equatorial"),
        ).model_copy(update={"constellation_ref": geo.ref}),
        constellation=geo,
    )
    geo_offset = view_of(geo_adapter, "ue").extra["satellite_k_offset_slots"]["sat-1"]
    # The geostationary orbit uses the larger values of Release 17: the round trip over its
    # central beam, whose reference point the preset puts at 45 degrees of elevation, is some
    # 499 ms — TR 38.821 Table 7.1-1 gives 541.46 ms for the worst case of that orbit — so the
    # offset is five hundred slots, where the low orbit needs fewer than ten.
    centre = ground_point_of_beam(geo, 0)
    slant_m = slant_range_m(satellite_state(geo.shells[0], 0, 0, 0.0).position_m, *centre)
    round_trip = 4.0 * slant_m / SPEED_OF_LIGHT_MPS
    assert geo_offset == math.ceil(round_trip / SLOT_S)
    assert 256 <= geo_offset <= 1023
    assert geo_offset > 16 * low_offset
    assert _retransmission_waits(geo_adapter)


def _retransmission_waits(adapter: ReferenceDiscreteEventAdapter) -> set[int]:
    """How many slots apart the consecutive attempts of one packet were judged."""
    by_packet: dict[str, list[int]] = {}
    for record in adapter.collect_results().packet_records:
        if record.src_node_id == "ue":
            by_packet.setdefault(record.lineage.flow_packet_id, []).append(
                slot_of(record.sim_time_s - AIRTIME_S)
            )
    return {
        later - earlier
        for slots in by_packet.values()
        for earlier, later in zip(sorted(slots), sorted(slots)[1:], strict=False)
    }


#: The scheduling offset under which a terminal at 600 km sees a HARQ round trip longer than
#: sixteen slots: the worst case of TR 38.821 Table 7.1-1 for that orbit, 25.77 ms.
LONG_OFFSET_SLOTS = 26


def test_a_harq_ack_timing_of_the_larger_set_for_a_non_terrestrial_network_times_the_downlink() -> (
    None
):
    """``dl-DataToUL-ACK-v1700`` keeps the values 16 to 31 for a non-terrestrial network (TS
    38.331). A gateway that declares no offset but that set acknowledges a downlink block received
    in slot ``r`` in slot ``r + 16 + K_offset``, and repeats a lost one ``K1 + K_offset`` slots
    after that (TS 38.213 clause 9.1.2): twenty-five slots apart at 550 km, where the round trip
    needs eight."""
    adapter = run(
        timed_uplink_scenario(
            terminal_timing={},
            gateway_timing={"k1_slots": [16]},
            duration_s=0.06,
            uplink_pps=0.0,
            downlink_pps=100.0,
            satellite_tx_power_dbm=-100.0,
        )
    )
    by_packet: dict[str, list[float]] = {}
    for event in transmissions_from(adapter, "gw"):
        by_packet.setdefault(event.payload["flow_packet_id"], []).append(
            event.payload["tx_start_s"]
        )
    waits = {
        round((later - earlier) / SLOT_S)
        for starts in by_packet.values()
        for earlier, later in zip(sorted(starts), sorted(starts)[1:], strict=False)
    }
    k_offset = view_of(adapter, "ue").extra["satellite_k_offset_slots"]["sat-1"]
    assert waits == {1 + 16 + k_offset}


def test_the_number_of_processes_in_flight_is_what_the_interface_declares() -> None:
    """The uplink of Release 17 has sixteen HARQ processes, or thirty-two (TS 38.214 clause 6.1).
    With a HARQ round trip of twenty-eight slots, a terminal with a packet every slot and sixteen
    processes sends sixteen transport blocks and then waits for the first to be acknowledged before
    it may send again; with thirty-two it never waits. On the downlink the count is one of
    ``nrofHARQ-ProcessesForPDSCH``: with two processes the gateway sends two and waits."""

    def uplink(processes: int) -> tuple[float, int]:
        adapter = run(
            timed_uplink_scenario(
                terminal_timing={"harq_processes": processes, "k_offset_slots": LONG_OFFSET_SLOTS},
                duration_s=0.1,
                uplink_pps=1000.0,
            )
        )
        record = adapter.collect_results().terminal_service[0]
        return record.uplink_harq_wait_share, len(uplink_grants_of(adapter, "ue"))

    share_of_sixteen, grants_of_sixteen = uplink(16)
    share_of_thirty_two, grants_of_thirty_two = uplink(32)
    assert 0.0 < share_of_sixteen < 1.0
    assert share_of_thirty_two == 0.0
    assert grants_of_thirty_two > grants_of_sixteen

    def downlink(processes: int) -> float:
        adapter = run(
            timed_uplink_scenario(
                terminal_timing={},
                gateway_timing={"harq_processes": processes},
                duration_s=0.1,
                uplink_pps=0.0,
                downlink_pps=1000.0,
            )
        )
        return adapter.collect_results().terminal_service[0].downlink_harq_wait_share

    assert 0.0 < downlink(2) < 1.0
    assert downlink(32) < downlink(2)


def test_with_the_feedback_disabled_the_terminal_does_not_wait_for_it() -> None:
    """Release 17 lets the network switch the feedback off, process by process. A terminal whose
    processes have no feedback sends a transport block in every slot it is granted, and leaves a
    lost one to the retransmission of the radio link control (TR 38.821, the clause on HARQ)."""

    def outcome(feedback_off: bool) -> tuple[float, int]:
        declared: dict[str, Any] = {"k_offset_slots": LONG_OFFSET_SLOTS}
        if feedback_off:
            declared["feedback_disabled_processes"] = list(range(16))
        adapter = run(timed_uplink_scenario(terminal_timing=declared, duration_s=0.1))
        record = adapter.collect_results().terminal_service[0]
        return record.uplink_harq_wait_share, len(uplink_grants_of(adapter, "ue"))

    share_waiting, grants_waiting = outcome(False)
    share_not_waiting, grants_not_waiting = outcome(True)
    assert share_waiting > 0.0
    assert share_not_waiting == 0.0
    assert grants_not_waiting > grants_waiting


def test_a_feedback_disabled_process_repeats_a_lost_transport_block_after_a_round_trip() -> None:
    """With no feedback the terminal does not learn at once that a transport block was lost: the
    radio link control asks for it again after the round trip, and the terminal sends it then
    (TR 38.821 clause 7.2.2)."""
    altitude_m = orbiting_constellation().shells[0].altitude_km * 1e3
    adapter = run(
        timed_uplink_scenario(
            terminal_timing={"feedback_disabled_processes": list(range(16))},
            duration_s=0.06,
            uplink_pps=100.0,
            terminal_tx_power_dbm=-100.0,
        )
    )
    waits = _retransmission_waits(adapter)
    assert waits
    assert min(waits) >= round_trip_at_zenith_s(altitude_m) / SLOT_S


# ---------------------------------------------------------------------------
# (3) The guard between receiving and transmitting
# ---------------------------------------------------------------------------


def test_a_terminal_does_not_transmit_while_a_signal_is_arriving_with_the_gap() -> None:
    """The gateway sends the terminal a packet in every slot and the terminal is granted a slot in
    every slot it has a packet for. Both are on one Radio Interface, which does not transmit and
    receive at once (TS 38.213 clause 17.2): a signal that arrives at the terminal while it
    transmits, or within ``N_Tx-Rx·T_c`` after it stopped, is refused as ``HALF_DUPLEX_BLOCKED``;
    and the terminal does not begin a transmission while a signal arrives, nor within
    ``N_Rx-Tx·T_c`` after one has passed."""
    adapter = run(
        timed_uplink_scenario(
            terminal_timing={}, gateway_timing={}, duration_s=0.05, downlink_pps=1000.0
        )
    )
    arrivals = [
        event
        for event in events_of(adapter, SIGNAL_ARRIVED)
        if event.target_id == interface_target("ue")
    ]
    assert arrivals, "nothing of the gateway reached the terminal"
    records = [
        record
        for record in adapter.collect_results().packet_records
        if record.src_node_id == "gw" and record.dst_node_id == "ue"
    ]
    blocked = [record for record in records if record.failure_reason is not None]
    assert blocked, "the gateway's packets were never refused at the terminal"

    sent = transmissions_from(adapter, "ue")
    assert sent, "the terminal never transmitted"
    starts = [event.payload["tx_start_s"] for event in sent]
    ends = [start + AIRTIME_S for start in starts]
    for event in arrivals:
        begin = event.payload["arrival_s"]
        end = begin + AIRTIME_S
        overlapping = any(
            start < end + GUARD_S and begin < stop + GUARD_S
            for start, stop in zip(starts, ends, strict=False)
        )
        if overlapping:
            assert not event.payload["received"], event.payload
    for event in arrivals:
        if event.payload["received"]:
            end = event.payload["arrival_s"] + AIRTIME_S
            for start in starts:
                if start >= end - 1e-12:
                    assert start >= end + GUARD_S - 1e-9


#: A guard wider than the space the geometry leaves in the scenario of the guard between a
#: reception of the gateway's signal at the terminal and the terminal's next transmission, which
#: is 944.7 µs: with it the rule of each side is what keeps a reception and a transmission apart,
#: and not the spacing alone.
WIDE_GUARD_S = 950e-6


def _half_duplex_run(guard_s: float) -> tuple[list[float], list[tuple[float, bool, str]], Any]:
    """A run where the gateway sends the terminal a packet in every slot and the terminal has one
    for every second slot, the terminal declaring a guard of ``guard_s``: the starts of its
    transmissions, the arrivals of the gateway's signals at it, each with whether it was received
    and the id of its signal, and the adapter, for the records."""
    adapter = run(
        timed_uplink_scenario(
            terminal_timing={"half_duplex_guard_s": guard_s},
            gateway_timing={},
            duration_s=0.05,
            uplink_pps=500.0,
            downlink_pps=1000.0,
        )
    )
    arrivals = sorted(
        (
            event.payload["arrival_s"],
            bool(event.payload["received"]),
            event.payload["transmission_id"],
        )
        for event in events_of(adapter, SIGNAL_ARRIVED)
        if event.target_id == interface_target("ue")
        and event.payload["transmission_id"].startswith("downlink")
    )
    starts = [event.payload["tx_start_s"] for event in transmissions_from(adapter, "ue")]
    return starts, arrivals, adapter


def test_the_guard_declared_is_kept_however_wide_it_is() -> None:
    """The space the geometry leaves between a reception and a transmission is not the guard. A
    terminal that declares a guard wider than that space receives no signal of the gateway that
    reaches it within the guard after it stopped transmitting, and records the packet as
    ``HALF_DUPLEX_BLOCKED`` (TS 38.211 clause 4.3.2); it begins no transmission within the guard
    after a reception ended. The same terminal with no guard receives a signal as close behind a
    transmission and begins a transmission as close behind a reception."""
    wide_starts, wide_arrivals, wide_adapter = _half_duplex_run(WIDE_GUARD_S)
    open_starts, open_arrivals, _ = _half_duplex_run(0.0)
    assert wide_starts and open_starts

    def behind_a_transmission(arrival: float, starts: list[float]) -> bool:
        """Whether a signal reaches the terminal within the wide guard after it stopped
        transmitting."""
        return any(0.0 < arrival - (start + AIRTIME_S) < WIDE_GUARD_S for start in starts)

    # The receiving side.
    close = [
        transmission_id
        for arrival, _, transmission_id in wide_arrivals
        if behind_a_transmission(arrival, wide_starts)
    ]
    assert close, "no signal of the gateway arrived within the guard after a transmission"
    refused = {
        record.lineage.transmission_id
        for record in wide_adapter.collect_results().packet_records
        if record.src_node_id == "gw"
        and record.failure_reason is FailureReasonCode.HALF_DUPLEX_BLOCKED
    }
    assert set(close) <= refused
    assert any(
        received and behind_a_transmission(arrival, open_starts)
        for arrival, received, _ in open_arrivals
    )

    # The transmitting side.
    for starts, arrivals in ((wide_starts, wide_arrivals), (open_starts, open_arrivals)):
        ends = [arrival + AIRTIME_S for arrival, received, _ in arrivals if received]
        inside = [
            start for start in starts if any(end <= start < end + WIDE_GUARD_S for end in ends)
        ]
        if starts is wide_starts:
            assert inside == []
        else:
            assert inside


def test_a_slot_given_up_because_a_signal_is_arriving_counts_as_time_with_a_block_ready() -> None:
    """The measures of the timing count a slot in which the terminal had a transport block ready
    or in flight also when it gave the slot up because a signal was arriving on its interface:
    it is time with a block, and time waited for a feedback only when no HARQ process could carry
    the block. One packet, ready in the slot its grant named, is held by the gateway's signals for
    three slots: its four slots are counted, where the packet sent at once counts one, and none of
    them is waited."""
    alone = run(timed_uplink_scenario(terminal_timing={}, duration_s=0.05, uplink_pps=20.0))
    shared = run(
        timed_uplink_scenario(
            terminal_timing={},
            gateway_timing={},
            duration_s=0.05,
            uplink_pps=20.0,
            downlink_pps=1000.0,
        )
    )
    alone_start = transmissions_from(alone, "ue")[0].payload["tx_start_s"]
    shared_start = transmissions_from(shared, "ue")[0].payload["tx_start_s"]
    # A ready packet goes on the air in the first slot where nothing stops it, so every slot
    # between the two was given up while the packet was ready.
    given_up = round((shared_start - alone_start) / SLOT_S)
    assert given_up >= 1
    assert any(
        event.target_id == interface_target("ue")
        and event.payload["received"]
        and event.payload["arrival_s"] + AIRTIME_S > alone_start
        and event.payload["arrival_s"] < shared_start
        for event in events_of(shared, SIGNAL_ARRIVED)
    ), "no signal of the gateway was received while the packet waited"
    alone_service = alone.collect_results().terminal_service[0]
    shared_service = shared.collect_results().terminal_service[0]
    assert alone_service.uplink_harq_active_s == pytest.approx(SLOT_S)
    assert shared_service.uplink_harq_active_s == pytest.approx((1 + given_up) * SLOT_S)
    assert shared_service.uplink_harq_wait_s == 0.0
    assert shared_service.uplink_harq_wait_share == 0.0


# ---------------------------------------------------------------------------
# (4) A scenario that does not ask for it; determinism; a checkpoint
# ---------------------------------------------------------------------------


def test_a_satellite_scenario_that_declares_no_timing_reads_none_of_the_timing() -> None:
    """An interface that declares nothing is not timed by Release 17: no timing advance is
    observed of it. Its result is held to the digest of six seconds of the bent-pipe scenario,
    which is long enough to reach the edge of the pattern of beams, where the correction of the
    frame the beams are read in shows: the eleven packets refused there are part of what is
    pinned, as the comment on the digest says."""
    adapter = run(bent_pipe_scenario(duration_s=6.0))
    assert digest_of(adapter) == UNTIMED_BENT_PIPE_DIGEST
    refused = [
        record
        for record in records_of(adapter)
        if record.failure_reason is FailureReasonCode.LINK_OUTAGE
    ]
    assert len(refused) == 11
    assert "satellite_timing_advance_s" not in view_of(adapter, "ue").extra


def test_a_scenario_on_the_ground_reads_no_timing_of_the_interface() -> None:
    adapter = prepared_on_the_ground(single_link_scenario())
    adapter.step_until(0.5)
    extra = adapter.snapshot_views([node_target("a")])[node_target("a")].extra
    assert not any(name.startswith("satellite_timing") for name in extra)


def test_the_timing_is_refused_where_no_constellation_is_named() -> None:
    """The timing of the radio interface is a property of a scenario that names a
    ``Constellation``: declared anywhere else, the scenario is refused before any compute."""
    spec = single_link_scenario(
        stack="mac.prb_ofdma.v1", stack_params={"slot_duration_s": SLOT_S, NTN_TIMING: {}}
    )
    with pytest.raises(SemanticValidationError):
        compile_satellite_plan(spec)


@pytest.mark.parametrize(
    "declared",
    [
        {"k_offset_slots": 0},
        {"k_offset_slots": 1024},
        {"harq_processes": 3},
        {"k1_slots": [1, 2, 3, 4, 5, 6, 7, 8, 9]},
        {"k1_slots": [32]},  # above dl-DataToUL-ACK-v1700
        {"k1_slots": [-1]},  # "inapplicable", a value of dl-DataToUL-ACK-r17 for FR2-2
        {"k2_slots": [33]},
        {"feedback_disabled_processes": [32]},
        {"half_duplex_guard_s": -1.0},
        {"no_such_field": 1},
    ],
)
def test_a_declaration_outside_the_sets_of_release_17_is_refused(declared: dict[str, Any]) -> None:
    spec = timed_uplink_scenario(terminal_timing=declared)
    with pytest.raises((SchemaValidationError, CapabilityMismatchError)):
        prepared(spec)


def test_a_timing_declared_on_a_carrier_sense_interface_is_refused() -> None:
    spec = timed_uplink_scenario(terminal_timing={"half_duplex_guard_s": 0.0})
    profiles = spec.model_dump(mode="json")
    profiles["node_profiles"]["terminal"]["interfaces"][0]["protocol_stack"]["type"] = "mac.csma.v1"
    spec = ScenarioSpec.model_validate(profiles)
    with pytest.raises((SchemaValidationError, CapabilityMismatchError)):
        prepared(spec)


def test_two_runs_with_one_seed_give_the_same_results_and_a_resumed_run_the_same_again() -> None:
    spec = timed_uplink_scenario(terminal_timing={"k_offset_slots": 12}, duration_s=0.06)
    first, second = run(spec), run(spec)
    assert digest_of(first) == digest_of(second)

    whole = run(spec)
    split = prepared(spec)
    split.step_until(0.021)
    checkpoint = Path(__file__).parent / "ntn_timing_checkpoint.tmp"
    try:
        split.save_checkpoint(checkpoint)
        digest = hashlib.sha256(checkpoint.read_bytes()).hexdigest()
        resumed = ReferenceDiscreteEventAdapter()
        resumed.load_checkpoint(checkpoint, digest)
        plan = compile_satellite_plan(spec)
        resumed.prepare(plan, {}, 42)
        resumed.step_until(spec.duration_s)
        # A resumed run holds the records and the events it made from the checkpoint on: those are
        # the whole run's from that instant, and its summaries are the whole run's.
        after = 0.021
        assert records_of(resumed) == [
            record for record in records_of(whole) if record.sim_time_s >= after
        ]
        for kind in ("prb_allocation", "signal_arrived"):
            assert events_of(resumed, kind) == [
                event for event in events_of(whole, kind) if event.sim_time_s >= after
            ]
        results, expected = resumed.collect_results(), whole.collect_results()
        assert results.metrics_summary == expected.metrics_summary
        resumed_record, expected_record = results.terminal_service[0], expected.terminal_service[0]
        for name in ("uplink_harq_wait_s", "uplink_harq_wait_share"):
            assert getattr(resumed_record, name) == pytest.approx(getattr(expected_record, name))
    finally:
        checkpoint.unlink(missing_ok=True)


def test_a_resumed_run_with_the_feedback_off_repeats_a_lost_block_after_the_round_trip() -> None:
    """A checkpoint carries whether a block in flight left on a process whose feedback is switched
    off. Without it a resumed run would hold the process for a verdict that never comes and repeat
    the block at once; the run resumed from the checkpoint repeats it after the round trip, as the
    whole run does (TR 38.821 clause 7.2.2)."""
    spec = timed_uplink_scenario(
        terminal_timing={"feedback_disabled_processes": list(range(16)), "k_offset_slots": 12},
        duration_s=0.04,
        uplink_pps=100.0,
        terminal_tx_power_dbm=-100.0,
    )
    whole = run(spec)
    split = prepared(spec)
    split.step_until(0.015)
    checkpoint = Path(__file__).parent / "ntn_timing_feedback_off_checkpoint.tmp"
    try:
        split.save_checkpoint(checkpoint)
        written = json.loads(checkpoint.read_bytes())
        in_flight = [
            tx
            for tx in written["state"]["transmissions"]
            if tx["packet"] is not None and not tx["finished"]
        ]
        assert in_flight, "no block was in flight at the checkpoint"
        assert all(tx["timing"]["feedback_off"] for tx in in_flight)
        resumed = ReferenceDiscreteEventAdapter()
        resumed.load_checkpoint(checkpoint, hashlib.sha256(checkpoint.read_bytes()).hexdigest())
        resumed.prepare(compile_satellite_plan(spec), {}, 42)
        resumed.step_until(spec.duration_s)
        after = 0.015
        assert records_of(resumed) == [
            record for record in records_of(whole) if record.sim_time_s >= after
        ]
        for kind in ("signal_arrived", "arq_retransmission_scheduled"):
            assert events_of(resumed, kind) == [
                event for event in events_of(whole, kind) if event.sim_time_s >= after
            ]
    finally:
        checkpoint.unlink(missing_ok=True)


def test_the_engine_that_times_the_interface_is_a_new_version_and_keeps_a_new_layout_of_state() -> (
    None
):
    """What the engine computes changed for a scenario with satellites — the timing of Release 17
    and the correction of the frame the beams are read in — so a run stored before and a run
    stored after must not share an engine image digest, which names the adapter's version; and the
    state a checkpoint keeps gained the timing, so its layout is a new one."""
    from wsim.engine_ref.capability import ADAPTER_VERSION
    from wsim.engine_ref.checkpoint_state import STATE_FORMAT

    assert ADAPTER_VERSION == "1.3.0"
    assert STATE_FORMAT == "wsim.engine_ref.world/4"


def test_a_checkpoint_written_in_another_layout_is_refused() -> None:
    """A checkpoint whose state is written in the layout before the timing of Release 17,
    ``wsim.engine_ref.world/3``, is refused before any of it is read into a world."""
    from wsim.engine_ref.checkpoint_state import STATE_FORMAT

    whole = prepared(timed_uplink_scenario(terminal_timing={"k_offset_slots": 12}, duration_s=0.03))
    whole.step_until(0.012)
    checkpoint = Path(__file__).parent / "ntn_timing_layout.tmp"
    try:
        whole.save_checkpoint(checkpoint)
        document = json.loads(checkpoint.read_bytes())
        assert document["state"]["format"] == STATE_FORMAT
        document["state"]["format"] = "wsim.engine_ref.world/3"
        data = json.dumps(document).encode()
        checkpoint.write_bytes(data)
        resumed = ReferenceDiscreteEventAdapter()
        with pytest.raises(SchemaValidationError, match=r"wsim\.engine_ref\.world/3"):
            resumed.load_checkpoint(checkpoint, hashlib.sha256(data).hexdigest())
    finally:
        checkpoint.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# A declaration that cannot time a block over the path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("terminal_timing", "gateway_timing"),
    [
        ({}, {"k_offset_slots": 1, "k1_slots": [0]}),
        ({"k_offset_slots": 1, "k2_slots": [0]}, {}),
        ({}, {"k_offset_slots": 1}),
        ({"k_offset_slots": 1}, {}),
    ],
)
def test_a_declaration_too_small_for_the_round_trip_of_the_orbit_is_refused(
    terminal_timing: dict[str, Any], gateway_timing: dict[str, Any]
) -> None:
    """A declaration inside the sets of Release 17 can be too small for the path. With the
    scheduling offset at one slot, neither the HARQ-ACK timing nor the PUSCH timing lets a terminal
    of a beam at 550 km meet its processing time over the round trip (TS 38.214 Tables 5.3-1 and
    6.4-1), so no grant could name a slot for its block. The world refuses the scenario when it is
    built and names the orbit; before, a downlink stopped on an assertion and an uplink sent
    nothing and recorded nothing."""
    spec = timed_uplink_scenario(
        terminal_timing=terminal_timing,
        gateway_timing=gateway_timing,
        duration_s=0.03,
        uplink_pps=100.0,
        downlink_pps=100.0,
    )
    with pytest.raises(SchemaValidationError, match="satellite 'sat-1' at 550 km") as refused:
        prepared(spec)
    assert refused.value.details["parameter"] == "ntn_timing.k_offset_slots"


def test_the_least_declaration_that_covers_the_round_trip_carries_traffic_both_ways() -> None:
    """Eight slots of scheduling offset with one of HARQ-ACK timing and one of PUSCH timing is the
    least that covers the round trip at 550 km with the processing times, and it is accepted."""
    adapter = run(
        timed_uplink_scenario(
            terminal_timing={"k_offset_slots": 8, "k1_slots": [1], "k2_slots": [1]},
            gateway_timing={"k_offset_slots": 8, "k1_slots": [1]},
            duration_s=0.05,
            uplink_pps=100.0,
            downlink_pps=100.0,
        )
    )
    delivered = [record for record in records_of(adapter) if record.delivered_hop]
    assert {record.src_node_id for record in delivered} == {"ue", "gw"}


# ---------------------------------------------------------------------------
# A terminal that transmits in slots of its own
# ---------------------------------------------------------------------------


def test_a_slotted_terminal_keeps_the_timing_advance_and_the_harq_wait() -> None:
    """A terminal with ``mac.tdma.v1``, one slot of a millisecond granted in advance, keeps the
    timing of Release 17 as a scheduled one does: its slot ``k`` leaves early by the round trip
    of its path and reaches the gateway at the start of slot ``k`` less ``N_TA,offset``; a
    transport block occupies its HARQ process until its feedback could come back; and with a HARQ
    round trip longer than sixteen slots the terminal waits, where a scheduled terminal waits the
    same. Its opportunity to transmit, at which it sends nothing because the slot of its grant
    has not come, arms the next slot and not the slot it stands in, so the run ends."""
    spec = timed_uplink_scenario(
        terminal_timing={"k_offset_slots": LONG_OFFSET_SLOTS},
        duration_s=0.1,
        terminal_slotted=True,
    )
    adapter = run(spec)
    transmissions = transmissions_from(adapter, "ue")
    assert transmissions
    for event in transmissions:
        arrival_s = event.payload["arrival_s"]
        assert abs(arrival_s - (slot_of(arrival_s) * SLOT_S - NTA_OFFSET_S)) < 1e-7
    record = adapter.collect_results().terminal_service[0]
    scheduled = (
        run(
            timed_uplink_scenario(
                terminal_timing={"k_offset_slots": LONG_OFFSET_SLOTS}, duration_s=0.1
            )
        )
        .collect_results()
        .terminal_service[0]
    )
    assert record.packets_delivered == pytest.approx(scheduled.packets_delivered, rel=0.05)
    assert record.uplink_harq_wait_share == pytest.approx(
        scheduled.uplink_harq_wait_share, abs=0.05
    )
