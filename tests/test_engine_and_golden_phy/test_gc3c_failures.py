"""GC-3c — MAC/topology vs. PHY failure codes, and fail-fast on data gaps and PER lookups."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    BindingMap,
    BuildPlan,
    ChannelAuthorityMode,
    ConfidenceLevel,
    ControlScope,
    DataAlignmentPolicy,
    DataBindingEntry,
    DataGapError,
    FailureReasonCode,
    GapPolicy,
    InterfaceTargetRef,
    MaterializedIrKind,
    OutOfRangeError,
    OutOfRangePolicy,
    PacketEventRecord,
    RunnerState,
    ScenarioSpec,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.runtime import SimulationRunner
from wsim.store import SqliteArtifactStore

from .support import (
    MAC_FAILURES,
    PHY_FAILURES,
    ScenarioBuilder,
    ScriptedHook,
    co_channel_scenario,
    compile_plan,
    jammer_profile,
    knob_commit,
    measured_asset,
    measured_link_scenario,
    node_target,
    per_table_table,
    read_trace,
    run,
    store_channel_trace,
    store_ir,
    store_plan,
    terminal_profile,
    trace_row,
)


def run_measured(
    store: SqliteArtifactStore,
    work_dir: Path,
    rows: list[dict[str, Any]],
    spec: ScenarioSpec,
    asset: Any,
) -> tuple[Any, list[PacketEventRecord]]:
    """Run a measured link and return its manifest with the victim flow's records."""
    trace = store_channel_trace(store, rows, work_dir)
    plan = store_plan(
        compile_plan(spec, trace, assets={(asset.asset_id, asset.version): asset}), store
    )
    manifest = run(plan, store)
    return manifest, [r for r in read_trace(manifest, store) if r.lineage.flow_id == "victim"]


SLOT = {"frame_duration_s": 0.05, "slots_per_frame": 10}
#: ``(rule primitive, Control Scope, rule params)`` of one fault of a scenario.
FaultSetup = tuple[str, ControlScope, dict[str, Any]]


def pair_scenario(
    *,
    a_slots: tuple[int, ...] = (0,),
    b_slots: tuple[int, ...] = (5,),
    flows: tuple[tuple[str, str], ...] = (("a", "b"),),
    distance_m: float = 60.0,
    isolated_node: bool = False,
    fault: FaultSetup | None = None,
    per_table_ref: str | None = None,
    with_jammer: bool = False,
    duration_s: float = 0.5,
) -> ScenarioSpec:
    """TDMA nodes ``a`` and ``b`` linked ``a -> b`` (and ``b -> a`` when a flow needs it)."""
    builder = ScenarioBuilder("failure-codes", duration_s=duration_s).with_profiles(
        terminal_profile("node-a", stack_params={**SLOT, "tx_slots": list(a_slots)}),
        terminal_profile(
            "node-b", stack_params={**SLOT, "tx_slots": list(b_slots)}, per_table_ref=per_table_ref
        ),
    )
    if with_jammer:
        builder.with_profiles(jammer_profile())
    builder.with_node("a", "node-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", position=(distance_m, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    if any(source == "b" for source, _ in flows):
        builder.with_link("b", "rf0", "a", "rf0")
    if isolated_node:
        builder.with_node("c", "node-b", position=(500.0, 500.0, 1.5))
    for index, (source, destination) in enumerate(flows):
        builder.with_flow(f"flow-{index}", source, destination, rate_pps=10.0)
    if fault is not None:
        rule, scope, params = fault
        builder.with_fault("the-fault", scope, rule, **params)
    if with_jammer:
        builder.with_node("j", "jammer", "red", position=(distance_m, 80.0, 10.0))
        builder.with_jammer("barrage", "j")
    return builder.build()


def failing_records(
    store: SqliteArtifactStore, spec: ScenarioSpec, *artifacts: Any
) -> list[PacketEventRecord]:
    """The records that failed their hop when ``spec`` runs through Seam S2."""
    plan = store_plan(compile_plan(spec, *artifacts), store)
    return [record for record in read_trace(run(plan, store), store) if not record.delivered_hop]


# --------------------------------------------------------------------------
# MAC / topology / routing failures
# --------------------------------------------------------------------------

MAC_CASES: dict[str, Callable[[], ScenarioSpec]] = {
    "NO_ROUTE": lambda: pair_scenario(flows=(("a", "c"),), isolated_node=True),
    "NO_SLOT": lambda: pair_scenario(a_slots=()),
    "HALF_DUPLEX_BLOCKED": lambda: pair_scenario(
        a_slots=(0,), b_slots=(0,), flows=(("a", "b"), ("b", "a"))
    ),
    "LINK_OUTAGE": lambda: pair_scenario(
        fault=(
            "fault.link_outage.v1",
            ControlScope(
                interface_refs=(
                    InterfaceTargetRef(node_id="a", interface_id="rf0"),
                    InterfaceTargetRef(node_id="b", interface_id="rf0"),
                )
            ),
            {"start_s": 0.0},
        )
    ),
    "NODE_FAILED": lambda: pair_scenario(
        fault=("fault.node_outage.v1", ControlScope(node_ids=("b",)), {"start_s": 0.0})
    ),
}


@pytest.mark.parametrize("code", sorted(MAC_CASES))
def test_mac_and_topology_failures_carry_their_own_reason_codes(
    store: SqliteArtifactStore, code: str
) -> None:
    records = failing_records(store, MAC_CASES[code]())

    assert records
    assert {record.failure_reason for record in records} == {FailureReasonCode(code)}
    # A MAC/topology failure never went through the PHY chain: it carries no PHY measurement.
    assert all(
        record.effective_sinr_db is None
        and record.rx_power_dbm is None
        and record.interference_dbm is None
        and record.per is None
        for record in records
    )


def test_unregistered_is_reported_for_a_next_hop_without_a_logical_link(
    store: SqliteArtifactStore,
) -> None:
    base = pair_scenario(flows=(("a", "c"),), isolated_node=True, duration_s=0.6)
    # Two isolated nodes: the override names "d", which has no Logical Link from a at all.
    nodes = {**base.nodes, "d": base.nodes["c"].model_copy(update={"node_id": "d"})}
    spec = base.model_copy(update={"nodes": nodes})
    plan = store_plan(compile_plan(spec), store)
    hook = ScriptedHook(
        plan={
            0.1: [
                knob_commit(
                    node_target("a"),
                    "routing.next_hop",
                    {"dst_node_id": "c", "next_hop_node_id": "d"},
                    apply_at_s=0.1,
                )
            ]
        }
    )

    manifest = run(plan, store, control_hook=hook)

    counts = manifest.metrics_summary.failure_reason_counts
    # Six packets in 0.6 s: the two generated before the override have no route; the four
    # generated afterwards follow the override into a neighbour that is not linked.
    assert counts["NO_ROUTE"] == 2
    assert counts["UNREGISTERED"] == 4


# --------------------------------------------------------------------------
# Unified Per-Packet Adjudication Chain failures
# --------------------------------------------------------------------------

PHY_CASES: dict[str, Callable[[], ScenarioSpec]] = {
    # 800 m: about -11 dB, below the header sync threshold.
    "HEADER_SYNC_FAILED": lambda: pair_scenario(distance_m=800.0),
    # A co-channel talker 60 m from the receiver: the wanted signal no longer decodes.
    "LOW_SINR": lambda: co_channel_scenario(
        with_interferer=True, interferer_distance_m=60.0, duration_s=0.3
    ),
    # A clean 60 m link sits in the transition region of the built-in PER curve.
    # A 100 m link sits at about 16 dB, inside the transition of the built-in PER curve.
    "CRC_FAILED": lambda: pair_scenario(distance_m=100.0, duration_s=2.0),
    "JAMMING_DOMINANT": lambda: pair_scenario(with_jammer=True),
}


@pytest.mark.parametrize("code", sorted(PHY_CASES))
def test_phy_failures_carry_their_own_reason_codes(store: SqliteArtifactStore, code: str) -> None:
    # Only the victim link is judged here; a co-channel talker has losses of its own.
    records = [
        record
        for record in failing_records(store, PHY_CASES[code]())
        if record.lineage.flow_id != "talker"
    ]

    assert records
    assert {record.failure_reason for record in records} == {FailureReasonCode(code)}
    # A PHY failure was adjudicated by the chain: it carries the SINR the chain computed.
    assert all(record.effective_sinr_db is not None for record in records)


def test_mac_and_phy_failures_are_counted_in_separate_buckets(store: SqliteArtifactStore) -> None:
    """One run with a jammed link (PHY) and an unroutable flow (MAC): every loss lands in
    exactly one reason bucket, and the two classes never mix."""
    base = co_channel_scenario(with_interferer=True, with_jammer=True, duration_s=0.3)
    orphan = base.nodes["a"].model_copy(update={"node_id": "orphan"})
    unroutable = base.traffic_flows["victim"].model_copy(
        update={"flow_id": "unroutable", "src_node_id": "orphan", "dst_node_id": "y"}
    )
    spec = base.model_copy(
        update={
            "nodes": {**base.nodes, "orphan": orphan},
            "traffic_flows": {**base.traffic_flows, "unroutable": unroutable},
        }
    )
    plan = store_plan(compile_plan(spec), store)

    manifest = run(plan, store)
    records = read_trace(manifest, store)
    counts = manifest.metrics_summary.failure_reason_counts

    phy_total = sum(counts.get(code.value, 0) for code in PHY_FAILURES)
    mac_total = sum(counts.get(code.value, 0) for code in MAC_FAILURES)
    assert phy_total > 0 and mac_total > 0
    assert (
        phy_total + mac_total
        == sum(counts.values())
        == sum(not record.delivered_hop for record in records)
    )
    # A record is in the MAC class exactly when it carries no PHY measurement.
    for record in records:
        if record.delivered_hop:
            continue
        assert record.failure_reason is not None
        is_mac = record.failure_reason in MAC_FAILURES
        assert is_mac == (record.effective_sinr_db is None)
        assert is_mac == (record.rx_power_dbm is None)


# --------------------------------------------------------------------------
# Runtime data gaps
# --------------------------------------------------------------------------


def gap_rows() -> list[dict[str, Any]]:
    """A traced loss that is missing between 0.25 s and 0.5 s."""
    return [
        trace_row("a", "b", 0.0, path_loss_db=90.0),
        trace_row("a", "b", 0.25, sample_source="unavailable"),
        trace_row("a", "b", 0.5, path_loss_db=90.0),
        trace_row("a", "b", 0.6, path_loss_db=90.0),
    ]


def gap_scenario(gap_policy: GapPolicy) -> tuple[ScenarioSpec, Any]:
    asset = measured_asset()
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        propagation="prop.passthrough.v1",
        gap_policy=gap_policy,
        duration_s=0.6,
    )
    return spec, asset


def in_gap(records: list[PacketEventRecord]) -> list[PacketEventRecord]:
    """Records of attempts adjudicated while the trace has no data."""
    return [record for record in records if 0.25 < record.sim_time_s < 0.5]


def test_an_unavailable_sample_fails_fast_with_a_data_gap_error(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    spec, asset = gap_scenario(GapPolicy.FAIL_FAST)
    plan = store_plan(
        compile_plan(
            spec,
            store_channel_trace(store, gap_rows(), work_dir),
            assets={(asset.asset_id, asset.version): asset},
        ),
        store,
    )
    runner = SimulationRunner()

    with pytest.raises(DataGapError) as exc_info:
        runner(plan, ReferenceDiscreteEventAdapter(), store)

    assert exc_info.value.http_status == 422
    assert exc_info.value.details["gap_policy"] == "fail_fast"
    assert runner.history[-1] is RunnerState.RUN_FAILED


def test_an_unavailable_sample_is_recorded_as_data_gap_unavailable_under_mark_unavailable(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    spec, asset = gap_scenario(GapPolicy.MARK_UNAVAILABLE)

    manifest, records = run_measured(store, work_dir, gap_rows(), spec, asset)
    gaps = in_gap(records)

    # The packets generated at 0.3 s and 0.4 s have no channel data; every attempt made while
    # the gap lasts is recorded as such.
    assert {record.lineage.flow_packet_id for record in gaps} == {
        "victim#000004",
        "victim#000005",
    }
    assert len(gaps) >= 2
    assert all(
        record.failure_reason is FailureReasonCode.DATA_GAP_UNAVAILABLE
        and record.effective_sinr_db is None
        for record in gaps
    )
    assert manifest.metrics_summary.failure_reason_counts["DATA_GAP_UNAVAILABLE"] == len(gaps)
    # Packets outside the gap are unaffected.
    outside = [
        record
        for record in records
        if record.lineage.flow_packet_id not in {g.lineage.flow_packet_id for g in gaps}
    ]
    assert outside and all(record.delivered_hop for record in outside)


def test_an_unavailable_sample_holds_the_last_measurement_under_hold_last(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    spec, asset = gap_scenario(GapPolicy.HOLD_LAST)

    _, records = run_measured(store, work_dir, gap_rows(), spec, asset)

    assert in_gap(records)
    for record in records:
        assert record.delivered_hop
        assert record.rx_power_dbm == pytest.approx(20.0 - 90.0)


def test_fallback_model_has_no_model_to_fall_back_to_under_a_passthrough_environment(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    spec, asset = gap_scenario(GapPolicy.FALLBACK_MODEL)

    with pytest.raises(DataGapError, match="no model to fall back"):
        run_measured(store, work_dir, gap_rows(), spec, asset)


# --------------------------------------------------------------------------
# PER lookup out of range
# --------------------------------------------------------------------------

#: PER is 1 up to -30 dB and 0 from 10 dB: a clean 60 m link (about 22.6 dB) lies above it.
NARROW_PER = {2: [(-30.0, 1.0), (10.0, 0.0)]}


def narrow_per_scenario(
    store: SqliteArtifactStore, work_dir: Path, *, policy: OutOfRangePolicy, mcs: int = 2
) -> tuple[BuildPlan, Any]:
    """The victim link reading a narrow PER table, under the scenario's out-of-range policy."""
    asset = measured_asset()
    table = store_ir(
        store, MaterializedIrKind.PER_LOOKUP_TABLE, per_table_table(NARROW_PER), work_dir
    )
    base = pair_scenario(per_table_ref=table.ir_id, duration_s=0.3)
    flow = base.traffic_flows["flow-0"].model_copy(update={"mcs": mcs})
    binding = DataBindingEntry(
        asset_id=asset.asset_id,
        asset_version=asset.version,
        binding_map=BindingMap(
            raw_to_node_id={"n0": "a", "n1": "b"}, raw_to_interface_id={"i0": "rf0"}
        ),
        alignment=DataAlignmentPolicy(out_of_range_policy=policy),
    )
    spec = base.model_copy(update={"data_bindings": (binding,), "traffic_flows": {"flow-0": flow}})
    return compile_plan(spec, table, assets={(asset.asset_id, asset.version): asset}), table


def test_per_lookup_outside_the_table_fails_fast_with_an_out_of_range_error(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    plan, _ = narrow_per_scenario(store, work_dir, policy=OutOfRangePolicy.FAIL_FAST)
    store_plan(plan, store)
    runner = SimulationRunner()

    with pytest.raises(OutOfRangeError) as exc_info:
        runner(plan, ReferenceDiscreteEventAdapter(), store)

    assert exc_info.value.http_status == 422
    assert exc_info.value.details["mcs"] == 2
    assert (
        exc_info.value.details["table_min_sinr_db"],
        exc_info.value.details["table_max_sinr_db"],
    ) == (-30.0, 10.0)
    assert exc_info.value.details["effective_sinr_db"] > 10.0
    assert runner.history[-1] is RunnerState.RUN_FAILED


def test_per_lookup_outside_the_table_clamps_to_the_table_edge_under_clamp_unscaled(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    plan, table = narrow_per_scenario(store, work_dir, policy=OutOfRangePolicy.CLAMP_UNSCALED)
    store_plan(plan, store)

    manifest = run(plan, store)
    records = read_trace(manifest, store)

    # The SINR is clamped to the table's upper edge, where the PER is 0.
    assert table is not None
    assert plan.confidence_level is ConfidenceLevel.EXTRAPOLATED_OR_FALLBACK
    assert manifest.confidence_level is ConfidenceLevel.EXTRAPOLATED_OR_FALLBACK
    assert records and all(record.delivered_hop for record in records)
    assert {record.per for record in records} == {0.0}


def test_clamping_cannot_invent_a_curve_for_an_untabulated_mcs(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    plan, _ = narrow_per_scenario(store, work_dir, policy=OutOfRangePolicy.CLAMP_UNSCALED, mcs=5)
    store_plan(plan, store)

    with pytest.raises(OutOfRangeError, match="MCS 5"):
        run(plan, store)


def test_a_packet_cut_short_by_a_node_outage_is_never_delivered(
    store: SqliteArtifactStore,
) -> None:
    """The source fails while its first packet is on the air (0 to 1.216 ms)."""
    spec = pair_scenario(
        distance_m=60.0,
        duration_s=0.5,
        fault=(
            "fault.node_outage.v1",
            ControlScope(node_ids=("a",)),
            {"start_s": 0.0006, "end_s": 0.3},
        ),
    )
    plan = store_plan(compile_plan(spec), store)

    manifest = run(plan, store)
    records = [record for record in read_trace(manifest, store) if record.src_node_id == "a"]

    cut_short = [record for record in records if abs(record.sim_time_s - 0.001216) < 1e-9]
    assert len(cut_short) == 1 and cut_short[0].failure_reason is FailureReasonCode.NODE_FAILED
    during = [record for record in records if 0.001216 < record.sim_time_s < 0.3]
    assert during and all(
        record.failure_reason is FailureReasonCode.NODE_FAILED for record in during
    )
    after = [record for record in records if record.sim_time_s >= 0.3]
    assert after and all(record.delivered_hop for record in after)
    assert manifest.metrics_summary.total_e2e_packets_delivered == len(after)
