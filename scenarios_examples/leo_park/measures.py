"""The measures of the second experiment of the satellite line, from what its runs recorded.

The experiment is two runs of the park under the first shell of Starlink (``build.py`` beside
this module writes their documents): the park by satellite alone, and the park by its own
stations. This command reads the six measures of each run — over all the terminals it keeps — from
the run's record in the store and from its traces, and lays the runs it is given side by side:

    uv run python scenarios_examples/leo_park/measures.py --store-root <a store> \
        <run id> [<run id> ...]

With ``--csv`` or ``--json`` it writes the same figures as one row a run, for a document or a
script; with ``--terminals`` it adds a table of every terminal.
``scenarios_examples/results/leo_park_measures.csv`` is the CSV of the two runs the README
reports.

The six measures, and where each comes from:

* **The share of time with service, and the seconds without it.** For a terminal that a
  ``Service Link`` joins to a satellite, the engine samples its service at every refresh of the
  coupling — it has service while the satellite that serves it is in sight and one of its beams
  holds it — and the run's manifest carries the share and the seconds (``terminal_service``). The
  engine measures no service for a terminal on the ground: a terminal is served by its station for
  as long as its link stands and its station is in service, which the run shows by refusing none
  of its packets before the air. So for such a terminal the seconds without service are read from
  the packet trace: the seconds of the run in which an attempt at one of its packets was refused
  before the air for want of a link, a route or a node in service (``LINK_OUTAGE``, ``NO_ROUTE``,
  ``NODE_FAILED``, ``UNREGISTERED``), and the share is the rest of the run. That is coarser than
  the engine's sample, for it sees a second only if the terminal offered a packet in it.
* **The changes of satellite and the changes of beam, kept apart.** From the manifest's record of
  a terminal linked to a satellite, which counts ``Satellite Handover`` s and ``Cell Handover`` s
  by beam apart; from the run's ``satellite_handover`` and ``beam_handover`` events for a terminal
  on the ground, where there is nothing to count. The ``Cell Handover`` s between stations
  (``handover`` events) are counted apart as well, for either terminal.
* **The throughput delivered, the delay and the share of packets lost.** From the run's packet
  records and its ``packet_generated`` events, by the rules of the run's delivery curve
  (``wsim.runtime.delivery_curve``): a packet is delivered when a record of the run delivers it
  end to end, its delay is from its generation to its first arrival at its destination, and the
  throughput is the bytes it delivered over the run's duration. For a terminal linked to a
  satellite these agree with the traffic its record in the manifest carries, and
  ``tests/test_satellite/test_leo_park.py`` holds them to it.

Nothing here reads a clock or draws a number: the same run read twice gives the same figures.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from wsim.contracts import FailureReasonCode, NodeRole, RunManifest
from wsim.runtime import packet_trace_uri, trace_uri
from wsim.store import SqliteArtifactStore
from wsim.store.parquet import read_canonical_parquet

EVENT_TRACE_CATEGORY = "event_trace"

#: The failure codes by which an attempt at a packet is refused before the air because its
#: terminal cannot be served: no link standing, no route, or a node out of service.
NO_SERVICE_REASONS = frozenset(
    {
        FailureReasonCode.LINK_OUTAGE,
        FailureReasonCode.NO_ROUTE,
        FailureReasonCode.NODE_FAILED,
        FailureReasonCode.UNREGISTERED,
    }
)

SATELLITE_HANDOVER_EVENT = "satellite_handover"
BEAM_HANDOVER_EVENT = "beam_handover"
CELL_HANDOVER_EVENT = "handover"
GENERATED_EVENT = "packet_generated"

#: What the service of a terminal was read from: the engine's own measures in the manifest, or the
#: packet records of a terminal on the ground.
FROM_THE_MANIFEST = "manifest"
FROM_THE_PACKET_RECORDS = "packet records"

#: The measures the experiment compares, in the order the README sets them out: the name of the
#: field, how a table titles it, and how a figure is written.
MEASURES: tuple[tuple[str, str, str], ...] = (
    ("mean_service_share", "Mean share of time with service", "{:.4f}"),
    ("mean_no_service_s", "Mean seconds without service, a terminal", "{:.1f} s"),
    ("worst_no_service_s", "Worst seconds without service, a terminal", "{:.1f} s"),
    ("satellite_handovers_per_terminal", "Changes of satellite, a terminal", "{:.2f}"),
    ("beam_handovers_per_terminal", "Changes of beam, a terminal", "{:.2f}"),
    ("cell_handovers_per_terminal", "Changes of station, a terminal", "{:.2f}"),
    ("throughput_bps", "Throughput delivered, the park", "{:,.0f} bit/s"),
    ("throughput_per_terminal_bps", "Throughput delivered, a terminal", "{:,.0f} bit/s"),
    ("mean_delay_ms", "Delay of a delivered packet", "{:.2f} ms"),
    ("loss_share", "Share of packets lost", "{:.4f}"),
)

TERMINAL_COLUMNS: tuple[str, ...] = (
    "run_id",
    "node_id",
    "kind",
    "service_share",
    "no_service_s",
    "satellite_handovers",
    "beam_handovers",
    "cell_handovers",
    "packets_sent",
    "packets_delivered",
    "loss_share",
    "throughput_bps",
    "mean_delay_ms",
    "service_from",
)


@dataclass(frozen=True)
class TerminalMeasures:
    """The measures of one terminal of a run."""

    node_id: str
    kind: str
    service_share: float
    no_service_s: float
    satellite_handovers: int
    beam_handovers: int
    cell_handovers: int
    packets_sent: int
    packets_delivered: int
    loss_share: float
    throughput_bps: float
    mean_delay_ms: float | None
    service_from: str


@dataclass(frozen=True)
class ParkMeasures:
    """The measures of one run, over all the terminals it keeps."""

    run_id: str
    scenario_id: str
    base_seed: int
    constellation_ref: str
    duration_s: float
    terminals: int
    mean_service_share: float
    mean_no_service_s: float
    worst_no_service_s: float
    satellite_handovers_per_terminal: float
    beam_handovers_per_terminal: float
    cell_handovers_per_terminal: float
    throughput_bps: float
    throughput_per_terminal_bps: float
    mean_delay_ms: float | None
    packets_sent: int
    packets_delivered: int
    loss_share: float
    service_from: str
    per_terminal: tuple[TerminalMeasures, ...]

    def as_row(self) -> dict[str, Any]:
        """The run's measures as one row, without the table of its terminals."""
        row = asdict(self)
        del row["per_terminal"]
        return row


#: The columns of a run's row, in order: those of the CSV.
COLUMNS: tuple[str, ...] = (
    "run_id",
    "scenario_id",
    "base_seed",
    "constellation_ref",
    "duration_s",
    "terminals",
    *(name for name, _title, _format in MEASURES),
    "packets_sent",
    "packets_delivered",
    "service_from",
)


# ---------------------------------------------------------------------------
# Reading a run
# ---------------------------------------------------------------------------


def _trace(
    store: SqliteArtifactStore, manifest: RunManifest, category: str, uri_of: Callable[[str], str]
) -> pa.Table:
    """The trace of ``category`` that a run archived, verified against the checksum its manifest
    holds."""
    digest = manifest.artifact_checksums[category]
    path = store.verify_file_sha256(uri_of(digest), digest)
    table, _metadata = read_canonical_parquet(path)
    return table


def _events_of(events: pa.Table, kind: str) -> pa.Table:
    return events.filter(pc.equal(events.column("event_kind"), kind))


def _by_target(events: pa.Table) -> dict[str, int]:
    """How many of ``events`` each node had, by node id: an event's target is ``node:<id>``."""
    counts: dict[str, int] = {}
    for target in events.column("target_id").to_pylist():
        node_id = str(target)[len("node:") :]
        counts[node_id] = counts.get(node_id, 0) + 1
    return counts


def _generated(events: pa.Table) -> dict[str, tuple[str, float]]:
    """For every packet a run's flows generated: the node that generated it (the target of its
    ``packet_generated`` event) and when, by packet id."""
    generated: dict[str, tuple[str, float]] = {}
    if events.num_rows == 0:
        return generated
    rows = (
        _events_of(events, GENERATED_EVENT)
        .select(["sim_time_s", "target_id", "payload_json"])
        .to_pylist()
    )
    for row in rows:
        packet_id = str(json.loads(row["payload_json"])["flow_packet_id"])
        generated.setdefault(
            packet_id, (str(row["target_id"])[len("node:") :], float(row["sim_time_s"]))
        )
    return generated


def _flows_of(packets: pa.Table) -> dict[str, str]:
    """The flow of every packet a run has a record of, by packet id."""
    return {
        str(row["flow_packet_id"]): str(row["flow_id"])
        for row in packets.select(["flow_id", "flow_packet_id"]).to_pylist()
    }


def _first_arrivals(packets: pa.Table) -> dict[str, float]:
    """When each packet a run delivered end to end first arrived at its destination, by packet id,
    over the records of its last hop."""
    arrivals: dict[str, float] = {}
    delivered = packets.filter(pc.equal(packets.column("delivered_e2e"), True))
    for row in delivered.select(["sim_time_s", "flow_packet_id"]).to_pylist():
        packet_id = str(row["flow_packet_id"])
        arrivals[packet_id] = min(arrivals.get(packet_id, math.inf), float(row["sim_time_s"]))
    return arrivals


def _refused_seconds(packets: pa.Table) -> dict[str, set[int]]:
    """The seconds of the run in which an attempt at a packet of each node was refused before the
    air for want of service, by the node that sent the attempt."""
    seconds: dict[str, set[int]] = {}
    reasons = pa.array([code.value for code in NO_SERVICE_REASONS])
    refused = packets.filter(pc.is_in(packets.column("failure_reason"), value_set=reasons))
    for row in refused.select(["sim_time_s", "src_node_id"]).to_pylist():
        node_id = str(row["src_node_id"])
        seconds.setdefault(node_id, set()).add(math.floor(float(row["sim_time_s"]) + 1e-9))
    return seconds


def measures_of_run(store_root: Path, run_id: str) -> ParkMeasures:
    """The measures of the run ``run_id`` archived under ``store_root``."""
    with SqliteArtifactStore(store_root) as store:
        manifest = store.get_run_manifest(run_id)
        scenario = store.get_build_plan(manifest.build_plan_digest).expanded_scenario
        packets = _trace(store, manifest, "packet_trace", packet_trace_uri)
        events = _trace(
            store, manifest, EVENT_TRACE_CATEGORY, lambda sha: trace_uri("event_trace", sha)
        )

    duration_s = float(scenario.duration_s)
    terminals = sorted(
        node_id
        for node_id, node in scenario.nodes.items()
        if scenario.node_profiles[node.profile_id].role is NodeRole.TERMINAL
    )
    kinds = {
        node_id: str(scenario.nodes[node_id].metadata.get("terminal_type", "terminal"))
        for node_id in terminals
    }
    bytes_of_flow = {
        flow_id: flow.packet_size_bytes for flow_id, flow in scenario.traffic_flows.items()
    }

    generated = _generated(events)
    arrivals = _first_arrivals(packets)
    flow_of = _flows_of(packets)
    refused = _refused_seconds(packets)
    satellite_handovers = _by_target(_events_of(events, SATELLITE_HANDOVER_EVENT))
    beam_handovers = _by_target(_events_of(events, BEAM_HANDOVER_EVENT))
    cell_handovers = _by_target(_events_of(events, CELL_HANDOVER_EVENT))
    recorded = {record.node_id: record for record in manifest.terminal_service}

    sent = dict.fromkeys(terminals, 0)
    delivered = dict.fromkeys(terminals, 0)
    delivered_bytes = dict.fromkeys(terminals, 0)
    delay_sum_s = dict.fromkeys(terminals, 0.0)
    for packet_id, (node_id, generated_at_s) in generated.items():
        sent[node_id] += 1
        arrival = arrivals.get(packet_id)
        if arrival is None:
            continue  # lost: nothing delivers it by the end of the run
        delivered[node_id] += 1
        delivered_bytes[node_id] += bytes_of_flow.get(flow_of.get(packet_id, ""), 0)
        delay_sum_s[node_id] += arrival - generated_at_s

    per_terminal = []
    for node_id in terminals:
        if node_id in recorded:
            record = recorded[node_id]
            service_share, no_service_s = record.service_share, record.no_service_s
            satellites, beams = record.satellite_handover_count, record.beam_handover_count
            service_from = FROM_THE_MANIFEST
        else:
            no_service_s = float(len(refused.get(node_id, ())))
            service_share = 1.0 - no_service_s / duration_s if duration_s > 0.0 else 1.0
            satellites = satellite_handovers.get(node_id, 0)
            beams = beam_handovers.get(node_id, 0)
            service_from = FROM_THE_PACKET_RECORDS
        per_terminal.append(
            TerminalMeasures(
                node_id=node_id,
                kind=kinds[node_id],
                service_share=service_share,
                no_service_s=no_service_s,
                satellite_handovers=satellites,
                beam_handovers=beams,
                cell_handovers=cell_handovers.get(node_id, 0),
                packets_sent=sent[node_id],
                packets_delivered=delivered[node_id],
                loss_share=1.0 - delivered[node_id] / sent[node_id] if sent[node_id] else 0.0,
                throughput_bps=delivered_bytes[node_id] * 8 / duration_s
                if duration_s > 0.0
                else 0.0,
                mean_delay_ms=(
                    1000.0 * delay_sum_s[node_id] / delivered[node_id]
                    if delivered[node_id]
                    else None
                ),
                service_from=service_from,
            )
        )

    count = len(per_terminal)
    total_sent = sum(item.packets_sent for item in per_terminal)
    total_delivered = sum(item.packets_delivered for item in per_terminal)
    total_delay_ms = sum(
        item.mean_delay_ms * item.packets_delivered
        for item in per_terminal
        if item.mean_delay_ms is not None
    )

    def mean(value: Callable[[TerminalMeasures], float]) -> float:
        return sum(value(item) for item in per_terminal) / count if count else 0.0

    return ParkMeasures(
        run_id=manifest.run_id,
        scenario_id=manifest.scenario_id,
        base_seed=manifest.base_seed,
        constellation_ref=manifest.constellation_ref or "",
        duration_s=duration_s,
        terminals=count,
        mean_service_share=mean(lambda item: item.service_share),
        mean_no_service_s=mean(lambda item: item.no_service_s),
        worst_no_service_s=max((item.no_service_s for item in per_terminal), default=0.0),
        satellite_handovers_per_terminal=mean(lambda item: float(item.satellite_handovers)),
        beam_handovers_per_terminal=mean(lambda item: float(item.beam_handovers)),
        cell_handovers_per_terminal=mean(lambda item: float(item.cell_handovers)),
        throughput_bps=sum(item.throughput_bps for item in per_terminal),
        throughput_per_terminal_bps=mean(lambda item: item.throughput_bps),
        mean_delay_ms=total_delay_ms / total_delivered if total_delivered else None,
        packets_sent=total_sent,
        packets_delivered=total_delivered,
        loss_share=1.0 - total_delivered / total_sent if total_sent else 0.0,
        service_from=(
            FROM_THE_MANIFEST
            if all(item.service_from == FROM_THE_MANIFEST for item in per_terminal)
            else FROM_THE_PACKET_RECORDS
        ),
        per_terminal=tuple(per_terminal),
    )


# ---------------------------------------------------------------------------
# For a person to read
# ---------------------------------------------------------------------------


def _cell(value: Any, format_: str | None = None) -> str:
    if value is None:
        return "—"
    if format_ is not None:
        return format_.format(value)
    return str(value)


def _title(run: ParkMeasures) -> str:
    return f"{run.scenario_id} ({run.run_id[len('run-') : len('run-') + 8]})"


def side_by_side(runs: Sequence[ParkMeasures]) -> str:
    """The measures of ``runs`` as a Markdown table: a row a measure, a column a run."""
    lines = [
        "| Measure | " + " | ".join(_title(run) for run in runs) + " |",
        "| --- | " + " | ".join("---" for _ in runs) + " |",
    ]
    for name, title, format_ in MEASURES:
        lines.append(
            f"| {title} | " + " | ".join(_cell(getattr(run, name), format_) for run in runs) + " |"
        )
    lines.append(
        "| Packets offered / delivered | "
        + " | ".join(f"{run.packets_sent:,} / {run.packets_delivered:,}" for run in runs)
        + " |"
    )
    lines.append("| Terminals | " + " | ".join(str(run.terminals) for run in runs) + " |")
    lines.append("| Service read from | " + " | ".join(run.service_from for run in runs) + " |")
    return "\n".join(lines) + "\n"


def terminals_table(runs: Sequence[ParkMeasures]) -> str:
    """Every terminal of every run, a row each, as CSV with the columns of
    :data:`TERMINAL_COLUMNS`."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=TERMINAL_COLUMNS, lineterminator="\n")
    writer.writeheader()
    for run in runs:
        for item in run.per_terminal:
            writer.writerow({"run_id": run.run_id, **asdict(item)})
    return buffer.getvalue()


def runs_csv(runs: Sequence[ParkMeasures]) -> str:
    """The measures of ``runs`` as CSV: the columns of :data:`COLUMNS`, a row a run."""
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    for run in runs:
        writer.writerow(run.as_row())
    return buffer.getvalue()


def runs_json(runs: Sequence[ParkMeasures]) -> str:
    """The measures of ``runs`` as JSON, a list of the rows of the CSV."""
    return json.dumps([run.as_row() for run in runs], indent=2, sort_keys=False) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="measures.py",
        description="The measures of the second experiment of the satellite line, from its runs.",
    )
    parser.add_argument(
        "--store-root", type=Path, required=True, help="The store the runs are archived in."
    )
    parser.add_argument("run_ids", nargs="+", metavar="RUN_ID", help="The runs to read.")
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--csv", action="store_true", help="Write one row a run as CSV.")
    kind.add_argument("--json", action="store_true", help="Write one row a run as JSON.")
    parser.add_argument(
        "--terminals",
        action="store_true",
        help="Add a table of every terminal (CSV) after the measures.",
    )
    args = parser.parse_args(argv)

    runs = [measures_of_run(args.store_root, run_id) for run_id in args.run_ids]
    if args.csv:
        sys.stdout.write(runs_csv(runs))
    elif args.json:
        sys.stdout.write(runs_json(runs))
    else:
        sys.stdout.write(side_by_side(runs))
    if args.terminals:
        sys.stdout.write("\n" + terminals_table(runs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
