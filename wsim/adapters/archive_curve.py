"""``ARCHIVE_CURVE``: a curve archived from an earlier simulation or a field trial.

A comparison of algorithms, or of a run against an earlier one, needs a curve that was made
before: the queue model of an ns-3 run, or a reference curve measured in a field trial. Such an
archive is a raw file (CSV, JSON, or Parquet) in one of two tables:

- **long**: one row per point, with the columns ``series_id``, ``metric_name``, ``value`` and a
  time axis, plus the optional ``unit`` and ``origin`` of the point;
- **wide**: one row per window or instant, with a time axis and one numeric column per metric.
  A wide table may name the series of each row in a ``series_id`` column, and the unit and the
  origin of its metrics in ``unit`` and ``origin`` columns; a row that names no series belongs
  to the series ``default``.

The time axis is ``window_index``, the number of a statistics window counted from zero, or
``sim_time_s``, the virtual time in seconds. A table may carry both. One curve is given on the
same axis throughout: a series' metric whose points are partly on one axis and partly on the
other is refused.

The canonical asset is one long Parquet table with the columns ``series_id``, ``metric_name``,
``window_index``, ``sim_time_s``, ``value``, ``unit`` and ``origin``, one row per point, sorted
by series, by metric and by time. It is written through :func:`write_canonical_parquet`, so the
same curve gives the same bytes, and so the same ``sha256``, whatever the order of its rows in
the raw file and whatever the format of that file. The file says what it is in its file-level
metadata: ``wsim.format`` is ``wsim-archive-curve`` and ``wsim.schema_version`` is ``1.0``.

Every value must be a finite number on a whole window or a time that is zero or more. An archive
that is empty, names no time axis, holds a value that is not a finite number, or gives one point
two different values, is refused with :class:`SchemaValidationError`.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from wsim.adapters.canonical import (
    ALIGNMENT_POLICY_KEY,
    ASSET_KIND_KEY,
    ASSET_SCHEMA_VERSION,
    ASSET_SCHEMA_VERSION_KEY,
    AUDIT_KEY,
    BINDING_MAP_KEY,
    unit_map,
    validate_binding,
)
from wsim.adapters.raw import SUPPORTED_FORMATS, local_path
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    SchemaValidationError,
    canonical_json_bytes,
)
from wsim.materializer.ir_formats import IrColumn
from wsim.store.artifacts import sha256_of_file
from wsim.store.parquet import write_canonical_parquet

#: The ``wsim.format`` a canonical archive curve carries in its file-level metadata.
ARCHIVE_CURVE_FORMAT = "wsim-archive-curve"
#: The ``wsim.schema_version`` a canonical archive curve carries.
ARCHIVE_CURVE_SCHEMA_VERSION = "1.0"
FORMAT_KEY = "wsim.format"
SCHEMA_VERSION_KEY = "wsim.schema_version"

#: The series a point of a wide table belongs to when its row names no series.
DEFAULT_SERIES_ID = "default"

WINDOW_AXIS, TIME_AXIS = "window_index", "sim_time_s"
AXES = (WINDOW_AXIS, TIME_AXIS)
#: Columns of a wide table that describe its metrics without being one.
DESCRIPTORS = ("series_id", "unit", "origin")

ARCHIVE_CURVE_SCHEMA = pa.schema(
    [
        IrColumn("series_id", pa.string()).to_field(),
        IrColumn("metric_name", pa.string()).to_field(),
        IrColumn(WINDOW_AXIS, pa.int64(), nullable=True).to_field(),
        IrColumn(TIME_AXIS, pa.float64(), nullable=True, unit="s").to_field(),
        IrColumn("value", pa.float64()).to_field(),
        IrColumn("unit", pa.string(), nullable=True).to_field(),
        IrColumn("origin", pa.string(), nullable=True).to_field(),
    ]
)
ARCHIVE_CURVE_COLUMNS = tuple(ARCHIVE_CURVE_SCHEMA.names)

# One point: the series, the metric, where it stands on each axis, its value, unit and origin.
_Point = tuple[str, str, int | None, float | None, float, str | None, str | None]


@dataclass(frozen=True)
class ArchiveCurve:
    """One curve of an archive: the values one metric of one series takes along its time axis.

    Exactly one of ``window_index`` and ``sim_time_s`` is set unless the archive gave both.
    """

    series_id: str
    metric_name: str
    window_index: tuple[int, ...] | None
    sim_time_s: tuple[float, ...] | None
    values: tuple[float, ...]
    unit: str | None
    origin: str | None


@dataclass(frozen=True)
class ArchiveCurveTable:
    """Every curve of one canonical archive-curve file, in canonical order."""

    curves: tuple[ArchiveCurve, ...]
    table: pa.Table
    metadata: dict[str, str]

    def curve(self, series_id: str, metric_name: str) -> ArchiveCurve:
        """One curve; :class:`KeyError` when the archive holds no such series or metric."""
        for archived in self.curves:
            if archived.series_id == series_id and archived.metric_name == metric_name:
                return archived
        raise KeyError((series_id, metric_name))


class ArchiveCurveAdapter:
    """Turn a raw archive into a canonical ``ARCHIVE_CURVE`` asset."""

    kind = DataAssetKind.ARCHIVE_CURVE

    def convert(
        self,
        raw_uri: str,
        asset_id: str,
        version: str,
        binding: BindingMap,
        policy: DataAlignmentPolicy,
        out_dir: Path,
    ) -> CollectedDataAsset:
        """Ingest ``raw_uri`` into a canonical Parquet asset staged under ``out_dir``.

        The ``Binding Map`` and the ``DataAlignmentPolicy`` are recorded with the asset and
        translate nothing here: an archived curve names series and times as the simulation or
        the trial that made it did, and is not a field export to be aligned.
        """
        validate_binding(binding)
        points = _settled(_points_of(_read_table(raw_uri), raw_uri), raw_uri)

        columns: dict[str, list[Any]] = {name: [] for name in ARCHIVE_CURVE_COLUMNS}
        for series_id, metric_name, window, time, value, unit, origin in points:
            columns["series_id"].append(series_id)
            columns["metric_name"].append(metric_name)
            columns[WINDOW_AXIS].append(window)
            columns[TIME_AXIS].append(time)
            columns["value"].append(value)
            columns["unit"].append(unit)
            columns["origin"].append(origin)
        # What the file says about itself is read off the curve alone. How the raw file was
        # written, or how many identical points it repeated, must not give one curve two digests.
        curves = sorted({(point[0], point[1]) for point in points})
        series_count = len({series_id for series_id, _ in curves})
        audit = {
            "series_count": series_count,
            "curve_count": len(curves),
            "points": len(points),
        }
        path = Path(out_dir) / f"{_safe(asset_id)}__{_safe(version)}.parquet"
        write_canonical_parquet(
            pa.table(columns, schema=ARCHIVE_CURVE_SCHEMA),
            path,
            metadata={
                FORMAT_KEY: ARCHIVE_CURVE_FORMAT,
                SCHEMA_VERSION_KEY: ARCHIVE_CURVE_SCHEMA_VERSION,
                ASSET_KIND_KEY: self.kind.value,
                ASSET_SCHEMA_VERSION_KEY: ASSET_SCHEMA_VERSION,
                BINDING_MAP_KEY: canonical_json_bytes(binding).decode("utf-8"),
                ALIGNMENT_POLICY_KEY: canonical_json_bytes(policy).decode("utf-8"),
                AUDIT_KEY: canonical_json_bytes(audit).decode("utf-8"),
            },
        )
        return CollectedDataAsset(
            asset_id=asset_id,
            version=version,
            kind=self.kind,
            uri=str(path),
            sha256=sha256_of_file(path),
            schema_version=ASSET_SCHEMA_VERSION,
            unit_map=unit_map(ARCHIVE_CURVE_SCHEMA),
            source_note=(
                f"{self.kind.value} asset schema {ASSET_SCHEMA_VERSION}; format"
                f" {ARCHIVE_CURVE_FORMAT} {ARCHIVE_CURVE_SCHEMA_VERSION}; series={series_count};"
                f" curves={audit['curve_count']}; points={audit['points']}"
            ),
        )


def read_archive_curve_parquet(path: Path) -> ArchiveCurveTable:
    """Read a canonical archive-curve file back into its curves.

    A file that is missing, cannot be read as Parquet, is not an archive curve as the adapter
    writes one, or holds no curve point, is refused with :class:`SchemaValidationError`.
    """
    where = str(path)
    if not path.is_file():
        raise _refused(where, "missing_file", message=f"archive curve file {where!r} not found")
    try:
        table = pq.read_table(path)
    except (OSError, pa.ArrowException) as exc:
        raise _refused(
            where, "unreadable_file", message=f"file {where!r} cannot be read as Parquet: {exc}"
        ) from exc
    metadata = {
        key.decode("utf-8"): value.decode("utf-8")
        for key, value in (table.schema.metadata or {}).items()
    }
    if (
        metadata.get(FORMAT_KEY) != ARCHIVE_CURVE_FORMAT
        or metadata.get(SCHEMA_VERSION_KEY) != ARCHIVE_CURVE_SCHEMA_VERSION
        or table.schema.names != list(ARCHIVE_CURVE_COLUMNS)
        or [field.type for field in table.schema] != [field.type for field in ARCHIVE_CURVE_SCHEMA]
    ):
        raise _refused(
            where,
            "not_an_archive_curve",
            message=f"file {where!r} is not an archive curve of format {ARCHIVE_CURVE_FORMAT}"
            f" {ARCHIVE_CURVE_SCHEMA_VERSION}",
        )
    if table.num_rows == 0:
        raise _refused(
            where,
            "empty_archive",
            message=f"file {where!r} is shaped like an archive curve but holds no curve point",
        )
    return ArchiveCurveTable(curves=_curves_of(table), table=table, metadata=metadata)


# ---------------------------------------------------------------------------
# reading the raw table
# ---------------------------------------------------------------------------


def _read_table(raw_uri: str) -> pa.Table:
    """The raw export as one Arrow table, its column names in lower case without surrounding
    whitespace.

    The other adapters start from :func:`wsim.adapters.raw.load_raw`. This one reads the table
    itself because a wide table is found by listing the columns that are neither a time axis nor
    a descriptor, and a ``RawTable`` does not say which columns it holds.
    """
    path = local_path(raw_uri)
    if not path.is_file():
        raise _refused(raw_uri, "missing_file", message=f"raw data file {raw_uri!r} not found")
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_FORMATS:
        raise _refused(
            raw_uri,
            "unsupported_format",
            message=f"unsupported raw data format {suffix!r} in {raw_uri!r}: expected one of"
            f" {', '.join(SUPPORTED_FORMATS)}",
        )
    try:
        if suffix == ".csv":
            table = pa.csv.read_csv(path)
        elif suffix == ".json":
            document = _load_json(path)
            if not isinstance(document, list) or not all(isinstance(row, dict) for row in document):
                raise ValueError("expected an array of records (objects)")
            table = _records_table(document, raw_uri)
        else:
            table = pq.read_table(path)
    except (OSError, ValueError, pa.ArrowException) as exc:
        raise _refused(
            raw_uri,
            "unreadable_file",
            message=f"raw data file {raw_uri!r} could not be parsed as {suffix}: {exc}",
        ) from exc

    columns: dict[str, pa.Array] = {}
    for name, column in zip(table.column_names, table.columns, strict=True):
        array = column.combine_chunks()
        # A column that is null in every row is kept: it may be a metric with no value at all,
        # which is refused by its name, and not dropped without a word.
        normalized = str(name).strip().lower()
        if normalized in columns:
            raise _refused(
                raw_uri,
                "duplicate_column",
                message=f"raw data {raw_uri!r} has two columns that both read as {normalized!r}",
            )
        columns[normalized] = array
    return pa.table(columns)


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _records_table(records: list[dict[str, Any]], uri: str) -> pa.Table:
    """One Arrow table of JSON records, with a column for every key of every record.

    The records are read key by key. Read row by row, a key that only later records carry
    would be left out of the table, and so out of the archive, without a word.
    """
    keys = list(dict.fromkeys(key for record in records for key in record))
    columns: dict[str, pa.Array] = {}
    for key in keys:
        try:
            columns[key] = pa.array([record.get(key) for record in records])
        except (pa.ArrowException, OverflowError, TypeError, ValueError) as exc:
            # A value no column of a table can hold, such as an integer past what Arrow holds.
            raise _refused(
                uri,
                "unreadable_column",
                message=f"raw column {key!r} in archive {uri!r} cannot be read as a table column:"
                f" {exc}",
                column=key,
            ) from exc
    return pa.table(columns)


# ---------------------------------------------------------------------------
# the points of the raw table
# ---------------------------------------------------------------------------


def _points_of(table: pa.Table, uri: str) -> list[_Point]:
    """Every point of the raw table, not yet checked for agreement with the other points."""
    if table.num_rows == 0:
        raise _refused(uri, "empty_archive", message=f"archive {uri!r} holds no curve point")
    axes = [name for name in AXES if name in table.column_names]
    if not axes:
        raise _refused(
            uri,
            "missing_time_axis",
            message=f"archive {uri!r} names no time axis: it needs a column named {WINDOW_AXIS!r}"
            f" or {TIME_AXIS!r}",
        )
    rows = table.num_rows
    windows = _windows(table, uri)
    times = _times(table, uri)
    for row in range(rows):
        if windows[row] is None and times[row] is None:
            raise _bad(uri, axes[0], row, "must name a window or a time in every row")
    shared = _Columns(
        series=_names(table, "series_id", uri, default=DEFAULT_SERIES_ID),
        units=_labels(table, "unit", uri),
        origins=_labels(table, "origin", uri),
        windows=windows,
        times=times,
    )
    if "metric_name" in table.column_names:
        return _long_points(table, uri, shared)
    return _wide_points(table, uri, axes, shared)


@dataclass(frozen=True)
class _Columns:
    """What every point taken from one row of a raw table shares."""

    series: list[str]
    units: list[str | None]
    origins: list[str | None]
    windows: list[int | None]
    times: list[float | None]


def _long_points(table: pa.Table, uri: str, shared: _Columns) -> list[_Point]:
    missing = [name for name in ("series_id", "value") if name not in table.column_names]
    if missing:
        raise _refused(
            uri,
            "missing_columns",
            message=f"archive {uri!r} names its metrics in a metric_name column and so needs"
            f" {', '.join(missing)} too",
        )
    series, units, origins, windows, times = (
        shared.series,
        shared.units,
        shared.origins,
        shared.windows,
        shared.times,
    )
    metrics = _names(table, "metric_name", uri)
    values = _numbers(table, "value", uri)
    points: list[_Point] = []
    for row in range(table.num_rows):
        points.append(
            (
                series[row],
                metrics[row],
                windows[row],
                times[row],
                _finite(values[row], uri, "value", row),
                units[row],
                origins[row],
            )
        )
    return points


def _wide_points(table: pa.Table, uri: str, axes: list[str], shared: _Columns) -> list[_Point]:
    metrics = [name for name in table.column_names if name not in axes and name not in DESCRIPTORS]
    if not metrics:
        raise _refused(
            uri,
            "missing_columns",
            message=f"archive {uri!r} holds no metric column: it needs a numeric column other than"
            f" {', '.join((*axes, *DESCRIPTORS))}",
        )
    series, units, origins, windows, times = (
        shared.series,
        shared.units,
        shared.origins,
        shared.windows,
        shared.times,
    )
    points: list[_Point] = []
    for metric in metrics:
        # A column that is neither an axis, a descriptor nor a number is named here and refused:
        # leaving it out without a word could hide a metric that did not read as numbers.
        values = _numbers(table, metric, uri)
        for row in range(table.num_rows):
            points.append(
                (
                    series[row],
                    metric,
                    windows[row],
                    times[row],
                    _finite(values[row], uri, metric, row),
                    units[row],
                    origins[row],
                )
            )
    return points


def _numbers(table: pa.Table, name: str, uri: str) -> list[float | None]:
    """A numeric column as float64, with ``None`` where the raw value is null."""
    array = table.column(name).combine_chunks()
    if pa.types.is_null(array.type):
        return [None] * len(array)
    if not (pa.types.is_integer(array.type) or pa.types.is_floating(array.type)):
        raise _wrong_type(uri, name, "numbers", array.type)
    try:
        numbers: list[float | None] = array.cast(pa.float64()).to_pylist()
    except (pa.ArrowInvalid, OverflowError) as exc:
        # An integer too large to be kept as a float64, such as one past 2**53, which a float
        # cannot hold exactly.
        raise _refused(
            uri,
            "number_out_of_range",
            message=f"raw column {name!r} in archive {uri!r} holds a number too large to be kept"
            f" as a curve's number: {exc}",
            column=name,
        ) from exc
    return numbers


def _finite(value: float | None, uri: str, name: str, row: int) -> float:
    """One value of a curve, which must be a finite number."""
    if value is None or not math.isfinite(value):
        raise _bad(uri, name, row, "must hold a finite number in every row")
    return value


def _windows(table: pa.Table, uri: str) -> list[int | None]:
    if WINDOW_AXIS not in table.column_names:
        return [None] * table.num_rows
    windows: list[int | None] = []
    for row, value in enumerate(_numbers(table, WINDOW_AXIS, uri)):
        if value is None:
            windows.append(None)
            continue
        if value < 0 or value != int(value):
            raise _bad(
                uri, WINDOW_AXIS, row, "must hold a whole number, zero or more, in every row"
            )
        windows.append(int(value))
    return windows


def _times(table: pa.Table, uri: str) -> list[float | None]:
    if TIME_AXIS not in table.column_names:
        return [None] * table.num_rows
    times: list[float | None] = []
    for row, value in enumerate(_numbers(table, TIME_AXIS, uri)):
        if value is not None and not (math.isfinite(value) and value >= 0):
            raise _bad(uri, TIME_AXIS, row, "must hold a finite number, zero or more, in every row")
        times.append(value)
    return times


def _names(table: pa.Table, name: str, uri: str, *, default: str | None = None) -> list[str]:
    """A text column in which every row names something.

    A column that is not there is ``default`` in every row, where a default is given. A value
    that is null or blank names nothing, and is refused.
    """
    if name not in table.column_names:
        if default is None:
            raise _refused(
                uri,
                "missing_columns",
                message=f"archive {uri!r} has no column {name!r}, which names a curve",
                column=name,
            )
        return [default] * table.num_rows
    names: list[str] = []
    for row, value in enumerate(_texts(table, name, uri)):
        if value is None or not value.strip():
            raise _bad(uri, name, row, "must name something, and not a blank, in every row")
        names.append(value)
    return names


def _labels(table: pa.Table, name: str, uri: str) -> list[str | None]:
    """An optional text column: ``None`` where the column is not there or the value is null."""
    if name not in table.column_names:
        return [None] * table.num_rows
    return _texts(table, name, uri)


def _texts(table: pa.Table, name: str, uri: str) -> list[str | None]:
    """A text column as text, with ``None`` where the raw value is null."""
    array = table.column(name).combine_chunks()
    if pa.types.is_null(array.type):
        return [None] * len(array)
    if not (pa.types.is_string(array.type) or pa.types.is_large_string(array.type)):
        raise _wrong_type(uri, name, "text", array.type)
    texts: list[str | None] = array.to_pylist()
    return texts


# ---------------------------------------------------------------------------
# whether the points agree with each other
# ---------------------------------------------------------------------------


def _settled(points: list[_Point], uri: str) -> list[_Point]:
    """The points without their identical duplicates, in canonical order.

    Two points of one series' metric may not stand at the same place on the time axis with
    different values, units or origins; and a series' metric is given on one time axis
    throughout and kept in one unit and one origin.
    """
    seen: dict[tuple[str, str, int | None, float | None], _Point] = {}
    places: dict[tuple[str, str], str] = {}
    kept: dict[tuple[str, str, int | None, float | None], _Point] = {}
    for point in points:
        series_id, metric_name, window, time, _value, unit, origin = point
        curve = (series_id, metric_name)
        on = (
            f"{WINDOW_AXIS} and {TIME_AXIS}"
            if window is not None and time is not None
            else WINDOW_AXIS
            if window is not None
            else TIME_AXIS
        )
        if places.setdefault(curve, on) != on:
            raise _refused(
                uri,
                "mixed_time_axes",
                message=f"in archive {uri!r} the metric {metric_name!r} of series {series_id!r} is"
                f" given on {places[curve]} in some rows and on {on} in others: a curve is given"
                " on one time axis throughout",
            )
        earlier = seen.get((series_id, metric_name, window, time))
        if earlier is not None:
            if earlier[4:] != point[4:]:
                raise _refused(
                    uri,
                    "conflicting_points",
                    message=f"in archive {uri!r} two points of the metric {metric_name!r} of"
                    f" series {series_id!r} stand at the same place on the time axis with"
                    " different values, units or origins",
                )
            continue
        seen[(series_id, metric_name, window, time)] = point
        kept[(series_id, metric_name, window, time)] = point
    ordered = sorted(kept.values(), key=_order)
    _one_unit_each(ordered, uri, lambda point: point[5], "unit", "inconsistent_unit")
    _one_unit_each(ordered, uri, lambda point: point[6], "origin", "inconsistent_origin")
    return ordered


def _order(point: _Point) -> tuple[str, str, float, float]:
    series_id, metric_name, window, time, _value, _unit, _origin = point
    return (
        series_id,
        metric_name,
        -1.0 if window is None else float(window),
        -1.0 if time is None else time,
    )


def _one_unit_each(
    points: Sequence[_Point],
    uri: str,
    of_point: Callable[[_Point], str | None],
    what: str,
    reason: str,
) -> None:
    """Refuse a curve whose points do not all name the same ``what``, or all name none."""
    kept: dict[tuple[str, str], str | None] = {}
    for point in points:
        curve = (point[0], point[1])
        if kept.setdefault(curve, of_point(point)) != of_point(point):
            raise _refused(
                uri,
                reason,
                message=f"in archive {uri!r} the metric {point[1]!r} of series {point[0]!r} is"
                f" given with more than one {what}: {kept[curve]!r} and {of_point(point)!r}",
            )


# ---------------------------------------------------------------------------
# reading the curves of a canonical table
# ---------------------------------------------------------------------------


def _curves_of(table: pa.Table) -> tuple[ArchiveCurve, ...]:
    series = table.column("series_id").to_pylist()
    metrics = table.column("metric_name").to_pylist()
    windows = table.column(WINDOW_AXIS).to_pylist()
    times = table.column(TIME_AXIS).to_pylist()
    values = table.column("value").to_pylist()
    units = table.column("unit").to_pylist()
    origins = table.column("origin").to_pylist()
    curves: list[ArchiveCurve] = []
    start = 0
    for row in range(table.num_rows + 1):
        if row < table.num_rows and (series[row], metrics[row]) == (series[start], metrics[start]):
            continue
        span = range(start, row)
        curves.append(
            ArchiveCurve(
                series_id=series[start],
                metric_name=metrics[start],
                window_index=None if windows[start] is None else tuple(windows[at] for at in span),
                sim_time_s=None if times[start] is None else tuple(times[at] for at in span),
                values=tuple(values[at] for at in span),
                unit=units[start],
                origin=origins[start],
            )
        )
        start = row
    return tuple(curves)


# ---------------------------------------------------------------------------
# refusals
# ---------------------------------------------------------------------------


def _safe(text: str) -> str:
    return (
        "".join(
            character if character.isalnum() or character in "._-" else "_" for character in text
        )
        or "x"
    )


def _refused(uri: str, reason: str, *, message: str, **details: Any) -> SchemaValidationError:
    return SchemaValidationError(message, details={"uri": uri, "reason": reason, **details})


def _bad(uri: str, column: str, row: int, rule: str) -> SchemaValidationError:
    return _refused(
        uri,
        "invalid_column",
        message=f"raw column {column!r} in archive {uri!r} {rule}; row {row} does not",
        column=column,
        row=row,
    )


def _wrong_type(uri: str, column: str, expected: str, found: pa.DataType) -> SchemaValidationError:
    return _refused(
        uri,
        "wrong_column_type",
        message=f"raw column {column!r} in archive {uri!r} must hold {expected}, found Arrow"
        f" type {found}",
        column=column,
        expected=expected,
        found_type=str(found),
    )
