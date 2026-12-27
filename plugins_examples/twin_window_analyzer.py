"""``AnalyzerPlugin``: a run folded into statistics windows, for the comparison with a baseline.

The playback of a run (``wsim.twin.replay``) is made from the same folding of the same traces. What
this plugin adds is the analyzer's door to it: a scenario that binds the plugin gets a window
report beside the reports of its other analyzers, and a report holds what a reader wants of a run
as a whole before opening its playback — how many windows it has, what happened in each, and which
nodes lost the most.

Every number is read off the run's packet trace, event trace and control log, each checked against
the checksum the run's manifest records. A quantity the engine did not trace is absent and never
made up: a run on an engine that keeps no ``Physical Resource Block`` allocations reports none.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from wsim.contracts import PluginKind, PluginManifest, RunManifest, sha256_canonical
from wsim.twin.replay import (
    DEFAULT_WINDOW_MS,
    AggregatedRun,
    RunDirectory,
    aggregate_run,
    read_run_traces,
)

PLUGIN_ID = "plugins_examples.twin_window_analyzer"
PLUGIN_VERSION = "1.0.0"
#: What a report says it is, so that a reader can tell one from another kind of analysis.
REPORT_SCHEMA = "wsim-window-analysis/1"

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "window_ms": {
            "type": "integer",
            "minimum": 1,
            "default": DEFAULT_WINDOW_MS,
            "description": "Length of the statistics windows the run is folded into, in ms.",
        }
    },
}

#: How many terminals a report names among those that lost the most, at the most.
TOP_LOSERS = 20


def twin_window_analyzer_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the window analyzer is registered."""
    return PluginManifest(
        plugin_id=PLUGIN_ID,
        version=PLUGIN_VERSION,
        kind=PluginKind.ANALYZER,
        entrypoint=f"{PLUGIN_ID}:TwinWindowAnalyzer",
        config_schema=CONFIG_SCHEMA,
        dependencies_lock_hash=sha256_canonical({"requirements": ["numpy>=2.0", "pyarrow>=18.0"]}),
    )


class TwinWindowAnalyzer:
    """``analyze(run_manifest, parquet_dir)``: one run, window by window.

    ``window_ms`` is the length of the windows, 100 ms unless a binding says another. The plugin
    holds nothing of a run between two analyses: two runs analysed one after the other share no
    state, as two services never do.
    """

    def __init__(self, window_ms: int = DEFAULT_WINDOW_MS) -> None:
        if window_ms < 1:
            raise ValueError(f"a statistics window is at least one millisecond, not {window_ms}")
        self.window_ms = window_ms

    def __repr__(self) -> str:
        return f"{type(self).__name__}(window_ms={self.window_ms})"

    def analyze(self, run_manifest: RunManifest, parquet_dir: Path) -> dict[str, Any]:
        return window_report(
            aggregate_run(
                read_run_traces(run_manifest, RunDirectory(parquet_dir)), window_ms=self.window_ms
            )
        )


def window_report(run: AggregatedRun) -> dict[str, Any]:
    """What a reader wants of a folded run as a whole: its shape, each window, and its losers."""
    c = run.columns
    lost = c["lost"].sum(axis=0)
    retransmitted = c["retransmissions"].sum(axis=0)
    throughput = c["throughput"].sum(axis=0) * 8.0 / 1e6 / max(run.duration_s, 1e-9)
    losers = sorted(
        range(len(run.terminals)),
        key=lambda column: (-lost[column + len(run.stations)], run.terminals[column]),
    )[:TOP_LOSERS]
    resources = run.resources()
    return {
        "schema": REPORT_SCHEMA,
        "plugin_id": PLUGIN_ID,
        "plugin_version": PLUGIN_VERSION,
        "run_id": run.run_id,
        "scenario_id": run.scenario_id,
        "engine_backend": run.engine_backend.value,
        "confidence_level": run.confidence_level.value,
        "window_ms": run.window_ms,
        "frame_count": run.frame_count,
        "duration_s": run.duration_s,
        "station_count": len(run.stations),
        "terminal_count": len(run.terminals),
        "totals": {
            "hop_transmissions": float(c["transmissions"].sum()),
            "hop_successes": float(c["successes"].sum()),
            "packets_lost": float(lost.sum()),
            "retransmissions": float(retransmitted.sum()),
            "handovers": float(c["handovers"].sum()),
            "prb_allocated": float(c["prb_used"].sum()),
        },
        "windows": [
            {
                "window_index": window,
                "hop_transmissions": int(round(c["transmissions"][window])),
                "hop_successes": int(round(c["successes"][window])),
                "mean_sinr_db": (
                    c["sinr_sum"][window] / c["sinr_count"][window]
                    if c["sinr_count"][window]
                    else None
                ),
                "handovers": int(round(c["handovers"][window].sum())),
            }
            for window in range(run.frame_count)
        ],
        "stations": [
            {
                "node_id": node_id,
                "attached_terminal_visits": int(round(c["attached"][:, column].sum())),
                "downlink_throughput_mbps": _mbps(
                    c["downlink_bytes"][:, column].sum(), run.duration_s
                ),
                "uplink_throughput_mbps": _mbps(c["uplink_bytes"][:, column].sum(), run.duration_s),
                "mean_prb_utilization": float(c["prb_utilization"][:, column].mean()),
                "mean_load": float(c["load"][:, column].mean()),
                # What the station was granted and carried over the whole run (Q38): its
                # ``Resource Utilisation`` and its ``Carrying Efficiency``.
                "prb_granted": resources[column].prb_granted,
                "prb_available": resources[column].prb_available,
                "resource_utilisation": resources[column].resource_utilisation,
                "payload_delivered_bytes": resources[column].payload_delivered_bytes,
                "carrying_efficiency_bytes_per_prb": resources[
                    column
                ].carrying_efficiency_bytes_per_prb,
            }
            for column, node_id in enumerate(run.stations)
        ],
        "terminals_that_lost_the_most": [
            {
                "node_id": run.terminals[column],
                "packets_lost": int(round(lost[column + len(run.stations)])),
                "retransmissions": int(round(retransmitted[column + len(run.stations)])),
                "effective_throughput_mbps": float(throughput[column + len(run.stations)]),
            }
            for column in losers
            if lost[column + len(run.stations)] > 0
        ],
    }


def _mbps(bytes_delivered: float, duration_s: float) -> float:
    """Megabits per second from a count of bytes delivered over the whole of a run."""
    return max(float(bytes_delivered) * 8.0 / 1e6 / duration_s, 0.0) if duration_s > 0.0 else 0.0


__all__ = [
    "CONFIG_SCHEMA",
    "PLUGIN_ID",
    "PLUGIN_VERSION",
    "REPORT_SCHEMA",
    "TOP_LOSERS",
    "TwinWindowAnalyzer",
    "twin_window_analyzer_manifest",
    "window_report",
]
