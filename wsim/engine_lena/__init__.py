"""The containerized ``ns-3 + 5G-LENA`` engine behind the ``SimulationEngineAdapter`` seam.

The platform is pure Python and compiles nothing; this package talks to a second engine that
does. ``wsim-lena-runner`` — ns-3 with the 5G-LENA module, built into an image or installed as a
program — is started once per run and spoken to over the NDJSON control protocol of
:mod:`wsim.engine_lena.protocol`, with the run's files in the directory
:mod:`wsim.engine_lena.workspace` stages. Nothing above the engine seam changes with it.

A job that asks for this engine and cannot get it fails with ``EngineUnavailableError`` (503).
It is never run on the Python engine instead, because its user would read the result as the
containerized engine's (ADR-0013).
"""

from wsim.engine_lena.adapter import LenaContainerEngineAdapter
from wsim.engine_lena.backend import LenaBackendConfig, probe_lena_backend
from wsim.engine_lena.protocol import PROTOCOL_VERSION

__all__ = [
    "PROTOCOL_VERSION",
    "LenaBackendConfig",
    "LenaContainerEngineAdapter",
    "probe_lena_backend",
]
