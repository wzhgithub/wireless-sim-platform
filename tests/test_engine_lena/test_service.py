"""The engine service: many runs at once, each one its own (ADR-0016).

The service is the real program, ``engine_lena/src/wsim_lena_supervisor.py``, started as the
engine's image starts it and serving runs of the stub runner. The gateway's side is the real
:class:`~wsim.engine_lena.service.LenaServiceSession`, and the real adapter behind it, reached
through a configuration in service mode.

Two runs are made to overlap on purpose. One is held inside ``step_until`` until the test
releases it, and meanwhile the other runs from beginning to end. What the two then report is
compared with what the same two runs report when they are served one after the other. A run that
fails, or whose engine does not answer in time, must end by itself: the run beside it must report
what it reports when it is served alone.
"""

from __future__ import annotations

import hashlib
import json
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, TextIO

import pytest

from test_engine_lena import stub_lena_runner
from test_engine_lena.conftest import (
    SHORT_GRACE_S,
    SUPERVISOR,
    ServiceRig,
    StubRig,
    process_is_gone,
    read_log,
    wait_until_gone,
    wait_until_served,
)
from test_engine_lena.support import NODE_A, publish_outputs, single_link_plan
from wsim.contracts import (
    ApplyBoundary,
    BuildPlan,
    EngineBackendKind,
    EngineExecutionError,
    EngineUnavailableError,
    ScheduledKnobCommit,
    SchemaValidationError,
)
from wsim.engine_lena import (
    LenaBackendConfig,
    LenaContainerEngineAdapter,
    LenaServiceSession,
    ping_engine_service,
)
from wsim.engine_lena.backend import SERVICE_RUNS_DIR_NAME
from wsim.engine_lena.protocol import PROTOCOL_VERSION
from wsim.engine_lena.workspace import LenaRunWorkspace

#: The seeds of the two runs: ``HELD`` is the one a test holds inside a command, and ``BESIDE``
#: the one served while the first is held.
HELD, BESIDE = 42, 7

#: How long the gateway may wait for a command that must time out, in seconds. It bears on the
#: hang alone: every other command has the patient budget and the stub answers it at once.
HANG_BUDGET_S = 1.5

#: How long a caller that opened a run by hand waits for the service to write a line.
SOCKET_TIMEOUT_S = 60.0

#: What one whole run reports, comparable between two runs of the same plan and seed: its
#: output, its events and its checkpoint.
Report = tuple[str, str, str]


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def commit() -> ScheduledKnobCommit:
    return ScheduledKnobCommit(
        apply_at_s=0.5,
        target_id=f"iface:{NODE_A}:rf0",
        knob_id="radio.tx_power_dbm",
        value=23.0,
        apply_boundary=ApplyBoundary.NEXT_TX_BOUNDARY,
        dirty_graphs=(),
        source_instance_id="test-policy",
    )


def give_outputs(rig: ServiceRig, plan: BuildPlan) -> None:
    """Give each of the two runs files of its own to publish: those of its plan and its seed."""
    for seed in (HELD, BESIDE):
        publish_outputs(rig.settings / str(seed) / "outputs", plan, seed)


def fault(rig: ServiceRig, seed: int, *rules: Mapping[str, Any]) -> None:
    """Make the stub of the run with ``seed`` follow ``rules``; with none, a healthy engine."""
    own = rig.settings / str(seed) / "faults.json"
    if not rules:
        own.unlink(missing_ok=True)
        return
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text(json.dumps(list(rules)), encoding="utf-8")


def hold_in(rig: ServiceRig, seed: int, command: str, released_by: Path) -> None:
    """Hold the run with ``seed`` inside ``command`` until ``released_by`` exists."""
    fault(rig, seed, {"on": command, "action": "wait_for_file", "path": str(released_by)})


@contextmanager
def adapter(config: LenaBackendConfig, **options: Any) -> Iterator[LenaContainerEngineAdapter]:
    """An adapter that is closed when the test ends, however it ends."""
    engine = LenaContainerEngineAdapter(config, **options)
    try:
        yield engine
    finally:
        engine.close()


def ir_paths(plan: BuildPlan, work: Path) -> dict[str, Path]:
    return {item.ir_id: work / f"{item.kind.value}.parquet" for item in plan.materialized_irs}


def whole_run(
    config: LenaBackendConfig, plan: BuildPlan, work: Path, seed: int, stub: StubRig
) -> tuple[Report, Path]:
    """One run from ``prepare`` to ``collect``: what it reported, and the directory it ran in.

    The run steps to two seconds, reads a view, applies a commit, takes a checkpoint and reports
    itself: everything a run does short of resuming.
    """
    with adapter(config) as engine:
        engine.prepare(plan, ir_paths(plan, work), seed)
        assert engine.workspace is not None  # a prepared adapter holds the run's directory
        directory = engine.workspace.root
        engine.step_until(2.0)
        engine.snapshot_views([f"node:{NODE_A}"])
        engine.apply_knob_commit(commit())
        _, checkpoint = engine.save_checkpoint(work / f"checkpoint-{seed}.json")
        output = engine.collect_results()
        report: Report = (
            output.model_dump_json(),
            json.dumps([asdict(event) for event in engine.collect_trace_events()]),
            checkpoint,
        )
    return report, directory


class OnAThread:
    """Something run on a thread of its own, so that a run can be served beside it."""

    def __init__(self, action: Callable[[], Any]) -> None:
        self._action = action
        self.outcome: Any = None
        self._thread = threading.Thread(target=self._run, name="test-run-on-a-thread")
        self._thread.start()

    def _run(self) -> None:
        try:
            self.outcome = self._action()
        except BaseException as error:  # reported in the test's own thread
            self.outcome = error

    def join(self, timeout: float = 120.0) -> Any:
        self._thread.join(timeout=timeout)
        assert not self._thread.is_alive(), "what ran on the thread did not end"
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def wait_until(condition: Callable[[], bool], message: str, timeout_s: float = 60.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(message)
        time.sleep(0.01)


def serves_nobody_more(rig: ServiceRig) -> None:
    """Wait until the service has finished ending the runs it served: a run ends on the service
    a moment after its caller's connection closed, not in the same instant."""
    wait_until(
        lambda: ping_engine_service(rig.socket).live_runs == 0,
        "the engine service still serves a run whose caller has gone",
    )


def wait_inside(stub: StubRig, seed: int, command: str, *, since: Iterable[int] = ()) -> int:
    """The stub process of a run with ``seed`` started after the processes ``since``, once it has
    received ``command``."""
    known = set(since)
    waiting: list[int] = []

    def received() -> bool:
        waiting[:] = [
            pid
            for pid in stub.pids_of_seed(seed)
            if pid not in known and stub.has_received(pid, command)
        ]
        return bool(waiting)

    wait_until(received, f"no new run with seed {seed} reached '{command}'")
    return waiting[0]


def requests_in_order(stub: StubRig) -> list[tuple[int, str]]:
    """Every request every stub process received, as (process, command) in the order received."""
    return [
        (int(record["pid"]), str(record["req"]["cmd"]))
        for record in read_log(stub.log)
        if record.get("event") == "request"
    ]


def reader_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name.startswith("wsim-lena-")]


def run_directory(rig: ServiceRig) -> Path:
    """A run directory staged for a run on ``rig``: the run directories live under its work
    directory, where the service reads them."""
    return LenaRunWorkspace.create(root=rig.work_dir / SERVICE_RUNS_DIR_NAME).root


class HandOpened:
    """A run opened on the service by hand, the way the service's protocol describes it."""

    def __init__(
        self, rig: ServiceRig, directory: Path, seed: int, timeout_s: float = 30.0
    ) -> None:
        self.connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.connection.settimeout(SOCKET_TIMEOUT_S)  # how long this caller waits for a line
        self.connection.connect(str(rig.socket))
        self.reader = self.connection.makefile("rb")
        relative = directory.relative_to(rig.work_dir).as_posix()
        self.answer = self.ask(
            {"open": 1, "work_dir": relative, "seed": seed, "timeout_s": timeout_s}
        )

    def ask(self, frame: Mapping[str, Any]) -> dict[str, Any]:
        """Write ``frame`` and return the next line the service wrote back."""
        self.connection.sendall(json.dumps(frame).encode("utf-8") + b"\n")
        answer: dict[str, Any] = json.loads(self.reader.readline())
        return answer

    def write(self, frame: Mapping[str, Any]) -> None:
        self.connection.sendall(json.dumps(frame).encode("utf-8") + b"\n")

    def read(self) -> bytes:
        return self.reader.readline()

    def close(self) -> None:
        # Both: a file made from a socket holds the socket open until it is closed as well.
        self.reader.close()
        self.connection.close()


def service_command(work_dir: Path, runner: Path, *arguments: str) -> list[str]:
    """The command line the engine's image runs the service with."""
    return [
        sys.executable,
        "-I",
        str(SUPERVISOR),
        "serve",
        "--work-dir",
        str(work_dir),
        "--runner",
        str(runner),
        "--terminate-grace-s",
        str(SHORT_GRACE_S),
        *arguments,
    ]


class ServiceOfItsOwn(ServiceRig):
    """A second engine service, started and stopped by one test."""

    def __init__(self, work_dir: Path, runner: Path, log: Path, *arguments: str) -> None:
        handle: TextIO = log.open("w")
        process = subprocess.Popen(  # noqa: SIM115  (the handle is closed in stop)
            service_command(work_dir, runner, *arguments),
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
        super().__init__(process, work_dir, log)
        self._handle = handle
        wait_until_served(process, self.socket, log)

    def stop(self) -> None:
        self.process.terminate()
        self.process.wait(timeout=60.0)
        self._handle.close()


@contextmanager
def _answering(socket_path: Path, line: bytes) -> Iterator[Path]:
    """A listener on ``socket_path`` that answers the first line of a connection with ``line``."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(socket_path))
    listener.listen(1)

    def serve() -> None:
        connection, _ = listener.accept()
        connection.recv(65536)
        connection.sendall(line)
        connection.close()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield socket_path
    finally:
        listener.close()


def stub_digest(stub: StubRig) -> str:
    return "sha256:" + hashlib.sha256(stub.binary.read_bytes()).hexdigest()


# --------------------------------------------------------------------------
# What the service is, and how the gateway is told about it
# --------------------------------------------------------------------------


def test_the_service_says_what_it_is_and_starts_nothing(service: ServiceRig, stub: StubRig) -> None:
    info = ping_engine_service(service.socket)

    assert info.runner == str(stub.binary)
    assert info.runner_sha256 == hashlib.sha256(stub.binary.read_bytes()).hexdigest()
    assert info.engine_digest == stub_digest(stub)
    assert (info.live_runs, info.max_runs) == (0, 32)
    assert stub.pids() == set()  # a question starts no run


def test_the_service_is_named_by_its_socket_and_by_its_work_directory(tmp_path: Path) -> None:
    socket_path, work_dir = tmp_path / "engine.sock", tmp_path / "engine"

    config = LenaBackendConfig.service(socket_path, work_dir)

    assert config.mode == "service"
    assert (config.service_socket, config.service_work_dir) == (socket_path, work_dir)
    # The run directories are made where the service reads them.
    assert config.workspace_root == work_dir / SERVICE_RUNS_DIR_NAME
    inside = LenaBackendConfig.service(socket_path, work_dir, workspace_root=work_dir / "mine")
    assert inside.workspace_root == (work_dir / "mine").resolve()


@pytest.mark.parametrize(
    "given",
    [
        {"service_socket": Path("/engine.sock")},  # without the work directory
        {"service_work_dir": Path("/engine")},  # without the socket
        {"service_socket": Path("engine.sock"), "service_work_dir": Path("/engine")},  # relative
        {"service_socket": Path("/engine.sock"), "service_work_dir": Path("engine")},
        {
            "service_socket": Path("/e.sock"),
            "service_work_dir": Path("/e"),
            "binary_path": Path("/r"),
        },
        {
            "service_socket": Path("/e.sock"),
            "service_work_dir": Path("/e"),
            "image_ref": "i@sha256:" + "a" * 64,
        },
        {
            "service_socket": Path("/e.sock"),
            "service_work_dir": Path("/e"),
            "workspace_root": Path("/elsewhere"),
        },
    ],
    ids=lambda given: ",".join(sorted(given)),
)
def test_a_service_that_is_not_fully_named_or_is_mixed_with_another_way_is_refused(
    given: dict[str, Any],
) -> None:
    with pytest.raises(SchemaValidationError):
        LenaBackendConfig(**given)


def test_a_gateway_told_where_the_service_is_offers_the_engine(
    service: ServiceRig, stub: StubRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wsim.scheduler import RunExecutor

    give_outputs(service, single_link_plan())
    executor = RunExecutor(lena_config=service.config())

    # The manifest is read from the engine, through the service, the first time it is needed.
    assert executor.capability_for(EngineBackendKind.NS3_5G_LENA).engine_capability_api == "1.1.0"
    engine = {status.backend: status for status in executor.backends()}[
        EngineBackendKind.NS3_5G_LENA
    ]

    assert engine.available and engine.reason == "available"
    assert engine.engine_capability_api == "1.1.0"
    assert engine.image_digest == stub_digest(stub)


def test_a_gateway_whose_service_is_not_there_does_not_offer_the_engine(tmp_path: Path) -> None:
    from wsim.scheduler import RunExecutor

    nowhere = tmp_path / "nowhere"
    executor = RunExecutor(lena_config=LenaBackendConfig.service(nowhere / "e.sock", nowhere))
    offered = {status.backend: status for status in executor.backends()}

    engine = offered[EngineBackendKind.NS3_5G_LENA]
    assert not engine.available
    assert engine.reason == "engine_service_unreachable"
    with pytest.raises(EngineUnavailableError) as refused:
        executor.engine_for(EngineBackendKind.NS3_5G_LENA)
    assert refused.value.details["reason"] == "engine_service_unreachable"


# --------------------------------------------------------------------------
# Two runs at once
# --------------------------------------------------------------------------


def test_two_runs_served_at_once_give_what_the_same_two_runs_give_one_after_the_other(
    service: ServiceRig, stub: StubRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = single_link_plan()
    give_outputs(service, plan)
    config, work = service.config(), tmp_path / "ir"
    alone = {seed: whole_run(config, plan, work, seed, stub)[0] for seed in (HELD, BESIDE)}
    assert alone[HELD] != alone[BESIDE]  # two runs of one plan, each with a result of its own
    release = tmp_path / "release"
    hold_in(service, HELD, "step_until", release)

    known = stub.pids_of_seed(HELD)
    held = OnAThread(lambda: whole_run(config, plan, work, HELD, stub))
    held_process = wait_inside(stub, HELD, "step_until", since=known)

    # The run beside it goes from beginning to end while the first is held where it is.
    beside, _ = whole_run(config, plan, work, BESIDE, stub)
    assert not process_is_gone(held_process)
    release.touch()
    held_report, _ = held.join()

    assert beside == alone[BESIDE]
    assert held_report == alone[HELD]
    # They were served at once: the run beside opened and reported inside the other's step.
    beside_process = stub.last_pid_of_seed(BESIDE)
    order = requests_in_order(stub)
    held_step = order.index((held_process, "step_until"))
    held_after = order.index((held_process, "snapshot"))
    beside_between = [
        command for process, command in order[held_step:held_after] if process == beside_process
    ]
    assert beside_between[0] == "hello" and beside_between[-1] == "shutdown"
    assert {"prepare", "step_until", "collect"} <= set(beside_between)


def test_a_run_that_fails_leaves_the_run_beside_it_untouched(
    service: ServiceRig, stub: StubRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = single_link_plan()
    give_outputs(service, plan)
    config, work = service.config(), tmp_path / "ir"
    alone, _ = whole_run(config, plan, work, BESIDE, stub)
    release = tmp_path / "release"
    hold_in(service, BESIDE, "step_until", release)
    fault(service, HELD, {"on": "step_until", "action": "crash", "code": 3, "stderr_bytes": 5000})

    known = stub.pids_of_seed(BESIDE)
    beside = OnAThread(lambda: whole_run(config, plan, work, BESIDE, stub))
    beside_process = wait_inside(stub, BESIDE, "step_until", since=known)
    with pytest.raises(EngineExecutionError) as failed:
        whole_run(config, plan, work, HELD, stub)

    assert failed.value.details["reason"] == "engine_exited"
    assert failed.value.details["exit_code"] == 3
    assert "E" * 100 in failed.value.details["stderr"]  # what the engine wrote before it died
    assert wait_until_gone({stub.last_pid_of_seed(HELD)})
    assert not process_is_gone(beside_process)  # the failure ended that run and no other
    assert ping_engine_service(service.socket).live_runs == 1
    release.touch()

    assert beside.join()[0] == alone
    serves_nobody_more(service)


def test_a_run_whose_engine_does_not_answer_in_time_is_ended_and_the_run_beside_it_is_served(
    service: ServiceRig, stub: StubRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway ends the run when its own deadline passes; the service ends the engine."""
    plan = single_link_plan()
    give_outputs(service, plan)
    work = tmp_path / "ir"
    alone, _ = whole_run(service.config(), plan, work, BESIDE, stub)
    fault(service, HELD, {"on": "step_until", "action": "hang"})
    threads_before = set(reader_threads())

    with (
        pytest.raises(EngineExecutionError) as timed_out,
        adapter(service.config(command_timeouts={"step_until": HANG_BUDGET_S})) as engine,
    ):
        engine.prepare(plan, ir_paths(plan, work), HELD)
        engine.step_until(1.0)
    held = stub.last_pid_of_seed(HELD)

    assert timed_out.value.details["reason"] == "timeout"
    assert timed_out.value.details["command"] == "step_until"
    assert engine.state == "closed"
    assert engine.workspace is None  # the run's directory went with the run
    assert wait_until_gone({held})
    assert set(reader_threads()) <= threads_before
    # The run beside it is served as if the first had never been.
    assert whole_run(service.config(), plan, work, BESIDE, stub)[0] == alone


def test_the_service_itself_ends_a_run_whose_request_waits_longer_than_the_run_said(
    service: ServiceRig, stub: StubRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the gateway's deadline: the service ends a run that outlives the ``timeout_s`` it
    was opened with, and tells the caller which request it was that had no answer."""
    plan = single_link_plan()
    give_outputs(service, plan)
    alone, _ = whole_run(service.config(), plan, tmp_path / "ir", BESIDE, stub)
    fault(service, HELD, {"on": "capability", "action": "hang"})
    run = HandOpened(service, run_directory(service), HELD, timeout_s=0.5)
    try:
        assert run.answer["ok"] is True
        held = int(run.answer["pid"])
        started = time.monotonic()
        run.write({"req_id": 1, "cmd": "capability"})
        refused = json.loads(run.read())
        ended = run.read()
    finally:
        run.close()

    assert ended == b""  # the connection ended with the run
    assert refused["ok"] is False
    assert refused["error_code"] == "ENGINE_TIMEOUT"
    assert (refused["req_id"], refused["details"]["command"]) == (1, "capability")
    assert time.monotonic() - started < 20.0
    assert wait_until_gone({held})
    serves_nobody_more(service)
    assert whole_run(service.config(), plan, tmp_path / "ir", BESIDE, stub)[0] == alone


def test_the_directory_of_each_run_is_its_own(
    service: ServiceRig, stub: StubRig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = single_link_plan()
    give_outputs(service, plan)
    config, work = service.config(), tmp_path / "ir"
    release = tmp_path / "release"
    hold_in(service, HELD, "step_until", release)
    roots: dict[int, Path] = {}
    seeds: dict[int, str] = {}

    def run(seed: int) -> str:
        with adapter(config) as engine:
            engine.prepare(plan, ir_paths(plan, work), seed)
            assert engine.workspace is not None
            roots[seed] = engine.workspace.root
            engine.step_until(1.0)
            engine.collect_results()
            summary = json.loads((roots[seed] / "out" / "summary.json").read_text("utf-8"))
            assert summary["seed"] == seed  # each run reported its own result, in its own place
            return str(summary["seed"])

    held = OnAThread(lambda: run(HELD))
    held_process = wait_inside(stub, HELD, "step_until")
    seeds[BESIDE] = run(BESIDE)
    release.touch()
    seeds[HELD] = held.join()

    assert seeds == {HELD: str(HELD), BESIDE: str(BESIDE)}
    held_root, beside_root = roots[HELD], roots[BESIDE]
    runs = service.work_dir / SERVICE_RUNS_DIR_NAME
    assert held_root != beside_root
    assert held_root.parent == beside_root.parent == runs
    # Each engine was started in the directory its own run staged, and in no other.
    assert stub.started_in(held_process) == held_root
    assert stub.started_in(stub.last_pid_of_seed(BESIDE)) == beside_root
    assert not held_root.exists() and not beside_root.exists()  # a closed run leaves nothing
    assert list(runs.iterdir()) == []


# --------------------------------------------------------------------------
# What the service refuses, and how it ends
# --------------------------------------------------------------------------


@pytest.mark.parametrize("outside", ["../elsewhere", "/etc", ".", "runs/../../etc", "absent"])
def test_a_run_is_refused_a_directory_outside_the_work_directory_and_nothing_is_started(
    service: ServiceRig, stub: StubRig, outside: str
) -> None:
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.settimeout(30.0)
    connection.connect(str(service.socket))
    reader = connection.makefile("rb")
    connection.sendall(
        json.dumps({"open": 1, "work_dir": outside, "seed": 1, "timeout_s": 30}).encode() + b"\n"
    )
    answer = json.loads(reader.readline())
    connection.close()

    assert answer["ok"] is False
    assert answer["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert stub.pids() == set()


def test_the_service_serves_as_many_runs_at_once_as_it_was_told_and_refuses_the_rest(
    short_dir: Path, stub: StubRig
) -> None:
    service = ServiceOfItsOwn(
        short_dir / "one", stub.binary, short_dir / "one.log", "--max-runs", "1"
    )
    try:
        first = HandOpened(service, run_directory(service), HELD)
        assert first.answer["ok"] is True
        second = HandOpened(service, run_directory(service), BESIDE)
        try:
            assert second.answer["ok"] is False
            assert second.answer["error_code"] == "ENGINE_UNAVAILABLE"
            assert second.answer["details"]["reason"] == "too_many_runs"
            # The run that is served goes on being served.
            assert first.ask({"req_id": 1, "cmd": "capability"})["ok"] is True
        finally:
            first.close()
            second.close()
    finally:
        service.stop()
    assert wait_until_gone(stub.pids())


def test_a_caller_that_goes_away_ends_its_run(service: ServiceRig, stub: StubRig) -> None:
    run = HandOpened(service, run_directory(service), HELD)
    held = int(run.answer["pid"])
    assert (
        run.ask(
            {
                "req_id": 1,
                "cmd": "hello",
                "protocol_version": PROTOCOL_VERSION,
                "run_id": "gone",
                "seed": HELD,
            }
        )["ok"]
        is True
    )

    run.close()  # no shutdown: the caller simply went away

    assert wait_until_gone({held})
    serves_nobody_more(service)


def test_when_the_service_stops_it_ends_the_runs_it_serves(
    tmp_path: Path, short_dir: Path, stub: StubRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = single_link_plan()
    monkeypatch.setenv(stub_lena_runner.ENV_RUN_SETTINGS, str(short_dir / "settings"))
    service = ServiceOfItsOwn(short_dir / "s", stub.binary, short_dir / "stopped.log")
    give_outputs(service, plan)
    hold_in(service, HELD, "step_until", tmp_path / "never-appears")
    try:
        directory = LenaRunWorkspace.create(root=service.work_dir / SERVICE_RUNS_DIR_NAME)
        directory.stage_inputs(plan, {}, supported_ir_versions={})
        run = HandOpened(service, directory.root, HELD)
        held = int(run.answer["pid"])
        run.write(
            {
                "req_id": 1,
                "cmd": "hello",
                "protocol_version": PROTOCOL_VERSION,
                "run_id": "s",
                "seed": HELD,
            }
        )
        assert json.loads(run.read())["ok"] is True
        run.write(
            {
                "req_id": 2,
                "cmd": "prepare",
                "build_plan_path": str(directory.build_plan_path),
                "ir_manifest": {"ir": []},
            }
        )
        assert json.loads(run.read())["ok"] is True
        run.write({"req_id": 3, "cmd": "step_until", "target_time_s": 1.0})
        wait_inside(stub, HELD, "step_until")
    finally:
        service.stop()

    assert wait_until_gone({held})
    assert not service.socket.exists()
    assert "stopped" in service.log.read_text()


def test_a_second_service_on_the_same_work_directory_refuses_to_start(
    service: ServiceRig, stub: StubRig, tmp_path: Path
) -> None:
    log = tmp_path / "second.log"
    with log.open("w") as handle:
        second = subprocess.Popen(  # noqa: SIM115  (the handle is the test's, opened above)
            service_command(service.work_dir, stub.binary),
            stdout=handle,
            stderr=subprocess.STDOUT,
        )
        assert second.wait(timeout=60.0) == 1

    assert "already serves" in log.read_text()
    serves_nobody_more(service)  # the first service still serves


# --------------------------------------------------------------------------
# The gateway's side of the connection
# --------------------------------------------------------------------------


def test_a_run_the_gateway_closes_is_ended_on_the_service_after_the_engine_was_asked_to_stop(
    service: ServiceRig, stub: StubRig
) -> None:
    session = LenaServiceSession(
        service.socket,
        run_dir=run_directory(service),
        service_work_dir=service.work_dir,
        timeout_s=30.0,
        terminate_grace_s=SHORT_GRACE_S,
    )
    hello = session.start(run_id="polite", seed=HELD)
    held = session.pid
    assert held is not None
    assert session.alive

    session.close()

    assert hello.engine_id == "ns3-5g-lena"
    assert not session.alive
    assert wait_until_gone({held})
    assert stub.commands_of(held) == ["hello", "shutdown"]
    assert session.close() is None  # closing again changes nothing


def test_a_run_opened_where_the_service_sees_another_path_is_refused(
    tmp_path: Path, short_dir: Path
) -> None:
    """The gateway and the service must mount the work directory at one path. A service that
    sees the run's directory elsewhere would not read what the gateway writes for it."""
    answer = {"ok": True, "pid": 1234, "work_dir": "/somewhere/else/runs/x"}
    with _answering(short_dir / "e.sock", json.dumps(answer).encode() + b"\n") as path:
        session = LenaServiceSession(
            path,
            run_dir=tmp_path / "runs" / "x",
            service_work_dir=tmp_path,
            timeout_s=30.0,
            terminate_grace_s=SHORT_GRACE_S,
        )
        with pytest.raises(EngineUnavailableError) as refused:
            session.start(run_id="x", seed=1)

    assert refused.value.details["reason"] == "service_path_mismatch"
    assert refused.value.details["gateway_path"] == str(tmp_path / "runs" / "x")
    assert refused.value.details["service_path"] == "/somewhere/else/runs/x"
    assert not session.alive


@pytest.mark.parametrize(
    "line",
    [
        b'{"ok": true, "service": "something-else", "protocol_version": 1}\n',
        b'{"ok": true, "service": "wsim-lena-supervisor", "protocol_version": 2}\n',
        b"not a JSON line at all\n",
        b"",
    ],
    ids=["another service", "another version", "not JSON", "nothing"],
)
def test_what_answers_on_the_socket_is_the_engine_service_or_nothing_is_offered(
    short_dir: Path, line: bytes
) -> None:
    socket_path = short_dir / "s"
    if line:
        with _answering(socket_path, line), pytest.raises(EngineUnavailableError) as refused:
            ping_engine_service(socket_path)
    else:
        with pytest.raises(EngineUnavailableError) as refused:
            ping_engine_service(socket_path)

    assert refused.value.details["reason"] in {
        "engine_service_unreachable",
        "engine_service_protocol_mismatch",
    }


def test_the_adapter_reaches_the_engine_through_the_service_behind_its_seam(
    service: ServiceRig, stub: StubRig
) -> None:
    engine = LenaContainerEngineAdapter(service.config())
    try:
        assert engine.capability_manifest().engine_capability_api == "1.1.0"
        assert engine.engine_image_digest() == stub_digest(stub)
        assert repr(engine).startswith("LenaContainerEngineAdapter(service,")
    finally:
        engine.close()
    assert wait_until_gone(stub.pids())
