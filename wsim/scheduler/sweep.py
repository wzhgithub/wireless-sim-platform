"""Deterministic dotted-path sweep expansion: ``sweep_params × seed_list`` (Seam S4).

An ``ExperimentSpec`` names members of its scenario by *dotted path* and lists the value each one
must take::

    sweep_params = {
        "environment.propagation.params.exponent": [2.5, 3.0],
        "traffic_flows.f0.model.params.rate_pps": [10, 20],
    }
    seed_list = (42, 43)

The expansion is the Cartesian product of those values — parameters in sorted path order, values in
the order listed — crossed with ``seed_list`` in the order listed: 2 × 2 × 2 = 8 runs, always in the
same order. Each run is the base scenario with its swept members replaced and its ``base_seed`` set
to the seed of the repetition, so a variant is exactly the scenario an author would have written to
run that point of the sweep.

Path grammar
------------
A path walks the scenario's own structure: a mapping key at a mapping, a non-negative index at a
list. At a mapping the longest key that matches the start of the rest of the path wins, so a key
that itself contains a dot stays addressable. The member a path names must exist, or be a new key
of an existing mapping (a primitive parameter the scenario left at its default, for instance); a
list is positional, so an index must be in range. ``base_seed`` is not sweepable: it is what
``seed_list`` sets.

Everything that can be wrong with a sweep — an unknown path, a value the scenario rejects, an
empty or duplicated value list — is a :class:`~wsim.contracts.SchemaValidationError` raised by
:func:`expand_sweep`, before any compute starts.
"""

from __future__ import annotations

import copy
import itertools
import re
from typing import Any

from pydantic import ValidationError

from wsim.contracts import ExperimentSpec, FrozenModel, ScenarioSpec, SchemaValidationError
from wsim.contracts.models import sha256_canonical

__all__ = ["SweepVariant", "expand_sweep", "scenario_for"]

#: The one scenario member a sweep may not set: ``seed_list`` owns it.
RESERVED_PATHS = frozenset({"base_seed"})

_INDEX = re.compile(r"[0-9]+")

Container = dict[str, Any] | list[Any]


class SweepVariant(FrozenModel):
    """One run of the expansion: one sweep point's values and the seed of one repetition."""

    index: int
    variant_id: str
    sweep_values: dict[str, Any]
    seed: int


def expand_sweep(spec: ExperimentSpec) -> tuple[SweepVariant, ...]:
    """Expand ``spec`` into its runs, in their canonical order (see the module docstring)."""
    seeds = _seeds(spec)
    document = spec.scenario.model_dump(mode="json")
    paths = sorted(spec.sweep_params)
    values_by_path: list[list[Any]] = []
    for path in paths:
        _check_syntax(path)
        if path in RESERVED_PATHS:
            raise SchemaValidationError(
                f"sweep_params path {path!r} is set by seed_list, not by a sweep",
                details={"path": path, "reason": "reserved_path"},
            )
        values = list(spec.sweep_params[path])
        _check_values(path, values)
        for value in values:  # each distinct value is checked once, against the base scenario
            _validate_point(document, path, value)
        values_by_path.append(values)

    variants: list[SweepVariant] = []
    for combination in itertools.product(*values_by_path):
        for seed in seeds:
            variants.append(
                SweepVariant(
                    index=len(variants),
                    variant_id=f"{spec.experiment_id}#v{len(variants):04d}",
                    sweep_values=dict(zip(paths, combination, strict=True)),
                    seed=seed,
                )
            )
    return tuple(variants)


def scenario_for(scenario: ScenarioSpec, variant: SweepVariant) -> ScenarioSpec:
    """The scenario of ``variant``: ``scenario`` with its swept members and seed applied."""
    document = copy.deepcopy(scenario.model_dump(mode="json"))
    for path, value in variant.sweep_values.items():
        _set_at_path(document, path, value)
    document["base_seed"] = variant.seed
    try:
        return ScenarioSpec.model_validate(document)
    except ValidationError as exc:  # defensive: expand_sweep has checked every value already
        raise _invalid_point("<combined sweep>", document, exc) from exc


# ---------------------------------------------------------------------------
# Validation of the sweep itself
# ---------------------------------------------------------------------------


def _seeds(spec: ExperimentSpec) -> list[int]:
    if not spec.seed_list:
        raise SchemaValidationError(
            "ExperimentSpec.seed_list is empty: an experiment repeats its sweep for at least one"
            " seed",
            details={"reason": "empty_seed_list"},
        )
    seeds = list(spec.seed_list)
    if len(set(seeds)) != len(seeds):
        raise SchemaValidationError(
            f"ExperimentSpec.seed_list repeats a seed: {seeds}; two repetitions of one seed would"
            " be the same run",
            details={"reason": "duplicate_seed", "seed_list": seeds},
        )
    return seeds


def _check_syntax(path: str) -> None:
    segments = path.split(".")
    if not path or path != path.strip(".") or "" in segments:
        raise SchemaValidationError(
            f"sweep_params path {path!r} is not a dotted path of non-empty segments",
            details={"path": path, "reason": "malformed_path"},
        )


def _check_values(path: str, values: list[Any]) -> None:
    if not values:
        raise SchemaValidationError(
            f"sweep_params path {path!r} lists no value",
            details={"path": path, "reason": "empty_sweep_values"},
        )
    digests = [sha256_canonical(value) for value in values]
    if len(set(digests)) != len(digests):
        raise SchemaValidationError(
            f"sweep_params path {path!r} lists a value twice; two sweep points with the same value"
            " would be the same run",
            details={"path": path, "reason": "duplicate_sweep_values"},
        )


def _validate_point(document: dict[str, Any], path: str, value: Any) -> None:
    """Check that giving ``path`` the value ``value`` leaves the scenario valid."""
    candidate = copy.deepcopy(document)
    try:
        _set_at_path(candidate, path, value)
        ScenarioSpec.model_validate(candidate)
    except ValidationError as exc:
        raise _invalid_point(path, value, exc) from exc


def _invalid_point(path: str, value: Any, exc: ValidationError) -> SchemaValidationError:
    errors = [
        {"loc": [str(part) for part in error["loc"]], "msg": error["msg"]} for error in exc.errors()
    ]
    return SchemaValidationError(
        f"sweep value {value!r} for path {path!r} is not valid for the scenario",
        details={"path": path, "value": value, "reason": "invalid_sweep_value", "errors": errors},
    )


# ---------------------------------------------------------------------------
# Dotted paths over the scenario as a JSON document
# ---------------------------------------------------------------------------


def _set_at_path(document: dict[str, Any], path: str, value: Any) -> None:
    container, member = _locate(document, path)
    if isinstance(container, list) and isinstance(member, int):
        container[member] = value
    elif isinstance(container, dict):
        container[str(member)] = value


def _locate(document: dict[str, Any], path: str) -> tuple[Container, str | int]:
    """The container holding the member ``path`` names, and that member's key or index."""
    node: Any = document
    remaining = path
    while True:
        if isinstance(node, list):
            head, separator, tail = remaining.partition(".")
            index = _index_of(node, head, path)
            if separator:
                node = node[index]
                remaining = tail
                continue
            return node, index
        if isinstance(node, dict):
            key = _key_of(node, remaining, path)
            if key == remaining:
                return node, key
            node = node[key]
            remaining = remaining[len(key) + 1 :]
            continue
        raise SchemaValidationError(
            f"sweep_params path {path!r} names a member inside a value, not inside the scenario's"
            " structure",
            details={"path": path, "reason": "path_enters_a_value"},
        )


def _index_of(items: list[Any], segment: str, path: str) -> int:
    if _INDEX.fullmatch(segment) is None:
        raise SchemaValidationError(
            f"sweep_params path {path!r} names {segment!r} inside a list; a list is addressed by"
            " the index of its item",
            details={"path": path, "reason": "unknown_path"},
        )
    if int(segment) >= len(items):
        raise SchemaValidationError(
            f"sweep_params path {path!r} names index {segment!r} of a list that holds"
            f" {len(items)} items",
            details={"path": path, "reason": "index_out_of_range"},
        )
    return int(segment)


def _key_of(mapping: dict[str, Any], remaining: str, path: str) -> str:
    """The key of ``mapping`` that the rest of the path starts with.

    That is the longest existing key matching the start of ``remaining``. A last segment that is
    not a key yet names a new key of this mapping — the sweep point is the member itself.
    """
    candidates = [key for key in mapping if key == remaining or remaining.startswith(f"{key}.")]
    if candidates:
        return max(candidates, key=len)
    if "." not in remaining:
        return remaining
    raise SchemaValidationError(
        f"sweep_params path {path!r} does not address the scenario: nothing at"
        f" {remaining!r} is a member of it",
        details={"path": path, "reason": "unknown_path"},
    )
    return max(candidates, key=len)
