"""The run directory: all of the host that one run's engine is given.

Every run gets a directory of its own, so two runs — or two processes using the same engine —
never see each other's inputs or outputs::

    <run directory>/
      in/build_plan.json      the BuildPlan, as canonical JSON
      in/ir_map.json          what the run's Materialized IR files are and where they are
      in/ir/<ir_id>.parquet   each file, the stored object itself
      in/checkpoint.json      the state the run resumes from, when it resumes
      out/                    where the engine writes everything it reports

In Docker mode ``in`` is mounted read-only at ``/work/in`` and ``out``, writable, at
``/work/out``; in binary mode the engine is given the host paths. The workspace speaks both:
:py:meth:`LenaRunWorkspace.engine_path` names a file of the run directory as the engine sees it,
and :py:meth:`LenaRunWorkspace.host_output_path` turns a path the engine reports back into a file
of the run directory — or refuses it, when it is not one.

Before anything is staged, every ``Materialized IR`` the plan declares is checked against the
plan — its ``sha256`` above all — and against what the engine can read. An engine is never handed
a file the platform has not verified.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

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
from wsim.engine_lena.backend import CONTAINER_IN_DIR, CONTAINER_OUT_DIR
from wsim.engine_lena.protocol import engine_failure
from wsim.store.artifacts import sha256_of_file

#: ``format`` of the ``ir_map.json`` the engine reads, and of the ``ir_manifest`` of ``prepare``.
IR_MAP_FORMAT = "wsim-lena-ir-map/1"

PLAN_FILE_NAME = "build_plan.json"
IR_MAP_FILE_NAME = "ir_map.json"
IR_DIR_NAME = "ir"
CHECKPOINT_FILE_NAME = "checkpoint.json"
_IN_DIR_NAME = "in"
_OUT_DIR_NAME = "out"

# An ``ir_id`` is used as the name of the file that holds its IR, so it must be a plain file
# name: no separator, no leading dot, nothing a file name cannot hold.
_IR_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _staging_error(message: str, **details: Any) -> SchemaValidationError:
    return SchemaValidationError(message, details=details)


def _verified_digest(artifact: MaterializedIrArtifact, path: Path) -> None:
    """Refuse ``path`` unless it is a file that hashes to the digest the plan recorded.

    The digest is what matters: a file that does not hash to the plan's ``sha256`` is simply not
    the artifact the plan recorded, however well formed it is.
    """
    if not path.is_file():
        raise ResourceNotFoundError(
            f"Materialized IR '{artifact.ir_id}' is not at '{path}'",
            details={"ir_id": artifact.ir_id, "path": str(path)},
        )
    digest = sha256_of_file(path)
    if digest != artifact.artifact_sha256:
        raise ArtifactIntegrityError(
            f"Materialized IR '{artifact.ir_id}' does not hash to the sha256 the BuildPlan"
            f" recorded for it ('{path}')",
            details={
                "ir_id": artifact.ir_id,
                "path": str(path),
                "expected_sha256": artifact.artifact_sha256,
                "found_sha256": digest,
            },
        )


class LenaRunWorkspace:
    """One run directory. Create it with :meth:`create`; remove it with :meth:`dispose`."""

    def __init__(self, root: Path, engine_work_dir: str | None = None) -> None:
        self._root = root
        self._engine_work_dir = engine_work_dir

    @classmethod
    def create(
        cls, *, root: Path | None = None, engine_work_dir: str | None = None
    ) -> LenaRunWorkspace:
        """Make a new run directory under ``root``, with ``in/`` and ``out/`` in it.

        ``engine_work_dir`` is where the run directory is mounted for the engine — ``/work`` in
        Docker mode — or ``None`` when the engine reads the host paths, as in binary mode.
        """
        parent = None if root is None else Path(root)
        if parent is not None:
            parent.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix="wsim-lena-run-", dir=parent)).resolve()
        workspace = cls(directory, engine_work_dir)
        try:
            workspace.in_dir.mkdir()
            workspace.out_dir.mkdir()
        except BaseException:
            workspace.dispose()
            raise
        return workspace

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self._root)!r})"

    # -- where things are ----------------------------------------------------------------------

    @property
    def root(self) -> Path:
        """The run directory on the host."""
        return self._root

    @property
    def in_dir(self) -> Path:
        """What the engine may read: the plan, the IR files and the checkpoint."""
        return self._root / _IN_DIR_NAME

    @property
    def out_dir(self) -> Path:
        """Where the engine writes everything it reports."""
        return self._root / _OUT_DIR_NAME

    @property
    def ir_dir(self) -> Path:
        """The ``Materialized IR`` files, each named after its ``ir_id``."""
        return self.in_dir / IR_DIR_NAME

    @property
    def build_plan_path(self) -> Path:
        """The serialized BuildPlan, in canonical JSON."""
        return self.in_dir / PLAN_FILE_NAME

    @property
    def ir_map_path(self) -> Path:
        """The map of the run's ``Materialized IR`` files that the engine reads."""
        return self.in_dir / IR_MAP_FILE_NAME

    @property
    def checkpoint_path(self) -> Path:
        """The checkpoint the run resumes from, when it resumes from one."""
        return self.in_dir / CHECKPOINT_FILE_NAME

    # -- staging -------------------------------------------------------------------------------

    @staticmethod
    def verify_inputs(build_plan: BuildPlan, ir_paths: Mapping[str, Path]) -> dict[str, Path]:
        """Check the ``Materialized IR`` files of ``build_plan`` and return them, by ``ir_id``.

        ``ir_paths`` maps the ``ir_id`` of every ``Materialized IR`` the plan declares to the file
        holding it. Nothing is written and no engine is needed, so a caller can refuse a run
        before it starts one.

        @raises SchemaValidationError: when ``ir_paths`` names an IR the plan does not declare, or
            an ``ir_id`` could not be the name of a file.
        @raises ResourceNotFoundError: when an IR the plan declares has no file.
        @raises ArtifactIntegrityError: when a file does not hash to the plan's ``sha256``.
        """
        declared = {artifact.ir_id: artifact for artifact in build_plan.materialized_irs}
        unknown = sorted(set(ir_paths) - set(declared))
        if unknown:
            raise _staging_error(
                "ir_paths holds Materialized IR that the BuildPlan does not declare",
                reason="unknown_ir_ids",
                unknown_ir_ids=unknown,
                declared_ir_ids=sorted(declared),
            )
        missing = sorted(ir_id for ir_id in declared if ir_id not in ir_paths)
        if missing:
            raise ResourceNotFoundError(
                "the BuildPlan declares Materialized IR that ir_paths does not provide",
                details={"missing_ir_ids": missing},
            )
        for ir_id in sorted(declared):
            if _IR_ID.fullmatch(ir_id) is None:
                raise _staging_error(
                    f"Materialized IR id {ir_id!r} cannot be the name of a file in the run"
                    " directory",
                    reason="unsafe_ir_id",
                    ir_id=ir_id,
                )
        verified: dict[str, Path] = {}
        for ir_id in sorted(declared):
            path = Path(ir_paths[ir_id])
            _verified_digest(declared[ir_id], path)
            verified[ir_id] = path
        return verified

    def stage_inputs(
        self,
        build_plan: BuildPlan,
        ir_paths: Mapping[str, Path],
        *,
        supported_ir_versions: Mapping[MaterializedIrKind, str],
    ) -> dict[str, Any]:
        """Write ``build_plan`` and its ``Materialized IR`` files into the run directory.

        ``supported_ir_versions`` is the engine's own statement of the IR kinds and schema
        versions it reads. Returns the IR map, which is what the ``prepare`` request hands the
        engine as ``ir_manifest``.

        Everything is checked before anything is written, so a refused run leaves the directory
        as it was.

        @raises SchemaValidationError: when ``ir_paths`` names an IR the plan does not declare, or
            an ``ir_id`` could not be the name of a file.
        @raises ResourceNotFoundError: when an IR the plan declares has no file.
        @raises ArtifactIntegrityError: when a file does not hash to the plan's ``sha256``.
        @raises CapabilityMismatchError: when the engine cannot read an IR's kind or version.
        """
        declared = {artifact.ir_id: artifact for artifact in build_plan.materialized_irs}
        verified = self.verify_inputs(build_plan, ir_paths)
        for ir_id in sorted(verified):
            artifact = declared[ir_id]
            if supported_ir_versions.get(artifact.kind) != artifact.ir_schema_version:
                raise CapabilityMismatchError(
                    f"Materialized IR '{artifact.ir_id}' is a {artifact.ir_schema_version}"
                    f" {artifact.kind.value}, which this engine cannot read",
                    details={
                        "ir_id": artifact.ir_id,
                        "kind": artifact.kind.value,
                        "ir_schema_version": artifact.ir_schema_version,
                        "supported_ir_versions": {
                            kind.value: version for kind, version in supported_ir_versions.items()
                        },
                    },
                )

        entries: list[dict[str, Any]] = []
        for ir_id, source in sorted(verified.items()):
            artifact = declared[ir_id]
            relative = f"{IR_DIR_NAME}/{ir_id}.parquet"
            _link_or_copy(source, self.in_dir / relative)
            entries.append(
                {
                    "ir_id": ir_id,
                    "kind": artifact.kind.value,
                    "ir_schema_version": artifact.ir_schema_version,
                    "artifact_sha256": artifact.artifact_sha256,
                    "path": relative,
                }
            )
        self.build_plan_path.write_bytes(canonical_json_bytes(build_plan))
        ir_map: dict[str, Any] = {"format": IR_MAP_FORMAT, "ir": entries}
        self.ir_map_path.write_text(
            json.dumps(ir_map, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return ir_map

    def stage_checkpoint(self, source: Path) -> None:
        """Copy the checkpoint at ``source`` into the run directory, where the engine reads it."""
        shutil.copyfile(source, self.checkpoint_path)

    def dispose(self) -> None:
        """Delete the run directory. Nothing happens once it is gone."""
        shutil.rmtree(self._root, ignore_errors=True)

    # -- paths as the engine sees them ---------------------------------------------------------

    @property
    def engine_in_dir(self) -> str:
        """The input directory as the engine sees it."""
        return self.engine_path(self.in_dir)

    @property
    def engine_out_dir(self) -> str:
        """The output directory as the engine sees it."""
        return self.engine_path(self.out_dir)

    def engine_path(self, path: Path) -> str:
        """A file of the run directory, named as the engine sees it."""
        if self._engine_work_dir is None:
            return str(path)
        resolved = path.resolve()
        for host_dir, engine_dir in (
            (self.in_dir, CONTAINER_IN_DIR),
            (self.out_dir, CONTAINER_OUT_DIR),
        ):
            directory = host_dir.resolve()
            if resolved == directory:
                return engine_dir
            if resolved.is_relative_to(directory):
                return f"{engine_dir}/{resolved.relative_to(directory)}"
        raise engine_failure(
            f"'{path}' is not inside the run directory and cannot be named for the engine",
            reason="path_outside_workspace",
            path=str(path),
        )

    def host_output_path(self, reported: object, *, member: str) -> Path:
        """The file of ``out/`` that a path the engine reported names.

        A reported path is either ``<engine out directory>/<name>`` — ``/work/out/<name>`` in
        Docker mode — or, when the engine reads host paths, an absolute host path inside
        ``out/``. Anything else is refused before it is opened: an absolute path elsewhere, a
        relative path, a path that climbs out with ``..``, a symbolic link (one that leads out, and
        one that leads back in as well), and an output directory that was replaced by a link.

        @raises EngineExecutionError: with reason ``unsafe_output_path`` when the path is not a
            file of the output directory. It is the engine's report that is at fault.
        """
        unsafe = engine_failure(
            "the engine reported an output outside its output directory",
            reason="unsafe_output_path",
            member=member,
            path=reported if isinstance(reported, str) else repr(reported),
        )
        if not isinstance(reported, str) or not reported or "\x00" in reported:
            raise unsafe
        out_dir = self.out_dir.resolve()
        if self.out_dir.is_symlink():
            raise unsafe  # the engine put a link to somewhere else where the directory was
        try:
            if self._engine_work_dir is not None:
                prefix = f"{self.engine_out_dir}/"
                if not reported.startswith(prefix):
                    raise unsafe
                candidate = self.out_dir / reported[len(prefix) :]
            elif Path(reported).is_absolute():
                candidate = Path(reported)  # the engine reads host paths
            else:
                raise unsafe  # a relative path names no file of the output directory
            resolved = candidate.resolve()
        except (OSError, ValueError) as error:
            raise unsafe from error
        if resolved == out_dir or not resolved.is_relative_to(out_dir):
            raise unsafe
        if candidate.is_symlink():
            # A link is refused even where it leads back into the directory: what the engine
            # reports has to be a file it wrote there, not another name for some other file.
            raise unsafe
        return resolved


def _link_or_copy(source: Path, target: Path) -> None:
    """Put the stored object in the run directory as a hard link, or as a copy where that fails.

    A link is the file itself and costs nothing however large the IR is; it fails when the store
    is on another file system, and the file is then copied.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)
