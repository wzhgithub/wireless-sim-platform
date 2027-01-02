"""Wave 3 M5 tests: simulation speedups, M4 primitive wiring, PHY/MAC/NTN fidelity & Twin."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    ApplyBoundary,
    ChannelAuthorityMode,
    ConfidenceLevel,
    CoverageFieldResponse,
    CoverageGridSpec,
    EnvironmentSpec,
    FailureReasonCode,
    HeterogeneousNodeSpec,
    JammerSpec,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    OutOfRangePolicy,
    RadioInterfaceSpec,
    ScenarioSpec,
    ScheduledKnobCommit,
    StationRecommendationRequest,
    TrafficFlowSpec,
    TwinSceneBundle,
    TwinVenueRef,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig, UnifiedAdjudicationChain, WantedChannel
from wsim.engine_ref.ntn_channel import bessel_j1, circular_aperture_pattern_db
from wsim.engine_ref.orbits import (
    circular_orbit_state,
    ground_position_m,
    j2_orbit_state,
    wgs84_ground_position_m,
)
from wsim.engine_ref.physics import (
    InterfererInterval,
    eesm_sinr_db,
    nr_eesm_beta,
    split_time_chunks,
)
from wsim.runtime import run_simulation
from wsim.store import SqliteArtifactStore
from wsim.twin.coverage import CoverageService, MeasuredPoint
from wsim.twin.recommend import StationRecommender


def _m(kind: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=kind, version="1.0.0", params=params)


def _two_node_scenario(
    *,
    scenario_id: str = "w3-pair",
    propagation: ModelSpecRef | None = None,
    mac_a: ModelSpecRef | None = None,
    mac_b: ModelSpecRef | None = None,
    pos_a: tuple[float, float, float] = (0.0, 0.0, 10.0),
    pos_b: tuple[float, float, float] = (100.0, 0.0, 10.0),
    freq_a: float = 2.4e9,
    freq_b: float = 2.4e9,
    tx_power_a: float = 20.0,
    duration_s: float = 0.2,
    rate_pps: float = 20.0,
    extra_nodes: dict[str, HeterogeneousNodeSpec] | None = None,
    extra_profiles: dict[str, NodeProfile] | None = None,
    extra_links: dict[str, LogicalLinkSpec] | None = None,
    extra_flows: dict[str, TrafficFlowSpec] | None = None,
    jammers: dict[str, JammerSpec] | None = None,
) -> ScenarioSpec:
    iface_a = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=freq_a,
        bandwidth_hz=20e6,
        tx_power_dbm=tx_power_a,
        antenna=_m("ant.isotropic.v1"),
        protocol_stack=mac_a
        or _m("mac.tdma.v1", frame_duration_s=0.01, slots_per_frame=2, tx_slots=[0]),
    )
    iface_b = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=freq_b,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_m("ant.isotropic.v1"),
        protocol_stack=mac_b
        or _m("mac.tdma.v1", frame_duration_s=0.01, slots_per_frame=2, tx_slots=[1]),
    )
    profiles = {
        "pa": NodeProfile(
            profile_id="pa",
            role=NodeRole.GATEWAY,
            mobility=_m("mob.static.v1"),
            interfaces=(iface_a,),
        ),
        "pb": NodeProfile(
            profile_id="pb",
            role=NodeRole.TERMINAL,
            mobility=_m("mob.static.v1"),
            interfaces=(iface_b,),
        ),
        **(extra_profiles or {}),
    }
    nodes = {
        "a": HeterogeneousNodeSpec(node_id="a", profile_id="pa", position_m=pos_a),
        "b": HeterogeneousNodeSpec(node_id="b", profile_id="pb", position_m=pos_b),
        **(extra_nodes or {}),
    }
    links = {
        "l_ab": LogicalLinkSpec(
            link_id="l_ab",
            src_node_id="a",
            src_interface_id="rf0",
            dst_node_id="b",
            dst_interface_id="rf0",
        ),
        **(extra_links or {}),
    }
    flows = {
        "f1": TrafficFlowSpec(
            flow_id="f1",
            src_node_id="a",
            dst_node_id="b",
            model=_m("traffic.cbr.v1", rate_pps=rate_pps),
            start_s=0.0,
            stop_s=duration_s,
            packet_size_bytes=120,
        ),
        **(extra_flows or {}),
    }
    return ScenarioSpec(
        scenario_id=scenario_id,
        duration_s=duration_s,
        environment=EnvironmentSpec(propagation=propagation or _m("prop.free_space.v1")),
        node_profiles=profiles,
        nodes=nodes,
        logical_links=links,
        traffic_flows=flows,
        jammers=jammers or {},
    )


def _run(spec: ScenarioSpec, tmp_path: Any) -> Any:
    manifest = reference_capability_manifest()
    plan = compile_scenario(spec, manifest)
    store = SqliteArtifactStore(tmp_path / f"store-{spec.scenario_id}")
    try:
        store.save_build_plan(plan)
        return run_simulation(plan, ReferenceDiscreteEventAdapter(), store)
    finally:
        store.close()


# -- Wave 3A: Vectorization & algorithmic speedups -----------------------------------------------


def test_vectorized_circular_aperture_matches_scalar_bessel_j1() -> None:
    xs = np.array([-15.0, -8.5, -2.0, -1e-8, 0.0, 1e-8, 1.616339948310703, 5.5, 8.0, 25.0])
    vec = circular_aperture_pattern_db(xs)
    for x, got in zip(xs.tolist(), vec.tolist(), strict=True):
        if abs(x) < 1e-6:
            expected = 0.0
        else:
            ratio = bessel_j1(x) / x
            expected = 10.0 * math.log10(max(4.0 * ratio * ratio, 1e-30))
        assert math.isclose(got, expected, rel_tol=1e-12, abs_tol=1e-12)


def test_sweep_line_split_time_chunks_matches_reference_order() -> None:
    ivs = [
        InterfererInterval(0.0, 0.5, -120.0, 0.0, 2.4e9, 2.42e9, False),
        InterfererInterval(0.2, 0.8, -110.0, 0.0, 2.4e9, 2.42e9, True),
        InterfererInterval(0.5, 1.0, -115.0, 0.0, 2.4e9, 2.42e9, False),
    ]
    chunks = split_time_chunks(0.0, 1.0, ivs)
    assert [(c.start_s, c.end_s, len(c.interferers)) for c in chunks] == [
        (0.0, 0.2, 1),
        (0.2, 0.5, 2),
        (0.5, 0.8, 2),
        (0.8, 1.0, 1),
    ]
    assert chunks[1].interferers == (ivs[0], ivs[1])


def test_lazy_pulsed_jammer_does_not_flood_event_heap_at_startup(tmp_path: Any) -> None:
    # 10 s run with 1 ms pulse period = 10,000 pulses; lazy heap holds O(1) events at startup.
    j_iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_m("ant.isotropic.v1"),
        protocol_stack=_m("mac.tx_only.v1"),
    )
    spec = _two_node_scenario(
        scenario_id="lazy-pulse",
        duration_s=10.0,
        rate_pps=2.0,
        extra_profiles={
            "pj": NodeProfile(
                profile_id="pj",
                role=NodeRole.JAMMER,
                mobility=_m("mob.static.v1"),
                interfaces=(j_iface,),
            )
        },
        extra_nodes={
            "j0": HeterogeneousNodeSpec(node_id="j0", profile_id="pj", position_m=(50.0, 0.0, 10.0))
        },
        jammers={
            "j": JammerSpec(
                jammer_id="j",
                node_id="j0",
                interface_id="rf0",
                waveform=_m("jammer.pulsed.v1", pulse_period_s=0.001, duty_cycle=0.5),
                start_s=0.0,
                stop_s=10.0,
            )
        },
    )
    plan = compile_scenario(spec, reference_capability_manifest())
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, 1)
    assert adapter._world is not None
    # Upfront heap had 20,000 events before; with lazy self-rescheduling it has < 50!
    assert len(adapter._world._queue) < 50


# -- Wave 3B: M4 3-primitive engine wiring -------------------------------------------------------


def test_terrain_dem_primitive_diffraction_degrades_ridge_path(tmp_path: Any) -> None:
    flat_dem = {
        "elevations_m": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
        "origin_xy_m": [0.0, -50.0],
        "step_m": 50.0,
    }
    ridge_dem = {
        "elevations_m": [[0.0, 120.0, 0.0], [0.0, 120.0, 0.0], [0.0, 120.0, 0.0]],
        "origin_xy_m": [0.0, -50.0],
        "step_m": 50.0,
    }
    flat_run = _run(
        _two_node_scenario(
            scenario_id="dem-flat",
            propagation=_m("prop.terrain_dem.v1", dem=flat_dem),
            pos_a=(0.0, 0.0, 10.0),
            pos_b=(100.0, 0.0, 10.0),
        ),
        tmp_path,
    )
    ridge_run = _run(
        _two_node_scenario(
            scenario_id="dem-ridge",
            propagation=_m("prop.terrain_dem.v1", dem=ridge_dem),
            pos_a=(0.0, 0.0, 10.0),
            pos_b=(100.0, 0.0, 10.0),
        ),
        tmp_path,
    )
    assert flat_run.metrics_summary.mean_sinr_db is not None
    assert ridge_run.metrics_summary.mean_sinr_db is not None
    # A 120 m ridge blocking a 10 m LOS path adds significant ITU-R P.526 knife-edge loss (>20 dB).
    assert flat_run.metrics_summary.mean_sinr_db - ridge_run.metrics_summary.mean_sinr_db > 20.0


def test_ntn_rain_primitive_attenuates_ka_band_slant_path(tmp_path: Any) -> None:
    clear = _run(
        _two_node_scenario(
            scenario_id="rain-clear",
            propagation=_m("prop.ntn_rain.v1", rain_rate_mm_h=0.0),
            pos_a=(0.0, 0.0, 10.0),
            pos_b=(1000.0, 0.0, 1000.0),
            freq_a=20e9,
            freq_b=20e9,
        ),
        tmp_path,
    )
    storm = _run(
        _two_node_scenario(
            scenario_id="rain-storm",
            propagation=_m("prop.ntn_rain.v1", rain_rate_mm_h=80.0, rain_height_km=4.5),
            pos_a=(0.0, 0.0, 10.0),
            pos_b=(1000.0, 0.0, 1000.0),
            freq_a=20e9,
            freq_b=20e9,
        ),
        tmp_path,
    )
    assert clear.metrics_summary.mean_sinr_db is not None
    assert storm.metrics_summary.mean_sinr_db is not None
    assert clear.metrics_summary.mean_sinr_db - storm.metrics_summary.mean_sinr_db > 5.0


@pytest.mark.parametrize(
    "ew_params",
    [
        {"profile": "reactive", "reaction_delay_s": 0.0, "dwell_s": 0.05},
        {"profile": "follower", "jam_bandwidth_hz": 20e6, "tracking_error_hz": 0.0},
        {
            "profile": "sweep",
            "band_low_hz": 2.39e9,
            "band_high_hz": 2.41e9,
            "sweep_bandwidth_hz": 20e6,
            "sweep_period_s": 0.05,
        },
    ],
)
def test_ew_profile_primitive_jams_live_link(ew_params: dict[str, Any], tmp_path: Any) -> None:
    j_iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=45.0,
        antenna=_m("ant.isotropic.v1"),
        protocol_stack=_m("mac.tx_only.v1"),
    )
    base = _run(_two_node_scenario(scenario_id=f"ew-base-{ew_params['profile']}"), tmp_path)
    jammed = _run(
        _two_node_scenario(
            scenario_id=f"ew-{ew_params['profile']}",
            extra_profiles={
                "pj": NodeProfile(
                    profile_id="pj",
                    role=NodeRole.JAMMER,
                    mobility=_m("mob.static.v1"),
                    interfaces=(j_iface,),
                )
            },
            extra_nodes={
                "j0": HeterogeneousNodeSpec(
                    node_id="j0", profile_id="pj", position_m=(90.0, 0.0, 10.0)
                )
            },
            jammers={
                "j": JammerSpec(
                    jammer_id="j",
                    node_id="j0",
                    interface_id="rf0",
                    waveform=_m("interf.ew_profile.v1", **ew_params),
                    start_s=0.0,
                    stop_s=0.2,
                )
            },
        ),
        tmp_path,
    )
    assert base.metrics_summary.e2e_delivery_ratio == 1.0
    assert jammed.metrics_summary.e2e_delivery_ratio < base.metrics_summary.e2e_delivery_ratio


# -- Wave 3B: Opt-in PHY / MAC / NTN fidelity ----------------------------------------------------


def test_nr_eesm_beta_and_harq_chase_ir_soft_combining() -> None:
    assert nr_eesm_beta(0) < nr_eesm_beta(15) < nr_eesm_beta(28)
    # Different beta produces distinct EESM over unequal chunks.
    e_unity = eesm_sinr_db([-2.0, 12.0], [0.5, 0.5], beta=1.0)
    e_nr = eesm_sinr_db([-2.0, 12.0], [0.5, 0.5], beta=nr_eesm_beta(20))
    assert e_nr > e_unity

    # HARQ Chase & IR combining lift a marginal packet from failure to delivery on retry.
    phy = PhyConfig(eesm_beta_profile="nr_3gpp", use_nr_mcs_table=True)
    chain = UnifiedAdjudicationChain(
        phy=phy,
        per_table=None,
        out_of_range_policy=OutOfRangePolicy.FAIL_FAST,
        seed=7,
    )
    wanted = WantedChannel(
        mode=ChannelAuthorityMode.PHYSICAL_MODEL,
        thermal_noise_dbm=-100.0,
        rx_power_dbm=-97.0,  # 3.0 dB SINR per attempt (below MCS 10 threshold ~4.5 dB)
        noise_dbm=-100.0,
    )
    first = chain.adjudicate(wanted, [], payload_bytes=200, mcs=10, crc_stream_key="h1")
    assert first.effective_sinr_db is not None
    assert first.effective_sinr_db == pytest.approx(3.0, abs=1e-6)
    prior_lin = 10.0 ** (first.effective_sinr_db / 10.0)
    chase = chain.adjudicate(
        wanted,
        [],
        payload_bytes=200,
        mcs=10,
        crc_stream_key="h2",
        harq_combining="chase",
        harq_prior_sinr_linear=prior_lin,
        harq_attempt=2,
    )
    ir = chain.adjudicate(
        wanted,
        [],
        payload_bytes=200,
        mcs=10,
        crc_stream_key="h2",
        harq_combining="ir",
        harq_prior_sinr_linear=prior_lin,
        harq_attempt=2,
    )
    assert chase.effective_sinr_db == pytest.approx(3.0 + 10.0 * math.log10(2.0), abs=1e-5)
    assert chase.effective_sinr_db is not None
    assert ir.effective_sinr_db is not None and ir.effective_sinr_db > chase.effective_sinr_db
    assert chase.delivered and ir.delivered


def test_subband_concurrent_ofdma_and_acir_and_bounded_queue(tmp_path: Any) -> None:
    # Two UEs served concurrently in orthogonal sub-bands under mac.prb_ofdma.v1.
    bs_mac = _m(
        "mac.prb_ofdma.v1",
        slot_duration_s=0.002,
        total_prbs=50,
        scheduler="rr",
        ofdma_mode="subband_concurrent",
    )
    ue_iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_m("ant.isotropic.v1"),
        protocol_stack=_m("mac.tdma.v1", frame_duration_s=0.01, slots_per_frame=2, tx_slots=[1]),
    )
    spec_ofdma = _two_node_scenario(
        scenario_id="ofdma-subband",
        mac_a=bs_mac,
        duration_s=0.05,
        rate_pps=200.0,
        extra_profiles={
            "pc": NodeProfile(
                profile_id="pc",
                role=NodeRole.TERMINAL,
                mobility=_m("mob.static.v1"),
                interfaces=(ue_iface,),
            )
        },
        extra_nodes={
            "c": HeterogeneousNodeSpec(node_id="c", profile_id="pc", position_m=(80.0, 20.0, 10.0))
        },
        extra_links={
            "l_ac": LogicalLinkSpec(
                link_id="l_ac",
                src_node_id="a",
                src_interface_id="rf0",
                dst_node_id="c",
                dst_interface_id="rf0",
            )
        },
        extra_flows={
            "f2": TrafficFlowSpec(
                flow_id="f2",
                src_node_id="a",
                dst_node_id="c",
                model=_m("traffic.cbr.v1", rate_pps=200.0),
                start_s=0.0,
                stop_s=0.05,
                packet_size_bytes=120,
            )
        },
    )
    res_ofdma = _run(spec_ofdma, tmp_path)
    assert res_ofdma.metrics_summary.e2e_delivery_ratio > 0.8

    # ACIR couples adjacent non-overlapping channels (2.40 GHz vs 2.42 GHz, 20 MHz each).
    j_adj = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.42e9,
        bandwidth_hz=20e6,
        tx_power_dbm=40.0,
        antenna=_m("ant.isotropic.v1"),
        protocol_stack=_m("mac.tx_only.v1"),
    )

    def _adj_spec(sid: str, acir_db: float | None) -> ScenarioSpec:
        return _two_node_scenario(
            scenario_id=sid,
            propagation=_m("prop.free_space.v1", acir_db=acir_db),
            extra_profiles={
                "pj": NodeProfile(
                    profile_id="pj",
                    role=NodeRole.JAMMER,
                    mobility=_m("mob.static.v1"),
                    interfaces=(j_adj,),
                )
            },
            extra_nodes={
                "j0": HeterogeneousNodeSpec(
                    node_id="j0", profile_id="pj", position_m=(95.0, 0.0, 10.0)
                )
            },
            jammers={
                "j": JammerSpec(
                    jammer_id="j",
                    node_id="j0",
                    interface_id="rf0",
                    waveform=_m("jammer.barrage.v1"),
                    start_s=0.0,
                    stop_s=0.2,
                )
            },
        )

    no_acir = _run(_adj_spec("adj-no-acir", None), tmp_path)
    with_acir = _run(_adj_spec("adj-with-acir", 20.0), tmp_path)
    assert no_acir.metrics_summary.mean_sinr_db is not None
    assert with_acir.metrics_summary.mean_sinr_db is not None
    assert with_acir.metrics_summary.mean_sinr_db < no_acir.metrics_summary.mean_sinr_db - 5.0

    # Bounded queue drops burst excess via FailureReasonCode.NO_SLOT.
    spec_q = _two_node_scenario(
        scenario_id="bounded-q",
        mac_a=_m(
            "mac.tdma.v1",
            frame_duration_s=0.1,
            slots_per_frame=10,
            tx_slots=[9],
            max_queue_packets=2,
        ),
        duration_s=0.15,
        rate_pps=200.0,
    )
    res_q = _run(spec_q, tmp_path)
    assert res_q.metrics_summary.failure_reason_counts.get(FailureReasonCode.NO_SLOT.value, 0) > 0


def test_j2_orbit_precession_wgs84_and_pointing_el_knob(tmp_path: Any) -> None:
    c0 = circular_orbit_state(550_000.0, 53.0, 0.0, 0.0, 0.0)
    j0 = j2_orbit_state(550_000.0, 53.0, 0.0, 0.0, 0.0)
    assert np.allclose(c0.position_m, j0.position_m, atol=1e-6)
    c1 = circular_orbit_state(550_000.0, 53.0, 0.0, 0.0, 3600.0)
    j1 = j2_orbit_state(550_000.0, 53.0, 0.0, 0.0, 3600.0)
    # After 1 hour in LEO, J2 perturbation shifts position by tens of kilometres.
    assert float(np.linalg.norm(j1.position_m - c1.position_m)) > 1_000.0

    # WGS-84 equatorial radius (~6378 km) differs from sphere (6371 km) by ~7 km at equator.
    sph = ground_position_m(0.0, 0.0, 0.0)
    wgs = wgs84_ground_position_m(0.0, 0.0, 0.0)
    assert abs(float(np.linalg.norm(wgs)) - 6_378_137.0) < 1.0
    assert float(np.linalg.norm(wgs) - np.linalg.norm(sph)) > 7_000.0

    # antenna.pointing_el_deg knob validates and applies cleanly.
    spec = _two_node_scenario(scenario_id="el-knob")
    plan = compile_scenario(spec, reference_capability_manifest())
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(plan, {}, 1)
    adapter.apply_knob_commit(
        ScheduledKnobCommit(
            source_instance_id="ctrl",
            target_id="iface:a:rf0",
            knob_id="antenna.pointing_el_deg",
            value=-15.0,
            apply_at_s=0.0,
            apply_boundary=ApplyBoundary.NEXT_TX_BOUNDARY,
        )
    )
    adapter.step_until(0.02)
    assert adapter._world is not None
    assert adapter._world.by_target["iface:a:rf0"].pointing_el_deg == pytest.approx(-15.0)


# -- Wave 3B: Twin algorithms (residual Kriging & scalable StationRecommender) -------------------


def test_coverage_residual_kriging_captures_spatial_shadowing_bump() -> None:
    svc = CoverageService()
    grid = CoverageGridSpec(bounds_m=(0.0, 100.0, 0.0, 100.0), step_m=10.0, height_m=1.5)
    xs = [float(i * 10) for i in range(11)]
    ys = [float(j * 10) for j in range(11)]
    values = tuple(tuple(-70.0 - 0.1 * x - 0.1 * y for x in xs) for y in ys)
    field = CoverageFieldResponse(
        field_id="f-krig",
        venue_id="v1",
        venue_version="1.0.0",
        grid=grid,
        source="builtin_ray_caster",
        metric="rsrp_dbm",
        unit="dBm",
        values=values,
        confidence_level=ConfidenceLevel.MODEL_ASSUMPTION,
    )
    # Synthesize measured points with a strong localized +12 dB spatial bump around (30, 30)
    # and -10 dB valley around (80, 80) — non-linear in model value!
    pts: list[MeasuredPoint] = []
    for x in (10.0, 25.0, 30.0, 35.0, 50.0, 75.0, 80.0, 85.0, 90.0):
        for y in (20.0, 30.0, 50.0, 80.0):
            base = -70.0 - 0.1 * x - 0.1 * y
            bump = 12.0 * math.exp(-((x - 30.0) ** 2 + (y - 30.0) ** 2) / 400.0)
            dip = -10.0 * math.exp(-((x - 80.0) ** 2 + (y - 80.0) ** 2) / 400.0)
            pts.append(MeasuredPoint(position_m=(x, y, 1.5), rsrp_dbm=base + bump + dip))

    lin = svc.fit_measured_bias(field, pts, method="bias_regression")
    krig = svc.fit_measured_bias(field, pts, method="residual_kriging")
    assert krig.sample_count == len(pts)
    assert krig.corrected_field_id == "f-krig-calibrated"
    assert krig.rmse_db < lin.rmse_db * 0.5
    assert krig.held_out_rmse_db is not None and lin.held_out_rmse_db is not None
    assert krig.held_out_rmse_db < lin.held_out_rmse_db


def test_station_recommender_handles_more_than_12_candidates_and_sample_times() -> None:
    bs_iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=3.5e9,
        bandwidth_hz=20e6,
        tx_power_dbm=30.0,
        antenna=_m("ant.isotropic.v1"),
        protocol_stack=_m("mac.prb_ofdma.v1"),
    )
    ue_iface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=3.5e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=_m("ant.isotropic.v1"),
        protocol_stack=_m("mac.tdma.v1"),
    )
    nodes: dict[str, HeterogeneousNodeSpec] = {}
    for idx in range(16):  # > MAX_CANDIDATES (12)!
        nodes[f"bs-{idx:02d}"] = HeterogeneousNodeSpec(
            node_id=f"bs-{idx:02d}",
            profile_id="bs",
            position_m=(float((idx % 4) * 30), float((idx // 4) * 30), 10.0),
        )
    for idx in range(4):
        nodes[f"ue-{idx}"] = HeterogeneousNodeSpec(
            node_id=f"ue-{idx}",
            profile_id="ue",
            position_m=(float(idx * 25 + 10), 45.0, 1.5),
        )
    spec = ScenarioSpec(
        scenario_id="rec-16",
        duration_s=1.0,
        environment=EnvironmentSpec(propagation=_m("prop.free_space.v1")),
        node_profiles={
            "bs": NodeProfile(
                profile_id="bs",
                role=NodeRole.GATEWAY,
                mobility=_m("mob.static.v1"),
                interfaces=(bs_iface,),
            ),
            "ue": NodeProfile(
                profile_id="ue",
                role=NodeRole.TERMINAL,
                mobility=_m("mob.linear.v1", velocity_mps=[5.0, 0.0, 0.0]),
                interfaces=(ue_iface,),
            ),
        },
        nodes=nodes,
        logical_links={},
        traffic_flows={},
    )
    scene = TwinSceneBundle(
        bundle_id="sc-16",
        name="16-station",
        venue=TwinVenueRef(venue_id="v1", version="1.0.0", sha256="0" * 64),
        scenario=spec,
    )
    req = StationRecommendationRequest(
        session_id="rec-16-session",
        min_rsrp_dbm=-110.0,
        target_coverage_ratio=1.0,
        max_combinations=80,
        sample_times_s=(0.0, 0.5, 1.0),
    )
    res = StationRecommender().recommend(scene, (), req)
    assert res.recommended is not None
    assert res.recommended.feasible is True
    # Greedy backward elimination switches off redundant stations out of the 16!
    assert len(res.recommended.station_ids) < 16
    assert res.combinations_evaluated <= 80
