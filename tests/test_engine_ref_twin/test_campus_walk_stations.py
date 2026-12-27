"""The scene of the reference page 课题四 at three stations of its walk, with the building's
blockage given to the engine as a channel trace (seams S1 and S2).

The engine's own propagation carries the page's law of distance but no blockage. A building's
cost reaches the engine only as a ``CHANNEL_TRACE_TENSOR`` made before the run, and the trace the
platform makes today is cast once per link, at fixed ends. So the walk is checked where it can
be: Pedestrian A standing before the central building, behind it and past it, each under the two
turns of the ``Scenario Preset`` ``wsim.campus-walk``. The trace is the platform's own geometry
plugin's — the built-in ray caster over the venue's obstacles, under the page's law.

The four conclusions of the page, which the engine is to reach (the record's Q25):

* A's uplink rate falls while the building stands between A and the station, and recovers once
    the walk has passed the building;
* Terminal B's uplink rate does not change meanwhile;
* under the turn that favours the pedestrian, A's rate is higher than under the other while the
    building blocks;
* packets are conserved: every packet a flow creates is delivered, lost after its last attempt,
    or still waiting at the end.

And a run made twice gives the same results.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from test_engine_and_golden_phy.support import interface_target

from plugins_examples.geometry_propagation import (
    GeometryPropagationMaterializer,
    geometry_propagation_manifest,
    trace_ray_occlusion,
)
from presets_examples.venues import campus_walk as walk
from wsim.compiler import compile_scenario
from wsim.contracts import (
    BindingMap,
    ChannelAuthorityMode,
    CollectedDataAsset,
    DataAssetKind,
    DataBindingEntry,
    MaterializedIrKind,
    ModelSpecRef,
    PacketEventRecord,
    PluginBinding,
    ScenarioSpec,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.materializer import MaterializationRunner, read_ir_parquet
from wsim.store import SqliteArtifactStore

from .support import drive

#: Where A is behind the building on the page's walk, in the venue's frame: from x = -16 to x = 16
#: of its walk from x = -40 to x = 40, by the page's own ``clipBox`` over the segment from its
#: tower to its terminal. The three stations stand before it, in the middle of it and past it.
BEHIND_FROM_X = walk.BEHIND_FROM_X
BEHIND_TO_X = walk.BEHIND_TO_X
STATIONS: Mapping[str, float] = {"before": -20.0, "behind": 3.0, "after": 30.0}

#: How long each station is run, and the instant the run is read at: half a millisecond after the
#: last slot has started, when no packet is on the air. A transmission starts only at a slot's
#: start and is over within 0.4 ms, so at that instant every packet created has been delivered,
#: lost or is waiting in a queue, and none is between.
STATION_S = 2.5
READ_AT_S = STATION_S + 0.0005
#: The carrier the trace is cast at: the centre of the scene's band.
FREQUENCY_HZ = 3.5e9
#: The loss of a clear path at one metre as the geometry plugin writes it: the free-space loss at
#: the carrier, which stands in for the page's 43 dB and is a third of a decibel from it.
REFERENCE_LOSS_DB = 20.0 * math.log10(4.0 * math.pi * FREQUENCY_HZ / 299_792_458.0)

#: The record the compiler requires of every measured Radio Interface: a ``LINK_LOSS_OR_SNR``
#: asset that covers it. The trace itself is the geometry plugin's, and the record stands for the
#: site, as it does in the platform's own tests of that plugin.
SITE_ASSET = CollectedDataAsset(
    asset_id="campus-walk-site",
    version="1.0.0",
    kind=DataAssetKind.LINK_LOSS_OR_SNR,
    uri="memory://campus-walk-site",
    sha256="0" * 64,
)

TURNS = ("alike", "pedestrian_first")


class Station(NamedTuple):
    """One run of the scene at one station of the walk under one turn."""

    plan: Any
    trace: Mapping[tuple[str, str], float]
    adapter: ReferenceDiscreteEventAdapter


def page_loss_db(distance_m: float, *, behind: bool = False) -> float:
    """The page's law over a path of ``distance_m``: ``43 + 30·log10(d)`` dB, 16 dB more behind the
    building — with the geometry plugin's loss at one metre in place of the page's 43 dB."""
    return (
        REFERENCE_LOSS_DB
        + 30.0 * math.log10(distance_m)
        + (walk.BLOCKAGE_LOSS_DB if behind else 0.0)
    )


def station_scenario(x_m: float, turn: str) -> ScenarioSpec:
    """The page's scene with Pedestrian A standing at ``x_m`` of its walk, every link measured by a
    channel trace, and the geometry plugin bound to cast that trace over the venue's obstacles.

    The scene is the preset's — the station, the two terminals, the links, the traffic and the
    turns — with three things changed, as a scenario that traces its channel must change them: the
    pedestrian stands still where the trace is cast, every Radio Interface takes its loss from the
    trace (``MEASURED_LOSS_TRACE``), and the environment is passthrough, carrying the page's law
    only for the interference coupling between the terminals that the trace does not cover.
    """
    spec = walk.build_campus_walk_scenario(turn)
    standing = (x_m, *walk.WALK_START[1:])
    profiles = {}
    for profile_id, node_profile in spec.node_profiles.items():
        interface = node_profile.interfaces[0].model_copy(
            update={"channel_mode": ChannelAuthorityMode.MEASURED_LOSS_TRACE}
        )
        changes: dict[str, Any] = {"interfaces": (interface,)}
        if node_profile.mobility.type == "mob.waypoints.v1":
            changes["mobility"] = ModelSpecRef(type="mob.static.v1", version="1.0.0")
        profiles[profile_id] = node_profile.model_copy(update=changes)
    nodes = {
        node_id: node.model_copy(update={"position_m": standing})
        if node_id == "pedestrian-a"
        else node
        for node_id, node in spec.nodes.items()
    }
    places = {
        "gnb-01": walk.STATION_POSITION,
        "pedestrian-a": standing,
        "terminal-b": walk.FIXED_TERMINAL_POSITION,
    }
    links = [
        {
            "src_node_id": source,
            "src_interface_id": "rf0",
            "dst_node_id": target,
            "dst_interface_id": "rf0",
            "src_position_m": list(places[source]),
            "dst_position_m": list(places[target]),
        }
        for source, target in (
            ("gnb-01", "pedestrian-a"),
            ("gnb-01", "terminal-b"),
            ("pedestrian-a", "gnb-01"),
            ("terminal-b", "gnb-01"),
        )
    ]
    venue = walk.build_campus_walk_venue()
    manifest = geometry_propagation_manifest()
    passthrough = ModelSpecRef(
        type="prop.passthrough.v1",
        version="1.0.0",
        params={
            "interference_coupling_exponent": 3.0,
            "interference_coupling_reference_distance_m": 1.0,
            "interference_coupling_reference_loss_db": 43.0,
        },
    )
    return spec.model_copy(
        update={
            "duration_s": READ_AT_S,
            "node_profiles": profiles,
            "nodes": nodes,
            "environment": spec.environment.model_copy(update={"propagation": passthrough}),
            "data_bindings": (
                DataBindingEntry(
                    asset_id=SITE_ASSET.asset_id,
                    asset_version=SITE_ASSET.version,
                    binding_map=BindingMap(raw_to_node_id={node_id: node_id for node_id in nodes}),
                ),
            ),
            "plugin_bindings": {
                "geometry": PluginBinding(
                    instance_id="geometry",
                    plugin_id=manifest.plugin_id,
                    plugin_version=manifest.version,
                    params={
                        "frequency_hz": FREQUENCY_HZ,
                        "sample_times_s": [0.0, READ_AT_S],
                        "links": links,
                        "obstacles": [
                            obstacle.model_dump(mode="json")
                            for obstacle in venue.obstacles
                            if obstacle.obstacle_id != "station-mast"
                        ],
                        "path_loss_model": "log_distance",
                        "exponent": 3.0,
                        "reference_distance_m": 1.0,
                    },
                )
            },
        }
    )


def run_station(store: SqliteArtifactStore, work_dir: Path, spec: ScenarioSpec) -> Station:
    """Compile ``spec`` through the real compiler with the geometry plugin's manifest and instance,
    then run it on the reference engine for the station's whole duration."""
    manifest = geometry_propagation_manifest()
    work_dir.mkdir(parents=True, exist_ok=True)
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        plugins={(manifest.plugin_id, manifest.version): manifest},
        assets={(SITE_ASSET.asset_id, SITE_ASSET.version): SITE_ASSET},
        materialized_plugins={
            (manifest.plugin_id, manifest.version): GeometryPropagationMaterializer()
        },
        materializer=MaterializationRunner(store),
    )
    [artifact] = plan.materialized_irs
    trace_path = store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
    table = read_ir_parquet(trace_path, expected_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    trace = {
        (row["src_node_id"], row["dst_node_id"]): row["path_loss_db"]
        for row in table.to_pylist()
        if row["sim_time_s"] == 0.0
    }
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {artifact.ir_id: trace_path}, spec.base_seed)
    drive(adapter, READ_AT_S)
    return Station(plan=plan, trace=trace, adapter=adapter)


@pytest.fixture(scope="module")
def runs(tmp_path_factory: pytest.TempPathFactory) -> Mapping[tuple[str, str], Station]:
    """The scene run at every station under every turn, once for the whole module."""
    root = tmp_path_factory.mktemp("campus-walk-stations")
    made: dict[tuple[str, str], Station] = {}
    with SqliteArtifactStore(root / "store") as store:
        for turn in TURNS:
            for station, x_m in STATIONS.items():
                made[station, turn] = run_station(
                    store, root / f"{station}-{turn}", station_scenario(x_m, turn)
                )
    return made


def records_of(station: Station) -> Sequence[PacketEventRecord]:
    return station.adapter.collect_results().packet_records


def delivered(station: Station, source: str, target: str) -> int:
    """Packets a flow from ``source`` to ``target`` delivered end to end over the station's run."""
    return sum(
        record.delivered_e2e
        for record in records_of(station)
        if record.src_node_id == source and record.dst_node_id == target
    )


def uplink_rate(station: Station, terminal: str) -> float:
    """A terminal's uplink rate over the run, in packets a second: what the page shows as its
    effective rate, in packets of its own size."""
    return delivered(station, terminal, "gnb-01") / STATION_S


# -- the trace ------------------------------------------------------------------------


def test_the_trace_is_the_pages_law_with_the_buildings_16_db_behind_it(
    runs: Mapping[tuple[str, str], Station],
) -> None:
    """The geometry plugin casts one ray per link under the page's law. Before and past the building
    the loss is the law of distance alone; behind it the same law 16 dB higher, which is what the
    venue's central building costs a wave. B's link never meets the building."""
    for (station, _turn), run in runs.items():
        x_m = STATIONS[station]
        standing = (x_m, *walk.WALK_START[1:])
        behind = BEHIND_FROM_X <= x_m <= BEHIND_TO_X
        expected = page_loss_db(math.dist(standing, walk.STATION_POSITION), behind=behind)

        assert run.trace["pedestrian-a", "gnb-01"] == pytest.approx(expected, abs=1e-9)
        assert run.trace["gnb-01", "pedestrian-a"] == pytest.approx(expected, abs=1e-9)
        assert run.trace["terminal-b", "gnb-01"] == pytest.approx(
            page_loss_db(math.dist(walk.FIXED_TERMINAL_POSITION, walk.STATION_POSITION)), abs=1e-9
        )

    # The page's own numbers, to a third of a decibel: the free-space loss at one metre at the
    # carrier stands in for its 43 dB.
    assert pytest.approx(43.0, abs=0.5) == REFERENCE_LOSS_DB
    assert (
        runs["behind", "alike"].trace["pedestrian-a", "gnb-01"]
        - runs["behind", "alike"].trace["gnb-01", "pedestrian-a"]
    ) == 0.0


def test_the_ray_caster_blocks_the_walk_where_the_page_does() -> None:
    """Along the whole walk the platform's ray caster charges the central building's 16 dB, and
    nothing else, exactly where the page finds the building between its station and A. The ray
    from the antenna reaches the building's near face three eighths of its way, at three eighths
    of A's x, and that is within the building's half-width of 6 m while A is within 16 m of the
    mast. At exactly x = ±16 the ray only grazes the building's edge, which the page counts and
    the caster does not: a walking terminal passes each of those two instants. No other building
    of the campus meets the ray."""
    venue = walk.build_campus_walk_venue()
    campus = [obstacle for obstacle in venue.obstacles if obstacle.obstacle_id != "station-mast"]

    for step in range(161):
        x_m = -40.0 + step * 0.5
        if abs(abs(x_m) - 16.0) < 1e-9:
            continue
        result = trace_ray_occlusion(
            walk.STATION_POSITION, (x_m, *walk.WALK_START[1:]), campus, frequency_hz=FREQUENCY_HZ
        )
        behind = BEHIND_FROM_X <= x_m <= BEHIND_TO_X

        assert result.occluded is behind, x_m
        assert result.occluding_obstacle_ids == (("centre-building",) if behind else ()), x_m
        assert result.total_attenuation_db == (walk.BLOCKAGE_LOSS_DB if behind else 0.0), x_m


# -- the four conclusions ---------------------------------------------------------------


def test_the_pedestrians_uplink_rate_falls_behind_the_building_and_recovers_past_it(
    runs: Mapping[tuple[str, str], Station],
) -> None:
    """Before the building A's uplink is clean; behind it most of its packets fail; past it the
    link is itself again."""
    clear = uplink_rate(runs["before", "alike"], "pedestrian-a")
    behind = uplink_rate(runs["behind", "alike"], "pedestrian-a")
    after = uplink_rate(runs["after", "alike"], "pedestrian-a")

    assert clear > 0.0
    assert behind < 0.6 * clear
    assert after == clear


def test_the_fixed_terminals_uplink_rate_does_not_change_meanwhile(
    runs: Mapping[tuple[str, str], Station],
) -> None:
    for turn in TURNS:
        rates = {station: uplink_rate(runs[station, turn], "terminal-b") for station in STATIONS}

        assert rates["before"] > 0.0
        assert rates["before"] == rates["behind"] == rates["after"], turn


def test_the_turn_that_favours_the_pedestrian_lifts_its_rate_while_the_building_blocks(
    runs: Mapping[tuple[str, str], Station],
) -> None:
    """Three uplink slots of every five go to A under this turn, where the alike turn gives it
    five of ten; while the building blocks, the packets that get through rise with the slots. The
    fixed terminal's turn is the smaller, and so is its rate."""
    alike = uplink_rate(runs["behind", "alike"], "pedestrian-a")
    favoured = uplink_rate(runs["behind", "pedestrian_first"], "pedestrian-a")

    assert favoured > 1.1 * alike
    assert uplink_rate(runs["behind", "pedestrian_first"], "terminal-b") < uplink_rate(
        runs["behind", "alike"], "terminal-b"
    )
    # The page's finding holds in the clear too: more turns carry more of a backlog.
    assert uplink_rate(runs["before", "pedestrian_first"], "pedestrian-a") > uplink_rate(
        runs["before", "alike"], "pedestrian-a"
    )


def test_packets_are_conserved_and_a_run_made_twice_gives_the_same_results(
    store: SqliteArtifactStore, work_dir: Path, runs: Mapping[tuple[str, str], Station]
) -> None:
    """Every packet a flow creates is delivered, lost after its last attempt, or waiting in a queue
    at the end; and the whole run — the trace, the plan and every packet record — is the same when
    it is made again."""
    for (station, turn), first in runs.items():
        spec = station_scenario(STATIONS[station], turn)
        again = run_station(store, work_dir / f"{station}-{turn}", spec)
        records = records_of(first)
        summary = first.adapter.collect_results().metrics_summary

        assert again.plan.build_plan_digest == first.plan.build_plan_digest
        assert again.trace == first.trace
        assert records_of(again) == records

        delivered_keys = {
            (record.lineage.flow_id, record.lineage.flow_packet_id)
            for record in records
            if record.delivered_e2e
        }
        lost = {
            (record.lineage.flow_id, record.lineage.flow_packet_id)
            for record in records
            if record.lineage.attempt_id == 4 and not record.delivered_hop
        } - delivered_keys
        waiting = sum(
            first.adapter.snapshot_views([interface_target(node_id, "rf0")])[
                f"iface:{node_id}:rf0"
            ].queue_depth
            for node_id in ("gnb-01", "pedestrian-a", "terminal-b")
        )
        assert summary.total_e2e_packets_delivered > 0
        assert summary.total_e2e_packets_sent == (
            summary.total_e2e_packets_delivered + len(lost) + waiting
        ), (station, turn)


def test_every_station_ran_the_page_s_network_with_the_two_turns(
    runs: Mapping[tuple[str, str], Station],
) -> None:
    """Each station ran under its turn's slot table, and the building's blockage reached it as a
    channel trace that is the only loss authority of the run: the plan materialized one
    ``CHANNEL_TRACE_TENSOR`` and every Radio Interface takes its loss from it. The plan's
    ``Confidence Level`` is not asserted: it is graded on the site record bound above, which
    stands for the site, while the trace itself is cast from the venue's geometry."""
    for (station, turn), run in runs.items():
        slots = (
            run.plan.expanded_scenario.node_profiles[
                run.plan.expanded_scenario.nodes["pedestrian-a"].profile_id
            ]
            .interfaces[0]
            .protocol_stack.params["tx_slots"]
        )
        expected = list(walk.PEDESTRIAN_SLOTS if turn == "alike" else walk.PEDESTRIAN_FIRST_SLOTS)
        # The bundle carries both turns' profiles; a run mounts those of its three nodes.
        interfaces = [
            interface
            for node in run.plan.expanded_scenario.nodes.values()
            for interface in run.plan.expanded_scenario.node_profiles[node.profile_id].interfaces
        ]

        assert slots == expected, (station, turn)
        assert [artifact.kind for artifact in run.plan.materialized_irs] == [
            MaterializedIrKind.CHANNEL_TRACE_TENSOR
        ], (station, turn)
        assert len(interfaces) == 3, (station, turn)
        assert all(
            interface.channel_mode is ChannelAuthorityMode.MEASURED_LOSS_TRACE
            for interface in interfaces
        ), (station, turn)
