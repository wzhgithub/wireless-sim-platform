"""The GPU budget several jobs share (seam: ``GpuBudgetArbiter`` / ``GpuLease`` / ``ArbiterStats``).

Every reading is taken through ``stats()`` and every permit through ``acquire``: nothing inside
the arbiter is reached from here. The tests that put several threads to one arbiter wait for what
must happen rather than for a fixed delay, so a busy machine slows them without failing them.
"""

from __future__ import annotations

import dataclasses
import os
import random
import signal
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from types import FrameType
from typing import Any, cast

import pytest

from wsim.compute import ArbiterStats, GpuBudgetArbiter, GpuLease
from wsim.contracts.errors import ControlTimeoutError, SchemaValidationError, WsimError


def reading(
    max_slots: int,
    max_vram_bytes: int,
    *,
    active: int = 0,
    used: int = 0,
    waiting: int = 0,
    peak_active: int = 0,
    peak_used: int = 0,
    acquired: int = 0,
    timed_out: int = 0,
) -> ArbiterStats:
    """The reading expected of an arbiter: its limits, then how much of them is in use."""
    return ArbiterStats(
        max_slots=max_slots,
        active_slots=active,
        max_vram_bytes=max_vram_bytes,
        used_vram_bytes=used,
        waiting_count=waiting,
        peak_active_slots=peak_active,
        peak_used_vram_bytes=peak_used,
        total_acquired=acquired,
        total_timeouts=timed_out,
    )


#: Longer than any correct wait in these tests; a request past it is stuck, not slow.
PATIENCE_S = 30.0


class Request:
    """One ``acquire`` made by a thread of its own, and how it ended.

    What that thread found is kept on the request: a thread that fails does not fail a test by
    itself, so the test reads the outcome and asserts on it.
    """

    def __init__(
        self, arbiter: GpuBudgetArbiter, vram_bytes: int, timeout_s: float | None = None
    ) -> None:
        self.vram_bytes = vram_bytes
        self.done = threading.Event()
        self.lease: GpuLease | None = None
        self.used_vram_when_granted = -1
        self.error: BaseException | None = None
        self._arbiter = arbiter
        self._timeout_s = timeout_s
        self._thread = threading.Thread(target=self._acquire, daemon=True)

    def _acquire(self) -> None:
        try:
            self.lease = self._arbiter.acquire(self.vram_bytes, timeout_s=self._timeout_s)
            self.used_vram_when_granted = self._arbiter.stats().used_vram_bytes
        except Exception as error:
            self.error = error
        finally:
            self.done.set()

    def start(self) -> Request:
        self._thread.start()
        return self

    def granted(self) -> GpuLease:
        """The lease, once the request has been granted; a refusal fails the test with its cause."""
        self._settle()
        assert self.error is None, f"the request was refused instead: {self.error!r}"
        assert self.lease is not None
        return self.lease

    def timed_out(self) -> ControlTimeoutError:
        """The refusal, once the request has given up; a permit fails the test."""
        self._settle()
        assert isinstance(self.error, ControlTimeoutError), (
            f"the request did not time out: lease={self.lease!r} error={self.error!r}"
        )
        return self.error

    def _settle(self) -> None:
        assert self.done.wait(PATIENCE_S), (
            f"the request for {self.vram_bytes} bytes neither got a permit nor gave up"
        )
        self._thread.join(PATIENCE_S)


def settled(arbiter: GpuBudgetArbiter, condition: Callable[[ArbiterStats], bool]) -> ArbiterStats:
    """The first reading of the arbiter that satisfies ``condition``.

    Used only for what a correct arbiter is bound to show sooner or later, such as a request
    that has joined the queue, so the test waits for it to happen instead of guessing a delay.
    """
    deadline = time.monotonic() + PATIENCE_S
    while True:
        stats = arbiter.stats()
        if condition(stats):
            return stats
        assert time.monotonic() < deadline, f"no reading satisfied the condition; last was {stats}"
        time.sleep(0.0005)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_slots", 0),
        ("max_slots", -1),
        ("max_slots", True),
        ("max_slots", 1.0),
        ("max_slots", "2"),
        ("max_vram_bytes", -1),
        ("max_vram_bytes", False),
        ("max_vram_bytes", 2.5),
    ],
)
def test_an_arbiter_refuses_limits_that_are_no_budget(field: str, value: object) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        GpuBudgetArbiter(**cast(dict[str, Any], {field: value}))

    assert refused.value.http_status == 400
    assert refused.value.error_code == "SCHEMA_VALIDATION_ERROR"


def test_a_new_arbiter_is_empty() -> None:
    assert GpuBudgetArbiter().stats() == reading(max_slots=1, max_vram_bytes=0)
    assert GpuBudgetArbiter(3, 1024).stats() == reading(max_slots=3, max_vram_bytes=1024)


def test_acquiring_takes_a_slot_and_its_bytes_and_releasing_gives_them_back() -> None:
    arbiter = GpuBudgetArbiter(max_slots=2, max_vram_bytes=100)

    lease = arbiter.acquire(40)

    assert isinstance(lease, GpuLease)
    assert arbiter.stats() == reading(
        2, 100, active=1, used=40, peak_active=1, peak_used=40, acquired=1
    )

    lease.release()

    assert arbiter.stats() == reading(2, 100, peak_active=1, peak_used=40, acquired=1)


@pytest.mark.parametrize("vram_bytes", [-1, True, 1.5, "10", None])
def test_a_request_that_is_no_byte_count_is_refused_and_leaves_the_budget_alone(
    vram_bytes: object,
) -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)

    with pytest.raises(SchemaValidationError) as refused:
        arbiter.acquire(cast(int, vram_bytes))

    assert isinstance(refused.value, WsimError)
    assert arbiter.stats() == reading(1, 100)


@pytest.mark.parametrize(
    "timeout_s",
    [
        -1,
        -0.5,
        True,
        float("inf"),
        float("nan"),
        "1",
        pytest.param(10**400, id="int-too-large-for-a-clock"),
        pytest.param(-(10**400), id="int-too-far-below-zero-for-a-clock"),
    ],
)
def test_a_timeout_that_is_no_duration_is_refused_and_leaves_the_budget_alone(
    timeout_s: object,
) -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)

    with pytest.raises(SchemaValidationError) as refused:
        arbiter.acquire(10, timeout_s=cast(float, timeout_s))

    assert refused.value.http_status == 400
    assert arbiter.stats() == reading(1, 100)


def test_a_request_for_the_whole_budget_is_granted_and_one_byte_more_is_refused() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)

    whole = arbiter.acquire(100)

    assert arbiter.stats() == reading(
        1, 100, active=1, used=100, peak_active=1, peak_used=100, acquired=1
    )

    whole.release()

    with pytest.raises(SchemaValidationError):
        arbiter.acquire(101)

    assert arbiter.stats() == reading(1, 100, peak_active=1, peak_used=100, acquired=1)


def test_an_oversized_request_is_refused_at_once_and_never_queues() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    arbiter.acquire(60)

    # More than the whole budget, so no release could ever make room for it.
    with pytest.raises(SchemaValidationError):
        arbiter.acquire(101)

    # Neither the holder nor the counters moved, and the request did not queue behind the holder.
    assert arbiter.stats() == reading(
        1, 100, active=1, used=60, peak_active=1, peak_used=60, acquired=1
    )


def test_a_request_for_a_negative_number_of_bytes_is_refused() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)

    with pytest.raises(SchemaValidationError):
        arbiter.acquire(-1)

    assert arbiter.stats() == reading(1, 100)


def test_in_slot_only_mode_a_request_may_take_no_bytes_and_no_more() -> None:
    arbiter = GpuBudgetArbiter(max_slots=2)

    lease = arbiter.acquire(0)
    other = arbiter.acquire()

    assert lease.vram_bytes == 0 and other.vram_bytes == 0
    assert arbiter.stats() == reading(2, 0, active=2, peak_active=2, acquired=2)

    with pytest.raises(SchemaValidationError):
        arbiter.acquire(1)


def test_a_stats_reading_is_a_snapshot_that_cannot_be_changed() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)

    before = arbiter.stats()
    lease = arbiter.acquire(30)

    assert before.active_slots == 0 and before.total_acquired == 0
    with pytest.raises(dataclasses.FrozenInstanceError):
        before.active_slots = 5  # type: ignore[misc]
    lease.release()
    assert arbiter.stats().active_slots == 0
    assert before.active_slots == 0


def test_one_arbiters_permits_are_not_anothers() -> None:
    mine, yours = GpuBudgetArbiter(), GpuBudgetArbiter(max_vram_bytes=8)

    lease = mine.acquire()
    yours.acquire(8).release()

    assert mine.stats() == reading(1, 0, active=1, peak_active=1, acquired=1)
    assert yours.stats() == reading(1, 8, peak_active=1, peak_used=8, acquired=1)
    lease.release()
    assert mine.stats().active_slots == 0


def test_releasing_a_lease_again_gives_its_permit_back_only_once() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    lease = arbiter.acquire(30)

    lease.release()
    lease.release()
    lease.release()

    # A second release neither frees a slot nobody holds nor returns bytes nobody holds.
    assert arbiter.stats() == reading(1, 100, peak_active=1, peak_used=30, acquired=1)
    with arbiter.acquire(100):
        assert arbiter.stats().active_slots == 1
    assert arbiter.stats() == reading(1, 100, peak_active=1, peak_used=100, acquired=2)


def test_a_released_lease_cannot_free_the_permit_taken_after_it() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    first = arbiter.acquire(30)
    first.release()

    second = arbiter.acquire(70)
    first.release()

    assert arbiter.stats() == reading(
        1, 100, active=1, used=70, peak_active=1, peak_used=70, acquired=2
    )
    second.release()
    assert arbiter.stats() == reading(1, 100, peak_active=1, peak_used=70, acquired=2)


def test_leaving_a_with_block_gives_the_permit_back() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)

    with arbiter.acquire(30) as lease:
        assert isinstance(lease, GpuLease)
        assert arbiter.stats() == reading(
            1, 100, active=1, used=30, peak_active=1, peak_used=30, acquired=1
        )

    assert arbiter.stats() == reading(1, 100, peak_active=1, peak_used=30, acquired=1)


def test_an_exception_in_the_body_gives_the_permit_back_before_it_propagates() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)

    with pytest.raises(RuntimeError, match="the kernel failed"), arbiter.acquire(30):
        raise RuntimeError("the kernel failed")

    assert arbiter.stats() == reading(1, 100, peak_active=1, peak_used=30, acquired=1)


def test_a_permit_released_inside_the_body_is_not_given_back_again_on_the_way_out() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)

    with arbiter.acquire(30) as lease:
        lease.release()
        with arbiter.acquire(100) as later:
            assert arbiter.stats() == reading(
                1, 100, active=1, used=100, peak_active=1, peak_used=100, acquired=2
            )
        assert later.vram_bytes == 100

    assert arbiter.stats() == reading(1, 100, peak_active=1, peak_used=100, acquired=2)


def test_a_request_waits_while_the_budget_is_full_and_is_granted_once_it_is_freed() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    holder = arbiter.acquire(100)

    waiter = Request(arbiter, 100).start()

    assert settled(arbiter, lambda stats: stats.waiting_count == 1) == reading(
        1, 100, active=1, used=100, waiting=1, peak_active=1, peak_used=100, acquired=1
    )
    holder.release()
    assert waiter.granted().vram_bytes == 100
    assert arbiter.stats() == reading(
        1, 100, active=1, used=100, peak_active=1, peak_used=100, acquired=2
    )


def test_a_request_that_cannot_wait_long_enough_times_out_and_leaves_nothing_behind() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    holder = arbiter.acquire(100)
    asked_at = time.monotonic()

    with pytest.raises(ControlTimeoutError) as refused:
        arbiter.acquire(100, timeout_s=0.05)

    # It waited as long as it was told to before it gave up.
    assert time.monotonic() - asked_at >= 0.045
    assert isinstance(refused.value, WsimError)
    assert refused.value.http_status == 504
    assert refused.value.error_code == "CONTROL_TIMEOUT"
    assert arbiter.stats() == reading(
        1, 100, active=1, used=100, peak_active=1, peak_used=100, acquired=1, timed_out=1
    )

    # The request that gave up is not in the way of one that can wait for the same permit.
    waiter = Request(arbiter, 100).start()
    settled(arbiter, lambda stats: stats.waiting_count == 1)
    holder.release()
    waiter.granted()
    assert arbiter.stats() == reading(
        1, 100, active=1, used=100, peak_active=1, peak_used=100, acquired=2, timed_out=1
    )


def test_a_request_asked_to_wait_no_longer_than_nothing_gives_up_at_once() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    holder = arbiter.acquire(100)

    with pytest.raises(ControlTimeoutError):
        arbiter.acquire(40, timeout_s=0)
    with pytest.raises(ControlTimeoutError):
        arbiter.acquire(40, timeout_s=0)

    assert arbiter.stats() == reading(
        1, 100, active=1, used=100, peak_active=1, peak_used=100, acquired=1, timed_out=2
    )
    holder.release()

    # The same wait is no obstacle where the budget is free.
    with arbiter.acquire(40, timeout_s=0) as lease:
        assert lease.vram_bytes == 40
    assert arbiter.stats() == reading(1, 100, peak_active=1, peak_used=100, acquired=2, timed_out=2)


def test_a_holder_that_asks_its_full_arbiter_again_gives_up_when_its_wait_runs_out() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    holder = arbiter.acquire(100)

    with pytest.raises(ControlTimeoutError):
        arbiter.acquire(100, timeout_s=0.05)

    assert arbiter.stats() == reading(
        1, 100, active=1, used=100, peak_active=1, peak_used=100, acquired=1, timed_out=1
    )
    holder.release()


def test_an_exception_in_the_body_hands_the_permit_to_the_next_waiter() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    waiter: Request | None = None

    with pytest.raises(RuntimeError, match="the kernel failed"), arbiter.acquire(100):
        waiter = Request(arbiter, 100).start()
        settled(arbiter, lambda stats: stats.waiting_count == 1)
        raise RuntimeError("the kernel failed")

    assert waiter is not None
    assert waiter.granted().vram_bytes == 100
    assert arbiter.stats() == reading(
        1, 100, active=1, used=100, peak_active=1, peak_used=100, acquired=2
    )


def test_a_request_that_waits_does_not_let_a_later_one_that_fits_go_first() -> None:
    arbiter = GpuBudgetArbiter(max_slots=3, max_vram_bytes=100)
    first = arbiter.acquire(60)
    second = arbiter.acquire(30)

    # Ninety bytes are held: fifty more do not fit, though a slot is free for them.
    big = Request(arbiter, 50).start()
    settled(arbiter, lambda stats: stats.waiting_count == 1)

    # Ten more would fit, in a free slot and inside the budget. They wait behind the fifty.
    small = Request(arbiter, 10, timeout_s=0.5).start()
    small.timed_out()
    # The fifty bytes are still waiting, and now first in the queue.
    assert arbiter.stats() == reading(
        3, 100, active=2, used=90, waiting=1, peak_active=2, peak_used=90, acquired=2, timed_out=1
    )

    # Once the fifty fit they are had, and only then could anything behind them be.
    first.release()
    second.release()
    assert big.granted().vram_bytes == 50
    assert arbiter.stats() == reading(
        3, 100, active=1, used=50, peak_active=2, peak_used=90, acquired=3, timed_out=1
    )


def test_when_the_first_waiter_gives_up_the_next_one_is_served_without_any_release() -> None:
    arbiter = GpuBudgetArbiter(max_slots=2, max_vram_bytes=100)
    arbiter.acquire(90)

    big = Request(arbiter, 50, timeout_s=0.5).start()
    settled(arbiter, lambda stats: stats.waiting_count == 1)
    small = Request(arbiter, 10).start()
    settled(arbiter, lambda stats: stats.waiting_count == 2)

    # Nothing is released. The ten bytes fit as soon as they stop waiting behind the fifty.
    big.timed_out()
    assert small.granted().vram_bytes == 10
    assert arbiter.stats() == reading(
        2, 100, active=2, used=100, peak_active=2, peak_used=100, acquired=2, timed_out=1
    )


def test_waiters_are_served_in_the_order_they_arrived() -> None:
    arbiter = GpuBudgetArbiter(max_slots=4, max_vram_bytes=100)
    holder = arbiter.acquire(100)
    sizes = [70, 20, 10]
    requests: list[Request] = []
    for size in sizes:
        requests.append(Request(arbiter, size).start())
        # Each is in the queue before the next one arrives, so the order below is their order.
        settled(arbiter, lambda stats: stats.waiting_count == len(requests))

    holder.release()
    for request in requests:
        request.granted()

    # Nobody releases until told, so when a waiter got its permit every earlier one still held
    # its bytes: the ten were served last, and not first because they are the smallest.
    held_before = 0
    for request in requests:
        held_before += request.vram_bytes
        assert request.used_vram_when_granted >= held_before
    assert arbiter.stats() == reading(
        4, 100, active=3, used=100, peak_active=3, peak_used=100, acquired=4
    )


@pytest.mark.parametrize("timeout_s", [1e300, 10**300], ids=["float", "int"])
def test_a_wait_told_to_wait_longer_than_any_clock_holds_still_waits(timeout_s: float) -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    holder = arbiter.acquire(100)

    patient = Request(arbiter, 100, timeout_s=timeout_s).start()

    settled(arbiter, lambda stats: stats.waiting_count == 1)
    holder.release()
    assert patient.granted().vram_bytes == 100


class WaitInterrupted(BaseException):
    """What the signal handler below raises: an interruption, which is no ordinary error."""


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX signal is what interrupts the wait")
def test_a_wait_cut_short_by_an_exception_leaves_the_queue() -> None:
    arbiter = GpuBudgetArbiter(max_vram_bytes=100)
    holder = arbiter.acquire(100)
    faults: list[BaseException] = []

    def interrupt(signum: int, frame: FrameType | None) -> None:
        raise WaitInterrupted("the job was interrupted")

    def interrupt_the_wait() -> None:
        try:
            # That reading is possible only once the main thread has joined the queue, and it
            # joins the queue with the lock held until it waits: so it is waiting by now.
            settled(arbiter, lambda stats: stats.waiting_count == 1)
            os.kill(os.getpid(), signal.SIGUSR1)
            # Had the signal arrived in the instant before the main thread began to wait, it
            # would be handled only once woken. This wakes it, and is harmless otherwise.
            holder.release()
        except Exception as fault:
            faults.append(fault)

    previous = signal.signal(signal.SIGUSR1, interrupt)
    interrupter = threading.Thread(target=interrupt_the_wait)
    interrupter.start()
    try:
        with pytest.raises(WaitInterrupted):
            arbiter.acquire(100)
    finally:
        signal.signal(signal.SIGUSR1, previous)
    interrupter.join(PATIENCE_S)

    assert not interrupter.is_alive()
    assert faults == []
    # Nothing of the interrupted request is left behind to hold up what comes after it. Giving up
    # by an interruption is not giving up for want of time.
    assert arbiter.stats() == reading(1, 100, peak_active=1, peak_used=100, acquired=1)
    with arbiter.acquire(100, timeout_s=PATIENCE_S) as after:
        assert after.vram_bytes == 100


def test_any_run_of_requests_keeps_the_budgets_and_the_books() -> None:
    """A seeded run of requests, releases, repeated releases and raising bodies.

    One thread alone puts them to the arbiter, so a ledger kept beside it knows exactly what is
    held, and every reading of the arbiter is checked against that ledger.
    """
    arbiter = GpuBudgetArbiter(max_slots=3, max_vram_bytes=100)
    held: list[GpuLease] = []
    granted = timed_out = 0
    peak_active = peak_used = 0
    requests = random.Random(20261228)

    for _ in range(600):
        vram_bytes = requests.choice((-5, 0, 1, 10, 33, 50, 100, 101))
        held_bytes = sum(lease.vram_bytes for lease in held)
        action = requests.random()
        if action < 0.6:
            try:
                held.append(arbiter.acquire(vram_bytes, timeout_s=0.001))
            except SchemaValidationError:
                # Refused at once: only a request no release could ever serve.
                assert vram_bytes < 0 or vram_bytes > 100
            except ControlTimeoutError:
                # Kept waiting: every slot taken, or the bytes would not fit.
                assert len(held) == 3 or held_bytes + vram_bytes > 100
                timed_out += 1
            else:
                granted += 1
        elif action < 0.85 and held:
            lease = held.pop(requests.randrange(len(held)))
            lease.release()
            if requests.random() < 0.5:
                lease.release()
        elif held:
            with pytest.raises(LookupError), held.pop(requests.randrange(len(held))):
                raise LookupError("the kernel failed")

        # State and invariants: what is held is what the arbiter says is held, within its limits.
        stats = arbiter.stats()
        assert stats.active_slots == len(held)
        assert stats.used_vram_bytes == sum(lease.vram_bytes for lease in held)
        assert 0 <= stats.active_slots <= 3
        assert 0 <= stats.used_vram_bytes <= 100
        assert stats.waiting_count == 0
        # Postconditions: each permit given was counted once, as was each request that gave up.
        assert stats.total_acquired == granted
        assert stats.total_timeouts == timed_out
        peak_active = max(peak_active, stats.peak_active_slots)
        peak_used = max(peak_used, stats.peak_used_vram_bytes)
        assert stats.peak_active_slots == peak_active
        assert stats.peak_used_vram_bytes == peak_used

    for lease in held:
        lease.release()
    assert arbiter.stats() == reading(
        3, 100, peak_active=peak_active, peak_used=peak_used, acquired=granted, timed_out=timed_out
    )
    assert granted > 0 and timed_out > 0


def test_many_threads_sharing_one_budget_never_exceed_it_and_leave_it_empty() -> None:
    """Eight threads make requests, hold them, give some back twice and let others time out."""
    arbiter = GpuBudgetArbiter(max_slots=3, max_vram_bytes=100)
    workers, rounds = 8, 40
    sizes = (0, 10, 30, 60, 100)
    ledger = threading.Lock()
    granted = timed_out = 0
    beyond_budget: list[ArbiterStats] = []
    busiest = reading(max_slots=3, max_vram_bytes=100)

    def share(seed: int) -> None:
        nonlocal granted, timed_out
        requests = random.Random(seed)
        for _ in range(rounds):
            vram_bytes = requests.choice(sizes)
            try:
                lease = arbiter.acquire(
                    vram_bytes, timeout_s=requests.choice((0.0, 0.002, 0.01, 20.0))
                )
            except ControlTimeoutError:
                with ledger:
                    timed_out += 1
                continue
            try:
                # While this permit is held its bytes are part of what the arbiter says is used.
                assert arbiter.stats().used_vram_bytes >= vram_bytes
                if requests.random() < 0.3:
                    time.sleep(0)
            finally:
                lease.release()
                if requests.random() < 0.25:
                    lease.release()
            with ledger:
                granted += 1

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(share, seed) for seed in range(workers)]
        while any(not future.done() for future in futures):
            stats = arbiter.stats()
            if not (
                0 <= stats.active_slots <= 3
                and 0 <= stats.used_vram_bytes <= 100
                and stats.waiting_count >= 0
            ):
                beyond_budget.append(stats)
            busiest = reading(
                3,
                100,
                peak_active=max(busiest.peak_active_slots, stats.active_slots),
                peak_used=max(busiest.peak_used_vram_bytes, stats.used_vram_bytes),
            )
            time.sleep(0.0005)
        for future in futures:
            future.result(timeout=PATIENCE_S)

    # State and invariants, read from outside while the threads ran.
    assert beyond_budget == []
    # Postconditions: every permit was accounted for exactly once, as was every request.
    assert granted + timed_out == workers * rounds
    assert granted > 0
    final = arbiter.stats()
    assert final == reading(
        3,
        100,
        peak_active=final.peak_active_slots,
        peak_used=final.peak_used_vram_bytes,
        acquired=granted,
        timed_out=timed_out,
    )
    # The peaks are at least the busiest moment seen from outside, and never beyond the budget.
    assert busiest.peak_active_slots <= final.peak_active_slots <= 3
    assert busiest.peak_used_vram_bytes <= final.peak_used_vram_bytes <= 100
    assert final.peak_active_slots >= 1 and final.peak_used_vram_bytes > 0
