"""Where the ``ns-3 + 5G-LENA`` engine runs, and how it is invoked.

The engine is one program, ``wsim-lena-runner``, and speaks the same control protocol wherever
it runs; only the way it is reached differs.

* **Binary mode** runs a ``wsim-lena-runner`` installed on this host.
* **Docker mode** runs an image pinned by digest through ``docker run``. The container gets no
  network, a read-only root filesystem and no capabilities, and exactly two bind mounts: the
  run's input directory, read-only, and its output directory, writable. It is never pulled: an
  image reference that is not present on the host is reported as unavailable, so a run cannot
  change with a registry.
* **Service mode** starts nothing. It reaches the engine service (ADR-0016), which runs beside the
  gateway and serves many runs at once, each in a runner process of its own, over a socket file
  in a work directory that the gateway and the service both mount. :mod:`wsim.engine_lena.service`
  is the gateway's side of that conversation. A run's directory is made under that work directory,
  where the service reads it.

Commands are always built as argument lists and started without a shell, so no path, node id or
plan content can ever be interpreted as shell syntax. A path that reaches a command line may
contain neither a comma nor a line break: inside a ``-v`` option a comma ends the source and
starts an option.

The container runs as the invoking user. It can then read and write exactly what that user
could, the files it writes belong to that user, and the run directory needs no widening of its
permissions: the store keeps its objects readable by their owner alone, and a hard link to such
an object is enough to hand it to the engine.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from wsim.contracts import (
    EngineExecutionError,
    EngineUnavailableError,
    SchemaValidationError,
)
from wsim.contracts.enums import EngineBackendKind
from wsim.contracts.twin import EngineBackendStatus
from wsim.engine_lena.protocol import COMMANDS, engine_unavailable, quoted
from wsim.store.artifacts import sha256_of_file

#: Where the run directory is mounted in the container, and its two directories.
CONTAINER_WORK_DIR = "/work"
CONTAINER_IN_DIR = "/work/in"
CONTAINER_OUT_DIR = "/work/out"

#: Path of the engine inside the image, which is also the image's entry point.
CONTAINER_RUNNER_PATH = "/usr/local/bin/wsim-lena-runner"

#: Every container the adapter starts is named with this prefix and the run's id.
CONTAINER_NAME_PREFIX = "wsim-lena-"

#: Where, under the work directory of the engine service, the run directories are made in
#: service mode.
SERVICE_RUNS_DIR_NAME = "runs"

#: The two architectures the engine image is built for.
SUPPORTED_PLATFORMS: frozenset[str] = frozenset({"linux/amd64", "linux/arm64"})

DEFAULT_PLATFORM = "linux/amd64"
#: Wall-clock budget of one engine command, in seconds, unless a command has its own.
DEFAULT_TIMEOUT_S = 300.0
#: Seconds an engine process gets to exit after being asked to, before it is killed.
DEFAULT_TERMINATE_GRACE_S = 3.0
#: Wall-clock budget of one short Docker client command (an image lookup, a container removal).
DOCKER_CLI_TIMEOUT_S = 60.0

#: A seed reaches the engine on its command line as a 64-bit unsigned integer.
SEED_LOWEST = 0
SEED_HIGHEST = 2**64 - 1

# A Docker reference pinned by digest: a repository — a registry host, with its port when it
# listens on one, and a path — an optional tag, and the sha256 of the image. Only the digest
# makes a run reproducible (ADR-0009); a tag alone can be moved.
# As in Docker, a port belongs to the registry host only when a repository path follows it:
# "localhost:5000/engine@sha256:…" names the registry localhost:5000, whereas
# "localhost:5000@sha256:…" is the repository "localhost" with the tag "5000" on the default
# registry — a valid reference to another image than it appears to name.
_IMAGE_REFERENCE = re.compile(
    r"^(?P<name>[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*(?::[0-9]+)?"
    r"(?:/[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*)*)"
    r"(?::(?P<tag>[\w][\w.-]{0,127}))?"
    r"@sha256:(?P<digest>[0-9a-f]{64})$"
)
_SHA256_PREFIX = "sha256:"

#: The id of a run as it appears in a container name: lowercase letters, digits and dashes.
_RUN_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,95}$")
_UNSAFE_IN_COMMAND = re.compile(r"[,\n\r]")
_DOCKER_DAEMON_SILENT = "Cannot connect to the Docker daemon"


def _invalid(field: str, message: str, **details: Any) -> SchemaValidationError:
    return SchemaValidationError(
        f"LenaBackendConfig.{field} is invalid: {message}", details={"field": field, **details}
    )


def _check_duration(field: str, value: object, *, allow_zero: bool = False) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(field, "expected a number", found=repr(value))
    if not math.isfinite(value) or value < 0.0 or (value == 0.0 and not allow_zero):
        limit = "at least 0" if allow_zero else "greater than 0"
        raise _invalid(field, f"expected a finite number {limit}", found=value)


def _check_path(field: str, value: object, *, absolute: bool = False) -> None:
    if not isinstance(value, (str, Path)) or not str(value):
        raise _invalid(field, "expected a path", found=repr(value))
    text = str(value)
    if _UNSAFE_IN_COMMAND.search(text):
        raise _invalid(
            field,
            "a path on a command line must not contain a comma or a line break",
            found=text,
        )
    if absolute and not Path(text).is_absolute():
        raise _invalid(field, "expected an absolute path", found=text)


def check_seed(seed: object) -> int:
    """Check that ``seed`` is a 64-bit unsigned integer, as the engine takes it.

    @raises SchemaValidationError: when it is not.
    """
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise _invalid("seed", "expected an integer", found=repr(seed))
    if not SEED_LOWEST <= seed <= SEED_HIGHEST:
        raise _invalid(
            "seed", f"expected an integer from {SEED_LOWEST} to {SEED_HIGHEST}", found=seed
        )
    return seed


def container_name(run_id: str) -> str:
    """The name of the container started for the run ``run_id``."""
    return f"{CONTAINER_NAME_PREFIX}{run_id}"


@dataclass(frozen=True, slots=True, kw_only=True)
class LenaBackendConfig:
    """How the ``ns-3 + 5G-LENA`` engine is reached, and how long it may take to answer.

    Build one with :meth:`binary`, :meth:`docker` or :meth:`service`: exactly one of the three ways.
    Every field is validated when the object is created; the first problem raises
    :class:`SchemaValidationError`. Instances are immutable.

    Whether the engine *is* installed is not checked here: a configuration may be built before
    the engine is, and :func:`probe_lena_backend` is what reports whether a host can run it.
    """

    #: Path of the ``wsim-lena-runner`` executable (binary mode).
    binary_path: Path | None = None
    #: Digest-pinned image reference, ``name[:tag]@sha256:<64 hex>`` (Docker mode).
    image_ref: str | None = None
    #: The socket file of the engine service, an absolute path (service mode).
    service_socket: Path | None = None
    #: The work directory the gateway and the engine service both mount, an absolute path on this
    #: host, which is the same path inside the service (service mode).
    service_work_dir: Path | None = None
    #: Image platform to run; one of the two architectures the image is built for.
    platform: str = DEFAULT_PLATFORM
    #: The ``docker`` client executable.
    docker_path: Path = Path("docker")
    #: Absolute directory the run directories are created in; the system temporary directory
    #: when ``None``. Docker shares only some host directories with containers, so on a host
    #: where the temporary directory is not one of them this has to be set.
    workspace_root: Path | None = None
    #: Wall-clock budget of one engine command, in seconds.
    timeout_s: float = DEFAULT_TIMEOUT_S
    #: Seconds an engine process gets to exit after being asked to, before it is killed.
    terminate_grace_s: float = DEFAULT_TERMINATE_GRACE_S
    #: Wall-clock budgets of particular commands, by command name, in place of ``timeout_s``.
    command_timeouts: Mapping[str, float] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        ways = [
            name
            for name, given in (
                ("binary_path", self.binary_path is not None),
                ("image_ref", self.image_ref is not None),
                ("service_socket", self.service_socket is not None),
            )
            if given
        ]
        if len(ways) != 1:
            raise _invalid(
                ways[0] if ways else "binary_path",
                "give exactly one of binary_path, image_ref and service_socket: the engine is"
                " reached in one way"
                if not ways
                else " and ".join(ways)
                + " name the engine at once: the engine is reached in one way",
            )
        if self.image_ref is not None and _IMAGE_REFERENCE.fullmatch(self.image_ref) is None:
            raise _invalid(
                "image_ref",
                "expected a digest-pinned reference such as "
                "'registry/wsim/ns3-lena:5.4@sha256:<64 hex>'; a tag alone is not reproducible",
                image_ref=self.image_ref,
            )
        if self.platform not in SUPPORTED_PLATFORMS:
            raise _invalid(
                "platform",
                "expected one of " + ", ".join(sorted(SUPPORTED_PLATFORMS)),
                platform=self.platform,
            )
        if self.binary_path is not None:
            _check_path("binary_path", self.binary_path)
        _check_path("docker_path", self.docker_path)
        if self.workspace_root is not None:
            _check_path("workspace_root", self.workspace_root, absolute=True)
        if self.service_socket is not None:
            self._check_service()
        elif self.service_work_dir is not None:
            raise _invalid(
                "service_work_dir",
                "service_work_dir is given with service_socket: it is the work directory the"
                " gateway and the engine service both mount",
            )
        _check_duration("timeout_s", self.timeout_s)
        _check_duration("terminate_grace_s", self.terminate_grace_s, allow_zero=True)
        self._check_command_timeouts()

    def _check_service(self) -> None:
        """The engine service is named by its socket and by the work directory both mount."""
        _check_path("service_socket", self.service_socket, absolute=True)
        if self.service_work_dir is None:
            raise _invalid(
                "service_work_dir",
                "the engine service is named by its socket and by the work directory the gateway"
                " and the service both mount",
            )
        _check_path("service_work_dir", self.service_work_dir, absolute=True)
        work_dir = self.service_work_dir.resolve()
        if self.workspace_root is None:
            # The run directories have to be where the service reads them.
            object.__setattr__(
                self, "workspace_root", self.service_work_dir / SERVICE_RUNS_DIR_NAME
            )
            return
        if not self.workspace_root.resolve().is_relative_to(work_dir) or (
            self.workspace_root.resolve() == work_dir
        ):
            raise _invalid(
                "workspace_root",
                "the run directories of the engine service are made inside its work directory",
                workspace_root=str(self.workspace_root),
                service_work_dir=str(self.service_work_dir),
            )
        object.__setattr__(self, "workspace_root", self.workspace_root.resolve())

    def _check_command_timeouts(self) -> None:
        if not isinstance(self.command_timeouts, Mapping):
            raise _invalid("command_timeouts", "expected a mapping from command to seconds")
        for command, timeout in self.command_timeouts.items():
            if command not in COMMANDS:
                raise _invalid(
                    "command_timeouts",
                    f"'{command}' is not a command of the engine control protocol",
                    commands=list(COMMANDS),
                )
            _check_duration("command_timeouts", timeout)
        # Kept as a copy that no caller can change, like every other field of the configuration.
        object.__setattr__(self, "command_timeouts", MappingProxyType(dict(self.command_timeouts)))

    @classmethod
    def binary(cls, binary_path: Path | str, **overrides: Any) -> LenaBackendConfig:
        """Run an engine executable installed on this host."""
        return cls(binary_path=Path(binary_path), **overrides)

    @classmethod
    def docker(
        cls, image_ref: str, *, platform: str = DEFAULT_PLATFORM, **overrides: Any
    ) -> LenaBackendConfig:
        """Run an engine image that is pinned by digest and already present on the host."""
        return cls(image_ref=image_ref, platform=platform, **overrides)

    @classmethod
    def service(
        cls, socket: Path | str, work_dir: Path | str, **overrides: Any
    ) -> LenaBackendConfig:
        """Reach the engine service on its ``socket``, over the work directory ``work_dir``.

        ``work_dir`` is the directory the gateway and the engine service both mount (ADR-0016).
        The run directories are made under it, in a directory named ``runs``, unless
        ``workspace_root`` names another directory inside it.
        """
        return cls(service_socket=Path(socket), service_work_dir=Path(work_dir), **overrides)

    @property
    def mode(self) -> str:
        """Which of the three ways this configuration selects: ``"service"``, ``"docker"`` or
        ``"binary"``."""
        if self.service_socket is not None:
            return "service"
        return "docker" if self.image_ref is not None else "binary"

    def timeout_for(self, command: str) -> float:
        """The wall-clock budget of ``command``, in seconds."""
        return float(self.command_timeouts.get(command, self.timeout_s))


def runner_arguments(seed: int) -> list[str]:
    """The engine's arguments in Docker mode, after the image: the work directory is the mount."""
    return ["--serve", "--work-dir", CONTAINER_WORK_DIR, "--seed", str(check_seed(seed))]


def _check_mount_source(field: str, directory: Path) -> None:
    """A host directory that is safe to name as the source of a ``-v`` mount."""
    _check_path(field, directory, absolute=True)


def _host_user() -> list[str]:
    """``--user uid:gid`` of the invoking user, so the container runs as that user."""
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if getuid is None or getgid is None:  # a platform without POSIX user ids
        return []
    return ["--user", f"{getuid()}:{getgid()}"]


def build_docker_run_command(
    config: LenaBackendConfig,
    *,
    run_id: str,
    in_dir: Path,
    out_dir: Path,
    seed: int,
) -> list[str]:
    """The ``docker run`` argument list of one engine invocation in Docker mode.

    The container may only do what an engine run needs (see the module docstring). Every option
    comes before the image, because anything after the image is an argument of the engine.

    ``--init`` puts a small init process in front of the engine inside the container. The first
    process of a container ignores ``SIGTERM`` unless it handles it, and the engine does not, so
    without it asking the engine to stop never works and every forced stop is a kill.

    @raises SchemaValidationError: when ``config`` is not a Docker configuration, or ``run_id``,
        a directory or the seed could not be put on a command line as they are.
    """
    if config.image_ref is None:
        raise _invalid("image_ref", "Docker mode needs image_ref")
    if not isinstance(run_id, str) or _RUN_ID.fullmatch(run_id) is None:
        raise _invalid(
            "run_id",
            "expected lowercase letters, digits and dashes, starting with a letter or digit",
            found=repr(run_id),
        )
    _check_mount_source("in_dir", in_dir)
    _check_mount_source("out_dir", out_dir)
    arguments = [
        str(config.docker_path),
        "run",
        "--rm",
        "--init",
        "-i",
        "--pull",
        "never",
        "--name",
        container_name(run_id),
        "--platform",
        config.platform,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt",
        "no-new-privileges",
        *_host_user(),
        "-v",
        f"{in_dir.resolve()}:{CONTAINER_IN_DIR}:ro",
        "-v",
        f"{out_dir.resolve()}:{CONTAINER_OUT_DIR}:rw",
        config.image_ref,
        *runner_arguments(seed),
    ]
    return arguments


def build_binary_command(config: LenaBackendConfig, *, work_dir: Path, seed: int) -> list[str]:
    """The argument list that starts one engine invocation in binary mode.

    @raises SchemaValidationError: when ``config`` is not a binary configuration, or the work
        directory or the seed could not be put on a command line as they are.
    """
    if config.binary_path is None:
        raise _invalid("binary_path", "binary mode needs binary_path")
    _check_path("work_dir", work_dir, absolute=True)
    return [
        str(config.binary_path),
        "--serve",
        "--work-dir",
        str(work_dir),
        "--seed",
        str(check_seed(seed)),
    ]


def engine_digest(config: LenaBackendConfig) -> str:
    """What identifies the engine build a run of ``config`` uses, as ``sha256:<hex>``.

    In Docker mode it is the digest the image reference is pinned by; in binary mode it is the
    digest of the executable's content; in service mode it is the digest of the engine program
    the service starts every run from, which the service reports when it is asked what it is.

    @raises EngineUnavailableError: in binary mode, when the executable cannot be read; in service
        mode, when the service cannot be reached or cannot read its engine program.
    """
    if config.service_socket is not None:
        # The ping is built on the configuration, so it is imported here and not at the top.
        from wsim.engine_lena.service import ping_engine_service

        assert config.service_socket is not None  # a validated configuration has it in this mode
        return ping_engine_service(config.service_socket).engine_digest
    if config.image_ref is not None:
        return _SHA256_PREFIX + config.image_ref.rsplit("@", 1)[1].removeprefix(_SHA256_PREFIX)
    binary = config.binary_path
    assert binary is not None  # a validated configuration names exactly one of the two
    try:
        return _SHA256_PREFIX + sha256_of_file(binary)
    except OSError as error:
        raise engine_unavailable(
            f"the engine program '{binary}' cannot be read: {error}",
            reason="binary_not_found",
            path=str(binary),
        ) from error


class _DaemonUnreachable(Exception):
    """The Docker client did not answer, or said the daemon is not running."""


def _docker_cli(config: LenaBackendConfig, *arguments: str) -> tuple[int, str]:
    """Run one short Docker client command; return its exit code and what it wrote on stderr."""
    try:
        completed = subprocess.run(
            [str(config.docker_path), *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=DOCKER_CLI_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise _DaemonUnreachable from error
    return completed.returncode, completed.stderr.decode("utf-8", "replace")


def _is_runnable(program: Path) -> bool:
    """Whether ``program`` names an executable file, by its location or on the path."""
    by_location = program.is_absolute() or program.parent != Path(".")
    located = program if by_location else Path(shutil.which(str(program)) or program)
    return located.is_file() and os.access(located, os.X_OK)


def _unavailable(config: LenaBackendConfig, reason: str) -> EngineBackendStatus:
    """The status of a backend that cannot be run, naming the image or program asked for."""
    try:
        digest: str | None = engine_digest(config)
    except EngineExecutionError:
        digest = None  # the engine program itself is what is missing
    return EngineBackendStatus(
        backend=EngineBackendKind.NS3_5G_LENA,
        available=False,
        reason=reason,
        image_digest=digest,
        engine_capability_api=None,
    )


def _static_status(config: LenaBackendConfig) -> EngineBackendStatus | None:
    """Why the engine of ``config`` cannot be run on this host, when nothing is started.

    ``None`` when nothing visible keeps it from running; whether it then answers is for the
    handshake to say.
    """
    if config.service_socket is not None:
        return _service_status(config)
    if config.binary_path is not None:
        binary = config.binary_path
        if not binary.exists():
            return _unavailable(config, "binary_not_found")
        if not _is_runnable(binary):
            return _unavailable(config, "binary_not_executable")
        return None
    if not _is_runnable(config.docker_path):
        return _unavailable(config, "docker_not_found")
    assert config.image_ref is not None
    try:
        code, stderr = _docker_cli(
            config, "image", "inspect", "--format", "{{.Id}}", config.image_ref
        )
    except OSError:
        return _unavailable(config, "docker_not_found")
    except _DaemonUnreachable:
        return _unavailable(config, "docker_daemon_unreachable")
    if code != 0:
        if _DOCKER_DAEMON_SILENT in stderr:
            return _unavailable(config, "docker_daemon_unreachable")
        return _unavailable(config, "docker_image_not_found")
    return None


def _service_status(config: LenaBackendConfig) -> EngineBackendStatus | None:
    """Why the engine service of ``config`` cannot be reached, when nothing is started.

    The service is asked what it is, which starts no run: a backend is reported available only
    when the engine service answers.
    """
    assert config.service_socket is not None  # a validated configuration has it in this mode
    try:
        engine_digest(config)  # which asks the service what it is
    except EngineUnavailableError as error:
        return _unavailable(config, str(error.details.get("reason", "engine_service_unreachable")))
    return None


def remove_container(config: LenaBackendConfig, name: str) -> None:
    """Remove the container ``name`` and whatever is still running in it (``docker rm -f``).

    A container that is already gone has been removed as far as this is concerned; only a client
    that cannot be run or a daemon that does not answer is a failure, because a container may
    then outlive its run.

    @raises EngineExecutionError: with reason ``container_cleanup_failed`` when the Docker
        client could not say that the container is gone.
    """
    try:
        code, stderr = _docker_cli(config, "rm", "-f", name)
    except OSError as error:
        code, stderr = None, str(error)
    except _DaemonUnreachable:
        code, stderr = None, "the Docker client did not answer"
    if code != 0 and "No such container" not in stderr:
        raise EngineExecutionError(
            f"the engine container '{name}' could not be removed and may still be running",
            details={
                "reason": "container_cleanup_failed",
                "container": name,
                "exit_code": code,
                "stderr": quoted(stderr),
            },
        )


def require_available(config: LenaBackendConfig) -> None:
    """Check that nothing visible keeps the engine of ``config`` from being started.

    @raises EngineUnavailableError: when the engine, its image or the Docker client is missing.
        It is raised before any process is started.
    """
    blocked = _static_status(config)
    if blocked is None:
        return
    raise EngineUnavailableError(
        f"the ns-3 + 5G-LENA engine cannot be run on this host: {blocked.reason}",
        details={"engine_backend": EngineBackendKind.NS3_5G_LENA.value, "reason": blocked.reason},
    )


def probe_lena_backend(config: LenaBackendConfig, *, handshake: bool = True) -> EngineBackendStatus:
    """Whether the ``ns-3 + 5G-LENA`` engine of ``config`` can be run on this host, and why not.

    The probe first looks at what is installed: the engine program, or the Docker client and the
    image pinned by digest. Unless ``handshake`` is false it then starts the engine once, as a run
    would, asks for its capability manifest and shuts it down, so that a backend is reported
    available only when it answered.

    The answer is not cached: a backend that was unavailable becomes available once its image
    is built or its daemon started, and the next probe says so.
    """
    blocked = _static_status(config)
    if blocked is not None:
        return blocked
    if not handshake:
        return EngineBackendStatus(
            backend=EngineBackendKind.NS3_5G_LENA,
            available=True,
            reason="available",
            image_digest=engine_digest(config),
            engine_capability_api=None,
        )
    # The adapter is built on this module, so it is imported here and not at the top.
    from wsim.engine_lena.adapter import read_capability_manifest

    try:
        manifest = read_capability_manifest(config)
        digest = engine_digest(config)
    except EngineExecutionError as error:
        reason = error.details.get("reason", "engine_start_failed")
        return EngineBackendStatus(
            backend=EngineBackendKind.NS3_5G_LENA,
            available=False,
            reason=str(reason),
            image_digest=None,
            engine_capability_api=None,
        )
    return EngineBackendStatus(
        backend=EngineBackendKind.NS3_5G_LENA,
        available=True,
        reason="available",
        image_digest=digest,
        engine_capability_api=manifest.engine_capability_api,
    )


__all__ = [
    "CONTAINER_IN_DIR",
    "CONTAINER_NAME_PREFIX",
    "CONTAINER_OUT_DIR",
    "CONTAINER_RUNNER_PATH",
    "CONTAINER_WORK_DIR",
    "DEFAULT_TERMINATE_GRACE_S",
    "DEFAULT_TIMEOUT_S",
    "DOCKER_CLI_TIMEOUT_S",
    "SEED_HIGHEST",
    "SEED_LOWEST",
    "SERVICE_RUNS_DIR_NAME",
    "SUPPORTED_PLATFORMS",
    "LenaBackendConfig",
    "build_binary_command",
    "build_docker_run_command",
    "check_seed",
    "container_name",
    "engine_digest",
    "probe_lena_backend",
    "remove_container",
    "require_available",
]
