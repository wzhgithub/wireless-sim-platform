"""Engine Primitives beyond the golden cases, and a run fed by a real Materialized Plugin."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from wsim.compiler import compile_scenario
from wsim.contracts import (
    ControlScope,
    MaterializedIrKind,
    ModelSpecRef,
    NodeRole,
    PacketEventRecord,
    PluginKind,
    PluginManifest,
)
from wsim.engine_ref import reference_capability_manifest
from wsim.materializer import MaterializationRunner, write_ir_parquet
from wsim.store import SeededRng, SqliteArtifactStore

from .support import (
    ScenarioBuilder,
    assert_close,
    compile_plan,
    event_table,
    free_space_path_loss_db,
    jammer_profile,
    log_distance_path_loss_db,
    noise_dbm,
    read_events,
    read_trace,
    run,
    store_plan,
    terminal_profile,
    value_of,
)

SLOT = {"frame_duration_s": 0.05, "slots_per_frame": 10}
AIRTIME_S = 24 * 8 / 1e6 + 512 * 8 / 4e6
NOISE_DBM = noise_dbm(20e6)


def tdma_link(
    *,
    propagation: str,
    propagation_params: dict[str, Any],
    mobility_params: dict[str, Any],
    traffic: str,
    rate_pps: float,
    duration_s: float,
) -> ScenarioBuilder:
    builder = ScenarioBuilder("primitives", duration_s=duration_s).with_profiles(
        terminal_profile(
            "node-a",
            stack_params={**SLOT, "tx_slots": [0]},
            mobility="mob.linear.v1" if mobility_params else "mob.static.v1",
            mobility_params=mobility_params,
        ),
        terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
    )
    builder.with_propagation(propagation, **propagation_params)
    builder.with_node("a", "node-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", traffic=traffic, rate_pps=rate_pps)
    return builder


def link_records(manifest: Any, store: SqliteArtifactStore) -> list[PacketEventRecord]:
    return [record for record in read_trace(manifest, store) if record.src_node_id == "a"]


def test_free_space_propagation_uses_the_friis_loss(store: SqliteArtifactStore) -> None:
    plan = store_plan(
        compile_plan(
            tdma_link(
                propagation="prop.free_space.v1",
                propagation_params={},
                mobility_params={},
                traffic="traffic.cbr.v1",
                rate_pps=10.0,
                duration_s=0.2,
            ).build()
        ),
        store,
    )

    records = link_records(run(plan, store), store)

    assert records
    for record in records:
        assert_close(value_of(record, "rx_power_dbm"), 20.0 - free_space_path_loss_db(60.0, 2.4e9))
        assert_close(
            value_of(record, "effective_sinr_db"),
            20.0 - free_space_path_loss_db(60.0, 2.4e9) - NOISE_DBM,
        )


def test_linear_mobility_moves_the_receiver_and_its_path_loss_follows(
    store: SqliteArtifactStore,
) -> None:
    """``a`` recedes from ``b`` at 10 m/s: every packet is received a little weaker."""
    builder = tdma_link(
        propagation="prop.log_distance.v1",
        propagation_params={"exponent": 3.0},
        mobility_params={"velocity_mps": [-10.0, 0.0, 0.0]},
        traffic="traffic.cbr.v1",
        rate_pps=10.0,
        duration_s=1.0,
    )
    plan = store_plan(compile_plan(builder.build()), store)

    records = link_records(run(plan, store), store)

    assert len(records) == 10
    previous = None
    for record in records:
        tx_start_s = record.sim_time_s - AIRTIME_S  # the position while the packet was sent
        distance_m = 60.0 + 10.0 * tx_start_s
        assert_close(
            value_of(record, "rx_power_dbm"),
            20.0 - log_distance_path_loss_db(distance_m, 2.4e9, exponent=3.0),
            tol=1e-6,
        )
        if previous is not None:
            assert value_of(record, "rx_power_dbm") < previous
        previous = value_of(record, "rx_power_dbm")


def test_poisson_traffic_draws_exponential_inter_arrivals_from_its_own_stream(
    store: SqliteArtifactStore,
) -> None:
    builder = tdma_link(
        propagation="prop.log_distance.v1",
        propagation_params={"exponent": 3.0},
        mobility_params={},
        traffic="traffic.poisson.v1",
        rate_pps=40.0,
        duration_s=1.0,
    )
    plan = store_plan(compile_plan(builder.build()), store)

    first = run(plan, store)
    second = run(plan, store)

    # Re-derive the arrival times from the stream the flow owns.
    rng = SeededRng(plan.expanded_scenario.base_seed, "traffic/f")
    arrival_s = 0.0
    arrivals = [arrival_s]
    while True:
        arrival_s += -math.log(1.0 - rng.random()) / 40.0
        if arrival_s >= 1.0:
            break
        arrivals.append(arrival_s)
    assert first.metrics_summary == second.metrics_summary
    assert first.metrics_summary.total_e2e_packets_sent == len(arrivals)
    # The packets are generated exactly at those instants.
    generated = sorted(
        round(event.sim_time_s, 12)
        for event in read_events(first, store)
        if event.event_kind == "packet_generated"
    )
    assert generated == [round(t, 12) for t in arrivals]


def test_csma_talkers_that_hear_each_other_never_transmit_at_the_same_time(
    store: SqliteArtifactStore,
) -> None:
    builder = ScenarioBuilder("csma", duration_s=0.5).with_profiles(
        terminal_profile("talker", stack="mac.csma.v1"),
        terminal_profile("listener", stack="mac.csma.v1"),
    )
    for index, (x, y) in enumerate(((0.0, 0.0), (0.0, 40.0))):
        builder.with_node(f"x{index}", "talker", position=(x, y, 1.5))
        builder.with_node(f"y{index}", "listener", position=(60.0, y, 1.5))
        builder.with_link(f"x{index}", "rf0", f"y{index}", "rf0")
        builder.with_flow(f"f{index}", f"x{index}", f"y{index}", rate_pps=50.0)
    plan = store_plan(compile_plan(builder.build()), store)

    manifest = run(plan, store)

    spans = sorted(
        (event.payload["tx_start_s"], event.payload["tx_end_s"])
        for event in read_events(manifest, store)
        if event.event_kind == "packet_adjudicated"
    )
    assert len(spans) >= 40  # 25 packets per flow, plus any retransmission
    for (_, earlier_end), (later_start, _) in zip(spans, spans[1:], strict=False):
        assert later_start >= earlier_end  # carrier sense kept the two talkers apart
    assert manifest.metrics_summary.total_e2e_packets_delivered == 50
    assert manifest.metrics_summary.failure_reason_counts == {}


def test_a_passive_monitor_receives_but_never_transmits(store: SqliteArtifactStore) -> None:
    builder = ScenarioBuilder("monitor", duration_s=0.2).with_profiles(
        terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]}),
        terminal_profile(
            "monitor",
            role=NodeRole.PASSIVE_MONITOR,
            tx_power_dbm=0.0,
            stack_params={**SLOT, "tx_slots": [1]},
        ),
    )
    builder.with_node("a", "node-a", position=(0.0, 0.0, 1.5))
    builder.with_node("m", "monitor", position=(80.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "m", "rf0")
    builder.with_flow("f", "a", "m", rate_pps=10.0)
    plan = store_plan(compile_plan(builder.build()), store)

    records = link_records(run(plan, store), store)

    assert len(records) == 2
    assert {record.dst_node_id for record in records} == {"m"}
    assert all(record.delivered_hop and record.delivered_e2e for record in records)


# --------------------------------------------------------------------------
# A Materialized Plugin feeding the engine through the real materializer
# --------------------------------------------------------------------------


class OutageSchedulePlugin:
    """``MaterializedPlugin`` double: compiles an outage schedule into a DISCRETE_EVENT_STREAM."""

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, Any],
        rng: Any,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        table = event_table(
            [
                ("out-1", "node_outage.start", 0.2, "node:b", {}),
                ("out-2", "node_outage.stop", 0.4, "node:b", {}),
            ]
        )
        path = out_dir / "outage_schedule.parquet"
        write_ir_parquet(MaterializedIrKind.DISCRETE_EVENT_STREAM, table, path)
        return MaterializedIrKind.DISCRETE_EVENT_STREAM, path, "1.0"


def test_a_materialized_plugin_feeds_the_engine_through_compile_materialize_and_run(
    store: SqliteArtifactStore,
) -> None:
    """Seam S1 (with the real ``MaterializationRunner``) followed by Seam S2."""
    plugin = OutageSchedulePlugin()
    manifest = PluginManifest(
        plugin_id="py.fault.schedule",
        version="1.0.0",
        kind=PluginKind.MATERIALIZED_MODEL,
        entrypoint="py_fault_schedule:OutageSchedulePlugin",
        dependencies_lock_hash="lock-py.fault.schedule-1.0.0",
        produces_ir_kind=MaterializedIrKind.DISCRETE_EVENT_STREAM,
    )
    builder = tdma_link(
        propagation="prop.log_distance.v1",
        propagation_params={"exponent": 3.0},
        mobility_params={},
        traffic="traffic.cbr.v1",
        rate_pps=10.0,
        duration_s=0.6,
    )
    builder.with_fault("b-outage", ControlScope(node_ids=("b",)), "fault.node_outage.v1")
    spec = builder.build()
    # The fault rule names the Materialized Plugin instead of an engine primitive.
    fault = spec.faults["b-outage"].model_copy(
        update={"rule": ModelSpecRef(type="py.fault.schedule", version="1.0.0")}
    )
    spec = spec.model_copy(update={"faults": {"b-outage": fault}})

    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        plugins={(manifest.plugin_id, manifest.version): manifest},
        materialized_plugins={(manifest.plugin_id, manifest.version): plugin},
        materializer=MaterializationRunner(store),
        store=store,
    )

    # The compiler materialized the plugin once, cached it in the store and pinned its digest.
    assert len(plan.materialized_irs) == 1
    artifact = plan.materialized_irs[0]
    assert artifact.kind is MaterializedIrKind.DISCRETE_EVENT_STREAM
    assert store.get_cached_ir(artifact.cache_key_sha256) is not None
    assert [(locked.plugin_id, locked.kind) for locked in plan.resolved_plugins] == [
        ("py.fault.schedule", PluginKind.MATERIALIZED_MODEL)
    ]

    manifest_run = run(plan, store)  # the plan is already stored by the compiler

    outcomes = [
        ("delivered" if record.delivered_hop else str(record.failure_reason))
        for record in link_records(manifest_run, store)
    ]
    assert outcomes == ["delivered"] * 2 + ["NODE_FAILED"] * 2 + ["delivered"] * 2
    assert manifest_run.materialized_ir_digests == {artifact.ir_id: artifact.artifact_sha256}


class SchedulePlugin:
    """``MaterializedPlugin`` double: one event stream driving traffic and a jammer."""

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, Any],
        rng: Any,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        table = event_table(
            [
                ("pkt-1", "traffic.packet", 0.1, "node:a", {"flow_id": "f"}),
                ("jam-on", "jammer.start", 0.25, "iface:j:rf0", {}),
                ("pkt-2", "traffic.packet", 0.3, "node:a", {"flow_id": "f"}),
                ("jam-off", "jammer.stop", 0.45, "iface:j:rf0", {}),
                ("pkt-3", "traffic.packet", 0.5, "node:a", {"flow_id": "f"}),
            ]
        )
        path = out_dir / "schedule.parquet"
        write_ir_parquet(MaterializedIrKind.DISCRETE_EVENT_STREAM, table, path)
        return MaterializedIrKind.DISCRETE_EVENT_STREAM, path, "1.0"


def test_plugin_backed_traffic_and_jammer_slots_are_driven_by_their_event_stream(
    store: SqliteArtifactStore,
) -> None:
    plugin = SchedulePlugin()
    plugin_manifest = PluginManifest(
        plugin_id="py.schedule",
        version="1.0.0",
        kind=PluginKind.MATERIALIZED_MODEL,
        entrypoint="py_schedule:SchedulePlugin",
        dependencies_lock_hash="lock-py.schedule-1.0.0",
        produces_ir_kind=MaterializedIrKind.DISCRETE_EVENT_STREAM,
    )
    builder = ScenarioBuilder("plugin-slots", duration_s=0.6).with_profiles(
        terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]}),
        terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
        jammer_profile(band=(2.4e9, 20e6)),
    )
    builder.with_node("a", "node-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", traffic="traffic.cbr.v1", rate_pps=10.0)
    builder.with_node("j", "jammer", "red", position=(60.0, 80.0, 10.0))
    builder.with_jammer("barrage", "j")
    base = builder.build()
    slot = ModelSpecRef(type="py.schedule", version="1.0.0")
    spec = base.model_copy(
        update={
            "traffic_flows": {"f": base.traffic_flows["f"].model_copy(update={"model": slot})},
            "jammers": {"barrage": base.jammers["barrage"].model_copy(update={"waveform": slot})},
        }
    )

    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        plugins={(plugin_manifest.plugin_id, plugin_manifest.version): plugin_manifest},
        materialized_plugins={(plugin_manifest.plugin_id, plugin_manifest.version): plugin},
        materializer=MaterializationRunner(store),
        store=store,
    )

    # Two model slots share one plugin invocation: one artifact, materialized once.
    assert len(plan.materialized_irs) == 1
    manifest = run(plan, store)
    outcomes = [
        "delivered" if record.delivered_hop else str(record.failure_reason)
        for record in link_records(manifest, store)
    ]
    assert outcomes == [
        "delivered",
        "JAMMING_DOMINANT",
        "JAMMING_DOMINANT",
        "JAMMING_DOMINANT",
        "delivered",
        "delivered",
    ]
    assert manifest.metrics_summary.total_e2e_packets_sent == 3
