"""GC-1 — ≥ 64 heterogeneous nodes, ~2N Logical Links, multi-interface relay lineage."""

from __future__ import annotations

import time
from collections import defaultdict
from pathlib import Path

from wsim.contracts import (
    MaterializedIrArtifact,
    MaterializedIrKind,
    NodeRole,
    PacketEventRecord,
    RunManifest,
    RunnerState,
    ScenarioSpec,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.runtime import PacketLineageTracker, SimulationRunner
from wsim.store import SqliteArtifactStore

from .support import (
    ALL_FAILURES,
    compile_plan,
    heterogeneous_64_scenario,
    per_table_table,
    read_trace,
    store_ir,
    store_plan,
)

#: A PER table that loses every second packet: every reception at a gateway needs ARQ.
LOSSY_PER = {2: [(-30.0, 0.5), (60.0, 0.5)]}


def run_gc1(
    store: SqliteArtifactStore, work_dir: Path, *, lossy: bool = False
) -> tuple[ScenarioSpec, RunManifest, tuple[PacketEventRecord, ...], float]:
    """Run GC-1 on the built-in PHY; with ``lossy`` the gateways read a PER table that
    loses every other packet, which forces ARQ retransmissions on the backhaul hop."""
    artifacts: tuple[MaterializedIrArtifact, ...] = ()
    reference: str | None = None
    if lossy:
        per_table = store_ir(
            store, MaterializedIrKind.PER_LOOKUP_TABLE, per_table_table(LOSSY_PER), work_dir
        )
        artifacts, reference = (per_table,), per_table.ir_id
    spec = heterogeneous_64_scenario(gateway_per_table_ref=reference)
    plan = store_plan(compile_plan(spec, *artifacts), store)
    started = time.perf_counter()
    runner = SimulationRunner()
    manifest = runner(plan, ReferenceDiscreteEventAdapter(), store)
    return spec, manifest, read_trace(manifest, store), time.perf_counter() - started


def test_gc1_scenario_shape_is_heterogeneous_at_scale(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    spec, manifest, _, _ = run_gc1(store, work_dir)

    roles = {spec.node_profiles[spec.nodes[node_id].profile_id].role for node_id in spec.nodes}
    relay = spec.node_profiles["relay"]
    macs = {interface.interface_id: interface.protocol_stack.type for interface in relay.interfaces}

    assert len(spec.nodes) == 64
    assert len(roles) == 4 and NodeRole.RELAY in roles and NodeRole.TERMINAL in roles
    assert macs == {
        "rf0": "mac.tdma.v1",
        "rf1": "mac.csma.v1",
    }  # the dual-interface TDMA/CSMA relay
    assert abs(len(spec.logical_links) - 2 * len(spec.nodes)) <= 0.15 * 2 * len(spec.nodes)
    assert manifest.metrics_summary.total_e2e_packets_sent == 6 * 20


def test_gc1_runs_64_nodes_quickly(store: SqliteArtifactStore, work_dir: Path) -> None:
    _, manifest, records, elapsed = run_gc1(store, work_dir)

    assert manifest.runner_state is RunnerState.SUCCEEDED
    assert len(records) >= 300  # three hops for every flow packet, plus ARQ retransmissions
    assert elapsed < 2.0, f"GC-1 took {elapsed:.2f}s"


def test_gc1_cross_hop_forwarding_preserves_lineage_across_the_relay(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    _, manifest, records, _ = run_gc1(store, work_dir)
    delivered = [record for record in records if record.delivered_e2e]
    assert delivered, "no flow packet reached its bravo destination"

    by_packet: dict[str, list[PacketEventRecord]] = defaultdict(list)
    for record in records:
        by_packet[record.lineage.flow_packet_id].append(record)
    complete = next(
        packet_id
        for packet_id, attempts in sorted(by_packet.items())
        if {record.lineage.hop_id for record in attempts if record.delivered_hop} == {0, 1, 2}
    )
    hops = sorted(
        (record for record in by_packet[complete] if record.delivered_hop),
        key=lambda record: record.lineage.hop_id,
    )

    # flow_packet_id is unchanged from source to destination; every hop has its own transmission.
    assert {record.lineage.flow_packet_id for record in hops} == {complete}
    assert {record.lineage.flow_id for record in hops} == {complete.split("#")[0]}
    assert [record.lineage.transmission_id for record in hops] == [
        f"{complete}.h0",
        f"{complete}.h1",
        f"{complete}.h2",
    ]
    assert all(record.lineage.attempt_id >= 1 for record in hops)
    # Hop 0 ends at the relay's TDMA interface; hop 1 leaves the same node on its CSMA interface.
    first, second, third = hops
    assert (first.src_interface_id, first.dst_interface_id) == ("rf0", "rf0")
    assert second.src_node_id == first.dst_node_id
    assert second.src_interface_id == "rf1"
    assert third.src_node_id == second.dst_node_id
    assert (third.dst_node_id, third.dst_interface_id) == ("b00", "rf0")  # flow f0 ends at b00
    # Every delivered hop of this flow packet is recorded once at most per attempt chain.
    assert sum(record.delivered_e2e for record in by_packet[complete]) == 1


def test_gc1_arq_retransmission_increments_attempt_id_on_the_same_transmission(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    _, manifest, records, _ = run_gc1(store, work_dir, lossy=True)
    attempts: dict[tuple[str, int], list[PacketEventRecord]] = defaultdict(list)
    for record in records:
        attempts[(record.lineage.flow_packet_id, record.lineage.hop_id)].append(record)
    retried = [group for group in attempts.values() if len(group) > 1]
    assert retried, "the lossy gateway PER table must force ARQ retransmissions"

    for group in retried:
        ordered = sorted(group, key=lambda record: record.lineage.attempt_id)
        # attempt_id counts 1, 2, ... on one transmission_id; earlier attempts are losses.
        assert [record.lineage.attempt_id for record in ordered] == list(range(1, len(ordered) + 1))
        assert len({record.lineage.transmission_id for record in ordered}) == 1
        assert all(record.failure_reason is not None for record in ordered[:-1])


def test_gc1_end_to_end_delivery_is_counted_once_per_flow_packet(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    _, manifest, records, _ = run_gc1(store, work_dir)
    metrics = manifest.metrics_summary
    delivered = [record for record in records if record.delivered_e2e]

    assert len(delivered) == metrics.total_e2e_packets_delivered
    assert len({record.lineage.flow_packet_id for record in delivered}) == len(delivered)
    assert metrics.total_e2e_packets_delivered <= metrics.total_e2e_packets_sent
    assert (
        metrics.e2e_delivery_ratio
        == metrics.total_e2e_packets_delivered / metrics.total_e2e_packets_sent
    )
    # Every record is either a hop delivery or one classified failure; none is unaccounted.
    assert all(record.failure_reason is None for record in records if record.delivered_hop)
    assert all(
        record.failure_reason in ALL_FAILURES for record in records if not record.delivered_hop
    )
    assert sum(metrics.failure_reason_counts.values()) == sum(
        not record.delivered_hop for record in records
    )
    # Relay and gateway forwarding never inflates the end-to-end count.
    assert metrics.total_hop_successes >= 3 * metrics.total_e2e_packets_delivered


def test_lineage_tracker_deduplicates_end_to_end_deliveries() -> None:
    tracker = PacketLineageTracker()
    first = tracker.open_packet("f", 0.0)
    second = tracker.open_packet("f", 0.1)

    hop1 = tracker.next_hop(first)
    retried = tracker.retry(hop1)
    hop2 = tracker.next_hop(retried)
    assert (hop1.hop_id, hop1.attempt_id, hop1.transmission_id) == (1, 1, "f#000001.h1")
    assert (retried.hop_id, retried.attempt_id, retried.transmission_id) == (1, 2, "f#000001.h1")
    assert (hop2.hop_id, hop2.attempt_id, hop2.transmission_id) == (2, 1, "f#000001.h2")
    assert tracker.note_hop_delivery(hop1, final_destination=False, at_s=0.2) is False
    # A re-delivery of the same hop is no new success.
    assert tracker.note_hop_delivery(retried, final_destination=False, at_s=0.25) is False
    # Two arrivals of the same flow packet at its destination count as one delivery.
    assert tracker.note_hop_delivery(hop2, final_destination=True, at_s=0.3) is True
    assert (
        tracker.note_hop_delivery(tracker.retry(hop2), final_destination=True, at_s=0.35) is False
    )
    # The other flow packet never arrives: it is sent and not delivered.
    assert tracker.note_hop_delivery(second, final_destination=False, at_s=0.4) is False

    assert tracker.total_e2e_packets_sent == 2
    assert tracker.total_e2e_packets_delivered == 1
    assert tracker.total_hop_successes == 3  # hop 1 and hop 2 of the first, hop 0 of the second
    assert tracker.mean_e2e_delay_ms() == 300.0
    assert second.flow_packet_id == "f#000002"


def test_lineage_tracker_gives_the_outcomes_of_the_flows_named() -> None:
    """``(generated at, delivered at or None)`` of every packet of the flows named, in the order
    they were generated and of no other flow: a caller measuring one node's traffic names the
    flows the node is an end of. A flow id may itself hold the ``#`` that ends a packet id, and is
    still told apart from a flow whose id is the part before it."""
    tracker = PacketLineageTracker()
    hashed = tracker.open_packet("up#link", 0.0)
    down = tracker.open_packet("down", 0.1)
    tracker.open_packet("up", 0.2)
    assert tracker.note_hop_delivery(hashed, final_destination=True, at_s=0.25)
    assert tracker.note_hop_delivery(down, final_destination=True, at_s=0.4)

    assert tracker.outcomes_of_flows(frozenset({"up#link"})) == ((0.0, 0.25),)
    assert tracker.outcomes_of_flows(frozenset({"up"})) == ((0.2, None),)
    assert tracker.outcomes_of_flows(frozenset({"down"})) == ((0.1, 0.4),)
    assert tracker.outcomes_of_flows(frozenset({"up", "down"})) == ((0.1, 0.4), (0.2, None))
    assert tracker.outcomes_of_flows(frozenset({"elsewhere"})) == ()


def test_gc1_delivers_end_to_end_on_the_built_in_phy_without_any_per_table(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    """Three hops — TDMA access, CSMA backhaul, CSMA access — clear the built-in PER curve."""
    _, manifest, records, _ = run_gc1(store, work_dir)
    metrics = manifest.metrics_summary

    assert metrics.total_e2e_packets_delivered == metrics.total_e2e_packets_sent == 120
    assert manifest.materialized_ir_digests == {}
    assert metrics.failure_reason_counts == {}  # no MAC failure, no PHY failure, no retransmission
    assert metrics.total_hop_transmissions == metrics.total_hop_successes == 360
    # Every delivered flow packet crossed exactly three hops.
    delivered = [record for record in records if record.delivered_e2e]
    assert delivered and all(record.lineage.hop_id == 2 for record in delivered)
    assert metrics.total_hop_successes >= 3 * len(delivered)
