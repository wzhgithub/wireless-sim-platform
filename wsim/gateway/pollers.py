"""Running the gateway's pollers: fetching the events of the streams an Administrator configured.

A poller (``RealtimePollerConfig``) says from which public address a stream's events are fetched,
how often, and with which headers. :class:`PollerLoop` keeps :class:`RealtimePollerRunner` turning
for the gateway: on a thread with an event loop of its own, since the rest of the gateway is
synchronous. The loop is started when there is a poller to run — when one is created, or when the
gateway opens a store that already holds one — and stopped when the gateway closes.

Nothing here decides where a poller may fetch from or what becomes of what it fetched: the runner
re-checks every address before every fetch (``wsim.realtime.validate_poller_url``), and hands what
it reads to the one door through which events enter.
"""

from __future__ import annotations

import asyncio
import threading

from wsim.realtime import RealtimeIngestService, RealtimePollerRunner

__all__ = ["PollerLoop"]


class PollerLoop:
    """Keeps the pollers of one ``RealtimeIngestService`` running, each on its own period."""

    def __init__(self, ingest: RealtimeIngestService) -> None:
        self._ingest = ingest
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._runner: RealtimePollerRunner | None = None
        self._stopped = False

    def __repr__(self) -> str:
        return f"{type(self).__name__}(running={self.running})"

    @property
    def running(self) -> bool:
        """Whether the loop's thread is turning."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> None:
        """Start the loop if it is not turning. Calling it again changes nothing."""
        with self._lock:
            if self._stopped or self.running:
                return
            self._thread = threading.Thread(
                target=self._run, name="wsim-realtime-pollers", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        """Stop the loop and wait for its thread to end; a loop that never started ends at once."""
        with self._lock:
            self._stopped = True
            loop, task, thread = self._loop, self._task, self._thread
        if loop is not None and task is not None and thread is not None and thread.is_alive():
            loop.call_soon_threadsafe(task.cancel)
            thread.join(timeout=15.0)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._runner = RealtimePollerRunner(self._ingest)
        try:
            self._task = loop.create_task(self._runner.run_forever())
            try:
                loop.run_until_complete(self._task)
            except asyncio.CancelledError:
                pass
            finally:
                loop.run_until_complete(self._runner.aclose())
        finally:  # pragma: no cover - a failure to close a loop is not a path a test can reach
            loop.close()
