"""Canonical asset tables and the shared pipeline of the time-series data adapters.

A canonical ``Collected Data Asset`` is a Parquet file whose table follows the fixed
Arrow schema of its ``DataAssetKind`` and whose file-level metadata carries the
``BindingMap``, the ``DataAlignmentPolicy``, and an audit record of what the adapter
did. The three time-series kinds (trajectories, link traces, interference PSD) share
one pipeline:

1. load the raw export (:mod:`wsim.adapters.raw`),
2. translate raw ids through the ``BindingMap`` and place timestamps on the simulation
   clock (:mod:`wsim.adapters.alignment`),
3. drop samples before the simulation epoch, order samples by series and time, and
   collapse identical duplicates while rejecting conflicting ones,
4. resolve every gap through the ``GapPolicy``, and
5. write the table deterministically, so equal content gives one ``sha256``.

Raw ids are never passed through: an id missing from the ``BindingMap`` is an error,
because an implicit join between field data and scenario entities is exactly what the
``Binding Map`` exists to prevent.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import numpy as np
import pyarrow as pa

from wsim.adapters.alignment import (
    ABSENT_SAMPLE_SOURCES,
    FALLBACK_SAMPLE_SOURCES,
    MEASURED,
    align_series,
    time_origin,
)
from wsim.adapters.raw import RawTable, load_raw
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    SchemaValidationError,
    SemanticValidationError,
    canonical_json_bytes,
    sha256_canonical,
)
from wsim.contracts.protocols import DataAdapterPlugin
from wsim.materializer.ir_formats import IrColumn
from wsim.store.artifacts import sha256_of_file
from wsim.store.parquet import write_canonical_parquet

ASSET_SCHEMA_VERSION = "1.0"
ASSET_KIND_KEY = "wsim.asset_kind"
ASSET_SCHEMA_VERSION_KEY = "wsim.asset_schema_version"
BINDING_MAP_KEY = "wsim.binding_map_json"
ALIGNMENT_POLICY_KEY = "wsim.alignment_policy_json"
AUDIT_KEY = "wsim.audit_json"

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _field(
    name: str, arrow_type: pa.DataType, *, nullable: bool = False, unit: str | None = None
) -> pa.Field:
    return IrColumn(name, arrow_type, nullable=nullable, unit=unit).to_field()


TRAJECTORY_SCHEMA = pa.schema(
    [
        _field("node_id", pa.string()),
        _field("sim_time_s", pa.float64(), unit="s"),
        _field("x_m", pa.float64(), nullable=True, unit="m"),
        _field("y_m", pa.float64(), nullable=True, unit="m"),
        _field("z_m", pa.float64(), nullable=True, unit="m"),
        _field("yaw_deg", pa.float64(), nullable=True, unit="deg"),
        _field("pitch_deg", pa.float64(), nullable=True, unit="deg"),
        _field("roll_deg", pa.float64(), nullable=True, unit="deg"),
        _field("sample_source", pa.string()),
    ]
)

INTERFERENCE_PSD_SCHEMA = pa.schema(
    [
        _field("node_id", pa.string()),
        _field("interface_id", pa.string()),
        _field("sim_time_s", pa.float64(), unit="s"),
        _field("freq_hz", pa.float64(), unit="Hz"),
        _field("psd_dbm_per_hz", pa.float64(), nullable=True, unit="dBm/Hz"),
        _field("sample_source", pa.string()),
    ]
)

PER_TABLE_SCHEMA = pa.schema(
    [
        _field("mcs", pa.int32()),
        _field("snr_db", pa.float64(), unit="dB"),
        _field("per", pa.float64(), unit="dimensionless"),
        _field("sample_source", pa.string()),
    ]
)


def unit_map(schema: pa.Schema) -> dict[str, str]:
    """Map every unit-bearing column of a canonical schema to its unit."""
    return {
        field.name: field.metadata[b"unit"].decode("utf-8")
        for field in schema
        if field.metadata and b"unit" in field.metadata
    }


# ---------------------------------------------------------------------------
# Binding Map
# ---------------------------------------------------------------------------


def validate_binding(binding: BindingMap) -> None:
    """Refuse a ``BindingMap`` that cannot translate ids or that names a malformed origin."""
    if binding.raw_time_origin_iso:
        time_origin(binding)
    for binding_field in ("raw_to_node_id", "raw_to_interface_id"):
        mapping: dict[str, str] = getattr(binding, binding_field)
        empty = sorted(raw_id for raw_id, target in mapping.items() if not target.strip())
        if empty:
            raise SchemaValidationError(
                f"BindingMap.{binding_field} maps {empty[0]!r} to an empty id; every raw id"
                " needs a non-empty canonical target",
                details={"binding_field": binding_field, "raw_ids": empty},
            )


def map_raw_id(
    raw_id: str | None, binding: BindingMap, *, binding_field: str, column: str, row: int
) -> str:
    """Translate one raw id into its canonical id; nothing is ever passed through."""
    if raw_id is None or not raw_id.strip():
        raise SchemaValidationError(
            f"raw column {column!r} has no id at row {row}",
            details={"column": column, "row": row},
        )
    mapping: dict[str, str] = getattr(binding, binding_field)
    try:
        return mapping[raw_id]
    except KeyError:
        raise SemanticValidationError(
            f"BindingMap.{binding_field} has no entry for raw id {raw_id!r} (column"
            f" {column!r}, row {row}); raw ids are never passed through implicitly",
            details={
                "raw_id": raw_id,
                "binding_field": binding_field,
                "column": column,
                "row": row,
            },
        ) from None


# ---------------------------------------------------------------------------
# the time-series pipeline
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Sample:
    """One sample of one series: a timestamp with one or more canonical rows."""

    series: tuple[str, ...]
    sim_time_s: float
    rows: list[dict[str, Any]]


class TimeSeriesAdapter(DataAdapterPlugin):
    """Shared ingestion pipeline; subclasses say which columns make a sample."""

    kind: ClassVar[DataAssetKind]
    schema: ClassVar[pa.Schema]
    required_columns: ClassVar[tuple[str, ...]]
    #: Columns that are blanked on samples inserted by MARK_UNAVAILABLE / FALLBACK_MODEL.
    measurement_columns: ClassVar[tuple[str, ...]]

    def convert(
        self,
        raw_uri: str,
        asset_id: str,
        version: str,
        binding: BindingMap,
        policy: DataAlignmentPolicy,
        out_dir: Path,
    ) -> CollectedDataAsset:
        """Ingest ``raw_uri`` into a canonical Parquet asset staged under ``out_dir``."""
        validate_binding(binding)
        raw = load_raw(raw_uri)
        raw.require(*self.required_columns)
        samples = self.extract_samples(raw, binding, policy)
        table, audit = self._assemble(samples, policy)
        self.validate_output(table)
        return write_asset(
            kind=self.kind,
            table=table,
            asset_id=asset_id,
            version=version,
            binding=binding,
            policy=policy,
            audit=audit,
            out_dir=out_dir,
            flags=self.flags(table),
            source_note=(
                f"{self.kind.value} asset schema {ASSET_SCHEMA_VERSION};"
                f" gap_policy={policy.gap_policy.value}; resample={policy.resample.value};"
                f" out_of_range_policy={policy.out_of_range_policy.value};"
                f" epoch_offset_s={policy.epoch_offset_s:g}; series={audit['series_count']};"
                f" measured_samples={audit['measured_samples']};"
                f" gaps={audit['gap_count']};"
                f" inserted_samples={sum(audit['inserted_samples'].values())}"
            ),
        )

    def extract_samples(
        self, raw: RawTable, binding: BindingMap, policy: DataAlignmentPolicy
    ) -> list[Sample]:
        """Turn raw rows into canonical samples (validated, not yet ordered or aligned)."""
        raise NotImplementedError

    def series_id(self, series: tuple[str, ...]) -> str:
        """Human-readable name of a series, used in audit records and errors."""
        return "/".join(series)

    def flags(self, table: pa.Table) -> tuple[bool, bool, bool]:
        """The S(t) / N+I / PSD capability flags of the assembled table."""
        return (False, False, False)

    def validate_output(self, table: pa.Table) -> None:
        """Check the assembled table against invariants of the asset kind."""

    def _assemble(
        self, samples: list[Sample], policy: DataAlignmentPolicy
    ) -> tuple[pa.Table, dict[str, Any]]:
        kept = [sample for sample in samples if sample.sim_time_s >= 0.0]
        if not kept:
            raise SemanticValidationError(
                "every sample lies before the simulation epoch (sim_time_s < 0) after applying"
                f" epoch_offset_s={policy.epoch_offset_s:g}; nothing remains to align",
                details={"epoch_offset_s": policy.epoch_offset_s, "raw_samples": len(samples)},
            )
        kept.sort(key=lambda sample: (sample.series, sample.sim_time_s))
        _collapse_duplicates(kept)

        columns: dict[str, list[Any]] = {name: [] for name in self.schema.names}
        gaps: list[dict[str, Any]] = []
        inserted = {source: 0 for source in FALLBACK_SAMPLE_SOURCES}
        for series, grouped in itertools.groupby(kept, key=lambda sample: sample.series):
            group = list(grouped)
            aligned = align_series(
                np.asarray([sample.sim_time_s for sample in group], dtype=np.float64),
                policy,
                series_id=self.series_id(series),
            )
            gaps.extend(gap.to_dict() for gap in aligned.gaps)
            for source_row, source, sim_time_s in zip(
                aligned.source_rows, aligned.sources, aligned.sim_time_s, strict=True
            ):
                if source != MEASURED:
                    inserted[source] += 1
                for row in group[source_row].rows:
                    emitted = dict(row)
                    emitted["sim_time_s"] = float(sim_time_s)
                    emitted["sample_source"] = source
                    if source in ABSENT_SAMPLE_SOURCES:
                        for name in self.measurement_columns:
                            emitted[name] = None
                    for name in columns:
                        columns[name].append(emitted.get(name))

        measured = len(kept)
        audit = {
            "gap_policy": policy.gap_policy.value,
            "resample": policy.resample.value,
            "out_of_range_policy": policy.out_of_range_policy.value,
            "epoch_offset_s": policy.epoch_offset_s,
            "series_count": sum(1 for _ in itertools.groupby(kept, key=lambda s: s.series)),
            "measured_samples": measured,
            "inserted_samples": inserted,
            "gap_count": len(gaps),
            "dropped_before_epoch": len(samples) - measured,
            "gaps": gaps,
        }
        return pa.table(columns, schema=self.schema), audit


def _collapse_duplicates(samples: list[Sample]) -> None:
    """Drop consecutive samples that repeat a (series, time) with identical rows."""
    kept: list[Sample] = []
    for sample in samples:
        previous = kept[-1] if kept else None
        if (
            previous is not None
            and previous.series == sample.series
            and previous.sim_time_s == sample.sim_time_s
        ):
            if _same_rows(previous.rows, sample.rows):
                continue
            raise SchemaValidationError(
                f"duplicate samples for series {'/'.join(sample.series)!r} at"
                f" t={sample.sim_time_s:g}s carry conflicting values",
                details={
                    "series_id": "/".join(sample.series),
                    "sim_time_s": sample.sim_time_s,
                },
            )
        kept.append(sample)
    samples[:] = kept


def _same_rows(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> bool:
    def canonical(rows: list[dict[str, Any]]) -> list[bytes]:
        return sorted(canonical_json_bytes(row) for row in rows)

    return canonical(left) == canonical(right)


# ---------------------------------------------------------------------------
# writing the asset
# ---------------------------------------------------------------------------


def write_asset(
    *,
    kind: DataAssetKind,
    table: pa.Table,
    asset_id: str,
    version: str,
    binding: BindingMap,
    policy: DataAlignmentPolicy,
    audit: dict[str, Any],
    out_dir: Path,
    source_note: str,
    flags: tuple[bool, bool, bool] = (False, False, False),
) -> CollectedDataAsset:
    """Write a canonical Parquet asset and describe it as a ``CollectedDataAsset``.

    The ``uri`` of the returned record points at the staged file under ``out_dir``; the
    ``sha256`` is the digest of the bytes actually written.
    """
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    safe_id = _SAFE_NAME.sub("_", asset_id) or "asset"
    safe_version = _SAFE_NAME.sub("_", version) or "version"
    identity = sha256_canonical([asset_id, version])[:12]
    path = target / f"{safe_id}__{safe_version}__{identity}.parquet"
    write_canonical_parquet(
        table,
        path,
        metadata={
            ASSET_KIND_KEY: kind.value,
            ASSET_SCHEMA_VERSION_KEY: ASSET_SCHEMA_VERSION,
            BINDING_MAP_KEY: canonical_json_bytes(binding).decode("utf-8"),
            ALIGNMENT_POLICY_KEY: canonical_json_bytes(policy).decode("utf-8"),
            AUDIT_KEY: canonical_json_bytes(audit).decode("utf-8"),
        },
    )
    has_s, has_ni, has_psd = flags
    return CollectedDataAsset(
        asset_id=asset_id,
        version=version,
        kind=kind,
        uri=str(path),
        sha256=sha256_of_file(path),
        schema_version=ASSET_SCHEMA_VERSION,
        unit_map=unit_map(table.schema),
        has_reference_signal_power_s=has_s,
        has_noise_plus_interference=has_ni,
        has_full_psd=has_psd,
        source_note=source_note,
    )
