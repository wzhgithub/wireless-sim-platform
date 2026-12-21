"""GC-2 — dual-graph co-channel interference and ``Interference Coupling`` pruning sensitivity."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import pytest

from wsim.contracts import FailureReasonCode, PacketEventRecord, RunnerState, ScenarioSpec
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.store import SqliteArtifactStore

from .support import (
    BACKHAUL_BAND,
    assert_close,
    assert_every_failure_is_classified,
    co_channel_scenario,
    compile_plan,
    coupling_pairs,
    db_to_linear,
    interface_target,
    linear_to_db,
    log_distance_path_loss_db,
    noise_dbm,
    read_trace,
    run,
    store_plan,
    value_of,
)

VICTIM_DISTANCE_M = 60.0
TALKER_DISTANCE_FROM_B_M = 100.0
WEAK_TALKER_DISTANCE_FROM_B_M = 1072.0
VICTIM_RX_POWER_DBM = 20.0 - log_distance_path_loss_db(VICTIM_DISTANCE_M, 2.4e9, exponent=3.0)
VICTIM_NOISE_DBM = noise_dbm(20e6)
TALKER_INTERFERENCE_DBM = 20.0 - log_distance_path_loss_db(
    TALKER_DISTANCE_FROM_B_M, 2.4e9, exponent=3.0
)
PHY_LOSSES = {
    FailureReasonCode.LOW_SINR,
    FailureReasonCode.CRC_FAILED,
    FailureReasonCode.HEADER_SYNC_FAILED,
    FailureReasonCode.JAMMING_DOMINANT,
}


def victim_records(records: tuple[PacketEventRecord, ...]) -> list[PacketEventRecord]:
    return [record for record in records if record.lineage.flow_id == "victim"]


def sinr_with_interference(interference_dbm: list[float]) -> float:
    """Wanted power over thermal noise plus the listed interference powers."""
    noise_and_interference = db_to_linear(VICTIM_NOISE_DBM) + sum(
        db_to_linear(power) for power in interference_dbm
    )
    return linear_to_db(db_to_linear(VICTIM_RX_POWER_DBM) / noise_and_interference)


def execute(
    build: Callable[[], ScenarioSpec], store: SqliteArtifactStore
) -> tuple[Any, list[PacketEventRecord]]:
    plan = store_plan(compile_plan(build()), store)
    manifest = run(plan, store)
    assert manifest.runner_state is RunnerState.SUCCEEDED
    return manifest, victim_records(read_trace(manifest, store))


def coupling_after_prepare(spec: ScenarioSpec, seed: int = 42) -> set[tuple[str, str]]:
    """``(transmitter, receiver)`` pairs of the coupling graph the engine builds for ``spec``."""
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(compile_plan(spec), {}, seed)
    try:
        return coupling_pairs(adapter)
    finally:
        adapter.close()


def test_baseline_victim_link_has_no_interference(store: SqliteArtifactStore) -> None:
    _, records = execute(co_channel_scenario, store)

    assert len(records) == 10
    assert {record.effective_sinr_db for record in records} == {
        VICTIM_RX_POWER_DBM - VICTIM_NOISE_DBM
    }
    assert {record.interference_dbm for record in records} == {None}
    assert all(record.delivered_hop for record in records)


def test_non_neighbour_co_channel_transmitter_degrades_sinr_through_the_coupling_graph(
    store: SqliteArtifactStore,
) -> None:
    """``x`` shares no Logical Link with ``b``; it still enters ``b``'s SINR adjudication."""
    spec = co_channel_scenario(with_interferer=True)

    pairs = coupling_after_prepare(spec)

    assert (interface_target("x"), interface_target("b")) in pairs
    assert "x>b-rf0" not in spec.logical_links  # the coupling is purely physical
    assert not any(
        {link.src_node_id, link.dst_node_id} == {"x", "b"} for link in spec.logical_links.values()
    )

    manifest, records = execute(lambda: spec, store)

    assert records and not any(record.delivered_hop for record in records[:4])
    for record in records:
        assert_close(record.rx_power_dbm, VICTIM_RX_POWER_DBM)
        assert_close(record.interference_dbm, TALKER_INTERFERENCE_DBM)
        assert_close(record.effective_sinr_db, sinr_with_interference([TALKER_INTERFERENCE_DBM]))
        assert record.failure_reason in PHY_LOSSES
    # SINR drops from the noise-limited value to the interference-limited one.
    assert records[0].effective_sinr_db is not None
    assert records[0].effective_sinr_db < VICTIM_RX_POWER_DBM - VICTIM_NOISE_DBM - 15.0
    # Each victim reception consulted exactly one coupling edge: the talker's.
    assert manifest.metrics_summary.interference_edges_evaluated == 2 * len(records)
    assert_every_failure_is_classified(read_trace(manifest, store), manifest.metrics_summary)


def test_standalone_jammer_is_adjudicated_as_jamming_dominant(store: SqliteArtifactStore) -> None:
    spec = co_channel_scenario(with_jammer=True)

    assert (interface_target("j"), interface_target("b")) in coupling_after_prepare(spec)

    manifest, records = execute(lambda: spec, store)

    assert {record.failure_reason for record in records} == {FailureReasonCode.JAMMING_DOMINANT}
    # 30 dBm spread over 60 MHz: a 20 MHz receiver catches 20/60 of it, less the path loss over
    # the 80 m horizontal and 8.5 m vertical distance between the jammer and b.
    jam_distance_m = math.hypot(80.0, 10.0 - 1.5)
    jam_power_dbm = (
        30.0
        + 10.0 * math.log10(20e6 / 60e6)
        - log_distance_path_loss_db(jam_distance_m, 2.4e9, exponent=3.0)
    )
    for record in records:
        assert_close(record.effective_sinr_db, sinr_with_interference([jam_power_dbm]))
        assert_close(record.interference_dbm, jam_power_dbm)
    # 20 TDMA frames: five flow packets use up their four attempts each, in order.
    assert len(records) == 20
    assert manifest.metrics_summary.failure_reason_counts == {"JAMMING_DOMINANT": len(records)}


def test_lowering_the_pruning_threshold_from_minus_10_to_minus_25_db_keeps_sinr_within_tolerance(
    store: SqliteArtifactStore,
) -> None:
    def at(threshold_db: float) -> ScenarioSpec:
        return co_channel_scenario(
            with_interferer=True,
            with_weak_interferer=True,
            pruning={"min_i_over_n_db": threshold_db},
        )

    weak_interference_dbm = 20.0 - log_distance_path_loss_db(
        WEAK_TALKER_DISTANCE_FROM_B_M, 2.4e9, exponent=3.0
    )
    # The weak talker sits between the two thresholds: only the lower one keeps its edge.
    assert VICTIM_NOISE_DBM - 25.0 < weak_interference_dbm < VICTIM_NOISE_DBM - 10.0
    assert (interface_target("w"), interface_target("b")) not in coupling_after_prepare(at(-10.0))
    assert (interface_target("w"), interface_target("b")) in coupling_after_prepare(at(-25.0))

    at_minus_10, records_10 = execute(lambda: at(-10.0), store)
    at_minus_25, records_25 = execute(lambda: at(-25.0), store)

    assert len(records_10) == len(records_25) > 0
    for record in records_10:
        assert_close(record.effective_sinr_db, sinr_with_interference([TALKER_INTERFERENCE_DBM]))
        assert_close(record.interference_dbm, TALKER_INTERFERENCE_DBM)
    for record in records_25:
        assert_close(
            record.effective_sinr_db,
            sinr_with_interference([TALKER_INTERFERENCE_DBM, weak_interference_dbm]),
        )
    # Lowering the threshold moves SINR by well under 0.01 dB and PER by under 1e-3 ...
    sinr_drift = max(
        abs(value_of(a, "effective_sinr_db") - value_of(b, "effective_sinr_db"))
        for a, b in zip(records_10, records_25, strict=True)
    )
    per_drift = max(
        abs(value_of(a, "per") - value_of(b, "per"))
        for a, b in zip(records_10, records_25, strict=True)
    )
    assert 0.0 < sinr_drift < 0.01
    assert per_drift < 1e-3
    # ... and leaves every packet's outcome unchanged.
    assert [record.failure_reason for record in records_10] == [
        record.failure_reason for record in records_25
    ]
    # The pruned set really differs: once the weak talker passes the threshold its coupling is
    # consulted for every reception it reaches.
    evaluated_10 = at_minus_10.metrics_summary.interference_edges_evaluated
    evaluated_25 = at_minus_25.metrics_summary.interference_edges_evaluated
    assert evaluated_10 == 2 * len(records_10)
    assert evaluated_25 > evaluated_10


@pytest.mark.parametrize(
    ("pruning", "keeps_talker"),
    [
        ({"min_rx_interference_dbm": TALKER_INTERFERENCE_DBM - 1.0}, True),
        ({"min_rx_interference_dbm": TALKER_INTERFERENCE_DBM + 1.0}, False),
        ({"max_distance_m": TALKER_DISTANCE_FROM_B_M + 1.0}, True),
        ({"max_distance_m": TALKER_DISTANCE_FROM_B_M - 1.0}, False),
    ],
)
def test_rx_floor_and_range_pruning_decide_whether_the_talker_couples(
    store: SqliteArtifactStore, pruning: dict[str, float], keeps_talker: bool
) -> None:
    spec = co_channel_scenario(with_interferer=True, pruning=pruning)

    assert (
        (interface_target("x"), interface_target("b")) in coupling_after_prepare(spec)
    ) is keeps_talker

    _, records = execute(lambda: spec, store)

    if keeps_talker:
        assert all(record.failure_reason in PHY_LOSSES for record in records[:4])
        assert_close(records[0].interference_dbm, TALKER_INTERFERENCE_DBM)
    else:
        assert all(record.delivered_hop for record in records)
        assert {record.interference_dbm for record in records} == {None}
        assert {record.effective_sinr_db for record in records} == {
            VICTIM_RX_POWER_DBM - VICTIM_NOISE_DBM
        }


@pytest.mark.parametrize("require_band_overlap", [True, False])
def test_out_of_band_transmitter_causes_zero_interference(
    store: SqliteArtifactStore, require_band_overlap: bool
) -> None:
    def out_of_band() -> ScenarioSpec:
        return co_channel_scenario(
            with_interferer=True,
            interferer_band=BACKHAUL_BAND,
            pruning={"require_band_overlap": require_band_overlap},
        )

    # Bands that share no bandwidth can never couple, whatever the pruning flag says.
    assert (interface_target("x"), interface_target("b")) not in coupling_after_prepare(
        out_of_band()
    )

    manifest, records = execute(out_of_band, store)

    assert all(record.delivered_hop for record in records)
    assert {record.interference_dbm for record in records} == {None}
    assert {record.effective_sinr_db for record in records} == {
        VICTIM_RX_POWER_DBM - VICTIM_NOISE_DBM
    }
    assert manifest.metrics_summary.interference_edges_evaluated == 0


def test_no_victim_packet_is_dropped_outside_the_adjudication_chain(
    store: SqliteArtifactStore,
) -> None:
    manifest, records = execute(
        lambda: co_channel_scenario(with_interferer=True, with_jammer=True), store
    )

    # A packet that keeps failing is retransmitted up to the MAC's 4 attempts and then
    # abandoned; nothing vanishes without a record. Packets still queued at the end were never
    # put on the air.
    attempts: dict[str, list[PacketEventRecord]] = {}
    for record in records:
        attempts.setdefault(record.lineage.flow_packet_id, []).append(record)
    assert attempts
    for group in attempts.values():
        ordered = sorted(group, key=lambda record: record.lineage.attempt_id)
        assert [record.lineage.attempt_id for record in ordered] == list(range(1, len(ordered) + 1))
        assert len(ordered) <= 4  # the MAC gives up after 4 attempts
        assert all(not record.delivered_hop for record in ordered)
    assert (
        manifest.metrics_summary.total_e2e_packets_delivered
        < manifest.metrics_summary.total_e2e_packets_sent
    )

    # Every attempt went through the chain: each carries its SINR and a PHY failure code.
    assert all(record.effective_sinr_db is not None for record in records)
    assert all(record.failure_reason in PHY_LOSSES for record in records)
    assert_every_failure_is_classified(read_trace(manifest, store), manifest.metrics_summary)
