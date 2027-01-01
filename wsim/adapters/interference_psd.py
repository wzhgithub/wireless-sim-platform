"""``INTERFERENCE_PSD``: measured noise-plus-interference spectrograms.

Raw input (CSV, JSON, or Parquet) is in long form, one row per frequency bin:

- ``timestamp``         numeric seconds since the capture origin, or ISO-8601 timestamps,
- ``node_id``           raw id of the sensing receiver, translated through
  ``BindingMap.raw_to_node_id``,
- ``interface_id``      optional raw port id, translated through
  ``BindingMap.raw_to_interface_id``,
- ``freq_hz``           centre of the frequency bin (Hz), and
- ``psd_dbm_per_hz``    measured power spectral density in that bin (dBm/Hz).

A sensing node must report the same frequency bins in every one of its samples. The
canonical asset keeps the long form with the columns ``node_id``, ``interface_id``,
``sim_time_s``, ``freq_hz``, ``psd_dbm_per_hz``, and ``sample_source``, ordered by node,
time, and frequency. Gap policies act on whole samples: ``HOLD_LAST`` repeats every
bin of the previous sample and an absent sample keeps its bins with a null density.
"""

from __future__ import annotations

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from wsim.adapters.alignment import ABSENT_SAMPLE_SOURCES, resolve_sim_times
from wsim.adapters.canonical import (
    INTERFERENCE_PSD_SCHEMA,
    Sample,
    TimeSeriesAdapter,
    map_raw_id,
)
from wsim.adapters.raw import RawTable
from wsim.contracts import (
    BindingMap,
    DataAlignmentPolicy,
    DataAssetKind,
    SchemaValidationError,
)

_NODE_COLUMN = "node_id"
_INTERFACE_COLUMN = "interface_id"
_FREQ_COLUMN = "freq_hz"
_PSD_COLUMN = "psd_dbm_per_hz"


class InterferencePsdAdapter(TimeSeriesAdapter):
    """Turn a raw spectrogram export into a canonical ``INTERFERENCE_PSD`` asset."""

    kind = DataAssetKind.INTERFERENCE_PSD
    schema = INTERFERENCE_PSD_SCHEMA
    required_columns = ("timestamp", _NODE_COLUMN, _FREQ_COLUMN, _PSD_COLUMN)
    measurement_columns = (_PSD_COLUMN,)

    def series_id(self, series: tuple[str, ...]) -> str:
        node, interface = series
        return f"{node}:{interface}" if interface else node

    def flags(self, table: pa.Table) -> tuple[bool, bool, bool]:
        """Spectrogram assets supply full noise-plus-interference PSD when any sample is present."""
        available = table.filter(
            pc.invert(
                pc.is_in(
                    table.column("sample_source"), value_set=pa.array(sorted(ABSENT_SAMPLE_SOURCES))
                )
            )
        )
        has_psd = available.num_rows > 0 and available.column(_PSD_COLUMN).null_count == 0
        return (False, has_psd, has_psd)

    def extract_samples(
        self, raw: RawTable, binding: BindingMap, policy: DataAlignmentPolicy
    ) -> list[Sample]:
        sim_times = resolve_sim_times(raw, binding, policy)
        nodes = self._ids(raw, binding, _NODE_COLUMN, "raw_to_node_id")
        interfaces = (
            self._ids(raw, binding, _INTERFACE_COLUMN, "raw_to_interface_id")
            if raw.has(_INTERFACE_COLUMN)
            else [""] * raw.num_rows
        )
        frequencies = _physical(raw, _FREQ_COLUMN, positive=True)
        densities = _physical(raw, _PSD_COLUMN, positive=False)

        # One sample is the set of bins a node reports at one instant.
        grouped: dict[tuple[str, str, float], list[int]] = {}
        for row in range(raw.num_rows):
            key = (nodes[row], interfaces[row], float(sim_times[row]))
            grouped.setdefault(key, []).append(row)

        reference_bins: dict[tuple[str, str], tuple[float, ...]] = {}
        samples: list[Sample] = []
        for (node, interface, sim_time_s), rows in grouped.items():
            ordered = sorted(rows, key=lambda row: frequencies[row])
            bins = tuple(float(frequencies[row]) for row in ordered)
            reference = reference_bins.setdefault((node, interface), bins)
            if bins != reference:
                raise SchemaValidationError(
                    f"sensing node {node!r} does not report the same frequency bins in"
                    f" every sample: {len(bins)} bin(s) at t={sim_time_s:g}s but"
                    f" {len(reference)} in its first sample",
                    details={
                        "uri": raw.uri,
                        "node_id": node,
                        "sim_time_s": sim_time_s,
                        "column": _FREQ_COLUMN,
                    },
                )
            series = (node, interface)
            samples.append(
                Sample(
                    series,
                    sim_time_s,
                    [
                        {
                            _NODE_COLUMN: node,
                            _INTERFACE_COLUMN: interface,
                            _FREQ_COLUMN: bins[position],
                            _PSD_COLUMN: float(densities[row]),
                        }
                        for position, row in enumerate(ordered)
                    ],
                )
            )
        return samples

    @staticmethod
    def _ids(raw: RawTable, binding: BindingMap, column: str, binding_field: str) -> list[str]:
        return [
            map_raw_id(raw_id, binding, binding_field=binding_field, column=column, row=row)
            for row, raw_id in enumerate(raw.texts(column))
        ]


def _physical(raw: RawTable, column: str, *, positive: bool) -> list[float]:
    """A required numeric column that must be finite (and positive when asked to be)."""
    numbers = raw.floats(column)
    valid = np.isfinite(numbers)
    if positive:
        valid &= numbers > 0.0
    offending = np.flatnonzero(~valid)
    if offending.size:
        requirement = "must be finite and > 0" if positive else "must be finite"
        raise SchemaValidationError(
            f"raw column {column!r} {requirement}; found {numbers[offending[0]]!r} at row"
            f" {int(offending[0])}",
            details={"uri": raw.uri, "column": column, "row": int(offending[0])},
        )
    return [float(value) for value in numbers]
