"""What a job of a twin session adds to a single run.

A job submitted outside any session runs with none of this. A job of a twin session — the run its
scene is first computed by, or the recomputation of a live edit — runs with some of it: it may
start from a checkpoint, keep checkpoints of its own, apply the session's timed edits while it
runs, be cancelled when a later edit supersedes it, and leave on its record what the next edit
needs to know.

This is a module of its own so that the twin use cases can name the options without importing the
service that runs them.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from wsim.contracts import RunManifest
from wsim.contracts.protocols import ControlStepHook

__all__ = ["JobRunOptions"]


@dataclass(frozen=True)
class JobRunOptions:
    """What a job of a twin session adds to a single run."""

    session_id: str | None = None
    """The twin session the job belongs to; recorded on the job."""
    edit_seq: int | None = None
    """The number of the session's edit the job recomputes, counted from one."""
    api_path: str = ""
    """The route the job was submitted through, as its call records name it."""
    venue_ref: str | None = None
    """The ``Twin Venue`` the run is made in, as ``venue_id@version``."""
    window_ms: int | None = None
    """The length of the statistics windows of the session's playback."""
    parent_run_id: str | None = None
    """The run this one continues."""
    checkpoint: Any = None
    """A checkpoint the run starts from, in place of the start (``CheckpointRef`` of the
    scheduler's executor)."""
    checkpoints_every_s: float | None = None
    """The interval, in virtual seconds, at which the run keeps a checkpoint of its own."""
    extra_hook: Callable[[ControlStepHook | None], ControlStepHook] | None = None
    """Wraps the hook that drives the run, to apply the session's timed edits."""
    analysis: Callable[[Any, Any], Mapping[str, Any]] | None = None
    """Run inside the ``analyze_verify`` stage of the job."""
    cancellable: bool = False
    """Whether the job is asked, while its run advances, whether it was cancelled meanwhile."""
    result_of: Callable[[Any], Mapping[str, Any]] | None = None
    """What the run leaves beside its results, for the job's record."""
    after_success: Callable[[RunManifest], None] | None = None
    """Called once the job is recorded as succeeded."""
