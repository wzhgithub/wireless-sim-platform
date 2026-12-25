"""``Realtime Ingest``: taking ``Realtime Event``s in, and keeping each stream as it stands.

:class:`RealtimeIngestService` is the one door through which ``Realtime Event``s enter the
platform, whether a collector pushes them over HTTP or a WebSocket, or the gateway's poller
fetches them. For every batch it

1. reads the configuration of the stream, which holds its ``Binding Map`` and how old an event
   may be and still count,
2. checks each event on its own (:mod:`wsim.realtime.validator`), so that one malformed event is
   refused alone,
3. keeps the newest report of every entity of the stream, and
4. gives each event it took in to the subscribers of the stream (:class:`RealtimeBroker`).

An entity is a canonical node on one ``Radio Interface``, and it holds its newest report: the one
whose timestamp, and then whose sequence number, is the greatest. An event that arrives after a
newer report of its entity was counted, and given to subscribers, but does not move the entity.

What a stream holds is kept in memory by the service: its entities, how many events it took in of
each status, and its newest events and refusals, each within a fixed bound. Nothing is kept
outside the instances of the service, so two services, and two streams of one service, share no
state. The service is safe to call from any thread.
"""

from __future__ import annotations

import json
import threading
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import ConfigDict, ValidationError

from wsim.contracts import (
    MAX_EVENTS_PER_BATCH,
    FrozenModel,
    RealtimeEntityState,
    RealtimeEventBatch,
    RealtimeEventStatus,
    RealtimeEventType,
    RealtimeIngestResult,
    RealtimeSourceKind,
    RealtimeStreamSnapshot,
    RejectedRealtimeEvent,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.realtime.broker import (
    MAX_SUBSCRIBER_QUEUE,
    RealtimeBroker,
    RealtimeEventRecord,
)
from wsim.realtime.store import RealtimeStore
from wsim.realtime.validator import (
    AcceptedRealtimeEvent,
    RealtimeEventValidator,
    Unparseable,
    classify_event_time,
    require_aware,
    utc_text,
)

#: The most bytes one push or one poll may hold.
MAX_INGEST_BYTES = 8 * 1024 * 1024
#: The most ``Realtime Event``s a stream keeps in memory, newest last.
MAX_RECENT_EVENTS = 5_000

Clock = Callable[[], datetime]


def system_clock() -> datetime:
    """The platform's clock: the current instant, in UTC."""
    return datetime.now(UTC)


class RealtimeStreamCounters(FrozenModel):
    """What a stream has taken in so far, and how much of it arrived out of order.

    The four statuses count every event the stream took in, once each. ``out_of_order`` counts the
    events that arrived after a newer report of their entity; each of them is counted in its
    status as well.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    stream_id: str
    received: int = 0
    live: int = 0
    stale: int = 0
    future: int = 0
    rejected: int = 0
    out_of_order: int = 0


class _Entity:
    """A canonical node on one ``Radio Interface``, as a stream last reported it."""

    __slots__ = (
        "last_event_time",
        "last_event_timestamp_utc",
        "last_ingested_at_utc",
        "last_seq",
        "newest",
        "node_id",
        "payloads",
        "position_m",
        "interface_id",
        "velocity_mps",
    )

    def __init__(self, node_id: str, interface_id: str | None) -> None:
        self.node_id = node_id
        self.interface_id = interface_id
        self.newest = (datetime.min.replace(tzinfo=UTC), -1)
        self.last_event_time = self.newest[0]
        self.last_seq = -1
        self.last_event_timestamp_utc = ""
        self.last_ingested_at_utc = ""
        self.position_m: tuple[float, float, float] | None = None
        self.velocity_mps: tuple[float, float, float] | None = None
        self.payloads: dict[str, Any] = {}


def _entity_order(entity: _Entity) -> tuple[str, str]:
    return (entity.node_id, entity.interface_id or "")


class _StreamState:
    """What one stream holds in memory."""

    __slots__ = (
        "counts",
        "entities",
        "last_event_timestamp_utc",
        "last_ingested_at_utc",
        "out_of_order",
        "recent",
        "refusals",
    )

    def __init__(self, recent_capacity: int) -> None:
        self.entities: dict[tuple[str, str], _Entity] = {}
        self.counts: dict[RealtimeEventStatus, int] = {status: 0 for status in RealtimeEventStatus}
        self.out_of_order = 0
        self.recent: deque[RealtimeEventRecord] = deque(maxlen=recent_capacity)
        self.refusals: deque[RejectedRealtimeEvent] = deque(maxlen=recent_capacity)
        self.last_event_timestamp_utc: str | None = None
        self.last_ingested_at_utc: str | None = None


class RealtimeIngestService:
    """The one door through which ``Realtime Event``s enter the platform."""

    def __init__(
        self,
        store: RealtimeStore,
        *,
        clock: Clock | None = None,
        max_queue: int = MAX_SUBSCRIBER_QUEUE,
        recent_capacity: int = MAX_RECENT_EVENTS,
    ) -> None:
        if recent_capacity < 1:
            raise ValueError(f"a stream keeps at least one recent event, not {recent_capacity}")
        self._store = store
        self._clock: Clock = clock if clock is not None else system_clock
        self._broker = RealtimeBroker(max_queue=max_queue)
        self._recent_capacity = recent_capacity
        self._lock = threading.RLock()
        self._streams: dict[str, _StreamState] = {}

    @property
    def store(self) -> RealtimeStore:
        """The store the service reads the configuration of its streams from."""
        return self._store

    @property
    def broker(self) -> RealtimeBroker:
        """The fan-out that carries each taken-in event to the subscribers of its stream."""
        return self._broker

    def close(self) -> None:
        """End every subscription the service's broker holds."""
        self._broker.close()

    # -- taking events in ---------------------------------------------------

    def ingest_batch(
        self, stream_id: str, batch: RealtimeEventBatch, *, now_utc: datetime | None = None
    ) -> RealtimeIngestResult:
        """Take a validated batch in and say what the platform made of each of its events.

        A batch that names another stream than ``stream_id``, or that holds more events than one
        batch may, is refused as a whole, before any of its events is read.
        """
        if batch.stream_id != stream_id:
            raise _another_stream(batch.stream_id, stream_id)
        return self._take_in(
            stream_id, batch.events, source_kind=batch.source_kind, now_utc=now_utc
        )

    def ingest_ndjson(
        self,
        stream_id: str,
        raw_bytes: bytes,
        *,
        source_kind: RealtimeSourceKind = RealtimeSourceKind.LIVE_FIELD,
        now_utc: datetime | None = None,
    ) -> RealtimeIngestResult:
        """Take a pushed body in and say what the platform made of each of its events.

        The body is UTF-8 text in one of these shapes: a JSON batch object, as the IDL defines
        it, whose ``source_kind`` is read from the object where it names one and is otherwise
        ``source_kind``; a JSON array of events; one ``Realtime Event``; or NDJSON, one event a
        line, taken in as of ``source_kind``.

        A body that is not UTF-8 text, or holds more than :data:`MAX_INGEST_BYTES` bytes or more
        events than one batch may, is refused as a whole. Within text, every event stands alone:
        a line that is truncated, or holds anything but an event, is one refused event, and the
        events around it are taken in.
        """
        if len(raw_bytes) > MAX_INGEST_BYTES:
            raise SchemaValidationError(
                f"a push holds at most {MAX_INGEST_BYTES} bytes and this one holds"
                f" {len(raw_bytes)}; it is refused whole, before any event is read",
                details={
                    "reason": "too_many_bytes",
                    "limit_bytes": MAX_INGEST_BYTES,
                    "size_bytes": len(raw_bytes),
                },
            )
        try:
            # utf-8-sig reads a byte order mark off the start of a file written on another system.
            text = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SchemaValidationError(
                "a push must be UTF-8 text",
                details={"reason": "not_utf8_text", "offset": exc.start},
            ) from exc
        kind, events = _decode_push(text, stream_id, source_kind)
        return self._take_in(stream_id, events, source_kind=kind, now_utc=now_utc)

    def _take_in(
        self,
        stream_id: str,
        events: Sequence[object],
        *,
        source_kind: RealtimeSourceKind,
        now_utc: datetime | None,
    ) -> RealtimeIngestResult:
        """Check every event, then count and keep what came of them."""
        if len(events) > MAX_EVENTS_PER_BATCH:
            raise SchemaValidationError(
                f"a batch holds at most {MAX_EVENTS_PER_BATCH} events and this one holds"
                f" {len(events)}; it is refused whole, before any event is read",
                details={
                    "reason": "too_many_events",
                    "limit_events": MAX_EVENTS_PER_BATCH,
                    "event_count": len(events),
                },
            )
        config = self._store.stream_config(stream_id)
        if not config.enabled:
            raise SemanticValidationError(
                f"stream {stream_id!r} is disabled and takes no events in",
                details={"stream_id": stream_id, "reason": "stream_disabled"},
            )
        now = require_aware(now_utc if now_utc is not None else self._clock(), "now_utc")
        validator = RealtimeEventValidator(
            config.binding_map,
            stale_after_ms=config.stale_after_ms,
            future_tolerance_ms=config.future_tolerance_ms,
        )
        checked = [
            validator.check(one, index=index, now_utc=now) for index, one in enumerate(events)
        ]
        ingested_at = utc_text(now)
        records: list[RealtimeEventRecord] = []
        refusals: list[RejectedRealtimeEvent] = []
        counts = {status: 0 for status in RealtimeEventStatus}
        with self._lock:
            state = self._streams.get(stream_id)
            if state is None:
                state = self._streams[stream_id] = _StreamState(self._recent_capacity)
            for outcome in checked:
                if isinstance(outcome, RejectedRealtimeEvent):
                    state.refusals.append(outcome)
                    refusals.append(outcome)
                    counts[RealtimeEventStatus.REJECTED] += 1
                    state.counts[RealtimeEventStatus.REJECTED] += 1
                else:
                    records.append(
                        self._keep(
                            state,
                            stream_id,
                            outcome,
                            source_kind=source_kind,
                            ingested_at=ingested_at,
                        )
                    )
                    counts[outcome.status] += 1
        for record in records:
            self._broker.publish(stream_id, record)
        return RealtimeIngestResult(
            stream_id=stream_id,
            received=len(checked),
            live=counts[RealtimeEventStatus.LIVE],
            stale=counts[RealtimeEventStatus.STALE],
            future=counts[RealtimeEventStatus.FUTURE],
            rejected=counts[RealtimeEventStatus.REJECTED],
            rejections=tuple(refusals),
        )

    def _keep(
        self,
        state: _StreamState,
        stream_id: str,
        accepted: AcceptedRealtimeEvent,
        *,
        source_kind: RealtimeSourceKind,
        ingested_at: str,
    ) -> RealtimeEventRecord:
        """Count an accepted event, move its entity if it is the entity's newest report, and
        remember it; the service's lock is held."""
        key = (accepted.node_id, accepted.interface_id or "")
        entity = state.entities.get(key)
        if entity is None:
            entity = state.entities[key] = _Entity(accepted.node_id, accepted.interface_id)
            out_of_order = False
        else:
            out_of_order = (accepted.event_time_utc, accepted.event.seq) <= entity.newest
        if out_of_order:
            state.out_of_order += 1
        else:
            self._report(entity, accepted, ingested_at)
            state.last_event_timestamp_utc = accepted.event.timestamp_utc
            state.last_ingested_at_utc = ingested_at
        state.counts[accepted.status] += 1
        record = RealtimeEventRecord(
            stream_id=stream_id,
            index=accepted.index,
            event=accepted.event,
            node_id=accepted.node_id,
            interface_id=accepted.interface_id,
            status=accepted.status,
            source_kind=source_kind,
            event_time_utc=accepted.event.timestamp_utc,
            ingested_at_utc=ingested_at,
            sim_time_s=accepted.sim_time_s,
            out_of_order=out_of_order,
        )
        state.recent.append(record)
        return record

    @staticmethod
    def _report(entity: _Entity, accepted: AcceptedRealtimeEvent, ingested_at: str) -> None:
        """Make the entity hold what its newest report says."""
        event = accepted.event
        entity.newest = (accepted.event_time_utc, event.seq)
        entity.last_event_time = accepted.event_time_utc
        entity.last_seq = event.seq
        entity.last_event_timestamp_utc = event.timestamp_utc
        entity.last_ingested_at_utc = ingested_at
        if event.event_type is RealtimeEventType.KINEMATICS:
            x, y, z = event.payload["position_m"]
            entity.position_m = (float(x), float(y), float(z))
            velocity = event.payload.get("velocity_mps")
            if velocity is None:
                entity.velocity_mps = None
            else:
                vx, vy, vz = velocity
                entity.velocity_mps = (float(vx), float(vy), float(vz))
        entity.payloads[event.event_type.value] = dict(event.payload)

    # -- what a stream holds ------------------------------------------------

    def snapshot(
        self, stream_id: str, *, now_utc: datetime | None = None
    ) -> RealtimeStreamSnapshot:
        """A stream as it stands: its entities, its counts and the times of its last event.

        Whether an entity's last report still counts is judged at ``now_utc``, so an entity that
        reported once and then fell silent turns stale as the clock moves on. The counts say how
        each event was taken in, which the clock does not change.
        """
        config = self._store.stream_config(stream_id)
        now = require_aware(now_utc if now_utc is not None else self._clock(), "now_utc")
        with self._lock:
            state = self._streams.get(stream_id)
            entities = (
                () if state is None else tuple(sorted(state.entities.values(), key=_entity_order))
            )
            counts = (
                {status: 0 for status in RealtimeEventStatus}
                if state is None
                else dict(state.counts)
            )
            last_event = None if state is None else state.last_event_timestamp_utc
            last_ingested = None if state is None else state.last_ingested_at_utc
            held = [
                (
                    entity.position_m,
                    entity.velocity_mps,
                    dict(entity.payloads),
                    classify_event_time(
                        entity.last_event_time,
                        now_utc=now,
                        stale_after_ms=config.stale_after_ms,
                        future_tolerance_ms=config.future_tolerance_ms,
                    ),
                )
                for entity in entities
            ]
        return RealtimeStreamSnapshot(
            stream_id=stream_id,
            source_kind=config.source_kind,
            enabled=config.enabled,
            received=sum(counts.values()),
            live=counts[RealtimeEventStatus.LIVE],
            stale=counts[RealtimeEventStatus.STALE],
            future=counts[RealtimeEventStatus.FUTURE],
            rejected=counts[RealtimeEventStatus.REJECTED],
            last_event_timestamp_utc=last_event,
            last_ingested_at_utc=last_ingested,
            entities=tuple(
                RealtimeEntityState(
                    node_id=entity.node_id,
                    stream_id=stream_id,
                    interface_id=entity.interface_id,
                    status=status,
                    last_seq=entity.last_seq,
                    last_event_timestamp_utc=entity.last_event_timestamp_utc or None,
                    last_ingested_at_utc=entity.last_ingested_at_utc or None,
                    position_m=position,
                    velocity_mps=velocity,
                    payloads=payloads,
                )
                for entity, (position, velocity, payloads, status) in zip(
                    entities, held, strict=True
                )
            ),
        )

    def recent_events(self, stream_id: str, limit: int = 100) -> tuple[RealtimeEventRecord, ...]:
        """The newest ``limit`` events the stream took in, oldest first."""
        _require_limit(limit)
        self._store.stream_config(stream_id)
        with self._lock:
            state = self._streams.get(stream_id)
            return () if state is None else tuple(state.recent)[-limit:]

    def recent_rejections(
        self, stream_id: str, limit: int = 100
    ) -> tuple[RejectedRealtimeEvent, ...]:
        """The newest ``limit`` events the stream refused, oldest first, each with its reason."""
        _require_limit(limit)
        self._store.stream_config(stream_id)
        with self._lock:
            state = self._streams.get(stream_id)
            return () if state is None else tuple(state.refusals)[-limit:]

    def counters(self, stream_id: str) -> RealtimeStreamCounters:
        """How many events the stream took in by status, and how many arrived out of order."""
        self._store.stream_config(stream_id)
        with self._lock:
            state = self._streams.get(stream_id)
            if state is None:
                return RealtimeStreamCounters(stream_id=stream_id)
            return RealtimeStreamCounters(
                stream_id=stream_id,
                received=sum(state.counts.values()),
                out_of_order=state.out_of_order,
                **{status.value: state.counts[status] for status in RealtimeEventStatus},
            )


def _another_stream(named: str, stream_id: str) -> SchemaValidationError:
    return SchemaValidationError(
        f"stream_id names stream {named!r}, but the push is for stream {stream_id!r}",
        details={"stream_id": named, "reason": "another_stream"},
    )


def _decode_push(
    text: str, stream_id: str, source_kind: RealtimeSourceKind
) -> tuple[RealtimeSourceKind, list[object]]:
    """The events a pushed body holds, and where they are said to come from.

    A body that is one JSON document is a batch object, an array of events, or one event. Any
        other body is NDJSON: whatever is on each line is one event's worth of text.
    """
    try:
        document = json.loads(text)
    except ValueError:
        return source_kind, _ndjson_events(text)
    if isinstance(document, list):
        return source_kind, list(document)
    if isinstance(document, dict) and "events" in document:
        return _decode_envelope(document, stream_id, source_kind)
    return source_kind, [document]


def _decode_envelope(
    envelope: Mapping[str, object], stream_id: str, source_kind: RealtimeSourceKind
) -> tuple[RealtimeSourceKind, list[object]]:
    """Read a JSON batch object: its envelope with the frozen model, its events one by one.

    The envelope is the ``RealtimeEventBatch`` of the IDL and is refused whole when it breaks the
    IDL. Its events are not read here: each is checked on its own, so that one malformed event
    does not take the rest of the batch with it.
    """
    events = envelope["events"]
    if not isinstance(events, list):
        raise SchemaValidationError(
            "a batch's events must be a JSON array of events",
            details={"field": "events", "reason": "invalid_envelope"},
        )
    # What the envelope leaves out is what the push was made with: its stream, and where its
    # events are said to come from.
    declared = {
        **envelope,
        "events": [],
        "stream_id": envelope.get("stream_id", stream_id),
        "source_kind": envelope.get("source_kind", source_kind.value),
    }
    try:
        batch = RealtimeEventBatch.model_validate(declared)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise SchemaValidationError(
            f"the batch envelope is not one the IDL defines: {where}: {first['msg']}",
            details={"field": where, "reason": "invalid_envelope"},
        ) from exc
    # An envelope that names no stream is for the stream the push was made to.
    if batch.stream_id != stream_id:
        raise _another_stream(batch.stream_id, stream_id)
    return batch.source_kind, list(events)


def _require_limit(limit: int) -> None:
    if limit < 1:
        raise ValueError(f"a listing holds at least one event, not {limit}")


def _ndjson_events(text: str) -> list[object]:
    """The event of each line of NDJSON text: what the line decoded to, or what broke in it.

    A line that is blank is not an event. A line that is not JSON cannot be decoded, and stands
    in as text that could not be read, to be refused as an event like any other.
    """
    events: list[object] = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            events.append(json.loads(stripped))
        except ValueError as exc:
            events.append(Unparseable(str(exc)))
    return events
