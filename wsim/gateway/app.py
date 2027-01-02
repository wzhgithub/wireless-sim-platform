"""``create_gateway_app`` — the Remote Job Gateway as a FastAPI application over ``/api/v1/*``.

One application exposes every use case of :class:`~wsim.gateway.GatewayService` under the frozen
gateway contract::

    POST /api/v1/auth/sign-in               sign in; answers the user and sets the session cookie
    POST /api/v1/auth/sign-out              end the presented console session
    GET  /api/v1/auth/me                    the signed-in user
    GET  /api/v1/health                     what this host is
    GET  /api/v1/capabilities                the Engine Capability Manifest it executes with
    GET  /api/v1/presets                     registered Scenario Preset versions
    POST /api/v1/presets                    register one (201)
    POST /api/v1/validate                   dry-run compilation
    POST /api/v1/jobs                       submit a job (201; optional ``Idempotency-Key``)
    GET  /api/v1/jobs/{job_id}              its state
    GET  /api/v1/runs/{run_id}              its RunManifest
    GET  /api/v1/runs/{run_id}/metrics      metrics and analyzer reports
    POST /api/v1/runs/{run_id}/reproduce    reproduce it (201; optional ``Idempotency-Key``)
    GET  /api/v1/users                      every account (administrator)
    POST /api/v1/users                      create an account (201; administrator)
    PATCH /api/v1/users/{user_id}           password, active, admin (administrator)
    POST /api/v1/users/{user_id}/access-tokens      one token (a user: their own; admin: anyone's)
    GET  /api/v1/users/{user_id}/access-tokens      a user's tokens (a user: their own)
    DELETE /api/v1/access-tokens/{token_id}         revoke one token (a user: their own)
    GET  /api/v1/audit                      the audit records (administrator)
    GET  /api/v1/jobs                       the signed-in user's jobs, newest first (paged)
    GET  /api/v1/experiments                their experiments, with their run counts (paged)
    GET  /api/v1/experiments/{id}           one experiment with its variants
    GET  /api/v1/runs                       their runs, newest first (paged)
    GET  /api/v1/runs/{run_id}/packet-trace         one page of the run's packet records
    GET  /api/v1/runs/{run_id}/charts               the two charts' data, computed on the host
    GET  /api/v1/runs/{run_id}/control-decisions    the control policies' decisions, paged
    GET  /api/v1/runs/{run_id}/satellite-curves     the curves of its satellite passes (ADR-0015)
    GET  /api/v1/runs/{run_id}/files/{artifact}     a raw file of the run (ETag = its checksum)
    GET  /api/v1/host/status                how busy the host is, for any signed-in user
    POST /api/v1/assets                     upload and ingest a raw export (201; multipart)
    GET  /api/v1/assets                     the user's assets (an administrator's: every asset)
    GET  /api/v1/assets/{id}/versions/{version}/file    the asset's Parquet file

At the root the application serves the Web Console's built front end when its directory
exists (see :mod:`wsim.gateway.console`), and every response carries that module's security
headers.

The Digital Twin
----------------
The routes of the Digital Twin (ADR-0013) are in three modules of their own, each of which lists
its routes: the twin's venues, scenes, sessions, live edits, playback and analyses
(``wsim.gateway.twin_routes``, under ``/api/v1/twin``); the Realtime Ingest over HTTP and
WebSocket (``wsim.gateway.realtime_routes``, under ``/api/v1/realtime``); and the administrator's
control of the job scheduler (``wsim.gateway.scheduler_routes``, under ``/api/v1/admin``). The
Constellation View's data (ADR-0015) is in a module of its own too
(``wsim.gateway.constellation_routes``, under ``/api/v1/constellations``).

Credentials
-----------
Every route — health and capabilities included — requires an identified user. A request presents
either the console's session cookie (:data:`SESSION_COOKIE`, ``HttpOnly``, ``Secure``,
``SameSite=strict``, seven days) or an access token as ``Authorization: Bearer <token>``; the
token answers first when both are carried. A state-changing request that relies on the cookie must
also carry :data:`CSRF_HEADER`, which only the console's own pages send — a cross-site form cannot
set a custom header. A request that identifies itself by the bearer token needs no such header.
The interactive documentation pages (``/docs``, ``/redoc``, ``/openapi.json``) are reachable by a
signed-in administrator only.

Errors
------
Every failure is an :class:`~wsim.contracts.ErrorEnvelope` with the exact HTTP status of its domain
error, whatever raised it:

* a request that names no credentials, or credentials that identify nobody, is a 401
  ``UNAUTHENTICATED``; an identified user who asks for something only an administrator may do is a
  403 ``FORBIDDEN``; a record that does not exist — or that exists but is not the asking user's —
  is a 404, so the gateway never reveals whose records exist;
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
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Depends, FastAPI, Header, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware
from starlette.responses import FileResponse

import wsim
from wsim.contracts import (
    AccessTokenCreatedResponse,
    AccessTokenCreateRequest,
    AccessTokenSummary,
    AuditResponse,
    EngineCapabilityManifest,
    ErrorEnvelope,
    ForbiddenError,
    HealthResponse,
    JobResponse,
    JobSubmitRequest,
    PresetCreateRequest,
    PresetSummary,
    ReproduceRequest,
    ResourceNotFoundError,
    RunMetricsResponse,
    RunResponse,
    ScenarioGenerateRequest,
    ScenarioGenerateResponse,
    SchemaValidationError,
    SignInRequest,
    SignInResponse,
    UnauthenticatedError,
    UserCreateRequest,
    UserPatchRequest,
    UserResponse,
    ValidateRequest,
    ValidateResponse,
    WsimError,
)
from wsim.contracts.enums import CpuArch, JobStatus
from wsim.contracts.gateway_api import (
    ControlDecisionsPage,
    ExperimentDetail,
    ExperimentSummary,
    HostStatusResponse,
    PacketTracePage,
    RunChartsResponse,
    RunSummary,
)
from wsim.engine_lena import LenaBackendConfig
from wsim.gateway import identity, listings, results
from wsim.gateway.assets import DEFAULT_MAX_UPLOAD_BYTES, assets_router
from wsim.gateway.console import add_console, add_security_headers, default_console_directory
from wsim.gateway.constellation_routes import constellation_router
from wsim.gateway.realtime_routes import realtime_router
from wsim.gateway.scheduler_routes import scheduler_router
from wsim.gateway.service import GatewayService
from wsim.gateway.twin_routes import twin_router
from wsim.scheduler import RunExecutor, envelope_of
from wsim.scheduler.store_root import default_store_root
from wsim.store import SqliteArtifactStore
from wsim.store.identity import AccessTokenRecord, AuditRecord, UserRecord

__all__ = ["API_PREFIX", "CSRF_HEADER", "SESSION_COOKIE", "create_gateway_app"]

_logger = logging.getLogger(__name__)

#: Where every gateway route lives.
API_PREFIX = "/api/v1"

#: The console's session cookie: an opaque identifier only its digest is stored under.
SESSION_COOKIE = "wsim_session"

#: The header the console's own pages send with a state-changing request that relies on the
#: session cookie; a cross-site form cannot set a custom header.
CSRF_HEADER = "X-CSRF-Token"

#: The methods a request may change state with.
_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: The interactive documentation pages, an administrator's alone.
_DOCUMENTATION_PATHS = frozenset({"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"})

#: The one refusal a request without accepted credentials gets.
_NO_CREDENTIALS = (
    "this request names no signed-in user: sign in, or present an access token as"
    " 'Authorization: Bearer <token>'"
)

#: What a cookie-authenticated state-changing request without the console's header is told.
_CSRF_REFUSED = (
    f"a state-changing request that identifies itself by the {SESSION_COOKIE} cookie must carry"
    f" the {CSRF_HEADER} header, which only the console's own pages send"
)

#: What an identified user who asks for an administrator's route is told.
_ADMIN_ONLY = "this route is an administrator's alone"

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="Claims this submission under a key: resending the same payload returns the"
        " same job instead of running it again, and a different payload under the same key is a"
        " 409.",
    ),
]

#: The raw file of a run a download route serves, by the name the console's link carries.
RunArtifact = Literal["packet-trace", "event-trace", "control-log", "run-manifest", "archive"]


def _download_headers(filename: str, sha256: str) -> dict[str, str]:
    """The headers a download answers with: a strong ETag of the content digest, and the name
    a browser saves the file under."""
    return {
        "ETag": f'"{sha256}"',
        "Content-Disposition": f'attachment; filename="{filename}"',
    }


def _download_run_file(
    service: GatewayService, run_id: str, artifact: RunArtifact, request: Request, actor: UserRecord
) -> Response:
    """One raw file of a run, or — for a ``HEAD`` request — the headers of that answer alone.

    A ``HEAD`` is how the console reads a download's checksum before offering the download,
    without fetching the file: for the archive, which is built for each request, that is the
    difference between building it and sending it whole only to read a header.
    """
    _visible_run(service, actor, run_id)
    manifest = service.store.get_run_manifest(run_id)
    head_only = request.method == "HEAD"
    if artifact == "archive":
        directory = tempfile.TemporaryDirectory(prefix="wsim-archive-")
        path, etag = results.archive_file(Path(directory.name), service.store, manifest)
        headers = _download_headers(f"{run_id}_results.zip", etag)
        if head_only:
            # Only the headers are answered, so nothing is sent that could carry the clean-up
            # along: the archive is removed now, and the object that held it is let go with it
            # (a directory object that outlives its directory warns when it is collected).
            directory.cleanup()
            del directory
            return Response(headers=headers, media_type="application/zip")
        return FileResponse(
            path,
            media_type="application/zip",
            headers=headers,
            background=BackgroundTask(directory.cleanup),
        )
    download = results.run_file_download(service.store, manifest, artifact)
    headers = _download_headers(download.filename, download.sha256)
    if head_only:
        return Response(headers=headers, media_type=download.media_type)
    if download.content is not None:  # the manifest: small bytes, held in memory
        return Response(content=download.content, media_type=download.media_type, headers=headers)
    assert download.path is not None  # the traces: streamed from the store's object file
    return FileResponse(download.path, media_type=download.media_type, headers=headers)


def create_gateway_app(
    store: SqliteArtifactStore | Path | str | None = None,
    *,
    service: GatewayService | None = None,
    executor: RunExecutor | None = None,
    host_arch: CpuArch | None = None,
    gpu_worker_slots: int = 1,
    gpu_model: str | None = None,
    max_job_workers: int = 2,
    console_dir: Path | str | None = None,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    lena_config: LenaBackendConfig | None = None,
    lena_engine_factory: Callable[[], Any] | None = None,
    mcp_max_response_bytes: int | None = None,
) -> FastAPI:
    """Build the Remote Job Gateway application.

    ``store`` is the authoritative store of this host — an opened store, its root directory, or
    ``None`` for the host's default (``$WSIM_STORE_ROOT``, else ``./wsim-store``). A complete
    ``service`` may be supplied instead; the application then serves it but does not close it.
    The remaining arguments describe the compute host to remote clients (see
    :class:`~wsim.gateway.GatewayService`). ``lena_config`` and ``lena_engine_factory`` say how
    the containerized ``ns-3 + 5G-LENA`` engine is reached on this host, and reach the service
    the application builds itself; neither applies to a ``service`` supplied. ``console_dir`` is
    the directory the Web Console's
    build products live in (:data:`~wsim.gateway.console.CONSOLE_DIRECTORY_NAME`'s ``web/`` next
    to the ``wsim`` package when not given): when it exists the application serves it at the root
    (see :mod:`wsim.gateway.console`), and when it does not the application serves no front end.
    The service the application builds itself is closed when the application shuts down: jobs
    still queued are cancelled and running ones finish.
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
            lena_config=lena_config,
            lena_engine_factory=lena_engine_factory,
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
    app.include_router(
        assets_router(service, max_upload_bytes=max_upload_bytes, user_dependency=_identified_user),
        prefix=API_PREFIX,
    )
    # The Digital Twin (ADR-0013): its own routes, its realtime routes, and the administrator's
    # routes for the job scheduler. Each reads a request's identity through the application's own
    # reading of its credentials (see ``wsim.gateway.route_identity``).
    resolve_user = _resolve_user_of(service)
    app.include_router(twin_router(service, resolve_user=resolve_user, bearer_token=_bearer_token))
    app.include_router(
        realtime_router(service, resolve_user=resolve_user, bearer_token=_bearer_token)
    )
    app.include_router(
        scheduler_router(service, resolve_user=resolve_user, bearer_token=_bearer_token)
    )
    # The Constellation View (ADR-0015): the places of a constellation's satellites over a span of
    # time, from the engine's own mathematics of orbits.
    app.include_router(constellation_router(resolve_user=resolve_user, bearer_token=_bearer_token))
    # The MCP server (M2): its Streamable HTTP transport at the root, reading a request's identity
    # as every route above does. It is mounted before the console, whose own route takes any path
    # that is not under /api and would otherwise answer for /mcp. The import is made here, and not
    # with the others, because the MCP tools import this package: imported at the top of this
    # module, a process that entered the package through the tools would find it half-built.
    from wsim.mcp.transport_http import mcp_router

    mcp_options: dict[str, Any] = {}
    if mcp_max_response_bytes is not None:
        mcp_options["max_response_bytes"] = mcp_max_response_bytes
    app.include_router(
        mcp_router(service, resolve_user=resolve_user, bearer_token=_bearer_token, **mcp_options)
    )
    _guard_documentation(app, service)
    add_security_headers(app)
    app.add_middleware(
        GZipMiddleware,
        minimum_size=1024,
        compresslevel=5,
        exclude_content_types=DEFAULT_EXCLUDED_CONTENT_TYPES
        + ("application/octet-stream", "application/vnd.apache.parquet"),
    )
    add_console(app, default_console_directory() if console_dir is None else Path(console_dir))
    app.add_exception_handler(WsimError, wsim_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)
    return app


def _resolve_user_of(service: GatewayService) -> Callable[[Request], UserRecord | None]:
    """The application's reading of a request's credentials, bound to its service."""
    return lambda request: _resolve_user(service, request)


def _open_store(store: SqliteArtifactStore | Path | str | None) -> SqliteArtifactStore:
    if isinstance(store, SqliteArtifactStore):
        return store
    return SqliteArtifactStore(default_store_root() if store is None else store)


def _router(service: GatewayService) -> APIRouter:
    router = APIRouter(prefix=API_PREFIX)

    # -- the console's session -----------------------------------------------------

    @router.post(
        "/auth/sign-in",
        response_model=SignInResponse,
        summary="Sign in: answers the user and sets the session cookie",
    )
    def sign_in(body: SignInRequest, response: Response) -> SignInResponse:
        signed_in = service.sign_in(body.username, body.password)
        _set_session_cookie(response, signed_in.session_id, signed_in.expires_at)
        return SignInResponse(user=_user_response(signed_in.user))

    @router.post(
        "/auth/sign-out",
        response_model=UserResponse,
        summary="End the presented console session",
    )
    def sign_out(request: Request, response: Response, actor: IdentifiedUser) -> UserResponse:
        if _bearer_token(request) is None and SESSION_COOKIE in request.cookies:
            service.sign_out(request.cookies[SESSION_COOKIE], actor)
        else:  # a token authenticated the request: no session of theirs to end
            service.record_audit(
                actor.user_id, identity.ACTION_SIGN_OUT, identity.OUTCOME_SUCCESS, {}
            )
        _clear_session_cookie(response)
        return _user_response(actor)

    @router.get("/auth/me", response_model=UserResponse, summary="The signed-in user")
    def me(actor: IdentifiedUser) -> UserResponse:
        return _user_response(actor)

    # -- what the host is and holds -----------------------------------------------

    @router.get("/health", response_model=HealthResponse, summary="What this compute host is")
    def health(_: IdentifiedUser) -> HealthResponse:
        return service.health()

    @router.get(
        "/capabilities",
        response_model=EngineCapabilityManifest,
        summary="The Engine Capability Manifest this host executes with",
    )
    def capabilities(_: IdentifiedUser) -> EngineCapabilityManifest:
        return service.capabilities()

    @router.get("/presets", response_model=list[PresetSummary], summary="Registered presets")
    def list_presets(_: IdentifiedUser) -> list[PresetSummary]:
        return service.list_presets()

    @router.post(
        "/presets",
        response_model=PresetSummary,
        status_code=201,
        summary="Register a Scenario Preset version",
    )
    def create_preset(request: PresetCreateRequest, _: IdentifiedUser) -> PresetSummary:
        return service.create_preset(request.preset)

    @router.post("/validate", response_model=ValidateResponse, summary="Dry-run compilation")
    def validate(request: ValidateRequest, actor: IdentifiedUser) -> ValidateResponse:
        return service.validate(request, actor=actor)

    @router.post(
        "/scenarios/generate",
        response_model=ScenarioGenerateResponse,
        summary="A scenario made by the platform's generator from the given parameters",
    )
    def generate_scenario(
        request: ScenarioGenerateRequest, _: IdentifiedUser
    ) -> ScenarioGenerateResponse:
        return service.generate_scenario(request)

    # -- jobs and runs -------------------------------------------------------------

    @router.post(
        "/jobs",
        response_model=JobResponse,
        status_code=201,
        summary="Submit a job: validated now, executed in the background",
    )
    def submit_job(
        request: JobSubmitRequest,
        actor: IdentifiedUser,
        idempotency_key: IdempotencyKey = None,
    ) -> JobResponse:
        return service.submit_job(request, idempotency_key, actor=actor)

    @router.get("/jobs/{job_id}", response_model=JobResponse, summary="The state of a job")
    def get_job(job_id: str, actor: IdentifiedUser) -> JobResponse:
        job = service.get_job(job_id)
        if not identity.job_visible_to(actor, job.submitted_by_user_id):
            raise ResourceNotFoundError(
                f"job job_id={job_id!r} is not registered", details={"job_id": job_id}
            )
        return job

    @router.post(
        "/jobs/{job_id}/cancel",
        response_model=JobResponse,
        summary="Cancel a pending or running job",
    )
    def cancel_job(job_id: str, actor: IdentifiedUser) -> JobResponse:
        return service.cancel_job(actor, job_id)

    @router.get("/runs/{run_id}", response_model=RunResponse, summary="The RunManifest of a run")
    def get_run(run_id: str, actor: IdentifiedUser) -> RunResponse:
        _visible_run(service, actor, run_id)
        return service.get_run(run_id)

    @router.get(
        "/runs/{run_id}/metrics",
        response_model=RunMetricsResponse,
        summary="The metrics of a run and its analyzer reports",
    )
    def get_run_metrics(run_id: str, actor: IdentifiedUser) -> RunMetricsResponse:
        _visible_run(service, actor, run_id)
        return service.get_run_metrics(run_id)

    @router.post(
        "/runs/{run_id}/reproduce",
        response_model=JobResponse,
        status_code=201,
        summary="Reproduce a run by its recorded decisions, or by running it again",
    )
    def reproduce(
        run_id: str,
        actor: IdentifiedUser,
        request: Annotated[ReproduceRequest | None, Body()] = None,
        idempotency_key: IdempotencyKey = None,
    ) -> JobResponse:
        _visible_run(service, actor, run_id)
        return service.reproduce(run_id, request, idempotency_key, actor=actor)

    # -- the console's listings ----------------------------------------------------

    @router.get(
        "/jobs",
        response_model=list[JobResponse],
        summary="The signed-in user's jobs, newest first (an administrator's: every job)",
    )
    def list_jobs(
        actor: IdentifiedUser,
        status: JobStatus | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        before: str | None = None,
    ) -> list[JobResponse]:
        """``before`` is the previous page's last ``job_id``; ``status`` filters when given."""
        return listings.list_jobs(service.store, actor, status=status, limit=limit, before=before)

    @router.get(
        "/experiments",
        response_model=list[ExperimentSummary],
        summary="The signed-in user's experiments, newest first, with their run counts",
    )
    def list_experiments(
        actor: IdentifiedUser,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        before: str | None = None,
    ) -> list[ExperimentSummary]:
        """``before`` is the previous page's last ``experiment_id``; an administrator reads
        every experiment of the host, the pre-console ones included."""
        return listings.list_experiments(service.store, actor, limit=limit, before=before)

    @router.get(
        "/experiments/{experiment_id}",
        response_model=ExperimentDetail,
        summary="One experiment with its variants: the comparison table's rows",
    )
    def get_experiment(experiment_id: str, actor: IdentifiedUser) -> ExperimentDetail:
        """Another user's experiment is not found, exactly as an unknown one is not."""
        return listings.experiment_detail(service.store, actor, experiment_id)

    @router.get(
        "/runs",
        response_model=list[RunSummary],
        summary="The signed-in user's runs, newest first",
    )
    def list_runs(
        actor: IdentifiedUser,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
        before: str | None = None,
    ) -> list[RunSummary]:
        """The runs the user's own jobs produced; ``before`` is the previous page's last
        ``run_id``. An administrator reads every run of the host."""
        return listings.list_runs(service.store, actor, limit=limit, before=before)

    # -- the console's result data and downloads -----------------------------------

    @router.get(
        "/runs/{run_id}/packet-trace",
        response_model=PacketTracePage,
        summary="One page of a run's packet records, in the order of the trace",
    )
    def get_packet_trace(
        run_id: str,
        actor: IdentifiedUser,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> PacketTracePage:
        """The page carries the trace's total record count, so a reader can stop paging."""
        _visible_run(service, actor, run_id)
        return results.packet_trace_page(
            service.store, service.store.get_run_manifest(run_id), limit=limit, offset=offset
        )

    @router.get(
        "/runs/{run_id}/charts",
        response_model=RunChartsResponse,
        summary="What a run's two charts draw, computed on the host from its packet trace",
    )
    def get_run_charts(run_id: str, actor: IdentifiedUser) -> RunChartsResponse:
        """``failure_reasons`` counts the failed hops by reason; ``sinr_over_time`` holds
        every measured SINR of the run's hops, delivered and lost, in simulation order. The
        browser never loads the trace itself."""
        _visible_run(service, actor, run_id)
        return results.charts(service.store, service.store.get_run_manifest(run_id))

    @router.get(
        "/runs/{run_id}/satellite-curves",
        response_model=results.SatelliteCurvesResponse,
        summary="The curves of a run's satellite passes, read from its event trace",
    )
    def get_satellite_curves(run_id: str, actor: IdentifiedUser) -> results.SatelliteCurvesResponse:
        """What each node on the ground traced of each satellite it was linked to, at every
        refresh of the engine's coupling: one series per pair, in time order. A run on the ground
        traced none, and this is a 404."""
        _visible_run(service, actor, run_id)
        return results.satellite_curves(service.store, service.store.get_run_manifest(run_id))

    @router.get(
        "/runs/{run_id}/control-decisions",
        response_model=ControlDecisionsPage,
        summary="What a run's control policies decided, paged through the replay log",
    )
    def get_control_decisions(
        run_id: str,
        actor: IdentifiedUser,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> ControlDecisionsPage:
        """A run without a control loop has no decisions, and this is a 404."""
        _visible_run(service, actor, run_id)
        return results.control_decisions_page(
            service.store, service.store.get_run_manifest(run_id), limit=limit, offset=offset
        )

    @router.get(
        "/runs/{run_id}/files/{artifact}",
        summary="Download one raw file of a run (its checksum is the ETag)",
    )
    def download_run_file(
        run_id: str, artifact: RunArtifact, request: Request, actor: IdentifiedUser
    ) -> Response:
        """``packet-trace``, ``event-trace`` and ``control-log`` are the run's Parquet files,
        ``run-manifest`` its manifest as canonical JSON, and ``archive`` one zip of the four
        for the console's single download button. The store verifies a file against the
        checksum the manifest records before it is served: a damaged file is a 409, never
        its bytes. A run without a file of that kind is a 404, and another user's run is not
        found, exactly as an unknown run is not.

        The route also answers ``HEAD``: the same answer without the file's content, which is
        how the console reads a download's checksum — the archive's especially, which is built
        for each request — before offering the download."""
        return _download_run_file(service, run_id, artifact, request, actor)

    # The same route for a HEAD request. It is registered apart and kept out of the interface
    # description: a HEAD is the GET of the same address answered without the file, and two
    # entries for it would be one entry twice.
    @router.head("/runs/{run_id}/files/{artifact}", include_in_schema=False)
    def download_run_file_head(
        run_id: str, artifact: RunArtifact, request: Request, actor: IdentifiedUser
    ) -> Response:
        return _download_run_file(service, run_id, artifact, request, actor)

    # -- the console's host status -------------------------------------------------

    @router.get(
        "/host/status",
        response_model=HostStatusResponse,
        summary="How busy this compute host is: pending and running jobs, and the GPU slots",
    )
    def host_status(_: IdentifiedUser) -> HostStatusResponse:
        """Every number here is a count the gateway keeps — the store's pending and running
        jobs, the configured concurrency limits, and the GPU inference slots currently
        serving a batch. The platform measures nothing about the accelerator device itself:
        GPU utilisation and memory are not numbers this page can report."""
        return service.host_status()

    # -- administration: users -----------------------------------------------------

    @router.get(
        "/users",
        response_model=list[UserResponse],
        summary="Every account, ordered by username",
    )
    def list_users(_: AdministratorUser) -> list[UserResponse]:
        return [_user_response(account) for account in service.list_users()]

    @router.post(
        "/users", response_model=UserResponse, status_code=201, summary="Create an account"
    )
    def create_user(body: UserCreateRequest, actor: AdministratorUser) -> UserResponse:
        created = service.create_user(actor, body.username, body.password, is_admin=body.is_admin)
        return _user_response(created)

    @router.patch(
        "/users/{user_id}",
        response_model=UserResponse,
        summary="Change an account: its password, whether it is active, whether it administrates",
    )
    def patch_user(user_id: str, body: UserPatchRequest, actor: AdministratorUser) -> UserResponse:
        if body.password is not None:
            service.set_user_password(actor, user_id, body.password)
        if body.is_active is not None:
            service.set_user_active(actor, user_id, body.is_active)
        if body.is_admin is not None:
            service.set_user_admin(actor, user_id, body.is_admin)
        return _user_response(service.get_user(user_id))

    # -- access tokens -------------------------------------------------------------

    @router.post(
        "/users/{user_id}/access-tokens",
        response_model=AccessTokenCreatedResponse,
        status_code=201,
        summary="Create one access token of a user (a user: their own; an administrator: anyone's)",
    )
    def create_access_token(
        user_id: str, body: AccessTokenCreateRequest, actor: IdentifiedUser
    ) -> AccessTokenCreatedResponse:
        _own_or_admin(actor, user_id)
        record, value = service.create_access_token(actor, user_id, body.name)
        return AccessTokenCreatedResponse(token=_token_summary(record), value=value)

    @router.get(
        "/users/{user_id}/access-tokens",
        response_model=list[AccessTokenSummary],
        summary="A user's access tokens, revoked ones included (a user: their own)",
    )
    def list_access_tokens(user_id: str, actor: IdentifiedUser) -> list[AccessTokenSummary]:
        _own_or_admin(actor, user_id)
        return [_token_summary(token) for token in service.list_access_tokens(user_id)]

    @router.delete(
        "/access-tokens/{token_id}",
        response_model=AccessTokenSummary,
        summary="Revoke one access token (a user: their own; an administrator: any)",
    )
    def revoke_access_token(token_id: str, actor: IdentifiedUser) -> AccessTokenSummary:
        return _token_summary(service.revoke_access_token(actor, token_id))

    # -- audit ---------------------------------------------------------------------

    @router.get(
        "/audit",
        response_model=list[AuditResponse],
        summary="The audit records, newest first (administrator only)",
    )
    def audit(
        _: AdministratorUser,
        user_id: str | None = None,
        action: str | None = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 100,
        before: int | None = None,
    ) -> list[AuditResponse]:
        records = service.list_audit(user_id=user_id, action=action, limit=limit, before=before)
        return [_audit_response(record) for record in records]

    return router


# ---------------------------------------------------------------------------
# Identity of a request: the credentials it presents, and who they name
# ---------------------------------------------------------------------------


def _bearer_token(request: Request) -> str | None:
    """The access token an ``Authorization: Bearer`` header presents, or ``None``."""
    authorization = request.headers.get("Authorization")
    if authorization is None:
        return None
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def _resolve_user(service: GatewayService, request: Request) -> UserRecord | None:
    """The user the request's bearer token or session cookie names, or ``None``.

    The bearer token answers before the session does, exactly as
    :func:`wsim.gateway.identity.authenticate` decides.
    """
    return service.authenticate(
        session_id=request.cookies.get(SESSION_COOKIE), token=_bearer_token(request)
    )


def _identified_user(request: Request) -> UserRecord:
    """A FastAPI dependency: the request's identified user, or the typed refusal.

    A request that names no credentials, or credentials that identify nobody, is a 401
    :class:`~wsim.contracts.UnauthenticatedError` — before anything else about it is looked at. A
    state-changing request that relies on the session cookie is refused the same way unless it
    carries :data:`CSRF_HEADER`; a bearer-token request needs no such header. The service whose
    store authenticates the credentials is the application's own
    :class:`~wsim.gateway.GatewayService`.
    """
    service: GatewayService = request.app.state.gateway
    user = _resolve_user(service, request)
    if user is None:
        raise UnauthenticatedError(_NO_CREDENTIALS, details={"reason": "no_credentials"})
    if (
        request.method in _UNSAFE_METHODS
        and _bearer_token(request) is None
        and SESSION_COOKIE in request.cookies
        and not request.headers.get(CSRF_HEADER)
    ):
        raise UnauthenticatedError(
            _CSRF_REFUSED,
            details={"reason": "csrf_header_missing", "header": CSRF_HEADER},
        )
    return user


def _administrators_only(actor: Annotated[UserRecord, Depends(_identified_user)]) -> UserRecord:
    """A FastAPI dependency over :func:`_identified_user`: the user, unless it is an
    administrator's route and they are not an administrator."""
    if not actor.is_admin:
        raise ForbiddenError(_ADMIN_ONLY, details={"reason": "administrator_required"})
    return actor


#: A route parameter: the user the request's credentials name, or the typed refusal.
IdentifiedUser = Annotated[UserRecord, Depends(_identified_user)]

#: A route parameter: the identified user, when what the route does is an administrator's alone.
AdministratorUser = Annotated[UserRecord, Depends(_administrators_only)]


def _own_or_admin(actor: UserRecord, user_id: str) -> None:
    """An ordinary user manages only their own tokens: another user's are not found to them."""
    if not actor.is_admin and actor.user_id != user_id:
        raise ResourceNotFoundError(
            f"user user_id={user_id!r} is not registered", details={"user_id": user_id}
        )


def _visible_run(service: GatewayService, actor: UserRecord, run_id: str) -> None:
    """A run the asking user may not read is not found to them, exactly as an unknown one is."""
    if not identity.run_visible_to(service.store, actor, run_id):
        raise ResourceNotFoundError(
            f"run run_id={run_id!r} is not registered", details={"run_id": run_id}
        )


def _set_session_cookie(response: Response, session_id: str, expires_at: datetime) -> None:
    """Hand the browser one console session: opaque, hidden from scripts, seven days."""
    response.set_cookie(
        key=SESSION_COOKIE,
        value=session_id,
        max_age=int(identity.SESSION_LIFETIME.total_seconds()),
        expires=expires_at,
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )


def _clear_session_cookie(response: Response) -> None:
    """Tell the browser to drop the session cookie at once."""
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict")


def _user_response(user: UserRecord) -> UserResponse:
    """An account as the API answers it: without its ``password_hash``."""
    return UserResponse(
        user_id=user.user_id,
        username=user.username,
        is_admin=user.is_admin,
        is_active=user.is_active,
        created_at=user.created_at,
    )


def _token_summary(token: AccessTokenRecord) -> AccessTokenSummary:
    """An access token as the API answers it: without its ``token_hash``."""
    return AccessTokenSummary(
        token_id=token.token_id,
        user_id=token.user_id,
        name=token.name,
        created_at=token.created_at,
        last_used_at=token.last_used_at,
        revoked_at=token.revoked_at,
    )


def _audit_response(record: AuditRecord) -> AuditResponse:
    """One audit record as the audit page reads it."""
    return AuditResponse(
        record_id=record.record_id,
        occurred_at=record.occurred_at,
        user_id=record.user_id,
        action=record.action,
        outcome=record.outcome,
        detail=dict(record.detail),
    )


def _guard_documentation(app: FastAPI, service: GatewayService) -> None:
    """The interactive documentation pages are reachable by a signed-in administrator only."""

    @app.middleware("http")
    async def documentation_gate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path not in _DOCUMENTATION_PATHS:
            return await call_next(request)
        user = _resolve_user(service, request)
        if user is None:
            return _envelope(
                UnauthenticatedError.http_status,
                ErrorEnvelope(
                    error_code=UnauthenticatedError.error_code,
                    message=_NO_CREDENTIALS,
                    details={"reason": "no_credentials"},
                ),
            )
        if not user.is_admin:
            return _envelope(
                ForbiddenError.http_status,
                ErrorEnvelope(
                    error_code=ForbiddenError.error_code,
                    message=_ADMIN_ONLY,
                    details={"reason": "administrator_required"},
                ),
            )
        return await call_next(request)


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
