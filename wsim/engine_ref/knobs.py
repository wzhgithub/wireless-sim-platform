"""Control Knob commit state machine (ADR-0005): ``Δt`` delay, ``apply_boundary``, ``dirty_graphs``.

A ``ScheduledKnobCommit`` handed to the engine travels through three states::

    SCHEDULED ──apply_at_s reached──► WAITING_FOR_BOUNDARY ──boundary reached──► APPLIED

``SCHEDULED`` lasts until ``apply_at_s`` (the decision delay ``Δt``). Then the knob's declared
``apply_boundary`` decides when the value is written:

* ``IMMEDIATE_WITH_CHUNK_SPLIT`` — at ``apply_at_s``; in-flight receptions are re-synchronised
  with the recomputed ``Interference Coupling`` graph, which splits their chunks;
* ``NEXT_TX_BOUNDARY`` — at the first instant at or after ``apply_at_s`` when none of the target
  Radio Interfaces is transmitting or receiving, so no in-flight packet is ever torn;
* ``NEXT_FRAME_BOUNDARY`` — at the first TDMA frame boundary (or control frame boundary) at or
  after ``apply_at_s``.

A commit that fails validation is rejected before it is scheduled: the engine raises, it never
keeps a rejected commit around. Once applied, every graph the knob declares dirty — in its
manifest spec and in the commit — is recomputed incrementally.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from wsim.compiler import validate_against_schema
from wsim.contracts import (
    CapabilityMismatchError,
    ControlKnobSpec,
    KnobTargetLevel,
    ResourceNotFoundError,
    ScheduledKnobCommit,
    SemanticValidationError,
)

#: A commit's ``apply_at_s`` this far below the current virtual time is tolerated (rounding).
_TIME_TOLERANCE_S = 1e-9


class KnobCommitState(StrEnum):
    """Lifecycle of one ``ScheduledKnobCommit`` inside the engine."""

    SCHEDULED = "scheduled"
    WAITING_FOR_BOUNDARY = "waiting_for_boundary"
    APPLIED = "applied"


@dataclass
class PendingKnobCommit:
    """A validated commit together with where it is in its lifecycle."""

    commit: ScheduledKnobCommit
    state: KnobCommitState = KnobCommitState.SCHEDULED
    applied_at_s: float | None = None


def validate_knob_commit(
    commit: ScheduledKnobCommit,
    *,
    knobs: Mapping[str, ControlKnobSpec],
    current_time_s: float,
    target_level: KnobTargetLevel | None,
) -> ControlKnobSpec:
    """Check a commit against the ``Engine Capability Manifest``; return the knob it writes.

    Raises :class:`CapabilityMismatchError` for an unknown knob,
    :class:`ResourceNotFoundError` for an unknown target and
    :class:`SemanticValidationError` when the commit is in the past, addresses the knob at the
    wrong level, overrides the knob's declared ``apply_boundary``, or carries an invalid value.
    """
    spec = knobs.get(commit.knob_id)
    if spec is None:
        raise CapabilityMismatchError(
            f"Control Knob '{commit.knob_id}' is not declared by the engine capability manifest",
            details={"knob_id": commit.knob_id, "known_knobs": sorted(knobs)},
        )
    if target_level is None:
        raise ResourceNotFoundError(
            f"Control Knob commit addresses unknown target '{commit.target_id}'",
            details={"target_id": commit.target_id, "knob_id": commit.knob_id},
        )
    if target_level is not spec.target_level:
        raise SemanticValidationError(
            f"Control Knob '{commit.knob_id}' is a {spec.target_level.value}-level knob but the"
            f" commit targets '{commit.target_id}' ({target_level.value} level)",
            details={
                "knob_id": commit.knob_id,
                "target_id": commit.target_id,
                "knob_level": spec.target_level.value,
                "target_level": target_level.value,
            },
        )
    if commit.apply_at_s < current_time_s - _TIME_TOLERANCE_S:
        raise SemanticValidationError(
            f"Control Knob commit for '{commit.knob_id}' is scheduled at sim_time_s="
            f"{commit.apply_at_s}, which is before the current virtual time {current_time_s}",
            details={
                "knob_id": commit.knob_id,
                "apply_at_s": commit.apply_at_s,
                "current_time_s": current_time_s,
            },
        )
    if commit.apply_boundary is not spec.apply_boundary:
        raise SemanticValidationError(
            f"Control Knob '{commit.knob_id}' must be applied at its declared boundary"
            f" '{spec.apply_boundary.value}', but the commit asks for"
            f" '{commit.apply_boundary.value}'",
            details={
                "knob_id": commit.knob_id,
                "declared_apply_boundary": spec.apply_boundary.value,
                "commit_apply_boundary": commit.apply_boundary.value,
            },
        )
    validate_against_schema(
        commit.value,
        spec.value_json_schema,
        subject=f"value of Control Knob '{commit.knob_id}'",
        context={"target_id": commit.target_id},
    )
    return spec


def next_frame_boundary(after_s: float, frame_duration_s: float) -> float:
    """The first multiple of ``frame_duration_s`` at or after ``after_s``."""
    index = max(math.ceil(after_s / frame_duration_s - _TIME_TOLERANCE_S), 0)
    return round(float(index * frame_duration_s), 9)  # nanosecond grid, see traffic.grid_instant


def dirty_graphs_of(commit: ScheduledKnobCommit, spec: ControlKnobSpec) -> tuple[Any, ...]:
    """Every graph the commit makes dirty: those of the commit and of the knob declaration."""
    merged = list(dict.fromkeys((*commit.dirty_graphs, *spec.dirty_graphs)))
    return tuple(merged)
