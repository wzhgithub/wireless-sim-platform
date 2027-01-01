"""The authoritative store: frozen SQLite schema plus content-addressed object files.

One directory holds everything the platform treats as authoritative::

    <root>/authority.sqlite3        metadata: the tables of ``wsim/contracts/db_schema.sql``
    <root>/objects/<category>/…     immutable bytes addressed by their sha256
    <root>/written-by-wsim.txt      the mark of the version that wrote the store

Semantics relied upon by the compiler, runner, scheduler, and gateway
---------------------------------------------------------------------
The store carries the mark of the version that wrote it
    ``written-by-wsim.txt`` in the root names the newest version that wrote the store. A
    gateway refuses to open a store a newer version wrote (:class:`~wsim.store.NewerStoreError`),
    before the database is touched; a store without the mark is taken to be of the version
    that finds it, which marks it as its own (ADR-0016).
Catalog entities are immutable versions
    ``assets``, ``presets``, and ``plugins`` are keyed by ``(id, version)``. Registering a
    version again with identical content is an idempotent no-op; registering the same
    version with different content raises :class:`ArtifactIntegrityError` (409). A
    ``BuildPlan`` is likewise immutable per ``build_plan_digest``.
Integrity is checked on both write and read
    An artifact record is only accepted, and only handed out, after the bytes it points to
    have been verified against its ``sha256``.
Cache entries are replaceable, verified data
    ``materialization_cache`` holds derived results. Re-putting a cache key refreshes its
    row (for example after a ``no_cache`` recomputation), and every entry must reference a
    plugin version that is registered, through a live foreign key.
Execution records are upserts
    ``experiments``, ``runs``, and ``jobs`` have lifecycles, so saving them again updates
    the row. A job's ``idempotency_key`` is the exception: it is bound to the first job that
    claims it, and any other job claiming it raises :class:`IdempotencyConflictError`.

The store is safe to share between threads of one process (operations are serialized) and
between processes (every write runs inside a ``BEGIN IMMEDIATE`` transaction). Each
process must open its own store, as an open SQLite connection must not be used by a
forked child.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any, Concatenate, NamedTuple

from pydantic import BaseModel, ValidationError

import wsim
from wsim.contracts import (
    DB_SCHEMA_PATH,
    ArtifactIntegrityError,
    BuildPlan,
    CollectedDataAsset,
    DataAssetKind,
    EngineBackendKind,
    ExperimentSpec,
    IdempotencyConflictError,
    JobKind,
    JobRecord,
    JobStageEvent,
    JobStatus,
    MaterializedIrArtifact,
    MaterializedIrKind,
    PluginManifest,
    ResourceNotFoundError,
    RunManifest,
    RunnerState,
    ScenarioPreset,
    WsimError,
    canonical_json_bytes,
    sha256_canonical,
)
from wsim.contracts.protocols import ArtifactStore
from wsim.store import identity
from wsim.store.artifacts import ContentAddressedFiles
from wsim.store.identity import (
    NOW_SQL,
    AccessTokenRecord,
    AssetRecord,
    AuditRecord,
    SessionRecord,
    UserRecord,
)
from wsim.store.version import mark_written_by, refuse_newer_store

DB_FILENAME = "authority.sqlite3"
_BUSY_TIMEOUT_S = 30.0
#: Bound on one SQL statement's variables, for ``IN`` clauses over caller-supplied ids.
_SQL_VARIABLE_CHUNK = 500

#: ``error_code`` of a job cancelled because a later edit of its twin session superseded it.
SUPERSEDED_EDIT = "EDIT_SUPERSEDED"

#: ``error_code`` of a job that was running when the gateway running it stopped, as the gateway
#: that started after it recorded it (ADR-0016). The job has ended; it may be submitted again, or
#: resumed from the last checkpoint.
RESTART_INTERRUPTED = "RESTART_INTERRUPTED"

#: Columns the Digital Twin (ADR-0013) gave a job, with the default each takes when it is added
#: to the table of a database from an earlier schema release. They are the defaults of the
#: fields of ``JobRecord``, so such a job reads as it did: a job outside any twin session.
_TWIN_JOB_COLUMNS: tuple[tuple[str, str], ...] = (
    ("engine_backend", "TEXT NOT NULL DEFAULT 'python_ref'"),
    ("session_id", "TEXT"),
    ("edit_seq", "INTEGER"),
)

#: Columns Data Origin (ADR-0016) gave a run, each holding one tuple field of the ``RunManifest``
#: as canonical JSON. A run recorded before the column existed keeps ``NULL`` there and reads
#: its tracers from its manifest, where they were written all along.
_DATA_ORIGIN_RUN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("tracers", "TEXT"),
    ("tracer_fallback_reasons", "TEXT"),
)

#: Fields of a ``RunManifest`` that say on which machine a run was made and not what it computed.
#: A succeeded run offered again from a host with another GPU or another version of CUDA is the
#: same computation, and these are left out when the store decides whether a second attempt
#: computed something else for one run id.
_NOT_WHAT_THE_RUN_COMPUTED: frozenset[str] = frozenset({"gpu_model", "cuda_version"})


class ExperimentRow(NamedTuple):
    """One row of the experiments table with what became of its runs, for the console's views.

    ``updated_at`` is when the experiment last changed state — its finish, once it has
    ended — and the run counts come from the runs table at the moment of the read.
    """

    experiment_id: str
    status: str
    submitted_by_user_id: str | None
    created_at: str
    updated_at: str
    run_count: int
    succeeded_run_count: int


def _json_text(value: BaseModel | Mapping[str, Any]) -> str:
    """Canonical JSON for storage: key order can never leak into stored content."""
    return canonical_json_bytes(value).decode("utf-8")


def _tuple_text(values: Sequence[Any]) -> str:
    """Canonical JSON of a tuple field, as a column of the store keeps it."""
    return canonical_json_bytes(list(values)).decode("utf-8")


def _says_something_else(manifest: RunManifest, kept_json: str) -> bool:
    """Whether ``manifest`` says something else than the record whose JSON is ``kept_json``.

    The comparison is over what the record holds. A record written before a field was added to
    the manifest lacks that field, and a manifest made now carries it at its default: that is
    the same computation made again, not something else. Every field the record holds is
    compared, and so is one it holds that the manifest no longer has — except the fields that say
    on which machine a run was made (:data:`_NOT_WHAT_THE_RUN_COMPUTED`), which are compared
    nowhere: the same run made on another host computed the same thing.
    """
    kept = json.loads(kept_json)
    offered = json.loads(_json_text(manifest))
    not_computed = _NOT_WHAT_THE_RUN_COMPUTED
    held = {field: value for field, value in kept.items() if field not in not_computed}
    compared = {
        field: value
        for field, value in offered.items()
        if field in kept and field not in not_computed
    }
    return set(held) != set(compared) or canonical_json_bytes(compared) != canonical_json_bytes(
        held
    )


def _guarded[**P, R](
    func: Callable[Concatenate[SqliteArtifactStore, P], R],
) -> Callable[Concatenate[SqliteArtifactStore, P], R]:
    """Serialize access and surface SQLite failures as platform errors."""

    @wraps(func)
    def wrapper(self: SqliteArtifactStore, /, *args: P.args, **kwargs: P.kwargs) -> R:
        with self._lock:
            try:
                return func(self, *args, **kwargs)
            except sqlite3.Error as exc:
                raise WsimError(
                    f"store failure in {func.__name__}: {exc}",
                    details={"sqlite_error": type(exc).__name__},
                ) from exc

    return wrapper


class SqliteArtifactStore(ArtifactStore):
    """Authoritative SQLite metadata store with content-addressed artifact files.

    URIs handed out by :meth:`put_bytes` are store-relative POSIX paths, so records stay
    valid when the whole store directory is moved or copied between hosts.
    """

    def __init__(self, root: Path | str) -> None:
        self._root = Path(root).expanduser().resolve()
        self._root.mkdir(parents=True, exist_ok=True)
        # Before the database is touched: a store a newer version wrote is left as it is.
        refuse_newer_store(self._root)
        self._objects = ContentAddressedFiles(self._root)
        self._lock = threading.RLock()
        self._conn = self._open(self.db_path)
        # From here on this version writes the store, so it is the version that wrote it.
        mark_written_by(self._root, wsim.__version__)

    # -- lifecycle ---------------------------------------------------------

    @property
    def root(self) -> Path:
        """The resolved directory holding the database and all objects."""
        return self._root

    @property
    def db_path(self) -> Path:
        """Path of the authoritative SQLite database file."""
        return self._root / DB_FILENAME

    def __enter__(self) -> SqliteArtifactStore:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self._root)!r})"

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
            # The three steps that follow read the columns a table has and add the missing ones.
            # They run under the write lock: two processes opening one new store together
            # would otherwise both find a column missing, and the second would fail on adding
            # it again. Under the lock the second waits for the first, and then finds it there.
            conn.execute("BEGIN IMMEDIATE")
            try:
                identity.upgrade_schema(conn)
                upgrade_twin_job_columns(conn)
                upgrade_data_origin_run_columns(conn)
                upgrade_m5_scheduler_persistence(conn)
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    conn.rollback()
                raise
            conn.execute("COMMIT")
            if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                raise WsimError("SQLite refused to enable foreign key enforcement")
        except BaseException:
            conn.close()
            raise
        return conn

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Run one atomic read-modify-write transaction against other writers too.

        Other writers are excluded for the whole transaction, so a decision read from the
        database inside it holds until commit. A failed commit is rolled back as well, to
        leave no transaction open behind it.
        """
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
            self._conn.commit()
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                self._conn.rollback()
            raise

    # -- the Digital Twin: what a job keeps of its session and of the pipeline --

    @_guarded
    def record_job_stage_event(
        self, event: JobStageEvent, *, append: bool = False
    ) -> JobStageEvent:
        """Store one call record of the job pipeline; return it as the store keeps it.

        With ``append`` the record is a new one: ``event`` is inserted, the ``event_id`` it was
        built with is not kept, and the record returned carries the id the store gave it. A stage
        that has started is recorded so. Without ``append``, ``event`` replaces the record whose
        ``event_id`` it carries — the same job's, or the record is not found (404) — which is how
        a stage that has ended turns the record of its start into the record of the whole call.

        The job must be stored, and a run the record names must be stored too (:class:
        `ResourceNotFoundError` otherwise): a call record never outlives what it is about.
        """
        with self._write() as conn:
            if (
                conn.execute("SELECT 1 FROM jobs WHERE job_id=?", (event.job_id,)).fetchone()
                is None
            ):
                raise _not_found("job", job_id=event.job_id)
            if (
                event.run_id is not None
                and conn.execute("SELECT 1 FROM runs WHERE run_id=?", (event.run_id,)).fetchone()
                is None
            ):
                raise _not_found("run", run_id=event.run_id)
            values = (
                event.job_id,
                event.run_id,
                event.trace_id,
                event.stage,
                event.status,
                event.api_path,
                event.started_at,
                event.finished_at,
                event.elapsed_ms,
                _json_text(event.request_summary),
                _json_text(event.response_summary),
            )
            if append:
                cursor = conn.execute(
                    """INSERT INTO job_stage_events (job_id, run_id, trace_id, stage, status,
                           api_path, started_at, finished_at, elapsed_ms, request_json,
                           response_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    values,
                )
                event_id = cursor.lastrowid
            else:
                changed = conn.execute(
                    """UPDATE job_stage_events
                           SET job_id=?, run_id=?, trace_id=?, stage=?, status=?,
                           api_path=?, started_at=?, finished_at=?, elapsed_ms=?, request_json=?,
                           response_json=?
                       WHERE event_id=? AND job_id=?""",
                    (*values, event.event_id, event.job_id),
                )
                if changed.rowcount != 1:
                    raise _not_found("job stage event", event_id=event.event_id)
                event_id = event.event_id
            row = conn.execute(
                "SELECT * FROM job_stage_events WHERE event_id=?", (event_id,)
            ).fetchone()
        assert row is not None
        return _job_stage_event_from_row(row)

    @_guarded
    def list_job_stage_events(
        self,
        *,
        job_id: str | None = None,
        run_id: str | None = None,
        trace_id: str | None = None,
        submitted_by_user_id: str | None = None,
        limit: int = 1000,
    ) -> list[JobStageEvent]:
        """Call records of the job pipeline, oldest first, as the store keeps them.

        Each of ``job_id``, ``run_id`` and ``trace_id`` narrows the records to those that name
        it; none names every record. With ``submitted_by_user_id`` only the records of that
        user's jobs come back, so that a reader is never shown another user's call chain;
        without it come everyone's, which is an administrator's view.
        """
        clauses: list[str] = []
        parameters: dict[str, Any] = {"limit": limit}
        if job_id is not None:
            clauses.append("e.job_id=:job_id")
            parameters["job_id"] = job_id
        if run_id is not None:
            clauses.append("e.run_id=:run_id")
            parameters["run_id"] = run_id
        if trace_id is not None:
            clauses.append("e.trace_id=:trace_id")
            parameters["trace_id"] = trace_id
        if submitted_by_user_id is not None:
            clauses.append("j.submitted_by_user_id=:user_id")
            parameters["user_id"] = submitted_by_user_id
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"""SELECT e.* FROM job_stage_events e
                LEFT JOIN jobs j ON j.job_id = e.job_id
                {where} ORDER BY e.event_id LIMIT :limit""",
            parameters,
        ).fetchall()
        return [_job_stage_event_from_row(row) for row in rows]

    @_guarded
    def cancel_superseded_session_jobs(
        self, session_id: str, before_edit_seq: int
    ) -> list[JobRecord]:
        """Cancel the recomputations of a twin session that edit ``before_edit_seq`` superseded.

        These are the session's jobs whose ``edit_seq`` is lower, and that have not ended: the
        ones still pending and the ones running. They are all set to ``cancelled`` in one
        transaction, so that two edits arriving together each find the other's job either ended
        or still open, and each job is cancelled at most once. A job that already ended is left
        as it is, and so is every job of another session or of none. Returns the jobs as they
        stand after the cancellation.
        """
        still_open = (JobStatus.PENDING.value, JobStatus.RUNNING.value)
        with self._write() as conn:
            rows = conn.execute(
                """SELECT job_id, result_json FROM jobs
                   WHERE session_id=? AND edit_seq IS NOT NULL AND edit_seq < ?
                     AND status IN (?, ?)
                   ORDER BY edit_seq, job_id""",
                (session_id, before_edit_seq, *still_open),
            ).fetchall()
            cancelled: list[JobRecord] = []
            for row in rows:
                result = json.loads(row["result_json"])
                result.update({"reason": "superseded", "superseded_by_edit_seq": before_edit_seq})
                conn.execute(
                    f"""UPDATE jobs SET status=?, error_code=?, result_json=?,
                           updated_at={NOW_SQL}
                       WHERE job_id=? AND status IN (?, ?)""",
                    (
                        JobStatus.CANCELLED.value,
                        SUPERSEDED_EDIT,
                        _json_text(result),
                        row["job_id"],
                        *still_open,
                    ),
                )
                cancelled.append(
                    _job_from_row(
                        conn.execute(
                            "SELECT * FROM jobs WHERE job_id=?", (row["job_id"],)
                        ).fetchone()
                    )
                )
        return cancelled

    @_guarded
    def session_jobs(
        self, session_id: str, *, submitted_by_user_id: str | None = None
    ) -> list[JobRecord]:
        """The jobs of a twin session, oldest first.

        With ``submitted_by_user_id`` only the jobs that user submitted come back, which is what a
        reader of that user's session is shown; without it come the session's every job.
        """
        clauses = ["session_id=:session_id"]
        parameters: dict[str, Any] = {"session_id": session_id}
        if submitted_by_user_id is not None:
            clauses.append("submitted_by_user_id=:user_id")
            parameters["user_id"] = submitted_by_user_id
        rows = self._conn.execute(
            f"SELECT * FROM jobs WHERE {' AND '.join(clauses)} ORDER BY created_at, job_id",
            parameters,
        ).fetchall()
        return [_job_from_row(row) for row in rows]

    @_guarded
    def session_job_of_run(self, session_id: str, run_id: str) -> JobRecord | None:
        """The job of a twin session whose archived run is ``run_id``, or ``None`` when none is.

        A job names the run it produced as its target once it has succeeded; the newest such job
        of the session is the one, as a later job may have made the same run again.
        """
        row = self._conn.execute(
            """SELECT * FROM jobs
               WHERE session_id=? AND target_ref_id=? AND status='succeeded'
               ORDER BY edit_seq DESC, updated_at DESC LIMIT 1""",
            (session_id, run_id),
        ).fetchone()
        return None if row is None else _job_from_row(row)

    # -- content-addressed bytes -------------------------------------------

    @_guarded
    def put_bytes(self, category: str, data: bytes, suffix: str = ".bin") -> tuple[str, str]:
        """Write immutable bytes under ``category``; return ``(uri, sha256)``."""
        return self._objects.put(category, data, suffix)

    @_guarded
    def verify_file_sha256(self, uri: str, expected_sha256: str) -> Path:
        """Return the local path of ``uri`` once its content matches ``expected_sha256``."""
        return self._objects.verify(uri, expected_sha256)

    # -- assets ------------------------------------------------------------

    @_guarded
    def register_asset(
        self, asset: CollectedDataAsset, *, owner_user_id: str | None = None
    ) -> None:
        """Register an immutable asset version (idempotent for identical records).

        ``owner_user_id`` records the user the asset belongs to — the Web Console's
        uploader. Re-registering identical content changes nothing, its owner included:
        the first registration wins, so an owner cannot be reassigned by re-ingesting.
        """
        self._objects.verify(asset.uri, asset.sha256)
        with self._write() as conn:
            existing = conn.execute(
                "SELECT * FROM assets WHERE asset_id=? AND version=?",
                (asset.asset_id, asset.version),
            ).fetchone()
            if existing is not None:
                _reject_asset_version_conflict(existing, asset)
                return
            try:
                conn.execute(
                    """INSERT INTO assets (asset_id, version, kind, sha256, uri,
                           schema_version, has_ref_signal_s, has_noise_plus_interference,
                           has_full_psd, metadata_json, owner_user_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        asset.asset_id,
                        asset.version,
                        asset.kind.value,
                        asset.sha256,
                        asset.uri,
                        asset.schema_version,
                        int(asset.has_reference_signal_power_s),
                        int(asset.has_noise_plus_interference),
                        int(asset.has_full_psd),
                        _json_text({"source_note": asset.source_note, "unit_map": asset.unit_map}),
                        owner_user_id,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                # Writers are serialized by BEGIN IMMEDIATE, so the version row cannot have
                # appeared meanwhile: this is the UNIQUE(sha256) constraint on asset content.
                raise _content_already_registered(
                    conn, "asset", "assets", "asset_id", "sha256", asset.sha256
                ) from exc

    @_guarded
    def get_asset_owner(self, asset_id: str, version: str) -> str | None:
        """The user an asset version belongs to, or ``None`` when it has none (404 unknown).

        Reading the owner touches no bytes, so the gateway can decide who may use an asset
        without reading and hashing its file first.
        """
        row = self._conn.execute(
            "SELECT owner_user_id FROM assets WHERE asset_id=? AND version=?", (asset_id, version)
        ).fetchone()
        if row is None:
            raise _not_found("asset", asset_id=asset_id, version=version)
        owner: str | None = row["owner_user_id"]
        return owner

    @_guarded
    def get_asset_record(self, asset_id: str, version: str) -> AssetRecord:
        """The store's record of an asset version, without verifying its bytes (404 unknown)."""
        row = self._conn.execute(
            "SELECT * FROM assets WHERE asset_id=? AND version=?", (asset_id, version)
        ).fetchone()
        if row is None:
            raise _not_found("asset", asset_id=asset_id, version=version)
        return _asset_from_row(row)

    @_guarded
    def list_assets(self, *, owner_user_id: str | None = None) -> list[AssetRecord]:
        """The registered assets of one user, or every asset when no user is named.

        Ordered by ``(asset_id, version)``, so a listing never depends on row order.
        """
        if owner_user_id is None:
            rows = self._conn.execute("SELECT * FROM assets ORDER BY asset_id, version").fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM assets WHERE owner_user_id=? ORDER BY asset_id, version",
                (owner_user_id,),
            ).fetchall()
        return [_asset_from_row(row) for row in rows]

    @_guarded
    def claim_asset_owner(self, asset_id: str, version: str, owner_user_id: str) -> AssetRecord:
        """Record ``owner_user_id`` as the owner of an asset version registered without one.

        Set once: a version that already carries an owner keeps it, and a concurrent
        claimer of the same content loses silently — identical content is one asset, and
        its first claimant wins. Only the gateway's ingest path calls this, right after
        registration created the row (404 when the version is unknown).
        """
        with self._write() as conn:
            changed = conn.execute(
                """UPDATE assets SET owner_user_id=?
                   WHERE asset_id=? AND version=? AND owner_user_id IS NULL""",
                (owner_user_id, asset_id, version),
            )
            if changed.rowcount == 0:
                _require_asset(conn, asset_id, version)
        return self.get_asset_record(asset_id, version)

    @_guarded
    def get_asset(self, asset_id: str, version: str) -> CollectedDataAsset:
        """Return a registered asset after verifying its bytes (404 when unknown)."""
        row = self._conn.execute(
            "SELECT * FROM assets WHERE asset_id=? AND version=?", (asset_id, version)
        ).fetchone()
        if row is None:
            raise _not_found("asset", asset_id=asset_id, version=version)
        asset = CollectedDataAsset(
            asset_id=row["asset_id"],
            version=row["version"],
            kind=DataAssetKind(row["kind"]),
            uri=row["uri"],
            sha256=row["sha256"],
            schema_version=row["schema_version"],
            unit_map=_metadata_field(row["metadata_json"], "unit_map"),
            has_reference_signal_power_s=bool(row["has_ref_signal_s"]),
            has_noise_plus_interference=bool(row["has_noise_plus_interference"]),
            has_full_psd=bool(row["has_full_psd"]),
            source_note=_metadata_field(row["metadata_json"], "source_note"),
        )
        self._objects.verify(asset.uri, asset.sha256)
        return asset

    # -- presets & plugins -------------------------------------------------

    @_guarded
    def register_preset(self, preset: ScenarioPreset) -> str:
        """Register an immutable preset version; return its canonical ``sha256``."""
        digest = sha256_canonical(preset)
        with self._write() as conn:

            def insert() -> None:
                conn.execute(
                    """INSERT INTO presets (preset_id, version, sha256, spec_json)
                       VALUES (?, ?, ?, ?)""",
                    (preset.preset_id, preset.version, digest, _json_text(preset)),
                )

            self._register_immutable_version(
                conn,
                "preset",
                "presets",
                "preset_id",
                preset.preset_id,
                preset.version,
                digest,
                insert,
            )
        return digest

    @_guarded
    def get_preset(self, preset_id: str, version: str) -> ScenarioPreset:
        row = self._conn.execute(
            "SELECT spec_json FROM presets WHERE preset_id=? AND version=?", (preset_id, version)
        ).fetchone()
        if row is None:
            raise _not_found("preset", preset_id=preset_id, version=version)
        return ScenarioPreset.model_validate_json(row["spec_json"])

    @_guarded
    def list_presets(self) -> list[tuple[str, str, str]]:
        """Return ``(preset_id, version, sha256)`` in deterministic order."""
        rows = self._conn.execute(
            "SELECT preset_id, version, sha256 FROM presets ORDER BY preset_id, version"
        ).fetchall()
        return [(row["preset_id"], row["version"], row["sha256"]) for row in rows]

    @_guarded
    def register_plugin(self, manifest: PluginManifest) -> str:
        """Register an immutable plugin version; return its canonical manifest ``sha256``."""
        digest = sha256_canonical(manifest)
        with self._write() as conn:

            def insert() -> None:
                conn.execute(
                    """INSERT INTO plugins (plugin_id, version, kind, engine_cap_api,
                           deps_lock_hash, manifest_sha256, manifest_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        manifest.plugin_id,
                        manifest.version,
                        manifest.kind.value,
                        manifest.engine_capability_api,
                        manifest.dependencies_lock_hash,
                        digest,
                        _json_text(manifest),
                    ),
                )

            self._register_immutable_version(
                conn,
                "plugin",
                "plugins",
                "plugin_id",
                manifest.plugin_id,
                manifest.version,
                digest,
                insert,
                digest_column="manifest_sha256",
                table_id_column="plugin_id",
            )
        return digest

    @_guarded
    def get_plugin(self, plugin_id: str, version: str) -> PluginManifest:
        row = self._conn.execute(
            "SELECT manifest_json FROM plugins WHERE plugin_id=? AND version=?",
            (plugin_id, version),
        ).fetchone()
        if row is None:
            raise _not_found("plugin", plugin_id=plugin_id, version=version)
        return PluginManifest.model_validate_json(row["manifest_json"])

    # -- materialization cache ---------------------------------------------

    @_guarded
    def get_cached_ir(self, cache_key_sha256: str) -> MaterializedIrArtifact | None:
        """Return the cached IR for a key (``cache_hit=True``) after verifying its bytes."""
        row = self._conn.execute(
            "SELECT * FROM materialization_cache WHERE cache_key_sha256=?", (cache_key_sha256,)
        ).fetchone()
        if row is None:
            return None
        try:
            artifact = MaterializedIrArtifact(
                ir_id=row["ir_id"],
                kind=MaterializedIrKind(row["ir_kind"]),
                ir_schema_version=row["ir_schema_version"],
                cache_key_sha256=row["cache_key_sha256"],
                artifact_sha256=row["artifact_sha256"],
                uri=row["uri"],
                cache_hit=True,
            )
        except (ValidationError, ValueError) as exc:
            raise ArtifactIntegrityError(
                f"cached IR record for cache key {cache_key_sha256} is malformed",
                details={"cache_key_sha256": cache_key_sha256, "reason": "malformed_record"},
            ) from exc
        self._objects.verify(artifact.uri, artifact.artifact_sha256)
        return artifact

    @_guarded
    def put_cached_ir(
        self,
        artifact: MaterializedIrArtifact,
        plugin_id: str,
        plugin_version: str,
        hardware_profile_tag: str,
    ) -> None:
        """Record a materialization result for its cache key (refreshes an existing entry).

        The plugin version must already be registered; otherwise the live foreign key on
        ``materialization_cache`` would dangle and :class:`ResourceNotFoundError` is raised.
        """
        self._objects.verify(artifact.uri, artifact.artifact_sha256)
        with self._write() as conn:
            try:
                conn.execute(
                    """INSERT INTO materialization_cache (cache_key_sha256, plugin_id,
                           plugin_version, ir_id, ir_kind, ir_schema_version, artifact_sha256,
                           uri, hardware_profile)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(cache_key_sha256) DO UPDATE SET
                           plugin_id=excluded.plugin_id,
                           plugin_version=excluded.plugin_version,
                           ir_id=excluded.ir_id,
                           ir_kind=excluded.ir_kind,
                           ir_schema_version=excluded.ir_schema_version,
                           artifact_sha256=excluded.artifact_sha256,
                           uri=excluded.uri,
                           hardware_profile=excluded.hardware_profile,
                           created_at="""
                    + NOW_SQL,
                    (
                        artifact.cache_key_sha256,
                        plugin_id,
                        plugin_version,
                        artifact.ir_id,
                        artifact.kind.value,
                        artifact.ir_schema_version,
                        artifact.artifact_sha256,
                        artifact.uri,
                        hardware_profile_tag,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise _not_found(
                    "plugin",
                    hint="register the plugin manifest before caching its output",
                    plugin_id=plugin_id,
                    version=plugin_version,
                ) from exc

    # -- build plans -------------------------------------------------------

    @_guarded
    def save_build_plan(self, plan: BuildPlan) -> None:
        """Persist a build plan (idempotent for an identical plan under the same digest)."""
        plan_json = _json_text(plan)
        with self._write() as conn:
            existing = conn.execute(
                "SELECT plan_json FROM build_plans WHERE build_plan_digest=?",
                (plan.build_plan_digest,),
            ).fetchone()
            if existing is not None:
                if existing["plan_json"] != plan_json:
                    raise ArtifactIntegrityError(
                        f"build plan {plan.build_plan_digest} is already stored with different"
                        " content; a digest must always denote the same plan",
                        details={
                            "build_plan_digest": plan.build_plan_digest,
                            "reason": "immutable_digest_conflict",
                        },
                    )
                return
            conn.execute(
                """INSERT INTO build_plans (build_plan_digest, scenario_id, scenario_digest,
                       engine_cap_api, confidence_level, plan_json)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    plan.build_plan_digest,
                    plan.expanded_scenario.scenario_id,
                    plan.scenario_canonical_digest,
                    plan.engine_capability_api,
                    plan.confidence_level.value,
                    plan_json,
                ),
            )

    @_guarded
    def get_build_plan(self, build_plan_digest: str) -> BuildPlan:
        row = self._conn.execute(
            "SELECT plan_json FROM build_plans WHERE build_plan_digest=?", (build_plan_digest,)
        ).fetchone()
        if row is None:
            raise _not_found("build plan", build_plan_digest=build_plan_digest)
        return BuildPlan.model_validate_json(row["plan_json"])

    # -- experiments -------------------------------------------------------

    @_guarded
    def save_experiment(self, spec: ExperimentSpec, status: str) -> None:
        """Create or update an experiment record together with its lifecycle ``status``."""
        scenario_ref = f"{spec.scenario.scenario_id}@{spec.scenario.version}"
        with self._write() as conn:
            conn.execute(
                f"""INSERT INTO experiments (experiment_id, scenario_ref, status, baseline_run_id,
                           spec_json)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(experiment_id) DO UPDATE SET
                           scenario_ref=excluded.scenario_ref,
                           status=excluded.status,
                           baseline_run_id=excluded.baseline_run_id,
                           spec_json=excluded.spec_json,
                           updated_at={NOW_SQL}""",
                (
                    spec.experiment_id,
                    scenario_ref,
                    status,
                    spec.baseline_run_id,
                    _json_text(spec),
                ),
            )

    @_guarded
    def update_experiment_status(self, experiment_id: str, status: str) -> None:
        with self._write() as conn:
            changed = conn.execute(
                f"UPDATE experiments SET status=?, updated_at={NOW_SQL} WHERE experiment_id=?",
                (status, experiment_id),
            )
            if changed.rowcount == 0:
                raise _not_found("experiment", experiment_id=experiment_id)

    @_guarded
    def get_experiment(self, experiment_id: str) -> tuple[ExperimentSpec, str]:
        """Return ``(spec, status)`` of an experiment (404 when unknown)."""
        row = self._conn.execute(
            "SELECT spec_json, status FROM experiments WHERE experiment_id=?", (experiment_id,)
        ).fetchone()
        if row is None:
            raise _not_found("experiment", experiment_id=experiment_id)
        return ExperimentSpec.model_validate_json(row["spec_json"]), row["status"]

    @_guarded
    def list_experiments(self) -> list[tuple[str, str]]:
        """Return ``(experiment_id, status)`` for every experiment, ordered by id."""
        rows = self._conn.execute(
            "SELECT experiment_id, status FROM experiments ORDER BY experiment_id"
        ).fetchall()
        return [(row["experiment_id"], row["status"]) for row in rows]

    @_guarded
    def get_experiment_row(self, experiment_id: str) -> ExperimentRow:
        """Return one experiment's row for the console's detail view (404 when unknown).

        The row carries the experiment's own fields — status, submitting user, and the
        timestamps it was created at and last changed at (its finish, once it has ended) —
        with how many runs it archived and how many of those succeeded.
        """
        row = self._conn.execute(
            """SELECT e.experiment_id AS experiment_id, e.status AS status,
                      e.submitted_by_user_id AS submitted_by_user_id,
                      e.created_at AS created_at, e.updated_at AS updated_at,
                      COUNT(r.run_id) AS run_count,
                      COALESCE(SUM(CASE WHEN r.status = :succeeded THEN 1 ELSE 0 END), 0)
                          AS succeeded_run_count
               FROM experiments e
               LEFT JOIN runs r ON r.experiment_id = e.experiment_id
               WHERE e.experiment_id = :experiment_id
               GROUP BY e.experiment_id""",
            {"experiment_id": experiment_id, "succeeded": RunnerState.SUCCEEDED.value},
        ).fetchone()
        if row is None:
            raise _not_found("experiment", experiment_id=experiment_id)
        return ExperimentRow(
            experiment_id=row["experiment_id"],
            status=row["status"],
            submitted_by_user_id=row["submitted_by_user_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            run_count=int(row["run_count"]),
            succeeded_run_count=int(row["succeeded_run_count"]),
        )

    @_guarded
    def list_experiment_rows(
        self, *, user_id: str | None = None, limit: int, before: str | None = None
    ) -> list[ExperimentRow]:
        """Return experiments with their run counts, newest first, for the console's listing.

        With ``user_id`` only that user's experiments come back; with ``None`` every
        experiment of the host does, the unowned ones included — the administrator's view.
        An experiment that predates any user has no submitting user, so a user's listing
        never shows it. ``before`` is the ``experiment_id`` of the last experiment of the
        previous page (404 when it names no experiment).
        """
        if before is not None:
            cursor = self._conn.execute(
                "SELECT created_at FROM experiments WHERE experiment_id=?", (before,)
            ).fetchone()
            if cursor is None:
                raise _not_found(
                    "experiment", experiment_id=before, hint="before names an existing experiment"
                )
        rows = self._conn.execute(
            """SELECT e.experiment_id AS experiment_id, e.status AS status,
                      e.submitted_by_user_id AS submitted_by_user_id,
                      e.created_at AS created_at, e.updated_at AS updated_at,
                      COUNT(r.run_id) AS run_count,
                      COALESCE(SUM(CASE WHEN r.status = :succeeded THEN 1 ELSE 0 END), 0)
                          AS succeeded_run_count
               FROM experiments e
               LEFT JOIN runs r ON r.experiment_id = e.experiment_id
               WHERE (:user_id IS NULL OR e.submitted_by_user_id = :user_id)
                 AND (:before IS NULL OR
                      (e.created_at < :cursor
                       OR (e.created_at = :cursor AND e.experiment_id < :experiment_id)))
               GROUP BY e.experiment_id
               ORDER BY e.created_at DESC, e.experiment_id DESC
               LIMIT :limit""",
            {
                "user_id": user_id,
                "before": before,
                "cursor": None if before is None else cursor["created_at"],
                "experiment_id": before,
                "limit": limit,
                "succeeded": RunnerState.SUCCEEDED.value,
            },
        ).fetchall()
        return [
            ExperimentRow(
                experiment_id=row["experiment_id"],
                status=row["status"],
                submitted_by_user_id=row["submitted_by_user_id"],
                created_at=row["created_at"],
                updated_at=row["updated_at"],
                run_count=int(row["run_count"]),
                succeeded_run_count=int(row["succeeded_run_count"]),
            )
            for row in rows
        ]

    @_guarded
    def set_experiment_owner(self, experiment_id: str, user_id: str) -> None:
        """Attribute the experiment to the user whose job produced it (a no-op with no row).

        The gateway calls this once the experiment's row exists — the scheduler saves it
        while the job runs, whatever the experiment made of its runs. Until then the
        experiment belongs to nobody, and only an administrator could see it.
        """
        with self._write() as conn:
            identity.set_experiment_owner(conn, experiment_id, user_id)

    @_guarded
    def newest_experiment_job(self, experiment_id: str) -> JobRecord | None:
        """The newest experiment job whose target is this experiment, or ``None``.

        A job's result records which run each sweep point produced — the only place that
        mapping is written down — so the console's experiment detail reads its variants
        from the newest such job (see ``wsim.store.identity.newest_experiment_job``).
        """
        row = identity.newest_experiment_job(self._conn, experiment_id)
        return None if row is None else _job_from_row(row)

    # -- runs --------------------------------------------------------------

    @_guarded
    def save_run_manifest(self, manifest: RunManifest) -> None:
        """Create or update the manifest of one run.

        The referenced build plan, experiment, and parent run must already be stored;
        dangling references raise :class:`ResourceNotFoundError` through the schema's
        foreign keys.

        A run that has succeeded is kept as it was recorded. A later attempt at the same run
        that stopped early — cancelled, timed out, failed — does not replace it
        (:class:`ArtifactIntegrityError`, 409), and neither does one that succeeded with other
        content: a run's id names one result, and overwriting it would hide that the second
        attempt computed something else. Saving the very same record again changes nothing. The
        GPU and the CUDA version a manifest names are not content — they say on which machine the
        run was made — so a second attempt from another host is the same run, and the record keeps
        naming the machine of the first.
        """
        with self._write() as conn:
            kept = conn.execute(
                "SELECT status, manifest_json FROM runs WHERE run_id=?", (manifest.run_id,)
            ).fetchone()
            if kept is not None and kept["status"] == RunnerState.SUCCEEDED.value:
                if manifest.runner_state is not RunnerState.SUCCEEDED:
                    raise ArtifactIntegrityError(
                        f"run {manifest.run_id!r} has succeeded and is kept as it was recorded;"
                        f" a manifest that ended in {manifest.runner_state.value} does not replace"
                        " it",
                        details={
                            "run_id": manifest.run_id,
                            "kept": RunnerState.SUCCEEDED.value,
                            "offered": manifest.runner_state.value,
                            "reason": "succeeded_run_protected",
                        },
                    )
                if _says_something_else(manifest, kept["manifest_json"]):
                    raise ArtifactIntegrityError(
                        f"run {manifest.run_id!r} has succeeded and is kept as it was recorded; a"
                        " second attempt computed something else for the same run id",
                        details={"run_id": manifest.run_id, "reason": "succeeded_run_immutable"},
                    )
                return
            try:
                conn.execute(
                    """INSERT INTO runs (run_id, build_plan_digest, experiment_id, parent_run_id,
                           cpu_arch, gpu_model, cuda_version, replay_mode, status,
                           termination_reason, confidence_level, tracers,
                           tracer_fallback_reasons, manifest_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(run_id) DO UPDATE SET
                           build_plan_digest=excluded.build_plan_digest,
                           experiment_id=excluded.experiment_id,
                           parent_run_id=excluded.parent_run_id,
                           cpu_arch=excluded.cpu_arch,
                           gpu_model=excluded.gpu_model,
                           cuda_version=excluded.cuda_version,
                           replay_mode=excluded.replay_mode,
                           status=excluded.status,
                           termination_reason=excluded.termination_reason,
                           confidence_level=excluded.confidence_level,
                           tracers=excluded.tracers,
                           tracer_fallback_reasons=excluded.tracer_fallback_reasons,
                           manifest_json=excluded.manifest_json""",
                    (
                        manifest.run_id,
                        manifest.build_plan_digest,
                        manifest.experiment_id,
                        manifest.parent_run_id,
                        manifest.cpu_arch.value,
                        manifest.gpu_model,
                        manifest.cuda_version,
                        manifest.replay_mode.value,
                        manifest.runner_state.value,
                        manifest.termination_reason,
                        manifest.confidence_level.value,
                        _tuple_text(manifest.tracers),
                        _tuple_text(manifest.tracer_fallback_reasons),
                        _json_text(manifest),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise _missing_run_reference(
                    conn,
                    manifest.build_plan_digest,
                    manifest.experiment_id,
                    manifest.parent_run_id,
                ) from exc

    @_guarded
    def get_run_manifest(self, run_id: str) -> RunManifest:
        row = self._conn.execute(
            "SELECT manifest_json FROM runs WHERE run_id=?", (run_id,)
        ).fetchone()
        if row is None:
            raise _not_found("run", run_id=run_id)
        return RunManifest.model_validate_json(row["manifest_json"])

    @_guarded
    def list_runs(self, experiment_id: str | None = None) -> list[RunManifest]:
        """Return run manifests in submission order, optionally filtered by experiment."""
        if experiment_id is None:
            rows = self._conn.execute(
                "SELECT manifest_json FROM runs ORDER BY created_at, run_id"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT manifest_json FROM runs WHERE experiment_id=? ORDER BY created_at, run_id",
                (experiment_id,),
            ).fetchall()
        return [RunManifest.model_validate_json(row["manifest_json"]) for row in rows]

    @_guarded
    def list_run_manifests_page(
        self,
        *,
        run_ids: Sequence[str] | None = None,
        limit: int,
        before: str | None = None,
    ) -> list[RunManifest]:
        """Return run manifests newest first — every run of the host, or only the named ones.

        With ``run_ids`` only those runs come back, in newest-first order regardless of
        how the ids were given; this is how the console lists one user's runs, from the
        run ids their jobs name. ``before`` is the ``run_id`` of the last run of the
        previous page; only runs older than it come back (404 when it names no run).
        """
        if before is not None:
            cursor = self._conn.execute(
                "SELECT created_at FROM runs WHERE run_id=?", (before,)
            ).fetchone()
            if cursor is None:
                raise _not_found("run", run_id=before, hint="before names an existing run")
        cursor_created_at = None if before is None else cursor["created_at"]
        page: list[sqlite3.Row] = []
        if run_ids is None:
            page = self._runs_page_query(
                limit=limit, before=before, cursor_created_at=cursor_created_at
            )
        else:
            # SQLite bounds the variables of one statement, and a user with many jobs may
            # name many runs: ask per chunk and merge the pages into one.
            unique_ids = list(dict.fromkeys(run_ids))
            for chunk_start in range(0, len(unique_ids), _SQL_VARIABLE_CHUNK):
                page.extend(
                    self._runs_page_query(
                        limit=limit,
                        before=before,
                        cursor_created_at=cursor_created_at,
                        chunk=unique_ids[chunk_start : chunk_start + _SQL_VARIABLE_CHUNK],
                    )
                )
        page.sort(key=lambda row: (row["created_at"], row["run_id"]), reverse=True)
        return [RunManifest.model_validate_json(row["manifest_json"]) for row in page[:limit]]

    def _runs_page_query(
        self,
        *,
        limit: int,
        before: str | None,
        cursor_created_at: str | None,
        chunk: Sequence[str] | None = None,
    ) -> list[sqlite3.Row]:
        """One page of the runs table, newest first, within one chunk of named ids."""
        clauses: list[str] = []
        parameters: dict[str, Any] = {"limit": limit}
        if before is not None:
            clauses.append("(created_at < :cursor OR (created_at = :cursor AND run_id < :before))")
            parameters["cursor"] = cursor_created_at
            parameters["before"] = before
        if chunk is not None:
            names = [f"id{i}" for i in range(len(chunk))]
            clauses.append(f"run_id IN ({', '.join(f':{name}' for name in names)})")
            parameters.update(dict(zip(names, chunk, strict=True)))
        where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
        return self._conn.execute(
            f"""SELECT manifest_json, created_at, run_id FROM runs {where}"""
            """ORDER BY created_at DESC, run_id DESC LIMIT :limit""",
            parameters,
        ).fetchall()

    # -- jobs --------------------------------------------------------------

    @_guarded
    def save_job(self, job: JobRecord) -> None:
        """Create a job, or update it when its ``job_id`` and ``idempotency_key`` match.

        An idempotency key is claimed by exactly one job. A different job presenting an
        already-claimed key, or an existing job presenting a different key, raises
        :class:`IdempotencyConflictError` (409) and changes nothing. A job naming a
        submitting user that is not registered raises :class:`ResourceNotFoundError`.
        """
        with self._write() as conn:
            existing = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job.job_id,)).fetchone()
            if existing is not None:
                if existing["idempotency_key"] != job.idempotency_key:
                    raise IdempotencyConflictError(
                        f"job {job.job_id!r} is already bound to idempotency key"
                        f" {existing['idempotency_key']!r}; it cannot be saved under"
                        f" {job.idempotency_key!r}",
                        details={
                            "job_id": job.job_id,
                            "bound_idempotency_key": existing["idempotency_key"],
                            "offered_idempotency_key": job.idempotency_key,
                        },
                    )
                try:
                    conn.execute(
                        f"""UPDATE jobs SET idempotency_key=?, job_kind=?, target_ref_id=?,
                                submitted_host=?, status=?, error_code=?, result_json=?,
                                submitted_by_user_id=?, engine_backend=?, session_id=?, edit_seq=?,
                                updated_at={NOW_SQL}
                            WHERE job_id=?""",
                        _job_values(job),
                    )
                except sqlite3.IntegrityError as exc:
                    raise _unknown_job_user(job) from exc
                return
            claimant = conn.execute(
                "SELECT job_id FROM jobs WHERE idempotency_key=?", (job.idempotency_key,)
            ).fetchone()
            if claimant is not None:
                raise _idempotency_conflict(job.idempotency_key, claimant["job_id"], job.job_id)
            try:
                conn.execute(
                    """INSERT INTO jobs (idempotency_key, job_kind, target_ref_id,
                           submitted_host, status, error_code, result_json,
                           submitted_by_user_id, engine_backend, session_id, edit_seq, job_id)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    _job_values(job),
                )
            except sqlite3.IntegrityError as exc:
                raise _unknown_job_user(job) from exc

    @_guarded
    def get_job(self, job_id: str) -> JobRecord:
        row = self._conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        if row is None:
            raise _not_found("job", job_id=job_id)
        return _job_from_row(row)

    @_guarded
    def get_job_by_idempotency_key(self, idempotency_key: str) -> JobRecord | None:
        row = self._conn.execute(
            "SELECT * FROM jobs WHERE idempotency_key=?", (idempotency_key,)
        ).fetchone()
        return None if row is None else _job_from_row(row)

    @_guarded
    def list_jobs(
        self,
        user_id: str,
        *,
        status: JobStatus | None = None,
        limit: int,
        before: str | None = None,
    ) -> list[JobRecord]:
        """Return one user's jobs, newest first, optionally filtered by ``status``.

        ``before`` is the ``job_id`` of the last job of the previous page; only jobs
        older than it come back (404 when it names no job). A user never sees another
        user's jobs, and jobs with no submitting user belong to nobody until the first
        administrator claims them.
        """
        return [
            _job_from_row(row)
            for row in identity.list_jobs(
                self._conn, user_id, status=status, limit=limit, before=before
            )
        ]

    @_guarded
    def claim_pending_job(self, job_id: str) -> bool:
        """Take a job out of the queue to run it: ``True`` if it was pending and is now running.

        The status is changed and read in one statement, so the claim and whatever else was
        done to the job — a later edit of its session cancelling it while it waited — happen in
        a known order. A job that is no longer pending is not claimed: a cancelled one stays
        cancelled, and a running one is not started twice.
        """
        with self._write() as conn:
            changed = conn.execute(
                f"UPDATE jobs SET status=?, updated_at={NOW_SQL} WHERE job_id=? AND status=?",
                (JobStatus.RUNNING.value, job_id, JobStatus.PENDING.value),
            )
            return changed.rowcount == 1

    @_guarded
    def finish_running_job(
        self,
        job_id: str,
        *,
        status: JobStatus,
        error_code: str | None,
        result: Mapping[str, Any],
        target_ref_id: str | None,
    ) -> bool:
        """Record how a running job ended, in one statement; ``True`` if the record took effect.

        The end is written only where the job is still running, and whether it was is read in the
        same statement. So a job cancelled while it ran — a later edit of its session superseded
        it — stays cancelled, whatever the caller read a moment before: reading a job and then
        saving a copy of it would write ``succeeded`` over a cancellation that landed in between.
        A job that is pending, or has already ended by another hand, is not ended here.

        ``result`` replaces what the job's record held, as :meth:`save_job` would write it.
        """
        with self._write() as conn:
            changed = conn.execute(
                f"""UPDATE jobs SET status=?, error_code=?, result_json=?, target_ref_id=?,
                           updated_at={NOW_SQL}
                    WHERE job_id=? AND status=?""",
                (
                    status.value,
                    error_code,
                    canonical_json_bytes(dict(result)).decode("utf-8"),
                    target_ref_id,
                    job_id,
                    JobStatus.RUNNING.value,
                ),
            )
            return changed.rowcount == 1

    @_guarded
    def interrupt_running_jobs(self) -> list[JobRecord]:
        """Record that the gateway running every job still marked running has stopped.

        Called once as a gateway starts, before it admits a job: a job recorded as running then
        was running when the gateway before it stopped, and nothing is left to end it. Each is
        marked ``failed`` with the ``error_code`` :data:`RESTART_INTERRUPTED` in one transaction;
        the rest of its record is left as it was. The job has ended, so it may be submitted again,
        or resumed from the last checkpoint. A job that is pending, or that already ended, is not
        touched. An experiment whose job is marked here is marked ``failed`` too, in the same
        transaction, as it would have been had its job ended as failed.

        Returns the jobs as they stand after the mark.
        """
        with self._write() as conn:
            running = conn.execute(
                "SELECT job_id FROM jobs WHERE status=?", (JobStatus.RUNNING.value,)
            ).fetchall()
            if not running:
                return []
            # The experiment's lifecycle is ``running`` until its job ends it (see
            # ``wsim.scheduler``): an experiment whose job is marked here ended as failed.
            conn.execute(
                f"""UPDATE experiments SET status='failed', updated_at={NOW_SQL}
                    WHERE status='running' AND experiment_id IN
                        (SELECT target_ref_id FROM jobs WHERE status=? AND job_kind=?)""",
                (JobStatus.RUNNING.value, JobKind.EXPERIMENT.value),
            )
            conn.execute(
                f"""UPDATE jobs SET status=?, error_code=?, updated_at={NOW_SQL}
                    WHERE status=?""",
                (JobStatus.FAILED.value, RESTART_INTERRUPTED, JobStatus.RUNNING.value),
            )
            marked = [
                conn.execute("SELECT * FROM jobs WHERE job_id=?", (row["job_id"],)).fetchone()
                for row in running
            ]
        return [_job_from_row(row) for row in marked]

    @_guarded
    def save_job_request_payload(self, job_id: str, request_json: str | None) -> None:
        """Persist the serialized submission request of ``job_id`` for restart recovery."""
        with self._write() as conn:
            conn.execute(
                f"UPDATE jobs SET request_json=?, updated_at={NOW_SQL} WHERE job_id=?",
                (request_json, job_id),
            )

    @_guarded
    def list_pending_jobs_for_recovery(self) -> list[tuple[JobRecord, str | None]]:
        """Return all ``PENDING`` jobs in creation order with their stored request payload."""
        rows = self._conn.execute(
            "SELECT * FROM jobs WHERE status=? ORDER BY rowid ASC",
            (JobStatus.PENDING.value,),
        ).fetchall()
        return [(_job_from_row(row), row["request_json"]) for row in rows]

    @_guarded
    def interrupt_pending_jobs(self, job_ids: Sequence[str]) -> list[JobRecord]:
        """Mark unrecoverable ``PENDING`` jobs left from a prior gateway process as failed."""
        if not job_ids:
            return []
        marked: list[JobRecord] = []
        with self._write() as conn:
            for job_id in job_ids:
                changed = conn.execute(
                    f"""UPDATE jobs SET status=?, error_code=?, updated_at={NOW_SQL}
                        WHERE job_id=? AND status=?""",
                    (
                        JobStatus.FAILED.value,
                        RESTART_INTERRUPTED,
                        job_id,
                        JobStatus.PENDING.value,
                    ),
                )
                if changed.rowcount == 1:
                    row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
                    if row is not None:
                        marked.append(_job_from_row(row))
        return marked

    @_guarded
    def cancel_job(self, job_id: str) -> tuple[JobRecord, bool]:
        """Transition a ``PENDING`` or ``RUNNING`` job to ``CANCELLED`` atomically.

        Returns ``(record, changed)``; raises ``ResourceNotFoundError`` if unknown.
        """
        with self._write() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if row is None:
                raise ResourceNotFoundError(
                    f"job job_id={job_id!r} is not registered", details={"job_id": job_id}
                )
            current = _job_from_row(row)
            if current.status not in {JobStatus.PENDING, JobStatus.RUNNING}:
                return current, False
            conn.execute(
                f"""UPDATE jobs SET status=?, error_code=?, updated_at={NOW_SQL}
                    WHERE job_id=? AND status IN (?, ?)""",
                (
                    JobStatus.CANCELLED.value,
                    "JOB_CANCELLED",
                    job_id,
                    JobStatus.PENDING.value,
                    JobStatus.RUNNING.value,
                ),
            )
            updated = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            assert updated is not None
            return _job_from_row(updated), True

    @_guarded
    def get_scheduler_settings(self) -> dict[str, Any]:
        """Read persisted scheduler control settings (``max_job_workers``, ``paused``)."""
        rows = self._conn.execute("SELECT key, value_json FROM scheduler_settings").fetchall()
        return {str(row["key"]): json.loads(row["value_json"]) for row in rows}

    @_guarded
    def save_scheduler_settings(
        self, *, max_job_workers: int | None = None, paused: bool | None = None
    ) -> None:
        """Persist scheduler control settings across gateway restarts."""
        updates: list[tuple[str, Any]] = []
        if max_job_workers is not None:
            updates.append(("max_job_workers", int(max_job_workers)))
        if paused is not None:
            updates.append(("paused", bool(paused)))
        if not updates:
            return
        with self._write() as conn:
            for key, value in updates:
                conn.execute(
                    """INSERT INTO scheduler_settings (key, value_json) VALUES (?, ?)
                       ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json""",
                    (key, json.dumps(value)),
                )

    @_guarded
    def count_jobs(self, *, status: JobStatus | None = None, user_id: str | None = None) -> int:
        """Count jobs host-wide or of one user, optionally restricted to one status.

        The host status page counts pending and running jobs host-wide; a user's own
        views count their jobs the same way.
        """
        return identity.count_jobs(self._conn, status=status, user_id=user_id)

    @_guarded
    def assign_unowned_jobs_to_user(self, user_id: str) -> int:
        """Give every job with no submitting user to ``user_id``; return how many.

        Called once when the first administrator is created, so jobs that predate any
        user belong to that administrator; a second call finds none left to claim.
        """
        with self._write() as conn:
            return identity.assign_unowned_jobs_to_user(conn, user_id)

    @_guarded
    def list_all_jobs(
        self, *, status: JobStatus | None = None, limit: int, before: str | None = None
    ) -> list[JobRecord]:
        """Return every job of the host, newest first, optionally filtered by ``status``.

        This is the administrator's view of the jobs listing: every user's jobs, and the
        jobs that predate any user. ``before`` is the ``job_id`` of the last job of the
        previous page (404 when it names no job).
        """
        return [
            _job_from_row(row)
            for row in identity.list_all_jobs(self._conn, status=status, limit=limit, before=before)
        ]

    # -- users, access tokens, sessions, audit records ---------------------

    @_guarded
    def create_user(self, username: str, password_hash: str, *, is_admin: bool) -> UserRecord:
        """Create one account (422 when the username is taken, case-insensitively)."""
        with self._write() as conn:
            return identity.create_user(conn, username, password_hash, is_admin=is_admin)

    @_guarded
    def get_user(self, user_id: str) -> UserRecord:
        """Return one account (404 when unknown)."""
        return identity.get_user(self._conn, user_id)

    @_guarded
    def get_user_by_username(self, username: str) -> UserRecord | None:
        """Return the account with this username, matched without regard to case."""
        return identity.get_user_by_username(self._conn, username)

    @_guarded
    def set_user_password(self, user_id: str, password_hash: str) -> None:
        """Replace one account's password hash (404 when unknown)."""
        with self._write() as conn:
            identity.set_user_password(conn, user_id, password_hash)

    @_guarded
    def set_user_active(self, user_id: str, is_active: bool) -> None:
        """Activate or deactivate one account (404 when unknown)."""
        with self._write() as conn:
            identity.set_user_active(conn, user_id, is_active)

    @_guarded
    def set_user_admin(self, user_id: str, is_admin: bool) -> None:
        """Grant or withdraw the administrator role (404 when unknown)."""
        with self._write() as conn:
            identity.set_user_admin(conn, user_id, is_admin)

    @_guarded
    def list_users(self) -> list[UserRecord]:
        """Return every account, ordered by username without regard to case."""
        return identity.list_users(self._conn)

    @_guarded
    def count_users(self) -> int:
        """Return how many accounts exist."""
        return identity.count_users(self._conn)

    @_guarded
    def create_access_token(self, user_id: str, token_hash: str, name: str) -> AccessTokenRecord:
        """Record one access token by its ``sha256`` (404 when the user is unknown).

        The caller generates the token value, hashes it, and shows the value once; only
        the hash is stored. Re-registering a hash already on file raises
        :class:`ArtifactIntegrityError` (409).
        """
        with self._write() as conn:
            return identity.create_access_token(conn, user_id, token_hash, name)

    @_guarded
    def find_access_token(self, token_hash: str) -> AccessTokenRecord | None:
        """Return the unrevoked token with this hash, else ``None``."""
        return identity.find_access_token(self._conn, token_hash)

    @_guarded
    def touch_access_token(self, token_id: str) -> None:
        """Stamp the token's ``last_used_at`` with the current time (404 when unknown)."""
        with self._write() as conn:
            identity.touch_access_token(conn, token_id)

    @_guarded
    def revoke_access_token(self, token_id: str) -> None:
        """Revoke one token (idempotent for an already-revoked one, 404 when unknown)."""
        with self._write() as conn:
            identity.revoke_access_token(conn, token_id)

    @_guarded
    def get_access_token(self, token_id: str) -> AccessTokenRecord:
        """Return one token regardless of revocation (404 when unknown).

        The gateway's token routes read a token this way: to answer a revocation with the record
        as it stands revoked, and to refuse another user's token as the unknown one it is to them.
        """
        return identity.get_access_token(self._conn, token_id)

    @_guarded
    def list_access_tokens(self, user_id: str) -> list[AccessTokenRecord]:
        """Return all of a user's tokens, revoked ones included, newest first."""
        return identity.list_access_tokens(self._conn, user_id)

    @_guarded
    def revoke_access_tokens_of_user(self, user_id: str) -> None:
        """Revoke every unrevoked token of a user (404 when the user is unknown)."""
        with self._write() as conn:
            identity.revoke_access_tokens_of_user(conn, user_id)

    @_guarded
    def create_session(self, session_id: str, user_id: str, expires_at: datetime) -> None:
        """Record one signed-in session expiring at ``expires_at`` (404 when user unknown).

        A naive ``expires_at`` is taken as UTC.
        """
        with self._write() as conn:
            identity.create_session(conn, session_id, user_id, expires_at)

    @_guarded
    def get_session(self, session_id: str) -> SessionRecord | None:
        """Return the session only while it is neither revoked nor expired."""
        return identity.get_session(self._conn, session_id)

    @_guarded
    def revoke_session(self, session_id: str) -> None:
        """Revoke one session (idempotent for an already-revoked one, 404 when unknown)."""
        with self._write() as conn:
            identity.revoke_session(conn, session_id)

    @_guarded
    def revoke_sessions_of_user(self, user_id: str) -> None:
        """Revoke every unrevoked session of a user (404 when the user is unknown)."""
        with self._write() as conn:
            identity.revoke_sessions_of_user(conn, user_id)

    @_guarded
    def record_audit(
        self, user_id: str | None, action: str, outcome: str, detail: Mapping[str, Any]
    ) -> None:
        """Append one audit record (see ``wsim.store.identity`` for the guarantees)."""
        with self._write() as conn:
            identity.record_audit(conn, user_id, action, outcome, detail)

    @_guarded
    def list_audit(
        self,
        *,
        user_id: str | None = None,
        action: str | None = None,
        limit: int,
        before: int | None = None,
    ) -> list[AuditRecord]:
        """Return audit records newest first, filtered, up to ``limit`` of them.

        ``before`` is the ``record_id`` of the last record of the previous page (404
        when it names no record). Reading audit records needs no filter: an
        administrator may page through all of them.
        """
        return identity.list_audit(
            self._conn, user_id=user_id, action=action, limit=limit, before=before
        )

    # -- shared registration logic ----------------------------------------

    @staticmethod
    def _register_immutable_version(
        conn: sqlite3.Connection,
        entity: str,
        table: str,
        id_column: str,
        entity_id: str,
        version: str,
        digest: str,
        insert: Callable[[], None],
        *,
        digest_column: str = "sha256",
        table_id_column: str = "preset_id",
    ) -> None:
        existing = conn.execute(
            f"SELECT {digest_column} AS digest FROM {table} WHERE {id_column}=? AND version=?",
            (entity_id, version),
        ).fetchone()
        if existing is not None:
            if existing["digest"] != digest:
                raise ArtifactIntegrityError(
                    f"{entity} ({entity_id}, {version}) is an immutable version already registered"
                    f" with sha256 {existing['digest']}; refusing to overwrite it with {digest}",
                    details={
                        "entity": entity,
                        "id": entity_id,
                        "version": version,
                        "registered_sha256": existing["digest"],
                        "sha256": digest,
                        "reason": "immutable_version_conflict",
                    },
                )
            return
        try:
            insert()
        except sqlite3.IntegrityError as exc:
            raise _content_already_registered(
                conn, entity, table, table_id_column, digest_column, digest
            ) from exc


# ---------------------------------------------------------------------------
# Row helpers and error constructors
# ---------------------------------------------------------------------------


def _asset_from_row(row: sqlite3.Row) -> AssetRecord:
    """The store's record of one asset version, its owner included."""
    return AssetRecord(
        asset_id=row["asset_id"],
        version=row["version"],
        kind=DataAssetKind(row["kind"]),
        sha256=row["sha256"],
        uri=row["uri"],
        owner_user_id=row["owner_user_id"],
        created_at=row["created_at"],
        has_reference_signal_power_s=bool(row["has_ref_signal_s"]),
        has_noise_plus_interference=bool(row["has_noise_plus_interference"]),
        has_full_psd=bool(row["has_full_psd"]),
    )


def _require_asset(conn: sqlite3.Connection, asset_id: str, version: str) -> None:
    if (
        conn.execute(
            "SELECT 1 FROM assets WHERE asset_id=? AND version=?", (asset_id, version)
        ).fetchone()
        is None
    ):
        raise _not_found("asset", asset_id=asset_id, version=version)


def _not_found(entity: str, *, hint: str = "", **keys: Any) -> ResourceNotFoundError:
    described = ", ".join(f"{key}={value!r}" for key, value in keys.items())
    message = f"{entity} {described} is not registered"
    return ResourceNotFoundError(f"{message}; {hint}" if hint else message, details=keys)


def _content_already_registered(
    conn: sqlite3.Connection,
    entity: str,
    table: str,
    id_column: str,
    digest_column: str,
    digest: str,
) -> ArtifactIntegrityError:
    """Explain a UNIQUE(digest) violation: identical content belongs to one identity."""
    owner = conn.execute(
        f"SELECT {id_column}, version FROM {table} WHERE {digest_column}=?", (digest,)
    ).fetchone()
    identity = ""
    details: dict[str, Any] = {"sha256": digest, "reason": "duplicate_content"}
    if owner is not None:
        identity = f" as ({owner[id_column]}, {owner['version']})"
        details.update({"registered_id": owner[id_column], "registered_version": owner["version"]})
    return ArtifactIntegrityError(
        f"{entity} content with sha256 {digest} is already registered{identity};"
        " identical content is one entity, reuse it instead of registering it again",
        details=details,
    )


def _reject_asset_version_conflict(existing: sqlite3.Row, asset: CollectedDataAsset) -> None:
    """Allow an identical re-registration; refuse any change to an immutable asset version."""
    differing = [name for name, same in _asset_differences(existing, asset).items() if not same]
    if differing:
        raise ArtifactIntegrityError(
            f"asset ({asset.asset_id}, {asset.version}) is an immutable version already registered"
            f" with a different {', '.join(differing)}; register new content under a new version",
            details={
                "asset_id": asset.asset_id,
                "version": asset.version,
                "conflicting_fields": differing,
                "sha256": asset.sha256,
                "reason": "immutable_version_conflict",
            },
        )


def _asset_differences(existing: sqlite3.Row, asset: CollectedDataAsset) -> dict[str, bool]:
    """Compare the descriptive content of an asset with its stored version (not its locator)."""
    return {
        "sha256": existing["sha256"] == asset.sha256,
        "kind": existing["kind"] == asset.kind.value,
        "schema_version": existing["schema_version"] == asset.schema_version,
        "has_reference_signal_power_s": bool(existing["has_ref_signal_s"])
        == asset.has_reference_signal_power_s,
        "has_noise_plus_interference": bool(existing["has_noise_plus_interference"])
        == asset.has_noise_plus_interference,
        "has_full_psd": bool(existing["has_full_psd"]) == asset.has_full_psd,
        "unit_map": _metadata_field(existing["metadata_json"], "unit_map") == asset.unit_map,
        "source_note": _metadata_field(existing["metadata_json"], "source_note")
        == asset.source_note,
    }


def _metadata_field(metadata_json: str, key: str) -> Any:
    return json.loads(metadata_json)[key]


def _missing_run_reference(
    conn: sqlite3.Connection,
    build_plan_digest: str,
    experiment_id: str | None,
    parent_run_id: str | None,
) -> ResourceNotFoundError:
    """Name the first dangling reference of a run manifest (the cause of an FK failure)."""
    if (
        conn.execute(
            "SELECT 1 FROM build_plans WHERE build_plan_digest=?", (build_plan_digest,)
        ).fetchone()
        is None
    ):
        return _not_found(
            "build plan",
            hint="save it before the run that references it",
            build_plan_digest=build_plan_digest,
        )
    if (
        experiment_id is not None
        and conn.execute(
            "SELECT 1 FROM experiments WHERE experiment_id=?", (experiment_id,)
        ).fetchone()
        is None
    ):
        return _not_found(
            "experiment",
            hint="save it before the run that references it",
            experiment_id=experiment_id,
        )
    if (
        parent_run_id is not None
        and conn.execute("SELECT 1 FROM runs WHERE run_id=?", (parent_run_id,)).fetchone() is None
    ):
        return _not_found(
            "run",
            hint="save it before the run that names it as its parent",
            run_id=parent_run_id,
        )
    return ResourceNotFoundError(
        "run manifest references an entity that is not registered",
        details={
            "build_plan_digest": build_plan_digest,
            "experiment_id": experiment_id,
            "parent_run_id": parent_run_id,
        },
    )


def _idempotency_conflict(
    idempotency_key: str, claimed_by: str, offered_job_id: str
) -> IdempotencyConflictError:
    return IdempotencyConflictError(
        f"idempotency key {idempotency_key!r} is already claimed by job {claimed_by!r};"
        f" job {offered_job_id!r} must use a different key",
        details={
            "idempotency_key": idempotency_key,
            "claimed_by_job_id": claimed_by,
            "offered_job_id": offered_job_id,
        },
    )


def _job_values(job: JobRecord) -> tuple[Any, ...]:
    return (
        job.idempotency_key,
        job.job_kind.value,
        job.target_ref_id,
        job.submitted_host,
        job.status.value,
        job.error_code,
        canonical_json_bytes(job.result).decode("utf-8"),
        job.submitted_by_user_id,
        job.engine_backend.value,
        job.session_id,
        job.edit_seq,
        job.job_id,
    )


def _job_from_row(row: sqlite3.Row) -> JobRecord:
    return JobRecord(
        job_id=row["job_id"],
        idempotency_key=row["idempotency_key"],
        job_kind=JobKind(row["job_kind"]),
        target_ref_id=row["target_ref_id"],
        submitted_host=row["submitted_host"],
        status=JobStatus(row["status"]),
        error_code=row["error_code"],
        result=json.loads(row["result_json"]),
        submitted_by_user_id=row["submitted_by_user_id"],
        engine_backend=EngineBackendKind(row["engine_backend"]),
        session_id=row["session_id"],
        edit_seq=row["edit_seq"],
    )


def upgrade_twin_job_columns(conn: sqlite3.Connection) -> None:
    """Give the ``jobs`` table the three columns the Digital Twin (ADR-0013) added to a job.

    The schema file only creates missing tables, so a column added to an existing table needs
    this step, as ``wsim.store.identity.upgrade_schema`` does for the columns before them. It runs
    after that step on every store open and is a no-op once the columns exist.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    for name, definition in _TWIN_JOB_COLUMNS:
        if name not in columns:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")


def upgrade_data_origin_run_columns(conn: sqlite3.Connection) -> None:
    """Give the ``runs`` table the columns Data Origin (ADR-0016) added to a run's record.

    As for the ``jobs`` table above: the schema file only creates missing tables, so a column
    added to an existing table is added here, on every store open, once. Like the two steps
    before it, it is run by :meth:`SqliteArtifactStore._open` under the write lock, so that two
    processes opening one store together do not both add the same column.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    for name, definition in _DATA_ORIGIN_RUN_COLUMNS:
        if name not in columns:
            conn.execute(f"ALTER TABLE runs ADD COLUMN {name} {definition}")


def upgrade_m5_scheduler_persistence(conn: sqlite3.Connection) -> None:
    """Idempotent M5 schema additions for restart recovery of ``PENDING`` jobs and scheduler
    settings (ADR-0017)."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    if "request_json" not in columns:
        conn.execute("ALTER TABLE jobs ADD COLUMN request_json TEXT")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS scheduler_settings (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL
        )"""
    )


def _job_stage_event_from_row(row: sqlite3.Row) -> JobStageEvent:
    return JobStageEvent(
        event_id=row["event_id"],
        job_id=row["job_id"],
        run_id=row["run_id"],
        trace_id=row["trace_id"],
        stage=row["stage"],
        status=row["status"],
        api_path=row["api_path"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        elapsed_ms=row["elapsed_ms"],
        request_summary=json.loads(row["request_json"]),
        response_summary=json.loads(row["response_json"]),
    )


def _unknown_job_user(job: JobRecord) -> ResourceNotFoundError:
    return ResourceNotFoundError(
        f"user {job.submitted_by_user_id!r}, the submitting user of job"
        f" {job.job_id!r}, is not registered",
        details={"job_id": job.job_id, "user_id": job.submitted_by_user_id},
    )
