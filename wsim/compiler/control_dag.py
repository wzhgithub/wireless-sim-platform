"""Open Control Stage DAG: deterministic topological order with cycle rejection.

The canonical backbone is a *recommended* ordering of four well-known stages. Plugins declare
their own stages with ``StagePlacement`` constraints (``after``/``before``) relative to backbone
or other declared stages; a placement naming a backbone stage annotates that stage instead.
Ties are always broken lexicographically, so the resolved order depends only on the constraint
graph and never on declaration order.
"""

from __future__ import annotations

from collections.abc import Iterable
from heapq import heapify, heappop, heappush
from itertools import pairwise

from wsim.contracts.errors import SemanticValidationError, StageCycleError
from wsim.contracts.models import StagePlacement

DEFAULT_CONTROL_BACKBONE: tuple[str, ...] = (
    "sensing",
    "spectrum_control",
    "resource_schedule",
    "routing",
)


def resolve_control_dag(placements: Iterable[StagePlacement] = ()) -> tuple[str, ...]:
    """Return the deterministic topological order of backbone + declared custom stages.

    Raises ``SemanticValidationError`` when a placement constrains against a stage that neither
    belongs to the backbone nor is declared by a placement, and ``StageCycleError`` when the
    constraints cannot be ordered.
    """
    placements = tuple(placements)
    declared = {*DEFAULT_CONTROL_BACKBONE, *(placement.stage_name for placement in placements)}
    unknown = sorted(
        {name for placement in placements for name in (*placement.after, *placement.before)}
        - declared
    )
    if unknown:
        raise SemanticValidationError(
            "Control Stage placement constrains against undeclared stage(s): "
            + ", ".join(f"'{stage}'" for stage in unknown)
            + f"; only the backbone {list(DEFAULT_CONTROL_BACKBONE)} and stages declared by a "
            "bound plugin can be referenced",
            details={"unknown_stages": unknown},
        )

    successors: dict[str, set[str]] = {stage: set() for stage in sorted(declared)}
    indegree = dict.fromkeys(successors, 0)

    def edge(before: str, after: str) -> None:
        if after not in successors[before]:
            successors[before].add(after)
            indegree[after] += 1

    for earlier, later in pairwise(DEFAULT_CONTROL_BACKBONE):
        edge(earlier, later)
    for placement in placements:
        for after in sorted(set(placement.after)):
            edge(after, placement.stage_name)
        for before in sorted(set(placement.before)):
            edge(placement.stage_name, before)

    ready = [stage for stage, degree in indegree.items() if degree == 0]
    heapify(ready)
    order: list[str] = []
    while ready:
        stage = heappop(ready)
        order.append(stage)
        for later in sorted(successors[stage]):
            indegree[later] -= 1
            if indegree[later] == 0:
                heappush(ready, later)

    if len(order) != len(successors):
        # Everything left unscheduled sits on a cycle or depends on one.
        stuck = sorted(set(successors) - set(order))
        raise StageCycleError(
            "Control Stage DAG contains a cycle among stage(s): "
            + ", ".join(f"'{stage}'" for stage in stuck),
            details={"stages": stuck},
        )
    return tuple(order)
