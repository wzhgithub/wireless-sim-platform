"""The fan-out to subscribers: what each one gets, what a slow one loses, and what a
disconnect leaves behind."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

import pytest

from wsim.contracts import (
    RealtimeEvent,
    RealtimeEventStatus,
    RealtimeEventType,
    RealtimeSourceKind,
)
from wsim.realtime import (
    MAX_SUBSCRIBER_QUEUE,
    RealtimeBroker,
    RealtimeEventRecord,
    RealtimeSubscriptionClosed,
)

#: Long enough for a waiting step on a machine that is shared with other work.
PATIENCE = 30.0


def record(stream_id: str, number: int) -> RealtimeEventRecord:
    """The record of one live kinematics event of ``stream_id``, told apart by ``number``."""
    return RealtimeEventRecord(
        stream_id=stream_id,
        index=0,
        event=RealtimeEvent(
            event_id=f"evt-{number:06d}",
            seq=number,
            timestamp_utc="2026-12-25T10:30:00.100Z",
            object_id="dog-01",
            event_type=RealtimeEventType.KINEMATICS,
            payload={"position_m": [8.25, 3.4, 0.5]},
        ),
        node_id="node-dog-01",
        interface_id=None,
        status=RealtimeEventStatus.LIVE,
        source_kind=RealtimeSourceKind.LIVE_FIELD,
        event_time_utc="2026-12-25T10:30:00.100Z",
        ingested_at_utc="2026-12-25T10:30:00.100000Z",
        sim_time_s=None,
        out_of_order=False,
    )


def numbers(records: Any) -> list[int]:
    return [one.event.seq for one in records]


# ---------------------------------------------------------------------------
# what a subscriber gets
# ---------------------------------------------------------------------------


def test_a_subscriber_receives_what_is_published_to_its_stream_and_nothing_else() -> None:
    broker = RealtimeBroker()
    lab = broker.subscribe("site-lab-01")
    factory = broker.subscribe("site-factory-02")

    assert broker.publish("site-lab-01", record("site-lab-01", 1)) == 1
    assert broker.publish("site-factory-02", record("site-factory-02", 10)) == 1
    assert broker.publish("site-lab-01", record("site-lab-01", 2)) == 1
    assert broker.publish("site-nowhere", record("site-nowhere", 99)) == 0

    assert numbers(lab.drain()) == [1, 2]
    assert numbers(factory.drain()) == [10]
    assert broker.subscriber_count("site-lab-01") == 1
    assert broker.subscriber_count("site-nowhere") == 0


def test_a_second_subscriber_of_a_stream_receives_the_same_events() -> None:
    broker = RealtimeBroker()
    first = broker.subscribe("s")
    second = broker.subscribe("s")

    assert broker.publish("s", record("s", 1)) == 2

    assert numbers(first.drain()) == [1]
    assert numbers(second.drain()) == [1]
    assert broker.subscriber_count("s") == 2


async def test_a_subscriber_that_is_waiting_is_woken_by_a_publish_from_the_event_loop() -> None:
    broker = RealtimeBroker()
    subscription = broker.subscribe("s")
    waiting = asyncio.create_task(subscription.recv())
    await asyncio.sleep(0)

    broker.publish("s", record("s", 7))

    assert (await asyncio.wait_for(waiting, PATIENCE)).event.seq == 7


async def test_a_subscriber_that_is_waiting_is_woken_by_a_publish_from_another_thread() -> None:
    broker = RealtimeBroker()
    subscription = broker.subscribe("s")
    waiting = asyncio.create_task(subscription.recv())
    await asyncio.sleep(0)

    delivered = await asyncio.get_running_loop().run_in_executor(
        None, broker.publish, "s", record("s", 8)
    )

    assert delivered == 1
    assert (await asyncio.wait_for(waiting, PATIENCE)).event.seq == 8


async def test_every_event_reaches_a_waiting_subscriber_once_and_in_order() -> None:
    broker = RealtimeBroker()
    subscription = broker.subscribe("s")
    received: list[int] = []

    async def read_until(total: int) -> None:
        while len(received) < total:
            received.append((await subscription.recv()).event.seq)

    reader = asyncio.create_task(read_until(200))
    await asyncio.sleep(0)
    for number in range(200):
        broker.publish("s", record("s", number))
        if number % 7 == 0:
            await asyncio.sleep(0)

    await asyncio.wait_for(reader, PATIENCE)

    assert received == list(range(200))
    assert subscription.dropped == 0


def test_a_record_is_written_as_json_for_a_subscriber_over_a_websocket() -> None:
    written = json.loads(record("site-lab-01", 1).model_dump_json())

    assert written["stream_id"] == "site-lab-01"
    assert written["node_id"] == "node-dog-01"
    assert written["status"] == "live"
    assert written["source_kind"] == "live_field"
    assert written["event"]["seq"] == 1
    assert written["out_of_order"] is False


# ---------------------------------------------------------------------------
# a slow subscriber
# ---------------------------------------------------------------------------


def test_a_slow_subscriber_keeps_only_the_newest_events_and_counts_what_it_lost() -> None:
    broker = RealtimeBroker()
    slow = broker.subscribe("s")

    for number in range(1, 301):
        broker.publish("s", record("s", number))

    assert MAX_SUBSCRIBER_QUEUE == 256
    assert (slow.pending, slow.dropped) == (256, 44)
    kept = slow.drain()
    assert (numbers(kept)[0], numbers(kept)[-1], len(kept)) == (45, 300, 256)


def test_the_queue_of_a_subscriber_is_as_deep_as_the_broker_was_made() -> None:
    broker = RealtimeBroker(max_queue=2)
    shallow = broker.subscribe("s")

    for number in range(1, 5):
        broker.publish("s", record("s", number))

    assert (shallow.capacity, numbers(shallow.drain()), shallow.dropped) == (2, [3, 4], 2)


def test_a_broker_whose_queue_holds_nothing_is_refused() -> None:
    with pytest.raises(ValueError):
        RealtimeBroker(max_queue=0)


def test_a_subscriber_that_keeps_up_loses_nothing_while_another_falls_behind() -> None:
    broker = RealtimeBroker()
    slow = broker.subscribe("s")
    quick = broker.subscribe("s")
    read: list[int] = []

    for number in range(300):
        broker.publish("s", record("s", number))
        if quick.pending >= 200:  # this one reads as the events come
            read.extend(numbers(quick.drain()))
    read.extend(numbers(quick.drain()))

    assert read == list(range(300))
    assert quick.dropped == 0
    assert (len(slow.drain()), slow.dropped) == (256, 44)


# ---------------------------------------------------------------------------
# a subscriber that goes away
# ---------------------------------------------------------------------------


def test_a_closed_subscription_is_forgotten_and_receives_nothing_more() -> None:
    broker = RealtimeBroker()
    subscription = broker.subscribe("s")
    broker.publish("s", record("s", 1))

    subscription.close()

    assert subscription.drain() == ()
    assert broker.subscriber_count("s") == 0
    assert broker.publish("s", record("s", 2)) == 0
    assert subscription.get_nowait() is None
    subscription.close()  # closing again is harmless
    assert broker.unsubscribe(subscription) is False


async def test_a_subscriber_waiting_on_a_closed_subscription_is_let_go() -> None:
    broker = RealtimeBroker()
    subscription = broker.subscribe("s")
    waiting = asyncio.create_task(subscription.recv())
    await asyncio.sleep(0)

    subscription.close()

    with pytest.raises(RealtimeSubscriptionClosed):
        await asyncio.wait_for(waiting, PATIENCE)


async def test_a_subscriber_whose_reader_stops_taking_events_is_forgotten() -> None:
    broker = RealtimeBroker()
    subscription = broker.subscribe("s")
    broker.publish("s", record("s", 1))

    async for _ in subscription.records():
        break
    # A reader that stops lets go of its loop on the event loop's next turns.
    for _ in range(100):
        if broker.subscriber_count("s") == 0:
            break
        await asyncio.sleep(0)

    assert broker.subscriber_count("s") == 0


async def test_a_subscriber_whose_connection_drops_mid_stream_is_forgotten() -> None:
    broker = RealtimeBroker()
    subscription = broker.subscribe("s")

    async def read_forever() -> None:
        async for _ in subscription.records():
            pass

    reader = asyncio.create_task(read_forever())
    await asyncio.sleep(0)
    assert broker.subscriber_count("s") == 1

    broker.publish("s", record("s", 1))
    await asyncio.sleep(0)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader

    assert broker.subscriber_count("s") == 0
    assert broker.publish("s", record("s", 2)) == 0


def test_a_subscriber_whose_event_loop_is_gone_is_forgotten_on_the_next_publish() -> None:
    broker = RealtimeBroker()
    subscription = broker.subscribe("s")
    started = threading.Event()
    loop_closed = threading.Event()

    def wait_in_another_loop() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        waiting = loop.create_task(subscription.recv())
        loop.call_soon(started.set)
        try:
            loop.run_until_complete(asyncio.sleep(0))
        finally:
            waiting.cancel()
            loop.close()
            loop_closed.set()

    thread = threading.Thread(target=wait_in_another_loop)
    thread.start()
    assert started.wait(PATIENCE)
    thread.join(PATIENCE)
    assert loop_closed.is_set()

    assert broker.publish("s", record("s", 1)) == 0
    assert broker.subscriber_count("s") == 0


def test_closing_the_broker_ends_every_subscription() -> None:
    broker = RealtimeBroker()
    first = broker.subscribe("s")
    second = broker.subscribe("t")
    orphan = broker.subscribe("t")

    assert broker.close() == 3

    assert broker.subscriber_count("s") == 0
    assert first.drain() == () and second.pending == 0
    with pytest.raises(RealtimeSubscriptionClosed):
        asyncio.run(orphan.recv())
    assert broker.close() == 0


# ---------------------------------------------------------------------------
# no state is shared
# ---------------------------------------------------------------------------


def test_two_brokers_share_no_subscribers_and_no_events() -> None:
    mine = RealtimeBroker()
    yours = RealtimeBroker()
    subscription = mine.subscribe("s")

    assert yours.publish("s", record("s", 1)) == 0

    assert subscription.drain() == ()
    assert (mine.subscriber_count("s"), yours.subscriber_count("s")) == (1, 0)


def test_a_record_published_after_a_stream_ends_does_not_reach_its_old_subscribers() -> None:
    broker = RealtimeBroker()
    before = broker.subscribe("s")
    before.close()
    after = broker.subscribe("s")

    broker.publish("s", record("s", 1))

    assert before.pending == 0
    assert numbers(after.drain()) == [1]


# ---------------------------------------------------------------------------
# many publishers and many subscribers at once
# ---------------------------------------------------------------------------


async def test_many_publishers_and_subscribers_account_for_every_event_once() -> None:
    broker = RealtimeBroker()
    streams = ("site-a", "site-b")
    subscribers = {(stream, n): broker.subscribe(stream) for stream in streams for n in range(3)}
    read: dict[tuple[str, int], list[int]] = {key: [] for key in subscribers}
    per_stream = 1_000

    async def read_until_closed(key: tuple[str, int]) -> None:
        subscription = subscribers[key]
        async for one in subscription.records():
            read[key].append(one.event.seq)

    readers = [asyncio.create_task(read_until_closed(key)) for key in subscribers]
    await asyncio.sleep(0)

    def publish(thread: int) -> None:
        for number in range(per_stream // 2):
            stream = streams[number % 2]
            broker.publish(stream, record(stream, thread * per_stream + number))

    publishers = [threading.Thread(target=publish, args=(thread,)) for thread in range(4)]
    for publisher in publishers:
        publisher.start()
    try:
        # Every event is either read or dropped: once the two add up, none is left waiting.
        for _ in range(2_000):
            if all(len(read[key]) + subscribers[key].dropped >= per_stream for key in subscribers):
                break
            await asyncio.sleep(0.005)
    finally:
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        for publisher in publishers:
            publisher.join(PATIENCE)

    for key, subscription in subscribers.items():
        stream = key[0]
        expected = {
            thread * per_stream + number
            for thread in range(4)
            for number in range(per_stream // 2)
            if number % 2 == streams.index(stream)
        }
        received = read[key]
        assert len(received) + subscription.dropped == per_stream
        assert len(received) == len(set(received))
        assert set(received) <= expected
        assert subscription.pending == 0
    assert sum(broker.subscriber_count(stream) for stream in streams) == 0
