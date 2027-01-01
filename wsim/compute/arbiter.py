"""The GPU budget several jobs share: bounded slots, bounded VRAM, first come first served.

A tensor kernel, a run of Sionna RT and an inference pool all draw on one GPU. Left to allocate
as they please, two of them together can ask it for more memory than it has, and the job that
fails is whichever allocates last. :class:`GpuBudgetArbiter` stops that before it starts: each job
asks for a slot and a number of bytes, computes while it holds them, and gives them back when it
is done, and no more is ever handed out than the arbiter was given.

The arbiter is thread-safe, and one belongs to each GPU that jobs share. It reads the wall clock
for one thing only, to end a wait whose time limit has run out; nothing it hands out depends on
when a request was made.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
from types import TracebackType

from wsim.contracts.errors import ControlTimeoutError, SchemaValidationError
from wsim.gpu_pool.device import cuda_memory_info, release_cuda_cache, visible_cuda_devices

#: No single wait is made longer than this. A request with no time limit wakes and looks again,
#: and one whose time limit is longer keeps to it the same way. A lock cannot be asked to wait
#: for longer than a clock can count.
_LONGEST_WAIT_S = 24 * 60 * 60.0


@dataclass(frozen=True)
class ArbiterStats:
    """One reading of an arbiter, taken at one moment.

    ``max_slots`` and ``max_vram_bytes`` are the limits the arbiter was given. ``active_slots``
    and ``used_vram_bytes`` are how much of them is held at that moment, and ``waiting_count`` is
    how many requests are queued for them.

    ``peak_active_slots`` and ``peak_used_vram_bytes`` are the most that was held at once since
    the arbiter was made. ``total_acquired`` counts the permits granted and ``total_timeouts`` the
    requests that gave up waiting, in the same time.
    """

    max_slots: int
    active_slots: int
    max_vram_bytes: int
    used_vram_bytes: int
    waiting_count: int
    peak_active_slots: int
    peak_used_vram_bytes: int
    total_acquired: int
    total_timeouts: int


@dataclass(eq=False)
class _Waiter:
    """A request waiting its turn.

    Two requests for the same number of bytes are still two requests, so a waiter is told from
    another by being itself, never by what it asks for.
    """

    vram_bytes: int


def _whole_number(name: str, value: object) -> int:
    """A whole number that a caller passed, or a refusal that names what was passed instead.

    ``True`` and ``False`` are refused as well. They are whole numbers to Python, and a budget of
    ``True`` slots is a slip, not a request.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise SchemaValidationError(f"{name} must be a whole number, not {value!r}.")
    return value


def _check_duration(timeout_s: float | None) -> float | None:
    """The time limit of a wait in seconds, or ``None`` where the wait has none.

    A limit that is not a finite number of seconds, or is negative, is refused with
    :class:`SchemaValidationError`. The lock the arbiter waits on cannot take either: an infinite
    wait raises an error deep inside it, and a ``nan`` wait returns at once as though no wait had
    been asked for. An integer too far from zero for a clock to count is refused the same way,
    instead of escaping as the overflow it would otherwise cause.
    """
    if timeout_s is None:
        return None
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
        raise SchemaValidationError(f"timeout_s must be a number of seconds, not {timeout_s!r}.")
    try:
        seconds = float(timeout_s)
    except OverflowError:
        raise SchemaValidationError(
            "timeout_s must be a finite number of seconds: the number given is too far from "
            "zero for a clock to count."
        ) from None
    if not math.isfinite(seconds) or seconds < 0:
        raise SchemaValidationError(
            f"timeout_s must be a finite number of seconds that is not negative, not {timeout_s!r}."
        )
    return seconds


class GpuLease:
    """One permit: a slot and its bytes, held until it is released.

    A lease is a context manager. Leaving the ``with`` block gives the permit back, whether the
    block ended by returning or by raising, so a kernel that fails gives the GPU to the next job
    waiting for it.
    """

    __slots__ = ("_arbiter", "_released", "_vram_bytes")

    def __init__(self, arbiter: GpuBudgetArbiter, vram_bytes: int) -> None:
        self._arbiter = arbiter
        self._vram_bytes = vram_bytes
        self._released = False

    def __enter__(self) -> GpuLease:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exc_type is not None and _looks_like_oom(exc_type, exc_value):
            release_cuda_cache()
        self.release()

    @property
    def vram_bytes(self) -> int:
        """The bytes of the budget this permit holds."""
        return self._vram_bytes

    def release(self) -> None:
        """Give the permit back.

        The first call gives it back and every later call does nothing. The two steps are made
        under the arbiter's lock, so two threads releasing one permit at the same moment give it
        back once between them.
        """
        with self._arbiter._condition:
            if self._released:
                return
            self._released = True
            self._arbiter._reclaim_locked(self._vram_bytes)


class GpuBudgetArbiter:
    """Hands out a bounded number of slots and a bounded number of VRAM bytes.

    ``max_slots`` jobs may compute at once, and together they may hold no more than
    ``max_vram_bytes`` of the GPU's memory. Each job takes one slot and as many bytes as it needs
    through :meth:`acquire`, and holds both until it releases the :class:`GpuLease` that holds
    them.

    A request that can be served is served at once. Any other joins a queue that is first come
    first served, and is served only once every request ahead of it has been: a job that needs
    most of the memory is not kept waiting by small jobs that keep arriving behind it.

    With ``max_vram_bytes`` left at ``0`` the arbiter counts slots alone, and every request must
    ask for no bytes.

    A limit that is not a whole number, or that leaves the arbiter nothing to hand out, raises
    :class:`~wsim.contracts.errors.SchemaValidationError`.
    """

    def __init__(self, max_slots: int = 1, max_vram_bytes: int = 0) -> None:
        slots = _whole_number("max_slots", max_slots)
        if slots < 1:
            raise SchemaValidationError(f"max_slots must be at least 1, not {slots}.")
        bytes_budget = _whole_number("max_vram_bytes", max_vram_bytes)
        if bytes_budget < 0:
            raise SchemaValidationError(f"max_vram_bytes must not be negative, not {bytes_budget}.")

        self._max_slots = slots
        self._max_vram_bytes = bytes_budget
        self._condition = threading.Condition()
        self._waiters: deque[_Waiter] = deque()
        self._active_slots = 0
        self._used_vram_bytes = 0
        self._peak_active_slots = 0
        self._peak_used_vram_bytes = 0
        self._total_acquired = 0
        self._total_timeouts = 0

    def acquire(self, vram_bytes: int = 0, *, timeout_s: float | None = None) -> GpuLease:
        """Take a slot and ``vram_bytes`` of the budget, and hold them until the lease is released.

        A request is refused at once, with :class:`SchemaValidationError`, when it asks for a
        negative number of bytes or for more than the arbiter's whole budget: no release could
        ever make room for that.

        Any other request waits its turn while no slot is free or the bytes do not fit. The queue
        is first come first served: a request is served only once every request before it has
        been, so a large one is never passed over by small ones arriving behind it.

        ``timeout_s`` bounds the wait in seconds; ``None`` waits without limit. A request still
        waiting when its time is up raises :class:`~wsim.contracts.errors.ControlTimeoutError` and
        leaves the queue, and the request now at the head of the queue is looked at once.
        """
        vram = _whole_number("vram_bytes", vram_bytes)
        limit = _check_duration(timeout_s)
        with self._condition:
            if vram < 0:
                raise SchemaValidationError(f"vram_bytes must not be negative, not {vram}.")
            if vram > self._max_vram_bytes:
                raise SchemaValidationError(
                    f"vram_bytes must not exceed the arbiter's max_vram_bytes "
                    f"({self._max_vram_bytes}), not {vram}."
                )
            if self._waiters or not self._fits_locked(vram):
                # Others are already waiting, or nothing is free for this request: join the queue
                # and wait until it is at the head of it and what it asks for fits.
                waiter = _Waiter(vram)
                self._waiters.append(waiter)
                try:
                    deadline = None if limit is None else time.monotonic() + limit
                    while not self._is_served_locked(waiter):
                        remaining = None if deadline is None else deadline - time.monotonic()
                        if remaining is not None and remaining <= 0:
                            self._total_timeouts += 1
                            raise ControlTimeoutError(
                                f"no GPU permit within {timeout_s} seconds: {vram} bytes were "
                                f"asked for while {self._active_slots} of {self._max_slots} slots "
                                f"and {self._used_vram_bytes} of {self._max_vram_bytes} bytes "
                                f"were held.",
                                details={
                                    "vram_bytes": vram,
                                    "timeout_s": timeout_s,
                                    "active_slots": self._active_slots,
                                    "used_vram_bytes": self._used_vram_bytes,
                                    "waiting_count": len(self._waiters) - 1,
                                },
                            )
                        self._condition.wait(
                            _LONGEST_WAIT_S
                            if remaining is None
                            else min(remaining, _LONGEST_WAIT_S)
                        )
                except BaseException:
                    # The wait ended without a permit, by its time running out or by an exception
                    # such as a keyboard interrupt. Leave the queue, or every request behind
                    # this one would wait for a permit nobody is waiting to take.
                    self._withdraw_locked(waiter)
                    raise
                self._waiters.remove(waiter)
            return self._grant_locked(vram)

    def stats(self) -> ArbiterStats:
        """One reading of the arbiter, taken under its lock."""
        with self._condition:
            return ArbiterStats(
                max_slots=self._max_slots,
                active_slots=self._active_slots,
                max_vram_bytes=self._max_vram_bytes,
                used_vram_bytes=self._used_vram_bytes,
                waiting_count=len(self._waiters),
                peak_active_slots=self._peak_active_slots,
                peak_used_vram_bytes=self._peak_used_vram_bytes,
                total_acquired=self._total_acquired,
                total_timeouts=self._total_timeouts,
            )

    def _fits_locked(self, vram_bytes: int) -> bool:
        """Whether a request for ``vram_bytes`` could be granted now."""
        return (
            self._active_slots < self._max_slots
            and self._used_vram_bytes + vram_bytes <= self._max_vram_bytes
        )

    def _is_served_locked(self, waiter: _Waiter) -> bool:
        """Whether ``waiter`` is first in the queue and what it asks for fits."""
        return (
            bool(self._waiters)
            and self._waiters[0] is waiter
            and self._fits_locked(waiter.vram_bytes)
        )

    def _withdraw_locked(self, waiter: _Waiter) -> None:
        """Take a waiter that got no permit out of the queue, and wake the queue.

        The waiter that is now at the head may fit without anything being released, and nothing
        else will wake it.
        """
        with suppress(ValueError):
            self._waiters.remove(waiter)
        self._condition.notify_all()

    def _grant_locked(self, vram_bytes: int) -> GpuLease:
        self._active_slots += 1
        self._used_vram_bytes += vram_bytes
        self._total_acquired += 1
        self._peak_active_slots = max(self._peak_active_slots, self._active_slots)
        self._peak_used_vram_bytes = max(self._peak_used_vram_bytes, self._used_vram_bytes)
        # The request served has left the queue: with more than one slot, the one now at the
        # head may fit beside it, and nothing else will wake it.
        self._condition.notify_all()
        return GpuLease(self, vram_bytes)

    def _reclaim_locked(self, vram_bytes: int) -> None:
        self._active_slots -= 1
        self._used_vram_bytes -= vram_bytes
        self._condition.notify_all()


def _looks_like_oom(exc_type: type[BaseException], exc_value: BaseException | None) -> bool:
    name = exc_type.__name__.lower()
    if "outofmemory" in name or issubclass(exc_type, MemoryError):
        return True
    if exc_value is not None:
        text = str(exc_value).lower()
        return "out of memory" in text or "cuda oom" in text
    return False


class GpuArbiterRegistry:
    """Multi-GPU arbiter registry mapping visible CUDA devices to per-device budget arbiters."""

    def __init__(
        self,
        devices: tuple[str, ...] | None = None,
        *,
        max_slots_per_device: int = 1,
        max_vram_bytes_per_device: int = 0,
    ) -> None:
        resolved = devices if devices is not None else (visible_cuda_devices() or ("cuda:0",))
        if not resolved:
            resolved = ("cuda:0",)
        self._lock = threading.Lock()
        self._arbiters: dict[str, GpuBudgetArbiter] = {}
        for dev in resolved:
            budget = max_vram_bytes_per_device
            if budget == 0:
                info = cuda_memory_info(dev)
                if info is not None and info[1] > 0:
                    # Leave 10% headroom for CUDA context and Dr.Jit / PyTorch caching allocators.
                    budget = int(info[1] * 0.9)
            self._arbiters[dev] = GpuBudgetArbiter(
                max_slots=max_slots_per_device,
                max_vram_bytes=budget,
            )

    @property
    def devices(self) -> tuple[str, ...]:
        return tuple(self._arbiters)

    def get(self, device: str = "cuda:0") -> GpuBudgetArbiter:
        with self._lock:
            arbiter = self._arbiters.get(device)
            if arbiter is None:
                return next(iter(self._arbiters.values()))
            return arbiter

    def acquire(
        self,
        vram_bytes: int = 0,
        *,
        device: str | None = None,
        timeout_s: float | None = None,
    ) -> tuple[str, GpuLease]:
        """Acquire a lease on ``device``, or the least-loaded visible device when omitted."""
        if device is not None:
            arbiter = self.get(device)
            capped = min(vram_bytes, arbiter._max_vram_bytes) if arbiter._max_vram_bytes > 0 else 0
            return device, arbiter.acquire(capped, timeout_s=timeout_s)
        chosen = min(
            self._arbiters,
            key=lambda dev: (
                self._arbiters[dev].stats().waiting_count,
                self._arbiters[dev].stats().active_slots,
                self._arbiters[dev].stats().used_vram_bytes,
            ),
        )
        arbiter = self._arbiters[chosen]
        capped = min(vram_bytes, arbiter._max_vram_bytes) if arbiter._max_vram_bytes > 0 else 0
        return chosen, arbiter.acquire(capped, timeout_s=timeout_s)

    def stats_by_device(self) -> dict[str, ArbiterStats]:
        return {dev: arbiter.stats() for dev, arbiter in self._arbiters.items()}


_HOST_ARBITER_LOCK = threading.Lock()
_HOST_ARBITER: GpuBudgetArbiter | None = None


def default_gpu_arbiter() -> GpuBudgetArbiter:
    """Return the process-wide host ``GpuBudgetArbiter`` (lazily created on first access)."""
    global _HOST_ARBITER
    with _HOST_ARBITER_LOCK:
        if _HOST_ARBITER is None:
            info = cuda_memory_info("cuda:0")
            budget = int(info[1] * 0.9) if info is not None and info[1] > 0 else 0
            _HOST_ARBITER = GpuBudgetArbiter(max_slots=1, max_vram_bytes=budget)
        return _HOST_ARBITER


def set_default_gpu_arbiter(arbiter: GpuBudgetArbiter | None) -> GpuBudgetArbiter | None:
    """Install ``arbiter`` as the process-wide host GPU arbiter; returns the previous one."""
    global _HOST_ARBITER
    with _HOST_ARBITER_LOCK:
        previous = _HOST_ARBITER
        _HOST_ARBITER = arbiter
        return previous


@contextmanager
def acquire_host_gpu_lease(
    vram_bytes: int = 0,
    *,
    timeout_s: float | None = None,
    active: bool = True,
) -> Iterator[GpuLease | None]:
    """Acquire a lease from the host ``GpuBudgetArbiter`` when ``active`` is True.

    On CPU-only paths (``active=False``) this is a zero-overhead no-op yielding ``None``.
    When the host arbiter is slot-only (``max_vram_bytes == 0``), ``vram_bytes`` is clamped to 0.
    """
    if not active:
        with nullcontext():
            yield None
        return
    arbiter = default_gpu_arbiter()
    capped = min(vram_bytes, arbiter._max_vram_bytes) if arbiter._max_vram_bytes > 0 else 0
    with arbiter.acquire(capped, timeout_s=timeout_s) as lease:
        yield lease
