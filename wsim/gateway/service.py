"""``GatewayService`` — what the Remote Job Gateway does, as plain method calls.

The gateway is the compute host's single authority (ADR-0003, ADR-0009): it owns the authoritative
store, compiles and executes what remote clients submit, and answers questions about what it holds.
This module is that behaviour without HTTP — :func:`wsim.gateway.create_gateway_app` exposes it at
``/api/v1/*`` and the ``wsim`` CLI talks to it through :class:`wsim.gateway.GatewayClient`.

Jobs: validated when submitted, executed in the background
---------------------------------------------------------
A submission is *checked before it is admitted*. The scenario is compiled against the host's engine
and store — presets, plugins, assets and materializations resolved — so an invalid scenario is
refused at once with its typed error (a semantic violation as 422, an unknown preset as 404), and a
job that exists is one the host can run. The run itself then happens on a background worker, and
``GET /api/v1/jobs/{job_id}`` reports its progress; a long sweep never holds an HTTP request open.

Idempotency
-----------
A submission may carry an ``Idempotency-Key``. The key is claimed by the first job submitted under
it, and a job's id is derived from ``(key, canonical payload)``:

* the same key and the same payload again return that job — whatever its state — and never start a
  second execution;
* the same key and a different payload is an ``IDEMPOTENCY_CONFLICT`` (409): a key means one
  request.

Claiming a key is one atomic step, shared by every thread of the gateway, so concurrent submissions
of one key admit exactly one execution. Without a key each submission is its own job.

Compute
-------
Jobs execute on a bounded number of workers, in the order they were admitted; a job's runs share
the host's GPU inference slots through :mod:`wsim.gateway.compute`, and an experiment additionally
keeps the slot bound its own ``gpu_worker_slots`` names. An Administrator sets how many jobs run
at once and may pause the scheduler (:mod:`wsim.gateway.dispatch`); every such change is audited.

The Digital Twin
----------------
The gateway is also the one door to what the twin keeps: its venues, scenes, sessions and
snapshots (:class:`~wsim.store.twin_store.TwinStore`), and the streams and pollers of its
``Realtime Ingest`` (:class:`~wsim.realtime.RealtimeStore`). It opens both over its own store, and
puts what the platform ships — the built-in venues, scenes and vocabularies — into the store when
it starts. A scene the store already holds under the name of a shipped one is kept as it is, and
the gateway writes that it stored nothing under that name and starts all the same. What a job
does for a twin session is in :mod:`wsim.gateway.twin`.

The job pipeline
----------------
Each job's passage through the gateway leaves a call record per stage of the pipeline
(:mod:`wsim.scheduler.pipeline`), from its admission here to the archiving of its run.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from plugins_examples import MESH_GENERATOR, PLUGIN_VERSION
from plugins_examples.scenario_generator import DEFAULTS as GENERATOR_DEFAULTS
from plugins_examples.scenario_generator import MeshScenarioGenerator
from plugins_examples.sionna_rt_adapter import is_sionna_rt_available
from wsim.adapters import ingest_asset
from wsim.compiler import check_host_requirements, validate_against_schema
from wsim.compiler.presets import check_preset_keying
from wsim.compute.arbiter import GpuBudgetArbiter, set_default_gpu_arbiter
from wsim.contracts import (
    ArtifactIntegrityError,
    BindingMap,
    DataAlignmentPolicy,
    EngineBackendKind,
    EngineBackendStatus,
    EngineCapabilityManifest,
    HealthResponse,
    IdempotencyConflictError,
    JobKind,
    JobRecord,
    JobResponse,
    JobStageEvent,
    JobStatus,
    JobSubmitRequest,
    PluginKind,
    PluginManifest,
    PresetSummary,
    ReplayMode,
    ReproduceRequest,
    ResourceNotFoundError,
    RunManifest,
    RunMetricsResponse,
    RunnerState,
    RunResponse,
    ScenarioPreset,
    ScenarioSpec,
    SchedulerControlPatch,
    SchedulerControlStatus,
    SchemaValidationError,
    SemanticValidationError,
    TwinSceneBundle,
    ValidateRequest,
    ValidateResponse,
    WsimError,
    sha256_canonical,
)
from wsim.contracts.enums import CpuArch
from wsim.contracts.errors import ForbiddenError
from wsim.contracts.gateway_api import (
    HostStatusResponse,
    ScenarioGenerateRequest,
    ScenarioGenerateResponse,
)
from wsim.contracts.protocols import DataAdapterPlugin, ScenarioGeneratorPlugin
from wsim.contracts.twin import CoverageMethod, JobStageName
from wsim.engine_lena import LenaBackendConfig
from wsim.engine_ref.capability import detect_cpu_arch
from wsim.gateway import identity
from wsim.gateway.compute import HostGpuSlots
from wsim.gateway.dispatch import JobDispatcher, ResourcePool, dispatcher_snapshot
from wsim.gateway.identity import SignedInSession
from wsim.gateway.job_options import JobRunOptions
from wsim.gateway.pollers import PollerLoop
from wsim.gateway.twin import TwinGateway
from wsim.gateway.twin_analysis import TwinAnalyses
from wsim.gpu_pool import detect_compute_device
from wsim.materializer import MaterializationRunner
from wsim.realtime import RealtimeIngestService, RealtimeStore
from wsim.scheduler import (
    EXPERIMENT_SUCCEEDED,
    ExperimentScheduler,
    MaterializationLocks,
    RunExecutor,
    SingleFlightMaterializer,
    analyzers_of,
    envelope_of,
)
from wsim.scheduler.pipeline import JobStageRecorder, new_trace_id
from wsim.store import SeededRng, SqliteArtifactStore
from wsim.store.identity import AccessTokenRecord, AssetRecord, AuditRecord, UserRecord
from wsim.store.twin_store import TwinStore

__all__ = ["MAX_JOB_WORKERS", "GatewayService", "SchedulerAdminStatus", "job_response"]

_logger = logging.getLogger(__name__)

#: The seed the scenario generator uses when the parameters give none: its own default.
DEFAULT_SCENARIO_SEED = int(GENERATOR_DEFAULTS["base_seed"])


#: The most jobs one gateway runs at once, and the largest limit an Administrator may set.
MAX_JOB_WORKERS = 32


@dataclass(frozen=True)
class _Prepared:
    """What validating a submission established, before the job is recorded."""

    target_ref_id: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    build_plan_digest: str | None = None


class SchedulerAdminStatus(SchedulerControlStatus):
    """The job scheduler as its administrator's page reads it: the control status of the frozen
    contract, and how many workers hold a job right now."""

    active_workers: int


@dataclass(frozen=True)
class _Outcome:
    """How a job ended."""

    status: JobStatus
    result: dict[str, Any]
    target_ref_id: str
    error_code: str | None = None


class GatewayService:
    """The use cases of the Remote Job Gateway over one authoritative ``store``."""

    def __init__(
        self,
        store: SqliteArtifactStore,
        *,
        executor: RunExecutor | None = None,
        scheduler: ExperimentScheduler | None = None,
        host_arch: CpuArch | None = None,
        gpu_worker_slots: int = 1,
        gpu_model: str | None = None,
        max_job_workers: int = 2,
        lena_config: LenaBackendConfig | None = None,
        lena_engine_factory: Callable[[], Any] | None = None,
        sionna_rt: bool | None = None,
        max_queue_depth: int | None = None,
        default_run_timeout_s: float | None = None,
        max_experiment_cpu_workers: int | None = None,
    ) -> None:
        """
        ``executor`` is how the host runs a scenario and ``scheduler`` how it runs an experiment;
        both default to this host's reference engine and official plugins. ``host_arch``,
        ``gpu_model`` and ``gpu_worker_slots`` describe the accelerator host to remote clients
        (detected when omitted) and bound its inference slots. ``max_job_workers`` is how many jobs
        execute at once, from 1 to :data:`MAX_JOB_WORKERS`.

        ``sionna_rt`` says whether Sionna RT is installed on this host, which decides what a
        ``Coverage Field`` is traced by when its request names no tracer (:attr:`tracers`) and
        whether a scenario that requires Sionna RT may run here (:meth:`validate`,
        :meth:`submit_job`); probed when omitted.

        ``lena_config`` tells the default executor how to reach the containerized ``ns-3 +
        5G-LENA`` engine — as a service of its own beside the gateway, as a program on the host,
        or as one container per run (ADR-0016) — without which that ``Engine Backend`` is not
        offered here; ``lena_engine_factory`` reaches it another way. Neither applies to an
        ``executor`` given.

        The gateway opens the twin tables and the realtime tables of its store, and puts what the
        platform ships into the former. A job still recorded as running — it was running when a
        gateway before this one stopped — is marked interrupted by a restart here, first of all.
        """
        if scheduler is not None and executor is not None and scheduler.executor is not executor:
            raise ValueError("the scheduler must be the one that runs on the gateway's executor")
        if scheduler is not None and scheduler.worker_model not in {"thread", "auto"}:
            raise ValueError(
                "the gateway runs experiments on thread or auto workers: they share the host's"
                " GPU slots"
            )
        if gpu_worker_slots < 1 or not 1 <= max_job_workers <= MAX_JOB_WORKERS:
            raise ValueError(
                "gpu_worker_slots must be positive and max_job_workers must be from 1 to"
                f" {MAX_JOB_WORKERS}"
            )
        self._executor = (
            executor
            if executor is not None
            else (
                scheduler.executor
                if scheduler is not None
                else RunExecutor(lena_config=lena_config, lena_engine_factory=lena_engine_factory)
            )
        )
        self._scheduler = (
            scheduler if scheduler is not None else ExperimentScheduler(executor=self._executor)
        )
        self._store = store
        self._mat_locks = MaterializationLocks(lock_dir=store.root / ".mat-locks")
        self._default_run_timeout_s = default_run_timeout_s
        self._max_experiment_cpu_workers = (
            max_experiment_cpu_workers
            if max_experiment_cpu_workers is not None
            else max(1, (os.cpu_count() or 4))
        )
        self._mark_interrupted_jobs()
        self._host_arch = host_arch if host_arch is not None else detect_cpu_arch()
        device = detect_compute_device()
        self._gpu_model = gpu_model if gpu_model is not None else device.gpu_model
        self._cuda_version = device.cuda_version
        self._sionna_rt = sionna_rt if sionna_rt is not None else is_sionna_rt_available()
        self._gpu_worker_slots = gpu_worker_slots
        host_arbiter = GpuBudgetArbiter(max_slots=gpu_worker_slots)
        set_default_gpu_arbiter(host_arbiter)
        self._gpu = HostGpuSlots(
            gpu_worker_slots,
            policies=self._executor.plugins.pool_policies,
            device=device,
            arbiter=host_arbiter,
        )
        persisted = self._store.get_scheduler_settings()
        saved_workers = persisted.get("max_job_workers")
        effective_workers = (
            saved_workers
            if isinstance(saved_workers, int)
            and not isinstance(saved_workers, bool)
            and 1 <= saved_workers <= MAX_JOB_WORKERS
            else max_job_workers
        )
        self._dispatcher = JobDispatcher(effective_workers, max_queue_depth=max_queue_depth)
        if persisted.get("paused") is True:
            self._dispatcher.set_limits(paused=True)
        self._claim_lock = threading.Lock()
        self._jobs_lock = threading.Lock()
        self._futures: dict[str, Future[None]] = {}
        self._closed = False
        # The twin's own tables and the realtime tables, each over its own connection to the
        # same authoritative database.
        self._twin_store = TwinStore(store)
        self._realtime_store = RealtimeStore(store)
        self._realtime = RealtimeIngestService(self._realtime_store)
        self.pollers = PollerLoop(self._realtime)
        if self._realtime_store.poller_ids(enabled_only=False):
            self.pollers.start()  # the store already holds pollers: they run from the first moment
        seed_builtin_catalog(self._twin_store)
        self.twin = TwinGateway(self)
        self.twin_analyses = TwinAnalyses(self, self.twin)
        self._recover_pending_jobs()

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}({self._store!r}, host_arch={self._host_arch.value!r},"
            f" gpu_worker_slots={self._gpu_worker_slots})"
        )

    def _mark_interrupted_jobs(self) -> None:
        """Mark the jobs that were running when the gateway before this one stopped (ADR-0016).

        A job runs on a worker of the gateway's own process, so one still recorded as running
        when a gateway starts was running when the gateway before it stopped, and nothing is left
        to end it. Each is recorded as failed by a restart, before this gateway admits any job, so
        that it is never waited for forever: it may be submitted again, or resumed from the last
        checkpoint. A gateway that stopped cleanly left none, and the first gateway over a store
        finds none.
        """
        interrupted = self._store.interrupt_running_jobs()
        if interrupted:
            _logger.warning(
                "%d job(s) were running when the gateway stopped and are marked interrupted by a"
                " restart: %s",
                len(interrupted),
                ", ".join(job.job_id for job in interrupted),
            )

    def _recover_pending_jobs(self) -> None:
        """Re-enqueue persisted ``PENDING`` jobs after a restart; fail unrecoverable orphans."""
        pending = self._store.list_pending_jobs_for_recovery()
        if not pending:
            return
        unrecoverable: list[str] = []
        for job, payload_text in pending:
            if not payload_text or job.session_id is not None:
                unrecoverable.append(job.job_id)
                continue
            try:
                request = JobSubmitRequest.model_validate_json(payload_text)
                build_plan_digest = job.result.get("build_plan_digest")
                if request.job_kind is JobKind.SINGLE_RUN and not isinstance(
                    build_plan_digest, str
                ):
                    prepared = self._prepare(request, None)
                else:
                    prepared = _Prepared(
                        target_ref_id=job.target_ref_id,
                        result=dict(job.result),
                        build_plan_digest=(
                            build_plan_digest if isinstance(build_plan_digest, str) else None
                        ),
                    )
                self._admit(
                    job.job_id,
                    self._execute,
                    job.job_id,
                    request,
                    prepared,
                    job.submitted_by_user_id,
                    None,
                    JobRunOptions(),
                    pool=self._pool_for_request(request),
                )
            except Exception:
                _logger.warning("pending job %s could not be recovered after restart", job.job_id)
                unrecoverable.append(job.job_id)
        if unrecoverable:
            marked = self._store.interrupt_pending_jobs(unrecoverable)
            if marked:
                _logger.warning(
                    "%d unrecoverable pending job(s) marked interrupted by restart: %s",
                    len(marked),
                    ", ".join(item.job_id for item in marked),
                )

    # -- what the host is and holds -----------------------------------------------

    @property
    def store(self) -> SqliteArtifactStore:
        """The single authoritative store of this compute host."""
        return self._store

    @property
    def twin_store(self) -> TwinStore:
        """The twin tables of the authoritative store: venues, scenes, sessions and snapshots."""
        return self._twin_store

    @property
    def realtime_store(self) -> RealtimeStore:
        """The realtime streams and pollers of the authoritative store."""
        return self._realtime_store

    @property
    def realtime(self) -> RealtimeIngestService:
        """The one door through which ``Realtime Event``s enter this host."""
        return self._realtime

    def health(self) -> HealthResponse:
        return HealthResponse(
            host_arch=self._host_arch,
            gpu_model=self._gpu_model,
            gpu_worker_slots=self._gpu_worker_slots,
        )

    # -- what this host computes with (Data Origin, ADR-0016) ----------------------------

    @property
    def tracers(self) -> tuple[CoverageMethod, ...]:
        """The tracers this host has, in alphabetical order: the built-in ray caster always, and
        Sionna RT where it is installed — the image with the GPU stack."""
        return ("builtin_ray_caster", "sionna_rt") if self._sionna_rt else ("builtin_ray_caster",)

    @property
    def default_coverage_method(self) -> CoverageMethod:
        """Who traces a ``Coverage Field`` whose request names no tracer: Sionna RT where the host
        has it, and otherwise the built-in ray caster."""
        return "sionna_rt" if self._sionna_rt else "builtin_ray_caster"

    @property
    def cuda_version(self) -> str | None:
        """The CUDA version PyTorch reports on this host; ``None`` where there is none."""
        return self._cuda_version

    def host_status(self) -> HostStatusResponse:
        """How busy this compute host is, as the console's host status page reads it.

        Every number here is a count the gateway keeps — the store's pending and running
        jobs, the configured concurrency limits, and the GPU inference slots currently
        holding a batch (the permits of :class:`~wsim.gateway.compute.HostGpuSlots`). The
        platform measures nothing about the accelerator device itself: GPU utilisation and
        memory are not numbers this page can report.
        """
        return HostStatusResponse(
            host_arch=self._host_arch,
            gpu_model=self._gpu_model,
            jobs_pending=self._store.count_jobs(status=JobStatus.PENDING),
            jobs_running=self._store.count_jobs(status=JobStatus.RUNNING),
            max_job_workers=self._dispatcher.max_job_workers,
            gpu_worker_slots=self._gpu_worker_slots,
            gpu_slots_in_use=_gpu_slots_in_use(self._gpu),
        )

    def capabilities(self) -> EngineCapabilityManifest:
        """The ``Engine Capability Manifest`` of the engine this host executes with."""
        return self._executor.capability

    def list_presets(self) -> list[PresetSummary]:
        return [
            PresetSummary(preset_id=preset_id, version=version, sha256=sha256)
            for preset_id, version, sha256 in self._store.list_presets()
        ]

    def create_preset(self, preset: ScenarioPreset) -> PresetSummary:
        """Register an immutable ``Scenario Preset`` version in the store.

        Registering the same version with the same content again changes nothing. The same version
        with different content is refused with the store's
        :class:`~wsim.contracts.ArtifactIntegrityError` (409).
        """
        check_preset_keying(preset)
        digest = self._store.register_preset(preset)
        return PresetSummary(preset_id=preset.preset_id, version=preset.version, sha256=digest)

    def validate(
        self,
        request: ValidateRequest,
        *,
        actor: UserRecord | None = None,
        engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF,
    ) -> ValidateResponse:
        """Dry-run compilation: the preview ``BuildPlan``, or the typed error that stopped it.

        With an ``actor``, an asset the actor may not use is refused before compilation —
        see :meth:`_check_scenario_assets`. A scenario that requires Sionna RT is refused on a
        host without it before anything is compiled — see :meth:`_check_host_requirements`. The
        scenario is compiled for ``engine_backend``, since the two backends do not offer the same
        primitives: a scene is worth what the engine that will run it can make of it.
        """
        if actor is not None:
            self._check_scenario_assets(request.scenario, actor)
        try:
            self._check_host_requirements(request.scenario)
            plan = self._executor.compile(
                request.scenario,
                self._store,
                no_cache=request.no_cache,
                engine_backend=engine_backend,
            )
        except WsimError as error:
            return ValidateResponse(valid=False, error=envelope_of(error))
        return ValidateResponse(valid=True, build_plan=plan)

    # -- the scenario generator ---------------------------------------------------

    def generate_scenario(self, request: ScenarioGenerateRequest) -> ScenarioGenerateResponse:
        """The scenario the platform's own generator makes of ``request``'s parameters.

        The generator is the registered ``ScenarioGeneratorPlugin`` of the official plugins, and
        its rules are the ones the plugin declares: the parameters are checked against them here
        exactly as the compiler checks a plugin's parameters, so a parameter the generator does
        not know — which it would otherwise silently ignore, generating its default network — and
        a value it cannot work with, which would make it fail deep inside itself, are both
        refused as one ``SCHEMA_VALIDATION_ERROR`` that names the parameter. A parameter left
        out takes the generator's own default.

        The seed follows the generator's rule: the scenario's ``base_seed`` is also the seed of
        its placement, so the same parameters always give the same network. Nothing is stored and
        no job is made: a generated scenario is submitted like any other.
        """
        manifest, generator = self._scenario_generator()
        parameters = request.model_dump(mode="json", exclude_none=True)
        validate_against_schema(
            parameters,
            manifest.config_schema,
            subject="the scenario generator's parameters",
        )
        seed = int(parameters.get("base_seed", DEFAULT_SCENARIO_SEED))
        scenario = generator().generate(parameters, SeededRng(seed, "scenario"))
        return ScenarioGenerateResponse(scenario=scenario, parameters=parameters)

    def _scenario_generator(self) -> tuple[PluginManifest, type[ScenarioGeneratorPlugin]]:
        """The official scenario generator: its manifest and its class, from the host's plugins."""
        key = (MESH_GENERATOR, PLUGIN_VERSION)
        manifest = self._executor.plugins.manifests.get(key)
        if manifest is None or manifest.kind is not PluginKind.SCENARIO_GENERATOR:
            raise ResourceNotFoundError(
                f"no scenario generator is registered as '{key[0]}@{key[1]}' on this host",
                details={"plugin_id": key[0], "version": key[1]},
            )
        return manifest, MeshScenarioGenerator

    # -- jobs ---------------------------------------------------------------------

    def submit_job(
        self,
        request: JobSubmitRequest,
        idempotency_key: str | None = None,
        *,
        submitted_by_user_id: str | None = None,
        actor: UserRecord | None = None,
        job_options: JobRunOptions | None = None,
    ) -> JobResponse:
        """Validate ``request``, admit it as a job, and start executing it in the background.

        With an ``idempotency_key``, a job already claimed under it is returned instead — the same
        one for the same payload, an :class:`~wsim.contracts.IdempotencyConflictError` for a
        different one. Without one, every call is a new job. ``submitted_by_user_id`` records the
        user the job belongs to; ``None`` is a job of the pre-console era. An ``actor`` is the
        identified user submitting the job: their id is recorded as the submitter, and an asset
        the actor may not use is refused before compilation (see :meth:`_check_data_bindings`).

        The job runs on the ``Engine Backend`` its request asks for. One that cannot be run on
        this host is refused here, with :class:`~wsim.contracts.EngineUnavailableError` (503), and
        nothing is recorded as a job: no other engine runs it in its place.

        ``job_options`` is what a job of a twin session adds to a single run (see
        :class:`JobRunOptions`); a job submitted outside any session is given none.

        Every job leaves a call record for each stage of its pipeline, from its admission here on.
        """
        if idempotency_key is not None and not idempotency_key.strip():
            raise SchemaValidationError(
                "the Idempotency-Key header must name a key; it cannot be blank",
                details={"reason": "blank_idempotency_key"},
            )
        options = job_options if job_options is not None else JobRunOptions()
        if actor is not None:
            self._check_data_bindings(request, actor)
            submitted_by_user_id = actor.user_id
        _check_request(request)
        key = idempotency_key if idempotency_key is not None else f"auto:{uuid.uuid4().hex}"
        job_id = _job_id(key, request)
        recoverable = (
            options.session_id is None
            and options.extra_hook is None
            and options.result_of is None
            and options.after_success is None
        )
        # Hold _claim_lock strictly for the atomic idempotency claim + initial DB row so heavy
        # compilation and Sionna RT ray tracing never serialize concurrent submissions across users.
        with self._claim_lock:
            existing = self._store.get_job_by_idempotency_key(key)
            if existing is not None:
                return _replay(existing, job_id, key)
            recorder = JobStageRecorder(
                self._store,
                job_id=job_id,
                trace_id=new_trace_id(),
                api_path=options.api_path or "/api/v1/jobs",
                analysis=options.analysis,
            )
            job = JobRecord(
                job_id=job_id,
                idempotency_key=key,
                job_kind=request.job_kind,
                submitted_host=request.submitted_host,
                status=JobStatus.PENDING,
                submitted_by_user_id=submitted_by_user_id,
                engine_backend=request.engine_backend,
                session_id=options.session_id,
                edit_seq=options.edit_seq,
            )
            self._store.save_job(job)
            if recoverable:
                self._store.save_job_request_payload(
                    job_id, json.dumps(request.model_dump(mode="json"), separators=(",", ":"))
                )
        try:
            with recorder.stage(
                "gateway_ingest", request_summary=_submission_summary(request, options)
            ) as admitted:
                prepared = self._prepare(request, recorder)
                self._store.save_job(
                    job.model_copy(
                        update={
                            "target_ref_id": prepared.target_ref_id,
                            "result": {**prepared.result, "trace_id": recorder.trace_id},
                        }
                    )
                )
                identity.record_audit(
                    self._store,
                    submitted_by_user_id,
                    "submit_job",
                    identity.OUTCOME_SUCCESS,
                    {
                        "job_id": job_id,
                        "job_kind": request.job_kind.value,
                        "parent_run_id": request.parent_run_id,
                        "engine_backend": request.engine_backend.value,
                        "trace_id": recorder.trace_id,
                        "session_id": options.session_id,
                    },
                )
                self._admit(
                    job_id,
                    self._execute,
                    job_id,
                    request,
                    prepared,
                    submitted_by_user_id,
                    recorder,
                    options,
                    pool=self._pool_for_request(request),
                )
                admitted.answer(
                    job_id=job_id,
                    status=JobStatus.PENDING.value,
                    engine_backend=request.engine_backend.value,
                    trace_id=recorder.trace_id,
                )
        except WsimError as error:
            recorder.fail_open(error)
            self._store.save_job(
                self._store.get_job(job_id).model_copy(
                    update={
                        "status": JobStatus.CANCELLED,
                        "error_code": error.error_code,
                        "result": {"error": envelope_of(error).model_dump(mode="json")},
                    }
                )
            )
            raise
        return _response(self._store.get_job(job_id))

    def cancel_job(self, actor: UserRecord, job_id: str) -> JobResponse:
        """Cancel a ``PENDING`` or ``RUNNING`` job visible to ``actor``."""
        current = self._store.get_job(job_id)
        if not identity.job_visible_to(actor, current.submitted_by_user_id):
            raise ResourceNotFoundError(
                f"job job_id={job_id!r} is not registered", details={"job_id": job_id}
            )
        updated, changed = self._store.cancel_job(job_id)
        if changed:
            with self._jobs_lock:
                future = self._futures.get(job_id)
            if future is not None:
                future.cancel()
            identity.record_audit(
                self._store,
                actor.user_id,
                "cancel_job",
                identity.OUTCOME_SUCCESS,
                {"job_id": job_id, "previous_status": current.status.value},
            )
        return _response(updated)

    def get_job(self, job_id: str) -> JobResponse:
        """The current state of a job (404 when unknown)."""
        return _response(self._store.get_job(job_id))

    def reproduce(
        self,
        run_id: str,
        request: ReproduceRequest | None = None,
        idempotency_key: str | None = None,
        *,
        submitted_by_user_id: str | None = None,
        actor: UserRecord | None = None,
    ) -> JobResponse:
        """Submit a job that reproduces run ``run_id`` (see :meth:`submit_job`)."""
        wanted = request if request is not None else ReproduceRequest()
        return self.submit_job(
            JobSubmitRequest(
                job_kind=JobKind.REPRODUCE,
                submitted_host=wanted.submitted_host,
                parent_run_id=run_id,
                replay_mode=wanted.replay_mode,
            ),
            idempotency_key,
            submitted_by_user_id=submitted_by_user_id,
            actor=actor,
        )

    def get_run(self, run_id: str) -> RunResponse:
        """The ``RunManifest`` of a run (404 when unknown)."""
        return RunResponse(manifest=self._store.get_run_manifest(run_id))

    def get_run_metrics(self, run_id: str) -> RunMetricsResponse:
        """The metrics of a run and the reports of the analyzers its plan calls for."""
        manifest = self._store.get_run_manifest(run_id)
        reports: dict[str, Any] = {}
        if manifest.runner_state is RunnerState.SUCCEEDED:  # only a finished run has traces
            plan = self._store.get_build_plan(manifest.build_plan_digest)
            reports = {
                name: factory(None).analyze(manifest, self._store.root)
                for name, factory in analyzers_of(plan, self._executor.plugins).items()
            }
        return RunMetricsResponse(
            run_id=run_id,
            confidence_level=manifest.confidence_level.value,
            metrics=manifest.metrics_summary,
            analysis_reports=reports,
        )

    # -- identity -----------------------------------------------------------------
    #
    # Delegations to :mod:`wsim.gateway.identity`, where the behaviour lives; the HTTP layer and
    # the ``wsim gateway create-administrator`` command reach identity only through these.

    def sign_in(self, username: str, password: str) -> SignedInSession:
        """Sign a user in, or refuse with one :class:`~wsim.contracts.UnauthenticatedError`."""
        return identity.sign_in(self._store, username, password)

    def sign_out(self, session_id: str, actor: UserRecord) -> None:
        """End one console session."""
        identity.sign_out(self._store, session_id, actor)

    def authenticate(
        self, *, session_id: str | None = None, token: str | None = None
    ) -> UserRecord | None:
        """The user the presented credentials name, or ``None``."""
        return identity.authenticate(self._store, session_id=session_id, token=token)

    def create_user(
        self, actor: UserRecord, username: str, password: str, *, is_admin: bool
    ) -> UserRecord:
        """Create an account as ``actor`` (see :func:`wsim.gateway.identity.create_user`)."""
        return identity.create_user(self._store, actor, username, password, is_admin=is_admin)

    def set_user_password(self, actor: UserRecord, user_id: str, password: str) -> None:
        """Reset an account's password as ``actor``; its sessions and tokens are revoked."""
        identity.set_user_password(self._store, actor, user_id, password)

    def set_user_active(self, actor: UserRecord, user_id: str, is_active: bool) -> None:
        """Activate or deactivate an account as ``actor``; deactivating revokes credentials."""
        identity.set_user_active(self._store, actor, user_id, is_active)

    def set_user_admin(self, actor: UserRecord, user_id: str, is_admin: bool) -> None:
        """Grant or withdraw the administrator role as ``actor``."""
        identity.set_user_admin(self._store, actor, user_id, is_admin)

    def create_access_token(
        self, actor: UserRecord, user_id: str, name: str
    ) -> tuple[AccessTokenRecord, str]:
        """One access token of ``user_id`` as ``actor``; the text is returned once, never stored."""
        return identity.create_access_token(self._store, actor, user_id, name)

    def revoke_access_token(self, actor: UserRecord, token_id: str) -> AccessTokenRecord:
        """Revoke one access token as ``actor``; a user revokes only their own."""
        return identity.revoke_access_token(self._store, actor, token_id)

    def list_access_tokens(self, user_id: str) -> list[AccessTokenRecord]:
        """Every token of ``user_id``, revoked ones included, newest first."""
        return self._store.list_access_tokens(user_id)

    def get_user(self, user_id: str) -> UserRecord:
        """One account (404 when unknown)."""
        return self._store.get_user(user_id)

    def list_users(self) -> list[UserRecord]:
        """Every account, ordered by username without regard to case."""
        return self._store.list_users()

    def bootstrap_administrator(self, username: str, password: str) -> UserRecord:
        """Create the first administrator and give them the jobs that predate any user."""
        return identity.bootstrap_administrator(self._store, username, password)

    def record_audit(
        self, actor_id: str | None, action: str, outcome: str, detail: dict[str, Any] | None = None
    ) -> None:
        """Append one audit record through the identity module's single door."""
        identity.record_audit(self._store, actor_id, action, outcome, detail or {})

    def list_audit(
        self,
        *,
        user_id: str | None = None,
        action: str | None = None,
        limit: int = 100,
        before: int | None = None,
    ) -> list[AuditRecord]:
        """Audit records newest first, filtered, up to ``limit`` (see
        :func:`wsim.gateway.identity.list_audit`)."""
        return identity.list_audit(
            self._store, user_id=user_id, action=action, limit=limit, before=before
        )

    # -- measured data assets ------------------------------------------------------

    def ingest_asset(
        self,
        actor: UserRecord,
        plugin: DataAdapterPlugin,
        raw_path: Path,
        asset_id: str,
        version: str,
        binding: BindingMap,
        policy: DataAlignmentPolicy | None = None,
    ) -> AssetRecord:
        """Ingest the raw export at ``raw_path`` as ``actor``'s Collected Data Asset.

        The canonical ingestion is the very :func:`wsim.adapters.ingest_asset` the
        ``wsim ingest`` command makes — the same adapter conversion, the same validation,
        the same digest check — so the same bytes give the same asset whichever way they
        arrive. The asset belongs to ``actor``; an asset the command line ingested has no
        owner and belongs to the administrators. Registering an ``(asset_id, version)``
        that already exists is an idempotent no-op for identical content, whatever way it
        was ingested — but a version another user's asset already occupies, or an unowned
        one an ordinary user tries to occupy by re-ingesting, is an
        :class:`~wsim.contracts.ArtifactIntegrityError` (409). The ingest is audited,
        naming the actor and the asset.
        """
        existed = True
        try:
            self._store.get_asset_record(asset_id, version)
        except ResourceNotFoundError:
            existed = False
        if existed:
            _reject_unclaimable(
                self._store.get_asset_owner(asset_id, version), actor, asset_id, version
            )

        try:
            ingest_asset(
                plugin,
                str(raw_path),
                asset_id,
                version,
                binding,
                policy if policy is not None else DataAlignmentPolicy(),
                self._store,
            )
        except ArtifactIntegrityError as error:
            # The platform keeps one copy of a file, so the same bytes are one asset whoever
            # uploads them: this upload's bytes make an asset that already exists, and that
            # asset is not the actor's — their own would have been left as it is. The store's
            # refusal names the asset the content is registered as, which is another user's:
            # through the gateway it is answered without that, as every other record of
            # another user is, so that the upload learns of the collision and nothing else.
            if error.details.get("reason") != "duplicate_content":
                raise
            raise ArtifactIntegrityError(
                f"asset (asset_id={asset_id!r}, version={version!r}): its content is already"
                " registered as an asset you do not own; identical content is one asset,"
                " whatever name it is uploaded under",
                details={
                    "asset_id": asset_id,
                    "version": version,
                    "sha256": error.details.get("sha256"),
                    "reason": "duplicate_content",
                },
            ) from error
        record = self._store.get_asset_record(asset_id, version)
        if not existed and record.owner_user_id is None:
            # This request created the row: its uploader becomes the owner, unless a
            # concurrent ingest of the same content claimed it first.
            record = self._store.claim_asset_owner(asset_id, version, actor.user_id)
        _reject_unclaimable(record.owner_user_id, actor, asset_id, version)
        identity.record_audit(
            self._store,
            actor.user_id,
            "ingest_asset",
            identity.OUTCOME_SUCCESS,
            {
                "asset_id": record.asset_id,
                "version": record.version,
                "kind": record.kind.value,
                "sha256": record.sha256,
            },
        )
        return record

    def list_assets(self, actor: UserRecord) -> list[AssetRecord]:
        """The assets ``actor`` may see: an administrator every asset, a user their own."""
        if actor.is_admin:
            return self._store.list_assets()
        return self._store.list_assets(owner_user_id=actor.user_id)

    def asset_file(self, actor: UserRecord, asset_id: str, version: str) -> Path:
        """The local path of an asset's canonical Parquet file, its bytes verified.

        An asset the asking user may not read — another user's, or an unowned one for an
        ordinary user — is not found to them, exactly as an unknown one is.
        """
        _visible_asset(self._store, actor, asset_id, version)
        record = self._store.get_asset_record(asset_id, version)
        return self._store.verify_file_sha256(record.uri, record.sha256)

    # -- the engine backends and the job scheduler --------------------------------

    def engine_backends(self) -> list[EngineBackendStatus]:
        """Every ``Engine Backend`` the platform knows, and whether this host can run it."""
        return self._executor.backends()

    def scheduler_status(self) -> SchedulerAdminStatus:
        """The job scheduler as it stands, for the administrator's page of the pipeline."""
        return _scheduler_status(self._store, self._dispatcher, self._gpu)

    def control_scheduler(
        self, actor: UserRecord, patch: SchedulerControlPatch
    ) -> SchedulerAdminStatus:
        """Change how many jobs run at once, or whether the scheduler is paused.

        Only an Administrator may: anyone else is refused (403), and the refusal is audited. A
        limit outside 1 to :data:`MAX_JOB_WORKERS` is refused (400) and changes nothing. Every
        change is audited with what it changed from and to; a patch that changes nothing is not.
        """
        if not actor.is_admin:
            identity.record_audit(
                self._store,
                actor.user_id,
                ACTION_SCHEDULER_CONTROL,
                identity.OUTCOME_FAILURE,
                {"reason": "administrator_required"},
            )
            raise ForbiddenError(_ADMIN_ONLY, details={"reason": "administrator_required"})
        if patch.max_job_workers is not None and not (
            1 <= patch.max_job_workers <= MAX_JOB_WORKERS
        ):
            raise SchemaValidationError(
                f"max_job_workers is from 1 to {MAX_JOB_WORKERS}, not {patch.max_job_workers}",
                details={
                    "max_job_workers": patch.max_job_workers,
                    "maximum": MAX_JOB_WORKERS,
                    "reason": "limit_out_of_range",
                },
            )
        before = self._dispatcher.state()
        try:
            self._dispatcher.set_limits(max_job_workers=patch.max_job_workers, paused=patch.paused)
        except ValueError as error:
            raise SchemaValidationError(
                str(error), details={"reason": "limit_out_of_range"}
            ) from error
        changes: dict[str, dict[str, Any]] = {}
        after = self._dispatcher.state()
        if after.max_job_workers != before.max_job_workers:
            changes["max_job_workers"] = {
                "from": before.max_job_workers,
                "to": after.max_job_workers,
            }
        self._store.save_scheduler_settings(
            max_job_workers=after.max_job_workers, paused=after.paused
        )
        if after.paused != before.paused:
            changes["paused"] = {"from": before.paused, "to": after.paused}
        if changes:
            identity.record_audit(
                self._store,
                actor.user_id,
                ACTION_SCHEDULER_CONTROL,
                identity.OUTCOME_SUCCESS,
                {"changes": changes, "scheduler": dispatcher_snapshot(self._dispatcher)},
            )
        return _scheduler_status(self._store, self._dispatcher, self._gpu)

    def pipeline_events(
        self,
        actor: UserRecord,
        *,
        job_id: str | None = None,
        run_id: str | None = None,
        trace_id: str | None = None,
    ) -> list[JobStageEvent]:
        """The call records of the job pipeline, oldest first.

        Each of ``job_id``, ``run_id`` and ``trace_id`` narrows the records to those that name it.
        An Administrator reads every record of the host; anyone else reads those of their own jobs
        alone, and a job, a run or a trace that is not theirs is not found to them (404).
        """
        # 404 when unknown; another user's job or run is not found, exactly as an unknown one is
        # not, so that the answer never says whose it is.
        if job_id is not None and not actor.is_admin:
            submitted_by = self._store.get_job(job_id).submitted_by_user_id
            if not identity.job_visible_to(actor, submitted_by):
                raise ResourceNotFoundError(
                    f"job job_id={job_id!r} is not registered", details={"job_id": job_id}
                )
        if (
            run_id is not None
            and not actor.is_admin
            and not identity.run_visible_to(self._store, actor, run_id)
        ):
            raise ResourceNotFoundError(
                f"run run_id={run_id!r} is not registered", details={"run_id": run_id}
            )
        records = self._store.list_job_stage_events(
            job_id=job_id,
            run_id=run_id,
            trace_id=trace_id,
            submitted_by_user_id=None if actor.is_admin else actor.user_id,
        )
        if trace_id is not None and not records and not actor.is_admin:
            # A trace names records only through them: another user's trace reads as no trace.
            anyone = self._store.list_job_stage_events(trace_id=trace_id)
            if anyone:
                raise ResourceNotFoundError(
                    f"trace trace_id={trace_id!r} is not registered", details={"trace_id": trace_id}
                )
        return records

    def diagnostic_step(self, actor: UserRecord) -> JobResponse:
        """Submit the smallest job there is, for an Administrator to see the pipeline whole.

        The job is a real one — one short run of two nodes — submitted as any job is, so it
        passes through all six stages of the pipeline and leaves a record of each. The refusal of
        anyone but an Administrator is audited, and so is the submission.
        """
        if not actor.is_admin:
            identity.record_audit(
                self._store,
                actor.user_id,
                ACTION_DIAGNOSTIC_STEP,
                identity.OUTCOME_FAILURE,
                {"reason": "administrator_required"},
            )
            raise ForbiddenError(_ADMIN_ONLY, details={"reason": "administrator_required"})
        submitted = self.submit_job(
            JobSubmitRequest(
                job_kind=JobKind.SINGLE_RUN,
                submitted_host="gateway-diagnostic",
                scenario=_diagnostic_scenario(),
            ),
            f"diagnostic:{actor.user_id}:{uuid.uuid4().hex}",
            actor=actor,
            job_options=JobRunOptions(api_path="/api/v1/admin/scheduler/diagnostic-step"),
        )
        identity.record_audit(
            self._store,
            actor.user_id,
            ACTION_DIAGNOSTIC_STEP,
            identity.OUTCOME_SUCCESS,
            {"job_id": submitted.job_id},
        )
        return submitted

    def close(self) -> None:
        """Stop admitting jobs. Queued jobs are cancelled; running ones finish first.

        The twin and realtime tables are closed after the jobs, and so is the door through which
        realtime events enter.
        """
        with self._jobs_lock:
            self._closed = True
            futures = dict(self._futures)
        for job_id, future in futures.items():
            if future.cancel():  # only a job that never reached a worker can still be cancelled
                self._set_status(job_id, JobStatus.CANCELLED)
        self._dispatcher.shutdown()
        self._gpu.close()
        self.pollers.stop()
        self._realtime.close()
        self._realtime_store.close()
        self._twin_store.close()

    # -- internals: admission ------------------------------------------------------

    def _check_data_bindings(self, request: JobSubmitRequest, actor: UserRecord) -> None:
        """Every asset the submission's scenario binds must be one ``actor`` may use.

        An asset the actor may not use is refused before anything compiles: an unknown or
        invisible asset is a 404, exactly as an unknown job is, so a submission never
        reveals that another user's asset exists.
        """
        scenario = request.scenario
        if request.job_kind is JobKind.EXPERIMENT and request.experiment is not None:
            scenario = request.experiment.scenario
        if scenario is not None:
            self._check_scenario_assets(scenario, actor)

    def _check_scenario_assets(self, scenario: ScenarioSpec, actor: UserRecord) -> None:
        """Resolve every data binding's owner: an invisible asset is a 404 (never a 403)."""
        for binding in scenario.data_bindings:
            _visible_asset(self._store, actor, binding.asset_id, binding.asset_version)

    def _check_host_requirements(self, scenario: ScenarioSpec) -> None:
        """Refuse a scenario that requires what this host lacks, before anything of it is compiled.

        A scenario that sets ``requires_sionna_rt`` needs Sionna RT. The gateway judges that by
        what it was told of its host, or probed when it started — the one account of the host that
        also decides what a ``Coverage Field`` is traced by — so that the two never disagree. The
        compiler asks the host the same question on its own; this gateway's answer comes first.
        """
        check_host_requirements(scenario, sionna_rt_available=self._sionna_rt)

    def _prepare(
        self, request: JobSubmitRequest, recorder: JobStageRecorder | None = None
    ) -> _Prepared:
        """Check that the host can run ``request``; raises the typed error when it cannot.

        The scenario is compiled for the ``Engine Backend`` the request asks for: an engine that
        cannot be run on this host is refused with :class:`~wsim.contracts.EngineUnavailableError`
        before anything is recorded of the run. A scenario that requires Sionna RT is refused on a
        host without it the same way, before anything is compiled. With a ``recorder``, the
        compilation is the ``compile_validate`` stage of the job's pipeline.
        """
        kind = request.job_kind
        backend = request.engine_backend
        materializer = SingleFlightMaterializer(MaterializationRunner(self._store), self._mat_locks)
        if kind is JobKind.SINGLE_RUN:
            assert request.scenario is not None
            self._check_host_requirements(request.scenario)
            plan = self._executor.compile(
                request.scenario,
                self._store,
                no_cache=request.no_cache,
                materializer=materializer,
                engine_backend=backend,
                stages=recorder,
            )
            return _Prepared(
                result={"build_plan_digest": plan.build_plan_digest},
                build_plan_digest=plan.build_plan_digest,
            )
        if kind is JobKind.EXPERIMENT:
            assert request.experiment is not None
            spec = request.experiment
            self._check_host_requirements(spec.scenario)
            variants = self._scheduler.expand(spec)
            self._executor.compile(
                spec.scenario,
                self._store,
                no_cache=request.no_cache,
                materializer=materializer,
                engine_backend=backend,
                stages=recorder,
            )
            if spec.baseline_run_id is not None:
                self._store.get_run_manifest(spec.baseline_run_id)
            return _Prepared(
                target_ref_id=spec.experiment_id,
                result={"run_count": len(variants), "engine_backend": backend.value},
            )
        assert kind is JobKind.REPRODUCE and request.parent_run_id is not None
        # A reproduction runs the parent's plan again: what is validated here is that the parent
        # is a run that can be reproduced and that its engine can be run on this host.
        with _stage(recorder, "compile_validate", {"parent_run_id": request.parent_run_id}):
            parent = self._store.get_run_manifest(request.parent_run_id)
            if parent.runner_state is not RunnerState.SUCCEEDED:
                raise SemanticValidationError(
                    f"run '{request.parent_run_id}' ended in {parent.runner_state.value} and has"
                    " no complete results to reproduce; only a succeeded run can be reproduced",
                    details={"reason": "parent_not_succeeded", "run_id": request.parent_run_id},
                )
            if parent.engine_backend is not EngineBackendKind.PYTHON_REF:
                self._executor.capability_for(parent.engine_backend)
        return _Prepared(
            target_ref_id=request.parent_run_id,
            result={"replay_mode": request.replay_mode.value},
        )

    def _pool_for_request(self, request: JobSubmitRequest) -> ResourcePool:
        """Route a job to its resource pool (``lena_io``, ``gpu_compute``, or ``cpu_sim``)."""
        if request.engine_backend is EngineBackendKind.NS3_5G_LENA:
            return "lena_io"
        scenario = request.scenario
        if request.job_kind is JobKind.EXPERIMENT and request.experiment is not None:
            scenario = request.experiment.scenario
        if scenario is not None:
            if scenario.requires_sionna_rt:
                return "gpu_compute"
            for binding in scenario.plugin_bindings.values():
                if "sionna" in binding.plugin_id:
                    return "gpu_compute"
                for (plugin_id, _version), manifest in self._executor.plugins.manifests.items():
                    if (
                        plugin_id == binding.plugin_id
                        and manifest.isolation.value == "shared_gpu_pool"
                    ):
                        return "gpu_compute"
        return "cpu_sim"

    def _admit(
        self,
        job_id: str,
        task: Callable[..., None],
        *args: Any,
        pool: ResourcePool = "cpu_sim",
    ) -> None:
        """Hand a recorded job to the background workers of ``pool``.

        A job waits there while the scheduler is paused or every worker is busy, and starts in the
        order it was admitted. If the gateway closes while it waits, it never runs and is recorded
        as cancelled.
        """
        with self._jobs_lock:
            if self._closed:
                raise WsimError(
                    "the gateway is shutting down and admits no new job",
                    details={"reason": "gateway_closed", "job_id": job_id},
                )
            self._futures[job_id] = self._dispatcher.submit(
                lambda: task(*args),
                on_refused=lambda: self._set_status(job_id, JobStatus.CANCELLED),
                pool=pool,
            )

    # -- internals: execution ------------------------------------------------------

    def _execute(
        self,
        job_id: str,
        request: JobSubmitRequest,
        prepared: _Prepared,
        submitted_by_user_id: str | None,
        recorder: JobStageRecorder | None = None,
        options: JobRunOptions | None = None,
    ) -> None:
        """Run one admitted job to its end and record how it ended; never raises.

        The job is claimed first — pending becomes running in one step — and a job that is no
        longer pending is not run at all: one cancelled while it waited behind the scheduler, or
        behind other jobs, stays cancelled, records no execution stage, and never becomes a
        session's run.
        """
        settings = options if options is not None else JobRunOptions()
        try:
            claimed = self._store.claim_pending_job(job_id)
        except WsimError:
            claimed = False  # a job the store no longer holds is not one to run
        if not claimed:
            with self._jobs_lock:
                self._futures.pop(job_id, None)
            return
        try:
            outcome = self._run_job(
                job_id, request, prepared, settings, recorder, submitted_by_user_id
            )
        except WsimError as error:
            if recorder is not None:
                recorder.fail_open(error)
            outcome = self._failed(error, prepared)
        except Exception as error:  # a job must end in a recorded state, whatever happened
            _logger.exception("job %s raised an unexpected error", job_id)
            if recorder is not None:
                recorder.fail_open(error)
            outcome = self._failed(error, prepared)
        if self._finish(job_id, outcome) and outcome.status is JobStatus.SUCCEEDED:
            self._after_success(job_id, outcome, settings)

    def _run_job(
        self,
        job_id: str,
        request: JobSubmitRequest,
        prepared: _Prepared,
        options: JobRunOptions,
        recorder: JobStageRecorder | None,
        submitted_by_user_id: str | None,
    ) -> _Outcome:
        kind = request.job_kind
        backend = request.engine_backend
        if kind is JobKind.SINGLE_RUN:
            assert prepared.build_plan_digest is not None
            plan = self._store.get_build_plan(prepared.build_plan_digest)
            with self._gpu.job_pool(1) as pool:
                run = self._executor.execute_run(
                    plan,
                    self._store,
                    gpu_pool=pool,
                    engine_backend=backend,
                    job_id=job_id,
                    session_run=options.session_id is not None,
                    checkpoint=options.checkpoint,
                    checkpoints_every_s=options.checkpoints_every_s,
                    parent_run_id=options.parent_run_id,
                    extra_hook=options.extra_hook,
                    stages=recorder,
                    should_cancel=self._cancelled(job_id),
                    venue_ref=options.venue_ref,
                    window_ms=options.window_ms,
                    timeout_s=self._default_run_timeout_s,
                )
            manifest = run.manifest
            result = _run_result(manifest)
            if options.result_of is not None:
                result.update(options.result_of(run))
            return _Outcome(JobStatus.SUCCEEDED, result, manifest.run_id)
        if kind is JobKind.EXPERIMENT:
            assert request.experiment is not None
            spec = request.experiment
            try:
                if recorder is not None:
                    recorder.begin(
                        "engine_run", request_summary={"runs": prepared.result.get("run_count")}
                    )
                with self._gpu.job_pool(spec.gpu_worker_slots) as pool:
                    report = self._scheduler.run(
                        spec,
                        self._store,
                        no_cache=request.no_cache,
                        gpu_pool=pool,
                        engine_backend=backend,
                        should_cancel=self._cancelled(job_id),
                        max_host_cpu_workers=self._max_experiment_cpu_workers,
                        timeout_s=self._default_run_timeout_s,
                    )
            finally:
                # The scheduler has saved the experiment's row by now — whatever became of
                # its runs — so this job's user can be recorded as the experiment's owner.
                if submitted_by_user_id is not None:
                    self._store.set_experiment_owner(spec.experiment_id, submitted_by_user_id)
            if recorder is not None:
                # An experiment's runs are compiled, executed and analysed by its scheduler, one
                # campaign at a time; what is recorded here is that campaign, then the reading
                # back of every archived trace of every run against its recorded checksum.
                recorder.end("engine_run", response_summary={"runs": len(report.variants)})
                recorder.begin("analyze_verify", request_summary={"runs": len(report.variants)})
                _verify_archived(self._store, report.run_ids)
                recorder.end(
                    "analyze_verify", response_summary={"runs_verified": len(report.run_ids)}
                )
                recorder.begin("archive", request_summary={"experiment_id": spec.experiment_id})
                # An experiment has a run per variant; its records name the first, so that the
                # chain is found by a run as well as by the job.
                if report.run_ids:
                    recorder.attach_run(report.run_ids[0])
                recorder.end("archive", response_summary={"run_ids": list(report.run_ids)})
            summary = report.summary()
            if report.status == EXPERIMENT_SUCCEEDED:
                return _Outcome(JobStatus.SUCCEEDED, summary, spec.experiment_id)
            failure = report.failure()
            return _Outcome(
                JobStatus.FAILED,
                summary,
                spec.experiment_id,
                failure.error_code if failure is not None else WsimError.error_code,
            )
        assert kind is JobKind.REPRODUCE and request.parent_run_id is not None
        pool_scope = (
            self._gpu.job_pool(1)
            if request.replay_mode is ReplayMode.LIVE_REEXEC
            else nullcontext(None)  # a replay runs no plugin and touches no accelerator
        )
        with pool_scope as pool:
            manifest = self._executor.reproduce(
                request.parent_run_id,
                self._store,
                replay_mode=request.replay_mode,
                gpu_pool=pool,
            )
        return _Outcome(JobStatus.SUCCEEDED, _run_result(manifest), request.parent_run_id)

    def _failed(self, error: BaseException, prepared: _Prepared) -> _Outcome:
        """A job that stopped on ``error``: its envelope, and the failed run when there is one."""
        envelope = envelope_of(error)
        result: dict[str, Any] = {"error": envelope.model_dump(mode="json")}
        run_id = error.details.get("run_id") if isinstance(error, WsimError) else None
        if isinstance(run_id, str):  # the run's own record stays inspectable through the API
            result["run_id"] = run_id
        return _Outcome(
            JobStatus.FAILED,
            result,
            run_id if isinstance(run_id, str) else prepared.target_ref_id,
            envelope.error_code,
        )

    def _set_status(self, job_id: str, status: JobStatus) -> None:
        self._store.save_job(self._store.get_job(job_id).model_copy(update={"status": status}))

    def _cancelled(self, job_id: str) -> Callable[[], bool]:
        """Whether ``job_id`` was cancelled while it ran or waited, as its store record says."""

        def cancelled() -> bool:
            try:
                return self._store.get_job(job_id).status is JobStatus.CANCELLED
            except ResourceNotFoundError:  # a job is never deleted; if it were, it is not to run
                return True

        return cancelled

    def _finish(self, job_id: str, outcome: _Outcome) -> bool:
        """Record how ``job_id`` ended; return whether the job is the one that ended.

        Only a job that is running can end here, and whether it still is when the record is
        written is decided by the store in the same statement that writes it: a job cancelled
        while it ran — a later edit of its session superseded it, in the moment between the
        gateway reading the job and recording its end — keeps its cancellation. What its run
        managed to do before it stopped is not its result.
        """
        with self._jobs_lock:
            self._futures.pop(job_id, None)
        current = self._store.get_job(job_id)
        if current.status is not JobStatus.RUNNING:
            return False
        trace_id = current.result.get("trace_id")
        # What the run leaves replaces what admission wrote, except the trace the job's call
        # records are found by.
        result = {**({"trace_id": trace_id} if trace_id else {}), **outcome.result}
        return self._store.finish_running_job(
            job_id,
            status=outcome.status,
            error_code=outcome.error_code,
            result=result,
            target_ref_id=outcome.target_ref_id,
        )

    def _after_success(self, job_id: str, outcome: _Outcome, options: JobRunOptions) -> None:
        if options.after_success is None or not isinstance(outcome.target_ref_id, str):
            return
        try:
            self._store.get_run_manifest(outcome.target_ref_id)
            options.after_success(self._store.get_run_manifest(outcome.target_ref_id))
        except Exception:  # the job has ended in its recorded state; this is bookkeeping beside it
            _logger.exception("the bookkeeping after job %s succeeded failed", job_id)


# ---------------------------------------------------------------------------
# Job records and responses
# ---------------------------------------------------------------------------


def _job_id(idempotency_key: str, request: JobSubmitRequest) -> str:
    """A job's id: a digest of its idempotency key and its canonical payload.

    Because the payload is part of the id, two submissions under one key have the same id exactly
    when they are the same request — which is what makes a replay recognisable and a conflict
    detectable without storing the request itself.
    """
    return (
        "job-"
        + sha256_canonical(
            {"idempotency_key": idempotency_key, "payload": request.model_dump(mode="json")}
        )[:32]
    )


def _replay(existing: JobRecord, offered_job_id: str, idempotency_key: str) -> JobResponse:
    """Answer a submission whose key is already claimed: the same job, or a conflict."""
    if existing.job_id == offered_job_id:
        return _response(existing)
    raise IdempotencyConflictError(
        f"idempotency key {idempotency_key!r} is already claimed by job {existing.job_id!r} for a"
        " different payload; a key stands for exactly one request",
        details={
            "idempotency_key": idempotency_key,
            "claimed_by_job_id": existing.job_id,
            "reason": "payload_mismatch",
        },
    )


def job_response(job: JobRecord) -> JobResponse:
    """A job as the API answers it: the ``JobResponse`` of the frozen gateway contract."""
    return _response(job)


def _response(job: JobRecord) -> JobResponse:
    return JobResponse(
        job_id=job.job_id,
        idempotency_key=job.idempotency_key,
        job_kind=job.job_kind,
        status=job.status,
        target_ref_id=job.target_ref_id,
        submitted_host=job.submitted_host,
        error_code=job.error_code,
        result=dict(job.result),
        submitted_by_user_id=job.submitted_by_user_id,
    )


def _run_result(manifest: RunManifest) -> dict[str, Any]:
    """What a job says about the run it produced; the manifest itself is one request away."""
    return {
        "run_id": manifest.run_id,
        "scenario_id": manifest.scenario_id,
        "build_plan_digest": manifest.build_plan_digest,
        "replay_mode": manifest.replay_mode.value,
        "parent_run_id": manifest.parent_run_id,
        "runner_state": manifest.runner_state.value,
        "metrics": manifest.metrics_summary.model_dump(mode="json"),
        "artifact_checksums": dict(manifest.artifact_checksums),
    }


def _gpu_slots_in_use(slots: HostGpuSlots) -> int | None:
    """Exact count of host GPU inference slots holding a batch right now."""
    return slots.slots_in_use()


def asset_readable_by(actor: UserRecord, owner_user_id: str | None) -> bool:
    """Whether ``actor`` may read an asset that belongs to ``owner_user_id``.

    An administrator may read anything; a user only their own; an unowned asset — one the
    command line ingested — belongs to the administrators. This is the one rule of asset
    visibility, for every route that reads an asset, directly or through a benchmark.
    """
    return actor.is_admin or owner_user_id == actor.user_id


def _visible_asset(
    store: SqliteArtifactStore, actor: UserRecord, asset_id: str, version: str
) -> None:
    """Refuse with a 404 unless ``actor`` may read the asset version.

    An administrator may read anything; a user only their own; an unowned asset — one the
    command line ingested — belongs to the administrators. An unknown version is a 404 from
    the store itself, so the answer never reveals whose assets exist.
    """
    owner = store.get_asset_owner(asset_id, version)  # 404 when the version is unknown
    if asset_readable_by(actor, owner):
        return
    if owner != actor.user_id:
        raise ResourceNotFoundError(
            f"asset asset_id={asset_id!r}, version={version!r} is not registered",
            details={"asset_id": asset_id, "version": version},
        )


def _reject_unclaimable(owner: str | None, actor: UserRecord, asset_id: str, version: str) -> None:
    """Refuse with a 409 unless the registered version may stand as ``actor``'s asset.

    Ingestion of identical content is an idempotent no-op, so the version may already
    exist: the actor's own asset re-ingests silently, an administrator may re-ingest an
    unowned one, and anything else — another user's, or an unowned one an ordinary user
    would claim by re-ingesting it — is an integrity conflict, not a silent takeover.
    """
    if owner == actor.user_id or (owner is None and actor.is_admin):
        return
    # Which kind of user holds the name is not said: through the gateway another user's
    # records are indistinguishable from unknown ones, and so is who holds this one.
    raise ArtifactIntegrityError(
        f"asset (asset_id={asset_id!r}, version={version!r}) is already registered to"
        " somebody else; register your export under another asset id or version",
        details={
            "asset_id": asset_id,
            "version": version,
            "reason": "asset_owner_conflict",
        },
    )


def _check_request(request: JobSubmitRequest) -> None:
    """A job of each kind carries exactly the payload that kind is about."""
    kind = request.job_kind
    scenario, experiment, parent = request.scenario, request.experiment, request.parent_run_id

    def reject(message: str) -> None:
        raise SchemaValidationError(
            message,
            details={"reason": "payload_does_not_match_job_kind", "job_kind": kind.value},
        )

    if kind is JobKind.SINGLE_RUN:
        if scenario is None:
            reject("a single_run job needs a scenario")
        if experiment is not None or parent is not None:
            reject("a single_run job takes a scenario only: no experiment and no parent run")
    elif kind is JobKind.EXPERIMENT:
        if experiment is None:
            reject("an experiment job needs an experiment")
        if scenario is not None or parent is not None:
            reject("an experiment job takes an experiment only: no scenario and no parent run")
    elif kind is JobKind.REPRODUCE:
        if parent is None:
            reject("a reproduce job needs parent_run_id")
        if scenario is not None or experiment is not None:
            reject("a reproduce job takes a parent run only: no scenario and no experiment")


# ---------------------------------------------------------------------------
# The job scheduler, the pipeline and what a job's record says
# ---------------------------------------------------------------------------


def seed_builtin_catalog(twin_store: TwinStore) -> bool:
    """Put what the platform ships into ``twin_store``: its venues, scenes and vocabularies.

    Returns whether anything was offered. The built-in venues are an examples package, and a host
    may run the gateway without it installed; the gateway then starts with no built-in venue, and
    a user's own venues are stored as usual.

    A scene the store already holds under the name of a shipped scene, with other content, is
    kept as it is and the shipped one is not stored: a scene of the library is never replaced.
    The gateway writes which scene that was and whose stands under its name, and stores the rest,
    so that a store seeded by an earlier build — or one where a user has a scene under a name the
    platform now ships a scene under — does not stop the gateway from starting. A scene the
    platform changes is therefore shipped under a name of its own, as the park's and the
    laboratory's are, and is stored beside the one the store kept under the earlier name.
    """
    try:
        from presets_examples.venues import build_builtin_catalog, store_precomputed_fields
    except ImportError as error:
        _logger.warning(
            "the built-in venues are not installed, so none was put into the store: %s", error
        )
        return False
    catalog = build_builtin_catalog()
    for venue in catalog.venues:
        store_precomputed_fields(twin_store.store, venue)
        twin_store.save_venue(venue)
    for bundle in catalog.bundles:
        _seed_scene(twin_store, bundle)
    for profile in catalog.profiles:
        twin_store.save_terminology_profile(profile)
    return True


def _seed_scene(twin_store: TwinStore, bundle: TwinSceneBundle) -> None:
    """Store a scene the platform ships, unless the store already holds another under its name.

    The store keeps a scene under a name for the content it was first stored with, and refuses
    other content under the same name. What was refused is written here with whose scene stands
    under the name — the platform's own, as an earlier build shipped it, or a user's — and the
    seeding goes on. Any other refusal is a defect of what the platform ships, and is raised.
    """
    try:
        twin_store.save_scene_bundle(bundle)
    except ArtifactIntegrityError as error:
        if error.details.get("reason") != "immutable_scene_conflict":
            raise
        kept = twin_store.get_scene_bundle_record(bundle.bundle_id)
        whose = (
            f"the platform's own, as an earlier build shipped it (sha256 {kept.sha256})"
            if kept.owner_user_id is None
            else f"user {kept.owner_user_id}'s (sha256 {kept.sha256})"
        )
        _logger.warning(
            "the store already holds a scene under the name %r with other content, %s, and a"
            " scene of the library is never replaced: the scene this build ships under that name"
            " (sha256 %s) is not stored here, and the gateway starts without it",
            bundle.bundle_id,
            whose,
            sha256_canonical(bundle),
        )


def _stage(
    recorder: JobStageRecorder | None, stage: JobStageName, request_summary: Mapping[str, Any]
) -> AbstractContextManager[Any]:
    """The ``stage`` of a job's pipeline around a block, or nothing at all when no recorder is
    given."""
    if recorder is None:
        return nullcontext(None)
    return recorder.stage(stage, request_summary=request_summary)


def _scheduler_status(
    store: SqliteArtifactStore, dispatcher: JobDispatcher, slots: HostGpuSlots
) -> SchedulerAdminStatus:
    state = dispatcher.state()
    return SchedulerAdminStatus(
        max_job_workers=state.max_job_workers,
        paused=state.paused,
        jobs_pending=store.count_jobs(status=JobStatus.PENDING),
        jobs_running=store.count_jobs(status=JobStatus.RUNNING),
        gpu_worker_slots=slots.total_slots,
        gpu_slots_in_use=_gpu_slots_in_use(slots),
        active_workers=state.active_workers,
    )


def _submission_summary(request: JobSubmitRequest, options: JobRunOptions) -> dict[str, Any]:
    """What the ``gateway_ingest`` record says a job was given: names, counts and digests."""
    scenario = request.scenario
    if scenario is None and request.experiment is not None:
        scenario = request.experiment.scenario
    return {
        "job_kind": request.job_kind.value,
        "scenario_id": scenario.scenario_id if scenario is not None else None,
        "scenario_sha256": (
            sha256_canonical(scenario.model_dump(mode="json")) if scenario is not None else None
        ),
        "engine_backend": request.engine_backend.value,
        "parent_run_id": request.parent_run_id,
        "venue_ref": request.venue_ref,
        "window_ms": request.window_ms,
        "session_id": options.session_id,
        "edit_seq": options.edit_seq,
    }


def _verify_archived(store: SqliteArtifactStore, run_ids: tuple[str, ...]) -> None:
    """Open every archived trace of every run and check it against the checksum its manifest
    records: a damaged file is an integrity error, never a result."""
    for run_id in run_ids:
        manifest = store.get_run_manifest(run_id)
        if manifest.runner_state is not RunnerState.SUCCEEDED:
            continue
        for category, sha256 in manifest.artifact_checksums.items():
            store.verify_file_sha256(_trace_uri_of(category, sha256), sha256)


def _trace_uri_of(category: str, sha256: str) -> str:
    from wsim.runtime.trace import trace_uri

    return trace_uri(category, sha256)


def _diagnostic_scenario() -> ScenarioSpec:
    """The smallest scenario that makes a run: two nodes, one link, a few packets."""
    from wsim.contracts import (
        EnvironmentSpec,
        HeterogeneousNodeSpec,
        LogicalLinkSpec,
        ModelSpecRef,
        NodeProfile,
        NodeRole,
        RadioInterfaceSpec,
        TrafficFlowSpec,
    )

    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "tx_slots": [0]}
    interface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
        protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0", params=slot),
    )
    node = NodeProfile(
        profile_id="node",
        role=NodeRole.TERMINAL,
        mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0"),
        interfaces=(interface,),
    )
    return ScenarioSpec(
        scenario_id="pipeline-diagnostic",
        duration_s=0.05,
        environment=EnvironmentSpec(
            propagation=ModelSpecRef(type="prop.free_space.v1", version="1.0.0")
        ),
        node_profiles={"node": node},
        nodes={
            "a": HeterogeneousNodeSpec(node_id="a", profile_id="node", position_m=(0.0, 0.0, 1.5)),
            "b": HeterogeneousNodeSpec(node_id="b", profile_id="node", position_m=(40.0, 0.0, 1.5)),
        },
        logical_links={
            "a>b": LogicalLinkSpec(
                link_id="a>b",
                src_node_id="a",
                src_interface_id="rf0",
                dst_node_id="b",
                dst_interface_id="rf0",
            )
        },
        traffic_flows={
            "f": TrafficFlowSpec(
                flow_id="f",
                src_node_id="a",
                dst_node_id="b",
                model=ModelSpecRef(
                    type="traffic.cbr.v1", version="1.0.0", params={"rate_pps": 200.0}
                ),
                start_s=0.0,
                stop_s=0.05,
                packet_size_bytes=64,
                mcs=0,
            )
        },
        base_seed=7,
    )


#: Action of an audit record that says who changed the job scheduler's limits, or tried to.
ACTION_SCHEDULER_CONTROL = "scheduler_control"
#: Action of an audit record that says who submitted a diagnostic job, or tried to.
ACTION_DIAGNOSTIC_STEP = "diagnostic_step"

_ADMIN_ONLY = "this route is an administrator's alone"
