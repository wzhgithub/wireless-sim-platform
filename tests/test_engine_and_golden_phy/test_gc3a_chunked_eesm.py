"""GC-3a — PHYSICAL_MODEL, a jammer that turns on mid-packet, chunked EESM and deterministic CRC."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from wsim.contracts import FailureReasonCode, MaterializedIrKind, PacketEventRecord
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.runtime import SimulationRunner
from wsim.store import SeededRng, SqliteArtifactStore

from .support import (
    ScenarioBuilder,
    assert_close,
    compile_plan,
    db_to_linear,
    jammer_profile,
    log_distance_path_loss_db,
    noise_dbm,
    per_table_table,
    read_events,
    read_trace,
    run,
    store_ir,
    store_plan,
    terminal_profile,
    value_of,
)

HEADER_S = 24 * 8 / 1e6
AIRTIME_S = HEADER_S + 512 * 8 / 4e6  # 512 bytes at MCS 2 (4 Mbit/s)
HALF_AIRTIME_S = AIRTIME_S / 2.0
SLOT = {"frame_duration_s": 0.05, "slots_per_frame": 10}
RX_POWER_DBM = 20.0 - log_distance_path_loss_db(60.0, 2.4e9, exponent=3.0)
NOISE_DBM = noise_dbm(20e6)
JAMMER_DISTANCE_M = math.hypot(80.0, 10.0 - 1.5)
#: 30 dBm over 60 MHz; b's 20 MHz receiver catches a third of it, less the path loss.
JAM_POWER_DBM = (
    30.0
    + 10.0 * math.log10(20e6 / 60e6)
    - log_distance_path_loss_db(JAMMER_DISTANCE_M, 2.4e9, exponent=3.0)
)
CLEAN_SINR_DB = RX_POWER_DBM - NOISE_DBM
JAMMED_SINR_DB = RX_POWER_DBM - 10.0 * math.log10(
    db_to_linear(NOISE_DBM) + db_to_linear(JAM_POWER_DBM)
)


def eesm(sinrs_db: list[float], weights: list[float]) -> float:
    total = sum(w * db_to_linear(-s) for s, w in zip(sinrs_db, weights, strict=True))
    return -10.0 * math.log10(total / sum(weights))


PULSED_SINR_DB = eesm([CLEAN_SINR_DB, JAMMED_SINR_DB], [HALF_AIRTIME_S, HALF_AIRTIME_S])


def jammed_link_scenario(
    *, jammer_start_s: float, duty_cycle: float = 0.9, per_table_ref: str | None = None
) -> ScenarioBuilder:
    """Victim link ``a -> b`` sending one packet per TDMA frame from ``a``'s slot 0."""
    builder = ScenarioBuilder("mid-packet-jammer", duration_s=1.0).with_profiles(
        terminal_profile("victim-a", stack_params={**SLOT, "tx_slots": [0]}),
        terminal_profile(
            "victim-b", stack_params={**SLOT, "tx_slots": [5]}, per_table_ref=per_table_ref
        ),
        jammer_profile(),
    )
    builder.with_node("a", "victim-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "victim-b", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("victim", "a", "b", rate_pps=10.0)
    builder.with_node("j", "jammer", "red", position=(60.0, 80.0, 10.0))
    builder.with_jammer(
        "pulsed",
        "j",
        waveform="jammer.pulsed.v1",
        start_s=jammer_start_s,
        pulse_period_s=0.05,
        duty_cycle=duty_cycle,
    )
    return builder


def first_attempts(records: tuple[PacketEventRecord, ...]) -> list[PacketEventRecord]:
    return [record for record in records if record.lineage.attempt_id == 1]


def test_a_jammer_switching_on_halfway_splits_the_packet_into_two_time_chunks(
    store: SqliteArtifactStore,
) -> None:
    plan = store_plan(
        compile_plan(jammed_link_scenario(jammer_start_s=HALF_AIRTIME_S).build()), store
    )

    manifest = run(plan, store)

    adjudications = [
        event
        for event in read_events(manifest, store)
        if event.event_kind == "packet_adjudicated" and event.target_id == "iface:b:rf0"
    ]
    # Every first attempt starts on a frame boundary; the jammer switches on exactly halfway.
    assert adjudications
    assert {event.payload["chunk_count"] for event in adjudications[:10]} == {2}
    assert {event.payload["interferer_count"] for event in adjudications[:10]} == {1}


def test_chunked_eesm_effective_sinr_matches_the_analytical_value(
    store: SqliteArtifactStore,
) -> None:
    plan = store_plan(
        compile_plan(jammed_link_scenario(jammer_start_s=HALF_AIRTIME_S).build()), store
    )

    manifest = run(plan, store)
    records = first_attempts(read_trace(manifest, store))

    assert records
    for record in records:
        assert_close(value_of(record, "rx_power_dbm"), RX_POWER_DBM)
        # Time-averaged interference: the jammer is on for the second half of the packet only.
        assert_close(value_of(record, "interference_dbm"), JAM_POWER_DBM + 10.0 * math.log10(0.5))
        assert_close(value_of(record, "effective_sinr_db"), PULSED_SINR_DB)
    # EESM is neither the clean nor the fully jammed SINR; it lies strictly between them.
    assert JAMMED_SINR_DB < PULSED_SINR_DB < CLEAN_SINR_DB
    assert {record.failure_reason for record in records} == {FailureReasonCode.JAMMING_DOMINANT}


def test_header_is_adjudicated_on_its_own_chunks(store: SqliteArtifactStore) -> None:
    plan = store_plan(
        compile_plan(jammed_link_scenario(jammer_start_s=HALF_AIRTIME_S).build()), store
    )

    manifest = run(plan, store)

    header_sinrs = [
        event.payload["header_sinr_db"]
        for event in read_events(manifest, store)
        if event.event_kind == "packet_adjudicated" and event.target_id == "iface:b:rf0"
    ]
    # The header is never jammed in this scenario, so sync never fails on it.
    assert header_sinrs and all(abs(sinr - CLEAN_SINR_DB) < 1e-9 for sinr in header_sinrs)


def test_crc_outcome_is_a_deterministic_draw_from_the_packet_own_rng_stream(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    per_table = store_ir(
        store,
        MaterializedIrKind.PER_LOOKUP_TABLE,
        per_table_table({2: [(-30.0, 0.3), (60.0, 0.3)]}),
        work_dir,
    )
    plan = store_plan(
        compile_plan(
            jammed_link_scenario(
                jammer_start_s=HALF_AIRTIME_S, per_table_ref=per_table.ir_id
            ).build(),
            per_table,
        ),
        store,
    )

    first = run(plan, store)
    second = run(plan, store)
    records = read_trace(first, store)

    assert first.artifact_checksums == second.artifact_checksums
    assert records
    for record in records:
        assert value_of(record, "per") == pytest.approx(0.3)
        # One uniform draw from the stream named in the record decides the CRC check.
        drawn = SeededRng(first.base_seed, record.rng_stream_id).random()
        # The jammer dominates the impairment, so a failed CRC is reported as JAMMING_DOMINANT.
        assert (drawn < 0.3) is (not record.delivered_hop)
        assert record.failure_reason in {None, FailureReasonCode.JAMMING_DOMINANT}
    assert {record.failure_reason for record in records} == {
        None,
        FailureReasonCode.JAMMING_DOMINANT,
    }
    assert 0 < first.metrics_summary.failure_reason_counts["JAMMING_DOMINANT"] < len(records)
    assert first.metrics_summary.total_e2e_packets_delivered > 0


def test_continuous_and_absent_jamming_bracket_the_pulsed_result(
    store: SqliteArtifactStore,
) -> None:
    def effective_sinr(jammer_start_s: float, duty_cycle: float = 0.9) -> list[float]:
        plan = store_plan(
            compile_plan(
                jammed_link_scenario(jammer_start_s=jammer_start_s, duty_cycle=duty_cycle).build()
            ),
            store,
        )
        manifest = run(plan, store)
        return [
            value_of(record, "effective_sinr_db")
            for record in first_attempts(read_trace(manifest, store))
        ]

    always_on = effective_sinr(jammer_start_s=0.0, duty_cycle=0.5)
    pulsed = effective_sinr(jammer_start_s=HALF_AIRTIME_S)

    assert always_on and pulsed
    assert all(abs(sinr - JAMMED_SINR_DB) < 1e-9 for sinr in always_on)
    assert all(abs(sinr - PULSED_SINR_DB) < 1e-9 for sinr in pulsed)


def test_replaying_the_same_scenario_on_a_fresh_engine_reproduces_every_adjudication(
    store: SqliteArtifactStore,
) -> None:
    plan = store_plan(
        compile_plan(jammed_link_scenario(jammer_start_s=HALF_AIRTIME_S).build()), store
    )

    first = SimulationRunner()(plan, ReferenceDiscreteEventAdapter(), store)
    second = SimulationRunner()(plan, ReferenceDiscreteEventAdapter(), store)

    assert first.metrics_summary == second.metrics_summary
    assert first.artifact_checksums == second.artifact_checksums
