"""Runs side by side: what each measured, and how far each is from the baseline.

A user who has made several runs of one scene — with another scheduling strategy, another engine
backend, another edit — wants them on one table: the same quantities for every run, and the
difference from the run they were set against. :class:`CompareService` makes that table from what
each run archived, with no estimate in it: every number is counted from the run's own packet trace
or read from its ``RunManifest``, and each run keeps its own ``ConfidenceLevel``, so that a run of
one confidence is never shown as though it had another's.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from wsim.contracts import RunManifest, sha256_canonical
from wsim.contracts.enums import ConfidenceLevel
from wsim.contracts.twin import TwinFrozenModel
from wsim.twin.replay import read_run_traces


class MetricDelta(TwinFrozenModel):
    """One quantity of one run against the baseline's, and the difference between them."""

    metric: str
    baseline: float | None
    value: float | None
    delta: float | None = None
    """``None`` when either run has no value for the quantity."""
    unit: str = ""


class RunComparison(TwinFrozenModel):
    """One run as the comparison table reads it."""

    run_id: str
    scenario_id: str
    engine_backend: str
    confidence_level: ConfidenceLevel
    metrics: dict[str, float | None]
    """What the run measured, by the name of the quantity."""
    unit: dict[str, str] = {}
    """The unit of each quantity, where it has one."""


class CompareRunsResponse(TwinFrozenModel):
    """Several runs on one table, each with its distance from the baseline."""

    baseline_run_id: str
    runs: tuple[RunComparison, ...]
    deltas: dict[str, tuple[MetricDelta, ...]] = {}
    """For each run that is not the baseline, its quantities against the baseline's."""
    comparable: bool
    """Whether every run was made on the same engine backend and with the same confidence."""


#: The quantities compared, and the unit of each.
QUANTITIES: dict[str, str] = {
    "hop_transmissions": "hops",
    "hop_successes": "hops",
    "hop_delivery_ratio": "ratio",
    "mean_sinr_db": "dB",
    "packets_sent": "packets",
    "packets_delivered": "packets",
    "packet_delivery_ratio": "ratio",
    "mean_delay_ms": "ms",
    "effective_throughput_mbps": "Mbit/s",
    "control_decisions": "decisions",
}


class CompareService:
    """Puts runs side by side, each with its distance from a baseline."""

    def __init__(self, source: Any) -> None:
        """``source`` is the store the runs' traces are read from, each checked against its
        checksum."""
        self._source = source

    def metrics_of(self, manifest: RunManifest) -> dict[str, float | None]:
        """What one run measured, by quantity: from its packet trace and its manifest."""
        traces = read_run_traces(manifest, self._source)
        scenario = traces.scenario
        size_of = (
            {
                flow_id: int(flow.packet_size_bytes)
                for flow_id, flow in scenario.traffic_flows.items()
            }
            if scenario is not None
            else {}
        )
        sent: dict[str, set[str]] = {}
        delivered: dict[str, set[str]] = {}
        first_seen: dict[str, float] = {}
        delivered_at: dict[str, float] = {}
        bytes_delivered = 0
        for record in traces.records:
            packet = (record.lineage.flow_id, record.lineage.flow_packet_id)
            sent.setdefault(packet[0], set()).add(packet[1])
            if record.sim_time_s < first_seen.get(packet[1], float("inf")):
                first_seen[packet[1]] = record.sim_time_s
            if record.delivered_e2e and packet[1] not in delivered_at:
                delivered.setdefault(packet[0], set()).add(packet[1])
                delivered_at[packet[1]] = record.sim_time_s
                bytes_delivered += size_of.get(packet[0], 0)
        packets_sent = sum(len(ids) for ids in sent.values())
        packets_delivered = len(delivered_at)
        summary = manifest.metrics_summary
        duration_s = float(scenario.duration_s) if scenario is not None else 0.0
        return {
            "hop_transmissions": float(summary.total_hop_transmissions),
            "hop_successes": float(summary.total_hop_successes),
            "hop_delivery_ratio": (
                summary.total_hop_successes / summary.total_hop_transmissions
                if summary.total_hop_transmissions
                else None
            ),
            "mean_sinr_db": summary.mean_sinr_db,
            "packets_sent": float(packets_sent),
            "packets_delivered": float(packets_delivered),
            "packet_delivery_ratio": packets_delivered / packets_sent if packets_sent else None,
            "mean_delay_ms": (
                1000.0
                * sum(delivered_at[packet] - first_seen[packet] for packet in delivered_at)
                / packets_delivered
                if packets_delivered
                else None
            ),
            "effective_throughput_mbps": (
                bytes_delivered * 8.0 / 1e6 / duration_s if duration_s > 0.0 else None
            ),
            "control_decisions": float(summary.control_decisions_count),
        }

    def compare(
        self, runs: Sequence[RunManifest], *, baseline_run_id: str | None = None
    ) -> CompareRunsResponse:
        """``runs`` side by side. The baseline is the run ``baseline_run_id`` names, or the first.

        Every run is a row with the quantities of :data:`QUANTITIES`; every run after the baseline
        also has, for each quantity, the baseline's value, its own, and the difference.
        """
        if not runs:
            raise ValueError("a comparison holds at least one run")
        baseline = next(
            (run for run in runs if run.run_id == (baseline_run_id or runs[0].run_id)), runs[0]
        )
        measured = {run.run_id: self.metrics_of(run) for run in runs}
        rows = tuple(
            RunComparison(
                run_id=run.run_id,
                scenario_id=run.scenario_id,
                engine_backend=run.engine_backend.value,
                confidence_level=run.confidence_level,
                metrics={name: measured[run.run_id][name] for name in QUANTITIES},
                unit=dict(QUANTITIES),
            )
            for run in runs
        )
        deltas = {
            run.run_id: tuple(
                MetricDelta(
                    metric=name,
                    baseline=measured[baseline.run_id][name],
                    value=measured[run.run_id][name],
                    delta=(
                        None
                        if measured[run.run_id][name] is None
                        or measured[baseline.run_id][name] is None
                        else measured[run.run_id][name] - measured[baseline.run_id][name]  # type: ignore[operator]
                    ),
                    unit=QUANTITIES[name],
                )
                for name in QUANTITIES
            )
            for run in runs
            if run.run_id != baseline.run_id
        }
        return CompareRunsResponse(
            baseline_run_id=baseline.run_id,
            runs=rows,
            deltas=deltas,
            comparable=len({(run.engine_backend, run.confidence_level) for run in runs}) == 1,
        )


def comparison_digest(response: CompareRunsResponse) -> str:
    """The canonical digest of a comparison, for an export to say what it holds."""
    return sha256_canonical(response.model_dump(mode="json"))
