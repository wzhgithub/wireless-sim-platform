"""The backend configuration, the launch commands, and what the probe reports on this host.

These are the tests of the container's isolation: every option the Dockerfile and the design
promise is an argument of the command the adapter starts, and nothing that reaches a command
line can carry a comma or a line break into a mount.
"""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

from wsim.contracts import EngineBackendKind, EngineExecutionError, SchemaValidationError
from wsim.contracts.twin import EngineBackendStatus
from wsim.engine_lena import LenaBackendConfig, probe_lena_backend
from wsim.engine_lena.backend import (
    CONTAINER_IN_DIR,
    CONTAINER_NAME_PREFIX,
    CONTAINER_OUT_DIR,
    SUPPORTED_PLATFORMS,
    build_binary_command,
    build_docker_run_command,
    remove_container,
)

from . import fake_docker as fake_docker_client
from .conftest import DIGEST, IMAGE_REF, DockerRig

SHA256_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
SHELL_WORDS = {"sh", "bash", "dash", "zsh", "cmd", "powershell"}


def docker_config(**overrides: object) -> LenaBackendConfig:
    return LenaBackendConfig.docker(IMAGE_REF, **overrides)  # type: ignore[arg-type]


def test_a_backend_is_run_by_a_digest_pinned_image_or_by_a_local_executable() -> None:
    pinned = docker_config()
    local = LenaBackendConfig.binary(Path("/opt/wsim-lena-runner"))

    assert pinned.image_ref == IMAGE_REF
    assert pinned.binary_path is None
    assert pinned.platform == "linux/amd64"
    assert local.binary_path == Path("/opt/wsim-lena-runner")
    assert local.image_ref is None


def test_a_backend_cannot_be_changed_after_it_is_built() -> None:
    config = docker_config()

    with pytest.raises(dataclasses.FrozenInstanceError):
        config.timeout_s = 1.0  # type: ignore[misc]


@pytest.mark.parametrize(
    "image_ref",
    [
        "registry.invalid/wsim/ns3-lena:5.4",  # a tag alone can be moved to another image
        "registry.invalid/wsim/ns3-lena",
        "registry.invalid/wsim/ns3-lena@sha256:abcd",  # not a sha256 digest
        "registry.invalid/wsim/ns3-lena@sha256:" + "A" * 64,  # not lowercase hex
        "registry.invalid/wsim/ns3-lena@sha256:" + "a" * 63,
        "registry.invalid/wsim/ns3-lena:5.4@md5:" + "a" * 32,
        IMAGE_REF + "\n",
        "-registry.invalid/wsim/ns3-lena@sha256:" + DIGEST,
    ],
)
def test_an_image_that_is_not_pinned_by_a_sha256_digest_is_refused(image_ref: str) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        LenaBackendConfig.docker(image_ref)

    assert refused.value.details["field"] == "image_ref"
    assert refused.value.http_status == 400


def test_exactly_one_of_an_executable_and_an_image_is_given() -> None:
    with pytest.raises(SchemaValidationError):
        LenaBackendConfig()
    with pytest.raises(SchemaValidationError):
        LenaBackendConfig(binary_path=Path("/bin/true"), image_ref=IMAGE_REF)


@pytest.mark.parametrize("platform", ["linux/riscv64", "darwin/arm64", "linux/amd64 ", "", "any"])
def test_an_image_platform_the_image_is_not_built_for_is_refused(platform: str) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        docker_config(platform=platform)

    assert refused.value.details["field"] == "platform"


def test_the_two_architectures_the_image_is_built_for_are_accepted() -> None:
    assert frozenset({"linux/amd64", "linux/arm64"}) == SUPPORTED_PLATFORMS
    for platform in sorted(SUPPORTED_PLATFORMS):
        assert docker_config(platform=platform).platform == platform


@pytest.mark.parametrize("character", [",", "\n", "\r"])
@pytest.mark.parametrize("field", ["workspace_root", "binary_path", "docker_path"])
def test_a_path_that_could_change_a_mount_or_a_command_is_refused(
    field: str, character: str
) -> None:
    poisoned = f"/srv/ws{character}im"
    builds = {
        "workspace_root": lambda: docker_config(workspace_root=Path(poisoned + "/runs")),
        "binary_path": lambda: LenaBackendConfig.binary(Path(poisoned + "/runner")),
        "docker_path": lambda: docker_config(docker_path=Path(poisoned + "/docker")),
    }

    with pytest.raises(SchemaValidationError) as refused:
        builds[field]()

    assert refused.value.details["field"] == field


@pytest.mark.parametrize(
    "timeout",
    [-1.0, 0.0, float("nan"), float("inf"), float("-inf"), True, "30", None],
)
def test_a_timeout_that_is_not_a_positive_finite_number_is_refused(timeout: object) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        docker_config(timeout_s=timeout)

    assert refused.value.details["field"] == "timeout_s"


@pytest.mark.parametrize("grace", [-0.5, float("nan"), float("inf"), False, "1"])
def test_a_termination_grace_that_is_not_a_finite_non_negative_number_is_refused(
    grace: object,
) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        docker_config(terminate_grace_s=grace)

    assert refused.value.details["field"] == "terminate_grace_s"


def test_a_relative_workspace_root_is_refused_as_docker_would_mount_a_volume_of_that_name() -> None:
    with pytest.raises(SchemaValidationError) as refused:
        docker_config(workspace_root=Path("engine_runs"))

    assert refused.value.details["field"] == "workspace_root"


def test_a_command_may_have_a_deadline_of_its_own_but_only_one_of_the_nine() -> None:
    config = docker_config(command_timeouts={"step_until": 900.0, "hello": 30.0})

    assert config.command_timeouts["step_until"] == 900.0

    with pytest.raises(SchemaValidationError) as unknown_command:
        docker_config(command_timeouts={"reboot": 1.0})
    with pytest.raises(SchemaValidationError) as not_a_number:
        docker_config(command_timeouts={"hello": 0})
    assert unknown_command.value.details["field"] == "command_timeouts"
    assert not_a_number.value.details["field"] == "command_timeouts"


# ---------------------------------------------------------------------------
# The launch commands
# ---------------------------------------------------------------------------


def container_command(**overrides: object) -> list[str]:
    settings: dict[str, object] = {
        "run_id": "run-3f9a1c2d-4242-7",
        "in_dir": Path("/srv/wsim/engine_runs/run-7/in"),
        "out_dir": Path("/srv/wsim/engine_runs/run-7/out"),
        "seed": 42,
    }
    settings.update(overrides)
    return build_docker_run_command(docker_config(), **settings)  # type: ignore[arg-type]


def test_the_container_is_started_alone_locked_down_and_under_its_run_name(tmp_path: Path) -> None:
    run_dir = tmp_path / "engine_runs" / "run-7"

    command = container_command(in_dir=run_dir / "in", out_dir=run_dir / "out")

    assert command[:2] == ["docker", "run"]
    for option in ("--rm", "-i", "--network=none", "--read-only", "--cap-drop=ALL"):
        assert option in command, option
    # Inside a container the first process ignores SIGTERM unless it handles it, and ns-3 does
    # not: --init puts a process in front of the engine that forwards the signal to it, so that
    # asking the engine to stop works before anything has to be killed.
    assert "--init" in command
    assert command[command.index("--name") + 1] == CONTAINER_NAME_PREFIX + "run-3f9a1c2d-4242-7"
    mounts = [command[index + 1] for index, item in enumerate(command) if item == "-v"]
    assert f"{(run_dir / 'in').resolve()}:{CONTAINER_IN_DIR}:ro" in mounts
    assert f"{(run_dir / 'out').resolve()}:{CONTAINER_OUT_DIR}:rw" in mounts
    assert len(mounts) == 2  # the run directory is all the container may see
    # Nothing follows the image but the engine's own arguments, so no option can be
    # handed to the engine as an argument, nor an argument to Docker as an option.
    image_at = command.index(IMAGE_REF)
    assert command[image_at + 1 :] == ["--serve", "--work-dir", "/work", "--seed", "42"]
    assert "--pull" in command and command[command.index("--pull") + 1] == "never"
    assert "--platform" in command and command[command.index("--platform") + 1] == "linux/amd64"


def test_the_container_runs_as_the_invoking_user_so_its_files_belong_to_that_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("wsim.engine_lena.backend.os.getuid", lambda: 501, raising=False)
    monkeypatch.setattr("wsim.engine_lena.backend.os.getgid", lambda: 20, raising=False)

    command = container_command()

    assert command[command.index("--user") + 1] == "501:20"


def test_no_shell_stands_between_the_adapter_and_the_engine() -> None:
    command = container_command()

    assert not SHELL_WORDS & set(command)
    assert "-c" not in command and "/bin/" not in " ".join(command)


def test_the_container_command_depends_on_nothing_but_its_inputs() -> None:
    assert container_command() == container_command()
    other = container_command(run_id="run-9", seed=43)
    assert other != container_command()
    assert other[other.index("--name") + 1] == CONTAINER_NAME_PREFIX + "run-9"
    assert other[-1] == "43"


@pytest.mark.parametrize("run_id", ["", "Run 7", "a/b", "a,b", "a\nb", "-lead", "a" * 200, 7])
def test_a_container_name_is_refused_unless_it_is_a_plain_safe_name(run_id: object) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        container_command(run_id=run_id)

    assert refused.value.details["field"] == "run_id"


@pytest.mark.parametrize("seed", [-1, 2**64, 1.5, True, "42"])
def test_the_seed_on_the_command_line_is_a_64_bit_unsigned_integer(seed: object) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        container_command(seed=seed)

    assert refused.value.details["field"] == "seed"
    assert container_command(seed=2**64 - 1)[-1] == str(2**64 - 1)


@pytest.mark.parametrize("directory", [Path("relative/out"), Path("/srv/a,b/out")])
def test_a_mount_source_must_be_an_absolute_path_without_commas(directory: Path) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        container_command(out_dir=directory)

    assert refused.value.details["field"] == "out_dir"


def test_a_container_command_needs_an_image_backend() -> None:
    config = LenaBackendConfig.binary(Path("/opt/wsim-lena-runner"))

    with pytest.raises(SchemaValidationError) as refused:
        build_docker_run_command(
            config, run_id="run-7", in_dir=Path("/srv/in"), out_dir=Path("/srv/out"), seed=42
        )

    assert refused.value.details["field"] == "image_ref"


def test_a_local_engine_is_started_by_its_own_path_with_the_work_directory_of_the_run() -> None:
    config = LenaBackendConfig.binary(Path("/opt/wsim-lena-runner"))

    command = build_binary_command(config, work_dir=Path("/srv/wsim/engine_runs/run-7"), seed=42)

    assert command == [
        "/opt/wsim-lena-runner",
        "--serve",
        "--work-dir",
        "/srv/wsim/engine_runs/run-7",
        "--seed",
        "42",
    ]
    with pytest.raises(SchemaValidationError):
        build_binary_command(config, work_dir=Path("/srv/run"), seed=-1)
    with pytest.raises(SchemaValidationError):
        build_binary_command(docker_config(), work_dir=Path("/srv/run"), seed=1)


# ---------------------------------------------------------------------------
# What the probe reports about this host
# ---------------------------------------------------------------------------


def test_the_engine_of_a_local_backend_that_is_not_installed_cannot_be_run(tmp_path: Path) -> None:
    status = probe_lena_backend(
        LenaBackendConfig.binary(tmp_path / "missing" / "wsim-lena-runner"), handshake=False
    )

    assert isinstance(status, EngineBackendStatus)
    assert status.backend is EngineBackendKind.NS3_5G_LENA
    assert status.available is False
    assert status.reason == "binary_not_found"
    assert status.engine_capability_api is None


def test_a_local_backend_whose_executable_cannot_be_run_is_said_so(tmp_path: Path) -> None:
    (tmp_path / "runner").write_text("#!/bin/sh\n", encoding="utf-8")
    (tmp_path / "runner").chmod(0o644)

    status = probe_lena_backend(LenaBackendConfig.binary(tmp_path / "runner"), handshake=False)

    assert (status.available, status.reason) == (False, "binary_not_executable")


def test_a_local_backend_that_is_installed_is_available_before_it_is_ever_started(
    tmp_path: Path,
) -> None:
    runner = tmp_path / "runner"
    runner.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    runner.chmod(0o755)

    status = probe_lena_backend(LenaBackendConfig.binary(runner), handshake=False)

    assert (status.available, status.reason) == (True, "available")
    assert SHA256_DIGEST.fullmatch(status.image_digest or "")


def test_a_container_backend_without_a_docker_client_cannot_be_run(tmp_path: Path) -> None:
    config = docker_config(docker_path=tmp_path / "nowhere" / "docker")

    status = probe_lena_backend(config, handshake=False)

    assert (status.available, status.reason) == (False, "docker_not_found")
    assert status.image_digest == f"sha256:{DIGEST}"


@pytest.mark.parametrize(
    ("image_state", "reason"),
    [("missing", "docker_image_not_found"), ("daemon_down", "docker_daemon_unreachable")],
)
def test_a_container_backend_whose_image_or_daemon_is_missing_cannot_be_run(
    fake_docker: DockerRig, image_state: str, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WSIM_FAKE_DOCKER_IMAGE", image_state)
    config = docker_config(docker_path=fake_docker.executable)

    status = probe_lena_backend(config, handshake=False)

    assert (status.available, status.reason) == (False, reason)
    assert status.image_digest == f"sha256:{DIGEST}"
    assert len(fake_docker.invocations("image")) == 1


def test_a_container_backend_whose_image_is_present_is_available_before_it_is_ever_started(
    fake_docker: DockerRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WSIM_FAKE_DOCKER_IMAGE", "present")
    config = docker_config(docker_path=fake_docker.executable)

    status = probe_lena_backend(config, handshake=False)

    assert (status.available, status.reason) == (True, "available")
    assert status.image_digest == f"sha256:{DIGEST}"
    assert status.engine_capability_api is None
    assert fake_docker.invocations("run") == []


# ---------------------------------------------------------------------------
# Removing a container
# ---------------------------------------------------------------------------


def test_a_container_is_removed_by_name_and_with_force(fake_docker: DockerRig) -> None:
    remove_container(docker_config(docker_path=fake_docker.executable), "wsim-lena-run-7")

    assert fake_docker.removed_containers() == ["wsim-lena-run-7"]
    assert fake_docker.invocations("rm")[0]["forced"] is True


def test_a_container_that_is_already_gone_counts_as_removed(fake_docker: DockerRig) -> None:
    """A container that ended by itself was removed on its way out; nothing is left to do."""

    remove_container(docker_config(docker_path=fake_docker.executable), "wsim-lena-nowhere")


@pytest.mark.parametrize("refusal", ["refuses", "daemon_down"])
def test_a_container_the_docker_client_cannot_remove_is_reported_as_maybe_still_running(
    fake_docker: DockerRig, refusal: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(fake_docker_client.ENV_REMOVAL, refusal)

    with pytest.raises(EngineExecutionError) as failed:
        remove_container(docker_config(docker_path=fake_docker.executable), "wsim-lena-run-7")

    assert failed.value.details["reason"] == "container_cleanup_failed"
    assert failed.value.details["container"] == "wsim-lena-run-7"
    assert failed.value.http_status == 500


def test_a_docker_client_that_cannot_be_run_cannot_vouch_for_a_container(tmp_path: Path) -> None:
    config = docker_config(docker_path=tmp_path / "nowhere" / "docker")

    with pytest.raises(EngineExecutionError) as failed:
        remove_container(config, "wsim-lena-run-7")

    assert failed.value.details["reason"] == "container_cleanup_failed"
