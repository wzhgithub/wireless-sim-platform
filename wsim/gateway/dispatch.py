"""How the gateway's jobs are run: a bounded number at a time, in the order they were admitted.

:class:`JobDispatcher` stands between a job the gateway has admitted and the worker that runs it.
An Administrator sets how many jobs run at once (``max_job_workers``, from 1 to
:data:`MAX_JOB_WORKERS`) and whether the scheduler is paused:

* **Running.** At most ``max_job_workers`` jobs execute at once. The others wait, and they start
  in the order they were admitted — strictly, whatever thread the host happens to wake first.
* **Paused.** No job starts. A job submitted while the scheduler is paused is admitted and recorded
  as ``pending`` like any other, and waits; the ones already running are left to finish.
* **Resumed.** The waiting jobs start in that same order, as many at a time as the limit allows,
  until none is waiting: this is the backfill of the queue.
* **Resized.** The new limit holds from the moment it is set. Jobs running when it is lowered are
  left to finish; none starts until fewer than the limit are running.

A worker is a thread of a pool that holds at most :data:`MAX_JOB_WORKERS` threads. The limit is
kept by the dispatcher and not by the size of the pool because a pool cannot be resized once its
threads have started, and because the order in which a pool's idle threads wake is not the order in
which work was queued.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, NamedTuple

__all__ = ["MAX_JOB_WORKERS", "JobDispatcher", "DispatcherState"]

#: The most jobs that may run at once on one gateway, and so the size of its pool of workers.
MAX_JOB_WORKERS = 32


class DispatcherState(NamedTuple):
    """The dispatcher as it stands: its limits, how many jobs run and how many wait."""

    max_job_workers: int
    paused: bool
    active_workers: int
    """Jobs holding a worker right now."""
    waiting: int
    """Jobs admitted, waiting for a worker."""


class _Refused(Exception):
    """The dispatcher closed while a job waited for a worker: the job never ran."""


class JobDispatcher:
    """Runs admitted jobs on at most ``max_job_workers`` workers, in admission order."""

    def __init__(self, max_job_workers: int) -> None:
        _require_limit(max_job_workers)
        self._pool = ThreadPoolExecutor(max_workers=MAX_JOB_WORKERS, thread_name_prefix="wsim-job")
        self._condition = threading.Condition()
        self._max_job_workers = max_job_workers
        self._paused = False
        self._closed = False
        self._running = 0
        self._waiting: set[int] = set()
        self._admitted = 0

    def __repr__(self) -> str:
        state = self.state()
        return (
            f"{type(self).__name__}(max_job_workers={state.max_job_workers},"
            f" paused={state.paused}, active_workers={state.active_workers},"
            f" waiting={state.waiting})"
        )

    @property
    def max_job_workers(self) -> int:
        """How many jobs may execute at once."""
        with self._condition:
            return self._max_job_workers

    @property
    def paused(self) -> bool:
        """Whether no job is started, however many wait."""
        with self._condition:
            return self._paused

    def state(self) -> DispatcherState:
        """The dispatcher's limits and its counts at this moment."""
        with self._condition:
            return DispatcherState(
                max_job_workers=self._max_job_workers,
                paused=self._paused,
                active_workers=self._running,
                waiting=len(self._waiting),
            )

    def submit(
        self,
        task: Callable[[], None],
        *,
        on_refused: Callable[[], None],
    ) -> Future[None]:
        """Hand ``task`` to a worker when one is free and the scheduler is not paused.

        ``on_refused`` is called instead of ``task`` when the dispatcher closes while the task
        waits: the task then never runs. The order of admission is the order of ``submit`` calls.
        """
        with self._condition:
            if self._closed:
                raise _Refused("the dispatcher is closed and takes no more jobs")
            self._admitted += 1
            order = self._admitted
        return self._pool.submit(self._execute, order, task, on_refused)

    def set_limits(
        self, *, max_job_workers: int | None = None, paused: bool | None = None
    ) -> DispatcherState:
        """Change how many jobs run at once and whether the scheduler is paused.

        A limit that is not changed is left as it is. Jobs already running are never interrupted;
        waiting jobs start at once if the new state lets them.
        """
        if max_job_workers is not None:
            _require_limit(max_job_workers)
        with self._condition:
            if self._closed:
                raise _Refused("the dispatcher is closed; its limits cannot be changed")
            if max_job_workers is not None:
                self._max_job_workers = max_job_workers
            if paused is not None:
                self._paused = paused
            self._condition.notify_all()
            return DispatcherState(
                max_job_workers=self._max_job_workers,
                paused=self._paused,
                active_workers=self._running,
                waiting=len(self._waiting),
            )

    def shutdown(self) -> None:
        """Stop taking jobs: those waiting never run and are refused, those running finish."""
        with self._condition:
            self._closed = True
            self._condition.notify_all()
        self._pool.shutdown(wait=True)

    # -- internals --------------------------------------------------------------

    def _execute(
        self, order: int, task: Callable[[], None], on_refused: Callable[[], None]
    ) -> None:
        if not self._enter(order):
            on_refused()
            return
        try:
            task()
        finally:
            self._leave()

    def _enter(self, order: int) -> bool:
        """Wait until this job is the first in line and a worker is free; ``False`` if closed.

        The first in line is the job with the lowest order that is waiting, so that the order of
        admission holds whatever thread reaches this point first.
        """
        with self._condition:
            self._waiting.add(order)
            try:
                while not self._closed:
                    first = min(self._waiting) == order
                    if first and not self._paused and self._running < self._max_job_workers:
                        self._running += 1
                        self._condition.notify_all()
                        return True
                    self._condition.wait()
            finally:
                self._waiting.discard(order)
                self._condition.notify_all()
            return False

    def _leave(self) -> None:
        with self._condition:
            self._running -= 1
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
    }
