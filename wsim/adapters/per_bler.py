"""``PER_BLER_TABLE``: packet (or block) error probability versus MCS and SNR.

Raw input (CSV, JSON, or Parquet) holds one row per calibration point with the columns

- ``mcs``     modulation-and-coding index (a non-negative integer),
- ``snr_db``  signal-to-noise ratio (dB), and
- ``per``     error probability in [0, 1]; a column named ``bler`` is accepted too.

A lookup table is only useful when every (MCS, SNR) point of its grid has a value, so
the adapter completes the raw points into a rectangular grid over all MCS indices and
all SNR points the raw data mentions. That completion is where ``OutOfRangePolicy``
applies, to two different situations:

- **an invalid probability** in the raw data (``per < 0`` or ``per > 1``);
- **a lookup beyond the measured range** of an MCS index, when another index extends
  the SNR grid past it.

``FAIL_FAST`` (the default) raises :class:`OutOfRangeError` for either. ``CLAMP_UNSCALED``
clamps the probability into [0, 1], or clamps the lookup to the nearest measured SNR and
reuses that value unscaled, and marks every such cell ``clamped`` in ``sample_source``.
Points of the grid that lie between measured points of the same MCS index are filled by
the ``resample`` rule and marked ``interpolated``.

The canonical asset has the columns ``mcs``, ``snr_db``, ``per``, and ``sample_source``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa

from wsim.adapters.canonical import (
    PER_TABLE_SCHEMA,
    validate_binding,
    write_asset,
)
from wsim.adapters.raw import RawTable, load_raw
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    OutOfRangeError,
    ResampleRule,
    SchemaValidationError,
)
from wsim.contracts.enums import OutOfRangePolicy as RangePolicy
from wsim.contracts.protocols import DataAdapterPlugin

PROBABILITY_COLUMNS = ("per", "bler")
_AXIS_COLUMNS = ("mcs", "snr_db")
MEASURED = "measured"
INTERPOLATED = "interpolated"
CLAMPED = "clamped"


class PerBlerTableAdapter(DataAdapterPlugin):
    """Turn a raw calibration table into a canonical ``PER_BLER_TABLE`` asset."""

    kind = DataAssetKind.PER_BLER_TABLE

    def convert(
        self,
        raw_uri: str,
        asset_id: str,
        version: str,
        binding: BindingMap,
        policy: DataAlignmentPolicy,
        out_dir: Path,
    ) -> CollectedDataAsset:
        """Ingest ``raw_uri`` into a complete canonical lookup table."""
        validate_binding(binding)
        raw = load_raw(raw_uri)
        raw.require(*_AXIS_COLUMNS)
        probability_column = next((name for name in PROBABILITY_COLUMNS if raw.has(name)), None)
        if probability_column is None:
            raise SchemaValidationError(
                "a PER/BLER table needs an error-probability column named"
                f" {PROBABILITY_COLUMNS[0]!r} (or {PROBABILITY_COLUMNS[1]!r})",
                details={
                    "uri": raw.uri,
                    "missing_columns": [PROBABILITY_COLUMNS[0]],
                    "candidates": list(PROBABILITY_COLUMNS),
                },
            )
        mcs = _mcs_indices(raw)
        snr = _finite(raw, "snr_db")
        probability = _finite(raw, probability_column)

        table, audit = _complete_grid(mcs, snr, probability, policy)
        audit["raw_probability_column"] = probability_column
        return write_asset(
            kind=self.kind,
            table=table,
            asset_id=asset_id,
            version=version,
            binding=binding,
            policy=policy,
            audit=audit,
            out_dir=out_dir,
            source_note=(
                f"{self.kind.value} asset schema 1.0;"
                f" out_of_range_policy={policy.out_of_range_policy.value};"
                f" resample={policy.resample.value}; cells={audit['cells']};"
                f" measured_cells={audit['measured_cells']};"
                f" interpolated_cells={audit['interpolated_cells']};"
                f" clamped_probability_cells={audit['clamped_probability_cells']};"
                f" clamped_lookup_cells={audit['clamped_lookup_cells']};"
                f" raw_probability_column={probability_column}"
            ),
        )


def _mcs_indices(raw: RawTable) -> npt.NDArray[np.int64]:
    numbers = raw.floats("mcs")
    valid = np.isfinite(numbers) & (numbers >= 0) & (numbers == np.floor(numbers))
    offending = np.flatnonzero(~valid)
    if offending.size:
        raise SchemaValidationError(
            f"raw column 'mcs' must hold non-negative integers; found"
            f" {numbers[offending[0]]!r} at row {int(offending[0])}",
            details={"uri": raw.uri, "column": "mcs", "row": int(offending[0])},
        )
    return numbers.astype(np.int64)


def _finite(raw: RawTable, column: str) -> npt.NDArray[np.float64]:
    numbers = raw.floats(column)
    offending = np.flatnonzero(~np.isfinite(numbers))
    if offending.size:
        raise SchemaValidationError(
            f"raw column {column!r} must hold a finite number in every row; row"
            f" {int(offending[0])} is missing or not finite",
            details={"uri": raw.uri, "column": column, "row": int(offending[0])},
        )
    return numbers


def _complete_grid(
    mcs: npt.NDArray[np.int64],
    snr: npt.NDArray[np.float64],
    probability: npt.NDArray[np.float64],
    policy: DataAlignmentPolicy,
) -> tuple[pa.Table, dict[str, Any]]:
    """Validate the probabilities and complete the raw points into a rectangular grid."""
    fail_fast = policy.out_of_range_policy is RangePolicy.FAIL_FAST
    invalid = np.flatnonzero((probability < 0.0) | (probability > 1.0))
    if invalid.size and fail_fast:
        row = int(invalid[0])
        raise OutOfRangeError(
            f"per table cell (mcs={mcs[row]}, snr_db={snr[row]:g}) has per="
            f"{probability[row]!r}, outside [0, 1] (out_of_range_policy=fail_fast)",
            details={
                "mcs": int(mcs[row]),
                "snr_db": float(snr[row]),
                "per": float(probability[row]),
                "reason": "probability_out_of_range",
            },
        )
    was_clamped = np.zeros(probability.size, dtype=bool)
    was_clamped[invalid] = True
    probability = np.clip(probability, 0.0, 1.0)

    # One measured sub-table per MCS index, with identical points collapsed.
    order = np.lexsort((snr, mcs))
    measured: dict[int, tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]]] = {}
    measured_clamped: dict[int, npt.NDArray[np.bool_]] = {}
    index_points: dict[int, list[float]] = {}
    index_values: dict[int, list[float]] = {}
    index_clamped: dict[int, list[bool]] = {}
    for position, row in enumerate(order):
        index = int(mcs[row])
        previous = order[position - 1] if position else None
        repeats_previous = (
            previous is not None and mcs[previous] == index and snr[previous] == snr[row]
        )
        if repeats_previous:
            if probability[previous] != probability[row]:
                raise SchemaValidationError(
                    f"duplicate per table cells for (mcs={index}, snr_db={snr[row]:g}) carry"
                    " different probabilities",
                    details={"mcs": index, "snr_db": float(snr[row])},
                )
            continue
        index_points.setdefault(index, []).append(float(snr[row]))
        index_values.setdefault(index, []).append(float(probability[row]))
        index_clamped.setdefault(index, []).append(bool(was_clamped[row]))
    for index in index_points:
        measured[index] = (
            np.asarray(index_points[index], dtype=np.float64),
            np.asarray(index_values[index], dtype=np.float64),
        )
        measured_clamped[index] = np.asarray(index_clamped[index], dtype=np.bool_)
    if not measured:
        raise SchemaValidationError("a per table needs at least one calibration point")

    snr_grid = np.unique(snr)
    grid_mcs: list[int] = []
    grid_snr: list[float] = []
    grid_per: list[float] = []
    grid_source: list[str] = []
    clamped_lookups = 0
    for index in sorted(measured):
        points, values = measured[index]
        for query in snr_grid:
            exact = int(np.searchsorted(points, query))
            if exact < points.size and points[exact] == query:
                source = CLAMPED if measured_clamped[index][exact] else MEASURED
                value = float(values[exact])
            elif points[0] <= query <= points[-1]:
                source = INTERPOLATED
                value = _interpolate(points, values, float(query), policy.resample)
            elif fail_fast:
                raise OutOfRangeError(
                    f"per lookup out of range: mcs={index} has no measurement at"
                    f" snr_db={query:g}; its measured range is [{points[0]:g},"
                    f" {points[-1]:g}] (out_of_range_policy=fail_fast)",
                    details={
                        "mcs": index,
                        "snr_db": float(query),
                        "measured_snr_range_db": [float(points[0]), float(points[-1])],
                        "reason": "lookup_out_of_range",
                    },
                )
            else:
                # CLAMP_UNSCALED: clamp the lookup to the measured range; keep the value as is.
                source = CLAMPED
                clamped_lookups += 1
                edge = 0 if query < points[0] else -1
                value = float(values[edge])
            grid_mcs.append(index)
            grid_snr.append(float(query))
            grid_per.append(value)
            grid_source.append(source)

    audit = {
        "resample": policy.resample.value,
        "out_of_range_policy": policy.out_of_range_policy.value,
        "mcs_values": sorted(measured),
        "snr_grid_db": [float(value) for value in snr_grid],
        "cells": len(grid_mcs),
        "measured_cells": grid_source.count(MEASURED),
        "interpolated_cells": grid_source.count(INTERPOLATED),
        "clamped_probability_cells": int(was_clamped.sum()),
        "clamped_lookup_cells": clamped_lookups,
    }
    table = pa.table(
        {"mcs": grid_mcs, "snr_db": grid_snr, "per": grid_per, "sample_source": grid_source},
        schema=PER_TABLE_SCHEMA,
    )
    return table, audit


def _interpolate(
    points: npt.NDArray[np.float64],
    values: npt.NDArray[np.float64],
    query: float,
    rule: ResampleRule,
) -> float:
    """Value of one measured sub-table at a query point inside its measured range."""
    left = int(np.searchsorted(points, query, side="right") - 1)
    if rule is ResampleRule.STEP_HOLD:
        return float(values[left])
    right = left + 1
    lower, upper = float(points[left]), float(points[right])
    if rule is ResampleRule.NEAREST:
        nearest = left if (query - lower) <= (upper - query) else right
        return float(values[nearest])
    weight = (query - lower) / (upper - lower)
    return float(values[left] + weight * (values[right] - values[left]))
