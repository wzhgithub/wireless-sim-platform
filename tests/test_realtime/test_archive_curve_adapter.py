"""``ARCHIVE_CURVE``: a curve archived from an earlier simulation or a field trial, turned into
one canonical asset and read back for a comparison."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from wsim.adapters import PerBlerTableAdapter, ingest_asset
from wsim.adapters.archive_curve import (
    ARCHIVE_CURVE_COLUMNS,
    ARCHIVE_CURVE_FORMAT,
    ARCHIVE_CURVE_SCHEMA_VERSION,
    ArchiveCurve,
    ArchiveCurveAdapter,
    read_archive_curve_parquet,
)
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    DataAdapterPlugin,
    DataAlignmentPolicy,
    DataAssetKind,
    SchemaValidationError,
)
from wsim.store import SqliteArtifactStore
from wsim.store.parquet import read_canonical_parquet

from .conftest import RawFiles

_ADAPTER_IS_DATA_ADAPTER: type[DataAdapterPlugin] = ArchiveCurveAdapter

METRICS = ("prb_utilization", "queue_depth_mb", "throughput_mbps")


def ns3_archive(windows: int) -> list[dict[str, Any]]:
    """A wide table: one row per statistics window, as an ns-3 run exports its queue model."""
    return [
        {
            "window_index": index,
            "queue_depth_mb": round(1.0 + (index % 7) * 0.5, 3),
            "throughput_mbps": round(12.0 - (index % 5) * 0.25, 3),
            "prb_utilization": round((index % 10) / 10, 3),
        }
        for index in range(windows)
    ]


def measured_walk(points: int) -> list[dict[str, Any]]:
    """A long table: one row per point of a measured reference curve."""
    return [
        {
            "sim_time_s": round(index * 0.1, 3),
            "series_id": "ue-042",
            "metric_name": "rsrp_dbm",
            "value": round(-80.0 + 3.0 * ((index % 9) - 4), 3),
            "unit": "dBm",
            "origin": "measured",
        }
        for index in range(points)
    ]


def convert(raw_uri: str, out_dir: Path) -> CollectedDataAsset:
    return ArchiveCurveAdapter().convert(
        raw_uri, "ns3-queue-250", "1", BindingMap(), DataAlignmentPolicy(), out_dir
    )


def points(rows: list[dict[str, Any]], metric: str) -> list[float]:
    return [row[metric] for row in rows]


# ---------------------------------------------------------------------------
# what an archive becomes
# ---------------------------------------------------------------------------


def test_an_ns3_archive_of_250_windows_becomes_one_curve_per_metric(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = convert(raw.csv("ns3-250", ns3_archive(250)), tmp_path / "out")

    assert asset.kind is DataAssetKind.ARCHIVE_CURVE
    assert (asset.asset_id, asset.version, asset.schema_version) == ("ns3-queue-250", "1", "1.0")
    assert asset.sha256 == hashlib.sha256(Path(asset.uri).read_bytes()).hexdigest()
    assert asset.unit_map == {"sim_time_s": "s"}
    assert not asset.has_reference_signal_power_s
    assert not asset.has_noise_plus_interference
    assert not asset.has_full_psd
    assert "archive_curve" in asset.source_note

    table, metadata = read_canonical_parquet(Path(asset.uri))
    assert table.column_names == list(ARCHIVE_CURVE_COLUMNS)
    assert (metadata["wsim.format"], metadata["wsim.schema_version"]) == (
        ARCHIVE_CURVE_FORMAT,
        ARCHIVE_CURVE_SCHEMA_VERSION,
    )
    assert metadata["wsim.asset_kind"] == "archive_curve"
    # One row per point of every curve, sorted by series, by metric and by time.
    assert table.num_rows == 750
    assert table.column("series_id").to_pylist() == ["default"] * 750
    assert table.column("metric_name").to_pylist() == [
        name for name in sorted(METRICS) for _ in range(250)
    ]
    assert table.column("window_index").to_pylist()[:250] == list(range(250))
    assert table.column("window_index").to_pylist()[249:251] == [249, 0]
    assert table.column("sim_time_s").to_pylist() == [None] * 750
    assert table.column("unit").to_pylist() == [None] * 750


def test_a_measured_reference_curve_keeps_its_series_its_unit_and_where_it_came_from(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = convert(raw.json("walk-600", measured_walk(600)), tmp_path / "out")

    table, _ = read_canonical_parquet(Path(asset.uri))
    assert table.num_rows == 600
    assert table.column("series_id").to_pylist() == ["ue-042"] * 600
    assert table.column("metric_name").to_pylist() == ["rsrp_dbm"] * 600
    assert table.column("window_index").to_pylist() == [None] * 600
    assert table.column("sim_time_s").to_pylist()[:3] == [0.0, 0.1, 0.2]
    assert set(table.column("unit").to_pylist()) == {"dBm"}
    assert set(table.column("origin").to_pylist()) == {"measured"}
    assert table.column("value").to_pylist()[:3] == points(measured_walk(600), "value")[:3]


def test_a_long_table_may_give_several_series_and_several_metrics(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = [
        {"window_index": window, "series_id": series, "metric_name": metric, "value": float(window)}
        for series in ("ue-007", "ue-042")
        for metric in ("sinr_db", "rsrp_dbm")
        for window in range(3)
    ]

    asset = convert(raw.csv("many", rows), tmp_path / "out")

    table = pq.read_table(asset.uri)
    assert [
        (series_id, metric_name)
        for series_id, metric_name in zip(
            table.column("series_id").to_pylist(),
            table.column("metric_name").to_pylist(),
            strict=True,
        )
    ] == [
        (series_id, metric_name)
        for series_id in ("ue-007", "ue-042")  # series sort as text: "ue-007" comes first
        for metric_name in ("rsrp_dbm", "sinr_db")
        for _ in range(3)
    ]


def test_a_wide_table_may_name_a_series_for_each_row_and_both_axes(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = [
        {
            "window_index": index,
            "sim_time_s": index / 10,
            "series_id": f"run-{index % 2}",
            "queue_depth_mb": float(index),
        }
        for index in range(4)
    ]

    asset = convert(raw.json("both-axes", rows), tmp_path / "out")

    table = pq.read_table(asset.uri)
    assert table.num_rows == 4
    assert table.column("series_id").to_pylist() == ["run-0"] * 2 + ["run-1"] * 2
    assert table.column("metric_name").to_pylist() == ["queue_depth_mb"] * 4
    assert table.column("window_index").to_pylist() == [0, 2, 1, 3]
    assert table.column("sim_time_s").to_pylist() == [0.0, 0.2, 0.1, 0.3]


def test_a_wide_table_may_give_the_unit_and_the_origin_of_every_metric_in_a_row(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = [
        {
            "window_index": index,
            "rsrp_dbm": -80.0 + index,
            "sinr_db": 10.0 - index,
            "unit": "dB",
            "origin": "modelled",
        }
        for index in range(2)
    ]

    asset = convert(raw.json("described", rows), tmp_path / "out")

    table = pq.read_table(asset.uri)
    assert table.column("metric_name").to_pylist() == ["rsrp_dbm"] * 2 + ["sinr_db"] * 2
    assert table.column("unit").to_pylist() == ["dB"] * 4
    assert table.column("origin").to_pylist() == ["modelled"] * 4


# ---------------------------------------------------------------------------
# the same archive always gives the same asset
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("windows", [250, 600], ids=["250_windows", "600_windows"])
@pytest.mark.parametrize("written_as", ["csv", "json"])
def test_an_archive_ingested_again_gives_the_same_bytes(
    raw: RawFiles, tmp_path: Path, windows: int, written_as: str
) -> None:
    rows = ns3_archive(windows)
    first = convert(getattr(raw, written_as)("first", rows), tmp_path / "first")
    second = convert(getattr(raw, written_as)("second", rows), tmp_path / "second")

    assert first.sha256 == second.sha256
    assert Path(first.uri).read_bytes() == Path(second.uri).read_bytes()
    assert pq.read_table(first.uri).num_rows == windows * len(METRICS)


def test_a_metric_that_only_a_later_record_carries_is_refused_by_name_and_never_dropped(
    raw: RawFiles, tmp_path: Path
) -> None:
    """Read row by row, a key that only later records carry would be left out of the table, and
    so out of the archive, without a word. A metric needs a value in every row, so this one is
    refused, and the refusal says which metric."""
    rows = [
        {"window_index": 0, "queue_depth_mb": 1.0},
        {"window_index": 1, "queue_depth_mb": 2.0, "throughput_mbps": 3.0},
    ]

    with pytest.raises(SchemaValidationError) as excinfo:
        convert(raw.json("later-key", rows), tmp_path / "out")

    assert excinfo.value.details["column"] == "throughput_mbps"
    assert excinfo.value.details["row"] == 0


def test_a_metric_whose_column_is_empty_in_every_row_is_refused_by_its_name(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = [
        {"window_index": 0, "queue_depth_mb": None, "throughput_mbps": 3.0},
        {"window_index": 1, "queue_depth_mb": None, "throughput_mbps": 4.0},
    ]

    with pytest.raises(SchemaValidationError) as excinfo:
        convert(raw.json("all-null", rows), tmp_path / "out")

    assert excinfo.value.details["column"] == "queue_depth_mb"


def test_the_same_curve_gives_the_same_bytes_whatever_order_its_rows_are_in_and_whatever_the_format(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = measured_walk(600)

    forward = convert(raw.csv("forward", rows), tmp_path / "forward")
    backward = convert(raw.json("backward", rows[::-1]), tmp_path / "backward")

    assert forward.sha256 == backward.sha256
    assert Path(forward.uri).read_bytes() == Path(backward.uri).read_bytes()


def test_a_point_archived_twice_is_one_point(raw: RawFiles, tmp_path: Path) -> None:
    rows = measured_walk(5)

    once = convert(raw.json("once", rows), tmp_path / "once")
    twice = convert(raw.json("twice", [*rows, *rows[:3], rows[4]]), tmp_path / "twice")

    assert once.sha256 == twice.sha256


# ---------------------------------------------------------------------------
# reading a curve back
# ---------------------------------------------------------------------------


def test_a_curve_is_read_back_from_the_canonical_file_as_it_went_in(
    raw: RawFiles, tmp_path: Path
) -> None:
    asset = convert(raw.csv("ns3-250", ns3_archive(250)), tmp_path / "out")

    read = read_archive_curve_parquet(Path(asset.uri))

    assert read.metadata["wsim.format"] == ARCHIVE_CURVE_FORMAT
    assert [curve.metric_name for curve in read.curves] == sorted(METRICS)
    assert read.curve("default", "queue_depth_mb") == ArchiveCurve(
        series_id="default",
        metric_name="queue_depth_mb",
        window_index=tuple(range(250)),
        sim_time_s=None,
        values=tuple(points(ns3_archive(250), "queue_depth_mb")),
        unit=None,
        origin=None,
    )
    assert read.table.num_rows == 750


def test_each_series_of_a_metric_is_read_back_as_a_curve_of_its_own(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = [
        {**row, "series_id": series, "value": row["value"] + shift}
        for series, shift in (("ue-042", 0.0), ("ue-007", -6.5))
        for row in measured_walk(10)
    ]

    asset = convert(raw.json("two-walks", rows), tmp_path / "out")

    read = read_archive_curve_parquet(Path(asset.uri))
    assert [curve.series_id for curve in read.curves] == ["ue-007", "ue-042"]
    assert read.curve("ue-042", "rsrp_dbm").sim_time_s == tuple(
        round(index * 0.1, 3) for index in range(10)
    )
    assert read.curve("ue-042", "rsrp_dbm").window_index is None
    assert read.curve("ue-042", "rsrp_dbm").values == tuple(points(measured_walk(10), "value"))
    assert read.curve("ue-042", "rsrp_dbm").unit == "dBm"
    assert read.curve("ue-042", "rsrp_dbm").origin == "measured"
    assert read.curve("ue-007", "rsrp_dbm").values[0] == points(measured_walk(10), "value")[0] - 6.5


def test_a_curve_nobody_archived_is_not_there(raw: RawFiles, tmp_path: Path) -> None:
    asset = convert(raw.csv("ns3-250", ns3_archive(3)), tmp_path / "out")

    read = read_archive_curve_parquet(Path(asset.uri))

    with pytest.raises(KeyError):
        read.curve("default", "rsrp_dbm")
    with pytest.raises(KeyError):
        read.curve("ue-042", "queue_depth_mb")


def test_a_file_of_another_kind_is_not_read_as_an_archive_curve(
    authority: SqliteArtifactStore, raw: RawFiles
) -> None:
    table = [
        {"mcs": mcs, "snr_db": snr, "per": per}
        for mcs, snr, per in [(0, 0.0, 1.0), (0, 5.0, 0.5), (1, 0.0, 1.0), (1, 5.0, 0.6)]
    ]
    other = ingest_asset(
        PerBlerTableAdapter(),
        raw.json("per", table),
        "per",
        "1",
        BindingMap(),
        DataAlignmentPolicy(),
        authority,
    )

    with pytest.raises(SchemaValidationError) as excinfo:
        read_archive_curve_parquet(authority.verify_file_sha256(other.uri, other.sha256))

    assert excinfo.value.details["reason"] == "not_an_archive_curve"


def test_a_file_that_is_no_parquet_at_all_is_not_read_as_an_archive_curve(
    raw: RawFiles, tmp_path: Path
) -> None:
    with pytest.raises(SchemaValidationError):
        read_archive_curve_parquet(tmp_path / "missing.parquet")


# ---------------------------------------------------------------------------
# through the one entry point every asset enters by
# ---------------------------------------------------------------------------


def test_an_archive_curve_is_registered_through_ingest_asset_and_read_back_from_the_store(
    authority: SqliteArtifactStore, raw: RawFiles
) -> None:
    adapter = ArchiveCurveAdapter()
    raw_uri = raw.json("ns3-250", ns3_archive(250))

    asset = ingest_asset(
        adapter, raw_uri, "ns3-queue", "1", BindingMap(), DataAlignmentPolicy(), authority
    )

    assert asset.kind is DataAssetKind.ARCHIVE_CURVE
    assert asset.uri.startswith("objects/assets/") and asset.uri.endswith(".parquet")
    assert authority.get_asset("ns3-queue", "1") == asset
    path = authority.verify_file_sha256(asset.uri, asset.sha256)
    assert len(read_archive_curve_parquet(path).curve("default", "queue_depth_mb").values) == 250


def test_ingesting_the_same_archive_again_registers_nothing_new(
    authority: SqliteArtifactStore, raw: RawFiles
) -> None:
    adapter = ArchiveCurveAdapter()
    rows = ns3_archive(600)
    policy = DataAlignmentPolicy()

    def bring_in(raw_uri: str) -> CollectedDataAsset:
        return ingest_asset(adapter, raw_uri, "ns3-queue", "1", BindingMap(), policy, authority)

    first = bring_in(raw.csv("first", rows))
    second = bring_in(raw.json("second", rows))

    assert second == first
    assert authority.get_asset("ns3-queue", "1") == first
    assert len(authority.list_assets()) == 1


# ---------------------------------------------------------------------------
# what is refused
# ---------------------------------------------------------------------------


def test_an_archive_with_no_curve_in_it_is_refused(raw: RawFiles, tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError) as excinfo:
        convert(raw.json("empty", []), tmp_path / "json")
    assert excinfo.value.details["reason"] == "empty_archive"

    with pytest.raises(SchemaValidationError):
        convert(raw.text("header-only.csv", "window_index,queue_depth_mb\n"), tmp_path / "csv")

    assert not (tmp_path / "json").exists()


@pytest.mark.parametrize(
    "rows",
    [
        [{"queue_depth_mb": 1.0}],
        [{"queue_depth_mb": 1.0, "series_id": "ue-042"}],
        [{"series_id": "ue-042", "metric_name": "rsrp_dbm", "value": -80.0}],
        [{"sim_time_s": 0.0, "series_id": "ue-042", "metric_name": "rsrp_dbm"}],
        [{"sim_time_s": 0.0, "series_id": "ue-042", "metric_name": "rsrp_dbm", "value": None}],
        [{"sim_time_s": 0.0, "series_id": "", "metric_name": "rsrp_dbm", "value": -80.0}],
        [{"sim_time_s": 0.0, "series_id": "ue-042", "metric_name": "", "value": -80.0}],
    ],
    ids=[
        "no_time_axis",
        "no_metric_column",
        "no_value_column",
        "no_axis_in_a_long_table",
        "a_point_with_no_value",
        "a_blank_series",
        "a_blank_metric",
    ],
)
def test_an_archive_that_names_no_time_axis_no_curve_or_no_value_is_refused(
    raw: RawFiles, tmp_path: Path, rows: list[dict[str, Any]]
) -> None:
    with pytest.raises(SchemaValidationError):
        convert(raw.json("broken", rows), tmp_path / "out")


@pytest.mark.parametrize(
    ("rows", "where"),
    [
        ([{"window_index": 0, "queue_depth_mb": float("nan")}], "queue_depth_mb"),
        ([{"window_index": 0, "queue_depth_mb": float("inf")}], "queue_depth_mb"),
        ([{"window_index": 0, "queue_depth_mb": float("-inf")}], "queue_depth_mb"),
        ([{"window_index": 0, "queue_depth_mb": None}], "queue_depth_mb"),
        ([{"window_index": 0, "queue_depth_mb": "1.5"}], "queue_depth_mb"),
        ([{"window_index": 0.5, "queue_depth_mb": 1.0}], "window_index"),
        ([{"window_index": -1, "queue_depth_mb": 1.0}], "window_index"),
        ([{"sim_time_s": -0.1, "queue_depth_mb": 1.0}], "sim_time_s"),
        (
            [
                {"window_index": 0, "queue_depth_mb": 1.0, "run_label": "a"},
                {"window_index": 1, "queue_depth_mb": 2.0, "run_label": "b"},
            ],
            "run_label",
        ),
    ],
    ids=[
        "a_nan_value",
        "an_infinite_value",
        "a_negatively_infinite_value",
        "a_missing_value",
        "a_value_written_as_text",
        "a_fractional_window",
        "a_negative_window",
        "a_negative_time",
        "a_column_of_text_among_the_metrics",
    ],
)
def test_a_point_that_is_not_a_finite_number_on_a_whole_window_is_refused_naming_the_column(
    raw: RawFiles, tmp_path: Path, rows: list[dict[str, Any]], where: str
) -> None:
    with pytest.raises(SchemaValidationError) as excinfo:
        convert(raw.json("broken", rows), tmp_path / "out")

    assert excinfo.value.details["column"] == where
    assert not (tmp_path / "out").exists()


def test_a_row_whose_metric_name_is_null_is_refused_and_does_not_break_the_adapter(
    raw: RawFiles, tmp_path: Path
) -> None:
    rows = [
        {"window_index": 0, "series_id": "ue-042", "metric_name": "rsrp_dbm", "value": -80.0},
        {"window_index": 1, "series_id": "ue-042", "metric_name": None, "value": -79.0},
    ]

    with pytest.raises(SchemaValidationError) as excinfo:
        convert(raw.json("null-metric", rows), tmp_path / "out")

    assert excinfo.value.details["column"] == "metric_name"
    assert excinfo.value.details["row"] == 1


def test_a_csv_that_says_nan_where_a_value_should_be_is_refused(
    raw: RawFiles, tmp_path: Path
) -> None:
    with pytest.raises(SchemaValidationError):
        convert(
            raw.text("nan.csv", "window_index,queue_depth_mb\n0,NaN\n1,1.5\n"), tmp_path / "out"
        )


def test_a_curve_whose_points_disagree_is_refused(raw: RawFiles, tmp_path: Path) -> None:
    rows = [
        {"window_index": 0, "series_id": "ue-042", "metric_name": "rsrp_dbm", "value": -80.0},
        {"window_index": 0, "series_id": "ue-042", "metric_name": "rsrp_dbm", "value": -81.0},
    ]

    with pytest.raises(SchemaValidationError) as excinfo:
        convert(raw.json("conflicting", rows), tmp_path / "out")

    assert excinfo.value.details["reason"] == "conflicting_points"


def test_a_curve_may_be_given_on_one_time_axis_only(raw: RawFiles, tmp_path: Path) -> None:
    rows = [
        {"window_index": 0, "series_id": "ue-042", "metric_name": "rsrp_dbm", "value": -80.0},
        {"sim_time_s": 0.1, "series_id": "ue-042", "metric_name": "rsrp_dbm", "value": -79.0},
    ]

    with pytest.raises(SchemaValidationError) as excinfo:
        convert(raw.json("two-axes", rows), tmp_path / "out")

    assert excinfo.value.details["reason"] == "mixed_time_axes"


def test_a_metric_may_be_kept_in_one_unit_only(raw: RawFiles, tmp_path: Path) -> None:
    rows = [
        {
            "window_index": 0,
            "series_id": "ue-042",
            "metric_name": "rsrp_dbm",
            "value": -80.0,
            "unit": "dBm",
        },
        {
            "window_index": 1,
            "series_id": "ue-042",
            "metric_name": "rsrp_dbm",
            "value": -79.0,
            "unit": "dB",
        },
    ]

    with pytest.raises(SchemaValidationError) as excinfo:
        convert(raw.json("two-units", rows), tmp_path / "out")

    assert excinfo.value.details["reason"] == "inconsistent_unit"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("broken.csv", "window_index,queue_depth_mb\n0,1.0\n1\n"),
        ("an-object.json", '{"curves": []}'),
        ("a-parquet.parquet", "not really parquet"),
        ("notes.txt", "window_index,queue_depth_mb\n0,1.0\n"),
    ],
    ids=["a_csv_row_short_of_a_column", "a_json_object", "not_parquet", "an_unknown_format"],
)
def test_a_file_that_is_no_table_of_records_is_refused(
    raw: RawFiles, tmp_path: Path, name: str, text: str
) -> None:
    with pytest.raises(SchemaValidationError):
        convert(raw.text(name, text), tmp_path / "out")


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError):
        convert(str(tmp_path / "nowhere.csv"), tmp_path / "out")


# ---------------------------------------------------------------------------
# integers too large to be numbers, and a file that holds no curve
# ---------------------------------------------------------------------------

TOO_LARGE: list[tuple[str, list[dict[str, Any]], str]] = [
    ("json", [{"window_index": 9007199254740993, "queue_depth_mb": 1.0}], "window_index"),
    ("json", [{"window_index": 0, "queue_depth_mb": 9007199254740993}], "queue_depth_mb"),
    ("json", [{"window_index": 0, "queue_depth_mb": 10**400}], "queue_depth_mb"),
    ("json", [{"window_index": 10**400, "queue_depth_mb": 1.0}], "window_index"),
    ("json", [{"window_index": 2**63, "queue_depth_mb": 1.0}], "window_index"),
    ("json", [{"window_index": 0, "queue_depth_mb": 2**63}], "queue_depth_mb"),
    (
        "json",
        [{"window_index": 0, "series_id": "ue-042", "metric_name": "rsrp_dbm", "value": 2**63}],
        "value",
    ),
    ("csv", [{"window_index": 0, "queue_depth_mb": 9007199254740993}], "queue_depth_mb"),
]


@pytest.mark.parametrize(
    ("written_as", "rows", "column"),
    TOO_LARGE,
    ids=[
        f"{index:02d}_{written_as}_{column}"
        for index, (written_as, _, column) in enumerate(TOO_LARGE)
    ],
)
def test_an_integer_too_large_to_be_a_number_is_refused_naming_its_column(
    raw: RawFiles, tmp_path: Path, written_as: str, rows: list[dict[str, Any]], column: str
) -> None:
    """An integer beyond what a curve's numbers are kept as must not escape as a library error."""
    with pytest.raises(SchemaValidationError) as excinfo:
        convert(getattr(raw, written_as)("too-large", rows), tmp_path / "out")

    assert excinfo.value.details["column"] == column
    assert not (tmp_path / "out").exists()


def test_a_file_shaped_like_an_archive_curve_that_holds_no_curve_is_refused(
    tmp_path: Path,
) -> None:
    from wsim.adapters.archive_curve import ARCHIVE_CURVE_SCHEMA
    from wsim.store.parquet import write_canonical_parquet

    path = tmp_path / "empty.parquet"
    write_canonical_parquet(
        pa.table({name: [] for name in ARCHIVE_CURVE_SCHEMA.names}, schema=ARCHIVE_CURVE_SCHEMA),
        path,
        metadata={
            "wsim.format": ARCHIVE_CURVE_FORMAT,
            "wsim.schema_version": ARCHIVE_CURVE_SCHEMA_VERSION,
        },
    )

    with pytest.raises(SchemaValidationError) as excinfo:
        read_archive_curve_parquet(path)

    assert excinfo.value.details["reason"] == "empty_archive"
