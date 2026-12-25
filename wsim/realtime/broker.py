"""The fan-out that carries ``Realtime Event``s from a stream to its subscribers.

:class:`RealtimeBroker` holds one lane per ``stream_id``, and nothing is shared between lanes
or between brokers: an event published to a stream reaches the subscribers of that stream only.

A subscriber that reads over a WebSocket may be slow, or may stop reading when its connection
drops. So every subscription has a queue of its own with a fixed depth. A publisher never waits
and never fails: when a queue is full the oldest event in it is dropped for the newest, and the
subscription counts what it lost. The memory a broker holds is therefore bounded by its
subscribers, however fast events are published and however slowly they are read.

A subscription may be read from the event loop, with :meth:`RealtimeSubscription.recv`, and
published to from any thread. A publish leaves at most one wake-up queued on the reader's event
loop, so a flood of events from other threads cannot grow that loop's queue either.
"""

from __future__ import annotations

import asyncio
import threading
from collections import deque
from collections.abc import AsyncIterator

from pydantic import ConfigDict

from wsim.contracts import (
    FrozenModel,
    RealtimeEvent,
    RealtimeEventStatus,
    RealtimeSourceKind,
)

#: The most events one subscriber may have waiting; an older one is dropped for a newer.
MAX_SUBSCRIBER_QUEUE = 256


class RealtimeEventRecord(FrozenModel):
    """A ``Realtime Event`` as the platform took it in: bound, marked and stamped.

    ``event`` and ``event_time_utc`` are as the collector wrote them; ``ingested_at_utc`` is when
    the platform took the event in. ``out_of_order`` says that a newer report of the same entity
    had already arrived, so the event was counted but did not move the entity.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    stream_id: str
    index: int
    event: RealtimeEvent
    node_id: str
    interface_id: str | None
    status: RealtimeEventStatus
    source_kind: RealtimeSourceKind
    event_time_utc: str
    ingested_at_utc: str
    sim_time_s: float | None
    out_of_order: bool


class RealtimeSubscriptionClosed(Exception):
    """A subscription that was closed has no more events to give."""


class RealtimeSubscription:
    """One subscriber's bounded queue of the ``Realtime Event``s of one stream.

    It is read from one event loop, by one coroutine at a time.
    """

    def __init__(self, broker: RealtimeBroker, stream_id: str, capacity: int) -> None:
        self._broker = broker
        self._stream_id = stream_id
        self._capacity = capacity
        self._queue: deque[RealtimeEventRecord] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._dropped = 0
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._waiter: asyncio.Future[None] | None = None
        self._wake_pending = False

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}({self._stream_id!r}, pending={self.pending},"
            f" dropped={self._dropped}, closed={self._closed})"
        )

    @property
    def stream_id(self) -> str:
        """The stream whose events this subscription receives."""
        return self._stream_id

    @property
    def capacity(self) -> int:
        """The most events that may wait in this subscription's queue."""
        return self._capacity

    @property
    def pending(self) -> int:
        """How many events are waiting to be read."""
        with self._lock:
            return len(self._queue)

    @property
    def dropped(self) -> int:
        """How many events were dropped from this subscription's queue to make room."""
        return self._dropped

    @property
    def closed(self) -> bool:
        """Whether this subscription was closed, and will receive no more events."""
        with self._lock:
            return self._closed

    async def recv(self) -> RealtimeEventRecord:
        """Wait for the next event; raise :class:`RealtimeSubscriptionClosed` once closed."""
        while True:
            with self._lock:
                if self._queue:
                    return self._queue.popleft()
                if self._closed:
                    raise RealtimeSubscriptionClosed(
                        f"the subscription to stream {self._stream_id!r} is closed"
                    )
                loop = asyncio.get_running_loop()
                if self._waiter is not None and not self._waiter.done():
                    raise RuntimeError(
                        "a subscription is read by one coroutine at a time; another is waiting"
                        " on this one"
                    )
                # Whether an event is waiting and the wake-up to wait for are decided together,
                # under one lock, so a publish can never fall between the two.
                self._loop = loop
                waiter = loop.create_future()
                self._waiter = waiter
            await waiter

    async def records(self) -> AsyncIterator[RealtimeEventRecord]:
        """Yield events until the subscription closes, and close it when the reading ends.

        The subscription is closed whether the reading ends because the subscription closed,
        because the reader stops, or because the reader's task is cancelled, as it is when a
        WebSocket connection drops. A cancelled or failing reader closes it at once; a reader
        that stops by leaving the loop early closes it when the event loop next runs.
        """
        try:
            while True:
                yield await self.recv()
        except RealtimeSubscriptionClosed:
            return
        finally:
            self.close()

    def get_nowait(self) -> RealtimeEventRecord | None:
        """The oldest waiting event, or ``None`` when none is waiting."""
        with self._lock:
            return self._queue.popleft() if self._queue else None

    def drain(self) -> tuple[RealtimeEventRecord, ...]:
        """Every waiting event, oldest first, leaving the queue empty."""
        with self._lock:
            taken = tuple(self._queue)
            self._queue.clear()
        return taken

    def close(self) -> None:
        """Unsubscribe and discard whatever was waiting; safe to call more than once."""
        self._mark_closed()
        self._broker.unsubscribe(self)

    # -- the broker's side, called while nobody holds this subscription's lock ---------------

    def _offer(self, record: RealtimeEventRecord) -> bool:
        """Put ``record`` in the queue, dropping the oldest one if the queue is full.

        ``False`` when the subscription is closed, or when the event loop its reader waited on
        is gone: there is nobody left to read it, and the subscription is then ended.
        """
        with self._lock:
            if self._closed:
                return False
            if len(self._queue) == self._capacity:
                self._dropped += 1
            self._queue.append(record)
            loop, wake = self._loop, not self._wake_pending
            if wake:
                self._wake_pending = True
        if wake and loop is not None and not self._wake(loop):
            self._broker.forget(self)
            return False
        return True

    def _mark_closed(self) -> None:
        """End the subscription; a reader that is waiting is let go."""
        with self._lock:
            self._closed = True
            self._queue.clear()
            loop, wake = self._loop, not self._wake_pending
            if wake:
                self._wake_pending = True
        if wake and loop is not None:
            self._wake(loop)

    def _wake(self, loop: asyncio.AbstractEventLoop) -> bool:
        """Queue one wake-up of the reader on ``loop``; ``False`` when ``loop`` is gone.

        One wake-up is queued at a time. A reader that wakes finds every event published since
        its last look, so the ones published meanwhile need no wake-up of their own.
        """
        try:
            loop.call_soon_threadsafe(self._release)
        except RuntimeError:
            return False
        return True

    def _release(self) -> None:
        """Let a waiting reader look at its queue again; runs on the reader's event loop."""
        with self._lock:
            self._wake_pending = False
            waiter, self._waiter = self._waiter, None
        if waiter is not None and not waiter.done():
            waiter.set_result(None)


class RealtimeBroker:
    """Publish/subscribe fan-out of ``Realtime Event``s, one lane per ``stream_id``.

    An instance holds the subscriptions of its streams and nothing else: two brokers share no
    state, and a broker is safe to publish to and subscribe from on any thread.
    """

    def __init__(self, *, max_queue: int = MAX_SUBSCRIBER_QUEUE) -> None:
        if max_queue < 1:
            raise ValueError(f"a subscriber queue holds at least one event, not {max_queue}")
        self._max_queue = max_queue
        self._lock = threading.RLock()
        self._subscribers: dict[str, list[RealtimeSubscription]] = {}

    def subscribe(self, stream_id: str) -> RealtimeSubscription:
        """Open a subscription to ``stream_id``."""
        if not stream_id:
            raise ValueError("a subscription names the stream it listens to")
        with self._lock:
            subscription = RealtimeSubscription(self, stream_id, self._max_queue)
            self._subscribers.setdefault(stream_id, []).append(subscription)
            return subscription

    def unsubscribe(self, subscription: RealtimeSubscription) -> bool:
        """End a subscription; ``False`` when it was already ended."""
        with self._lock:
            return self._remove(subscription)

    def publish(self, stream_id: str, record: RealtimeEventRecord) -> int:
        """Give ``record`` to every subscriber of ``stream_id``; return how many there are.

        The subscribers of a stream all receive its events in one order, whoever published them
        and from whichever thread. An event is given even to a subscriber whose queue is full,
        where it displaces the oldest one.
        """
        with self._lock:
            members = tuple(self._subscribers.get(stream_id, ()))
            return sum(member._offer(record) for member in members)

    def subscriber_count(self, stream_id: str) -> int:
        """How many subscribers ``stream_id`` has."""
        with self._lock:
            return len(self._subscribers.get(stream_id, ()))

    def close(self) -> int:
        """End every subscription; return how many were open."""
        with self._lock:
            members = [member for group in self._subscribers.values() for member in group]
            self._subscribers.clear()
        for member in members:
            member._mark_closed()
        return len(members)

    # -- a subscription's side ------------------------------------------------------------

    def forget(self, subscription: RealtimeSubscription) -> bool:
        """End a subscription whose reader can no longer be woken; drop whatever it held."""
        with self._lock:
            self._remove(subscription)
        subscription._mark_closed()
        return True

    def _remove(self, subscription: RealtimeSubscription) -> bool:
        """Take ``subscription`` out of its stream's lane; the broker's lock is held."""
        members = self._subscribers.get(subscription.stream_id)
        if members is None or subscription not in members:
            return False
        members.remove(subscription)
        if not members:
            del self._subscribers[subscription.stream_id]
        return True
