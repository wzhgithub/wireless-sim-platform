"""Boundary tests for ``TrajectoryAttitudeAdapter``: binding, epoch alignment, and gap policies."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from wsim.adapters import TrajectoryAttitudeAdapter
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
from wsim.store.parquet import read_canonical_parquet

from .conftest import RawFiles

TRAJECTORY_COLUMNS = [
    "node_id",
    "sim_time_s",
    "x_m",
    "y_m",
    "z_m",
    "yaw_deg",
    "pitch_deg",
    "roll_deg",
    "sample_source",
]

# timestamp, raw device, position, attitude. DEV-7 samples t = 0, 1, 3 (a gap at t = 2).
TRAJECTORY_ROWS: list[dict[str, Any]] = [
    {
        "timestamp": 0,
        "node_id": "DEV-7",
        "x_m": 1.0,
        "y_m": 2.0,
        "z_m": 0.0,
        "yaw_deg": 10,
        "pitch_deg": 0,
        "roll_deg": 0,
    },
    {
        "timestamp": 1,
        "node_id": "DEV-7",
        "x_m": 1.5,
        "y_m": 2.0,
        "z_m": 0.0,
        "yaw_deg": 12,
        "pitch_deg": 0,
        "roll_deg": 0,
    },
    {
        "timestamp": 3,
        "node_id": "DEV-7",
        "x_m": 2.5,
        "y_m": 2.0,
        "z_m": 0.0,
        "yaw_deg": 14,
        "pitch_deg": 0,
        "roll_deg": 0,
    },
    {
        "timestamp": 0,
        "node_id": "DEV-9",
        "x_m": 5.0,
        "y_m": 5.0,
        "z_m": 1.0,
        "yaw_deg": 0,
        "pitch_deg": 5,
        "roll_deg": 0,
    },
    {
        "timestamp": 1,
        "node_id": "DEV-9",
        "x_m": 5.5,
        "y_m": 5.0,
        "z_m": 1.0,
        "yaw_deg": 0,
        "pitch_deg": 5,
        "roll_deg": 0,
    },
    {
        "timestamp": 3,
        "node_id": "DEV-9",
        "x_m": 6.5,
        "y_m": 5.0,
        "z_m": 1.0,
        "yaw_deg": 0,
        "pitch_deg": 5,
        "roll_deg": 0,
    },
]

BINDING = BindingMap(
    raw_to_node_id={"DEV-7": "n7", "DEV-9": "n9"},
    raw_time_origin_iso="2024-05-01T06:30:00Z",
)
HOLD_LAST = DataAlignmentPolicy(gap_policy=GapPolicy.HOLD_LAST)


def _convert(
    raw_uri: str,
    out_dir: Path,
    *,
    policy: DataAlignmentPolicy = HOLD_LAST,
    binding: BindingMap = BINDING,
) -> CollectedDataAsset:
    return TrajectoryAttitudeAdapter().convert(raw_uri, "traj", "1", binding, policy, out_dir)


def _metadata(asset: CollectedDataAsset) -> dict[str, Any]:
    """The audit record the adapter stores inside the canonical Parquet file."""
    _, metadata = read_canonical_parquet(Path(asset.uri))
    audit: dict[str, Any] = json.loads(metadata["wsim.audit_json"])
    return audit


def _rows(asset: CollectedDataAsset) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = pq.read_table(asset.uri).to_pylist()
    return rows


# ---------------------------------------------------------------------------
# happy path
# ---------------------------------------------------------------------------


def test_csv_trace_is_bound_aligned_and_written_as_canonical_parquet(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = _convert(
        raw.csv("traj", TRAJECTORY_ROWS),
        tmp_path / "out",
        policy=DataAlignmentPolicy(epoch_offset_s=10.0, gap_policy=GapPolicy.HOLD_LAST),
    )

    assert asset.asset_id == "traj" and asset.version == "1"
    assert asset.kind is DataAssetKind.TRAJECTORY_ATTITUDE
    assert asset.sha256 == hashlib.sha256(Path(asset.uri).read_bytes()).hexdigest()
    table = pq.read_table(asset.uri)
    assert table.column_names == TRAJECTORY_COLUMNS
    rows = table.to_pylist()
    # Raw device ids became canonical node ids and every timestamp moved by the epoch offset.
    assert [(row["node_id"], row["sim_time_s"]) for row in rows] == [
        ("n7", 10.0),
        ("n7", 11.0),
        ("n7", 12.0),
        ("n7", 13.0),
        ("n9", 10.0),
        ("n9", 11.0),
        ("n9", 12.0),
        ("n9", 13.0),
    ]
    assert [row["x_m"] for row in rows] == [1.0, 1.5, 1.5, 2.5, 5.0, 5.5, 5.5, 6.5]
    assert (rows[0]["yaw_deg"], rows[0]["pitch_deg"], rows[0]["roll_deg"]) == (10.0, 0.0, 0.0)
    assert asset.unit_map == {
        "sim_time_s": "s",
        "x_m": "m",
        "y_m": "m",
        "z_m": "m",
        "yaw_deg": "deg",
        "pitch_deg": "deg",
        "roll_deg": "deg",
    }
    assert "hold_last" in asset.source_note


def test_gap_audit_is_recorded_inside_the_asset_file(raw: RawFiles, tmp_path: Path) -> None:
    asset = _convert(raw.csv("traj", TRAJECTORY_ROWS), tmp_path / "out")

    audit = _metadata(asset)
    assert audit["gap_count"] == 2
    assert audit["inserted_samples"] == {"hold_last": 2, "unavailable": 0, "fallback_model": 0}
    assert {(gap["series_id"], gap["missing_samples"]) for gap in audit["gaps"]} == {
        ("n7", 1),
        ("n9", 1),
    }
    assert audit["dropped_before_epoch"] == 0


def test_binding_and_policy_travel_with_the_asset(raw: RawFiles, tmp_path: Path) -> None:
    policy = DataAlignmentPolicy(epoch_offset_s=4.0, gap_policy=GapPolicy.HOLD_LAST)
    asset = _convert(raw.csv("traj", TRAJECTORY_ROWS), tmp_path / "out", policy=policy)

    _, file_metadata = read_canonical_parquet(Path(asset.uri))
    assert file_metadata["wsim.asset_kind"] == "trajectory_attitude"
    assert file_metadata["wsim.asset_schema_version"] == "1.0"
    assert json.loads(file_metadata["wsim.binding_map_json"]) == BINDING.model_dump(mode="json")
    assert json.loads(file_metadata["wsim.alignment_policy_json"]) == policy.model_dump(mode="json")


def test_canonical_bytes_depend_only_on_content_not_on_format_or_row_order(
    raw: RawFiles, tmp_path: Path
) -> None:
    contiguous = [dict(row) for row in TRAJECTORY_ROWS]
    contiguous[2]["timestamp"] = 2  # close the gap so that no gap policy applies
    contiguous[5]["timestamp"] = 2
    policy = DataAlignmentPolicy()  # FAIL_FAST accepts the contiguous trace

    digests = {
        "csv": _convert(raw.csv("traj", contiguous), tmp_path / "a", policy=policy).sha256,
        "json": _convert(raw.json("traj", contiguous), tmp_path / "b", policy=policy).sha256,
        "parquet": _convert(raw.parquet("traj", contiguous), tmp_path / "c", policy=policy).sha256,
        "shuffled": _convert(
            raw.json("traj", list(reversed(contiguous))), tmp_path / "d", policy=policy
        ).sha256,
    }

    assert len(set(digests.values())) == 1, digests


def test_attitude_columns_are_optional(raw: RawFiles, tmp_path: Path) -> None:
    without_attitude = [
        {key: value for key, value in row.items() if "deg" not in key} for row in TRAJECTORY_ROWS
    ]

    asset = _convert(
        raw.csv("traj", without_attitude),
        tmp_path / "out",
        policy=DataAlignmentPolicy(gap_policy=GapPolicy.MARK_UNAVAILABLE),
    )

    rows = _rows(asset)
    assert all(row["yaw_deg"] is None for row in rows)
    measured = [row for row in rows if row["sample_source"] == "measured"]
    assert len(measured) == 6 and all(row["x_m"] is not None for row in measured)
    assert sum(row["sample_source"] == "unavailable" for row in rows) == 2


def test_capability_flags_are_false_for_a_trajectory(raw: RawFiles, tmp_path: Path) -> None:
    asset = _convert(raw.csv("traj", TRAJECTORY_ROWS), tmp_path / "out")

    assert not asset.has_reference_signal_power_s
    assert not asset.has_noise_plus_interference
    assert not asset.has_full_psd


# ---------------------------------------------------------------------------
# epoch alignment
# ---------------------------------------------------------------------------


def test_iso_timestamps_are_placed_against_the_raw_time_origin(
    raw: RawFiles, tmp_path: Path
) -> None:
    iso_rows = [
        {
            "timestamp": "2024-05-01T06:30:05Z",
            "node_id": "DEV-7",
            "x_m": 1.0,
            "y_m": 0.0,
            "z_m": 0.0,
        },
        {
            "timestamp": "2024-05-01T06:30:06Z",
            "node_id": "DEV-7",
            "x_m": 2.0,
            "y_m": 0.0,
            "z_m": 0.0,
        },
        {
            "timestamp": "2024-05-01T06:30:08Z",
            "node_id": "DEV-7",
            "x_m": 3.0,
            "y_m": 0.0,
            "z_m": 0.0,
        },
    ]
    origin = BINDING.model_copy(update={"raw_time_origin_iso": "2024-05-01T06:30:00Z"})

    asset = _convert(
        raw.csv("traj", iso_rows),
        tmp_path / "out",
        policy=DataAlignmentPolicy(epoch_offset_s=100.0, gap_policy=GapPolicy.MARK_UNAVAILABLE),
        binding=origin,
    )

    # Raw +5 s, +6 s, +8 s sit at 105, 106, 108 on the simulation clock; +7 s is missing.
    assert [(row["sim_time_s"], row["sample_source"]) for row in _rows(asset)] == [
        (105.0, "measured"),
        (106.0, "measured"),
        (107.0, "unavailable"),
        (108.0, "measured"),
    ]


def test_iso_timestamps_without_a_raw_time_origin_are_rejected(
    raw: RawFiles, tmp_path: Path
) -> None:
    iso_rows = [
        {
            "timestamp": "2024-05-01T06:30:05Z",
            "node_id": "DEV-7",
            "x_m": 1.0,
            "y_m": 0.0,
            "z_m": 0.0,
        }
    ]
    with pytest.raises(SemanticValidationError, match="raw_time_origin_iso"):
        _convert(
            raw.csv("traj", iso_rows),
            tmp_path / "out",
            binding=BINDING.model_copy(update={"raw_time_origin_iso": ""}),
        )


def test_a_malformed_raw_time_origin_is_rejected(raw: RawFiles, tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError, match="raw_time_origin_iso"):
        _convert(
            raw.csv("traj", TRAJECTORY_ROWS),
            tmp_path / "out",
            binding=BINDING.model_copy(update={"raw_time_origin_iso": "yesterday morning"}),
        )


def test_samples_before_the_simulation_epoch_are_dropped(raw: RawFiles, tmp_path: Path) -> None:
    rows = [
        {"timestamp": index, "node_id": "DEV-7", "x_m": float(index), "y_m": 0.0, "z_m": 0.0}
        for index in range(3)
    ]

    asset = _convert(
        raw.csv("traj", rows), tmp_path / "out", policy=DataAlignmentPolicy(epoch_offset_s=-1.0)
    )

    assert [(row["sim_time_s"], row["x_m"]) for row in _rows(asset)] == [(0.0, 1.0), (1.0, 2.0)]
    assert _metadata(asset)["dropped_before_epoch"] == 1

    with pytest.raises(SemanticValidationError, match="epoch"):
        _convert(
            raw.csv("traj", rows),
            tmp_path / "out2",
            policy=DataAlignmentPolicy(epoch_offset_s=-10.0),
        )


# ---------------------------------------------------------------------------
# gap policies
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("policy", "inserted_source"),
    [
        (GapPolicy.MARK_UNAVAILABLE, "unavailable"),
        (GapPolicy.FALLBACK_MODEL, "fallback_model"),
    ],
)
def test_absent_gap_policies_insert_explicitly_unavailable_samples(
    raw: RawFiles, tmp_path: Path, policy: GapPolicy, inserted_source: str
) -> None:
    asset = _convert(
        raw.csv("traj", TRAJECTORY_ROWS),
        tmp_path / "out",
        policy=DataAlignmentPolicy(gap_policy=policy),
    )

    inserted = [row for row in _rows(asset) if row["sample_source"] == inserted_source]
    assert [(row["node_id"], row["sim_time_s"]) for row in inserted] == [("n7", 2.0), ("n9", 2.0)]
    assert {row[key] for row in inserted for key in ("x_m", "y_m", "z_m", "yaw_deg")} == {None}
    audit = _metadata(asset)
    assert audit["inserted_samples"][inserted_source] == 2
    assert sum(audit["inserted_samples"].values()) == 2
    assert audit["gap_count"] == 2
    assert inserted_source in asset.source_note


def test_fail_fast_rejects_a_missing_timestamp_beyond_the_expected_cadence(
    raw: RawFiles, tmp_path: Path
) -> None:
    with pytest.raises(DataGapError) as excinfo:
        _convert(raw.csv("traj", TRAJECTORY_ROWS), tmp_path / "out", policy=DataAlignmentPolicy())

    assert excinfo.value.http_status == 422
    details = excinfo.value.details
    assert details["series_id"] == "n7"
    assert (details["gap_start_s"], details["gap_end_s"]) == (1.0, 3.0)
    assert (details["missing_samples"], details["cadence_s"]) == (1, 1.0)


def test_sampling_jitter_is_not_a_gap(raw: RawFiles, tmp_path: Path) -> None:
    jittered = [dict(row) for row in TRAJECTORY_ROWS]
    for row in jittered:
        row["timestamp"] = {0: 0.0, 1: 1.03, 3: 2.0}[row["timestamp"]]

    asset = _convert(raw.csv("traj", jittered), tmp_path / "out", policy=DataAlignmentPolicy())

    assert [row["sim_time_s"] for row in _rows(asset)] == [0.0, 1.03, 2.0, 0.0, 1.03, 2.0]
    assert {row["sample_source"] for row in _rows(asset)} == {"measured"}


def test_missing_samples_are_counted_from_the_expected_cadence(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = [
        {"timestamp": 0.0, "node_id": "DEV-7", "x_m": 1.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 0.5, "node_id": "DEV-7", "x_m": 2.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 2.5, "node_id": "DEV-7", "x_m": 3.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 3.0, "node_id": "DEV-7", "x_m": 4.0, "y_m": 0.0, "z_m": 0.0},
    ]

    asset = _convert(
        raw.csv("traj", rows),
        tmp_path / "out",
        policy=DataAlignmentPolicy(gap_policy=GapPolicy.MARK_UNAVAILABLE),
    )

    assert [row["sim_time_s"] for row in _rows(asset)] == [0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
    assert _metadata(asset)["gaps"] == [
        {
            "series_id": "n7",
            "gap_start_s": 0.5,
            "gap_end_s": 2.5,
            "missing_samples": 3,
            "cadence_s": 0.5,
        }
    ]


def test_the_expected_cadence_is_estimated_per_series(raw: RawFiles, tmp_path: Path) -> None:
    # DEV-7 samples at 1 Hz with a gap at t = 2; DEV-9 samples the same span at 0.5 Hz.
    # DEV-9's slower rate is its own cadence, not a pile of gaps.
    rows = [
        {"timestamp": 0.0, "node_id": "DEV-7", "x_m": 1.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 1.0, "node_id": "DEV-7", "x_m": 2.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 3.0, "node_id": "DEV-7", "x_m": 4.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 0.0, "node_id": "DEV-9", "x_m": 9.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 2.0, "node_id": "DEV-9", "x_m": 9.5, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 4.0, "node_id": "DEV-9", "x_m": 9.9, "y_m": 0.0, "z_m": 0.0},
    ]

    asset = _convert(
        raw.csv("traj", rows),
        tmp_path / "out",
        policy=DataAlignmentPolicy(gap_policy=GapPolicy.MARK_UNAVAILABLE),
    )

    gaps = _metadata(asset)["gaps"]
    assert [(gap["series_id"], gap["missing_samples"], gap["cadence_s"]) for gap in gaps] == [
        ("n7", 1, 1.0)
    ]
    dev9 = [row for row in _rows(asset) if row["node_id"] == "n9"]
    assert [(row["sim_time_s"], row["sample_source"]) for row in dev9] == [
        (0.0, "measured"),
        (2.0, "measured"),
        (4.0, "measured"),
    ]


def test_a_two_sample_series_has_no_evidence_of_a_gap(raw: RawFiles, tmp_path: Path) -> None:
    # One interval defines the cadence of its own series; nothing marks it as a gap.
    rows = [
        {"timestamp": 0.0, "node_id": "DEV-7", "x_m": 1.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 30.0, "node_id": "DEV-7", "x_m": 2.0, "y_m": 0.0, "z_m": 0.0},
    ]

    asset = _convert(raw.csv("traj", rows), tmp_path / "out", policy=DataAlignmentPolicy())

    assert [(row["sim_time_s"], row["sample_source"]) for row in _rows(asset)] == [
        (0.0, "measured"),
        (30.0, "measured"),
    ]


def test_gap_filling_is_capped_so_a_bad_cadence_cannot_explode_the_asset(
    raw: RawFiles, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wsim.adapters import alignment

    monkeypatch.setattr(alignment, "MAX_INSERTED_SAMPLES", 3)
    rows = [
        {"timestamp": 0.0, "node_id": "DEV-7", "x_m": 1.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 0.1, "node_id": "DEV-7", "x_m": 2.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 0.2, "node_id": "DEV-7", "x_m": 3.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 60.0, "node_id": "DEV-7", "x_m": 4.0, "y_m": 0.0, "z_m": 0.0},
    ]

    with pytest.raises(DataGapError) as excinfo:
        _convert(
            raw.csv("traj", rows),
            tmp_path / "out",
            policy=DataAlignmentPolicy(gap_policy=GapPolicy.HOLD_LAST),
        )

    assert excinfo.value.details["limit"] == 3
    assert not (tmp_path / "out").exists()


def test_a_single_sample_series_has_no_interior_to_be_gapped(raw: RawFiles, tmp_path: Path) -> None:
    rows = [
        {"timestamp": 0, "node_id": "DEV-7", "x_m": 1.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 1, "node_id": "DEV-9", "x_m": 9.0, "y_m": 0.0, "z_m": 0.0},
    ]

    asset = _convert(raw.csv("traj", rows), tmp_path / "out", policy=DataAlignmentPolicy())

    assert sorted(row["node_id"] for row in _rows(asset)) == ["n7", "n9"]


# ---------------------------------------------------------------------------
# binding and raw-schema enforcement
# ---------------------------------------------------------------------------


def test_unmapped_raw_node_id_is_rejected(raw: RawFiles, tmp_path: Path) -> None:
    partial = BINDING.model_copy(update={"raw_to_node_id": {"DEV-7": "n7"}})

    with pytest.raises(SemanticValidationError) as excinfo:
        _convert(raw.csv("traj", TRAJECTORY_ROWS), tmp_path / "out", binding=partial)

    assert excinfo.value.http_status == 422
    assert excinfo.value.details["raw_id"] == "DEV-9"
    assert excinfo.value.details["binding_field"] == "raw_to_node_id"


def test_raw_ids_are_never_passed_through_implicitly(raw: RawFiles, tmp_path: Path) -> None:
    with pytest.raises(SemanticValidationError, match="raw_to_node_id"):
        _convert(raw.csv("traj", TRAJECTORY_ROWS), tmp_path / "out", binding=BindingMap())


@pytest.mark.parametrize("column", ["timestamp", "node_id", "x_m", "y_m", "z_m"])
def test_missing_required_column_is_rejected(raw: RawFiles, tmp_path: Path, column: str) -> None:
    rows = [{key: value for key, value in row.items() if key != column} for row in TRAJECTORY_ROWS]

    with pytest.raises(SchemaValidationError) as excinfo:
        _convert(raw.csv("traj", rows), tmp_path / "out")

    assert excinfo.value.http_status == 400
    assert excinfo.value.details["missing_columns"] == [column]


def test_unparseable_and_missing_positions_are_rejected(raw: RawFiles, tmp_path: Path) -> None:
    blank = [dict(row) for row in TRAJECTORY_ROWS]
    blank[1]["x_m"] = None
    with pytest.raises(SchemaValidationError, match="x_m"):
        _convert(raw.csv("traj", blank), tmp_path / "out")

    text = tmp_path / "traj.csv"
    text.write_text("timestamp,node_id,x_m,y_m,z_m\n0,DEV-7,not-a-number,0,0\n")
    with pytest.raises(SchemaValidationError, match="x_m"):
        _convert(str(text), tmp_path / "out2")


def test_conflicting_duplicate_timestamps_are_rejected(raw: RawFiles, tmp_path: Path) -> None:
    rows = [
        {"timestamp": 0, "node_id": "DEV-7", "x_m": 1.0, "y_m": 0.0, "z_m": 0.0},
        {"timestamp": 0, "node_id": "DEV-7", "x_m": 2.0, "y_m": 0.0, "z_m": 0.0},
    ]
    with pytest.raises(SchemaValidationError, match="duplicate"):
        _convert(raw.csv("traj", rows), tmp_path / "out")


def test_identical_duplicate_rows_are_collapsed(raw: RawFiles, tmp_path: Path) -> None:
    row = {"timestamp": 0, "node_id": "DEV-7", "x_m": 1.0, "y_m": 0.0, "z_m": 0.0}
    asset = _convert(raw.csv("traj", [row, dict(row)]), tmp_path / "out")
    assert len(_rows(asset)) == 1


@pytest.mark.parametrize("filename", ["traj.txt", "traj", "traj.xlsx"])
def test_unsupported_raw_format_is_rejected(raw: RawFiles, tmp_path: Path, filename: str) -> None:
    path = tmp_path / filename
    path.write_text("timestamp,node_id,x_m,y_m,z_m\n")
    with pytest.raises(SchemaValidationError, match="format"):
        _convert(str(path), tmp_path / "out")


def test_missing_raw_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError, match="not found"):
        _convert(str(tmp_path / "absent.csv"), tmp_path / "out")


def test_binding_targets_must_be_non_empty(raw: RawFiles, tmp_path: Path) -> None:
    empty_target = BINDING.model_copy(update={"raw_to_node_id": {"DEV-7": "", "DEV-9": "n9"}})
    with pytest.raises(SchemaValidationError, match="raw_to_node_id"):
        _convert(raw.csv("traj", TRAJECTORY_ROWS), tmp_path / "out", binding=empty_target)
