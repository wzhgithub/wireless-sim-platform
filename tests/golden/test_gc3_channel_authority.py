"""GC-3 — the three ``ChannelAuthorityMode`` paths, each replaying ingested measured data, and the
fail-fast refusals that guard them.

A field export is ingested through the real ``LinkLossOrSnrAdapter`` into the authoritative store,
replayed as ``Materialized IR`` by a ``Materialized Plugin``, compiled, and executed — once as a
job of the Remote Job Gateway for each mode. What the compiler must refuse before any compute, and
what a run must refuse while it executes, is checked with the error codes the platform defines.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from wsim.contracts import (
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    DataGapError,
    ExperimentSpec,
    FailureReasonCode,
    GapPolicy,
    JobStatus,
    OutOfRangeError,
    OutOfRangePolicy,
    PacketEventRecord,
    RunnerState,
    ScenarioSpec,
)
from wsim.contracts.enums import MaterializedIrKind
from wsim.gateway import GatewayClient
from wsim.scheduler import RunExecutor, run_experiment
from wsim.store import SqliteArtifactStore

from .support import (
    gapped_trace_rows,
    ingest_per_table,
    ingest_trace,
    loss_trace_rows,
    measured_link,
    noise_dbm,
    packet_records,
    path_loss_db,
    plain_link,
    replayed_ir_id,
    sinr_trace_rows,
    value_of,
)

MEASURED_LOSS_DB = 90.0
MEASURED_SINR_DB = 15.0
SIGNAL_DBM = -70.0
PHYSICAL_RX_DBM = 20.0 - path_loss_db(60.0)


def victim_records(store: SqliteArtifactStore, run_id: str) -> list[PacketEventRecord]:
    """Every hop transmission of the victim flow in run ``run_id``, in virtual-time order."""
    records = packet_records(store, store.get_run_manifest(run_id))
    return [record for record in records if record.lineage.flow_id == "victim"]


def measured_values(records: list[PacketEventRecord], name: str) -> set[float]:
    """The distinct values of a measured field, to the precision the trace stores them at."""
    values = [getattr(record, name) for record in records]
    assert all(value is not None for value in values), f"a record has no {name}"
    return {round(float(value), 6) for value in values}


# --------------------------------------------------------------------------
# The three authority modes
# --------------------------------------------------------------------------


def test_gc3a_each_channel_authority_mode_runs_end_to_end_from_ingested_data(
    store: SqliteArtifactStore, work_dir: Path, gateway: GatewayClient
) -> None:
    loss = ingest_trace(store, work_dir, "loss-01", loss_trace_rows(MEASURED_LOSS_DB))
    sinr = ingest_trace(
        store, work_dir, "sinr-01", sinr_trace_rows(MEASURED_SINR_DB, with_signal_power=True)
    )
    expected = {
        # mode: (scenario, confidence level, received power dBm, effective SINR dB)
        "physical_model": (
            plain_link(),
            "model_assumption",
            PHYSICAL_RX_DBM,
            PHYSICAL_RX_DBM - noise_dbm(),
        ),
        "measured_loss_trace": (
            measured_link(loss, ChannelAuthorityMode.MEASURED_LOSS_TRACE),
            # The trace is measured, but it reaches the engine through a plugin: hybrid.
            "hybrid_calibrated",
            20.0 - MEASURED_LOSS_DB,
            20.0 - MEASURED_LOSS_DB - noise_dbm(),
        ),
        "measured_sinr_trace": (
            measured_link(sinr, ChannelAuthorityMode.MEASURED_SINR_TRACE),
            "hybrid_calibrated",
            SIGNAL_DBM,
            MEASURED_SINR_DB,
        ),
    }
    for mode, (scenario, confidence, rx_dbm, sinr_db) in expected.items():
        job = gateway.wait_for_job(
            gateway.submit_scenario(scenario, idempotency_key=f"dgx-spark/gc-3/{mode}").job_id
        )

        assert job.status is JobStatus.SUCCEEDED, job.result
        assert job.target_ref_id
        manifest = gateway.get_run(job.target_ref_id)
        records = victim_records(store, job.target_ref_id)
        assert manifest.confidence_level.value == confidence, mode
        assert manifest.metrics_summary.total_e2e_packets_delivered == 5, mode
        assert measured_values(records, "rx_power_dbm") == {round(rx_dbm, 6)}, mode
        assert measured_values(records, "effective_sinr_db") == {round(sinr_db, 6)}, mode
        if mode == "physical_model":
            assert manifest.materialized_ir_digests == {}
        else:
            # The measured trace reached the engine as one canonical Materialized IR artifact.
            (ir_id,) = manifest.materialized_ir_digests
            assert ir_id.startswith("channel_trace_tensor:")
            assert len(manifest.materialized_ir_digests[ir_id]) == 64


def test_gc3b_a_scalar_sinr_trace_replays_its_measured_sinr_alone(
    store: SqliteArtifactStore, work_dir: Path, executor: RunExecutor
) -> None:
    """SINR only — no reference signal power, no noise floor: nothing else enters the SINR."""
    scalar = ingest_trace(store, work_dir, "sinr-scalar-01", sinr_trace_rows(MEASURED_SINR_DB))
    assert (scalar.has_reference_signal_power_s, scalar.has_noise_plus_interference) == (
        False,
        False,
    )

    manifest = executor.run_scenario(
        measured_link(scalar, ChannelAuthorityMode.MEASURED_SINR_TRACE), store
    )
    records = victim_records(store, manifest.run_id)

    assert len({record.lineage.flow_packet_id for record in records}) == 5
    for record in records:
        assert value_of(record, "effective_sinr_db") == pytest.approx(MEASURED_SINR_DB)
        assert record.rx_power_dbm is None
        assert record.interference_dbm is None and record.noise_dbm is None


# --------------------------------------------------------------------------
# Refused before any compute
# --------------------------------------------------------------------------


def unbacked_link() -> ScenarioSpec:
    """A link that claims a measured authority but binds no Collected Data Asset."""
    profile_updates = {
        name: item.model_copy(
            update={
                "interfaces": (
                    item.interfaces[0].model_copy(
                        update={"channel_mode": ChannelAuthorityMode.MEASURED_LOSS_TRACE}
                    ),
                )
            }
        )
        for name, item in plain_link().node_profiles.items()
    }
    return plain_link().model_copy(update={"node_profiles": profile_updates})


def test_gc3c_the_compiler_refuses_authority_combinations_that_would_be_physically_wrong(
    store: SqliteArtifactStore, work_dir: Path, gateway: GatewayClient
) -> None:
    scalar = ingest_trace(store, work_dir, "sinr-scalar-01", sinr_trace_rows(MEASURED_SINR_DB))
    loss = ingest_trace(store, work_dir, "loss-01", loss_trace_rows(MEASURED_LOSS_DB))
    refused = {
        # ΔPSD is undefined on a trace that does not say how strong the wanted signal was.
        "scalar-sinr+jammer": measured_link(
            scalar, ChannelAuthorityMode.MEASURED_SINR_TRACE, with_jammer=True
        ),
        # A synthetic propagation model on top of the trace would attenuate the link twice.
        "double-counted-loss": measured_link(
            loss, ChannelAuthorityMode.MEASURED_LOSS_TRACE
        ).model_copy(update={"environment": plain_link().environment}),
        # A measured authority with nothing measured behind it.
        "no-asset": unbacked_link(),
    }
    for name, scenario in refused.items():
        validation = gateway.validate(scenario)
        with pytest.raises(ChannelAuthorityConflictError) as raised:
            gateway.submit_scenario(scenario)

        assert validation.valid is False, name
        assert validation.error is not None, name
        assert validation.error.error_code == ChannelAuthorityConflictError.error_code, name
        assert raised.value.http_status == 422, name
        assert raised.value.message == validation.error.message, name
    assert store.list_runs() == []  # nothing was executed


def test_gc3c_a_refused_scenario_fails_an_experiment_before_any_of_its_runs_is_archived(
    store: SqliteArtifactStore, work_dir: Path, executor: RunExecutor
) -> None:
    scalar = ingest_trace(store, work_dir, "sinr-scalar-01", sinr_trace_rows(MEASURED_SINR_DB))
    jammed = measured_link(scalar, ChannelAuthorityMode.MEASURED_SINR_TRACE, with_jammer=True)
    spec = ExperimentSpec(
        experiment_id="gc-3-refused",
        scenario=jammed,
        sweep_params={"duration_s": [0.4, 0.5]},
        seed_list=(42,),
    )

    with pytest.raises(ChannelAuthorityConflictError):
        run_experiment(spec, store, executor=executor)

    assert store.get_experiment("gc-3-refused") == (spec, "failed")
    assert store.list_runs("gc-3-refused") == []


# --------------------------------------------------------------------------
# Refused while the data is used
# --------------------------------------------------------------------------


def test_gc3d_a_gap_in_a_measured_trace_fails_fast_at_ingestion_and_at_run_time(
    store: SqliteArtifactStore,
    work_dir: Path,
    executor: RunExecutor,
    gateway: GatewayClient,
) -> None:
    # Ingestion: a missing sample is not papered over unless a policy says how.
    with pytest.raises(DataGapError) as at_ingestion:
        ingest_trace(store, work_dir, "gap-fast", gapped_trace_rows())
    assert at_ingestion.value.details["gap_policy"] == GapPolicy.FAIL_FAST.value
    assert "1 sample(s) missing" in at_ingestion.value.message

    # The same export ingested under MARK_UNAVAILABLE carries the gap as an absent sample.
    gapped = ingest_trace(
        store, work_dir, "gap-01", gapped_trace_rows(), gap_policy=GapPolicy.MARK_UNAVAILABLE
    )
    strict_link = measured_link(
        gapped, ChannelAuthorityMode.MEASURED_LOSS_TRACE, duration_s=0.6
    )  # the scenario's binding policy is FAIL_FAST

    with pytest.raises(DataGapError) as at_run:
        executor.run_scenario(strict_link, store)

    assert at_run.value.details["sim_time_s"] == pytest.approx(0.3)
    assert (at_run.value.details["src"], at_run.value.details["dst"]) == (
        "iface:a:rf0",
        "iface:b:rf0",
    )
    failed_run_id = at_run.value.details["run_id"]
    assert store.get_run_manifest(failed_run_id).runner_state is RunnerState.RUN_FAILED

    # Through the gateway the same refusal ends the job with the typed error.
    job = gateway.wait_for_job(gateway.submit_scenario(strict_link).job_id)
    assert job.status is JobStatus.FAILED
    assert job.error_code == DataGapError.error_code
    assert job.result["error"]["details"]["sim_time_s"] == pytest.approx(0.3)

    # Under MARK_UNAVAILABLE the run completes and says exactly which packets hit the gap.
    tolerant_link = measured_link(
        gapped,
        ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        duration_s=0.6,
        gap_policy=GapPolicy.MARK_UNAVAILABLE,
    )
    completed = executor.run_scenario(tolerant_link, store)
    records = victim_records(store, completed.run_id)
    # The two transmissions attempted while the trace has no data are the ones turned away.
    in_gap = [
        record
        for record in records
        if record.failure_reason is FailureReasonCode.DATA_GAP_UNAVAILABLE
    ]
    assert [round(record.sim_time_s, 3) for record in in_gap] == [0.301, 0.351]
    assert all(0.25 < record.sim_time_s < 0.4 for record in in_gap)
    assert all(
        record.delivered_hop
        for record in records
        if record.failure_reason is not FailureReasonCode.DATA_GAP_UNAVAILABLE
    )
    assert {record.failure_reason for record in in_gap} == {FailureReasonCode.DATA_GAP_UNAVAILABLE}
    assert completed.metrics_summary.failure_reason_counts == {"DATA_GAP_UNAVAILABLE": 2}
    assert completed.metrics_summary.total_e2e_packets_delivered == 6


def test_gc3e_a_per_lookup_outside_the_table_fails_fast_or_clamps_with_the_confidence_downgraded(
    store: SqliteArtifactStore, work_dir: Path, executor: RunExecutor
) -> None:
    loss = ingest_trace(store, work_dir, "loss-01", loss_trace_rows(MEASURED_LOSS_DB))
    # PER is 1 up to -30 dB and 0 from 10 dB; the traced link sits near 26 dB, above the table.
    per = ingest_per_table(store, work_dir, "per-01", [(2, -30.0, 1.0), (2, 10.0, 0.0)])
    table_id = replayed_ir_id(store, executor, per, MaterializedIrKind.PER_LOOKUP_TABLE)

    def reading(policy: OutOfRangePolicy) -> ScenarioSpec:
        return measured_link(
            loss,
            ChannelAuthorityMode.MEASURED_LOSS_TRACE,
            per_table=per,
            per_table_ref=table_id,
            out_of_range_policy=policy,
        )

    with pytest.raises(OutOfRangeError) as fail_fast:
        executor.run_scenario(reading(OutOfRangePolicy.FAIL_FAST), store)

    assert fail_fast.value.details["mcs"] == 2
    assert (
        fail_fast.value.details["table_min_sinr_db"],
        fail_fast.value.details["table_max_sinr_db"],
    ) == (-30.0, 10.0)
    assert fail_fast.value.details["effective_sinr_db"] > 10.0

    clamped = executor.run_scenario(reading(OutOfRangePolicy.CLAMP_UNSCALED), store)
    records = victim_records(store, clamped.run_id)

    # Clamping to the table's edge is an extrapolation, and the run says so.
    assert clamped.confidence_level.value == "extrapolated_or_fallback"
    assert clamped.metrics_summary.total_e2e_packets_delivered == 5
    assert {record.per for record in records} == {0.0}
