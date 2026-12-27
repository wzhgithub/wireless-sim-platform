"""The delivery curve of a run: what became of its traffic, second by second.

A run over a ``Constellation`` archives, beside its three traces, one more table: a row for every
second of its simulation time with the packets its flows offered in that second, those delivered
and those lost, the share lost, the bytes delivered and the throughput they make over the second,
and the mean delay of the delivered packets from their generation to their arrival. It is the
result the first experiment of the satellite line reads (ADR-0015, "Three milestones and four
experiments"; Q35): the curve of throughput against time over a pass.

The curve is computed from what the engine recorded and by nothing else — the packet records of
the run and its ``packet_generated`` events — so nothing of how a packet is judged depends on it,
and a run made twice archives the same table. The rules are three:

* a packet counts in the second in which it was generated, whichever second it arrived in;
* a packet is delivered when a record of the run delivers it end to end, and lost otherwise — a
  packet still waiting when the run ends is lost, as it is in the engine's own accounting;
* the delay of a delivered packet is from its generation to its first arrival at its final
  destination, which is the engine's end-to-end delay.

So the rows add up to the run's own summary: the packets offered over the run are the packets the
engine counts as sent, the packets delivered those it counts as delivered, and the mean of the
rows' delays weighted by the packets delivered is its mean end-to-end delay.

The table is a canonical Parquet file like the traces (:mod:`wsim.runtime.trace`), addressed in
``RunManifest.artifact_checksums`` under ``delivery_curve``, and :func:`delivery_curve_csv` and
:func:`delivery_curve_markdown` lay the same rows out for a person to read. Nothing in the module
reads a clock, draws a number or keeps state between calls.
"""

from __future__ import annotations

import csv
import io
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from wsim.contracts import PacketEventRecord, SchemaValidationError
from wsim.runtime.trace import TRACE_SUFFIX, TraceEvent
from wsim.store.artifacts import sha256_of_file
from wsim.store.parquet import read_canonical_parquet, write_canonical_parquet

#: The category under which a run's delivery curve is addressed in its manifest.
DELIVERY_CURVE_CATEGORY = "delivery_curve"
#: The length of a row's interval, in seconds of simulation time.
DELIVERY_CURVE_STEP_S = 1.0

TRACE_SCHEMA_VERSION = "1.0"
_FORMAT_KEY = "wsim.format"
_KIND_KEY = "wsim.trace_kind"
_VERSION_KEY = "wsim.trace_schema_version"
_OBJECTS_DIRNAME = "objects"
_DIGEST_PREFIX_CHARS = 2

#: An instant that is a multiple of the step is placed in its own second, not the one before,
#: however it was summed in binary floating point.
_AT_BOUNDARY_TOLERANCE = 1e-9


@dataclass(frozen=True)
class DeliverySecond:
    """What became of the packets a run's flows generated in one second of simulation time."""

    second: int
    """The index of the second: the interval ``[second · step, (second + 1) · step)``."""
    start_s: float
    """Where the second begins, in seconds of simulation time."""
    packets_offered: int
    """The packets the flows generated in the second."""
    packets_delivered: int
    """Those of them a record of the run delivers end to end."""
    packets_lost: int
    """Those of them no record delivers: ``packets_offered − packets_delivered``."""
    loss_share: float | None
    """``packets_lost / packets_offered``; ``None`` when no packet was offered in the second."""
    delivered_bytes: int
    """The bytes of the packets delivered, at the packet size of each one's flow."""
    throughput_bps: float
    """``delivered_bytes`` over the length of the second, in bits a second."""
    mean_delay_ms: float | None
    """The mean delay of the delivered packets from generation to arrival, in ms; ``None`` when
    none was delivered."""


#: The columns of the table, in order: those of the archived Parquet file and of the CSV.
COLUMNS: tuple[str, ...] = (
    "second",
    "start_s",
    "packets_offered",
    "packets_delivered",
    "packets_lost",
    "loss_share",
    "delivered_bytes",
    "throughput_bps",
    "mean_delay_ms",
)


# ---------------------------------------------------------------------------
# The measure
# ---------------------------------------------------------------------------


def second_of(sim_time_s: float, step_s: float) -> int:
    """The index of the second of length ``step_s`` that holds ``sim_time_s``."""
    return max(0, math.floor(sim_time_s / step_s + _AT_BOUNDARY_TOLERANCE))


def delivery_curve(
    records: Sequence[PacketEventRecord],
    events: Iterable[TraceEvent],
    *,
    packet_bytes: Mapping[str, int],
    duration_s: float,
    step_s: float = DELIVERY_CURVE_STEP_S,
) -> tuple[DeliverySecond, ...]:
    """The delivery curve of a run from what it recorded, one row to a second of ``step_s``.

    ``records`` are the run's packet records and ``events`` its engine events, among which the
    ``packet_generated`` events date the generation of each flow packet. ``packet_bytes`` gives the
    size of a packet of each flow, by flow id, and the rows run over the whole ``duration_s`` of
    the run, seconds without traffic included. The result depends on the content of ``records``
    and ``events`` alone, not on their order.
    """
    if step_s <= 0.0:
        raise ValueError("a second of the delivery curve has a positive length")
    generated_at: dict[str, float] = {}
    for event in events:
        if event.event_kind == "packet_generated":
            flow_packet_id = str(event.payload["flow_packet_id"])
            generated_at.setdefault(flow_packet_id, float(event.sim_time_s))
    first_arrival: dict[str, float] = {}
    flow_of: dict[str, str] = {}
    for record in records:
        if record.delivered_e2e:
            flow_packet_id = record.lineage.flow_packet_id
            first_arrival[flow_packet_id] = min(
                first_arrival.get(flow_packet_id, math.inf), float(record.sim_time_s)
            )
            flow_of[flow_packet_id] = record.lineage.flow_id
    seconds = max(0, math.ceil(duration_s / step_s - _AT_BOUNDARY_TOLERANCE))
    offered = [0] * seconds
    delivered = [0] * seconds
    delay_sum_s = [0.0] * seconds
    delivered_bytes = [0] * seconds
    for flow_packet_id in sorted(generated_at):
        index = second_of(generated_at[flow_packet_id], step_s)
        if index >= seconds:
            continue
        offered[index] += 1
        arrival = first_arrival.get(flow_packet_id)
        if arrival is None:
            continue  # lost: nothing delivers it by the end of the run
        delivered[index] += 1
        delivered_bytes[index] += int(packet_bytes.get(flow_of[flow_packet_id], 0))
        delay_sum_s[index] += arrival - generated_at[flow_packet_id]
    for flow_packet_id in sorted(set(first_arrival) - set(generated_at)):
        # Delivered without a generation traced for it: it counts where it arrived, and nothing
        # can be said of its delay.
        index = second_of(first_arrival[flow_packet_id], step_s)
        if index >= seconds:
            continue
        offered[index] += 1
        delivered[index] += 1
        delivered_bytes[index] += int(packet_bytes.get(flow_of[flow_packet_id], 0))
    rows = []
    for index in range(seconds):
        count, arrived = offered[index], delivered[index]
        rows.append(
            DeliverySecond(
                second=index,
                start_s=index * step_s,
                packets_offered=count,
                packets_delivered=arrived,
                packets_lost=count - arrived,
                loss_share=None if count == 0 else (count - arrived) / count,
                delivered_bytes=delivered_bytes[index],
                throughput_bps=delivered_bytes[index] * 8.0 / step_s,
                mean_delay_ms=(None if arrived == 0 else 1000.0 * delay_sum_s[index] / arrived),
            )
        )
    return tuple(rows)


# ---------------------------------------------------------------------------
# The archived table
# ---------------------------------------------------------------------------


def _schema() -> pa.Schema:
    return pa.schema(
        [
            pa.field("second", pa.int64(), nullable=False),
            pa.field("start_s", pa.float64(), nullable=False, metadata={"unit": b"s"}),
            pa.field("packets_offered", pa.int64(), nullable=False),
            pa.field("packets_delivered", pa.int64(), nullable=False),
            pa.field("packets_lost", pa.int64(), nullable=False),
            pa.field(
                "loss_share", pa.float64(), nullable=True, metadata={"unit": b"dimensionless"}
            ),
            pa.field("delivered_bytes", pa.int64(), nullable=False),
            pa.field("throughput_bps", pa.float64(), nullable=False, metadata={"unit": b"bit/s"}),
            pa.field("mean_delay_ms", pa.float64(), nullable=True),
        ]
    )


def delivery_curve_table(rows: Iterable[DeliverySecond]) -> pa.Table:
    """The delivery curve of ``rows`` as an Arrow table in its canonical column order."""
    ordered = sorted(rows, key=lambda row: row.second)
    columns: dict[str, list[object]] = {name: [] for name in COLUMNS}
    for row in ordered:
        for name in COLUMNS:
            columns[name].append(getattr(row, name))
    return pa.table({name: pa.array(values) for name, values in columns.items()}, schema=_schema())


def delivery_curve_uri(sha256: str) -> str:
    """Store-relative URI of the delivery curve whose checksum a ``RunManifest`` records."""
    return (
        f"{_OBJECTS_DIRNAME}/{DELIVERY_CURVE_CATEGORY}/"
        f"{sha256[:_DIGEST_PREFIX_CHARS]}/{sha256}{TRACE_SUFFIX}"
    )


def write_delivery_curve_parquet(rows: Iterable[DeliverySecond], path: Path) -> str:
    """Write the delivery curve of ``rows`` to ``path`` as a canonical Parquet file; return the
    file's ``sha256``."""
    write_canonical_parquet(
        delivery_curve_table(rows),
        path,
        metadata={
            _FORMAT_KEY: "wsim-run-result",
            _KIND_KEY: DELIVERY_CURVE_CATEGORY,
            _VERSION_KEY: TRACE_SCHEMA_VERSION,
        },
    )
    return sha256_of_file(path)


def read_delivery_curve_parquet(path: Path | str) -> tuple[DeliverySecond, ...]:
    """Read a delivery curve back into its rows, in the order of its seconds."""
    location = Path(path)
    try:
        table, metadata = read_canonical_parquet(location)
    except (OSError, pa.ArrowException, pq.ParquetInvalidException) as exc:
        raise SchemaValidationError(
            f"{location} is not a readable Parquet delivery curve: {exc}",
            details={"path": str(location), "reason": "unreadable_file"},
        ) from exc
    if (
        metadata.get(_FORMAT_KEY) != "wsim-run-result"
        or metadata.get(_KIND_KEY) != DELIVERY_CURVE_CATEGORY
    ):
        raise SchemaValidationError(
            f"{location} is not a {DELIVERY_CURVE_CATEGORY} result: it carries no"
            f" {_KIND_KEY}={DELIVERY_CURVE_CATEGORY!r} metadata",
            details={"path": str(location), "reason": "not_a_delivery_curve"},
        )
    if metadata.get(_VERSION_KEY) != TRACE_SCHEMA_VERSION:
        raise SchemaValidationError(
            f"{location} declares schema version {metadata.get(_VERSION_KEY)!r}, expected"
            f" {TRACE_SCHEMA_VERSION!r}",
            details={"path": str(location), "reason": "schema_version_mismatch"},
        )
    if not table.schema.remove_metadata().equals(_schema(), check_metadata=True):
        raise SchemaValidationError(
            f"{location} does not follow the canonical delivery curve schema",
            details={"path": str(location), "reason": "schema_mismatch"},
        )
    return tuple(DeliverySecond(**row) for row in table.to_pylist())


# ---------------------------------------------------------------------------
# For a person to read
# ---------------------------------------------------------------------------


def _cell(row: DeliverySecond, name: str) -> str:
    value = getattr(row, name)
    if value is None:
        return ""
    if name in ("loss_share",):
        return f"{value:.4f}"
    if name == "mean_delay_ms":
        return f"{value:.3f}"
    if name == "throughput_bps":
        return f"{value:.1f}"
    return repr(value)


def delivery_curve_csv(rows: Iterable[DeliverySecond], *, every_second: bool = True) -> str:
    """The delivery curve of ``rows`` as CSV: a header naming each column, then one row a second.

    By default every second of the curve is written; with ``every_second`` false, only the seconds
    in which a packet was offered. An empty cell is a quantity the second does not have.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(COLUMNS)
    for row in sorted(rows, key=lambda row: row.second):
        if every_second or row.packets_offered > 0:
            writer.writerow([_cell(row, name) for name in COLUMNS])
    return buffer.getvalue()


def delivery_curve_markdown(rows: Iterable[DeliverySecond], *, every_second: bool = False) -> str:
    """The delivery curve of ``rows`` as a Markdown table, with the same columns as the CSV.

    By default only the seconds in which a packet was offered are shown — the seconds of an empty
    sky are in the archived table and would drown a page; ``every_second`` shows them all.
    """
    lines = ["| " + " | ".join(COLUMNS) + " |", "| " + " | ".join("---" for _ in COLUMNS) + " |"]
    for row in sorted(rows, key=lambda row: row.second):
        if every_second or row.packets_offered > 0:
            lines.append("| " + " | ".join(_cell(row, name) for name in COLUMNS) + " |")
    return "\n".join(lines) + "\n"
