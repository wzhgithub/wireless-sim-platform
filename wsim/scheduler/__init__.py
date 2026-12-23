"""Experiment & GPU Pool (Seam S4): ``run_experiment`` and what executes a run on this host.

Public seams
------------
* :func:`run_experiment` — ``ExperimentSpec`` + ``SqliteArtifactStore`` → ``ExperimentReport``
  (conforms to the Seam S4 contract of the feature spec).
* :class:`ExperimentScheduler` — the object behind it: deterministic ``sweep_params × seed_list``
  expansion, at most ``max_cpu_workers`` concurrent runs sharing one bounded
  ``SharedGpuInferencePool`` of ``gpu_worker_slots``, cross-run ``MaterializationCache`` reuse,
  ``AnalyzerPlugin`` execution and baseline comparison.
* :class:`ExperimentReport` / :class:`SweepVariantResult` — what an experiment produced.
* :class:`RunExecutor` — how one scenario is compiled, controlled, executed and reproduced on this
  host; shared by the scheduler, the CLI and the Remote Job Gateway.
* :class:`PluginCatalog` / :func:`official_plugins` — the plugin registry of a host.
* :func:`expand_sweep` — the dotted-path expansion on its own.

Determinism
-----------
The expansion is a pure function of the ``ExperimentSpec``, every run owns its engine, control
bridge, state and RNG streams, and nothing a run computes depends on which worker executed it, on
what else was in flight, or on wall-clock time. The ``ExperimentScheduler`` reads the clock only
where the landed control contract does (a control request's own wall-clock budget).
"""

from wsim.scheduler.engine_choice import ENGINE_BINARY_ENV, EngineChoiceError, host_executor
from wsim.scheduler.errors import envelope_of, error_from_envelope
from wsim.scheduler.executor import EngineFactory, RunExecutor
from wsim.scheduler.materialization import MaterializationLocks, SingleFlightMaterializer
from wsim.scheduler.official import official_plugins
from wsim.scheduler.plugins import AnalyzerFactory, PluginCatalog, PolicySource
from wsim.scheduler.scheduler import (
    EXPERIMENT_FAILED,
    EXPERIMENT_RUNNING,
    EXPERIMENT_SUCCEEDED,
    ExperimentReport,
    ExperimentScheduler,
    SweepVariantResult,
    VariantRequest,
    WorkerModel,
    analyzers_of,
    run_experiment,
    run_variant,
)
from wsim.scheduler.sweep import SweepVariant, expand_sweep, scenario_for

__all__ = [
    "EXPERIMENT_FAILED",
    "EXPERIMENT_RUNNING",
    "EXPERIMENT_SUCCEEDED",
    "AnalyzerFactory",
    "EngineFactory",
    "ExperimentReport",
    "ExperimentScheduler",
    "MaterializationLocks",
    "PluginCatalog",
    "PolicySource",
    "ENGINE_BINARY_ENV",
    "EngineChoiceError",
    "RunExecutor",
    "host_executor",
    "SingleFlightMaterializer",
    "SweepVariant",
    "SweepVariantResult",
    "VariantRequest",
    "WorkerModel",
    "analyzers_of",
    "envelope_of",
    "error_from_envelope",
    "expand_sweep",
    "official_plugins",
    "run_experiment",
    "run_variant",
    "scenario_for",
]
