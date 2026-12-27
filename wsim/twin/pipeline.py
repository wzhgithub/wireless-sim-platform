"""The Run Data Center's field dictionary, and a run's data as a document to download.

**The field dictionary.** The Run Data Center explains every field of every kind of data a run
leaves — what the engine's manifest declares, what a packet record and an engine event hold, what
a window of the playback shows, and what a realtime event carries — and of every answer the twin's
analyses give that holds a quantity: a coverage field, the difference of two, the fit that
calibrates one, a station recommendation, runs side by side, what a run's stations were granted,
and why a metric moved. :class:`DataDictionaryService` builds that explanation by reflection, from
the models and the trace schemas themselves, each time it is asked. Nothing in it is written by
hand, so it cannot fall behind a contract that changed: a field added to a model appears in the
dictionary with the next request, and one renamed there is renamed here.

Every field says also what stands behind it, in the words of the glossary's ``Data Origin``
(:mod:`wsim.twin.origin`): whether it is a configuration, a derivation from geometry, a
``Simulation Engine`` statistic, a derivation from a ``Collected Data Asset`` or a network
identity or event; who computed it; and whether it is an estimate. A number's origin is thus
looked up by where the number lies, and is not left to a reader to infer. An identifier, a digest,
a unit or a statement of confidence is not a quantity and has none.

**The export.** A run's playback leaves as one document in CSV or in JSON
(:func:`export_run`), and either says what it is: the ``ConfidenceLevel`` of the run and the
digest of its ``RunManifest``, so that a reader of the file can tell how far to trust it and which
run it came from.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Mapping
from typing import Any

import pyarrow as pa

from wsim.contracts import EngineCapabilityManifest, RunManifest, sha256_bytes, sha256_canonical
from wsim.contracts.enums import MaterializedIrKind
from wsim.contracts.realtime import RealtimeEventBatch
from wsim.contracts.twin import (
    BiasRegressionResponse,
    CorrelationAnalysisResponse,
    CoverageDeltaResponse,
    CoverageFieldResponse,
    PlaybackFrame,
    StationRecommendationResponse,
    TwinFrozenModel,
)
from wsim.runtime.trace import event_trace_table, packet_trace_schema
from wsim.scheduler.pipeline import ExportDocument, spreadsheet_safe
from wsim.twin.compare import CompareRunsResponse
from wsim.twin.origin import DataOrigin, origin_of
from wsim.twin.replay import AggregatedRun, RunResourcesResponse

__all__ = [
    "CSV_COLUMNS",
    "LEADING_COLUMNS",
    "DataDictionary",
    "DataDictionaryField",
    "DataDictionaryService",
    "DataDictionarySource",
    "ANSWER_SOURCES",
    "export_run",
]


class DataDictionarySource(TwinFrozenModel):
    """One kind of data the dictionary explains, and the schema it was read from."""

    source_id: str
    title: str
    model: str
    schema_sha256: str
    field_count: int


class DataDictionaryField(TwinFrozenModel):
    """One field of one kind of data: where it lies, what it holds, what stands behind it, and an
    example of it."""

    source_id: str
    path: str
    """Where the field lies in the data, as ``lineage.flow_id`` or ``payload.position_m``."""
    type: str
    unit: str | None = None
    description: str = ""
    sample: Any = None
    origin: DataOrigin | None
    """What stands behind the field, in the words of the glossary's ``Data Origin``; ``None`` for
    a field that is not a quantity — an identifier, a digest, a unit or a statement of
    confidence."""


class DataDictionary(TwinFrozenModel):
    """Every kind of data a run leaves, field by field."""

    sources: tuple[DataDictionarySource, ...] = ()
    fields: tuple[DataDictionaryField, ...] = ()
    engine_capability_api: str | None = None
    """Of the manifest the dictionary was read from; ``None`` when none was given."""


def _event_trace_schema() -> pa.Schema:
    """The Arrow schema of a run's engine event trace, as the trace codec writes it."""
    return event_trace_table(()).schema


class DataDictionaryService:
    """Builds the field dictionary by reflection, each time it is asked."""

    def dictionary(self, capability: EngineCapabilityManifest | None = None) -> DataDictionary:
        """The dictionary of every kind of data, read from the models and the trace schemas.

        ``capability`` is the ``Engine Capability Manifest`` of the host: its primitives, the
        state it lets a policy read and the knobs it lets one write are the first source of the
        dictionary. Without one that source is left out.
        """
        sources: list[DataDictionarySource] = []
        fields: list[DataDictionaryField] = []

        def add(
            source_id: str,
            title: str,
            model: str,
            schema: Any,
            rows: list[tuple[str, str, str | None, str, Any]],
        ) -> None:
            sources.append(
                DataDictionarySource(
                    source_id=source_id,
                    title=title,
                    model=model,
                    schema_sha256=sha256_canonical(_plain(schema)),
                    field_count=len(rows),
                )
            )
            fields.extend(
                DataDictionaryField(
                    source_id=source_id,
                    path=path,
                    type=kind,
                    unit=unit,
                    description=description,
                    sample=sample,
                    origin=origin_of(source_id, path),
                )
                for path, kind, unit, description, sample in rows
            )

        if capability is not None:
            add(
                "engine_manifest",
                "Engine Capability Manifest",
                "EngineCapabilityManifest",
                capability.model_dump(mode="json"),
                _manifest_fields(capability),
            )
        add(
            "packet_trace",
            "Packet trace",
            "PacketEventRecord",
            _arrow_document(packet_trace_schema()),
            _arrow_fields(packet_trace_schema()),
        )
        event_schema = _event_trace_schema()
        add(
            "event_trace",
            "Engine event trace",
            "TraceEvent",
            _arrow_document(event_schema),
            _arrow_fields(event_schema),
        )
        add(
            "playback_frame",
            "Playback window",
            "PlaybackFrame",
            PlaybackFrame.model_json_schema(),
            _model_fields(PlaybackFrame),
        )
        add(
            "realtime_event",
            "Realtime event (IDL v1)",
            "RealtimeEventBatch",
            RealtimeEventBatch.model_json_schema(),
            _model_fields(RealtimeEventBatch),
        )
        for source_id, title, model in ANSWER_SOURCES:
            add(
                source_id,
                title,
                type(model).__name__,
                model.model_json_schema(),
                _model_fields(model),
            )
        return DataDictionary(
            sources=tuple(sources),
            fields=tuple(fields),
            engine_capability_api=capability.engine_capability_api
            if capability is not None
            else None,
        )


#: The answers of the twin's analyses that hold quantities, which the dictionary explains beside
#: what a run leaves: each by the id its fields are known under, a title, and the model the
#: answer is read from.
ANSWER_SOURCES: tuple[tuple[str, str, type[TwinFrozenModel]], ...] = (
    ("coverage_field", "Coverage field", CoverageFieldResponse),
    ("coverage_delta", "Coverage difference", CoverageDeltaResponse),
    ("bias_regression", "Coverage calibration: the fit", BiasRegressionResponse),
    ("station_recommendation", "Station recommendation", StationRecommendationResponse),
    ("run_comparison", "Runs side by side", CompareRunsResponse),
    ("run_resources", "A run's stations' resources", RunResourcesResponse),
    ("correlation", "Why a metric moved", CorrelationAnalysisResponse),
)


def _plain(value: Any) -> Any:
    """``value`` as canonical JSON writes it."""
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _manifest_fields(
    capability: EngineCapabilityManifest,
) -> list[tuple[str, str, str | None, str, Any]]:
    """What the engine declares: each primitive and the parameters it takes, each observable and
    each knob."""
    rows: list[tuple[str, str, str | None, str, Any]] = [
        (
            "engine_capability_api",
            "string",
            None,
            "The capability API of the engine.",
            capability.engine_capability_api,
        ),
        (
            "ns3_baseline_id",
            "string",
            None,
            "The engine semantics this build reproduces.",
            capability.ns3_baseline_id,
        ),
        (
            "cpu_arch",
            "string",
            None,
            "The architecture the engine runs on.",
            capability.cpu_arch.value,
        ),
    ]
    for kind in MaterializedIrKind:
        rows.append(
            (
                f"supported_ir_versions.{kind.value}",
                "string",
                None,
                "The IR schema version the engine reads.",
                capability.supported_ir_versions.get(kind),
            )
        )
    for primitive in capability.primitives:
        prefix = f"primitives.{primitive.primitive_id}@{primitive.version}"
        rows.append(
            (
                f"{prefix}.category",
                "string",
                None,
                f"The primitive's category, {primitive.category.value}.",
                primitive.category.value,
            )
        )
        rows.extend(
            (
                f"{prefix}.params.{name}",
                _json_type(property_),
                _unit_of(property_),
                str(property_.get("description", "")),
                _sample_of(property_),
            )
            for name, property_ in primitive.params_json_schema.get("properties", {}).items()
        )
    for name, schema in sorted(capability.observables.items()):
        rows.extend(_json_rows(f"observables.{name}", schema))
    for knob in capability.knobs:
        prefix = f"knobs.{knob.knob_id}"
        rows.append(
            (
                f"{prefix}.target_level",
                "string",
                None,
                "At what the knob is written.",
                knob.target_level.value,
            )
        )
        rows.append(
            (
                f"{prefix}.apply_boundary",
                "string",
                None,
                "When a written value takes effect.",
                knob.apply_boundary.value,
            )
        )
        rows.extend(_json_rows(f"{prefix}.value", knob.value_json_schema))
    return rows


def _model_fields(model: type[Any]) -> list[tuple[str, str, str | None, str, Any]]:
    """Every field of a contract model, nested fields by their path."""
    return _json_rows("", model.model_json_schema())


def _json_rows(
    prefix: str, schema: Mapping[str, Any]
) -> list[tuple[str, str, str | None, str, Any]]:
    """The fields of a JSON schema: an object's properties one by one, an array's items by
    ``[]``, and a reference followed to what it names."""
    rows: list[tuple[str, str, str | None, str, Any]] = []
    definitions = {key: value for key, value in schema.get("$defs", {}).items()}
    seen: set[int] = set()

    def walk(where: str, node: Any, depth: int) -> None:
        if depth > 12 or not isinstance(node, Mapping):
            return
        if "$ref" in node:
            name = str(node["$ref"]).rpartition("/")[2]
            if name in definitions and id(definitions[name]) not in seen:
                seen.add(id(definitions[name]))
                walk(where, definitions[name], depth + 1)
            return
        for option in node.get("anyOf", []):
            walk(where, option, depth + 1)
        for name, property_ in node.get("properties", {}).items():
            path = f"{where}.{name}" if where else str(name)
            rows.append(
                (
                    path,
                    _json_type(property_),
                    _unit_of(property_),
                    str(property_.get("description", "")),
                    _sample_of(property_),
                )
            )
            walk(path, property_, depth + 1)
        if "items" in node and isinstance(node["items"], Mapping):
            walk(f"{where}[]", node["items"], depth + 1)
        if (
            isinstance(node.get("additionalProperties"), Mapping)
            and node.get("type") == "object"
            and not node.get("properties")
        ):
            walk(f"{where}{{key}}", node["additionalProperties"], depth + 1)

    walk(prefix, schema, 0)
    return rows


def _json_type(schema: Mapping[str, Any]) -> str:
    for option in schema.get("anyOf", []):
        if not isinstance(option, Mapping) or option.get("type") == "null":
            continue
        if "type" in option:
            return str(option["type"])
        if "$ref" in option:  # a model that may be absent: the model's name, as a direct one gives
            return str(option["$ref"]).rpartition("/")[2]
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(str(item) for item in kind if item != "null") or "null"
    if kind:
        return str(kind)
    if "$ref" in schema:
        return str(schema["$ref"]).rpartition("/")[2]
    return "any"


def _unit_of(schema: Mapping[str, Any]) -> str | None:
    unit = schema.get("unit") or schema.get("x-unit")
    return str(unit) if unit else None


def _sample_of(schema: Mapping[str, Any]) -> Any:
    if "default" in schema and _sampleable(schema["default"]):
        return schema["default"]
    if "enum" in schema and schema["enum"]:
        return schema["enum"][0]
    return _SAMPLES.get(_json_type(schema))


def _sampleable(value: Any) -> bool:
    try:
        json.dumps(value)
        return True
    except (TypeError, ValueError):
        return False


_SAMPLES: dict[str, Any] = {
    "string": "text",
    "number": 1.5,
    "integer": 1,
    "boolean": True,
    "array": [1, 2],
    "object": {},
    "array | null": [1, 2],
    "string | null": None,
}


def _arrow_document(schema: pa.Schema) -> dict[str, Any]:
    return {
        "fields": [
            {
                "name": field.name,
                "type": str(field.type),
                "nullable": field.nullable,
                **(
                    {"unit": field.metadata[b"unit"].decode()}
                    if field.metadata and b"unit" in field.metadata
                    else {}
                ),
            }
            for field in schema
        ]
    }


def _arrow_fields(schema: pa.Schema) -> list[tuple[str, str, str | None, str, Any]]:
    return [
        (
            field.name,
            str(field.type),
            field.metadata[b"unit"].decode()
            if field.metadata and b"unit" in field.metadata
            else None,
            _TRACE_DESCRIPTIONS.get(field.name, ""),
            _SAMPLES.get(
                "number"
                if "double" in str(field.type)
                else "integer"
                if "int" in str(field.type)
                else "boolean"
                if "bool" in str(field.type)
                else "string"
            ),
        )
        for field in schema
    ]


#: What each column of a run's traces holds. The trace schemas carry names, types and units; these
#: few sentences say what the columns mean.
_TRACE_DESCRIPTIONS: dict[str, str] = {
    "sim_time_s": "The virtual time of the record, in seconds.",
    "flow_id": "The traffic flow the packet belongs to.",
    "flow_packet_id": "The packet's id within its flow.",
    "hop_id": "The hop of the packet's route this record is, counted from zero.",
    "transmission_id": "The over-the-air transmission that carried the hop.",
    "attempt_id": "The transmission attempt, counted from one; above one is a retransmission.",
    "src_node_id": "The node that transmitted.",
    "dst_node_id": "The node that was to receive.",
    "delivered_hop": "Whether the hop arrived intact.",
    "delivered_e2e": "Whether the packet reached its final destination on this hop.",
    "rx_power_dbm": "The power of the wanted signal as received.",
    "effective_sinr_db": "The ratio of the wanted signal to interference and noise, over the"
    " resource used.",
    "failure_reason": "Why the hop failed, as a unified failure reason code; empty when it"
    " did not.",
    "event_seq": "The order in which the engine traced the event.",
    "event_kind": "What the event is: a packet adjudicated, a handover, a knob applied.",
    "target_id": "The canonical target the event concerns.",
    "payload_json": "What the event carries, as JSON text.",
}


# ---------------------------------------------------------------------------
# A run's playback as a document
# ---------------------------------------------------------------------------


def export_run(
    run: AggregatedRun, manifest: RunManifest, fmt: str, *, limit_frames: int | None = None
) -> ExportDocument:
    """A run's playback as one document in ``fmt`` (``csv`` or ``json``).

    The document carries the ``ConfidenceLevel`` of the run and the canonical digest of its
    ``RunManifest`` beside the data, on every row of a CSV and at the head of a JSON document. At
    most ``limit_frames`` windows are written when one is given, and all of them otherwise.
    """
    if fmt not in ("csv", "json"):
        raise ValueError(f"a run exports as csv or json, not {fmt!r}")
    frames = range(
        run.frame_count if limit_frames is None else min(max(limit_frames, 0), run.frame_count)
    )
    header = {
        "run_id": run.run_id,
        "scenario_id": run.scenario_id,
        "engine_backend": run.engine_backend.value,
        "confidence_level": run.confidence_level.value,
        "manifest_sha256": sha256_canonical(manifest),
        "duration_s": run.duration_s,
        "window_ms": run.window_ms,
    }
    content = _run_csv(run, header, frames) if fmt == "csv" else _run_json(run, header, frames)
    return ExportDocument(
        format=fmt,
        content=content,
        sha256=sha256_bytes(content.encode("utf-8")),
        record_count=len(frames),
        records_sha256=sha256_canonical([header]),
    )


#: The columns of a run's CSV export, after those that name the run and the window.
CSV_COLUMNS: tuple[str, ...] = (
    "kind",
    "node_id",
    "hop_transmissions",
    "hop_successes",
    "mean_sinr_db",
    "serving_node_id",
    "position_x_m",
    "position_y_m",
    "position_z_m",
    "rsrp_dbm",
    "sinr_db",
    "effective_throughput_mbps",
    "downlink_throughput_mbps",
    "uplink_throughput_mbps",
    "queue_depth",
    "lost_packets",
    "retransmissions",
    "mean_latency_ms",
    "occluded",
    "occluding_obstacle_ids",
    "prb_used",
    "handover_count",
    "online",
    "attached_terminals",
    "prb_utilization",
    "load",
)

#: The columns that name the run and the window, which come first on every row.
LEADING_COLUMNS: tuple[str, ...] = (
    "run_id",
    "confidence_level",
    "manifest_sha256",
    "engine_backend",
    "window_index",
    "start_s",
    "stop_s",
)


def _run_csv(run: AggregatedRun, header: Mapping[str, Any], frames: range) -> str:
    """One row for the network, one for each station and one for each terminal of each window.

    Every row names the run, its ``ConfidenceLevel`` and the digest of its manifest, so that a
    row read on its own still says how far it can be trusted.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    columns = (*LEADING_COLUMNS, *CSV_COLUMNS)
    writer.writerow(columns)
    for index in frames:
        frame = run.frame(index)
        lead = {
            "run_id": header["run_id"],
            "confidence_level": header["confidence_level"],
            "manifest_sha256": header["manifest_sha256"],
            "engine_backend": header["engine_backend"],
            "window_index": index,
            "start_s": frame.start_s,
            "stop_s": frame.stop_s,
        }
        network = frame.network
        rows: list[dict[str, Any]] = [
            {
                "kind": "network",
                "hop_transmissions": network.total_hop_transmissions,
                "hop_successes": network.total_hop_successes,
                "mean_sinr_db": network.mean_sinr_db,
            }
        ]
        for station in frame.stations:
            rows.append(
                {
                    "kind": "station",
                    "node_id": station.node_id,
                    "downlink_throughput_mbps": station.downlink_throughput_mbps,
                    "uplink_throughput_mbps": station.uplink_throughput_mbps,
                    "online": station.online,
                    "attached_terminals": station.attached_terminals,
                    "prb_utilization": station.prb_utilization,
                    "load": station.load,
                }
            )
        for terminal in frame.terminals:
            x, y, z = terminal.position_m
            rows.append(
                {
                    "kind": "terminal",
                    "node_id": terminal.node_id,
                    "serving_node_id": terminal.serving_node_id,
                    "position_x_m": x,
                    "position_y_m": y,
                    "position_z_m": z,
                    "rsrp_dbm": terminal.rsrp_dbm,
                    "sinr_db": terminal.sinr_db,
                    "effective_throughput_mbps": terminal.effective_throughput_mbps,
                    "queue_depth": terminal.queue_depth,
                    "lost_packets": terminal.lost_packets,
                    "retransmissions": terminal.retransmissions,
                    "mean_latency_ms": terminal.mean_latency_ms,
                    "occluded": terminal.occluded,
                    "occluding_obstacle_ids": " ".join(terminal.occluding_obstacle_ids),
                    "prb_used": terminal.prb_used,
                    "handover_count": terminal.handover_count,
                }
            )
        for row in rows:
            writer.writerow([_cell({**lead, **row}.get(column)) for column in columns])
    return buffer.getvalue()


def _cell(value: Any) -> Any:
    """A CSV cell: an absent value is empty, and a real one is written as it reads — unless a
    spreadsheet would read it as a formula, when it is written as the text it is."""
    return spreadsheet_safe("" if value is None else value)


def _run_json(run: AggregatedRun, header: Mapping[str, Any], frames: range) -> str:
    """The run's description, its nodes and its windows, as one JSON document."""
    document = {
        "format": "json",
        "run": dict(header),
        "nodes": [node.model_dump(mode="json") for node in run.nodes],
        "frames": [run.frame(index).model_dump(mode="json") for index in frames],
    }
    return json.dumps(document, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
