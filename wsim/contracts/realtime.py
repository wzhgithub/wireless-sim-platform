"""Frozen contracts of the Real-Time Event IDL v1: how a live site reaches the platform.

A collector sends ``RealtimeEvent``s in a ``RealtimeEventBatch`` — pushed over HTTP or a
WebSocket, or fetched by a poller — and the platform binds each one to a canonical node and to
virtual time through the stream's ``Binding Map``. What it made of each is one of four statuses,
``live``, ``stale``, ``future`` or ``rejected``; the ones it refused come back with the reason, so
that the data-access panel can show what went wrong.

The envelope is one and the payloads are open: what each of the five event types carries is
defined by the IDL and checked where the events are taken in, one event at a time, so that one
malformed event is refused on its own and does not take the rest of its batch with it.

Every model is frozen, refuses a field it does not declare, and refuses a number that is NaN or
infinite.
"""

from __future__ import annotations

from typing import Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    field_validator,
    model_validator,
)

from wsim.contracts.enums import (
    RealtimeEventStatus,
    RealtimeEventType,
    RealtimeSourceKind,
)
from wsim.contracts.models import BindingMap
from wsim.contracts.twin import TwinFrozenModel

#: The version of the IDL a batch declares, and the only one the platform reads.
REALTIME_IDL_VERSION: Literal["1.0"] = "1.0"

#: The most events one batch holds. A larger push is refused whole, before any event is read.
MAX_EVENTS_PER_BATCH = 5000


class RealtimeEvent(TwinFrozenModel):
    """One event from a live site or a replay: where an object is, what it measured, how its links
    stand, a fault or a jammer, or the state of a node.

    ``object_id`` is the collector's own name for the thing, which the stream's ``Binding Map``
    translates to a canonical node. ``interface_id`` names the Radio Interface when the node has
    more than one; it is left out for an event of the node as a whole.
    """

    event_id: str = Field(min_length=1)
    seq: NonNegativeInt
    """The collector's count of the event in its stream, which grows from one event to the next."""
    timestamp_utc: str = Field(min_length=1)
    """When the event happened, as UTC ISO-8601 text, exactly as the collector wrote it."""
    object_id: str = Field(min_length=1)
    interface_id: str | None = None
    event_type: RealtimeEventType
    payload: dict[str, Any] = Field(default_factory=dict)
    """What the event carries, by its ``event_type``: the fields the IDL defines for that type."""


class RealtimeEventBatch(TwinFrozenModel):
    """The envelope every push and every poll answers with: a stream's events under one version of
    the IDL. A batch holds at most 5,000 events."""

    schema_version: Literal["1.0"] = REALTIME_IDL_VERSION
    """The one version of the IDL the platform reads. A batch of another version is refused."""
    stream_id: str = Field(min_length=1)
    source_kind: RealtimeSourceKind = RealtimeSourceKind.LIVE_FIELD
    events: tuple[RealtimeEvent, ...] = Field(default=(), max_length=MAX_EVENTS_PER_BATCH)


class RejectedRealtimeEvent(TwinFrozenModel):
    """An event the platform refused, and why. Its identifiers are as the collector wrote them,
    so that the panel can show which event of the batch was refused; they are empty where the
    event named none."""

    index: NonNegativeInt
    """Where the event stood in its batch, counted from zero."""
    event_id: str = ""
    object_id: str = ""
    reason: str = Field(min_length=1)
    message: str = ""


class RealtimeIngestResult(TwinFrozenModel):
    """What the platform made of one batch. The four statuses account for every event received."""

    stream_id: str = Field(min_length=1)
    received: NonNegativeInt
    live: NonNegativeInt = 0
    stale: NonNegativeInt = 0
    future: NonNegativeInt = 0
    rejected: NonNegativeInt = 0
    rejections: tuple[RejectedRealtimeEvent, ...] = ()
    """The refused events, at most as many as were rejected."""

    @model_validator(mode="after")
    def _its_statuses_account_for_every_event_once(self) -> Self:
        counted = self.live + self.stale + self.future + self.rejected
        if counted != self.received:
            raise ValueError(
                f"the statuses account for {counted} events of the {self.received} received:"
                " every event is counted once"
            )
        if len(self.rejections) > self.rejected:
            raise ValueError(
                f"rejections lists {len(self.rejections)} refused events, which is more than"
                f" the rejected count of {self.rejected}"
            )
        return self


class RealtimeStreamConfig(TwinFrozenModel):
    """A realtime stream: where its events come from, how they are bound to the scenario's nodes,
    and after how long an event counts as no longer current.

    An event is ``live`` when it is neither too old nor ahead of the platform's clock by more than
    ``future_tolerance_ms``, ``stale`` when it is older than ``stale_after_ms``, and ``future``
    when it is that far ahead.
    """

    stream_id: str = Field(min_length=1)
    name: str = ""
    source_kind: RealtimeSourceKind = RealtimeSourceKind.LIVE_FIELD
    binding_map: BindingMap = Field(default_factory=BindingMap)
    stale_after_ms: PositiveFloat = 10_000.0
    future_tolerance_ms: NonNegativeFloat = 0.0
    enabled: bool = True


class RealtimePollerConfig(TwinFrozenModel):
    """A poller: the gateway fetching a stream's events from an address on a period. The address
    is ``http`` or ``https`` and no other scheme.

    ``headers`` are sent with every fetch, an authorization header among them: their values are
    secrets, which no answer to the console repeats.
    """

    poller_id: str = Field(min_length=1)
    stream_id: str = Field(min_length=1)
    url: str = Field(min_length=1)
    poll_interval_ms: PositiveFloat = 1000.0
    timeout_ms: PositiveInt = 2000
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True

    @field_validator("url")
    @classmethod
    def _its_address_is_http(cls, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(
                f"a poller fetches from an http or https address; {url!r} names the scheme"
                f" {parts.scheme!r}"
            )
        return url


class RealtimeEntityState(TwinFrozenModel):
    """A canonical node as a stream last reported it, and whether what it reported still counts."""

    node_id: str = Field(min_length=1)
    stream_id: str = Field(min_length=1)
    interface_id: str | None = None
    status: RealtimeEventStatus
    last_seq: NonNegativeInt | None = None
    last_event_timestamp_utc: str | None = None
    """When the last event happened, as its collector wrote it."""
    last_ingested_at_utc: str | None = None
    """When the platform took the last event in, as UTC ISO-8601 text."""
    position_m: tuple[float, float, float] | None = None
    velocity_mps: tuple[float, float, float] | None = None
    payloads: dict[str, Any] = Field(default_factory=dict)
    """The latest payload of each event type the node has reported, by ``event_type``."""


class RealtimeStreamSnapshot(TwinFrozenModel):
    """A stream as it stands: its entities, how many events it has taken in, and when the last
    one came."""

    stream_id: str = Field(min_length=1)
    source_kind: RealtimeSourceKind = RealtimeSourceKind.LIVE_FIELD
    enabled: bool = True
    received: NonNegativeInt = 0
    live: NonNegativeInt = 0
    stale: NonNegativeInt = 0
    future: NonNegativeInt = 0
    rejected: NonNegativeInt = 0
    last_event_timestamp_utc: str | None = None
    last_ingested_at_utc: str | None = None
    entities: tuple[RealtimeEntityState, ...] = ()
