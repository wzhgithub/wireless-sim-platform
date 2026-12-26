"""``LenaRunWorkspace``: the one directory a run's engine is given.

The directory is the only thing the container sees besides its own image. These tests are about
its boundary: what goes in is checked against the plan before the engine can read it, what the
engine reports about what came out is kept inside ``out/``, and nothing is left once the run ends.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import NamedTuple

import pytest

from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    EngineExecutionError,
    MaterializedIrKind,
    ResourceNotFoundError,
    SchemaValidationError,
    canonical_json_bytes,
)
from wsim.engine_lena.backend import CONTAINER_IN_DIR, CONTAINER_OUT_DIR
from wsim.engine_lena.workspace import IR_MAP_FORMAT, LenaRunWorkspace
from wsim.engine_ref import reference_capability_manifest
from wsim.store import SqliteArtifactStore

from .support import single_link_plan, store_plan_with_irs

SUPPORTED = reference_capability_manifest().supported_ir_versions
CHECKPOINT = '{"format": "wsim-lena-checkpoint/1", "sim_time_s": 12.0}'


class Staged(NamedTuple):
    workspace: LenaRunWorkspace
    plan: BuildPlan
    paths: dict[str, Path]


def staged(
    store: SqliteArtifactStore,
    tmp_path: Path,
    work_dir: Path,
    *,
    engine_work_dir: str | None = None,
) -> Staged:
    """A run directory beside a plan whose three IR files are archived and resolved."""
    plan = store_plan_with_irs(store, single_link_plan(), work_dir)
    paths = {
        artifact.ir_id: store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
        for artifact in plan.materialized_irs
    }
    workspace = LenaRunWorkspace.create(
        root=tmp_path / "engine_runs", engine_work_dir=engine_work_dir
    )
    return Staged(workspace, plan, paths)


def without(paths: dict[str, Path], ir_id: str) -> dict[str, Path]:
    return {key: value for key, value in paths.items() if key != ir_id}


# ---------------------------------------------------------------------------
# The directory and what is staged into it
# ---------------------------------------------------------------------------


def test_a_run_directory_has_an_input_and_an_output_directory(tmp_path: Path) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs")

    assert workspace.root.parent == tmp_path / "engine_runs"
    assert workspace.in_dir == workspace.root / "in"
    assert workspace.out_dir == workspace.root / "out"
    assert workspace.in_dir.is_dir() and workspace.out_dir.is_dir()
    assert workspace.build_plan_path == workspace.in_dir / "build_plan.json"
    assert workspace.checkpoint_path == workspace.in_dir / "checkpoint.json"


def test_two_runs_never_share_a_directory(tmp_path: Path) -> None:
    first = LenaRunWorkspace.create(root=tmp_path / "engine_runs")
    second = LenaRunWorkspace.create(root=tmp_path / "engine_runs")

    assert first.root != second.root


def test_staging_writes_the_plan_and_each_materialized_ir_where_the_engine_reads_them(
    store: SqliteArtifactStore, tmp_path: Path, work_dir: Path
) -> None:
    workspace, plan, paths = staged(store, tmp_path, work_dir)

    ir_manifest = workspace.stage_inputs(plan, paths, supported_ir_versions=SUPPORTED)

    assert workspace.build_plan_path.read_bytes() == canonical_json_bytes(plan)
    assert IR_MAP_FORMAT == "wsim-lena-ir-map/1"
    assert ir_manifest["format"] == IR_MAP_FORMAT
    assert [entry["ir_id"] for entry in ir_manifest["ir"]] == sorted(paths)
    for artifact in plan.materialized_irs:
        entry = next(item for item in ir_manifest["ir"] if item["ir_id"] == artifact.ir_id)
        written = workspace.in_dir / entry["path"]
        assert entry["path"] == f"ir/{artifact.ir_id}.parquet"
        assert entry["kind"] == artifact.kind.value
        assert entry["ir_schema_version"] == artifact.ir_schema_version
        assert entry["artifact_sha256"] == artifact.artifact_sha256
        assert hashlib.sha256(written.read_bytes()).hexdigest() == artifact.artifact_sha256
    assert {artifact.kind for artifact in plan.materialized_irs} == {
        MaterializedIrKind.ANTENNA_GAIN_GRID,
        MaterializedIrKind.PER_LOOKUP_TABLE,
        MaterializedIrKind.DISCRETE_EVENT_STREAM,
    }


def test_a_staged_materialized_ir_is_the_stored_object_itself_and_not_a_copy_of_it(
    store: SqliteArtifactStore, tmp_path: Path, work_dir: Path
) -> None:
    workspace, plan, paths = staged(store, tmp_path, work_dir)

    workspace.stage_inputs(plan, paths, supported_ir_versions=SUPPORTED)

    for artifact in plan.materialized_irs:
        staged_file = workspace.in_dir / "ir" / f"{artifact.ir_id}.parquet"
        assert os.path.samefile(staged_file, paths[artifact.ir_id])


def test_a_staged_file_remains_readable_when_the_store_is_on_another_file_system(
    store: SqliteArtifactStore, tmp_path: Path, work_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, plan, paths = staged(store, tmp_path, work_dir)

    def no_links_across_filesystems(source: Path, target: Path) -> None:
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr("wsim.engine_lena.workspace.os.link", no_links_across_filesystems)
    workspace.stage_inputs(plan, paths, supported_ir_versions=SUPPORTED)

    for artifact in plan.materialized_irs:
        copied = workspace.in_dir / "ir" / f"{artifact.ir_id}.parquet"
        assert hashlib.sha256(copied.read_bytes()).hexdigest() == artifact.artifact_sha256
        assert not os.path.samefile(copied, paths[artifact.ir_id])


def test_disposing_of_a_run_directory_removes_it_entirely(
    store: SqliteArtifactStore, tmp_path: Path, work_dir: Path
) -> None:
    workspace, plan, paths = staged(store, tmp_path, work_dir)
    workspace.stage_inputs(plan, paths, supported_ir_versions=SUPPORTED)
    root = workspace.root

    workspace.dispose()
    workspace.dispose()

    assert not root.exists()


# ---------------------------------------------------------------------------
# Nothing reaches the engine unchecked
# ---------------------------------------------------------------------------


def test_an_ir_the_plan_does_not_declare_is_refused(
    store: SqliteArtifactStore, tmp_path: Path, work_dir: Path
) -> None:
    workspace, plan, paths = staged(store, tmp_path, work_dir)

    with pytest.raises(SchemaValidationError) as refused:
        workspace.stage_inputs(
            plan,
            {**paths, "stray:0000000000000000": work_dir / "stray.parquet"},
            supported_ir_versions=SUPPORTED,
        )

    assert refused.value.details["unknown_ir_ids"] == ["stray:0000000000000000"]
    assert not workspace.ir_dir.exists()  # nothing was staged


def test_an_ir_the_plan_declares_but_no_file_was_given_for_is_refused(
    store: SqliteArtifactStore, tmp_path: Path, work_dir: Path
) -> None:
    workspace, plan, paths = staged(store, tmp_path, work_dir)
    first = sorted(paths)[0]

    with pytest.raises(ResourceNotFoundError) as missing:
        workspace.stage_inputs(plan, without(paths, first), supported_ir_versions=SUPPORTED)

    assert missing.value.details["missing_ir_ids"] == [first]


def test_an_ir_that_does_not_hash_to_the_digest_the_plan_recorded_is_never_staged(
    store: SqliteArtifactStore, tmp_path: Path, work_dir: Path
) -> None:
    workspace, plan, paths = staged(store, tmp_path, work_dir)
    first = sorted(paths)[0]
    tampered = work_dir / "tampered.parquet"
    tampered.write_bytes(paths[first].read_bytes() + b"tampered")

    with pytest.raises(ArtifactIntegrityError) as corrupt:
        workspace.stage_inputs(plan, {**paths, first: tampered}, supported_ir_versions=SUPPORTED)

    assert corrupt.value.http_status == 409
    assert corrupt.value.details["ir_id"] == first
    recorded = next(item for item in plan.materialized_irs if item.ir_id == first)
    assert corrupt.value.details["expected_sha256"] == recorded.artifact_sha256
    assert not workspace.ir_dir.exists()


def test_an_ir_of_a_kind_the_engine_cannot_read_is_refused(
    store: SqliteArtifactStore, tmp_path: Path, work_dir: Path
) -> None:
    workspace, plan, paths = staged(store, tmp_path, work_dir)
    unreadable_kind = MaterializedIrKind.PER_LOOKUP_TABLE
    supported = {
        kind: version for kind, version in SUPPORTED.items() if kind is not unreadable_kind
    }

    with pytest.raises(CapabilityMismatchError) as unreadable:
        workspace.stage_inputs(plan, paths, supported_ir_versions=supported)

    assert unreadable.value.details["kind"] == unreadable_kind.value
    assert unreadable.value.http_status == 422


@pytest.mark.parametrize("ir_id", ["../../escape", "a/b", "..", ".", "ir.parquet/..", "a\nb"])
def test_an_ir_id_that_would_not_stay_inside_the_run_directory_is_refused(
    store: SqliteArtifactStore, tmp_path: Path, work_dir: Path, ir_id: str
) -> None:
    workspace, plan, paths = staged(store, tmp_path, work_dir)
    original = plan.materialized_irs[0]
    escaping = plan.model_copy(
        update={"materialized_irs": (original.model_copy(update={"ir_id": ir_id}),)}
    )

    with pytest.raises(SchemaValidationError) as unsafe:
        workspace.stage_inputs(
            escaping, {ir_id: paths[original.ir_id]}, supported_ir_versions=SUPPORTED
        )

    assert unsafe.value.details["ir_id"] == ir_id
    assert list(tmp_path.rglob("escape*")) == []
    assert not workspace.ir_dir.exists()


# ---------------------------------------------------------------------------
# The checkpoint, and the paths the engine reports
# ---------------------------------------------------------------------------


def test_a_checkpoint_is_staged_as_the_engine_reads_it(tmp_path: Path) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs")
    source = tmp_path / "elsewhere" / "checkpoint.json"
    source.parent.mkdir()
    source.write_text(CHECKPOINT, encoding="utf-8")

    workspace.stage_checkpoint(source)

    assert workspace.checkpoint_path.read_text(encoding="utf-8") == CHECKPOINT


def test_docker_mode_shows_the_engine_the_mount_points(tmp_path: Path) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs", engine_work_dir="/work_dir")

    assert workspace.engine_path(workspace.build_plan_path) == f"{CONTAINER_IN_DIR}/build_plan.json"
    assert workspace.engine_path(workspace.checkpoint_path) == f"{CONTAINER_IN_DIR}/checkpoint.json"
    assert (
        workspace.engine_path(workspace.out_dir / "summary.json")
        == f"{CONTAINER_OUT_DIR}/summary.json"
    )


def test_binary_mode_shows_the_engine_the_host_paths(tmp_path: Path) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs")

    assert workspace.engine_path(workspace.build_plan_path) == str(workspace.build_plan_path)
    reported = str(workspace.out_dir / "summary.json")
    assert workspace.host_output_path(reported, member="summary_path") == (
        workspace.out_dir / "summary.json"
    )


def test_an_output_the_engine_reports_under_the_mount_point_is_read_from_the_run_directory(
    tmp_path: Path,
) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs", engine_work_dir="/work_dir")
    (workspace.out_dir / "summary.json").write_bytes(b"{}")

    found = workspace.host_output_path(f"{CONTAINER_OUT_DIR}/summary.json", member="summary_path")

    assert found == workspace.out_dir / "summary.json"


def test_an_output_may_be_in_a_directory_the_engine_made_inside_the_output_directory(
    tmp_path: Path,
) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs", engine_work_dir="/work_dir")

    found = workspace.host_output_path(f"{CONTAINER_OUT_DIR}/traces/packets.parquet", member="x")

    assert found == workspace.out_dir / "traces" / "packets.parquet"


@pytest.mark.parametrize(
    "reported",
    [
        "/etc/passwd",
        "../../escape.parquet",
        f"{CONTAINER_OUT_DIR}/../../escape.parquet",
        f"{CONTAINER_IN_DIR}/build_plan.json",  # an input is never an output
        "/work_dir",
        "summary.json",
        "",
        None,
        7,
    ],
)
def test_an_output_path_that_leaves_the_output_directory_is_refused_before_anything_is_read(
    tmp_path: Path, reported: object
) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs", engine_work_dir="/work_dir")

    with pytest.raises(EngineExecutionError) as unsafe:
        workspace.host_output_path(reported, member="packet_trace_path")

    assert unsafe.value.details["reason"] == "unsafe_output_path"
    assert unsafe.value.details["member"] == "packet_trace_path"
    assert unsafe.value.http_status == 500


def test_a_symbolic_link_in_the_output_directory_that_leads_out_of_it_is_refused(
    tmp_path: Path,
) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs", engine_work_dir="/work_dir")
    outside = tmp_path / "outside.parquet"
    outside.write_bytes(b"not the engine's to report")
    (workspace.out_dir / "trace.parquet").symlink_to(outside)

    with pytest.raises(EngineExecutionError) as unsafe:
        workspace.host_output_path(f"{CONTAINER_OUT_DIR}/trace.parquet", member="x")

    assert unsafe.value.details["reason"] == "unsafe_output_path"


def test_a_link_in_the_output_directory_is_refused_even_where_it_leads_back_into_it(
    tmp_path: Path,
) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs", engine_work_dir="/work")
    (workspace.out_dir / "written.parquet").write_bytes(b"the engine's own file")
    (workspace.out_dir / "reported.parquet").symlink_to(workspace.out_dir / "written.parquet")

    with pytest.raises(EngineExecutionError) as unsafe:
        workspace.host_output_path(f"{CONTAINER_OUT_DIR}/reported.parquet", member="x")

    # What the engine reports must be a file it wrote there, not a name for some other file.
    assert unsafe.value.details["reason"] == "unsafe_output_path"


def test_an_output_directory_that_is_itself_a_link_is_refused(tmp_path: Path) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs", engine_work_dir="/work")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "trace.parquet").write_bytes(b"not the engine's to report")
    shutil.rmtree(workspace.out_dir)
    workspace.out_dir.symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(EngineExecutionError) as unsafe:
        workspace.host_output_path(f"{CONTAINER_OUT_DIR}/trace.parquet", member="x")

    assert unsafe.value.details["reason"] == "unsafe_output_path"


def test_a_path_the_engine_could_not_have_seen_is_refused_in_binary_mode(tmp_path: Path) -> None:
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs")

    with pytest.raises(EngineExecutionError) as unsafe:
        workspace.host_output_path(f"{CONTAINER_OUT_DIR}/summary.json", member="x")

    assert unsafe.value.details["reason"] == "unsafe_output_path"
