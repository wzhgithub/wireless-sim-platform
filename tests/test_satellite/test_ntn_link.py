"""The channel of TR 38.811 in the engine, and the ``Transparent Payload`` as one radio path
(ADR-0015, "Two payloads, the transparent one first" and "Delay and Doppler"; Q17, Q28, Q31, Q49).

``prop.ntn_38_811.v1`` is declared in the ``Engine Capability Manifest`` by addition: a link between
a satellite and the ground takes the loss of the report — the free space loss at the slant range,
the shadowing and the clutter of its state of line of sight, the gases, and the rain and the
scintillations where the scenario switches them on — and the satellite's antenna gives the gain of
the beam that serves the node on the ground, for the band and the parameters the presets name. A
link between two nodes on the ground keeps a log-distance model.

A packet sent over a ``Transparent Payload`` is judged once, at the ground, from the two links,
with the delays of the two legs summed; a satellite with no ``Feeder Station`` in its sight carries
nothing. The residual of the ``Carrier Doppler Shift`` after the terminal's compensation is a
quantity a ``Control Policy Plugin`` reads beside the shift, and a parameter of the scenario.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    compile_plan,
    interface,
    knob_commit,
    measured_asset,
    node_target,
    profile,
    store_channel_trace,
    store_plan,
    trace_row,
    with_materialized_irs,
)

from presets_examples.constellations import (
    build_starlink_gen1_constellation,
    service_link_parameters,
)
from wsim.compiler import compile_scenario
from wsim.contracts import (
    BindingMap,
    ChannelAuthorityMode,
    CollectedDataAsset,
    DataBindingEntry,
    FailureReasonCode,
    LinkRole,
    ModelSpecRef,
    NodeRole,
    ScenarioSpec,
    SchemaValidationError,
    TrafficFlowSpec,
)
from wsim.contracts.constellation import FeederStation, FrequencyBand
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.ntn_channel import (
    SatelliteParameterSet,
    atmospheric_gas_attenuation_db,
    free_space_path_loss_db_38_811,
    payload_parameters,
    rain_attenuation_db,
    tropospheric_scintillation_db,
)
from wsim.store import SqliteArtifactStore

from .support import (
    KA_BAND,
    NTN_PROPAGATION,
    S_BAND,
    TEST_CONSTELLATION_REF,
    bent_pipe_scenario,
    orbiting_constellation,
    park_link_scenario,
    satellite_node,
)
from .test_a_terrestrial_scenario_is_unchanged import digest_of
from .test_delay_of_propagation import SIGNAL_ARRIVED, bent_pipe_delays_s
from .test_satellite_node import compile_satellite_plan, prepared

SPEED_OF_LIGHT_MPS = 299_792_458.0
AIRTIME_S = PhyConfig().airtime_s(64, 0)
TERMINAL, GATEWAY, SERVICE, FEEDER = (
    "iface:ue:rf0",
    "iface:gw:rf0",
    "iface:sat-1:service",
    "iface:sat-1:feeder",
)
#: The antenna the gateway mounts to hear the feeder link: a dish pointed at the zenith, wide
#: enough to hold a satellite over the park.
DISH = {"max_gain_db": 40.0, "beamwidth_3db_deg": 60.0, "pointing_el_deg": 90.0}
#: The service band of the bent pipe over the channel of TR 38.811: 2 MHz, with a terminal
#: sending at 30 dBm and a satellite feeding at 30 dBm. The uplink then closes at the satellite —
#: the handheld of TR 38.821 is budgeted over a fraction of a megahertz — and so the path.
NARROW_SERVICE_BAND = (2e9, 2e6)
LOUD: dict[str, Any] = {
    "service_band": NARROW_SERVICE_BAND,
    "terminal_tx_power_dbm": 30.0,
    "satellite_tx_power_dbm": 30.0,
}
#: The frame every scenario here gives its TDMA Radio Interfaces: ten slots of a millisecond.
SLOT = {"frame_duration_s": 0.01, "slots_per_frame": 10, "max_tx_attempts": 1}
#: A pruning rule that keeps every talker's reach: what a link costs is the question here, not
#: whether it is pruned.
KEEP_EVERYTHING = {"min_i_over_n_db": -60.0}


def edge_of(adapter: ReferenceDiscreteEventAdapter, source: str, receiver: str) -> Any:
    return next(
        edge
        for edge in adapter.coupling_edges()
        if edge.src_id == source and edge.dst_id == receiver
    )


def uplink_records(adapter: ReferenceDiscreteEventAdapter) -> list[Any]:
    return [
        record
        for record in adapter.collect_results().packet_records
        if record.lineage.flow_id == "uplink"
    ]


def events_of(adapter: ReferenceDiscreteEventAdapter, kind: str) -> list[Any]:
    return [event for event in adapter.collect_trace_events() if event.event_kind == kind]


def run(spec: ScenarioSpec, **options: Any) -> ReferenceDiscreteEventAdapter:
    adapter = prepared(spec, **options)
    adapter.step_until(spec.duration_s)
    return adapter


def dish_gateway_scenario(**changes: Any) -> ScenarioSpec:
    """The bent pipe with a gateway that hears the feeder link on a dish."""
    spec = bent_pipe_scenario(**{**LOUD, **changes})
    gateway = spec.node_profiles["gateway"]
    mounted = gateway.interfaces[0]
    dish = mounted.model_copy(
        update={
            "antenna": mounted.antenna.model_copy(
                update={"type": "ant.directional.v1", "params": dict(DISH)}
            )
        }
    )
    return spec.model_copy(
        update={
            "node_profiles": {
                **spec.node_profiles,
                "gateway": gateway.model_copy(update={"interfaces": (dish,)}),
            }
        }
    )


def two_places_under_ntn(
    *, places: dict[str, tuple[float, float, float]], band: tuple[float, float] = S_BAND
) -> ScenarioSpec:
    """Nodes on the ground at ``places``, each joined to one satellite overhead by a service link
    in ``band``, under the channel of TR 38.811."""
    builder = ScenarioBuilder("places", duration_s=0.1)
    builder.with_propagation(NTN_PROPAGATION)
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", band)),
        profile(
            "satellite", NodeRole.SATELLITE, interface("service", band), mobility="mob.orbit.v1"
        ),
    )
    for node_id, position in places.items():
        builder.with_node(node_id, "terminal", position=position)
        builder.with_link(
            node_id, "rf0", "sat-1", "service", link_id=f"{node_id}-up", role=LinkRole.SERVICE
        )
        builder.with_link(
            "sat-1", "service", node_id, "rf0", link_id=f"{node_id}-down", role=LinkRole.SERVICE
        )
    builder.nodes["sat-1"] = satellite_node()
    builder.with_pruning(**KEEP_EVERYTHING)
    return builder.build().model_copy(update={"constellation_ref": TEST_CONSTELLATION_REF})


# ---------------------------------------------------------------------------
# The primitive
# ---------------------------------------------------------------------------


def test_the_manifest_declares_the_channel_and_checks_its_parameters_at_compile_time() -> None:
    declared = {item.primitive_id for item in reference_capability_manifest().primitives}
    assert NTN_PROPAGATION in declared

    ground = park_link_scenario(with_constellation=False)
    for params, name in (
        ({"environment": "forest"}, "environment"),
        ({"rain_rate_mm_h": -1.0}, "rain_rate_mm_h"),
        ({"scintillation": "yes"}, "scintillation"),
        ({"terrestrial_exponent": 0.5}, "terrestrial_exponent"),
    ):
        environment = ground.environment.model_copy(
            update={
                "propagation": ground.environment.propagation.model_copy(
                    update={"type": NTN_PROPAGATION, "params": params}
                )
            }
        )
        with pytest.raises(SchemaValidationError) as refused:
            compile_scenario(
                ground.model_copy(update={"environment": environment}),
                reference_capability_manifest(),
            )
        assert "environment.propagation" in str(refused.value.details["where"]), name


def test_a_link_on_the_ground_under_the_channel_keeps_the_log_distance_model() -> None:
    """The channel of TR 38.811 is read for the links between the satellites and the ground; a
    link between two nodes on the ground is the log-distance model, and gives the result
    ``prop.log_distance.v1`` gives."""
    ground = park_link_scenario(with_constellation=False)
    under_ntn = ground.model_copy(
        update={
            "environment": ground.environment.model_copy(
                update={
                    "propagation": ground.environment.propagation.model_copy(
                        update={"type": NTN_PROPAGATION, "params": {}}
                    )
                }
            )
        }
    )
    ntn = ReferenceDiscreteEventAdapter()
    ntn.prepare(compile_plan(under_ntn), {}, 42)
    ntn.step_until(0.5)

    log_distance = ReferenceDiscreteEventAdapter()
    log_distance.prepare(compile_plan(ground), {}, 42)
    log_distance.step_until(0.5)

    assert digest_of(ntn) == digest_of(log_distance)


def test_a_link_to_the_ground_takes_the_loss_of_the_report_and_the_gain_of_the_beam() -> None:
    """The satellite is at 550 km, so its antenna is the set of TR 38.821 for the orbit at 600 km,
    the nearest one the report tabulates — the set the Starlink preset names. Its gain towards
    the park, at the centre of its central beam, is that set's greatest gain; the coupling loss
    between the two is the free space loss at the slant range with the gases of the atmosphere."""
    # Read at the start of the run, where the satellite stands at the zenith of the park: it
    # moves 7.6 km a second, and a tenth of a second takes the park off the centre of its beam.
    adapter = prepared(two_places_under_ntn(places={"centre": (0.0, 0.0, 1.5)}))
    view = adapter.snapshot_views([node_target("centre")])[node_target("centre")].extra

    payload = payload_parameters(SatelliteParameterSet.SET_1, "LEO-600", "S")
    slant_m = view["satellite_slant_range_m"]["sat-1"]
    assert view["satellite_elevation_deg"]["sat-1"] == pytest.approx(90.0, abs=1e-6)
    # The gases are read at 90 degrees: the satellite stands at the zenith.
    loss_db = free_space_path_loss_db_38_811(slant_m, S_BAND[0]) + atmospheric_gas_attenuation_db(
        S_BAND[0], 90.0
    )
    downlink = edge_of(adapter, SERVICE, "iface:centre:rf0")
    uplink = edge_of(adapter, "iface:centre:rf0", SERVICE)
    assert downlink.coupling_db == pytest.approx(payload.tx_max_gain_db - loss_db, abs=1e-6)
    assert uplink.rx_gain_db == pytest.approx(payload.rx_max_gain_db, abs=1e-9)
    assert payload == service_link_parameters(build_starlink_gen1_constellation(), band="S").payload


@pytest.mark.parametrize(("band", "frequencies"), [("S", S_BAND), ("Ku", (12e9, 250e6))])
def test_the_antenna_the_engine_reads_is_the_one_the_preset_names_in_each_band(
    band: FrequencyBand, frequencies: tuple[float, float]
) -> None:
    sky = orbiting_constellation().model_copy(update={"service_band": band})
    adapter = prepared(
        two_places_under_ntn(places={"centre": (0.0, 0.0, 1.5)}, band=frequencies),
        constellation=sky,
    )
    view = adapter.snapshot_views([node_target("centre")])[node_target("centre")].extra

    payload = service_link_parameters(build_starlink_gen1_constellation(), band=band).payload
    slant_m = view["satellite_slant_range_m"]["sat-1"]
    gain = edge_of(adapter, SERVICE, "iface:centre:rf0").coupling_db + (
        free_space_path_loss_db_38_811(slant_m, frequencies[0])
        + atmospheric_gas_attenuation_db(frequencies[0], 90.0)
    )
    assert gain == pytest.approx(payload.tx_max_gain_db, abs=1e-6)
    assert edge_of(adapter, "iface:centre:rf0", SERVICE).rx_gain_db == pytest.approx(
        payload.rx_max_gain_db, abs=1e-6
    )


def test_a_terminal_at_the_edge_of_a_beam_receives_less_than_one_at_its_centre() -> None:
    """A terminal 20 km north of the sub-satellite point stands between the central beam and its
    neighbour to the north, off the boresight of each; one at the point itself stands at the centre
    of the central beam and gets its greatest gain."""
    adapter = prepared(
        two_places_under_ntn(places={"centre": (0.0, 0.0, 1.5), "edge": (0.0, 20_000.0, 1.5)})
    )

    centre = edge_of(adapter, SERVICE, "iface:centre:rf0").coupling_db
    edge = edge_of(adapter, SERVICE, "iface:edge:rf0").coupling_db
    assert 1.0 < centre - edge < 3.5


# ---------------------------------------------------------------------------
# The Transparent Payload
# ---------------------------------------------------------------------------


def test_a_packet_over_the_transparent_payload_is_judged_once_with_the_delay_of_both_legs() -> None:
    """Every packet of the terminal's flow has one record, received at the gateway and dated at
    the end of its airtime moved by the delay of the service link and of the feeder link together.
    The chain runs there and nowhere else."""
    uplink, downlink = bent_pipe_delays_s()
    adapter = run(dish_gateway_scenario(duration_s=0.2, uplink_pps=100.0))

    records = uplink_records(adapter)
    assert len(records) == 20
    assert {(record.dst_node_id, record.dst_interface_id) for record in records} == {("gw", "rf0")}
    for index, record in enumerate(records):
        legs = bent_pipe_delays_s(0.01 * index)  # the ranges at the departure of each packet
        assert record.sim_time_s == pytest.approx(0.01 * index + AIRTIME_S + sum(legs), abs=1e-9)
        assert record.delivered_hop is True
    assert {event.target_id for event in events_of(adapter, "packet_adjudicated")} == {GATEWAY}
    arrived = events_of(adapter, SIGNAL_ARRIVED)
    assert {event.target_id for event in arrived} == {GATEWAY}
    assert arrived[0].payload["delay_s"] == pytest.approx(uplink + downlink, abs=1e-12)


def test_the_wanted_channel_of_the_transparent_payload_is_read_from_both_links() -> None:
    """The signal at the gateway is the satellite's transmission on the feeder link — the power
    of its Radio Interface on that link, at the gain of its beam towards the gateway, less the
    loss of that link — heard by the gateway's dish. The shadow fading is the one figure not fixed
    by the geometry, so the power is held to the rest within the widest deviation the report
    gives. The noise is the gateway's own and the uplink's forwarded by the satellite."""
    adapter = run(dish_gateway_scenario(duration_s=0.05, uplink_pps=100.0))

    record = uplink_records(adapter)[0]
    feeder_loss_db = -edge_of(adapter, FEEDER, GATEWAY).coupling_db
    satellite_feeder_dbm = LOUD["satellite_tx_power_dbm"]
    assert record.rx_power_dbm is not None and record.noise_dbm is not None
    assert record.rx_power_dbm == pytest.approx(
        satellite_feeder_dbm + DISH["max_gain_db"] - feeder_loss_db, abs=4.0
    )
    gateway_noise_dbm = -174.0 + 10.0 * math.log10(KA_BAND[1]) + 5.0
    assert record.noise_dbm > gateway_noise_dbm + 0.01


def test_the_rain_and_the_scintillation_are_counted_where_the_scenario_switches_them_on() -> None:
    """The feeder link is in Ka band. With the rain switched on at 50 mm/h the power at the
    gateway falls by the attenuation of the rain; with the scintillation on, by that of the
    troposphere. The shadow fading is drawn alike in every run of one seed, so the differences are
    the figures of the report exactly."""
    clear = uplink_records(run(dish_gateway_scenario(duration_s=0.05, uplink_pps=100.0)))[
        0
    ].rx_power_dbm
    rained = uplink_records(
        run(dish_gateway_scenario(duration_s=0.05, uplink_pps=100.0, rain_rate_mm_h=50.0))
    )[0].rx_power_dbm
    scintillating = uplink_records(
        run(dish_gateway_scenario(duration_s=0.05, uplink_pps=100.0, scintillation=True))
    )[0].rx_power_dbm
    assert clear is not None and rained is not None and scintillating is not None

    assert rained - clear == pytest.approx(
        -rain_attenuation_db(20e9, 90.0, rain_rate_mm_h=50.0, latitude_deg=30.0), abs=1e-9
    )
    assert scintillating - clear == pytest.approx(
        -tropospheric_scintillation_db(20e9, 90.0), abs=1e-9
    )


def test_a_satellite_with_no_feeder_station_in_sight_carries_nothing() -> None:
    """A constellation that names no ``Feeder Station``: the satellite serves the terminal, but it
    has nowhere to bring what the terminal sends. Every attempt is lost before it goes on the air
    with ``LINK_OUTAGE``, dated at its departure, and nothing reaches the gateway."""
    sky = orbiting_constellation().model_copy(update={"feeder_stations": ()})
    adapter = run(dish_gateway_scenario(duration_s=0.05, uplink_pps=100.0), constellation=sky)

    records = uplink_records(adapter)
    assert len(records) == 5
    for index, record in enumerate(records):
        assert record.failure_reason is FailureReasonCode.LINK_OUTAGE
        assert record.rx_power_dbm is None
        assert record.sim_time_s == pytest.approx(0.01 * index, abs=1e-12)
    assert events_of(adapter, SIGNAL_ARRIVED) == []
    assert events_of(adapter, "packet_adjudicated") == []


def test_a_feeder_station_on_the_far_side_of_the_earth_is_not_in_the_satellites_sight() -> None:
    far = FeederStation(station_id="far", latitude_deg=-30.0, longitude_deg=-60.0)
    sky = orbiting_constellation().model_copy(update={"feeder_stations": (far,)})
    adapter = run(dish_gateway_scenario(duration_s=0.05, uplink_pps=100.0), constellation=sky)

    assert uplink_records(adapter)
    assert {record.failure_reason for record in uplink_records(adapter)} == {
        FailureReasonCode.LINK_OUTAGE
    }


def test_a_terminal_may_not_address_a_transparent_satellite_itself() -> None:
    """A ``Transparent Payload`` carries no ``Base Station``: a flow that ends at the satellite has
    no way there, and every attempt is ``NO_ROUTE``."""
    spec = bent_pipe_scenario(duration_s=0.05, uplink_pps=100.0)
    flow = spec.traffic_flows["uplink"]
    to_the_satellite = spec.model_copy(
        update={"traffic_flows": {"uplink": flow.model_copy(update={"dst_node_id": "sat-1"})}}
    )
    adapter = run(to_the_satellite)

    records = uplink_records(adapter)
    assert records
    assert {record.failure_reason for record in records} == {FailureReasonCode.NO_ROUTE}


def test_a_gateway_out_of_service_stops_the_path_before_the_air() -> None:
    """The satellite forwards to the node on the ground the route names; with the gateway out of
    service the route ends there, and the attempt is ``NODE_FAILED`` before the air."""
    adapter = prepared(dish_gateway_scenario(duration_s=0.05, uplink_pps=100.0))
    adapter.apply_knob_commit(knob_commit("node:gw", "node.enabled", False, apply_at_s=0.0))
    adapter.step_until(0.05)

    records = uplink_records(adapter)
    assert records
    assert {record.failure_reason for record in records} == {FailureReasonCode.NODE_FAILED}
    assert events_of(adapter, SIGNAL_ARRIVED) == []


# ---------------------------------------------------------------------------
# A measured trace, the Doppler residual, the checkpoint's layout
# ---------------------------------------------------------------------------


def measured_satellite_scenario(asset: CollectedDataAsset) -> ScenarioSpec:
    """The single pass under the channel of TR 38.811, with the satellite's receiver taking its
    SINR from a trace bound over it."""
    spec = two_places_under_ntn(places={"ue": (0.0, 0.0, 1.5)})
    terminal = spec.node_profiles["terminal"].model_copy(
        update={"interfaces": (interface("rf0", S_BAND, stack_params={**SLOT, "tx_slots": [0]}),)}
    )
    satellite = spec.node_profiles["satellite"].model_copy(
        update={
            "interfaces": (
                satellite_interface_under_trace(spec.node_profiles["satellite"].interfaces[0]),
            )
        }
    )
    builder_binding = DataBindingEntry(
        asset_id=asset.asset_id,
        asset_version=asset.version,
        binding_map=BindingMap(
            raw_to_node_id={"n0": "sat-1"}, raw_to_interface_id={"i0": "service"}
        ),
    )
    flow = TrafficFlowSpec(
        flow_id="uplink",
        src_node_id="ue",
        dst_node_id="sat-1",
        model=ModelSpecRef(type="traffic.cbr.v1", version="1.0.0", params={"rate_pps": 100.0}),
        start_s=0.0,
        stop_s=0.1,
        packet_size_bytes=64,
        mcs=0,
    )
    return spec.model_copy(
        update={
            "node_profiles": {**spec.node_profiles, "terminal": terminal, "satellite": satellite},
            "data_bindings": (builder_binding,),
            "traffic_flows": {"uplink": flow},
        }
    )


def satellite_interface_under_trace(mounted: Any) -> Any:
    return mounted.model_copy(update={"channel_mode": ChannelAuthorityMode.MEASURED_SINR_TRACE})


def test_a_link_under_a_measured_sinr_trace_is_not_given_the_loss_of_the_model(
    tmp_path: Path,
) -> None:
    """The satellite's receiver takes its SINR from a trace: the record carries the traced SINR
    and signal, and nothing of the channel of TR 38.811 enters it. The constellation is
    regenerative here, so that the satellite is a destination a flow may end at."""
    asset = measured_asset(reference_power=True, noise_plus_interference=True)
    spec = measured_satellite_scenario(asset)
    work = tmp_path / "work"
    work.mkdir()
    rows = [
        trace_row(
            "ue",
            "sat-1",
            time_s,
            dst_interface="service",
            sinr_db=15.0,
            ref_signal_power_dbm=-80.0,
            noise_plus_interference_dbm=-95.0,
        )
        for time_s in (0.0, 0.1)
    ]
    with SqliteArtifactStore(tmp_path / "authority") as store:
        artifact = store_channel_trace(store, rows, work)
        plan = store_plan(
            with_materialized_irs(
                compile_scenario(
                    spec,
                    reference_capability_manifest(),
                    assets={(asset.asset_id, asset.version): asset},
                    constellations={
                        ("test-orbit", "1.0.0"): orbiting_constellation().model_copy(
                            update={"payload": "regenerative"}
                        )
                    },
                ),
                artifact,
            ),
            store,
        )
        adapter = ReferenceDiscreteEventAdapter()
        adapter.prepare(
            plan,
            {artifact.ir_id: store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)},
            42,
        )
        adapter.step_until(0.1)

    records = [
        record for record in adapter.collect_results().packet_records if record.src_node_id == "ue"
    ]
    assert records
    assert {record.effective_sinr_db for record in records} == {15.0}
    assert {record.rx_power_dbm for record in records} == {-80.0}


def test_the_residual_of_the_doppler_shift_is_read_beside_the_shift_and_is_zero_unless_set() -> (
    None
):
    view = (
        prepared(two_places_under_ntn(places={"ue": (0.0, 0.0, 1.5)}))
        .snapshot_views([node_target("ue")])[node_target("ue")]
        .extra
    )
    assert view["satellite_carrier_doppler_residual_hz"] == {"sat-1": 0.0}
    assert "satellite_carrier_doppler_shift_hz" in view

    spec = two_places_under_ntn(places={"ue": (0.0, 0.0, 1.5)})
    set_residual = spec.model_copy(update={"doppler_residual_hz": -120.5})
    view = prepared(set_residual).snapshot_views([node_target("ue")])[node_target("ue")].extra
    assert view["satellite_carrier_doppler_residual_hz"] == {"sat-1": -120.5}
    assert "doppler_residual_hz" not in spec.model_dump()
    assert "doppler_residual_hz" in set_residual.model_dump()


def test_a_state_written_in_the_layout_before_the_arrivals_is_refused(tmp_path: Path) -> None:
    cut = prepared(dish_gateway_scenario(duration_s=0.05, uplink_pps=100.0))
    cut.step_until(0.002)
    path = tmp_path / "cut.json"
    cut.save_checkpoint(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["state"]["format"] = "wsim.engine_ref.world/2"
    data = json.dumps(document).encode("utf-8")
    path.write_bytes(data)

    with pytest.raises(SchemaValidationError, match="layout"):
        ReferenceDiscreteEventAdapter().load_checkpoint(path, hashlib.sha256(data).hexdigest())


def test_a_packet_travelling_at_the_cut_is_delivered_after_the_resume_as_if_it_never_happened(
    tmp_path: Path,
) -> None:
    """The run is cut at 2 ms, with the terminal's first packet between the satellite and the
    gateway: its transmission is over and its reception has not begun. The resumed run delivers it
    as the uninterrupted run did — the checkpoint keeps the generation time of a packet whose
    signal travels — and what it reports from the cut on is what the whole run reported after it.
    Nothing was judged before the cut, so its metrics summary is the whole run's; where packets
    were judged before the cut, the records and the events are the same and the means agree to
    the rounding of floating-point arithmetic."""
    spec = dish_gateway_scenario(duration_s=0.06, uplink_pps=100.0)
    whole = prepared(spec)
    whole.step_until(0.06)
    cut = prepared(spec)
    cut.step_until(0.002)
    path = tmp_path / "cut.json"
    time_s, sha256 = cut.save_checkpoint(path)
    assert cut.collect_results().packet_records == ()  # nothing has arrived yet

    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, sha256)
    resumed.prepare(compile_satellite_plan(spec), {}, 42)
    resumed.step_until(0.06)

    before = cut.collect_results()
    uninterrupted = whole.collect_results()
    output = resumed.collect_results()
    (first,) = output.packet_records[:1]
    assert time_s == pytest.approx(0.002)
    assert first.lineage.flow_packet_id == "uplink#000001"
    assert first.delivered_hop is True
    assert output.metrics_summary == uninterrupted.metrics_summary
    assert uninterrupted.metrics_summary.total_e2e_packets_delivered > 0
    assert (
        list(output.packet_records)
        == list(uninterrupted.packet_records)[len(before.packet_records) :]
    )
    events = resumed.collect_trace_events()
    assert list(events) == list(whole.collect_trace_events())[len(cut.collect_trace_events()) :]


def test_a_run_cut_after_packets_were_judged_goes_on_from_the_cut_with_the_means_to_rounding(
    tmp_path: Path,
) -> None:
    """The run is cut at 10 ms: the terminal's first packet has been judged and delivered at the
    gateway and its second is on the air. The resumed run judges what comes after the cut as the
    uninterrupted run did — its records and events are the whole run's from the cut on — and its
    means cover the whole run, the packets before the cut being kept as counts and sums. The
    additions group differently from an unbroken run, so the means agree to the rounding of
    floating-point arithmetic and not necessarily to the last digit."""
    spec = dish_gateway_scenario(duration_s=0.06, uplink_pps=100.0)
    whole = prepared(spec)
    whole.step_until(0.06)
    cut = prepared(spec)
    cut.step_until(0.01)
    path = tmp_path / "cut.json"
    time_s, sha256 = cut.save_checkpoint(path)
    (judged,) = cut.collect_results().packet_records
    assert judged.lineage.flow_packet_id == "uplink#000001"
    assert judged.delivered_hop is True

    resumed = ReferenceDiscreteEventAdapter()
    resumed.load_checkpoint(path, sha256)
    resumed.prepare(compile_satellite_plan(spec), {}, 42)
    resumed.step_until(0.06)

    assert time_s == pytest.approx(0.01)
    uninterrupted = whole.collect_results()
    output = resumed.collect_results()
    assert list(output.packet_records) == list(uninterrupted.packet_records)[1:]
    assert (
        list(resumed.collect_trace_events())
        == list(whole.collect_trace_events())[len(cut.collect_trace_events()) :]
    )
    expected, found = uninterrupted.metrics_summary, output.metrics_summary
    assert found.total_e2e_packets_sent == expected.total_e2e_packets_sent
    assert found.total_e2e_packets_delivered == expected.total_e2e_packets_delivered > 1
    assert found.failure_reason_counts == expected.failure_reason_counts
    assert found.mean_e2e_delay_ms == pytest.approx(expected.mean_e2e_delay_ms, rel=1e-12)
    assert found.mean_sinr_db == pytest.approx(expected.mean_sinr_db, rel=1e-12)


def test_a_node_outside_the_pattern_of_the_satellites_beams_has_no_link_and_is_no_candidate() -> (
    None
):
    """A node 500 km north of the sub-satellite point sees the satellite at 45 degrees, well above
    the mask, but stands far outside the nineteen beams about the nadir. The pair is not refused
    as one without a loss authority: it simply has no link, and nothing couples between the two."""
    adapter = prepared(two_places_under_ntn(places={"far": (0.0, 500_000.0, 1.5)}))

    view = adapter.snapshot_views([node_target("far")])[node_target("far")].extra
    assert view["satellite_visible"]["sat-1"] is True
    assert 40.0 < view["satellite_elevation_deg"]["sat-1"] < 50.0
    assert {(edge.src_id, edge.dst_id) for edge in adapter.coupling_edges()} == set()
