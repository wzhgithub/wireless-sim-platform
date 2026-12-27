"""The walk of the reference page 课题四 in one run, with the central building's blockage in it
(seams S1 and S2).

The shipped example ``scenarios_examples/campus_walk.yaml`` binds the built-in ray caster to cast a
channel trace at every sample time of the run, from where Pedestrian A then stands. The
trace is the only loss authority of the run. Here the first part of the walk is compiled through the
real compiler with the bundle registered, as the command line compiles it, and run on the
reference engine, and the page's two conclusions are read from that one run:

* the building costs a wave 16 dB: the loss of A's link is ``43 + 30·log10(d) + 16`` dB behind the
  building, and ``43 + 30·log10(d)`` dB in its clear line of sight;
* A's uplink rate falls while the building stands between A and the station, and rises again once
  the walk has passed it.

The three stations of the walk, where the pedestrian stands still, are
``test_campus_walk_stations.py`` beside this module.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
import pytest
import yaml

from presets_examples.venues import campus_walk as walk
from wsim.cli.common import load_scenario
from wsim.compiler import compile_scenario, load_preset_file
from wsim.contracts import (
    ChannelAuthorityMode,
    ConfidenceLevel,
    MaterializedIrKind,
    ModelSpecRef,
    PacketEventRecord,
    RunManifest,
    ScenarioSpec,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.primitives import build_mobility
from wsim.materializer import MaterializationRunner, read_ir_parquet
from wsim.runtime import packet_trace_uri, read_packet_trace_parquet, run_simulation
from wsim.scheduler.official import official_plugins
from wsim.store import SqliteArtifactStore

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "scenarios_examples" / "campus_walk.yaml"
BUNDLE = ROOT / "presets_examples" / "campus_walk.yaml"

#: How much of the walk is run: to three seconds past the building, which A passes at 35 s.
DURATION_S = 38.0
#: The carrier the example's rays are cast at: the centre of the scene's band.
FREQUENCY_HZ = 3.5e9
#: The loss of a clear path at one metre as the ray caster writes it: the free-space loss at the
#: carrier, which stands in for the page's 43 dB and is a third of a decibel from it.
REFERENCE_LOSS_DB = 20.0 * math.log10(4.0 * math.pi * FREQUENCY_HZ / 299_792_458.0)
#: The seconds of the walk at whose sample the caster finds the building between the station and
#: A: every 100 ms from 15.1 s to 34.9 s. At 15.0 s and at 35.0 s the ray only grazes the
#: building's edge, which the page counts and the caster does not.
BEHIND_SAMPLES_S = tuple(round(15.1 + 0.1 * index, 10) for index in range(199))
#: Stretches of the run over which a rate is read, in seconds: the clear walk before the building,
#: the blocked stretch, and the clear walk past it.
WINDOWS: Mapping[str, tuple[float, float]] = {
    "before": (0.0, 15.0),
    "behind": (15.1, 35.0),
    "after": (35.0, DURATION_S),
}
STATION, PEDESTRIAN, FIXED = "gnb-01", "pedestrian-a", "terminal-b"


class Walk(NamedTuple):
    """The example's first ``DURATION_S`` seconds, compiled, run and archived."""

    spec: ScenarioSpec
    manifest: RunManifest
    trace: Sequence[Mapping[str, Any]]
    records: Sequence[PacketEventRecord]


def example() -> ScenarioSpec:
    """The shipped example, as the command line loads it, run for the first part of its walk."""
    return load_scenario(EXAMPLE).model_copy(update={"duration_s": DURATION_S})


@pytest.fixture(scope="module")
def walks(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Walk]:
    """The example run once for the whole module, and the same run made again."""
    root = tmp_path_factory.mktemp("campus-walk-blockage")
    with SqliteArtifactStore(root / "store") as store:
        yield run_walk(store, example())


def run_walk(store: SqliteArtifactStore, spec: ScenarioSpec) -> Walk:
    """Compile ``spec`` as the command line does — the bundle registered, the official plugins —
    and run it through the runner, which archives it and writes its manifest."""
    bundle = load_preset_file(BUNDLE)
    plugins = official_plugins()
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        presets={(bundle.preset_id, bundle.version): bundle},
        plugins=plugins.manifests,
        materialized_plugins=plugins.materialized_plugins,
        materializer=MaterializationRunner(store),
        store=store,
    )
    manifest = run_simulation(plan, ReferenceDiscreteEventAdapter(), store)
    [artifact] = plan.materialized_irs
    trace_path = store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
    trace = read_ir_parquet(
        trace_path, expected_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR
    ).to_pylist()
    digest = manifest.artifact_checksums["packet_trace"]
    records = read_packet_trace_parquet(store.verify_file_sha256(packet_trace_uri(digest), digest))
    return Walk(spec=spec, manifest=manifest, trace=trace, records=records)


def rows_of(walked: Walk, source: str, target: str) -> list[Mapping[str, Any]]:
    """The trace's rows of the directed link ``source -> target``, in time order."""
    return sorted(
        (
            row
            for row in walked.trace
            if row["src_node_id"] == source and row["dst_node_id"] == target
        ),
        key=lambda row: row["sim_time_s"],
    )


def rate(walked: Walk, source: str, target: str, window: str) -> float:
    """Packets a second a flow from ``source`` to ``target`` delivered end to end in ``window``."""
    start, stop = WINDOWS[window]
    delivered = sum(
        record.delivered_e2e
        for record in walked.records
        if record.src_node_id == source
        and record.dst_node_id == target
        and start <= record.sim_time_s < stop
    )
    return delivered / (stop - start)


# -- the trace ------------------------------------------------------------------------


def law_of_distance(walked: Walk, source: str, target: str, sim_time_s: float) -> float:
    """The page's law over the path from ``source`` to ``target`` at ``sim_time_s``, with the
    caster's loss at one metre in place of the page's 43 dB: where each end stands is given by the
    engine's own mobility for the profile the example gives its node."""
    places = {
        STATION: walk.STATION_POSITION,
        FIXED: walk.FIXED_TERMINAL_POSITION,
        PEDESTRIAN: walk.WALK_START,
    }
    standing = []
    for node in (source, target):
        profile = walked.spec.node_profiles[walked.spec.nodes[node].profile_id]
        origin = np.asarray(places[node], dtype=np.float64)
        standing.append(np.asarray(build_mobility(profile.mobility).position_m(origin, sim_time_s)))
    return float(REFERENCE_LOSS_DB + 30.0 * math.log10(math.dist(standing[0], standing[1])))


def excess_db(walked: Walk, row: Mapping[str, Any]) -> float:
    """How many decibels the traced loss of ``row`` is over the law of distance alone."""
    return float(row["path_loss_db"]) - law_of_distance(
        walked, str(row["src_node_id"]), str(row["dst_node_id"]), float(row["sim_time_s"])
    )


def test_the_trace_is_cast_at_every_sample_from_where_the_pedestrian_then_stands(
    walks: Walk,
) -> None:
    """One row a sample time for each of the scene's four directed links, from the first instant
    of the run to its last, each cast between the places the engine's own waypoint mobility gives
    the ends at that instant."""
    for source, target in (
        (PEDESTRIAN, STATION),
        (STATION, PEDESTRIAN),
        (FIXED, STATION),
        (STATION, FIXED),
    ):
        rows = rows_of(walks, source, target)
        assert [row["sim_time_s"] for row in rows] == [
            round(0.1 * index, 10) for index in range(601)
        ]
        for row in rows:
            assert excess_db(walks, row) == pytest.approx(
                walk.BLOCKAGE_LOSS_DB
                if PEDESTRIAN in (source, target) and row["sim_time_s"] in BEHIND_SAMPLES_S
                else 0.0,
                abs=1e-6,
            ), (source, target, row["sim_time_s"])
            assert row["sample_source"] == "model"
    # The page's own number to a third of a decibel: the free-space loss at one metre at the
    # carrier stands in for its 43 dB.
    assert pytest.approx(43.0, abs=0.5) == REFERENCE_LOSS_DB


def test_the_building_costs_the_wave_16_db_on_the_page_s_stretch_of_the_walk(walks: Walk) -> None:
    """Behind the building the loss is the law of distance 16 dB higher; everywhere else it is
    the law alone. The caster finds the building from 15.1 s to 34.9 s: the page has it from 15 s
    to 35 s, and at each of those two instants the ray only grazes the building's edge, which the
    page counts and the caster does not. B's link never meets the building."""
    uplink = rows_of(walks, PEDESTRIAN, STATION)
    behind = [row["sim_time_s"] for row in uplink if excess_db(walks, row) > 8.0]

    assert behind == list(BEHIND_SAMPLES_S)
    for row in uplink:
        assert excess_db(walks, row) == pytest.approx(
            walk.BLOCKAGE_LOSS_DB if row["sim_time_s"] in BEHIND_SAMPLES_S else 0.0, abs=1e-6
        ), row["sim_time_s"]
    # The blockage begins within one sample of the page's 15 s and ends within one of its 35 s.
    assert behind[0] - walk.BEHIND_FROM_S == pytest.approx(0.1)
    assert walk.BEHIND_TO_S - behind[-1] == pytest.approx(0.1)
    # The loss behind the building is not the law of the walk's distance at that instant: the
    # page's 16 dB is on top of it, and of nothing else.
    middle = next(row for row in uplink if row["sim_time_s"] == 27.0)
    assert excess_db(walks, middle) == pytest.approx(16.0, abs=1e-6)
    for source, target in ((FIXED, STATION), (STATION, FIXED)):
        assert all(abs(excess_db(walks, row)) < 1e-6 for row in rows_of(walks, source, target))


# -- the run --------------------------------------------------------------------------


def test_the_pedestrian_s_uplink_rate_falls_behind_the_building_and_rises_again_past_it(
    walks: Walk,
) -> None:
    """Before the building A's uplink is clean, at the full rate of its turn; behind it most of
    its packets fail and its rate halves; past it the link is itself again."""
    before = rate(walks, PEDESTRIAN, STATION, "before")
    behind = rate(walks, PEDESTRIAN, STATION, "behind")
    after = rate(walks, PEDESTRIAN, STATION, "after")

    assert before == pytest.approx(250.0, abs=1.0)
    assert behind < 0.6 * before
    assert behind == pytest.approx(121.5, abs=2.0)
    assert after == pytest.approx(before, abs=1.0)
    # Second by second, the fall is where the page has A behind the building and nowhere else.
    per_second = [
        _per_second(walks, PEDESTRIAN, STATION, float(second)) for second in range(int(DURATION_S))
    ]
    assert all(value == pytest.approx(250.0, abs=1.0) for value in per_second[:15])
    assert all(value < 0.6 * 250.0 for value in per_second[15:35])
    assert all(value == pytest.approx(250.0, abs=1.0) for value in per_second[35:])


def test_the_fixed_terminal_s_uplink_rate_does_not_fall_meanwhile(walks: Walk) -> None:
    rates = {window: rate(walks, FIXED, STATION, window) for window in WINDOWS}

    assert rates["before"] == pytest.approx(250.0, abs=1.0)
    assert rates["behind"] == pytest.approx(rates["before"], abs=1.0)
    assert rates["after"] == pytest.approx(rates["before"], abs=1.0)


def _per_second(walked: Walk, source: str, target: str, second: float) -> float:
    delivered = sum(
        record.delivered_e2e
        for record in walked.records
        if record.src_node_id == source
        and record.dst_node_id == target
        and second <= record.sim_time_s < second + 1.0
    )
    return delivered / 1.0


def test_the_run_takes_its_loss_from_the_computed_trace_alone_and_says_who_computed_it(
    walks: Walk,
) -> None:
    """Every Radio Interface takes its loss from the trace and the environment is passthrough, so
    no link is attenuated twice; nothing measured stands behind the run, its Confidence Level says
    so, and its manifest names the built-in ray caster as the tracer of its channel."""
    spec = walks.spec
    interfaces = [
        interface
        for profile_id in {node.profile_id for node in spec.nodes.values()}
        for interface in spec.node_profiles[profile_id].interfaces
    ]

    assert spec.environment.propagation.type == "prop.passthrough.v1"
    assert len(interfaces) == 3
    assert all(
        interface.channel_mode is ChannelAuthorityMode.MEASURED_LOSS_TRACE
        for interface in interfaces
    )
    assert spec.data_bindings == ()
    assert walks.manifest.confidence_level is ConfidenceLevel.MODEL_ASSUMPTION
    assert walks.manifest.tracers == ("builtin_ray_caster",)
    assert walks.manifest.tracer_fallback_reasons == ()
    assert walks.manifest.runner_state.value == "succeeded"


def test_a_run_made_again_gives_the_same_results(store: SqliteArtifactStore, walks: Walk) -> None:
    again = run_walk(store, example())

    assert again.manifest.run_id == walks.manifest.run_id
    assert again.manifest.artifact_checksums == walks.manifest.artifact_checksums
    assert again.trace == walks.trace
    assert again.records == walks.records


# -- the shipped document ----------------------------------------------------------------


def test_the_example_names_the_venue_s_buildings_and_the_bundle_s_walk() -> None:
    """The obstacles the example hands the ray caster are the venue's own buildings, each where the
    venue puts it and with the loss the venue gives it; the pedestrian's ends in its links walk
    the route and the speed of the bundle's profile; and its three profiles are the bundle's with
    the channel mode changed alone."""
    document = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    binding = document["plugin_bindings"]["geometry"]
    venue = walk.build_campus_walk_venue()
    buildings = {
        obstacle.obstacle_id: obstacle
        for obstacle in venue.obstacles
        if obstacle.obstacle_id != "station-mast"
    }

    assert binding["plugin_id"] == "plugins_examples.geometry_propagation"
    assert [item["obstacle_id"] for item in binding["params"]["obstacles"]] == list(buildings)
    for item in binding["params"]["obstacles"]:
        obstacle = buildings[item["obstacle_id"]]
        assert item["position_m"] == list(obstacle.position_m), obstacle.obstacle_id
        assert item["size_m"] == list(obstacle.size_m), obstacle.obstacle_id
        assert item["attenuation_db"] == obstacle.attenuation_db, obstacle.obstacle_id
    assert buildings["centre-building"].attenuation_db == walk.BLOCKAGE_LOSS_DB

    bundle = load_preset_file(BUNDLE)
    pedestrian = bundle.node_profiles["cw-pedestrian"]
    walking = pedestrian.mobility.model_dump(mode="json")
    moving = [
        link
        for link in binding["params"]["links"]
        if PEDESTRIAN in (link["src_node_id"], link["dst_node_id"])
    ]
    assert len(moving) == 2  # the uplink and the downlink of the pedestrian
    for link in moving:
        end = "src" if link["src_node_id"] == PEDESTRIAN else "dst"
        assert link[f"{end}_mobility"] == walking
        assert "dst_mobility" not in link if end == "src" else "src_mobility" not in link

    for profile_id, profile in document["node_profiles"].items():
        bundled = bundle.node_profiles[profile_id]
        assert profile["role"] == bundled.role.value
        assert ModelSpecRef.model_validate(profile["mobility"]) == bundled.mobility
        [interface] = profile["interfaces"]
        [bundled_interface] = bundled.interfaces
        assert interface["channel_mode"] == "measured_loss_trace"
        assert bundled_interface.channel_mode is ChannelAuthorityMode.PHYSICAL_MODEL
        assert interface["protocol_stack"] == bundled_interface.protocol_stack.model_dump(
            mode="json"
        )
