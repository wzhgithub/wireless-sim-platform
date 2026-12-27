"""The measures of the fourth experiment of the satellite line, from what its runs recorded.

The experiment is four runs of the park by satellite alone (``build.py`` beside this module writes
their documents): over the ``Transparent Payload`` and over the ``Regenerative Payload``, each with
the station fed from the satellites over the park and from a satellite three planes away. The six
measures of a run are those of the second experiment, read by ``scenarios_examples.leo_park.
measures`` from the run's record in the store and its traces; this command adds what the run's
manifest says of its payload and of its constellation, and lays the runs it is given side by side:

    uv run python scenarios_examples/leo_regen/measures.py --store-root <a store> \\
        <run id> [<run id> ...]

With ``--csv`` or ``--json`` it writes the same figures as one row a run, for a document or a
script. ``scenarios_examples/results/leo_regen_measures.csv`` is the CSV of the four runs the
README reports. Nothing here reads a clock or draws a number: the same run read twice gives the
same figures.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scenarios_examples.leo_park import measures as park_measures
from wsim.contracts import PayloadKind
from wsim.store import SqliteArtifactStore

#: The columns of a run's row beyond the second experiment's: the payload and the links of the
#: constellation the run was made with, and how many hops over the grid the packets took.
EXTRA_COLUMNS: tuple[str, ...] = (
    "satellite_payload",
    "inter_satellite_links",
    "mean_hops_per_delivered_packet",
)


@dataclass(frozen=True)
class PayloadMeasures:
    """The measures of one run of the experiment: the second experiment's six measures, with what
    the run's manifest says of its payload and the path its packets took."""

    park: park_measures.ParkMeasures
    satellite_payload: PayloadKind | None
    inter_satellite_links: bool
    mean_hops_per_delivered_packet: float | None

    def as_row(self) -> dict[str, Any]:
        row = self.park.as_row()
        row.pop("per_terminal", None)
        row.update(
            satellite_payload=self.satellite_payload,
            inter_satellite_links=self.inter_satellite_links,
            mean_hops_per_delivered_packet=self.mean_hops_per_delivered_packet,
        )
        return row


#: The columns of a run's row, in order: those of the CSV.
COLUMNS: tuple[str, ...] = (*park_measures.COLUMNS, *EXTRA_COLUMNS)


def measures_of_run(store_root: Path, run_id: str) -> PayloadMeasures:
    """The measures of the run ``run_id`` archived under ``store_root``: the second experiment's
    six, with the payload its manifest names and the hops its delivered packets took, read from the
    run's packet trace — one record a hop that arrived intact."""
    measures = park_measures.measures_of_run(store_root, run_id)
    with SqliteArtifactStore(store_root) as store:
        manifest = store.get_run_manifest(run_id)
        plan = store.get_build_plan(manifest.build_plan_digest)
        packets = park_measures._trace(
            store, manifest, "packet_trace", park_measures.packet_trace_uri
        )
    delivered = packets.filter(park_measures.pc.equal(packets.column("delivered_e2e"), True))
    finished = {
        str(row["flow_packet_id"]) for row in delivered.select(["flow_packet_id"]).to_pylist()
    }
    hops: dict[str, int] = {}
    for row in packets.select(["flow_packet_id", "delivered_hop"]).to_pylist():
        packet_id = str(row["flow_packet_id"])
        if row["delivered_hop"] and packet_id in finished:
            hops[packet_id] = hops.get(packet_id, 0) + 1
    return PayloadMeasures(
        park=measures,
        satellite_payload=manifest.satellite_payload,
        inter_satellite_links=plan.constellation is not None
        and plan.constellation.inter_satellite_links is not None,
        mean_hops_per_delivered_packet=(
            sum(hops[packet_id] for packet_id in finished) / len(finished) if finished else None
        ),
    )


def side_by_side(runs: Sequence[PayloadMeasures]) -> str:
    """The measures of ``runs`` as a Markdown table: a row a measure, a column a run, with the
    payload of each run and the hops its packets took."""
    lines = [
        "| Measure | " + " | ".join(park_measures._title(run.park) for run in runs) + " |",
        "| --- | " + " | ".join("---" for _ in runs) + " |",
        "| Payload | " + " | ".join(run.satellite_payload or "—" for run in runs) + " |",
    ]
    lines.extend(park_measures.side_by_side([run.park for run in runs]).splitlines()[2:])
    lines.append(
        "| Hops of a delivered packet | "
        + " | ".join(
            "—"
            if run.mean_hops_per_delivered_packet is None
            else f"{run.mean_hops_per_delivered_packet:.2f}"
            for run in runs
        )
        + " |"
    )
    return "\n".join(lines) + "\n"


def runs_csv(runs: Sequence[PayloadMeasures]) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    for run in runs:
        writer.writerow(run.as_row())
    return buffer.getvalue()


def runs_json(runs: Sequence[PayloadMeasures]) -> str:
    return json.dumps([run.as_row() for run in runs], indent=2, sort_keys=False) + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="measures.py",
        description="The measures of the fourth experiment of the satellite line, from its runs.",
    )
    parser.add_argument(
        "--store-root", type=Path, required=True, help="The store the runs are archived in."
    )
    parser.add_argument("run_ids", nargs="+", metavar="RUN_ID", help="The runs to read.")
    kind = parser.add_mutually_exclusive_group()
    kind.add_argument("--csv", action="store_true", help="Write one row a run as CSV.")
    kind.add_argument("--json", action="store_true", help="Write one row a run as JSON.")
    args = parser.parse_args(argv)

    runs = [measures_of_run(args.store_root, run_id) for run_id in args.run_ids]
    if args.csv:
        sys.stdout.write(runs_csv(runs))
    elif args.json:
        sys.stdout.write(runs_json(runs))
    else:
        sys.stdout.write(side_by_side(runs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
