"""Canonical Parquet traces archived with every run: packet trace, engine event trace, control log.

Every trace is written through :func:`wsim.store.parquet.write_canonical_parquet` and sorted into
its canonical row order first, so equal content always yields equal bytes and one ``sha256``:
repeating a deterministic run stores the very same object (Level 1 deterministic reproduction).

Three artifacts make up a run's trace, each addressed in ``RunManifest.artifact_checksums`` by
its category name (``packet_trace``, ``event_trace``, ``control_replay_log``):

``packet_trace``
    One row per hop transmission attempt, exactly the fields of
    :class:`~wsim.contracts.PacketEventRecord` flattened. A record either delivered its hop
    (``delivered_hop``) or names exactly one unified failure reason in ``failure_reason``.
``event_trace``
    Engine events (``TraceEvent``): knob-commit lifecycle, graph recomputation, jammer and fault
    state, and every adjudication of the Unified Per-Packet Adjudication Chain.
``control_replay_log``
    The ``ControlReplayEntry`` list a ``ControlStepHook`` returned, for ``ACTION_LOG_REPLAY``.
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import pyarrow as pa
import pyarrow.parquet as pq

from wsim.contracts import (
    ControlReplayEntry,
    FailureReasonCode,
    PacketEventRecord,
    PacketLineage,
    SchemaValidationError,
)
from wsim.store.artifacts import sha256_of_file
from wsim.store.parquet import read_canonical_parquet, write_canonical_parquet

TRACE_SCHEMA_VERSION = "1.0"
_FORMAT_KEY = "wsim.format"
_KIND_KEY = "wsim.trace_kind"
_VERSION_KEY = "wsim.trace_schema_version"

PACKET_TRACE_CATEGORY = "packet_trace"
EVENT_TRACE_CATEGORY = "event_trace"
CONTROL_LOG_CATEGORY = "control_replay_log"
TRACE_SUFFIX = ".parquet"

_OBJECTS_DIRNAME = "objects"
_DIGEST_PREFIX_CHARS = 2


def trace_uri(category: str, sha256: str, suffix: str = TRACE_SUFFIX) -> str:
    """Store-relative URI of the trace object ``category`` stored under ``sha256``."""
    return f"{_OBJECTS_DIRNAME}/{category}/{sha256[:_DIGEST_PREFIX_CHARS]}/{sha256}{suffix}"


def packet_trace_uri(sha256: str) -> str:
    """Store-relative URI of the packet trace whose checksum a ``RunManifest`` records."""
    return trace_uri(PACKET_TRACE_CATEGORY, sha256)


# ---------------------------------------------------------------------------
# Packet trace
# ---------------------------------------------------------------------------

_LINEAGE_COLUMNS: tuple[tuple[str, str, pa.DataType], ...] = (
    ("flow_id", "flow_id", pa.string()),
    ("flow_packet_id", "flow_packet_id", pa.string()),
    ("hop_id", "hop_id", pa.int32()),
    ("transmission_id", "transmission_id", pa.string()),
    ("attempt_id", "attempt_id", pa.int32()),
)

_PACKET_COLUMNS: tuple[tuple[str, pa.DataType, bool, str | None], ...] = (
    ("sim_time_s", pa.float64(), False, "s"),
    ("src_node_id", pa.string(), False, None),
    ("src_interface_id", pa.string(), False, None),
    ("dst_node_id", pa.string(), False, None),
    ("dst_interface_id", pa.string(), False, None),
    ("delivered_hop", pa.bool_(), False, None),
    ("delivered_e2e", pa.bool_(), False, None),
    ("rx_power_dbm", pa.float64(), True, "dBm"),
    ("interference_dbm", pa.float64(), True, "dBm"),
    ("noise_dbm", pa.float64(), True, "dBm"),
    ("effective_sinr_db", pa.float64(), True, "dB"),
    ("per", pa.float64(), True, "dimensionless"),
    ("failure_reason", pa.string(), True, None),
    ("rng_stream_id", pa.string(), False, None),
)


def packet_trace_schema() -> pa.Schema:
    """Arrow schema of the packet trace: the flattened ``PacketEventRecord``."""
    fields = [
        pa.field(name, dtype, nullable=False, metadata={"unit": b"dimensionless"})
        for name, _, dtype in _LINEAGE_COLUMNS
    ]
    fields.extend(
        pa.field(
            name, dtype, nullable=nullable, metadata={} if unit is None else {"unit": unit.encode()}
        )
        for name, dtype, nullable, unit in _PACKET_COLUMNS
    )
    return pa.schema(fields)


def packet_record_order(record: PacketEventRecord) -> tuple[Any, ...]:
    """Canonical row order of the packet trace, as a sort key for one record."""
    return (
        record.sim_time_s,
        record.lineage.flow_id,
        record.lineage.flow_packet_id,
        record.lineage.hop_id,
        record.lineage.attempt_id,
        record.src_node_id,
        record.src_interface_id,
        record.dst_node_id,
        record.dst_interface_id,
    )


def packet_trace_table(records: Sequence[PacketEventRecord]) -> pa.Table:
    """The packet trace table of ``records``, in canonical row order."""
    ordered = sorted(records, key=packet_record_order)
    columns: dict[str, list[Any]] = {name: [] for name in packet_trace_schema().names}

    def put(name: str, value: Any) -> None:
        columns[name].append(value)

    for record in ordered:
        lineage: PacketLineage = record.lineage
        put("sim_time_s", record.sim_time_s)
        put("flow_id", lineage.flow_id)
        put("flow_packet_id", lineage.flow_packet_id)
        put("hop_id", lineage.hop_id)
        put("transmission_id", lineage.transmission_id)
        put("attempt_id", lineage.attempt_id)
        put("src_node_id", record.src_node_id)
        put("src_interface_id", record.src_interface_id)
        put("dst_node_id", record.dst_node_id)
        put("dst_interface_id", record.dst_interface_id)
        put("delivered_hop", record.delivered_hop)
        put("delivered_e2e", record.delivered_e2e)
        for name in ("rx_power_dbm", "interference_dbm", "noise_dbm", "effective_sinr_db", "per"):
            put(name, getattr(record, name))
        put(
            "failure_reason",
            None if record.failure_reason is None else record.failure_reason.value,
        )
        put("rng_stream_id", record.rng_stream_id)
    return pa.table(
        {name: pa.array(values) for name, values in columns.items()}, schema=packet_trace_schema()
    )


def write_packet_trace_parquet(records: Sequence[PacketEventRecord], path: Path) -> str:
    """Write the packet trace to ``path`` in canonical row order; return the file's ``sha256``."""
    return _write(packet_trace_table(records), path, PACKET_TRACE_CATEGORY)


def read_packet_trace_parquet(path: Path | str) -> tuple[PacketEventRecord, ...]:
    """Read a packet trace back into ``PacketEventRecord`` objects, in canonical row order."""
    table = _read(path, PACKET_TRACE_CATEGORY, packet_trace_schema())
    reasons = table.column("failure_reason").to_pylist()
    return tuple(
        PacketEventRecord(
            sim_time_s=row["sim_time_s"],
            lineage=PacketLineage(
                flow_id=row["flow_id"],
                flow_packet_id=row["flow_packet_id"],
                hop_id=row["hop_id"],
                transmission_id=row["transmission_id"],
                attempt_id=row["attempt_id"],
            ),
            src_node_id=row["src_node_id"],
            src_interface_id=row["src_interface_id"],
            dst_node_id=row["dst_node_id"],
            dst_interface_id=row["dst_interface_id"],
            delivered_hop=row["delivered_hop"],
            delivered_e2e=row["delivered_e2e"],
            rx_power_dbm=row["rx_power_dbm"],
            interference_dbm=row["interference_dbm"],
            noise_dbm=row["noise_dbm"],
            effective_sinr_db=row["effective_sinr_db"],
            per=row["per"],
            failure_reason=None if reason is None else FailureReasonCode(reason),
            rng_stream_id=row["rng_stream_id"],
        )
        for row, reason in zip(table.to_pylist(), reasons, strict=True)
    )


# ---------------------------------------------------------------------------
# Engine event trace
# ---------------------------------------------------------------------------


@runtime_checkable
class TraceEventSource(Protocol):
    """Optional engine seam: an adapter that exposes its engine events for the event trace."""

    def collect_trace_events(self) -> Sequence[TraceEvent]: ...


@dataclass(frozen=True)
class TraceEvent:
    """One engine event: what happened, when in virtual time, to which canonical target."""

    sim_time_s: float
    event_kind: str
    target_id: str
    payload: dict[str, Any] = field(default_factory=dict)


def _event_schema() -> pa.Schema:
    return pa.schema(
        [
            pa.field("event_seq", pa.int64(), nullable=False),
            pa.field("sim_time_s", pa.float64(), nullable=False, metadata={"unit": b"s"}),
            pa.field("event_kind", pa.string(), nullable=False),
            pa.field("target_id", pa.string(), nullable=False),
            pa.field("payload_json", pa.string(), nullable=False),
        ]
    )


def event_trace_table(events: Iterable[TraceEvent]) -> pa.Table:
    """The event trace table of ``events``, ordered by ``(sim_time_s, emission order)``."""
    rows = sorted(enumerate(events), key=lambda item: (item[1].sim_time_s, item[0]))
    return pa.table(
        {
            "event_seq": pa.array([seq for seq, _ in rows], type=pa.int64()),
            "sim_time_s": pa.array([event.sim_time_s for _, event in rows], type=pa.float64()),
            "event_kind": pa.array([event.event_kind for _, event in rows], type=pa.string()),
            "target_id": pa.array([event.target_id for _, event in rows], type=pa.string()),
            "payload_json": pa.array(
                [_canonical_json(event.payload) for _, event in rows], type=pa.string()
            ),
        },
        schema=_event_schema(),
    )


def write_event_trace_parquet(events: Iterable[TraceEvent], path: Path) -> str:
    """Write engine events to ``path``; return the file's ``sha256``."""
    return _write(event_trace_table(events), path, EVENT_TRACE_CATEGORY)


def read_event_trace_parquet(path: Path | str) -> tuple[TraceEvent, ...]:
    """Read an engine event trace back into ``TraceEvent`` objects."""
    table = _read(path, EVENT_TRACE_CATEGORY, _event_schema())
    return tuple(
        TraceEvent(
            sim_time_s=row["sim_time_s"],
            event_kind=row["event_kind"],
            target_id=row["target_id"],
            payload=json.loads(row["payload_json"]),
        )
        for row in sorted(table.to_pylist(), key=lambda row: (row["sim_time_s"], row["event_seq"]))
    )


# ---------------------------------------------------------------------------
# Control replay log
# ---------------------------------------------------------------------------


#: Parquet names the child of a list "element"; declaring it so keeps the schema stable.
_TARGET_IDS_TYPE = pa.list_(pa.field("element", pa.string()))


def _control_log_schema() -> pa.Schema:
    return pa.schema(
        [
            pa.field("sim_time_s", pa.float64(), nullable=False, metadata={"unit": b"s"}),
            pa.field("stage_name", pa.string(), nullable=False),
            pa.field("instance_id", pa.string(), nullable=False),
            pa.field("target_ids", _TARGET_IDS_TYPE, nullable=False),
            pa.field("actions_json", pa.string(), nullable=False),
            pa.field("blackboard_writes_json", pa.string(), nullable=False),
            pa.field("fallback_triggered", pa.bool_(), nullable=False),
            pa.field("fallback_reason", pa.string(), nullable=False),
        ]
    )


def write_control_replay_parquet(entries: Iterable[ControlReplayEntry], path: Path) -> str:
    """Write the control replay log; return the file's ``sha256``."""
    ordered = sorted(
        entries, key=lambda entry: (entry.sim_time_s, entry.stage_name, entry.instance_id)
    )
    table = pa.table(
        {
            "sim_time_s": pa.array([entry.sim_time_s for entry in ordered], type=pa.float64()),
            "stage_name": pa.array([entry.stage_name for entry in ordered], type=pa.string()),
            "instance_id": pa.array([entry.instance_id for entry in ordered], type=pa.string()),
            "target_ids": pa.array(
                [list(entry.target_ids) for entry in ordered], type=_TARGET_IDS_TYPE
            ),
            "actions_json": pa.array(
                [
                    _canonical_json([action.model_dump(mode="json") for action in entry.actions])
                    for entry in ordered
                ],
                type=pa.string(),
            ),
            "blackboard_writes_json": pa.array(
                [_canonical_json(entry.blackboard_writes) for entry in ordered], type=pa.string()
            ),
            "fallback_triggered": pa.array(
                [entry.fallback_triggered for entry in ordered], type=pa.bool_()
            ),
            "fallback_reason": pa.array(
                [entry.fallback_reason for entry in ordered], type=pa.string()
            ),
        },
        schema=_control_log_schema(),
    )
    return _write(table, path, CONTROL_LOG_CATEGORY)


def read_control_replay_parquet(path: Path | str) -> tuple[ControlReplayEntry, ...]:
    """Read a control replay log back into ``ControlReplayEntry`` objects."""
    from wsim.contracts import ControlAction

    table = _read(path, CONTROL_LOG_CATEGORY, _control_log_schema())
    return tuple(
        ControlReplayEntry(
            sim_time_s=row["sim_time_s"],
            stage_name=row["stage_name"],
            instance_id=row["instance_id"],
            target_ids=tuple(row["target_ids"]),
            actions=tuple(
                ControlAction.model_validate(action) for action in json.loads(row["actions_json"])
            ),
            blackboard_writes=json.loads(row["blackboard_writes_json"]),
            fallback_triggered=row["fallback_triggered"],
            fallback_reason=row["fallback_reason"],
        )
        for row in table.to_pylist()
    )


# ---------------------------------------------------------------------------
# Canonical I/O shared by the three traces
# ---------------------------------------------------------------------------


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _metadata(kind: str) -> dict[str, str]:
    return {_FORMAT_KEY: "wsim-run-trace", _KIND_KEY: kind, _VERSION_KEY: TRACE_SCHEMA_VERSION}


def _write(table: pa.Table, path: Path, kind: str) -> str:
    write_canonical_parquet(table, path, metadata=_metadata(kind))
    return sha256_of_file(path)


def serialize_trace_bytes(table: pa.Table, kind: str) -> tuple[bytes, str]:
    """Canonical Parquet bytes of ``table`` and their ``sha256``.

    The table goes through the same canonical writer as the named-file helpers, so the bytes
    are exactly those :func:`write_packet_trace_parquet` would have produced.
    """
    with tempfile.TemporaryDirectory(prefix="wsim-trace-") as work:
        path = Path(work) / f"{kind}{TRACE_SUFFIX}"
        digest = _write(table, path, kind)
        return path.read_bytes(), digest


def _read(path: Path | str, kind: str, schema: pa.Schema) -> pa.Table:
    location = Path(path)
    try:
        table, metadata = read_canonical_parquet(location)
    except (OSError, pa.ArrowException, pq.ParquetInvalidException) as exc:
        raise SchemaValidationError(
            f"{location} is not a readable Parquet run trace: {exc}",
            details={"path": str(location), "reason": "unreadable_file"},
        ) from exc
    if metadata.get(_FORMAT_KEY) != "wsim-run-trace" or metadata.get(_KIND_KEY) != kind:
        raise SchemaValidationError(
            f"{location} is not a {kind} trace: it carries no {_KIND_KEY}={kind!r} metadata",
            details={"path": str(location), "reason": "not_a_run_trace"},
        )
    if metadata.get(_VERSION_KEY) != TRACE_SCHEMA_VERSION:
        raise SchemaValidationError(
            f"{location} declares trace schema version {metadata.get(_VERSION_KEY)!r},"
            f" expected {TRACE_SCHEMA_VERSION!r}",
            details={"path": str(location), "reason": "trace_schema_version_mismatch"},
        )
    if not table.schema.remove_metadata().equals(schema, check_metadata=True):
        raise SchemaValidationError(
            f"{location} does not follow the canonical {kind} trace schema",
            details={"path": str(location), "reason": "schema_mismatch"},
        )
    return table
