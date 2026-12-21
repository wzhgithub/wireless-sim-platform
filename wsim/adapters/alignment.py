"""Placing raw samples on the simulation clock and handling the gaps between them.

Two steps turn raw timestamps into an aligned, gap-free timeline:

**Epoch alignment.**  Numeric timestamps are seconds relative to the capture origin;
ISO-8601 timestamps are absolute instants that need ``BindingMap.raw_time_origin_iso``.
Either way ``sim_time_s = raw_time + DataAlignmentPolicy.epoch_offset_s`` and samples
that fall before the simulation epoch (``sim_time_s < 0``) are dropped.

**Gap handling.**  The expected cadence of each series is estimated from that series
alone, as the modal cluster of its sampling intervals, which neither jitter nor a
minority of gaps nor a stray near-duplicate disturbs. Devices may therefore sample at
different rates without reading each other as gaps; the flip side is that a series
needs at least two intervals before a gap can show. An interval longer than 1.5
cadences is a gap whose missing-sample count is read off the cadence. What happens
next is the explicit ``GapPolicy``:

- ``FAIL_FAST`` (default) raises :class:`DataGapError` and nothing is written;
- ``HOLD_LAST`` repeats the last measured sample at the missing times;
- ``MARK_UNAVAILABLE`` inserts samples with no measurement, marked ``unavailable``;
- ``FALLBACK_MODEL`` inserts samples with no measurement, marked ``fallback_model``,
  telling consumers that a model may stand in for them.

Every inserted sample records which policy produced it in ``sample_source``, so a
fallback is always visible in the data itself and never has to be inferred.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa

from wsim.adapters.raw import RawTable
from wsim.contracts import (
    BindingMap,
    DataAlignmentPolicy,
    DataGapError,
    GapPolicy,
    SchemaValidationError,
    SemanticValidationError,
)

MEASURED = "measured"
HOLD_LAST = "hold_last"
UNAVAILABLE = "unavailable"
FALLBACK_MODEL = "fallback_model"

#: ``sample_source`` values that mean "this sample carries no measurement".
ABSENT_SAMPLE_SOURCES = (UNAVAILABLE, FALLBACK_MODEL)
#: ``sample_source`` values that stand in for a missing measured sample.
FALLBACK_SAMPLE_SOURCES = (HOLD_LAST, UNAVAILABLE, FALLBACK_MODEL)

#: Intervals within this factor of each other belong to the same cadence cluster, and an
#: interval longer than this many cadences contains missing samples.
GAP_TOLERANCE = 1.5
#: Guard against a mis-estimated cadence exploding into an unbounded number of samples.
MAX_INSERTED_SAMPLES = 1_000_000
_TIME_COLUMN = "timestamp"


@dataclass(frozen=True)
class Gap:
    """One run of missing samples inside a series."""

    series_id: str
    gap_start_s: float
    gap_end_s: float
    missing_samples: int
    cadence_s: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "series_id": self.series_id,
            "gap_start_s": self.gap_start_s,
            "gap_end_s": self.gap_end_s,
            "missing_samples": self.missing_samples,
            "cadence_s": self.cadence_s,
        }


@dataclass(frozen=True)
class AlignedSeries:
    """One series spread over a gap-free timeline.

    ``sources[i]`` is the ``sample_source`` of output sample ``i`` and ``source_rows[i]``
    names the measured sample it draws on: the sample itself for ``measured``, the
    preceding sample for ``hold_last`` (whose values are repeated) and likewise for an
    absent sample (whose shape is kept while its measurements are blanked).
    """

    sim_time_s: npt.NDArray[np.float64]
    source_rows: npt.NDArray[np.int64]
    sources: list[str]
    gaps: list[Gap]


def parse_instant(text: str, *, what: str) -> datetime:
    """Parse an ISO-8601 instant; a timestamp without a timezone is read as UTC."""
    try:
        instant = datetime.fromisoformat(text)
    except ValueError as exc:
        raise SchemaValidationError(
            f"{what} {text!r} is not an ISO-8601 timestamp", details={"value": text}
        ) from exc
    return instant if instant.tzinfo is not None else instant.replace(tzinfo=UTC)


def time_origin(binding: BindingMap) -> datetime | None:
    """The capture origin of a ``BindingMap`` as an instant (``None`` when it has none)."""
    if not binding.raw_time_origin_iso:
        return None
    return parse_instant(binding.raw_time_origin_iso, what="BindingMap.raw_time_origin_iso")


def require_time_origin(binding: BindingMap) -> datetime:
    """Return the capture origin that absolute timestamps need to be placed in time."""
    origin = time_origin(binding)
    if origin is None:
        raise SemanticValidationError(
            f"raw column {_TIME_COLUMN!r} holds absolute (ISO-8601) timestamps, which need"
            " BindingMap.raw_time_origin_iso: the capture instant that marks simulation"
            " time zero before epoch_offset_s is applied",
            details={"column": _TIME_COLUMN, "binding_field": "raw_time_origin_iso"},
        )
    return origin


def resolve_sim_times(
    raw: RawTable, binding: BindingMap, policy: DataAlignmentPolicy
) -> npt.NDArray[np.float64]:
    """Map the raw ``timestamp`` column of ``raw`` onto the simulation clock."""
    column = raw.column(_TIME_COLUMN)
    if raw.is_text(_TIME_COLUMN):
        elapsed = _elapsed_from_iso_text(raw, binding)
    elif pa.types.is_timestamp(column.type):
        elapsed = _elapsed_from_arrow_timestamps(raw, binding, column)
    elif pa.types.is_integer(column.type) or pa.types.is_floating(column.type):
        elapsed = raw.floats(_TIME_COLUMN)
    else:
        raise SchemaValidationError(
            f"raw column {_TIME_COLUMN!r} must hold numbers or ISO-8601 timestamps, found"
            f" Arrow type {column.type}",
            details={"column": _TIME_COLUMN, "found_type": str(column.type)},
        )
    if not np.isfinite(elapsed).all():
        raise SchemaValidationError(
            f"raw column {_TIME_COLUMN!r} must not contain missing timestamps",
            details={"column": _TIME_COLUMN},
        )
    return elapsed + policy.epoch_offset_s


def _elapsed_from_iso_text(raw: RawTable, binding: BindingMap) -> npt.NDArray[np.float64]:
    origin = require_time_origin(binding)
    instants: list[float] = []
    for index, text in enumerate(raw.texts(_TIME_COLUMN)):
        if text is None:
            raise SchemaValidationError(
                f"raw column {_TIME_COLUMN!r} has no timestamp at row {index}",
                details={"column": _TIME_COLUMN, "row": index},
            )
        instants.append((parse_instant(text, what="timestamp") - origin).total_seconds())
    return np.asarray(instants, dtype=np.float64)


def _elapsed_from_arrow_timestamps(
    raw: RawTable, binding: BindingMap, column: pa.Array
) -> npt.NDArray[np.float64]:
    """Absolute timestamps that pyarrow already parsed into an Arrow timestamp column."""
    origin = require_time_origin(binding)
    if column.null_count:
        raise SchemaValidationError(
            f"raw column {_TIME_COLUMN!r} must not contain missing timestamps",
            details={"column": _TIME_COLUMN},
        )
    micros = column.cast(pa.timestamp("us", tz="UTC")).cast(pa.int64())
    since_epoch = np.asarray(micros.to_numpy(zero_copy_only=False), dtype=np.float64) / 1e6
    return since_epoch - origin.timestamp()


def estimate_cadence(sim_time_s: npt.NDArray[np.float64]) -> float | None:
    """Expected sampling interval of a series, or ``None`` when it has fewer than 2 samples.

    The cadence is the mean of the *modal* cluster of sampling intervals: the group of
    intervals that lie within the gap tolerance of each other and has the most members.
    Gaps (a minority of long intervals) and the odd near-duplicate (a lone short
    interval) are both left out, so neither drags the estimate away from the rate at
    which the series was actually sampled.
    """
    if sim_time_s.size < 2:
        return None
    ordered = np.sort(np.diff(sim_time_s))
    lower = np.searchsorted(ordered, ordered / GAP_TOLERANCE, side="left")
    upper = np.searchsorted(ordered, ordered * GAP_TOLERANCE, side="right")
    # argmax returns the first maximum, so ties favour the smallest anchor interval.
    densest = int(np.argmax(upper - lower))
    return float(ordered[lower[densest] : upper[densest]].mean())


def align_series(
    sim_time_s: npt.NDArray[np.float64], policy: DataAlignmentPolicy, *, series_id: str
) -> AlignedSeries:
    """Spread one series (strictly increasing, unique sample times) over its timeline.

    Every gap between consecutive samples is resolved through ``policy.gap_policy``.
    """
    times: list[float] = []
    source_rows: list[int] = []
    sources: list[str] = []
    gaps: list[Gap] = []
    inserted = 0
    cadence = estimate_cadence(sim_time_s)
    for index, sample_time_value in enumerate(sim_time_s):
        sample_time = float(sample_time_value)
        if index > 0 and cadence is not None:
            previous = float(sim_time_s[index - 1])
            ratio = (sample_time - previous) / cadence
            if ratio > GAP_TOLERANCE * (1.0 + 1e-9):
                missing = int(np.floor(ratio + 0.5)) - 1
                gaps.append(Gap(series_id, previous, sample_time, missing, cadence))
                if policy.gap_policy is GapPolicy.FAIL_FAST:
                    raise DataGapError(
                        f"data gap in series {series_id!r}: {missing} sample(s) missing between"
                        f" t={previous:g}s and t={sample_time:g}s at a cadence of {cadence:g}s"
                        " (gap_policy=fail_fast)",
                        details={**gaps[-1].to_dict(), "gap_policy": policy.gap_policy.value},
                    )
                if inserted + missing > MAX_INSERTED_SAMPLES:
                    raise DataGapError(
                        f"filling the gaps of series {series_id!r} needs more than"
                        f" {MAX_INSERTED_SAMPLES} inserted samples; resample the raw data or"
                        " provide a denser trace",
                        details={
                            "series_id": series_id,
                            "inserted_samples": inserted + missing,
                            "limit": MAX_INSERTED_SAMPLES,
                        },
                    )
                inserted += missing
                for step in range(1, missing + 1):
                    times.append(previous + step * cadence)
                    if policy.gap_policy is GapPolicy.HOLD_LAST:
                        source_rows.append(index - 1)
                        sources.append(HOLD_LAST)
                    else:
                        source_rows.append(index - 1)
                        sources.append(
                            UNAVAILABLE
                            if policy.gap_policy is GapPolicy.MARK_UNAVAILABLE
                            else FALLBACK_MODEL
                        )
        times.append(sample_time)
        source_rows.append(index)
        sources.append(MEASURED)

    return AlignedSeries(
        np.asarray(times, dtype=np.float64),
        np.asarray(source_rows, dtype=np.int64),
        sources,
        gaps,
    )
