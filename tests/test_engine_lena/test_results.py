"""What an engine reports is verified before it becomes a run's result.

``collect`` is where the engine hands back its work. Nothing it says is taken on trust: every
file it names must be inside the run's output directory, must hash to the digest it declared, and
must be a trace of the canonical form. A result that fails any of these is never a run's result.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, NamedTuple

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    EngineExecutionError,
    ResourceNotFoundError,
    SchemaValidationError,
    SimulationRunOutput,
)
from wsim.engine_lena.backend import CONTAINER_IN_DIR, CONTAINER_OUT_DIR
from wsim.engine_lena.results import (
    CHECKPOINT_FORMAT,
    PRB_TRACE_KIND,
    SUMMARY_FORMAT,
    LenaRunResults,
    load_run_results,
    prb_trace_schema,
    read_checkpoint,
    read_prb_trace_parquet,
    write_prb_trace_parquet,
)
from wsim.engine_lena.workspace import LenaRunWorkspace
from wsim.store.artifacts import sha256_of_file as file_sha256

from .support import (
    packet_records,
    prb_entries,
    publish_outputs,
    single_link_plan,
    trace_events,
)

SEED = 42
DECISIONS = 3


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Collected(NamedTuple):
    workspace: LenaRunWorkspace
    plan: BuildPlan
    answer: dict[str, Any]


def collected(tmp_path: Path, *, with_prb_trace: bool = True) -> Collected:
    """A run directory holding a finished run's files, and the answer a faithful engine gives."""
    plan = single_link_plan()
    workspace = LenaRunWorkspace.create(root=tmp_path / "engine_runs", engine_work_dir="/work")
    publish_outputs(workspace.out_dir, plan, SEED)
    prb_file = workspace.out_dir / "prb_trace.parquet"
    if not with_prb_trace:
        prb_file.unlink()
    answer: dict[str, Any] = {"req_id": 8, "ok": True}
    for name, field in (
        ("summary.json", "summary_path"),
        ("packet_trace.parquet", "packet_trace_path"),
        ("event_trace.parquet", "event_trace_path"),
        ("prb_trace.parquet", "prb_trace_path"),
    ):
        present = (workspace.out_dir / name).is_file()
        answer[field] = f"{CONTAINER_OUT_DIR}/{name}" if present else None
        answer[field.removesuffix("_path") + "_sha256"] = (
            sha256_of(workspace.out_dir / name) if present else None
        )
    return Collected(workspace, plan, answer)


def load(run: Collected, **overrides: Any) -> LenaRunResults:
    settings: dict[str, Any] = {
        "build_plan_digest": run.plan.build_plan_digest,
        "seed": SEED,
        "control_decisions": DECISIONS,
    }
    settings.update(overrides)
    return load_run_results(run.answer, run.workspace, **settings)


# ---------------------------------------------------------------------------
# A faithful engine
# ---------------------------------------------------------------------------


def test_what_a_faithful_engine_reports_becomes_the_run_s_result(tmp_path: Path) -> None:
    run = collected(tmp_path)

    results = load(run)

    assert isinstance(results, LenaRunResults)
    output = results.output
    assert isinstance(output, SimulationRunOutput)
    assert output.packet_records == packet_records()
    assert output.metrics_summary.total_hop_transmissions == len(packet_records())
    assert output.metrics_summary.control_decisions_count == DECISIONS
    assert output.termination_reason == "completed"
    assert output.control_replay_entries == ()  # the control plane keeps the replay log
    assert results.events == trace_events()
    assert results.prb_allocations == prb_entries()
    assert set(results.digests) == {
        "summary.json",
        "packet_trace.parquet",
        "event_trace.parquet",
        "prb_trace.parquet",
    }
    assert results.digests["packet_trace.parquet"] == run.answer["packet_trace_sha256"]


def test_a_run_without_prb_allocations_is_a_complete_result(tmp_path: Path) -> None:
    run = collected(tmp_path, with_prb_trace=False)

    results = load(run)

    assert results.prb_allocations == ()
    assert "prb_trace.parquet" not in results.digests
    assert len(results.output.packet_records) == 6


def test_the_prb_trace_is_written_and_read_in_the_platform_s_canonical_form(tmp_path: Path) -> None:
    path = tmp_path / "prb_trace.parquet"

    digest = write_prb_trace_parquet(prb_entries(), path)

    assert digest == sha256_of(path)
    assert read_prb_trace_parquet(path) == prb_entries()
    metadata = pq.read_schema(path).metadata or {}
    assert metadata[b"wsim.format"] == b"wsim-run-trace"
    assert metadata[b"wsim.trace_kind"] == PRB_TRACE_KIND.encode()
    # The trace holds exactly the rows of the frozen PrbAllocationEntry, and nothing derived.
    assert prb_trace_schema().names == [
        "slot_index",
        "node_id",
        "link_direction",
        "start_prb",
        "prb_count",
    ]
    table = pq.read_table(path)
    assert table.to_pylist()[0] == {
        "slot_index": 0,
        "node_id": "a",
        "link_direction": "uplink",
        "start_prb": 0,
        "prb_count": 4,
    }


# ---------------------------------------------------------------------------
# Integrity
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "field"),
    [
        ("packet_trace.parquet", "packet_trace_path"),
        ("event_trace.parquet", "event_trace_path"),
        ("prb_trace.parquet", "prb_trace_path"),
        ("summary.json", "summary_path"),
    ],
)
def test_a_file_that_no_longer_hashes_to_its_declared_digest_is_not_a_result(
    tmp_path: Path, name: str, field: str
) -> None:
    run = collected(tmp_path)
    with (run.workspace.out_dir / name).open("ab") as handle:
        handle.write(b"changed after the engine declared it")

    with pytest.raises(ArtifactIntegrityError) as corrupt:
        load(run)

    assert corrupt.value.http_status == 409
    assert (
        corrupt.value.details["expected_sha256"]
        == run.answer[field.removesuffix("_path") + "_sha256"]
    )
    assert corrupt.value.details["path"] == name


@pytest.mark.parametrize(
    "reported",
    [
        "/etc/passwd",
        "../../escape.parquet",
        f"{CONTAINER_OUT_DIR}/../in/build_plan.json",
        f"{CONTAINER_IN_DIR}/checkpoint.json",
    ],
)
def test_an_output_path_outside_the_output_directory_is_refused(
    tmp_path: Path, reported: str
) -> None:
    run = collected(tmp_path)
    run.answer["packet_trace_path"] = reported

    with pytest.raises(EngineExecutionError) as unsafe:
        load(run)

    assert unsafe.value.details["reason"] == "unsafe_output_path"
    assert unsafe.value.details["path"] == reported
    assert unsafe.value.http_status == 500


def test_a_file_outside_the_output_directory_is_refused_before_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = collected(tmp_path)
    outside = tmp_path / "escape.parquet"
    outside.write_bytes((run.workspace.out_dir / "packet_trace.parquet").read_bytes())
    run.answer["packet_trace_path"] = str(outside)
    run.answer["packet_trace_sha256"] = sha256_of(outside)  # the digest is right; the place is not
    hashed: list[Path] = []

    def recording(path: Path) -> str:
        hashed.append(path)
        return file_sha256(path)

    monkeypatch.setattr("wsim.engine_lena.results.sha256_of_file", recording)

    with pytest.raises(EngineExecutionError) as unsafe:
        load(run)

    assert unsafe.value.details["reason"] == "unsafe_output_path"
    assert outside not in hashed


def test_a_file_the_engine_declares_but_did_not_write_is_not_a_result(tmp_path: Path) -> None:
    run = collected(tmp_path)
    (run.workspace.out_dir / "event_trace.parquet").unlink()

    with pytest.raises(EngineExecutionError) as absent:
        load(run)

    assert absent.value.details["reason"] == "engine_output_missing"
    assert absent.value.details["path"] == "event_trace.parquet"


@pytest.mark.parametrize("digest", ["", "abc", "f" * 63, "F" * 64, 7, None])
def test_a_declared_digest_that_is_not_a_sha256_is_not_a_result(
    tmp_path: Path, digest: object
) -> None:
    run = collected(tmp_path)
    run.answer["summary_sha256"] = digest

    with pytest.raises(EngineExecutionError) as malformed:
        load(run)

    assert malformed.value.details["reason"] == "invalid_engine_output"


def test_a_summary_of_another_run_is_not_this_run_s_result(tmp_path: Path) -> None:
    run = collected(tmp_path)

    with pytest.raises(EngineExecutionError) as foreign:
        load(run, build_plan_digest="b" * 64)

    assert foreign.value.details["reason"] == "run_mismatch"
    with pytest.raises(EngineExecutionError):
        load(run, seed=SEED + 1)


def test_a_trace_that_is_not_in_the_canonical_form_is_the_engine_s_fault(
    tmp_path: Path,
) -> None:
    run = collected(tmp_path)
    trace = run.workspace.out_dir / "packet_trace.parquet"
    pq.write_table(pa.table({"sim_time_s": pa.array([0.1], pa.float64())}), trace)
    run.answer["packet_trace_sha256"] = sha256_of(trace)

    with pytest.raises(EngineExecutionError) as not_canonical:
        load(run)

    assert not_canonical.value.details["reason"] == "invalid_engine_output"
    assert not_canonical.value.http_status == 500  # not the caller's 400


def test_a_summary_that_does_not_fit_the_frozen_metrics_is_the_engine_s_fault(
    tmp_path: Path,
) -> None:
    run = collected(tmp_path)
    summary = run.workspace.out_dir / "summary.json"
    summary.write_text(
        json.dumps(
            {
                "format": SUMMARY_FORMAT,
                "build_plan_digest": run.plan.build_plan_digest,
                "seed": SEED,
            }
        ),
        encoding="utf-8",
    )
    run.answer["summary_sha256"] = sha256_of(summary)

    with pytest.raises(EngineExecutionError) as incomplete:
        load(run)

    assert incomplete.value.details["reason"] == "invalid_engine_output"


# ---------------------------------------------------------------------------
# The checkpoint
# ---------------------------------------------------------------------------


def checkpoint_at(path: Path, sim_time_s: float = 12.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "format": CHECKPOINT_FORMAT,
                "sim_time_s": sim_time_s,
                "build_plan_digest": "c" * 64,
                "seed": SEED,
                "state": {},
            }
        ),
        encoding="utf-8",
    )
    return path


def test_a_checkpoint_whose_content_matches_its_digest_gives_the_time_it_was_taken_at(
    tmp_path: Path,
) -> None:
    path = checkpoint_at(tmp_path / "checkpoints" / "cp.json", 12.5)

    assert read_checkpoint(path, sha256_of(path)) == 12.5


def test_a_checkpoint_that_was_changed_after_it_was_taken_is_refused(tmp_path: Path) -> None:
    path = checkpoint_at(tmp_path / "checkpoints" / "cp.json")

    with pytest.raises(ArtifactIntegrityError) as tampered:
        read_checkpoint(path, "0" * 64)

    assert tampered.value.http_status == 409
    assert tampered.value.details["expected_sha256"] == "0" * 64
    assert tampered.value.details["found_sha256"] == sha256_of(path)


def test_a_checkpoint_that_is_not_there_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ResourceNotFoundError):
        read_checkpoint(tmp_path / "nowhere.json", "0" * 64)


@pytest.mark.parametrize(
    "content",
    [
        "{}",
        "not json",
        '{"format": "wsim-engine-checkpoint/9", "sim_time_s": 1.0}',
        f'{{"format": "{CHECKPOINT_FORMAT}"}}',
        f'{{"format": "{CHECKPOINT_FORMAT}", "sim_time_s": -1.0}}',
        f'{{"format": "{CHECKPOINT_FORMAT}", "sim_time_s": "12.0"}}',
    ],
)
def test_a_file_that_is_not_a_checkpoint_of_this_engine_is_refused(
    tmp_path: Path, content: str
) -> None:
    path = tmp_path / "cp.json"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(SchemaValidationError) as not_a_checkpoint:
        read_checkpoint(path, sha256_of(path))

    assert not_a_checkpoint.value.http_status == 400
