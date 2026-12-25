"""Builders for the ``ns-3 + 5G-LENA`` adapter tests: a plan, its IR files and a run's output.

Everything is plain deterministic data. The ``BuildPlan`` is compiled for real through Seam S1,
its ``Materialized IR`` files are written with the landed materializer and archived in the
content-addressed store as a Materialized Plugin would store them, and the output files are
written with the platform's own trace writers, as the engine in the container has to write them.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pyarrow as pa

from wsim.compiler import build_plan_digest_payload, compile_scenario
from wsim.contracts import (
    BuildPlan,
    EngineCapabilityManifest,
    EnvironmentSpec,
    FailureReasonCode,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    MaterializedIrArtifact,
    MaterializedIrKind,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PacketEventRecord,
    PacketLineage,
    RadioInterfaceSpec,
    ScenarioSpec,
    SimulationMetricsSummary,
    TrafficFlowSpec,
    sha256_canonical,
)
from wsim.contracts.twin import PrbAllocationEntry
from wsim.engine_lena.results import PRB_TRACE_KIND, SUMMARY_FORMAT, prb_trace_schema
from wsim.engine_ref import reference_capability_manifest
from wsim.materializer import write_ir_parquet
from wsim.materializer.ir_formats import ir_arrow_schema
from wsim.runtime.trace import TraceEvent, write_event_trace_parquet, write_packet_trace_parquet
from wsim.store import SqliteArtifactStore
from wsim.store.parquet import write_canonical_parquet

#: Capability API the containerized engine publishes: the reference engine's, one minor ahead.
LENA_CAPABILITY_API = "1.1.0"
LENA_BASELINE_ID = "ns3-5g-lena-v5.4"

NODE_A = "a"
NODE_B = "b"


def model(model_type: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=model_type, version="1.0.0", params=params)


def lena_manifest() -> EngineCapabilityManifest:
    """A manifest of the containerized engine's form, offering what the test scenario uses."""
    reference = reference_capability_manifest().model_dump(mode="json")
    reference["engine_capability_api"] = LENA_CAPABILITY_API
    reference["ns3_baseline_id"] = LENA_BASELINE_ID
    return EngineCapabilityManifest.model_validate(reference)


def single_link_scenario(*, duration_s: float = 2.0, base_seed: int = 42) -> ScenarioSpec:
    """One link ``a → b``: two terminals, one flow, the reference engine's own primitives."""
    interface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=model("ant.isotropic.v1"),
        protocol_stack=model("mac.tdma.v1"),
    )
    profile = NodeProfile(
        profile_id="terminal",
        role=NodeRole.TERMINAL,
        mobility=model("mob.static.v1"),
        interfaces=(interface,),
    )
    return ScenarioSpec(
        scenario_id="lena-single-link",
        duration_s=duration_s,
        environment=EnvironmentSpec(propagation=model("prop.log_distance.v1", exponent=3.0)),
        node_profiles={"terminal": profile},
        nodes={
            NODE_A: HeterogeneousNodeSpec(
                node_id=NODE_A, profile_id="terminal", position_m=(0.0, 0.0, 1.5)
            ),
            NODE_B: HeterogeneousNodeSpec(
                node_id=NODE_B, profile_id="terminal", position_m=(100.0, 0.0, 1.5)
            ),
        },
        logical_links={
            "ab": LogicalLinkSpec(
                link_id="ab",
                src_node_id=NODE_A,
                src_interface_id="rf0",
                dst_node_id=NODE_B,
                dst_interface_id="rf0",
                link_role=LinkRole.ACCESS,
            )
        },
        traffic_flows={
            "f": TrafficFlowSpec(
                flow_id="f",
                src_node_id=NODE_A,
                dst_node_id=NODE_B,
                model=model("traffic.cbr.v1", rate_pps=10.0),
                start_s=0.0,
                stop_s=duration_s,
                packet_size_bytes=256,
                mcs=2,
            )
        },
        base_seed=base_seed,
    )


def single_link_plan(*, duration_s: float = 2.0, base_seed: int = 42) -> BuildPlan:
    """Compile :func:`single_link_scenario` against the reference manifest, as every plan is."""
    return compile_scenario(
        single_link_scenario(duration_s=duration_s, base_seed=base_seed),
        reference_capability_manifest(),
    )


def _redigest(plan: BuildPlan) -> BuildPlan:
    """Give ``plan`` the digest that covers its current content."""
    zeroed = plan.model_copy(update={"build_plan_digest": "0" * 64})
    return zeroed.model_copy(
        update={"build_plan_digest": sha256_canonical(build_plan_digest_payload(zeroed))}
    )


# --------------------------------------------------------------------------
# Materialized IR files
# --------------------------------------------------------------------------


def _ir_table(kind: MaterializedIrKind) -> pa.Table:
    """A small, complete IR of ``kind``."""
    if kind is MaterializedIrKind.ANTENNA_GAIN_GRID:
        thetas, phis = range(0, 181, 30), range(0, 360, 60)
        return pa.table(
            {
                "theta_deg": pa.array([float(t) for t in thetas for _ in phis], pa.float64()),
                "phi_deg": pa.array([float(p) for _ in thetas for p in phis], pa.float64()),
                "gain_db": pa.array([0.0] * len(thetas) * len(phis), pa.float64()),
            },
            schema=ir_arrow_schema(kind),
        )
    if kind is MaterializedIrKind.PER_LOOKUP_TABLE:
        points = [(snr, 0.5 if snr < 10.0 else 0.01) for snr in (0.0, 10.0, 20.0)]
        return pa.table(
            {
                "mcs": pa.array([mcs for mcs in (0, 2) for _ in points], pa.int32()),
                "snr_db": pa.array([snr for _ in (0, 2) for snr, _ in points], pa.float64()),
                "per": pa.array([per for _ in (0, 2) for _, per in points], pa.float64()),
            },
            schema=ir_arrow_schema(kind),
        )
    rows = sorted(
        [("e1", "fault_edge", 0.5, f"node:{NODE_A}"), ("e2", "fault_edge", 1.0, f"node:{NODE_B}")],
        key=lambda row: (row[2], row[0]),
    )
    return pa.table(
        {
            "event_id": pa.array([row[0] for row in rows], pa.string()),
            "event_kind": pa.array([row[1] for row in rows], pa.string()),
            "sim_time_s": pa.array([row[2] for row in rows], pa.float64()),
            "target_id": pa.array([row[3] for row in rows], pa.string()),
            "payload_json": pa.array(["{}"] * len(rows), pa.string()),
        },
        schema=ir_arrow_schema(MaterializedIrKind.DISCRETE_EVENT_STREAM),
    )


def store_plan_with_irs(store: SqliteArtifactStore, plan: BuildPlan, work: Path) -> BuildPlan:
    """Archive an IR file of each of three kinds and attach them to ``plan`` in ``store``."""
    work.mkdir(parents=True, exist_ok=True)
    artifacts: list[MaterializedIrArtifact] = []
    for kind in (
        MaterializedIrKind.ANTENNA_GAIN_GRID,
        MaterializedIrKind.PER_LOOKUP_TABLE,
        MaterializedIrKind.DISCRETE_EVENT_STREAM,
    ):
        path = work / f"{kind.value}.parquet"
        write_ir_parquet(kind, _ir_table(kind), path)
        uri, digest = store.put_bytes("ir", path.read_bytes(), ".parquet")
        artifacts.append(
            MaterializedIrArtifact(
                ir_id=f"{kind.value}:{digest[:16]}",
                kind=kind,
                ir_schema_version="1.0",
                cache_key_sha256=sha256_canonical({"ir": digest}),
                artifact_sha256=digest,
                uri=uri,
            )
        )
    ordered = tuple(sorted(artifacts, key=lambda artifact: artifact.ir_id))
    return store_plan(_redigest(plan.model_copy(update={"materialized_irs": ordered})), store)


def store_plan(plan: BuildPlan, store: SqliteArtifactStore) -> BuildPlan:
    """Persist ``plan`` so runs of it can be recorded."""
    store.save_build_plan(plan)
    return plan


# --------------------------------------------------------------------------
# What a finished run leaves in its output directory
# --------------------------------------------------------------------------


def packet_records(count: int = 6) -> tuple[PacketEventRecord, ...]:
    """``count`` hop transmissions on link ``a → b``; every second one is lost."""
    return tuple(
        PacketEventRecord(
            sim_time_s=0.1 * (index + 1),
            lineage=PacketLineage(
                flow_id="f",
                flow_packet_id=f"f-{index:04d}",
                hop_id=0,
                transmission_id=f"tx-{index:04d}",
                attempt_id=1,
            ),
            src_node_id=NODE_A,
            src_interface_id="rf0",
            dst_node_id=NODE_B,
            dst_interface_id="rf0",
            delivered_hop=index % 2 == 0,
            delivered_e2e=index % 2 == 0,
            rx_power_dbm=-70.0,
            interference_dbm=-100.0,
            noise_dbm=-95.0,
            effective_sinr_db=25.0,
            per=0.01,
            failure_reason=None if index % 2 == 0 else FailureReasonCode.CRC_FAILED,
        )
        for index in range(count)
    )


def trace_events() -> tuple[TraceEvent, ...]:
    return (
        TraceEvent(
            sim_time_s=0.5,
            event_kind="knob_commit",
            target_id=f"node:{NODE_A}",
            payload={"knob_id": "radio.tx_power_dbm"},
        ),
        TraceEvent(
            sim_time_s=1.5,
            event_kind="handover",
            target_id=f"node:{NODE_B}",
            payload={"target": "gnb-2"},
        ),
    )


def prb_entries() -> tuple[PrbAllocationEntry, ...]:
    return (
        PrbAllocationEntry(
            slot_index=0, node_id=NODE_A, link_direction="uplink", start_prb=0, prb_count=4
        ),
        PrbAllocationEntry(
            slot_index=1, node_id=NODE_B, link_direction="downlink", start_prb=8, prb_count=12
        ),
    )


def summary_document(
    plan: BuildPlan, seed: int, records: Sequence[PacketEventRecord]
) -> dict[str, Any]:
    """The run summary the engine writes, in the envelope the adapter reads."""
    delivered = sum(record.delivered_hop for record in records)
    metrics = SimulationMetricsSummary(
        total_e2e_packets_sent=len(records),
        total_e2e_packets_delivered=delivered,
        e2e_delivery_ratio=delivered / len(records),
        total_hop_transmissions=len(records),
        total_hop_successes=delivered,
        mean_e2e_delay_ms=1.25,
        mean_sinr_db=25.0,
        failure_reason_counts={"CRC_FAILED": len(records) - delivered},
        interference_edges_evaluated=2,
    )
    return {
        "format": SUMMARY_FORMAT,
        "build_plan_digest": plan.build_plan_digest,
        "seed": seed,
        "sim_time_s": plan.expanded_scenario.duration_s,
        "metrics_summary": metrics.model_dump(mode="json"),
        "termination_reason": "completed",
        "warnings": [],
        "handovers": 0,
        "slot_duration_s": 0.0005,
    }


def write_prb_trace(entries: Sequence[PrbAllocationEntry], path: Path) -> None:
    """Write a PRB trace as the engine does: the contract's rows, in the canonical trace form.

    Written independently of the adapter's own writer, so that reading it back is evidence that
    the adapter reads the format and not merely what it wrote.
    """
    rows = sorted(
        entries, key=lambda entry: (entry.slot_index, entry.node_id, entry.link_direction)
    )
    table = pa.table(
        {
            "slot_index": pa.array([entry.slot_index for entry in rows], pa.int64()),
            "node_id": pa.array([entry.node_id for entry in rows], pa.string()),
            "link_direction": pa.array([entry.link_direction for entry in rows], pa.string()),
            "start_prb": pa.array([entry.start_prb for entry in rows], pa.int64()),
            "prb_count": pa.array([entry.prb_count for entry in rows], pa.int64()),
        },
        schema=prb_trace_schema(),
    )
    write_canonical_parquet(
        table,
        path,
        metadata={
            "wsim.format": "wsim-run-trace",
            "wsim.trace_kind": PRB_TRACE_KIND,
            "wsim.trace_schema_version": "1.0",
        },
    )


def publish_outputs(directory: Path, plan: BuildPlan, seed: int) -> Path:
    """Write the four output files of a finished run into ``directory`` for the stub to publish."""
    directory.mkdir(parents=True, exist_ok=True)
    records = packet_records()
    write_packet_trace_parquet(records, directory / "packet_trace.parquet")
    write_event_trace_parquet(trace_events(), directory / "event_trace.parquet")
    write_prb_trace(prb_entries(), directory / "prb_trace.parquet")
    summary = directory / "summary.json"
    summary.write_text(
        json.dumps(summary_document(plan, seed, records), sort_keys=True), encoding="utf-8"
    )
    return directory
