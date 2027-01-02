"""Wave 1 M5 tests: additive contracts and P0 fixes across physics, twin, adapters & compiler."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from wsim.adapters import (
    ADAPTERS_BY_KIND,
    LinkLossOrSnrAdapter,
    adapter_for,
)
from wsim.adapters.csv_walk_mapper import map_walk_csv
from wsim.compiler import compile_scenario
from wsim.contracts import (
    BindingMap,
    ChannelAuthorityMode,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    DataBindingEntry,
    EnvironmentSpec,
    GapPolicy,
    HeterogeneousNodeSpec,
    InlineDemGrid,
    JammerSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
    SemanticValidationError,
    TrafficFlowSpec,
    TwinSceneBundle,
    TwinVenue,
    TwinVenueRef,
    VenueCoordinateSystem,
    VenueKind,
    VenueObstacle,
    VenueRoute,
    sha256_canonical,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.realtime.validator import AcceptedRealtimeEvent, RealtimeEventValidator
from wsim.runtime import SimulationRunner
from wsim.scene_builders.scenario_composer import compose_scenario
from wsim.scene_builders.scene_assembler import assemble_scene
from wsim.store import SqliteArtifactStore
from wsim.twin._radio import OcclusionCache, Transmitter, link_budget, path_loss_db
from wsim.twin.estimator import LiveEstimator


def _model(kind: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=kind, version="1.0.0", params=params)


def _venue(
    obstacles: tuple[VenueObstacle, ...] = (), routes: tuple[VenueRoute, ...] = ()
) -> TwinVenue:
    return TwinVenue(
        venue_id="v-m5",
        version="1.0.0",
        name="M5 Venue",
        kind=VenueKind.CAMPUS_3D,
        bounds_m=(0.0, 200.0, 0.0, 200.0, 0.0, 100.0),
        obstacles=obstacles,
        routes=routes,
    )


def test_additive_contract_fields_omit_defaults_for_digest_parity() -> None:
    """Unset additive fields on contracts omit defaults for exact digest parity."""
    iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=_model("mac.tdma.v1"),
    )
    dumped_iface = iface.model_dump(mode="json")
    assert "propagation" not in dumped_iface
    assert "noise_figure_db" not in dumped_iface

    env = EnvironmentSpec(propagation=_model("prop.free_space.v1"))
    assert "fallback_propagation" not in env.model_dump(mode="json")

    venue = _venue()
    dumped_venue = venue.model_dump(mode="json")
    assert "terrain_dem" not in dumped_venue
    assert "terrain_dem_ref" not in dumped_venue
    assert "origin_wgs84" not in dumped_venue["coordinate_system"]

    # Setting inline terrain_dem and origin_wgs84 round-trips cleanly.
    dem_venue = venue.model_copy(
        update={
            "coordinate_system": VenueCoordinateSystem(origin_wgs84=(120.0, 30.0, 10.0)),
            "terrain_dem": InlineDemGrid(step_m=10.0, elevations_m=((0.0, 5.0), (5.0, 10.0))),
        }
    )
    round_trip = TwinVenue.model_validate(dem_venue.model_dump(mode="json"))
    assert round_trip.coordinate_system.origin_wgs84 == (120.0, 30.0, 10.0)
    assert round_trip.terrain_dem is not None
    assert round_trip.terrain_dem.elevations_m == ((0.0, 5.0), (5.0, 10.0))


def test_bounding_sphere_prefilter_does_not_cull_obstacle_containing_receiver() -> None:
    """Regression for _radio.py clamped-segment clearance formula bug."""
    tx = Transmitter("bs", (0.0, 0.0, 2.0), 20.0, 2.4e9, 20e6)
    rx = np.array([[10.0, 0.0, 2.0]], dtype=np.float64)
    # Center (15, 0, 2), size (16, 16, 10): spans x in [7, 23], directly covering rx at x=10.
    wall = VenueObstacle(
        obstacle_id="bldg-rx",
        shape="box",
        position_m=(15.0, 0.0, 2.0),
        size_m=(16.0, 16.0, 10.0),
        attenuation_db=18.0,
    )
    budget = link_budget(rx, [tx], propagation=_model("prop.free_space.v1"), obstacles=[wall])
    assert budget.occlusion_db[0, 0] > 0.0
    assert budget.occluding[0][0] == ("bldg-rx",)


def test_occlusion_cache_invalidates_when_obstacle_edited_in_place() -> None:
    """Editing an obstacle while keeping obstacle_id must not hit stale cached occlusion."""
    cache = OcclusionCache()
    tx = Transmitter("bs", (0.0, 0.0, 2.0), 20.0, 2.4e9, 20e6)
    rx = np.array([[50.0, 0.0, 2.0]], dtype=np.float64)
    wall_v1 = VenueObstacle(
        obstacle_id="w1",
        shape="box",
        position_m=(25.0, 0.0, 2.0),
        size_m=(4.0, 20.0, 10.0),
        attenuation_db=10.0,
    )
    wall_v2 = wall_v1.model_copy(update={"attenuation_db": 25.0})

    b1 = link_budget(
        rx, [tx], propagation=_model("prop.free_space.v1"), obstacles=[wall_v1], cache=cache
    )
    b2 = link_budget(
        rx, [tx], propagation=_model("prop.free_space.v1"), obstacles=[wall_v2], cache=cache
    )
    assert b2.occlusion_db[0, 0] > b1.occlusion_db[0, 0]


def test_link_budget_applies_directional_antenna_and_doppler_fading_exponent() -> None:
    """Directional antenna gain and doppler_fast_fading exponent are honored in _radio.py."""
    dir_ant = _model(
        "ant.directional.v1",
        max_gain_db=15.0,
        beamwidth_deg=30.0,
        sidelobe_gain_db=-10.0,
        pointing_az_deg=0.0,
        pointing_el_deg=0.0,
    )
    tx_east = Transmitter("bs", (0.0, 0.0, 2.0), 20.0, 2.4e9, 20e6, antenna=dir_ant)
    pts = np.array([[50.0, 0.0, 2.0], [-50.0, 0.0, 2.0]], dtype=np.float64)
    budget = link_budget(pts, [tx_east], propagation=_model("prop.free_space.v1"))
    assert budget.received_dbm[0, 0] > budget.received_dbm[1, 0] + 15.0

    # prop.doppler_fast_fading.v1 must use its log-distance exponent (not free space).
    loss_fading = float(
        path_loss_db(_model("prop.doppler_fast_fading.v1", exponent=3.5), 100.0, 2.4e9)
    )
    loss_fs = float(path_loss_db(_model("prop.free_space.v1"), 100.0, 2.4e9))
    assert loss_fading > loss_fs + 20.0


def test_live_estimator_filters_out_of_band_jammers_and_handles_partial_band_overlap() -> None:
    """Out-of-band jammers must not degrade SINR; in-band jammers must."""
    base_iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=_model("mac.tdma.v1"),
    )
    oob_jammer_iface = base_iface.model_copy(update={"band_center_hz": 5.8e9, "tx_power_dbm": 40.0})
    inband_jammer_iface = base_iface.model_copy(
        update={"band_center_hz": 2.405e9, "tx_power_dbm": 40.0}
    )

    def make_scene(jam_iface: RadioInterfaceSpec | None) -> TwinSceneBundle:
        profiles = {
            "bs": NodeProfile(
                profile_id="bs",
                role=NodeRole.GATEWAY,
                mobility=_model("mob.static.v1"),
                interfaces=(base_iface,),
            ),
            "ue": NodeProfile(
                profile_id="ue",
                role=NodeRole.TERMINAL,
                mobility=_model("mob.static.v1"),
                interfaces=(base_iface,),
            ),
        }
        nodes = {
            "bs": HeterogeneousNodeSpec(node_id="bs", profile_id="bs", position_m=(0.0, 0.0, 10.0)),
            "ue": HeterogeneousNodeSpec(node_id="ue", profile_id="ue", position_m=(50.0, 0.0, 1.5)),
        }
        jammers: dict[str, JammerSpec] = {}
        if jam_iface is not None:
            profiles["jam"] = NodeProfile(
                profile_id="jam",
                role=NodeRole.JAMMER,
                mobility=_model("mob.static.v1"),
                interfaces=(jam_iface,),
            )
            nodes["jam"] = HeterogeneousNodeSpec(
                node_id="jam", profile_id="jam", position_m=(55.0, 0.0, 5.0)
            )
            jammers["j1"] = JammerSpec(
                jammer_id="j1",
                node_id="jam",
                interface_id="rf0",
                waveform=_model("jammer.barrage.v1"),
            )
        venue = _venue()
        spec = ScenarioSpec(
            scenario_id="est-band",
            duration_s=1.0,
            environment=EnvironmentSpec(propagation=_model("prop.free_space.v1")),
            node_profiles=profiles,
            nodes=nodes,
            logical_links={
                "l1": LogicalLinkSpec(
                    link_id="l1",
                    src_node_id="ue",
                    src_interface_id="rf0",
                    dst_node_id="bs",
                    dst_interface_id="rf0",
                )
            },
            jammers=jammers,
        )
        return TwinSceneBundle(
            bundle_id="est-band",
            name="est",
            venue=TwinVenueRef(
                venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
            ),
            scenario=spec,
        )

    est = LiveEstimator()
    clean = est.estimate(make_scene(None), ())["terminals"][0]["sinr_db"]
    oob = est.estimate(make_scene(oob_jammer_iface), ())["terminals"][0]["sinr_db"]
    inband = est.estimate(make_scene(inband_jammer_iface), ())["terminals"][0]["sinr_db"]
    assert oob == pytest.approx(clean, abs=1e-9)
    assert inband < clean - 20.0


def test_manet_relays_measure_peer_relays_and_gateways_in_live_world() -> None:
    """RELAY nodes with peer links populate neighbor_rsrp_dbm (excluding self) for MANET."""
    iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=_model("mac.tdma.v1"),
    )
    spec = ScenarioSpec(
        scenario_id="manet-meas",
        duration_s=0.5,
        environment=EnvironmentSpec(propagation=_model("prop.free_space.v1")),
        node_profiles={
            "relay": NodeProfile(
                profile_id="relay",
                role=NodeRole.RELAY,
                mobility=_model("mob.static.v1"),
                interfaces=(iface,),
            ),
            "gw": NodeProfile(
                profile_id="gw",
                role=NodeRole.GATEWAY,
                mobility=_model("mob.static.v1"),
                interfaces=(iface,),
            ),
        },
        nodes={
            "r1": HeterogeneousNodeSpec(
                node_id="r1", profile_id="relay", position_m=(0.0, 0.0, 5.0)
            ),
            "r2": HeterogeneousNodeSpec(
                node_id="r2", profile_id="relay", position_m=(40.0, 0.0, 5.0)
            ),
            "gw": HeterogeneousNodeSpec(
                node_id="gw", profile_id="gw", position_m=(80.0, 0.0, 10.0)
            ),
        },
        logical_links={
            "l1": LogicalLinkSpec(
                link_id="l1",
                src_node_id="r1",
                src_interface_id="rf0",
                dst_node_id="r2",
                dst_interface_id="rf0",
                link_role=LinkRole.RELAY,
            ),
            "l2": LogicalLinkSpec(
                link_id="l2",
                src_node_id="r2",
                src_interface_id="rf0",
                dst_node_id="gw",
                dst_interface_id="rf0",
                link_role=LinkRole.RELAY,
            ),
        },
    )
    plan = compile_scenario(spec, reference_capability_manifest())
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, seed=1)
    adapter.step_until(0.0)
    views = adapter.snapshot_views(["node:r1", "node:r2"])
    assert set(views["node:r1"].extra["neighbor_rsrp_dbm"]) == {"r2", "gw"}
    assert "r1" not in views["node:r1"].extra["neighbor_rsrp_dbm"]
    assert (
        views["node:r1"].extra["neighbor_rsrp_dbm"]["r2"]
        > views["node:r1"].extra["neighbor_rsrp_dbm"]["gw"]
    )
    adapter.close()


def test_hybrid_channel_authority_and_fallback_model_run_end_to_end(tmp_path: Path) -> None:
    """Mixing MEASURED_LOSS_TRACE (with FALLBACK_MODEL) and PHYSICAL_MODEL compiles and executes."""
    store = SqliteArtifactStore(tmp_path / "store")
    raw_path = tmp_path / "trace.json"
    # Gap at t=0.2s (samples at 0.0 and 0.4s -> gap policy FALLBACK_MODEL invoked during run)
    raw_path.write_text(
        json.dumps(
            [
                {
                    "timestamp": 0.0,
                    "src_node_id": "raw_a",
                    "dst_node_id": "raw_b",
                    "path_loss_db": 70.0,
                },
                {
                    "timestamp": 0.1,
                    "src_node_id": "raw_a",
                    "dst_node_id": "raw_b",
                    "path_loss_db": 70.0,
                },
                {
                    "timestamp": 0.4,
                    "src_node_id": "raw_a",
                    "dst_node_id": "raw_b",
                    "path_loss_db": 70.0,
                },
            ]
        ),
        encoding="utf-8",
    )
    binding_map = BindingMap(raw_to_node_id={"raw_a": "a", "raw_b": "b"})
    alignment = DataAlignmentPolicy(gap_policy=GapPolicy.FALLBACK_MODEL)
    from wsim.adapters import ingest_asset

    asset = ingest_asset(
        LinkLossOrSnrAdapter(), str(raw_path), "hybrid-trace", "1", binding_map, alignment, store
    )
    measured_iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=_model("mac.tdma.v1"),
        channel_mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
    )
    physical_iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=5.8e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=_model("mac.tdma.v1"),
        channel_mode=ChannelAuthorityMode.PHYSICAL_MODEL,
        propagation=_model("prop.free_space.v1"),
        noise_figure_db=3.0,
    )
    spec = ScenarioSpec(
        scenario_id="hybrid-m5",
        duration_s=0.4,
        environment=EnvironmentSpec(
            propagation=_model("prop.passthrough.v1", interference_coupling_exponent=3.0),
            fallback_propagation=_model("prop.free_space.v1"),
        ),
        node_profiles={
            "meas": NodeProfile(
                profile_id="meas",
                role=NodeRole.TERMINAL,
                mobility=_model("mob.static.v1"),
                interfaces=(measured_iface,),
            ),
            "phys": NodeProfile(
                profile_id="phys",
                role=NodeRole.TERMINAL,
                mobility=_model("mob.static.v1"),
                interfaces=(physical_iface,),
            ),
        },
        nodes={
            "a": HeterogeneousNodeSpec(node_id="a", profile_id="meas", position_m=(0.0, 0.0, 1.5)),
            "b": HeterogeneousNodeSpec(node_id="b", profile_id="meas", position_m=(30.0, 0.0, 1.5)),
            "c": HeterogeneousNodeSpec(node_id="c", profile_id="phys", position_m=(0.0, 10.0, 1.5)),
            "d": HeterogeneousNodeSpec(
                node_id="d", profile_id="phys", position_m=(30.0, 10.0, 1.5)
            ),
        },
        logical_links={
            "l_m": LogicalLinkSpec(
                link_id="l_m",
                src_node_id="a",
                src_interface_id="rf0",
                dst_node_id="b",
                dst_interface_id="rf0",
            ),
            "l_p": LogicalLinkSpec(
                link_id="l_p",
                src_node_id="c",
                src_interface_id="rf0",
                dst_node_id="d",
                dst_interface_id="rf0",
            ),
        },
        traffic_flows={
            "f_m": TrafficFlowSpec(
                flow_id="f_m",
                src_node_id="a",
                dst_node_id="b",
                model=_model("traffic.cbr.v1", rate_pps=20.0),
                start_s=0.0,
                stop_s=0.4,
            ),
            "f_p": TrafficFlowSpec(
                flow_id="f_p",
                src_node_id="c",
                dst_node_id="d",
                model=_model("traffic.cbr.v1", rate_pps=20.0),
                start_s=0.0,
                stop_s=0.4,
            ),
        },
        data_bindings=(
            DataBindingEntry(
                asset_id=asset.asset_id,
                asset_version=asset.version,
                binding_map=binding_map,
                alignment=alignment,
            ),
        ),
    )
    plan = compile_scenario(spec, reference_capability_manifest(), store=store)
    store.save_build_plan(plan)
    manifest = SimulationRunner()(plan, ReferenceDiscreteEventAdapter(), store)
    assert manifest.metrics_summary.total_e2e_packets_delivered > 0
    store.close()


def test_compiler_rejects_mismatched_slot_category_and_invalid_bounds() -> None:
    """Compiler enforces primitive category per slot, band bounds, and TDMA slots."""
    iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=_model("mac.tdma.v1"),
    )
    base = ScenarioSpec(
        scenario_id="bad-cat",
        duration_s=1.0,
        environment=EnvironmentSpec(propagation=_model("ant.isotropic.v1")),
        node_profiles={
            "t": NodeProfile(
                profile_id="t",
                role=NodeRole.TERMINAL,
                mobility=_model("mob.static.v1"),
                interfaces=(iface,),
            )
        },
        nodes={"a": HeterogeneousNodeSpec(node_id="a", profile_id="t")},
    )
    with pytest.raises(SemanticValidationError, match="category"):
        compile_scenario(base, reference_capability_manifest())

    bad_band = base.model_copy(
        update={
            "environment": EnvironmentSpec(propagation=_model("prop.free_space.v1")),
            "node_profiles": {
                "t": NodeProfile(
                    profile_id="t",
                    role=NodeRole.TERMINAL,
                    mobility=_model("mob.static.v1"),
                    interfaces=(
                        iface.model_copy(update={"band_center_hz": 5e6, "bandwidth_hz": 20e6}),
                    ),
                )
            },
        }
    )
    with pytest.raises(SemanticValidationError, match="lower band edge"):
        compile_scenario(bad_band, reference_capability_manifest())


def test_walk_csv_to_link_adapter_and_realtime_path_loss_and_all_6_adapters(tmp_path: Path) -> None:
    """All 6 adapters resolve via adapter_for; walk CSV feeds link adapter & validator."""
    assert set(ADAPTERS_BY_KIND) == set(DataAssetKind)
    for kind in DataAssetKind:
        assert adapter_for(kind) is not None

    csv_text = (
        "timestamp,x_m,y_m,object_id,dst_node_id,rsrp_dbm\n"
        "0,10,20,raw_u,raw_g,-85.0\n"
        "1,15,20,raw_u,raw_g,-87.0\n"
    )
    mapped = map_walk_csv(csv_text, node_id_map={"raw_u": "ue-1", "raw_g": "gnb-1"})
    raw_json = tmp_path / "walk_links.json"
    raw_json.write_text(json.dumps(list(mapped.link_rows)), encoding="utf-8")
    asset: CollectedDataAsset = LinkLossOrSnrAdapter().convert(
        str(raw_json), "walk-link", "1", mapped.binding_map, DataAlignmentPolicy(), tmp_path / "out"
    )
    assert asset.has_reference_signal_power_s is True
    assert asset.kind is DataAssetKind.LINK_LOSS_OR_SNR

    # path_loss_db-only walk CSV passes RealtimeEventValidator.
    pl_csv = "timestamp,x_m,y_m,path_loss_db\n0,10,20,95.5\n1,20,20,98.0\n"
    pl_mapped = map_walk_csv(pl_csv)
    validator = RealtimeEventValidator(pl_mapped.binding_map)
    now = datetime(1970, 1, 1, 0, 0, 1, tzinfo=UTC)
    checked = [
        validator.check(event, index=idx, now_utc=now)
        for idx, event in enumerate(pl_mapped.measured_walk.events)
    ]
    assert all(isinstance(item, AcceptedRealtimeEvent) for item in checked)


def test_3d_uav_route_z_deltas_preserved_in_assembler_and_composer() -> None:
    """3D routes preserve Z deltas in both assemble_scene and compose_scenario."""
    uav_route = VenueRoute(
        route_id="uav-climb",
        waypoints_m=((10.0, 10.0, 10.0), (50.0, 10.0, 40.0), (100.0, 10.0, 20.0)),
        default_speed_mps=5.0,
    )
    venue = _venue(routes=(uav_route,))
    assembled = assemble_scene(
        venue,
        template="corridor_handover",
        bundle_id="uav-a",
        name="UAV A",
        num_gateways=2,
        num_terminals=1,
    )
    t_profile = assembled.scenario.node_profiles[assembled.scenario.nodes["term_0"].profile_id]
    z_vals_a = [wp[2] for wp in t_profile.mobility.params["waypoints_m"]]
    assert max(z_vals_a) == pytest.approx(30.0)

    composed = compose_scenario(
        {
            "scenario_id": "uav-c",
            "duration_s": 10.0,
            "nodes": [
                {
                    "node_id": "g1",
                    "role": "gateway",
                    "position_m": [10.0, 10.0, 20.0],
                    "center_freq_hz": 2.4e9,
                    "bandwidth_hz": 20e6,
                    "tx_power_dbm": 30.0,
                },
                {
                    "node_id": "u1",
                    "role": "terminal",
                    "position_m": [10.0, 10.0, 10.0],
                    "center_freq_hz": 2.4e9,
                    "bandwidth_hz": 20e6,
                    "tx_power_dbm": 20.0,
                    "route_id": "uav-climb",
                },
            ],
        },
        venue=venue,
    )
    u_profile = composed.scenario.node_profiles["u1"]
    z_vals_c = [wp[2] for wp in u_profile.mobility.params["waypoints_m"]]
    assert max(z_vals_c) == pytest.approx(30.0)
