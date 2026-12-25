"""What the engine reports at ``collect``, verified before it becomes a run's result.

The engine reports a finished run by naming four files in its output directory and the SHA-256
of each: ``summary.json``, ``packet_trace.parquet``, ``event_trace.parquet`` and — when the run
allocated ``Physical Resource Block`` s — ``prb_trace.parquet``. Nothing it says is taken on
trust. A file must be inside the run's output directory, must hash to the digest declared for
it, must belong to the run that was asked for, and must be a trace of the canonical form the
platform's own writers produce. A report that fails any of these never becomes a result.

``summary.json`` is the engine's own envelope::

    {
      "format": "wsim-lena-run-summary/1",
      "build_plan_digest": "<sha256 of the BuildPlan the run was made from>",
      "seed": 42,
      "sim_time_s": 60.0,
      "metrics_summary": { ...the fields of SimulationMetricsSummary... },
      "termination_reason": "completed",
      "warnings": [],
      "handovers": 14,
      "slot_duration_s": 0.0005
    }

``prb_trace.parquet`` holds exactly the rows of ``PrbAllocationEntry`` — a slot, a node, a
direction and a span of blocks — in the canonical trace form; ``slot_duration_s`` in the summary
says how long a slot is. A checkpoint is ``{"format": "wsim-lena-checkpoint/1", "sim_time_s":
12.0, ...}`` around whatever state the engine needs to resume.

Nothing here is trusted beyond that. A number that is not finite is refused wherever one is read,
which includes ``1e999``: it is valid JSON and reads as an infinity without any constant being
named. A trace in the canonical form is refused when its content cannot be held: a failure reason
that is not one of the platform's, an event payload that is not a JSON object, a packet or an
event holding a number that is NaN or infinite.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
from pydantic import ValidationError

from wsim.contracts import (
    ArtifactIntegrityError,
    EngineExecutionError,
    ResourceNotFoundError,
    SchemaValidationError,
    SimulationMetricsSummary,
    SimulationRunOutput,
)
from wsim.contracts.twin import PrbAllocationEntry
from wsim.engine_lena.protocol import engine_failure
from wsim.engine_lena.workspace import LenaRunWorkspace
from wsim.runtime.trace import (
    TraceEvent,
    read_event_trace_parquet,
    read_packet_trace_parquet,
)
from wsim.store.artifacts import sha256_of_file
from wsim.store.parquet import read_canonical_parquet, write_canonical_parquet

#: ``format`` of the run summary and of a checkpoint.
SUMMARY_FORMAT = "wsim-lena-run-summary/1"
CHECKPOINT_FORMAT = "wsim-lena-checkpoint/1"

SUMMARY_FILE = "summary.json"
PACKET_TRACE_FILE = "packet_trace.parquet"
EVENT_TRACE_FILE = "event_trace.parquet"
PRB_TRACE_FILE = "prb_trace.parquet"
#: Where the engine writes the checkpoint the ``checkpoint`` command asks for.
CHECKPOINT_FILE = "checkpoint_out.json"

PRB_TRACE_KIND = "prb_trace"

#: Each published file and the member of the ``collect`` answer that names it.
OUTPUTS: tuple[tuple[str, str], ...] = (
    (SUMMARY_FILE, "summary_path"),
    (PACKET_TRACE_FILE, "packet_trace_path"),
    (EVENT_TRACE_FILE, "event_trace_path"),
    (PRB_TRACE_FILE, "prb_trace_path"),
)

_TRACE_FORMAT = "wsim-run-trace"
_TRACE_VERSION = "1.0"
_TRACE_METADATA: Mapping[str, str] = {
    "wsim.format": _TRACE_FORMAT,
    "wsim.trace_kind": PRB_TRACE_KIND,
    "wsim.trace_schema_version": _TRACE_VERSION,
}
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DIMENSIONLESS = {"unit": b"dimensionless"}


@dataclass(frozen=True, slots=True)
class LenaRunResults:
    """A finished run as the platform holds it, with what else the engine reported."""

    output: SimulationRunOutput
    """The run's result, as the runner archives it."""
    events: tuple[TraceEvent, ...]
    """The engine events of the run, for the run's event trace."""
    prb_allocations: tuple[PrbAllocationEntry, ...]
    """Every span of ``Physical Resource Block`` s the engine allocated, by slot."""
    digests: Mapping[str, str]
    """The SHA-256 of each published file, by file name."""


@dataclass(frozen=True, slots=True)
class _Summary:
    metrics: SimulationMetricsSummary
    termination_reason: str
    warnings: tuple[str, ...]


# ---------------------------------------------------------------------------
# The PRB trace
# ---------------------------------------------------------------------------


def prb_trace_schema() -> pa.Schema:
    """Arrow schema of the PRB trace: the flattened ``PrbAllocationEntry``."""
    return pa.schema(
        [
            pa.field("slot_index", pa.int64(), nullable=False, metadata=_DIMENSIONLESS),
            pa.field("node_id", pa.string(), nullable=False, metadata=_DIMENSIONLESS),
            pa.field("link_direction", pa.string(), nullable=False, metadata=_DIMENSIONLESS),
            pa.field("start_prb", pa.int64(), nullable=False, metadata=_DIMENSIONLESS),
            pa.field("prb_count", pa.int64(), nullable=False, metadata=_DIMENSIONLESS),
        ]
    )


def prb_trace_table(entries: Sequence[PrbAllocationEntry]) -> pa.Table:
    """The PRB trace table of ``entries``, in canonical row order."""
    ordered = sorted(
        entries,
        key=lambda entry: (entry.slot_index, entry.node_id, entry.link_direction, entry.start_prb),
    )
    return pa.table(
        {
            "slot_index": pa.array([entry.slot_index for entry in ordered], pa.int64()),
            "node_id": pa.array([entry.node_id for entry in ordered], pa.string()),
            "link_direction": pa.array([entry.link_direction for entry in ordered], pa.string()),
            "start_prb": pa.array([entry.start_prb for entry in ordered], pa.int64()),
            "prb_count": pa.array([entry.prb_count for entry in ordered], pa.int64()),
        },
        schema=prb_trace_schema(),
    )


def write_prb_trace_parquet(entries: Sequence[PrbAllocationEntry], path: Path) -> str:
    """Write the PRB trace to ``path`` in canonical row order; return the file's ``sha256``."""
    write_canonical_parquet(prb_trace_table(entries), path, metadata=_TRACE_METADATA)
    return sha256_of_file(path)


def read_prb_trace_parquet(path: Path | str) -> tuple[PrbAllocationEntry, ...]:
    """Read a PRB trace back into ``PrbAllocationEntry`` objects, in canonical row order.

    @raises SchemaValidationError: when the file is not a readable PRB trace of the canonical
        form, or a row is not a ``PrbAllocationEntry``.
    """
    location = Path(path)
    try:
        table, metadata = read_canonical_parquet(location)
    except (OSError, pa.ArrowException) as error:
        raise SchemaValidationError(
            f"{location} is not a readable Parquet run trace: {error}",
            details={"path": str(location), "reason": "unreadable_file"},
        ) from error
    if any(metadata.get(key) != value for key, value in _TRACE_METADATA.items()):
        raise SchemaValidationError(
            f"{location} is not a {PRB_TRACE_KIND} trace: it carries no {_TRACE_METADATA} metadata",
            details={"path": str(location), "reason": "not_a_run_trace", "found": dict(metadata)},
        )
    if not table.schema.remove_metadata().equals(prb_trace_schema(), check_metadata=True):
        raise SchemaValidationError(
            f"{location} does not follow the canonical {PRB_TRACE_KIND} trace schema",
            details={"path": str(location), "reason": "schema_mismatch"},
        )
    try:
        return tuple(PrbAllocationEntry.model_validate(row) for row in table.to_pylist())
    except ValidationError as error:
        raise SchemaValidationError(
            f"{location} holds a row that is not a PrbAllocationEntry",
            details={
                "path": str(location),
                "reason": "invalid_row",
                "errors": [
                    {"path": list(issue["loc"]), "message": issue["msg"]}
                    for issue in error.errors()
                ],
            },
        ) from error


# ---------------------------------------------------------------------------
# The collect answer
# ---------------------------------------------------------------------------


def _digest_member(path_member: str) -> str:
    return path_member.removesuffix("_path") + "_sha256"


def _published_files(
    answer: Mapping[str, Any], workspace: LenaRunWorkspace
) -> dict[str, tuple[Path, str]]:
    """Each file the answer names, checked for where it is and for what it hashes to."""
    published: dict[str, tuple[Path, str]] = {}
    for name, member in OUTPUTS:
        reported = answer.get(member)
        if reported is None:
            if name == PRB_TRACE_FILE:
                continue  # a run may allocate no Physical Resource Block at all
            raise engine_failure(
                f"the engine's answer to 'collect' names no {name}",
                reason="invalid_engine_output",
                member=member,
            )
        path = workspace.host_output_path(reported, member=member)
        if not path.is_file():
            raise engine_failure(
                f"the engine did not write the {name} it reported",
                reason="engine_output_missing",
                path=name,
                member=member,
            )
        declared = answer.get(_digest_member(member))
        if not isinstance(declared, str) or _SHA256.fullmatch(declared) is None:
            raise engine_failure(
                f"the engine declared no sha256 for {name}",
                reason="invalid_engine_output",
                member=_digest_member(member),
            )
        found = sha256_of_file(path)
        if found != declared:
            raise ArtifactIntegrityError(
                f"{name} does not hash to the sha256 the engine declared for it",
                details={
                    "path": name,
                    "expected_sha256": declared,
                    "found_sha256": found,
                },
            )
        published[name] = (path, declared)
    return published


def _invalid_output(message: str, **details: Any) -> EngineExecutionError:
    return engine_failure(
        f"the engine reported a run that cannot be read: {message}",
        reason="invalid_engine_output",
        **details,
    )


class _BadContent(ValueError):
    """A file in the canonical form whose content the platform cannot hold."""

    def __init__(
        self, message: str, *, column: str | None = None, violation: str | None = None
    ) -> None:
        super().__init__(message)
        self.column = column
        self.violation = violation


def _not_json(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON value")


def _finite_number(token: str) -> float:
    """A JSON number that fits a double. One that does not, such as ``1e999``, is refused."""
    value = float(token)
    if not math.isfinite(value):
        raise _BadContent(
            f"{token} is a number too large for a double", violation="not_a_finite_number"
        )
    return value


def _not_finite(name: str) -> Any:
    raise _BadContent(f"{name} is not a JSON value", violation="not_a_finite_number")


def _read_json(path: Path) -> dict[str, Any]:
    """Read a JSON document the engine wrote; refuse one that is not one, or holds no double.

    Every number in it must fit a double: a literal ``NaN`` or ``Infinity`` and a number too
    large for a double (``1e999``) are all refused here.
    """
    name = path.name
    try:
        parsed = json.loads(
            path.read_text(encoding="utf-8"), parse_constant=_not_json, parse_float=_finite_number
        )
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise _invalid_output(
            f"{name} is not a readable JSON document", path=name, cause=str(error)
        ) from error
    if not isinstance(parsed, dict):
        raise _invalid_output(f"{name} is not a JSON object", path=name)
    return parsed


def _read_summary(path: Path, *, build_plan_digest: str, seed: int) -> _Summary:
    document = _read_json(path)
    if document.get("format") != SUMMARY_FORMAT:
        raise _invalid_output(
            f"{SUMMARY_FILE} declares format {document.get('format')!r}, not {SUMMARY_FORMAT!r}",
            found_format=document.get("format"),
        )
    found_seed = document.get("seed")
    if document.get("build_plan_digest") != build_plan_digest or (
        isinstance(found_seed, bool) or found_seed != seed
    ):
        raise engine_failure(
            "the engine reported the result of another run: the BuildPlan digest or the seed in"
            f" {SUMMARY_FILE} is not this run's",
            reason="run_mismatch",
            expected_build_plan_digest=build_plan_digest,
            found_build_plan_digest=document.get("build_plan_digest"),
            expected_seed=seed,
            found_seed=found_seed,
        )
    try:
        metrics = SimulationMetricsSummary.model_validate(document.get("metrics_summary"))
    except ValidationError as error:
        raise _invalid_output(
            f"{SUMMARY_FILE} does not carry a metrics summary that fits the frozen"
            " SimulationMetricsSummary",
            errors=[
                {"path": list(issue["loc"]), "message": issue["msg"]} for issue in error.errors()
            ],
        ) from error
    termination = document.get("termination_reason")
    if not isinstance(termination, str) or not termination:
        raise _invalid_output(f"{SUMMARY_FILE} does not say why the run ended")
    warnings = document.get("warnings", [])
    if not isinstance(warnings, list) or not all(isinstance(item, str) for item in warnings):
        raise _invalid_output(f"{SUMMARY_FILE} does not carry warnings as a list of strings")
    return _Summary(metrics=metrics, termination_reason=termination, warnings=tuple(warnings))


def _require_finite_numbers(path: Path, table: pa.Table, name: str) -> None:
    """Refuse a trace in which a number is NaN or infinite: Parquet holds both, a double holds
    both, and a metric or a time that is neither cannot be reported."""
    for column in table.column_names:
        field = table.schema.field(column)
        if not pa.types.is_floating(field.type):
            continue
        for value in table.column(column).to_pylist():
            if value is not None and not math.isfinite(value):
                raise _BadContent(
                    f"a value of the column '{column}' is not a finite number", column=column
                )


def _checked_events(path: Path, name: str) -> tuple[TraceEvent, ...]:
    """Read the event trace and check what its reader takes as it finds it.

    ``read_event_trace_parquet`` parses each ``payload_json`` and holds whatever it finds. A
    payload that is not a JSON object, or that holds a number which is not finite, is refused
    here.
    """
    # The payloads are checked before the reader sees them: it raises its own plain error on a
    # payload that is not JSON, which would say less than the check does.
    table, _ = read_canonical_parquet(path)
    _require_finite_numbers(path, table, name)
    for index, text in enumerate(table.column("payload_json").to_pylist()):
        try:
            payload = json.loads(text, parse_constant=_not_finite, parse_float=_finite_number)
        except json.JSONDecodeError as error:
            raise _BadContent(
                f"the payload of event {index} is not JSON ({error})", violation="not_json"
            ) from error
        if not isinstance(payload, dict):
            raise _BadContent(
                f"the payload of event {index} is not a JSON object", violation="not_an_object"
            )
    return read_event_trace_parquet(path)


def load_run_results(
    answer: Mapping[str, Any],
    workspace: LenaRunWorkspace,
    *,
    build_plan_digest: str,
    seed: int,
    control_decisions: int,
) -> LenaRunResults:
    """Turn the engine's answer to ``collect`` into the run's result.

    ``build_plan_digest`` and ``seed`` identify the run the result must belong to.
    ``control_decisions`` is the number of ``Control Knob`` commits handed to the engine; the
    result reports it, because the control plane and not the engine keeps that count.

    Nothing the engine wrote is trusted beyond its digest and its canonical form: a trace whose
    content the platform cannot hold (a failure reason that is not one of the platform's, an
    event payload that is not a JSON object of finite numbers, a number that is NaN or infinite)
    is refused as the engine's fault too.

    @raises EngineExecutionError: when a reported file is not inside the output directory
        (``unsafe_output_path``), was not written, is declared without a usable digest, does not
        belong to this run, or cannot be read as what it holds (``invalid_engine_output``).
    @raises ArtifactIntegrityError: when a file does not hash to the digest declared for it.
    """
    published = _published_files(answer, workspace)
    summary = _read_summary(
        published[SUMMARY_FILE][0], build_plan_digest=build_plan_digest, seed=seed
    )
    packet_path = published[PACKET_TRACE_FILE][0]
    event_path = published[EVENT_TRACE_FILE][0]
    try:
        # The numbers are checked before the readers see them, so that a trace holding one
        # that is not finite is named by its column and not only refused.
        _require_finite_numbers(
            packet_path, read_canonical_parquet(packet_path)[0], PACKET_TRACE_FILE
        )
        records = read_packet_trace_parquet(packet_path)
        events = _checked_events(event_path, EVENT_TRACE_FILE)
        allocations: tuple[PrbAllocationEntry, ...] = ()
        if PRB_TRACE_FILE in published:
            prb_path = published[PRB_TRACE_FILE][0]
            _require_finite_numbers(prb_path, read_canonical_parquet(prb_path)[0], PRB_TRACE_FILE)
            allocations = read_prb_trace_parquet(prb_path)
    except (SchemaValidationError, ValueError, TypeError) as error:
        # A file the engine wrote in the wrong form, or holding what the platform cannot keep,
        # is the engine's fault and not the caller's.
        raise _invalid_output(
            f"a trace the engine wrote cannot be read as what it holds: {error}",
            column=getattr(error, "column", None),
            violation=getattr(error, "violation", None),
        ) from error
    output = SimulationRunOutput(
        metrics_summary=summary.metrics.model_copy(
            update={"control_decisions_count": control_decisions}
        ),
        packet_records=records,
        control_replay_entries=(),
        termination_reason=summary.termination_reason,
        warnings=summary.warnings,
    )
    return LenaRunResults(
        output=output,
        events=events,
        prb_allocations=allocations,
        digests={name: digest for name, (_, digest) in published.items()},
    )


# ---------------------------------------------------------------------------
# The checkpoint
# ---------------------------------------------------------------------------


def read_checkpoint(checkpoint_path: Path, expected_sha256: str) -> float:
    """Check a checkpoint and return the virtual time it was taken at.

    @raises ResourceNotFoundError: when there is no file at ``checkpoint_path``.
    @raises ArtifactIntegrityError: when the file does not hash to ``expected_sha256``.
    @raises SchemaValidationError: when the file is not a checkpoint of this engine. A number
        that is NaN, infinite or too large for a double makes it one.
    """
    location = Path(checkpoint_path)
    if not location.is_file():
        raise ResourceNotFoundError(
            f"there is no checkpoint at '{location}'",
            details={"path": str(location)},
        )
    found = sha256_of_file(location)
    if found != expected_sha256:
        raise ArtifactIntegrityError(
            f"the checkpoint at '{location}' does not hash to the sha256 it was recorded with",
            details={
                "path": str(location),
                "expected_sha256": expected_sha256,
                "found_sha256": found,
            },
        )
    try:
        document = json.loads(
            location.read_text(encoding="utf-8"),
            parse_constant=_not_json,
            parse_float=_finite_number,
        )
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise SchemaValidationError(
            f"the checkpoint at '{location}' is not a readable JSON document",
            details={"path": str(location), "reason": "unreadable_checkpoint"},
        ) from error
    if not isinstance(document, dict) or document.get("format") != CHECKPOINT_FORMAT:
        raise SchemaValidationError(
            f"the file at '{location}' is not a checkpoint of the ns-3 + 5G-LENA engine",
            details={"path": str(location), "reason": "not_a_checkpoint"},
        )
    sim_time_s = document.get("sim_time_s")
    if (
        isinstance(sim_time_s, bool)
        or not isinstance(sim_time_s, (int, float))
        or not math.isfinite(sim_time_s)
        or sim_time_s < 0.0
    ):
        raise SchemaValidationError(
            f"the checkpoint at '{location}' does not say at what virtual time it was taken",
            details={"path": str(location), "reason": "no_sim_time"},
        )
    return float(sim_time_s)
