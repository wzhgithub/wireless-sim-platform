"""The containerized ``ns-3 + 5G-LENA`` engine behind the ``SimulationEngineAdapter`` seam.

The platform is pure Python and compiles nothing; this package talks to a second engine that
does. ``wsim-lena-runner`` — ns-3 with the 5G-LENA module, built into an image or installed as a
program — serves one run and speaks the NDJSON control protocol of
:mod:`wsim.engine_lena.protocol`, with the run's files in the directory
:mod:`wsim.engine_lena.workspace` stages. The gateway reaches it in one of three ways
(:class:`LenaBackendConfig`): it starts the program on the host, it starts one container for the
run, or — where the engine is installed as a service of its own (ADR-0016) — it opens the run on
that service over a socket in a work directory both mount (:mod:`wsim.engine_lena.service`),
which serves many runs at once. Nothing above the engine seam changes with it.

A job that asks for this engine and cannot get it fails with ``EngineUnavailableError`` (503).
It is never run on the Python engine instead, because its user would read the result as the
containerized engine's (ADR-0013).
"""

from wsim.engine_lena.adapter import LenaContainerEngineAdapter
from wsim.engine_lena.backend import LenaBackendConfig, probe_lena_backend
from wsim.engine_lena.protocol import PROTOCOL_VERSION
from wsim.engine_lena.service import (
    EngineServiceInfo,
    LenaServiceSession,
    ping_engine_service,
)

__all__ = [
    "PROTOCOL_VERSION",
    "EngineServiceInfo",
    "LenaBackendConfig",
    "LenaContainerEngineAdapter",
    "LenaServiceSession",
    "ping_engine_service",
    "probe_lena_backend",
]
