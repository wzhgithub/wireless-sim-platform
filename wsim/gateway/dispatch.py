"""How the gateway's jobs are run: bounded per resource class, strict FIFO, explicit backpressure.

:class:`JobDispatcher` partitions execution across three resource classes (ADR-0017) so slow
``ns-3 + 5G-LENA`` I/O waits never block fast ``python_ref`` CPU runs and GPU/Sionna RT jobs stay
bounded independently:

* ``cpu_sim`` — default ``python_ref`` CPU runs and sweeps;
* ``gpu_compute`` — jobs requiring GPU acceleration (Sionna RT or ``shared_gpu_pool``);
* ``lena_io`` — containerized ``ns-3 + 5G-LENA`` runs waiting on the sidecar engine socket.

Waiting jobs are held in explicit per-pool FIFO ``deque`` queues rather than parked OS threads, so:
* admission order is race-free under concurrent submissions;
* ``DispatcherState.waiting`` is exact even when more than 32 jobs are queued;
* ``max_queue_depth`` enforces deterministic backpressure (raising ``EngineUnavailableError`` with
  ``reason="queue_full"`` when saturated).
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple

from wsim.contracts.errors import EngineUnavailableError

__all__ = [
    "MAX_JOB_WORKERS",
    "RESOURCE_POOLS",
    "DispatcherState",
    "JobDispatcher",
    "ResourcePool",
    "dispatcher_snapshot",
]

#: The most jobs that may run at once per pool on one gateway.
MAX_JOB_WORKERS = 32

#: The three independent execution pools of one compute host.
ResourcePool = Literal["cpu_sim", "gpu_compute", "lena_io"]
RESOURCE_POOLS: tuple[ResourcePool, ...] = ("cpu_sim", "gpu_compute", "lena_io")


class DispatcherState(NamedTuple):
    """The dispatcher as it stands: its limits, how many jobs run and how many wait."""

    max_job_workers: int
    paused: bool
    active_workers: int
    """Jobs holding a worker right now across all resource pools."""
    waiting: int
    """Jobs admitted and queued across all resource pools."""


class _Refused(Exception):
    """The dispatcher closed while a job waited for a worker: the job never ran."""


@dataclass
class _QueuedItem:
    order: int
    pool: ResourcePool
    task: Callable[[], None]
    on_refused: Callable[[], None]
    future: Future[None]


class JobDispatcher:
    """Runs admitted jobs per resource pool in strict admission order with bounded queues."""

    def __init__(
        self,
        max_job_workers: int,
        *,
        max_queue_depth: int | None = None,
    ) -> None:
        _require_limit(max_job_workers)
        if max_queue_depth is not None and (
            isinstance(max_queue_depth, bool) or max_queue_depth < 1
        ):
            raise ValueError(f"max_queue_depth must be a positive integer, not {max_queue_depth!r}")
        self._condition = threading.Condition()
        self._max_job_workers = max_job_workers
        self._max_queue_depth = max_queue_depth
        self._paused = False
        self._closed = False
        self._admitted = 0
        self._queues: dict[ResourcePool, deque[_QueuedItem]] = {
            pool: deque() for pool in RESOURCE_POOLS
        }
        self._running: dict[ResourcePool, int] = {pool: 0 for pool in RESOURCE_POOLS}
        self._live_threads: set[threading.Thread] = set()

    def __repr__(self) -> str:
        state = self.state()
        return (
            f"{type(self).__name__}(max_job_workers={state.max_job_workers},"
            f" paused={state.paused}, active_workers={state.active_workers},"
            f" waiting={state.waiting})"
        )

    @property
    def max_job_workers(self) -> int:
        """How many jobs may execute at once per resource pool."""
        with self._condition:
            return self._max_job_workers

    @property
    def paused(self) -> bool:
        """Whether no queued job is started, however many wait."""
        with self._condition:
            return self._paused

    def state(self) -> DispatcherState:
        """The dispatcher's limits and its exact counts at this moment."""
        with self._condition:
            return self._state_locked()

    def pool_waiting(self) -> dict[str, int]:
        """Exact queued job count per resource pool."""
        with self._condition:
            return {pool: len(queue) for pool, queue in self._queues.items()}

    def pool_active(self) -> dict[str, int]:
        """Exact running job count per resource pool."""
        with self._condition:
            return {str(pool): count for pool, count in self._running.items()}

    def submit(
        self,
        task: Callable[[], None],
        *,
        on_refused: Callable[[], None],
        pool: ResourcePool = "cpu_sim",
    ) -> Future[None]:
        """Enqueue ``task`` onto ``pool`` in strict FIFO admission order.

        ``on_refused`` is called instead of ``task`` when the dispatcher closes while the task
        waits or when its ``Future`` is cancelled before dispatch.
        """
        if pool not in self._queues:
            raise ValueError(f"unknown resource pool {pool!r}")
        future: Future[None] = Future()
        with self._condition:
            if self._closed:
                raise _Refused("the dispatcher is closed and takes no more jobs")
            total_waiting = sum(len(q) for q in self._queues.values())
            if self._max_queue_depth is not None and total_waiting >= self._max_queue_depth:
                raise EngineUnavailableError(
                    f"job queue is full ({total_waiting}/{self._max_queue_depth} queued); retry"
                    " once active jobs complete",
                    details={
                        "reason": "queue_full",
                        "waiting": total_waiting,
                        "max_queue_depth": self._max_queue_depth,
                        "pool": pool,
                    },
                )
            self._admitted += 1
            item = _QueuedItem(self._admitted, pool, task, on_refused, future)
            self._queues[pool].append(item)
            self._pump_locked()
        return future

    def set_limits(
        self, *, max_job_workers: int | None = None, paused: bool | None = None
    ) -> DispatcherState:
        """Change how many jobs run at once and whether the scheduler is paused."""
        if max_job_workers is not None:
            _require_limit(max_job_workers)
        with self._condition:
            if self._closed:
                raise _Refused("the dispatcher is closed; its limits cannot be changed")
            if max_job_workers is not None:
                self._max_job_workers = max_job_workers
            if paused is not None:
                self._paused = paused
            self._pump_locked()
            return self._state_locked()

    def shutdown(self) -> None:
        """Stop taking jobs: queued jobs are refused immediately, running ones finish."""
        refused: list[_QueuedItem] = []
        with self._condition:
            self._closed = True
            for queue in self._queues.values():
                while queue:
                    refused.append(queue.popleft())
            threads = list(self._live_threads)
        for item in refused:
            if item.future.set_running_or_notify_cancel():
                try:
                    item.on_refused()
                finally:
                    item.future.set_result(None)
        for thread in threads:
            thread.join()

    # -- internals --------------------------------------------------------------

    def _state_locked(self) -> DispatcherState:
        return DispatcherState(
            max_job_workers=self._max_job_workers,
            paused=self._paused,
            active_workers=sum(self._running.values()),
            waiting=sum(len(queue) for queue in self._queues.values()),
        )

    def _pump_locked(self) -> None:
        """Start queued items on any pool that has capacity while not paused or closed."""
        if self._closed or self._paused:
            return
        for pool, queue in self._queues.items():
            while queue and self._running[pool] < self._max_job_workers:
                item = queue.popleft()
                if not item.future.set_running_or_notify_cancel():
                    # Future was cancelled before a worker started it.
                    continue
                self._running[pool] += 1
                worker = threading.Thread(
                    target=self._run_item,
                    args=(item,),
                    name=f"wsim-job-{pool}-{item.order}",
                    daemon=True,
                )
                self._live_threads.add(worker)
                worker.start()

    def _run_item(self, item: _QueuedItem) -> None:
        try:
            item.task()
            item.future.set_result(None)
        except BaseException as exc:
            if not item.future.done():
                item.future.set_exception(exc)
        finally:
            current = threading.current_thread()
            with self._condition:
                self._running[item.pool] -= 1
                self._live_threads.discard(current)
                self._pump_locked()
                self._condition.notify_all()


def _require_limit(max_job_workers: int) -> None:
    if isinstance(max_job_workers, bool) or not isinstance(max_job_workers, int):
        raise TypeError("max_job_workers is a whole number")
    if not 1 <= max_job_workers <= MAX_JOB_WORKERS:
        raise ValueError(f"max_job_workers is from 1 to {MAX_JOB_WORKERS}, not {max_job_workers}")


def dispatcher_snapshot(dispatcher: JobDispatcher) -> dict[str, Any]:
    """The dispatcher's state as plain data, for an audit record."""
    state = dispatcher.state()
    return {
        "max_job_workers": state.max_job_workers,
        "paused": state.paused,
        "active_workers": state.active_workers,
        "waiting": state.waiting,
        "pool_waiting": dispatcher.pool_waiting(),
        "pool_active": dispatcher.pool_active(),
    }
