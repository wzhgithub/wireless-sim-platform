"""Canonical ``Materialized IR`` codecs and the cached ``Materialized Plugin`` runner."""

from wsim.materializer.ir_formats import (
    IR_SCHEMA_VERSION,
    ir_arrow_schema,
    read_ir_parquet,
    validate_ir_table,
    write_ir_parquet,
)

__all__ = [
    "IR_SCHEMA_VERSION",
    "ir_arrow_schema",
    "read_ir_parquet",
    "validate_ir_table",
    "write_ir_parquet",
]
