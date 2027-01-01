"""``ExperimentScheduler`` — Seam S4: one scenario, a campaign of runs, executed together.

An ``ExperimentSpec`` says *what* to run — a scenario, the sweep points of some of its parameters,
the seeds to repeat them for — and *how* — how many CPU workers, how many GPU inference slots, and
which earlier run is the baseline. The scheduler turns that into runs::

    ExperimentSpec ──expand──▶ sweep_params × seed_list ──▶ N scenarios
                    each: compile (cache) ─▶ run on its own engine ─▶ analyse ─▶ compare

What the scheduler adds over running the scenarios one by one:

* **Deterministic expansion.** The runs are the Cartesian product of ``sweep_params × seed_list``
  in a fixed order (:mod:`wsim.scheduler.sweep`), and a run's identity is derived from its inputs,
  so the same experiment always addresses the same run records.
* **Concurrency with bounds.** At most ``max_cpu_workers`` runs execute at once. Every run of the
  experiment shares one bounded :class:`~wsim.gpu_pool.SharedGpuInferencePool` of
  ``gpu_worker_slots`` slots, so many Runners never claim many accelerators (ADR-0009).
* **Cross-run cache reuse.** All runs materialize through one single-flight
  ``MaterializationCache`` (:mod:`wsim.scheduler.materialization`): each distinct
  ``Materialized Plugin`` input is computed once however many runs need it at the same time.
* **Isolation.** A run owns its engine, its control bridge, its state and its random streams, so
  its result is a function of its scenario alone — the same whether it ran alone, alongside five
  others, or in another process.
* **Analysis.** Each finished run is analysed by the ``AnalyzerPlugin`` instances its plan locks,
  or by the host's default analyzer, with the experiment's baseline run when it names one.

A run that fails does not fail the others: its result carries the typed error, and the experiment
ends ``failed`` with every successful run archived. Only when no run succeeds does
:meth:`ExperimentScheduler.run` raise, with the first failure.

Concurrency is between threads by default, which is what lets the runs share one inference pool.
``worker_model="process"`` runs them on ``ProcessPoolExecutor`` workers instead — real parallelism
for CPU-bound sweeps — each with its own connection to the same authoritative store, as an open
SQLite connection must never cross a process boundary. Process workers cannot share an inference
pool, so a plan that needs the ``shared_gpu_pool`` is refused under that model.
"""

from __future__ import annotations

import multiprocessing
import pickle
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Literal

from wsim.contracts import (
    BuildPlan,
    EngineCapabilityManifest,
    ErrorEnvelope,
    ExperimentSpec,
    ReplayMode,
    ResourceNotFoundError,
    RunManifest,
    ScenarioSpec,
    SemanticValidationError,
    SimulationMetricsSummary,
    WsimError,
)
from wsim.contracts.enums import EngineBackendKind, ExecutionIsolation, PluginKind
from wsim.contracts.ipc import GpuPoolStats
from wsim.contracts.models import FrozenModel, sha256_canonical
from wsim.contracts.protocols import GpuInferencePool, Materializer
from wsim.gpu_pool import SharedGpuInferencePool
from wsim.materializer import MaterializationRunner
from wsim.scheduler.errors import envelope_of, error_from_envelope
from wsim.scheduler.executor import EngineFactory, RunExecutor
from wsim.scheduler.materialization import MaterializationLocks, SingleFlightMaterializer
from wsim.scheduler.plugins import AnalyzerFactory, PluginCatalog
from wsim.scheduler.sweep import SweepVariant, expand_sweep, scenario_for
from wsim.store import SqliteArtifactStore

__all__ = [
    "EXPERIMENT_FAILED",
    "EXPERIMENT_RUNNING",
    "EXPERIMENT_SUCCEEDED",
    "ExperimentReport",
    "ExperimentScheduler",
    "SweepVariantResult",
    "VariantRequest",
    "WorkerModel",
    "analyzers_of",
    "run_experiment",
    "run_variant",
]

#: Lifecycle of an experiment record, as ``SqliteArtifactStore.get_experiment`` reports it.
EXPERIMENT_RUNNING = "running"
EXPERIMENT_SUCCEEDED = "succeeded"
EXPERIMENT_FAILED = "failed"

#: How runs execute concurrently: on threads, on worker processes, or automatically choosing
#: processes for CPU-only sweeps and threads when a shared in-process GPU pool is needed.
WorkerModel = Literal["thread", "process", "auto"]


class SweepVariantResult(FrozenModel):
    """The outcome of one run of an experiment: its inputs, its records, and its analysis."""

    index: int
    variant_id: str
    sweep_values: dict[str, Any]
    seed: int
    status: str
    scenario_id: str
    build_plan_digest: str | None = None
    run_id: str | None = None
    metrics_summary: SimulationMetricsSummary | None = None
    artifact_checksums: dict[str, str] = {}
    #: ``Materialized IR`` artifacts the plan holds, and how many of them the cache served.
    materialized_ir_count: int = 0
    materialization_cache_hits: int = 0
    #: Report of each analyzer that ran, keyed ``"plugin_id@version"``.
    analysis_reports: dict[str, Any] = {}
    error: ErrorEnvelope | None = None

    def summary(self) -> dict[str, Any]:
        """The result without its bulk: what a job status or a comparison table needs."""
        return {
            "variant_id": self.variant_id,
            "index": self.index,
            "sweep_values": self.sweep_values,
            "seed": self.seed,
            "status": self.status,
            "run_id": self.run_id,
            "build_plan_digest": self.build_plan_digest,
            "metrics": (
                self.metrics_summary.model_dump(mode="json") if self.metrics_summary else None
            ),
            "comparison": _comparison_of(self.analysis_reports),
            "error": self.error.model_dump(mode="json") if self.error is not None else None,
        }


class ExperimentReport(FrozenModel):
    """What an experiment produced: one result per run, in expansion order, plus pool stats."""

    experiment_id: str
    status: str
    scenario_id: str
    baseline_run_id: str | None = None
    spec_sha256: str
    variants: tuple[SweepVariantResult, ...]
    gpu_pool_stats: GpuPoolStats | None = None

    @property
    def succeeded(self) -> int:
        """How many runs succeeded."""
        return sum(1 for variant in self.variants if variant.status == EXPERIMENT_SUCCEEDED)

    @property
    def failed(self) -> int:
        """How many runs failed."""
        return len(self.variants) - self.succeeded

    @property
    def run_ids(self) -> tuple[str, ...]:
        """``run_id`` of every archived run, in expansion order."""
        return tuple(variant.run_id for variant in self.variants if variant.run_id is not None)

    @property
    def materialization_cache_hits(self) -> int:
        """``Materialized IR`` artifacts the ``MaterializationCache`` served across all runs."""
        return sum(variant.materialization_cache_hits for variant in self.variants)

    @property
    def materialization_cache_misses(self) -> int:
        """``Materialized IR`` artifacts a run of this experiment had to compute."""
        return sum(
            variant.materialized_ir_count - variant.materialization_cache_hits
            for variant in self.variants
        )

    def failure(self) -> ErrorEnvelope | None:
        """The error of the first failed run, in expansion order; ``None`` if none failed."""
        return next((variant.error for variant in self.variants if variant.error is not None), None)

    def summary(self) -> dict[str, Any]:
        """The report without its bulk, as plain JSON data: what a gateway job returns."""
        return {
            "experiment_id": self.experiment_id,
            "status": self.status,
            "scenario_id": self.scenario_id,
            "baseline_run_id": self.baseline_run_id,
            "spec_sha256": self.spec_sha256,
            "run_count": len(self.variants),
            "succeeded": self.succeeded,
            "failed": self.failed,
            "gpu_pool_stats": (
                self.gpu_pool_stats.model_dump(mode="json") if self.gpu_pool_stats else None
            ),
            "materialization_cache_hits": self.materialization_cache_hits,
            "materialization_cache_misses": self.materialization_cache_misses,
            "variants": [variant.summary() for variant in self.variants],
        }


# ---------------------------------------------------------------------------
# One run
# ---------------------------------------------------------------------------


class VariantRequest(FrozenModel):
    """What a worker needs to run one variant: the variant, the scenario it sweeps, and context."""

    variant: SweepVariant
    scenario: ScenarioSpec
    experiment_id: str
    no_cache: bool = False
    engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF
    """Which ``Engine Backend`` the run of this variant is compiled for and executed on."""


def run_variant(
    request: VariantRequest,
    store: SqliteArtifactStore,
    *,
    executor: RunExecutor,
    gpu_pool: GpuInferencePool | None,
    owned_pool: bool,
    baseline: RunManifest | None,
    materializer: Materializer | None = None,
    should_cancel: Callable[[], bool] | None = None,
    timeout_s: float | None = None,
) -> SweepVariantResult:
    """Compile, execute and analyse one variant; returns its result, succeeded or failed.

    Never raises for a failure of the run itself: the result carries the typed error, so one bad
    sweep point cannot take the rest of the experiment down with it. A run that succeeded but
    whose analysis failed is reported failed with its ``run_id`` set: the run itself is archived.
    """
    variant = request.variant
    plan: BuildPlan | None = None
    manifest: RunManifest | None = None
    try:
        if should_cancel is not None and should_cancel():
            raise WsimError(
                f"experiment variant {variant.variant_id!r} was cancelled before starting",
                details={"reason": "job_cancelled", "variant_id": variant.variant_id},
            )
        scenario = scenario_for(request.scenario, variant)
        plan = executor.compile(
            scenario,
            store,
            no_cache=request.no_cache,
            materializer=materializer,
            engine_backend=request.engine_backend,
        )
        _require_pool(plan, store, executor, gpu_pool, owned_pool)
        manifest = executor.execute_run(
            plan,
            store,
            replay_mode=ReplayMode.LIVE_REEXEC,
            experiment_id=request.experiment_id,
            gpu_pool=gpu_pool,
            engine_backend=request.engine_backend,
            should_cancel=should_cancel,
            timeout_s=timeout_s,
        ).manifest
        reports = {
            name: factory(baseline).analyze(manifest, store.root)
            for name, factory in analyzers_of(plan, executor.plugins).items()
        }
    except Exception as error:
        return _failed(variant, request.scenario.scenario_id, error, plan, manifest)
    return SweepVariantResult(
        index=variant.index,
        variant_id=variant.variant_id,
        sweep_values=variant.sweep_values,
        seed=variant.seed,
        status=EXPERIMENT_SUCCEEDED,
        scenario_id=request.scenario.scenario_id,
        build_plan_digest=plan.build_plan_digest,
        run_id=manifest.run_id,
        metrics_summary=manifest.metrics_summary,
        artifact_checksums=dict(manifest.artifact_checksums),
        materialized_ir_count=len(plan.materialized_irs),
        materialization_cache_hits=sum(artifact.cache_hit for artifact in plan.materialized_irs),
        analysis_reports=reports,
    )


def _failed(
    variant: SweepVariant,
    scenario_id: str,
    error: BaseException,
    plan: BuildPlan | None,
    manifest: RunManifest | None,
) -> SweepVariantResult:
    return SweepVariantResult(
        index=variant.index,
        variant_id=variant.variant_id,
        sweep_values=variant.sweep_values,
        seed=variant.seed,
        status=EXPERIMENT_FAILED,
        scenario_id=scenario_id,
        build_plan_digest=plan.build_plan_digest if plan is not None else None,
        # A run that failed left its own record; name it so the failure can be inspected.
        run_id=(
            manifest.run_id
            if manifest is not None
            else error.details.get("run_id")
            if isinstance(error, WsimError) and isinstance(error.details.get("run_id"), str)
            else None
        ),
        metrics_summary=manifest.metrics_summary if manifest is not None else None,
        materialized_ir_count=len(plan.materialized_irs) if plan is not None else 0,
        materialization_cache_hits=(
            sum(artifact.cache_hit for artifact in plan.materialized_irs) if plan is not None else 0
        ),
        error=envelope_of(error),
    )


def _require_pool(
    plan: BuildPlan,
    store: SqliteArtifactStore,
    executor: RunExecutor,
    gpu_pool: GpuInferencePool | None,
    owned_pool: bool,
) -> None:
    """Refuse, before the engine starts, a plan this experiment cannot give its GPU-pool policy.

    Without a pool a ``shared_gpu_pool`` policy would be answered by fallback actions on every
    tick — a run that looks finished but was never controlled. So the need is checked up front.
    """
    pooled = [
        manifest
        for manifest in executor.control_manifests(plan, store).values()
        if manifest.isolation is ExecutionIsolation.SHARED_GPU_POOL
    ]
    if not pooled:
        return
    names = sorted(f"{manifest.plugin_id}@{manifest.version}" for manifest in pooled)
    if gpu_pool is None:
        raise SemanticValidationError(
            "the scenario schedules a Control Policy Plugin in shared_gpu_pool isolation"
            f" ({', '.join(names)}), which needs the bounded SharedGpuInferencePool of the"
            " scheduling process; run this experiment on thread workers, or submit it to the"
            " gateway",
            details={
                "reason": "shared_gpu_pool_needs_thread_workers",
                "plugins": names,
                "build_plan_digest": plan.build_plan_digest,
            },
        )
    if not owned_pool:
        return  # the pool was supplied by the caller, who registered its policies
    unregistered = sorted(
        {
            f"{manifest.plugin_id}@{manifest.version}"
            for manifest in pooled
            if (manifest.plugin_id, manifest.version) not in executor.plugins.pool_policies
        }
    )
    if unregistered:
        raise ResourceNotFoundError(
            "no policy is registered in the experiment's inference pool for"
            f" {', '.join(unregistered)}; add a factory to PluginCatalog.pool_policies",
            details={"reason": "policy_not_registered", "plugins": unregistered},
        )


def analyzers_of(plan: BuildPlan, catalog: PluginCatalog) -> dict[str, AnalyzerFactory]:
    """The analyzers a run of ``plan`` gets: those its plan locks, else the catalog's default."""
    factories: dict[str, AnalyzerFactory] = {}
    for locked in plan.resolved_plugins:
        if locked.kind is not PluginKind.ANALYZER:
            continue
        key = (locked.plugin_id, locked.version)
        factory = catalog.analyzer_factories.get(key)
        if factory is None:
            raise ResourceNotFoundError(
                f"the BuildPlan locks analyzer plugin '{key[0]}@{key[1]}', but this host has no"
                " implementation of it (register one in PluginCatalog.analyzer_factories)",
                details={
                    "reason": "analyzer_not_registered",
                    "plugin_id": key[0],
                    "plugin_version": key[1],
                },
            )
        factories[f"{key[0]}@{key[1]}"] = factory
    if not factories and catalog.default_analyzer is not None:
        key = catalog.default_analyzer
        factories[f"{key[0]}@{key[1]}"] = catalog.analyzer_factories[key]
    return factories


def _comparison_of(reports: dict[str, Any]) -> dict[str, Any] | None:
    """The first baseline comparison among ``reports``, or ``None`` when no analyzer made one."""
    for report in reports.values():
        comparison = report.get("comparison") if isinstance(report, dict) else None
        if isinstance(comparison, dict):
            return comparison
    return None


# ---------------------------------------------------------------------------
# The scheduler
# ---------------------------------------------------------------------------


class ExperimentScheduler:
    """Executes an ``ExperimentSpec`` as a bounded, concurrent campaign (module docstring)."""

    def __init__(
        self,
        *,
        executor: RunExecutor | None = None,
        worker_model: WorkerModel = "thread",
    ) -> None:
        """
        ``executor`` is how each run is compiled, controlled and executed on this host, and
        ``worker_model`` whether runs execute on threads or on worker processes. One scheduler may
        serve any number of experiments, concurrently: what it shares between them — the
        materialization locks — is exactly what should be shared.
        """
        self._executor = executor if executor is not None else RunExecutor()
        self._worker_model: WorkerModel = worker_model
        self._locks = MaterializationLocks()

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._executor!r}, worker_model={self._worker_model!r})"

    @property
    def executor(self) -> RunExecutor:
        """How each run of an experiment is compiled and executed."""
        return self._executor

    @property
    def worker_model(self) -> WorkerModel:
        return self._worker_model

    def expand(self, spec: ExperimentSpec) -> tuple[SweepVariant, ...]:
        """The runs of ``spec``, in their canonical order (see :mod:`wsim.scheduler.sweep`)."""
        return expand_sweep(spec)

    def run(
        self,
        spec: ExperimentSpec,
        store: SqliteArtifactStore,
        *,
        no_cache: bool = False,
        gpu_pool: GpuInferencePool | None = None,
        engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF,
        should_cancel: Callable[[], bool] | None = None,
        max_host_cpu_workers: int | None = None,
        timeout_s: float | None = None,
    ) -> ExperimentReport:
        """Execute every run of ``spec`` against ``store`` and return the report.

        ``gpu_pool`` replaces the bounded pool the scheduler would otherwise build for this
        experiment with ``spec.gpu_worker_slots`` slots; a supplied pool is not closed here.
        Every run is compiled for, and executed on, ``engine_backend``: one that cannot be run on
        this host fails every run with :class:`~wsim.contracts.EngineUnavailableError`, and no
        run is made on another engine in its place.

        The experiment is recorded in ``store`` while it runs and ends ``succeeded`` when every
        run did, ``failed`` otherwise. Every run's ``RunManifest`` is archived under
        ``spec.experiment_id``. Raises the first run's error when no run succeeded.
        """
        if gpu_pool is not None and self._worker_model == "process":
            raise ValueError(
                "a GpuInferencePool lives in one process: it cannot be shared with process workers"
            )
        variants = self.expand(spec)
        baseline = _baseline_of(spec, store)
        requests = [
            VariantRequest(
                variant=variant,
                scenario=spec.scenario,
                experiment_id=spec.experiment_id,
                no_cache=no_cache,
                engine_backend=engine_backend,
            )
            for variant in variants
        ]
        effective_workers = min(spec.max_cpu_workers, len(requests))
        if max_host_cpu_workers is not None:
            effective_workers = min(effective_workers, max(1, max_host_cpu_workers))
        use_processes = self._choose_process_model(
            spec, requests, engine_backend=engine_backend, should_cancel=should_cancel
        )
        pool, owned = (None, False) if use_processes else self._pool_for(spec, gpu_pool)
        store.save_experiment(spec, EXPERIMENT_RUNNING)
        try:
            if not use_processes:
                results = self._on_threads(
                    requests,
                    spec,
                    store,
                    pool,
                    owned,
                    baseline,
                    max_workers=effective_workers,
                    should_cancel=should_cancel,
                    timeout_s=timeout_s,
                )
            else:
                results = self._on_processes(
                    requests, spec, store, baseline, max_workers=effective_workers
                )
            status = (
                EXPERIMENT_SUCCEEDED
                if all(result.status == EXPERIMENT_SUCCEEDED for result in results)
                else EXPERIMENT_FAILED
            )
            store.save_experiment(spec, status)
        except BaseException:
            with suppress(Exception):
                store.save_experiment(spec, EXPERIMENT_FAILED)
            raise
        finally:
            if owned and pool is not None:
                pool.close()
        report = ExperimentReport(
            experiment_id=spec.experiment_id,
            status=status,
            scenario_id=spec.scenario.scenario_id,
            baseline_run_id=spec.baseline_run_id,
            spec_sha256=sha256_canonical(spec),
            variants=tuple(results),
            gpu_pool_stats=pool.stats() if pool is not None else None,
        )
        if report.succeeded == 0:
            failure = report.failure()
            assert failure is not None  # every result that is not succeeded carries an error
            raise error_from_envelope(failure)
        return report

    # -- internals --------------------------------------------------------------

    def _uses_shared_gpu_pool(self, spec: ExperimentSpec) -> bool:
        for binding in spec.scenario.plugin_bindings.values():
            for (plugin_id, _version), manifest in self._executor.plugins.manifests.items():
                if (
                    plugin_id == binding.plugin_id
                    and manifest.isolation is ExecutionIsolation.SHARED_GPU_POOL
                ):
                    return True
        return False

    def _choose_process_model(
        self,
        spec: ExperimentSpec,
        requests: list[VariantRequest],
        *,
        engine_backend: EngineBackendKind,
        should_cancel: Callable[[], bool] | None,
    ) -> bool:
        if self._worker_model == "thread":
            return False
        if self._worker_model == "process":
            return True
        # Auto mode: use processes for multi-variant CPU-only Python sweeps when picklable.
        if (
            engine_backend is not EngineBackendKind.PYTHON_REF
            or len(requests) <= 1
            or should_cancel is not None
            or self._uses_shared_gpu_pool(spec)
        ):
            return False
        recipe = _Recipe(
            capability=self._executor.capability,
            engine_factory=self._executor.engine_factory,
            plugins=self._executor.plugins,
        )
        try:
            pickle.dumps(_OfflineTask(recipe, requests[0], None))
        except (pickle.PicklingError, TypeError, AttributeError):
            return False
        return True

    def _pool_for(
        self, spec: ExperimentSpec, gpu_pool: GpuInferencePool | None
    ) -> tuple[GpuInferencePool | None, bool]:
        """The pool the experiment's runs share, and whether this scheduler owns (and closes) it."""
        if self._worker_model == "process":
            return None, False
        if gpu_pool is not None:
            return gpu_pool, False
        return (
            SharedGpuInferencePool(
                max_slots=spec.gpu_worker_slots,
                policies=dict(self._executor.plugins.pool_policies),
                pool_id=f"experiment:{spec.experiment_id}",
            ),
            True,
        )

    def _on_threads(
        self,
        requests: list[VariantRequest],
        spec: ExperimentSpec,
        store: SqliteArtifactStore,
        pool: GpuInferencePool | None,
        owned: bool,
        baseline: RunManifest | None,
        *,
        max_workers: int | None = None,
        should_cancel: Callable[[], bool] | None = None,
        timeout_s: float | None = None,
    ) -> list[SweepVariantResult]:
        """Run every variant on a thread pool of at most ``max_workers`` threads."""
        materializer = SingleFlightMaterializer(MaterializationRunner(store), self._locks)
        worker_limit = (
            max_workers if max_workers is not None else min(spec.max_cpu_workers, len(requests))
        )
        with ThreadPoolExecutor(
            max_workers=max(1, worker_limit),
            thread_name_prefix="wsim-experiment",
        ) as workers:
            futures = [
                workers.submit(
                    run_variant,
                    request,
                    store,
                    executor=self._executor,
                    gpu_pool=pool,
                    owned_pool=owned,
                    baseline=baseline,
                    materializer=materializer,
                    should_cancel=should_cancel,
                    timeout_s=timeout_s,
                )
                for request in requests
            ]
            return [future.result() for future in futures]

    def _on_processes(
        self,
        requests: list[VariantRequest],
        spec: ExperimentSpec,
        store: SqliteArtifactStore,
        baseline: RunManifest | None,
        *,
        max_workers: int | None = None,
    ) -> list[SweepVariantResult]:
        """Run every variant on worker processes, each with its own connection to ``store``."""
        recipe = _Recipe(
            capability=self._executor.capability,
            engine_factory=self._executor.engine_factory,
            plugins=self._executor.plugins,
        )
        try:
            pickle.dumps(_OfflineTask(recipe, requests[0], baseline))
        except (pickle.PicklingError, TypeError, AttributeError) as error:
            raise WsimError(
                "this scheduler cannot run on process workers: its engine factory, capability or"
                " plugins are not picklable",
                details={"reason": "unpicklable_scheduler"},
            ) from error
        worker_limit = (
            max_workers if max_workers is not None else min(spec.max_cpu_workers, len(requests))
        )
        with ProcessPoolExecutor(
            max_workers=max(1, worker_limit),
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_prepare_process,
            initargs=(str(store.root),),
        ) as workers:
            futures = [
                workers.submit(_run_variant_in_process, _OfflineTask(recipe, request, baseline))
                for request in requests
            ]
            return [future.result() for future in futures]


def _baseline_of(spec: ExperimentSpec, store: SqliteArtifactStore) -> RunManifest | None:
    """The run the experiment compares against; an unknown ``baseline_run_id`` is not found."""
    if spec.baseline_run_id is None:
        return None
    return store.get_run_manifest(spec.baseline_run_id)


# ---------------------------------------------------------------------------
# Process workers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Recipe:
    """How a worker process rebuilds this host's executor: everything it needs is picklable data."""

    capability: EngineCapabilityManifest
    engine_factory: EngineFactory
    plugins: PluginCatalog


@dataclass(frozen=True)
class _OfflineTask:
    recipe: _Recipe
    request: VariantRequest
    baseline: RunManifest | None


_PROCESS_STORE: SqliteArtifactStore | None = None
_PROCESS_LOCKS: MaterializationLocks | None = None


def _prepare_process(store_root: str) -> None:
    """Open the store once per worker process with cross-process single-flight locks."""
    global _PROCESS_STORE, _PROCESS_LOCKS
    _PROCESS_STORE = SqliteArtifactStore(store_root)
    _PROCESS_LOCKS = MaterializationLocks(lock_dir=_PROCESS_STORE.root / ".mat-locks")


def _run_variant_in_process(task: _OfflineTask) -> SweepVariantResult:
    """The worker's half of ``run_variant``: rebuild the executor, then run one variant."""
    store, locks = _PROCESS_STORE, _PROCESS_LOCKS
    if store is None or locks is None:  # pragma: no cover - the executor always prepares first
        raise WsimError(
            "process worker was not prepared with a store", details={"reason": "unprepared"}
        )
    executor = RunExecutor(
        capability=task.recipe.capability,
        engine_factory=task.recipe.engine_factory,
        plugins=task.recipe.plugins,
    )
    return run_variant(
        task.request,
        store,
        executor=executor,
        gpu_pool=None,
        owned_pool=False,
        baseline=task.baseline,
        materializer=SingleFlightMaterializer(MaterializationRunner(store), locks),
    )


# ---------------------------------------------------------------------------
# Seam S4 function
# ---------------------------------------------------------------------------


def run_experiment(
    spec: ExperimentSpec,
    store: SqliteArtifactStore,
    *,
    executor: RunExecutor | None = None,
    worker_model: WorkerModel = "thread",
    no_cache: bool = False,
    gpu_pool: GpuInferencePool | None = None,
) -> ExperimentReport:
    """Execute ``spec`` against ``store`` (Seam S4); returns the :class:`ExperimentReport`.

    ``executor`` is how each run is executed on this host (the reference engine and the official
    reference plugins by default). See :meth:`ExperimentScheduler.run` for the lifecycle.
    """
    return ExperimentScheduler(executor=executor, worker_model=worker_model).run(
        spec, store, no_cache=no_cache, gpu_pool=gpu_pool
    )
