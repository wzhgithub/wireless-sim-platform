"""Fixtures of the ``ns-3 + 5G-LENA`` adapter tests: a real store, a stub engine, a fake Docker.

The stub engine and the fake Docker client are installed as real executables: the project's
own interpreter is written into their first line, so no shell stands between the adapter and
the process it starts.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from wsim.engine_lena.backend import (
    DEFAULT_TERMINATE_GRACE_S,
    DEFAULT_TIMEOUT_S,
    LenaBackendConfig,
)
from wsim.store import SqliteArtifactStore

from . import fake_docker as fake_docker_client
from . import stub_lena_runner
from .support import lena_manifest

HERE = Path(__file__).parent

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


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StubRig]:
    """An installed ``StubLenaProcess`` that answers every request as a healthy engine."""
    rig = StubRig(
        install_executable(tmp_path / "bin" / "wsim-lena-runner", HERE / "stub_lena_runner.py"),
        tmp_path,
    )
    for name, value in rig.environment.items():
        monkeypatch.setenv(name, value)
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
    "StubRig",
    "DEFAULT_TERMINATE_GRACE_S",
    "DEFAULT_TIMEOUT_S",
    "fake_docker",
    "process_is_gone",
    "read_log",
    "store",
    "stub",
    "work_dir",
]
