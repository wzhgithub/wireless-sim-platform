"""What a run says of its stations' resources and of its handovers (seams S3 and S4).

The owner asked for two measures beside a station's windowed playback (Q38): the ``Resource
Utilisation`` it already had, counted over a whole run, and a ``Carrying Efficiency`` — the
payload a station delivered divided by the ``Physical Resource Block`` s it was granted — and for
the count of a run's ``Cell Handover`` s (Q24). Both are folded with the run's traces by
``wsim.twin.replay``, reported by the window analyzer, and read by the console over one route of
the gateway. Their numbers are checked here on a scene small enough to count by hand.
"""

from __future__ import annotations

from pathlib import Path
from statistics import fmean
from typing import Any

import pytest
import test_engine_and_golden_phy.support as engine_support
from fastapi.testclient import TestClient
from test_engine_ref_twin.support import access_profile, two_cell_scenario
from test_gateway_and_cli.support import ScenarioBuilder, model

from plugins_examples.twin_window_analyzer import REPORT_SCHEMA, TwinWindowAnalyzer
from wsim.contracts import LinkRole, NodeRole, TrafficFlowSpec
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.twin.replay import DEFAULT_WINDOW_MS, TwinReplayService, read_run_traces

from .support import wait_for_job

#: The blocks of one slot and the length of a slot in the scene counted by hand.
BLOCKS_PER_SLOT = 50
SLOT_S = 0.001
#: One packet of the scene: sixteen bytes, in the second modulation and coding scheme, take
#: 0.256 ms of the 1 ms slot, so each is granted 13 of the 50 blocks.
PACKET_BYTES = 16
PACKET_MCS = 1
BLOCKS_PER_PACKET = 13
#: How long the scene runs and how many packets a second its station is offered: one in every slot.
DURATION_S = 0.3
RATE_PPS = 1000.0
SLOTS = int(round(DURATION_S / SLOT_S))
#: Each packet arrives with the slot that grants it, and each grant's transmission ends within
#: its slot, so every slot grants exactly one packet and every packet is delivered.
GRANTED = SLOTS * BLOCKS_PER_PACKET
AVAILABLE = SLOTS * BLOCKS_PER_SLOT
DELIVERED_BYTES = SLOTS * PACKET_BYTES

#: The two-cell scene of the engine's tests, driven so that its terminal is handed over once.
HANDOVER_DURATION_S = 2.6
HANDOVER_SPEED_MPS = 80.0


def counted_scenario(*, reply_pps: float | None = None) -> Any:
    """One base station scheduling its downlink in slots of 50 blocks, offered one 16-byte packet
    for one terminal in every slot. With ``reply_pps``, the terminal answers by TDMA with a packet
    of 16 bytes in every frame of 10 ms, sent in a slot of its own that no grant of the station
    overlaps: in blocks that are the terminal's and not the station's."""
    builder = ScenarioBuilder("counted-cell", duration_s=DURATION_S)
    builder.with_profiles(
        access_profile(
            "station",
            NodeRole.GATEWAY,
            stack="mac.prb_ofdma.v1",
            stack_params={"total_prbs": BLOCKS_PER_SLOT, "slot_duration_s": SLOT_S},
        ),
        access_profile(
            "terminal",
            stack_params={"frame_duration_s": 0.01, "slots_per_frame": 20, "tx_slots": [1]},
        ),
    )
    builder.with_node("bs", "station", position=(0.0, 0.0, 10.0))
    builder.with_node("ue", "terminal", position=(30.0, 0.0, 1.5))
    builder.with_link("bs", "ue")
    builder.flows["down"] = TrafficFlowSpec(
        flow_id="down",
        src_node_id="bs",
        dst_node_id="ue",
        model=model("traffic.cbr.v1", rate_pps=RATE_PPS),
        start_s=0.0,
        stop_s=DURATION_S,
        packet_size_bytes=PACKET_BYTES,
        mcs=PACKET_MCS,
    )
    if reply_pps is not None:
        builder.with_link("ue", "bs")
        builder.flows["up"] = TrafficFlowSpec(
            flow_id="up",
            src_node_id="ue",
            dst_node_id="bs",
            model=model("traffic.cbr.v1", rate_pps=reply_pps),
            start_s=0.0,
            stop_s=DURATION_S,
            packet_size_bytes=PACKET_BYTES,
            mcs=PACKET_MCS,
        )
    return builder.build()


def make_run(store: SqliteArtifactStore, scenario: Any) -> Any:
    executor = RunExecutor(engine_factory=lambda: ReferenceDiscreteEventAdapter())
    return executor.run_scenario(scenario, store)


def folded_of(store: SqliteArtifactStore, manifest: Any) -> Any:
    return TwinReplayService(store).aggregate(
        manifest.run_id, manifest, window_ms=DEFAULT_WINDOW_MS
    )


def resources_of(store: SqliteArtifactStore, manifest: Any) -> dict[str, Any]:
    return {station.node_id: station for station in folded_of(store, manifest).resources()}


@pytest.fixture
def counted_run(store: SqliteArtifactStore) -> Any:
    return make_run(store, counted_scenario())


# -- what the folding of a run carries ---------------------------------------------------------


def test_a_station_is_granted_what_a_hand_counting_says_and_carries_what_its_packets_weigh(
    store: SqliteArtifactStore, counted_run: Any
) -> None:
    """The station is granted 300 x 13 blocks of the 300 x 50 it had, and delivers 300 packets of
    16 bytes with them; its carrying efficiency is the one divided by the other, which is the
    bytes of a packet over the blocks of its grant."""
    (station,) = resources_of(store, counted_run).values()

    assert station.prb_granted == GRANTED == 3900
    assert station.prb_available == AVAILABLE == 15000
    assert station.resource_utilisation == pytest.approx(GRANTED / AVAILABLE)
    assert station.payload_delivered_bytes == DELIVERED_BYTES == 4800
    assert station.carrying_efficiency_bytes_per_prb == pytest.approx(DELIVERED_BYTES / GRANTED)


def test_a_station_that_schedules_only_its_own_queue_carries_what_it_sent_and_not_what_it_was_sent(
    store: SqliteArtifactStore,
) -> None:
    """A station with ``mac.prb_ofdma.v1``, the scheduler that existed before any station granted
    an uplink, sends its terminal a 16-byte packet in every slot, and the terminal answers with one
    packet of 16 bytes in every frame of 10 ms, by TDMA. The station is granted the same 3,900
    blocks, and its payload is what it sent that arrived, the 4,800 bytes the scene gave before:
    the 480 bytes its terminal sent it arrived too, but used none of the station's blocks, and are
    not divided by them."""
    manifest = make_run(store, counted_scenario(reply_pps=100.0))

    (station,) = resources_of(store, manifest).values()
    assert (station.prb_granted, station.prb_available) == (GRANTED, AVAILABLE)
    assert station.payload_delivered_bytes == DELIVERED_BYTES == 4800
    assert station.carrying_efficiency_bytes_per_prb == pytest.approx(DELIVERED_BYTES / GRANTED)
    # The terminal's answer did arrive at the station, and the playback counts it as what the
    # station was sent: one window in three, ten packets of 16 bytes in each.
    frames = (
        TwinReplayService(store)
        .get_playback_frames(manifest.run_id, manifest, from_idx=0, limit=1000, window_ms=100)
        .frames
    )
    assert [frame.stations[0].uplink_throughput_mbps for frame in frames] == pytest.approx(
        [10 * PACKET_BYTES * 8 / 1e6 / 0.1] * 3
    )


def test_the_utilisation_of_a_whole_run_is_the_mean_of_its_windows_when_no_window_is_cut_short(
    store: SqliteArtifactStore, counted_run: Any
) -> None:
    """The utilisation over the run is the share of the run's blocks that were granted, as each
    window's is the share of that window's: one definition over two lengths of time. The run here
    is a whole number of windows of one length, 0.3 s in three of 100 ms, and only then is the
    mean of the windows the run's own share. A run that ends inside a window leaves a shorter
    last one, which is measured against a whole window's blocks."""
    service = TwinReplayService(store)
    (station,) = folded_of(store, counted_run).resources()
    frames = service.get_playback_frames(
        counted_run.run_id, counted_run, from_idx=0, limit=1000, window_ms=DEFAULT_WINDOW_MS
    ).frames

    # The run ends on the edge of its third window: no window of it is cut short.
    assert round(DURATION_S * 1000) == 3 * DEFAULT_WINDOW_MS
    assert [frame.window_index for frame in frames] == list(range(3))
    # Every window of 100 ms holds 100 slots, each granting 13 of its 50 blocks.
    assert [frame.stations[0].prb_utilization for frame in frames] == pytest.approx([0.26] * 3)
    assert fmean(frame.stations[0].prb_utilization for frame in frames) == pytest.approx(
        station.resource_utilisation
    )


def test_a_station_that_grants_no_blocks_carries_nothing_and_has_no_carrying_efficiency(
    store: SqliteArtifactStore,
) -> None:
    """A station whose access is not scheduled in blocks grants none, and then there is nothing to
    divide a payload by: its carrying efficiency is absent, never a number made up."""
    builder = ScenarioBuilder("unscheduled-cell", duration_s=0.2)
    builder.with_profiles(access_profile("station", NodeRole.GATEWAY), access_profile("terminal"))
    builder.with_node("bs", "station", position=(0.0, 0.0, 10.0))
    builder.with_node("ue", "terminal", position=(30.0, 0.0, 1.5))
    builder.with_link("ue", "bs")
    builder.with_flow("up", "ue", "bs", rate_pps=100.0)
    manifest = make_run(store, builder.build())

    (station,) = resources_of(store, manifest).values()

    assert (station.prb_granted, station.prb_available) == (0, 0)
    assert station.resource_utilisation == 0.0
    assert station.carrying_efficiency_bytes_per_prb is None


# -- what the analyzer and the gateway answer ----------------------------------------------------


def test_the_window_analyzer_reports_each_station_s_resources_and_the_run_s_handovers(
    store: SqliteArtifactStore, counted_run: Any
) -> None:
    report = TwinWindowAnalyzer().analyze(counted_run, Path(store.root))

    assert report["schema"] == REPORT_SCHEMA
    (station,) = report["stations"]
    assert station["node_id"] == "bs"
    assert station["prb_granted"] == GRANTED and station["prb_available"] == AVAILABLE
    assert station["resource_utilisation"] == pytest.approx(GRANTED / AVAILABLE)
    assert station["payload_delivered_bytes"] == DELIVERED_BYTES
    assert station["carrying_efficiency_bytes_per_prb"] == pytest.approx(DELIVERED_BYTES / GRANTED)
    assert report["totals"]["handovers"] == 0


def run_over_gateway(client: TestClient, scenario: Any) -> str:
    """Submit ``scenario`` as one run and return the id of the run it made."""
    queued = client.post(
        "/api/v1/jobs",
        json={"job_kind": "single_run", "scenario": scenario.model_dump(mode="json")},
    )
    assert queued.status_code == 201, queued.text
    job = wait_for_job(client, str(queued.json()["job_id"]))
    assert job["status"] == "succeeded", job
    return str(job["result"]["run_id"])


def test_a_run_s_resources_are_read_over_one_route_of_the_gateway(
    as_alice: TestClient, as_bob: TestClient
) -> None:
    run_id = run_over_gateway(as_alice, counted_scenario())

    answered = as_alice.get(f"/api/v1/twin/runs/{run_id}/resources")

    assert answered.status_code == 200, answered.text
    body = answered.json()
    assert body["run_id"] == run_id and body["handover_count"] == 0
    (station,) = body["stations"]
    assert station["node_id"] == "bs"
    assert station["prb_granted"] == GRANTED and station["prb_available"] == AVAILABLE
    assert station["resource_utilisation"] == pytest.approx(GRANTED / AVAILABLE)
    assert station["payload_delivered_bytes"] == DELIVERED_BYTES
    assert station["carrying_efficiency_bytes_per_prb"] == pytest.approx(DELIVERED_BYTES / GRANTED)

    # Another user's run is not found, as on every route of the twin; nor is a run there is not.
    assert as_bob.get(f"/api/v1/twin/runs/{run_id}/resources").status_code == 404
    assert as_alice.get("/api/v1/twin/runs/run-nowhere/resources").status_code == 404


def test_the_route_counts_the_handovers_of_a_run(
    as_alice: TestClient, store: SqliteArtifactStore
) -> None:
    scenario = two_cell_scenario(duration_s=HANDOVER_DURATION_S, speed_mps=HANDOVER_SPEED_MPS)
    run_id = run_over_gateway(as_alice, scenario)

    body = as_alice.get(f"/api/v1/twin/runs/{run_id}/resources")

    assert body.status_code == 200, body.text
    # The terminal is handed from one cell to the other once, as the engine traced it.
    traced = [
        event
        for event in read_run_traces(store.get_run_manifest(run_id), store).events
        if event.event_kind == "handover"
    ]
    assert len(traced) == 1
    assert body.json()["handover_count"] == len(traced) == 1


# -- a station that grants the uplink ----------------------------------------------------------


#: A packet of the granted cell: 64 bytes at MCS 0 are on the air for 0.704 ms, 36 of the 50
#: blocks of a 1 ms slot, so the station grants one packet in each of the 300 slots of the run.
GRANTING_BLOCKS_PER_PACKET = 36
GRANTING_PACKET_BYTES = 64
GRANTING = SLOTS * GRANTING_BLOCKS_PER_PACKET
GRANTING_PAYLOAD = SLOTS * GRANTING_PACKET_BYTES


def granted_scenario() -> Any:
    """One base station granting its uplink in slots of 50 blocks, to a terminal that sends it one
    64-byte packet in every slot; the station sends nothing down to it."""
    builder = ScenarioBuilder("granted-cell", duration_s=DURATION_S)
    builder.with_profiles(
        access_profile(
            "station",
            NodeRole.GATEWAY,
            stack="mac.ul_grant.v1",
            stack_params={"total_prbs": BLOCKS_PER_SLOT, "slot_duration_s": SLOT_S},
        ),
        access_profile("terminal", stack="mac.ul_grant.v1", stack_params={}),
    )
    builder.with_node("bs", "station", position=(0.0, 0.0, 10.0))
    builder.with_node("ue", "terminal", position=(30.0, 0.0, 1.5))
    builder.with_link("ue", "bs")
    builder.flows["up"] = TrafficFlowSpec(
        flow_id="up",
        src_node_id="ue",
        dst_node_id="bs",
        model=model("traffic.cbr.v1", rate_pps=RATE_PPS),
        start_s=0.0,
        stop_s=DURATION_S,
        packet_size_bytes=GRANTING_PACKET_BYTES,
        mcs=0,
    )
    return builder.build()


@pytest.fixture
def granted_run(store: SqliteArtifactStore) -> Any:
    return make_run(store, granted_scenario())


def test_a_station_that_grants_the_uplink_is_measured_by_what_its_terminals_sent_it(
    store: SqliteArtifactStore, granted_run: Any
) -> None:
    """The station sends nothing itself. It is granted 300 x 36 of its 300 x 50 blocks, and the
    payload it delivered is the uplink its terminal sent on them, 300 packets of 64 bytes: its
    ``Carrying Efficiency`` is that payload over the blocks it granted."""
    (station,) = resources_of(store, granted_run).values()

    assert (station.prb_granted, station.prb_available) == (GRANTING, AVAILABLE)
    assert station.prb_granted == 10800 and station.prb_available == 15000
    assert station.resource_utilisation == pytest.approx(GRANTING / AVAILABLE)
    assert station.payload_delivered_bytes == GRANTING_PAYLOAD == 19200
    assert station.carrying_efficiency_bytes_per_prb == pytest.approx(GRANTING_PAYLOAD / GRANTING)
    # Each window of 100 ms holds 100 slots, each granting 36 of its 50 blocks.
    frames = (
        TwinReplayService(store)
        .get_playback_frames(
            granted_run.run_id, granted_run, from_idx=0, limit=1000, window_ms=DEFAULT_WINDOW_MS
        )
        .frames
    )
    assert [frame.stations[0].prb_utilization for frame in frames] == pytest.approx([0.72] * 3)


def test_the_analyzer_reports_a_granting_station_s_resources(
    store: SqliteArtifactStore, granted_run: Any
) -> None:
    report = TwinWindowAnalyzer().analyze(granted_run, Path(store.root))
    (station,) = report["stations"]
    assert station["prb_granted"] == GRANTING and station["prb_available"] == AVAILABLE
    assert station["payload_delivered_bytes"] == GRANTING_PAYLOAD
    assert station["carrying_efficiency_bytes_per_prb"] == pytest.approx(
        GRANTING_PAYLOAD / GRANTING
    )


def test_the_gateway_carries_a_granting_station_s_resources(as_alice: TestClient) -> None:
    run_id = run_over_gateway(as_alice, granted_scenario())

    body = as_alice.get(f"/api/v1/twin/runs/{run_id}/resources").json()
    (station,) = body["stations"]
    assert station["node_id"] == "bs" and body["handover_count"] == 0
    assert (station["prb_granted"], station["prb_available"]) == (GRANTING, AVAILABLE)
    assert station["resource_utilisation"] == pytest.approx(GRANTING / AVAILABLE)
    assert station["payload_delivered_bytes"] == GRANTING_PAYLOAD
    assert station["carrying_efficiency_bytes_per_prb"] == pytest.approx(
        GRANTING_PAYLOAD / GRANTING
    )


# -- a granting station that hands the uplink on ---------------------------------------------


#: The band of the backhaul of the relaying cell, apart from the access band.
BACKHAUL_BAND = (5.8e9, 20e6)
#: A backhaul frame of one slot of 1 ms: a packet of 64 bytes at MCS 0 is on the air for 0.704 ms
#: of the slot.
BACKHAUL_FRAME = {"frame_duration_s": 0.001, "slots_per_frame": 1}


def relaying_scenario(*, backhaul_sends: bool) -> Any:
    """A terminal sending the core a 64-byte packet in every slot through a station that grants
    the uplink, which hands what it is handed to the core over a backhaul of its own on another
    band. The backhaul sends in a slot of its own when ``backhaul_sends``, and in none when not,
    so that nothing the station is handed can be handed on."""
    builder = engine_support.ScenarioBuilder("relaying-cell", duration_s=DURATION_S)
    builder.with_profiles(
        engine_support.profile(
            "station",
            NodeRole.GATEWAY,
            *access_profile(
                "station",
                NodeRole.GATEWAY,
                stack="mac.ul_grant.v1",
                stack_params={"total_prbs": BLOCKS_PER_SLOT, "slot_duration_s": SLOT_S},
            ).interfaces,
            engine_support.interface(
                "rf1",
                BACKHAUL_BAND,
                stack_params={**BACKHAUL_FRAME, "tx_slots": [0] if backhaul_sends else []},
            ),
        ),
        access_profile("terminal", stack="mac.ul_grant.v1", stack_params={}),
        engine_support.profile(
            "core",
            NodeRole.GATEWAY,
            engine_support.interface(
                "rf0", BACKHAUL_BAND, stack_params={**BACKHAUL_FRAME, "tx_slots": []}
            ),
        ),
    )
    builder.with_node("bs", "station", position=(0.0, 0.0, 10.0))
    builder.with_node("ue", "terminal", position=(30.0, 0.0, 1.5))
    # Near enough that every packet of the backhaul arrives: at 100 m one in four fails its CRC.
    builder.with_node("core", "core", position=(0.0, 30.0, 10.0))
    builder.with_link("ue", "rf0", "bs", "rf0", link_id="ue-bs")
    builder.with_link("bs", "rf1", "core", "rf0", link_id="bs-core", role=LinkRole.BACKBONE)
    builder.with_flow(
        "up", "ue", "core", rate_pps=RATE_PPS, packet_size_bytes=GRANTING_PACKET_BYTES, mcs=0
    )
    return builder.build()


def granted_uplink_that_arrived(store: SqliteArtifactStore, manifest: Any) -> int:
    """How many packets the terminal of the relaying cell got through to its station."""
    return sum(
        record.delivered_hop
        for record in read_run_traces(manifest, store).records
        if record.src_node_id == "ue" and record.dst_node_id == "bs"
    )


def test_a_granting_station_carries_the_uplink_it_handed_on_and_not_what_stopped_at_it(
    store: SqliteArtifactStore,
) -> None:
    """The payload a station that grants the uplink carried is what its terminals sent it and it
    handed on. A terminal sends the core a packet in every slot through the station, and the
    station hands each one to the core over its backhaul, one slot later: by the end of the run it
    has handed on 299 of the 300 packets, the last being still at the station at the final instant.
    Its payload is those 299 packets of 64 bytes, and its ``Carrying Efficiency`` that over the
    10,800 blocks it granted. With a backhaul that sends nothing, the same 300 grants arrive at
    the station but none of them is handed on: the station carries nothing, and its carrying
    efficiency is zero, not the bytes that stopped at it."""
    handed_on = make_run(store, relaying_scenario(backhaul_sends=True))
    stopped = make_run(store, relaying_scenario(backhaul_sends=False))
    assert granted_uplink_that_arrived(store, handed_on) == SLOTS
    assert granted_uplink_that_arrived(store, stopped) == SLOTS

    station = resources_of(store, handed_on)["bs"]
    assert (station.prb_granted, station.prb_available) == (GRANTING, AVAILABLE)
    handed_payload = (SLOTS - 1) * GRANTING_PACKET_BYTES
    assert station.payload_delivered_bytes == handed_payload == 19136
    assert station.carrying_efficiency_bytes_per_prb == pytest.approx(handed_payload / GRANTING)

    station = resources_of(store, stopped)["bs"]
    assert (station.prb_granted, station.prb_available) == (GRANTING, AVAILABLE)
    assert station.payload_delivered_bytes == 0
    assert station.carrying_efficiency_bytes_per_prb == 0.0
