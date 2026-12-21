"""Turning what the engine wrote into a ``SimulationRunOutput``.

The engine reports a run in ``run_result.json``:

* ``format`` names the envelope, and ``build_plan_digest`` and ``seed`` echo the run it belongs
  to — so a result can never be mistaken for the result of another plan or seed;
* ``metrics_summary``, ``packet_records`` and ``warnings`` are the frozen models' fields;
* ``packet_trace`` is either ``null`` or names a Parquet file in the output directory that holds
  the packet records instead of the inline array, for runs too large to serialize as JSON.

Nothing the engine writes is trusted: the envelope must be the one expected for this run, every
record must satisfy the frozen ``PacketEventRecord`` model, and a Parquet trace must hash to the
digest the engine declared for it and have exactly the columns of the trace contract.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import ValidationError

from wsim.contracts import (
    ArtifactIntegrityError,
    EngineExecutionError,
    PacketEventRecord,
    SimulationMetricsSummary,
    SimulationRunOutput,
)
from wsim.engine_ns3.process import excerpt
from wsim.store.artifacts import sha256_of_file

#: `format` of the run result envelope (see ``engine/src/control.cpp``).
RESULT_FORMAT = "wsim-engine-run-result/1"

#: The columns of a Parquet packet trace: the fields of the frozen ``PacketEventRecord``, with
#: the four ``lineage`` fields written flat.
PACKET_TRACE_SCHEMA: pa.Schema = pa.schema(
    [
        pa.field("sim_time_s", pa.float64(), nullable=False),
        pa.field("flow_id", pa.string(), nullable=False),
        pa.field("flow_packet_id", pa.string(), nullable=False),
        pa.field("hop_id", pa.int64(), nullable=False),
        pa.field("transmission_id", pa.string(), nullable=False),
        pa.field("attempt_id", pa.int64(), nullable=False),
        pa.field("src_node_id", pa.string(), nullable=False),
        pa.field("src_interface_id", pa.string(), nullable=False),
        pa.field("dst_node_id", pa.string(), nullable=False),
        pa.field("dst_interface_id", pa.string(), nullable=False),
        pa.field("delivered_hop", pa.bool_(), nullable=False),
        pa.field("delivered_e2e", pa.bool_(), nullable=False),
        pa.field("rx_power_dbm", pa.float64()),
        pa.field("interference_dbm", pa.float64()),
        pa.field("noise_dbm", pa.float64()),
        pa.field("effective_sinr_db", pa.float64()),
        pa.field("per", pa.float64()),
        pa.field("failure_reason", pa.string()),
        pa.field("rng_stream_id", pa.string(), nullable=False),
    ]
)

_LINEAGE_FIELDS = ("flow_id", "flow_packet_id", "hop_id", "transmission_id", "attempt_id")

# Top-level members of the envelope that are not the run's outcome.
_ENVELOPE_FIELDS = frozenset(
    {"format", "engine", "build_plan_digest", "seed", "warnings", "packet_trace"}
)


def _invalid(message: str, **details: Any) -> EngineExecutionError:
    return EngineExecutionError(
        f"the engine wrote an invalid run result: {message}", details=details
    )


def _records_of(items: object, where: str) -> list[PacketEventRecord]:
    if not isinstance(items, list):
        raise _invalid(f"'{where}' is not an array", member=where, found=type(items).__name__)
    records: list[PacketEventRecord] = []
    for index, item in enumerate(items):
        try:
            records.append(PacketEventRecord.model_validate(item))
        except ValidationError as error:
            raise _invalid(
                f"packet record {index} of '{where}' does not fit the frozen PacketEventRecord",
                member=where,
                index=index,
                record=item,
                errors=[
                    {"path": list(issue["loc"]), "message": issue["msg"], "type": issue["type"]}
                    for issue in error.errors()
                ],
            ) from error
    return records


def _trace_records(trace: object, out_dir: Path) -> list[PacketEventRecord]:
    """Read the Parquet packet trace the result names, after checking it."""
    if not isinstance(trace, dict):
        raise _invalid("'packet_trace' is neither null nor an object", packet_trace=trace)
    name = trace.get("path")
    if not isinstance(name, str) or not name or "/" in name or "\\" in name or name in (".", ".."):
        raise _invalid("'packet_trace.path' must be a plain file name", packet_trace_path=name)
    path = out_dir / name
    if not path.is_file():
        raise _invalid("the packet trace the result names was not written", packet_trace_path=name)
    digest = sha256_of_file(path)
    if digest != trace.get("sha256"):
        raise ArtifactIntegrityError(
            f"the packet trace '{name}' does not hash to the sha256 the engine declared for it",
            details={
                "path": name,
                "expected_sha256": trace.get("sha256"),
                "found_sha256": digest,
            },
        )
    try:
        table = pq.read_table(path)
    except pa.ArrowException as error:
        raise _invalid(
            f"the packet trace '{name}' is not a readable Parquet file",
            packet_trace_path=name,
            cause=str(error),
        ) from error
    if table.schema.names != PACKET_TRACE_SCHEMA.names:
        raise _invalid(
            f"the packet trace '{name}' does not have the columns of the packet trace contract",
            packet_trace_path=name,
            expected_columns=PACKET_TRACE_SCHEMA.names,
            found_columns=table.schema.names,
        )
    for column in table.column_names:
        if not table.schema.field(column).type.equals(PACKET_TRACE_SCHEMA.field(column).type):
            raise _invalid(
                f"column '{column}' of the packet trace '{name}' has the wrong Arrow type",
                packet_trace_path=name,
                column=column,
                expected_type=str(PACKET_TRACE_SCHEMA.field(column).type),
                found_type=str(table.schema.field(column).type),
            )
    rows = table.to_pylist()
    if isinstance(trace.get("rows"), int) and trace["rows"] != len(rows):
        raise _invalid(
            f"the packet trace '{name}' holds a different number of rows than the engine declared",
            packet_trace_path=name,
            declared_rows=trace["rows"],
            found_rows=len(rows),
        )
    records: list[PacketEventRecord] = []
    for index, row in enumerate(rows):
        lineage = {field: row.pop(field) for field in _LINEAGE_FIELDS}
        item = {**row, "lineage": lineage}
        try:
            records.append(PacketEventRecord.model_validate(item))
        except ValidationError as error:
            raise _invalid(
                f"row {index} of the packet trace '{name}' does not fit the frozen "
                "PacketEventRecord",
                packet_trace_path=name,
                index=index,
                errors=[
                    {"path": list(issue["loc"]), "message": issue["msg"], "type": issue["type"]}
                    for issue in error.errors()
                ],
            ) from error
    return records


def load_run_output(
    result_path: Path,
    *,
    out_dir: Path,
    build_plan_digest: str,
    seed: int,
    control_decisions: int,
) -> SimulationRunOutput:
    """Read the run result at `result_path` and return it as a ``SimulationRunOutput``.

    `build_plan_digest` and `seed` identify the run the result must belong to.
    `control_decisions` is the number of Control Knob commits that was handed to the engine; the
    result reports it, because the control plane and not the engine keeps that count.

    @raises EngineExecutionError: when the result is missing, unreadable, belongs to another
        run, or breaks the frozen models in any way.
    @raises ArtifactIntegrityError: when a Parquet packet trace does not match its digest.
    """
    try:
        text = result_path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise _invalid(
            "the engine reported success but wrote no run result",
            result_path=str(result_path),
        ) from error
    except OSError as error:
        raise _invalid(
            "the run result cannot be read", result_path=str(result_path), cause=str(error)
        ) from error
    try:
        document = json.loads(text)
    except ValueError as error:
        raise _invalid(
            "run_result.json is not valid JSON",
            result_path=str(result_path),
            cause=str(error),
            result=excerpt(text),
        ) from error
    if not isinstance(document, dict):
        raise _invalid("run_result.json is not a JSON object", found=type(document).__name__)

    format_name = document.get("format")
    if format_name != RESULT_FORMAT:
        raise _invalid(
            f"'format' is {format_name!r}, expected {RESULT_FORMAT!r}",
            found_format=format_name,
        )
    if document.get("build_plan_digest") != build_plan_digest:
        raise _invalid(
            "the result belongs to a different BuildPlan",
            reason="build_plan_digest_mismatch",
            expected=build_plan_digest,
            found=document.get("build_plan_digest"),
        )
    if document.get("seed") != seed or isinstance(document.get("seed"), bool):
        raise _invalid(
            "the result belongs to a different seed",
            reason="seed_mismatch",
            expected=seed,
            found=document.get("seed"),
        )

    try:
        metrics = SimulationMetricsSummary.model_validate(document.get("metrics_summary"))
    except ValidationError as error:
        raise _invalid(
            "'metrics_summary' does not fit the frozen SimulationMetricsSummary",
            metrics_summary=document.get("metrics_summary"),
            errors=[
                {"path": list(issue["loc"]), "message": issue["msg"], "type": issue["type"]}
                for issue in error.errors()
            ],
        ) from error

    termination = document.get("termination_reason")
    if not isinstance(termination, str) or not termination:
        raise _invalid("'termination_reason' must be a non-empty string", found=termination)
    warnings = document.get("warnings", [])
    if not isinstance(warnings, list) or not all(isinstance(item, str) for item in warnings):
        raise _invalid("'warnings' must be an array of strings", warnings=warnings)

    trace = document.get("packet_trace")
    if trace is not None:
        records = _trace_records(trace, out_dir)
    elif "packet_records" in document:
        records = _records_of(document["packet_records"], "packet_records")
    else:
        raise _invalid("the result holds neither packet records nor a packet trace")

    return SimulationRunOutput(
        metrics_summary=metrics.model_copy(update={"control_decisions_count": control_decisions}),
        packet_records=tuple(records),
        termination_reason=termination,
        warnings=tuple(warnings),
    )


__all__ = ["PACKET_TRACE_SCHEMA", "RESULT_FORMAT", "load_run_output"]
