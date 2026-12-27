"""The Digital Twin's part of the authoritative store: Twin Venues, scenes, sessions, snapshots,
terminology profiles and glTF assets.

The twin tables live in the authoritative database beside the twelve tables that came before
them (``wsim/contracts/db_schema.sql``), and the bytes of a glTF asset live in the same
content-addressed object files as every other artifact. :class:`TwinStore` is opened over an
existing :class:`~wsim.store.sqlite_store.SqliteArtifactStore`: it keeps its own connection to
that store's database file, opened with the same semantics — foreign keys enforced, every
write one ``BEGIN IMMEDIATE`` transaction, a busy writer waited for — and writes the store's
objects only through the store's own methods. It follows the store's discipline:

Catalog entities are immutable versions
    A venue, a scene of the scene library and a terminology profile are each kept once per
    key and once per content. Saving the same content again is an idempotent no-op that
    returns the digest already stored; the same key with other content raises
    :class:`ArtifactIntegrityError` (409), and nothing is overwritten.
Integrity is checked on read
    A record that no longer reads as its model is an :class:`ArtifactIntegrityError`, never
    a half-read document.
The boundary of a ``Live Site`` is read from the venue, never from a scene
    A scene is stored, and a session is opened or changed, only after the venue version it
    names has been loaded from the store and found to be the one the scene names by digest,
    and after every node that venue locks has been found among the scene's nodes.
A record belongs to one user, or to the platform
    A user sees their own records and the platform's (those with no owner) and is answered
    ``ResourceNotFoundError`` for any other; an administrator sees everything. What an
    ordinary user saves belongs to that user, so nothing is published to everyone or filed
    under another user by mistake.

The store is safe to share between threads of one process and between processes.
"""

from __future__ import annotations

import contextlib
import json
import math
import secrets
import sqlite3
import struct
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any, Concatenate, NamedTuple, NoReturn

from pydantic import BaseModel, ValidationError

from wsim.contracts import (
    DB_SCHEMA_PATH,
    ArtifactIntegrityError,
    EngineBackendKind,
    ForbiddenError,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
    SiteBoundaryConfig,
    TerminologyProfile,
    TwinSceneBundle,
    TwinSnapshot,
    TwinVenue,
    VenueKind,
    WsimError,
    canonical_json_bytes,
    sha256_canonical,
)
from wsim.contracts.models import FrozenModel
from wsim.store.artifacts import OBJECTS_DIRNAME
from wsim.store.identity import NOW_SQL
from wsim.store.sqlite_store import SqliteArtifactStore

#: How long a statement waits for another writer of the database, as in the artifact store.
_BUSY_TIMEOUT_S = 30.0

#: Object-store category that holds every imported glTF and GLB appearance model.
GLTF_CATEGORY = "gltf"

#: The most one glTF asset may hold. A larger upload is refused before any of it is read.
MAX_GLTF_BYTES = 32 * 1024 * 1024

#: Where a store keeps its glTF objects, as the prefix of every glTF asset's ``uri``.
_GLTF_OBJECTS_PREFIX = f"{OBJECTS_DIRNAME}/{GLTF_CATEGORY}/"

#: The header of a GLB file: its magic, its version and its total length, as three words.
_GLB_HEADER_BYTES = 12
#: The chunk type of the glTF JSON document inside a GLB file.
_GLB_JSON_CHUNK = b"JSON"

#: ``owner_user_id IS NULL`` marks what the platform ships, which everyone may see.
_VISIBLE_TO_REQUESTER = "(:is_admin OR owner_user_id IS NULL OR owner_user_id = :requester)"

#: The same rule for what belongs to a session, in a statement that joins ``twin_sessions``
#: under the name ``t``: a snapshot is seen by whoever may see its session.
_VISIBLE_SESSION_OF_REQUESTER = (
    "(:is_admin OR t.owner_user_id IS NULL OR t.owner_user_id = :requester)"
)

#: One snapshot beside the visibility of its session; a statement adds its ``WHERE`` term.
_SNAPSHOT_COLUMNS = (
    """SELECT s.snapshot_id, s.session_id, s.run_id, s.name, s.sim_time_s,
       s.state_json, s.created_at
       FROM twin_snapshots s JOIN twin_sessions t ON t.session_id = s.session_id
       WHERE """
    + _VISIBLE_SESSION_OF_REQUESTER
)


# ---------------------------------------------------------------------------
# Records: what the store knows that a document does not
# ---------------------------------------------------------------------------


class VenueRecord(FrozenModel):
    """One version of a ``Twin Venue`` as the store holds it.

    ``owner_user_id`` is ``None`` for a venue the platform ships, which belongs to the
    Administrators. Timestamps are UTC ISO-8601 text, exactly as stored.
    """

    venue: TwinVenue
    sha256: str
    owner_user_id: str | None = None
    created_at: str


class VenueSummary(FrozenModel):
    """One venue version as a listing shows it, without the venue's document."""

    venue_id: str
    version: str
    name: str
    kind: VenueKind
    sha256: str
    owner_user_id: str | None = None
    created_at: str


class SceneBundleRecord(FrozenModel):
    """A scene of the scene library as the store holds it, beside its digest and owner."""

    bundle: TwinSceneBundle
    sha256: str
    owner_user_id: str | None = None
    created_at: str


class SceneBundleSummary(FrozenModel):
    """One scene as a listing shows it, without the scene's document."""

    bundle_id: str
    name: str
    venue_id: str
    venue_version: str
    sha256: str
    owner_user_id: str | None = None
    created_at: str


class TerminologyProfileRecord(FrozenModel):
    """One version of a terminology profile as the store holds it, beside its digest and owner."""

    profile: TerminologyProfile
    sha256: str
    owner_user_id: str | None = None
    created_at: str


#: The columns every listing of scenes reads; the statement adds its ``WHERE`` clause.
_SCENE_SUMMARY_COLUMNS = """SELECT bundle_id, name, venue_id, venue_version, sha256,
       owner_user_id, created_at FROM twin_scene_bundles"""


class TwinSessionRecord(FrozenModel):
    """A twin session as the store holds it: the scene it works on and the workbench's settings.

    ``latest_edit_seq`` is the number of the newest edit the session has accepted, edits being
    counted from one, and ``None`` before the first. ``base_run_id`` is the run whose results
    the workbench shows, and ``None`` before there is one.
    """

    session_id: str
    scene: TwinSceneBundle
    owner_user_id: str | None = None
    engine_backend: EngineBackendKind
    window_ms: int
    latest_edit_seq: int | None = None
    base_run_id: str | None = None
    created_at: str
    updated_at: str


class TwinSessionSummary(FrozenModel):
    """A session as a listing shows it, without its scene."""

    session_id: str
    venue_id: str
    venue_version: str
    scenario_id: str
    owner_user_id: str | None = None
    engine_backend: EngineBackendKind
    window_ms: int
    latest_edit_seq: int | None = None
    base_run_id: str | None = None
    created_at: str
    updated_at: str


class SnapshotRecord(FrozenModel):
    """A ``Twin Snapshot`` as the store holds it, with the time it was saved."""

    snapshot: TwinSnapshot
    created_at: str


class BuiltinCatalog(NamedTuple):
    """What the platform ships: its venues, the scenes made in them and its vocabularies.

    Each scene names its venue by the digest that venue has in ``venues``.
    """

    venues: tuple[TwinVenue, ...]
    bundles: tuple[TwinSceneBundle, ...]
    profiles: tuple[TerminologyProfile, ...]


def _guarded[**P, R](
    func: Callable[Concatenate[TwinStore, P], R],
) -> Callable[Concatenate[TwinStore, P], R]:
    """Serialize access and surface SQLite failures as platform errors."""

    @wraps(func)
    def wrapper(self: TwinStore, /, *args: P.args, **kwargs: P.kwargs) -> R:
        with self._lock:
            try:
                return func(self, *args, **kwargs)
            except sqlite3.Error as exc:
                raise WsimError(
                    f"twin store failure in {func.__name__}: {exc}",
                    details={"sqlite_error": type(exc).__name__},
                ) from exc

    return wrapper


class TwinStore:
    """The twin tables of the authoritative store, over an open ``SqliteArtifactStore``.

    Close it before the store it was opened over, as it holds a connection of its own; used
    as a context manager it closes itself.
    """

    def __init__(self, store: SqliteArtifactStore) -> None:
        self._store = store
        self._lock = threading.RLock()
        self._conn = self._open(store.db_path)

    @property
    def store(self) -> SqliteArtifactStore:
        """The authoritative store this store's tables and objects belong to."""
        return self._store

    def __enter__(self) -> TwinStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self._store)!r})"

    def close(self) -> None:
        """Close the database connection. The store must not be used afterwards."""
        with self._lock:
            self._conn.close()

    @staticmethod
    def _open(db_path: Path) -> sqlite3.Connection:
        # isolation_level=None: transactions are opened explicitly (see _write), never implicitly.
        conn = sqlite3.connect(
            db_path, isolation_level=None, check_same_thread=False, timeout=_BUSY_TIMEOUT_S
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.executescript(DB_SCHEMA_PATH.read_text(encoding="utf-8"))
            if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise WsimError("SQLite refused to enable foreign key enforcement")
        except BaseException:
            conn.close()
            raise
        return conn

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Run one atomic read-modify-write transaction against other writers too."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
            self._conn.commit()
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self._conn.rollback()
            raise

    # -- Twin Venues --------------------------------------------------------

    @_guarded
    def save_venue(
        self,
        venue: TwinVenue,
        owner_user_id: str | None = None,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> str:
        """Store one version of a ``Twin Venue``; return the canonical ``sha256`` it is kept under.

        Storing the same content again is an idempotent no-op. The same ``(venue_id, version)``
        with other content, or content already kept under another version, raises
        :class:`ArtifactIntegrityError` (409).

        ``owner_user_id`` is the user the venue belongs to, or ``None`` for one the platform
        ships. An ordinary user (``is_admin=False``) always files the venue under themselves:
        a venue saved without an owner would be shown to everyone.
        """
        digest = sha256_canonical(venue)
        with self._write() as conn:
            existing = conn.execute(
                "SELECT sha256 FROM venues WHERE venue_id=? AND version=?",
                (venue.venue_id, venue.version),
            ).fetchone()
            if existing is not None:
                if existing["sha256"] != digest:
                    raise _immutable_version_conflict(
                        "venue", venue.venue_id, venue.version, existing["sha256"], digest
                    )
                return digest
            owner = _owner_of_new_record("venue", owner_user_id, requester_user_id, is_admin)
            try:
                conn.execute(
                    """INSERT INTO venues (venue_id, version, kind, name, sha256, venue_json,
                                           owner_user_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        venue.venue_id,
                        venue.version,
                        venue.kind.value,
                        venue.name,
                        digest,
                        _json_text(venue),
                        owner,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise _refused_insert(conn, "venue", "venues", "venue_id", digest, owner) from exc
        return digest

    @_guarded
    def get_venue(
        self,
        venue_id: str,
        version: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> TwinVenue:
        """Return a stored ``Twin Venue`` (404 when unknown, or not the requester's to see)."""
        return self.get_venue_record(
            venue_id, version, requester_user_id=requester_user_id, is_admin=is_admin
        ).venue

    @_guarded
    def get_venue_record(
        self,
        venue_id: str,
        version: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> VenueRecord:
        """Return the store's record of a venue version, its digest, owner and time included."""
        row = self._conn.execute(
            f"""SELECT venue_json, sha256, owner_user_id, created_at FROM venues
                WHERE venue_id=:venue_id AND version=:version AND {_VISIBLE_TO_REQUESTER}""",
            _parameters(
                venue_id=venue_id, version=version, requester=requester_user_id, admin=is_admin
            ),
        ).fetchone()
        if row is None:
            raise _not_found("venue", venue_id=venue_id, version=version)
        return VenueRecord(
            venue=_read(TwinVenue, row["venue_json"], "venue", venue_id, version),
            sha256=row["sha256"],
            owner_user_id=row["owner_user_id"],
            created_at=row["created_at"],
        )

    @_guarded
    def list_venues(
        self,
        *,
        venue_id: str | None = None,
        kind: VenueKind | None = None,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> list[VenueSummary]:
        """Return venue versions as summaries, ordered by ``(venue_id, version)``.

        With ``venue_id`` only that venue's versions come back, and with ``kind`` only venues
        of that kind. An ordinary user's listing never shows another user's venues.
        """
        clauses = [_VISIBLE_TO_REQUESTER]
        parameters = _parameters(requester=requester_user_id, admin=is_admin)
        if venue_id is not None:
            clauses.append("venue_id=:venue_id")
            parameters["venue_id"] = venue_id
        if kind is not None:
            clauses.append("kind=:kind")
            parameters["kind"] = kind.value
        rows = self._conn.execute(
            f"""SELECT venue_id, version, name, kind, sha256, owner_user_id, created_at
                FROM venues WHERE {" AND ".join(clauses)} ORDER BY venue_id, version""",
            parameters,
        ).fetchall()
        return [
            VenueSummary(
                venue_id=row["venue_id"],
                version=row["version"],
                name=row["name"],
                kind=VenueKind(row["kind"]),
                sha256=row["sha256"],
                owner_user_id=row["owner_user_id"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    # -- The scene library, and the boundary of a Live Site ------------------

    @_guarded
    def save_scene_bundle(
        self,
        bundle: TwinSceneBundle,
        owner_user_id: str | None = None,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> str:
        """Store a scene in the scene library; return the canonical ``sha256`` of its content.

        A scene belongs to a version of a venue the store holds, so that venue is read, and
        the scene checked against it, before anything is written (see :meth:`_require_bound_venue`).

        The same content under the same ``bundle_id`` is an idempotent no-op. Other content
        under a ``bundle_id`` that is already stored raises :class:`ArtifactIntegrityError`
        (409): a scene of the library is kept and not replaced, and a scene that changed is
        saved under a new name. The same scene may be kept under several names.
        """
        digest = sha256_canonical(bundle)
        with self._write() as conn:
            self._require_bound_venue(conn, bundle, requester_user_id, is_admin)
            existing = conn.execute(
                "SELECT sha256 FROM twin_scene_bundles WHERE bundle_id=?", (bundle.bundle_id,)
            ).fetchone()
            if existing is not None:
                if existing["sha256"] != digest:
                    raise _immutable_scene_conflict(bundle.bundle_id, existing["sha256"], digest)
                return digest
            owner = _owner_of_new_record("scene", owner_user_id, requester_user_id, is_admin)
            try:
                conn.execute(
                    """INSERT INTO twin_scene_bundles (bundle_id, name, venue_id, venue_version,
                           sha256, owner_user_id, scene_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        bundle.bundle_id,
                        bundle.name,
                        bundle.venue.venue_id,
                        bundle.venue.version,
                        digest,
                        owner,
                        _json_text(bundle),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise _refused_by_owner(
                    conn, "scene", {"bundle_id": bundle.bundle_id}, owner
                ) from exc
        return digest

    def _require_bound_venue(
        self,
        conn: sqlite3.Connection,
        bundle: TwinSceneBundle,
        requester_user_id: str | None,
        is_admin: bool,
    ) -> TwinVenue:
        """The stored venue a scene is bound to, once it is the venue the scene names.

        Called inside the caller's transaction, so the venue read here is the one the scene is
        stored beside. Three things are refused, before anything is written:

        * a venue version that is not stored, or that the requester may not see
          (:class:`ResourceNotFoundError`);
        * a venue version named by another digest than the one the store holds for it
          (:class:`SemanticValidationError`, 422): the scene was written against other content;
        * a ``Live Site`` with a locked node that the scene's scenario does not hold
          (:class:`SemanticValidationError`, 422): in that scene the node would be gone.
        """
        reference = bundle.venue
        row = conn.execute(
            f"""SELECT venue_json, sha256 FROM venues
                WHERE venue_id=:venue_id AND version=:version AND {_VISIBLE_TO_REQUESTER}""",
            _parameters(
                venue_id=reference.venue_id,
                version=reference.version,
                requester=requester_user_id,
                admin=is_admin,
            ),
        ).fetchone()
        if row is None:
            raise ResourceNotFoundError(
                f"venue ({reference.venue_id!r}, {reference.version!r}) is not registered; save it"
                " before the scene that names it",
                details={"venue_id": reference.venue_id, "version": reference.version},
            )
        if row["sha256"] != reference.sha256:
            raise SemanticValidationError(
                f"scene {bundle.bundle_id!r} names venue ({reference.venue_id!r},"
                f" {reference.version!r}) by sha256 {reference.sha256}, but that version of the"
                f" venue is stored with sha256 {row['sha256']}",
                details={
                    "bundle_id": bundle.bundle_id,
                    "venue_id": reference.venue_id,
                    "version": reference.version,
                    "registered_sha256": row["sha256"],
                    "sha256": reference.sha256,
                    "reason": "venue_digest_mismatch",
                },
            )
        venue = _read(TwinVenue, row["venue_json"], "venue", reference.venue_id, reference.version)
        boundary = venue.site_boundary
        missing = [
            node_id for node_id in boundary.locked_node_ids if node_id not in bundle.scenario.nodes
        ]
        if missing:
            raise SemanticValidationError(
                f"scene {bundle.bundle_id!r} is bound to venue ({reference.venue_id!r},"
                f" {reference.version!r}), whose Live Site locks"
                f" {', '.join(boundary.locked_node_ids)}, and its scenario holds no node"
                f" {', '.join(missing)}",
                details={
                    "bundle_id": bundle.bundle_id,
                    "venue_id": reference.venue_id,
                    "version": reference.version,
                    "locked_node_ids": list(boundary.locked_node_ids),
                    "missing_locked_node_ids": missing,
                    "reason": "locked_node_missing",
                },
            )
        return venue

    @_guarded
    def get_scene_bundle(
        self,
        bundle_id: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> TwinSceneBundle:
        """Return a stored scene (404 when unknown, or not the requester's to see)."""
        return self.get_scene_bundle_record(
            bundle_id, requester_user_id=requester_user_id, is_admin=is_admin
        ).bundle

    @_guarded
    def get_scene_bundle_record(
        self,
        bundle_id: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> SceneBundleRecord:
        """Return the store's record of a scene, its digest, owner and time included."""
        row = self._conn.execute(
            f"""SELECT scene_json, sha256, owner_user_id, created_at FROM twin_scene_bundles
                WHERE bundle_id=:bundle_id AND {_VISIBLE_TO_REQUESTER}""",
            _parameters(bundle_id=bundle_id, requester=requester_user_id, admin=is_admin),
        ).fetchone()
        if row is None:
            raise _not_found("scene", bundle_id=bundle_id)
        return SceneBundleRecord(
            bundle=_read(TwinSceneBundle, row["scene_json"], "scene", bundle_id),
            sha256=row["sha256"],
            owner_user_id=row["owner_user_id"],
            created_at=row["created_at"],
        )

    @_guarded
    def list_scene_bundles(
        self,
        *,
        venue_id: str | None = None,
        venue_version: str | None = None,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> list[SceneBundleSummary]:
        """Return scenes as summaries, ordered by ``bundle_id``.

        With ``venue_id`` only the scenes of that venue come back, and with ``venue_version``
        only those of that version of it. An ordinary user's listing never shows another
        user's scenes.
        """
        clauses = [_VISIBLE_TO_REQUESTER]
        parameters = _parameters(requester=requester_user_id, admin=is_admin)
        if venue_id is not None:
            clauses.append("venue_id=:venue_id")
            parameters["venue_id"] = venue_id
        if venue_version is not None:
            clauses.append("venue_version=:venue_version")
            parameters["venue_version"] = venue_version
        rows = self._conn.execute(
            f"""{_SCENE_SUMMARY_COLUMNS}
                WHERE {" AND ".join(clauses)} ORDER BY bundle_id""",
            parameters,
        ).fetchall()
        return [_scene_summary(row) for row in rows]

    @_guarded
    def find_scene_bundles_by_sha256(
        self,
        sha256: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> list[SceneBundleSummary]:
        """Return every name a scene is kept under, by the canonical digest of its content."""
        rows = self._conn.execute(
            f"""{_SCENE_SUMMARY_COLUMNS}
                WHERE sha256=:sha256 AND {_VISIBLE_TO_REQUESTER} ORDER BY bundle_id""",
            _parameters(sha256=sha256, requester=requester_user_id, admin=is_admin),
        ).fetchall()
        return [_scene_summary(row) for row in rows]

    @_guarded
    def get_site_boundary(
        self,
        venue_id: str,
        version: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> SiteBoundaryConfig:
        """Return the ``SiteBoundaryConfig`` of a stored venue version (404 when unknown).

        The boundary of a ``Live Site`` lives in the venue alone and nowhere else, so whatever
        enforces it — the gateway first of all — asks the store for it here, and never trusts a
        boundary that arrives inside a scene.
        """
        return self.get_venue(
            venue_id, version, requester_user_id=requester_user_id, is_admin=is_admin
        ).site_boundary

    # -- Terminology profiles ------------------------------------------------

    @_guarded
    def save_terminology_profile(
        self,
        profile: TerminologyProfile,
        owner_user_id: str | None = None,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> str:
        """Store one version of a terminology profile; return the ``sha256`` it is kept under.

        Kept as a venue is: once per ``(profile_id, version)`` and once per content, and
        belonging to the user who saved it unless an administrator files it otherwise.
        """
        digest = sha256_canonical(profile)
        with self._write() as conn:
            existing = conn.execute(
                "SELECT sha256 FROM terminology_profiles WHERE profile_id=? AND version=?",
                (profile.profile_id, profile.version),
            ).fetchone()
            if existing is not None:
                if existing["sha256"] != digest:
                    raise _immutable_version_conflict(
                        "profile", profile.profile_id, profile.version, existing["sha256"], digest
                    )
                return digest
            owner = _owner_of_new_record("profile", owner_user_id, requester_user_id, is_admin)
            try:
                conn.execute(
                    """INSERT INTO terminology_profiles (profile_id, version, name, sha256,
                           profile_json, owner_user_id)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        profile.profile_id,
                        profile.version,
                        profile.name,
                        digest,
                        _json_text(profile),
                        owner,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise _refused_insert(
                    conn, "profile", "terminology_profiles", "profile_id", digest, owner
                ) from exc
        return digest

    @_guarded
    def get_terminology_profile(
        self,
        profile_id: str,
        version: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> TerminologyProfile:
        """Return a stored terminology profile (404 when unknown, or not the requester's to see)."""
        return self.get_terminology_profile_record(
            profile_id, version, requester_user_id=requester_user_id, is_admin=is_admin
        ).profile

    @_guarded
    def get_terminology_profile_record(
        self,
        profile_id: str,
        version: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> TerminologyProfileRecord:
        """Return the store's record of a profile version, its digest, owner and time included."""
        row = self._conn.execute(
            f"""SELECT profile_json, sha256, owner_user_id, created_at FROM terminology_profiles
                WHERE profile_id=:profile_id AND version=:version AND {_VISIBLE_TO_REQUESTER}""",
            _parameters(
                profile_id=profile_id, version=version, requester=requester_user_id, admin=is_admin
            ),
        ).fetchone()
        if row is None:
            raise _not_found("terminology profile", profile_id=profile_id, version=version)
        return TerminologyProfileRecord(
            profile=_read(
                TerminologyProfile, row["profile_json"], "terminology profile", profile_id, version
            ),
            sha256=row["sha256"],
            owner_user_id=row["owner_user_id"],
            created_at=row["created_at"],
        )

    @_guarded
    def list_terminology_profiles(
        self,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> list[TerminologyProfileRecord]:
        """Return profiles in full, ordered by ``(profile_id, version)``.

        A profile is a small document the console reads whole, so a listing carries it.
        """
        rows = self._conn.execute(
            f"""SELECT profile_id, version, profile_json, sha256, owner_user_id, created_at
                FROM terminology_profiles
                WHERE {_VISIBLE_TO_REQUESTER} ORDER BY profile_id, version""",
            _parameters(requester=requester_user_id, admin=is_admin),
        ).fetchall()
        return [
            TerminologyProfileRecord(
                profile=_read(
                    TerminologyProfile,
                    row["profile_json"],
                    "terminology profile",
                    row["profile_id"],
                    row["version"],
                ),
                sha256=row["sha256"],
                owner_user_id=row["owner_user_id"],
                created_at=row["created_at"],
            )
            for row in rows
        ]

    # -- Twin sessions: the workbench a user has open on a scene --------------

    @_guarded
    def create_session(
        self,
        bundle: TwinSceneBundle,
        *,
        session_id: str | None = None,
        owner_user_id: str | None = None,
        engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF,
        window_ms: int = 100,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> TwinSessionRecord:
        """Open a twin session on a scene and return it.

        The scene is bound to its venue here as it is when a scene is stored: the venue
        version it names must be stored and be the one it names, and it must hold every node
        the venue's ``Live Site`` locks (see :meth:`_require_bound_venue`). The scene is the
        session's working state and is not kept in the scene library.

        ``session_id`` is taken from the caller, or made up when left out. Opening a session
        again under a stored id gives that session back when it is open on the same scene
        with the same settings, and is refused otherwise. ``window_ms`` is the length of the
        statistics windows the session's runs are aggregated into.
        """
        _require_window_ms(window_ms)
        backend = _engine_backend(engine_backend)
        scene_json = _json_text(bundle)
        session_id = session_id or f"twin-{secrets.token_hex(8)}"
        with self._write() as conn:
            self._require_bound_venue(conn, bundle, requester_user_id, is_admin)
            existing = self._find_session(conn, session_id, requester_user_id, is_admin)
            if existing is not None:
                if (existing["scene_json"], existing["engine_backend"], existing["window_ms"]) != (
                    scene_json,
                    backend.value,
                    window_ms,
                ):
                    raise ArtifactIntegrityError(
                        f"twin session {session_id!r} is already open, on another scene or"
                        " with other settings",
                        details={"session_id": session_id, "reason": "session_exists"},
                    )
                return _session_record(existing)
            owner = _owner_of_new_record("twin session", owner_user_id, requester_user_id, is_admin)
            try:
                conn.execute(
                    """INSERT INTO twin_sessions (session_id, venue_id, venue_version,
                           scenario_id, owner_user_id, engine_backend, window_ms,
                           latest_edit_seq, base_run_id, scene_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?)""",
                    (
                        session_id,
                        bundle.venue.venue_id,
                        bundle.venue.version,
                        bundle.scenario.scenario_id,
                        owner,
                        backend.value,
                        window_ms,
                        scene_json,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise _refused_by_owner(
                    conn, "twin session", {"session_id": session_id}, owner
                ) from exc
            return _session_record(self._session_row(conn, session_id, None, True))

    @_guarded
    def get_session(
        self,
        session_id: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> TwinSessionRecord:
        """Return a session with its scene (404 when unknown, or not the requester's to see)."""
        return _session_record(
            self._session_row(self._conn, session_id, requester_user_id, is_admin)
        )

    @_guarded
    def update_session(
        self,
        session_id: str,
        *,
        scene: TwinSceneBundle | None = None,
        latest_edit_seq: int | None = None,
        base_run_id: str | None = None,
        engine_backend: EngineBackendKind | None = None,
        window_ms: int | None = None,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> TwinSessionRecord:
        """Change a session and return it as it then stands. An argument left out is left as it is.

        ``scene`` replaces the scene the session works on, and is bound to its venue first.
        ``latest_edit_seq`` is the number of the edit just accepted, which must be greater
        than any the session accepted before: an edit that a later one superseded is refused
        (:class:`SemanticValidationError`, 422). ``base_run_id`` names a run the store holds:
        the run whose results the workbench shows. Only the session's owner or an
        administrator may change a session.
        """
        with self._write() as conn:
            row = self._session_row(conn, session_id, requester_user_id, is_admin)
            _require_writer(
                "twin session", session_id, row["owner_user_id"], requester_user_id, is_admin
            )
            changes: dict[str, Any] = {}
            if scene is not None:
                self._require_bound_venue(conn, scene, requester_user_id, is_admin)
                changes = {
                    "venue_id": scene.venue.venue_id,
                    "venue_version": scene.venue.version,
                    "scenario_id": scene.scenario.scenario_id,
                    "scene_json": _json_text(scene),
                }
            if engine_backend is not None:
                changes["engine_backend"] = _engine_backend(engine_backend).value
            if window_ms is not None:
                _require_window_ms(window_ms)
                changes["window_ms"] = window_ms
            if latest_edit_seq is not None:
                _require_later_edit(session_id, latest_edit_seq, row["latest_edit_seq"])
                changes["latest_edit_seq"] = latest_edit_seq
            if base_run_id is not None:
                if _has_no_run(conn, base_run_id):
                    raise ResourceNotFoundError(
                        f"run ({base_run_id!r}) is not registered; save it before a session"
                        " names it as its base run",
                        details={"run_id": base_run_id},
                    )
                changes["base_run_id"] = base_run_id
            if changes:
                assignments = ", ".join(f"{column}=:{column}" for column in changes)
                conn.execute(
                    f"UPDATE twin_sessions SET {assignments}, updated_at={NOW_SQL}"
                    " WHERE session_id=:session_id",
                    {**changes, "session_id": session_id},
                )
            return _session_record(self._session_row(conn, session_id, requester_user_id, is_admin))

    @_guarded
    def list_sessions(
        self,
        *,
        venue_id: str | None = None,
        venue_version: str | None = None,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> list[TwinSessionSummary]:
        """Return sessions without their scenes, oldest first.

        With ``venue_id`` only the sessions on that venue come back, and with
        ``venue_version`` only those on that version of it. An ordinary user's listing never
        shows another user's sessions.
        """
        clauses = [_VISIBLE_TO_REQUESTER]
        parameters = _parameters(requester=requester_user_id, admin=is_admin)
        if venue_id is not None:
            clauses.append("venue_id=:venue_id")
            parameters["venue_id"] = venue_id
        if venue_version is not None:
            clauses.append("venue_version=:venue_version")
            parameters["venue_version"] = venue_version
        rows = self._conn.execute(
            f"""SELECT * FROM twin_sessions
                WHERE {" AND ".join(clauses)} ORDER BY created_at, session_id""",
            parameters,
        ).fetchall()
        return [_session_summary(row) for row in rows]

    @staticmethod
    def _find_session(
        conn: sqlite3.Connection,
        session_id: str,
        requester_user_id: str | None,
        is_admin: bool,
    ) -> sqlite3.Row | None:
        """The row of a session if it is stored and the requester may see it, else ``None``."""
        row: sqlite3.Row | None = conn.execute(
            f"""SELECT * FROM twin_sessions
                WHERE session_id=:session_id AND {_VISIBLE_TO_REQUESTER}""",
            _parameters(session_id=session_id, requester=requester_user_id, admin=is_admin),
        ).fetchone()
        return row

    def _session_row(
        self,
        conn: sqlite3.Connection,
        session_id: str,
        requester_user_id: str | None,
        is_admin: bool,
    ) -> sqlite3.Row:
        """The row of a session the requester may see (404 when there is none such)."""
        row = self._find_session(conn, session_id, requester_user_id, is_admin)
        if row is None:
            raise _not_found("twin session", session_id=session_id)
        return row

    # -- Twin snapshots: the state of a session at one virtual time -----------

    @_guarded
    def save_snapshot(
        self,
        snapshot: TwinSnapshot,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> SnapshotRecord:
        """Save a ``Twin Snapshot`` in its session and return the store's record of it.

        The session must be stored and be the requester's to see, and only its owner or an
        administrator may save in it. A snapshot that names a run names one the store holds.
        Saving the same snapshot again is an idempotent no-op; another snapshot under the
        same ``snapshot_id`` raises :class:`ArtifactIntegrityError` (409).
        """
        state_json = canonical_json_bytes(snapshot.state).decode("utf-8")
        offered = _snapshot_content_of(snapshot, state_json)
        with self._write() as conn:
            session = self._session_row(conn, snapshot.session_id, requester_user_id, is_admin)
            _require_writer(
                "twin session",
                snapshot.session_id,
                session["owner_user_id"],
                requester_user_id,
                is_admin,
            )
            existing = conn.execute(
                """SELECT session_id, run_id, name, sim_time_s, state_json
                   FROM twin_snapshots WHERE snapshot_id=?""",
                (snapshot.snapshot_id,),
            ).fetchone()
            if existing is not None:
                if _snapshot_content_of_row(existing) != offered:
                    raise _immutable_snapshot_conflict(snapshot.snapshot_id)
                return self._snapshot_record(
                    conn, snapshot.snapshot_id, requester_user_id, is_admin
                )
            if snapshot.run_id is not None and _has_no_run(conn, snapshot.run_id):
                raise ResourceNotFoundError(
                    f"run ({snapshot.run_id!r}) is not registered; save it before a snapshot"
                    " names it as the run that was playing",
                    details={"run_id": snapshot.run_id},
                )
            conn.execute(
                """INSERT INTO twin_snapshots (snapshot_id, session_id, run_id, name, sim_time_s,
                       state_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    snapshot.snapshot_id,
                    snapshot.session_id,
                    snapshot.run_id,
                    snapshot.name,
                    snapshot.sim_time_s,
                    state_json,
                ),
            )
            return self._snapshot_record(conn, snapshot.snapshot_id, requester_user_id, is_admin)

    @_guarded
    def get_snapshot(
        self,
        snapshot_id: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> TwinSnapshot:
        """Return a stored snapshot (404 when unknown, or not the requester's to see)."""
        return self.get_snapshot_record(
            snapshot_id, requester_user_id=requester_user_id, is_admin=is_admin
        ).snapshot

    @_guarded
    def get_snapshot_record(
        self,
        snapshot_id: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> SnapshotRecord:
        """Return the store's record of a snapshot, with the time it was saved."""
        return self._snapshot_record(self._conn, snapshot_id, requester_user_id, is_admin)

    @_guarded
    def list_snapshots(
        self,
        session_id: str,
        *,
        requester_user_id: str | None = None,
        is_admin: bool = True,
    ) -> list[SnapshotRecord]:
        """Return the snapshots of one session in virtual-time order.

        The session must be stored and be the requester's to see (404 otherwise).
        """
        self._session_row(self._conn, session_id, requester_user_id, is_admin)
        rows = self._conn.execute(
            f"""{_SNAPSHOT_COLUMNS} AND s.session_id=:session_id
                ORDER BY s.sim_time_s, s.snapshot_id""",
            _parameters(session_id=session_id, requester=requester_user_id, admin=is_admin),
        ).fetchall()
        return [_snapshot_of(row) for row in rows]

    def _snapshot_record(
        self,
        conn: sqlite3.Connection,
        snapshot_id: str,
        requester_user_id: str | None,
        is_admin: bool,
    ) -> SnapshotRecord:
        """The record of a snapshot whose session the requester may see (404 for any other).

        A snapshot has no owner of its own: it is seen by whoever may see its session.
        """
        row = conn.execute(
            f"{_SNAPSHOT_COLUMNS} AND s.snapshot_id=:snapshot_id",
            _parameters(snapshot_id=snapshot_id, requester=requester_user_id, admin=is_admin),
        ).fetchone()
        if row is None:
            raise _not_found("twin snapshot", snapshot_id=snapshot_id)
        return _snapshot_of(row)

    # -- glTF appearance models ----------------------------------------------

    @_guarded
    def put_gltf_asset(self, data: bytes, filename: str) -> tuple[str, str]:
        """Store an imported glTF 2.0 model by the digest of its bytes; return ``(uri, sha256)``.

        The file's name says which of the two forms of glTF the bytes are in: a ``.glb`` is a
        binary container, whose header must be whole and whose first chunk must be the glTF
        JSON; a ``.gltf`` is that JSON on its own. In either form the document must declare
        glTF 2.0 (``asset.version`` ``"2.0"``). Anything else is refused with
        :class:`SchemaValidationError` (400) before any of it is stored — a web page or a
        script in particular, as the bytes are served back to browsers — as is a file of more
        than 32 MiB. Storing the same bytes again returns the address they already have.
        """
        if len(data) > MAX_GLTF_BYTES:
            raise SchemaValidationError(
                f"{filename!r} holds {len(data)} bytes, and a glTF asset holds at most"
                f" {MAX_GLTF_BYTES}",
                details={
                    "filename": filename,
                    "size_bytes": len(data),
                    "max_bytes": MAX_GLTF_BYTES,
                    "reason": "too_large",
                },
            )
        suffix = _gltf_suffix(filename)
        if suffix == ".glb":
            _check_glb(data)
        else:
            _check_gltf_document(data, "the .gltf file")
        return self._store.put_bytes(GLTF_CATEGORY, data, suffix)

    @_guarded
    def read_gltf_asset(self, uri: str, expected_sha256: str) -> bytes:
        """Return the bytes of the glTF asset stored at ``uri``.

        They are returned once they have been found to hash to ``expected_sha256``.

        Only an object of the store's own glTF category is read (404 for any other address, and
        for one of that category that is not there), and the digest is verified before the bytes
        are handed out (409 when they differ).
        """
        if not uri.startswith(_GLTF_OBJECTS_PREFIX):
            raise ResourceNotFoundError(
                f"no glTF asset is stored at {uri!r}: one is addressed by the uri it was"
                f" stored under, which begins with {_GLTF_OBJECTS_PREFIX!r}",
                details={"uri": uri},
            )
        try:
            path = self._store.verify_file_sha256(uri, expected_sha256)
        except ArtifactIntegrityError as exc:
            if exc.details.get("reason") == "missing":
                # Nothing is registered under a glTF asset's address: the address alone names
                # it, so one with no object behind it is an asset that is not there.
                raise ResourceNotFoundError(
                    f"no glTF asset is stored at {uri!r}", details={"uri": uri}
                ) from exc
            raise
        return path.read_bytes()


def seed_builtin_twin_catalog(twin_store: TwinStore) -> BuiltinCatalog:
    """Put what the platform ships into ``twin_store`` and return it.

    That is six venues — the five of the Digital Twin and the corridor of the high-speed
    preset — the twelve scenes made in them and the five vocabularies, each stored as the
    Administrator's, with no owner, so that every user sees them. The documents a venue
    ships with, such as the laboratory's ray fields and measured walks, are written to the
    store's objects first, so that a stored venue never names a document the store lacks.

    Seeding is idempotent: everything it stores is kept once per content, so running it
    again finds it all there and changes nothing. It is safe to run from several threads or
    processes at once, as a gateway that starts twice does: each record is stored by one
    transaction, and a record that arrives again is recognised.
    """
    # Imported here, not at the top of the module: the built-in venues are an examples
    # package, and a store opened where that package is not installed must still import.
    from presets_examples.venues import build_builtin_catalog, store_precomputed_fields

    catalog = build_builtin_catalog()
    for venue in catalog.venues:
        store_precomputed_fields(twin_store.store, venue)
        twin_store.save_venue(venue)
    for bundle in catalog.bundles:
        twin_store.save_scene_bundle(bundle)
    for profile in catalog.profiles:
        twin_store.save_terminology_profile(profile)
    return catalog


# ---------------------------------------------------------------------------
# SQL helpers and error constructors
# ---------------------------------------------------------------------------


def _json_text(value: BaseModel) -> str:
    """Canonical JSON for storage: key order can never leak into stored content."""
    return canonical_json_bytes(value).decode("utf-8")


def _parameters(
    *,
    requester: str | None,
    admin: bool,
    **columns: Any,
) -> dict[str, Any]:
    """Named parameters of a statement: the requester's visibility, then the columns named."""
    return {"is_admin": admin, "requester": requester, **columns}


def _read[M: BaseModel](model: type[M], document: str, entity: str, *key: str) -> M:
    """Read a stored document as ``model``; one that no longer reads is an integrity error."""
    try:
        return model.model_validate_json(document)
    except ValidationError as exc:
        described = ", ".join(key)
        raise ArtifactIntegrityError(
            f"the stored {entity} ({described}) is malformed and cannot be read",
            details={"entity": entity, "key": list(key), "reason": "malformed_record"},
        ) from exc


def _not_found(entity: str, **keys: Any) -> ResourceNotFoundError:
    described = ", ".join(f"{key}={value!r}" for key, value in keys.items())
    return ResourceNotFoundError(f"{entity} ({described}) is not registered", details=keys)


def _immutable_version_conflict(
    entity: str, entity_id: str, version: str, stored: str, offered: str
) -> ArtifactIntegrityError:
    return ArtifactIntegrityError(
        f"{entity} ({entity_id}, {version}) is an immutable version already stored with"
        f" sha256 {stored}; refusing to overwrite it with {offered}",
        details={
            "entity": entity,
            "id": entity_id,
            "version": version,
            "registered_sha256": stored,
            "sha256": offered,
            "reason": "immutable_version_conflict",
        },
    )


def _owner_of_new_record(
    entity: str, owner_user_id: str | None, requester_user_id: str | None, is_admin: bool
) -> str | None:
    """The user a new ``entity`` is filed under.

    An administrator may file it under any user or, with no owner, under the platform. Anyone
    else files it under themselves and no one else: a record with no owner is shown to every
    user, and one filed under another user would be that user's.
    """
    if is_admin:
        return owner_user_id
    if requester_user_id is None:
        raise ForbiddenError(
            f"a {entity} is saved by an Administrator or on behalf of a user, and this request"
            " names neither",
            details={"entity": entity, "reason": "no_requester"},
        )
    if owner_user_id is not None and owner_user_id != requester_user_id:
        raise ForbiddenError(
            f"an ordinary user saves a {entity} under themselves alone, not as user"
            f" {owner_user_id!r}",
            details={
                "entity": entity,
                "owner_user_id": owner_user_id,
                "requester_user_id": requester_user_id,
                "reason": "not_the_owner",
            },
        )
    return requester_user_id


def _refused_insert(
    conn: sqlite3.Connection,
    entity: str,
    table: str,
    id_column: str,
    digest: str,
    owner_user_id: str | None,
) -> WsimError:
    """Explain an INSERT the database refused, as the writer is serialized and the key was free.

    Two things can still be refused: an owner that is not a registered user, through the
    foreign key on the owner, and content that is already kept under another key, through the
    UNIQUE constraint on the digest.
    """
    if owner_user_id is not None and _has_no_user(conn, owner_user_id):
        return ResourceNotFoundError(
            f"user {owner_user_id!r}, the owner of the {entity}, is not registered",
            details={"user_id": owner_user_id, "reason": "unknown_owner"},
        )
    kept = conn.execute(
        f"SELECT {id_column}, version FROM {table} WHERE sha256=?", (digest,)
    ).fetchone()
    details: dict[str, Any] = {"sha256": digest, "reason": "duplicate_content"}
    where = ""
    if kept is not None:
        details.update({"registered_id": kept[id_column], "registered_version": kept["version"]})
        where = f" as ({kept[id_column]}, {kept['version']})"
    return ArtifactIntegrityError(
        f"{entity} content with sha256 {digest} is already stored{where}; identical content"
        " is one record, reuse it instead of storing it again",
        details=details,
    )


def _has_no_user(conn: sqlite3.Connection, user_id: str) -> bool:
    return conn.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,)).fetchone() is None


def _immutable_scene_conflict(bundle_id: str, stored: str, offered: str) -> ArtifactIntegrityError:
    return ArtifactIntegrityError(
        f"scene {bundle_id!r} is already stored with sha256 {stored}; a scene of the library"
        f" is kept and not replaced, so the scene with sha256 {offered} is saved under another"
        " bundle_id",
        details={
            "bundle_id": bundle_id,
            "registered_sha256": stored,
            "sha256": offered,
            "reason": "immutable_scene_conflict",
        },
    )


def _session_record(row: sqlite3.Row) -> TwinSessionRecord:
    scene = _read(TwinSceneBundle, row["scene_json"], "twin session scene", row["session_id"])
    return TwinSessionRecord(
        session_id=row["session_id"],
        scene=scene,
        owner_user_id=row["owner_user_id"],
        engine_backend=EngineBackendKind(row["engine_backend"]),
        window_ms=row["window_ms"],
        latest_edit_seq=row["latest_edit_seq"],
        base_run_id=row["base_run_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _session_summary(row: sqlite3.Row) -> TwinSessionSummary:
    return TwinSessionSummary(
        session_id=row["session_id"],
        venue_id=row["venue_id"],
        venue_version=row["venue_version"],
        scenario_id=row["scenario_id"],
        owner_user_id=row["owner_user_id"],
        engine_backend=EngineBackendKind(row["engine_backend"]),
        window_ms=row["window_ms"],
        latest_edit_seq=row["latest_edit_seq"],
        base_run_id=row["base_run_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _snapshot_content_of(snapshot: TwinSnapshot, state_json: str) -> tuple[object, ...]:
    """What makes one snapshot the same as another: everything about it but its time saved."""
    return (snapshot.session_id, snapshot.run_id, snapshot.name, snapshot.sim_time_s, state_json)


def _snapshot_content_of_row(row: sqlite3.Row) -> tuple[object, ...]:
    return (
        row["session_id"],
        row["run_id"],
        row["name"],
        float(row["sim_time_s"]),
        row["state_json"],
    )


def _snapshot_of(row: sqlite3.Row) -> SnapshotRecord:
    """The record of one stored snapshot; one that no longer reads is an integrity error."""
    try:
        snapshot = TwinSnapshot(
            snapshot_id=row["snapshot_id"],
            session_id=row["session_id"],
            run_id=row["run_id"],
            name=row["name"],
            sim_time_s=float(row["sim_time_s"]),
            state=json.loads(row["state_json"]),
        )
    except (ValidationError, ValueError) as exc:
        raise ArtifactIntegrityError(
            f"the stored twin snapshot ({row['snapshot_id']}) is malformed and cannot be read",
            details={"snapshot_id": row["snapshot_id"], "reason": "malformed_record"},
        ) from exc
    return SnapshotRecord(snapshot=snapshot, created_at=row["created_at"])


def _immutable_snapshot_conflict(snapshot_id: str) -> ArtifactIntegrityError:
    return ArtifactIntegrityError(
        f"twin snapshot {snapshot_id!r} is already stored with other content; a snapshot is a"
        " record of one moment and is not replaced, so another moment is saved under another"
        " snapshot_id",
        details={"snapshot_id": snapshot_id, "reason": "immutable_snapshot_conflict"},
    )


def _refused_by_owner(
    conn: sqlite3.Connection, entity: str, key: dict[str, Any], owner_user_id: str | None
) -> WsimError:
    """Explain an INSERT the database refused after its key was found free and its other
    references were read in the same transaction.

    What remains is the foreign key on the owner: a user that is not registered. Should the
    database have refused for any other reason, it is reported as the conflict it is rather
    than guessed at.
    """
    if owner_user_id is not None and _has_no_user(conn, owner_user_id):
        return ResourceNotFoundError(
            f"user {owner_user_id!r}, the owner of the {entity}, is not registered",
            details={**key, "user_id": owner_user_id, "reason": "unknown_owner"},
        )
    return ArtifactIntegrityError(
        f"the {entity} could not be stored: the database refused it",
        details={**key, "reason": "insert_refused"},
    )


def _has_no_run(conn: sqlite3.Connection, run_id: str) -> bool:
    return conn.execute("SELECT 1 FROM runs WHERE run_id=?", (run_id,)).fetchone() is None


def _engine_backend(value: EngineBackendKind) -> EngineBackendKind:
    """``value`` as an ``EngineBackendKind``, refusing a name the platform does not run."""
    try:
        return EngineBackendKind(value)
    except ValueError as exc:
        known = ", ".join(member.value for member in EngineBackendKind)
        raise SchemaValidationError(
            f"{value!r} is not an engine backend the platform runs; it runs {known}",
            details={"engine_backend": str(value), "reason": "unknown_engine_backend"},
        ) from exc


def _require_window_ms(window_ms: int) -> None:
    """A statistics window divides a run into windows; one of no time divides it into nothing."""
    if isinstance(window_ms, bool) or not isinstance(window_ms, int) or window_ms < 1:
        raise SchemaValidationError(
            f"a statistics window is a whole number of milliseconds of at least one, not"
            f" {window_ms!r}",
            details={"window_ms": str(window_ms), "reason": "invalid_window"},
        )


def _require_later_edit(session_id: str, offered: int, accepted: int | None) -> None:
    """Refuse an edit number that is not a whole number greater than the newest one accepted.

    ``latest_edit_seq`` is what tells an edit that a later one has superseded it, so a number
    that went back would make a superseded edit look current. A number of an edit is a whole
    number: ``True`` would be read as the number one, and a fraction could not be read back
    as one at all, so each is refused before anything is written.
    """
    if isinstance(offered, bool) or not isinstance(offered, int) or offered < 1:
        raise SchemaValidationError(
            f"an edit of twin session {session_id!r} is a whole number counted from 1, not"
            f" {offered!r}",
            details={"session_id": session_id, "offered_edit_seq": offered},
        )
    if accepted is not None and offered <= accepted:
        raise SemanticValidationError(
            f"edit {offered} of twin session {session_id!r} was superseded: the session has"
            f" already accepted edit {accepted}",
            details={
                "session_id": session_id,
                "latest_edit_seq": accepted,
                "offered_edit_seq": offered,
                "reason": "superseded_edit",
            },
        )


def _require_writer(
    entity: str,
    key: str,
    owner_user_id: str | None,
    requester_user_id: str | None,
    is_admin: bool,
) -> None:
    """Only the owner of a record or an administrator may change it.

    A record that belongs to the platform, which every user may see, is changed by an
    administrator alone. A record of another user never reaches this check: it is not
    found for them.
    """
    if is_admin or (requester_user_id is not None and owner_user_id == requester_user_id):
        return
    raise ForbiddenError(
        f"{entity} {key!r} belongs to the platform, and only an Administrator may change it",
        details={
            "entity": entity,
            "key": key,
            "requester_user_id": requester_user_id,
            "reason": "platform_record",
        },
    )


def _scene_summary(row: sqlite3.Row) -> SceneBundleSummary:
    return SceneBundleSummary(
        bundle_id=row["bundle_id"],
        name=row["name"],
        venue_id=row["venue_id"],
        venue_version=row["venue_version"],
        sha256=row["sha256"],
        owner_user_id=row["owner_user_id"],
        created_at=row["created_at"],
    )


def _gltf_suffix(filename: str) -> str:
    """The object suffix ``filename`` calls for: ``.glb`` or ``.gltf``.

    Either is taken in any letter case.
    """
    lowered = filename.lower()
    for suffix in (".glb", ".gltf"):
        if lowered.endswith(suffix):
            return suffix
    raise SchemaValidationError(
        f"{filename!r} is not a glTF asset: an imported appearance model is a .glb or a .gltf file",
        details={"filename": filename, "reason": "unsupported_filename"},
    )


def _not_gltf(message: str, *, reason: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"{message}: an imported appearance model is a glTF 2.0 document, either a .gltf JSON"
        ' file or a .glb container whose first chunk is one, and it declares "version": "2.0"'
        " under asset",
        details={"reason": reason},
    )


def _not_json(token: str) -> NoReturn:
    """Answer Python's reader for one of the three names it takes as a number. JSON has no
    such number, so the name is refused as the text it is."""
    raise ValueError(f"{token} is not written in JSON")


def _unwritable_in(model: Any) -> tuple[str, str] | None:
    """What keeps ``model`` from being written out again as JSON in UTF-8, if anything.

    JSON has no way to write a number that is not finite or a surrogate without its other
    half, yet Python's reader lets both through: a number too large for a float it reads as
    an infinity, and a lone surrogate written as an escape it reads into a string that is not
    text. Every string and every number inside ``model`` is examined, in a name as in a
    value, however deeply nested; ``(reason, description)`` of the first one found is
    returned, or ``None`` when there is none.
    """
    pending: list[Any] = [model]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if any(0xD800 <= ord(character) <= 0xDFFF for character in item):
                return "unpaired_surrogate", "an unpaired surrogate"
        elif isinstance(item, float):
            if not math.isfinite(item):
                return "not_finite_number", "a number that is not finite"
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return None


def _check_gltf_document(document: bytes, where: str) -> None:
    """Refuse ``document`` unless it is JSON text that declares glTF 2.0.

    Nothing of it is echoed in a refusal: what is refused is as often as not a web page, and
    its text is not the store's to repeat.
    """
    try:
        model = json.loads(document.decode("utf-8-sig"), parse_constant=_not_json)
    except (UnicodeDecodeError, ValueError) as exc:
        raise _not_gltf(f"{where} is not JSON text", reason="not_json") from exc
    unwritable = _unwritable_in(model)
    if unwritable is not None:
        raise _not_gltf(f"{where} holds {unwritable[1]}", reason=unwritable[0])
    asset = model.get("asset") if isinstance(model, dict) else None
    if not isinstance(asset, dict) or asset.get("version") != "2.0":
        raise _not_gltf(f"{where} does not declare glTF 2.0", reason="not_gltf_2")


def _check_glb(data: bytes) -> None:
    """Refuse ``data`` unless it is a GLB container whose JSON chunk is a glTF 2.0 document.

    The header is the magic ``glTF``, the version and the total length of the file. The
    chunks follow, each with its length and its type, and the first of them must be the JSON
    chunk: it is the glTF document itself, and a container without it holds nothing a glTF
    loader can draw.
    """
    if len(data) < _GLB_HEADER_BYTES:
        raise _not_gltf(
            "a GLB file begins with a 12-byte header, and this one is shorter",
            reason="corrupt_header",
        )
    magic, version, length = struct.unpack_from("<4sII", data)
    if magic != b"glTF":
        raise _not_gltf(
            "a GLB file begins with the bytes 'glTF', and this one does not",
            reason="corrupt_header",
        )
    if version != 2:
        raise _not_gltf(
            f"this GLB file declares version {version}, and the platform reads glTF 2.0",
            reason="unsupported_version",
        )
    if length != len(data):
        raise _not_gltf(
            f"this GLB file declares a length of {length} bytes and holds {len(data)}",
            reason="length_mismatch",
        )
    document: bytes | None = None
    offset = _GLB_HEADER_BYTES
    while offset < len(data):
        if len(data) - offset < 8:
            raise _not_gltf(
                "a chunk of this GLB file has no whole header of its own", reason="corrupt_chunk"
            )
        chunk_length, chunk_type = struct.unpack_from("<I4s", data, offset)
        start = offset + 8
        if start + chunk_length > len(data):
            raise _not_gltf(
                "a chunk of this GLB file runs past the end of the file", reason="corrupt_chunk"
            )
        if document is None:
            if chunk_type != _GLB_JSON_CHUNK:
                raise _not_gltf(
                    "the first chunk of a GLB file is its glTF JSON chunk, and in this file it"
                    f" is of type {chunk_type!r}",
                    reason="no_json_chunk",
                )
            document = data[start : start + chunk_length]
        offset = start + chunk_length
    if document is None:
        raise _not_gltf("this GLB file holds no JSON chunk", reason="no_json_chunk")
    _check_gltf_document(document, "the JSON chunk of this GLB file")
