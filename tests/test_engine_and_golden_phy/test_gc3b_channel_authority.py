"""GC-3b — ``MEASURED_LOSS_TRACE`` and ``MEASURED_SINR_TRACE`` with the exact ``ΔPSD`` math."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    ChannelAuthorityConflictError,
    ChannelAuthorityMode,
    OutOfRangeError,
    OutOfRangePolicy,
    PacketEventRecord,
    ScenarioSpec,
)
from wsim.store import SqliteArtifactStore

from .support import (
    assert_close,
    compile_plan,
    constant_loss_rows,
    db_to_linear,
    log_distance_path_loss_db,
    measured_asset,
    measured_link_scenario,
    noise_dbm,
    read_trace,
    run,
    store_channel_trace,
    store_plan,
    trace_row,
    value_of,
)

TALKER_INTERFERENCE_DBM = 20.0 - log_distance_path_loss_db(100.0, 2.4e9, exponent=3.0)
VICTIM_NOISE_DBM = noise_dbm(20e6)
SIGNAL_POWER_DBM = -70.0
MEASURED_SINR_DB = 15.0
MEASURED_FLOOR_DBM = SIGNAL_POWER_DBM - MEASURED_SINR_DB  # S / (N+I) = 15 dB


def measured_sinr_new(interference_dbm: float) -> float:
    """``1/SINR_new = 1/SINR_old + ΔI/S`` (ADR-0006)."""
    inverse = db_to_linear(-MEASURED_SINR_DB) + db_to_linear(interference_dbm - SIGNAL_POWER_DBM)
    return -10.0 * math.log10(inverse)


def sinr_rows(**columns: Any) -> list[dict[str, Any]]:
    """A measured SINR sample at both ends of the run, carrying ``columns``."""
    return [trace_row("a", "b", 0.0, **columns), trace_row("a", "b", 1.0, **columns)]


def victim_of(manifest: Any, store: SqliteArtifactStore) -> list[PacketEventRecord]:
    return [record for record in read_trace(manifest, store) if record.lineage.flow_id == "victim"]


def run_measured(
    store: SqliteArtifactStore,
    work_dir: Path,
    rows: list[dict[str, Any]],
    spec: ScenarioSpec,
    asset: Any,
) -> tuple[Any, list[PacketEventRecord]]:
    plan = store_plan(
        compile_plan(
            spec,
            store_channel_trace(store, rows, work_dir),
            assets={(asset.asset_id, asset.version): asset},
        ),
        store,
    )
    manifest = run(plan, store)
    return manifest, victim_of(manifest, store)


# --------------------------------------------------------------------------
# MEASURED_LOSS_TRACE
# --------------------------------------------------------------------------


def test_measured_loss_trace_uses_the_traced_loss_not_a_synthetic_model(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = measured_asset()
    # 500 m would cost 121 dB under any synthetic model; the trace says 90 dB.
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        propagation="prop.passthrough.v1",
        distance_m=500.0,
    )

    manifest, records = run_measured(store, work_dir, constant_loss_rows(90.0), spec, asset)

    assert len(records) == 10
    for record in records:
        assert_close(value_of(record, "rx_power_dbm"), 20.0 - 90.0)
        assert_close(value_of(record, "noise_dbm"), VICTIM_NOISE_DBM)
        assert record.interference_dbm is None
        assert_close(value_of(record, "effective_sinr_db"), 20.0 - 90.0 - VICTIM_NOISE_DBM)
        assert record.delivered_hop
    assert manifest.confidence_level.value == "measured_replay"


def test_measured_loss_trace_adds_co_channel_interferers_through_the_coupling_model(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = measured_asset()
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        propagation="prop.passthrough.v1",
        with_interferer=True,
        talker_measured=True,
    )

    rows = constant_loss_rows(90.0, links=(("a", "b"), ("x", "y")))

    _, records = run_measured(store, work_dir, rows, spec, asset)

    assert records
    for record in records:
        # Wanted signal: the traced loss. Interference: the passthrough model's coupling loss.
        assert_close(value_of(record, "rx_power_dbm"), 20.0 - 90.0)
        assert_close(value_of(record, "interference_dbm"), TALKER_INTERFERENCE_DBM)
        total = db_to_linear(VICTIM_NOISE_DBM) + db_to_linear(TALKER_INTERFERENCE_DBM)
        assert_close(value_of(record, "effective_sinr_db"), 20.0 - 90.0 - 10.0 * math.log10(total))


def test_a_traced_coupling_loss_overrides_the_coupling_model(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = measured_asset()
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        propagation="prop.passthrough.v1",
        with_interferer=True,
        talker_measured=True,
    )
    rows = [
        *constant_loss_rows(90.0, links=(("a", "b"), ("x", "y"))),
        trace_row("x", "b", 0.0, path_loss_db=95.0),
        trace_row("x", "b", 1.0, path_loss_db=95.0),
    ]

    _, records = run_measured(store, work_dir, rows, spec, asset)

    assert records
    assert_close(value_of(records[0], "interference_dbm"), 20.0 - 95.0)


def test_measured_loss_trace_without_a_loss_authority_for_coupling_is_rejected_before_the_run(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    """Passthrough propagation without coupling parameters leaves co-channel pairs untraced."""
    asset = measured_asset()
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        propagation="prop.passthrough.v1",
        with_interferer=True,
        talker_measured=True,
    )
    # Drop the coupling parameters: the environment propagation model no longer says how x's
    # emission reaches b.
    spec = spec.model_copy(
        update={
            "environment": spec.environment.model_copy(
                update={
                    "propagation": spec.environment.propagation.model_copy(update={"params": {}})
                }
            )
        }
    )

    with pytest.raises(ChannelAuthorityConflictError, match="no loss authority"):
        run_measured(store, work_dir, constant_loss_rows(90.0), spec, asset)


# --------------------------------------------------------------------------
# MEASURED_SINR_TRACE — scalar with S(t) and N+I
# --------------------------------------------------------------------------


def test_scalar_sinr_trace_with_signal_power_applies_delta_psd_exactly(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = measured_asset(reference_power=True, noise_plus_interference=True)
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_SINR_TRACE,
        with_interferer=True,
        distance_m=500.0,  # geometry cannot leak into a channel the trace governs
    )
    rows = sinr_rows(
        sinr_db=MEASURED_SINR_DB,
        ref_signal_power_dbm=SIGNAL_POWER_DBM,
        noise_plus_interference_dbm=MEASURED_FLOOR_DBM,
    )

    manifest, records = run_measured(store, work_dir, rows, spec, asset)

    assert records
    expected = measured_sinr_new(TALKER_INTERFERENCE_DBM)
    assert MEASURED_SINR_DB - 10.0 < expected < MEASURED_SINR_DB - 5.0  # dI/S is -10 dB
    for record in records:
        assert_close(value_of(record, "rx_power_dbm"), SIGNAL_POWER_DBM)
        assert_close(value_of(record, "interference_dbm"), TALKER_INTERFERENCE_DBM)
        assert_close(value_of(record, "noise_dbm"), MEASURED_FLOOR_DBM)
        assert_close(value_of(record, "effective_sinr_db"), expected)
    assert manifest.confidence_level.value == "hybrid_calibrated"


def test_delta_psd_interference_scales_with_the_signal_power(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    """Same SINR trace and same interferer: a stronger reference signal suffers less."""
    asset = measured_asset(reference_power=True, noise_plus_interference=True)
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_SINR_TRACE,
        with_interferer=True,
    )
    strong = measured_sinr_new(TALKER_INTERFERENCE_DBM)
    inverse_delta = db_to_linear(TALKER_INTERFERENCE_DBM) / db_to_linear(SIGNAL_POWER_DBM)
    weak_inverse = db_to_linear(-MEASURED_SINR_DB) + inverse_delta * 10.0  # S is 10 dB lower
    rows = sinr_rows(
        sinr_db=MEASURED_SINR_DB,
        ref_signal_power_dbm=SIGNAL_POWER_DBM - 10.0,
        noise_plus_interference_dbm=MEASURED_FLOOR_DBM - 10.0,
    )

    _, records = run_measured(store, work_dir, rows, spec, asset)

    assert records
    assert -10.0 * math.log10(weak_inverse) < strong
    assert_close(value_of(records[0], "effective_sinr_db"), -10.0 * math.log10(weak_inverse))


def test_pure_scalar_sinr_trace_without_external_interference_runs_cleanly(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = measured_asset()  # SINR only: no reference signal power, no noise-plus-interference
    spec = measured_link_scenario(asset=asset, mode=ChannelAuthorityMode.MEASURED_SINR_TRACE)

    manifest, records = run_measured(
        store, work_dir, sinr_rows(sinr_db=MEASURED_SINR_DB), spec, asset
    )

    assert len({record.lineage.flow_packet_id for record in records}) == 10
    for record in records:
        assert_close(value_of(record, "effective_sinr_db"), MEASURED_SINR_DB)
        assert record.rx_power_dbm is None
        assert record.interference_dbm is None and record.noise_dbm is None
    assert manifest.metrics_summary.total_e2e_packets_delivered > 0


def test_scalar_sinr_trace_without_signal_power_cannot_take_external_interference(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    """The asset promises S(t) but a sample lacks it: ΔPSD is undefined and the run fails fast."""
    asset = measured_asset(reference_power=True, noise_plus_interference=True)
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_SINR_TRACE,
        with_interferer=True,
    )

    with pytest.raises(ChannelAuthorityConflictError, match="reference signal power"):
        run_measured(store, work_dir, sinr_rows(sinr_db=MEASURED_SINR_DB), spec, asset)


# --------------------------------------------------------------------------
# MEASURED_SINR_TRACE — full PSD
# --------------------------------------------------------------------------

BIN_HZ = 5e6
BIN_CENTERS_HZ = [
    2.4e9 - 1.5 * BIN_HZ,
    2.4e9 - 0.5 * BIN_HZ,
    2.4e9 + 0.5 * BIN_HZ,
    2.4e9 + 1.5 * BIN_HZ,
]


def psd_rows() -> list[dict[str, Any]]:
    flat_signal = SIGNAL_POWER_DBM - 10.0 * math.log10(20e6)
    flat_floor = MEASURED_FLOOR_DBM - 10.0 * math.log10(20e6)
    return sinr_rows(
        sinr_db=MEASURED_SINR_DB,
        ref_signal_psd=[flat_signal] * 4,
        noise_plus_interference_psd=[flat_floor] * 4,
        psd_freq_centers_hz=BIN_CENTERS_HZ,
        psd_bin_bandwidth_hz=[BIN_HZ] * 4,
    )


def test_psd_sinr_trace_applies_delta_psd_per_frequency_bin(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = measured_asset(reference_power=True, full_psd=True)
    # The interferer occupies only the upper half of the victim's band.
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_SINR_TRACE,
        with_interferer=True,
        interferer_band=(2.405e9, 10e6),
    )

    _, records = run_measured(store, work_dir, psd_rows(), spec, asset)

    signal_bin_dbm = SIGNAL_POWER_DBM + 10.0 * math.log10(BIN_HZ / 20e6)
    floor_bin_dbm = MEASURED_FLOOR_DBM + 10.0 * math.log10(BIN_HZ / 20e6)
    interferer_psd_dbm_hz = (
        20.0 - 10.0 * math.log10(10e6) - log_distance_path_loss_db(100.0, 2.405e9, exponent=3.0)
    )
    delta_bin_dbm = interferer_psd_dbm_hz + 10.0 * math.log10(BIN_HZ)
    clean_bin = signal_bin_dbm - floor_bin_dbm
    jammed_bin = signal_bin_dbm - 10.0 * math.log10(
        db_to_linear(floor_bin_dbm) + db_to_linear(delta_bin_dbm)
    )
    # EESM over four equally wide bins, two of which carry interference.
    effective = -10.0 * math.log10(
        (2 * db_to_linear(-clean_bin) + 2 * db_to_linear(-jammed_bin)) / 4.0
    )
    assert records
    for record in records:
        assert_close(value_of(record, "effective_sinr_db"), effective)
        assert_close(value_of(record, "rx_power_dbm"), SIGNAL_POWER_DBM)
        assert_close(value_of(record, "noise_dbm"), MEASURED_FLOOR_DBM)
        # Total ΔI integrated over the two jammed bins.
        assert_close(value_of(record, "interference_dbm"), delta_bin_dbm + 10.0 * math.log10(2.0))
    # With a flat signal and a flat floor, the per-bin ΔPSD integrates to exactly the scalar
    # law 1/SINR_new = 1/SINR_old + ΔI/S over the total ΔI.
    total_delta_dbm = delta_bin_dbm + 10.0 * math.log10(2.0)
    assert abs(effective - measured_sinr_new(total_delta_dbm)) < 1e-9


def test_frequency_selective_psd_trace_is_not_representable_by_a_scalar_sinr(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    """A signal that fades in half the band: only the PSD form of the trace can carry it."""
    asset = measured_asset(reference_power=True, full_psd=True)
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_SINR_TRACE,
        with_interferer=True,
        interferer_band=(2.405e9, 10e6),
    )
    # 20 dB stronger in the two lower bins than in the two upper (faded) bins; same total S.
    faded_signal = SIGNAL_POWER_DBM - 10.0 * math.log10(20e6) + 10.0 * math.log10(2.0)
    floor = MEASURED_FLOOR_DBM - 10.0 * math.log10(20e6)
    rows = psd_rows()
    for row in rows:
        row["ref_signal_psd_dbm_per_hz"] = [
            faded_signal,
            faded_signal,
            faded_signal - 20.0,
            faded_signal - 20.0,
        ]
    _, records = run_measured(store, work_dir, rows, spec, asset)

    interferer_psd = (
        20.0 - 10.0 * math.log10(10e6) - log_distance_path_loss_db(100.0, 2.405e9, exponent=3.0)
    )
    delta_bin = db_to_linear(interferer_psd + 10.0 * math.log10(BIN_HZ))
    floor_bin = db_to_linear(floor + 10.0 * math.log10(BIN_HZ))
    strong_bin = db_to_linear(faded_signal + 10.0 * math.log10(BIN_HZ))
    # Lower bins: strong signal, clean. Upper bins: faded signal and jammed.
    bin_sinrs = [
        10.0 * math.log10(strong_bin / floor_bin),
        10.0 * math.log10(strong_bin / floor_bin),
        10.0 * math.log10(strong_bin / 100.0 / (floor_bin + delta_bin)),
        10.0 * math.log10(strong_bin / 100.0 / (floor_bin + delta_bin)),
    ]
    effective = -10.0 * math.log10(sum(db_to_linear(-sinr) for sinr in bin_sinrs) / 4.0)
    assert records
    for record in records:
        assert_close(value_of(record, "effective_sinr_db"), effective)
    flat_total_delta = 10.0 * math.log10(2.0 * delta_bin)
    assert abs(effective - measured_sinr_new(flat_total_delta)) > 1.0


def test_psd_sinr_trace_without_interference_reproduces_the_measured_sinr(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = measured_asset(reference_power=True, full_psd=True)
    spec = measured_link_scenario(asset=asset, mode=ChannelAuthorityMode.MEASURED_SINR_TRACE)

    _, records = run_measured(store, work_dir, psd_rows(), spec, asset)

    assert records
    for record in records:
        assert_close(value_of(record, "effective_sinr_db"), MEASURED_SINR_DB)
        assert record.interference_dbm is None


def test_a_sample_outside_the_traced_time_range_fails_fast_or_clamps_to_the_edge_sample(
    store: SqliteArtifactStore, work_dir: Path
) -> None:
    asset = measured_asset()
    spec = measured_link_scenario(
        asset=asset,
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        propagation="prop.passthrough.v1",
        duration_s=0.4,
    )
    short = [
        trace_row("a", "b", 0.0, path_loss_db=90.0),
        trace_row("a", "b", 0.15, path_loss_db=90.0),
    ]

    with pytest.raises(OutOfRangeError, match="outside the channel trace") as exc_info:
        run_measured(store, work_dir, short, spec, asset)
    assert exc_info.value.http_status == 422

    clamped = measured_asset()
    clamped_spec = measured_link_scenario(
        asset=clamped,
        mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE,
        propagation="prop.passthrough.v1",
        duration_s=0.4,
        out_of_range_policy=OutOfRangePolicy.CLAMP_UNSCALED,
    )
    manifest, records = run_measured(store, work_dir, short, clamped_spec, clamped)
    assert len(records) == 4
    assert all(record.delivered_hop for record in records)
    assert manifest.confidence_level.value == "extrapolated_or_fallback"
