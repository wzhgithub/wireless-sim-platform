"""Wave 4 tests: scenario modeling, runtime data consumers, venue import, DEM/cache, composer."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from plugins_examples.geometry_propagation import (
    GeometryPropagationMaterializer,
    clear_ray_cache,
    ray_cache_stats,
    trace_ray_occlusion,
)
from wsim.adapters import adapter_for, ingest_asset
from wsim.adapters.ephemeris import EPHEMERIS_SCHEMA
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    CoverageGridSpec,
    DataAlignmentPolicy,
    DataAssetKind,
    DataBindingEntry,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    MaterializedIrKind,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
    TrafficFlowSpec,
    TwinVenue,
    VenueKind,
)
from wsim.contracts.models import OrbitSlot
from wsim.contracts.twin import InlineDemGrid
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.engine_ref.ir_readers import ChannelTraceStore, EphemerisTraceStore
from wsim.materializer import ir_arrow_schema
from wsim.scene_builders.scenario_composer import compose_scenario
from wsim.scene_builders.venue_import import (
    import_geojson_venue,
    import_osm_venue,
    normalize_itu_material,
)
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.artifacts import sha256_of_file
from wsim.store.rng import SeededRng
from wsim.twin.coverage import CoverageService


def test_trajectory_trace_mobility_consumes_ingested_asset_at_runtime(tmp_path: Path) -> None:
    csv_path = tmp_path / "traj.csv"
    csv_path.write_text(
        "timestamp,node_id,x_m,y_m,z_m,yaw_deg,pitch_deg,roll_deg\n"
        "0.0,dev-1,10.0,0.0,1.5,0.0,0.0,0.0\n"
        "1.0,dev-1,110.0,0.0,1.5,90.0,0.0,0.0\n",
        encoding="utf-8",
    )
    with SqliteArtifactStore(tmp_path / "store") as store:
        asset = ingest_asset(
            adapter_for(DataAssetKind.TRAJECTORY_ATTITUDE),
            str(csv_path),
            "walk-traj",
            "1.0.0",
            BindingMap(raw_to_node_id={"dev-1": "ue"}),
            DataAlignmentPolicy(),
            store,
        )
        iface = RadioInterfaceSpec(
            interface_id="rf0",
            band_center_hz=2.4e9,
            bandwidth_hz=20e6,
            tx_power_dbm=20.0,
            antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
            protocol_stack=ModelSpecRef(
                type="mac.tdma.v1",
                version="1.0.0",
                params={"frame_duration_s": 0.01, "slots_per_frame": 2},
            ),
        )
        spec = ScenarioSpec(
            scenario_id="traj-runtime",
            version="1.0.0",
            duration_s=1.0,
            environment=EnvironmentSpec(
                propagation=ModelSpecRef(
                    type="prop.log_distance.v1", version="1.0.0", params={"exponent": 3.0}
                )
            ),
            node_profiles={
                "gw": NodeProfile(
                    profile_id="gw",
                    role=NodeRole.GATEWAY,
                    mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0"),
                    interfaces=(iface,),
                ),
                "ue": NodeProfile(
                    profile_id="ue",
                    role=NodeRole.TERMINAL,
                    mobility=ModelSpecRef(
                        type="mob.trajectory_trace.v1",
                        version="1.0.0",
                        params={"asset_id": asset.asset_id},
                    ),
                    interfaces=(iface,),
                ),
            },
            nodes={
                "gw": HeterogeneousNodeSpec(
                    node_id="gw", profile_id="gw", position_m=(0.0, 0.0, 10.0)
                ),
                "ue": HeterogeneousNodeSpec(
                    node_id="ue", profile_id="ue", position_m=(5.0, 0.0, 1.5)
                ),
            },
            logical_links={
                "ul": LogicalLinkSpec(
                    link_id="ul",
                    src_node_id="ue",
                    src_interface_id="rf0",
                    dst_node_id="gw",
                    dst_interface_id="rf0",
                )
            },
            traffic_flows={
                "f1": TrafficFlowSpec(
                    flow_id="f1",
                    src_node_id="ue",
                    dst_node_id="gw",
                    model=ModelSpecRef(
                        type="traffic.cbr.v1", version="1.0.0", params={"rate_pps": 10.0}
                    ),
                    start_s=0.0,
                    stop_s=1.0,
                    packet_size_bytes=64,
                )
            },
            data_bindings=(
                DataBindingEntry(
                    asset_id=asset.asset_id,
                    asset_version=asset.version,
                    binding_map=BindingMap(raw_to_node_id={"dev-1": "ue"}),
                ),
            ),
        )
        executor = RunExecutor()
        plan = executor.compile(spec, store)
        adapter = ReferenceDiscreteEventAdapter()
        adapter.set_asset_paths(
            {(asset.asset_id, asset.version): store.verify_file_sha256(asset.uri, asset.sha256)}
        )
        adapter.prepare(plan, {}, 1)
        snap_t0 = adapter.snapshot_views(["node:ue"])["node:ue"]
        assert snap_t0.extra["position_m"] == pytest.approx([10.0, 0.0, 1.5])
        adapter.step_until(0.5)
        snap_mid = adapter.snapshot_views(["node:ue"])["node:ue"]
        assert snap_mid.extra["position_m"] == pytest.approx([60.0, 0.0, 1.5])
        assert snap_mid.extra["velocity_mps"] == pytest.approx([100.0, 0.0, 0.0])
        adapter.close()


def test_ephemeris_asset_drives_satellite_orbit_mobility_at_runtime(tmp_path: Path) -> None:
    eph_path = tmp_path / "ephemeris.parquet"
    table = pa.table(
        {
            "node_id": ["sat-0", "sat-0"],
            "sim_time_s": [0.0, 10.0],
            "x_m": [7_000_000.0, 7_000_000.0],
            "y_m": [0.0, 75_000.0],
            "z_m": [0.0, 0.0],
            "vx_mps": [0.0, 0.0],
            "vy_mps": [7500.0, 7500.0],
            "vz_mps": [0.0, 0.0],
        },
        schema=EPHEMERIS_SCHEMA,
    )
    pq.write_table(table, eph_path)
    store_reader = EphemerisTraceStore.from_parquet(eph_path)
    mid = store_reader.state_at("sat-0", 5.0)
    assert mid is not None
    assert mid.position_m == pytest.approx([7_000_000.0, 37_500.0, 0.0])
    assert mid.velocity_mps == pytest.approx([0.0, 7500.0, 0.0])

    with SqliteArtifactStore(tmp_path / "store") as store:
        data = eph_path.read_bytes()
        uri, digest = store.put_bytes("assets", data, ".parquet")
        asset = CollectedDataAsset(
            asset_id="tle-snap",
            version="1.0.0",
            kind=DataAssetKind.EPHEMERIS,
            uri=uri,
            sha256=digest,
        )
        store.register_asset(asset)
        iface = RadioInterfaceSpec(
            interface_id="rf0",
            band_center_hz=2.0e9,
            bandwidth_hz=10e6,
            tx_power_dbm=30.0,
            antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
            protocol_stack=ModelSpecRef(
                type="mac.tdma.v1",
                version="1.0.0",
                params={"frame_duration_s": 0.01, "slots_per_frame": 2},
            ),
        )
        spec = ScenarioSpec(
            scenario_id="eph-runtime",
            version="1.0.0",
            duration_s=5.0,
            constellation_ref="starlink-gen1@1.0.0",
            environment=EnvironmentSpec(
                propagation=ModelSpecRef(type="prop.ntn_38_811.v1", version="1.0.0")
            ),
            node_profiles={
                "sat": NodeProfile(
                    profile_id="sat",
                    role=NodeRole.SATELLITE,
                    mobility=ModelSpecRef(
                        type="mob.orbit.v1",
                        version="1.0.0",
                        params={"ephemeris_asset_id": "tle-snap"},
                    ),
                    interfaces=(iface,),
                ),
                "ue": NodeProfile(
                    profile_id="ue",
                    role=NodeRole.TERMINAL,
                    mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0"),
                    interfaces=(iface,),
                ),
            },
            nodes={
                "sat-0": HeterogeneousNodeSpec(
                    node_id="sat-0",
                    profile_id="sat",
                    orbit=OrbitSlot(shell_id="shell-550-53", plane_index=0, satellite_index=0),
                ),
                "ue-0": HeterogeneousNodeSpec(
                    node_id="ue-0", profile_id="ue", position_m=(0.0, 0.0, 1.5)
                ),
            },
            logical_links={
                "svc": LogicalLinkSpec(
                    link_id="svc",
                    src_node_id="ue-0",
                    src_interface_id="rf0",
                    dst_node_id="sat-0",
                    dst_interface_id="rf0",
                    link_role=LinkRole.SERVICE,
                )
            },
            data_bindings=(
                DataBindingEntry(
                    asset_id="tle-snap",
                    asset_version="1.0.0",
                    binding_map=BindingMap(raw_to_node_id={"25544": "sat-0"}),
                ),
            ),
        )
        executor = RunExecutor()
        plan = executor.compile(spec, store)
        adapter = ReferenceDiscreteEventAdapter()
        adapter.set_asset_paths({("tle-snap", "1.0.0"): Path(eph_path)})
        adapter.prepare(plan, {}, 1)
        adapter.step_until(5.0)
        assert adapter._world is not None
        sat_state = adapter._world.satellites.satellite_state("sat-0", 5.0)
        assert sat_state.position_m == pytest.approx([7_000_000.0, 37_500.0, 0.0])
        adapter.close()


def test_random_waypoint_and_on_off_traffic_are_deterministic_and_checkpoint_safe(
    tmp_path: Path,
) -> None:
    bundle = compose_scenario(
        {
            "scenario_id": "rwp-on-off",
            "duration_s": 3.0,
            "nodes": [
                {
                    "node_id": "gw",
                    "role": "gateway",
                    "position_m": [0.0, 0.0, 10.0],
                    "center_freq_hz": 2.4e9,
                    "bandwidth_hz": 20e6,
                    "tx_power_dbm": 23.0,
                },
                {
                    "node_id": "ue",
                    "role": "terminal",
                    "position_m": [10.0, 10.0, 1.5],
                    "center_freq_hz": 2.4e9,
                    "bandwidth_hz": 20e6,
                    "tx_power_dbm": 20.0,
                    "mobility": {
                        "type": "random_waypoint",
                        "bounds_m": [-50.0, 50.0, -50.0, 50.0],
                        "min_speed_mps": 5.0,
                        "max_speed_mps": 10.0,
                        "pause_s": 0.2,
                    },
                },
            ],
            "flows": [
                {
                    "flow_id": "bursty",
                    "src_node_id": "ue",
                    "dst_node_id": "gw",
                    "rate_pps": 20.0,
                    "packet_size_bytes": 64,
                    "model": "on_off",
                    "on_duration_s": 0.5,
                    "off_duration_s": 0.5,
                    "distribution": "deterministic",
                }
            ],
        },
        base_seed=7,
    )
    with SqliteArtifactStore(tmp_path / "store") as store:
        executor = RunExecutor()
        plan = executor.compile(bundle.scenario, store)
        a1 = ReferenceDiscreteEventAdapter()
        a1.prepare(plan, {}, 7)
        a1.step_until(1.5)
        ckpt_path = tmp_path / "mid.ckpt"
        _, ckpt_sha = a1.save_checkpoint(ckpt_path)
        a1.step_until(3.0)
        res1 = a1.collect_results()
        pos1 = a1.snapshot_views(["node:ue"])["node:ue"].extra["position_m"]
        a1.close()

        a2 = ReferenceDiscreteEventAdapter()
        a2.load_checkpoint(ckpt_path, ckpt_sha)
        a2.prepare(plan, {}, 7)
        a2.step_until(3.0)
        res2 = a2.collect_results()
        pos2 = a2.snapshot_views(["node:ue"])["node:ue"].extra["position_m"]
        a2.close()

    assert pos1 == pos2
    assert pos1 != [10.0, 10.0, 1.5]
    # 3.0 s with 0.5 s ON / 0.5 s OFF deterministic bursts -> 3 bursts * 10 pkts = 30 generated
    assert res1.metrics_summary.total_e2e_packets_sent == 30
    assert res2.metrics_summary.total_e2e_packets_sent == 30
    assert (
        res1.metrics_summary.total_e2e_packets_delivered
        == res2.metrics_summary.total_e2e_packets_delivered
    )


def test_vectorized_channel_trace_store_from_table_matches_samples() -> None:
    schema = ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    rows = 500
    table = pa.table(
        {
            "src_node_id": ["a"] * rows,
            "src_interface_id": ["rf0"] * rows,
            "dst_node_id": ["b"] * rows,
            "dst_interface_id": ["rf0"] * rows,
            "sim_time_s": [float(i) * 0.01 for i in range(rows)],
            "path_loss_db": [50.0 + 0.1 * i for i in range(rows)],
            "sinr_db": [None] * rows,
            "ref_signal_power_dbm": [None] * rows,
            "noise_plus_interference_dbm": [None] * rows,
            "ref_signal_psd_dbm_per_hz": [None] * rows,
            "noise_plus_interference_psd_dbm_per_hz": [None] * rows,
            "psd_freq_centers_hz": [None] * rows,
            "psd_bin_bandwidth_hz": [None] * rows,
            "sample_source": ["model"] * rows,
        },
        schema=schema,
    )
    trace = ChannelTraceStore.from_table(table)
    key = trace.link_for("a", "rf0", "b", "rf0")
    assert key is not None
    assert trace.loss_at(key, 2.50) == pytest.approx(75.0)


def test_venue_import_origin_wgs84_3d_altitudes_holes_scenery_and_itu_materials() -> None:
    outer = [
        [120.0000, 30.0000, 10.0],
        [120.0010, 30.0000, 10.0],
        [120.0010, 30.0010, 10.0],
        [120.0000, 30.0010, 10.0],
        [120.0000, 30.0000, 10.0],
    ]
    hole = [
        [120.0003, 30.0003, 10.0],
        [120.0007, 30.0003, 10.0],
        [120.0007, 30.0007, 10.0],
        [120.0003, 30.0007, 10.0],
        [120.0003, 30.0003, 10.0],
    ]
    doc = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [outer, hole]},
                "properties": {"name": "Courtyard Hall", "height": 25.0, "material": "copper"},
            },
            {
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[120.0001, 30.0001, 2.5], [120.0009, 30.0009, 6.5]],
                },
                "properties": {"name": "Ramp"},
            },
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [120.0005, 30.0005, 1.0]},
                "properties": {"natural": "tree", "name": "Oak"},
            },
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [hole]},
                "properties": {"leisure": "park", "name": "Lawn"},
            },
        ],
    }
    venue = import_geojson_venue(
        json.dumps(doc),
        venue_id="courtyard-campus",
        name="Courtyard Campus",
        origin=(120.0005, 30.0005),
        height_datum="amsl",
        normalize_materials=True,
        preserve_holes=True,
    )
    assert venue.coordinate_system.origin_wgs84 is not None
    assert venue.coordinate_system.origin_wgs84[0] == pytest.approx(120.0005)
    assert venue.coordinate_system.origin_wgs84[1] == pytest.approx(30.0005)
    assert len(venue.obstacles) == 1
    obs = venue.obstacles[0]
    assert obs.material == "metal"
    assert obs.attenuation_db == 25.0
    assert obs.position_m[2] == pytest.approx(10.0)
    assert obs.size_m[2] == pytest.approx(15.0)
    assert venue.routes[0].waypoints_m[0][2] == pytest.approx(2.5)
    assert venue.routes[0].waypoints_m[1][2] == pytest.approx(6.5)
    assert {item.kind for item in venue.scenery} == {"tree", "green"}
    # A short link inside the courtyard hole sees clear line of sight!
    courtyard_los = trace_ray_occlusion((-5.0, 0.0, 15.0), (5.0, 0.0, 15.0), venue.obstacles)
    assert courtyard_los.occluded is False

    # OSM multipolygon relation + min_height + river scenery
    osm_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <osm version="0.6">
      <node id="1" lat="30.0000" lon="120.0000"/>
      <node id="2" lat="30.0000" lon="120.0010"/>
      <node id="3" lat="30.0010" lon="120.0010"/>
      <node id="4" lat="30.0010" lon="120.0000"/>
      <node id="5" lat="30.0002" lon="120.0000"/>
      <node id="6" lat="30.0002" lon="120.0010"/>
      <way id="10">
        <nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/>
      </way>
      <way id="20">
        <nd ref="5"/><nd ref="6"/>
        <tag k="waterway" v="river"/>
      </way>
      <relation id="100">
        <member type="way" ref="10" role="outer"/>
        <tag k="type" v="multipolygon"/>
        <tag k="building" v="yes"/>
        <tag k="min_height" v="6 m"/>
        <tag k="height" v="20 m"/>
        <tag k="building:material" v="stone"/>
      </relation>
    </osm>
    """
    osm_venue = import_osm_venue(
        osm_xml,
        venue_id="osm-rel",
        name="OSM Relation",
        normalize_materials=True,
    )
    assert len(osm_venue.obstacles) == 1
    assert osm_venue.obstacles[0].position_m[2] == pytest.approx(6.0)
    assert osm_venue.obstacles[0].size_m[2] == pytest.approx(14.0)
    assert osm_venue.obstacles[0].material == normalize_itu_material("stone") == "brick"
    assert [item.kind for item in osm_venue.scenery] == ["river"]


def test_geometry_materializer_venue_file_terrain_dem_and_incremental_ray_cache(
    tmp_path: Path,
) -> None:
    # Ridge of 30 m in the middle of a flat 100 m x 100 m DEM
    dem = InlineDemGrid(
        elevations_m=(
            (0.0, 30.0, 0.0),
            (0.0, 30.0, 0.0),
            (0.0, 30.0, 0.0),
        ),
        origin_x_m=0.0,
        origin_y_m=0.0,
        step_m=50.0,
    )
    from wsim.contracts import VenueObstacle

    wall = VenueObstacle(
        obstacle_id="wall-1",
        shape="box",
        position_m=(50.0, 20.0, 5.0),
        size_m=(4.0, 10.0, 10.0),
        attenuation_db=18.0,
    )
    venue = TwinVenue(
        venue_id="dem-venue",
        version="1.0.0",
        name="DEM Venue",
        kind=VenueKind.CAMPUS_3D,
        bounds_m=(0.0, 100.0, 0.0, 100.0, 0.0, 60.0),
        obstacles=(wall,),
        terrain_dem=dem,
    )
    venue_path = tmp_path / "venue.json"
    venue_path.write_text(venue.model_dump_json(), encoding="utf-8")

    clear_ray_cache()
    mat = GeometryPropagationMaterializer()
    links_v1 = [
        {
            "src_node_id": "a",
            "src_interface_id": "rf0",
            "dst_node_id": "b",
            "dst_interface_id": "rf0",
            "src_position_m": [10.0, 20.0, 2.0],
            "dst_position_m": [90.0, 20.0, 2.0],
        },
        {
            "src_node_id": "a",
            "src_interface_id": "rf0",
            "dst_node_id": "c",
            "dst_interface_id": "rf0",
            "src_position_m": [10.0, 80.0, 2.0],
            "dst_position_m": [90.0, 80.0, 2.0],
        },
    ]
    _, out1, _ = mat.materialize(
        {
            "venue_file": str(venue_path),
            "frequency_hz": 2.4e9,
            "sample_times_s": [0.0],
            "links": links_v1,
        },
        {},
        SeededRng(1, "mat"),
        tmp_path / "m1",
    )
    stats1 = ray_cache_stats()
    assert stats1["misses"] == 2
    assert stats1["hits"] == 0

    # Re-materialize moving only node c; link a->b hits the incremental ray cache!
    links_v2 = [
        links_v1[0],
        {**links_v1[1], "dst_position_m": [85.0, 80.0, 2.0]},
    ]
    _, out2, _ = mat.materialize(
        {
            "venue_file": str(venue_path),
            "frequency_hz": 2.4e9,
            "sample_times_s": [0.0],
            "links": links_v2,
        },
        {},
        SeededRng(1, "mat"),
        tmp_path / "m2",
    )
    stats2 = ray_cache_stats()
    assert stats2["hits"] >= 1
    assert sha256_of_file(out1) != sha256_of_file(out2)

    # Verify ridge diffraction loss increased path loss on clear-of-wall link a->c above FSPL
    t1 = pq.read_table(out1)
    rows = {r["dst_node_id"]: r["path_loss_db"] for r in t1.to_pylist()}
    fspl_80m = 20.0 * np.log10(4.0 * np.pi * 80.0 * 2.4e9 / 299_792_458.0)
    assert rows["c"] > fspl_80m + 10.0

    # CoverageService also accounts for venue.terrain_dem ridge loss!
    flat_venue = venue.model_copy(update={"terrain_dem": None, "obstacles": ()})
    ridge_venue = venue.model_copy(update={"obstacles": ()})
    bundle = compose_scenario(
        {
            "scenario_id": "cov-dem",
            "duration_s": 1.0,
            "nodes": [
                {
                    "node_id": "bs",
                    "role": "gateway",
                    "position_m": [10.0, 50.0, 5.0],
                    "center_freq_hz": 2.4e9,
                    "bandwidth_hz": 20e6,
                    "tx_power_dbm": 30.0,
                }
            ],
        },
        venue=flat_venue,
    )
    grid = CoverageGridSpec(bounds_m=(10.0, 90.0, 50.0, 60.0), step_m=40.0, height_m=2.0)
    svc = CoverageService()
    flat_cov = svc.field(flat_venue, grid, bundle.scenario)
    ridge_cov = svc.field(ridge_venue, grid, bundle.scenario)
    # At x = 90.0 (behind the 30 m ridge at x = 50.0), received power is lower than on flat ground
    assert ridge_cov.values[0][-1] < flat_cov.values[0][-1] - 5.0


def test_compose_scenario_scale_deduplication_per_band_tdma_and_hybrid_relay_ntn() -> None:
    # 1. >128 nodes (200 nodes) with deduplicate_profiles=True + per-band TDMA frames
    nodes = [
        {
            "node_id": "gw-24",
            "role": "gateway",
            "position_m": [0.0, 0.0, 10.0],
            "center_freq_hz": 2.4e9,
            "bandwidth_hz": 20e6,
            "tx_power_dbm": 30.0,
        },
        {
            "node_id": "gw-58",
            "role": "gateway",
            "position_m": [10.0, 0.0, 10.0],
            "center_freq_hz": 5.8e9,
            "bandwidth_hz": 20e6,
            "tx_power_dbm": 30.0,
        },
    ]
    links = []
    for idx in range(150):
        band = 2.4e9 if idx < 12 else 5.8e9
        gw = "gw-24" if idx < 12 else "gw-58"
        nid = f"ue-{idx}"
        nodes.append(
            {
                "node_id": nid,
                "role": "terminal",
                "position_m": [float(idx), 5.0, 1.5],
                "center_freq_hz": band,
                "bandwidth_hz": 20e6,
                "tx_power_dbm": 20.0,
            }
        )
        links.append({"src_node_id": nid, "dst_node_id": gw})
    large = compose_scenario(
        {
            "scenario_id": "scale-200",
            "duration_s": 1.0,
            "deduplicate_profiles": True,
            "nodes": nodes,
            "links": links,
        }
    )
    assert len(large.scenario.nodes) == 152
    # 2 gateways + 2 terminal band groups -> 4 unique NodeProfiles instead of 152!
    assert len(large.scenario.node_profiles) == 4
    # 2.4 GHz band has 1 gw + 12 terminals = 13 TDMA slots (not 152!)
    p_24 = large.scenario.node_profiles[large.scenario.nodes["ue-0"].profile_id]
    p_58 = large.scenario.node_profiles[large.scenario.nodes["ue-20"].profile_id]
    assert p_24.interfaces[0].protocol_stack.params["slots_per_frame"] == 13
    assert p_58.interfaces[0].protocol_stack.params["slots_per_frame"] == 139

    # 2. Hybrid multi-interface relay + directional antenna + EW sweep jammer + satellite node
    hybrid = compose_scenario(
        {
            "scenario_id": "hybrid-ntn-relay-ew",
            "duration_s": 2.0,
            "constellation_ref": "starlink-gen1@1.0.0",
            "ground_origin": {"latitude_deg": 30.0, "longitude_deg": 120.0, "altitude_m": 0.0},
            "environment": {
                "propagation": {"type": "prop.ntn_38_811.v1", "environment": "suburban"}
            },
            "nodes": [
                {
                    "node_id": "sat-0",
                    "role": "satellite",
                    "orbit": {"shell_id": "shell-550-53", "plane_index": 0, "satellite_index": 0},
                    "center_freq_hz": 12.0e9,
                    "bandwidth_hz": 50e6,
                    "tx_power_dbm": 38.0,
                },
                {
                    "node_id": "relay-0",
                    "role": "relay",
                    "position_m": [0.0, 0.0, 15.0],
                    "center_freq_hz": 2.4e9,
                    "bandwidth_hz": 20e6,
                    "tx_power_dbm": 25.0,
                    "interfaces": [
                        {
                            "interface_id": "rf0",
                            "center_freq_hz": 2.4e9,
                            "bandwidth_hz": 20e6,
                            "tx_power_dbm": 25.0,
                            "noise_figure_db": 4.0,
                        },
                        {
                            "interface_id": "rf1",
                            "center_freq_hz": 12.0e9,
                            "bandwidth_hz": 50e6,
                            "tx_power_dbm": 35.0,
                            "antenna": {
                                "type": "directional",
                                "max_gain_db": 32.0,
                                "beamwidth_3db_deg": 10.0,
                                "pointing_az_deg": 0.0,
                                "pointing_el_deg": 60.0,
                            },
                        },
                    ],
                },
                {
                    "node_id": "ue-0",
                    "role": "terminal",
                    "position_m": [25.0, 0.0, 1.5],
                    "center_freq_hz": 2.4e9,
                    "bandwidth_hz": 20e6,
                    "tx_power_dbm": 20.0,
                },
                {
                    "node_id": "jam-0",
                    "role": "jammer",
                    "position_m": [40.0, 10.0, 3.0],
                    "center_freq_hz": 2.4e9,
                    "bandwidth_hz": 20e6,
                    "tx_power_dbm": 30.0,
                },
            ],
            "links": [
                {
                    "src_node_id": "ue-0",
                    "src_interface_id": "rf0",
                    "dst_node_id": "relay-0",
                    "dst_interface_id": "rf0",
                    "link_role": "access",
                },
                {
                    "src_node_id": "relay-0",
                    "src_interface_id": "rf1",
                    "dst_node_id": "sat-0",
                    "dst_interface_id": "rf0",
                    "link_role": "service",
                },
            ],
            "flows": [
                {
                    "src_node_id": "ue-0",
                    "dst_node_id": "sat-0",
                    "rate_pps": 5.0,
                    "packet_size_bytes": 64,
                    "model": "on_off",
                }
            ],
            "jammers": [
                {
                    "node_id": "jam-0",
                    "waveform": "ew_profile",
                    "ew_profile": {
                        "profile": "sweep",
                        "band_low_hz": 2.39e9,
                        "band_high_hz": 2.41e9,
                        "sweep_period_s": 0.2,
                    },
                }
            ],
        }
    )
    assert hybrid.scenario.constellation_ref == "starlink-gen1@1.0.0"
    assert len(hybrid.scenario.node_profiles["relay-0"].interfaces) == 2
    assert (
        hybrid.scenario.node_profiles["relay-0"].interfaces[1].antenna.type == "ant.directional.v1"
    )
    assert hybrid.scenario.jammers["jammer-0"].waveform.type == "interf.ew_profile.v1"
