"""Fixtures of the ``ns-3 + 5G-LENA`` adapter tests: a real store, a stub engine, a fake Docker.

The stub engine and the fake Docker client are installed as real executables: the project's
own interpreter is written into their first line, so no shell stands between the adapter and
the process it starts. The engine service is the real program of ``engine_lena/src``, started
as the engine's image starts it, and serving runs of the stub.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO

import pytest

from wsim.contracts import EngineUnavailableError
from wsim.engine_lena.backend import (
    DEFAULT_TERMINATE_GRACE_S,
    DEFAULT_TIMEOUT_S,
    LenaBackendConfig,
)
from wsim.engine_lena.service import ping_engine_service
from wsim.store import SqliteArtifactStore

from . import fake_docker as fake_docker_client
from . import stub_lena_runner
from .support import lena_manifest

HERE = Path(__file__).parent
#: The engine service, the program the engine's image starts.
SUPERVISOR = HERE.parents[1] / "engine_lena" / "src" / "wsim_lena_supervisor.py"
#: The socket file the service listens on, in its work directory.
SERVICE_SOCKET_NAME = "engine.sock"

#: A budget generous enough that a loaded machine cannot turn a healthy run into a timeout.
PATIENT_TIMEOUT_S = 120.0
#: A grace short enough that an engine which ignores ``SIGTERM`` does not hold the tests.
SHORT_GRACE_S = 0.5

DIGEST = "a" * 64
IMAGE_REF = f"registry.invalid/wsim/ns3-lena:5.4@sha256:{DIGEST}"


def install_executable(target: Path, source: Path) -> Path:
    """Write ``source`` behind a shebang that names this interpreter; make it executable."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"#!{sys.executable}\n" + source.read_text(encoding="utf-8"), encoding="utf-8"
    )
    target.chmod(0o755)
    return target


def read_log(path: Path) -> list[dict[str, Any]]:
    """Every record a stub or the fake client appended to ``path``, in order."""
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


class StubRig:
    """Handles on one installed stub engine: its executable, its log, and how to fault it."""

    def __init__(self, binary: Path, directory: Path) -> None:
        self.binary = binary
        self.directory = directory
        self.log = directory / "stub.log.jsonl"
        self.faults = directory / "faults.json"
        self.outputs = directory / "outputs"
        self.manifest_path = directory / "manifest.json"
        self.faults.write_text("[]", encoding="utf-8")
        self.manifest_path.write_text(
            lena_manifest().model_dump_json(by_alias=False), encoding="utf-8"
        )

    @property
    def environment(self) -> dict[str, str]:
        return {
            stub_lena_runner.ENV_LOG: str(self.log),
            stub_lena_runner.ENV_FAULTS: str(self.faults),
            stub_lena_runner.ENV_OUTPUTS: str(self.outputs),
            stub_lena_runner.ENV_MANIFEST: str(self.manifest_path),
        }

    def set_faults(self, *rules: Mapping[str, Any]) -> None:
        self.faults.write_text(json.dumps(list(rules)), encoding="utf-8")

    def requests(self) -> list[dict[str, Any]]:
        """Every request every stub process received, in the order it received them."""
        return [record["req"] for record in read_log(self.log) if record.get("event") == "request"]

    def commands(self) -> list[str]:
        return [str(request["cmd"]) for request in self.requests()]

    def commands_of(self, pid: int) -> list[str]:
        """The commands one stub process received, in order."""
        return [
            str(record["req"]["cmd"])
            for record in read_log(self.log)
            if record.get("event") == "request" and record.get("pid") == pid
        ]

    def requests_of(self, pid: int) -> list[dict[str, Any]]:
        """The requests one stub process received, in order."""
        return [
            record["req"]
            for record in read_log(self.log)
            if record.get("event") == "request" and record.get("pid") == pid
        ]

    def last_session_with(self, command: str) -> int:
        """The stub process that most recently received ``command``."""
        pids = [
            int(record["pid"])
            for record in read_log(self.log)
            if record.get("event") == "request" and record["req"].get("cmd") == command
        ]
        assert pids, f"no stub process ever received '{command}'"
        return pids[-1]

    def pids(self) -> set[int]:
        """Every stub process that started."""
        return {int(record["pid"]) for record in read_log(self.log) if "pid" in record}

    def pid_of_seed(self, seed: int) -> int:
        """The stub process that was started for the run with ``seed``; it fails if there is not
        exactly one."""
        started = self.pids_of_seed(seed)
        assert len(started) == 1, f"{len(started)} stub processes were started with seed {seed}"
        return started[0]

    def last_pid_of_seed(self, seed: int) -> int:
        """The stub process started most recently for a run with ``seed``; it fails if none was."""
        started = self.pids_of_seed(seed)
        assert started, f"no stub process was started with seed {seed}"
        return started[-1]

    def pids_of_seed(self, seed: int) -> list[int]:
        """Every stub process that was started so far for a run with ``seed``, in order."""
        return [
            int(record["pid"])
            for record in read_log(self.log)
            if record.get("event") == "start"
            and record["argv"][record["argv"].index("--seed") + 1] == str(seed)
        ]

    def has_received(self, pid: int, command: str) -> bool:
        """Whether the stub process ``pid`` has received ``command`` yet."""
        return command in self.commands_of(pid)

    def started_in(self, pid: int) -> Path:
        """The work directory the stub process ``pid`` was started with."""
        record = next(
            item for item in read_log(self.log) if item.get("pid") == pid and "argv" in item
        )
        return Path(record["argv"][record["argv"].index("--work-dir") + 1])

    def config(self, **overrides: Any) -> LenaBackendConfig:
        settings: dict[str, Any] = {
            "timeout_s": PATIENT_TIMEOUT_S,
            "terminate_grace_s": SHORT_GRACE_S,
            "workspace_root": self.directory / "runs",
        }
        settings.update(overrides)
        return LenaBackendConfig.binary(self.binary, **settings)


class DockerRig:
    """Handles on the installed fake Docker client and on what it was asked to do."""

    def __init__(self, executable: Path, directory: Path) -> None:
        self.executable = executable
        self.directory = directory
        self.log = directory / "docker.log.jsonl"

    @property
    def environment(self) -> dict[str, str]:
        return {
            fake_docker_client.ENV_LOG: str(self.log),
            fake_docker_client.ENV_STATE: str(self.directory),
        }

    def invocations(self, command: str) -> list[dict[str, Any]]:
        return [record for record in read_log(self.log) if record.get("command") == command]

    def removed_containers(self) -> list[str]:
        names: list[str] = []
        for record in self.invocations("rm"):
            names.extend(record["names"])
        return names


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """An authoritative store with nothing registered yet."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


@contextmanager
def installed_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StubRig]:
    """An installed stub engine that answers every request as a healthy engine."""
    rig = StubRig(
        install_executable(tmp_path / "bin" / "wsim-lena-runner", HERE / "stub_lena_runner.py"),
        tmp_path,
    )
    for name, value in rig.environment.items():
        monkeypatch.setenv(name, value)
    yield rig


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StubRig]:
    """An installed ``StubLenaProcess`` that answers every request as a healthy engine."""
    with installed_stub(tmp_path, monkeypatch) as rig:
        yield rig


@pytest.fixture
def fake_docker(tmp_path: Path, stub: StubRig, monkeypatch: pytest.MonkeyPatch) -> DockerRig:
    """An installed fake Docker client whose daemon has the pinned image and starts the stub."""
    rig = DockerRig(
        install_executable(tmp_path / "bin" / "docker", HERE / "fake_docker.py"), tmp_path
    )
    monkeypatch.setenv(fake_docker_client.ENV_ENGINE, str(stub.binary))
    for name, value in rig.environment.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(fake_docker_client.ENV_IMAGE, raising=False)
    monkeypatch.delenv(fake_docker_client.ENV_REMOVAL, raising=False)
    return rig


class ServiceRig:
    """The engine service running as a real process, and how to reach it.

    ``settings`` is where the runs it serves find settings of their own, by seed (see
    ``stub_lena_runner.ENV_RUN_SETTINGS``): the service is started with that setting, because a
    run takes its environment from the service and not from the gateway.
    """

    def __init__(self, process: subprocess.Popen[bytes], work_dir: Path, log: Path) -> None:
        self.process = process
        self.work_dir = work_dir
        self.log = log
        self.socket = work_dir / SERVICE_SOCKET_NAME
        self.settings = work_dir.parent / "settings"

    def config(self, **overrides: Any) -> LenaBackendConfig:
        """The backend that reaches this service, with the patient budget of these tests."""
        settings: dict[str, Any] = {
            "timeout_s": PATIENT_TIMEOUT_S,
            "terminate_grace_s": SHORT_GRACE_S,
        }
        settings.update(overrides)
        return LenaBackendConfig.service(self.socket, self.work_dir, **settings)

    def ping(self) -> Any:
        return ping_engine_service(self.socket)

    def said(self) -> str:
        """What the service wrote to its log."""
        return self.log.read_text(encoding="utf-8")


def start_service(
    work_dir: Path, runner: Path, log: TextIO, *arguments: str
) -> subprocess.Popen[bytes]:
    """Start the engine service on ``work_dir`` as the engine's image starts it.

    What it writes on its output and its error output goes to ``log``.
    """
    return subprocess.Popen(
        [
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
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
    )


def wait_until_served(process: subprocess.Popen[bytes], socket: Path, log: Path) -> None:
    """Wait until the service answers on ``socket``, or say why it did not start."""
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        try:
            ping_engine_service(socket, timeout_s=2.0)
            return
        except EngineUnavailableError:
            if process.poll() is not None:
                raise AssertionError(
                    f"the engine service exited at once: {log.read_text()}"
                ) from None
            time.sleep(0.05)
    raise AssertionError(f"the engine service did not start: {log.read_text()}")


@contextmanager
def short_directory() -> Iterator[Path]:
    """A directory of this host's temporary area, under a path short enough for a socket file.

    The path of a socket file may be at most 104 bytes long on macOS and 108 on Linux, and the
    directory pytest gives a test is longer than that on macOS.
    """
    root = Path(tempfile.mkdtemp(prefix="wsim-")).resolve()
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@contextmanager
def engine_service(
    short_dir: Path, stub: StubRig, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ServiceRig]:
    """The engine service serving runs of ``stub``, as the engine's image starts it.

    It is stopped afterwards, and nothing it served may outlive it: a run ends with the service
    that served it.
    """
    work_dir = short_dir / "w"
    log = short_dir / "supervisor.log"
    monkeypatch.setenv(stub_lena_runner.ENV_RUN_SETTINGS, str(short_dir / "settings"))
    with log.open("w") as handle:
        process = start_service(work_dir, stub.binary, handle)
        try:
            wait_until_served(process, work_dir / SERVICE_SOCKET_NAME, log)
            yield ServiceRig(process, work_dir, log)
        finally:
            process.terminate()
            try:
                process.wait(timeout=60.0)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10.0)
    assert wait_until_gone(stub.pids()), "stub processes outlived the engine service"


@pytest.fixture
def short_dir() -> Iterator[Path]:
    """A directory of this host's temporary area, under a path short enough for a socket file."""
    with short_directory() as root:
        yield root


@pytest.fixture
def service(
    short_dir: Path, stub: StubRig, monkeypatch: pytest.MonkeyPatch
) -> Iterator[ServiceRig]:
    """The engine service serving runs of the stub from a work directory of the test."""
    with engine_service(short_dir, stub, monkeypatch) as rig:
        yield rig


def wait_until_gone(pids: set[int], timeout_s: float = 20.0) -> bool:
    """Whether every process in ``pids`` has stopped existing within ``timeout_s``."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and not all(process_is_gone(pid) for pid in pids):
        time.sleep(0.05)
    return all(process_is_gone(pid) for pid in pids)


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    """A scratch directory for canonical IR files before they are archived."""
    directory = tmp_path / "work"
    directory.mkdir()
    return directory


def process_is_gone(pid: int) -> bool:
    """Whether no process with this id answers, as one that was reaped does not."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


__all__ = [
    "DIGEST",
    "IMAGE_REF",
    "PATIENT_TIMEOUT_S",
    "SHORT_GRACE_S",
    "DockerRig",
    "ServiceRig",
    "StubRig",
    "start_service",
    "wait_until_gone",
    "wait_until_served",
    "DEFAULT_TERMINATE_GRACE_S",
    "DEFAULT_TIMEOUT_S",
    "fake_docker",
    "engine_service",
    "installed_stub",
    "process_is_gone",
    "read_log",
    "service",
    "short_directory",
    "short_dir",
    "store",
    "stub",
    "work_dir",
]
