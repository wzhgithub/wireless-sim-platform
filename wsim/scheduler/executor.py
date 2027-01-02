"""``RunExecutor`` — what executes a scenario on this host: compile, control, run, reproduce.

A ``BuildPlan`` reaches the ``Simulation Engine`` through Seam 2 (``run_simulation``), but a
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
    lock the plan holds. A plan that schedules none runs uncontrolled. One that schedules a policy
    in ``shared_gpu_pool`` isolation is served by a :class:`~wsim.contracts.GpuInferencePool`: the
    one handed to the run, or — for a run made on its own, as ``wsim run`` makes one — a pool of a
    single slot the executor builds from the registry of this host and closes when the run ends
    (:meth:`RunExecutor.inference_pool`).
run / reproduce
    A fresh engine per run (engines hold one world each), under the frozen
    ``LIVE_REEXEC`` / ``ACTION_LOG_REPLAY`` contract of :func:`~wsim.runtime.reproduce_run`.

Two engine backends, and no standing-in
    A job says which ``Engine Backend`` it asks for (ADR-0013). ``python_ref`` is the engine in
    ``wsim.engine_ref``; ``ns3_5g_lena`` is the containerized ``ns-3 + 5G-LENA``, reached through a
    :class:`~wsim.engine_lena.LenaBackendConfig` the host was given — as a service of its own
    beside the gateway (ADR-0016), as a program on the host, or as one container per run. The
    executor builds the engine that was asked for and no other: one that cannot be run on the host
    raises
    :class:`~wsim.contracts.EngineUnavailableError` before anything starts, and a job that asked
    for it is never run on the Python engine in its place, because whoever reads its result would
    take it for the containerized engine's.

Checkpoints
    A run of a twin session keeps a checkpoint of the engine's state every so much virtual time,
    in the store and under the digest of its bytes. A later run of the same plan may start from
    one of them: the checkpoint is handed to the engine before the plan is, as
    :class:`~wsim.contracts.protocols.CheckpointableEngineAdapter` asks, and the run goes on from
    the virtual time it was taken at. An engine that keeps no checkpoints runs whole.

Nothing here is bound to one store or one run: an executor is safe to share between threads and
takes the store as an argument, and every run it starts owns its own engine, control bridge and
random streams.
"""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from wsim.compiler import compile_scenario
from wsim.compute.backend import resolve_backend
from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    EngineBackendKind,
    EngineBackendStatus,
    EngineCapabilityManifest,
    EngineUnavailableError,
    PluginManifest,
    ReplayMode,
    ResourceNotFoundError,
    RunManifest,
    ScenarioSpec,
    SchemaValidationError,
    WsimError,
)
from wsim.contracts.enums import ExecutionIsolation
from wsim.contracts.protocols import (
    ArtifactStore,
    ControlStepHook,
    GpuInferencePool,
    Materializer,
    SimulationEngineAdapter,
)
from wsim.engine_lena import LenaBackendConfig, LenaContainerEngineAdapter, probe_lena_backend
from wsim.engine_lena.backend import require_available
from wsim.engine_ref import ReferenceDiscreteEventAdapter
from wsim.gpu_pool import SharedGpuInferencePool
from wsim.materializer import MaterializationRunner
from wsim.runtime import TickBatchedControlBridge, locked_manifests, reproduce_run
from wsim.runtime.runner import SimulationRunner, derive_run_id
from wsim.scheduler.official import official_plugins
from wsim.scheduler.pipeline import JobStageRecorder
from wsim.scheduler.plugins import PluginCatalog

__all__ = [
    "CHECKPOINT_CATEGORY",
    "CheckpointRef",
    "EngineFactory",
    "ExecutedRun",
    "RunExecutor",
    "keeps_checkpoints",
]

#: Builds one ``SimulationEngineAdapter``. Engines are per run, so this is called once per run.
EngineFactory = Callable[[], SimulationEngineAdapter]

#: Object-store category that holds the checkpoints of the engine's runs, by the digest of
#: their bytes.
CHECKPOINT_CATEGORY = "engine_checkpoints"


@dataclass(frozen=True)
class ExecutedRun:
    """A run that was executed, with what it left beside its manifest."""

    manifest: RunManifest
    """The archived ``RunManifest`` of the run."""
    checkpoints: tuple[CheckpointRef, ...] = ()
    """The checkpoints the run kept, in virtual-time order; none for a run that kept none."""
    resumed_from_s: float | None = None
    """The virtual time the run started from a checkpoint, or ``None`` when it started at 0."""


@dataclass(frozen=True)
class CheckpointRef:
    """A checkpoint the store holds: where, under which digest, and the virtual time of its run."""

    sim_time_s: float
    uri: str
    sha256: str


def keeps_checkpoints(engine: object) -> bool:
    """Whether ``engine`` saves and loads checkpoints, as :class:`CheckpointableEngineAdapter`
    asks. That seam is not marked runtime-checkable, so it is asked for by what it provides."""
    return callable(getattr(engine, "save_checkpoint", None)) and callable(
        getattr(engine, "load_checkpoint", None)
    )


class _TimedMaterializer:
    """A ``Materializer`` that tells a job's recorder when its materializations begin and end.

    The ``materialize`` stage of a job's pipeline is the time its ``Materialized Plugin``
    instances computed. The compiler asks for each ``Materialized IR`` through the materializer,
    so the first such question opens the stage and the answer to the last one closes it; a
    compilation that needed nothing computed still has the stage, of no length, saying so.
    """

    def __init__(self, inner: Materializer, recorder: JobStageRecorder) -> None:
        self._inner = inner
        self._recorder = recorder
        self._computed: list[str] = []
        self._served: list[str] = []

    def resolve_or_materialize(
        self,
        plugin: Any,
        manifest: PluginManifest,
        params: Mapping[str, Any],
        upstream_assets: Mapping[str, Any],
        seed: int,
        hardware_profile_tag: str = "cpu-generic",
        no_cache: bool = False,
    ) -> Any:
        if not self._computed and not self._served:
            self._recorder.begin("materialize", request_summary={"plugins": [manifest.plugin_id]})
        artifact = self._inner.resolve_or_materialize(
            plugin,
            manifest,
            dict(params),
            dict(upstream_assets),
            seed,
            hardware_profile_tag=hardware_profile_tag,
            no_cache=no_cache,
        )
        (self._served if artifact.cache_hit else self._computed).append(artifact.ir_id)
        return artifact

    def close(self) -> None:
        if self._computed or self._served:
            self._recorder.end(
                "materialize",
                response_summary={
                    "computed": len(self._computed),
                    "served_from_cache": len(self._served),
                },
            )
        else:
            with self._recorder.stage("materialize", request_summary={"plugins": []}) as stage:
                stage.answer(computed=0, served_from_cache=0, needed="nothing")


class _CheckpointingEngine:
    """An engine that keeps a checkpoint of its run at every multiple of a virtual interval.

    It stands between the runner and the engine of a run and does one thing more than pass
    everything on: whenever the engine settles exactly on such an instant, the engine's state is
    saved and handed to the sink. The runner's own steps are split at the instants that do not
    fall on them, which never changes what a run computes. Everything else — the checkpoint seam
    included — reaches the engine through :meth:`__getattr__`.
    """

    def __init__(
        self,
        inner: SimulationEngineAdapter,
        *,
        every_s: float,
        duration_s: float,
        store: ArtifactStore,
        sink: Callable[[CheckpointRef], None],
    ) -> None:
        if every_s <= 0.0:
            raise ValueError("checkpoints_every_s must be positive")
        self._inner = inner
        self._every_s = every_s
        self._duration_s = duration_s
        self._store = store
        self._sink = sink
        self._index = 1
        self._next = every_s
        # The runner asks whether the engine traces events with a runtime protocol check, and that
        # check reads the attributes an engine *has* without asking its ``__getattr__``. So an
        # engine that traces events is given that method here by name: a run that keeps
        # checkpoints archives its event trace as every other run does.
        trace_events = getattr(inner, "collect_trace_events", None)
        if callable(trace_events):
            self.collect_trace_events = trace_events

    @property
    def engine_backend(self) -> EngineBackendKind:
        return getattr(self._inner, "engine_backend", EngineBackendKind.PYTHON_REF)

    def capability_manifest(self) -> EngineCapabilityManifest:
        return self._inner.capability_manifest()

    def engine_image_digest(self) -> str:
        return self._inner.engine_image_digest()

    def prepare(self, build_plan: BuildPlan, ir_paths: dict[str, Path], seed: int) -> None:
        self._inner.prepare(build_plan, ir_paths, seed)

    def step_until(self, target_time_s: float) -> None:
        # The engine settles on each instant up to the one asked for, and the checkpoint is saved
        # once it has — never before, or it would hold the state of an earlier moment. An instant
        # at the end of the run is no checkpoint: nothing is left to resume from it. The instants
        # are multiples of the interval, not a running sum, so that they land where they are named.
        while self._next <= target_time_s + 1e-9 and self._next < self._duration_s - 1e-9:
            self._inner.step_until(self._next)
            self._save()
            self._index += 1
            self._next = self._index * self._every_s
        self._inner.step_until(target_time_s)

    def snapshot_views(self, target_ids: Sequence[str]) -> dict[str, Any]:
        return self._inner.snapshot_views(target_ids)

    def apply_knob_commit(self, commit: Any) -> None:
        self._inner.apply_knob_commit(commit)

    def collect_results(self) -> Any:
        return self._inner.collect_results()

    def close(self) -> None:
        self._inner.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _save(self) -> None:
        save = getattr(self._inner, "save_checkpoint", None)
        if not callable(save):  # an engine that keeps none: the interval passes unrecorded
            return
        with tempfile.TemporaryDirectory(prefix="wsim-checkpoint-") as work:
            sim_time_s, sha256 = save(Path(work) / "checkpoint.json")
            data = (Path(work) / "checkpoint.json").read_bytes()
        uri, digest = self._store.put_bytes(CHECKPOINT_CATEGORY, data, ".json")
        if digest != sha256:
            raise ArtifactIntegrityError(
                "the engine reported a checkpoint whose bytes hash to another digest",
                details={
                    "reported_sha256": sha256,
                    "stored_sha256": digest,
                    "reason": "checkpoint_digest_mismatch",
                },
            )
        self._sink(CheckpointRef(sim_time_s=sim_time_s, uri=uri, sha256=digest))


class RunExecutor:
    """Compiles and executes single runs and reproductions on this host (module docstring)."""

    def __init__(
        self,
        *,
        capability: EngineCapabilityManifest | None = None,
        engine_factory: EngineFactory | None = None,
        plugins: PluginCatalog | None = None,
        lena_config: LenaBackendConfig | None = None,
        lena_engine_factory: EngineFactory | None = None,
    ) -> None:
        """
        ``engine_factory`` builds the engine of each run on the Python backend (the reference
        engine by default) and ``capability`` is the ``Engine Capability Manifest`` scenarios are
        compiled against on it — by default the one that engine publishes. ``plugins`` is the
        registry of this host; the official reference plugins by default.

        ``lena_config`` says how the containerized ``ns-3 + 5G-LENA`` engine is reached on this
        host; without it, and without ``lena_engine_factory``, that backend is not offered here.
        ``lena_engine_factory`` replaces the adapter built from ``lena_config``, for a host that
        reaches the engine another way.
        """
        self._engine_factory: EngineFactory = engine_factory or ReferenceDiscreteEventAdapter
        self._capability = (
            capability if capability is not None else self._engine_factory().capability_manifest()
        )
        self._plugins = plugins if plugins is not None else official_plugins()
        self._lena_config = lena_config
        self._lena_engine_factory = lena_engine_factory
        self._lena_manifest: EngineCapabilityManifest | None = None
        self._registration_lock = threading.Lock()
        self._lena_lock = threading.RLock()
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
        """The ``Engine Capability Manifest`` of the Python backend of this host."""
        return self._capability

    @property
    def engine_factory(self) -> EngineFactory:
        return self._engine_factory

    @property
    def plugins(self) -> PluginCatalog:
        return self._plugins

    # -- the engine backends ------------------------------------------------------

    def engine_for(
        self, backend: EngineBackendKind = EngineBackendKind.PYTHON_REF
    ) -> SimulationEngineAdapter:
        """A fresh engine of the backend a job asked for.

        @raises EngineUnavailableError: when the backend asked for cannot be run on this host —
            because the host was not told how to reach it, or because its engine program, its
            image or the Docker client is missing. Nothing is started, and no other engine is
            given in its place.
        """
        if backend is EngineBackendKind.PYTHON_REF:
            return self._engine_factory()
        if backend is not EngineBackendKind.NS3_5G_LENA:
            raise _lena_unavailable("unknown_backend", str(backend))
        if self._lena_config is None and self._lena_engine_factory is None:
            raise _lena_unavailable("not_configured")
        if self._lena_config is not None:
            require_available(self._lena_config)
        if self._lena_engine_factory is not None:
            return self._lena_engine_factory()
        config = self._lena_config
        assert config is not None  # the stand was taken above: one of the two is always given
        with self._lena_lock:
            cached = self._lena_manifest
        return LenaContainerEngineAdapter(config, manifest=cached)

    def capability_for(
        self, backend: EngineBackendKind = EngineBackendKind.PYTHON_REF
    ) -> EngineCapabilityManifest:
        """The ``Engine Capability Manifest`` to compile for: the asked-for backend's own.

        The two backends do not offer the same primitives, so a scenario is compiled against the
        engine that will run it. The containerized engine's manifest is read from the engine the
        first time it is needed, and kept: its image is pinned by digest, so what it publishes
        does not change.

        @raises EngineUnavailableError: as :meth:`engine_for`.
        """
        if backend is EngineBackendKind.PYTHON_REF:
            return self._capability
        with self._lena_lock:
            if self._lena_manifest is None:
                self._lena_manifest = self.engine_for(backend).capability_manifest()
            return self._lena_manifest

    def backends(self) -> list[EngineBackendStatus]:
        """Every ``Engine Backend`` the platform knows, and whether this host can run it.

        Nothing is started to answer: the containerized engine is reported from what is installed
        — its program, or the Docker client and the image pinned by digest — and from whether it
        has already answered in this process.
        """
        python = EngineBackendStatus(
            backend=EngineBackendKind.PYTHON_REF,
            available=True,
            reason="available",
            engine_capability_api=self._capability.engine_capability_api,
        )
        return [python, self._lena_status()]

    def _lena_status(self) -> EngineBackendStatus:
        asked = EngineBackendKind.NS3_5G_LENA
        if self._lena_config is None and self._lena_engine_factory is None:
            return EngineBackendStatus(backend=asked, available=False, reason="not_configured")
        if self._lena_config is not None:
            status = probe_lena_backend(self._lena_config, handshake=False)
            if status.available and self._lena_manifest is not None:
                return status.model_copy(
                    update={"engine_capability_api": self._lena_manifest.engine_capability_api}
                )
            return status
        try:  # reached another way: it can be run if it answers
            return EngineBackendStatus(
                backend=asked,
                available=True,
                reason="available",
                engine_capability_api=self.capability_for(asked).engine_capability_api,
            )
        except EngineUnavailableError as error:
            return EngineBackendStatus(
                backend=asked,
                available=False,
                reason=str(error.details.get("reason", "unavailable")),
            )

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

    def _hardware_profile_tag(self) -> str:
        """Compute-backend + Sionna RT availability tag isolating materialization caches."""
        from plugins_examples.sionna_rt_adapter import is_sionna_rt_available

        tag = resolve_backend().cache_tag
        sionna_tag = "sionna=on" if is_sionna_rt_available() else "sionna=off"
        return f"{tag}:{sionna_tag}"

    def compile(
        self,
        scenario: ScenarioSpec,
        store: ArtifactStore,
        *,
        no_cache: bool = False,
        materializer: Materializer | None = None,
        engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF,
        stages: JobStageRecorder | None = None,
        hardware_profile_tag: str | None = None,
    ) -> BuildPlan:
        """Compile ``scenario`` for ``engine_backend`` against this host and persist the plan.

        The scenario is compiled against the capability manifest of that backend, and an engine
        that cannot be run on this host is refused here, before a plan is made for it.

        ``materializer`` replaces the default cached runner of this store — the experiment
        scheduler passes its single-flight one so concurrent runs share one computation. With
        ``stages``, the compilation is recorded as the ``compile_validate`` stage of a job's
        pipeline, and what it materialized as the ``materialize`` stage inside it.

        The catalog is the registry the compilation resolves plugins against: a binding's version
        range takes the newest version the catalog offers inside it, and a version the catalog does
        not offer is unresolved, whatever the store still holds under it from an earlier build.
        """
        self.register_plugins(store)
        capability = self.capability_for(engine_backend)
        inner = materializer if materializer is not None else MaterializationRunner(store)
        timed = _TimedMaterializer(inner, stages) if stages is not None else None
        request = {
            "scenario_id": scenario.scenario_id,
            "nodes": len(scenario.nodes),
            "traffic_flows": len(scenario.traffic_flows),
            "engine_backend": engine_backend.value,
        }
        plugins = dict(self._plugins.manifests)
        hw_tag = (
            hardware_profile_tag
            if hardware_profile_tag is not None
            else self._hardware_profile_tag()
        )
        if stages is None:
            return compile_scenario(
                scenario,
                capability,
                plugins=plugins,
                store=store,
                materialized_plugins=dict(self._plugins.materialized_plugins),
                materializer=inner,
                no_cache=no_cache,
                hardware_profile_tag=hw_tag,
            )
        with stages.stage("compile_validate", request_summary=request) as answer:
            plan = compile_scenario(
                scenario,
                capability,
                plugins=plugins,
                store=store,
                materialized_plugins=dict(self._plugins.materialized_plugins),
                materializer=timed,
                no_cache=no_cache,
                hardware_profile_tag=hw_tag,
            )
            assert timed is not None
            timed.close()
            answer.answer(
                build_plan_digest=plan.build_plan_digest,
                materialized_ir_count=len(plan.materialized_irs),
                locked_plugins=len(plan.resolved_plugins),
                control_instances=sum(len(slot.instance_ids) for slot in plan.control_dag),
            )
        return plan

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

    @contextmanager
    def inference_pool(
        self, plan: BuildPlan, store: ArtifactStore
    ) -> Iterator[GpuInferencePool | None]:
        """The pool of inference a run of ``plan`` builds for itself when none is handed to it.

        A plan that schedules no ``Control Policy Plugin`` in ``shared_gpu_pool`` isolation needs
        no pool: ``None`` is yielded, and nothing of one — not even the search for this host's
        device — touches the run. A plan that schedules one gets a pool of a single slot, built
        from the registry of this host as the scheduler builds an experiment's: one run submits
        one batch at a time, so one slot is all it can use. The pool is closed when the run
        leaves the block, by its success or by its failure.

        @raises ResourceNotFoundError: when the registry of this host holds no factory for a
            pooled policy of the plan. That is refused here, before any engine starts: the pool
            would fail every batch of the run, and the bridge would answer each with a fallback
            action — a run that looks finished and was never controlled.
        """
        pooled = [
            manifest
            for manifest in self.control_manifests(plan, store).values()
            if manifest.isolation is ExecutionIsolation.SHARED_GPU_POOL
        ]
        if not pooled:
            yield None
            return
        unregistered = sorted(
            {
                f"{manifest.plugin_id}@{manifest.version}"
                for manifest in pooled
                if (manifest.plugin_id, manifest.version) not in self._plugins.pool_policies
            }
        )
        if unregistered:
            raise ResourceNotFoundError(
                "no policy is registered in the run's inference pool for"
                f" {', '.join(unregistered)}; add a factory to PluginCatalog.pool_policies",
                details={"reason": "policy_not_registered", "plugins": unregistered},
            )
        pool = SharedGpuInferencePool(
            max_slots=1,
            policies=dict(self._plugins.pool_policies),
            pool_id=f"run:{plan.build_plan_digest[:16]}",
        )
        try:
            yield pool
        finally:
            pool.close()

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
        engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF,
        checkpoint: CheckpointRef | None = None,
        checkpoints_every_s: float | None = None,
        extra_hook: Callable[[ControlStepHook | None], ControlStepHook | None] | None = None,
        stages: JobStageRecorder | None = None,
        should_cancel: Callable[[], bool] | None = None,
        venue_ref: str | None = None,
        window_ms: int | None = None,
    ) -> RunManifest:
        """Execute a compiled plan on a fresh engine of ``engine_backend`` and archive the run.

        ``plan`` must be the one stored under its digest; :func:`compile` persists it. When the run
        fails, the error's details name the ``run_id`` of the failed-run record the runner left.

        ``checkpoint`` is one the store holds, of this very plan: the engine is given it before
        the plan, and the run starts from the virtual time it was taken at. Such a run must name
        the run the checkpoint came from in ``parent_run_id``: made from the same plan it has that
        run's id, and would replace it. With
        ``checkpoints_every_s``, and no checkpoint to start from, the run keeps one of its own at
        every multiple of that interval, in the store. An engine that keeps no checkpoints does
        neither. :meth:`execute_run` returns the same manifest beside the checkpoints and the time
        the run resumed from; this method returns the manifest alone.

        ``extra_hook`` is given the hook the plan's own control instances need, or ``None``, and
        returns the hook that drives the run: a job of a twin session adds the edits of its
        session that way. ``should_cancel`` is asked while the run advances; when it says so the
        run stops as a cancelled one. ``venue_ref`` and ``window_ms`` are written on the manifest
        of a run made in a ``Twin Venue``.

        A run made for a twin session (``session_run`` true, with its ``job_id``) has the job it
        belongs to mixed into its ``run_id``, and one that continues from a checkpoint the
        checkpoint too: two sessions, or two edits of one session, share everything else a run id
        is made of, and would otherwise overwrite one record, or the base run's, with another.
        """
        return self.execute_run(
            plan,
            store,
            replay_mode=replay_mode,
            parent_run_id=parent_run_id,
            experiment_id=experiment_id,
            gpu_pool=gpu_pool,
            engine_backend=engine_backend,
            checkpoint=checkpoint,
            checkpoints_every_s=checkpoints_every_s,
            extra_hook=extra_hook,
            stages=stages,
            should_cancel=should_cancel,
            venue_ref=venue_ref,
            window_ms=window_ms,
        ).manifest

    def execute_run(
        self,
        plan: BuildPlan,
        store: ArtifactStore,
        **options: Any,
    ) -> ExecutedRun:
        """Execute a compiled plan as :meth:`execute` does, with the same options, and return what
        the run left beside its manifest: the checkpoints it kept, in virtual-time order, and the
        virtual time it resumed from, or ``None`` when it started at the beginning."""
        checkpoints: list[CheckpointRef] = []
        should_cancel = options.get("should_cancel")
        engine_backend = options.get("engine_backend", EngineBackendKind.PYTHON_REF)
        stages = options.get("stages")
        if should_cancel is not None and should_cancel():
            raise WsimError(
                "the job was cancelled before its run started",
                details={"reason": "job_cancelled"},
            )
        checkpoint = options.get("checkpoint")
        checkpoints_every_s = options.get("checkpoints_every_s")
        # A run made for a twin session — its first run, or the recomputation of an edit — is told
        # from other runs by the job it belongs to. Sessions that run one and the same plan
        # differ in what a plan does not hold: the venue they are in, the length of their
        # statistics windows, the timed switches of their scene, or — for a run continued from a
        # checkpoint — nothing at all but the edit and the checkpoint it resumes from. Left to
        # the plan alone they would address one record, and one would overwrite another. A run
        # that is no session's has no identity, and the id it always had.
        identity: Mapping[str, Any] | None = None
        if options.get("session_run"):
            identity = {"job_id": options.get("job_id")}
            if checkpoint is not None:
                identity["resumed_from_checkpoint_sha256"] = checkpoint.sha256
        engine = self.engine_for(engine_backend)
        resumed_from_s: float | None = None
        resumable = keeps_checkpoints(engine)
        if checkpoint is not None and options.get("parent_run_id") is None:
            raise SchemaValidationError(
                "a run resumed from a checkpoint must name the run the checkpoint came from as its"
                " parent: made from the same plan, it would otherwise answer under that run's id"
                " and replace it",
                details={"reason": "resumed_run_without_parent"},
            )
        if checkpoint is not None:
            if not resumable:
                raise WsimError(
                    "a checkpoint was given for a run on an engine that keeps none",
                    details={"reason": "engine_keeps_no_checkpoints"},
                )
            # The file is found and verified against its digest before the engine is given it.
            # The checkpoint seam is not part of the engine's protocol: the engine is asked
            # whether it keeps checkpoints (it is, since ``resumable`` says so) and the method is
            # taken by name, as a host that cannot tell which kind of engine it holds does.
            path = store.verify_file_sha256(checkpoint.uri, checkpoint.sha256)
            take_back = getattr(engine, "load_checkpoint", None)
            assert callable(take_back)  # ``keeps_checkpoints`` said so above
            resumed_from_s = float(take_back(path, checkpoint.sha256))
        if checkpoints_every_s is not None and resumed_from_s is None and resumable:
            engine = _CheckpointingEngine(
                engine,
                every_s=checkpoints_every_s,
                duration_s=plan.expanded_scenario.duration_s,
                store=store,
                sink=checkpoints.append,
            )
        hook = self.control_hook(
            plan,
            store,
            gpu_pool=options.get("gpu_pool"),
            run_id=derive_run_id(
                plan,
                engine,
                replay_mode=options.get("replay_mode", ReplayMode.LIVE_REEXEC),
                parent_run_id=options.get("parent_run_id"),
                experiment_id=options.get("experiment_id"),
            ),
        )
        # What the bridge knows of the model policies it handed a device is asked of the bridge
        # itself: a hook wrapped around it may not forward the question (ADR-0016).
        policy_models = getattr(hook, "policy_models", None)
        extra_hook = options.get("extra_hook")
        if extra_hook is not None:
            hook = extra_hook(hook)
        timeout_s = options.get("timeout_s")
        runner = SimulationRunner(
            timeout_s=timeout_s if isinstance(timeout_s, (int, float)) else None,
            stages=stages,
            should_cancel=should_cancel,
        )
        try:
            manifest = runner(
                plan,
                engine,
                store,
                replay_mode=options.get("replay_mode", ReplayMode.LIVE_REEXEC),
                parent_run_id=options.get("parent_run_id"),
                experiment_id=options.get("experiment_id"),
                control_hook=hook,
                identity=identity,
                venue_ref=options.get("venue_ref"),
                window_ms=options.get("window_ms"),
                policy_models=policy_models,
            )
        except WsimError as error:
            if stages is not None:
                stages.failed(error)
            if runner.run_id is not None:
                error.details.setdefault("run_id", runner.run_id)
            raise
        return ExecutedRun(
            manifest=manifest, checkpoints=tuple(checkpoints), resumed_from_s=resumed_from_s
        )

    def run_scenario(
        self,
        scenario: ScenarioSpec,
        store: ArtifactStore,
        *,
        no_cache: bool = False,
        gpu_pool: GpuInferencePool | None = None,
        materializer: Materializer | None = None,
        engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF,
    ) -> RunManifest:
        """Compile ``scenario`` for ``engine_backend`` and execute it once; returns the archived
        ``RunManifest``.

        A policy of the plan in ``shared_gpu_pool`` isolation is served by ``gpu_pool`` when one
        is given — a supplied pool is not closed here — and otherwise by a pool of a single slot
        built for this run from the registry of this host, and closed when the run ends
        (:meth:`inference_pool`). A plan that schedules no such policy is given no pool at all.
        """
        plan = self.compile(
            scenario,
            store,
            no_cache=no_cache,
            materializer=materializer,
            engine_backend=engine_backend,
        )
        if gpu_pool is not None:
            return self.execute(plan, store, gpu_pool=gpu_pool, engine_backend=engine_backend)
        with self.inference_pool(plan, store) as pool:
            return self.execute(plan, store, gpu_pool=pool, engine_backend=engine_backend)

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

        The reproduction runs on the ``Engine Backend`` that ran the parent: one that cannot be run
        here raises :class:`~wsim.contracts.EngineUnavailableError` rather than reproduce a run of
        the containerized engine on the Python engine.
        """
        parent = store.get_run_manifest(parent_run_id)
        engine = self.engine_for(parent.engine_backend)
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


def _lena_unavailable(reason: str, detail: str = "") -> EngineUnavailableError:
    said = {
        "not_configured": "this host was not told how to reach the ns-3 + 5G-LENA engine: give the"
        " gateway a backend configuration to offer it",
        "unknown_backend": f"{detail!r} is not an engine backend the platform knows",
    }.get(reason, reason)
    return EngineUnavailableError(
        f"the ns-3 + 5G-LENA engine cannot be run on this host: {said}",
        details={"engine_backend": EngineBackendKind.NS3_5G_LENA.value, "reason": reason},
    )
