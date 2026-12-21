"""Boundary tests for the four canonical ``Materialized IR`` Arrow/Parquet codecs."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from wsim.contracts import MaterializedIrKind, SchemaValidationError
from wsim.materializer import (
    ir_arrow_schema,
    read_ir_parquet,
    validate_ir_table,
    write_ir_parquet,
)
from wsim.store import SeededRng

KINDS = [
    MaterializedIrKind.ANTENNA_GAIN_GRID,
    MaterializedIrKind.CHANNEL_TRACE_TENSOR,
    MaterializedIrKind.PER_LOOKUP_TABLE,
    MaterializedIrKind.DISCRETE_EVENT_STREAM,
]

CHANNEL_KEYS = ["src_node_id", "src_interface_id", "dst_node_id", "dst_interface_id"]


def antenna_table() -> pa.Table:
    rows = [(theta, phi, 10.0 - 0.01 * phi) for theta in (0.0, 90.0, 180.0) for phi in (0.0, 180.0)]
    return pa.table(
        {
            "theta_deg": pa.array([r[0] for r in rows], pa.float64()),
            "phi_deg": pa.array([r[1] for r in rows], pa.float64()),
            "gain_db": pa.array([r[2] for r in rows], pa.float64()),
        }
    )


def channel_table() -> pa.Table:
    # (src_node, src_iface, dst_node, dst_iface, time_s, sinr_db, sample_source)
    rows = [
        ("n0", "rf0", "n1", "rf0", 0.0, 12.5, "measured"),
        ("n0", "rf0", "n1", "rf0", 1.0, 9.0, "hold_last"),
        ("n1", "rf0", "n0", "rf0", 0.0, 15.0, "model"),
    ]
    no_psd = pa.array([None] * len(rows), pa.list_(pa.float64()))
    return pa.table(
        {
            "src_node_id": [row[0] for row in rows],
            "src_interface_id": [row[1] for row in rows],
            "dst_node_id": [row[2] for row in rows],
            "dst_interface_id": [row[3] for row in rows],
            "sim_time_s": pa.array([row[4] for row in rows], pa.float64()),
            "path_loss_db": pa.array([80.0] * len(rows), pa.float64()),
            "sinr_db": pa.array([row[5] for row in rows], pa.float64()),
            "ref_signal_power_dbm": pa.array([-70.0] * len(rows), pa.float64()),
            "noise_plus_interference_dbm": pa.array([-70.0 - row[5] for row in rows], pa.float64()),
            "ref_signal_psd_dbm_per_hz": no_psd,
            "noise_plus_interference_psd_dbm_per_hz": no_psd,
            "psd_freq_centers_hz": no_psd,
            "psd_bin_bandwidth_hz": no_psd,
            "sample_source": [row[6] for row in rows],
        }
    )


def psd_channel_table() -> pa.Table:
    return pa.table(
        {
            "src_node_id": ["n0"],
            "src_interface_id": [""],
            "dst_node_id": ["n1"],
            "dst_interface_id": [""],
            "sim_time_s": pa.array([0.5], pa.float64()),
            "path_loss_db": pa.array([None], pa.float64()),
            "sinr_db": pa.array([None], pa.float64()),
            "ref_signal_power_dbm": pa.array([None], pa.float64()),
            "noise_plus_interference_dbm": pa.array([None], pa.float64()),
            "ref_signal_psd_dbm_per_hz": pa.array([[-90.0, -89.5, -91.0]], pa.list_(pa.float64())),
            "noise_plus_interference_psd_dbm_per_hz": pa.array(
                [[-100.0, -100.0, -99.0]], pa.list_(pa.float64())
            ),
            "psd_freq_centers_hz": pa.array([[2.39e9, 2.41e9, 2.43e9]], pa.list_(pa.float64())),
            "psd_bin_bandwidth_hz": pa.array([[2e6, 2e6, 2e6]], pa.list_(pa.float64())),
            "sample_source": ["measured"],
        }
    )


def per_table() -> pa.Table:
    rows = [
        (mcs, snr, min(1.0, 0.5 ** (snr / 4.0))) for mcs in (0, 2, 4) for snr in (0.0, 5.0, 10.0)
    ]
    return pa.table(
        {
            "mcs": pa.array([r[0] for r in rows], pa.int32()),
            "snr_db": pa.array([r[1] for r in rows], pa.float64()),
            "per": pa.array([r[2] for r in rows], pa.float64()),
        }
    )


def event_table() -> pa.Table:
    # Rows are listed in canonical order: by sim_time_s, then event_id.
    return pa.table(
        {
            "event_id": ["fault-3", "jammer-on", "jammer-off"],
            "event_kind": ["fault.inject", "jammer.start", "jammer.stop"],
            "sim_time_s": pa.array([2.0, 2.0, 7.5], pa.float64()),
            "target_id": ["iface:n3:rf0", "node:j1", "node:j1"],
            "payload_json": ['{"rule": "loss.1"}', '{"power_dbm": 30}', "{}"],
        }
    )


BUILDERS = {
    MaterializedIrKind.ANTENNA_GAIN_GRID: antenna_table,
    MaterializedIrKind.CHANNEL_TRACE_TENSOR: channel_table,
    MaterializedIrKind.PER_LOOKUP_TABLE: per_table,
    MaterializedIrKind.DISCRETE_EVENT_STREAM: event_table,
}

REQUIRED_COLUMNS = {
    MaterializedIrKind.ANTENNA_GAIN_GRID: ["theta_deg", "phi_deg", "gain_db"],
    MaterializedIrKind.CHANNEL_TRACE_TENSOR: CHANNEL_KEYS
    + [
        "sim_time_s",
        "path_loss_db",
        "sinr_db",
        "ref_signal_power_dbm",
        "noise_plus_interference_dbm",
        "ref_signal_psd_dbm_per_hz",
        "noise_plus_interference_psd_dbm_per_hz",
        "psd_freq_centers_hz",
        "psd_bin_bandwidth_hz",
        "sample_source",
    ],
    MaterializedIrKind.PER_LOOKUP_TABLE: ["mcs", "snr_db", "per"],
    MaterializedIrKind.DISCRETE_EVENT_STREAM: [
        "event_id",
        "event_kind",
        "sim_time_s",
        "target_id",
        "payload_json",
    ],
}


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _replace(
    table: pa.Table, name: str, values: object, arrow_type: object | None = None
) -> pa.Table:
    """Return ``table`` with column ``name`` replaced by ``values``."""
    index = table.schema.get_field_index(name)
    array = pa.array(values, arrow_type)
    return table.set_column(index, pa.field(name, array.type, nullable=True), array)


# ---------------------------------------------------------------------------
# round trip and determinism
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_each_ir_kind_round_trips_through_parquet(kind: MaterializedIrKind, tmp_path: Path) -> None:
    table = BUILDERS[kind]()
    path = tmp_path / f"{kind.value}.parquet"

    digest = write_ir_parquet(kind, table, path)

    assert digest == _digest(path)
    restored = read_ir_parquet(path, expected_kind=kind)
    assert restored.to_pylist() == table.to_pylist()
    assert restored.column_names == table.column_names
    validate_ir_table(kind, restored)
    with pq.ParquetFile(path) as parquet:
        file_metadata: dict[bytes, bytes] = parquet.schema_arrow.metadata or {}
        metadata = {key.decode(): value.decode() for key, value in file_metadata.items()}
    assert metadata["wsim.ir_kind"] == kind.value
    assert metadata["wsim.ir_schema_version"] == "1.0"


@pytest.mark.parametrize("kind", KINDS)
def test_identical_content_always_yields_identical_sha256(
    kind: MaterializedIrKind, tmp_path: Path
) -> None:
    table = BUILDERS[kind]()
    first, second, reserialized = (
        tmp_path / name for name in ("a.parquet", "b.parquet", "c.parquet")
    )

    digest = write_ir_parquet(kind, table, first)
    assert write_ir_parquet(kind, table, second) == digest
    assert first.read_bytes() == second.read_bytes()

    # Reading and writing again must not change a single byte.
    assert (
        write_ir_parquet(kind, read_ir_parquet(first, expected_kind=kind), reserialized) == digest
    )
    assert _digest(reserialized) == digest


@pytest.mark.parametrize("kind", KINDS)
def test_digest_does_not_depend_on_chunking_or_row_order(
    kind: MaterializedIrKind, tmp_path: Path
) -> None:
    table = BUILDERS[kind]()
    shuffled = table.take(list(range(table.num_rows))[::-1])
    assert not shuffled.equals(table)

    reference = write_ir_parquet(kind, table, tmp_path / "reference.parquet")
    chunked = pa.concat_tables([table.slice(0, 1), table.slice(1)])

    assert write_ir_parquet(kind, shuffled, tmp_path / "shuffled.parquet") == reference
    assert write_ir_parquet(kind, chunked, tmp_path / "chunked.parquet") == reference
    reordered = read_ir_parquet(tmp_path / "shuffled.parquet", expected_kind=kind)
    assert reordered.to_pylist() == table.to_pylist()


def test_event_stream_ties_on_time_are_ordered_by_event_id(tmp_path: Path) -> None:
    table = event_table()
    path = tmp_path / "events.parquet"
    write_ir_parquet(MaterializedIrKind.DISCRETE_EVENT_STREAM, table, path)

    restored = read_ir_parquet(path, expected_kind=MaterializedIrKind.DISCRETE_EVENT_STREAM)
    assert restored.column("event_id").to_pylist() == ["fault-3", "jammer-on", "jammer-off"]


def test_an_empty_event_stream_is_a_valid_ir(tmp_path: Path) -> None:
    empty = event_table().slice(0, 0)
    path = tmp_path / "empty.parquet"

    write_ir_parquet(MaterializedIrKind.DISCRETE_EVENT_STREAM, empty, path)

    assert (
        read_ir_parquet(path, expected_kind=MaterializedIrKind.DISCRETE_EVENT_STREAM).num_rows == 0
    )


@pytest.mark.parametrize(
    "kind", [k for k in KINDS if k != MaterializedIrKind.DISCRETE_EVENT_STREAM]
)
def test_grid_and_table_irs_must_not_be_empty(kind: MaterializedIrKind, tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError, match="empty"):
        write_ir_parquet(kind, BUILDERS[kind]().slice(0, 0), tmp_path / "empty.parquet")


def test_full_psd_channel_trace_round_trips(tmp_path: Path) -> None:
    table = psd_channel_table()
    path = tmp_path / "psd.parquet"

    write_ir_parquet(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table, path)

    restored = read_ir_parquet(path, expected_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    assert restored.to_pylist() == table.to_pylist()


# ---------------------------------------------------------------------------
# schema, type, and unit validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("column_index", [0, 1])
def test_missing_required_column_is_rejected(kind: MaterializedIrKind, column_index: int) -> None:
    column = REQUIRED_COLUMNS[kind][column_index]
    table = BUILDERS[kind]().drop([column])
    with pytest.raises(SchemaValidationError) as excinfo:
        validate_ir_table(kind, table)
    assert excinfo.value.http_status == 400
    assert column in excinfo.value.details["missing_columns"]


def test_every_required_channel_column_is_enforced() -> None:
    kind = MaterializedIrKind.CHANNEL_TRACE_TENSOR
    for column in REQUIRED_COLUMNS[kind]:
        with pytest.raises(SchemaValidationError, match="missing"):
            validate_ir_table(kind, channel_table().drop([column]))


@pytest.mark.parametrize("kind", KINDS)
def test_unknown_columns_are_rejected(kind: MaterializedIrKind) -> None:
    table = BUILDERS[kind]().append_column("bonus", pa.array([1] * BUILDERS[kind]().num_rows))
    with pytest.raises(SchemaValidationError, match="bonus"):
        validate_ir_table(kind, table)


@pytest.mark.parametrize(
    ("kind", "column", "values", "arrow_type"),
    [
        (MaterializedIrKind.ANTENNA_GAIN_GRID, "gain_db", [1, 2, 3, 4, 5, 6], pa.int64()),
        (MaterializedIrKind.PER_LOOKUP_TABLE, "mcs", [0] * 9, pa.int64()),
        (MaterializedIrKind.PER_LOOKUP_TABLE, "per", [0.5] * 9, pa.float32()),
        (MaterializedIrKind.DISCRETE_EVENT_STREAM, "sim_time_s", [1, 1, 1], pa.int64()),
        (MaterializedIrKind.CHANNEL_TRACE_TENSOR, "sim_time_s", [0, 1, 2], pa.float32()),
    ],
)
def test_wrong_arrow_type_is_rejected(
    kind: MaterializedIrKind, column: str, values: list[object], arrow_type: object
) -> None:
    with pytest.raises(SchemaValidationError, match=column):
        validate_ir_table(kind, _replace(BUILDERS[kind](), column, values, arrow_type))


@pytest.mark.parametrize("kind", KINDS)
def test_nulls_in_key_columns_are_rejected(kind: MaterializedIrKind) -> None:
    column = REQUIRED_COLUMNS[kind][0]
    table = BUILDERS[kind]()
    with pytest.raises(SchemaValidationError, match=column):
        validate_ir_table(kind, _replace(table, column, [None] * table.num_rows))


def test_units_are_stamped_into_the_file_and_wrong_units_are_rejected(tmp_path: Path) -> None:
    table = antenna_table()
    path = tmp_path / "antenna.parquet"

    write_ir_parquet(MaterializedIrKind.ANTENNA_GAIN_GRID, table, path)

    written = pq.read_schema(path)
    units = {field.name: field.metadata[b"unit"].decode() for field in written}
    assert units == {"theta_deg": "deg", "phi_deg": "deg", "gain_db": "dB"}

    wrong = table.schema.field(1).with_metadata({b"unit": b"radians"})
    mismatched = table.set_column(1, wrong, table.column(1))
    with pytest.raises(SchemaValidationError, match="unit"):
        validate_ir_table(MaterializedIrKind.ANTENNA_GAIN_GRID, mismatched)


def test_canonical_unit_of_every_column_is_declared() -> None:
    expected: dict[MaterializedIrKind, dict[str, str | None]] = {
        MaterializedIrKind.ANTENNA_GAIN_GRID: {
            "theta_deg": "deg",
            "phi_deg": "deg",
            "gain_db": "dB",
        },
        MaterializedIrKind.PER_LOOKUP_TABLE: {"mcs": None, "snr_db": "dB", "per": "dimensionless"},
        MaterializedIrKind.DISCRETE_EVENT_STREAM: {
            "event_id": None,
            "event_kind": None,
            "sim_time_s": "s",
            "target_id": None,
            "payload_json": None,
        },
        MaterializedIrKind.CHANNEL_TRACE_TENSOR: {
            "sim_time_s": "s",
            "path_loss_db": "dB",
            "sinr_db": "dB",
            "ref_signal_power_dbm": "dBm",
            "noise_plus_interference_dbm": "dBm",
            "ref_signal_psd_dbm_per_hz": "dBm/Hz",
            "noise_plus_interference_psd_dbm_per_hz": "dBm/Hz",
            "psd_freq_centers_hz": "Hz",
            "psd_bin_bandwidth_hz": "Hz",
        },
    }
    for kind, units in expected.items():
        declared = {
            field.name: (field.metadata or {}).get(b"unit", b"").decode() or None
            for field in ir_arrow_schema(kind)
        }
        for column, unit in units.items():
            assert declared[column] == unit, (kind, column)


def test_ir_arrow_schema_builds_tables_that_validate_first_time() -> None:
    kind = MaterializedIrKind.PER_LOOKUP_TABLE
    table = pa.table(
        {"mcs": [0, 0, 1, 1], "snr_db": [0.0, 5.0, 0.0, 5.0], "per": [1.0, 0.5, 0.9, 0.2]},
        schema=ir_arrow_schema(kind),
    )
    validate_ir_table(kind, table)
    assert table.schema.field("mcs").type == pa.int32()


def test_unsupported_schema_version_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError, match="ir_schema_version"):
        write_ir_parquet(
            MaterializedIrKind.PER_LOOKUP_TABLE,
            per_table(),
            tmp_path / "x.parquet",
            ir_schema_version="9.9",
        )


# ---------------------------------------------------------------------------
# structural validation per kind
# ---------------------------------------------------------------------------


def test_antenna_grid_must_be_complete() -> None:
    kind = MaterializedIrKind.ANTENNA_GAIN_GRID
    with pytest.raises(SchemaValidationError, match="rectangular"):
        validate_ir_table(kind, antenna_table().slice(0, 5))


@pytest.mark.parametrize(
    ("column", "values"),
    [
        ("theta_deg", [0.0, 0.0, 90.0, 90.0, 180.0, 181.0]),
        ("phi_deg", [0.0, 361.0, 0.0, 180.0, 0.0, 180.0]),
    ],
)
def test_antenna_grid_angles_must_stay_in_range(column: str, values: list[float]) -> None:
    with pytest.raises(SchemaValidationError, match=column):
        validate_ir_table(
            MaterializedIrKind.ANTENNA_GAIN_GRID, _replace(antenna_table(), column, values)
        )


def test_antenna_grid_rejects_duplicate_and_non_finite_cells() -> None:
    kind = MaterializedIrKind.ANTENNA_GAIN_GRID
    duplicated = _replace(antenna_table(), "phi_deg", [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    with pytest.raises(SchemaValidationError, match="duplicate"):
        validate_ir_table(kind, duplicated)
    with pytest.raises(SchemaValidationError, match="finite"):
        validate_ir_table(
            kind, _replace(antenna_table(), "gain_db", [1.0, float("nan"), 1, 1, 1, 1])
        )


@pytest.mark.parametrize(
    ("field", "values", "match"),
    [
        ("sim_time_s", [0.0, -1.0, 0.0], "sim_time_s"),
        ("sim_time_s", [0.0, float("inf"), 0.0], "finite"),
        ("src_node_id", ["n0", "n0", ""], "src_node_id"),
        ("sample_source", ["measured", "guess", "model"], "sample_source"),
    ],
)
def test_channel_trace_key_and_source_rules(field: str, values: list[object], match: str) -> None:
    with pytest.raises(SchemaValidationError, match=match):
        validate_ir_table(
            MaterializedIrKind.CHANNEL_TRACE_TENSOR, _replace(channel_table(), field, values)
        )


def test_channel_trace_rejects_duplicate_link_time_samples() -> None:
    table = _replace(channel_table(), "src_node_id", ["n0", "n0", "n0"])
    table = _replace(table, "dst_node_id", ["n1", "n1", "n1"])
    table = _replace(table, "sim_time_s", [0.0, 1.0, 1.0])
    with pytest.raises(SchemaValidationError, match="duplicate"):
        validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table)


@pytest.mark.parametrize("source", ["unavailable", "fallback_model"])
def test_unavailable_samples_must_carry_no_measurements(source: str) -> None:
    table = _replace(channel_table(), "sample_source", [source, "measured", "model"])
    with pytest.raises(SchemaValidationError, match=source):
        validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table)


def test_available_samples_must_carry_a_measurement() -> None:
    table = channel_table()
    for column in (
        "path_loss_db",
        "sinr_db",
        "ref_signal_power_dbm",
        "noise_plus_interference_dbm",
    ):
        table = _replace(table, column, [None, None, None], pa.float64())
    with pytest.raises(SchemaValidationError, match="without any measurement"):
        validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table)


def test_unavailable_samples_with_all_null_measurements_are_valid() -> None:
    table = channel_table()
    for column in (
        "path_loss_db",
        "sinr_db",
        "ref_signal_power_dbm",
        "noise_plus_interference_dbm",
    ):
        table = _replace(table, column, [80.0, None, 80.0])
    table = _replace(table, "sample_source", ["measured", "unavailable", "model"])
    validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table)


@pytest.mark.parametrize(
    "column",
    [
        "psd_freq_centers_hz",
        "psd_bin_bandwidth_hz",
        "ref_signal_psd_dbm_per_hz",
        "noise_plus_interference_psd_dbm_per_hz",
    ],
)
def test_psd_columns_must_come_as_a_complete_set(column: str) -> None:
    table = psd_channel_table().set_column(
        psd_channel_table().schema.get_field_index(column),
        column,
        pa.array([None], pa.list_(pa.float64())),
    )
    with pytest.raises(SchemaValidationError, match="PSD"):
        validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table)


@pytest.mark.parametrize(
    ("column", "values"),
    [
        ("ref_signal_psd_dbm_per_hz", [[-90.0, -89.5]]),
        ("psd_bin_bandwidth_hz", [[2e6, 2e6, -1.0]]),
        ("psd_freq_centers_hz", [[2.41e9, 2.39e9, 2.43e9]]),
        ("noise_plus_interference_psd_dbm_per_hz", [[-100.0, None, -99.0]]),
    ],
)
def test_psd_vectors_must_be_consistent(column: str, values: list[object]) -> None:
    with pytest.raises(SchemaValidationError, match=column):
        validate_ir_table(
            MaterializedIrKind.CHANNEL_TRACE_TENSOR, _replace(psd_channel_table(), column, values)
        )


@pytest.mark.parametrize(
    ("column", "values", "match"),
    [
        ("per", [1.5] + [0.5] * 8, "per"),
        ("per", [-0.1] + [0.5] * 8, "per"),
        ("per", [float("nan")] + [0.5] * 8, "finite"),
        ("mcs", [-1] + [0] * 8, "mcs"),
    ],
)
def test_per_table_values_must_be_physical(column: str, values: list[object], match: str) -> None:
    arrow_type = pa.int32() if column == "mcs" else pa.float64()
    with pytest.raises(SchemaValidationError, match=match):
        validate_ir_table(
            MaterializedIrKind.PER_LOOKUP_TABLE, _replace(per_table(), column, values, arrow_type)
        )


def test_per_table_must_be_a_complete_rectangular_grid() -> None:
    kind = MaterializedIrKind.PER_LOOKUP_TABLE
    with pytest.raises(SchemaValidationError, match="rectangular"):
        validate_ir_table(kind, per_table().slice(0, 8))


def test_per_table_rejects_duplicate_lookup_keys() -> None:
    table = per_table()
    table = _replace(table, "mcs", [0] * 9, pa.int32())
    table = _replace(table, "snr_db", [0.0] * 9)
    with pytest.raises(SchemaValidationError, match="duplicate"):
        validate_ir_table(MaterializedIrKind.PER_LOOKUP_TABLE, table)


@pytest.mark.parametrize(
    ("field", "values", "match"),
    [
        ("event_id", ["a", "a", "c"], "duplicate"),
        ("event_id", ["a", "", "c"], "event_id"),
        ("event_kind", ["a", "", "c"], "event_kind"),
        ("target_id", ["node:n1", "iface:n1", "global"], "target_id"),
        ("payload_json", ["{}", "{not json", "{}"], "payload_json"),
        ("payload_json", ["{}", "[1, 2]", "{}"], "payload_json"),
        ("sim_time_s", [0.0, -0.5, 1.0], "sim_time_s"),
    ],
)
def test_event_stream_rules(field: str, values: list[object], match: str) -> None:
    with pytest.raises(SchemaValidationError, match=match):
        validate_ir_table(
            MaterializedIrKind.DISCRETE_EVENT_STREAM, _replace(event_table(), field, values)
        )


@pytest.mark.parametrize("target", ["node:n1", "iface:n1:rf0", "subnet:s1", "global"])
def test_canonical_target_ids_are_accepted(target: str) -> None:
    table = _replace(event_table(), "target_id", [target] * 3)
    validate_ir_table(MaterializedIrKind.DISCRETE_EVENT_STREAM, table)


# ---------------------------------------------------------------------------
# reading files
# ---------------------------------------------------------------------------


def test_reading_with_a_mismatched_expected_kind_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "antenna.parquet"
    write_ir_parquet(MaterializedIrKind.ANTENNA_GAIN_GRID, antenna_table(), path)
    with pytest.raises(SchemaValidationError, match="channel_trace_tensor"):
        read_ir_parquet(path, expected_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    with pytest.raises(SchemaValidationError, match="antenna_gain_grid"):
        read_ir_parquet(path, expected_kind=MaterializedIrKind.PER_LOOKUP_TABLE)


def test_reading_infers_the_kind_when_none_is_expected(tmp_path: Path) -> None:
    path = tmp_path / "antenna.parquet"
    write_ir_parquet(MaterializedIrKind.ANTENNA_GAIN_GRID, antenna_table(), path)
    assert read_ir_parquet(path).to_pylist() == antenna_table().to_pylist()


def test_reading_with_a_mismatched_expected_schema_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "antenna.parquet"
    write_ir_parquet(MaterializedIrKind.ANTENNA_GAIN_GRID, antenna_table(), path)

    assert read_ir_parquet(path, expected_schema_version="1.0").num_rows == antenna_table().num_rows
    with pytest.raises(SchemaValidationError, match="ir_schema_version"):
        read_ir_parquet(path, expected_schema_version="2.0")


def test_reading_a_plain_parquet_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "plain.parquet"
    pq.write_table(antenna_table(), path)
    with pytest.raises(SchemaValidationError, match="Materialized IR"):
        read_ir_parquet(path)


def test_reading_a_corrupt_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.parquet"
    path.write_bytes(b"PAR1 this is not really a parquet file")
    with pytest.raises(SchemaValidationError) as excinfo:
        read_ir_parquet(path)
    assert excinfo.value.http_status == 400


def test_reading_a_file_whose_content_breaks_its_declared_kind_is_rejected(tmp_path: Path) -> None:
    # A file that lies about its kind: valid table, wrong declared kind.
    path = tmp_path / "lying.parquet"
    pq.write_table(
        per_table().replace_schema_metadata(
            {
                b"wsim.format": b"wsim-materialized-ir",
                b"wsim.ir_kind": b"antenna_gain_grid",
                b"wsim.ir_schema_version": b"1.0",
            }
        ),
        path,
    )
    with pytest.raises(SchemaValidationError):
        read_ir_parquet(path, expected_kind=MaterializedIrKind.ANTENNA_GAIN_GRID)


def _probe_table() -> pa.Table:
    """A 6,000-row gain grid whose values come from a seeded stream."""
    rng = SeededRng(42, "probe")
    theta = np.repeat(np.arange(0.0, 180.0, 3.0), 30)
    phi = np.tile(np.arange(0.0, 360.0, 12.0), theta.size // 30)
    noise = np.asarray([rng.uniform(-0.1, 0.1) for _ in range(theta.size)])
    gain = 10.0 + np.sin(np.radians(theta)) * np.cos(np.radians(phi)) + noise
    return pa.table({"theta_deg": theta, "phi_deg": phi, "gain_db": gain})


def _probe_result(path: Path) -> str:
    digest = write_ir_parquet(MaterializedIrKind.ANTENNA_GAIN_GRID, _probe_table(), path)
    rng = SeededRng(42, "probe")
    for _ in range(_probe_table().num_rows):
        rng.uniform(-0.1, 0.1)
    return f"{digest} {rng.random()} {rng.integers(0, 1000)}"


# The same computation as _probe_table/_probe_result, repeated in a fresh interpreter.
_DIGEST_PROBE = """
import sys
from pathlib import Path

import numpy as np
import pyarrow as pa

from wsim.contracts import MaterializedIrKind
from wsim.materializer import write_ir_parquet
from wsim.store import SeededRng

rng = SeededRng(42, "probe")
theta = np.repeat(np.arange(0.0, 180.0, 3.0), 30)
phi = np.tile(np.arange(0.0, 360.0, 12.0), theta.size // 30)
noise = np.asarray([rng.uniform(-0.1, 0.1) for _ in range(theta.size)])
gain = 10.0 + np.sin(np.radians(theta)) * np.cos(np.radians(phi)) + noise
table = pa.table({"theta_deg": theta, "phi_deg": phi, "gain_db": gain})
digest = write_ir_parquet(MaterializedIrKind.ANTENNA_GAIN_GRID, table, Path(sys.argv[1]))
print(digest, rng.random(), rng.integers(0, 1000))
"""


def test_digests_and_rng_draws_are_identical_across_processes_and_hash_seeds(
    tmp_path: Path,
) -> None:
    outputs = []
    for hash_seed in ("0", "1", "777"):
        completed = subprocess.run(
            [sys.executable, "-c", _DIGEST_PROBE, str(tmp_path / f"{hash_seed}.parquet")],
            env={**os.environ, "PYTHONHASHSEED": hash_seed},
            capture_output=True,
            text=True,
            check=True,
        )
        outputs.append(completed.stdout.strip())

    # Reproducibility across runs is what makes cache keys and digests trustworthy.
    assert len(set(outputs)) == 1
    assert outputs[0] == _probe_result(tmp_path / "in-process.parquet")


def test_a_write_that_fails_midway_leaves_no_partial_file_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_after_starting(table: object, handle: object, **options: object) -> None:
        handle.write(b"PAR1 this write is cut short")  # type: ignore[attr-defined]
        raise OSError("disk full")

    monkeypatch.setattr(pq, "write_table", fail_after_starting)
    target = tmp_path / "ir" / "antenna.parquet"
    with pytest.raises(OSError, match="disk full"):
        write_ir_parquet(MaterializedIrKind.ANTENNA_GAIN_GRID, antenna_table(), target)

    assert list(target.parent.iterdir()) == []


def test_write_refuses_to_expose_a_file_that_fails_validation(tmp_path: Path) -> None:
    path = tmp_path / "broken.parquet"
    with pytest.raises(SchemaValidationError):
        write_ir_parquet(
            MaterializedIrKind.ANTENNA_GAIN_GRID, antenna_table().drop(["gain_db"]), path
        )
    assert not path.exists()
