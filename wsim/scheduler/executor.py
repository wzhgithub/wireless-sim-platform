"""``RunExecutor`` — what executes a scenario on this host: compile, control, run, reproduce.

A ``BuildPlan`` reaches the ``Simulation Engine`` through Seam S2 (``run_simulation``), but a
``ScenarioSpec`` still has to get that far, and the plan has to be driven. That is this module's
one job, shared by everything that runs something on the compute host — the ``wsim`` CLI, the
Remote Job Gateway and the :class:`~wsim.scheduler.ExperimentScheduler` — so all three compile,
control, run and reproduce a scenario the same way:

compile
    Presets, plugins and assets are resolved from the authoritative store; the catalog's plugin
    manifests are registered first, so a scenario can name them. ``Materialized Plugin`` instances
    run through the cached ``MaterializationRunner`` and the plan is persisted under its digest.
control
    When the plan schedules ``Control Policy Plugin`` instances, a
    :class:`~wsim.runtime.TickBatchedControlBridge` runs them, checking each manifest against the
    lock the plan holds. A plan that schedules none runs uncontrolled.
run / reproduce
    A fresh engine per run (engines hold one world each), under the frozen
    ``LIVE_REEXEC`` / ``ACTION_LOG_REPLAY`` contract of :func:`~wsim.runtime.reproduce_run`.

Nothing here is bound to one store or one run: an executor is safe to share between threads and
takes the store as an argument, and every run it starts owns its own engine, control bridge and
random streams.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from weakref import WeakKeyDictionary

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BuildPlan,
    EngineCapabilityManifest,
    PluginManifest,
    ReplayMode,
    RunManifest,
    ScenarioSpec,
    WsimError,
)
from wsim.contracts.protocols import (
    ArtifactStore,
    ControlStepHook,
    GpuInferencePool,
    Materializer,
    SimulationEngineAdapter,
)
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.materializer import MaterializationRunner
from wsim.runtime import TickBatchedControlBridge, locked_manifests, reproduce_run
from wsim.runtime.runner import SimulationRunner, derive_run_id
from wsim.scheduler.official import official_plugins
from wsim.scheduler.plugins import PluginCatalog

__all__ = ["EngineFactory", "RunExecutor"]

#: Builds one ``SimulationEngineAdapter``. Engines are per run, so this is called once per run.
EngineFactory = Callable[[], SimulationEngineAdapter]


class RunExecutor:
    """Compiles and executes single runs and reproductions on this host (module docstring)."""

    def __init__(
        self,
        *,
        capability: EngineCapabilityManifest | None = None,
        engine_factory: EngineFactory | None = None,
        plugins: PluginCatalog | None = None,
    ) -> None:
        """
        ``engine_factory`` builds the engine of each run (the reference engine by default) and
        ``capability`` is the ``Engine Capability Manifest`` scenarios are compiled against — by
        default the one that engine publishes. ``plugins`` is the registry of this host; the
        official reference plugins by default.
        """
        self._engine_factory: EngineFactory = engine_factory or ReferenceDiscreteEventAdapter
        self._capability = (
            capability if capability is not None else self._engine_factory().capability_manifest()
        )
        self._plugins = plugins if plugins is not None else official_plugins()
        self._registration_lock = threading.Lock()
        # The stores whose catalog registration this executor has already seen through.
        self._registered: WeakKeyDictionary[ArtifactStore, bool] = WeakKeyDictionary()

    def __repr__(self) -> str:
        engine = getattr(self._engine_factory, "__name__", None) or repr(self._engine_factory)
        return (
            f"{type(self).__name__}({engine},"
            f" engine_capability_api={self._capability.engine_capability_api!r})"
        )

    # -- configuration ----------------------------------------------------------

    @property
    def capability(self) -> EngineCapabilityManifest:
        """The ``Engine Capability Manifest`` every plan is compiled against."""
        return self._capability

    @property
    def engine_factory(self) -> EngineFactory:
        return self._engine_factory

    @property
    def plugins(self) -> PluginCatalog:
        return self._plugins

    # -- compile ----------------------------------------------------------------

    def register_plugins(self, store: ArtifactStore) -> None:
        """Register the catalog's manifests in ``store`` (an idempotent no-op for a known version).

        A version already registered with a different manifest is refused with the store's
        :class:`~wsim.contracts.ArtifactIntegrityError`: one ``(plugin_id, version)`` means one
        manifest everywhere.

        An executor registers into each store once: catalog entries are immutable, and a sweep
        of hundreds of runs has no reason to take the store's write lock hundreds of times over.
        """
        with self._registration_lock:
            if store in self._registered:
                return
        for key in sorted(self._plugins.manifests):
            store.register_plugin(self._plugins.manifests[key])
        with self._registration_lock:  # reached only when every manifest was accepted
            self._registered[store] = True

    def compile(
        self,
        scenario: ScenarioSpec,
        store: ArtifactStore,
        *,
        no_cache: bool = False,
        materializer: Materializer | None = None,
    ) -> BuildPlan:
        """Compile ``scenario`` against this host's engine and persist the plan in ``store``.

        ``materializer`` replaces the default cached runner of this store — the experiment
        scheduler passes its single-flight one so concurrent runs share one computation.
        """
        self.register_plugins(store)
        return compile_scenario(
            scenario,
            self._capability,
            store=store,
            materialized_plugins=dict(self._plugins.materialized_plugins),
            materializer=materializer if materializer is not None else MaterializationRunner(store),
            no_cache=no_cache,
        )

    # -- control ----------------------------------------------------------------

    def control_manifests(
        self, plan: BuildPlan, store: ArtifactStore
    ) -> dict[tuple[str, str], PluginManifest]:
        """The plan-time manifests of the plan's ``Control Policy Plugin`` instances.

        Each is read from ``store`` and checked against the digest the plan locked
        (:func:`wsim.runtime.locked_manifests`).
        """
        return locked_manifests(plan, store)

    def control_hook(
        self,
        plan: BuildPlan,
        store: ArtifactStore,
        *,
        gpu_pool: GpuInferencePool | None = None,
        run_id: str | None = None,
    ) -> ControlStepHook | None:
        """The bridge that drives the plan's control instances, or ``None`` when it schedules none.

        ``gpu_pool`` serves the instances whose manifest declares ``shared_gpu_pool`` isolation.
        """
        if not any(slot.instance_ids for slot in plan.control_dag):
            return None
        return TickBatchedControlBridge(
            plan,
            self.control_manifests(plan, store),
            plugins=dict(self._plugins.control_plugins),
            gpu_pool=gpu_pool,
            run_id=run_id,
        )

    # -- execute ----------------------------------------------------------------

    def execute(
        self,
        plan: BuildPlan,
        store: ArtifactStore,
        *,
        replay_mode: ReplayMode = ReplayMode.LIVE_REEXEC,
        parent_run_id: str | None = None,
        experiment_id: str | None = None,
        gpu_pool: GpuInferencePool | None = None,
    ) -> RunManifest:
        """Execute a compiled plan on a fresh engine and archive the run in ``store``.

        ``plan`` must be the one stored under its digest; :func:`compile` persists it. When the run
        fails, the error's details name the ``run_id`` of the failed-run record the runner left.
        """
        engine = self._engine_factory()
        hook = self.control_hook(
            plan,
            store,
            gpu_pool=gpu_pool,
            run_id=derive_run_id(
                plan,
                engine,
                replay_mode=replay_mode,
                parent_run_id=parent_run_id,
                experiment_id=experiment_id,
            ),
        )
        runner = SimulationRunner()
        try:
            return runner(
                plan,
                engine,
                store,
                replay_mode=replay_mode,
                parent_run_id=parent_run_id,
                experiment_id=experiment_id,
                control_hook=hook,
            )
        except WsimError as error:
            # The runner archived its failed state; name that record so the caller can inspect it.
            if runner.run_id is not None:
                error.details.setdefault("run_id", runner.run_id)
            raise

    def run_scenario(
        self,
        scenario: ScenarioSpec,
        store: ArtifactStore,
        *,
        no_cache: bool = False,
        gpu_pool: GpuInferencePool | None = None,
        materializer: Materializer | None = None,
    ) -> RunManifest:
        """Compile ``scenario`` and execute it once; returns the archived ``RunManifest``."""
        plan = self.compile(scenario, store, no_cache=no_cache, materializer=materializer)
        return self.execute(plan, store, gpu_pool=gpu_pool)

    def reproduce(
        self,
        parent_run_id: str,
        store: ArtifactStore,
        *,
        replay_mode: ReplayMode = ReplayMode.ACTION_LOG_REPLAY,
        gpu_pool: GpuInferencePool | None = None,
    ) -> RunManifest:
        """Reproduce run ``parent_run_id`` in ``replay_mode`` and archive the reproduction.

        ``ACTION_LOG_REPLAY`` re-issues the parent's logged decisions and runs no plugin.
        ``LIVE_REEXEC`` runs the parent's plan again under a freshly built live control bridge, so
        the control plugins of the parent's plan must be available to this host.
        """
        engine = self._engine_factory()
        parent = store.get_run_manifest(parent_run_id)
        plan = store.get_build_plan(parent.build_plan_digest)
        run_id = derive_run_id(
            plan, engine, replay_mode=replay_mode, parent_run_id=parent_run_id, experiment_id=None
        )
        return reproduce_run(
            parent_run_id,
            engine,
            store,
            replay_mode=replay_mode,
            control_hook_factory=lambda controlled: self.control_hook(
                controlled, store, gpu_pool=gpu_pool, run_id=run_id
            ),
        )
