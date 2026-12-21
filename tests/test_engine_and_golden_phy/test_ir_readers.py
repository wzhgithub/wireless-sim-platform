"""All four ``Materialized IR`` readers, fed with real Parquet artifacts, change the simulation.

Every artifact here is written by ``wsim.materializer.write_ir_parquet`` and archived in the
store the way a Materialized Plugin would archive it. ``CHANNEL_TRACE_TENSOR`` is exercised by
the GC-3b tests (measured channels and traced coupling); this module covers the antenna grid,
the PER table and the discrete event stream.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    CapabilityMismatchError,
    FailureReasonCode,
    MaterializedIrKind,
    PacketEventRecord,
    RunnerState,
    ScenarioSpec,
    SemanticValidationError,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.runtime import SimulationRunner
from wsim.store import SqliteArtifactStore

from .support import (
    ScenarioBuilder,
    antenna_grid_table,
    assert_close,
    compile_plan,
    event_table,
    flat_antenna_grid,
    jammer_profile,
    log_distance_path_loss_db,
    noise_dbm,
    per_table_table,
    read_trace,
    run,
    store_ir,
    store_plan,
    terminal_profile,
    value_of,
)

SLOT = {"frame_duration_s": 0.05, "slots_per_frame": 10}
LINK_DISTANCE_M = 60.0
LINK_LOSS_DB = log_distance_path_loss_db(LINK_DISTANCE_M, 2.4e9, exponent=3.0)
NOISE_DBM = noise_dbm(20e6)


def link_builder(*, duration_s: float = 0.6) -> ScenarioBuilder:
    """``a -> b`` along +x: ``a`` transmits in TDMA slot 0, ``b`` listens."""
    builder = ScenarioBuilder("ir-readers", duration_s=duration_s).with_profiles(
        terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]}),
        terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
    )
    builder.with_node("a", "node-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", position=(LINK_DISTANCE_M, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    return builder


def flow_records(manifest: Any, store: SqliteArtifactStore) -> list[PacketEventRecord]:
    """Records of the ``a -> b`` flow."""
    return [record for record in read_trace(manifest, store) if record.src_node_id == "a"]


# --------------------------------------------------------------------------
# ANTENNA_GAIN_GRID
# --------------------------------------------------------------------------


def boresight_gain(theta_deg: float, phi_deg: float) -> float:
    """12 dB on boresight falling to -10 dB sideways, exact on a 10 degree grid."""
    radians = math.radians(theta_deg)
    return 12.0 * math.cos(radians) ** 2 - 10.0 * math.sin(radians) ** 2


def directional_link(*, grid_id: str | None, pointing_deg: float) -> ScenarioSpec:
    antenna_params: dict[str, Any] = {"pointing_az_deg": pointing_deg}
    if grid_id is not None:
        antenna_params["gain_grid_ir_id"] = grid_id
    builder = link_builder(duration_s=0.3)
    builder.profiles["node-a"] = terminal_profile(
        "node-a",
        stack_params={**SLOT, "tx_slots": [0]},
        antenna="ant.directional.v1",
        antenna_params=antenna_params,
    )
    builder.with_flow("f", "a", "b", rate_pps=10.0)
    return builder.build()


def test_a_flat_gain_grid_lifts_the_received_power_by_its_gain(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    grid = store_ir(store, MaterializedIrKind.ANTENNA_GAIN_GRID, flat_antenna_grid(10.0), work_dir)
    spec = directional_link(grid_id=grid.ir_id, pointing_deg=0.0)
    plan = store_plan(compile_plan(spec, grid), store)

    records = flow_records(run(plan, store), store)

    assert records
    for record in records:
        assert_close(value_of(record, "rx_power_dbm"), 20.0 + 10.0 - LINK_LOSS_DB)
        assert_close(value_of(record, "effective_sinr_db"), 20.0 + 10.0 - LINK_LOSS_DB - NOISE_DBM)


def test_the_plan_s_single_antenna_grid_is_bound_to_every_directional_antenna(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    """Without an explicit ``gain_grid_ir_id`` the plan's only antenna grid is the pattern."""
    grid = store_ir(store, MaterializedIrKind.ANTENNA_GAIN_GRID, flat_antenna_grid(6.0), work_dir)
    spec = directional_link(grid_id=None, pointing_deg=0.0)
    plan = store_plan(compile_plan(spec, grid), store)

    records = flow_records(run(plan, store), store)

    assert records
    assert_close(value_of(records[0], "rx_power_dbm"), 20.0 + 6.0 - LINK_LOSS_DB)


def test_a_directional_grid_is_read_in_the_antenna_frame_and_follows_its_pointing(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    grid = store_ir(
        store, MaterializedIrKind.ANTENNA_GAIN_GRID, antenna_grid_table(boresight_gain), work_dir
    )

    def rx_power(pointing_deg: float) -> float:
        spec = directional_link(grid_id=grid.ir_id, pointing_deg=pointing_deg)
        plan = store_plan(compile_plan(spec, grid), store)
        return value_of(flow_records(run(plan, store), store)[0], "rx_power_dbm")

    # Pointed along +x the receiver sits on the boresight; at 90 degrees it is sideways.
    assert_close(rx_power(0.0), 20.0 + boresight_gain(0.0, 0.0) - LINK_LOSS_DB)
    assert_close(rx_power(180.0), 20.0 + boresight_gain(180.0, 0.0) - LINK_LOSS_DB)
    assert_close(rx_power(90.0), 20.0 + boresight_gain(90.0, 0.0) - LINK_LOSS_DB)


def test_an_unknown_gain_grid_reference_is_rejected_before_the_run(
    store: SqliteArtifactStore,
) -> None:
    spec = directional_link(grid_id="antenna_gain_grid:missing", pointing_deg=0.0)
    plan = store_plan(compile_plan(spec), store)
    runner = SimulationRunner()

    with pytest.raises(CapabilityMismatchError, match="gain grid"):
        runner(plan, ReferenceDiscreteEventAdapter(), store)
    assert runner.history[-1] is RunnerState.BUILD_FAILED


# --------------------------------------------------------------------------
# PER_LOOKUP_TABLE
# --------------------------------------------------------------------------


def per_scenario(reference: str | None) -> ScenarioSpec:
    builder = link_builder(duration_s=0.3)
    builder.profiles["node-b"] = terminal_profile(
        "node-b", stack_params={**SLOT, "tx_slots": [5]}, per_table_ref=reference
    )
    builder.with_flow("f", "a", "b", rate_pps=20.0)
    return builder.build()


@pytest.mark.parametrize("explicit_reference", [True, False])
def test_a_per_lookup_table_decides_every_reception(
    store: SqliteArtifactStore, work_dir: Path, explicit_reference: bool
) -> None:
    """A table that always fails loses a link the built-in curve delivers every packet of."""
    table = store_ir(
        store,
        MaterializedIrKind.PER_LOOKUP_TABLE,
        per_table_table({2: [(-30.0, 1.0), (60.0, 1.0)]}),
        work_dir,
    )
    reference = table.ir_id if explicit_reference else None  # None: the plan's only table
    plan = store_plan(compile_plan(per_scenario(reference), table), store)

    records = flow_records(run(plan, store), store)

    assert len(records) == 6
    assert all(not record.delivered_hop and record.per == 1.0 for record in records)
    assert {record.failure_reason for record in records} == {FailureReasonCode.LOW_SINR}
    control = store_plan(compile_plan(per_scenario(None)), store)
    control_records = flow_records(run(control, store), store)
    assert len(control_records) == 6 and all(record.delivered_hop for record in control_records)


# --------------------------------------------------------------------------
# DISCRETE_EVENT_STREAM
# --------------------------------------------------------------------------

Event = tuple[str, str, float, str, dict[str, Any]]


def event_stream(store: SqliteArtifactStore, work_dir: Path, events: list[Event]) -> Any:
    return store_ir(store, MaterializedIrKind.DISCRETE_EVENT_STREAM, event_table(events), work_dir)


def with_jammer(builder: ScenarioBuilder) -> ScenarioBuilder:
    builder.with_profiles(jammer_profile())
    builder.with_node("j", "jammer", "red", position=(LINK_DISTANCE_M, 80.0, 10.0))
    builder.with_jammer("barrage", "j")
    return builder


def test_traffic_packet_events_generate_flow_packets_at_their_own_times(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    builder = link_builder()
    # One analytical packet at t=0 (0.5 pps); the event stream adds three more.
    builder.with_flow("f", "a", "b", rate_pps=0.5)
    stream = event_stream(
        store,
        work_dir,
        [
            ("pkt-1", "traffic.packet", 0.12, "node:a", {"flow_id": "f"}),
            ("pkt-2", "traffic.packet", 0.32, "node:a", {"flow_id": "f"}),
            ("pkt-3", "traffic.packet", 0.52, "node:a", {"flow_id": "f"}),
        ],
    )
    plan = store_plan(compile_plan(builder.build(), stream), store)

    manifest = run(plan, store)
    records = flow_records(manifest, store)

    assert manifest.metrics_summary.total_e2e_packets_sent == 4
    # Event packets wait for the next TDMA slot of a: 0.15 s, 0.35 s and 0.55 s.
    assert [round(record.sim_time_s, 3) for record in records] == [0.001, 0.151, 0.351, 0.551]
    assert {record.lineage.flow_packet_id for record in records} == {
        "f#000001",
        "f#000002",
        "f#000003",
        "f#000004",
    }
    assert all(record.delivered_hop for record in records)


def test_jammer_start_and_stop_events_shape_the_jamming_window(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    builder = with_jammer(link_builder())
    builder.with_flow("f", "a", "b", rate_pps=10.0)
    stream = event_stream(
        store,
        work_dir,
        [
            ("off-0", "jammer.stop", 0.0, "iface:j:rf0", {}),
            ("on-1", "jammer.start", 0.2, "iface:j:rf0", {}),
            ("off-1", "jammer.stop", 0.4, "iface:j:rf0", {}),
        ],
    )
    plan = store_plan(compile_plan(builder.build(), stream), store)

    records = flow_records(run(plan, store), store)

    def outcome(record: PacketEventRecord) -> str:
        return "delivered" if record.delivered_hop else str(record.failure_reason)

    # Every reception inside [0.2 s, 0.4 s) is jammed; none outside the window is.
    assert [outcome(record) for record in records if record.sim_time_s < 0.2] == ["delivered"] * 2
    assert {outcome(record) for record in records if 0.2 <= record.sim_time_s < 0.4} == {
        "JAMMING_DOMINANT"
    }
    assert {outcome(record) for record in records if record.sim_time_s >= 0.4} == {"delivered"}


def test_node_and_link_outage_events_scope_the_failure_to_their_window(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    def outcomes(kind: str, target: str) -> list[tuple[float, str]]:
        builder = link_builder()
        builder.with_flow("f", "a", "b", rate_pps=10.0)
        stream = event_stream(
            store,
            work_dir,
            [
                ("on", f"{kind}.start", 0.2, target, {}),
                ("off", f"{kind}.stop", 0.4, target, {}),
            ],
        )
        plan = store_plan(compile_plan(builder.build(), stream), store)
        return [
            (record.sim_time_s, "delivered" if record.delivered_hop else str(record.failure_reason))
            for record in flow_records(run(plan, store), store)
        ]

    # Inside [0.2 s, 0.4 s) every hop attempt fails with the outage code; outside none does.
    cases = (
        ("node_outage", "node:b", "NODE_FAILED"),
        ("link_outage", "iface:a:rf0", "LINK_OUTAGE"),
    )
    for kind, target, code in cases:
        timed = outcomes(kind, target)
        assert timed
        assert {outcome for time_s, outcome in timed if time_s < 0.2} == {"delivered"}
        assert {outcome for time_s, outcome in timed if 0.2 <= time_s < 0.4} == {code}
        assert {outcome for time_s, outcome in timed if time_s >= 0.4} == {"delivered"}


def test_an_unknown_event_kind_is_rejected_before_the_run(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    builder = link_builder()
    builder.with_flow("f", "a", "b", rate_pps=10.0)
    stream = event_stream(store, work_dir, [("x", "packet.drop", 0.1, "iface:b:rf0", {})])
    plan = store_plan(compile_plan(builder.build(), stream), store)
    runner = SimulationRunner()

    with pytest.raises(SemanticValidationError, match="unknown event_kind"):
        runner(plan, ReferenceDiscreteEventAdapter(), store)
    assert runner.history[-1] is RunnerState.BUILD_FAILED


def test_an_empty_event_stream_runs_cleanly(store: SqliteArtifactStore, work_dir: Path) -> None:
    builder = link_builder(duration_s=0.3)
    builder.with_flow("f", "a", "b", rate_pps=10.0)
    plan = store_plan(compile_plan(builder.build(), event_stream(store, work_dir, [])), store)

    manifest = run(plan, store)

    assert len(flow_records(manifest, store)) == 3
