"""A run folded into windows and read in three tiers (seam S3): the metadata, paged frames, and
the detail of one node in one window — on runs the reference engine really made."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from test_engine_ref_twin.support import access_profile, two_cell_scenario
from test_gateway_and_cli.support import model, plain_link

from plugins_examples import TWIN_WINDOW_ANALYZER, official_manifests, twin_window_analyzer_manifest
from plugins_examples.twin_window_analyzer import REPORT_SCHEMA, TwinWindowAnalyzer
from wsim.contracts import NodeRole, TrafficFlowSpec
from wsim.contracts.enums import EngineBackendKind
from wsim.contracts.protocols import ArtifactStore
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.scheduler import RunExecutor, official_plugins
from wsim.store import SqliteArtifactStore
from wsim.twin.replay import AggregationCache, TwinReplayService, read_run_traces

#: A two-cell run: a terminal drives from one cell into the other and the A3 policy hands it over.
#: At 80 m/s it passes the midpoint at 1.25 s, and the handover follows a second of travel later.
HANDOVER_DURATION_S = 2.6
HANDOVER_SPEED_MPS = 80.0


def _measured(values: Iterable[float | None]) -> list[float]:
    """The readings that exist: a window these tests read has one for every record."""
    return [value for value in values if value is not None]


def prb_scenario(duration_s: float = 0.6) -> Any:
    """One base station and one terminal on ``mac.prb_ofdma.v1``, with a flow each way."""
    from test_gateway_and_cli.support import ScenarioBuilder

    slot = {"total_prbs": 50, "slot_duration_s": 0.001}
    builder = ScenarioBuilder("prb-cell", duration_s=duration_s)
    builder.with_profiles(
        access_profile("cell", NodeRole.GATEWAY, stack="mac.prb_ofdma.v1", stack_params=slot),
        access_profile("phone", NodeRole.TERMINAL, stack="mac.prb_ofdma.v1", stack_params=slot),
    )
    builder.with_node("bs", "cell", (0.0, 0.0, 10.0))
    builder.with_node("ue", "phone", (30.0, 0.0, 1.5))
    builder.with_link("ue", "bs")
    builder.with_link("bs", "ue")
    builder.flows["up"] = TrafficFlowSpec(
        flow_id="up",
        src_node_id="ue",
        dst_node_id="bs",
        model=model("traffic.cbr.v1", rate_pps=200.0),
        start_s=0.0,
        stop_s=duration_s,
        packet_size_bytes=64,
        mcs=0,
    )
    builder.flows["down"] = TrafficFlowSpec(
        flow_id="down",
        src_node_id="bs",
        dst_node_id="ue",
        model=model("traffic.cbr.v1", rate_pps=100.0),
        start_s=0.0,
        stop_s=duration_s,
        packet_size_bytes=128,
        mcs=0,
    )
    return builder.build()


def make_run(store: SqliteArtifactStore, scenario: Any, **engine: Any) -> Any:
    """Execute ``scenario`` on the reference engine, built with ``engine``'s options."""
    return RunExecutor(engine_factory=lambda: ReferenceDiscreteEventAdapter(**engine)).run_scenario(
        scenario, store
    )


@pytest.fixture
def handover_run(store: SqliteArtifactStore) -> Any:
    return make_run(
        store,
        two_cell_scenario(duration_s=HANDOVER_DURATION_S, speed_mps=HANDOVER_SPEED_MPS),
        measurement_interval_s=0.25,
    )


@pytest.fixture
def prb_run(store: SqliteArtifactStore) -> Any:
    return make_run(store, prb_scenario())


class CountingStore:
    """A store that counts how often a run's traces and plan are read."""

    def __init__(self, inner: ArtifactStore) -> None:
        self._inner = inner
        self.reads = 0

    def get_build_plan(self, build_plan_digest: str) -> Any:
        self.reads += 1
        return self._inner.get_build_plan(build_plan_digest)

    def verify_file_sha256(self, uri: str, expected_sha256: str) -> Path:
        self.reads += 1
        return self._inner.verify_file_sha256(uri, expected_sha256)


# --------------------------------------------------------------------------
# Tier 1: the metadata
# --------------------------------------------------------------------------


def test_the_metadata_gives_the_shape_of_the_run_and_its_cast(
    store: SqliteArtifactStore, handover_run: Any
) -> None:
    meta = TwinReplayService(store).get_playback_meta(handover_run.run_id, handover_run)

    assert meta.run_id == handover_run.run_id and meta.scenario_id == "two-cell"
    assert meta.duration_s == HANDOVER_DURATION_S
    assert (meta.window_ms, meta.frame_count) == (100, 26)
    assert meta.engine_backend is EngineBackendKind.PYTHON_REF
    assert meta.confidence_level is handover_run.confidence_level
    assert [(node.node_id, node.role) for node in meta.nodes] == [
        ("bs1", NodeRole.RELAY),
        ("bs2", NodeRole.RELAY),
        ("g0", NodeRole.GATEWAY),
        ("ue", NodeRole.TERMINAL),
    ]
    assert meta.nodes[3].serving_node_id == "bs1"  # where it starts
    assert meta.nodes[3].position_m == pytest.approx((40.0, 0.0, 1.5))


def test_the_window_length_is_the_one_asked_for(
    store: SqliteArtifactStore, handover_run: Any
) -> None:
    service = TwinReplayService(store)

    quarter_seconds = service.get_playback_meta(handover_run.run_id, handover_run, window_ms=250)

    assert (quarter_seconds.window_ms, quarter_seconds.frame_count) == (250, 11)


def test_the_timeline_marks_the_handovers_and_the_decisions_of_the_run(
    store: SqliteArtifactStore, handover_run: Any
) -> None:
    meta = TwinReplayService(store).get_playback_meta(handover_run.run_id, handover_run)

    kinds = {marker.kind for marker in meta.events}
    assert {"handover", "control_decision"} <= kinds
    handovers = [marker for marker in meta.events if marker.kind == "handover"]
    assert handovers and all(marker.node_id == "ue" for marker in handovers)
    assert handovers[0].label == "ue to bs2"
    times = [marker.sim_time_s for marker in meta.events]
    assert times == sorted(times)


# --------------------------------------------------------------------------
# Tier 2: paged frames
# --------------------------------------------------------------------------


def test_frames_come_in_pages_that_between_them_cover_the_run_once(
    store: SqliteArtifactStore, handover_run: Any
) -> None:
    service = TwinReplayService(store)

    first = service.get_playback_frames(handover_run.run_id, handover_run, from_idx=0, limit=10)
    second = service.get_playback_frames(
        handover_run.run_id, handover_run, from_idx=first.next_from_idx or 0, limit=10
    )
    last = service.get_playback_frames(
        handover_run.run_id, handover_run, from_idx=second.next_from_idx or 0, limit=10
    )

    assert (first.from_idx, first.limit, first.total_frames) == (0, 10, 26)
    assert [frame.window_index for frame in first.frames] == list(range(10))
    assert first.next_from_idx == 10
    assert [frame.window_index for frame in second.frames] == list(range(10, 20))
    assert [frame.window_index for frame in last.frames] == [20, 21, 22, 23, 24, 25]
    assert last.next_from_idx is None
    assert last.frames[-1].stop_s == HANDOVER_DURATION_S


def test_a_frames_page_beyond_the_run_holds_no_frame(
    store: SqliteArtifactStore, handover_run: Any
) -> None:
    page = TwinReplayService(store).get_playback_frames(
        handover_run.run_id, handover_run, from_idx=26
    )

    assert page.frames == () and page.next_from_idx is None


def test_every_packet_record_of_the_run_is_in_exactly_one_window(
    store: SqliteArtifactStore, handover_run: Any
) -> None:
    """What the frames say of the network is the packet trace, folded: nothing dropped, nothing
    counted twice."""
    service = TwinReplayService(store)
    records = read_run_traces(handover_run, store).records

    transmissions = successes = 0
    for start in range(0, 26, 7):
        for frame in service.get_playback_frames(
            handover_run.run_id, handover_run, from_idx=start, limit=7
        ).frames:
            transmissions += frame.network.total_hop_transmissions
            successes += frame.network.total_hop_successes

    assert transmissions == len(records)
    assert successes == sum(record.delivered_hop for record in records)


def test_a_terminal_is_drawn_where_it_stands_and_with_the_station_that_serves_it(
    store: SqliteArtifactStore, handover_run: Any
) -> None:
    frames = (
        TwinReplayService(store)
        .get_playback_frames(handover_run.run_id, handover_run, from_idx=0, limit=26)
        .frames
    )
    ue = [frame.terminals[0] for frame in frames]

    # The terminal drives along x at 80 m/s from 40 m: each window finds it further on until it
    # reaches the end of its open route at 160 m, where it stays.
    xs = [sample.position_m[0] for sample in ue]
    assert all(later > earlier for earlier, later in zip(xs[:15], xs[1:16], strict=True))
    assert xs[0] == pytest.approx(44.0)
    assert xs[14] == pytest.approx(156.0) and xs[-1] == pytest.approx(160.0)
    # It is served by the first station and then, once the handover is done, by the second.
    served = [sample.serving_node_id for sample in ue]
    assert served[0] == "bs1" and served[-1] == "bs2"
    assert served.index("bs2") > 0
    assert sum(sample.handover_count for sample in ue) >= 1
    # The station it left carries nothing from it once it has gone.
    last = frames[-1]
    assert last.stations[0].attached_terminals == 0
    assert last.stations[1].attached_terminals == 1
    assert all(station.online for frame in frames for station in frame.stations)


def test_what_a_terminal_heard_is_what_the_engine_traced_for_it(
    store: SqliteArtifactStore, handover_run: Any
) -> None:
    service = TwinReplayService(store)
    service.aggregate(handover_run.run_id, handover_run, window_ms=100)
    window = 0
    # The scenario carries the terminal's packets uplink only: what it put on the air in the
    # first window is what the engine traced for it there.
    records = [
        record
        for record in read_run_traces(handover_run, store).records
        if record.src_node_id == "ue" and record.sim_time_s < 0.1
    ]

    sample = (
        service.get_playback_frames(handover_run.run_id, handover_run, from_idx=window, limit=1)
        .frames[0]
        .terminals[0]
    )

    assert records, "the terminal puts packets on the air from the first window"
    sinrs = _measured(record.effective_sinr_db for record in records)
    powers = _measured(record.rx_power_dbm for record in records)
    assert sample.sinr_db == pytest.approx(sum(sinrs) / len(sinrs))
    assert sample.rsrp_dbm == pytest.approx(sum(powers) / len(powers))


def test_a_station_reports_how_busy_its_resource_blocks_kept_it(
    store: SqliteArtifactStore, prb_run: Any
) -> None:
    frame = (
        TwinReplayService(store)
        .get_playback_frames(prb_run.run_id, prb_run, from_idx=0, limit=1)
        .frames[0]
    )

    (station,) = frame.stations
    (terminal,) = frame.terminals
    assert station.node_id == "bs" and station.attached_terminals == 1
    assert 0.0 < station.prb_utilization <= 1.0
    assert 0.0 < station.load <= 1.0 and station.load >= station.prb_utilization
    assert terminal.prb_used > 0
    assert terminal.effective_throughput_mbps > 0.0


# --------------------------------------------------------------------------
# Tier 3: the detail of one node in one window
# --------------------------------------------------------------------------


def test_the_detail_of_a_window_holds_the_resource_blocks_and_the_packets_of_one_node(
    store: SqliteArtifactStore, prb_run: Any
) -> None:
    detail = TwinReplayService(store).get_playback_detail(prb_run.run_id, prb_run, 3, "ue")

    assert (detail.run_id, detail.window_idx, detail.node_id) == (prb_run.run_id, 3, "ue")
    assert detail.prb_allocations
    assert all(entry.node_id == "ue" for entry in detail.prb_allocations)
    assert all(0.3 <= (entry.slot_index * 0.001) < 0.4 for entry in detail.prb_allocations)
    assert detail.packets and all(
        "ue" in (record.src_node_id, record.dst_node_id) and 0.3 <= record.sim_time_s < 0.4
        for record in detail.packets
    )


def test_the_detail_of_a_run_that_kept_no_resource_blocks_answers_with_none(
    store: SqliteArtifactStore,
) -> None:
    """A run scheduled by TDMA, or made on an engine that archived no block trace, has no
    ``Physical Resource Block`` to show: the list is empty and the packets are still there."""
    run = make_run(store, plain_link(duration_s=0.5))

    detail = TwinReplayService(store).get_playback_detail(run.run_id, run, 1, "a")

    assert detail.prb_allocations == ()
    assert detail.packets


def test_the_detail_of_a_window_the_run_does_not_have_is_refused(
    store: SqliteArtifactStore, prb_run: Any
) -> None:
    with pytest.raises(IndexError):
        TwinReplayService(store).get_playback_detail(prb_run.run_id, prb_run, 99, "ue")


# --------------------------------------------------------------------------
# The cache: folded once, shared by nothing
# --------------------------------------------------------------------------


def test_a_run_is_folded_once_for_a_window_length_and_read_from_the_cache_afterwards(
    store: SqliteArtifactStore, prb_run: Any
) -> None:
    counted = CountingStore(store)
    service = TwinReplayService(counted)  # type: ignore[arg-type]

    service.get_playback_meta(prb_run.run_id, prb_run)
    reads_after_folding = counted.reads
    for _ in range(3):
        service.get_playback_frames(prb_run.run_id, prb_run, from_idx=2, limit=2)
        service.get_playback_detail(prb_run.run_id, prb_run, 4, "bs")

    assert reads_after_folding > 0
    assert counted.reads == reads_after_folding
    # Another window length is another folding of the same run.
    service.get_playback_meta(prb_run.run_id, prb_run, window_ms=50)
    assert counted.reads > reads_after_folding


def test_two_runs_share_no_folded_window(store: SqliteArtifactStore) -> None:
    first = make_run(store, plain_link(duration_s=0.3))
    second = make_run(store, prb_scenario(duration_s=0.3))
    service = TwinReplayService(store)

    first_meta = service.get_playback_meta(first.run_id, first)
    second_meta = service.get_playback_meta(second.run_id, second)

    assert [node.node_id for node in first_meta.nodes] == ["a", "b"]
    assert [node.node_id for node in second_meta.nodes] == ["bs", "ue"]
    assert service.get_playback_detail(first.run_id, first, 0, "a").prb_allocations == ()
    assert service.get_playback_detail(second.run_id, second, 0, "ue").prb_allocations


def test_the_cache_keeps_no_more_folded_runs_than_its_bound() -> None:
    cache = AggregationCache(max_cells=1)

    def folded(run_id: str) -> Any:
        from wsim.twin.replay import aggregate_run

        return aggregate_run(read_run_traces(make_manifest(run_id), _EmptySource()))

    first = cache.put(folded("run-1"))
    second = cache.put(folded("run-2"))
    assert cache.get("run-2", 100) is second
    assert cache.get("run-1", 100) is None  # the older run made room for the newer
    assert first is not None


class _EmptySource:
    def get_build_plan(self, build_plan_digest: str) -> Any:
        raise LookupError

    def verify_file_sha256(self, uri: str, expected_sha256: str) -> Path:
        raise LookupError


def make_manifest(run_id: str) -> Any:
    """A finished run's manifest that names no trace: nothing to read, one window to fold."""
    from wsim.contracts import CpuArch, RunManifest

    return RunManifest(
        run_id=run_id,
        scenario_id="empty",
        engine_image_digest="sha256:" + "0" * 64,
        ns3_baseline_id="b",
        engine_capability_api="1.0.0",
        sdk_version="0",
        cpu_arch=CpuArch.DARWIN_ARM64,
        scenario_canonical_digest="1" * 64,
        build_plan_digest="2" * 64,
    )


# --------------------------------------------------------------------------
# The analyzer plugin
# --------------------------------------------------------------------------


def test_the_window_analyzer_is_an_official_analyzer_and_reports_a_run_window_by_window(
    store: SqliteArtifactStore, prb_run: Any
) -> None:
    assert (TWIN_WINDOW_ANALYZER, "1.0.0") in official_manifests()
    assert twin_window_analyzer_manifest().kind.value == "analyzer"

    report = TwinWindowAnalyzer().analyze(prb_run, store.root)

    assert report["schema"] == REPORT_SCHEMA
    assert report["run_id"] == prb_run.run_id
    assert (report["window_ms"], report["frame_count"]) == (100, 6)
    assert [window["window_index"] for window in report["windows"]] == list(range(6))
    assert report["totals"]["hop_transmissions"] == len(read_run_traces(prb_run, store).records)
    assert report["totals"]["prb_allocated"] > 0
    assert report == TwinWindowAnalyzer().analyze(prb_run, store.root)
    factories = official_plugins().analyzer_factories
    assert (TWIN_WINDOW_ANALYZER, "1.0.0") in factories
