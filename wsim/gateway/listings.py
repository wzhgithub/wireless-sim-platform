"""The console's listings: the jobs, experiments and runs the signed-in user may see.

The visibility rule of the authenticated console (ADR-0010) decides every listing: an ordinary
user sees only what their own jobs produced, an administrator sees the whole host, and records
that predate any user belong to the administrators alone. What the asking user may not see is
*absent* — filtered out of a listing, or answered with the same 404 an unknown id gets — so the
gateway never reveals whose records exist.

Attribution works without a second copy of the truth:

* a job carries its submitting user (:attr:`JobRecord.submitted_by_user_id`), so the jobs
  listing is one query — the store's, filtered by the user — plus the host-wide one an
  administrator gets;
* an experiment is attributed to the user whose job produced it, recorded on the experiment
  row by the gateway once the job's scheduler has saved it;
* a run is attributed through the job that produced it: the run ids the user's jobs name (as a
  target, in a result, or as an experiment variant's run) are exactly what
  :func:`wsim.gateway.identity.run_visible_to` accepts, so the runs listing collects them by
  paging the user's jobs and hands them to the store as one query.

One experiment's variants are read from the newest experiment job's result — the only place
that records which run each sweep point produced — so a locally archived experiment without a
job answers an empty variant list.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from wsim.contracts import (
    ErrorEnvelope,
    JobRecord,
    JobResponse,
    JobStatus,
    ResourceNotFoundError,
    RunManifest,
    SimulationMetricsSummary,
)
from wsim.contracts.gateway_api import (
    ExperimentDetail,
    ExperimentSummary,
    ExperimentVariant,
    RunSummary,
)
from wsim.scheduler import EXPERIMENT_RUNNING
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord
from wsim.store.sqlite_store import ExperimentRow

__all__ = [
    "experiment_detail",
    "list_experiments",
    "list_jobs",
    "list_runs",
    "visible_run_ids",
]

#: How many of a user's jobs one visibility scan reads at a time — the page
#: :func:`wsim.gateway.identity.run_visible_to` scans with, for the same reason.
_SCAN_PAGE = 200


def list_jobs(
    store: SqliteArtifactStore,
    actor: UserRecord,
    *,
    status: JobStatus | None = None,
    limit: int,
    before: str | None = None,
) -> list[JobResponse]:
    """The jobs the asking user may list: their own, newest first; an administrator, everyone's.

    ``before`` is the previous page's last ``job_id`` (404 when it names no job) and ``status``
    an optional filter. Jobs that predate any user are in the administrator's listing only.
    """
    if actor.is_admin:
        records = store.list_all_jobs(status=status, limit=limit, before=before)
    else:
        records = store.list_jobs(actor.user_id, status=status, limit=limit, before=before)
    return [_job_response(record) for record in records]


def _job_response(job: JobRecord) -> JobResponse:
    """A job record as the API answers it — the same shape the submission route answers."""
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


def list_experiments(
    store: SqliteArtifactStore, actor: UserRecord, *, limit: int, before: str | None = None
) -> list[ExperimentSummary]:
    """The experiments the asking user may list, newest first, with their run counts.

    An experiment belongs to the user whose job produced it; one that predates any user has
    no owner and is in the administrator's listing alone. ``before`` is the previous page's
    last ``experiment_id`` (404 when it names no experiment).
    """
    rows = store.list_experiment_rows(
        user_id=None if actor.is_admin else actor.user_id, limit=limit, before=before
    )
    return [_experiment_summary(row) for row in rows]


def _experiment_summary(row: ExperimentRow) -> ExperimentSummary:
    """One experiment row as the listing answers it: its last change is its finish."""
    return ExperimentSummary(
        experiment_id=row.experiment_id,
        status=row.status,
        run_count=row.run_count,
        succeeded_run_count=row.succeeded_run_count,
        submitted_by_user_id=row.submitted_by_user_id,
        created_at=row.created_at,
        finished_at=None if row.status == EXPERIMENT_RUNNING else row.updated_at,
    )


def experiment_detail(
    store: SqliteArtifactStore, actor: UserRecord, experiment_id: str
) -> ExperimentDetail:
    """One experiment with its variants (404 when unknown, or not the asking user's own).

    The variants come from the experiment's newest job: its result records, per sweep point,
    the run it produced, the metrics it measured and the error that stopped it. An experiment
    archived locally — without a gateway job — answers without variants.
    """
    row = store.get_experiment_row(experiment_id)  # 404 when unknown
    if not actor.is_admin and row.submitted_by_user_id != actor.user_id:
        raise ResourceNotFoundError(
            f"experiment experiment_id={experiment_id!r} is not registered",
            details={"experiment_id": experiment_id},
        )
    spec, _status = store.get_experiment(experiment_id)
    return ExperimentDetail(
        experiment_id=row.experiment_id,
        status=row.status,
        scenario_id=spec.scenario.scenario_id,
        submitted_by_user_id=row.submitted_by_user_id,
        created_at=row.created_at,
        finished_at=None if row.status == EXPERIMENT_RUNNING else row.updated_at,
        run_count=row.run_count,
        succeeded_run_count=row.succeeded_run_count,
        variants=_variants_of(store, experiment_id),
    )


def _variants_of(store: SqliteArtifactStore, experiment_id: str) -> list[ExperimentVariant]:
    """The variants the experiment's newest job recorded, in the sweep's expansion order."""
    job = store.newest_experiment_job(experiment_id)
    if job is None:
        return []
    variants: list[ExperimentVariant] = []
    for item in job.result.get("variants", []):
        metrics = item.get("metrics")
        error = item.get("error")
        variants.append(
            ExperimentVariant(
                variant_id=str(item.get("variant_id", "")),
                index=int(item.get("index", 0)),
                sweep_values=dict(item.get("sweep_values", {})),
                seed=int(item.get("seed", 0)),
                status=str(item.get("status", "")),
                run_id=item.get("run_id"),
                metrics=(
                    SimulationMetricsSummary.model_validate(metrics)
                    if metrics is not None
                    else None
                ),
                error=ErrorEnvelope.model_validate(error) if error is not None else None,
            )
        )
    return variants


def list_runs(
    store: SqliteArtifactStore, actor: UserRecord, *, limit: int, before: str | None = None
) -> list[RunSummary]:
    """The runs the asking user may list: newest first, the run their jobs produced.

    An administrator lists every run of the host. A user's runs are collected from their own
    jobs — the same rule :func:`wsim.gateway.identity.run_visible_to` holds for a single run —
    so what the listing shows, the run routes answer for. ``before`` is the previous page's
    last ``run_id`` (404 when it names no run).
    """
    run_ids: list[str] | None = None
    if not actor.is_admin:
        run_ids = sorted(visible_run_ids(store, actor.user_id))
    manifests = store.list_run_manifests_page(run_ids=run_ids, limit=limit, before=before)
    return [_run_summary(manifest) for manifest in manifests]


def _run_summary(manifest: RunManifest) -> RunSummary:
    """One run manifest as the console's listing reads it: no digests, just what it was."""
    return RunSummary(
        run_id=manifest.run_id,
        scenario_id=manifest.scenario_id,
        experiment_id=manifest.experiment_id,
        runner_state=manifest.runner_state.value,
        termination_reason=manifest.termination_reason,
        confidence_level=manifest.confidence_level.value,
        metrics=manifest.metrics_summary,
    )


def visible_run_ids(store: SqliteArtifactStore, user_id: str) -> set[str]:
    """Every run id the user's own jobs name: as a target, in a result, or as a variant's run.

    This is the set :func:`wsim.gateway.identity.run_visible_to` would accept for a single
    run, collected once so the listing can ask the store for exactly these runs.
    """
    run_ids: set[str] = set()
    before: str | None = None
    while True:
        page = store.list_jobs(user_id, limit=_SCAN_PAGE, before=before)
        for job in page:
            if job.target_ref_id:
                run_ids.add(job.target_ref_id)
            run_ids.update(_string_leaves(job.result))
        if len(page) < _SCAN_PAGE:
            return run_ids
        before = page[-1].job_id


def _string_leaves(value: Any) -> Iterator[str]:
    """Every string leaf of a JSON-like structure — the ids a job's result may name."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _string_leaves(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _string_leaves(item)
