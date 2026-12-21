"""Loading raw field-device exports into normalized columns.

Every ``DataAdapterPlugin`` starts from :func:`load_raw`, which accepts CSV, JSON (an
array of records), and Parquet files and returns a :class:`RawTable`: one typed Arrow
array per column, keyed by the column name in lower case with surrounding whitespace
removed. Anything that cannot be read or typed is reported as
:class:`SchemaValidationError` before any adaptation starts.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import unquote, urlsplit

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.csv
import pyarrow.parquet as pq

from wsim.contracts import SchemaValidationError

SUPPORTED_FORMATS = (".csv", ".json", ".parquet")


def local_path(raw_uri: str) -> Path:
    """Interpret a raw-data URI: a filesystem path or a ``file://`` URL."""
    if raw_uri.startswith("file://"):
        parts = urlsplit(raw_uri)
        return Path(unquote(parts.path))
    return Path(raw_uri)


class RawTable:
    """The normalized columns of one raw export."""

    def __init__(self, columns: dict[str, pa.Array], *, uri: str) -> None:
        self._columns = columns
        self.uri = uri
        self.num_rows = next((len(column) for column in columns.values()), 0)

    def column(self, name: str) -> pa.Array:
        return self._columns[name]

    def has(self, name: str) -> bool:
        return name in self._columns

    def require(self, *names: str) -> None:
        """Raise :class:`SchemaValidationError` listing every missing required column."""
        missing = [name for name in names if name not in self._columns]
        if missing:
            raise SchemaValidationError(
                f"raw data {self.uri!r} is missing required columns: {', '.join(missing)}",
                details={"uri": self.uri, "missing_columns": missing},
            )

    def floats(self, name: str) -> npt.NDArray[np.float64]:
        """A numeric column as float64, with ``NaN`` where the raw value is null."""
        array = self._columns[name]
        if not (pa.types.is_integer(array.type) or pa.types.is_floating(array.type)):
            raise _wrong_type(self.uri, name, "numbers", array.type)
        casted = array.cast(pa.float64())
        return np.asarray(casted.to_numpy(zero_copy_only=False), dtype=np.float64)

    def float_lists(self, name: str) -> list[npt.NDArray[np.float64] | None]:
        """A list-of-numbers column as one float64 array per row (``None`` where null)."""
        array = self._columns[name]
        if not (pa.types.is_list(array.type) or pa.types.is_fixed_size_list(array.type)):
            raise _wrong_type(self.uri, name, "a list of numbers", array.type)
        element_type = array.type.value_type  # ListType and FixedSizeListType alike
        if not (pa.types.is_integer(element_type) or pa.types.is_floating(element_type)):
            raise _wrong_type(self.uri, name, "a list of numbers", array.type)
        return [
            None if values is None else np.asarray(values, dtype=np.float64)
            for values in list(array.cast(pa.list_(pa.float64())).to_pylist())
        ]

    def texts(self, name: str) -> list[str | None]:
        """A string column as Python strings (``None`` where null)."""
        array = self._columns[name]
        if not (pa.types.is_string(array.type) or pa.types.is_large_string(array.type)):
            raise _wrong_type(self.uri, name, "text", array.type)
        return list(array.to_pylist())

    def is_text(self, name: str) -> bool:
        arrow_type = self._columns[name].type
        return bool(pa.types.is_string(arrow_type) or pa.types.is_large_string(arrow_type))


def _wrong_type(uri: str, name: str, expected: str, found: object) -> SchemaValidationError:
    return SchemaValidationError(
        f"raw column {name!r} in {uri!r} must hold {expected}, found Arrow type {found}",
        details={"uri": uri, "column": name, "expected": expected, "found_type": str(found)},
    )


def load_raw(raw_uri: str) -> RawTable:
    """Read a CSV, JSON, or Parquet export into normalized columns."""
    path = local_path(raw_uri)
    if not path.is_file():
        raise SchemaValidationError(
            f"raw data file {raw_uri!r} not found", details={"uri": raw_uri}
        )
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_FORMATS:
        raise SchemaValidationError(
            f"unsupported raw data format {suffix!r} in {raw_uri!r}: expected one of"
            f" {', '.join(SUPPORTED_FORMATS)}",
            details={"uri": raw_uri, "found_format": suffix, "supported": list(SUPPORTED_FORMATS)},
        )
    try:
        if suffix == ".csv":
            table = pa.csv.read_csv(path)
        elif suffix == ".json":
            table = _read_json(path)
        else:
            table = pq.read_table(path)
    except (OSError, ValueError, pa.ArrowException) as exc:
        raise SchemaValidationError(
            f"raw data file {raw_uri!r} could not be parsed as {suffix}: {exc}",
            details={"uri": raw_uri, "format": suffix},
        ) from exc

    columns: dict[str, pa.Array] = {}
    for name, column in zip(table.column_names, table.columns, strict=True):
        array = column.combine_chunks()
        if pa.types.is_null(array.type):
            continue  # a key that is null in every record carries no data
        normalized = str(name).strip().lower()
        if normalized in columns:
            raise SchemaValidationError(
                f"raw data {raw_uri!r} has two columns that both normalize to {normalized!r}",
                details={"uri": raw_uri, "column": normalized},
            )
        columns[normalized] = array
    return RawTable(columns, uri=raw_uri)


def _read_json(path: Path) -> pa.Table:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, list) or not all(isinstance(record, dict) for record in document):
        raise SchemaValidationError(
            f"raw JSON {str(path)!r} must be an array of records (objects), found"
            f" {type(document).__name__}",
            details={"uri": str(path), "expected": "array of objects"},
        )
    return pa.Table.from_pylist(document)
