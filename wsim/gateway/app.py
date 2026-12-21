"""``create_gateway_app`` — the Remote Job Gateway as a FastAPI application over ``/api/v1/*``.

One application exposes every use case of :class:`~wsim.gateway.GatewayService` under the frozen
gateway contract::

    GET  /api/v1/health                      what this host is
    GET  /api/v1/capabilities                the Engine Capability Manifest it executes with
    GET  /api/v1/presets                     registered Scenario Preset versions
    POST /api/v1/presets                     register one (201)
    POST /api/v1/validate                    dry-run compilation
    POST /api/v1/jobs                        submit a job (201; optional ``Idempotency-Key``)
    GET  /api/v1/jobs/{job_id}               its state
    GET  /api/v1/runs/{run_id}               its RunManifest
    GET  /api/v1/runs/{run_id}/metrics       metrics and analyzer reports
    POST /api/v1/runs/{run_id}/reproduce     reproduce it (201; optional ``Idempotency-Key``)

Errors
------
Every failure is an :class:`~wsim.contracts.ErrorEnvelope` with the exact HTTP status of its domain
error, whatever raised it:

* a body that is not the request model the endpoint expects — unparsable JSON, a field of the
  wrong type, an unknown field — is a ``SCHEMA_VALIDATION_ERROR`` (400);
* every :class:`~wsim.contracts.WsimError` uses its class's ``http_status``: 404 for something the
  store does not hold, 409 for an idempotency or integrity conflict, 422 for a semantic violation
  of the scenario compiler, 500 for an engine failure, 504 for a control timeout;
* an exception from outside the domain hierarchy is a 500 under the base code, and is logged;
* an unknown route is a 404 ``RESOURCE_NOT_FOUND``, so a client always reads the same shape.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Body, FastAPI, Header, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

import wsim
from wsim.contracts import (
    EngineCapabilityManifest,
    ErrorEnvelope,
    HealthResponse,
    JobResponse,
    JobSubmitRequest,
    PresetCreateRequest,
    PresetSummary,
    ReproduceRequest,
    ResourceNotFoundError,
    RunMetricsResponse,
    RunResponse,
    SchemaValidationError,
    ValidateRequest,
    ValidateResponse,
    WsimError,
)
from wsim.contracts.enums import CpuArch
from wsim.gateway.service import GatewayService
from wsim.scheduler import RunExecutor, envelope_of
from wsim.scheduler.store_root import default_store_root
from wsim.store import SqliteArtifactStore

__all__ = ["API_PREFIX", "create_gateway_app"]

_logger = logging.getLogger(__name__)

#: Where every gateway route lives.
API_PREFIX = "/api/v1"

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="Claims this submission under a key: resending the same payload returns the"
        " same job instead of running it again, and a different payload under the same key is a"
        " 409.",
    ),
]


def create_gateway_app(
    store: SqliteArtifactStore | Path | str | None = None,
    *,
    service: GatewayService | None = None,
    executor: RunExecutor | None = None,
    host_arch: CpuArch | None = None,
    gpu_worker_slots: int = 1,
    gpu_model: str | None = None,
    max_job_workers: int = 2,
) -> FastAPI:
    """Build the Remote Job Gateway application.

    ``store`` is the authoritative store of this host — an opened store, its root directory, or
    ``None`` for the host's default (``$WSIM_STORE_ROOT``, else ``./wsim-store``). A complete
    ``service`` may be supplied instead; the application then serves it but does not close it.
    The remaining arguments describe the compute host to remote clients (see
    :class:`~wsim.gateway.GatewayService`). The service the application builds itself is closed
    when the application shuts down: jobs still queued are cancelled and running ones finish.
    """
    owned = service is None
    if service is None:
        service = GatewayService(
            _open_store(store),
            executor=executor,
            host_arch=host_arch,
            gpu_worker_slots=gpu_worker_slots,
            gpu_model=gpu_model,
            max_job_workers=max_job_workers,
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if owned:
            service.close()

    app = FastAPI(
        title="wsim Remote Job Gateway",
        version=wsim.__version__,
        description=(
            "The compute host's single authority over an authoritative store: validate, submit,"
            " inspect and reproduce simulation runs and experiments from a remote authoring host."
        ),
        lifespan=lifespan,
    )
    app.state.gateway = service
    app.include_router(_router(service))
    app.add_exception_handler(WsimError, wsim_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
    return app


def _open_store(store: SqliteArtifactStore | Path | str | None) -> SqliteArtifactStore:
    if isinstance(store, SqliteArtifactStore):
        return store
    return SqliteArtifactStore(default_store_root() if store is None else store)


def _router(service: GatewayService) -> APIRouter:
    router = APIRouter(prefix=API_PREFIX)

    @router.get("/health", response_model=HealthResponse, summary="What this compute host is")
    def health() -> HealthResponse:
        return service.health()

    @router.get(
        "/capabilities",
        response_model=EngineCapabilityManifest,
        summary="The Engine Capability Manifest this host executes with",
    )
    def capabilities() -> EngineCapabilityManifest:
        return service.capabilities()

    @router.get("/presets", response_model=list[PresetSummary], summary="Registered presets")
    def list_presets() -> list[PresetSummary]:
        return service.list_presets()

    @router.post(
        "/presets",
        response_model=PresetSummary,
        status_code=201,
        summary="Register a Scenario Preset version",
    )
    def create_preset(request: PresetCreateRequest) -> PresetSummary:
        return service.create_preset(request.preset)

    @router.post("/validate", response_model=ValidateResponse, summary="Dry-run compilation")
    def validate(request: ValidateRequest) -> ValidateResponse:
        return service.validate(request)

    @router.post(
        "/jobs",
        response_model=JobResponse,
        status_code=201,
        summary="Submit a job: validated now, executed in the background",
    )
    def submit_job(
        request: JobSubmitRequest, idempotency_key: IdempotencyKey = None
    ) -> JobResponse:
        return service.submit_job(request, idempotency_key)

    @router.get("/jobs/{job_id}", response_model=JobResponse, summary="The state of a job")
    def get_job(job_id: str) -> JobResponse:
        return service.get_job(job_id)

    @router.get("/runs/{run_id}", response_model=RunResponse, summary="The RunManifest of a run")
    def get_run(run_id: str) -> RunResponse:
        return service.get_run(run_id)

    @router.get(
        "/runs/{run_id}/metrics",
        response_model=RunMetricsResponse,
        summary="The metrics of a run and its analyzer reports",
    )
    def get_run_metrics(run_id: str) -> RunMetricsResponse:
        return service.get_run_metrics(run_id)

    @router.post(
        "/runs/{run_id}/reproduce",
        response_model=JobResponse,
        status_code=201,
        summary="Reproduce a run by its recorded decisions, or by running it again",
    )
    def reproduce(
        run_id: str,
        request: Annotated[ReproduceRequest | None, Body()] = None,
        idempotency_key: IdempotencyKey = None,
    ) -> JobResponse:
        return service.reproduce(run_id, request, idempotency_key)

    return router


# ---------------------------------------------------------------------------
# Errors: every failure is an ErrorEnvelope at its domain status
# ---------------------------------------------------------------------------


def wsim_error_handler(_: Request, error: Exception) -> JSONResponse:
    """A domain error: its own code, message and details, at the status its class declares."""
    assert isinstance(error, WsimError)  # registered for WsimError only
    return _envelope(error.http_status, envelope_of(error))


def validation_error_handler(request: Request, error: Exception) -> JSONResponse:
    """A request that is not the model its endpoint expects (400)."""
    assert isinstance(error, RequestValidationError)  # registered for that type only
    errors = [
        {
            "loc": [str(part) for part in item["loc"]],
            "msg": str(item["msg"]),
            "type": str(item["type"]),
        }
        for item in error.errors()
    ]
    described = "; ".join(f"{_where(item['loc'])}: {item['msg']}" for item in errors)
    return _envelope(
        SchemaValidationError.http_status,
        ErrorEnvelope(
            error_code=SchemaValidationError.error_code,
            message=f"the {request.method} {request.url.path} request is not valid: {described}",
            details={"errors": errors},
        ),
    )


def http_error_handler(_: Request, error: Exception) -> JSONResponse:
    """A route that does not exist, or a method it does not serve."""
    assert isinstance(error, StarletteHTTPException)  # registered for that type only
    if error.status_code == 404:
        envelope = ErrorEnvelope(
            error_code=ResourceNotFoundError.error_code, message=str(error.detail)
        )
    else:
        envelope = ErrorEnvelope(
            error_code=f"HTTP_{error.status_code}",
            message=str(error.detail),
            details={"status_code": error.status_code},
        )
    return _envelope(error.status_code, envelope)


def unhandled_error_handler(request: Request, error: Exception) -> JSONResponse:
    """An exception from outside the domain hierarchy: a 500 that says what raised it."""
    _logger.exception("unhandled error in %s %s", request.method, request.url.path)
    envelope = envelope_of(error)
    return _envelope(WsimError.http_status, envelope)


def _where(loc: Sequence[str]) -> str:
    """``"scenario.duration_s"`` for a field of the body; ``"body"`` for the body itself."""
    parts = loc[1:] if loc[:1] == ["body"] else loc
    if parts and parts[0].isdigit():  # a position in the text, not a field: the body as a whole
        return "body"
    return ".".join(parts) or "body"


def _envelope(status_code: int, envelope: ErrorEnvelope) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=jsonable_encoder(envelope.model_dump()))
