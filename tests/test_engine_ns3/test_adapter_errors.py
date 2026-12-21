"""The error boundaries of ``Ns3EngineAdapter``: what the platform sees when an engine fails.

Every failure here is produced by a real process — the executable engine stub, configured to
fail in one specific way — and observed through the adapter. The rule the matrix checks is:

* input that is malformed raises ``SchemaValidationError`` (400);
* an engine that is missing, fails, hangs, dies or breaks the protocol raises
  ``EngineExecutionError`` (500), and is never left running;
* a tampered trace raises ``ArtifactIntegrityError`` (409).

Whatever happens, a later call on the same adapter fails in an orderly way and ``close()``
leaves nothing behind.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    ArtifactIntegrityError,
    EngineExecutionError,
    SchemaValidationError,
    SimulationRunOutput,
    WsimError,
)
from wsim.engine_ns3 import Ns3BackendConfig, Ns3EngineAdapter
from wsim.engine_ns3.manifest import BUNDLED_MANIFEST_PATH

from . import support

GRACE_S = 0.3
TIMEOUT_S = 1.5


def adapter_for(tmp_path: Path, **overrides: Any) -> Ns3EngineAdapter:
    """An adapter for a stub installed in ``tmp_path``; its behaviour is the stub config file."""
    program = support.install_stub(tmp_path)  # the behaviour set by `configure` stays as it is
    if not (tmp_path / support.STUB_CONFIG_NAME).exists():
        support.stub_config_file(tmp_path, None)
    settings: dict[str, Any] = {
        "timeout_s": 60.0,
        "terminate_grace_s": GRACE_S,
        "workspace_root": tmp_path,
    }
    if "timeout_s" in overrides and "manifest_path" not in overrides:
        # A short budget is meant for the run, not for starting the engine to ask it for a
        # manifest first: on a loaded machine that alone could exceed it. The manifest is
        # supplied instead, so the budget bears on exactly what the test is about.
        settings["manifest_path"] = BUNDLED_MANIFEST_PATH
    return Ns3EngineAdapter(Ns3BackendConfig.binary(program, **{**settings, **overrides}))


def configure(tmp_path: Path, **behaviour: Any) -> None:
    """Change what the stub does the next time it starts."""
    support.stub_config_file(tmp_path, behaviour)


def prepared(tmp_path: Path, **overrides: Any) -> Ns3EngineAdapter:
    adapter = adapter_for(tmp_path, **overrides)
    adapter.prepare(support.compiled_plan(), {}, 42)
    return adapter


def pid_of(tmp_path: Path) -> int:
    return int((tmp_path / "pids").read_text(encoding="utf-8").splitlines()[-1])


def wait_until_gone(pid: int, seconds: float = 15.0) -> None:
    """Assert a process has ended, giving a loaded machine time to reap it."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            return
        time.sleep(0.05)
    raise AssertionError(f"the engine process {pid} is still running")


def assert_no_run_directory_left(tmp_path: Path) -> None:
    assert list(tmp_path.glob("wsim-ns3-run-*")) == []


# --------------------------------------------------------------------------
# starting the engine
# --------------------------------------------------------------------------


def test_a_missing_engine_program_is_an_engine_error(tmp_path: Path) -> None:
    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(tmp_path / "nope" / "wsim_engine"))
    with pytest.raises(EngineExecutionError) as missing:
        adapter.prepare(support.compiled_plan(), {}, 42)
    assert missing.value.http_status == 500
    assert missing.value.error_code == "ENGINE_EXECUTION_ERROR"
    assert missing.value.details["reason"] == "engine_not_found"
    assert missing.value.details["argv"][0].endswith("wsim_engine")
    assert "wsim_engine" in missing.value.message
    assert adapter.workspace is None
    assert_no_run_directory_left(tmp_path)


def test_a_program_without_execute_permission_is_an_engine_error(tmp_path: Path) -> None:
    program = tmp_path / "wsim_engine"
    program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")  # a file, not an executable
    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(program))
    with pytest.raises(EngineExecutionError) as unusable:
        adapter.capability_manifest()
    assert unusable.value.details["reason"] == "engine_not_executable"
    assert unusable.value.http_status == 500


def test_an_engine_that_fails_at_startup_reports_its_exit_code_and_stderr(
    tmp_path: Path,
) -> None:
    configure(
        tmp_path,
        startup={
            "exit_code": 4,
            "stderr": "wsim_engine: libns3.43-core.so: cannot open shared object",
        },
    )
    adapter = adapter_for(tmp_path, manifest_path=BUNDLED_MANIFEST_PATH)
    with pytest.raises(EngineExecutionError) as failed:
        adapter.prepare(support.compiled_plan(), {}, 42)
    assert failed.value.http_status == 500
    assert failed.value.error_code == "ENGINE_EXECUTION_ERROR"
    assert failed.value.details["reason"] == "engine_exited"
    assert failed.value.details["exit_code"] == 4
    assert failed.value.details["command"] == "<greeting>"
    assert "libns3.43-core.so" in failed.value.details["stderr"]
    assert "exit code 4" in failed.value.message
    assert adapter.workspace is None
    assert_no_run_directory_left(tmp_path)


def test_the_same_startup_failure_is_reported_when_the_manifest_is_discovered(
    tmp_path: Path,
) -> None:
    """Before a run the engine is asked for its manifest; a startup failure surfaces there too."""
    configure(tmp_path, startup={"exit_code": 4, "stderr": "libns3.43-core.so: cannot open"})
    with pytest.raises(EngineExecutionError) as failed:
        adapter_for(tmp_path).capability_manifest()
    assert failed.value.details["reason"] == "engine_exited"
    assert failed.value.details["command"] == "--export-manifest"
    assert failed.value.details["exit_code"] == 4
    assert "libns3.43-core.so" in failed.value.details["stderr"]


def test_stderr_is_reported_as_a_bounded_excerpt(tmp_path: Path) -> None:
    configure(tmp_path, startup={"exit_code": 1, "stderr": "x" * 500_000})
    with pytest.raises(EngineExecutionError) as failed:
        adapter_for(tmp_path).capability_manifest()
    excerpt = failed.value.details["stderr"]
    assert 0 < len(excerpt) <= 4000
    assert set(excerpt.strip()) == {"x"}  # the tail of the output is what is kept


def test_a_malformed_manifest_is_a_schema_error_not_an_engine_failure(
    tmp_path: Path,
) -> None:
    """The engine ran fine and printed something that is not a manifest: that is a 400."""
    configure(tmp_path, manifest_stdout="garbage")
    adapter = adapter_for(tmp_path)
    with pytest.raises(SchemaValidationError) as invalid:
        adapter.capability_manifest()
    assert invalid.value.http_status == 400
    assert invalid.value.details["stdout"].strip() == "this is not a manifest"


def test_an_engine_that_prints_a_defective_manifest_is_a_schema_error(tmp_path: Path) -> None:
    document = json.loads(BUNDLED_MANIFEST_PATH.read_text(encoding="utf-8"))
    document["cpu_arch"] = "linux/mips"
    defective = tmp_path / "defective.json"
    defective.write_text(json.dumps(document), encoding="utf-8")
    configure(tmp_path, manifest_path=str(defective))
    with pytest.raises(SchemaValidationError):
        adapter_for(tmp_path).capability_manifest()


def test_an_engine_that_never_greets_is_timed_out_and_may_be_prepared_again(
    tmp_path: Path,
) -> None:
    configure(tmp_path, startup={"sleep_s": 60.0}, record_pid_to=str(tmp_path / "pids"))
    with pytest.raises(EngineExecutionError) as slow:
        adapter_for(tmp_path, timeout_s=TIMEOUT_S).prepare(support.compiled_plan(), {}, 42)
    assert slow.value.details["reason"] == "timeout"
    assert slow.value.details["command"] == "<greeting>"
    wait_until_gone(pid_of(tmp_path))
    assert_no_run_directory_left(tmp_path)
    # The adapter was left as it was before the failed prepare: a working engine can be run.
    configure(tmp_path)
    adapter = adapter_for(tmp_path)
    adapter.prepare(support.compiled_plan(), {}, 42)
    adapter.step_until(0.2)
    assert adapter.collect_results().termination_reason == "completed"
    adapter.close()


def test_a_greeting_that_is_not_a_ready_event_breaks_the_protocol(tmp_path: Path) -> None:
    configure(tmp_path, greeting={"event": "loading"})
    with pytest.raises(EngineExecutionError) as broken:
        adapter_for(tmp_path).prepare(support.compiled_plan(), {}, 42)
    assert broken.value.details["reason"] == "protocol_violation"
    assert_no_run_directory_left(tmp_path)


# --------------------------------------------------------------------------
# while the engine runs
# --------------------------------------------------------------------------


def test_an_engine_that_dies_mid_run_reports_its_exit_code_and_stderr(tmp_path: Path) -> None:
    configure(
        tmp_path,
        crash_on={
            "command": "step_until",
            "exit_code": 7,
            "stderr": "segmentation fault in SpectrumChannel",
        },
    )
    adapter = prepared(tmp_path)
    with pytest.raises(EngineExecutionError) as died:
        adapter.step_until(0.1)
    assert died.value.http_status == 500
    assert died.value.details["reason"] == "engine_exited"
    assert died.value.details["exit_code"] == 7
    assert "SpectrumChannel" in died.value.details["stderr"]
    assert died.value.details["command"] == "step_until"
    # The run is over: later calls say so instead of talking to a dead process.
    for later in (
        lambda: adapter.step_until(0.2),
        lambda: adapter.collect_results(),
        lambda: adapter.snapshot_views(["node:a"]),
        lambda: adapter.apply_knob_commit(support.tx_power_commit()),
    ):
        with pytest.raises(EngineExecutionError) as ended:
            later()
        assert ended.value.details["reason"] == "engine_not_running"
    adapter.close()
    assert adapter.workspace is None
    assert_no_run_directory_left(tmp_path)


def test_an_engine_that_stops_answering_is_terminated_by_the_adapter(tmp_path: Path) -> None:
    configure(tmp_path, step={"sleep_s": 60.0}, record_pid_to=str(tmp_path / "pids"))
    adapter = prepared(tmp_path, timeout_s=TIMEOUT_S)
    engine_pid = pid_of(tmp_path)
    started = time.monotonic()
    with pytest.raises(EngineExecutionError) as timed_out:
        adapter.step_until(0.1)
    assert timed_out.value.details["reason"] == "timeout"
    assert timed_out.value.details["timeout_s"] == TIMEOUT_S
    assert "step_until" in timed_out.value.message
    # The engine was stopped as soon as the budget was spent — not a grace period later.
    wait_until_gone(engine_pid, seconds=GRACE_S + 15.0)
    assert time.monotonic() - started < TIMEOUT_S + 5.0
    with pytest.raises(EngineExecutionError) as ended:
        adapter.collect_results()
    assert ended.value.details["reason"] == "engine_not_running"
    adapter.close()
    assert_no_run_directory_left(tmp_path)


def test_an_engine_that_ignores_termination_is_killed(tmp_path: Path) -> None:
    configure(
        tmp_path, step={"sleep_s": 60.0}, ignore_sigterm=True, record_pid_to=str(tmp_path / "pids")
    )
    adapter = prepared(tmp_path, timeout_s=TIMEOUT_S)
    engine_pid = pid_of(tmp_path)
    with pytest.raises(EngineExecutionError) as timed_out:
        adapter.step_until(0.1)
    assert timed_out.value.details["reason"] == "timeout"
    wait_until_gone(engine_pid)
    adapter.close()


def test_diagnostics_on_stderr_do_not_disturb_the_protocol(tmp_path: Path) -> None:
    """A chatty engine writes progress to stderr; commands are still answered on stdout."""
    configure(tmp_path, startup={"stderr": "wsim_engine: loading plan\n" * 50})
    adapter = prepared(tmp_path)
    adapter.step_until(0.2)
    assert adapter.collect_results().termination_reason == "completed"
    adapter.close()


@pytest.mark.parametrize("garbage", ["before_greeting", "step_until"])
def test_output_that_is_not_the_protocol_stops_the_engine(tmp_path: Path, garbage: str) -> None:
    configure(tmp_path, protocol_garbage=garbage, record_pid_to=str(tmp_path / "pids"))
    if garbage == "before_greeting":
        with pytest.raises(EngineExecutionError) as broken:
            adapter_for(tmp_path).prepare(support.compiled_plan(), {}, 42)
        assert broken.value.details["reason"] == "protocol_violation"
        wait_until_gone(pid_of(tmp_path))
        return
    adapter = prepared(tmp_path)
    with pytest.raises(EngineExecutionError) as broken:
        adapter.step_until(0.1)
    assert broken.value.details["reason"] == "protocol_violation"
    assert "step complete" in broken.value.details["engine_output"]
    wait_until_gone(pid_of(tmp_path))
    adapter.close()


def test_an_answer_without_the_ok_member_breaks_the_protocol(tmp_path: Path) -> None:
    configure(tmp_path, malformed_answer="step_until")
    adapter = prepared(tmp_path)
    with pytest.raises(EngineExecutionError) as broken:
        adapter.step_until(0.1)
    assert broken.value.details["reason"] == "protocol_violation"
    adapter.close()


def test_a_snapshot_that_breaks_the_frozen_model_is_an_engine_error(tmp_path: Path) -> None:
    configure(tmp_path, malformed_snapshot=True)
    adapter = prepared(tmp_path)
    with pytest.raises(EngineExecutionError) as broken:
        adapter.snapshot_views(["node:b"])
    assert broken.value.details["reason"] == "invalid_engine_output"
    assert broken.value.details["target_id"] == "node:b"
    assert "node:b" in broken.value.message
    # One malformed view is not a broken session.
    configure(tmp_path)
    adapter.close()


# --------------------------------------------------------------------------
# the result the engine writes
# --------------------------------------------------------------------------


def valid_output(tmp_path: Path) -> SimulationRunOutput:
    adapter = prepared(tmp_path)
    adapter.step_until(0.2)
    output = adapter.collect_results()
    adapter.close()
    return output


RESULT_DEFECTS: dict[str, tuple[type[WsimError], int, str]] = {
    "missing": (EngineExecutionError, 500, "wrote no run result"),
    "not_json": (EngineExecutionError, 500, "is not valid JSON"),
    "bad_format": (EngineExecutionError, 500, "'format' is 'another-engine-result/7'"),
    "bad_digest": (EngineExecutionError, 500, "different BuildPlan"),
    "bad_seed": (EngineExecutionError, 500, "different seed"),
    "bad_metrics": (EngineExecutionError, 500, "SimulationMetricsSummary"),
    "bad_records": (EngineExecutionError, 500, "PacketEventRecord"),
    "bad_termination": (EngineExecutionError, 500, "termination_reason"),
    "trace_missing": (EngineExecutionError, 500, "was not written"),
    "trace_bad_columns": (EngineExecutionError, 500, "packet trace contract"),
}


@pytest.mark.parametrize("mode", sorted(RESULT_DEFECTS))
def test_a_defective_result_is_never_returned(tmp_path: Path, mode: str) -> None:
    error, status, reported = RESULT_DEFECTS[mode]
    configure(tmp_path, result=mode)
    adapter = prepared(tmp_path)
    adapter.step_until(0.2)
    with pytest.raises(error) as defective:
        adapter.collect_results()
    assert defective.value.http_status == status
    assert reported in defective.value.message
    adapter.close()


def test_a_packet_trace_that_does_not_match_its_digest_is_an_integrity_error(
    tmp_path: Path,
) -> None:
    configure(tmp_path, result="trace_bad_digest")
    adapter = prepared(tmp_path)
    adapter.step_until(0.2)
    with pytest.raises(ArtifactIntegrityError) as tampered:
        adapter.collect_results()
    assert tampered.value.http_status == 409
    assert tampered.value.details["expected_sha256"] == "0" * 64
    adapter.close()


def test_a_packet_trace_carrying_the_records_is_accepted(tmp_path: Path) -> None:
    """A run too large for inline records puts them in a Parquet trace instead: same result."""
    configure(tmp_path, result="trace")
    adapter = prepared(tmp_path)
    adapter.step_until(0.2)
    traced = adapter.collect_results()
    adapter.close()
    inline = valid_output(tmp_path)
    assert traced.metrics_summary == inline.metrics_summary
    assert traced.packet_records == inline.packet_records
    assert len(traced.packet_records) == 20


def test_a_packet_trace_corrupted_as_the_engine_wrote_it_is_an_integrity_error(
    tmp_path: Path,
) -> None:
    """The digest is checked against the file as it is on disk, whatever the engine intended."""
    configure(tmp_path, result="trace", trace_corrupt=True)
    adapter = prepared(tmp_path)
    adapter.step_until(0.2)
    with pytest.raises(ArtifactIntegrityError) as corrupted:
        adapter.collect_results()
    assert corrupted.value.details["expected_sha256"] != corrupted.value.details["found_sha256"]
    adapter.close()


# --------------------------------------------------------------------------
# the lifecycle guards
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        lambda adapter: adapter.step_until(0.1),
        lambda adapter: adapter.collect_results(),
        lambda adapter: adapter.snapshot_views(["node:a"]),
        lambda adapter: adapter.apply_knob_commit(support.tx_power_commit()),
    ],
    ids=["step_until", "collect_results", "snapshot_views", "apply_knob_commit"],
)
def test_run_operations_before_prepare_are_engine_errors(
    tmp_path: Path, call: Callable[[Ns3EngineAdapter], Any]
) -> None:
    adapter = adapter_for(tmp_path)
    with pytest.raises(EngineExecutionError) as premature:
        call(adapter)
    assert premature.value.http_status == 500
    assert premature.value.details["reason"] == "not_prepared"
    assert "before prepare" in premature.value.message
    assert_no_run_directory_left(tmp_path)


@pytest.mark.parametrize(
    "call",
    [
        lambda adapter: adapter.step_until(0.1),
        lambda adapter: adapter.collect_results(),
        lambda adapter: adapter.snapshot_views(["node:a"]),
        lambda adapter: adapter.apply_knob_commit(support.tx_power_commit()),
        lambda adapter: adapter.prepare(support.compiled_plan(), {}, 42),
    ],
    ids=["step_until", "collect_results", "snapshot_views", "apply_knob_commit", "prepare"],
)
def test_run_operations_after_close_are_engine_errors(
    tmp_path: Path, call: Callable[[Ns3EngineAdapter], Any]
) -> None:
    adapter = adapter_for(tmp_path)
    adapter.close()
    with pytest.raises(EngineExecutionError) as closed:
        call(adapter)
    assert closed.value.details["reason"] == "closed"
    assert "after close" in closed.value.message or "cannot be called" in closed.value.message


def test_a_run_cannot_be_prepared_twice(tmp_path: Path) -> None:
    adapter = prepared(tmp_path)
    try:
        with pytest.raises(EngineExecutionError) as twice:
            adapter.prepare(support.compiled_plan(), {}, 42)
        assert twice.value.details["reason"] == "already_prepared"
        adapter.step_until(0.2)  # the first run is unaffected
    finally:
        adapter.close()
    assert_no_run_directory_left(tmp_path)


def test_close_after_a_failed_prepare_leaves_nothing_behind(tmp_path: Path) -> None:
    configure(tmp_path, startup={"exit_code": 9})
    adapter = adapter_for(tmp_path)
    with pytest.raises(EngineExecutionError):
        adapter.prepare(support.compiled_plan(), {}, 42)
    adapter.close()
    assert adapter.workspace is None
    assert_no_run_directory_left(tmp_path)


def test_close_lets_a_cooperative_engine_exit_on_its_own_terms(tmp_path: Path) -> None:
    """``close()`` asks the engine to leave first; it does not simply kill a healthy engine."""
    closed = tmp_path / "closed"
    configure(tmp_path, record_close_to=str(closed), record_pid_to=str(tmp_path / "pids"))
    adapter = prepared(tmp_path)
    engine_pid = pid_of(tmp_path)
    adapter.close()
    assert closed.read_text(encoding="utf-8") == "closed"  # the engine handled the close command
    wait_until_gone(engine_pid)
    assert_no_run_directory_left(tmp_path)


def test_close_stops_an_engine_that_ignores_a_polite_request(tmp_path: Path) -> None:
    configure(tmp_path, ignore_close=True, record_pid_to=str(tmp_path / "pids"))
    adapter = prepared(tmp_path)
    engine_pid = pid_of(tmp_path)
    adapter.close()
    wait_until_gone(engine_pid)
    assert_no_run_directory_left(tmp_path)
