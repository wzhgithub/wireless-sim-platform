"""The isolated run directory an engine is given.

Every run gets a fresh directory of its own, so two runs — or two processes using the same
engine — can never see each other's inputs or outputs::

    <run directory>/
      plan/build_plan.json   the BuildPlan, as canonical JSON
      ir/ir_map.json         what the run's Materialized IR artifacts are and where they are
      ir/NNNN.parquet        each artifact, byte for byte as the materializer wrote it
      ir/NNNN.jsonl          the same rows as JSON lines, when a mirror was asked for
      out/                   where the engine writes its results

Before anything is copied, every Materialized IR the plan declares is checked against what the
plan says about it — its kind, its schema version and above all its ``sha256`` — and against what
the engine can read. An engine, in a container or not, is never handed an artifact the platform
has not verified.

Paths inside the directory are relative to it, so the same directory works unchanged whether the
engine reads it on this host or through a bind mount in a container.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa

from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    MaterializedIrArtifact,
    MaterializedIrKind,
    ResourceNotFoundError,
    SchemaValidationError,
    canonical_json_bytes,
)
from wsim.engine_ns3.backend import IR_MAP_FILE_NAME, PLAN_FILE_NAME
from wsim.materializer import read_ir_parquet
from wsim.store.artifacts import sha256_of_file

#: `format` of the ``ir_map.json`` the engine reads (see ``engine/src/ir_loader.hpp``).
IR_MAP_FORMAT = "wsim-engine-ir-map/1"
#: `format` of the JSON-lines mirror of a Materialized IR.
IR_MIRROR_FORMAT = "wsim-materialized-ir-jsonl/1"

_RESULT_FILE = "run_result.json"


@dataclass(frozen=True, slots=True)
class RunWorkspace:
    """One run directory. Create it with :meth:`create`; remove it with :meth:`dispose`."""

    root: Path

    @property
    def plan_dir(self) -> Path:
        return self.root / "plan"

    @property
    def ir_dir(self) -> Path:
        return self.root / "ir"

    @property
    def out_dir(self) -> Path:
        return self.root / "out"

    @property
    def plan_path(self) -> Path:
        """The serialized BuildPlan, in canonical JSON."""
        return self.plan_dir / PLAN_FILE_NAME

    @property
    def result_path(self) -> Path:
        """Where the engine writes its run result."""
        return self.out_dir / _RESULT_FILE

    @property
    def ir_map_path(self) -> Path:
        return self.ir_dir / IR_MAP_FILE_NAME

    @classmethod
    def create(
        cls,
        build_plan: BuildPlan,
        ir_paths: Mapping[str, Path],
        *,
        supported_ir_versions: Mapping[MaterializedIrKind, str],
        mirror_ir: bool = False,
        root: Path | None = None,
    ) -> RunWorkspace:
        """Serialize `build_plan` and the Materialized IR in `ir_paths` into a new directory.

        `ir_paths` maps the ``ir_id`` of every Materialized IR artifact the plan declares to the
        file holding it. `supported_ir_versions` is the engine's own statement of the IR kinds and
        schema versions it reads.

        @raises SchemaValidationError: when `ir_paths` names an artifact the plan does not
            declare, or holds a file that is not a valid Materialized IR of the declared kind.
        @raises ResourceNotFoundError: when an artifact the plan declares has no file.
        @raises ArtifactIntegrityError: when a file does not hash to the plan's ``sha256``.
        @raises CapabilityMismatchError: when the engine cannot read an artifact's kind or
            schema version.
        """
        root = Path(tempfile.mkdtemp(prefix="wsim-ns3-run-", dir=root)).resolve()
        workspace = cls(root)
        try:
            workspace._populate(build_plan, ir_paths, supported_ir_versions, mirror_ir=mirror_ir)
        except BaseException:
            workspace.dispose()
            raise
        return workspace

    def dispose(self) -> None:
        """Delete the run directory. Nothing happens once it is gone."""
        shutil.rmtree(self.root, ignore_errors=True)

    def _populate(
        self,
        build_plan: BuildPlan,
        ir_paths: Mapping[str, Path],
        supported_ir_versions: Mapping[MaterializedIrKind, str],
        *,
        mirror_ir: bool,
    ) -> None:
        declared = {artifact.ir_id: artifact for artifact in build_plan.materialized_irs}
        unknown = sorted(set(ir_paths) - set(declared))
        if unknown:
            raise SchemaValidationError(
                "ir_paths holds Materialized IR that the BuildPlan does not declare",
                details={"unknown_ir_ids": unknown, "declared_ir_ids": sorted(declared)},
            )
        missing = sorted(set(declared) - set(ir_paths))
        if missing:
            raise ResourceNotFoundError(
                "the BuildPlan declares Materialized IR that ir_paths does not provide",
                details={"missing_ir_ids": missing},
            )

        self.plan_dir.mkdir()
        self.ir_dir.mkdir()
        self.out_dir.mkdir()
        self.plan_path.write_bytes(canonical_json_bytes(build_plan))

        entries: list[dict[str, Any]] = []
        for index, ir_id in enumerate(sorted(declared)):
            artifact = declared[ir_id]
            path = Path(ir_paths[ir_id])
            table = _verified_table(artifact, path, supported_ir_versions)
            stem = f"{index:04d}"
            parquet_name = f"{stem}.parquet"
            shutil.copyfile(path, self.ir_dir / parquet_name)
            entry: dict[str, Any] = {
                "ir_id": ir_id,
                "kind": artifact.kind.value,
                "ir_schema_version": artifact.ir_schema_version,
                "artifact_sha256": artifact.artifact_sha256,
                "path": parquet_name,
                "portable_path": None,
            }
            if mirror_ir:
                entry["portable_path"] = f"{stem}.jsonl"
                _write_mirror(
                    table,
                    self.ir_dir / entry["portable_path"],
                    artifact.kind,
                    artifact.ir_schema_version,
                )
            entries.append(entry)
        self.ir_map_path.write_text(
            json.dumps({"format": IR_MAP_FORMAT, "ir": entries}, indent=2) + "\n",
            encoding="utf-8",
        )


def _verified_table(
    artifact: MaterializedIrArtifact,
    path: Path,
    supported_ir_versions: Mapping[MaterializedIrKind, str],
) -> pa.Table:
    """Read the artifact's file, checking it against the plan and against the engine.

    The checks run in the order that gives the most precise diagnosis. The digest comes before
    the structure: a file that does not hash to the plan's ``sha256`` is simply not the artifact
    the plan recorded, however it is malformed.
    """
    if not path.is_file():
        raise ResourceNotFoundError(
            f"Materialized IR '{artifact.ir_id}' is not at '{path}'",
            details={"ir_id": artifact.ir_id, "path": str(path)},
        )
    digest = sha256_of_file(path)
    if digest != artifact.artifact_sha256:
        raise ArtifactIntegrityError(
            f"Materialized IR '{artifact.ir_id}' at '{path}' does not hash to the sha256 the "
            "BuildPlan recorded",
            details={
                "ir_id": artifact.ir_id,
                "path": str(path),
                "expected_sha256": artifact.artifact_sha256,
                "found_sha256": digest,
            },
        )
    try:
        table = read_ir_parquet(
            path,
            expected_kind=artifact.kind,
            expected_schema_version=artifact.ir_schema_version,
        )
    except SchemaValidationError as error:
        raise SchemaValidationError(
            f"Materialized IR '{artifact.ir_id}' at '{path}' is not a valid "
            f"{artifact.kind.value} IR: {error.message}",
            details={"ir_id": artifact.ir_id, "path": str(path), **error.details},
        ) from error
    supported = supported_ir_versions.get(artifact.kind)
    if supported != artifact.ir_schema_version:
        raise CapabilityMismatchError(
            f"Materialized IR '{artifact.ir_id}' is a {artifact.ir_schema_version} "
            f"{artifact.kind.value}, which this engine cannot read",
            details={
                "ir_id": artifact.ir_id,
                "kind": artifact.kind.value,
                "ir_schema_version": artifact.ir_schema_version,
                "supported_ir_versions": {
                    kind.value: version for kind, version in supported_ir_versions.items()
                },
            },
        )
    return table


def _write_mirror(
    table: pa.Table, path: Path, kind: MaterializedIrKind, ir_schema_version: str
) -> None:
    """Write a validated table as JSON lines, for an engine build without a Parquet reader."""
    header = {
        "format": IR_MIRROR_FORMAT,
        "ir_kind": kind.value,
        "ir_schema_version": ir_schema_version,
        "columns": table.column_names,
    }
    lines = [json.dumps(header, allow_nan=False)]
    lines += [json.dumps(row, allow_nan=False) for row in table.to_pylist()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


__all__ = ["IR_MAP_FORMAT", "IR_MIRROR_FORMAT", "RunWorkspace"]
