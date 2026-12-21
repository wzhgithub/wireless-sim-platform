"""The ns-3 engine behind the ``SimulationEngineAdapter`` seam.

``Ns3EngineAdapter`` drives the versioned C++ ``Simulation Engine`` (``engine/``, an ns-3.43
baseline) through one process per run. The adapter serializes a ``BuildPlan`` and its
``Materialized IR`` into an isolated run directory, starts the engine (a local binary, or a
digest-pinned Docker image), advances it in tick-batched steps, reads views and hands over
Control Knob commits over the engine's JSON-line control protocol, and turns what the engine
writes into a ``SimulationRunOutput``. Nothing here touches the simulation itself: every decision
the engine makes is a function of the plan, the IR, the seed and the commits it was given.

Public seams
------------
* :class:`Ns3EngineAdapter` — implements ``wsim.contracts.SimulationEngineAdapter``.
* :class:`Ns3BackendConfig` — where the engine runs and how long it may take.
* :func:`build_docker_run_command` — the ``docker run`` argv of one engine invocation.
* :func:`load_bundled_capability_manifest` — the manifest of the reference engine build.
"""

from wsim.engine_ns3.adapter import Ns3EngineAdapter
from wsim.engine_ns3.backend import Ns3BackendConfig, build_docker_run_command
from wsim.engine_ns3.manifest import load_bundled_capability_manifest, load_capability_manifest

__all__ = [
    "Ns3BackendConfig",
    "Ns3EngineAdapter",
    "build_docker_run_command",
    "load_bundled_capability_manifest",
    "load_capability_manifest",
]
