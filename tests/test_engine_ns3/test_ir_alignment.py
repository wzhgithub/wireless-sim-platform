"""The four ``Materialized IR`` column contracts declared in C++ match the Python definitions.

``engine/src/ir_readers.hpp`` states, in C++, the columns of each canonical IR format.
``wsim.materializer.ir_formats.ir_arrow_schema`` is the authority. This module holds the two
together: it reads the declarations out of the header — so the check runs wherever the sources
are, compiler or not — and, when a host compiler is available, asks the built engine for the
contracts it actually compiled.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pyarrow as pa
import pytest

from wsim.contracts import MaterializedIrKind
from wsim.materializer import ir_arrow_schema

from . import support

HEADER = support.ENGINE_SOURCE_DIR / "ir_readers.hpp"

#: The header's `IrColumn` array for each kind.
DECLARATIONS = {
    MaterializedIrKind.ANTENNA_GAIN_GRID: "kAntennaGainGridColumns",
    MaterializedIrKind.CHANNEL_TRACE_TENSOR: "kChannelTraceTensorColumns",
    MaterializedIrKind.PER_LOOKUP_TABLE: "kPerLookupTableColumns",
    MaterializedIrKind.DISCRETE_EVENT_STREAM: "kDiscreteEventStreamColumns",
}

#: How the Arrow types of the canonical schema are spelled in the engine.
ENGINE_TYPE_OF_ARROW = {
    "double": "Float64",
    "int32": "Int32",
    "string": "String",
    "list<item: double>": "Float64List",
}
#: How the engine's `--export-ir-contracts` spells them.
ENGINE_TYPE_OF_EXPORT = {
    "float64": "Float64",
    "int32": "Int32",
    "string": "String",
    "list<double>": "Float64List",
}

_DECLARATION = re.compile(
    r"constexpr\s+IrColumn\s+(?P<array>\w+)\[\]\s*=\s*\{(?P<body>.*?)\};", re.DOTALL
)
# {"theta_deg", IrColumnType::Float64, false, "deg"}
_COLUMN = re.compile(
    r'\{\s*"(?P<name>[a-z0-9_]+)"\s*,\s*IrColumnType::(?P<type>\w+)\s*,\s*'
    r"(?P<nullable>true|false)\s*,\s*\"(?P<unit>[^\"]*)\"\s*\}"
)

Column = dict[str, str]


def declared_arrays() -> dict[str, list[Column]]:
    """Every `IrColumn` array in the header: its name and its columns."""
    arrays: dict[str, list[Column]] = {}
    for match in _DECLARATION.finditer(HEADER.read_text(encoding="utf-8")):
        columns = [
            {"name": name, "type": kind, "nullable": nullable, "unit": unit}
            for name, kind, nullable, unit in _COLUMN.findall(match["body"])
        ]
        assert columns, f"{match['array']} declares no columns"
        arrays[match["array"]] = columns
    return arrays


def declared_columns(kind: MaterializedIrKind) -> list[Column]:
    return declared_arrays()[DECLARATIONS[kind]]


def canonical_columns(kind: MaterializedIrKind) -> list[Column]:
    """The canonical Arrow schema of `kind`, in the header's vocabulary."""
    columns: list[Column] = []
    for field in ir_arrow_schema(kind):
        unit = (field.metadata or {}).get(b"unit")
        columns.append(
            {
                "name": field.name,
                "type": ENGINE_TYPE_OF_ARROW[str(field.type)],
                "nullable": "true" if field.nullable else "false",
                "unit": "" if unit is None else unit.decode("utf-8"),
            }
        )
    return columns


def test_the_header_declares_exactly_the_four_formats() -> None:
    assert set(declared_arrays()) == set(DECLARATIONS.values())
    for kind, expected in (
        (MaterializedIrKind.ANTENNA_GAIN_GRID, 3),
        (MaterializedIrKind.CHANNEL_TRACE_TENSOR, 14),
        (MaterializedIrKind.PER_LOOKUP_TABLE, 3),
        (MaterializedIrKind.DISCRETE_EVENT_STREAM, 5),
    ):
        assert len(declared_columns(kind)) == expected, kind


@pytest.mark.parametrize("kind", sorted(MaterializedIrKind, key=lambda kind: kind.value))
def test_declared_columns_match_the_canonical_schema(kind: MaterializedIrKind) -> None:
    """Names, order, Arrow types, nullability and units: identical on both sides."""
    declared = declared_columns(kind)
    assert declared == canonical_columns(kind)
    names = [column["name"] for column in declared]
    assert len(set(names)) == len(names), "a column is declared twice"


def test_every_nullable_measurement_is_nullable_on_both_sides() -> None:
    declared = declared_columns(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    nullable = {column["name"] for column in declared if column["nullable"] == "true"}
    canonical = {
        field.name
        for field in ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
        if field.nullable
    }
    assert nullable == canonical
    assert "sample_source" not in nullable
    assert "sinr_db" in nullable


def test_units_are_declared_with_their_physical_dimensions() -> None:
    units = {
        column["name"]: column["unit"] for kind in DECLARATIONS for column in declared_columns(kind)
    }
    assert units["theta_deg"] == "deg"
    assert units["gain_db"] == "dB"
    assert units["sim_time_s"] == "s"
    assert units["ref_signal_power_dbm"] == "dBm"
    assert units["ref_signal_psd_dbm_per_hz"] == "dBm/Hz"
    assert units["psd_freq_centers_hz"] == "Hz"
    assert units["per"] == "dimensionless"
    # Identifiers and enumerations carry no unit.
    assert units["sample_source"] == ""
    assert units["event_id"] == ""


def test_engine_reports_the_contracts_it_compiled(compiled_engine: Path) -> None:
    """The built engine's own statement of the contracts: `wsim_engine --export-ir-contracts`."""
    report = json.loads(
        subprocess.run(
            [str(compiled_engine), "--export-ir-contracts"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    assert report["format"] == "wsim-engine-ir-contracts/1"
    assert report["ir_format_id"] == "wsim-materialized-ir"
    formats = {entry["kind"]: entry for entry in report["formats"]}
    assert set(formats) == {kind.value for kind in MaterializedIrKind}
    for kind in MaterializedIrKind:
        entry = formats[kind.value]
        assert entry["ir_schema_version"] == "1.0"
        reported = [
            {
                "name": column["name"],
                "type": ENGINE_TYPE_OF_EXPORT[column["type"]],
                "nullable": str(column["nullable"]).lower(),
                "unit": column["unit"],
            }
            for column in entry["columns"]
        ]
        assert reported == canonical_columns(kind)
        assert reported == declared_columns(kind)


def test_arrow_type_spelling_is_the_one_the_mapping_relies_on() -> None:
    """A guard on the mapping above: pyarrow's spelling of the four types has not changed."""
    assert str(pa.float64()) == "double"
    assert str(pa.int32()) == "int32"
    assert str(pa.string()) == "string"
    assert str(pa.list_(pa.float64())) == "list<item: double>"
