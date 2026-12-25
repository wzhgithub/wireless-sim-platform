"""Runs compared, base stations recommended, and a fall in a metric traced to what was going on
(seam S3). Each is read off runs the reference engine really made, or — for the recommendation —
estimated and labelled as such."""

from __future__ import annotations

from typing import Any

import pytest
from test_gateway_and_cli.support import ScenarioBuilder, jammed_link, plain_link, terminal_profile

from test_twin_services.test_estimator_and_coverage import scene_of
from wsim.contracts import NodeRole, SiteBoundaryConfig
from wsim.contracts.enums import EngineBackendKind
from wsim.contracts.errors import SchemaValidationError, SiteBoundaryLockedError
from wsim.contracts.twin import StationRecommendationRequest
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.twin.compare import QUANTITIES, CompareService, comparison_digest
from wsim.twin.correlation import CorrelationAnalyzer
from wsim.twin.recommend import StationRecommender
from wsim.twin.replay import TwinReplayService


def run_of(store: SqliteArtifactStore, scenario: Any) -> Any:
    return RunExecutor().run_scenario(scenario, store)


def jammed_for_a_second() -> Any:
    """``a -> b`` at 20 packets a second for three seconds, with a barrage jammer on the access
    band between the first and the second second."""
    scenario = (
        ScenarioBuilder("jammed-window", duration_s=3.0)
        .with_profiles(
            terminal_profile(
                "node-a",
                stack_params={"frame_duration_s": 0.05, "slots_per_frame": 10, "tx_slots": [0]},
            ),
            terminal_profile(
                "node-b",
                stack_params={"frame_duration_s": 0.05, "slots_per_frame": 10, "tx_slots": [5]},
            ),
        )
        .with_node("a", "node-a", (0.0, 0.0, 1.5))
        .with_node("b", "node-b", (60.0, 0.0, 1.5))
        .with_link("a", "b")
        .with_flow("f", "a", "b", rate_pps=20.0)
        .with_node("j", "node-b", (60.0, 80.0, 10.0))
    )
    scenario.jammers["barrage"] = (
        jammed_link().jammers["barrage"].model_copy(update={"start_s": 1.0, "stop_s": 2.0})
    )
    return scenario.build()


# --------------------------------------------------------------------------
# Runs side by side
# --------------------------------------------------------------------------


def test_runs_are_put_side_by_side_with_their_distance_from_the_baseline(
    store: SqliteArtifactStore,
) -> None:
    quiet = run_of(store, plain_link(duration_s=1.0))
    noisy = run_of(store, jammed_link(duration_s=1.0))

    table = CompareService(store).compare([quiet, noisy])

    assert table.baseline_run_id == quiet.run_id
    assert [row.run_id for row in table.runs] == [quiet.run_id, noisy.run_id]
    assert set(table.runs[0].metrics) == set(QUANTITIES)
    assert table.runs[0].metrics["packets_delivered"] == 10
    assert table.runs[0].metrics["packet_delivery_ratio"] == pytest.approx(1.0)
    throughput = table.runs[0].metrics["effective_throughput_mbps"]
    assert throughput is not None and throughput > 0.0
    # A jammed link delivers less of what it sent, and the table says by how much.
    deltas = {delta.metric: delta for delta in table.deltas[noisy.run_id]}
    ratio = deltas["packet_delivery_ratio"]
    assert ratio.value is not None and ratio.baseline is not None
    assert ratio.value < ratio.baseline
    assert ratio.delta == pytest.approx(
        deltas["packet_delivery_ratio"].value - deltas["packet_delivery_ratio"].baseline  # type: ignore[operator]
    )
    assert deltas["mean_delay_ms"].unit == "ms"
    assert table.comparable is True
    assert len(comparison_digest(table)) == 64


def test_a_named_baseline_is_the_run_the_others_are_measured_against(
    store: SqliteArtifactStore,
) -> None:
    first = run_of(store, plain_link(duration_s=1.0))
    second = run_of(store, jammed_link(duration_s=1.0))
    second = second.model_copy(update={"engine_backend": EngineBackendKind.NS3_5G_LENA})

    table = CompareService(store).compare([first, second], baseline_run_id=second.run_id)

    assert table.baseline_run_id == second.run_id
    assert set(table.deltas) == {first.run_id}
    assert table.comparable is False  # one run names another engine backend than the other
    assert table.runs[1].engine_backend == "ns3_5g_lena"


# --------------------------------------------------------------------------
# Which stations to leave on
# --------------------------------------------------------------------------


def three_stations() -> Any:
    """A station at each corner of a line and three terminals, each nearest to one station."""
    return scene_of(
        nodes={
            "bs-1": (NodeRole.GATEWAY, (0.0, 0.0, 10.0)),
            "bs-2": (NodeRole.GATEWAY, (300.0, 0.0, 10.0)),
            "bs-3": (NodeRole.GATEWAY, (600.0, 0.0, 10.0)),
            "ue-1": (NodeRole.TERMINAL, (40.0, 0.0, 1.5)),
            "ue-2": (NodeRole.TERMINAL, (340.0, 0.0, 1.5)),
            "ue-3": (NodeRole.TERMINAL, (640.0, 0.0, 1.5)),
        },
        links=tuple((f"ue-{index}", f"bs-{index}") for index in (1, 2, 3)),
    )


def request(**fields: Any) -> StationRecommendationRequest:
    return StationRecommendationRequest(session_id="twin-session", **fields)


def test_the_recommendation_leaves_on_what_covers_the_scene_and_no_more_than_it_needs() -> None:
    # Each terminal is 40 m from one station and about 300 m from the next: at −80 dBm it is
    # covered only by the station nearest to it, so the scene is covered only with every station
    # on, and that is the one way recommended.
    answer = StationRecommender().recommend(three_stations(), (), request(min_rsrp_dbm=-80.0))

    assert answer.is_estimate is True
    assert answer.combinations_evaluated == 8  # every way of switching three stations
    assert all(candidate.is_estimate for candidate in answer.candidates)
    assert answer.recommended is not None and answer.recommended.feasible
    assert answer.recommended.coverage_ratio == pytest.approx(1.0)
    assert answer.recommended.station_ids == ("bs-1", "bs-2", "bs-3")
    assert [candidate.feasible for candidate in answer.candidates] == [True] + [False] * 7


def test_one_station_that_covers_the_whole_scene_IS_PREFERRED_TO_THREE() -> None:
    """At the default threshold the first station alone is heard by all three terminals: the
    search finds that two stations can be switched off without losing coverage."""
    answer = StationRecommender().recommend(three_stations(), (), request())

    assert answer.recommended is not None
    assert answer.recommended.station_ids == ("bs-1",)
    assert answer.recommended.coverage_ratio == pytest.approx(1.0)


def test_a_way_that_covers_nothing_is_never_recommended_and_is_ranked_last() -> None:
    answer = StationRecommender().recommend(three_stations(), (), request(min_rsrp_dbm=-95.0))

    nothing = answer.candidates[-1]
    assert nothing.station_ids == () and nothing.feasible is False
    assert nothing.coverage_ratio == 0.0
    scores = [candidate.score for candidate in answer.candidates]
    assert scores == sorted(scores, reverse=True)


def test_a_locked_live_site_station_is_never_recommended_to_be_switched_off() -> None:
    scene = three_stations().model_copy(update={"venue": three_stations().venue})
    boundary = SiteBoundaryConfig(
        has_live_site=True, locked_node_ids=("bs-2",), factory_default_snapshot_sha256="0" * 64
    )

    answer = StationRecommender().recommend(scene, (), request(), boundary=boundary)

    # Every way considered keeps the locked station on.
    assert all("bs-2" in candidate.station_ids for candidate in answer.candidates)
    assert answer.combinations_evaluated == 4  # the two other stations, on or off


def test_asking_to_consider_a_locked_station_FOR_SWITCHING_OFF_IS_REFUSED() -> None:
    boundary = SiteBoundaryConfig(
        has_live_site=True, locked_node_ids=("bs-2",), factory_default_snapshot_sha256="0" * 64
    )

    with pytest.raises(SiteBoundaryLockedError) as refused:
        StationRecommender().recommend(
            three_stations(), (), request(candidate_station_ids=("bs-2",)), boundary=boundary
        )

    assert refused.value.http_status == 403
    assert refused.value.details["locked_node_ids"] == ["bs-2"]


def test_a_candidate_that_IS_NO_STATION_OF_THE_SCENE_IS_REFUSED() -> None:
    with pytest.raises(SchemaValidationError) as refused:
        StationRecommender().recommend(
            three_stations(), (), request(candidate_station_ids=("bs-9",))
        )

    assert refused.value.details["reason"] == "unknown_station"


def test_a_search_is_bounded_by_the_combinations_asked_for() -> None:
    answer = StationRecommender().recommend(three_stations(), (), request(max_combinations=3))

    assert answer.combinations_evaluated == 3


# --------------------------------------------------------------------------
# Why a metric moved
# --------------------------------------------------------------------------


@pytest.fixture
def jammed_run(store: SqliteArtifactStore) -> Any:
    return run_of(store, jammed_for_a_second())


def test_a_fall_in_throughput_is_linked_to_the_jammer_THAT_WAS_EMITTING_THEN(
    store: SqliteArtifactStore, jammed_run: Any
) -> None:
    service = TwinReplayService(store)
    run = service.aggregate(jammed_run.run_id, jammed_run, window_ms=100)

    report = CorrelationAnalyzer().analyze(run, metric="effective_throughput_mbps", node_id="b")

    throughput = run.columns["throughput"][:, 1] * 8.0 / 1e6 / run.window_s
    assert throughput[5] > 0.0 and throughput[15] == 0.0  # the jammer is on in the middle second
    assert report.primary_factor == "interference"
    interference = next(factor for factor in report.factors if factor.kind == "interference")
    assert interference.correlation == pytest.approx(-1.0, abs=0.05)
    assert interference.contribution == pytest.approx(1.0)
    assert "is not a cause" in report.summary or "not a cause" in report.summary
    assert {factor.kind for factor in report.factors} == {
        "occlusion",
        "handover",
        "interference",
        "congestion",
        "fault",
        "control_decision",
    }


def test_a_window_in_which_nothing_fell_says_so(
    store: SqliteArtifactStore, jammed_run: Any
) -> None:
    service = TwinReplayService(store)
    run = service.aggregate(jammed_run.run_id, jammed_run, window_ms=100)

    quiet = CorrelationAnalyzer().analyze(
        run, metric="effective_throughput_mbps", node_id="b", window_idx=2
    )

    assert quiet.window_idx == 2 and quiet.primary_factor is None
    assert "did not fall in window 2" in quiet.summary
    busy = CorrelationAnalyzer().analyze(
        run, metric="effective_throughput_mbps", node_id="b", window_idx=15
    )
    assert busy.primary_factor == "interference"


def test_a_factor_that_never_changed_says_so_and_correlates_with_nothing(
    store: SqliteArtifactStore, jammed_run: Any
) -> None:
    service = TwinReplayService(store)
    run = service.aggregate(jammed_run.run_id, jammed_run, window_ms=100)

    report = CorrelationAnalyzer().analyze(run, metric="delivery_ratio")

    handovers = next(factor for factor in report.factors if factor.kind == "handover")
    assert handovers.correlation == 0.0
    assert "No handovers in this run" in handovers.explanation
    assert report.node_id is None and report.metric == "delivery_ratio"


def test_a_metric_or_a_terminal_the_run_does_not_have_is_refused(
    store: SqliteArtifactStore, jammed_run: Any
) -> None:
    run = TwinReplayService(store).aggregate(jammed_run.run_id, jammed_run, window_ms=100)

    with pytest.raises(ValueError):
        CorrelationAnalyzer().analyze(run, metric="happiness")
    with pytest.raises(ValueError):
        CorrelationAnalyzer().analyze(run, metric="sinr_db", node_id="nobody")
    with pytest.raises(ValueError):
        CorrelationAnalyzer().analyze(run, metric="delivery_ratio", window_idx=99)
