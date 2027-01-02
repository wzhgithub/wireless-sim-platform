"""The gateway's analyses of a twin: coverage, comparison, recommendation, correlation, the
algorithms, the pipeline's records and the Run Data Center.

:class:`TwinAnalyses` is what the analysis routes of ``/api/v1/twin/*`` do, as plain method calls.
Each one reads what the runs and venues of the store hold, and each one answers only for what the
asking user may see: a run of another user's is not found (404), never refused, so that the answer
does not say whose it is.

What is computed here is of two kinds, and the two are never confused. A comparison, a correlation
report and a call record are read off what runs archived. A coverage field and a station
recommendation are *estimates* — a link budget over the scene and the venue, as
``wsim.twin.estimator`` makes it — and the contracts they return say so (``is_estimate``, and the
``source`` of a field).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from wsim.contracts import (
    AlgorithmBenchmarkInput,
    JobStageEvent,
    PluginManifest,
    ResourceNotFoundError,
    RunManifest,
    ScenarioSpec,
    SiteBoundaryLockedError,
    TwinSceneBundle,
    TwinVenue,
)
from wsim.contracts.errors import ForbiddenError
from wsim.contracts.protocols import AlgorithmBenchmarkPlugin
from wsim.contracts.twin import (
    AlgorithmBenchmarkResult,
    AlgorithmSummary,
    BiasRegressionRequest,
    BiasRegressionResponse,
    CorrelationAnalysisResponse,
    CoverageDeltaResponse,
    CoverageFieldResponse,
    CoverageGridSpec,
    PlaybackDetailResponse,
    PlaybackFramesPage,
    PlaybackMeta,
    StationRecommendationRequest,
    StationRecommendationResponse,
    TwinFrozenModel,
)
from wsim.gateway import identity
from wsim.gateway.twin import TwinGateway
from wsim.scheduler.pipeline import ExportDocument, export_stage_events
from wsim.store.identity import UserRecord
from wsim.store.twin_store import SceneBundleSummary
from wsim.twin.algorithms import AlgorithmRegistry, StoreBenchmarkData
from wsim.twin.compare import CompareRunsResponse, CompareService
from wsim.twin.correlation import CorrelationAnalyzer
from wsim.twin.coverage import CoverageService
from wsim.twin.pipeline import DataDictionary, DataDictionaryService, export_run
from wsim.twin.recommend import StationRecommender
from wsim.twin.replay import AggregatedRun

if TYPE_CHECKING:  # the service imports this module; its type is needed for annotations only
    from wsim.gateway.service import GatewayService

__all__ = ["TwinAnalyses"]


class CoverageDeltaRequest(TwinFrozenModel):
    """A request for the difference between two coverage fields of one grid."""

    current_field_id: str
    baseline_field_id: str


class CompareRunsRequest(TwinFrozenModel):
    """A request to put several runs on one table, each against a baseline."""

    run_ids: tuple[str, ...]
    baseline_run_id: str | None = None


class TwinAnalyses:
    """The analyses of a twin over one service's store."""

    def __init__(self, service: GatewayService, twin: TwinGateway) -> None:
        self._service = service
        self._store = service.store
        self._twin_store = service.twin_store
        self._twin = twin
        self.coverage = CoverageService()
        self.compare = CompareService(self._store)
        self._benchmarks = StoreBenchmarkData(self._store, self._twin_store)
        self.algorithms = AlgorithmRegistry(self._benchmarks)

    # -- what a user may read ----------------------------------------------------------

    def visible_run(self, actor: UserRecord, run_id: str) -> RunManifest:
        """The manifest of a run ``actor`` may read; any other run is not found for them."""
        if not identity.run_visible_to(self._store, actor, run_id):
            raise ResourceNotFoundError(
                f"run run_id={run_id!r} is not registered", details={"run_id": run_id}
            )
        return self._store.get_run_manifest(run_id)

    def folded(
        self, run_id: str, manifest: RunManifest, window_ms: int | None = None
    ) -> AggregatedRun:
        """A run folded into windows: those of its manifest unless others are asked for."""
        width = window_ms if window_ms is not None else manifest.window_ms
        return self._twin.replay.aggregate(run_id, manifest, window_ms=width)

    # -- playback and export -----------------------------------------------------------

    def playback_meta(
        self, actor: UserRecord, run_id: str, window_ms: int | None = None
    ) -> PlaybackMeta:
        manifest = self.visible_run(actor, run_id)
        return self._twin.replay.get_playback_meta(
            run_id, manifest, window_ms=window_ms if window_ms is not None else manifest.window_ms
        )

    def playback_frames(
        self,
        actor: UserRecord,
        run_id: str,
        *,
        from_idx: int,
        limit: int,
        window_ms: int | None = None,
    ) -> PlaybackFramesPage:
        manifest = self.visible_run(actor, run_id)
        return self._twin.replay.get_playback_frames(
            run_id,
            manifest,
            from_idx=from_idx,
            limit=limit,
            window_ms=window_ms if window_ms is not None else manifest.window_ms,
        )

    def playback_detail(
        self,
        actor: UserRecord,
        run_id: str,
        *,
        window_idx: int,
        node_id: str,
        window_ms: int | None = None,
    ) -> PlaybackDetailResponse:
        manifest = self.visible_run(actor, run_id)
        try:
            return self._twin.replay.get_playback_detail(
                run_id,
                manifest,
                window_idx,
                node_id,
                window_ms=window_ms if window_ms is not None else manifest.window_ms,
            )
        except IndexError as error:
            raise ResourceNotFoundError(
                str(error), details={"run_id": run_id, "window_idx": window_idx}
            ) from error

    def export_run(
        self, actor: UserRecord, run_id: str, fmt: str, *, limit_frames: int | None = None
    ) -> ExportDocument:
        manifest = self.visible_run(actor, run_id)
        return export_run(self.folded(run_id, manifest), manifest, fmt, limit_frames=limit_frames)

    # -- coverage fields and their calibration ---------------------------------------------

    def coverage_field(
        self,
        actor: UserRecord,
        venue_id: str,
        grid: CoverageGridSpec,
        *,
        session_id: str | None = None,
        bundle_id: str | None = None,
    ) -> CoverageFieldResponse:
        """A coverage field over a venue's grid, from the stations of one of its scenes.

        Which scene is named by a session or a saved scene; without either, the scene of the venue
        that names its newest version — for a venue stored again under a new version, the scene
        shipped with it and not the one an earlier build shipped under the name it keeps. A venue
        with no scene at all has no stations to compute a field from, and that is refused.

        A grid that names no tracer is traced by the best one this host has: Sionna RT where it
        is installed, the built-in ray caster elsewhere (ADR-0016). One that names a tracer keeps
        it, so that a field of Sionna RT can be set against one of the built-in caster.
        """
        venue, scenario = self._scene_for(venue_id, actor, session_id, bundle_id)
        return self.coverage.field(venue, self._traced_by_the_host(grid), scenario)

    def _traced_by_the_host(self, grid: CoverageGridSpec) -> CoverageGridSpec:
        """``grid`` with the host's tracer where the request left the method to the host.

        The contract's default names the built-in ray caster because every host has it; a request
        that writes no method is leaving the choice to the host, and is answered as this host
        computes by default.
        """
        if "method" in grid.model_fields_set:
            return grid
        return grid.model_copy(update={"method": self._service.default_coverage_method})

    def _scene_for(
        self, venue_id: str, actor: UserRecord, session_id: str | None, bundle_id: str | None
    ) -> tuple[TwinVenue, ScenarioSpec]:
        if session_id is not None:
            record = self._twin_store.get_session(session_id, **_as(actor))
            if record.scene.venue.venue_id != venue_id:
                raise ResourceNotFoundError(
                    f"twin session session_id={session_id!r} is not in venue {venue_id!r}",
                    details={"session_id": session_id, "venue_id": venue_id},
                )
            venue = self._twin_store.get_venue(
                record.scene.venue.venue_id, record.scene.venue.version, **_as(actor)
            )
            return venue, record.scene.scenario
        if bundle_id is not None:
            bundle = self._twin_store.get_scene_bundle(bundle_id, **_as(actor))
            if bundle.venue.venue_id != venue_id:
                raise ResourceNotFoundError(
                    f"scene bundle_id={bundle_id!r} is not in venue {venue_id!r}",
                    details={"bundle_id": bundle_id, "venue_id": venue_id},
                )
            return self._venue_of(bundle, actor), bundle.scenario
        summaries = self._twin_store.list_scene_bundles(venue_id=venue_id, **_as(actor))
        if not summaries:
            raise ResourceNotFoundError(
                f"no scene of venue {venue_id!r} is registered: a coverage field is computed"
                " from the stations of a scene",
                details={"venue_id": venue_id, "reason": "no_scene"},
            )
        bundle = self._twin_store.get_scene_bundle(newest_scene_of(summaries), **_as(actor))
        return self._venue_of(bundle, actor), bundle.scenario

    def _venue_of(self, bundle: TwinSceneBundle, actor: UserRecord) -> TwinVenue:
        return self._twin_store.get_venue(bundle.venue.venue_id, bundle.venue.version, **_as(actor))

    def coverage_delta(self, request: CoverageDeltaRequest) -> CoverageDeltaResponse:
        current = self._kept_field(request.current_field_id)
        baseline = self._kept_field(request.baseline_field_id)
        return self.coverage.delta(current, baseline)

    def _kept_field(self, field_id: str) -> CoverageFieldResponse:
        field = self.coverage.field_of(field_id)
        if field is None:
            raise ResourceNotFoundError(
                f"coverage field field_id={field_id!r} is not registered",
                details={"field_id": field_id},
            )
        return field

    def fit_measured_bias(
        self, actor: UserRecord, request: BiasRegressionRequest
    ) -> BiasRegressionResponse:
        """Fit a coverage field to a measured walk the venue ships, and correct the field by it.

        ``field_id`` names a field: one computed here and kept, or a ray field the venue ships.
        ``asset_id`` names the walk, as the id of a ``measured_walk`` precomputed field of the
        venue, and ``asset_version`` the version of the venue.
        """
        venue = self._twin_store.get_venue(request.venue_id, request.asset_version, **_as(actor))
        field = self.coverage.field_of(request.field_id)
        if field is None:
            field = self._shipped_field(venue, request.field_id)
        walk = self.coverage.measured_walk_of(venue, request.asset_id, self._read_document)
        if walk is None:
            raise ResourceNotFoundError(
                f"venue {venue.venue_id!r} ships no measured walk named {request.asset_id!r}",
                details={"asset_id": request.asset_id, "venue_id": venue.venue_id},
            )
        return self.coverage.fit_measured_bias(field, walk, method=request.method)

    def _shipped_field(self, venue: TwinVenue, field_id: str) -> CoverageFieldResponse:
        from wsim.contracts.twin import PrecomputedFieldRef

        reference: PrecomputedFieldRef | None = next(
            (
                item
                for item in venue.precomputed_fields
                if item.field_id == field_id and item.kind == "ray_field"
            ),
            None,
        )
        if reference is None:
            raise ResourceNotFoundError(
                f"coverage field field_id={field_id!r} is not registered",
                details={"field_id": field_id},
            )
        return CoverageFieldResponse.model_validate_json(
            self._read_document(reference.uri, reference.artifact_sha256)
        )

    def _read_document(self, uri: str, sha256: str) -> bytes:
        return self._store.verify_file_sha256(uri, sha256).read_bytes()

    # -- runs side by side ----------------------------------------------------------------

    def compare_runs(self, actor: UserRecord, request: CompareRunsRequest) -> CompareRunsResponse:
        if not request.run_ids:
            raise ResourceNotFoundError("a comparison names at least one run", details={})
        manifests = [self.visible_run(actor, run_id) for run_id in request.run_ids]
        if request.baseline_run_id is not None and request.baseline_run_id not in request.run_ids:
            manifests.append(self.visible_run(actor, request.baseline_run_id))
        return self.compare.compare(manifests, baseline_run_id=request.baseline_run_id)

    # -- which stations to leave on ---------------------------------------------------------

    def recommend_stations(
        self, actor: UserRecord, request: StationRecommendationRequest
    ) -> StationRecommendationResponse:
        """The ways of staffing a session's scene that cover it, best first.

        The stations the venue's ``Live Site`` locks are never offered to be switched off, and a
        request that names one of them is refused with ``403 SITE_BOUNDARY_LOCKED`` and audited."""
        record = self._twin_store.get_session(request.session_id, **_as(actor))
        venue = self._venue_of(record.scene, actor)
        locked = set(venue.site_boundary.locked_node_ids)
        named_locked = sorted(set(request.candidate_station_ids) & locked)
        if named_locked:
            error = SiteBoundaryLockedError(
                "the base stations named to be switched off belong to the venue's Live Site,"
                f" which is read and never changed: {', '.join(named_locked)}",
                details={
                    "venue_id": venue.venue_id,
                    "reason": "live_site_changed",
                    "violations": named_locked,
                },
            )
            self._service.record_audit(
                actor.user_id,
                "recommend_stations",
                identity.OUTCOME_FAILURE,
                {
                    "session_id": request.session_id,
                    "violations": named_locked,
                    "reason": error.error_code,
                },
            )
            raise error
        return StationRecommender().recommend(
            record.scene, venue.obstacles, request, boundary=venue.site_boundary
        )

    # -- why a metric moved -------------------------------------------------------------------

    def correlation(
        self,
        actor: UserRecord,
        run_id: str,
        *,
        metric: str = "delivery_ratio",
        node_id: str | None = None,
        window_idx: int | None = None,
        baseline_run_id: str | None = None,
    ) -> CorrelationAnalysisResponse:
        manifest = self.visible_run(actor, run_id)
        if baseline_run_id is not None:
            self.visible_run(actor, baseline_run_id)
        run = self.folded(run_id, manifest)
        try:
            return CorrelationAnalyzer().analyze(
                run,
                metric=metric,
                node_id=node_id,
                baseline_run_id=baseline_run_id,
                window_idx=window_idx,
            )
        except ValueError as error:
            from wsim.contracts import SchemaValidationError

            raise SchemaValidationError(
                str(error), details={"reason": "not_of_this_run"}
            ) from error

    # -- the algorithms -------------------------------------------------------------------------

    def algorithms_list(self) -> list[AlgorithmSummary]:
        return self.algorithms.summaries()

    def run_algorithm(
        self,
        actor: UserRecord,
        algorithm_id: str,
        inputs: AlgorithmBenchmarkInput,
        params: Mapping[str, Any],
    ) -> AlgorithmBenchmarkResult:
        self._require_visible_inputs(actor, inputs)
        with self._benchmarks.reading_as(actor):
            return self.algorithms.run(algorithm_id, inputs, params)

    def compare_algorithms(
        self,
        actor: UserRecord,
        algorithm_ids: Sequence[str],
        inputs: AlgorithmBenchmarkInput,
        params: Mapping[str, Any],
    ) -> list[AlgorithmBenchmarkResult]:
        self._require_visible_inputs(actor, inputs)
        with self._benchmarks.reading_as(actor):
            return self.algorithms.compare(algorithm_ids, inputs, params)

    def require_algorithm_registrar(self, actor: UserRecord, manifest: PluginManifest) -> None:
        """Refuse, and write down the refusal, unless ``actor`` may register an algorithm.

        Registering an algorithm puts code into the gateway's process, so it is an Administrator's
        alone. This is asked before anything of the algorithm is loaded: for anyone else the
        module its entrypoint names is never imported.
        """
        if actor.is_admin:
            return
        self._service.record_audit(
            actor.user_id,
            "register_algorithm",
            identity.OUTCOME_FAILURE,
            {"plugin_id": manifest.plugin_id, "reason": "administrator_required"},
        )
        raise ForbiddenError(
            "registering an algorithm puts code into the gateway's process, which an Administrator"
            " alone may do",
            details={"plugin_id": manifest.plugin_id, "reason": "administrator_required"},
        )

    def register_algorithm(
        self, actor: UserRecord, manifest: PluginManifest, plugin: AlgorithmBenchmarkPlugin
    ) -> AlgorithmSummary:
        """Register an algorithm while the platform runs. An Administrator's alone: it puts code
        into the gateway's process."""
        self.require_algorithm_registrar(actor, manifest)
        summary = self.algorithms.register(manifest, plugin)
        self._service.record_audit(
            actor.user_id,
            "register_algorithm",
            identity.OUTCOME_SUCCESS,
            {"plugin_id": manifest.plugin_id, "version": manifest.version},
        )
        return summary

    def _require_visible_inputs(self, actor: UserRecord, inputs: AlgorithmBenchmarkInput) -> None:
        """A benchmark may read only what its requester may read: a run or a venue of another
        user is not found."""
        if inputs.run_id is not None:
            self.visible_run(actor, inputs.run_id)
        if inputs.venue_id is not None and not self._twin_store.list_venues(
            venue_id=inputs.venue_id, **_as(actor)
        ):
            raise ResourceNotFoundError(
                f"venue venue_id={inputs.venue_id!r} is not registered",
                details={"venue_id": inputs.venue_id},
            )

    # -- the job pipeline's records and the Run Data Center ----------------------------------------

    def data_dictionary(self) -> DataDictionary:
        return DataDictionaryService().dictionary(self._service.capabilities())

    def pipeline_events(
        self,
        actor: UserRecord,
        *,
        job_id: str | None = None,
        run_id: str | None = None,
        trace_id: str | None = None,
    ) -> list[JobStageEvent]:
        return self._service.pipeline_events(actor, job_id=job_id, run_id=run_id, trace_id=trace_id)

    def export_pipeline_events(
        self,
        actor: UserRecord,
        fmt: str,
        *,
        job_id: str | None = None,
        run_id: str | None = None,
        trace_id: str | None = None,
    ) -> ExportDocument:
        records = self.pipeline_events(actor, job_id=job_id, run_id=run_id, trace_id=trace_id)
        named = {
            key: value
            for key, value in (("job_id", job_id), ("run_id", run_id), ("trace_id", trace_id))
            if value
        }
        return export_stage_events(records, fmt, filter=named)


def _as(actor: UserRecord) -> dict[str, Any]:
    return {"requester_user_id": actor.user_id, "is_admin": actor.is_admin}


def version_key(version: str) -> tuple[int, tuple[int, ...], str]:
    """``version`` as a sequence to compare by: its dot-separated numbers as numbers, so that
    ``1.10.0`` follows ``1.9.0``; a version that is not all numbers is kept after those, by its
    text, so that two versions of either kind can always be compared."""
    parts = version.split(".")
    if all(part.isdigit() for part in parts):
        return (0, tuple(int(part) for part in parts), "")
    return (1, (), version)


def newest_scene_of(summaries: Sequence[SceneBundleSummary]) -> str:
    """The id of the scene, among ``summaries`` of one venue, that names the venue's newest
    version; of two that name the same version, the one whose id comes first.

    A scene names its venue by version, and the store keeps a scene under a name for the content
    it was first stored with: a venue stored again under a new version ships its scene under a
    name of its own, and a store seeded before holds both. The one to open the venue with is the
    one that names the newest version, whichever was stored first.
    """
    newest = max(version_key(item.venue_version) for item in summaries)
    return min(item.bundle_id for item in summaries if version_key(item.venue_version) == newest)
