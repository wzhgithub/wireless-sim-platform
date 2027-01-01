"""``LINK_LOSS_OR_SNR``: measured traces per directed link over time.

Raw input (CSV, JSON, or Parquet) holds one row per link sample with the columns

- ``timestamp``      numeric seconds since the capture origin, or ISO-8601 timestamps,
- ``src_node_id``, ``dst_node_id``   raw device ids, translated through
  ``BindingMap.raw_to_node_id``,
- ``src_interface_id``, ``dst_interface_id``   optional raw port ids, translated
  through ``BindingMap.raw_to_interface_id`` (an absent column leaves the canonical
  interface id empty),
- measurement columns, at least one of
  ``path_loss_db``, ``sinr_db``, ``ref_signal_power_dbm`` (S(t)),
  ``noise_plus_interference_dbm``, or the four full-PSD columns
  ``psd_freq_centers_hz``, ``psd_bin_bandwidth_hz``,
  ``ref_signal_psd_dbm_per_hz``, ``noise_plus_interference_psd_dbm_per_hz``
  (lists with one value per frequency bin; CSV cannot carry them).

The canonical asset uses the ``CHANNEL_TRACE_TENSOR`` layout, so the same reader
consumes measured link traces and materialized channel IRs.

Capability flags are read off the data, never off the column list alone. A flag is
set only when its column carries a value for every sample that has a measurement at
all, which is exactly the condition the compiler relies on before adding ``ΔPSD``
interference to a ``MEASURED_SINR_TRACE``: ``S(t)`` must be known throughout, and so
must ``N+I`` or the full PSD.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.compute as pc

from wsim.adapters.alignment import ABSENT_SAMPLE_SOURCES, resolve_sim_times
from wsim.adapters.canonical import Sample, TimeSeriesAdapter, map_raw_id
from wsim.adapters.raw import RawTable
from wsim.contracts import (
    BindingMap,
    DataAlignmentPolicy,
    DataAssetKind,
    MaterializedIrKind,
    SchemaValidationError,
)
from wsim.materializer.ir_formats import (
    CHANNEL_PSD_COLUMNS,
    CHANNEL_SCALAR_MEASUREMENTS,
    PSD_FREQUENCY_AXIS,
    ir_arrow_schema,
    validate_ir_table,
)

_MEASUREMENTS = (*CHANNEL_SCALAR_MEASUREMENTS, *CHANNEL_PSD_COLUMNS)
_ENDPOINT_COLUMNS = ("src_node_id", "src_interface_id", "dst_node_id", "dst_interface_id")


class LinkLossOrSnrAdapter(TimeSeriesAdapter):
    """Turn a raw link trace into a canonical ``LINK_LOSS_OR_SNR`` asset."""

    kind = DataAssetKind.LINK_LOSS_OR_SNR
    schema = ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    required_columns = ("timestamp", "src_node_id", "dst_node_id")
    measurement_columns = _MEASUREMENTS

    def series_id(self, series: tuple[str, ...]) -> str:
        src, src_iface, dst, dst_iface = series
        source = f"{src}:{src_iface}" if src_iface else src
        target = f"{dst}:{dst_iface}" if dst_iface else dst
        return f"{source}->{target}"

    def extract_samples(
        self, raw: RawTable, binding: BindingMap, policy: DataAlignmentPolicy
    ) -> list[Sample]:
        psd_columns = self._psd_columns(raw)
        scalar_columns = [name for name in CHANNEL_SCALAR_MEASUREMENTS if raw.has(name)]
        # Walk-test exports (e.g. csv_walk_mapper link_rows) often supply ``rsrp_dbm`` rather than
        # ``ref_signal_power_dbm``; accept it as the reference-signal power column when the
        # canonical column is absent.
        rsrp_alias = (not raw.has("ref_signal_power_dbm")) and raw.has("rsrp_dbm")
        if not psd_columns and not scalar_columns and not rsrp_alias:
            raise SchemaValidationError(
                "a link trace needs at least one measurement column: one of"
                f" {', '.join(CHANNEL_SCALAR_MEASUREMENTS)}, rsrp_dbm, or all four PSD columns"
                f" ({', '.join(CHANNEL_PSD_COLUMNS)})",
                details={
                    "uri": raw.uri,
                    "candidates": [*_MEASUREMENTS, "rsrp_dbm"],
                    "reason": "no_measurement_columns",
                },
            )

        sim_times = resolve_sim_times(raw, binding, policy)
        endpoints = {name: self._endpoints(raw, binding, name) for name in _ENDPOINT_COLUMNS}
        values: dict[str, list[Any]] = {
            name: self._scalar(raw, name) if name in scalar_columns else [None] * raw.num_rows
            for name in CHANNEL_SCALAR_MEASUREMENTS
        }
        if rsrp_alias:
            values["ref_signal_power_dbm"] = self._scalar(raw, "rsrp_dbm")
        values.update(
            _read_psd(raw)
            if psd_columns
            else {name: [None] * raw.num_rows for name in CHANNEL_PSD_COLUMNS}
        )
        samples: list[Sample] = []
        for row in range(raw.num_rows):
            record = {name: values[name][row] for name in _MEASUREMENTS}
            record.update({name: endpoints[name][row] for name in _ENDPOINT_COLUMNS})
            samples.append(
                Sample(
                    tuple(endpoints[name][row] for name in _ENDPOINT_COLUMNS),
                    float(sim_times[row]),
                    [record],
                )
            )
        return samples

    def flags(self, table: pa.Table) -> tuple[bool, bool, bool]:
        """S(t) / N+I / full-PSD capability of the trace, judged on samples that measure."""
        available = table.filter(
            pc.invert(
                pc.is_in(
                    table.column("sample_source"), value_set=pa.array(sorted(ABSENT_SAMPLE_SOURCES))
                )
            )
        )

        def complete(names: tuple[str, ...]) -> bool:
            return available.num_rows > 0 and all(
                available.column(name).null_count == 0 for name in names
            )

        return (
            complete(("ref_signal_power_dbm",)),
            complete(("noise_plus_interference_dbm",)),
            complete(CHANNEL_PSD_COLUMNS),
        )

    def validate_output(self, table: pa.Table) -> None:
        # The canonical link asset is a channel trace table, and must satisfy its rules.
        validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table)

    # -- raw columns --------------------------------------------------------

    @staticmethod
    def _psd_columns(raw: RawTable) -> list[str]:
        present = [name for name in CHANNEL_PSD_COLUMNS if raw.has(name)]
        missing = [name for name in CHANNEL_PSD_COLUMNS if name not in present]
        if present and missing:
            raise SchemaValidationError(
                "the PSD columns must be supplied together: missing"
                f" {', '.join(missing)} while {', '.join(present)} are present",
                details={"uri": raw.uri, "present": present, "missing": missing},
            )
        return present

    @staticmethod
    def _endpoints(raw: RawTable, binding: BindingMap, column: str) -> list[str]:
        binding_field = "raw_to_node_id" if column.endswith("node_id") else "raw_to_interface_id"
        if not raw.has(column):
            # An absent interface column leaves the interface unspecified, never guessed.
            return [""] * raw.num_rows
        mapping: dict[str, str] = getattr(binding, binding_field)
        canonical_targets = set(mapping.values())
        resolved: list[str] = []
        for row, raw_id in enumerate(raw.texts(column)):
            if raw_id not in mapping and raw_id and raw_id in canonical_targets:
                # Allow already-canonical IDs produced by walk mappers alongside the same
                # BindingMap without double-translation failure.
                resolved.append(raw_id)
                continue
            resolved.append(
                map_raw_id(raw_id, binding, binding_field=binding_field, column=column, row=row)
            )
        return resolved

    @staticmethod
    def _scalar(raw: RawTable, name: str) -> list[float | None]:
        numbers = raw.floats(name)
        infinite = np.flatnonzero(np.isinf(numbers))
        if infinite.size:
            raise SchemaValidationError(
                f"raw column {name!r} has a non-finite value at row {int(infinite[0])}",
                details={"uri": raw.uri, "column": name, "row": int(infinite[0])},
            )
        return [None if np.isnan(value) else float(value) for value in numbers]


def _read_psd(raw: RawTable) -> dict[str, list[list[float] | None]]:
    """Read and validate the four PSD columns, one raw row at a time."""
    raw_columns = {name: raw.float_lists(name) for name in CHANNEL_PSD_COLUMNS}
    output: dict[str, list[list[float] | None]] = {name: [] for name in CHANNEL_PSD_COLUMNS}
    for row in range(raw.num_rows):
        vectors = {name: raw_columns[name][row] for name in CHANNEL_PSD_COLUMNS}
        _validate_psd_row(vectors, raw.uri, row)
        for name in CHANNEL_PSD_COLUMNS:
            vector = vectors[name]
            output[name].append(None if vector is None else vector.tolist())
    return output


def _validate_psd_row(
    vectors: dict[str, npt.NDArray[np.float64] | None], uri: str, row: int
) -> None:
    """A sample carries either no PSD at all or a complete, consistent PSD."""
    if all(vector is None for vector in vectors.values()):
        return
    arrays: list[npt.NDArray[np.float64]] = []
    for name in CHANNEL_PSD_COLUMNS:
        vector = vectors[name]
        if vector is None:
            raise SchemaValidationError(
                f"PSD column {name} must hold one value per frequency bin like"
                f" {PSD_FREQUENCY_AXIS} (row {row}): it is missing where the other PSD"
                " columns have values",
                details={"uri": uri, "row": row, "column": name},
            )
        arrays.append(vector)

    centers = arrays[CHANNEL_PSD_COLUMNS.index(PSD_FREQUENCY_AXIS)]
    if centers.size == 0:
        raise SchemaValidationError(
            f"PSD column {PSD_FREQUENCY_AXIS} must hold at least one frequency bin (row {row})",
            details={"uri": uri, "row": row, "column": PSD_FREQUENCY_AXIS},
        )
    for name, array in zip(CHANNEL_PSD_COLUMNS, arrays, strict=True):
        if array.size != centers.size:
            raise SchemaValidationError(
                f"PSD column {name} must hold exactly one value per frequency bin, like"
                f" {PSD_FREQUENCY_AXIS} (row {row})",
                details={"uri": uri, "row": row, "column": name},
            )
    bandwidth = arrays[CHANNEL_PSD_COLUMNS.index("psd_bin_bandwidth_hz")]
    physical = (
        bool(np.isfinite(np.vstack(arrays)).all())
        and bool((centers > 0.0).all())
        and bool((np.diff(centers) > 0.0).all())
        and bool((bandwidth > 0.0).all())
    )
    if not physical:
        raise SchemaValidationError(
            f"raw PSD vectors at row {row} are not physical: frequency centers must be"
            " > 0 Hz and strictly increasing, bandwidths > 0 Hz, and every value finite",
            details={"uri": uri, "row": row, "column": PSD_FREQUENCY_AXIS},
        )
