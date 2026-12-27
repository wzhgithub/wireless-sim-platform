"""``LenaContainerEngineAdapter``: the ``ns-3 + 5G-LENA`` engine behind the engine seam.

These are the Seam S2 tests of the second engine. Every one of them drives the adapter through
the frozen ``SimulationEngineAdapter`` and ``CheckpointableEngineAdapter`` protocols against a
real process, and holds the adapter to three promises: a run is the nine commands and nothing
else, a checkpoint can be mounted before the container starts, and an engine that is missing or
fails ends the run with the platform's own error instead of another engine's result.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    ApplyBoundary,
    ArtifactIntegrityError,
    BuildPlan,
    CapabilityMismatchError,
    EngineBackendKind,
    EngineExecutionError,
    EngineUnavailableError,
    ResourceNotFoundError,
    RunnerState,
    ScheduledKnobCommit,
    SchemaValidationError,
    SimulationRunOutput,
)
from wsim.contracts.twin import EngineBackendStatus
from wsim.engine_lena import (
    LenaBackendConfig,
    LenaContainerEngineAdapter,
    probe_lena_backend,
)
from wsim.engine_lena.backend import CONTAINER_IN_DIR, container_name
from wsim.engine_lena.results import CHECKPOINT_FILE, CHECKPOINT_FORMAT
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.runtime import SimulationRunner, run_simulation
from wsim.runtime.trace import (
    TraceEventSource,
    read_event_trace_parquet,
    read_packet_trace_parquet,
    trace_uri,
)
from wsim.store import SqliteArtifactStore

from .conftest import IMAGE_REF, DockerRig, StubRig, process_is_gone
from .support import (
    LENA_BASELINE_ID,
    LENA_CAPABILITY_API,
    NODE_A,
    packet_records,
    prb_entries,
    publish_outputs,
    single_link_plan,
    store_plan,
    store_plan_with_irs,
    trace_events,
)

SEED = 42
#: One second of virtual time between two progress frames of ``step_until``.
PROGRESS_INTERVAL_S = 1.0
#: A budget for a command that must time out. It bears on the hang alone: every command before
#: it has the patient default budget and the stub answers those at once.
HANG_BUDGET_S = 1.5

NINE_COMMANDS = [
    "hello",
    "capability",
    "prepare",
    "step_until",
    "snapshot",
    "apply_knob",
    "checkpoint",
    "collect",
    "shutdown",
]
CAPABILITY_SESSION = ["hello", "capability", "shutdown"]

#: Everything the frozen engine seam and its checkpoint seam ask of an engine.
SEAM_METHODS = (
    "capability_manifest",
    "engine_image_digest",
    "prepare",
    "step_until",
    "snapshot_views",
    "apply_knob_commit",
    "collect_results",
    "close",
    "save_checkpoint",
    "load_checkpoint",
)


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


@contextmanager
def adapter(config: LenaBackendConfig, **options: Any) -> Iterator[LenaContainerEngineAdapter]:
    """An adapter that is closed when the test ends, however it ends."""
    engine = LenaContainerEngineAdapter(config, **options)
    try:
        yield engine
    finally:
        engine.close()


def ir_paths(plan: BuildPlan, where: Path) -> dict[str, Path]:
    """The plan's IR files as the runner resolves them: by ``ir_id``, each where it was written."""
    return {
        artifact.ir_id: where / f"{artifact.kind.value}.parquet"
        for artifact in plan.materialized_irs
    }


def commit(knob_id: str = "radio.tx_power_dbm", value: object = 23.0) -> ScheduledKnobCommit:
    return ScheduledKnobCommit(
        apply_at_s=0.5,
        target_id=f"iface:{NODE_A}:rf0",
        knob_id=knob_id,
        value=value,
        apply_boundary=ApplyBoundary.NEXT_TX_BOUNDARY,
        dirty_graphs=(),
        source_instance_id="test-policy",
    )


def request_of(stub: StubRig, command: str) -> dict[str, Any]:
    """The request of ``command`` that the engine of the most recent run received."""
    session = stub.last_session_with(command)
    received = [request for request in stub.requests_of(session) if request["cmd"] == command]
    assert len(received) == 1  # one run sends each of its commands once
    return received[0]


def engines_started_for_a_run(stub: StubRig) -> set[int]:
    """The stub processes that were asked to assemble a run."""
    return {pid for pid in stub.pids() if "prepare" in stub.commands_of(pid)}


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wait_until_gone(pids: set[int], timeout_s: float = 10.0) -> bool:
    """Whether every process in ``pids`` has stopped existing within ``timeout_s``."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and not all(process_is_gone(pid) for pid in pids):
        time.sleep(0.05)
    return all(process_is_gone(pid) for pid in pids)


def reader_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name.startswith("wsim-lena-")]


def stored_trace(store: SqliteArtifactStore, manifest: Any, category: str) -> Path:
    digest = manifest.artifact_checksums[category]
    return store.verify_file_sha256(trace_uri(category, digest), digest)


def forbid_the_reference_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any use of the Python engine inside a test fail that test."""

    def never(*args: object, **kwargs: object) -> None:
        raise AssertionError("the run fell back to the Python engine")

    for method in ("prepare", "step_until", "collect_results"):
        monkeypatch.setattr(ReferenceDiscreteEventAdapter, method, never)


def docker_config(fake_docker: DockerRig, **overrides: Any) -> LenaBackendConfig:
    settings: dict[str, Any] = {
        "docker_path": fake_docker.executable,
        "timeout_s": 120.0,
        "terminate_grace_s": 0.5,
        "workspace_root": fake_docker.directory / "runs",
    }
    settings.update(overrides)
    return LenaBackendConfig.docker(IMAGE_REF, **settings)


# --------------------------------------------------------------------------
# The nine commands of one run
# --------------------------------------------------------------------------


def test_one_run_is_exactly_the_nine_commands_in_order(stub: StubRig, work_dir: Path) -> None:
    plan = single_link_plan()
    publish_outputs(stub.outputs, plan, SEED)
    progress: list[dict[str, Any]] = []
    threads_before = set(reader_threads())

    with adapter(stub.config(), on_progress=progress.append) as engine:
        assert engine.capability_manifest().engine_capability_api == LENA_CAPABILITY_API
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        engine.step_until(2.0)
        views = engine.snapshot_views([f"node:{NODE_A}"])
        engine.apply_knob_commit(commit())
        checkpoint_at, checkpoint_sha = engine.save_checkpoint(stub.directory / "cp.json")
        output = engine.collect_results()
        events = engine.collect_trace_events()
        allocations = engine.prb_allocations
        engine.close()

    sessions = {pid: stub.commands_of(pid) for pid in stub.pids()}
    run_session = next(pid for pid, commands in sessions.items() if "prepare" in commands)
    assert sessions[run_session] == NINE_COMMANDS
    assert [request["req_id"] for request in stub.requests_of(run_session)] == list(range(1, 10))
    # The manifest was read in a short session of its own, before the run's directory existed.
    others = [commands for pid, commands in sessions.items() if pid != run_session]
    assert others == [CAPABILITY_SESSION]

    # What the engine reported is what the platform holds.
    assert isinstance(output, SimulationRunOutput)
    assert output.packet_records == packet_records()
    assert events == trace_events()
    assert allocations == prb_entries()
    assert (checkpoint_at, checkpoint_sha) == (2.0, sha256_of(stub.directory / "cp.json"))
    view = views[f"node:{NODE_A}"]
    assert view.extra["neighbor_rsrp_dbm"] == {"gnb-1": -80.5, "gnb-2": -95.0}
    assert view.extra["prb_used"] == 4
    assert view.sim_time_s == 2.0
    assert [frame["sim_time_s"] for frame in progress] == [1.0]
    assert engine.state == "closed"

    # Nothing of the run is left behind.
    assert wait_until_gone(stub.pids())
    assert set(reader_threads()) <= threads_before


def test_the_engine_is_told_where_its_inputs_were_staged(stub: StubRig, work_dir: Path) -> None:
    plan = single_link_plan()

    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        run_directory = engine.workspace.root if engine.workspace else None

    assert run_directory is not None
    prepare = request_of(stub, "prepare")
    assert prepare["build_plan_path"] == f"{run_directory}/in/build_plan.json"
    assert "checkpoint_path" not in prepare  # a run that starts at its beginning resumes nothing
    assert [entry["ir_id"] for entry in prepare["ir_manifest"]["ir"]] == sorted(
        artifact.ir_id for artifact in plan.materialized_irs
    )
    for entry in prepare["ir_manifest"]["ir"]:
        artifact = next(item for item in plan.materialized_irs if item.ir_id == entry["ir_id"])
        assert entry["path"] == f"ir/{artifact.ir_id}.parquet"
        assert entry["artifact_sha256"] == artifact.artifact_sha256
        assert entry["kind"] == artifact.kind.value
    assert not (run_directory / "in" / "checkpoint.json").exists()


def test_progress_frames_reach_the_caller_while_virtual_time_advances(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    seen: list[float] = []
    with adapter(
        stub.config(), on_progress=lambda frame: seen.append(frame["sim_time_s"])
    ) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

        engine.step_until(2.0)

        assert seen == [1.0]
        assert engine.settled_time_s == 2.0


def test_advancing_to_an_instant_the_engine_has_already_reached_changes_nothing(
    stub: StubRig, work_dir: Path
) -> None:
    """The runner settles virtual time 0 before every run, and a resumed run starts later."""
    plan = single_link_plan()
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        engine.step_until(1.5)
        sent = len(stub.requests())

        engine.step_until(1.5)
        engine.step_until(0.0)

        assert len(stub.requests()) == sent
        assert engine.settled_time_s == 1.5


@pytest.mark.parametrize("target", [float("nan"), float("inf"), -1.0, True, "1.0", None])
def test_a_target_time_that_is_not_a_finite_non_negative_number_is_refused_unsent(
    stub: StubRig, work_dir: Path, target: object
) -> None:
    plan = single_link_plan()
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        sent = len(stub.requests())

        with pytest.raises(SchemaValidationError) as refused:
            engine.step_until(target)  # type: ignore[arg-type]

        assert refused.value.details["field"] == "target_time_s"
        assert len(stub.requests()) == sent
        assert engine.state == "prepared"


def test_an_unknown_knob_is_the_engine_s_refusal_and_ends_the_run(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

        with pytest.raises(CapabilityMismatchError) as refused:
            engine.apply_knob_commit(commit("no.such.knob"))

        assert refused.value.details["engine_error_code"] == "ENGINE_CAPABILITY_MISMATCH"
        assert refused.value.http_status == 422
        assert engine.state == "closed"  # nothing is asked of the engine after a refusal
    assert wait_until_gone(stub.pids())


def test_a_commit_that_is_not_a_scheduled_commit_is_refused_unsent(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        sent = len(stub.requests())

        with pytest.raises(SchemaValidationError):
            engine.apply_knob_commit({"knob_id": "radio.mcs"})  # type: ignore[arg-type]

        assert len(stub.requests()) == sent


def test_a_view_the_engine_did_not_report_is_the_engine_s_fault(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    stub.set_faults(
        {"on": "snapshot", "after": True, "action": "override", "fields": {"views": {}}}
    )
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

        with pytest.raises(EngineExecutionError) as absent:
            engine.snapshot_views([f"node:{NODE_A}"])

        assert absent.value.details["reason"] == "invalid_engine_output"


# --------------------------------------------------------------------------
# Checkpoints
# --------------------------------------------------------------------------


def checkpoint_at_one_second(stub: StubRig, work_dir: Path, plan: BuildPlan) -> Path:
    """Take a checkpoint at t = 1.0 s of a run of ``plan``; return where it was written."""
    target = stub.directory / "checkpoints" / "at-1s.json"
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        engine.step_until(1.0)

        assert engine.save_checkpoint(target) == (1.0, sha256_of(target))
    return target


def test_a_checkpoint_is_taken_through_the_engine_and_written_where_the_caller_asked(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    target = stub.directory / "checkpoints" / "at-1s.json"
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        engine.step_until(1.0)
        run_directory = engine.workspace.root if engine.workspace else None

        sim_time_s, digest = engine.save_checkpoint(target)

    assert run_directory is not None
    request = request_of(stub, "checkpoint")
    assert request["out_path"] == f"{run_directory}/out/{CHECKPOINT_FILE}"
    assert sim_time_s == 1.0
    assert digest == sha256_of(target)
    document = json.loads(target.read_text(encoding="utf-8"))
    assert document["format"] == CHECKPOINT_FORMAT
    assert document["sim_time_s"] == 1.0


def test_a_checkpoint_taken_before_prepare_is_mounted_and_the_run_starts_where_it_was_taken(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    checkpoint = checkpoint_at_one_second(stub, work_dir, plan)
    runs_before = engines_started_for_a_run(stub)

    with adapter(stub.config()) as resumed:
        assert resumed.load_checkpoint(checkpoint, sha256_of(checkpoint)) == 1.0
        assert engines_started_for_a_run(stub) == runs_before  # staging one starts no engine

        resumed.prepare(plan, ir_paths(plan, work_dir), SEED)
        run_directory = resumed.workspace.root if resumed.workspace else None

        prepare = request_of(stub, "prepare")
        assert prepare["checkpoint_path"] == f"{run_directory}/in/checkpoint.json"
        assert resumed.settled_time_s == 1.0
        assert resumed.snapshot_views([f"node:{NODE_A}"])[f"node:{NODE_A}"].sim_time_s == 1.0
        resumed.step_until(1.5)
        assert resumed.settled_time_s == 1.5
    assert run_directory is not None
    assert len(engines_started_for_a_run(stub)) == len(runs_before) + 1


def test_a_checkpoint_that_does_not_match_its_digest_is_refused_before_any_engine_is_started(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    checkpoint = checkpoint_at_one_second(stub, work_dir, plan)
    processes_before = len(stub.pids())

    with adapter(stub.config()) as engine:
        with pytest.raises(ArtifactIntegrityError) as tampered:
            engine.load_checkpoint(checkpoint, "0" * 64)

        assert tampered.value.http_status == 409
        assert tampered.value.details["expected_sha256"] == "0" * 64
        assert tampered.value.details["found_sha256"] == sha256_of(checkpoint)
        with pytest.raises(ResourceNotFoundError) as missing:
            engine.load_checkpoint(stub.directory / "nowhere.json", "0" * 64)
        assert missing.value.details["path"].endswith("nowhere.json")

    assert len(stub.pids()) == processes_before


def test_a_checkpoint_that_is_changed_after_it_was_accepted_is_refused_when_the_run_starts(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    checkpoint = checkpoint_at_one_second(stub, work_dir, plan)
    runs_before = engines_started_for_a_run(stub)

    with adapter(stub.config()) as engine:
        engine.load_checkpoint(checkpoint, sha256_of(checkpoint))
        with checkpoint.open("a", encoding="utf-8") as handle:
            handle.write(" ")

        with pytest.raises(ArtifactIntegrityError):
            engine.prepare(plan, ir_paths(plan, work_dir), SEED)

    # Refused while the run was staged, before an engine was started for it.
    assert engines_started_for_a_run(stub) == runs_before


def test_a_prepared_engine_takes_a_checkpoint_by_starting_its_run_again_from_it(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    target = stub.directory / "checkpoints" / "at-1s.json"
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        engine.step_until(1.0)
        _, digest = engine.save_checkpoint(target)
        first_run = stub.last_session_with("prepare")
        engine.step_until(2.0)

        assert engine.load_checkpoint(target, digest) == 1.0

        assert engine.settled_time_s == 1.0
        assert engine.snapshot_views([f"node:{NODE_A}"])[f"node:{NODE_A}"].sim_time_s == 1.0
        assert stub.last_session_with("prepare") != first_run  # another engine, not the same
    assert wait_until_gone(stub.pids())


def test_a_closed_engine_refuses_a_checkpoint(stub: StubRig, work_dir: Path) -> None:
    plan = single_link_plan()
    checkpoint = checkpoint_at_one_second(stub, work_dir, plan)
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
    assert engine.state == "closed"

    with pytest.raises(EngineExecutionError) as closed:
        engine.load_checkpoint(checkpoint, sha256_of(checkpoint))

    assert closed.value.details["reason"] == "closed"


# --------------------------------------------------------------------------
# An engine that is missing, fails or misbehaves
# --------------------------------------------------------------------------


def test_an_engine_that_is_not_installed_cannot_be_prepared_and_no_other_engine_runs(
    stub: StubRig, tmp_path: Path, work_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    forbid_the_reference_engine(monkeypatch)
    plan = single_link_plan()
    config = LenaBackendConfig.binary(tmp_path / "nowhere" / "wsim-lena-runner")

    with adapter(config) as engine:
        with pytest.raises(EngineUnavailableError) as absent:
            engine.capability_manifest()

        assert absent.value.http_status == 503
        assert absent.value.details["reason"] == "binary_not_found"
        with pytest.raises(EngineUnavailableError) as not_prepared:
            engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        assert not_prepared.value.details["reason"] == "binary_not_found"
    assert stub.requests() == []


def test_an_engine_whose_manifest_cannot_be_read_in_the_protocol_s_form_runs_nothing(
    stub: StubRig, tmp_path: Path, work_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The runner before its repair answered ``capability`` with the manifest's own members in
    place of the answer (ADR-0016). A run is checked against the manifest, so an engine whose
    manifest cannot be read assembles none: the refusal names what the engine sent."""
    forbid_the_reference_engine(monkeypatch)
    plan = single_link_plan()
    stub.set_faults(
        {"on": "capability", "after": True, "action": "unfold_member", "member": "manifest"}
    )

    with adapter(stub.config()) as engine:
        with pytest.raises(EngineExecutionError) as bare:
            engine.capability_manifest()

        assert bare.value.http_status == 500
        assert bare.value.details["violation"] == "manifest_not_nested"
        with pytest.raises(EngineExecutionError) as not_prepared:
            engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        assert not_prepared.value.details["violation"] == "manifest_not_nested"

    assert "prepare" not in stub.commands()  # no run was assembled on an unchecked engine
    assert wait_until_gone(stub.pids())


def test_a_run_whose_engine_is_missing_fails_through_the_runner_without_falling_back(
    stub: StubRig,
    tmp_path: Path,
    store: SqliteArtifactStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forbid_the_reference_engine(monkeypatch)
    plan = store_plan(single_link_plan(), store)
    config = LenaBackendConfig.binary(tmp_path / "nowhere" / "wsim-lena-runner")
    runner = SimulationRunner()

    with pytest.raises(EngineUnavailableError) as absent:
        runner(plan, LenaContainerEngineAdapter(config), store)

    assert absent.value.http_status == 503
    assert runner.history[-1] is RunnerState.VALIDATION_FAILED
    assert store.list_runs() == []


def test_a_crashing_engine_fails_the_run_through_the_runner_without_falling_back(
    stub: StubRig, work_dir: Path, store: SqliteArtifactStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    forbid_the_reference_engine(monkeypatch)
    plan = store_plan(single_link_plan(), store)
    stub.set_faults({"on": "step_until", "action": "crash", "code": 9, "stderr_bytes": 300_000})

    with pytest.raises(EngineExecutionError) as crashed:
        run_simulation(plan, LenaContainerEngineAdapter(stub.config()), store)

    assert crashed.value.details["reason"] == "engine_exited"
    assert crashed.value.details["exit_code"] == 9
    assert len(crashed.value.details["stderr"]) == 64 * 1024  # bounded, however much it wrote
    assert crashed.value.details["stderr"] == "E" * (64 * 1024)
    assert [run.runner_state for run in store.list_runs()] == [RunnerState.RUN_FAILED]
    assert wait_until_gone(stub.pids())


def test_a_run_one_of_whose_input_files_was_changed_is_refused_before_any_engine_is_started(
    stub: StubRig, work_dir: Path, store: SqliteArtifactStore
) -> None:
    plan = store_plan_with_irs(store, single_link_plan(), work_dir)
    files = {
        artifact.ir_id: store.verify_file_sha256(artifact.uri, artifact.artifact_sha256)
        for artifact in plan.materialized_irs
    }
    first = sorted(files)[0]
    changed = work_dir / "changed.parquet"
    changed.write_bytes(files[first].read_bytes() + b"changed after the plan recorded it")
    engines_before = len(stub.pids())

    engine = LenaContainerEngineAdapter(stub.config())
    try:
        with pytest.raises(ArtifactIntegrityError) as corrupt:
            engine.prepare(plan, {**files, first: changed}, SEED)

        assert corrupt.value.details["ir_id"] == first
        assert len(stub.pids()) == engines_before  # not even the session that reads the manifest
        assert engine.state == "new"  # nothing was started, so the adapter may still be prepared
    finally:
        engine.close()


def test_a_command_that_times_out_ends_the_run_and_leaves_nothing_behind(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    stub.set_faults({"on": "step_until", "action": "hang"})
    run_directory: Path | None = None

    with adapter(stub.config(command_timeouts={"step_until": HANG_BUDGET_S})) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        if engine.workspace is not None:
            run_directory = engine.workspace.root

        with pytest.raises(EngineExecutionError) as timed_out:
            engine.step_until(1.0)

        assert timed_out.value.details["reason"] == "timeout"
        assert timed_out.value.http_status == 500
        assert timed_out.value.details["command"] == "step_until"
        assert engine.state == "closed"
        assert engine.workspace is None
    assert run_directory is not None and not run_directory.exists()
    assert wait_until_gone(stub.pids())


@pytest.mark.parametrize(
    ("fault", "violation"),
    [
        ({"action": "malformed_json"}, "not_json"),
        ({"action": "non_utf8"}, "not_utf8"),
        ({"after": True, "action": "wrong_req_id"}, "req_id_mismatch"),
        ({"after": True, "action": "no_ok"}, "no_ok_member"),
    ],
)
def test_a_frame_that_breaks_the_protocol_ends_the_run(
    stub: StubRig, work_dir: Path, fault: dict[str, Any], violation: str
) -> None:
    plan = single_link_plan()
    stub.set_faults({"on": "snapshot", **fault})
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

        with pytest.raises(EngineExecutionError) as broken:
            engine.snapshot_views([f"node:{NODE_A}"])

        assert broken.value.details["reason"] == "protocol_violation"
        assert broken.value.details["violation"] == violation
    assert wait_until_gone(stub.pids())


@pytest.mark.parametrize("fields", [{"protocol_version": "1.0"}, {"seed": 43}])
def test_an_engine_of_another_protocol_or_another_run_is_not_prepared(
    stub: StubRig, work_dir: Path, fields: dict[str, Any]
) -> None:
    plan = single_link_plan()
    stub.set_faults({"on": "hello", "after": True, "action": "override", "fields": fields})

    with pytest.raises(EngineExecutionError) as wrong, adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

    assert wrong.value.details["reason"] == "protocol_violation"
    assert wait_until_gone(stub.pids())


@pytest.mark.parametrize("reported", ["/etc/passwd", "../../escape.parquet"])
def test_an_output_reported_outside_the_output_directory_is_refused(
    stub: StubRig, work_dir: Path, reported: str
) -> None:
    plan = single_link_plan()
    publish_outputs(stub.outputs, plan, SEED)
    stub.set_faults(
        {
            "on": "collect",
            "after": True,
            "action": "override",
            "fields": {"packet_trace_path": reported},
        }
    )
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

        with pytest.raises(EngineExecutionError) as unsafe:
            engine.collect_results()

        assert unsafe.value.details["reason"] == "unsafe_output_path"
    assert wait_until_gone(stub.pids())


def test_an_output_that_no_longer_matches_its_digest_is_not_a_result(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    publish_outputs(stub.outputs, plan, SEED)
    stub.set_faults(
        {"on": "collect", "after": True, "action": "tamper_output", "file": "event_trace.parquet"}
    )
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

        with pytest.raises(ArtifactIntegrityError) as corrupt:
            engine.collect_results()

        assert corrupt.value.http_status == 409
        assert corrupt.value.details["path"] == "event_trace.parquet"
        assert engine.state == "closed"
    assert wait_until_gone(stub.pids())


def test_after_a_failure_nothing_more_is_asked_of_the_engine(stub: StubRig, work_dir: Path) -> None:
    plan = single_link_plan()
    stub.set_faults({"on": "prepare", "action": "hang"})
    with adapter(stub.config(command_timeouts={"prepare": HANG_BUDGET_S})) as engine:
        with pytest.raises(EngineExecutionError):
            engine.prepare(plan, ir_paths(plan, work_dir), SEED)

        with pytest.raises(EngineExecutionError) as closed:
            engine.step_until(1.0)

        assert closed.value.details["reason"] == "closed"
        assert engine.collect_trace_events() == ()


@pytest.mark.parametrize("method", ["prepare", "step_until", "snapshot_views", "collect_results"])
def test_an_adapter_holds_one_run_and_is_not_used_again_after_it_ends(
    stub: StubRig, work_dir: Path, method: str
) -> None:
    plan = single_link_plan()
    publish_outputs(stub.outputs, plan, SEED)
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        engine.collect_results()
        engine.close()
        calls: dict[str, Callable[[], object]] = {
            "prepare": lambda: engine.prepare(plan, ir_paths(plan, work_dir), SEED),
            "step_until": lambda: engine.step_until(1.0),
            "snapshot_views": lambda: engine.snapshot_views([f"node:{NODE_A}"]),
            "collect_results": engine.collect_results,
        }

        with pytest.raises(EngineExecutionError) as closed:
            calls[method]()

        assert closed.value.details["reason"] == "closed"


def test_an_adapter_that_holds_no_run_yet_refuses_to_run_one(stub: StubRig) -> None:
    with adapter(stub.config()) as engine:
        for call in (lambda: engine.step_until(1.0), engine.collect_results):
            with pytest.raises(EngineExecutionError) as not_prepared:
                call()
            assert not_prepared.value.details["reason"] == "not_prepared"


def test_an_adapter_that_is_prepared_twice_refuses_the_second_run(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

        with pytest.raises(EngineExecutionError) as twice:
            engine.prepare(plan, ir_paths(plan, work_dir), SEED)

        assert twice.value.details["reason"] == "already_prepared"
        assert engine.state == "prepared"  # the first run is untouched


# --------------------------------------------------------------------------
# Through the runner
# --------------------------------------------------------------------------


def test_the_runner_archives_a_run_of_the_container_engine(
    stub: StubRig, work_dir: Path, store: SqliteArtifactStore
) -> None:
    plan = store_plan_with_irs(store, single_link_plan(), work_dir)
    publish_outputs(stub.outputs, plan, SEED)
    threads_before = set(reader_threads())

    manifest = run_simulation(plan, LenaContainerEngineAdapter(stub.config()), store)

    assert manifest.runner_state is RunnerState.SUCCEEDED
    assert manifest.termination_reason == "completed"
    assert manifest.ns3_baseline_id == LENA_BASELINE_ID
    assert manifest.engine_capability_api == LENA_CAPABILITY_API
    assert manifest.build_plan_digest == plan.build_plan_digest
    assert manifest.base_seed == SEED
    assert manifest.engine_image_digest == "sha256:" + sha256_of(stub.binary)
    assert set(manifest.artifact_checksums) == {"packet_trace", "event_trace"}
    assert read_packet_trace_parquet(stored_trace(store, manifest, "packet_trace")) == (
        packet_records()
    )
    assert read_event_trace_parquet(stored_trace(store, manifest, "event_trace")) == trace_events()
    assert manifest.metrics_summary.total_hop_transmissions == len(packet_records())
    assert store.get_run_manifest(manifest.run_id) == manifest
    assert [run.run_id for run in store.list_runs()] == [manifest.run_id]
    assert set(reader_threads()) <= threads_before
    assert wait_until_gone(stub.pids())


def test_a_control_hook_decides_at_settled_instants_on_the_container_engine(
    stub: StubRig, work_dir: Path, store: SqliteArtifactStore
) -> None:
    """The runner's tick-batched loop: settle, let the policy observe, hand over its commits."""
    plan = store_plan(single_link_plan(), store)
    publish_outputs(stub.outputs, plan, SEED)
    observed: list[float] = []

    class Policy:
        def next_decision_time(self, after_s: float, duration_s: float) -> float | None:
            return 0.5 if after_s < 0.5 else None

        def execute_decision_point(
            self, sim_time_s: float, engine: Any, *args: Any, **kwargs: Any
        ) -> list[ScheduledKnobCommit]:
            observed.append(engine.snapshot_views([f"node:{NODE_A}"])[f"node:{NODE_A}"].sim_time_s)
            return [commit()]

        def replay_entries(self) -> list[Any]:
            return []

        def close(self) -> None:
            pass

    manifest = run_simulation(
        plan,
        LenaContainerEngineAdapter(stub.config()),
        store,
        control_hook=Policy(),
    )

    assert observed == [0.5]
    assert manifest.metrics_summary.control_decisions_count == 1
    applied = [request for request in stub.requests() if request["cmd"] == "apply_knob"]
    assert [request["commit"]["knob_id"] for request in applied] == ["radio.tx_power_dbm"]


def test_the_adapter_is_reachable_through_both_of_its_seams(stub: StubRig) -> None:
    engine = LenaContainerEngineAdapter(stub.config())
    try:
        # The frozen seam is a plain Protocol, so it is checked by what it asks of an engine.
        for method in SEAM_METHODS:
            assert callable(getattr(engine, method)), method
        assert isinstance(engine, TraceEventSource)
        assert engine.engine_backend is EngineBackendKind.NS3_5G_LENA
        assert engine.state == "new"
        assert engine.engine_image_digest() == "sha256:" + sha256_of(stub.binary)
    finally:
        engine.close()


def test_an_adapter_is_closed_when_the_caller_s_own_run_fails(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    with (
        pytest.raises(RuntimeError, match="the caller's own failure"),
        adapter(stub.config()) as engine,
    ):
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        raise RuntimeError("the caller's own failure")

    assert engine.state == "closed"
    assert wait_until_gone(stub.pids())


def test_many_runs_at_once_each_get_their_own_engine_and_leave_nothing_behind(
    stub: StubRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    publish_outputs(stub.outputs, plan, SEED)
    threads_before = set(reader_threads())
    outcomes: dict[int, int | BaseException] = {}
    lock = threading.Lock()

    def run(index: int) -> None:
        outcome: int | BaseException
        try:
            with adapter(stub.config()) as engine:
                engine.prepare(plan, ir_paths(plan, work_dir), SEED)
                engine.step_until(1.0)
                outcome = len(engine.collect_results().packet_records)
        except BaseException as error:  # reported in the test's own thread
            outcome = error
        with lock:
            outcomes[index] = outcome

    workers = [threading.Thread(target=run, args=(index,)) for index in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=120)

    assert all(not worker.is_alive() for worker in workers)
    assert outcomes == {index: len(packet_records()) for index in range(4)}
    assert set(reader_threads()) <= threads_before
    assert wait_until_gone(stub.pids())


# --------------------------------------------------------------------------
# Docker mode
# --------------------------------------------------------------------------


def test_in_docker_mode_the_run_is_made_inside_the_locked_down_container(
    stub: StubRig, fake_docker: DockerRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    publish_outputs(stub.outputs, plan, SEED)
    threads_before = set(reader_threads())

    with adapter(docker_config(fake_docker)) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        engine.step_until(2.0)
        engine.collect_results()
        run_id = engine.run_id
        engine.close()

    started = fake_docker.invocations("run")
    assert len(started) == 2  # one container for the manifest, one for the run
    for invocation in started:
        assert invocation["image"] == IMAGE_REF
        assert invocation["engine_arguments"][:4] == ["--serve", "--work-dir", "/work", "--seed"]
        assert invocation["mounts"]["/work/in"].endswith("/in")
        assert invocation["mounts"]["/work/out"].endswith("/out")
    assert started[0]["engine_arguments"][4:] == ["0"]  # the manifest session runs no plan
    assert started[-1]["engine_arguments"][4:] == [str(SEED)]
    assert run_id is not None
    assert started[-1]["name"] == container_name(run_id)
    assert fake_docker.invocations("rm") == []  # each container ended when it was asked to
    prepare = request_of(stub, "prepare")
    assert prepare["build_plan_path"] == f"{CONTAINER_IN_DIR}/build_plan.json"
    assert set(reader_threads()) <= threads_before
    assert wait_until_gone(stub.pids())


def test_a_container_whose_image_is_not_on_the_host_cannot_be_prepared(
    stub: StubRig, fake_docker: DockerRig, work_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WSIM_FAKE_DOCKER_IMAGE", "missing")
    plan = single_link_plan()

    with (
        pytest.raises(EngineUnavailableError) as absent,
        adapter(docker_config(fake_docker)) as engine,
    ):
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

    assert absent.value.details["reason"] == "docker_image_not_found"
    assert absent.value.http_status == 503
    assert fake_docker.invocations("run") == []  # nothing starts for an image that is not there
    assert stub.requests() == []


def test_a_host_without_a_docker_client_cannot_run_the_container_engine(
    stub: StubRig, tmp_path: Path, work_dir: Path
) -> None:
    plan = single_link_plan()
    config = LenaBackendConfig.docker(IMAGE_REF, docker_path=tmp_path / "nowhere" / "docker")

    with pytest.raises(EngineUnavailableError) as absent, adapter(config) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)

    assert absent.value.details["reason"] == "docker_not_found"


def test_in_docker_mode_a_crashed_engine_is_reported_with_what_it_wrote(
    stub: StubRig, fake_docker: DockerRig, work_dir: Path
) -> None:
    plan = single_link_plan()
    stub.set_faults({"on": "step_until", "action": "crash", "code": 7, "stderr_bytes": 200_000})

    with (
        pytest.raises(EngineExecutionError) as died,
        adapter(docker_config(fake_docker)) as engine,
    ):
        engine.prepare(plan, ir_paths(plan, work_dir), SEED)
        engine.step_until(1.0)

    assert died.value.details["reason"] == "engine_exited"
    assert died.value.details["exit_code"] == 7
    assert fake_docker.removed_containers()  # the container is removed by name
    assert wait_until_gone(stub.pids())


# --------------------------------------------------------------------------
# What the probe says about this host
# --------------------------------------------------------------------------


def test_the_probe_starts_the_engine_once_to_see_whether_it_answers(stub: StubRig) -> None:
    processes_before = len(stub.pids())

    status = probe_lena_backend(stub.config())

    assert isinstance(status, EngineBackendStatus)
    assert (status.available, status.reason) == (True, "available")
    assert status.backend is EngineBackendKind.NS3_5G_LENA
    assert status.engine_capability_api == LENA_CAPABILITY_API
    assert status.image_digest == "sha256:" + sha256_of(stub.binary)
    assert len(stub.pids()) == processes_before + 1
    assert stub.commands_of(stub.last_session_with("capability")) == CAPABILITY_SESSION
    assert wait_until_gone(stub.pids())


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ({"on": "capability", "action": "hang"}, "timeout"),
        (
            {
                "on": "hello",
                "after": True,
                "action": "override",
                "fields": {"protocol_version": "1.0"},
            },
            "protocol_violation",
        ),
        ({"on": "hello", "action": "crash", "code": 2}, "engine_exited"),
    ],
)
def test_the_probe_reports_an_engine_that_does_not_answer_as_unavailable(
    stub: StubRig, fault: dict[str, Any], reason: str
) -> None:
    stub.set_faults(fault)
    config = stub.config(command_timeouts={"capability": HANG_BUDGET_S, "hello": HANG_BUDGET_S})

    status = probe_lena_backend(config)

    assert (status.available, status.reason) == (False, reason)
    assert status.engine_capability_api is None
    assert wait_until_gone(stub.pids())


def test_the_runner_s_lifecycle_is_walked_on_the_container_engine(
    stub: StubRig, work_dir: Path, store: SqliteArtifactStore
) -> None:
    plan = store_plan(single_link_plan(), store)
    publish_outputs(stub.outputs, plan, SEED)
    runner = SimulationRunner()

    manifest = runner(plan, LenaContainerEngineAdapter(stub.config()), store)

    assert runner.history == (
        RunnerState.CREATED,
        RunnerState.VALIDATING,
        RunnerState.BUILDING_SCENARIO,
        RunnerState.READY,
        RunnerState.RUNNING,
        RunnerState.FINALIZING,
        RunnerState.SUCCEEDED,
    )
    assert manifest.runner_state is RunnerState.SUCCEEDED


def test_in_docker_mode_a_run_that_exceeds_its_deadline_ends_with_its_container_removed(
    stub: StubRig, fake_docker: DockerRig, work_dir: Path
) -> None:
    stub.set_faults({"on": "step_until", "action": "hang", "ignore_sigterm": True})
    config = docker_config(fake_docker, command_timeouts={"step_until": HANG_BUDGET_S})

    with pytest.raises(EngineExecutionError) as timed_out, adapter(config) as engine:
        engine.prepare(plan := single_link_plan(), ir_paths(plan, work_dir), SEED)
        assert engine.workspace is not None
        run_directory = engine.workspace.root
        run_id = engine.run_id

        engine.step_until(1.0)

    assert timed_out.value.http_status == 500
    assert timed_out.value.details["reason"] == "timeout"
    assert timed_out.value.details["command"] == "step_until"
    assert run_id is not None
    # The run's container is removed by name; the container of the manifest session ended when
    # it was asked to, and nothing had to remove it.
    assert fake_docker.removed_containers() == [container_name(run_id)]
    assert not run_directory.exists()
    assert engine.workspace is None
    assert wait_until_gone(stub.pids())


def test_in_docker_mode_a_container_that_cannot_be_removed_is_said_so(
    stub: StubRig, fake_docker: DockerRig, work_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When the Docker daemon is gone, the run fails and the error says the container may live."""
    from . import fake_docker as fake_docker_client

    monkeypatch.setenv(fake_docker_client.ENV_REMOVAL, "daemon_down")
    stub.set_faults({"on": "step_until", "action": "hang", "ignore_sigterm": True})
    config = docker_config(fake_docker, command_timeouts={"step_until": HANG_BUDGET_S})
    engines = set(stub.pids())

    with pytest.raises(EngineExecutionError) as timed_out, adapter(config) as engine:
        engine.prepare(single_link_plan(), ir_paths(single_link_plan(), work_dir), SEED)
        engines |= stub.pids()
        engine.step_until(1.0)

    assert timed_out.value.details["reason"] == "timeout"
    notes = getattr(timed_out.value, "__notes__", [])
    assert any("could not be cleaned up" in note for note in notes)
    for pid in engines:  # the container the fake daemon could not remove is removed here
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def test_a_seed_of_the_whole_unsigned_range_of_64_bits_reaches_the_engine_and_comes_back(
    stub: StubRig, work_dir: Path
) -> None:
    largest = 2**64 - 1
    plan = single_link_plan()
    publish_outputs(stub.outputs, plan, largest)

    with adapter(stub.config()) as engine:
        engine.prepare(plan, ir_paths(plan, work_dir), largest)
        # The greeting of the run's own engine: the session that reads the manifest greets with
        # the seed 0, as it runs no plan.
        run_session = stub.last_session_with("prepare")
        greeting = next(
            request for request in stub.requests_of(run_session) if request["cmd"] == "hello"
        )
        output = engine.collect_results()

    assert greeting["seed"] == largest  # written to the engine without loss
    assert len(output.packet_records) == 6  # and the result belongs to the run with that seed


@pytest.mark.parametrize("seed", [2**64, -1, 1.5, True])
def test_a_seed_that_is_not_a_64_bit_unsigned_integer_is_refused_before_any_engine_is_started(
    stub: StubRig, work_dir: Path, seed: object
) -> None:
    engines_before = len(stub.pids())

    with pytest.raises(SchemaValidationError) as refused, adapter(stub.config()) as engine:
        engine.prepare(single_link_plan(), {}, seed)  # type: ignore[arg-type]

    assert refused.value.details["field"] == "seed"
    assert len(stub.pids()) == engines_before
