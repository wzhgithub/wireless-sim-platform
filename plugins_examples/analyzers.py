"""``AnalyzerPlugin`` example: ``ComparisonAnalyzerPlugin``.

The analyzer reads what a run archived — its ``RunManifest`` and its canonical Parquet packet
trace — and returns one structured report::

    {"schema": "wsim.analysis.comparison/1", "run_id": ..., "metrics": {...},
     "control": {...}, "baseline": {...} | None, "comparison": {...} | None}

``metrics`` is computed from the packet trace itself rather than copied from the manifest: the
delivery ratio, the mean effective SINR, the hop-transmission and end-to-end-delivery counts, the
breakdown of unified failure reason codes and the dominant one.

With a baseline run — the unmitigated run an experiment names in
``ExperimentSpec.baseline_run_id`` — the report also carries ``comparison``: the change in delivery
ratio, delivered packets and mean SINR, and a verdict.

``parquet_dir`` is where the run's traces are. It is either the root of the artifact store that
archived the run (traces then sit at their store-relative URIs, which the analyzer derives from the
checksums in the manifest) or a flat directory holding ``packet_trace.parquet``.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from wsim.contracts import (
    PluginKind,
    PluginManifest,
    ResourceNotFoundError,
    RunManifest,
    sha256_canonical,
)
from wsim.runtime import read_packet_trace_parquet, trace_uri

#: ``plugin_id`` of the example, for the manifest and the plugin registry.
COMPARISON_ANALYZER = "plugins_examples.comparison_analyzer"
#: ``schema`` tag carried by every report, so a consumer can tell reports apart.
REPORT_SCHEMA = "wsim.analysis.comparison/1"

PACKET_TRACE = "packet_trace"
FLAT_TRACE_FILENAME = f"{PACKET_TRACE}.parquet"


def trace_path(manifest: RunManifest, parquet_dir: Path) -> Path:
    """Where the packet trace of ``manifest`` lives under ``parquet_dir`` (see the module doc)."""
    flat = parquet_dir / FLAT_TRACE_FILENAME
    if flat.is_file():
        return flat
    digest = manifest.artifact_checksums.get(PACKET_TRACE)
    if digest is None:
        raise ResourceNotFoundError(
            f"run '{manifest.run_id}' archived no packet trace, so there is nothing to analyse",
            details={"reason": "no_packet_trace", "run_id": manifest.run_id},
        )
    return parquet_dir / trace_uri(PACKET_TRACE, digest)


def summarize(manifest: RunManifest, parquet_dir: Path) -> dict[str, Any]:
    """The delivery, SINR and failure metrics of one run, computed from its packet trace."""
    records = read_packet_trace_parquet(trace_path(manifest, parquet_dir))
    sinrs = [record.effective_sinr_db for record in records if record.effective_sinr_db is not None]
    failures = Counter(
        record.failure_reason.value for record in records if record.failure_reason is not None
    )
    delivered = sum(1 for record in records if record.delivered_e2e)
    sent = manifest.metrics_summary.total_e2e_packets_sent
    ordered = dict(sorted(failures.items()))
    return {
        "packets_sent": sent,
        "packets_delivered": delivered,
        "delivery_ratio": delivered / sent if sent else 0.0,
        "hop_transmissions": len(records),
        "mean_sinr_db": sum(sinrs) / len(sinrs) if sinrs else None,
        "failure_reasons": ordered,
        "dominant_failure": next(iter(ordered), None),
    }


def compare(baseline: dict[str, Any], treatment: dict[str, Any]) -> dict[str, Any]:
    """What changed from ``baseline`` to ``treatment``, and whether that is an improvement."""
    ratio_delta = float(treatment["delivery_ratio"]) - float(baseline["delivery_ratio"])
    mean_before, mean_after = baseline["mean_sinr_db"], treatment["mean_sinr_db"]
    return {
        "delivery_ratio_delta": ratio_delta,
        "packets_delivered_delta": int(treatment["packets_delivered"])
        - int(baseline["packets_delivered"]),
        "mean_sinr_db_delta": (
            None
            if mean_before is None or mean_after is None
            else float(mean_after) - float(mean_before)
        ),
        "failure_reasons_delta": {
            code: int(treatment["failure_reasons"].get(code, 0)) - int(count)
            for code, count in baseline["failure_reasons"].items()
            if int(treatment["failure_reasons"].get(code, 0)) != int(count)
        },
        "verdict": (
            "improved" if ratio_delta > 0.0 else "regressed" if ratio_delta < 0.0 else "unchanged"
        ),
    }


class ComparisonAnalyzerPlugin:
    """``analyze(manifest, parquet_dir)``: one run's metrics, with an optional baseline."""

    def __init__(
        self, baseline: RunManifest | None = None, *, baseline_parquet_dir: Path | None = None
    ) -> None:
        self.baseline = baseline
        #: Where the baseline's traces are, when they are not under the analysed run's directory.
        self.baseline_parquet_dir = baseline_parquet_dir

    def analyze(self, run_manifest: RunManifest, parquet_dir: Path) -> dict[str, Any]:
        metrics = summarize(run_manifest, parquet_dir)
        report: dict[str, Any] = {
            "schema": REPORT_SCHEMA,
            "run_id": run_manifest.run_id,
            "scenario_id": run_manifest.scenario_id,
            "replay_mode": run_manifest.replay_mode.value,
            "metrics": metrics,
            "control": {
                "decisions": run_manifest.metrics_summary.control_decisions_count,
                "fallbacks": run_manifest.metrics_summary.control_fallback_count,
            },
            "baseline": None,
            "comparison": None,
        }
        if self.baseline is not None:
            baseline_metrics = summarize(self.baseline, self.baseline_parquet_dir or parquet_dir)
            report["baseline"] = {
                "run_id": self.baseline.run_id,
                "metrics": baseline_metrics,
            }
            report["comparison"] = compare(baseline_metrics, metrics)
        return report


def comparison_analyzer_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the analyzer is registered and named by a preset."""
    return PluginManifest(
        plugin_id=COMPARISON_ANALYZER,
        version="1.0.0",
        kind=PluginKind.ANALYZER,
        entrypoint="plugins_examples.analyzers:ComparisonAnalyzerPlugin",
        dependencies_lock_hash=sha256_canonical({"requirements": ["pyarrow>=18.0"]}),
    )


__all__ = [
    "COMPARISON_ANALYZER",
    "FLAT_TRACE_FILENAME",
    "REPORT_SCHEMA",
    "ComparisonAnalyzerPlugin",
    "compare",
    "comparison_analyzer_manifest",
    "summarize",
    "trace_path",
]
