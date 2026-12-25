"""The realtime streams and pollers of a compute host, kept in the authoritative store.

:class:`RealtimeStore` keeps the ``realtime_streams`` and ``realtime_pollers`` tables. It opens a
connection of its own to the database of an open :class:`~wsim.store.SqliteArtifactStore`, whose
opening applied the frozen schema, and changes nothing of that store. It is safe to share between
the threads of one process: its operations are serialized, and each write is one transaction.

**Who may read what.** An ``Administrator`` may read every record, and a ``User`` only the records
that are theirs. A record with no owner — one the platform itself made, from the command line —
belongs to the ``Administrator``s. A record that the viewer may not read is not found to them
(404), exactly as an unknown record is not, so an answer never says whose records exist. A poller
is set up by an ``Administrator``, and is read by one and by whoever set it up.

**Secrets.** A poller's headers carry secrets, an authorization header among them. They are read
back in one place only, :meth:`RealtimeStore.poller_config`, for the poller that sends them with
its fetches. Every other answer names the headers of a poller and never says what they hold.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from functools import wraps
from pathlib import Path
from typing import Any, Concatenate, Protocol

from pydantic import ConfigDict, Field, ValidationError

from wsim.contracts import (
    ForbiddenError,
    FrozenModel,
    RealtimePollerConfig,
    RealtimeStreamConfig,
    ResourceNotFoundError,
    SchemaValidationError,
    WsimError,
    canonical_json_bytes,
)
from wsim.realtime.validator import time_origin
from wsim.store import SqliteArtifactStore
from wsim.store.identity import NOW_SQL

_BUSY_TIMEOUT_S = 30.0
_STREAMS, _POLLERS = "realtime_streams", "realtime_pollers"


class RealtimeViewer(Protocol):
    """Who is asking for a record: a ``User``, or an ``Administrator`` who may read any record.

    A ``UserRecord`` of the identity store is one.
    """

    @property
    def user_id(self) -> str: ...

    @property
    def is_admin(self) -> bool: ...


class StoredRealtimeStream(FrozenModel):
    """A realtime stream as it is stored: its configuration, who owns it, and when."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    config: RealtimeStreamConfig
    owner_user_id: str | None = None
    created_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)


class StoredRealtimePoller(FrozenModel):
    """A poller as it may be shown: the names of its headers, never what they hold."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    poller_id: str = Field(min_length=1)
    stream_id: str = Field(min_length=1)
    url: str = Field(min_length=1)
    poll_interval_ms: float
    timeout_ms: int
    header_names: tuple[str, ...] = ()
    enabled: bool = True
    created_by_user_id: str | None = None
    created_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)


def visible_to(owner: str | None, viewer: RealtimeViewer) -> bool:
    """Whether ``viewer`` may read a record that ``owner`` owns.

    An ``Administrator`` may read any record. A ``User`` reads a record they own, and no other:
    one with no owner belongs to the ``Administrator``s.
    """
    return viewer.is_admin or owner == viewer.user_id


def check_poller_headers(headers: Mapping[str, str]) -> None:
    """Refuse a header that cannot be sent: one whose name or value holds a control character.

    A carriage return or a line feed inside a header would let one header carry another. NUL,
    the other control characters and DEL have no place in a header either: the library that
    puts a request on the wire refuses such a header, and names it in its refusal.

    The refusal (:class:`SchemaValidationError`) names the header, and never what it held. A
    name that is itself refused is written escaped, so that it cannot break a line of a log.
    """
    for name, value in headers.items():
        for part, text in (("name", name), ("value", value)):
            if any(ord(character) < 0x20 or ord(character) == 0x7F for character in text):
                named = name if part == "value" else ascii(name)
                raise SchemaValidationError(
                    f"the {part} of the header {ascii(name)} of a poller holds a control"
                    " character, which cannot be sent in an HTTP header",
                    details={"reason": "illegal_header", "header": named, "part": part},
                )


def _header_names(poller_id: str, headers_json: str) -> tuple[str, ...]:
    """The names of the headers a poller's ``headers_json`` holds, and never their values."""
    try:
        headers = json.loads(headers_json)
    except ValueError as exc:
        raise _unreadable("poller", poller_id, "headers_json") from exc
    if not isinstance(headers, dict):
        raise _unreadable("poller", poller_id, "headers_json")
    return tuple(sorted(str(name) for name in headers))


def _guarded[**P, R](
    func: Callable[Concatenate[RealtimeStore, P], R],
) -> Callable[Concatenate[RealtimeStore, P], R]:
    """Serialize access and surface SQLite failures as platform errors."""

    @wraps(func)
    def wrapper(self: RealtimeStore, /, *args: P.args, **kwargs: P.kwargs) -> R:
        with self._lock:
            try:
                return func(self, *args, **kwargs)
            except sqlite3.Error as exc:
                raise WsimError(
                    f"realtime store failure in {func.__name__}: {exc}",
                    details={"sqlite_error": type(exc).__name__},
                ) from exc

    return wrapper


class RealtimeStore:
    """The ``realtime_streams`` and ``realtime_pollers`` tables of an open authoritative store."""

    def __init__(self, store: SqliteArtifactStore) -> None:
        self._db_path = store.db_path
        self._lock = threading.RLock()
        self._conn = self._open(self._db_path)

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self._db_path)!r})"

    def close(self) -> None:
        """Close the connection this store opened; it must not be used afterwards."""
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
            missing = [
                name
                for name in (_STREAMS, _POLLERS)
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
                ).fetchone()
                is None
            ]
            if missing:
                raise WsimError(
                    f"the database {str(db_path)!r} has no table {', '.join(missing)}: open the"
                    " authoritative store on it first, which applies the schema",
                    details={"missing_tables": missing},
                )
        except BaseException:
            conn.close()
            raise
        return conn

    @contextlib.contextmanager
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

    # -- streams ------------------------------------------------------------

    @_guarded
    def save_stream(
        self, config: RealtimeStreamConfig, *, viewer: RealtimeViewer | None = None
    ) -> StoredRealtimeStream:
        """Store a new stream, or write an existing one that ``viewer`` may read, again.

        A stream stored without a viewer belongs to the platform, and so to the ``Administrator``s.
        Whoever owns a stream keeps owning it: writing it again does not hand it to somebody else.
        A stream whose ``Binding Map`` names a time origin that is not a timestamp is refused, since
        no event of that stream could ever be placed in time.
        """
        time_origin(config.binding_map)
        text = canonical_json_bytes(config).decode("utf-8")
        with self._write() as conn:
            row = conn.execute(
                f"SELECT owner_user_id FROM {_STREAMS} WHERE stream_id=?", (config.stream_id,)
            ).fetchone()
            if row is None:
                conn.execute(
                    f"INSERT INTO {_STREAMS} (stream_id, owner_user_id, source_kind, config_json,"
                    " enabled) VALUES (?, ?, ?, ?, ?)",
                    (
                        config.stream_id,
                        viewer.user_id if viewer is not None else None,
                        config.source_kind.value,
                        text,
                        int(config.enabled),
                    ),
                )
            else:
                if viewer is not None and not visible_to(row["owner_user_id"], viewer):
                    raise _not_found("stream", stream_id=config.stream_id)
                conn.execute(
                    f"UPDATE {_STREAMS} SET source_kind=?, config_json=?, enabled=?,"
                    f" updated_at={NOW_SQL} WHERE stream_id=?",
                    (config.source_kind.value, text, int(config.enabled), config.stream_id),
                )
        return self._stream(config.stream_id)

    @_guarded
    def get_stream(self, stream_id: str, *, viewer: RealtimeViewer) -> StoredRealtimeStream:
        """A stream ``viewer`` may read; one they may not is not found to them."""
        row = self._conn.execute(
            f"SELECT owner_user_id FROM {_STREAMS} WHERE stream_id=?", (stream_id,)
        ).fetchone()
        if row is None or not visible_to(row["owner_user_id"], viewer):
            raise _not_found("stream", stream_id=stream_id)
        return self._stream(stream_id)

    @_guarded
    def list_streams(self, *, viewer: RealtimeViewer) -> list[StoredRealtimeStream]:
        """The streams ``viewer`` may read, by ``stream_id``."""
        rows = self._conn.execute(f"SELECT * FROM {_STREAMS} ORDER BY stream_id").fetchall()
        return [self._as_stream(row) for row in rows if visible_to(row["owner_user_id"], viewer)]

    @_guarded
    def stream_config(self, stream_id: str) -> RealtimeStreamConfig:
        """The configuration of a stream, for the platform's own ingest and polling.

        An unknown stream is not found (404).
        """
        return self._stream(stream_id).config

    def _stream(self, stream_id: str) -> StoredRealtimeStream:
        row = self._stream_row(self._conn, stream_id)
        if row is None:
            raise _not_found("stream", stream_id=stream_id)
        return self._as_stream(row)

    @staticmethod
    def _as_stream(row: sqlite3.Row) -> StoredRealtimeStream:
        return StoredRealtimeStream(
            config=_read(RealtimeStreamConfig, row["config_json"], "stream", row["stream_id"]),
            owner_user_id=row["owner_user_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # -- pollers ------------------------------------------------------------

    @_guarded
    def save_poller(
        self, config: RealtimePollerConfig, *, viewer: RealtimeViewer | None = None
    ) -> StoredRealtimePoller:
        """Store a poller for its stream, or write an existing one again.

        Only an ``Administrator`` may store a poller, since a poller makes the gateway send
        requests to an address: a ``User`` who tries is refused (403) and nothing is stored. The
        stream the poller fetches for must be configured. Whoever stored a poller is recorded with
        it, and writing the poller again does not change that.

        A header whose name or value holds a control character cannot be sent, and is refused
        (:class:`SchemaValidationError`) before anything is stored.
        """
        if viewer is not None and not viewer.is_admin:
            raise ForbiddenError(
                "only an Administrator may set up a poller, which makes the gateway fetch from an"
                " address",
                details={"poller_id": config.poller_id, "reason": "administrators_only"},
            )
        check_poller_headers(config.headers)
        headers = canonical_json_bytes(config.headers).decode("utf-8")
        with self._write() as conn:
            if self._stream_row(conn, config.stream_id) is None:
                raise _not_found("stream", stream_id=config.stream_id)
            if self._poller_row(conn, config.poller_id) is None:
                conn.execute(
                    f"INSERT INTO {_POLLERS} (poller_id, stream_id, created_by_user_id,"
                    " target_url, poll_interval_ms, timeout_ms, headers_json, enabled)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        config.poller_id,
                        config.stream_id,
                        viewer.user_id if viewer is not None else None,
                        config.url,
                        config.poll_interval_ms,
                        config.timeout_ms,
                        headers,
                        int(config.enabled),
                    ),
                )
            else:
                # The platform itself, which asks as nobody, may write any poller again.
                if viewer is not None:
                    self._read_poller_row(conn, config.poller_id, viewer)
                conn.execute(
                    f"UPDATE {_POLLERS} SET stream_id=?, target_url=?, poll_interval_ms=?,"
                    " timeout_ms=?, headers_json=?, enabled=?, updated_at="
                    f"{NOW_SQL} WHERE poller_id=?",
                    (
                        config.stream_id,
                        config.url,
                        config.poll_interval_ms,
                        config.timeout_ms,
                        headers,
                        int(config.enabled),
                        config.poller_id,
                    ),
                )
        return self._poller(config.poller_id)

    @_guarded
    def get_poller(self, poller_id: str, *, viewer: RealtimeViewer) -> StoredRealtimePoller:
        """A poller ``viewer`` may read, without the values of its headers."""
        return self._shown(self._read_poller_row(self._conn, poller_id, viewer))

    @_guarded
    def list_pollers(
        self, *, viewer: RealtimeViewer, stream_id: str | None = None
    ) -> list[StoredRealtimePoller]:
        """The pollers ``viewer`` may read, by ``poller_id``, for every stream or for one."""
        if stream_id is None:
            rows = self._conn.execute(f"SELECT * FROM {_POLLERS} ORDER BY poller_id").fetchall()
        else:
            rows = self._conn.execute(
                f"SELECT * FROM {_POLLERS} WHERE stream_id=? ORDER BY poller_id", (stream_id,)
            ).fetchall()
        return [self._shown(row) for row in rows if visible_to(row["created_by_user_id"], viewer)]

    @_guarded
    def delete_poller(self, poller_id: str, *, viewer: RealtimeViewer) -> None:
        """Remove a poller ``viewer`` may read; the stream it fetched for stays configured."""
        with self._write() as conn:
            self._read_poller_row(conn, poller_id, viewer)
            conn.execute(f"DELETE FROM {_POLLERS} WHERE poller_id=?", (poller_id,))

    @_guarded
    def poller_ids(self, *, enabled_only: bool = True) -> tuple[str, ...]:
        """The ids of the pollers the platform is to run, by ``poller_id``."""
        where = " WHERE enabled=1" if enabled_only else ""
        rows = self._conn.execute(f"SELECT poller_id FROM {_POLLERS}{where} ORDER BY poller_id")
        return tuple(row["poller_id"] for row in rows)

    @_guarded
    def poller_config(self, poller_id: str) -> RealtimePollerConfig:
        """A poller's configuration with its headers, for the poller that sends them.

        This is the one reading that returns what a poller's headers hold. It is for the poller
        that sends them with its fetches, and for nothing that answers a ``User``.
        """
        row = self._poller_row(self._conn, poller_id)
        if row is None:
            raise _not_found("poller", poller_id=poller_id)
        try:
            headers = json.loads(row["headers_json"])
        except ValueError as exc:
            raise _unreadable("poller", poller_id, "headers_json") from exc
        if not isinstance(headers, dict):
            raise _unreadable("poller", poller_id, "headers_json")
        return RealtimePollerConfig(
            poller_id=row["poller_id"],
            stream_id=row["stream_id"],
            url=row["target_url"],
            poll_interval_ms=row["poll_interval_ms"],
            timeout_ms=row["timeout_ms"],
            headers={str(name): str(value) for name, value in headers.items()},
            enabled=bool(row["enabled"]),
        )

    # -- poller rows, and the reading of them --------------------------------

    @staticmethod
    def _stream_row(conn: sqlite3.Connection, stream_id: str) -> sqlite3.Row | None:
        query = f"SELECT * FROM {_STREAMS} WHERE stream_id=?"
        return _first(conn.execute(query, (stream_id,)))

    @staticmethod
    def _poller_row(conn: sqlite3.Connection, poller_id: str) -> sqlite3.Row | None:
        query = f"SELECT * FROM {_POLLERS} WHERE poller_id=?"
        return _first(conn.execute(query, (poller_id,)))

    def _read_poller_row(
        self, conn: sqlite3.Connection, poller_id: str, viewer: RealtimeViewer
    ) -> sqlite3.Row:
        """The row of a poller ``viewer`` may read; any other is not found to them."""
        row = self._poller_row(conn, poller_id)
        if row is None or not visible_to(row["created_by_user_id"], viewer):
            raise _not_found("poller", poller_id=poller_id)
        return row

    def _poller(self, poller_id: str) -> StoredRealtimePoller:
        row = self._poller_row(self._conn, poller_id)
        if row is None:
            raise _not_found("poller", poller_id=poller_id)
        return self._shown(row)

    @staticmethod
    def _shown(row: sqlite3.Row) -> StoredRealtimePoller:
        """A poller as it may be shown. Only the names of its headers are read off ``row``."""
        return StoredRealtimePoller(
            poller_id=row["poller_id"],
            stream_id=row["stream_id"],
            url=row["target_url"],
            poll_interval_ms=row["poll_interval_ms"],
            timeout_ms=row["timeout_ms"],
            header_names=_header_names(row["poller_id"], row["headers_json"]),
            enabled=bool(row["enabled"]),
            created_by_user_id=row["created_by_user_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


def _read[Model: FrozenModel](model: type[Model], text: str, what: str, key: str) -> Model:
    try:
        return model.model_validate_json(text)
    except ValidationError as exc:
        raise WsimError(
            f"the stored {what} {key!r} cannot be read as a {model.__name__}: {exc.error_count()}"
            " invalid fields",
            details={what + "_id": key, "reason": "stored_document_invalid"},
        ) from exc


def _first(cursor: sqlite3.Cursor) -> sqlite3.Row | None:
    """The one row a query returned, or ``None`` when it returned none."""
    row: sqlite3.Row | None = cursor.fetchone()
    return row


def _unreadable(what: str, key: str, column: str) -> WsimError:
    return WsimError(
        f"the stored {what} {key!r} cannot be read: its {column} column is not what the store"
        " writes there",
        details={what + "_id": key, "column": column, "reason": "stored_document_invalid"},
    )


def _not_found(what: str, **keys: Any) -> ResourceNotFoundError:
    named = ", ".join(f"{key}={value!r}" for key, value in sorted(keys.items()))
    return ResourceNotFoundError(f"{what} {named} is not registered", details=dict(keys))
