"""The four canonical ``Materialized IR`` formats: Arrow schemas, validators, and codecs.

A ``Materialized IR`` file is a Parquet file whose Arrow table follows exactly one of
the layouts below (``ir_schema_version`` ``"1.0"``) and whose file-level metadata carries
``wsim.format`` (``"wsim-materialized-ir"``), ``wsim.ir_kind``, and
``wsim.ir_schema_version``. :func:`ir_arrow_schema` returns the canonical Arrow schema of
a kind; build tables with ``pa.table(columns, schema=ir_arrow_schema(kind))``.

Three rules hold for every format:

* Columns are exactly those listed below, with exactly those Arrow types. Extra columns
  and missing columns are both rejected.
* Every unit-bearing column declares its unit (shown in brackets) in its Arrow field
  metadata. A plugin may leave the unit undeclared, but never declares a wrong one;
  :func:`write_ir_parquet` always stamps the canonical unit.
* Row order is not part of the content. :func:`write_ir_parquet` sorts rows into the
  canonical order of each format, so equal content gives equal bytes and one ``sha256``.

``ANTENNA_GAIN_GRID`` -- one row per direction, forming a complete grid
    ``theta_deg`` float64 [deg], ``phi_deg`` float64 [deg], ``gain_db`` float64 [dB]
    (absolute gain). ``theta_deg`` lies in [0, 180] and ``phi_deg`` in [0, 360]; each
    axis takes strictly increasing values and every (theta, phi) cell appears once.
    Ordered by ``theta_deg``, then ``phi_deg``.

``CHANNEL_TRACE_TENSOR`` -- one row per directed link sample
    ``src_node_id``, ``src_interface_id``, ``dst_node_id``, ``dst_interface_id`` string
    (an empty interface id means the source did not identify the interface),
    ``sim_time_s`` float64 [s] (>= 0), then the nullable measurements ``path_loss_db``
    float64 [dB], ``sinr_db`` float64 [dB], ``ref_signal_power_dbm`` float64 [dBm]
    (S(t)), ``noise_plus_interference_dbm`` float64 [dBm], and the optional full PSD as
    four list<double> columns that are either all null or all present in a row:
    ``ref_signal_psd_dbm_per_hz`` [dBm/Hz], ``noise_plus_interference_psd_dbm_per_hz``
    [dBm/Hz], ``psd_freq_centers_hz`` [Hz] (positive, strictly increasing) and
    ``psd_bin_bandwidth_hz`` [Hz] (positive), one value per bin. The last column,
    ``sample_source``, is ``measured``, ``model``, ``hold_last``, ``unavailable`` or
    ``fallback_model``: a sample marked ``unavailable`` or ``fallback_model`` has no
    measurement at all, and every other sample has at least one. (src, dst, time) is
    unique. Ordered by the four endpoint columns, then ``sim_time_s``.

``PER_LOOKUP_TABLE`` -- a complete rectangular grid
    ``mcs`` int32 (>= 0), ``snr_db`` float64 [dB], ``per`` float64 (a probability in
    [0, 1]). Every (MCS, SNR) cell of the grid appears exactly once. Ordered by ``mcs``,
    then ``snr_db``.

``DISCRETE_EVENT_STREAM`` -- one row per event (the stream may be empty)
    ``event_id`` string (unique, non-empty), ``event_kind`` string (non-empty),
    ``sim_time_s`` float64 [s] (>= 0), ``target_id`` string in canonical target form
    (``node:<id>``, ``iface:<node>:<iface>``, ``subnet:<id>``, or ``global``), and
    ``payload_json`` string holding a JSON object. Ordered by ``sim_time_s``, then
    ``event_id``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import reduce
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.compute as pc

from wsim.contracts import MaterializedIrKind, SchemaValidationError
from wsim.store.artifacts import sha256_of_file
from wsim.store.parquet import read_canonical_parquet, write_canonical_parquet

IR_SCHEMA_VERSION = "1.0"
IR_FORMAT_ID = "wsim-materialized-ir"
METADATA_FORMAT_KEY = "wsim.format"
METADATA_KIND_KEY = "wsim.ir_kind"
METADATA_VERSION_KEY = "wsim.ir_schema_version"
UNIT_METADATA_KEY = b"unit"

CHANNEL_KEY_COLUMNS = ("src_node_id", "src_interface_id", "dst_node_id", "dst_interface_id")
CHANNEL_SCALAR_MEASUREMENTS = (
    "path_loss_db",
    "sinr_db",
    "ref_signal_power_dbm",
    "noise_plus_interference_dbm",
)
CHANNEL_PSD_COLUMNS = (
    "ref_signal_psd_dbm_per_hz",
    "noise_plus_interference_psd_dbm_per_hz",
    "psd_freq_centers_hz",
    "psd_bin_bandwidth_hz",
)
#: The PSD column that defines how many frequency bins a row has.
PSD_FREQUENCY_AXIS = "psd_freq_centers_hz"
SAMPLE_SOURCES: frozenset[str] = frozenset(
    {"measured", "model", "hold_last", "unavailable", "fallback_model"}
)
#: Sample sources that mark a sample as carrying no measurement of its own.
ABSENT_SAMPLE_SOURCES: frozenset[str] = frozenset({"unavailable", "fallback_model"})

_TARGET_ID_PATTERN = re.compile(r"(?:global|node:[^:\s]+|iface:[^:\s]+:[^:\s]+|subnet:[^:\s]+)")


@dataclass(frozen=True)
class IrColumn:
    """One canonical column: Arrow type, nullability, and physical unit (if any)."""

    name: str
    type: pa.DataType
    nullable: bool = False
    unit: str | None = None

    def to_field(self) -> pa.Field:
        metadata = {} if self.unit is None else {UNIT_METADATA_KEY: self.unit.encode("utf-8")}
        return pa.field(self.name, self.type, nullable=self.nullable, metadata=metadata)


_F64 = pa.float64()
_LIST_F64 = pa.list_(pa.float64())

_COLUMNS: dict[MaterializedIrKind, tuple[IrColumn, ...]] = {
    MaterializedIrKind.ANTENNA_GAIN_GRID: (
        IrColumn("theta_deg", _F64, unit="deg"),
        IrColumn("phi_deg", _F64, unit="deg"),
        IrColumn("gain_db", _F64, unit="dB"),
    ),
    MaterializedIrKind.CHANNEL_TRACE_TENSOR: (
        IrColumn("src_node_id", pa.string()),
        IrColumn("src_interface_id", pa.string()),
        IrColumn("dst_node_id", pa.string()),
        IrColumn("dst_interface_id", pa.string()),
        IrColumn("sim_time_s", _F64, unit="s"),
        IrColumn("path_loss_db", _F64, nullable=True, unit="dB"),
        IrColumn("sinr_db", _F64, nullable=True, unit="dB"),
        IrColumn("ref_signal_power_dbm", _F64, nullable=True, unit="dBm"),
        IrColumn("noise_plus_interference_dbm", _F64, nullable=True, unit="dBm"),
        IrColumn("ref_signal_psd_dbm_per_hz", _LIST_F64, nullable=True, unit="dBm/Hz"),
        IrColumn("noise_plus_interference_psd_dbm_per_hz", _LIST_F64, nullable=True, unit="dBm/Hz"),
        IrColumn("psd_freq_centers_hz", _LIST_F64, nullable=True, unit="Hz"),
        IrColumn("psd_bin_bandwidth_hz", _LIST_F64, nullable=True, unit="Hz"),
        IrColumn("sample_source", pa.string()),
    ),
    MaterializedIrKind.PER_LOOKUP_TABLE: (
        IrColumn("mcs", pa.int32()),
        IrColumn("snr_db", _F64, unit="dB"),
        IrColumn("per", _F64, unit="dimensionless"),
    ),
    MaterializedIrKind.DISCRETE_EVENT_STREAM: (
        IrColumn("event_id", pa.string()),
        IrColumn("event_kind", pa.string()),
        IrColumn("sim_time_s", _F64, unit="s"),
        IrColumn("target_id", pa.string()),
        IrColumn("payload_json", pa.string()),
    ),
}

#: Columns that order the rows of each format; together they are unique in every format.
_ORDER_KEYS: dict[MaterializedIrKind, tuple[str, ...]] = {
    MaterializedIrKind.ANTENNA_GAIN_GRID: ("theta_deg", "phi_deg"),
    MaterializedIrKind.CHANNEL_TRACE_TENSOR: CHANNEL_KEY_COLUMNS + ("sim_time_s",),
    MaterializedIrKind.PER_LOOKUP_TABLE: ("mcs", "snr_db"),
    MaterializedIrKind.DISCRETE_EVENT_STREAM: ("sim_time_s", "event_id"),
}


def ir_arrow_schema(
    kind: MaterializedIrKind, *, ir_schema_version: str = IR_SCHEMA_VERSION
) -> pa.Schema:
    """Return the canonical Arrow schema of one ``Materialized IR`` format.

    Build tables with ``pa.table(columns, schema=ir_arrow_schema(kind))`` so that column
    types, nullability, and units are right by construction.
    """
    _require_supported_version(ir_schema_version)
    return pa.schema([column.to_field() for column in _COLUMNS[kind]])


def validate_ir_table(
    kind: MaterializedIrKind,
    table: pa.Table,
    *,
    ir_schema_version: str = IR_SCHEMA_VERSION,
) -> None:
    """Raise :class:`SchemaValidationError` unless ``table`` is a valid IR of ``kind``.

    Validation covers the column set and Arrow types, declared units, nulls in key
    columns, physical value ranges, and the structural invariants of the format.
    """
    _require_supported_version(ir_schema_version)
    _validate_schema(kind, table)
    if table.num_rows == 0 and kind is not MaterializedIrKind.DISCRETE_EVENT_STREAM:
        raise _invalid(kind, f"a {kind.value} IR must not be empty", reason="empty")
    _STRUCTURAL_VALIDATORS[kind](table)


def write_ir_parquet(
    kind: MaterializedIrKind,
    table: pa.Table,
    path: Path,
    *,
    ir_schema_version: str = IR_SCHEMA_VERSION,
) -> str:
    """Validate ``table`` and write it to ``path`` as a canonical IR file.

    Columns are reordered, rows are sorted into canonical order, and units are stamped
    into the schema, so the returned ``sha256`` depends on content alone. Nothing is
    written when validation fails.
    """
    _require_supported_version(ir_schema_version)
    validate_ir_table(kind, table, ir_schema_version=ir_schema_version)
    schema = ir_arrow_schema(kind, ir_schema_version=ir_schema_version)
    ordered = table.select([column.name for column in _COLUMNS[kind]])
    typed = pa.Table.from_arrays(
        [ordered.column(index).cast(field.type) for index, field in enumerate(schema)],
        schema=schema,
    )
    canonical = typed.sort_by([(key, "ascending") for key in _ORDER_KEYS[kind]])
    path.parent.mkdir(parents=True, exist_ok=True)
    write_canonical_parquet(
        canonical,
        path,
        metadata={
            METADATA_FORMAT_KEY: IR_FORMAT_ID,
            METADATA_KIND_KEY: kind.value,
            METADATA_VERSION_KEY: ir_schema_version,
        },
    )
    return sha256_of_file(path)


def read_ir_parquet(
    path: Path | str,
    *,
    expected_kind: MaterializedIrKind | None = None,
    expected_schema_version: str | None = None,
) -> pa.Table:
    """Read and validate a canonical IR file; return its Arrow table.

    When ``expected_kind`` or ``expected_schema_version`` is given the file must declare
    exactly that kind or version. Files that are not readable Parquet, do not carry
    ``Materialized IR`` metadata, or break their declared format raise
    :class:`SchemaValidationError`.
    """
    location = Path(path)
    try:
        table, metadata = read_canonical_parquet(location)
    except (OSError, pa.ArrowException) as exc:
        raise SchemaValidationError(
            f"{location} is not a readable Parquet Materialized IR file: {exc}",
            details={"path": str(location), "reason": "unreadable_file"},
        ) from exc

    if metadata.get(METADATA_FORMAT_KEY) != IR_FORMAT_ID or METADATA_KIND_KEY not in metadata:
        raise SchemaValidationError(
            f"{location} is not a Materialized IR file: it carries no"
            f" {METADATA_KIND_KEY!r} metadata",
            details={"path": str(location), "reason": "not_materialized_ir"},
        )
    try:
        kind = MaterializedIrKind(metadata[METADATA_KIND_KEY])
    except ValueError as exc:
        raise SchemaValidationError(
            f"{location} declares unknown ir_kind {metadata[METADATA_KIND_KEY]!r}",
            details={"path": str(location), "reason": "unknown_ir_kind"},
        ) from exc
    if expected_kind is not None and kind is not expected_kind:
        raise SchemaValidationError(
            f"{location} declares ir_kind {kind.value}, expected {expected_kind.value}",
            details={
                "path": str(location),
                "declared_kind": kind.value,
                "expected_kind": expected_kind.value,
                "reason": "kind_mismatch",
            },
        )
    version = metadata.get(METADATA_VERSION_KEY, "")
    if expected_schema_version is not None and version != expected_schema_version:
        raise SchemaValidationError(
            f"{location} declares ir_schema_version {version!r}, expected"
            f" {expected_schema_version!r}",
            details={
                "path": str(location),
                "declared_ir_schema_version": version,
                "expected_ir_schema_version": expected_schema_version,
                "reason": "ir_schema_version_mismatch",
            },
        )
    validate_ir_table(kind, table, ir_schema_version=version)
    return table


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


def _require_supported_version(ir_schema_version: str) -> None:
    if ir_schema_version != IR_SCHEMA_VERSION:
        raise SchemaValidationError(
            f"unsupported ir_schema_version {ir_schema_version!r}: this platform writes"
            f" and reads {IR_SCHEMA_VERSION!r}",
            details={
                "ir_schema_version": ir_schema_version,
                "supported": [IR_SCHEMA_VERSION],
                "reason": "unsupported_ir_schema_version",
            },
        )


def _invalid(kind: MaterializedIrKind, message: str, **details: Any) -> SchemaValidationError:
    return SchemaValidationError(
        f"invalid {kind.value} IR: {message}", details={"ir_kind": kind.value, **details}
    )


def _any_true(mask: Any) -> bool:
    """Whether any row of a boolean mask is set (nulls count as not set)."""
    return bool(pc.any(pc.fill_null(mask, False)).as_py())


def _validate_schema(kind: MaterializedIrKind, table: pa.Table) -> None:
    names = set(table.column_names)
    expected = _COLUMNS[kind]
    missing = [column.name for column in expected if column.name not in names]
    if missing:
        raise _invalid(
            kind,
            "missing required columns: " + ", ".join(missing),
            missing_columns=missing,
        )
    unknown = sorted(names - {column.name for column in expected})
    if unknown:
        raise _invalid(
            kind,
            "unknown columns are not part of the canonical format: " + ", ".join(unknown),
            unknown_columns=unknown,
        )

    for column in expected:
        field = table.schema.field(column.name)
        data = table.column(column.name)
        if not field.type.equals(column.type):
            raise _invalid(
                kind,
                f"column {column.name} must have Arrow type {column.type}, found {field.type}",
                column=column.name,
            )
        if not column.nullable and data.null_count > 0:
            raise _invalid(
                kind,
                f"column {column.name} must not contain nulls",
                column=column.name,
            )
        # A plugin may leave the unit undeclared (the canonical schema stamps it on write),
        # but it must never declare a unit that disagrees with the canonical one.
        declared_unit = (field.metadata or {}).get(UNIT_METADATA_KEY)
        declared = None if declared_unit is None else declared_unit.decode("utf-8")
        if declared is not None and declared != column.unit:
            raise _invalid(
                kind,
                f"unit mismatch for column {column.name}: expected {column.unit!r},"
                f" found {declared!r}",
                column=column.name,
                expected_unit=column.unit,
                declared_unit=declared,
            )


def _numbers(table: pa.Table, name: str) -> npt.NDArray[np.float64]:
    """A non-null float64 column as a NumPy array."""
    return np.asarray(table.column(name).to_numpy(zero_copy_only=False), dtype=np.float64)


def _require_finite(kind: MaterializedIrKind, table: pa.Table, names: Sequence[str]) -> None:
    for name in names:
        column = table.column(name)
        finite = pc.fill_null(pc.is_finite(column), True)
        if not bool(pc.all(finite).as_py()):
            raise _invalid(kind, f"column {name} must contain only finite values", column=name)


def _validate_rectangular_grid(
    kind: MaterializedIrKind,
    table: pa.Table,
    first: str,
    second: str,
) -> None:
    """Require unique (first, second) cells covering every combination of both axes."""
    a = _numbers(table, first)
    b = _numbers(table, second)
    order = np.lexsort((b, a))
    a, b = a[order], b[order]
    if np.any((a[1:] == a[:-1]) & (b[1:] == b[:-1])):
        raise _invalid(
            kind,
            f"duplicate ({first}, {second}) cells: every grid cell must appear exactly once",
            reason="duplicate_cells",
        )
    axis_a = np.unique(a).size
    axis_b = np.unique(b).size
    if a.size != axis_a * axis_b:
        raise _invalid(
            kind,
            f"the table is not a complete rectangular grid: {a.size} rows for"
            f" {axis_a} x {axis_b} = {axis_a * axis_b} ({first}, {second}) cells",
            reason="incomplete_grid",
        )


def _validate_antenna_gain_grid(table: pa.Table) -> None:
    kind = MaterializedIrKind.ANTENNA_GAIN_GRID
    _require_finite(kind, table, ("theta_deg", "phi_deg", "gain_db"))
    for name, limit in (("theta_deg", 180.0), ("phi_deg", 360.0)):
        values = _numbers(table, name)
        if values.min() < 0.0 or values.max() > limit:
            raise _invalid(
                kind,
                f"column {name} must lie in [0, {limit:g}] degrees, found"
                f" [{values.min():g}, {values.max():g}]",
                column=name,
            )
    _validate_rectangular_grid(kind, table, "theta_deg", "phi_deg")


def _validate_per_lookup_table(table: pa.Table) -> None:
    kind = MaterializedIrKind.PER_LOOKUP_TABLE
    mcs = _numbers(table, "mcs")
    if mcs.min() < 0:
        raise _invalid(kind, "column mcs must be >= 0", column="mcs")
    _require_finite(kind, table, ("snr_db", "per"))
    error_rate = _numbers(table, "per")
    if error_rate.min() < 0.0 or error_rate.max() > 1.0:
        raise _invalid(
            kind,
            f"column per is a probability and must lie in [0, 1], found"
            f" [{error_rate.min():g}, {error_rate.max():g}]",
            column="per",
        )
    _validate_rectangular_grid(kind, table, "mcs", "snr_db")


def _validate_channel_trace_tensor(table: pa.Table) -> None:
    kind = MaterializedIrKind.CHANNEL_TRACE_TENSOR
    for name in ("src_node_id", "dst_node_id"):
        if _any_true(pc.equal(pc.utf8_length(table.column(name)), 0)):
            raise _invalid(
                kind,
                f"column {name} must not be empty: a trace sample needs both endpoints",
                column=name,
            )
    times = table.column("sim_time_s")
    if _any_true(pc.invert(pc.fill_null(pc.is_finite(times), False))):
        raise _invalid(
            kind, "column sim_time_s must contain only finite values", column="sim_time_s"
        )
    if _any_true(pc.less(times, 0.0)):
        raise _invalid(kind, "column sim_time_s must be >= 0", column="sim_time_s")

    sources = table.column("sample_source")
    if _any_true(pc.invert(pc.is_in(sources, value_set=pa.array(sorted(SAMPLE_SOURCES))))):
        raise _invalid(
            kind,
            "column sample_source must be one of: " + ", ".join(sorted(SAMPLE_SOURCES)),
            column="sample_source",
        )

    counts = table.group_by([*CHANNEL_KEY_COLUMNS, "sim_time_s"]).aggregate(
        [("sim_time_s", "count")]
    )
    if pc.max(counts.column("sim_time_s_count")).as_py() > 1:
        raise _invalid(
            kind,
            "duplicate link samples: (src, dst, sim_time_s) must be unique",
            reason="duplicate_samples",
        )

    _require_finite(kind, table, CHANNEL_SCALAR_MEASUREMENTS)
    present = {
        name: pc.invert(pc.is_null(table.column(name)))
        for name in (*CHANNEL_SCALAR_MEASUREMENTS, *CHANNEL_PSD_COLUMNS)
    }
    measured = reduce(pc.or_, present.values())
    for source in sorted(ABSENT_SAMPLE_SOURCES):
        offending = pc.and_(pc.equal(sources, source), measured)
        if _any_true(offending):
            raise _invalid(
                kind,
                f"rows with sample_source={source!r} must not carry measurements",
                column="sample_source",
            )
    is_absent = pc.is_in(sources, value_set=pa.array(sorted(ABSENT_SAMPLE_SOURCES)))
    if _any_true(pc.and_(pc.invert(is_absent), pc.invert(measured))):
        raise _invalid(
            kind,
            "every available sample needs at least one measurement, but some rows are"
            " available without any measurement",
            column="sample_source",
        )
    _validate_psd(kind, table, present)


def _validate_psd(kind: MaterializedIrKind, table: pa.Table, present: dict[str, Any]) -> None:
    """Check the optional full-PSD vectors, using the frequency axis as the bin count."""
    has_psd = present[PSD_FREQUENCY_AXIS]
    for name in CHANNEL_PSD_COLUMNS:
        if _any_true(pc.xor(has_psd, present[name])):
            raise _invalid(
                kind,
                "the PSD columns must be either all null or all present in a row",
                column=name,
                reason="inconsistent_psd_columns",
            )
    psd_rows = table.filter(has_psd)
    if psd_rows.num_rows == 0:
        return
    axis = psd_rows.column(PSD_FREQUENCY_AXIS)
    bin_count = pc.list_value_length(axis)
    if pc.min(bin_count).as_py() < 1:
        raise _invalid(
            kind,
            f"PSD column {PSD_FREQUENCY_AXIS} must hold at least one frequency bin",
            column=PSD_FREQUENCY_AXIS,
        )
    for name in CHANNEL_PSD_COLUMNS:
        column = psd_rows.column(name)
        if _any_true(pc.not_equal(pc.list_value_length(column), bin_count)):
            raise _invalid(
                kind,
                f"PSD column {name} must hold exactly one value per frequency bin,"
                f" like {PSD_FREQUENCY_AXIS}",
                column=name,
            )
        if _any_true(pc.invert(pc.fill_null(pc.is_finite(pc.list_flatten(column)), False))):
            raise _invalid(kind, f"PSD column {name} must contain only finite values", column=name)
    bandwidth = pc.list_flatten(psd_rows.column("psd_bin_bandwidth_hz"))
    if _any_true(pc.invert(pc.fill_null(pc.greater(bandwidth, 0.0), False))):
        raise _invalid(
            kind,
            "PSD column psd_bin_bandwidth_hz must be > 0 Hz in every bin",
            column="psd_bin_bandwidth_hz",
        )
    for centers in axis.to_pylist():
        if not all(center > 0.0 for center in centers) or not all(
            lower < upper for lower, upper in zip(centers, centers[1:], strict=False)
        ):
            raise _invalid(
                kind,
                "PSD column psd_freq_centers_hz must be > 0 Hz and strictly increasing",
                column=PSD_FREQUENCY_AXIS,
            )


def _validate_discrete_event_stream(table: pa.Table) -> None:
    kind = MaterializedIrKind.DISCRETE_EVENT_STREAM
    for name in ("event_id", "event_kind"):
        if _any_true(pc.equal(pc.utf8_length(table.column(name)), 0)):
            raise _invalid(kind, f"column {name} must not be empty", column=name)
    ids = table.column("event_id")
    if table.num_rows and pc.count_distinct(ids).as_py() != table.num_rows:
        raise _invalid(kind, "duplicate event_id values", column="event_id")
    times = table.column("sim_time_s")
    if _any_true(pc.invert(pc.fill_null(pc.is_finite(times), False))):
        raise _invalid(
            kind, "column sim_time_s must contain only finite values", column="sim_time_s"
        )
    if _any_true(pc.less(times, 0.0)):
        raise _invalid(kind, "column sim_time_s must be >= 0", column="sim_time_s")
    targets = table.column("target_id").to_pylist()
    payloads = table.column("payload_json").to_pylist()
    for target, payload in zip(targets, payloads, strict=True):
        if _TARGET_ID_PATTERN.fullmatch(target) is None:
            raise _invalid(
                kind,
                f"target_id {target!r} is not a canonical target id (node:<id>,"
                " iface:<node>:<iface>, subnet:<id>, or global)",
                column="target_id",
            )
        try:
            decoded = json.loads(payload)
        except ValueError as exc:
            raise _invalid(
                kind, f"payload_json {payload!r} is not valid JSON", column="payload_json"
            ) from exc
        if not isinstance(decoded, dict):
            raise _invalid(
                kind, f"payload_json {payload!r} must encode a JSON object", column="payload_json"
            )


#: Invariants of each format that go beyond names, types, units, and nullability.
_STRUCTURAL_VALIDATORS: dict[MaterializedIrKind, Callable[[pa.Table], None]] = {
    MaterializedIrKind.ANTENNA_GAIN_GRID: _validate_antenna_gain_grid,
    MaterializedIrKind.CHANNEL_TRACE_TENSOR: _validate_channel_trace_tensor,
    MaterializedIrKind.PER_LOOKUP_TABLE: _validate_per_lookup_table,
    MaterializedIrKind.DISCRETE_EVENT_STREAM: _validate_discrete_event_stream,
}
