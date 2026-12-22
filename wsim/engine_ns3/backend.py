"""Where the ns-3 engine runs and how it is invoked.

The engine is the same program in both modes and speaks the same JSON-line control protocol; only
the argv differs.

* **Binary mode** runs a ``wsim_engine`` installed on this host — a build made from ``engine/``.
* **Docker mode** runs a digest-pinned image through ``docker run``. The container gets no
  network, a read-only root filesystem and no capabilities, and exactly three bind mounts: the
  plan and the Materialized IR read-only, the output directory writable.

Commands are always built as argument lists and started without a shell, so no path, node id or
plan content can ever be interpreted as shell syntax.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from wsim.contracts import SchemaValidationError

#: Container paths of the three bind mounts of a Docker-mode run.
CONTAINER_PLAN_DIR = "/wsim/plan"
CONTAINER_IR_DIR = "/wsim/ir"
CONTAINER_OUT_DIR = "/wsim/out"

#: Name of the plan file inside the plan directory.
PLAN_FILE_NAME = "build_plan.json"
#: Name of the Materialized IR map inside the IR directory.
IR_MAP_FILE_NAME = "ir_map.json"

#: ``linux/arm64`` (DGX Spark) and ``linux/amd64`` (the x64 compute server): the two
#: architectures the multi-arch engine image is built for.
SUPPORTED_PLATFORMS: frozenset[str] = frozenset({"linux/arm64", "linux/amd64"})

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
_CONTAINER_NAME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
# Characters that would change the meaning of a `--mount` option or of the command line.
_UNSAFE_IN_MOUNT = re.compile(r"[,\n\r]")


def _invalid(field: str, message: str, **details: Any) -> SchemaValidationError:
    return SchemaValidationError(
        f"Ns3BackendConfig.{field} is invalid: {message}", details={"field": field, **details}
    )


def _check_duration(field: str, value: float, *, allow_zero: bool = False) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(field, "expected a number", found=repr(value))
    if not math.isfinite(value) or value < 0.0 or (value == 0.0 and not allow_zero):
        limit = "at least 0" if allow_zero else "greater than 0"
        raise _invalid(field, f"expected a finite number {limit}", found=value)


@dataclass(frozen=True, slots=True, kw_only=True)
class Ns3BackendConfig:
    """How the engine is reached, and how long it may take to answer.

    Build one with :meth:`binary` or :meth:`docker`. Every field is validated when the object is
    created; the first problem raises :class:`SchemaValidationError`. Instances are immutable.
    """

    #: Path of the ``wsim_engine`` executable (binary mode).
    binary_path: Path | None = None
    #: Digest-pinned image reference, ``name[:tag]@sha256:<64 hex>`` (Docker mode).
    image_ref: str | None = None
    #: Image platform to run; one of the two architectures the image is built for.
    platform: str = "linux/amd64"
    #: The ``docker`` client executable.
    docker_path: Path = Path("docker")
    #: A manifest exported earlier, read instead of asking the engine for one.
    manifest_path: Path | None = None
    #: Wall-clock budget of one engine command, in seconds.
    timeout_s: float = 300.0
    #: Seconds a process gets to exit after being asked to terminate before it is killed.
    terminate_grace_s: float = 5.0
    #: Directory the isolated run directories are created in; the system temporary directory
    #: when ``None``. Docker Desktop shares only some host directories, so a run directory may
    #: have to be placed explicitly.
    workspace_root: Path | None = None
    #: Also write each Materialized IR as a JSON-lines mirror, for an engine build without a
    #: Parquet reader (one made with ``WSIM_WITH_PARQUET=OFF``).
    portable_ir_mirror: bool = False

    def __post_init__(self) -> None:
        if (self.binary_path is None) == (self.image_ref is None):
            raise _invalid(
                "binary_path",
                "give exactly one of binary_path and image_ref"
                if self.binary_path is None
                else "binary_path and image_ref are mutually exclusive",
            )
        if self.image_ref is not None and _IMAGE_REFERENCE.match(self.image_ref) is None:
            raise _invalid(
                "image_ref",
                "expected a digest-pinned reference such as "
                "'registry/wsim-engine:1.0.0@sha256:<64 hex>'; a tag alone is not reproducible",
                image_ref=self.image_ref,
            )
        if self.platform not in SUPPORTED_PLATFORMS:
            raise _invalid(
                "platform",
                "expected one of " + ", ".join(sorted(SUPPORTED_PLATFORMS)),
                platform=self.platform,
            )
        _check_duration("timeout_s", self.timeout_s)
        _check_duration("terminate_grace_s", self.terminate_grace_s, allow_zero=True)
        if not isinstance(self.portable_ir_mirror, bool):
            raise _invalid("portable_ir_mirror", "expected a boolean")

    @classmethod
    def binary(cls, binary_path: Path | str, **overrides: Any) -> Ns3BackendConfig:
        """Run an engine executable installed on this host."""
        return cls(binary_path=Path(binary_path), **overrides)

    @classmethod
    def docker(
        cls, image_ref: str, *, platform: str = "linux/amd64", **overrides: Any
    ) -> Ns3BackendConfig:
        """Run a digest-pinned engine image."""
        return cls(image_ref=image_ref, platform=platform, **overrides)

    @property
    def mode(self) -> Literal["binary", "docker"]:
        """Which of the two modes this configuration selects."""
        return "docker" if self.image_ref is not None else "binary"


def engine_arguments(
    *,
    plan_path: Path | str,
    ir_dir: Path | str | None,
    out_dir: Path | str,
    seed: int,
    serve: bool,
) -> list[str]:
    """The ``wsim_engine --run`` arguments after the program name (host or container paths)."""
    arguments = ["--run", "--plan", str(plan_path), "--seed", str(seed), "--out-dir", str(out_dir)]
    if ir_dir is not None:
        arguments += ["--ir-dir", str(ir_dir)]
    if serve:
        arguments.append("--serve")
    return arguments


def build_engine_command(
    config: Ns3BackendConfig,
    *,
    plan_path: Path,
    ir_dir: Path | None,
    out_dir: Path,
    seed: int,
    serve: bool,
) -> list[str]:
    """The argv of one engine invocation in binary mode."""
    if config.binary_path is None:
        raise _invalid("binary_path", "binary mode needs binary_path")
    return [
        str(config.binary_path),
        *engine_arguments(
            plan_path=plan_path, ir_dir=ir_dir, out_dir=out_dir, seed=seed, serve=serve
        ),
    ]


def build_engine_export_command(config: Ns3BackendConfig) -> list[str]:
    """The argv that asks an installed engine for its Engine Capability Manifest."""
    if config.binary_path is None:
        raise _invalid("binary_path", "binary mode needs binary_path")
    return [str(config.binary_path), "--export-manifest"]


def docker_export_manifest_command(config: Ns3BackendConfig) -> list[str]:
    """The argv that asks an engine image for its Engine Capability Manifest."""
    if config.image_ref is None:
        raise _invalid("image_ref", "docker mode needs image_ref")
    return [
        str(config.docker_path),
        "run",
        "--rm",
        *_sandbox_options(config),
        config.image_ref,
        "--export-manifest",
    ]


def build_docker_run_command(
    config: Ns3BackendConfig,
    *,
    plan_dir: Path,
    ir_dir: Path,
    out_dir: Path,
    seed: int,
    container_name: str,
    serve: bool = True,
) -> list[str]:
    """The ``docker run`` argv of one engine invocation in Docker mode.

    The container may only do what an engine run needs (see the module docstring). It runs as the
    invoking user, so the results it writes belong to that user. With ``serve`` the engine reads
    control commands from stdin, which stays open; without it the engine runs to completion.

    The image is never pulled: ``image_ref`` is pinned by digest and must already be present, so a
    run cannot silently change with a registry.
    """
    if config.image_ref is None:
        raise _invalid("image_ref", "docker mode needs image_ref")
    if _CONTAINER_NAME.match(container_name) is None:
        raise _invalid("image_ref", "not a usable container name", container_name=container_name)
    for directory in (plan_dir, ir_dir, out_dir):
        _check_mountable(directory)

    def mount(source: Path, target: str, *, read_only: bool) -> str:
        options = f"type=bind,source={source},target={target}"
        return f"{options},readonly" if read_only else options

    # Every option comes before the image: anything after it is an argument of the engine.
    arguments = [
        str(config.docker_path),
        "run",
        "--rm",
        "--init",
        "--name",
        container_name,
        *_sandbox_options(config),
        "--user",
        _host_user(),
        "--mount",
        mount(plan_dir.resolve(), CONTAINER_PLAN_DIR, read_only=True),
        "--mount",
        mount(ir_dir.resolve(), CONTAINER_IR_DIR, read_only=True),
        "--mount",
        mount(out_dir.resolve(), CONTAINER_OUT_DIR, read_only=False),
    ]
    if serve:
        arguments.append("-i")  # the control protocol arrives on stdin
    return (
        arguments
        + [config.image_ref]
        + engine_arguments(
            plan_path=f"{CONTAINER_PLAN_DIR}/{PLAN_FILE_NAME}",
            ir_dir=CONTAINER_IR_DIR,
            out_dir=CONTAINER_OUT_DIR,
            seed=seed,
            serve=serve,
        )
    )


def _sandbox_options(config: Ns3BackendConfig) -> list[str]:
    """The options every engine container runs under, manifest export included."""
    return [
        "--pull",
        "never",
        "--platform",
        config.platform,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
    ]


def _check_mountable(directory: Path) -> None:
    """A host directory that is safe to name in a ``--mount`` option."""
    if not directory.is_absolute():
        raise _invalid(
            "workspace_root",
            "run directories must be absolute paths to be bind mounted",
            directory=str(directory),
        )
    if _UNSAFE_IN_MOUNT.search(str(directory)):
        raise _invalid(
            "workspace_root",
            "run directories must not contain commas or line breaks",
            directory=str(directory),
        )


def _host_user() -> str:
    """``uid:gid`` of the invoking user, for the container's ``--user`` option."""
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if getuid is None or getgid is None:  # a platform without POSIX user ids
        return "0:0"
    return f"{getuid()}:{getgid()}"


__all__ = [
    "CONTAINER_IR_DIR",
    "CONTAINER_OUT_DIR",
    "CONTAINER_PLAN_DIR",
    "IR_MAP_FILE_NAME",
    "PLAN_FILE_NAME",
    "SUPPORTED_PLATFORMS",
    "Ns3BackendConfig",
    "build_docker_run_command",
    "build_engine_command",
    "build_engine_export_command",
    "docker_export_manifest_command",
    "engine_arguments",
]
