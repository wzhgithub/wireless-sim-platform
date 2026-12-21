"""GC-4 — the ``sensing → spectrum_control`` loop of the reference plugins, through Seam S2.

The official ``SpectrumSensingPolicy`` publishes a jammer-band estimate on the ``Control
Blackboard``; the official ``AntiJammingHopPolicy`` reads it at the same ``sim_time_s`` and commits
``radio.center_freq_hz`` for both ends of the jammed link ``Δt`` later. The reference engine then
applies the commits at ``NEXT_TX_BOUNDARY`` and incrementally recomputes the ``Interference
Coupling`` graph — and hopping off the jammed channel restores the victim's SINR.
"""

from __future__ import annotations

from typing import Any

import pytest

from plugins_examples.analyzers import ComparisonAnalyzerPlugin
from plugins_examples.control_policies import (
    ANTI_JAMMING_HOP,
    OCCUPANCY_TOPIC,
    SPECTRUM_SENSING,
    AntiJammingHopPolicy,
    SpectrumSensingPolicy,
    anti_jamming_hop_manifest,
    spectrum_sensing_manifest,
)
from wsim.contracts import ExecutionIsolation, PluginManifest, TriggerPolicy
from wsim.contracts.enums import TriggerKind
from wsim.runtime import TickBatchedControlBridge
from wsim.store import SqliteArtifactStore

from .support import (
    AIRTIME_S,
    clean_sinr_db,
    compile_plan,
    events_of,
    jammed_link,
    read_control_log,
    read_trace,
    registry,
    run,
    store_plan,
    value_of,
    victims_scope,
)

A_RF0, B_RF0 = "iface:a:rf0", "iface:b:rf0"
CENTER_FREQ = "radio.center_freq_hz"
#: ``Δt`` of the hop policy: its commits fall due while the packet of the 0.15 s slot is on the air.
DELAY_S = 0.0505
HOPPED_HZ = 2.43e9
EVERY_100_MS = TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0)


def manifests_for(
    *, delay_s: float = DELAY_S, isolation: ExecutionIsolation = ExecutionIsolation.IN_PROCESS
) -> tuple[PluginManifest, PluginManifest]:
    """The two stage manifests, with a request budget a loaded host cannot miss."""
    return (
        spectrum_sensing_manifest().model_copy(update={"timeout_ms": 5000}),
        anti_jamming_hop_manifest(decision_delay_s=delay_s, isolation=isolation).model_copy(
            update={"timeout_ms": 5000}
        ),
    )


def jammed_under_control(
    delay_s: float = DELAY_S, isolation: ExecutionIsolation = ExecutionIsolation.IN_PROCESS
) -> Any:
    sensing, hop = manifests_for(delay_s=delay_s, isolation=isolation)
    builder = jammed_link(duration_s=0.6)
    builder.with_control("sensing", sensing, scope=victims_scope(), trigger=EVERY_100_MS)
    builder.with_control("hop", hop, scope=victims_scope(), trigger=EVERY_100_MS)
    return builder.build(), sensing, hop


def mitigated_run(
    store: SqliteArtifactStore,
    *,
    delay_s: float = DELAY_S,
    isolation: ExecutionIsolation = ExecutionIsolation.IN_PROCESS,
) -> tuple[Any, Any]:
    spec, sensing, hop = jammed_under_control(delay_s, isolation)
    plan = store_plan(compile_plan(spec, registry(sensing, hop)), store)
    plugins: dict[tuple[str, str], Any] = {(SPECTRUM_SENSING, "1.0.0"): SpectrumSensingPolicy()}
    if isolation is ExecutionIsolation.IN_PROCESS:
        plugins[(ANTI_JAMMING_HOP, "1.0.0")] = AntiJammingHopPolicy()
    bridge = TickBatchedControlBridge(plan, registry(sensing, hop), plugins=plugins)
    return run(plan, store, hook=bridge), bridge


def estimates(entry: Any, target_id: str) -> Any:
    return entry.blackboard_writes.get(target_id, {}).get(OCCUPANCY_TOPIC)


def test_sensing_publishes_a_jammer_band_estimate_and_hopping_reads_it_at_the_same_instant(
    store: SqliteArtifactStore,
) -> None:
    mitigated, bridge = mitigated_run(store)

    log = read_control_log(mitigated, store)
    sensing_entries = [entry for entry in log if entry.instance_id == "sensing"]
    hop_entries = [entry for entry in log if entry.instance_id == "hop"]
    # Nothing has been received at t = 0; the first reception shows the jammer at t = 0.1.
    assert estimates(sensing_entries[0], B_RF0)["jammed"] is False
    assert estimates(sensing_entries[0], B_RF0)["interference_dbm"] is None
    jammed = estimates(sensing_entries[1], B_RF0)
    assert jammed["jammed"] is True
    assert jammed["jammed_band_hz"] == pytest.approx([2.39e9, 2.41e9])
    assert jammed["i_over_n_db"] > 0.0

    # The downstream stage acts at the same virtual timestamp it was told about the jammer.
    assert [(entry.sim_time_s, len(entry.actions)) for entry in hop_entries] == [
        (0.0, 0),
        (0.1, 2),
        (0.2, 0),
        (0.3, 0),
        (0.4, 0),
        (0.5, 0),
    ]
    decision = hop_entries[1]
    assert sorted((a.target_id, a.knob_writes) for a in decision.actions) == [
        (A_RF0, {CENTER_FREQ: HOPPED_HZ}),
        (B_RF0, {CENTER_FREQ: HOPPED_HZ}),
    ]
    # The estimate published right after the hop is stale — it was measured on the old channel —
    # and the one after that is clean: the policy hopped exactly once, with no ping-pong.
    assert estimates(sensing_entries[2], B_RF0)["stale"] is True
    assert estimates(sensing_entries[3], B_RF0)["jammed"] is False
    assert estimates(sensing_entries[3], B_RF0)["interference_dbm"] is None
    # The blackboard itself holds the final state of the loop.
    assert bridge.blackboard.get(B_RF0, OCCUPANCY_TOPIC)["jammed"] is False
    assert bridge.blackboard.owner_of(B_RF0, OCCUPANCY_TOPIC) == "sensing"


def test_the_hop_commits_after_its_delay_at_the_tx_boundary_and_recomputes_the_interference_graph(
    store: SqliteArtifactStore,
) -> None:
    mitigated, _ = mitigated_run(store)

    scheduled = events_of(mitigated, store, "knob_commit_scheduled")
    assert [(event.sim_time_s, event.target_id) for event in scheduled] == [
        (0.1, A_RF0),
        (0.1, B_RF0),
    ]
    assert [event.payload["apply_at_s"] for event in scheduled] == pytest.approx([0.1505, 0.1505])
    assert {event.payload["apply_boundary"] for event in scheduled} == {"next_tx_boundary"}
    assert {tuple(event.payload["dirty_graphs"]) for event in scheduled} == {
        ("interference_graph",)
    }
    assert {event.payload["source_instance_id"] for event in scheduled} == {"hop"}
    # Δt put the commits due at 0.1505 s, while the packet of the 0.15 s slot is on the air: they
    # waited for the boundary — the instant both interfaces were idle again — and not before.
    applied = events_of(mitigated, store, "knob_commit_applied")
    assert {event.target_id for event in applied} == {A_RF0, B_RF0}
    assert all(event.sim_time_s == pytest.approx(0.15 + AIRTIME_S) for event in applied)
    assert all(event.payload["waited_for_boundary"] is True for event in applied)

    # Incremental recomputation around the two hopped interfaces only — never a full rebuild.
    recomputed = events_of(mitigated, store, "interference_graph_recomputed")
    assert [event.payload["scope"] for event in recomputed] == ["all", "interfaces", "interfaces"]
    incremental = recomputed[1:]
    assert [event.payload["interfaces"] for event in incremental] == [[A_RF0], [B_RF0]]
    removed = {tuple(pair) for event in incremental for pair in event.payload["removed"]}
    assert {("iface:j:rf0", B_RF0), ("iface:j:rf0", A_RF0)} <= removed
    assert incremental[-1].payload["edge_count"] == 1  # only a ↔ b still couple


def test_hopping_off_the_jammed_channel_restores_sinr_and_delivery_against_the_baseline(
    store: SqliteArtifactStore,
) -> None:
    mitigated, _ = mitigated_run(store)
    baseline = run(store_plan(compile_plan(jammed_link(duration_s=0.6).build(), {}), store), store)

    records = read_trace(mitigated, store)
    hopped_at = 0.15 + AIRTIME_S
    before = [record for record in records if record.sim_time_s < hopped_at]
    after = [record for record in records if record.sim_time_s > hopped_at]
    assert before and all(record.failure_reason is not None for record in before)
    assert after and all(record.delivered_hop for record in after)
    for record in after:
        assert record.interference_dbm is None
        assert value_of(record, "effective_sinr_db") == pytest.approx(clean_sinr_db(HOPPED_HZ))
    # The packets lost while the hop was pending were retransmitted after it and got through:
    # every packet of the flow was delivered end to end.
    assert mitigated.metrics_summary.total_e2e_packets_delivered == (
        mitigated.metrics_summary.total_e2e_packets_sent
    )
    # ... against the same link left unmitigated, where nothing gets through.
    unmitigated = read_trace(baseline, store)
    assert unmitigated and not any(record.delivered_e2e for record in unmitigated)
    assert baseline.metrics_summary.e2e_delivery_ratio == 0.0
    assert mitigated.metrics_summary.e2e_delivery_ratio == 1.0
    assert mitigated.metrics_summary.mean_sinr_db > baseline.metrics_summary.mean_sinr_db


@pytest.mark.parametrize(
    "isolation",
    [
        pytest.param(ExecutionIsolation.IN_PROCESS, id="in_process"),
        pytest.param(ExecutionIsolation.SUBPROCESS_IPC, id="subprocess_ipc"),
    ],
)
def test_the_loop_decides_the_same_in_process_and_behind_a_worker_process(
    store: SqliteArtifactStore, isolation: ExecutionIsolation
) -> None:
    reference, _ = mitigated_run(store)
    isolated, _ = mitigated_run(store, isolation=isolation)

    assert isolated.metrics_summary == reference.metrics_summary
    assert isolated.artifact_checksums == reference.artifact_checksums


def test_a_zero_delay_hop_takes_effect_at_the_very_next_tx_boundary(
    store: SqliteArtifactStore,
) -> None:
    immediate, _ = mitigated_run(store, delay_s=0.0)

    scheduled = events_of(immediate, store, "knob_commit_scheduled")
    assert {event.payload["apply_at_s"] for event in scheduled} == {0.1}
    assert all(
        event.sim_time_s >= 0.1 - 1e-9
        for event in events_of(immediate, store, "knob_commit_applied")
    )


def test_the_analyzer_reports_the_loop_as_an_improvement_over_the_baseline(
    store: SqliteArtifactStore,
) -> None:
    mitigated, _ = mitigated_run(store)
    baseline = run(store_plan(compile_plan(jammed_link(duration_s=0.6).build(), {}), store), store)

    report = ComparisonAnalyzerPlugin(baseline=baseline).analyze(mitigated, store.root)

    assert report["schema"] == "wsim.analysis.comparison/1"
    assert report["metrics"]["delivery_ratio"] == 1.0
    assert report["baseline"]["metrics"]["delivery_ratio"] == 0.0
    assert report["comparison"]["verdict"] == "improved"
    assert report["comparison"]["delivery_ratio_delta"] == 1.0
    # Four transmissions were lost before the hop took effect; the unmitigated link lost twelve.
    assert report["metrics"]["failure_reasons"] == {"JAMMING_DOMINANT": 4}
    assert report["baseline"]["metrics"]["failure_reasons"] == {"JAMMING_DOMINANT": 12}
    assert report["comparison"]["failure_reasons_delta"] == {"JAMMING_DOMINANT": -8}
    assert report["control"] == {"decisions": 6, "fallbacks": 0}
    assert "JAMMING_DOMINANT" in report["baseline"]["metrics"]["failure_reasons"]
