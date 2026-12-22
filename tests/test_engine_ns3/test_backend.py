"""Where the engine runs: backend configuration, and the commands that reach it.

Every command is an argument list started without a shell. In Docker mode the argument list is
the whole sandbox: it is asserted option by option, and then an adapter is driven in Docker mode
through a stand-in ``docker`` client that maps the container paths back to host directories and
runs a real engine program — so the Docker path is exercised end to end, across two processes.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import EngineExecutionError, SchemaValidationError
from wsim.engine_ns3 import (
    Ns3BackendConfig,
    Ns3EngineAdapter,
    build_docker_run_command,
    load_bundled_capability_manifest,
)
from wsim.engine_ns3.backend import (
    CONTAINER_IR_DIR,
    CONTAINER_OUT_DIR,
    CONTAINER_PLAN_DIR,
    PLAN_FILE_NAME,
    build_engine_command,
    build_engine_export_command,
    docker_export_manifest_command,
)
from wsim.engine_ns3.manifest import BUNDLED_MANIFEST_PATH as BUNDLED_MANIFEST

from . import support

IMAGE = "registry.example.com/wsim-engine:ns-3.43@" + "sha256:" + "ab" * 32
DIGEST_HEX = "ab" * 32


def mount_options(argv: list[str]) -> dict[str, dict[str, str]]:
    """The ``--mount`` options of a docker argv, keyed by the directory they are mounted at."""
    options: dict[str, dict[str, str]] = {}
    for option in argv:
        if option.startswith("type=bind,"):
            fields = {}
            for part in option.split(","):
                key, separator, value = part.partition("=")
                fields[key] = value if separator else key  # a bare flag maps to itself
            options[fields["target"]] = fields
    return options


# --------------------------------------------------------------------------
# configuration
# --------------------------------------------------------------------------


def test_a_binary_backend_and_a_docker_backend_are_the_two_modes(tmp_path: Path) -> None:
    binary = Ns3BackendConfig.binary(tmp_path / "wsim_engine")
    docker = Ns3BackendConfig.docker(IMAGE)
    assert binary.mode == "binary"
    assert docker.mode == "docker"
    assert binary.binary_path == tmp_path / "wsim_engine"
    assert docker.image_ref == IMAGE
    assert docker.platform == "linux/amd64"
    assert Ns3BackendConfig.docker(IMAGE, platform="linux/arm64").platform == "linux/arm64"
    assert "registry.example.com" in repr(docker) and "docker" in repr(docker)


@pytest.mark.parametrize(
    "reference",
    [
        "registry.example.com:5000/wsim-engine@sha256:" + DIGEST_HEX,
        "registry.example.com:5000/wsim-engine:ns-3.43@sha256:" + DIGEST_HEX,
        "localhost:5000/wsim/engine@sha256:" + DIGEST_HEX,
    ],
    ids=["registry on a port", "registry on a port, with a tag", "localhost on a port"],
)
def test_a_digest_pinned_reference_may_name_a_registry_on_a_port(reference: str) -> None:
    """A private registry usually listens on a port of its own; Docker addresses its images like
    any others, so the reference must carry the port."""
    assert Ns3BackendConfig.docker(reference).image_ref == reference


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({}, "binary_path"),
        ({"binary_path": "/bin/true", "image_ref": IMAGE}, "binary_path"),
        ({"image_ref": "registry/wsim-engine:ns-3.43"}, "image_ref"),
        ({"image_ref": f"registry/wsim-engine@{DIGEST_HEX}"}, "image_ref"),
        ({"image_ref": f"registry/wsim-engine@sha512:{DIGEST_HEX}"}, "image_ref"),
        ({"image_ref": "Registry/Wsim-Engine@sha256:" + "ab" * 32}, "image_ref"),
        ({"image_ref": "wsim-engine@sha256:" + "AB" * 32}, "image_ref"),
        ({"image_ref": f"wsim-engine@sha256:{DIGEST_HEX[:-1]}"}, "image_ref"),
        ({"image_ref": f"registry.example.com:/wsim-engine@sha256:{DIGEST_HEX}"}, "image_ref"),
        ({"image_ref": f"registry.example.com:port/wsim-engine@sha256:{DIGEST_HEX}"}, "image_ref"),
        (
            {"image_ref": "registry.example.com:5000:1/wsim-engine@sha256:" + DIGEST_HEX},
            "image_ref",
        ),
    ],
    ids=[
        "nothing",
        "both",
        "tag only",
        "digest without algorithm",
        "not sha256",
        "uppercase repository",
        "uppercase digest",
        "short digest",
        "empty port",
        "port that is not a number",
        "a second port",
    ],
)
def test_exactly_one_reachable_engine_must_be_named(
    overrides: dict[str, object], field: str
) -> None:
    """The engine must be reachable, by exactly one route, through a digest-pinned image."""
    with pytest.raises(SchemaValidationError) as invalid:
        Ns3BackendConfig(**overrides)  # type: ignore[arg-type]
    assert invalid.value.details["field"] == field
    assert invalid.value.http_status == 400


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"platform": "linux/riscv64"}, "platform"),
        ({"platform": "amd64"}, "platform"),
        ({"timeout_s": 0}, "timeout_s"),
        ({"timeout_s": -1.0}, "timeout_s"),
        ({"timeout_s": float("inf")}, "timeout_s"),
        ({"timeout_s": float("nan")}, "timeout_s"),
        ({"timeout_s": True}, "timeout_s"),
        ({"timeout_s": "5"}, "timeout_s"),
        ({"terminate_grace_s": -0.5}, "terminate_grace_s"),
        ({"portable_ir_mirror": "yes"}, "portable_ir_mirror"),
    ],
)
def test_invalid_settings_are_refused_when_the_backend_is_created(
    overrides: dict[str, object], field: str
) -> None:
    with pytest.raises(SchemaValidationError) as invalid:
        Ns3BackendConfig.binary("/bin/true", **overrides)
    assert invalid.value.details["field"] == field


def test_a_zero_termination_grace_is_allowed(tmp_path: Path) -> None:
    backend = Ns3BackendConfig.binary(tmp_path / "wsim_engine", terminate_grace_s=0)
    assert backend.terminate_grace_s == 0.0


def test_a_backend_cannot_be_changed_after_it_is_created(tmp_path: Path) -> None:
    backend = Ns3BackendConfig.binary(tmp_path / "wsim_engine")
    with pytest.raises(AttributeError):
        backend.timeout_s = 1.0  # type: ignore[misc]


# --------------------------------------------------------------------------
# the commands
# --------------------------------------------------------------------------


def test_binary_mode_starts_the_engine_directly(tmp_path: Path) -> None:
    backend = Ns3BackendConfig.binary(tmp_path / "wsim_engine")
    argv = build_engine_command(
        backend,
        plan_path=tmp_path / "plan" / "build_plan.json",
        ir_dir=tmp_path / "ir",
        out_dir=tmp_path / "out",
        seed=42,
        serve=True,
    )
    assert argv == [
        str(tmp_path / "wsim_engine"),
        "--run",
        "--plan",
        str(tmp_path / "plan" / "build_plan.json"),
        "--seed",
        "42",
        "--out-dir",
        str(tmp_path / "out"),
        "--ir-dir",
        str(tmp_path / "ir"),
        "--serve",
    ]
    # Without Materialized IR the engine is not pointed at a directory; batch mode drops --serve.
    batch = build_engine_command(
        backend, plan_path=tmp_path / "p", ir_dir=None, out_dir=tmp_path / "o", seed=7, serve=False
    )
    assert "--ir-dir" not in batch and "--serve" not in batch
    assert batch[batch.index("--seed") + 1] == "7"
    assert build_engine_export_command(backend) == [
        str(tmp_path / "wsim_engine"),
        "--export-manifest",
    ]


@pytest.mark.parametrize(
    "awkward", ["a b", "a;b", "a$(b)", "a`b`", "a|b", "a\nb", "a'b", 'a"b', "a b/../.."]
)
def test_a_path_never_becomes_more_than_one_argument(tmp_path: Path, awkward: str) -> None:
    """Paths are passed through as they are; none of them is ever given to a shell."""
    backend = Ns3BackendConfig.binary(tmp_path / "wsim engine;rm -rf /")
    argv = build_engine_command(
        backend,
        plan_path=tmp_path / f"{awkward}.json",
        ir_dir=None,
        out_dir=tmp_path / awkward,
        seed=1,
        serve=False,
    )
    assert argv[0] == str(tmp_path / "wsim engine;rm -rf /")
    assert argv[argv.index("--plan") + 1] == str(tmp_path / f"{awkward}.json")
    assert argv[argv.index("--out-dir") + 1] == str(tmp_path / awkward)


def docker_backend(tmp_path: Path, docker: Path | None = None) -> Ns3BackendConfig:
    return Ns3BackendConfig.docker(IMAGE, docker_path=docker or tmp_path / "docker", timeout_s=30.0)


def test_docker_run_command_is_a_locked_down_container(tmp_path: Path) -> None:
    plan_dir, ir_dir, out_dir = (tmp_path / name for name in ("plan", "ir", "out"))
    for directory in (plan_dir, ir_dir, out_dir):
        directory.mkdir()
    argv = build_docker_run_command(
        docker_backend(tmp_path),
        plan_dir=plan_dir,
        ir_dir=ir_dir,
        out_dir=out_dir,
        seed=42,
        container_name="wsim-ns3-7-1",
    )
    assert argv[0] == str(tmp_path / "docker")
    assert argv[1] == "run"
    assert "--rm" in argv and "--init" in argv
    assert argv[argv.index("--name") + 1] == "wsim-ns3-7-1"
    assert argv[argv.index("--pull") + 1] == "never"
    assert argv[argv.index("--platform") + 1] == "linux/amd64"
    assert argv[argv.index("--network") + 1] == "none"
    assert "--read-only" in argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--security-opt") + 1] == "no-new-privileges"
    assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    # The image is the pinned reference, whole.
    image_position = argv.index(IMAGE)
    assert argv[image_position + 1 :] == [
        "--run",
        "--plan",
        f"{CONTAINER_PLAN_DIR}/build_plan.json",
        "--seed",
        "42",
        "--out-dir",
        CONTAINER_OUT_DIR,
        "--ir-dir",
        CONTAINER_IR_DIR,
        "--serve",
    ]
    # The protocol needs stdin, which stays open only in serve mode.
    assert "-i" in argv
    assert all(argument != "--privileged" for argument in argv)


def test_docker_mounts_are_exactly_three_and_least_privilege(tmp_path: Path) -> None:
    plan_dir, ir_dir, out_dir = (tmp_path / name for name in ("plan", "ir", "out"))
    for directory in (plan_dir, ir_dir, out_dir):
        directory.mkdir()
    argv = build_docker_run_command(
        docker_backend(tmp_path),
        plan_dir=plan_dir,
        ir_dir=ir_dir,
        out_dir=out_dir,
        seed=1,
        container_name="wsim-ns3-1-1",
    )
    mounts = mount_options(argv)
    assert set(mounts) == {CONTAINER_PLAN_DIR, CONTAINER_IR_DIR, CONTAINER_OUT_DIR}
    for target, source in (
        (CONTAINER_PLAN_DIR, plan_dir),
        (CONTAINER_IR_DIR, ir_dir),
        (CONTAINER_OUT_DIR, out_dir),
    ):
        options = mounts[target]
        assert options["type"] == "bind"
        assert Path(options["source"]) == source.resolve()
        assert options["target"] == target
    # Inputs are read-only; only the output directory is writable.
    assert "readonly" in mounts[CONTAINER_PLAN_DIR]
    assert "readonly" in mounts[CONTAINER_IR_DIR]
    assert "readonly" not in mounts[CONTAINER_OUT_DIR]
    # No host path reaches the engine: it sees the container paths only.
    engine_arguments = argv[argv.index(IMAGE) + 1 :]
    assert all(str(tmp_path) not in argument for argument in engine_arguments)


def test_docker_batch_mode_keeps_stdin_closed(tmp_path: Path) -> None:
    argv = build_docker_run_command(
        docker_backend(tmp_path),
        plan_dir=tmp_path,
        ir_dir=tmp_path,
        out_dir=tmp_path,
        seed=1,
        container_name="wsim-ns3-1-1",
        serve=False,
    )
    assert "-i" not in argv
    assert "--serve" not in argv


@pytest.mark.parametrize(
    ("directory", "reported"),
    [(Path("relative/run"), "absolute"), (Path("/tmp/a,b/run"), "commas")],
    ids=["relative", "comma"],
)
def test_docker_mode_refuses_directories_it_cannot_mount(
    tmp_path: Path, directory: Path, reported: str
) -> None:
    with pytest.raises(SchemaValidationError) as invalid:
        build_docker_run_command(
            docker_backend(tmp_path),
            plan_dir=directory,
            ir_dir=tmp_path,
            out_dir=tmp_path,
            seed=1,
            container_name="wsim-ns3-1-1",
        )
    assert reported in invalid.value.message
    assert invalid.value.details["directory"] == str(directory)


def test_docker_mode_refuses_a_container_name_that_is_not_a_name(tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError):
        build_docker_run_command(
            docker_backend(tmp_path),
            plan_dir=tmp_path,
            ir_dir=tmp_path,
            out_dir=tmp_path,
            seed=1,
            container_name="--privileged x",
        )


def test_docker_manifest_export_runs_under_the_same_restrictions(tmp_path: Path) -> None:
    argv = docker_export_manifest_command(docker_backend(tmp_path))
    assert argv[0] == str(tmp_path / "docker")
    assert argv[argv.index("--network") + 1] == "none"
    assert "--read-only" in argv and argv[argv.index("--pull") + 1] == "never"
    assert argv[-2:] == [IMAGE, "--export-manifest"]


# --------------------------------------------------------------------------
# Docker mode, end to end through a stand-in docker client
# --------------------------------------------------------------------------


def docker_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **overrides: Any
) -> tuple[Ns3EngineAdapter, Path]:
    """An adapter in Docker mode whose ``docker`` is the stand-in client; returns it and the log."""
    log = tmp_path / "docker.log"
    engine = support.make_stub(tmp_path)
    docker = support.make_fake_docker(tmp_path)
    (tmp_path / "docker-state").mkdir(exist_ok=True)
    for name, value in support.docker_environment(engine, log, tmp_path / "docker-state").items():
        monkeypatch.setenv(name, value)
    config = Ns3BackendConfig.docker(
        IMAGE,
        docker_path=docker,
        workspace_root=tmp_path,
        **{"timeout_s": 30.0, **overrides},
    )
    return Ns3EngineAdapter(config), log


def container_name_of(run_argv: list[str]) -> str:
    return run_argv[run_argv.index("--name") + 1]


def removals_in(log: Path) -> list[list[str]]:
    """Every ``docker rm`` the stand-in client was asked to run."""
    return [record.argv for record in support.recorded(log) if record.argv[0] == "rm"]


def last_run_in(log: Path) -> list[str]:
    """The most recent ``docker run`` the stand-in client was asked for."""
    runs = [record.argv for record in support.recorded(log) if record.argv[0] == "run"]
    assert runs, "the engine was never started"
    return runs[-1]


def test_docker_mode_runs_the_whole_lifecycle_in_the_container_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, log = docker_adapter(tmp_path, monkeypatch)
    plan = support.compiled_plan()
    assert adapter.capability_manifest() == load_bundled_capability_manifest()
    assert (
        adapter.engine_image_digest() == IMAGE
    )  # the digest-pinned reference identifies the build

    adapter.prepare(plan, {}, 42)
    run_directory = adapter.workspace
    assert run_directory is not None and run_directory.parent == tmp_path
    adapter.step_until(0.1)
    views = adapter.snapshot_views(["node:b"])
    adapter.apply_knob_commit(support.tx_power_commit())
    adapter.step_until(0.2)
    output = adapter.collect_results()
    adapter.close()

    assert output.metrics_summary.total_e2e_packets_delivered == 10
    assert output.metrics_summary.control_decisions_count == 1
    assert views["node:b"].sim_time_s == 0.1
    assert run_directory is not None and not run_directory.exists()
    # Two container runs: the manifest export, then the run itself.
    records = support.recorded(log)
    assert [record.argv[0] for record in records] == ["run", "run"]
    run_argv = last_run_in(log)
    assert run_argv[run_argv.index("--name") + 1].startswith("wsim-ns3-")
    engine_arguments = run_argv[run_argv.index(IMAGE) + 1 :]
    assert f"{CONTAINER_PLAN_DIR}/{PLAN_FILE_NAME}" in engine_arguments
    assert str(tmp_path) not in " ".join(engine_arguments)  # the engine never sees a host path
    # Only the run's own output directory is mounted writable.
    assert mount_options(run_argv)[CONTAINER_OUT_DIR]["source"] == str(run_directory / "out")


def test_docker_mode_writes_results_the_host_can_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine writes into the mounted output directory; the adapter reads it on the host."""
    adapter, _ = docker_adapter(tmp_path, monkeypatch)
    adapter.prepare(support.compiled_plan(), {}, 42)
    adapter.step_until(0.2)
    run_directory = adapter.workspace
    assert run_directory is not None
    result_path = run_directory / "out" / "run_result.json"
    assert not result_path.exists()  # nothing is written before the engine is asked for it
    output = adapter.collect_results()
    assert result_path.is_file()
    assert output.termination_reason == "completed"
    adapter.close()


def test_docker_mode_verifies_materialized_ir_before_mounting_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, log = docker_adapter(tmp_path, monkeypatch)
    artifact, ir_path = support.per_table(tmp_path / "store")
    plan = support.with_per_table(support.compiled_plan(), artifact)
    adapter.prepare(plan, {artifact.ir_id: ir_path}, 42)
    adapter.step_until(0.2)
    adapter.collect_results()
    adapter.close()
    run_argv = last_run_in(log)
    mounts = mount_options(run_argv)
    # The IR directory handed to the container is the run's own copy, mounted read-only.
    assert mounts[CONTAINER_IR_DIR]["source"].endswith("ir")
    assert "readonly" in mounts[CONTAINER_IR_DIR]


def test_a_container_that_survives_termination_is_killed_and_removed_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Two programs start in Docker mode (the client and the engine), so the budget leaves room
    # for a loaded machine to start them, and the stub then stays silent well beyond it.
    adapter, log = docker_adapter(
        tmp_path, monkeypatch, timeout_s=2.5, terminate_grace_s=0.5, manifest_path=BUNDLED_MANIFEST
    )
    pids = tmp_path / "pids"
    support.stub_config_file(
        tmp_path, {"ignore_sigterm": True, "record_pid_to": str(pids), "step": {"sleep_s": 60.0}}
    )
    adapter.prepare(support.compiled_plan(), {}, 42)
    engine_pid = int(pids.read_text().splitlines()[-1])
    with pytest.raises(EngineExecutionError) as timed_out:
        adapter.step_until(0.1)
    assert timed_out.value.details["reason"] == "timeout"
    # The engine ignored the request to terminate, so it was killed and its container removed
    # by the name it was started with.
    run_argv = last_run_in(log)
    assert removals_in(log) == [["rm", "-f", container_name_of(run_argv)]]
    _wait_until_gone(engine_pid)
    adapter.close()
    assert removals_in(log) == [["rm", "-f", container_name_of(run_argv)]]


def test_close_stops_a_container_that_ignores_a_polite_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stubborn engine is stopped on close() too: terminated, then killed, then removed."""
    adapter, log = docker_adapter(tmp_path, monkeypatch, terminate_grace_s=0.3)
    pids = tmp_path / "pids"
    support.stub_config_file(
        tmp_path,
        {"ignore_sigterm": True, "ignore_close": True, "record_pid_to": str(pids)},
    )
    adapter.prepare(support.compiled_plan(), {}, 42)
    engine_pid = int(pids.read_text().splitlines()[-1])
    run_argv = last_run_in(log)
    adapter.close()
    assert removals_in(log) == [["rm", "-f", container_name_of(run_argv)]]
    _wait_until_gone(engine_pid)


def _wait_until_gone(pid: int, seconds: float = 10.0) -> None:
    """Assert a process has ended, giving the operating system a moment to reap it."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            pass
        time.sleep(0.05)
    raise AssertionError(f"process {pid} is still running")
