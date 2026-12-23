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
Jobs execute on a bounded pool of workers. A job's runs share the host's GPU inference slots
through :mod:`wsim.gateway.compute`; an experiment additionally keeps the slot bound its own
``gpu_worker_slots`` names.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any

from wsim.compiler.presets import check_preset_keying
from wsim.contracts import (
    EngineCapabilityManifest,
    HealthResponse,
    IdempotencyConflictError,
    JobKind,
    JobRecord,
    JobResponse,
    JobStatus,
    JobSubmitRequest,
    PresetSummary,
    ReplayMode,
    ReproduceRequest,
    RunManifest,
    RunMetricsResponse,
    RunnerState,
    RunResponse,
    ScenarioPreset,
    SchemaValidationError,
    SemanticValidationError,
    ValidateRequest,
    ValidateResponse,
    WsimError,
    sha256_canonical,
)
from wsim.contracts.enums import CpuArch
from wsim.engine_ref.capability import detect_cpu_arch
from wsim.gateway import identity
from wsim.gateway.compute import HostGpuSlots
from wsim.gateway.identity import SignedInSession
from wsim.gpu_pool import detect_compute_device
from wsim.scheduler import (
    EXPERIMENT_SUCCEEDED,
    ExperimentScheduler,
    RunExecutor,
    analyzers_of,
    envelope_of,
)
from wsim.store import SqliteArtifactStore
from wsim.store.identity import AccessTokenRecord, AuditRecord, UserRecord

__all__ = ["GatewayService"]

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Prepared:
    """What validating a submission established, before the job is recorded."""

    target_ref_id: str = ""
    result: dict[str, Any] = field(default_factory=dict)
    build_plan_digest: str | None = None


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
    ) -> None:
        """
        ``executor`` is how the host runs a scenario and ``scheduler`` how it runs an experiment;
        both default to this host's reference engine and official plugins. ``host_arch``,
        ``gpu_model`` and ``gpu_worker_slots`` describe the accelerator host to remote clients
        (detected when omitted) and bound its inference slots. ``max_job_workers`` is how many jobs
        execute at once.
        """
        if scheduler is not None and executor is not None and scheduler.executor is not executor:
            raise ValueError("the scheduler must be the one that runs on the gateway's executor")
        if scheduler is not None and scheduler.worker_model != "thread":
            raise ValueError(
                "the gateway runs experiments on thread workers: they share the host's GPU slots"
            )
        if gpu_worker_slots < 1 or max_job_workers < 1:
            raise ValueError("gpu_worker_slots and max_job_workers must be positive integers")
        self._executor = (
            executor
            if executor is not None
            else (scheduler.executor if scheduler is not None else RunExecutor())
        )
        self._scheduler = (
            scheduler if scheduler is not None else ExperimentScheduler(executor=self._executor)
        )
        self._store = store
        self._host_arch = host_arch if host_arch is not None else detect_cpu_arch()
        device = detect_compute_device()
        self._gpu_model = gpu_model if gpu_model is not None else device.gpu_model
        self._gpu_worker_slots = gpu_worker_slots
        self._gpu = HostGpuSlots(
            gpu_worker_slots, policies=self._executor.plugins.pool_policies, device=device
        )
        self._max_job_workers = max_job_workers
        self._claim_lock = threading.Lock()
        self._jobs_lock = threading.Lock()
        self._jobs: ThreadPoolExecutor | None = None
        self._futures: dict[str, Future[None]] = {}
        self._closed = False

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}({self._store!r}, host_arch={self._host_arch.value!r},"
            f" gpu_worker_slots={self._gpu_worker_slots})"
        )

    # -- what the host is and holds -----------------------------------------------

    @property
    def store(self) -> SqliteArtifactStore:
        """The single authoritative store of this compute host."""
        return self._store

    def health(self) -> HealthResponse:
        return HealthResponse(
            host_arch=self._host_arch,
            gpu_model=self._gpu_model,
            gpu_worker_slots=self._gpu_worker_slots,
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

    def validate(self, request: ValidateRequest) -> ValidateResponse:
        """Dry-run compilation: the preview ``BuildPlan``, or the typed error that stopped it."""
        try:
            plan = self._executor.compile(request.scenario, self._store, no_cache=request.no_cache)
        except WsimError as error:
            return ValidateResponse(valid=False, error=envelope_of(error))
        return ValidateResponse(valid=True, build_plan=plan)

    # -- jobs ---------------------------------------------------------------------

    def submit_job(
        self,
        request: JobSubmitRequest,
        idempotency_key: str | None = None,
        *,
        submitted_by_user_id: str | None = None,
    ) -> JobResponse:
        """Validate ``request``, admit it as a job, and start executing it in the background.

        With an ``idempotency_key``, a job already claimed under it is returned instead — the same
        one for the same payload, an :class:`~wsim.contracts.IdempotencyConflictError` for a
        different one. Without one, every call is a new job. ``submitted_by_user_id`` records the
        user the job belongs to; ``None`` is a job of the pre-console era.
        """
        if idempotency_key is not None and not idempotency_key.strip():
            raise SchemaValidationError(
                "the Idempotency-Key header must name a key; it cannot be blank",
                details={"reason": "blank_idempotency_key"},
            )
        _check_request(request)
        key = idempotency_key if idempotency_key is not None else f"auto:{uuid.uuid4().hex}"
        job_id = _job_id(key, request)
        with self._claim_lock:  # claiming a key and admitting its job is one step
            existing = self._store.get_job_by_idempotency_key(key)
            if existing is not None:
                return _replay(existing, job_id, key)
            prepared = self._prepare(request)
            job = JobRecord(
                job_id=job_id,
                idempotency_key=key,
                job_kind=request.job_kind,
                target_ref_id=prepared.target_ref_id,
                submitted_host=request.submitted_host,
                status=JobStatus.PENDING,
                result=prepared.result,
                submitted_by_user_id=submitted_by_user_id,
            )
            self._store.save_job(job)
            identity.record_audit(
                self._store,
                submitted_by_user_id,
                "submit_job",
                identity.OUTCOME_SUCCESS,
                {
                    "job_id": job_id,
                    "job_kind": request.job_kind.value,
                    "parent_run_id": request.parent_run_id,
                },
            )
            try:
                self._admit(job_id, self._execute, job_id, request, prepared)
            except WsimError as error:
                self._store.save_job(
                    job.model_copy(
                        update={
                            "status": JobStatus.CANCELLED,
                            "error_code": error.error_code,
                            "result": {"error": envelope_of(error).model_dump(mode="json")},
                        }
                    )
                )
                raise
        return _response(job)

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

    def close(self) -> None:
        """Stop admitting jobs. Queued jobs are cancelled; running ones finish first."""
        with self._jobs_lock:
            self._closed = True
            jobs = self._jobs
            futures = dict(self._futures)
        if jobs is None:
            return
        for job_id, future in futures.items():
            if future.cancel():  # only a job that never started can still be cancelled
                self._set_status(job_id, JobStatus.CANCELLED)
        jobs.shutdown(wait=True)

    # -- internals: admission ------------------------------------------------------

    def _prepare(self, request: JobSubmitRequest) -> _Prepared:
        """Check that the host can run ``request``; raises the typed error when it cannot."""
        kind = request.job_kind
        if kind is JobKind.SINGLE_RUN:
            assert request.scenario is not None
            plan = self._executor.compile(request.scenario, self._store, no_cache=request.no_cache)
            return _Prepared(
                result={"build_plan_digest": plan.build_plan_digest},
                build_plan_digest=plan.build_plan_digest,
            )
        if kind is JobKind.EXPERIMENT:
            assert request.experiment is not None
            spec = request.experiment
            variants = self._scheduler.expand(spec)
            self._executor.compile(spec.scenario, self._store, no_cache=request.no_cache)
            if spec.baseline_run_id is not None:
                self._store.get_run_manifest(spec.baseline_run_id)
            return _Prepared(target_ref_id=spec.experiment_id, result={"run_count": len(variants)})
        assert kind is JobKind.REPRODUCE and request.parent_run_id is not None
        parent = self._store.get_run_manifest(request.parent_run_id)
        if parent.runner_state is not RunnerState.SUCCEEDED:
            raise SemanticValidationError(
                f"run '{request.parent_run_id}' ended in {parent.runner_state.value} and has no"
                " complete results to reproduce; only a succeeded run can be reproduced",
                details={"reason": "parent_not_succeeded", "run_id": request.parent_run_id},
            )
        return _Prepared(
            target_ref_id=request.parent_run_id,
            result={"replay_mode": request.replay_mode.value},
        )

    def _admit(self, job_id: str, task: Callable[..., None], *args: Any) -> None:
        """Hand a recorded job to the background workers."""
        with self._jobs_lock:
            if self._closed:
                raise WsimError(
                    "the gateway is shutting down and admits no new job",
                    details={"reason": "gateway_closed", "job_id": job_id},
                )
            if self._jobs is None:
                self._jobs = ThreadPoolExecutor(
                    max_workers=self._max_job_workers, thread_name_prefix="wsim-job"
                )
            self._futures[job_id] = self._jobs.submit(task, *args)

    # -- internals: execution ------------------------------------------------------

    def _execute(self, job_id: str, request: JobSubmitRequest, prepared: _Prepared) -> None:
        """Run one admitted job to its end and record how it ended; never raises."""
        try:
            self._set_status(job_id, JobStatus.RUNNING)
            outcome = self._run_job(request, prepared)
        except WsimError as error:
            outcome = self._failed(error, prepared)
        except Exception as error:  # a job must end in a recorded state, whatever happened
            _logger.exception("job %s raised an unexpected error", job_id)
            outcome = self._failed(error, prepared)
        self._finish(job_id, outcome)

    def _run_job(self, request: JobSubmitRequest, prepared: _Prepared) -> _Outcome:
        kind = request.job_kind
        if kind is JobKind.SINGLE_RUN:
            assert prepared.build_plan_digest is not None
            plan = self._store.get_build_plan(prepared.build_plan_digest)
            with self._gpu.job_pool(1) as pool:
                manifest = self._executor.execute(plan, self._store, gpu_pool=pool)
            return _Outcome(JobStatus.SUCCEEDED, _run_result(manifest), manifest.run_id)
        if kind is JobKind.EXPERIMENT:
            assert request.experiment is not None
            spec = request.experiment
            with self._gpu.job_pool(spec.gpu_worker_slots) as pool:
                report = self._scheduler.run(
                    spec, self._store, no_cache=request.no_cache, gpu_pool=pool
                )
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

    def _finish(self, job_id: str, outcome: _Outcome) -> None:
        with self._jobs_lock:
            self._futures.pop(job_id, None)
        self._store.save_job(
            self._store.get_job(job_id).model_copy(
                update={
                    "status": outcome.status,
                    "error_code": outcome.error_code,
                    "result": outcome.result,
                    "target_ref_id": outcome.target_ref_id,
                }
            )
        )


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
