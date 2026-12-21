"""Boundary tests for ``PerBlerTableAdapter``: probabilities, lookup range, and clamping."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from wsim.adapters import PerBlerTableAdapter
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    OutOfRangeError,
    OutOfRangePolicy,
    ResampleRule,
    SchemaValidationError,
)
from wsim.store.parquet import read_canonical_parquet

from .conftest import RawFiles

PER_COLUMNS = ["mcs", "snr_db", "per", "sample_source"]
FAIL_FAST = DataAlignmentPolicy()
CLAMP = DataAlignmentPolicy(out_of_range_policy=OutOfRangePolicy.CLAMP_UNSCALED)


def _cells(points: list[tuple[int, float, float]], column: str = "per") -> list[dict[str, Any]]:
    return [{"mcs": mcs, "snr_db": snr, column: per} for mcs, snr, per in points]


def _convert(
    raw_uri: str, out_dir: Path, *, policy: DataAlignmentPolicy = FAIL_FAST
) -> CollectedDataAsset:
    return PerBlerTableAdapter().convert(raw_uri, "per-table", "1", BindingMap(), policy, out_dir)


def _rows(asset: CollectedDataAsset) -> list[tuple[int, float, float, str]]:
    rows: list[dict[str, Any]] = pq.read_table(asset.uri).to_pylist()
    return [(row["mcs"], row["snr_db"], row["per"], row["sample_source"]) for row in rows]


def _audit(asset: CollectedDataAsset) -> dict[str, Any]:
    _, metadata = read_canonical_parquet(Path(asset.uri))
    audit: dict[str, Any] = json.loads(metadata["wsim.audit_json"])
    return audit


def _per_at(asset: CollectedDataAsset, mcs: int, snr_db: float) -> float:
    return next(row[2] for row in _rows(asset) if row[0] == mcs and row[1] == snr_db)


# A complete table: both MCS indices share the SNR grid.
RECTANGULAR = [
    (2, 5.0, 0.40),
    (0, 0.0, 1.00),
    (2, 0.0, 1.00),
    (0, 10.0, 0.05),
    (2, 10.0, 0.10),
    (0, 5.0, 0.50),
]


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------


def test_complete_table_becomes_a_sorted_canonical_grid(raw: RawFiles, tmp_path: Path) -> None:
    asset = _convert(raw.csv("per", _cells(RECTANGULAR)), tmp_path / "out")

    assert asset.kind is DataAssetKind.PER_BLER_TABLE
    assert asset.sha256 == hashlib.sha256(Path(asset.uri).read_bytes()).hexdigest()
    assert pq.read_table(asset.uri).column_names == PER_COLUMNS
    assert _rows(asset) == [
        (0, 0.0, 1.00, "measured"),
        (0, 5.0, 0.50, "measured"),
        (0, 10.0, 0.05, "measured"),
        (2, 0.0, 1.00, "measured"),
        (2, 5.0, 0.40, "measured"),
        (2, 10.0, 0.10, "measured"),
    ]
    assert asset.unit_map == {"snr_db": "dB", "per": "dimensionless"}
    assert _audit(asset)["interpolated_cells"] == 0
    assert _audit(asset)["clamped_probability_cells"] == 0
    assert _audit(asset)["clamped_lookup_cells"] == 0


def test_capability_flags_are_false_for_a_per_table(raw: RawFiles, tmp_path: Path) -> None:
    asset = _convert(raw.csv("per", _cells(RECTANGULAR)), tmp_path / "out")
    assert not asset.has_reference_signal_power_s
    assert not asset.has_noise_plus_interference
    assert not asset.has_full_psd


def test_same_table_yields_the_same_digest_in_every_raw_format(
    raw: RawFiles, tmp_path: Path
) -> None:
    digests = {
        fmt: _convert(getattr(raw, fmt)("per", _cells(RECTANGULAR)), tmp_path / fmt).sha256
        for fmt in ("csv", "json", "parquet")
    }

    assert len(set(digests.values())) == 1, digests


def test_a_bler_column_is_read_as_the_error_probability(raw: RawFiles, tmp_path: Path) -> None:
    asset = _convert(raw.csv("per", _cells(RECTANGULAR, column="bler")), tmp_path / "out")

    assert _per_at(asset, 0, 5.0) == 0.50
    assert _audit(asset)["raw_probability_column"] == "bler"
    assert "bler" in asset.source_note


def test_identical_duplicate_cells_are_collapsed(raw: RawFiles, tmp_path: Path) -> None:
    rows = _cells(RECTANGULAR)
    asset = _convert(raw.csv("per", rows + rows[:2]), tmp_path / "out")
    assert len(_rows(asset)) == 6


# ---------------------------------------------------------------------------
# invalid probabilities
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("probability", [1.5, -0.1, 12.0])
def test_an_invalid_probability_fails_fast(
    raw: RawFiles, tmp_path: Path, probability: float
) -> None:
    rows = _cells([*RECTANGULAR, (0, 7.5, probability)])

    with pytest.raises(OutOfRangeError) as excinfo:
        _convert(raw.csv("per", rows), tmp_path / "out")

    assert excinfo.value.http_status == 422
    assert excinfo.value.details["mcs"] == 0
    assert excinfo.value.details["per"] == probability
    assert excinfo.value.details["reason"] == "probability_out_of_range"
    assert not (tmp_path / "out").exists()


def test_clamp_unscaled_clamps_invalid_probabilities_and_records_every_one(
    raw: RawFiles, tmp_path: Path
) -> None:
    # MCS 0 covers 0, 5, 10 dB; the two invalid cells sit inside that range.
    rows = _cells([*RECTANGULAR, (0, 2.5, 1.5), (0, 7.5, -0.1)])

    asset = _convert(raw.csv("per", rows), tmp_path / "out", policy=CLAMP)

    assert _rows(asset)[:5] == [
        (0, 0.0, 1.00, "measured"),
        (0, 2.5, 1.00, "clamped"),
        (0, 5.0, 0.50, "measured"),
        (0, 7.5, 0.00, "clamped"),
        (0, 10.0, 0.05, "measured"),
    ]
    audit = _audit(asset)
    assert audit["clamped_probability_cells"] == 2
    assert audit["out_of_range_policy"] == "clamp_unscaled"
    assert "clamp_unscaled" in asset.source_note
    assert all(0.0 <= row[2] <= 1.0 for row in _rows(asset))


# ---------------------------------------------------------------------------
# lookups beyond the measured range
# ---------------------------------------------------------------------------

# MCS 0 is measured from 0 dB, MCS 2 only from 5 dB: the canonical grid needs MCS 2 at 0 dB.
RAGGED = [
    (0, 0.0, 1.00),
    (0, 5.0, 0.50),
    (0, 10.0, 0.05),
    (2, 5.0, 0.40),
    (2, 10.0, 0.10),
]


def test_a_lookup_beyond_the_measured_range_fails_fast(raw: RawFiles, tmp_path: Path) -> None:
    with pytest.raises(OutOfRangeError) as excinfo:
        _convert(raw.csv("per", _cells(RAGGED)), tmp_path / "out")

    assert excinfo.value.http_status == 422
    assert excinfo.value.details["mcs"] == 2
    assert excinfo.value.details["snr_db"] == 0.0
    assert excinfo.value.details["measured_snr_range_db"] == [5.0, 10.0]
    assert excinfo.value.details["reason"] == "lookup_out_of_range"


def test_clamp_unscaled_takes_the_nearest_measured_value_and_flags_the_cell(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = _convert(raw.csv("per", _cells(RAGGED)), tmp_path / "out", policy=CLAMP)

    assert _rows(asset)[3] == (2, 0.0, 0.40, "clamped")
    audit = _audit(asset)
    assert audit["clamped_lookup_cells"] == 1
    assert audit["interpolated_cells"] == 0


# ---------------------------------------------------------------------------
# lookups between measured points
# ---------------------------------------------------------------------------

# MCS 1 is measured only at 0 dB and 3 dB; MCS 0 fills in 1 dB and 2 dB.
SPARSE = [
    (0, 0.0, 1.00),
    (0, 1.0, 0.90),
    (0, 2.0, 0.70),
    (0, 3.0, 0.40),
    (1, 0.0, 1.00),
    (1, 3.0, 0.10),
]


@pytest.mark.parametrize(
    ("resample", "expected"),
    [
        (ResampleRule.LINEAR, [1.0, 0.70, 0.40, 0.10]),
        (ResampleRule.STEP_HOLD, [1.0, 1.00, 1.00, 0.10]),
        (ResampleRule.NEAREST, [1.0, 1.00, 0.10, 0.10]),
    ],
    ids=["linear", "step_hold", "nearest"],
)
def test_interior_cells_follow_the_resample_rule(
    raw: RawFiles, tmp_path: Path, resample: ResampleRule, expected: list[float]
) -> None:
    policy = DataAlignmentPolicy(resample=resample)

    asset = _convert(raw.csv("per", _cells(SPARSE)), tmp_path / "out", policy=policy)

    mcs1 = [row for row in _rows(asset) if row[0] == 1]
    assert [row[2] for row in mcs1] == expected
    assert [row[3] for row in mcs1] == ["measured", "interpolated", "interpolated", "measured"]
    assert _audit(asset)["interpolated_cells"] == 2
    assert _audit(asset)["resample"] == resample.value


# ---------------------------------------------------------------------------
# raw-schema enforcement
# ---------------------------------------------------------------------------


def test_conflicting_duplicate_cells_are_rejected(raw: RawFiles, tmp_path: Path) -> None:
    rows = _cells([*RECTANGULAR, (0, 5.0, 0.90)])
    with pytest.raises(SchemaValidationError, match="duplicate"):
        _convert(raw.csv("per", rows), tmp_path / "out")


@pytest.mark.parametrize(
    ("bad", "column"),
    [
        ((-1, 0.0, 1.0), "mcs"),
        ((0.5, 0.0, 1.0), "mcs"),
        ((0, None, 1.0), "snr_db"),
        ((0, 0.0, None), "per"),
    ],
    ids=["negative_mcs", "fractional_mcs", "missing_snr", "missing_per"],
)
def test_invalid_axes_and_missing_values_are_rejected(
    raw: RawFiles, tmp_path: Path, bad: tuple[Any, Any, Any], column: str
) -> None:
    with pytest.raises(SchemaValidationError, match=column):
        _convert(raw.json("per", _cells([*RECTANGULAR, bad])), tmp_path / "out")


@pytest.mark.parametrize("missing", ["mcs", "snr_db", "per"])
def test_missing_required_column_is_rejected(raw: RawFiles, tmp_path: Path, missing: str) -> None:
    rows = [
        {key: value for key, value in row.items() if key != missing} for row in _cells(RECTANGULAR)
    ]
    with pytest.raises(SchemaValidationError) as excinfo:
        _convert(raw.csv("per", rows), tmp_path / "out")
    assert excinfo.value.details["missing_columns"] == [missing]


def test_a_table_without_a_probability_column_is_rejected(raw: RawFiles, tmp_path: Path) -> None:
    rows = [{"mcs": 0, "snr_db": 0.0, "throughput": 1.0}]
    with pytest.raises(SchemaValidationError, match="per"):
        _convert(raw.csv("per", rows), tmp_path / "out")


def test_a_per_table_does_not_depend_on_timestamps_or_node_ids(
    raw: RawFiles, tmp_path: Path
) -> None:
    # The default policy (FAIL_FAST for gaps) is irrelevant: a lookup table has no time axis.
    asset = _convert(raw.json("per", _cells(RECTANGULAR)), tmp_path / "out")
    assert len(_rows(asset)) == 6
