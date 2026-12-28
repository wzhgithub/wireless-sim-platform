"""The ``/api/v1/twin/*`` routes of the Remote Job Gateway.

Every route here is the Digital Twin's (ADR-0013): its venues and their appearance models, its
scene library, its sessions and the live edits made in them, the playback of its runs, the
analyses drawn from them, the algorithms benchmarked for it, and the words the console labels it
with. What each route does is in :mod:`wsim.gateway.twin` and :mod:`wsim.gateway.twin_analysis`;
this module only carries the HTTP.

Credentials
-----------
As on every route of the gateway, a request presents the console's session cookie or an access
token as ``Authorization: Bearer <token>``. A request that names no credentials, or credentials
that identify nobody, is a 401. A state-changing request that relies on the cookie must also carry
``X-CSRF-Token``, which only the console's own pages send: on these routes its absence is a 403,
since the request *is* identified and what it lacks is the token; a request identified by the
bearer token needs none (``wsim.gateway.route_identity``). Another user's venue, scene, session,
snapshot or run is not found (404), never refused.

Routes
------
::

    GET    /api/v1/twin/venues                          venue versions the user may see
    POST   /api/v1/twin/venues                          store a venue version
    GET    /api/v1/twin/venues/{venue_id}/versions/{version}
    POST   /api/v1/twin/venues/{venue_id}/gltf          store a glTF or GLB appearance model
    GET    /api/v1/twin/gltf/{sha256}                   an appearance model's bytes
    GET    /api/v1/twin/scenes  ·  POST /api/v1/twin/scenes
    GET    /api/v1/twin/scenes/{bundle_id}
    GET    /api/v1/twin/presets/high-speed-heterogeneous
    GET    /api/v1/twin/sessions  ·  POST /api/v1/twin/sessions
    GET    /api/v1/twin/sessions/{session_id}
    POST   /api/v1/twin/sessions/{session_id}/run        compute the session's scene exactly
    POST   /api/v1/twin/sessions/{session_id}/estimate   the instant estimate of an edit
    POST   /api/v1/twin/sessions/{session_id}/recompute  take an edit, queue its recomputation
    GET    /api/v1/twin/sessions/{session_id}/recompute[/{edit_seq}]
    POST   /api/v1/twin/sessions/{session_id}/restore-site
    GET    /api/v1/twin/snapshots?session_id=…  ·  POST /api/v1/twin/snapshots
    GET    /api/v1/twin/snapshots/{snapshot_id}  ·  DELETE the same
    GET    /api/v1/twin/runs/{run_id}/playback/meta      the first tier of the playback
    GET    /api/v1/twin/runs/{run_id}/playback/frames    the second tier, one page
    GET    /api/v1/twin/runs/{run_id}/playback/detail    the third tier, one node in one window
    GET    /api/v1/twin/runs/{run_id}/resources          each station's granted and carried
                                                          blocks over the run, and its handovers
    GET    /api/v1/twin/runs/{run_id}/export?format=csv|json
    GET    /api/v1/twin/runs/{run_id}/correlation
    POST   /api/v1/twin/coverage[?calibrated=true]     a field, as computed or calibrated
    POST   /api/v1/twin/coverage/delta
    POST   /api/v1/twin/coverage/bias-regression        fit a field to one walk the venue ships
    POST   /api/v1/twin/coverage/calibration            calibrate a field against every walk
    POST   /api/v1/twin/compare  ·  /recommend-stations
    GET    /api/v1/twin/algorithms
    POST   /api/v1/twin/algorithms/run  ·  /algorithms/compare  ·  /algorithms/register
    GET    /api/v1/twin/data-dictionary
    GET    /api/v1/twin/terminology  ·  POST the same
    GET    /api/v1/twin/terminology/{profile_id}?version=…
    GET    /api/v1/twin/engines
    GET    /api/v1/twin/tracers                       this host's tracers and coverage default
    GET    /api/v1/twin/pipeline/events?job_id=…&run_id=…&trace_id=…
    GET    /api/v1/twin/pipeline/events/export?format=csv|json[&job_id=…&run_id=…&trace_id=…]
"""

# No `from __future__ import annotations` here, as in the assets router: the routes take their
# user dependency through an alias made inside the router's factory, and an annotation held as a
# string could not resolve that name.
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import Field

from wsim.contracts import (
    JobResponse,
    PluginManifest,
    ResourceNotFoundError,
)
from wsim.contracts.enums import VenueKind
from wsim.contracts.errors import SchemaValidationError
from wsim.contracts.gateway_api import (
    AlgorithmBenchmarkRunRequest,
    AlgorithmBenchmarkRunResponse,
    AlgorithmCompareResponse,
    AlgorithmListResponse,
    CoverageRecomputeRequest,
    EngineBackendListResponse,
    TerminologyProfileListResponse,
    TerminologyProfileResponse,
    TerminologyProfileUpsertRequest,
    TwinSceneBundleListResponse,
    TwinSceneBundleResponse,
    TwinSceneBundleSaveRequest,
    TwinSessionCreateRequest,
    TwinSessionResponse,
    TwinSnapshotCreateRequest,
    TwinSnapshotListResponse,
    TwinSnapshotResponse,
    TwinVenueListResponse,
    TwinVenueResponse,
    TwinVenueUpsertRequest,
)
from wsim.contracts.twin import (
    AlgorithmBenchmarkInput,
    AlgorithmSummary,
    BiasRegressionRequest,
    BiasRegressionResponse,
    CorrelationAnalysisResponse,
    CoverageDeltaResponse,
    CoverageFieldResponse,
    CoverageMethod,
    JobStageEvent,
    PlaybackDetailResponse,
    PlaybackFramesPage,
    PlaybackMeta,
    StationRecommendationRequest,
    StationRecommendationResponse,
    TwinFrozenModel,
    TwinLiveEditEstimateResponse,
    TwinLiveEditRequest,
    TwinRecomputeResponse,
)
from wsim.gateway.route_identity import identified_user
from wsim.gateway.service import GatewayService, job_response
from wsim.gateway.twin import TwinEstimateResponse, TwinRestoreSiteResponse
from wsim.gateway.twin_analysis import CompareRunsRequest, CoverageDeltaRequest
from wsim.store.identity import UserRecord
from wsim.twin.compare import CompareRunsResponse
from wsim.twin.coverage import CoverageCalibration
from wsim.twin.pipeline import DataDictionary
from wsim.twin.replay import (
    MAX_WINDOW_MS,
    RunResourcesResponse,
    StationResourcesResponse,
)

__all__ = [
    "AlgorithmCompareRequest",
    "AlgorithmRegisterRequest",
    "GltfUploadResponse",
    "HostTracersResponse",
    "RunResourcesResponse",
    "StationResourcesResponse",
    "twin_router",
]


class GltfUploadResponse(TwinFrozenModel):
    """An appearance model as it is stored: where, under what digest, and how large."""

    uri: str
    sha256: str
    size_bytes: int


class AlgorithmCompareRequest(TwinFrozenModel):
    """A request to run several algorithms on one input, with one set of parameters."""

    algorithm_ids: tuple[str, ...]
    input: AlgorithmBenchmarkInput = Field(default_factory=AlgorithmBenchmarkInput)
    """What the algorithms are run on; the same input for each."""
    params: dict[str, Any] = {}
    """One set of parameters, given to every algorithm."""


class CoverageCalibrationRequest(TwinFrozenModel):
    """A request for the ``Calibration`` of a coverage field against every walk its venue ships."""

    venue_id: str = Field(min_length=1)
    venue_version: str = Field(min_length=1)
    """The version of the venue whose walks calibrate the field."""
    field_id: str = Field(min_length=1)
    """A field the gateway computed and keeps, or a ray field the venue ships."""


class AlgorithmRegisterRequest(TwinFrozenModel):
    """A request to register an algorithm while the platform runs: its manifest, and where its
    plugin class is found as ``module:Class`` when the manifest's entrypoint does not say."""

    manifest: PluginManifest
    entrypoint: str = ""


class HostTracersResponse(TwinFrozenModel):
    """What this host computes a channel or a ``Coverage Field`` with (Data Origin, ADR-0016).

    The console reads it to say, beside a field or a run, whether Sionna RT was to be had on the
    host, and what a request that names no tracer is answered by.
    """

    tracers: tuple[CoverageMethod, ...]
    """The tracers installed here, in alphabetical order; the built-in ray caster is always one."""
    default_coverage_method: CoverageMethod
    """Who traces a ``Coverage Field`` whose request names no tracer on this host."""
    gpu_model: str | None = None
    """The GPU PyTorch reports on this host, as the health answer names it; ``None`` without one."""
    cuda_version: str | None = None
    """The CUDA version PyTorch reports; ``None`` without one."""


def twin_router(
    service: GatewayService,
    *,
    resolve_user: Callable[[Request], UserRecord | None],
    bearer_token: Callable[[Request], str | None],
) -> APIRouter:
    """The twin routes over ``service``.

    ``resolve_user`` and ``bearer_token`` are the application's own ways of reading a request's
    credentials; they are passed in rather than imported, since the application defines them and
    imports this module.
    """
    twin = service.twin
    analyses = service.twin_analyses
    router = APIRouter(prefix="/api/v1/twin")

    def identified(request: Request) -> UserRecord:
        """The request's identified user, or the typed refusal (see ``route_identity``)."""
        return identified_user(request, resolve_user, bearer_token)

    Actor = Annotated[UserRecord, Depends(identified)]

    # -- Twin Venues and appearance models -----------------------------------------------

    @router.get("/venues", response_model=TwinVenueListResponse, summary="Twin Venue versions")
    def list_venues(
        actor: Actor, venue_id: str | None = None, kind: VenueKind | None = None
    ) -> TwinVenueListResponse:
        """Venue versions the signed-in user may see: their own, and the platform's."""
        return TwinVenueListResponse(venues=twin.list_venues(actor, venue_id=venue_id, kind=kind))

    @router.post(
        "/venues", response_model=TwinVenueResponse, status_code=201, summary="Store a Twin Venue"
    )
    def save_venue(actor: Actor, body: TwinVenueUpsertRequest) -> TwinVenueResponse:
        """Store one version of a venue. A version already stored with other content is a 409; a
        new version may not unlock what belongs to the venue's Live Site (403)."""
        return twin.save_venue(actor, body.venue)

    @router.get(
        "/venues/{venue_id}/versions/{version}",
        response_model=TwinVenueResponse,
        summary="One version of a Twin Venue",
    )
    def get_venue(venue_id: str, version: str, actor: Actor) -> TwinVenueResponse:
        return twin.get_venue(actor, venue_id, version)

    @router.post(
        "/venues/{venue_id}/gltf",
        response_model=GltfUploadResponse,
        status_code=201,
        summary="Store a glTF or GLB appearance model of a venue",
    )
    async def put_gltf(venue_id: str, request: Request, actor: Actor) -> GltfUploadResponse:
        """The body is the model's bytes: a ``.glb`` binary container or a ``.gltf`` JSON document.
        The file's form is told by ``?filename=`` when given, and by the content type otherwise."""
        media = (
            request.headers.get("content-type", "application/octet-stream").split(";")[0].strip()
        )
        filename = request.query_params.get("filename") or (
            f"{venue_id}.glb" if media == "model/gltf-binary" else f"{venue_id}.gltf"
        )
        data = await request.body()
        return GltfUploadResponse(**twin.put_gltf(data, filename))

    @router.get("/gltf/{sha256}", summary="The bytes of a stored appearance model")
    def get_gltf(sha256: str, actor: Actor) -> Response:
        data = twin.get_gltf(sha256)
        binary = data[:4] == b"glTF"
        suffix = "glb" if binary else "gltf"
        return Response(
            content=data,
            media_type="model/gltf-binary" if binary else "model/gltf+json",
            headers={"Content-Disposition": f'attachment; filename="{sha256}.{suffix}"'},
        )

    # -- The scene library and the preset ---------------------------------------------------

    @router.get("/scenes", response_model=TwinSceneBundleListResponse, summary="The scene library")
    def list_scenes(
        actor: Actor, venue_id: str | None = None, venue_version: str | None = None
    ) -> TwinSceneBundleListResponse:
        return TwinSceneBundleListResponse(
            bundles=twin.list_scenes(actor, venue_id=venue_id, venue_version=venue_version)
        )

    @router.post(
        "/scenes", response_model=TwinSceneBundleResponse, status_code=201, summary="Save a scene"
    )
    def save_scene(actor: Actor, body: TwinSceneBundleSaveRequest) -> TwinSceneBundleResponse:
        """Save a scene to the library. A scene that differs from one stored under its id is saved
        under an id of its own: the library's copy is never replaced. A scene that changes what
        belongs to its venue's Live Site is refused (403), and the refusal is audited."""
        return twin.save_scene(actor, body.bundle)

    @router.get(
        "/scenes/{bundle_id}", response_model=TwinSceneBundleResponse, summary="One saved scene"
    )
    def get_scene(bundle_id: str, actor: Actor) -> TwinSceneBundleResponse:
        return twin.get_scene(actor, bundle_id)

    @router.get(
        "/presets/high-speed-heterogeneous",
        response_model=TwinSceneBundleResponse,
        summary="The High-Speed Heterogeneous Network preset: 20 base stations, 1,000 terminals",
    )
    def high_speed_preset(actor: Actor) -> TwinSceneBundleResponse:
        return twin.high_speed_preset(actor)

    # -- Sessions, live edits, snapshots ------------------------------------------------------

    @router.get(
        "/sessions",
        response_model=list[TwinSessionResponse],
        summary="Twin sessions the user may see",
    )
    def list_sessions(
        actor: Actor, venue_id: str | None = None, venue_version: str | None = None
    ) -> list[TwinSessionResponse]:
        return twin.list_sessions(actor, venue_id=venue_id, venue_version=venue_version)

    @router.post(
        "/sessions",
        response_model=TwinSessionResponse,
        status_code=201,
        summary="Open a twin session",
    )
    def open_session(actor: Actor, body: TwinSessionCreateRequest) -> TwinSessionResponse:
        """Open a session on a scene, on the engine asked for. One this host cannot run is a 503."""
        return twin.create_session(actor, body.bundle, body.engine_backend, body.window_ms)

    @router.get(
        "/sessions/{session_id}", response_model=TwinSessionResponse, summary="A twin session"
    )
    def get_session(session_id: str, actor: Actor) -> TwinSessionResponse:
        return twin.get_session(actor, session_id)

    @router.post(
        "/sessions/{session_id}/run",
        response_model=JobResponse,
        status_code=202,
        summary="Compute the session's scene exactly, from the beginning",
    )
    def run_session(session_id: str, actor: Actor) -> JobResponse:
        """Queue the run that an edit then continues. It keeps checkpoints, so that a later edit
        which changes nothing until its moment need not start the run again."""
        return job_response(twin.run_session(actor, session_id))

    @router.post(
        "/sessions/{session_id}/estimate",
        response_model=TwinEstimateResponse,
        summary="The instant estimate of an edit; nothing is stored",
    )
    def estimate(session_id: str, actor: Actor, body: TwinLiveEditRequest) -> TwinEstimateResponse:
        return twin.estimate(actor, session_id, _of_session(session_id, body))

    @router.post(
        "/sessions/{session_id}/recompute",
        response_model=TwinLiveEditEstimateResponse,
        status_code=202,
        summary="Take an edit: estimated at once, recomputed exactly",
    )
    def recompute(
        session_id: str, actor: Actor, body: TwinLiveEditRequest
    ) -> TwinLiveEditEstimateResponse:
        """Queue the exact recomputation of an edit, cancelling the recomputations of the edits it
        supersedes. An edit that changes a locked thing of the venue's Live Site is a 403."""
        return twin.recompute(actor, session_id, _of_session(session_id, body))

    @router.get(
        "/sessions/{session_id}/recompute",
        response_model=TwinRecomputeResponse,
        summary="How the newest edit's recomputation stands",
    )
    def recompute_of_session(session_id: str, actor: Actor) -> TwinRecomputeResponse:
        return twin.recompute_status(actor, session_id)

    @router.get(
        "/sessions/{session_id}/recompute/{edit_seq}",
        response_model=TwinRecomputeResponse,
        summary="How one edit's recomputation stands",
    )
    def recompute_of_edit(
        session_id: str, actor: Actor, edit_seq: int = Path(ge=1)
    ) -> TwinRecomputeResponse:
        return twin.recompute_status(actor, session_id, edit_seq)

    @router.post(
        "/sessions/{session_id}/restore-site",
        response_model=TwinRestoreSiteResponse,
        summary="Put the venue's Live Site back as its factory default has it",
    )
    def restore_site(session_id: str, actor: Actor) -> TwinRestoreSiteResponse:
        return twin.restore_site(actor, session_id)

    @router.get(
        "/snapshots", response_model=TwinSnapshotListResponse, summary="A session's snapshots"
    )
    def list_snapshots(
        actor: Actor, session_id: str = Query(min_length=1)
    ) -> TwinSnapshotListResponse:
        """The session must be one the user may see; another user's is not found (404)."""
        return twin.list_snapshots(actor, session_id)

    @router.post(
        "/snapshots",
        response_model=TwinSnapshotResponse,
        status_code=201,
        summary="Save a snapshot",
    )
    def save_snapshot(actor: Actor, body: TwinSnapshotCreateRequest) -> TwinSnapshotResponse:
        """Save the state of a session at one moment. Only the session's owner or an Administrator
        may; a snapshot naming a run names one the store holds."""
        return twin.save_snapshot(actor, body)

    @router.get(
        "/snapshots/{snapshot_id}", response_model=TwinSnapshotResponse, summary="One snapshot"
    )
    def get_snapshot(snapshot_id: str, actor: Actor) -> TwinSnapshotResponse:
        """A snapshot of another user's session is not found, exactly as an unknown one is not."""
        return twin.get_snapshot(actor, snapshot_id)

    @router.delete(
        "/snapshots/{snapshot_id}",
        status_code=204,
        summary="Delete a snapshot of a session one may change",
    )
    def delete_snapshot(snapshot_id: str, actor: Actor) -> Response:
        twin.delete_snapshot(actor, snapshot_id)
        return Response(status_code=204)

    # -- Playback, export and correlation ------------------------------------------------------

    @router.get(
        "/runs/{run_id}/playback/meta",
        response_model=PlaybackMeta,
        summary="Playback, tier 1: the run's shape and cast",
    )
    def playback_meta(
        run_id: str,
        actor: Actor,
        window_ms: int | None = Query(default=None, ge=1, le=MAX_WINDOW_MS),
    ) -> PlaybackMeta:
        return analyses.playback_meta(actor, run_id, window_ms)

    @router.get(
        "/runs/{run_id}/playback/frames",
        response_model=PlaybackFramesPage,
        summary="Playback, tier 2: one page of windows",
    )
    def playback_frames(
        run_id: str,
        actor: Actor,
        from_idx: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=500),
        window_ms: int | None = Query(default=None, ge=1, le=MAX_WINDOW_MS),
    ) -> Response:
        page = analyses.playback_frames(
            actor, run_id, from_idx=from_idx, limit=limit, window_ms=window_ms
        )
        return Response(content=page.model_dump_json(), media_type="application/json")

    @router.get(
        "/runs/{run_id}/playback/detail",
        response_model=PlaybackDetailResponse,
        summary="Playback, tier 3: one node in one window",
    )
    def playback_detail(
        run_id: str,
        actor: Actor,
        node_id: str = Query(min_length=1),
        window_idx: int = Query(ge=0),
        window_ms: int | None = Query(default=None, ge=1, le=MAX_WINDOW_MS),
    ) -> PlaybackDetailResponse:
        return analyses.playback_detail(
            actor, run_id, window_idx=window_idx, node_id=node_id, window_ms=window_ms
        )

    @router.get(
        "/runs/{run_id}/resources",
        response_model=RunResourcesResponse,
        summary="What each station of a run was granted and carried, and the run's handovers",
    )
    def run_resources(run_id: str, actor: Actor) -> RunResourcesResponse:
        folded = analyses.folded(run_id, analyses.visible_run(actor, run_id))
        return RunResourcesResponse(
            run_id=run_id,
            handover_count=len(folded.handovers),
            stations=tuple(
                StationResourcesResponse(
                    node_id=station.node_id,
                    prb_granted=station.prb_granted,
                    prb_available=station.prb_available,
                    resource_utilisation=min(station.resource_utilisation, 1.0),
                    payload_delivered_bytes=station.payload_delivered_bytes,
                    carrying_efficiency_bytes_per_prb=station.carrying_efficiency_bytes_per_prb,
                )
                for station in folded.resources()
            ),
        )

    @router.get("/runs/{run_id}/export", summary="A run's playback as CSV or JSON")
    def export_run(
        run_id: str,
        actor: Actor,
        format: str = Query(default="json", pattern="^(csv|json)$"),
        limit_frames: int | None = Query(default=None, ge=1),
    ) -> Response:
        """``?format=csv`` or ``json``. Either names the run's ``ConfidenceLevel`` and the digest
        of its ``RunManifest`` beside the data."""
        document = analyses.export_run(actor, run_id, format, limit_frames=limit_frames)
        return _download(document, f"{run_id}-playback.{format}")

    @router.get(
        "/runs/{run_id}/correlation",
        response_model=CorrelationAnalysisResponse,
        summary="Why a metric moved",
    )
    def correlation(
        run_id: str,
        actor: Actor,
        metric: str = Query(default="delivery_ratio"),
        node_id: str | None = Query(default=None, min_length=1),
        window_idx: int | None = Query(default=None, ge=0),
        baseline_run_id: str | None = Query(default=None, min_length=1),
    ) -> CorrelationAnalysisResponse:
        return analyses.correlation(
            actor,
            run_id,
            metric=metric,
            node_id=node_id,
            window_idx=window_idx,
            baseline_run_id=baseline_run_id,
        )

    # -- Coverage, comparison, recommendation ---------------------------------------------------

    @router.post(
        "/coverage", response_model=CoverageFieldResponse, summary="Compute a coverage field"
    )
    def coverage(
        actor: Actor,
        body: CoverageRecomputeRequest,
        session_id: str | None = Query(default=None, min_length=1),
        bundle_id: str | None = Query(default=None, min_length=1),
        calibrated: bool = Query(default=False),
    ) -> CoverageFieldResponse:
        """The reference-signal power over a grid, from the stations of one of the venue's scenes
        (named by ``?session_id=`` or ``?bundle_id=``; else, of the venue's scenes, the one that
        names its newest version, and refused where the venue has no scene). An estimate by a link
        budget, labelled with who traced it.

        With ``?calibrated=true`` the field is answered with its ``Calibration`` against the
        venue's walks applied — fitted now if the gateway holds none for it yet, and otherwise the
        one it holds, so that switching the calibration on and off fits nothing again. The field
        says which it is in ``source``. A venue that has not been measured cannot be asked for a
        calibrated field: the refusal says the venue is not calibrated.
        """
        field = analyses.coverage_field(
            actor, body.venue_id, body.grid, session_id=session_id, bundle_id=bundle_id
        )
        if not calibrated:
            return field
        venue = twin.get_venue(actor, field.venue_id, field.venue_version).venue
        return analyses.coverage.calibrated_field(field, venue, _document_reader(service))

    @router.post(
        "/coverage/calibration",
        response_model=CoverageCalibration,
        summary="The Calibration of a coverage field against its venue's walks",
    )
    def coverage_calibration(actor: Actor, body: CoverageCalibrationRequest) -> CoverageCalibration:
        """Calibrate a field against every walk the venue ships, all but the last of them fitted
        on and the last held out, and say what the calibration is: the fit with the error before
        it, its error on the readings it was fitted on and its ``Hold-out Error``; what stands
        behind the field and behind the readings; and whether the readings are a measurement or
        synthetic reference data. A venue that ships no walk is answered as not calibrated. The
        field must be the venue's own: the walks of one venue are not fitted to a field of
        another, and such a request is not found, as a session of another venue is."""
        venue = twin.get_venue(actor, body.venue_id, body.venue_version).venue
        read = _document_reader(service)
        field = analyses.coverage.field_of(body.field_id)
        if field is None:
            field = analyses.coverage.shipped_field_of(venue, body.field_id, read)
        if field is None:
            raise ResourceNotFoundError(
                f"coverage field field_id={body.field_id!r} is not registered",
                details={"field_id": body.field_id},
            )
        _refuse_a_field_of_another_venue(field, body.venue_id)
        return analyses.coverage.calibrate(field, venue, read)

    @router.post(
        "/coverage/delta",
        response_model=CoverageDeltaResponse,
        summary="A coverage field against its baseline",
    )
    def coverage_delta(actor: Actor, body: CoverageDeltaRequest) -> CoverageDeltaResponse:
        return analyses.coverage_delta(body)

    @router.post(
        "/coverage/bias-regression",
        response_model=BiasRegressionResponse,
        summary="Fit a field to one walk the venue ships and correct it by the fit",
    )
    def bias_regression(actor: Actor, body: BiasRegressionRequest) -> BiasRegressionResponse:
        """One named walk against the field: the last third of its readings is held out of the
        fit, and the answer carries the errors before and after it on them. To calibrate a field
        against every walk the venue ships, walk by walk, ask ``/coverage/calibration``.

        The field must be the venue's own, as for the calibration against every walk: the walk
        of one venue is not fitted to a field the gateway keeps of another venue, and such a
        request is not found. A field the venue ships is read from the venue's own documents, so
        it is the venue's by construction."""
        kept = analyses.coverage.field_of(body.field_id)
        if kept is not None:
            _refuse_a_field_of_another_venue(kept, body.venue_id)
        return analyses.fit_measured_bias(actor, body)

    @router.post(
        "/compare",
        response_model=CompareRunsResponse,
        summary="Runs side by side, each against a baseline",
    )
    def compare(actor: Actor, body: CompareRunsRequest) -> CompareRunsResponse:
        return analyses.compare_runs(actor, body)

    @router.post(
        "/recommend-stations",
        response_model=StationRecommendationResponse,
        summary="Which base stations to leave on",
    )
    def recommend_stations(
        actor: Actor, body: StationRecommendationRequest
    ) -> StationRecommendationResponse:
        """An estimate over the ways a session's stations can be left on. A locked station of the
        venue's Live Site is never recommended to be switched off; naming one is a 403."""
        return analyses.recommend_stations(actor, body)

    # -- Algorithms, the data dictionary, terminology, engines ---------------------------------

    @router.get(
        "/algorithms", response_model=AlgorithmListResponse, summary="Every registered algorithm"
    )
    def list_algorithms(_: Actor) -> AlgorithmListResponse:
        return AlgorithmListResponse(algorithms=analyses.algorithms_list())

    @router.post(
        "/algorithms/run", response_model=AlgorithmBenchmarkRunResponse, summary="Run one algorithm"
    )
    def run_algorithm(
        actor: Actor, body: AlgorithmBenchmarkRunRequest
    ) -> AlgorithmBenchmarkRunResponse:
        return AlgorithmBenchmarkRunResponse(
            result=analyses.run_algorithm(actor, body.algorithm_id, body.input, body.params)
        )

    @router.post(
        "/algorithms/compare",
        response_model=AlgorithmCompareResponse,
        summary="Several algorithms on one input",
    )
    def compare_algorithms(actor: Actor, body: AlgorithmCompareRequest) -> AlgorithmCompareResponse:
        return AlgorithmCompareResponse(
            results=analyses.compare_algorithms(actor, body.algorithm_ids, body.input, body.params)
        )

    @router.post(
        "/algorithms/register",
        response_model=AlgorithmSummary,
        status_code=201,
        summary="Register an algorithm while the platform runs (administrator)",
    )
    def register_algorithm(actor: Actor, body: AlgorithmRegisterRequest) -> AlgorithmSummary:
        """Register an algorithm from now on: listed with the others and run like them. An
        Administrator's alone, since it puts code into the gateway's process; anyone else is
        refused before the module the algorithm lives in is loaded."""
        analyses.require_algorithm_registrar(actor, body.manifest)
        return analyses.register_algorithm(
            actor,
            body.manifest,
            _load_plugin(body.manifest, body.entrypoint or body.manifest.entrypoint),
        )

    @router.get(
        "/data-dictionary",
        response_model=DataDictionary,
        summary="The Run Data Center's field dictionary",
    )
    def data_dictionary(_: Actor) -> DataDictionary:
        """Every field of every kind of data a run leaves, read from the models and the trace
        schemas themselves."""
        return analyses.data_dictionary()

    @router.get(
        "/terminology",
        response_model=TerminologyProfileListResponse,
        summary="Terminology profiles",
    )
    def list_terminology(actor: Actor) -> TerminologyProfileListResponse:
        return TerminologyProfileListResponse(profiles=twin.list_terminology(actor))

    @router.post(
        "/terminology",
        response_model=TerminologyProfileResponse,
        status_code=201,
        summary="Store a terminology profile",
    )
    def save_terminology(
        actor: Actor, body: TerminologyProfileUpsertRequest
    ) -> TerminologyProfileResponse:
        return twin.save_terminology(actor, body.profile)

    @router.get(
        "/terminology/{profile_id}",
        response_model=TerminologyProfileResponse,
        summary="One terminology profile",
    )
    def get_terminology(
        actor: Actor, profile_id: str, version: str = Query(min_length=1)
    ) -> TerminologyProfileResponse:
        return twin.get_terminology(actor, profile_id, version)

    @router.get(
        "/engines",
        response_model=EngineBackendListResponse,
        summary="Engine backends of this host",
    )
    def engines(_: Actor) -> EngineBackendListResponse:
        return EngineBackendListResponse(backends=service.engine_backends())

    @router.get(
        "/tracers",
        response_model=HostTracersResponse,
        summary="Tracers of this host, and its default for a coverage field",
    )
    def tracers(_: Actor) -> HostTracersResponse:
        return HostTracersResponse(
            tracers=service.tracers,
            default_coverage_method=service.default_coverage_method,
            gpu_model=service.health().gpu_model,
            cuda_version=service.cuda_version,
        )

    @router.get(
        "/pipeline/events",
        response_model=list[JobStageEvent],
        summary="Call records of the job pipeline",
    )
    def pipeline_events(
        actor: Actor,
        job_id: str | None = Query(default=None, min_length=1),
        run_id: str | None = Query(default=None, min_length=1),
        trace_id: str | None = Query(default=None, min_length=1),
    ) -> list[JobStageEvent]:
        """The stages of the jobs the user submitted (every job for an Administrator), narrowed by
        ``job_id``, ``run_id`` or ``trace_id``."""
        return analyses.pipeline_events(actor, job_id=job_id, run_id=run_id, trace_id=trace_id)

    @router.get(
        "/pipeline/events/export",
        summary="The call records of the job pipeline as CSV or JSON",
    )
    def export_pipeline_events(
        actor: Actor,
        format: str = Query(default="json", pattern="^(csv|json)$"),
        job_id: str | None = Query(default=None, min_length=1),
        run_id: str | None = Query(default=None, min_length=1),
        trace_id: str | None = Query(default=None, min_length=1),
    ) -> Response:
        document = analyses.export_pipeline_events(
            actor, format, job_id=job_id, run_id=run_id, trace_id=trace_id
        )
        return _download(document, f"pipeline-events.{format}")

    return router


# ---------------------------------------------------------------------------
# Pieces of the routes
# ---------------------------------------------------------------------------


def _refuse_a_field_of_another_venue(field: CoverageFieldResponse, venue_id: str) -> None:
    """Refuse a field that is not of ``venue_id``: a venue's walks are fitted to a field of that
    venue alone, and a request that names another venue's field is not found, as a session of
    another venue is."""
    if field.venue_id != venue_id:
        raise ResourceNotFoundError(
            f"coverage field field_id={field.field_id!r} is not in venue {venue_id!r}",
            details={"field_id": field.field_id, "venue_id": venue_id},
        )


def _document_reader(service: GatewayService) -> Callable[[str, str], bytes]:
    """How the routes read a document a venue names: the bytes at its address, once they have been
    found to hash to the digest the venue records for it."""
    return lambda uri, sha256: service.store.verify_file_sha256(uri, sha256).read_bytes()


def _of_session(session_id: str, edit: TwinLiveEditRequest) -> TwinLiveEditRequest:
    """The edit as addressed to ``session_id``: one that names another session in its body
    contradicts its own address."""
    if edit.session_id != session_id:
        raise SchemaValidationError(
            f"the edit names twin session {edit.session_id!r} in its body, but was sent to the"
            f" route of session {session_id!r}",
            details={"reason": "session_mismatch", "session_id": session_id},
        )
    return edit


def _download(document: Any, filename: str) -> Response:
    """A document as a download: its digest in a header, and the name it is saved under."""
    media = "text/csv; charset=utf-8" if document.format == "csv" else "application/json"
    return Response(
        content=document.content,
        media_type=media,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "ETag": f'"{document.sha256}"',
        },
    )


def _load_plugin(manifest: PluginManifest, entrypoint: str) -> Any:
    """The plugin behind an algorithm's manifest: the class its entrypoint names, built with no
    arguments — as the platform builds every plugin from its manifest."""
    import importlib

    module_name, _, class_name = entrypoint.partition(":")
    try:
        plugin = getattr(importlib.import_module(module_name), class_name)()
    except (ImportError, AttributeError, TypeError) as error:
        raise SchemaValidationError(
            f"the entrypoint {entrypoint!r} of algorithm {manifest.plugin_id!r} names no class"
            " this host can build",
            details={"entrypoint": entrypoint, "reason": "entrypoint_not_loadable"},
        ) from error
    return plugin
