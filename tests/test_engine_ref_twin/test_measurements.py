"""Periodic neighbour measurement: what a node hears of the stations around it (seams S1 and S2).

A terminal's view of the network is computed by the engine from its own channel model, whether or
not a packet has ever arrived, and checked here against a link budget worked out by hand.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest
from test_engine_and_golden_phy.support import (
    ScenarioBuilder,
    log_distance_path_loss_db,
    noise_dbm,
    store_channel_trace,
    trace_asset,
    trace_row,
    value_of,
)

from wsim.contracts import ArtifactIntegrityError, ChannelAuthorityMode, ControlScope, NodeRole
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.store import SqliteArtifactStore

from .support import (
    SHORT_PACKET_BYTES,
    access_profile,
    compile_plan,
    drive,
    events_of,
    prepared,
    two_cell_scenario,
    view_of,
)

FREQUENCY_HZ = 2.4e9
STATION_POWER_DBM = 30.0
NOISE = noise_dbm(20e6)
STATIONS = {"bs1": (0.0, 0.0, 20.0), "bs2": (200.0, 0.0, 20.0), "g0": (100.0, 200.0, 20.0)}


def rsrp_by_hand(
    station: tuple[float, float, float], terminal: tuple[float, float, float]
) -> float:
    """Reference-signal power of a 30 dBm isotropic station at a terminal, under log distance."""
    return float(
        STATION_POWER_DBM - log_distance_path_loss_db(math.dist(station, terminal), FREQUENCY_HZ)
    )


def to_dbm(linear: float) -> float:
    return 10.0 * math.log10(linear)


def linear(dbm: float) -> float:
    return float(10.0 ** (dbm / 10.0))


def quiet_terminal(speed_mps: float = 0.0) -> Any:
    """The two cells with a terminal that sends nothing: only the engine's measurements exist."""
    return prepared(two_cell_scenario(policy=False, traffic=False, speed_mps=speed_mps), seed=7)


def test_a_terminal_hears_every_station_before_any_packet_exists() -> None:
    adapter = quiet_terminal()

    extra = view_of(adapter, "ue").extra

    assert set(extra["neighbor_rsrp_dbm"]) == set(STATIONS)
    for station, position in STATIONS.items():
        assert extra["neighbor_rsrp_dbm"][station] == pytest.approx(
            rsrp_by_hand(position, (40.0, 0.0, 1.5)), abs=1e-6
        )
    assert extra["neighbor_rsrp_dbm"]["bs1"] > extra["neighbor_rsrp_dbm"]["bs2"]
    assert all(isinstance(value, float) for value in extra["neighbor_rsrp_dbm"].values())


def test_reference_signal_quality_is_the_share_of_the_received_band_a_station_occupies() -> None:
    extra = view_of(quiet_terminal(), "ue").extra

    powers = {station: linear(extra["neighbor_rsrp_dbm"][station]) for station in STATIONS}
    for station in STATIONS:
        everything = sum(powers.values()) + linear(NOISE)
        assert extra["neighbor_rsrq_db"][station] == pytest.approx(
            to_dbm(powers[station] / everything), abs=1e-6
        )
    assert max(extra["neighbor_rsrq_db"].values()) < 0.0


def test_the_measurements_follow_a_terminal_as_it_moves() -> None:
    adapter = quiet_terminal(speed_mps=40.0)

    at_start = view_of(adapter, "ue").extra
    drive(adapter, 2.0)
    later = view_of(adapter, "ue").extra

    assert later["position_m"][0] == pytest.approx(120.0)
    assert later["neighbor_rsrp_dbm"]["bs2"] > later["neighbor_rsrp_dbm"]["bs1"]
    assert at_start["neighbor_rsrp_dbm"]["bs1"] > at_start["neighbor_rsrp_dbm"]["bs2"]
    # The stronger neighbour has the better quality as well.
    assert later["neighbor_rsrq_db"]["bs2"] > later["neighbor_rsrq_db"]["bs1"]


def test_the_doppler_shift_of_each_station_is_the_relative_speed_times_frequency_over_c() -> None:
    still = view_of(quiet_terminal(), "ue").extra
    driving = view_of(quiet_terminal(speed_mps=120.0), "ue").extra

    assert set(still["neighbor_doppler_hz"]) == set(STATIONS)
    assert set(still["neighbor_doppler_hz"].values()) == {0.0}
    # The stations stand still, so the relative speed on every link is the terminal's own.
    expected = 120.0 * FREQUENCY_HZ / 299_792_458.0
    assert list(driving["neighbor_doppler_hz"].values()) == pytest.approx([expected] * 3, rel=1e-12)
    assert expected == pytest.approx(960.7, abs=0.1)


def test_a_station_that_is_out_of_service_is_not_heard() -> None:
    builder = ScenarioBuilder("silent-station", duration_s=1.5)
    builder.with_profiles(access_profile("station", NodeRole.RELAY), access_profile("terminal"))
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    builder.with_node("off", "station", position=(100.0, 0.0, 20.0))
    builder.with_node("ue", "terminal", position=(50.0, 0.0, 1.5))
    builder.with_link("ue", "rf0", "bs", "rf0", link_id="ue-bs")
    builder.with_link("ue", "rf0", "off", "rf0", link_id="ue-off")
    builder.with_fault(
        "off-down", ControlScope(node_ids=("off",)), "fault.node_outage.v1", start_s=0.5
    )
    adapter = prepared(builder.build())

    before = view_of(adapter, "ue").extra
    drive(adapter, 1.0)
    after = view_of(adapter, "ue").extra

    assert set(before["neighbor_rsrp_dbm"]) == {"bs", "off"}
    assert set(after["neighbor_rsrp_dbm"]) == {"bs"}
    assert "off" not in after["neighbor_rsrq_db"]
    assert after["neighbor_rsrp_dbm"]["bs"] == pytest.approx(before["neighbor_rsrp_dbm"]["bs"])
    assert after["serving_node_id"] == "bs"


def test_a_terminal_stays_attached_to_a_station_that_went_out_of_service() -> None:
    builder = ScenarioBuilder("silent-serving-station", duration_s=1.5)
    builder.with_profiles(access_profile("station", NodeRole.RELAY), access_profile("terminal"))
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    builder.with_node("other", "station", position=(100.0, 0.0, 20.0))
    builder.with_node("ue", "terminal", position=(50.0, 0.0, 1.5))
    builder.with_link("ue", "rf0", "bs", "rf0", link_id="ue-bs")
    builder.with_link("ue", "rf0", "other", "rf0", link_id="ue-other")
    builder.with_fault(
        "bs-down", ControlScope(node_ids=("bs",)), "fault.node_outage.v1", start_s=0.5
    )
    adapter = prepared(builder.build())

    drive(adapter, 1.0)
    after = view_of(adapter, "ue").extra

    assert after["neighbor_rsrp_dbm"] == {"other": after["neighbor_rsrp_dbm"]["other"]}
    # Going out of service does not hand a terminal over: that is a control policy's decision.
    assert after["serving_node_id"] == "bs"
    assert after["handover_count"] == 0


def test_a_terminal_is_served_by_the_first_station_its_links_name_until_it_is_handed_over() -> None:
    adapter = quiet_terminal()

    assert view_of(adapter, "ue").extra["serving_node_id"] == "bs1"
    assert view_of(adapter, "ue").extra["handover_count"] == 0


def test_a_base_station_and_an_unlinked_node_are_served_by_nothing() -> None:
    builder = ScenarioBuilder("unserved", duration_s=0.5)
    builder.with_profiles(access_profile("station", NodeRole.RELAY), access_profile("terminal"))
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    builder.with_node("ue", "terminal", position=(50.0, 0.0, 1.5))
    adapter = prepared(builder.build())

    station = view_of(adapter, "bs").extra
    terminal = view_of(adapter, "ue").extra

    assert station["serving_node_id"] is None
    assert station["neighbor_rsrp_dbm"] == {}
    assert terminal["serving_node_id"] is None  # no Logical Link joins it to the station
    assert set(terminal["neighbor_rsrp_dbm"]) == {"bs"}  # but it still hears the station


def test_a_station_on_another_band_is_not_heard() -> None:
    builder = ScenarioBuilder("other-band", duration_s=0.5)
    other_band = (
        access_profile("other-band", NodeRole.RELAY)
        .interfaces[0]
        .model_copy(update={"band_center_hz": 5.8e9})
    )
    builder.with_profiles(
        access_profile("station", NodeRole.RELAY),
        access_profile("other", NodeRole.RELAY, tx_power_dbm=40.0).model_copy(
            update={"interfaces": (other_band,)}
        ),
        access_profile("terminal"),
    )
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    builder.with_node("elsewhere", "other", position=(10.0, 0.0, 20.0))
    builder.with_node("ue", "terminal", position=(50.0, 0.0, 1.5))
    builder.with_link("ue", "rf0", "bs", "rf0")
    builder.with_link("ue", "rf0", "elsewhere", "rf0")
    adapter = prepared(builder.build())

    assert set(view_of(adapter, "ue").extra["neighbor_rsrp_dbm"]) == {"bs"}


def test_the_power_a_station_shows_is_the_power_its_packets_arrive_with() -> None:
    builder = ScenarioBuilder("downlink", duration_s=0.3)
    builder.with_profiles(access_profile("station", NodeRole.RELAY), access_profile("terminal"))
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    builder.with_node("ue", "terminal", position=(60.0, 0.0, 1.5))
    builder.with_link("bs", "rf0", "ue", "rf0")
    builder.with_flow(
        "down", "bs", "ue", rate_pps=500.0, packet_size_bytes=SHORT_PACKET_BYTES, mcs=0
    )
    adapter = prepared(builder.build())

    drive(adapter, 0.3)
    received = [
        record for record in adapter.collect_results().packet_records if record.delivered_hop
    ]

    assert len(received) > 20
    rsrp = view_of(adapter, "ue").extra["neighbor_rsrp_dbm"]["bs"]
    assert [value_of(record, "rx_power_dbm") for record in received] == pytest.approx(
        [rsrp] * len(received), abs=1e-6
    )


def test_a_view_of_several_nodes_carries_the_strongest_reading_of_each_station() -> None:
    builder = ScenarioBuilder("several", duration_s=0.5)
    builder.with_profiles(access_profile("station", NodeRole.RELAY), access_profile("terminal"))
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    builder.with_node("near", "terminal", "cell", position=(20.0, 0.0, 1.5))
    builder.with_node("far", "terminal", "cell", position=(90.0, 0.0, 1.5))
    adapter = prepared(builder.build())

    view = adapter.snapshot_views(["subnet:cell"])["subnet:cell"]

    assert view.extra["neighbor_rsrp_dbm"] == {
        "bs": pytest.approx(rsrp_by_hand(STATIONS["bs1"], (20.0, 0.0, 1.5)), abs=1e-6)
    }
    assert "position_m" not in view.extra  # several nodes are not at one place
    assert view.extra["serving_node_id"] is None


def test_on_demand_measurements_are_taken_at_the_instant_a_view_is_asked_for() -> None:
    adapter = quiet_terminal(speed_mps=40.0)

    drive(adapter, 1.0)
    view = view_of(adapter, "ue")

    assert view.extra["measurement_time_s"] == 1.0
    assert view.extra["neighbor_rsrp_dbm"]["bs1"] == pytest.approx(
        rsrp_by_hand(STATIONS["bs1"], (80.0, 0.0, 1.5)), abs=1e-6
    )
    assert events_of(adapter.collect_trace_events(), "neighbor_measurement") == []


def test_periodic_measurements_are_taken_on_their_interval_and_traced() -> None:
    adapter = prepared(
        two_cell_scenario(policy=False, traffic=False, speed_mps=40.0),
        seed=7,
        measurement_interval_s=0.5,
    )

    drive(adapter, 0.3)
    between = view_of(adapter, "ue")
    drive(adapter, 1.0)
    on_the_tick = view_of(adapter, "ue")

    # Between two measurement instants the view reports the last measurement taken, at 0.0 s.
    assert between.extra["measurement_time_s"] == 0.0
    assert between.extra["neighbor_rsrp_dbm"]["bs1"] == pytest.approx(
        rsrp_by_hand(STATIONS["bs1"], (40.0, 0.0, 1.5)), abs=1e-6
    )
    assert on_the_tick.extra["measurement_time_s"] == 1.0
    assert on_the_tick.extra["neighbor_rsrp_dbm"]["bs1"] == pytest.approx(
        rsrp_by_hand(STATIONS["bs1"], (80.0, 0.0, 1.5)), abs=1e-6
    )
    traced = events_of(adapter.collect_trace_events(), "neighbor_measurement")
    assert [event.sim_time_s for event in traced if event.target_id == "node:ue"] == [0.0, 0.5, 1.0]
    assert traced[0].payload["neighbor_rsrp_dbm"]["bs1"] == pytest.approx(
        between.extra["neighbor_rsrp_dbm"]["bs1"], abs=1e-6
    )
    assert isinstance(adapter, ReferenceDiscreteEventAdapter)


def test_a_terminal_whose_channel_is_a_measured_trace_hears_a_station_at_the_power_the_trace_gives(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    """The measurement follows the channel authority of the terminal (ADR-0006): where a trace
    is the authority, the reference signal power is the one the trace carries."""
    builder = ScenarioBuilder("measured-view", duration_s=0.5)
    builder.with_profiles(
        access_profile("station", NodeRole.RELAY),
        access_profile("terminal", channel_mode=ChannelAuthorityMode.MEASURED_SINR_TRACE),
    )
    builder.with_node("bs", "station", position=(0.0, 0.0, 20.0))
    builder.with_node("ue", "terminal", position=(60.0, 0.0, 1.5))
    builder.with_link("ue", "rf0", "bs", "rf0")
    builder.with_trace_binding(trace_asset(), ("ue",))
    rows = [
        trace_row("bs", "ue", at_s, sinr_db=20.0, ref_signal_power_dbm=-62.0) for at_s in (0.0, 1.0)
    ]
    asset = trace_asset()
    artifact = store_channel_trace(store, rows, work_dir)
    plan = compile_plan(builder.build(), artifact, assets={(asset.asset_id, asset.version): asset})
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(
        plan,
        {artifact.ir_id: store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)},
        42,
    )

    view = view_of(adapter, "ue").extra

    assert view["neighbor_rsrp_dbm"] == {"bs": pytest.approx(-62.0, abs=1e-9)}
    # One station heard and a thermal floor 34 dB below it: nearly the whole received band.
    assert view["neighbor_rsrq_db"]["bs"] == pytest.approx(0.0, abs=0.01)


def test_a_run_that_measures_on_a_period_is_resumed_with_its_next_measurements(
    tmp_path: Path,
) -> None:
    """The measurements due after a checkpoint are queued events like any other: a run resumed
    on an engine set to the same period traces them as the uninterrupted run does."""
    spec = two_cell_scenario(policy=False, traffic=False, speed_mps=40.0, duration_s=2.5)
    plan = compile_plan(spec)
    period = 0.5

    def engine() -> ReferenceDiscreteEventAdapter:
        adapter = ReferenceDiscreteEventAdapter(measurement_interval_s=period)
        adapter.prepare(plan, {}, 42)
        return adapter

    whole = engine()
    whole.step_until(2.5)
    saved = engine()
    saved.step_until(0.75)
    path = tmp_path / "periodic.json"
    moment, sha256 = saved.save_checkpoint(path)

    resumed = ReferenceDiscreteEventAdapter(measurement_interval_s=period)
    assert resumed.load_checkpoint(path, sha256) == pytest.approx(moment)
    resumed.prepare(plan, {}, 42)
    assert resumed.current_time_s == pytest.approx(0.75)
    resumed.step_until(2.5)

    def measurements(adapter: ReferenceDiscreteEventAdapter) -> list[tuple[float, dict[str, Any]]]:
        return [
            (event.sim_time_s, event.payload["neighbor_rsrp_dbm"])
            for event in events_of(adapter.collect_trace_events(), "neighbor_measurement")
            if event.target_id == "node:ue"
        ]

    assert [at for at, _ in measurements(resumed)] == [1.0, 1.5, 2.0, 2.5]
    assert measurements(resumed) == measurements(whole)[-4:]


def test_a_checkpoint_of_a_run_that_measured_on_another_period_is_refused(tmp_path: Path) -> None:
    spec = two_cell_scenario(policy=False, traffic=False, duration_s=1.0)
    plan = compile_plan(spec)
    saved = ReferenceDiscreteEventAdapter(measurement_interval_s=0.25)
    saved.prepare(plan, {}, 42)
    saved.step_until(0.5)
    path = tmp_path / "periodic.json"
    _, sha256 = saved.save_checkpoint(path)
    resumed = ReferenceDiscreteEventAdapter(measurement_interval_s=0.5)
    resumed.load_checkpoint(path, sha256)  # staging accepts it: the period is the engine's

    with pytest.raises(ArtifactIntegrityError, match="same period"):
        resumed.prepare(plan, {}, 42)
