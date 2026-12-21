"""Canonical, byte-deterministic Parquet serialization.

Every Parquet file the platform persists (canonical ``Collected Data Asset`` tables and
the four ``Materialized IR`` formats) is written through :func:`write_canonical_parquet`
so that equal content always yields equal bytes, hence one ``sha256`` and one
content-addressed object. Three things make that true:

* the writer options are pinned instead of inheriting pyarrow defaults,
* every column is combined into a single Arrow chunk, so the page layout does not depend
  on how the table was assembled, and
* file-level metadata keys are written in sorted order.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

_PARQUET_WRITE_OPTIONS: dict[str, Any] = {
    "version": "2.6",
    "data_page_version": "1.0",
    "compression": "snappy",
    "use_dictionary": True,
    "write_statistics": True,
    "store_schema": True,
}


def canonical_table(table: pa.Table, metadata: Mapping[str, str]) -> pa.Table:
    """Return ``table`` with sorted file-level metadata and one chunk per column."""
    merged: dict[bytes, bytes] = dict(table.schema.metadata or {})
    merged.update({key.encode("utf-8"): value.encode("utf-8") for key, value in metadata.items()})
    stamped = table.replace_schema_metadata(dict(sorted(merged.items())))
    return stamped.combine_chunks()


def write_canonical_parquet(table: pa.Table, path: Path, *, metadata: Mapping[str, str]) -> None:
    """Write ``table`` to ``path`` as a canonical Parquet file carrying ``metadata``."""
    pq.write_table(canonical_table(table, metadata), path, **_PARQUET_WRITE_OPTIONS)


def read_canonical_parquet(path: Path) -> tuple[pa.Table, dict[str, str]]:
    """Read a canonical Parquet file back into its table and UTF-8 file-level metadata."""
    table = pq.read_table(path)
    metadata = {
        key.decode("utf-8"): value.decode("utf-8")
        for key, value in (table.schema.metadata or {}).items()
    }
    return table, metadata
