"""Why a metric moved: which events of a run line up with which changes in its quantities.

A user watching a playback sees a terminal's throughput fall, or its SINR, and asks what happened.
:class:`CorrelationAnalyzer` answers from what the run traced. It takes a metric of the run window
by window — the network's delivery ratio, or one terminal's throughput or SINR — and finds the
windows in which it fell away from the run's usual level. Then it looks at what else the run
traced in every window: handovers, paths that bodies of the venue blocked, jammers emitting, nodes
out of service, resource blocks running full, and the decisions of control policies. For each of
those it measures how closely its window-by-window series moves with the metric's (a Pearson
correlation over the windows of the run), and for each fallen window it names what was going on.

This is correlation, and the report says so. An event that happens whenever a metric falls is a
candidate cause, not a proven one: the two may follow from a third thing, such as a terminal
driving behind a building, which blocks a path and brings a handover both.
"""

from __future__ import annotations

import numpy as np

from wsim.contracts.twin import (
    CorrelationAnalysisResponse,
    CorrelationFactor,
    CorrelationFactorKind,
)
from wsim.twin.replay import AggregatedRun

__all__ = ["ANOMALY_SHARE", "METRICS", "CorrelationAnalyzer"]

#: How far below its median over the run a metric must fall in a window to be a fall.
ANOMALY_SHARE = 0.2

#: The metrics a report can be about, by name: of the network, or of one terminal.
METRICS = (
    "delivery_ratio",
    "mean_sinr_db",
    "effective_throughput_mbps",
    "sinr_db",
    "rsrp_dbm",
)

_KINDS: tuple[CorrelationFactorKind, ...] = (
    "occlusion",
    "handover",
    "interference",
    "congestion",
    "fault",
    "control_decision",
)

#: What each factor's series counts in a window.
_LABELS: dict[str, str] = {
    "occlusion": "terminals with a path blocked by a body of the venue",
    "handover": "handovers",
    "interference": "jammers emitting",
    "congestion": "how full the busiest station's resource blocks were",
    "fault": "nodes going out of service",
    "control_decision": "decisions of the control policies",
}


class CorrelationAnalyzer:
    """Links what a run traced to how its quantities moved, window by window."""

    def analyze(
        self,
        run: AggregatedRun,
        *,
        metric: str = "delivery_ratio",
        node_id: str | None = None,
        baseline_run_id: str | None = None,
        window_idx: int | None = None,
    ) -> CorrelationAnalysisResponse:
        """A report on ``metric`` over ``run`` — for the whole network, or for ``node_id``.

        With ``window_idx`` the report is about that window alone: whether the metric fell there,
        and what was going on. Without it, it is about every window in which the metric fell.
        """
        if metric not in METRICS:
            raise ValueError(f"a report is about one of {', '.join(METRICS)}, not {metric!r}")
        c = run.columns
        with np.errstate(divide="ignore", invalid="ignore"):
            delivery = np.where(c["transmissions"] > 0, c["successes"] / c["transmissions"], np.nan)
        series: dict[str, np.ndarray] = {
            "delivery_ratio": delivery,
            "mean_sinr_db": c["sinr_sum"] / c["sinr_count"],
        }
        column: int | None = None
        if node_id is not None:
            if node_id not in run.terminals:
                raise ValueError(f"{node_id!r} is not a terminal of run {run.run_id}")
            column = len(run.stations) + run.terminals.index(node_id)
            series["effective_throughput_mbps"] = (
                c["throughput"][:, column] * 8.0 / 1e6 / run.window_s
            )
            series["sinr_db"] = c["sinr"][:, column] / c["radio_count"][:, column]
            series["rsrp_dbm"] = c["rsrp"][:, column] / c["radio_count"][:, column]
        values = series[metric]
        factors = {
            "occlusion": c["occluded"][:, len(run.stations) :].sum(axis=1).astype(np.float64),
            "handover": c["handovers"].sum(axis=1),
            "interference": c["jammer_on"],
            "congestion": (
                c["prb_utilization"][:, : len(run.stations)].max(axis=1)
                if run.stations
                else np.zeros(run.frame_count)
            ),
            "fault": c["faults"],
            "control_decision": c["decisions"],
        }
        falling = _fell_windows(values) if window_idx is None else None
        if window_idx is not None:
            if not 0 <= window_idx < run.frame_count:
                raise ValueError(
                    f"window {window_idx} is not one of the {run.frame_count} of this run"
                )
            fell = bool(_fell_windows(values)[window_idx])
        else:
            fell = bool(falling is not None and falling.any())
        reports: list[CorrelationFactor] = []
        for kind in _KINDS:
            if node_id is not None and kind in ("occlusion", "handover"):
                own = c["occluded" if kind == "occlusion" else "handovers"][:, column]
                trace = own.astype(np.float64)
            else:
                trace = factors[kind]
            correlation = _pearson(trace, values)
            reports.append(
                CorrelationFactor(
                    kind=kind,
                    correlation=correlation,
                    contribution=0.0,
                    node_id=node_id,
                    explanation=_explain(kind, trace, values, correlation),
                )
            )
        in_fall = falling if falling is not None else np.zeros(run.frame_count, dtype=bool)
        if window_idx is not None:
            in_fall = np.zeros(run.frame_count, dtype=bool)
            in_fall[window_idx] = fell
        weights = {report.kind: report for report in reports}
        active = {
            kind: float(factors[kind][in_fall].sum()) if in_fall.any() else 0.0 for kind in _KINDS
        }
        if node_id is not None:
            for kind in ("occlusion", "handover"):
                own = c["occluded" if kind == "occlusion" else "handovers"][:, column]
                active[kind] = float(own[in_fall].sum()) if in_fall.any() else 0.0
        scored = {kind: active[kind] * abs(weights[kind].correlation) for kind in _KINDS}
        total = sum(scored.values())
        primary = max(scored, key=lambda kind: (scored[kind], kind)) if total > 0.0 else None
        reports = [
            report.model_copy(
                update={"contribution": (scored[report.kind] / total if total > 0.0 else 0.0)}
            )
            for report in reports
        ]
        falling_windows = [int(which) for which in np.flatnonzero(in_fall)]
        if window_idx is not None and not fell:
            summary = f"{metric} did not fall in window {window_idx} of run {run.run_id}."
        elif not falling_windows:
            summary = f"{metric} did not fall in any window of run {run.run_id}."
        elif primary is None:
            summary = (
                f"{metric} fell in {len(falling_windows)} of {run.frame_count} windows of run"
                f" {run.run_id}, and nothing the run traced lines up with the falls."
            )
        else:
            summary = (
                f"{metric} fell in {len(falling_windows)} of {run.frame_count} windows of run"
                f" {run.run_id}; what lines up most closely with the falls is {primary}"
                f" ({_LABELS[primary]}), by correlation over the windows. A correlation is not a"
                " cause: both may follow from something else the run traced."
            )
        return CorrelationAnalysisResponse(
            run_id=run.run_id,
            baseline_run_id=baseline_run_id,
            node_id=node_id,
            window_idx=window_idx,
            metric=metric,
            factors=tuple(reports),
            primary_factor=primary,
            summary=summary,
        )


def _fell_windows(values: np.ndarray) -> np.ndarray:
    """The windows in which ``values`` falls a fifth or more below its median over the run."""
    finite = values[np.isfinite(values)]
    if not finite.size:
        return np.zeros(len(values), dtype=bool)
    usual = float(np.median(finite))
    if usual <= 0.0:
        return np.isfinite(values) & (values < usual * (1.0 - ANOMALY_SHARE))
    return np.isfinite(values) & (values < usual * (1.0 - ANOMALY_SHARE))


def _pearson(trace: np.ndarray, values: np.ndarray) -> float:
    """How closely two window series move together, from −1 to 1; 0 where either never varies."""
    both = np.isfinite(trace) & np.isfinite(values)
    if both.sum() < 3:
        return 0.0
    x = trace[both] - trace[both].mean()
    y = values[both] - values[both].mean()
    denominator = float(np.sqrt((x**2).sum() * (y**2).sum()))
    if denominator <= 0.0:
        return 0.0
    return float(np.clip((x * y).sum() / denominator, -1.0, 1.0))


def _explain(kind: str, trace: np.ndarray, values: np.ndarray, correlation: float) -> str:
    if not np.any(trace):
        return f"No {_LABELS[kind]} in this run."
    if correlation == 0.0 and np.ptp(trace) == 0.0:
        return f"{_LABELS[kind].capitalize()} stayed the same in every window."
    direction = "rises" if correlation > 0.0 else "falls"
    return (
        f"Where {direction} the metric, the {kind} count is "
        f"{'higher' if correlation > 0 else 'lower'} (correlation {correlation:+.2f})."
    )
