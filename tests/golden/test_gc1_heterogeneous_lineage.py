"""GC-1 — at least 64 heterogeneous nodes with about ``2N`` Logical Links, and multi-interface
relay ``PacketLineage`` that counts every end-to-end delivery exactly once.

The scenario is the official ``ScenarioGeneratorPlugin``'s 64-node two-tier network. It is submitted
from the authoring host to the Remote Job Gateway, executed there, and read back from the packet
trace the runner archived.
"""

from __future__ import annotations

from collections import defaultdict

from wsim.contracts import ExperimentSpec, FailureReasonCode, JobStatus, NodeRole, PacketEventRecord
from wsim.gateway import GatewayClient
from wsim.scheduler import RunExecutor, run_experiment
from wsim.store import SqliteArtifactStore

from .support import ANALYZER, AUTHORING_HOST, mesh, packet_records

ALL_FAILURES = frozenset({code.value for code in FailureReasonCode})


def delivered_hops_by_packet(
    records: tuple[PacketEventRecord, ...],
) -> dict[str, list[PacketEventRecord]]:
    """Delivered hops of every flow packet that reached its destination, keyed by packet id."""
    delivered = [record for record in records if record.delivered_hop]
    grouped: dict[str, list[PacketEventRecord]] = defaultdict(list)
    for record in delivered:
        grouped[record.lineage.flow_packet_id].append(record)
    return grouped


def test_gc1_sixty_four_heterogeneous_nodes_forward_through_a_relay_and_count_each_packet_once(
    gateway: GatewayClient, store: SqliteArtifactStore
) -> None:
    scenario = mesh(duration_s=1.0)

    # The shape of the golden scenario: 64 nodes of four roles, about two links per node, and a
    # relay that bridges a TDMA access interface onto a CSMA backhaul interface.
    assert len(scenario.nodes) == 64
    assert {scenario.node_profiles[node.profile_id].role for node in scenario.nodes.values()} == {
        NodeRole.TERMINAL,
        NodeRole.RELAY,
        NodeRole.GATEWAY,
        NodeRole.PASSIVE_MONITOR,
    }
    assert abs(len(scenario.logical_links) - 2 * len(scenario.nodes)) <= 8
    relay = scenario.node_profiles["mesh-relay"]
    assert [mount.interface_id for mount in relay.interfaces] == ["rf0", "rf1"]
    assert [mount.protocol_stack.type for mount in relay.interfaces] == [
        "mac.tdma.v1",
        "mac.csma.v1",
    ]

    job = gateway.wait_for_job(
        gateway.submit_scenario(scenario, idempotency_key="dgx-spark/gc-1").job_id
    )

    assert job.status is JobStatus.SUCCEEDED and job.submitted_host == AUTHORING_HOST
    assert job.target_ref_id
    manifest = gateway.get_run(job.target_ref_id)
    metrics = manifest.metrics_summary
    assert (metrics.total_e2e_packets_sent, metrics.total_e2e_packets_delivered) == (40, 40)
    assert metrics.e2e_delivery_ratio == 1.0 and metrics.failure_reason_counts == {}
    assert metrics.total_hop_transmissions == metrics.total_hop_successes == 120

    records = packet_records(store, manifest)
    # Every flow packet crossed three hops: terminal -> relay (access), relay -> gateway
    # (backhaul, on the relay's other interface), gateway -> terminal.
    hops = delivered_hops_by_packet(records)
    assert len(hops) == 40
    for packet_id, packet_hops in hops.items():
        ordered = sorted(packet_hops, key=lambda record: record.lineage.hop_id)
        assert [record.lineage.hop_id for record in ordered] == [0, 1, 2]
        # flow_packet_id is unchanged from source to destination; every hop is its own transmission.
        assert {record.lineage.flow_packet_id for record in ordered} == {packet_id}
        assert {record.lineage.flow_id for record in ordered} == {packet_id.split("#")[0]}
        assert [record.lineage.transmission_id for record in ordered] == [
            f"{packet_id}.h0",
            f"{packet_id}.h1",
            f"{packet_id}.h2",
        ]
        assert all(record.lineage.attempt_id >= 1 for record in ordered)
        access, backhaul, last = ordered
        assert access.src_interface_id == "rf0" and access.dst_interface_id == "rf0"
        # Hop 1 leaves the node hop 0 arrived at, on its second Radio Interface.
        assert backhaul.src_node_id == access.dst_node_id and backhaul.src_interface_id == "rf1"
        assert last.src_node_id == backhaul.dst_node_id
    # Relay and gateway forwarding never inflate the end-to-end count: a delivery is recorded once.
    assert sum(record.delivered_e2e for record in records) == 40
    assert len({record.lineage.flow_packet_id for record in records if record.delivered_e2e}) == 40
    # No packet is dropped outside the adjudication chain: each record is a delivery or classified.
    for record in records:
        if not record.delivered_hop:
            assert record.failure_reason is not None
            assert record.failure_reason.value in ALL_FAILURES

    reported = gateway.get_run_metrics(job.target_ref_id)
    assert reported.metrics == metrics
    assert reported.analysis_reports[ANALYZER]["metrics"]["packets_delivered"] == 40


def test_gc1_a_seed_sweep_of_the_mesh_archives_one_run_per_seed_with_the_same_lineage(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    report = run_experiment(
        ExperimentSpec(
            experiment_id="gc-1-seeds",
            scenario=mesh(duration_s=0.5),
            seed_list=(1, 2, 3),
            max_cpu_workers=3,
        ),
        store,
        executor=executor,
    )

    assert report.succeeded == 3 and len(store.list_runs("gc-1-seeds")) == 3
    for variant in report.variants:
        assert variant.run_id is not None
        manifest = store.get_run_manifest(variant.run_id)
        assert manifest.base_seed == variant.seed and manifest.experiment_id == "gc-1-seeds"
        assert manifest.metrics_summary.total_e2e_packets_delivered == 20
        hops = delivered_hops_by_packet(packet_records(store, manifest))
        assert len(hops) == 20
        assert all(
            sorted(record.lineage.hop_id for record in packet) == [0, 1, 2]
            for packet in hops.values()
        )
    assert len({variant.run_id for variant in report.variants}) == 3
