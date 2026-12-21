"""Boundary tests for ``InterferencePsdAdapter``: spectrogram bins, binding, and gap policies."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from wsim.adapters import InterferencePsdAdapter
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    DataGapError,
    GapPolicy,
    SchemaValidationError,
    SemanticValidationError,
)

from .conftest import RawFiles

PSD_COLUMNS = [
    "node_id",
    "interface_id",
    "sim_time_s",
    "freq_hz",
    "psd_dbm_per_hz",
    "sample_source",
]
PSD_BINDING = BindingMap(
    raw_to_node_id={"SENSE-A": "monitor-a", "SENSE-B": "monitor-b"},
    raw_to_interface_id={"sense-rf": "rf0"},
    raw_time_origin_iso="2024-05-01T06:30:00Z",
)
HOLD_LAST = DataAlignmentPolicy(gap_policy=GapPolicy.HOLD_LAST)


def _bins(timestamp: float, node: str, low: float, high: float) -> list[dict[str, Any]]:
    return [
        {"timestamp": timestamp, "node_id": node, "freq_hz": 2.40e9, "psd_dbm_per_hz": low},
        {"timestamp": timestamp, "node_id": node, "freq_hz": 2.42e9, "psd_dbm_per_hz": high},
    ]


# Two sensing nodes, two frequency bins, one sample per second; rows are deliberately shuffled.
PSD_ROWS: list[dict[str, Any]] = [
    *_bins(1, "SENSE-A", -101.0, -98.5),
    *_bins(0, "SENSE-B", -95.0, -96.0),
    *_bins(1, "SENSE-B", -95.5, -96.5),
    *_bins(0, "SENSE-A", -100.0, -99.0),
]


def _convert(
    raw_uri: str,
    out_dir: Path,
    *,
    policy: DataAlignmentPolicy = HOLD_LAST,
    binding: BindingMap = PSD_BINDING,
) -> CollectedDataAsset:
    return InterferencePsdAdapter().convert(raw_uri, "noise-floor", "1", binding, policy, out_dir)


def _rows(asset: CollectedDataAsset) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = pq.read_table(asset.uri).to_pylist()
    return rows


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------


def test_spectrogram_is_bound_ordered_and_written_in_long_form(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = _convert(raw.csv("psd", PSD_ROWS), tmp_path / "out")

    assert asset.kind is DataAssetKind.INTERFERENCE_PSD
    assert asset.sha256 == hashlib.sha256(Path(asset.uri).read_bytes()).hexdigest()
    table = pq.read_table(asset.uri)
    assert table.column_names == PSD_COLUMNS
    assert [
        (row["node_id"], row["sim_time_s"], row["freq_hz"], row["psd_dbm_per_hz"])
        for row in _rows(asset)
    ] == [
        ("monitor-a", 0.0, 2.40e9, -100.0),
        ("monitor-a", 0.0, 2.42e9, -99.0),
        ("monitor-a", 1.0, 2.40e9, -101.0),
        ("monitor-a", 1.0, 2.42e9, -98.5),
        ("monitor-b", 0.0, 2.40e9, -95.0),
        ("monitor-b", 0.0, 2.42e9, -96.0),
        ("monitor-b", 1.0, 2.40e9, -95.5),
        ("monitor-b", 1.0, 2.42e9, -96.5),
    ]
    assert {row["sample_source"] for row in _rows(asset)} == {"measured"}
    assert asset.unit_map == {
        "sim_time_s": "s",
        "freq_hz": "Hz",
        "psd_dbm_per_hz": "dBm/Hz",
    }


def test_capability_flags_are_false_for_an_interference_spectrogram(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = _convert(raw.csv("psd", PSD_ROWS), tmp_path / "out")

    assert not asset.has_reference_signal_power_s
    assert not asset.has_noise_plus_interference
    assert not asset.has_full_psd


def test_same_spectrogram_yields_the_same_digest_in_every_raw_format(
    raw: RawFiles, tmp_path: Path
) -> None:
    digests = {
        fmt: _convert(getattr(raw, fmt)("psd", PSD_ROWS), tmp_path / fmt).sha256
        for fmt in ("csv", "json", "parquet")
    }

    assert len(set(digests.values())) == 1, digests


def test_sensing_interfaces_are_bound_through_the_binding_map(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = [{**row, "interface_id": "sense-rf"} for row in PSD_ROWS]

    asset = _convert(raw.csv("psd", rows), tmp_path / "out")

    assert {row["interface_id"] for row in _rows(asset)} == {"rf0"}


def test_epoch_offset_and_unmapped_ids_behave_as_for_other_kinds(
    raw: RawFiles, tmp_path: Path
) -> None:
    shifted = _convert(
        raw.csv("psd", PSD_ROWS), tmp_path / "out", policy=DataAlignmentPolicy(epoch_offset_s=5.0)
    )
    assert {row["sim_time_s"] for row in _rows(shifted)} == {5.0, 6.0}

    with pytest.raises(SemanticValidationError, match="SENSE-B"):
        _convert(
            raw.csv("psd", PSD_ROWS),
            tmp_path / "out2",
            binding=PSD_BINDING.model_copy(update={"raw_to_node_id": {"SENSE-A": "monitor-a"}}),
        )


# ---------------------------------------------------------------------------
# raw-schema enforcement
# ---------------------------------------------------------------------------


def test_a_node_must_report_the_same_frequency_bins_at_every_sample(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = [*_bins(0, "SENSE-A", -100.0, -99.0), *_bins(0, "SENSE-B", -95.0, -96.0)]
    rows[0]["freq_hz"] = 2.44e9  # SENSE-A now disagrees with itself across timestamps
    rows += [*_bins(1, "SENSE-A", -100.0, -99.0), *_bins(1, "SENSE-B", -95.5, -96.5)]

    with pytest.raises(SchemaValidationError, match="monitor-a") as excinfo:
        _convert(raw.csv("psd", rows), tmp_path / "out")

    assert excinfo.value.details["column"] == "freq_hz"


def test_missing_psd_values_and_non_physical_frequencies_are_rejected(
    raw: RawFiles, tmp_path: Path
) -> None:
    blank = [dict(row) for row in PSD_ROWS]
    blank[0]["psd_dbm_per_hz"] = None
    with pytest.raises(SchemaValidationError, match="psd_dbm_per_hz"):
        _convert(raw.csv("psd", blank), tmp_path / "out")

    negative = [dict(row) for row in PSD_ROWS]
    negative[1]["freq_hz"] = -2.4e9
    with pytest.raises(SchemaValidationError, match="freq_hz"):
        _convert(raw.csv("psd", negative), tmp_path / "out")


@pytest.mark.parametrize("column", ["timestamp", "node_id", "freq_hz", "psd_dbm_per_hz"])
def test_missing_required_column_is_rejected(raw: RawFiles, tmp_path: Path, column: str) -> None:
    rows = [{key: value for key, value in row.items() if key != column} for row in PSD_ROWS]
    with pytest.raises(SchemaValidationError) as excinfo:
        _convert(raw.csv("psd", rows), tmp_path / "out")
    assert excinfo.value.details["missing_columns"] == [column]


# ---------------------------------------------------------------------------
# gap policies
# ---------------------------------------------------------------------------


def _gappy_rows() -> list[dict[str, Any]]:
    # SENSE-A is missing its whole sample at t = 2; SENSE-B is complete.
    return [
        *_bins(0, "SENSE-A", -100.0, -99.0),
        *_bins(1, "SENSE-A", -101.0, -98.5),
        *_bins(3, "SENSE-A", -97.0, -97.5),
        *_bins(0, "SENSE-B", -95.0, -96.0),
        *_bins(1, "SENSE-B", -95.5, -96.5),
        *_bins(2, "SENSE-B", -94.0, -95.0),
        *_bins(3, "SENSE-B", -94.5, -95.5),
    ]


def test_fail_fast_rejects_a_missing_spectrogram_sample(raw: RawFiles, tmp_path: Path) -> None:
    with pytest.raises(DataGapError) as excinfo:
        _convert(raw.csv("psd", _gappy_rows()), tmp_path / "out", policy=DataAlignmentPolicy())
    assert excinfo.value.details["series_id"] == "monitor-a"


def test_hold_last_repeats_every_frequency_bin_of_the_previous_sample(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = _convert(raw.csv("psd", _gappy_rows()), tmp_path / "out")

    held = [row for row in _rows(asset) if row["sample_source"] == "hold_last"]
    assert [(row["sim_time_s"], row["freq_hz"], row["psd_dbm_per_hz"]) for row in held] == [
        (2.0, 2.40e9, -101.0),
        (2.0, 2.42e9, -98.5),
    ]
    # 7 measured samples x 2 bins, plus the 2 repeated bins at t = 2.
    assert len(_rows(asset)) == 16


@pytest.mark.parametrize(
    ("policy", "inserted_source"),
    [(GapPolicy.MARK_UNAVAILABLE, "unavailable"), (GapPolicy.FALLBACK_MODEL, "fallback_model")],
)
def test_absent_spectrogram_samples_keep_their_bins_without_a_measurement(
    raw: RawFiles, tmp_path: Path, policy: GapPolicy, inserted_source: str
) -> None:
    asset = _convert(
        raw.csv("psd", _gappy_rows()),
        tmp_path / "out",
        policy=DataAlignmentPolicy(gap_policy=policy),
    )

    absent = [row for row in _rows(asset) if row["sample_source"] == inserted_source]
    assert [
        (row["node_id"], row["sim_time_s"], row["freq_hz"], row["psd_dbm_per_hz"]) for row in absent
    ] == [
        ("monitor-a", 2.0, 2.40e9, None),
        ("monitor-a", 2.0, 2.42e9, None),
    ]
    measured = [row for row in _rows(asset) if row["sample_source"] == "measured"]
    assert len(measured) == 14 and all(row["psd_dbm_per_hz"] is not None for row in measured)
