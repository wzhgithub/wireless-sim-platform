"""``DataAdapterPlugin`` example: a vendor radio-telemetry log as a ``LINK_LOSS_OR_SNR`` asset.

A field tool from a different vendor than the four adapters shipped with the platform exports one
CSV row per link sample::

    time_ms,radio_a,radio_b,port_a,port_b,rssi_dbm,noise_dbm,snr_db
    0,BS-1,MS-7,0,2,-71.3,-101.2,29.9
    250,BS-1,MS-7,0,2,-72.0,-101.1,29.1

``VendorTelemetryAdapter`` turns that into the canonical ``LINK_LOSS_OR_SNR`` table (the
``CHANNEL_TRACE_TENSOR`` layout) without any change to the C++ engine or to the four built-in
adapters:

* ``time_ms`` is converted to seconds on the simulation clock (``epoch_offset_s`` still applies);
* ``radio_a`` / ``radio_b`` and ``port_a`` / ``port_b`` go through the ``Binding Map`` — a raw id
  is never passed through implicitly;
* ``rssi_dbm`` is the reference signal power ``S(t)``, ``noise_dbm`` the noise-plus-interference
  floor, and the SINR is *derived* as ``rssi − noise``. A vendor ``snr_db`` column, when present,
  is cross-checked against that derivation: the two disagreeing by more than ``snr_tolerance_db``
  means the log cannot be trusted and is rejected.

Because the asset carries ``S(t)`` and ``N+I`` throughout, the compiler accepts it as the backing
of a ``MEASURED_SINR_TRACE`` Radio Interface under co-channel interference: ``ΔPSD`` can be
superposed on it (ADR-0006).
"""

from __future__ import annotations

from typing import Any, ClassVar

import numpy as np
import pyarrow as pa

from wsim.adapters.canonical import Sample, TimeSeriesAdapter, map_raw_id
from wsim.adapters.raw import RawTable
from wsim.contracts import (
    BindingMap,
    DataAlignmentPolicy,
    DataAssetKind,
    MaterializedIrKind,
    PluginKind,
    PluginManifest,
    SchemaValidationError,
    sha256_canonical,
)
from wsim.materializer.ir_formats import (
    CHANNEL_PSD_COLUMNS,
    CHANNEL_SCALAR_MEASUREMENTS,
    validate_ir_table,
)
from wsim.materializer.ir_formats import ir_arrow_schema as channel_schema

#: ``plugin_id`` of the example, for the manifest and the plugin registry.
VENDOR_TELEMETRY = "plugins_examples.vendor_telemetry"
#: Digest of the dependency specification this adapter was written against.
DEPENDENCIES = ("numpy>=2.0", "pyarrow>=18.0")
#: How far the vendor's own SNR column may differ from ``rssi_dbm − noise_dbm`` (dB).
SNR_TOLERANCE_DB = 0.5

_TIME_COLUMN = "time_ms"
_ENDPOINT_COLUMNS = ("radio_a", "radio_b")
_PORT_COLUMNS = ("port_a", "port_b")


class VendorTelemetryAdapter(TimeSeriesAdapter):
    """Turn a vendor telemetry CSV into a canonical ``LINK_LOSS_OR_SNR`` asset."""

    kind: ClassVar[DataAssetKind] = DataAssetKind.LINK_LOSS_OR_SNR
    schema: ClassVar[pa.Schema] = channel_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    required_columns: ClassVar[tuple[str, ...]] = (_TIME_COLUMN, *_ENDPOINT_COLUMNS, "rssi_dbm")
    measurement_columns: ClassVar[tuple[str, ...]] = (
        *CHANNEL_SCALAR_MEASUREMENTS,
        *CHANNEL_PSD_COLUMNS,
    )

    def series_id(self, series: tuple[str, ...]) -> str:
        source, src_iface, target, dst_iface = series
        return f"{source}:{src_iface}->{target}:{dst_iface}"

    def extract_samples(
        self, raw: RawTable, binding: BindingMap, policy: DataAlignmentPolicy
    ) -> list[Sample]:
        """One canonical sample per telemetry row, in the vendor's own row order."""
        sim_times = raw.floats(_TIME_COLUMN) / 1000.0 + policy.epoch_offset_s
        rssi = _finite(raw, "rssi_dbm")
        noise = _optional_finite(raw, "noise_dbm")
        vendor_snr = _optional_finite(raw, "snr_db")
        endpoints = {
            column: self._ids(raw, binding, column, "raw_to_node_id")
            for column in _ENDPOINT_COLUMNS
        }
        ports = {column: self._ports(raw, binding, column) for column in _PORT_COLUMNS}
        samples: list[Sample] = []
        for row in range(raw.num_rows):
            noise_dbm = None if noise is None else noise[row]
            sinr_db = None if noise_dbm is None else rssi[row] - noise_dbm
            reported_snr = None if vendor_snr is None else vendor_snr[row]
            if sinr_db is not None and reported_snr is not None:
                _require_consistent(raw.uri, row, reported_snr, sinr_db)
            record: dict[str, Any] = {
                "src_node_id": endpoints["radio_a"][row],
                "src_interface_id": ports["port_a"][row],
                "dst_node_id": endpoints["radio_b"][row],
                "dst_interface_id": ports["port_b"][row],
                "path_loss_db": None,
                "sinr_db": sinr_db,
                "ref_signal_power_dbm": rssi[row],
                "noise_plus_interference_dbm": noise_dbm,
                **{name: None for name in CHANNEL_PSD_COLUMNS},
            }
            series = (
                endpoints["radio_a"][row],
                ports["port_a"][row],
                endpoints["radio_b"][row],
                ports["port_b"][row],
            )
            samples.append(Sample(series, float(sim_times[row]), [record]))
        return samples

    def flags(self, table: pa.Table) -> tuple[bool, bool, bool]:
        """``S(t)`` / ``N+I`` / full-PSD capability, judged on the samples that measure."""
        from wsim.adapters.link_trace import LinkLossOrSnrAdapter

        return LinkLossOrSnrAdapter().flags(table)

    def validate_output(self, table: pa.Table) -> None:
        validate_ir_table(MaterializedIrKind.CHANNEL_TRACE_TENSOR, table)

    # -- raw columns -------------------------------------------------------------

    @staticmethod
    def _ids(raw: RawTable, binding: BindingMap, column: str, field: str) -> list[str]:
        return [
            map_raw_id(raw_id, binding, binding_field=field, column=column, row=row)
            for row, raw_id in enumerate(raw.texts(column))
        ]

    @staticmethod
    def _ports(raw: RawTable, binding: BindingMap, column: str) -> list[str]:
        """The interface of one end; absent from the export leaves it unspecified.

        Ports are exported as text by some tools and as numbers by others; both name the same
        raw id, so a numeric port is read as its digits.
        """
        if not raw.has(column):
            return [""] * raw.num_rows
        if not raw.is_text(column):
            return [
                map_raw_id(
                    str(int(value)),
                    binding,
                    binding_field="raw_to_interface_id",
                    column=column,
                    row=row,
                )
                for row, value in enumerate(raw.floats(column))
            ]
        return [
            map_raw_id(raw_id, binding, binding_field="raw_to_interface_id", column=column, row=row)
            for row, raw_id in enumerate(raw.texts(column))
        ]


def _require_consistent(uri: str, row: int, vendor_snr_db: float, derived_snr_db: float) -> None:
    """The vendor's SNR column must agree with ``rssi_dbm − noise_dbm`` within tolerance."""
    if abs(vendor_snr_db - derived_snr_db) <= SNR_TOLERANCE_DB:
        return
    raise SchemaValidationError(
        f"raw row {row} of {uri!r}: vendor snr_db is {vendor_snr_db:.2f} but rssi_dbm −"
        f" noise_dbm is {derived_snr_db:.2f}; the two disagree by more than {SNR_TOLERANCE_DB} dB",
        details={
            "uri": uri,
            "row": row,
            "vendor_snr_db": vendor_snr_db,
            "derived_snr_db": derived_snr_db,
        },
    )


def _finite(raw: RawTable, name: str) -> np.ndarray:
    numbers = raw.floats(name)
    missing = np.flatnonzero(~np.isfinite(numbers))
    if missing.size:
        raise SchemaValidationError(
            f"raw column {name!r} has a missing or non-finite value at row {int(missing[0])}; a"
            " telemetry sample needs it",
            details={"uri": raw.uri, "column": name, "row": int(missing[0])},
        )
    return numbers


def _optional_finite(raw: RawTable, name: str) -> list[float | None] | None:
    if not raw.has(name):
        return None
    return [float(value) if np.isfinite(value) else None for value in raw.floats(name)]


def vendor_telemetry_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the adapter is registered."""
    return PluginManifest(
        plugin_id=VENDOR_TELEMETRY,
        version="1.0.0",
        kind=PluginKind.DATA_ADAPTER,
        entrypoint="plugins_examples.data_adapters:VendorTelemetryAdapter",
        dependencies_lock_hash=sha256_canonical({"requirements": DEPENDENCIES}),
    )


__all__ = [
    "DEPENDENCIES",
    "SNR_TOLERANCE_DB",
    "VENDOR_TELEMETRY",
    "VendorTelemetryAdapter",
    "vendor_telemetry_manifest",
]
