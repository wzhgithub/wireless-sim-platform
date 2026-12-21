"""Boundary tests for ``LinkLossOrSnrAdapter``: capability flags, binding, and gap policies."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from wsim.adapters import LinkLossOrSnrAdapter
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    DataGapError,
    GapPolicy,
    MaterializedIrKind,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.materializer import ir_arrow_schema, validate_ir_table

from .conftest import RawFiles

LINK_BINDING = BindingMap(
    raw_to_node_id={"UE-7": "n7", "UE-8": "n8", "GNB-1": "n1"},
    raw_to_interface_id={"ue-rf": "rf0", "gnb-rf": "rf1"},
    raw_time_origin_iso="2024-05-01T06:30:00Z",
)
HOLD_LAST = DataAlignmentPolicy(gap_policy=GapPolicy.HOLD_LAST)

# One sample per second on two uplinks. Scalar SNR only: no S(t), no N+I, no PSD.
SCALAR_SNR_ROWS: list[dict[str, Any]] = [
    {"timestamp": 0, "src_node_id": "UE-7", "dst_node_id": "GNB-1", "sinr_db": 12.0},
    {"timestamp": 1, "src_node_id": "UE-7", "dst_node_id": "GNB-1", "sinr_db": 9.5},
    {"timestamp": 0, "src_node_id": "UE-8", "dst_node_id": "GNB-1", "sinr_db": 15.0},
    {"timestamp": 1, "src_node_id": "UE-8", "dst_node_id": "GNB-1", "sinr_db": 14.0},
]

PSD_KEYS = (
    "psd_freq_centers_hz",
    "psd_bin_bandwidth_hz",
    "ref_signal_psd_dbm_per_hz",
    "noise_plus_interference_psd_dbm_per_hz",
)


def _with(rows: list[dict[str, Any]], **columns: Any) -> list[dict[str, Any]]:
    return [{**row, **columns} for row in rows]


def _convert(
    raw_uri: str,
    out_dir: Path,
    *,
    policy: DataAlignmentPolicy = HOLD_LAST,
    binding: BindingMap = LINK_BINDING,
) -> CollectedDataAsset:
    return LinkLossOrSnrAdapter().convert(raw_uri, "links", "1", binding, policy, out_dir)


def _rows(asset: CollectedDataAsset) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = pq.read_table(asset.uri).to_pylist()
    return rows


def _flags(asset: CollectedDataAsset) -> tuple[bool, bool, bool]:
    return (
        asset.has_reference_signal_power_s,
        asset.has_noise_plus_interference,
        asset.has_full_psd,
    )


# ---------------------------------------------------------------------------
# capability flags
# ---------------------------------------------------------------------------


def test_scalar_only_snr_trace_claims_no_reference_signal_or_interference(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = _convert(raw.csv("links", SCALAR_SNR_ROWS), tmp_path / "out")

    assert _flags(asset) == (False, False, False)
    assert asset.kind is DataAssetKind.LINK_LOSS_OR_SNR
    assert asset.sha256 == hashlib.sha256(Path(asset.uri).read_bytes()).hexdigest()


def test_s_and_noise_plus_interference_trace_sets_both_flags(raw: RawFiles, tmp_path: Path) -> None:
    rows = _with(
        SCALAR_SNR_ROWS,
        ref_signal_power_dbm=-72.5,
        noise_plus_interference_dbm=-84.5,
    )

    asset = _convert(raw.csv("links", rows), tmp_path / "out")

    assert _flags(asset) == (True, True, False)
    assert asset.unit_map["ref_signal_power_dbm"] == "dBm"
    assert asset.unit_map["noise_plus_interference_dbm"] == "dBm"


def test_reference_signal_alone_does_not_claim_noise_plus_interference(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = _with(SCALAR_SNR_ROWS, ref_signal_power_dbm=-72.5)

    asset = _convert(raw.csv("links", rows), tmp_path / "out")

    assert _flags(asset) == (True, False, False)


def test_path_loss_trace_sets_no_flags(raw: RawFiles, tmp_path: Path) -> None:
    rows = [
        {"timestamp": 0, "src_node_id": "UE-7", "dst_node_id": "GNB-1", "path_loss_db": 88.0},
        {"timestamp": 1, "src_node_id": "UE-7", "dst_node_id": "GNB-1", "path_loss_db": 90.5},
    ]

    asset = _convert(raw.csv("links", rows), tmp_path / "out")

    assert _flags(asset) == (False, False, False)
    assert [row["path_loss_db"] for row in _rows(asset)] == [88.0, 90.5]
    assert asset.unit_map["path_loss_db"] == "dB"


def test_full_psd_trace_sets_has_full_psd(raw: RawFiles, tmp_path: Path) -> None:
    rows = _with(
        SCALAR_SNR_ROWS,
        psd_freq_centers_hz=[2.39e9, 2.41e9, 2.43e9],
        psd_bin_bandwidth_hz=[2.0e6, 2.0e6, 2.0e6],
        ref_signal_psd_dbm_per_hz=[-98.0, -97.5, -99.0],
        noise_plus_interference_psd_dbm_per_hz=[-104.0, -104.0, -103.5],
    )

    asset = _convert(raw.json("links", rows), tmp_path / "out")

    assert _flags(asset) == (False, False, True)
    row = _rows(asset)[0]
    assert row["psd_freq_centers_hz"] == [2.39e9, 2.41e9, 2.43e9]
    assert row["ref_signal_psd_dbm_per_hz"] == [-98.0, -97.5, -99.0]
    assert row["sinr_db"] == 12.0
    assert asset.unit_map["ref_signal_psd_dbm_per_hz"] == "dBm/Hz"


def test_a_column_with_missing_values_does_not_claim_its_flag(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = _with(SCALAR_SNR_ROWS, noise_plus_interference_dbm=-84.5)
    rows[1]["ref_signal_power_dbm"] = -72.5  # S(t) is known for one sample only
    rows[0]["ref_signal_power_dbm"] = None

    asset = _convert(raw.json("links", rows), tmp_path / "out")

    assert _flags(asset) == (False, True, False)
    assert asset.unit_map["sinr_db"] == "dB"


# ---------------------------------------------------------------------------
# Binding Map
# ---------------------------------------------------------------------------


def test_endpoints_are_translated_through_the_binding_map(raw: RawFiles, tmp_path: Path) -> None:
    asset = _convert(raw.csv("links", SCALAR_SNR_ROWS), tmp_path / "out")

    rows = _rows(asset)
    # Samples are ordered by endpoint, then time; a link and its reverse are distinct series.
    assert [
        (row["src_node_id"], row["dst_node_id"], row["src_interface_id"], row["sim_time_s"])
        for row in rows
    ] == [
        ("n7", "n1", "", 0.0),
        ("n7", "n1", "", 1.0),
        ("n8", "n1", "", 0.0),
        ("n8", "n1", "", 1.0),
    ]
    assert asset.source_note.startswith("link_loss_or_snr")


def test_interface_ids_are_bound_separately_from_node_ids(raw: RawFiles, tmp_path: Path) -> None:
    rows = _with(SCALAR_SNR_ROWS, src_interface_id="ue-rf", dst_interface_id="gnb-rf")

    asset = _convert(raw.csv("links", rows), tmp_path / "out")

    first = _rows(asset)[0]
    assert (first["src_interface_id"], first["dst_interface_id"]) == ("rf0", "rf1")


def test_an_unmapped_interface_id_is_rejected(raw: RawFiles, tmp_path: Path) -> None:
    rows = _with(SCALAR_SNR_ROWS, src_interface_id="ue-rf", dst_interface_id="unknown-port")

    with pytest.raises(SemanticValidationError) as excinfo:
        _convert(raw.csv("links", rows), tmp_path / "out")

    assert excinfo.value.details["binding_field"] == "raw_to_interface_id"
    assert excinfo.value.details["raw_id"] == "unknown-port"


def test_an_unmapped_endpoint_is_rejected(raw: RawFiles, tmp_path: Path) -> None:
    rows = _with(SCALAR_SNR_ROWS)
    rows[0]["dst_node_id"] = "GNB-2"
    with pytest.raises(SemanticValidationError, match="GNB-2"):
        _convert(raw.csv("links", rows), tmp_path / "out")


# ---------------------------------------------------------------------------
# raw-schema enforcement
# ---------------------------------------------------------------------------


def test_a_trace_without_any_measurement_is_rejected(raw: RawFiles, tmp_path: Path) -> None:
    rows = [{"timestamp": 0, "src_node_id": "UE-7", "dst_node_id": "GNB-1"}]
    with pytest.raises(SchemaValidationError, match="measurement"):
        _convert(raw.csv("links", rows), tmp_path / "out")


@pytest.mark.parametrize("missing", PSD_KEYS[1:])
def test_psd_columns_must_be_supplied_together(raw: RawFiles, tmp_path: Path, missing: str) -> None:
    psd = {
        "psd_freq_centers_hz": [2.39e9],
        "psd_bin_bandwidth_hz": [2.0e6],
        "ref_signal_psd_dbm_per_hz": [-98.0],
        "noise_plus_interference_psd_dbm_per_hz": [-104.0],
    }
    del psd[missing]
    with pytest.raises(SchemaValidationError, match="PSD"):
        _convert(raw.json("links", _with(SCALAR_SNR_ROWS, **psd)), tmp_path / "out")


def test_inconsistent_psd_vectors_are_rejected(raw: RawFiles, tmp_path: Path) -> None:
    rows = _with(
        SCALAR_SNR_ROWS,
        psd_freq_centers_hz=[2.39e9, 2.41e9],
        psd_bin_bandwidth_hz=[2.0e6, 2.0e6],
        ref_signal_psd_dbm_per_hz=[-98.0, -97.5, -99.0],
        noise_plus_interference_psd_dbm_per_hz=[-104.0, -104.0],
    )
    with pytest.raises(SchemaValidationError, match="ref_signal_psd_dbm_per_hz"):
        _convert(raw.json("links", rows), tmp_path / "out")


def test_non_finite_measurements_are_rejected(raw: RawFiles, tmp_path: Path) -> None:
    rows = _with(SCALAR_SNR_ROWS)
    rows[0]["sinr_db"] = float("inf")
    with pytest.raises(SchemaValidationError, match="sinr_db"):
        _convert(raw.json("links", rows), tmp_path / "out")


@pytest.mark.parametrize("column", ["timestamp", "src_node_id", "dst_node_id"])
def test_missing_required_column_is_rejected(raw: RawFiles, tmp_path: Path, column: str) -> None:
    rows = [{key: value for key, value in row.items() if key != column} for row in SCALAR_SNR_ROWS]
    with pytest.raises(SchemaValidationError) as excinfo:
        _convert(raw.csv("links", rows), tmp_path / "out")
    assert excinfo.value.details["missing_columns"] == [column]


# ---------------------------------------------------------------------------
# canonical form
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw_format", ["csv", "json", "parquet"])
def test_link_asset_is_a_valid_channel_trace_table_with_one_digest_per_content(
    raw: RawFiles, tmp_path: Path, raw_format: str
) -> None:
    rows = _with(SCALAR_SNR_ROWS, ref_signal_power_dbm=-72.5, noise_plus_interference_dbm=-84.5)
    write = getattr(raw, raw_format)
    out_dir = tmp_path / raw_format

    asset = _convert(write("links", rows), out_dir)

    table = pq.read_table(asset.uri)
    channel_trace = ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    assert table.column_names == channel_trace.names
    # The canonical link asset uses the CHANNEL_TRACE_TENSOR layout, so it can be
    # consumed by the same reader.
    validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table)
    assert asset.sha256 == hashlib.sha256(Path(asset.uri).read_bytes()).hexdigest()


def test_same_link_trace_yields_the_same_digest_in_every_raw_format(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = _with(SCALAR_SNR_ROWS, ref_signal_power_dbm=-72.5, noise_plus_interference_dbm=-84.5)
    digests = {
        fmt: _convert(getattr(raw, fmt)("links", rows), tmp_path / fmt).sha256
        for fmt in ("csv", "json", "parquet")
    }

    assert len(set(digests.values())) == 1, digests


# ---------------------------------------------------------------------------
# gap policies
# ---------------------------------------------------------------------------


def _gappy_rows() -> list[dict[str, Any]]:
    # UE-7 samples t = 0, 1, 3: one sample is missing at t = 2.
    return [
        {
            "timestamp": 0,
            "src_node_id": "UE-7",
            "dst_node_id": "GNB-1",
            "sinr_db": 12.0,
            "ref_signal_power_dbm": -72.0,
            "noise_plus_interference_dbm": -84.0,
        },
        {
            "timestamp": 1,
            "src_node_id": "UE-7",
            "dst_node_id": "GNB-1",
            "sinr_db": 9.5,
            "ref_signal_power_dbm": -74.5,
            "noise_plus_interference_dbm": -84.0,
        },
        {
            "timestamp": 3,
            "src_node_id": "UE-7",
            "dst_node_id": "GNB-1",
            "sinr_db": 20.0,
            "ref_signal_power_dbm": -64.0,
            "noise_plus_interference_dbm": -84.0,
        },
        {
            "timestamp": 0,
            "src_node_id": "UE-8",
            "dst_node_id": "GNB-1",
            "sinr_db": 15.0,
            "ref_signal_power_dbm": -72.0,
            "noise_plus_interference_dbm": -87.0,
        },
        {
            "timestamp": 1,
            "src_node_id": "UE-8",
            "dst_node_id": "GNB-1",
            "sinr_db": 14.0,
            "ref_signal_power_dbm": -73.0,
            "noise_plus_interference_dbm": -87.0,
        },
    ]


def test_fail_fast_rejects_a_gap_in_a_link_trace(raw: RawFiles, tmp_path: Path) -> None:
    with pytest.raises(DataGapError) as excinfo:
        _convert(raw.csv("links", _gappy_rows()), tmp_path / "out", policy=DataAlignmentPolicy())
    assert excinfo.value.details["series_id"] == "n7->n1"


def test_hold_last_repeats_the_last_measured_sample_of_the_link(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = _convert(raw.csv("links", _gappy_rows()), tmp_path / "out")

    link = [row for row in _rows(asset) if row["src_node_id"] == "n7"]
    assert [(row["sim_time_s"], row["sample_source"]) for row in link] == [
        (0.0, "measured"),
        (1.0, "measured"),
        (2.0, "hold_last"),
        (3.0, "measured"),
    ]
    held = link[2]
    assert (held["sinr_db"], held["ref_signal_power_dbm"]) == (9.5, -74.5)
    assert _flags(asset) == (True, True, False)


@pytest.mark.parametrize(
    ("policy", "inserted_source"),
    [(GapPolicy.MARK_UNAVAILABLE, "unavailable"), (GapPolicy.FALLBACK_MODEL, "fallback_model")],
)
def test_absent_gap_samples_carry_no_measurement_and_keep_the_flags_truthful(
    raw: RawFiles, tmp_path: Path, policy: GapPolicy, inserted_source: str
) -> None:
    asset = _convert(
        raw.csv("links", _gappy_rows()),
        tmp_path / "out",
        policy=DataAlignmentPolicy(gap_policy=policy),
    )

    absent = [row for row in _rows(asset) if row["sample_source"] == inserted_source]
    assert [(row["src_node_id"], row["sim_time_s"]) for row in absent] == [("n7", 2.0)]
    measurements = [
        key
        for key, value in absent[0].items()
        if key.endswith(("_db", "_dbm")) or key.endswith("_per_hz") or key.startswith("psd_")
    ]
    assert measurements and all(absent[0][key] is None for key in measurements)
    # S(t) and N+I are present for every sample that carries a measurement at all.
    assert _flags(asset) == (True, True, False)
    validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, pq.read_table(asset.uri))
