"""The gateway's twin use cases: the catalog, the sessions, a live edit and its recomputation.

:class:`TwinGateway` is what the ``/api/v1/twin/*`` routes do, as plain method calls over the
stores the gateway opened. Three rules run through all of it.

**Who sees what.** A user sees their own venues, scenes, sessions and snapshots, and the ones the
platform ships. Anything else — a record that belongs to another user, or that does not exist — is
not found for them (404): the answer never says whose it is. The gateway asks the twin store with
the requester's id and authority, and the store applies the rule; the gateway adds the rule where
the store cannot see it, as for a run, which belongs to a user's job.

**A scene is immutable once saved.** To save a scene that differs from one already in the library
is to save another scene: the gateway gives it an id of its own rather than let the library's copy
be replaced, whoever's it was.

**The ``Live Site`` is never changed.** The boundary of a site is in its venue and nowhere else.
Whatever would change a locked thing — a live edit, a scene saved with a locked station moved, a
new version of a venue with fewer locks — is refused with ``403 SITE_BOUNDARY_LOCKED``, and an
``Audit Record`` says who tried and what they tried to change.

A live edit is answered twice. At once, with an estimate (``wsim.twin.estimator``); and then by a
job that computes the edited scene exactly. :meth:`TwinGateway.recompute` queues that job, and
which kind of job it is follows ``wsim.twin.live``: an edit that changes nothing until its moment
lets the run continue from the checkpoint of the session's run that is nearest before the edit,
and an edit to the layout of the scene starts the run again from the beginning. The checkpoints a
run keeps, and what each job applied, are recorded on the job, so that the next edit finds them
after a restart as it does before one.
"""

from __future__ import annotations

import re
import secrets
import sqlite3
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from wsim.contracts import (
    ArtifactIntegrityError,
    EngineBackendKind,
    JobKind,
    JobRecord,
    RunManifest,
    ScheduledKnobCommit,
    SemanticValidationError,
    SiteBoundaryLockedError,
    TwinSceneBundle,
    TwinVenue,
    VenueKind,
    sha256_canonical,
)
from wsim.contracts.enums import KnobTargetLevel
from wsim.contracts.errors import ForbiddenError, ResourceNotFoundError
from wsim.contracts.gateway_api import (
    TerminologyProfileResponse,
    TwinSceneBundleResponse,
    TwinSceneBundleSummary,
    TwinSessionResponse,
    TwinSnapshotCreateRequest,
    TwinSnapshotListResponse,
    TwinSnapshotResponse,
    TwinVenueResponse,
    TwinVenueSummary,
)
from wsim.contracts.models import ControlKnobSpec
from wsim.contracts.twin import (
    SiteBoundaryConfig,
    TimelineAction,
    TwinFrozenModel,
    TwinLiveEditEstimateResponse,
    TwinLiveEditRequest,
    TwinRecomputeResponse,
    TwinSnapshot,
    TwinVenueRef,
)
from wsim.gateway import identity
from wsim.gateway.job_options import JobRunOptions
from wsim.scheduler.executor import CheckpointRef, ExecutedRun
from wsim.store.artifacts import OBJECTS_DIRNAME
from wsim.store.identity import UserRecord
from wsim.store.sqlite_store import SqliteArtifactStore
from wsim.store.twin_store import (
    GLTF_CATEGORY,
    TerminologyProfileRecord,
    TwinSessionRecord,
    TwinStore,
)
from wsim.twin.estimator import LiveEstimator
from wsim.twin.live import (
    EditApplied,
    KnobScheduleHook,
    apply_live_edit,
    is_runtime_edit,
    live_site_state,
    locked_violations,
    refuse_locked_scene,
    runtime_commits,
)
from wsim.twin.replay import TwinReplayService

__all__ = [
    "CHECKPOINT_EVERY_S",
    "TwinEstimateResponse",
    "TwinGateway",
    "TwinRestoreSiteResponse",
]

#: How much virtual time passes between the checkpoints a session's run keeps. The shorter it is,
#: the less a recomputation has to run again after an edit, and the more a run writes.
CHECKPOINT_EVERY_S = 1.0

#: The id of the venue of the High-Speed Heterogeneous Network preset.
HIGH_SPEED_VENUE_ID = "high-speed-hetero"

_NODE_ENABLED = "node.enabled"
_JAMMER_ENABLED = "jammer.enabled"


class TwinEstimateResponse(TwinFrozenModel):
    """The instant estimate of an edit, before anything is recomputed."""

    session_id: str
    edit_seq: int
    base_run_id: str
    edit_time_s: float
    engine_backend: EngineBackendKind
    is_estimate: Literal[True] = True
    """Always: nothing in this answer was computed by the ``Simulation Engine``."""
    provenance: str
    estimate: dict[str, Any] = {}


class TwinRestoreSiteResponse(TwinFrozenModel):
    """What restoring the ``Live Site`` of a session's scene did."""

    session_id: str
    restored_node_ids: tuple[str, ...] = ()
    factory_default_snapshot_sha256: str | None
    live_site_snapshot_sha256: str
    at_factory_default: bool
    """Whether the site's state now hashes to the venue's factory default."""
    changed: bool
    """Whether anything in the session's scene had to be put back."""


@dataclass
class _EditPlan:
    """How one edit is computed exactly: the scene it leaves, and where its run starts."""

    applied: EditApplied
    commits: tuple[ScheduledKnobCommit, ...]
    """The control knob commits that apply this edit's runtime changes at the edit's moment."""
    previous: JobRecord | None = None
    """The session's job that made the run the edit continues from, if a session job made it."""
    full_run_id: str | None = None
    """The run whose checkpoints this edit's run may start from."""
    pending: list[dict[str, Any]] = field(default_factory=list)
    """The runtime commits made since that run, each of which its checkpoints do not hold."""
    checkpoint: CheckpointRef | None = None
    resumed_from_s: float | None = None


class _SessionLocks:
    """One lock per session, for the steps of taking an edit that must not interleave."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.RLock] = {}

    @contextmanager
    def held(self, session_id: str) -> Iterator[None]:
        with self._guard:
            lock = self._locks.setdefault(session_id, threading.RLock())
        with lock:
            yield


class TwinGateway:
    """The twin use cases of the gateway over one service."""

    def __init__(self, service: Any) -> None:
        self._service = service
        self._store: SqliteArtifactStore = service.store
        self._twin: TwinStore = service.twin_store
        self._locks = _SessionLocks()
        self._estimators: dict[str, LiveEstimator] = {}
        self.replay = TwinReplayService(self._store)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self._store)!r})"

    # -- how the gateway asks, and what it writes down -------------------------------

    def _as(self, actor: UserRecord) -> dict[str, Any]:
        """How ``actor`` asks the twin store: by their id, with their authority."""
        return {"requester_user_id": actor.user_id, "is_admin": actor.is_admin}

    def _owner_for(self, actor: UserRecord) -> str | None:
        """Whom a record ``actor`` saves belongs to: themselves; the platform when an
        Administrator files it without a user."""
        return None if actor.is_admin else actor.user_id

    def _audit(
        self, actor: UserRecord, action: str, outcome: str, detail: Mapping[str, Any]
    ) -> None:
        self._service.record_audit(actor.user_id, action, outcome, dict(detail))

    def _locked_refusal(
        self, actor: UserRecord, action: str, venue: TwinVenue, found: Sequence[str]
    ) -> SiteBoundaryLockedError:
        """The refusal of a change to a ``Live Site``, written down before it is raised."""
        error = SiteBoundaryLockedError(
            "this would change what belongs to the venue's Live Site, which is read and never"
            f" changed: {'; '.join(found)}",
            details={
                "venue_id": venue.venue_id,
                "reason": "live_site_changed",
                "violations": list(found),
            },
        )
        self._audit(
            actor,
            action,
            identity.OUTCOME_FAILURE,
            {"venue_id": venue.venue_id, "violations": list(found), "reason": error.error_code},
        )
        return error

    # -- Twin Venues and their appearance models -----------------------------------------

    def list_venues(
        self, actor: UserRecord, *, venue_id: str | None = None, kind: VenueKind | None = None
    ) -> list[TwinVenueSummary]:
        return [
            TwinVenueSummary(
                venue_id=item.venue_id,
                version=item.version,
                name=item.name,
                kind=item.kind,
                sha256=item.sha256,
                owner_user_id=item.owner_user_id,
                created_at=item.created_at,
            )
            for item in self._twin.list_venues(venue_id=venue_id, kind=kind, **self._as(actor))
        ]

    def save_venue(self, actor: UserRecord, venue: TwinVenue) -> TwinVenueResponse:
        """Store a version of a ``Twin Venue``. A version already stored is never replaced (409).

        A venue id belongs to the platform or to the user who first stored a version under it:
        another user may not add a version under it, since that would make the id theirs to
        refuse (404 for another user's venue, 403 for the platform's).

        A new version of a venue does not make its ``Live Site`` smaller or other: every node and
        obstacle an earlier version with a site locks stays locked, and each locked obstacle stays
        exactly as it was, in position, size, turn, material and attenuation.
        """
        self._refuse_venue_that_is_not_actors(actor, venue.venue_id)
        earlier = self._venue_versions_with_a_site(venue.venue_id, actor)
        lost = [
            *_boundary_lost(venue, [version.site_boundary for version in earlier]),
            *_locked_obstacles_changed(venue, earlier),
        ]
        if lost:
            raise self._locked_refusal(actor, "save_venue", venue, lost)
        self._twin.save_venue(venue, self._owner_for(actor), **self._as(actor))
        return self.get_venue(actor, venue.venue_id, venue.version)

    def _refuse_venue_that_is_not_actors(self, actor: UserRecord, venue_id: str) -> None:
        """Refuse a new version under a venue id that is the platform's or another user's.

        An Administrator may add a version to any venue. Anyone else may add one only to a venue
        whose stored versions are all their own; a venue id nobody has used yet is theirs to
        start. The platform's venues are public knowledge and are refused as such (403); another
        user's venue id is not found (404), as anything else of theirs is.
        """
        if actor.is_admin:
            return
        stored = self._twin.list_venues(venue_id=venue_id)
        if not stored:
            return
        owners = {version.owner_user_id for version in stored}
        if owners == {actor.user_id}:
            return
        if None in owners:
            self._audit(
                actor,
                "save_venue",
                identity.OUTCOME_FAILURE,
                {"venue_id": venue_id, "reason": "platform_venue"},
            )
            raise ForbiddenError(
                f"venue {venue_id!r} belongs to the platform, and only an Administrator may add a"
                " version to it; store your own venue to change it",
                details={"venue_id": venue_id, "reason": "platform_venue"},
            )
        raise ResourceNotFoundError(
            f"venue venue_id={venue_id!r} is not registered",
            details={"venue_id": venue_id},
        )

    def _venue_versions_with_a_site(self, venue_id: str, actor: UserRecord) -> list[TwinVenue]:
        """The stored versions of a venue that have a ``Live Site``, as ``actor`` may see them.

        Only the platform's versions and the venue owner's own are among them: what another user
        stored under the same id — which the gateway no longer lets anyone do — is not a venue's
        baseline.
        """
        summaries = self._twin.list_venues(venue_id=venue_id, **self._as(actor))
        return [
            version
            for version in (
                self._twin.get_venue(venue_id, summary.version) for summary in summaries
            )
            if version.site_boundary.has_live_site
        ]

    def _baseline_venue_of(self, venue_id: str) -> TwinVenue | None:
        """The first version of a venue that has a ``Live Site``, read as the platform reads it.

        It is what the locked obstacles of every later version of the venue, and of every scene
        bound to one, are measured against.
        """
        with_sites = [
            summary
            for summary in self._twin.list_venues(venue_id=venue_id)
            if self._twin.get_venue(venue_id, summary.version).site_boundary.has_live_site
        ]
        if not with_sites:
            return None
        first = min(with_sites, key=lambda summary: (summary.created_at, summary.version))
        return self._twin.get_venue(venue_id, first.version)

    def _baseline_scene_of(self, venue_id: str) -> TwinSceneBundle | None:
        """The first scene stored for a venue, read as the platform reads it.

        It is what the locked nodes of every later scene for the venue are measured against,
        field by field. The scenes the platform ships for its venues are stored before any user
        can save one, so for those the baseline is the platform's; for a venue a user starts, it
        is the first scene they save.
        """
        summaries = self._twin.list_scene_bundles(venue_id=venue_id)
        if not summaries:
            return None
        first = min(summaries, key=lambda summary: (summary.created_at, summary.bundle_id))
        return self._twin.get_scene_bundle(first.bundle_id)

    def get_venue(self, actor: UserRecord, venue_id: str, version: str) -> TwinVenueResponse:
        record = self._twin.get_venue_record(venue_id, version, **self._as(actor))
        return TwinVenueResponse(
            venue=record.venue,
            sha256=record.sha256,
            owner_user_id=record.owner_user_id,
            created_at=record.created_at,
        )

    def put_gltf(self, data: bytes, filename: str) -> dict[str, Any]:
        """Store an imported glTF or GLB appearance model; return where and under what digest."""
        uri, sha256 = self._twin.put_gltf_asset(data, filename)
        return {"uri": uri, "sha256": sha256, "size_bytes": len(data)}

    def get_gltf(self, sha256: str) -> bytes:
        """The bytes of an appearance model, once they have been found to hash to ``sha256``."""
        prefix = f"{OBJECTS_DIRNAME}/{GLTF_CATEGORY}/{sha256[:2]}/{sha256}"
        for suffix in (".glb", ".gltf"):
            if (self._store.root / (prefix + suffix)).is_file():
                return self._twin.read_gltf_asset(prefix + suffix, sha256)
        raise ResourceNotFoundError(
            f"no glTF asset is stored with sha256 {sha256!r}", details={"sha256": sha256}
        )

    # -- The scene library and what the platform ships -----------------------------------

    def list_scenes(
        self, actor: UserRecord, *, venue_id: str | None = None, venue_version: str | None = None
    ) -> list[TwinSceneBundleSummary]:
        return [
            TwinSceneBundleSummary(
                bundle_id=item.bundle_id,
                name=item.name,
                venue_id=item.venue_id,
                venue_version=item.venue_version,
                sha256=item.sha256,
                owner_user_id=item.owner_user_id,
                created_at=item.created_at,
            )
            for item in self._twin.list_scene_bundles(
                venue_id=venue_id, venue_version=venue_version, **self._as(actor)
            )
        ]

    def save_scene(self, actor: UserRecord, bundle: TwinSceneBundle) -> TwinSceneBundleResponse:
        """Save a scene to the library.

        A scene that differs from one stored under the same ``bundle_id`` is saved under an id of
        its own — a scene of the library is kept and never replaced, whoever saved the first — and
        a scene the library already holds is returned as it is stored.
        """
        venue = self._twin.get_venue(bundle.venue.venue_id, bundle.venue.version, **self._as(actor))
        found = self._what_scene_does_to_live_site(venue, bundle)
        if found:
            raise self._locked_refusal(actor, "save_scene", venue, found)
        digest = sha256_canonical(bundle)
        kept = self._twin.find_scene_bundles_by_sha256(digest, **self._as(actor))
        if kept:
            return self.get_scene(actor, kept[0].bundle_id)
        saved = bundle
        try:
            self._twin.save_scene_bundle(saved, self._owner_for(actor), **self._as(actor))
        except ArtifactIntegrityError as error:
            if error.details.get("reason") != "immutable_scene_conflict":
                raise
            saved = bundle.model_copy(update={"bundle_id": _scene_id_of(bundle, actor)})
            self._twin.save_scene_bundle(saved, self._owner_for(actor), **self._as(actor))
        return self.get_scene(actor, saved.bundle_id)

    def get_scene(self, actor: UserRecord, bundle_id: str) -> TwinSceneBundleResponse:
        record = self._twin.get_scene_bundle_record(bundle_id, **self._as(actor))
        return TwinSceneBundleResponse(
            bundle=record.bundle,
            sha256=record.sha256,
            owner_user_id=record.owner_user_id,
            created_at=record.created_at,
        )

    def high_speed_preset(self, actor: UserRecord) -> TwinSceneBundleResponse:
        """The scene of the High-Speed Heterogeneous Network preset: twenty base stations and a
        thousand terminals over sixty seconds."""
        summaries = self._twin.list_scene_bundles(venue_id=HIGH_SPEED_VENUE_ID, **self._as(actor))
        if not summaries:
            raise ResourceNotFoundError(
                "the high-speed heterogeneous preset is not installed on this host",
                details={"venue_id": HIGH_SPEED_VENUE_ID},
            )
        return self.get_scene(actor, sorted(item.bundle_id for item in summaries)[0])

    # -- Terminology -----------------------------------------------------------------------

    def list_terminology(self, actor: UserRecord) -> list[TerminologyProfileResponse]:
        return [
            _profile_response(item)
            for item in self._twin.list_terminology_profiles(**self._as(actor))
        ]

    def save_terminology(self, actor: UserRecord, profile: Any) -> TerminologyProfileResponse:
        self._twin.save_terminology_profile(profile, self._owner_for(actor), **self._as(actor))
        return _profile_response(
            self._twin.get_terminology_profile_record(
                profile.profile_id, profile.version, **self._as(actor)
            )
        )

    def get_terminology(
        self, actor: UserRecord, profile_id: str, version: str
    ) -> TerminologyProfileResponse:
        return _profile_response(
            self._twin.get_terminology_profile_record(profile_id, version, **self._as(actor))
        )

    # -- Twin sessions -----------------------------------------------------------------------

    def create_session(
        self,
        actor: UserRecord,
        bundle: TwinSceneBundle,
        engine_backend: EngineBackendKind,
        window_ms: int,
    ) -> TwinSessionResponse:
        """Open a twin session on a scene, on the engine asked for.

        The scene is checked against the ``Live Site`` of its venue first. An ``Engine Backend``
        this host cannot run is refused here with :class:`~wsim.contracts.EngineUnavailableError`:
        a session that could never run is not opened.
        """
        self._require_backend(engine_backend)
        venue = self._twin.get_venue(bundle.venue.venue_id, bundle.venue.version, **self._as(actor))
        found = self._what_scene_does_to_live_site(venue, bundle)
        if found:
            raise self._locked_refusal(actor, "open_session", venue, found)
        record = self._twin.create_session(
            bundle,
            owner_user_id=actor.user_id,
            engine_backend=engine_backend,
            window_ms=window_ms,
            **self._as(actor),
        )
        self._audit(
            actor,
            "open_twin_session",
            identity.OUTCOME_SUCCESS,
            {
                "session_id": record.session_id,
                "venue_id": record.scene.venue.venue_id,
                "engine_backend": engine_backend.value,
            },
        )
        return _session_response(record, self._digest_of_venue(record.scene.venue))

    def get_session(self, actor: UserRecord, session_id: str) -> TwinSessionResponse:
        record = self._twin.get_session(session_id, **self._as(actor))
        return _session_response(record, self._digest_of_venue(record.scene.venue))

    def list_sessions(
        self, actor: UserRecord, *, venue_id: str | None = None, venue_version: str | None = None
    ) -> list[TwinSessionResponse]:
        return [
            _session_response(record, self._digest_of_venue(record.scene.venue))
            for record in (
                self._twin.get_session(item.session_id, **self._as(actor))
                for item in self._twin.list_sessions(
                    venue_id=venue_id, venue_version=venue_version, **self._as(actor)
                )
            )
        ]

    def _digest_of_venue(self, reference: TwinVenueRef) -> str:
        return self._twin.get_venue_record(reference.venue_id, reference.version).sha256

    def _require_backend(self, backend: EngineBackendKind) -> None:
        offered = {status.backend: status for status in self._service.engine_backends()}
        status = offered.get(backend)
        if status is None or not status.available:
            reason = status.reason if status is not None and status.reason else "unknown_backend"
            from wsim.contracts import EngineUnavailableError

            raise EngineUnavailableError(
                f"the {backend.value!r} engine cannot be run on this host: {reason}",
                details={"engine_backend": backend.value, "reason": reason},
            )

    def _session_to_change(self, actor: UserRecord, session_id: str) -> TwinSessionRecord:
        """The session ``actor`` may change: their own; the platform's only for an Administrator.

        A session that is another user's is not found to them, by the store's own rule.
        """
        record = self._twin.get_session(session_id, **self._as(actor))
        if not actor.is_admin and record.owner_user_id != actor.user_id:
            raise ForbiddenError(
                f"twin session {session_id!r} belongs to the platform, and only an Administrator"
                " may change it",
                details={"session_id": session_id, "reason": "platform_record"},
            )
        return record

    def _venue_of(self, actor: UserRecord, record: TwinSessionRecord) -> TwinVenue:
        reference = record.scene.venue
        return self._twin.get_venue(reference.venue_id, reference.version, **self._as(actor))

    def _estimator_of(self, session_id: str) -> LiveEstimator:
        """The one estimator of a session: it remembers the paths it traced from one edit to the
        next, and shares them with no other session."""
        with self._locks._guard:  # noqa: SLF001 - this gateway's own guard
            return self._estimators.setdefault(session_id, LiveEstimator())

    # -- snapshots of a session ----------------------------------------------------------------

    def list_snapshots(self, actor: UserRecord, session_id: str) -> TwinSnapshotListResponse:
        """The snapshots of a session the user may see, in virtual-time order."""
        return TwinSnapshotListResponse(
            snapshots=[
                TwinSnapshotResponse(snapshot=item.snapshot, created_at=item.created_at)
                for item in self._twin.list_snapshots(session_id, **self._as(actor))
            ]
        )

    def save_snapshot(
        self, actor: UserRecord, body: TwinSnapshotCreateRequest
    ) -> TwinSnapshotResponse:
        """Save the state of a session at one moment.

        Only the session's owner or an Administrator may save in it; a snapshot naming a run
        names one the store holds (404 otherwise). Saving the same snapshot again changes nothing.
        """
        self._session_to_change(actor, body.session_id)
        snapshot = TwinSnapshot(
            snapshot_id=f"snap-{secrets.token_hex(8)}",
            session_id=body.session_id,
            run_id=body.run_id,
            sim_time_s=body.sim_time_s,
            name=body.name,
            state=body.state,
        )
        saved = self._twin.save_snapshot(snapshot, **self._as(actor))
        self._audit(
            actor,
            "save_twin_snapshot",
            identity.OUTCOME_SUCCESS,
            {"session_id": body.session_id, "snapshot_id": saved.snapshot.snapshot_id},
        )
        return TwinSnapshotResponse(snapshot=saved.snapshot, created_at=saved.created_at)

    def get_snapshot(self, actor: UserRecord, snapshot_id: str) -> TwinSnapshotResponse:
        """One snapshot. A snapshot of another user's session is not found, as an unknown one is
        not."""
        record = self._twin.get_snapshot_record(snapshot_id, **self._as(actor))
        return TwinSnapshotResponse(snapshot=record.snapshot, created_at=record.created_at)

    def delete_snapshot(self, actor: UserRecord, snapshot_id: str) -> None:
        """Delete a snapshot of a session the user may change; the deletion is written down.

        The twin store never removes a snapshot by itself: a user removing one of their own is
        the one removal, made in one short transaction on the authoritative database.
        """
        record = self._twin.get_snapshot_record(snapshot_id, **self._as(actor))
        session = self._twin.get_session(record.snapshot.session_id, **self._as(actor))
        if not actor.is_admin and session.owner_user_id != actor.user_id:
            raise ResourceNotFoundError(
                f"twin snapshot snapshot_id={snapshot_id!r} is not registered",
                details={"snapshot_id": snapshot_id},
            )
        connection = sqlite3.connect(self._store.db_path, timeout=30.0)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM twin_snapshots WHERE snapshot_id=?", (snapshot_id,))
            connection.commit()
        finally:
            connection.close()
        self._audit(
            actor,
            "delete_twin_snapshot",
            identity.OUTCOME_SUCCESS,
            {
                "snapshot_id": snapshot_id,
                "session_id": session.session_id,
                "name": record.snapshot.name,
            },
        )

    # -- a live edit: estimated at once, recomputed exactly --------------------------------------

    def estimate(
        self, actor: UserRecord, session_id: str, edit: TwinLiveEditRequest
    ) -> TwinEstimateResponse:
        """The instant estimate of an edit: what changes the moment it is made, without a run.

        Nothing is stored and no job is made. An edit that would change a locked thing of the
        venue's ``Live Site`` is refused here exactly as it is when it is recomputed.
        """
        record = self._session_to_change(actor, session_id)
        venue = self._venue_of(actor, record)
        self._refuse_locked_edit(actor, "estimate", venue, record.scene, edit)
        applied = _apply(record.scene, venue, edit)
        estimate = self._estimate_of(record, applied, edit.edit_time_s)
        return TwinEstimateResponse(
            session_id=session_id,
            edit_seq=edit.edit_seq,
            base_run_id=edit.base_run_id,
            edit_time_s=edit.edit_time_s,
            engine_backend=record.engine_backend,
            provenance=str(estimate["provenance"]),
            estimate=estimate,
        )

    def recompute(
        self, actor: UserRecord, session_id: str, edit: TwinLiveEditRequest
    ) -> TwinLiveEditEstimateResponse:
        """Take an edit: estimate it at once, and queue its exact recomputation.

        The edit is taken once its number is greater than the newest the session has taken — an
        edit that a later one superseded is refused (422) and cancels nothing. The recomputations
        of the edits it supersedes, those still pending or running, are cancelled together; the
        session's scene takes the edit; and one job is queued. Its answer names that job, the jobs
        it superseded, and the moment of the run from which the recomputation goes on.
        """
        with self._locks.held(session_id):
            record = self._session_to_change(actor, session_id)
            venue = self._venue_of(actor, record)
            if record.latest_edit_seq is not None and edit.edit_seq <= record.latest_edit_seq:
                raise SemanticValidationError(
                    f"edit {edit.edit_seq} of twin session {session_id!r} was superseded: the"
                    f" session has already accepted edit {record.latest_edit_seq}",
                    details={
                        "session_id": session_id,
                        "latest_edit_seq": record.latest_edit_seq,
                        "offered_edit_seq": edit.edit_seq,
                        "reason": "superseded_edit",
                    },
                )
            self._refuse_locked_edit(actor, "recompute", venue, record.scene, edit)
            self._require_edit_engine(record, edit)
            self._require_base_of_session(actor, record, edit.base_run_id)
            plan = self._venue_of_edit(actor, record, self._plan_of(record, venue, edit))
            # Everything that can be refused is refused before anything is changed. The scene the
            # edit leaves is held to the venue's Live Site as a whole scene is, and a run that
            # starts from the beginning is compiled here, as the job will compile it, for the
            # engine the session runs on. (A run that continues from a checkpoint runs a plan the
            # store already holds.)
            found = self._what_scene_does_to_live_site(plan.applied.venue, plan.applied.scene)
            if found:
                raise self._locked_refusal(actor, "recompute", plan.applied.venue, found)
            if plan.checkpoint is None:
                self._require_compilable(plan.applied.scene.scenario, record.engine_backend)
            superseded = self._store.cancel_superseded_session_jobs(session_id, edit.edit_seq)
            if plan.applied.venue_changed:
                self.save_venue(actor, plan.applied.venue)
                # From here the scene names the new version by the digest the store keeps it
                # under: an edited scene carries a placeholder until the version is stored.
                plan = replace(
                    plan,
                    applied=EditApplied(
                        plan.applied.scene.model_copy(
                            update={
                                "venue": plan.applied.scene.venue.model_copy(
                                    update={"sha256": sha256_canonical(plan.applied.venue)}
                                )
                            }
                        ),
                        plan.applied.venue,
                        True,
                    ),
                )
            estimate = self._estimate_of(record, plan.applied, edit.edit_time_s)
            job = self._submit(record, plan, edit, actor)
            self._twin.update_session(
                session_id,
                scene=plan.applied.scene,
                latest_edit_seq=edit.edit_seq,
                **self._as(actor),
            )
        self._audit(
            actor,
            "recompute_twin_session",
            identity.OUTCOME_SUCCESS,
            {
                "session_id": session_id,
                "edit_seq": edit.edit_seq,
                "job_id": job.job_id,
                "superseded_job_ids": [item.job_id for item in superseded],
                "resumed_from_s": plan.resumed_from_s,
            },
        )
        return TwinLiveEditEstimateResponse(
            session_id=session_id,
            edit_seq=edit.edit_seq,
            job_id=job.job_id,
            superseded_job_ids=tuple(item.job_id for item in superseded),
            resumed_from_s=plan.resumed_from_s,
            estimate=estimate,
        )

    def recompute_status(
        self, actor: UserRecord, session_id: str, edit_seq: int | None = None
    ) -> TwinRecomputeResponse:
        """How the exact recomputation of one edit of a session stands, or stood.

        ``edit_seq`` names the edit; the newest is meant when none is named. An edit the session
        never took is not found (404).
        """
        record = self._twin.get_session(session_id, **self._as(actor))
        wanted = edit_seq if edit_seq is not None else record.latest_edit_seq
        if wanted is None:
            raise ResourceNotFoundError(
                f"twin session {session_id!r} has taken no edit", details={"session_id": session_id}
            )
        jobs = [job for job in self._jobs_of_session(session_id, actor) if job.edit_seq == wanted]
        if not jobs:
            raise ResourceNotFoundError(
                f"twin session {session_id!r} has taken no edit {wanted}",
                details={"session_id": session_id, "edit_seq": wanted},
            )
        job = jobs[-1]
        result = job.result
        run_id = result.get("run_id")
        return TwinRecomputeResponse(
            session_id=session_id,
            edit_seq=wanted,
            job_id=job.job_id,
            status=job.status,
            run_id=run_id if isinstance(run_id, str) else None,
            base_run_id=record.base_run_id if record.base_run_id else None,
            resumed_from_s=result.get("resumed_from_s"),
            error_code=job.error_code,
            error_message=str((result.get("error") or {}).get("message", "")),
        )

    def _jobs_of_session(self, session_id: str, actor: UserRecord) -> list[JobRecord]:
        """A session's jobs that ``actor`` may read: an Administrator's every one, a user's their
        own."""
        return self._store.session_jobs(
            session_id, submitted_by_user_id=None if actor.is_admin else actor.user_id
        )

    def run_session(self, actor: UserRecord, session_id: str) -> JobRecord:
        """Compute the session's scene exactly from the beginning: the run an edit then continues.

        The run keeps a checkpoint every :data:`CHECKPOINT_EVERY_S` of virtual time, and applies
        the timed switches of the scene's timeline at their moments.
        """
        with self._locks.held(session_id):
            record = self._session_to_change(actor, session_id)
            plan = _EditPlan(
                applied=EditApplied(record.scene, self._venue_of(actor, record), False),
                commits=(),
            )
            job = self._submit(record, plan, None, actor, base=True)
        self._audit(
            actor,
            "run_twin_session",
            identity.OUTCOME_SUCCESS,
            {"session_id": session_id, "job_id": job.job_id},
        )
        return job

    def restore_site(self, actor: UserRecord, session_id: str) -> TwinRestoreSiteResponse:
        """Put the ``Live Site`` of a session's scene back as the venue's factory default has it.

        What belongs to the site is never changed through the gateway, so there is normally
        nothing to put back; the state of the site is checked against the venue's factory default
        all the same, and the answer says whether it matches. A scene in which a locked station
        was moved, re-powered or switched off by some other hand is set right from the scene the
        platform ships for that venue, and the timed actions and faults aimed at its stations are
        dropped.
        """
        record = self._session_to_change(actor, session_id)
        venue = self._venue_of(actor, record)
        boundary = venue.site_boundary
        if not boundary.has_live_site:
            raise SemanticValidationError(
                f"venue {venue.venue_id!r} has no Live Site to restore",
                details={"venue_id": venue.venue_id, "reason": "no_live_site"},
            )
        scene = record.scene
        factory_scene = self._factory_scene_of(actor, venue)
        restored = (
            _restore_locked(scene, venue, factory_scene) if factory_scene is not None else scene
        )
        # The digest names the venue as its first version with a site names it: the factory
        # default was taken over that document, whatever version the session's scene is bound to.
        state = live_site_state(self._baseline_venue_of(venue.venue_id) or venue, restored)
        digest = sha256_canonical(state)
        factory = boundary.factory_default_snapshot_sha256
        at_default = factory is None or digest == factory
        changed = restored != scene
        if changed:
            self._twin.update_session(session_id, scene=restored, **self._as(actor))
        self._audit(
            actor,
            "restore_live_site",
            identity.OUTCOME_SUCCESS,
            {"session_id": session_id, "changed": changed, "at_factory_default": at_default},
        )
        return TwinRestoreSiteResponse(
            session_id=session_id,
            restored_node_ids=tuple(boundary.locked_node_ids),
            factory_default_snapshot_sha256=factory,
            live_site_snapshot_sha256=digest,
            at_factory_default=at_default,
            changed=changed,
        )

    def _factory_scene_of(self, actor: UserRecord, venue: TwinVenue) -> TwinSceneBundle | None:
        """A scene the platform ships for ``venue``, whose locked stations are as the site left
        them; ``None`` when the platform ships none."""
        shipped = [
            item
            for item in self._twin.list_scene_bundles(
                venue_id=venue.venue_id, venue_version=venue.version
            )
            if item.owner_user_id is None
        ]
        return (
            self._twin.get_scene_bundle(sorted(item.bundle_id for item in shipped)[0])
            if shipped
            else None
        )

    def _what_scene_does_to_live_site(
        self, venue: TwinVenue, scene: TwinSceneBundle
    ) -> tuple[str, ...]:
        """What a scene as a whole does to its venue's ``Live Site``, measured against the venue's
        baseline: the first scene stored for the venue and the venue's first version with a site."""
        return refuse_locked_scene(
            venue,
            scene,
            baseline_scene=self._baseline_scene_of(venue.venue_id),
            baseline_venue=self._baseline_venue_of(venue.venue_id),
        )

    def _refuse_locked_edit(
        self,
        actor: UserRecord,
        action: str,
        venue: TwinVenue,
        scene: TwinSceneBundle,
        edit: TwinLiveEditRequest,
    ) -> None:
        found = locked_violations(venue.site_boundary, edit.delta_patch, scene, venue)
        if found:
            raise self._locked_refusal(actor, action, venue, found)

    def _require_base_of_session(
        self, actor: UserRecord, record: TwinSessionRecord, base_run_id: str
    ) -> None:
        """``base_run_id`` must be a run ``actor`` may read, and one this session made or shows."""
        if not identity.run_visible_to(self._store, actor, base_run_id):
            raise ResourceNotFoundError(
                f"run run_id={base_run_id!r} is not registered", details={"run_id": base_run_id}
            )
        if base_run_id == record.base_run_id:
            return
        if self._store.session_job_of_run(record.session_id, base_run_id) is None:
            raise SemanticValidationError(
                f"run {base_run_id!r} was not made in this twin session: an edit continues a run of"
                " the session it is made in",
                details={
                    "session_id": record.session_id,
                    "run_id": base_run_id,
                    "reason": "base_run_not_of_session",
                },
            )

    def _require_edit_engine(self, record: TwinSessionRecord, edit: TwinLiveEditRequest) -> None:
        """Hold an edit to the engine it names, and that engine to what the host can run.

        The engine an edit asks for is never set aside for another: one this host cannot run is
        refused with :class:`~wsim.contracts.EngineUnavailableError` (503) — the Python engine
        does not run the edit in its place — and an engine other than the session's is refused
        (422), since an edit continues a session on the session's engine.
        """
        self._require_backend(edit.engine_backend)
        if edit.engine_backend is not record.engine_backend:
            raise SemanticValidationError(
                f"the edit asks for the {edit.engine_backend.value!r} engine, but the session runs"
                f" on {record.engine_backend.value!r}: an edit continues a session on the"
                " session's engine",
                details={
                    "session_id": record.session_id,
                    "requested": edit.engine_backend.value,
                    "session": record.engine_backend.value,
                    "reason": "engine_backend_mismatch",
                },
            )

    def _venue_of_edit(
        self, actor: UserRecord, record: TwinSessionRecord, plan: _EditPlan
    ) -> _EditPlan:
        """The plan of an edit that changes the venue, with the venue the change is made in.

        A user's edit of a venue the platform ships is made in a copy of the venue that is the
        user's own: what everyone is shown stays as the platform has it, and the user is not
        stopped from editing it. The copy keeps the site's boundary, and its factory digest is
        taken again over the copy, since that digest names the venue. An Administrator's edit, or
        one to a venue the user already owns, stays in the venue itself.
        """
        applied = plan.applied
        if not applied.venue_changed:
            return plan
        reference = record.scene.venue
        owner = self._twin.get_venue_record(reference.venue_id, reference.version).owner_user_id
        if actor.is_admin or owner == actor.user_id:
            return plan
        source = applied.venue
        copy_id = _copy_venue_id(source.venue_id, actor)
        version = source.version
        taken = {item.version for item in self._twin.list_venues(venue_id=copy_id)}
        suffix = 0
        while version in taken:
            suffix += 1
            version = f"{source.version}-{suffix}"
        copy = source.model_copy(update={"venue_id": copy_id, "version": version})
        if source.site_boundary.factory_default_snapshot_sha256 is not None:
            copy = copy.model_copy(
                update={
                    "site_boundary": copy.site_boundary.model_copy(
                        update={
                            "factory_default_snapshot_sha256": sha256_canonical(
                                live_site_state(copy, applied.scene)
                            )
                        }
                    )
                }
            )
        scene = applied.scene.model_copy(
            update={"venue": applied.scene.venue.model_copy(update={"venue_id": copy_id})}
        )
        return replace(plan, applied=EditApplied(scene, copy, True))

    def _require_compilable(self, scenario: Any, backend: EngineBackendKind) -> None:
        """Refuse a scene the host cannot compile for ``backend``, before anything is changed.

        The two backends do not offer the same primitives, so the scene is compiled for the
        engine the session runs on: one the Python engine runs may be refused by the containerized
        engine.
        """
        from wsim.contracts import ValidateRequest
        from wsim.scheduler import error_from_envelope

        answer = self._service.validate(
            ValidateRequest(scenario=scenario, no_cache=False), engine_backend=backend
        )
        if not answer.valid:
            assert answer.error is not None
            raise error_from_envelope(answer.error)

    def _show_run_of(self, session_id: str, run_id: str) -> None:
        """Make a finished job's run the one its session shows, while that job is the newest.

        Only the recomputation of the session's newest edit moves the session forward: an earlier
        edit's job that ended just as a later edit was taken leaves the session alone.
        """
        with self._locks.held(session_id):
            job = self._store.session_job_of_run(session_id, run_id)
            if job is None:
                return
            record = self._twin.get_session(session_id)
            if job.edit_seq != record.latest_edit_seq:
                return
            self._twin.update_session(session_id, base_run_id=run_id)

    def _estimate_of(
        self, record: TwinSessionRecord, applied: EditApplied, at_s: float
    ) -> dict[str, Any]:
        return self._estimator_of(record.session_id).estimate(
            applied.scene,
            applied.venue.obstacles,
            at_s=at_s,
            engine_backend=record.engine_backend.value,
        )

    def _free_venue_version(self, venue: TwinVenue) -> str:
        """A name for the version after ``venue`` that the store does not hold yet."""
        base = _next_version_named(venue)
        taken = {item.version for item in self._twin.list_venues(venue_id=venue.venue_id)}
        candidate, suffix = base, 0
        while candidate in taken:
            suffix += 1
            candidate = f"{base}-{suffix}"
        return candidate

    def _plan_of(
        self, record: TwinSessionRecord, venue: TwinVenue, edit: TwinLiveEditRequest
    ) -> _EditPlan:
        """Write the edit into the scene, and decide from where its run starts.

        Every patch of the edit must change nothing until its moment for the run to continue from
        a checkpoint. It then continues from the latest checkpoint, of the session's full run, that
        was taken no later than the earliest change that the checkpoints do not hold — this edit,
        or any runtime edit or timed switch made since that run was made.
        """
        scene = record.scene
        applied = apply_live_edit(
            scene,
            venue,
            edit.delta_patch,
            edit_seq=edit.edit_seq,
            edit_time_s=edit.edit_time_s,
            next_venue_version=self._free_venue_version,
        )
        commits = runtime_commits(
            scene.scenario,
            edit.delta_patch,
            edit_time_s=edit.edit_time_s,
            edit_seq=edit.edit_seq,
            capability=self._service.capabilities(),
        )
        plan = _EditPlan(applied=applied, commits=commits)
        if not all(is_runtime_edit(patch) for patch in edit.delta_patch):
            return plan
        previous = self._store.session_job_of_run(record.session_id, edit.base_run_id)
        if previous is None:
            return plan  # the run edited was not made by this session: nothing to continue from
        plan.previous = previous
        full_id = previous.result.get("full_run_id") or (
            previous.target_ref_id if previous.result.get("checkpoints") else None
        )
        full = self._store.session_job_of_run(record.session_id, str(full_id)) if full_id else None
        if full is None or not full.result.get("checkpoints"):
            return plan
        # A switch is also a timed action of the scene from this edit on, and the run applies it
        # as one; only a change that no action of the timeline stands for is kept as pending.
        switched = {
            (action.at_s, action.target_id)
            for action in applied.scene.timeline_actions
            if action.action_id.startswith(f"edit-{edit.edit_seq}-")
        }
        pending = [
            *previous.result.get("pending_commits", []),
            *(
                _commit_as_data(item)
                for item in commits
                if (item.apply_at_s, item.target_id.removeprefix("node:")) not in switched
            ),
        ]
        known = set(full.result.get("timeline_action_ids", []))
        switches_since = [
            action for action in applied.scene.timeline_actions if action.action_id not in known
        ]
        bound = min(
            [
                edit.edit_time_s,
                *[float(item["apply_at_s"]) for item in pending],
                *[action.at_s for action in switches_since],
            ]
        )
        eligible = [
            CheckpointRef(float(item["sim_time_s"]), str(item["uri"]), str(item["sha256"]))
            for item in full.result["checkpoints"]
            if float(item["sim_time_s"]) <= bound + 1e-9
        ]
        if not eligible:
            return plan
        plan.full_run_id = str(full_id)
        plan.pending = pending
        plan.checkpoint = eligible[-1]
        plan.resumed_from_s = eligible[-1].sim_time_s
        return plan

    def _submit(
        self,
        record: TwinSessionRecord,
        plan: _EditPlan,
        edit: TwinLiveEditRequest | None,
        actor: UserRecord,
        *,
        base: bool = False,
    ) -> JobRecord:
        """Queue the one job that computes the session's scene exactly."""
        from wsim.contracts import JobSubmitRequest

        resumed = plan.checkpoint is not None
        if resumed:
            assert plan.full_run_id is not None
            plan_digest = self._store.get_run_manifest(plan.full_run_id).build_plan_digest
            scenario = self._store.get_build_plan(plan_digest).expanded_scenario
        else:
            scenario = plan.applied.scene.scenario
        capability = self._service.capabilities()
        schedule = _distinct(
            [ScheduledKnobCommit.model_validate(item) for item in plan.pending]
            + _timeline_commits(plan.applied.scene, capability, after_s=plan.resumed_from_s)
        )
        session_id = record.session_id
        venue = plan.applied.scene.venue
        full_id = plan.full_run_id

        def result_of(run: ExecutedRun) -> dict[str, Any]:
            return {
                "resumed_from_s": run.resumed_from_s,
                "full_run_id": full_id if resumed else run.manifest.run_id,
                "pending_commits": list(plan.pending),
                "timeline_action_ids": [
                    action.action_id for action in plan.applied.scene.timeline_actions
                ],
                "checkpoints": [
                    {"sim_time_s": item.sim_time_s, "uri": item.uri, "sha256": item.sha256}
                    for item in run.checkpoints
                ],
            }

        def after_success(manifest: RunManifest) -> None:
            self._show_run_of(session_id, manifest.run_id)

        options = JobRunOptions(
            session_id=session_id,
            edit_seq=edit.edit_seq if edit is not None else None,
            api_path=(
                f"/api/v1/twin/sessions/{session_id}/recompute"
                if edit is not None
                else f"/api/v1/twin/sessions/{session_id}/run"
            ),
            venue_ref=f"{venue.venue_id}@{venue.version}",
            window_ms=record.window_ms,
            parent_run_id=plan.full_run_id if resumed else None,
            checkpoint=plan.checkpoint,
            checkpoints_every_s=None if resumed else CHECKPOINT_EVERY_S,
            extra_hook=KnobScheduleHook(schedule) if schedule else None,
            cancellable=edit is not None,
            result_of=result_of,
            after_success=after_success,
        )
        response = self._service.submit_job(
            JobSubmitRequest(
                job_kind=JobKind.SINGLE_RUN,
                submitted_host="twin-gateway" if base else "twin-gateway",
                scenario=scenario,
                engine_backend=record.engine_backend,
                venue_ref=f"{venue.venue_id}@{venue.version}",
                window_ms=record.window_ms,
            ),
            f"twin-edit:{session_id}:{edit.edit_seq}"
            if edit is not None
            else f"twin-run:{session_id}:{secrets.token_hex(8)}",
            actor=actor,
            job_options=options,
        )
        return self._store.get_job(response.job_id)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _apply(scene: TwinSceneBundle, venue: TwinVenue, edit: TwinLiveEditRequest) -> EditApplied:
    """The scene and the venue with an edit written into them, nothing stored."""
    return apply_live_edit(
        scene,
        venue,
        edit.delta_patch,
        edit_seq=edit.edit_seq,
        edit_time_s=edit.edit_time_s,
        next_venue_version=_next_version_named,
    )


def _next_version_named(venue: TwinVenue) -> str:
    """A version for the next one after ``venue``: the patch number raised, with a suffix that
    keeps it apart should that name already be taken."""
    parts = venue.version.split(".")
    if len(parts) == 3 and parts[2].isdigit():
        return f"{parts[0]}.{parts[1]}.{int(parts[2]) + 1}"
    return f"{venue.version}+1"


def _session_response(record: TwinSessionRecord, venue_sha256: str) -> TwinSessionResponse:
    reference = record.scene.venue
    return TwinSessionResponse(
        session_id=record.session_id,
        owner_user_id=record.owner_user_id,
        engine_backend=record.engine_backend,
        window_ms=record.window_ms,
        venue=TwinVenueRef(
            venue_id=reference.venue_id, version=reference.version, sha256=venue_sha256
        ),
        latest_edit_seq=record.latest_edit_seq,
        base_run_id=record.base_run_id,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _profile_response(record: TerminologyProfileRecord) -> TerminologyProfileResponse:
    return TerminologyProfileResponse(
        profile=record.profile,
        sha256=record.sha256,
        owner_user_id=record.owner_user_id,
        created_at=record.created_at,
    )


def _boundary_lost(venue: TwinVenue, earlier: Sequence[SiteBoundaryConfig]) -> list[str]:
    """What a new version of ``venue`` no longer locks, or has changed, of an earlier ``Live
    Site``.

    Besides the locks themselves, two things of the site are not a version's to change: the
    digest of its factory default — which is what every scene bound to the venue is measured
    against — and its boundary statement, which is part of the document that digest is taken
    over. A version that dropped or replaced either would leave the site unchecked.
    """
    boundary = venue.site_boundary
    lost: list[str] = []
    for old in earlier:
        if not boundary.has_live_site:
            lost.append("the Live Site of the earlier version is not marked")
            continue
        lost.extend(
            f"node {node_id!r} is no longer locked"
            for node_id in old.locked_node_ids
            if node_id not in boundary.locked_node_ids
        )
        lost.extend(
            f"obstacle {item!r} is no longer locked"
            for item in old.locked_obstacle_ids
            if item not in boundary.locked_obstacle_ids
        )
        if (
            old.factory_default_snapshot_sha256 is not None
            and boundary.factory_default_snapshot_sha256 != old.factory_default_snapshot_sha256
        ):
            lost.append("the digest of the Live Site's factory default is changed")
        if old.boundary_statement != boundary.boundary_statement:
            lost.append("the boundary statement of the Live Site is changed")
    return list(dict.fromkeys(lost))


def _locked_obstacles_changed(venue: TwinVenue, earlier: Sequence[TwinVenue]) -> list[str]:
    """The locked obstacles of ``venue`` that are not as an earlier version with a site has them.

    A locked obstacle is the site's own body: its position, size, turn, footprint, material and
    attenuation are not a user's to change, in any version of the venue.
    """
    found: list[str] = []
    for version in earlier:
        was = {obstacle.obstacle_id: obstacle for obstacle in version.obstacles}
        is_now = {obstacle.obstacle_id: obstacle for obstacle in venue.obstacles}
        for obstacle_id in version.site_boundary.locked_obstacle_ids:
            if obstacle_id not in was or obstacle_id not in is_now:
                continue  # a version that no longer locks it, or lacks it, is refused elsewhere
            before = was[obstacle_id].model_dump(mode="json")
            after = is_now[obstacle_id].model_dump(mode="json")
            changed = [key for key in sorted(before) if before[key] != after[key]]
            if changed:
                found.append(
                    f"obstacle {obstacle_id!r} is not as the venue's Live Site has it:"
                    f" {', '.join(changed)} differ"
                )
    return list(dict.fromkeys(found))


def _copy_venue_id(venue_id: str, actor: UserRecord) -> str:
    """The id of a user's copy of a venue: the venue's own id and who holds the copy."""
    return f"{venue_id}--{sha256_canonical({'copy_of': venue_id, 'for': actor.user_id})[:10]}"


def _scene_id_of(bundle: TwinSceneBundle, actor: UserRecord) -> str:
    """An id of its own for a scene that differs from one stored under its id: the id it was
    given, the digest of its content, and whose copy it is."""
    digest = sha256_canonical({"content": sha256_canonical(bundle), "owner": actor.user_id})
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", bundle.bundle_id).strip("-")[:48] or "scene"
    return f"{stem}-{digest[:12]}"


def _commit_as_data(commit: ScheduledKnobCommit) -> dict[str, Any]:
    return commit.model_dump(mode="json")


def _distinct(commits: list[ScheduledKnobCommit]) -> list[ScheduledKnobCommit]:
    """The commits with those repeated — the same knob, to the same target, at the same instant,
    with the same value — kept once."""
    seen: set[tuple[float, str, str, str]] = set()
    kept: list[ScheduledKnobCommit] = []
    for commit in commits:
        key = (commit.apply_at_s, commit.target_id, commit.knob_id, repr(commit.value))
        if key in seen:
            continue
        seen.add(key)
        kept.append(commit)
    return kept


def _timeline_commits(
    scene: TwinSceneBundle, capability: Any, *, after_s: float | None
) -> list[ScheduledKnobCommit]:
    """The timed switches of a scene's timeline as control knob commits at their moments.

    A ``station_switch`` sets a node's ``node.enabled``; an ``interference`` action that names a
    jammer of the scenario sets that jammer's ``jammer.enabled``. One that names none — the
    injection of interference at a node with no jammer — has no knob to turn and is not applied.
    """
    knobs: dict[str, ControlKnobSpec] = {knob.knob_id: knob for knob in capability.knobs}
    commits: list[ScheduledKnobCommit] = []
    for action in sorted(scene.timeline_actions, key=lambda item: (item.at_s, item.action_id)):
        if after_s is not None and action.at_s <= after_s + 1e-9:
            continue
        commit = _switch_commit(action, scene, knobs)
        if commit is not None:
            commits.append(commit)
    return commits


def _switch_commit(
    action: TimelineAction, scene: TwinSceneBundle, knobs: Mapping[str, ControlKnobSpec]
) -> ScheduledKnobCommit | None:
    scenario = scene.scenario
    on = bool(action.params.get("on", True))
    if action.kind == "station_switch" and action.target_id in scenario.nodes:
        spec = knobs.get(_NODE_ENABLED)
        if spec is None:
            return None
        target = f"node:{action.target_id}"
    elif (
        action.kind == "interference"
        and str(action.params.get("jammer_id", "")) in scenario.jammers
    ):
        spec = knobs.get(_JAMMER_ENABLED)
        if spec is None:
            return None
        jammer = scenario.jammers[str(action.params["jammer_id"])]
        target = f"iface:{jammer.node_id}:{jammer.interface_id}"
        if spec.target_level is KnobTargetLevel.NODE:
            target = f"node:{jammer.node_id}"
    else:
        return None
    return ScheduledKnobCommit(
        apply_at_s=action.at_s,
        target_id=target,
        knob_id=spec.knob_id,
        value=on,
        apply_boundary=spec.apply_boundary,
        dirty_graphs=spec.dirty_graphs,
        source_instance_id=f"timeline-{action.action_id}",
    )


def _restore_locked(
    scene: TwinSceneBundle, venue: TwinVenue, factory_scene: TwinSceneBundle
) -> TwinSceneBundle:
    """A session's scene with its ``Live Site`` put back as the platform's scene of the venue has
    it: each locked station as it stands there, and no timed action or fault aimed at one."""
    locked = set(venue.site_boundary.locked_node_ids)
    data = scene.model_dump(mode="python")
    factory = factory_scene.scenario
    for node_id in locked:
        if node_id in factory.nodes and node_id in data["scenario"]["nodes"]:
            data["scenario"]["nodes"][node_id] = factory.nodes[node_id].model_dump(mode="python")
            profile_id = factory.nodes[node_id].profile_id
            data["scenario"]["node_profiles"][profile_id] = factory.node_profiles[
                profile_id
            ].model_dump(mode="python")
            data["scenario"]["nodes"][node_id]["profile_id"] = profile_id
    from wsim.compiler import expand_control_scope

    for fault_id, fault in scene.scenario.faults.items():
        if (
            fault.rule.type == "fault.node_outage.v1"
            and set(expand_control_scope(fault.target_scope, scene.scenario)) & locked
        ):
            data["scenario"]["faults"].pop(fault_id, None)
    data["timeline_actions"] = [
        action for action in data["timeline_actions"] if action["target_id"] not in locked
    ]
    return TwinSceneBundle.model_validate(data)
