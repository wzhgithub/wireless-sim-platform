"""A fake ``docker`` client for the tests, standing in for the Docker daemon and runtime.

It understands the three invocations the adapter makes and logs each one. Where it matters
for cleanup it behaves like the real client:

* ``docker run`` starts the engine as a child of its own, in a session of its own, so that a
  signal sent to the client's process group does not reach it. The client forwards ``SIGTERM``
  to the engine, as the real client does; killing the client outright leaves the engine
  running, as the real client does with a container.
* ``docker rm -f <name>`` kills the engine started under that container name, which is what
  removes a container the real client left behind.

The two bind mounts are honoured by translating ``--work-dir /work`` to the host directory the
mounts name, so the engine finds ``in/`` and ``out/`` where the adapter staged them.

Environment variables: ``WSIM_FAKE_DOCKER_LOG`` (append-only JSON log of every invocation),
``WSIM_FAKE_DOCKER_ENGINE`` (the engine executable ``run`` starts), ``WSIM_FAKE_DOCKER_IMAGE``
(``present``, ``missing``, ``daemon_down`` or ``unresponsive``) and ``WSIM_FAKE_DOCKER_STATE``
(directory of the container registry).
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

ENV_LOG = "WSIM_FAKE_DOCKER_LOG"
ENV_ENGINE = "WSIM_FAKE_DOCKER_ENGINE"
ENV_IMAGE = "WSIM_FAKE_DOCKER_IMAGE"
ENV_STATE = "WSIM_FAKE_DOCKER_STATE"
ENV_REMOVAL = "WSIM_FAKE_DOCKER_REMOVAL"
#: With ENV_REMOVAL set to "refuses" or "daemon_down", a removal fails the way the
#: real client reports it.

#: Options of ``docker run`` that take their value as the following argument.
_OPTIONS_WITH_VALUE = frozenset(
    {
        "-v",
        "--volume",
        "--name",
        "--platform",
        "--user",
        "--pull",
        "--network",
        "--cap-drop",
        "--security-opt",
        "--mount",
    }
)

_USAGE_ERROR = 64
_ENGINE_NOT_FOUND = 127


class UsageError(Exception):
    """The invocation is not one the fake understands."""


def _log(event: dict[str, Any]) -> None:
    location = os.environ.get(ENV_LOG, "")
    if not location:
        return
    with open(location, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"pid": os.getpid(), **event}, sort_keys=True) + "\n")


def parse_run(arguments: list[str]) -> tuple[dict[str, str], list[str], dict[str, str]]:
    """Split the arguments of ``docker run`` into options, the image and the engine's arguments."""
    options: dict[str, str] = {}
    mounts: dict[str, str] = {}
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if not token.startswith("-"):
            image = token
            return options, [image, *arguments[index + 1 :]], mounts
        name, separator, inline = token.partition("=")
        if separator:
            value = inline
        elif name in _OPTIONS_WITH_VALUE:
            index += 1
            if index >= len(arguments):
                raise UsageError(f"{name} needs a value")
            value = arguments[index]
        else:
            value = ""
        options[name] = value
        if name in {"-v", "--volume"}:
            source, _, target = value.partition(":")
            mounts[target.removesuffix(":ro").removesuffix(":rw")] = source
        index += 1
    raise UsageError("docker run names no image")


def _inspect(arguments: list[str]) -> int:
    assert arguments[-1:]
    mode = os.environ.get(ENV_IMAGE, "present")
    if mode == "unresponsive":
        time.sleep(60)
    if mode == "missing":
        sys.stderr.write(f"Error: No such image: {arguments[-1]}\n")
        return 1
    if mode == "daemon_down":
        sys.stderr.write(
            "Cannot connect to the Docker daemon at unix:///var/run/docker.sock."
            " Is the docker daemon running?\n"
        )
        return 1
    print(f"sha256:{arguments[-1].rsplit('@', 1)[-1]}")
    return 0


def _run(arguments: list[str]) -> int:
    options, [image, *engine_arguments], mounts = parse_run(arguments)
    name = options.get("--name", "")
    if "--serve" not in engine_arguments:
        raise UsageError("the fake starts the engine with --serve only")
    work_dir = mounts.get("/work/in", "")
    host_root = str(Path(work_dir).parent) if work_dir else ""
    if not host_root:
        raise UsageError("docker run mounts no /work/in")
    translated = list(engine_arguments)
    translated[translated.index("--work-dir") + 1] = host_root
    engine = os.environ.get(ENV_ENGINE, "")
    _log(
        {
            "command": "run",
            "name": name,
            "image": image,
            "options": options,
            "mounts": mounts,
            "engine_arguments": engine_arguments,
        }
    )
    if not engine:
        sys.stderr.write(
            "docker: Error response from daemon: failed to create task: image not runnable\n"
        )
        return 125
    state = Path(os.environ.get(ENV_STATE, "."))
    child = os.fork()
    if child == 0:  # the engine: a process of its own session, as a container would be
        os.setsid()
        # Inside the container the run directory is /work, whatever it is on the host.
        os.environ["WSIM_STUB_REPORT_WORK_DIR"] = "/work"
        try:
            os.execv(engine, [engine, *translated])
        except OSError:
            sys.stderr.write(f"docker: cannot start the engine: {engine}\n")
            os._exit(_ENGINE_NOT_FOUND)
    (state / f"{name}.pid").write_text(str(child), encoding="utf-8")

    def forward(signal_number: int, frame: Any) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child, signal_number)

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)
    _, status = os.waitpid(child, 0)
    (state / f"{name}.pid").unlink(missing_ok=True)
    _log({"command": "run-exit", "name": name, "status": status})
    return os.waitstatus_to_exitcode(status)


def _remove(arguments: list[str]) -> int:
    forced = "-f" in arguments or "--force" in arguments
    names = [argument for argument in arguments if not argument.startswith("-")]
    state = Path(os.environ.get(ENV_STATE, "."))
    refusal = os.environ.get(ENV_REMOVAL, "")
    if refusal:
        # What the real client reports when the daemon is gone, or cannot remove a container.
        if refusal == "daemon_down":
            sys.stderr.write(
                "Cannot connect to the Docker daemon at unix:///var/run/docker.sock."
                " Is the docker daemon running?\n"
            )
        else:
            sys.stderr.write(
                f"Error response from daemon: removal of container {names[0]} failed:"
                ' driver "overlay" failed to remove root filesystem\n'
            )
        _log({"command": "rm", "names": names, "forced": forced, "removed": [], "refused": refusal})
        return 1
    removed: list[int | None] = []
    status = 0
    for name in names:
        registry = state / f"{name}.pid"
        pid: int | None = None
        if registry.exists():
            pid = int(registry.read_text(encoding="utf-8"))
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pid = None
            registry.unlink(missing_ok=True)
        elif not forced:
            sys.stderr.write(f"Error response from daemon: No such container: {name}\n")
            status = 1
        removed.append(pid)
    _log({"command": "rm", "names": names, "forced": forced, "removed": removed})
    return status


def main(argv: list[str]) -> int:
    if not argv:
        return _USAGE_ERROR
    command, *rest = argv
    if command == "image" and rest[:1] == ["inspect"]:
        _log({"command": "image", "args": rest})
        return _inspect(rest)
    try:
        if command == "run":
            return _run(rest)
        if command == "rm":
            return _remove(rest)
    except UsageError as error:
        sys.stderr.write(f"docker: fake client cannot serve this invocation: {error}\n")
        return _USAGE_ERROR
    return _USAGE_ERROR


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
