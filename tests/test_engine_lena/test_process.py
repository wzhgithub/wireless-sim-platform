"""``LenaProcess``: one engine process, driven one command at a time.

Every test here starts a real process. They are the tests of what keeps a run from hanging or
leaving something behind: each command has a wall-clock deadline, the engine's stderr is drained
while it runs however much it writes, a frame that breaks the protocol ends the conversation,
and the process is gone before the error that says so is raised.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    CapabilityMismatchError,
    EngineExecutionError,
    EngineUnavailableError,
    SemanticValidationError,
)
from wsim.engine_lena.backend import (
    LenaBackendConfig,
    build_binary_command,
    build_docker_run_command,
)
from wsim.engine_lena.process import STDERR_RING_CHARS, LenaProcess
from wsim.engine_lena.protocol import Hello

from .conftest import (
    IMAGE_REF,
    SHORT_GRACE_S,
    DockerRig,
    StubRig,
    process_is_gone,
    read_log,
)

SEED = 42
#: A budget for a command that must time out; it bears on the hang alone, because ``hello``
#: has its own and the engine answers it at once.
HANG_BUDGET_S = 1.5


def start(
    stub: StubRig,
    work_dir: Path,
    **options: Any,
) -> LenaProcess:
    """Start the stub engine of ``stub`` and return the process that drives it."""
    work_dir.mkdir(parents=True, exist_ok=True)
    config = stub.config()
    process = LenaProcess(
        build_binary_command(config, work_dir=work_dir, seed=SEED),
        timeout_s=config.timeout_s,
        terminate_grace_s=config.terminate_grace_s,
        **options,
    )
    process.start(run_id="run-1", seed=SEED)
    return process


def prepared(stub: StubRig, work_dir: Path, **options: Any) -> LenaProcess:
    """A started engine whose run is assembled, as the adapter leaves it after ``prepare``."""
    process = start(stub, work_dir, **options)
    process.request("capability")
    (work_dir / "in").mkdir(parents=True, exist_ok=True)
    (work_dir / "in" / "build_plan.json").write_text(
        '{"build_plan_digest": "' + "0" * 64 + '", "expanded_scenario": {"duration_s": 10.0,'
        ' "nodes": {"a": {}, "b": {}}}}',
        encoding="utf-8",
    )
    process.request(
        "prepare",
        {"build_plan_path": str(work_dir / "in" / "build_plan.json"), "ir_manifest": {"ir": []}},
    )
    return process


def wait_until_gone(pid: int, timeout_s: float = 10.0) -> bool:
    """Whether ``pid`` stops existing within ``timeout_s``; a reaped one goes, but not at once."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if process_is_gone(pid):
            return True
        time.sleep(0.02)
    return process_is_gone(pid)


def reader_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name.startswith("wsim-lena-")]


def test_a_started_engine_is_greeted_and_answers_by_request_number(
    stub: StubRig, tmp_path: Path
) -> None:
    process = start(stub, tmp_path / "run")

    hello = process.hello
    answer = process.request("capability")

    assert isinstance(hello, Hello)
    assert hello.capability_api == "1.1.0"
    assert answer["req_id"] == 2
    assert answer["manifest"]["ns3_baseline_id"] == "ns3-5g-lena-v5.4"
    requests = stub.requests()
    assert [request["cmd"] for request in requests] == ["hello", "capability"]
    assert [request["req_id"] for request in requests] == [1, 2]
    assert requests[0]["protocol_version"] == "2.0"
    assert requests[0]["seed"] == SEED
    process.close()


def test_progress_frames_are_passed_over_while_the_answer_is_awaited(
    stub: StubRig, tmp_path: Path
) -> None:
    seen: list[dict[str, Any]] = []
    process = prepared(stub, tmp_path / "run", on_progress=seen.append)

    answer = process.request("step_until", {"target_time_s": 5.0, "progress_interval_s": 1.0})

    assert answer["settled_time_s"] == 5.0
    assert [frame["sim_time_s"] for frame in seen] == [1.0, 2.0, 3.0, 4.0]
    assert [frame["event"] for frame in process.progress] == ["progress"] * 4
    process.close()


def test_a_request_the_platform_cannot_write_is_refused_before_the_engine_sees_it(
    stub: StubRig, tmp_path: Path
) -> None:
    process = start(stub, tmp_path / "run")

    with pytest.raises(Exception) as refused:
        process.request("snapshot", {"target_ids": [float("nan")]})

    assert refused.value.details["reason"] == "unserializable_request"  # type: ignore[attr-defined]
    assert stub.commands() == ["hello"]  # nothing reached the engine
    assert process.alive
    process.close()


@pytest.mark.parametrize(
    ("action", "violation"),
    [("malformed_json", "not_json"), ("non_utf8", "not_utf8"), ("json_array", "not_an_object")],
)
def test_a_frame_that_is_not_a_protocol_frame_ends_the_engine(
    stub: StubRig, tmp_path: Path, action: str, violation: str
) -> None:
    stub.set_faults({"on": "capability", "action": action})
    process = start(stub, tmp_path / "run")
    pid = next(iter(stub.pids()))

    with pytest.raises(EngineExecutionError) as broken:
        process.request("capability")

    assert broken.value.details["reason"] == "protocol_violation"
    assert broken.value.details["violation"] == violation
    assert broken.value.http_status == 500
    assert not process.alive
    assert wait_until_gone(pid)


def test_an_answer_to_another_request_ends_the_engine(stub: StubRig, tmp_path: Path) -> None:
    stub.set_faults({"on": "capability", "after": True, "action": "wrong_req_id", "offset": 5})
    process = start(stub, tmp_path / "run")

    with pytest.raises(EngineExecutionError) as mismatch:
        process.request("capability")

    assert mismatch.value.details["violation"] == "req_id_mismatch"
    assert mismatch.value.details["expected_req_id"] == 2
    assert mismatch.value.details["found_req_id"] == 7
    assert not process.alive


def test_an_answer_without_a_truth_value_ends_the_engine(stub: StubRig, tmp_path: Path) -> None:
    stub.set_faults({"on": "capability", "after": True, "action": "no_ok"})
    process = start(stub, tmp_path / "run")

    with pytest.raises(EngineExecutionError) as no_ok:
        process.request("capability")

    assert no_ok.value.details["violation"] == "no_ok_member"
    assert not process.alive


@pytest.mark.parametrize(
    ("fields", "violation"),
    [({"protocol_version": "1.0"}, "protocol_version"), ({"seed": 43}, "seed_echo")],
)
def test_an_engine_of_another_protocol_or_another_run_is_not_talked_to(
    stub: StubRig, tmp_path: Path, fields: dict[str, Any], violation: str
) -> None:
    stub.set_faults({"on": "hello", "after": True, "action": "override", "fields": fields})

    with pytest.raises(EngineExecutionError) as wrong:
        start(stub, tmp_path / "run")

    assert wrong.value.details["violation"] == violation
    assert wrong.value.details["reason"] == "protocol_violation"
    assert wait_until_gone(next(iter(stub.pids())))


def test_a_command_that_exceeds_its_wall_clock_deadline_ends_the_engine(
    stub: StubRig, tmp_path: Path
) -> None:
    stub.set_faults({"on": "capability", "action": "hang"})
    process = start(stub, tmp_path / "run", command_timeouts={"capability": HANG_BUDGET_S})
    pid = next(iter(stub.pids()))

    with pytest.raises(EngineExecutionError) as timed_out:
        process.request("capability")

    assert timed_out.value.details["reason"] == "timeout"
    assert timed_out.value.http_status == 500
    assert timed_out.value.details["timeout_s"] == HANG_BUDGET_S
    assert not process.alive
    assert wait_until_gone(pid)


def test_an_engine_that_ignores_the_request_to_stop_is_killed(
    stub: StubRig, tmp_path: Path
) -> None:
    stub.set_faults({"on": "capability", "action": "hang", "ignore_sigterm": True})
    stopped_forcibly: list[bool] = []
    process = start(
        stub,
        tmp_path / "run",
        command_timeouts={"capability": HANG_BUDGET_S},
        on_forced_stop=lambda: stopped_forcibly.append(True),
    )
    pid = next(iter(stub.pids()))

    with pytest.raises(EngineExecutionError):
        process.request("capability")

    assert stopped_forcibly == [True]
    assert wait_until_gone(pid)


def test_an_engine_that_dies_under_a_flood_of_diagnostics_is_reported_without_its_flood(
    stub: StubRig, tmp_path: Path
) -> None:
    flood = 300_000
    stub.set_faults({"on": "capability", "action": "crash", "stderr_bytes": flood, "code": 3})
    process = start(stub, tmp_path / "run")

    with pytest.raises(EngineExecutionError) as died:
        process.request("capability")

    assert died.value.details["reason"] == "engine_exited"
    assert died.value.details["exit_code"] == 3
    assert STDERR_RING_CHARS == 64 * 1024
    excerpt = died.value.details["stderr"]
    assert len(excerpt) == STDERR_RING_CHARS  # the tail is kept, and only the tail
    assert excerpt == "E" * STDERR_RING_CHARS
    assert not process.alive


def test_an_engine_that_closes_its_output_without_a_word_is_reported(
    stub: StubRig, tmp_path: Path
) -> None:
    stub.set_faults({"on": "capability", "action": "crash", "code": 0})

    with pytest.raises(EngineExecutionError) as silent:
        prepared(stub, tmp_path / "run")

    assert silent.value.details["reason"] == "engine_exited"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("ENGINE_CAPABILITY_MISMATCH", CapabilityMismatchError),
        ("SEMANTIC_VALIDATION_ERROR", SemanticValidationError),
        ("ENGINE_UNAVAILABLE", EngineUnavailableError),
        ("ENGINE_PREPARE_FAILED", EngineExecutionError),
        ("SOMETHING_NO_ENGINE_HAS_SAID_BEFORE", EngineExecutionError),
    ],
)
def test_an_engine_that_refuses_a_command_is_reported_in_the_platform_s_own_terms(
    stub: StubRig, tmp_path: Path, code: str, expected: type[Exception]
) -> None:
    stub.set_faults(
        {"on": "apply_knob", "action": "refuse", "code": code, "message": "not this one"}
    )
    process = prepared(stub, tmp_path / "run")

    with pytest.raises(expected) as refused:
        process.request("apply_knob", {"commit": {}})

    assert refused.value.details["engine_error_code"] == code  # type: ignore[attr-defined]
    assert refused.value.details["command"] == "apply_knob"  # type: ignore[attr-defined]
    assert not process.alive


def test_a_close_asks_the_engine_to_stop_and_leaves_no_thread_or_process_behind(
    stub: StubRig, tmp_path: Path
) -> None:
    before = set(reader_threads())
    forced: list[bool] = []
    process = start(stub, tmp_path / "run", on_forced_stop=lambda: forced.append(True))
    pid = next(iter(stub.pids()))
    process.request("capability")

    code = process.close()

    assert code == 0
    assert forced == []  # the engine stopped when asked; nothing had to be forced
    assert stub.commands() == ["hello", "capability", "shutdown"]
    assert wait_until_gone(pid)
    assert set(reader_threads()) <= before
    assert process.close() == 0  # closing twice is harmless


def test_an_engine_that_will_not_stop_when_asked_is_removed_on_close(
    stub: StubRig, tmp_path: Path
) -> None:
    stub.set_faults({"on": "shutdown", "action": "hang", "ignore_sigterm": True})
    forced: list[bool] = []
    process = start(stub, tmp_path / "run", on_forced_stop=lambda: forced.append(True))
    pid = next(iter(stub.pids()))

    process.close()

    assert forced == [True]
    assert wait_until_gone(pid)


def test_a_program_that_cannot_be_started_cannot_be_run(stub: StubRig, tmp_path: Path) -> None:
    missing = LenaBackendConfig.binary(stub.binary.with_name("nowhere"))
    process = LenaProcess(
        build_binary_command(missing, work_dir=tmp_path, seed=SEED),
        timeout_s=10.0,
        terminate_grace_s=SHORT_GRACE_S,
    )

    with pytest.raises(EngineUnavailableError) as absent:
        process.start(run_id="run-1", seed=SEED)

    assert absent.value.http_status == 503
    assert absent.value.details["reason"] == "engine_start_failed"


def test_an_engine_that_is_not_running_cannot_be_asked(stub: StubRig, tmp_path: Path) -> None:
    process = LenaProcess(["never-started"], timeout_s=10.0, terminate_grace_s=SHORT_GRACE_S)

    with pytest.raises(EngineExecutionError) as not_running:
        process.request("capability")

    assert not_running.value.details["reason"] == "engine_not_running"


# ---------------------------------------------------------------------------
# Docker mode: the client is stopped, and the container it left is removed
# ---------------------------------------------------------------------------


def docker_process(
    stub: StubRig, fake_docker: DockerRig, tmp_path: Path, **options: Any
) -> tuple[LenaProcess, Path]:
    run_dir = tmp_path / "engine_runs" / "run-1"
    (run_dir / "in").mkdir(parents=True)
    (run_dir / "out").mkdir(parents=True)
    config = LenaBackendConfig.docker(
        IMAGE_REF,
        docker_path=fake_docker.executable,
        timeout_s=120.0,
        terminate_grace_s=SHORT_GRACE_S,
    )
    process = LenaProcess(
        build_docker_run_command(
            config, run_id="run-1", in_dir=run_dir / "in", out_dir=run_dir / "out", seed=SEED
        ),
        timeout_s=config.timeout_s,
        terminate_grace_s=config.terminate_grace_s,
        container_name="wsim-lena-run-1",
        **options,
    )
    return process, run_dir


def engine_pids(stub: StubRig) -> set[int]:
    """The stub processes, which in Docker mode are not the client's own process."""
    return {int(record["pid"]) for record in read_log(stub.log) if record.get("event") == "start"}


def remover(client: DockerRig, removed: list[str]) -> Callable[[str], None]:
    """Remove a container with the Docker client, as the adapter does, and record its name."""

    def remove(name: str) -> None:
        removed.append(name)
        subprocess.run([str(client.executable), "rm", "-f", name], check=False, timeout=30)

    return remove


@contextmanager
def bounded(seconds: int) -> Iterator[None]:
    """Fail the test if what runs inside does not return in ``seconds``, instead of hanging."""

    def expire(signal_number: int, frame: Any) -> None:
        raise AssertionError(f"the operation did not return within {seconds} s")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_a_timed_out_container_is_killed_and_then_removed_by_name(
    stub: StubRig, fake_docker: DockerRig, tmp_path: Path
) -> None:
    stub.set_faults({"on": "capability", "action": "hang", "ignore_sigterm": True})
    removed: list[str] = []
    process, _ = docker_process(
        stub,
        fake_docker,
        tmp_path,
        command_timeouts={"capability": HANG_BUDGET_S},
        remove_container=remover(fake_docker, removed),
    )
    process.start(run_id="run-1", seed=SEED)
    engine = engine_pids(stub)

    with pytest.raises(EngineExecutionError) as timed_out:
        process.request("capability")

    assert timed_out.value.details["reason"] == "timeout"
    assert removed == ["wsim-lena-run-1"]
    assert fake_docker.removed_containers() == ["wsim-lena-run-1"]
    assert engine and all(wait_until_gone(pid) for pid in engine)  # no container is left running
    assert not process.alive


def test_a_container_the_client_left_behind_and_nobody_can_remove_does_not_keep_the_run(
    stub: StubRig, fake_docker: DockerRig, tmp_path: Path
) -> None:
    """The Docker daemon may be gone by the time a container has to be removed.

    The engine then outlives its client and still holds the pipe between them. The adapter must
    return all the same, and leave no thread of its own waiting on that pipe.
    """
    stub.set_faults({"on": "capability", "action": "hang", "ignore_sigterm": True})
    process, _ = docker_process(
        stub, fake_docker, tmp_path, command_timeouts={"capability": HANG_BUDGET_S}
    )
    process.start(run_id="run-1", seed=SEED)
    engine = engine_pids(stub)
    assert engine
    try:
        with bounded(60):
            with pytest.raises(EngineExecutionError) as timed_out:
                process.request("capability")
            assert process.close() is not None
        assert timed_out.value.details["reason"] == "timeout"
        assert reader_threads() == []  # nothing of the adapter waits on the orphan
    finally:
        for pid in engine:  # the orphan is the point of this test; it is cleaned up here
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def test_a_container_that_stops_when_asked_is_not_removed_by_force(
    stub: StubRig, fake_docker: DockerRig, tmp_path: Path
) -> None:
    removed: list[str] = []
    process, _ = docker_process(stub, fake_docker, tmp_path, remove_container=removed.append)
    process.start(run_id="run-1", seed=SEED)
    engine = engine_pids(stub)

    code = process.close()

    assert code == 0
    assert removed == []
    assert all(wait_until_gone(pid) for pid in engine)


def test_a_client_that_cannot_start_the_container_says_the_backend_cannot_be_run(
    stub: StubRig, fake_docker: DockerRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WSIM_FAKE_DOCKER_ENGINE", "")
    process, _ = docker_process(stub, fake_docker, tmp_path)

    with pytest.raises(EngineUnavailableError) as absent:
        process.start(run_id="run-1", seed=SEED)

    assert absent.value.details["reason"] == "engine_start_failed"
    assert absent.value.details["exit_code"] == 125
