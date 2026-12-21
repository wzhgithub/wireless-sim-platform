"""GC-2 — two graphs: co-channel sources reach a receiver through the ``Interference Coupling``
graph although no ``Logical Link`` joins them, and the ``I/N`` pruning threshold decides which.

The victim link ``a -> b`` stands beside transmitters and a jammer it has no logical relationship
with. The sensitivity of its SINR to each source, and to the pruning threshold, is checked on the
packet traces the runs archived — one run at a time, and as a sweep of the threshold through the
``ExperimentScheduler``.
"""

from __future__ import annotations

import pytest

from wsim.contracts import (
    ExperimentSpec,
    FailureReasonCode,
    JobStatus,
    PacketEventRecord,
    RunManifest,
)
from wsim.gateway import GatewayClient
from wsim.scheduler import RunExecutor, run_experiment
from wsim.store import SqliteArtifactStore

from .support import (
    ANALYZER,
    co_channel_link,
    coupling_pairs,
    interface_target,
    noise_dbm,
    packet_records,
    path_loss_db,
    sinr_with_interference,
    value_of,
)

VICTIM_DISTANCE_M = 60.0
TALKER_DISTANCE_FROM_B_M = 100.0
WEAK_TALKER_DISTANCE_FROM_B_M = 1072.0
VICTIM_RX_DBM = 20.0 - path_loss_db(VICTIM_DISTANCE_M)
TALKER_INTERFERENCE_DBM = 20.0 - path_loss_db(TALKER_DISTANCE_FROM_B_M)
WEAK_INTERFERENCE_DBM = 20.0 - path_loss_db(WEAK_TALKER_DISTANCE_FROM_B_M)
CLEAN_SINR_DB = VICTIM_RX_DBM - noise_dbm()
#: Every way the Unified Per-Packet Adjudication Chain can turn a packet away in these scenarios.
PHY_FAILURES = {
    FailureReasonCode.LOW_SINR,
    FailureReasonCode.CRC_FAILED,
    FailureReasonCode.HEADER_SYNC_FAILED,
    FailureReasonCode.JAMMING_DOMINANT,
}
PRUNING = "interference_pruning.min_i_over_n_db"


def victim_of(store: SqliteArtifactStore, manifest: RunManifest) -> list[PacketEventRecord]:
    """Every hop transmission of the victim flow, in virtual-time order."""
    return [
        record for record in packet_records(store, manifest) if record.lineage.flow_id == "victim"
    ]


def test_gc2_alone_the_victim_link_is_limited_by_noise_only(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    manifest = executor.run_scenario(co_channel_link(with_talker=False), store)
    records = victim_of(store, manifest)

    assert len(records) == 10 and all(record.delivered_hop for record in records)
    assert {record.interference_dbm for record in records} == {None}
    for record in records:
        assert value_of(record, "effective_sinr_db") == pytest.approx(CLEAN_SINR_DB)


def test_gc2_a_co_channel_talker_that_shares_no_logical_link_still_degrades_the_victims_sinr(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    scenario = co_channel_link()

    # The coupling is physical, not topological: ``x`` and ``b`` are joined by no Logical Link…
    assert not any(
        {link.src_node_id, link.dst_node_id} == {"x", "b"}
        for link in scenario.logical_links.values()
    )
    # …yet ``x``'s transmission couples into ``b``.
    assert (interface_target("x"), interface_target("b")) in coupling_pairs(store, scenario)

    manifest = executor.run_scenario(scenario, store)
    records = victim_of(store, manifest)

    assert records and not any(record.delivered_hop for record in records[:4])
    for record in records:
        # The wanted signal is untouched; the talker's power enters the SINR denominator.
        assert value_of(record, "rx_power_dbm") == pytest.approx(VICTIM_RX_DBM)
        assert value_of(record, "interference_dbm") == pytest.approx(TALKER_INTERFERENCE_DBM)
        assert value_of(record, "effective_sinr_db") == pytest.approx(
            sinr_with_interference(VICTIM_RX_DBM, TALKER_INTERFERENCE_DBM)
        )
        assert record.failure_reason in PHY_FAILURES
    interfered = value_of(records[0], "effective_sinr_db")
    assert interfered < CLEAN_SINR_DB - 15.0
    # Each victim reception consulted exactly one coupling edge: the talker's.
    assert manifest.metrics_summary.interference_edges_evaluated == 2 * len(records)


def test_gc2_lowering_the_in_pruning_threshold_keeps_a_weak_talker_in_the_coupling_graph(
    store: SqliteArtifactStore, executor: RunExecutor
) -> None:
    scenario = co_channel_link(with_weak_talker=True)
    # The weak talker sits between the two thresholds: only the lower one keeps its edge.
    assert noise_dbm() - 25.0 < WEAK_INTERFERENCE_DBM < noise_dbm() - 10.0
    at_threshold = {
        threshold: scenario.model_copy(
            update={
                "interference_pruning": scenario.interference_pruning.model_copy(
                    update={"min_i_over_n_db": threshold}
                )
            }
        )
        for threshold in (-10.0, -25.0)
    }
    weak_edge = (interface_target("w"), interface_target("b"))
    assert weak_edge not in coupling_pairs(store, at_threshold[-10.0])
    assert weak_edge in coupling_pairs(store, at_threshold[-25.0])

    report = run_experiment(
        ExperimentSpec(
            experiment_id="gc-2-pruning",
            scenario=scenario,
            sweep_params={PRUNING: [-10.0, -25.0]},
            max_cpu_workers=2,
        ),
        store,
        executor=executor,
    )

    assert report.succeeded == 2
    # Sweep points keep the order their values were listed in.
    assert [variant.sweep_values[PRUNING] for variant in report.variants] == [-10.0, -25.0]
    traces = {}
    for variant in report.variants:
        assert variant.run_id is not None
        manifest = store.get_run_manifest(variant.run_id)
        # What the run recorded is the swept scenario, threshold included.
        assert manifest.pruning_threshold_snapshot.min_i_over_n_db == variant.sweep_values[PRUNING]
        traces[variant.sweep_values[PRUNING]] = victim_of(store, manifest)
    assert len(traces[-10.0]) == len(traces[-25.0]) > 0
    for record in traces[-10.0]:
        assert value_of(record, "interference_dbm") == pytest.approx(TALKER_INTERFERENCE_DBM)
        assert value_of(record, "effective_sinr_db") == pytest.approx(
            sinr_with_interference(VICTIM_RX_DBM, TALKER_INTERFERENCE_DBM)
        )
    for record in traces[-25.0]:
        assert value_of(record, "effective_sinr_db") == pytest.approx(
            sinr_with_interference(VICTIM_RX_DBM, TALKER_INTERFERENCE_DBM, WEAK_INTERFERENCE_DBM)
        )
    # Lowering the threshold moves SINR by well under 0.01 dB …
    sinr_drift = max(
        abs(value_of(a, "effective_sinr_db") - value_of(b, "effective_sinr_db"))
        for a, b in zip(traces[-10.0], traces[-25.0], strict=True)
    )
    assert 0.0 < sinr_drift < 0.01
    # … and leaves every packet's outcome unchanged …
    assert [r.failure_reason for r in traces[-10.0]] == [r.failure_reason for r in traces[-25.0]]
    # … while the pruned set really differs: once the weak talker passes the threshold, its
    # coupling is consulted for every reception it reaches.
    evaluated = {
        variant.sweep_values[PRUNING]: store.get_run_manifest(
            variant.run_id
        ).metrics_summary.interference_edges_evaluated
        for variant in report.variants
        if variant.run_id is not None
    }
    assert evaluated[-10.0] == 2 * len(traces[-10.0])
    assert evaluated[-25.0] > evaluated[-10.0]


def test_gc2_a_standalone_jammer_is_adjudicated_as_jamming_dominant_and_reported(
    gateway: GatewayClient, store: SqliteArtifactStore
) -> None:
    scenario = co_channel_link(with_talker=False, with_jammer=True)
    assert (interface_target("j"), interface_target("b")) in coupling_pairs(store, scenario)

    job = gateway.wait_for_job(gateway.submit_scenario(scenario).job_id)

    assert job.status is JobStatus.SUCCEEDED and job.target_ref_id
    reported = gateway.get_run_metrics(job.target_ref_id)
    assert reported.metrics.e2e_delivery_ratio == 0.0
    # Five flow packets use up their four attempts each: twenty adjudications, all jamming.
    assert reported.metrics.failure_reason_counts == {"JAMMING_DOMINANT": 20}
    records = victim_of(store, gateway.get_run(job.target_ref_id))
    assert len(records) == 20
    assert {record.failure_reason for record in records} == {FailureReasonCode.JAMMING_DOMINANT}
    assert reported.analysis_reports[ANALYZER]["metrics"]["dominant_failure"] == "JAMMING_DOMINANT"
    assert reported.analysis_reports[ANALYZER]["comparison"] is None
