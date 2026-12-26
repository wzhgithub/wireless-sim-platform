"""Shared fixtures and builders for the ``Realtime Ingest`` boundary tests (seam S3)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    BindingMap,
    RealtimeEntityState,
    RealtimeEventBatch,
    RealtimeIngestResult,
    RealtimeSourceKind,
    RealtimeStreamConfig,
    RealtimeStreamSnapshot,
)
from wsim.realtime import RealtimeIngestService, RealtimeStore
from wsim.store import SqliteArtifactStore

#: The instant the service's clock stands at, unless a test moves it.
NOW = datetime(2026, 12, 25, 10, 30, 0, 100000, tzinfo=UTC)
STREAM_ID = "site-lab-01"
#: How the platform writes an instant it measured itself.
NOW_TEXT = "2026-12-25T10:30:00.100000Z"
#: The lab's own names for its things, and the nodes and Radio Interfaces they are.
LAB_BINDING = BindingMap(
    raw_to_node_id={"dog-01": "node-dog-01", "rru-1": "node-rru-1"},
    raw_to_interface_id={"rf0": "nr0", "rf1": "nr1"},
)


def at(offset_ms: float = 0.0) -> str:
    """A collector's timestamp ``offset_ms`` from the clock, as the IDL writes it."""
    moment = NOW + timedelta(milliseconds=offset_ms)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def event(number: int, **changes: Any) -> dict[str, Any]:
    """A kinematics event of ``dog-01``, changed by ``changes``."""
    return {
        "event_id": f"evt-{number:06d}",
        "seq": number,
        "timestamp_utc": at(),
        "object_id": "dog-01",
        "event_type": "kinematics",
        "payload": {"position_m": [8.25, 3.4, 0.5]},
        **changes,
    }


def ndjson(events: list[dict[str, Any]]) -> bytes:
    """The events as NDJSON, one ``Realtime Event`` per line."""
    return b"\n".join(json.dumps(one).encode("utf-8") for one in events)


@pytest.fixture
def authority(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    with SqliteArtifactStore(tmp_path / "wsim-store") as opened:
        yield opened


@pytest.fixture
def realtime_store(authority: SqliteArtifactStore) -> Iterator[RealtimeStore]:
    store = RealtimeStore(authority)
    try:
        yield store
    finally:
        store.close()


def configure(
    store: RealtimeStore, stream_id: str = STREAM_ID, **fields: Any
) -> RealtimeStreamConfig:
    """Save a stream: the lab's binding by default, or whatever ``fields`` says."""
    fields.setdefault("binding_map", LAB_BINDING)
    config = RealtimeStreamConfig(stream_id=stream_id, **fields)
    store.save_stream(config)
    return config


@pytest.fixture
def service(realtime_store: RealtimeStore) -> Iterator[RealtimeIngestService]:
    configure(realtime_store)
    opened = RealtimeIngestService(realtime_store, clock=lambda: NOW)
    try:
        yield opened
    finally:
        opened.close()


def push(
    service: RealtimeIngestService,
    events: list[dict[str, Any]],
    *,
    stream_id: str = STREAM_ID,
    now_utc: datetime | None = None,
    source_kind: RealtimeSourceKind = RealtimeSourceKind.LIVE_FIELD,
) -> RealtimeIngestResult:
    """Push events as NDJSON, the way a collector does."""
    return service.ingest_ndjson(
        stream_id, ndjson(events), now_utc=now_utc, source_kind=source_kind
    )


def batch_of(events: list[dict[str, Any]], **fields: Any) -> RealtimeEventBatch:
    """The events as a validated batch envelope."""
    return RealtimeEventBatch.model_validate({"stream_id": STREAM_ID, "events": events, **fields})


def entity(
    snapshot: RealtimeStreamSnapshot, node_id: str, interface_id: str | None = None
) -> RealtimeEntityState:
    """The one entity of ``snapshot`` that is ``node_id`` on ``interface_id``."""
    [found] = [
        state
        for state in snapshot.entities
        if state.node_id == node_id and state.interface_id == interface_id
    ]
    return found


class RawFiles:
    """Write the same records as CSV or JSON raw input for adapter tests."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, name: str, suffix: str) -> Path:
        path = self._root / f"{name}{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def csv(self, name: str, rows: list[dict[str, Any]]) -> str:
        import pyarrow as pa
        import pyarrow.csv

        path = self._path(name, ".csv")
        pyarrow.csv.write_csv(pa.Table.from_pylist(rows), path)
        return str(path)

    def json(self, name: str, rows: list[dict[str, Any]]) -> str:
        path = self._path(name, ".json")
        path.write_text(json.dumps(rows), encoding="utf-8")
        return str(path)

    def text(self, name: str, text: str) -> str:
        path = self._root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return str(path)

    def bytes(self, name: str, data: bytes) -> str:
        path = self._root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)


@pytest.fixture
def raw(tmp_path: Path) -> RawFiles:
    return RawFiles(tmp_path / "raw")
