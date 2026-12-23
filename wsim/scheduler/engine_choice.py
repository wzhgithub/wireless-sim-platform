"""Which engine this host runs a scenario on, read from the host's own settings.

The Python reference engine runs every scenario unless the host it is deployed on names
another engine. A host does that with one environment variable, ``WSIM_ENGINE_BINARY``: the
path of a built ``wsim_engine`` executable. The gateway and the command line both ask
:func:`host_executor` for the executor to run with, so a deployment — a container, a Compose
service, a Kubernetes pod — runs the C++ engine with ns-3 linked without a line of Python of
its own, and a host that sets nothing keeps the reference engine.

A host that names an engine that is not there is told so when the process starts, by
:func:`host_executor`, and not by the first run it submits.
"""

from __future__ import annotations

import os
from pathlib import Path

from wsim.engine_ns3 import Ns3BackendConfig, Ns3EngineAdapter

# From the module that defines the executor, not from the package: the package's own entry
# point imports this module, and a import through it would be circular.
from wsim.scheduler.executor import RunExecutor

__all__ = ["ENGINE_BINARY_ENV", "EngineChoiceError", "host_executor"]

#: The environment variable through which a host names the engine the gateway runs.
ENGINE_BINARY_ENV = "WSIM_ENGINE_BINARY"


class EngineChoiceError(Exception):
    """The host named an engine that cannot be run."""


def host_executor() -> RunExecutor | None:
    """The executor this host runs a scenario with, or ``None`` for the reference engine.

    With ``WSIM_ENGINE_BINARY`` unset the answer is ``None``: the caller's own default, the
    Python reference engine. With it set to the path of a ``wsim_engine`` executable, the answer
    is an executor that builds every run on that engine and compiles every scenario against the
    engine's own capability manifest. A path that names no executable, or no regular file the
    process may run, raises :class:`EngineChoiceError`, naming the setting: a deployment that
    misnames its engine must learn it when it starts.

    The engine is reached as a process of this host and reads its input from a directory the
    adapter makes, so the engine's build needs no Parquet reader: the adapter writes a
    JSON-lines mirror of every Materialized IR beside the canonical file for it.
    """
    named = os.environ.get(ENGINE_BINARY_ENV, "").strip()
    if named == "":
        return None
    binary = Path(named).expanduser()
    if not binary.is_file():
        raise EngineChoiceError(
            f"{ENGINE_BINARY_ENV} names '{binary}', which is not a file: unset it to run the"
            " Python reference engine, or give the path of a built wsim_engine executable",
        )
    adapter = Ns3EngineAdapter(Ns3BackendConfig.binary(binary, portable_ir_mirror=True))
    return RunExecutor(engine_factory=lambda: adapter.__class__(adapter.config))
