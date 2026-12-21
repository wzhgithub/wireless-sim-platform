"""Control Scope expansion and compile-time single-writer arbitration.

A ``ControlScope`` selects entities through several selectors (explicit node ids, interface
refs, subnets, roles, ``all_nodes``). It is expanded to the *closure* of concrete canonical
target ids every selected entity covers, so that arbitration is a plain set intersection:

* a node covers itself and each Radio Interface mounted on it;
* a subnet covers itself, its member nodes, and their interfaces;
* ``all_nodes`` covers ``global``, every subnet, every node, and every interface.

Single-writer ownership is then recorded per ``(resolved_target_id, knob_id)`` and per
``(resolved_target_id, blackboard_topic)``; two instances may share targets as long as they
never write the same knob or topic on a common target.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from wsim.compiler._target_ids import (
    GLOBAL_TARGET_ID,
    interface_target_id,
    node_target_id,
    subnet_target_id,
    target_level_of,
)
from wsim.compiler._topology import ScenarioTopology, require_node
from wsim.contracts.enums import KnobTargetLevel
from wsim.contracts.errors import SemanticValidationError, SingleWriterConflictError
from wsim.contracts.models import ControlKnobSpec, ControlScope, PluginManifest, ScenarioSpec

__all__ = [
    "ControlInstance",
    "blackboard_owner_key",
    "expand_control_scope",
    "knob_owner_key",
]


def knob_owner_key(target_id: str, knob_id: str) -> str:
    return f"{target_id}::{knob_id}"


def blackboard_owner_key(target_id: str, topic: str) -> str:
    return f"{target_id}::{topic}"


def expand_control_scope(scope: ControlScope, scenario: ScenarioSpec) -> tuple[str, ...]:
    """Expand a ``ControlScope`` against a scenario into sorted canonical target ids."""
    return expand_scope_over(scope, ScenarioTopology(scenario))


def expand_scope_over(
    scope: ControlScope, topology: ScenarioTopology, *, what: str = "ControlScope"
) -> tuple[str, ...]:
    """Expand ``scope`` over an already indexed topology into sorted canonical target ids.

    Explicit selectors (``node_ids``, ``interface_refs``, ``subnet_ids``) must name entities that
    exist; ``roles`` is a filter and may legitimately match no node.
    """
    _check_scope_entities(scope, topology, what)
    targets: set[str] = set()

    def cover_node(node_id: str) -> None:
        targets.add(node_target_id(node_id))
        targets.update(mount.target_id for mount in topology.mounts_of(node_id))

    for node_id in scope.node_ids:
        cover_node(node_id)
    for ref in scope.interface_refs:
        targets.add(interface_target_id(ref.node_id, ref.interface_id))
    for subnet_id in scope.subnet_ids:
        targets.add(subnet_target_id(subnet_id))
        for node_id in topology.nodes_in_subnet(subnet_id):
            cover_node(node_id)
    for role in scope.roles:
        for node_id in topology.nodes_with_role(role):
            cover_node(node_id)
    if scope.all_nodes:
        targets.add(GLOBAL_TARGET_ID)
        targets.update(subnet_target_id(subnet_id) for subnet_id in topology.subnet_ids())
        for node_id in topology.node_ids:
            cover_node(node_id)
    return tuple(sorted(targets))


@dataclass(frozen=True)
class ControlInstance:
    """A ``CONTROL_POLICY`` binding together with its resolved scope and stage position."""

    instance_id: str
    manifest: PluginManifest
    stage_name: str
    stage_index: int
    targets: tuple[str, ...]


def arbitrate_writers(
    instances: Sequence[ControlInstance], knobs: Mapping[str, ControlKnobSpec]
) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(scoped_knob_owners, scoped_blackboard_owners)`` for every writer instance.

    A knob is owned on the writer's targets at the knob's ``KnobTargetLevel``; a blackboard
    topic is owned on every target of the writer's scope. Two instances may share targets as
    long as they never write the same knob or topic on a common target — the first such overlap
    raises ``SingleWriterConflictError`` naming both writers.
    """
    knob_owners: dict[str, str] = {}
    blackboard_owners: dict[str, str] = {}
    for instance in sorted(instances, key=lambda item: item.instance_id):
        for knob_id in sorted(set(instance.manifest.writes_knobs)):
            knob = knobs.get(knob_id)
            if knob is None:
                continue  # unreachable: the capability check rejects knobs the engine lacks
            targets = [
                target_id
                for target_id in instance.targets
                if _matches_level(target_id, knob.target_level)
            ]
            if not targets:
                raise SemanticValidationError(
                    f"control policy binding '{instance.instance_id}' writes Control Knob "
                    f"'{knob_id}' ({knob.target_level.value} level), but its ControlScope "
                    f"resolves to no {knob.target_level.value}-level target",
                    details={
                        "instance_id": instance.instance_id,
                        "knob_id": knob_id,
                        "target_level": knob.target_level.value,
                        "scope_targets": list(instance.targets),
                    },
                )
            for target_id in targets:
                _claim(
                    knob_owners,
                    knob_owner_key(target_id, knob_id),
                    instance,
                    knob_id=knob_id,
                    target_id=target_id,
                    what=f"Control Knob '{knob_id}'",
                )
        for topic in sorted(set(instance.manifest.writes_blackboard_topics)):
            for target_id in instance.targets:
                _claim(
                    blackboard_owners,
                    blackboard_owner_key(target_id, topic),
                    instance,
                    topic=topic,
                    target_id=target_id,
                    what=f"Control Blackboard topic '{topic}'",
                )
    return dict(sorted(knob_owners.items())), dict(sorted(blackboard_owners.items()))


def _claim(
    owners: dict[str, str],
    key: str,
    instance: ControlInstance,
    *,
    what: str,
    target_id: str,
    **identify: str,
) -> None:
    """Record ``instance`` as the single writer of ``key``, or raise if another writer holds it."""
    owner = owners.get(key)
    if owner is not None and owner != instance.instance_id:
        raise SingleWriterConflictError(
            f"control policy bindings '{owner}' and '{instance.instance_id}' both write "
            f"{what} on target '{target_id}'; give each a disjoint ControlScope, or make them "
            "write different knobs/topics",
            details={
                "owner": owner,
                "claimant": instance.instance_id,
                "target_id": target_id,
                **identify,
            },
        )
    owners[key] = instance.instance_id


def check_blackboard_reads(instances: Sequence[ControlInstance]) -> None:
    """Verify every read topic is written, for the reader's scope, by a strictly earlier stage.

    Writers and readers overlap through their resolved targets, so a reader scoped more narrowly
    than an upstream writer is fine, while a reader whose scope no upstream writer touches would
    read from an empty slot and is rejected.
    """
    ordered = sorted(instances, key=lambda item: item.instance_id)
    for reader in ordered:
        reader_targets = set(reader.targets)
        for topic in sorted(set(reader.manifest.reads_blackboard_topics)):
            covering = [
                writer
                for writer in ordered
                if topic in writer.manifest.writes_blackboard_topics
                and reader_targets & set(writer.targets)
            ]
            if any(writer.stage_index < reader.stage_index for writer in covering):
                continue
            non_upstream = [
                writer.instance_id
                for writer in covering
                if writer.stage_index >= reader.stage_index
            ]
            detail = (
                f"; it is written only by same-or-later-stage instance(s) {non_upstream}"
                if non_upstream
                else ""
            )
            raise SemanticValidationError(
                f"control policy binding '{reader.instance_id}' reads Control Blackboard topic "
                f"'{topic}' in stage '{reader.stage_name}', which is not written by any earlier "
                f"stage for its ControlScope{detail}",
                details={
                    "instance_id": reader.instance_id,
                    "topic": topic,
                    "stage_name": reader.stage_name,
                    "non_upstream_writers": non_upstream,
                },
            )


def _matches_level(target_id: str, level: KnobTargetLevel) -> bool:
    return target_level_of(target_id) is level


def _check_scope_entities(scope: ControlScope, topology: ScenarioTopology, what: str) -> None:
    for node_id in sorted(scope.node_ids):
        require_node(topology, node_id, f"{what} node_ids")
    for ref in scope.interface_refs:
        label = f"{what} interface_refs"
        require_node(topology, ref.node_id, label)
        if topology.mount(ref.node_id, ref.interface_id) is None:
            raise SemanticValidationError(
                f"{label} references unknown Radio Interface '{ref.node_id}/{ref.interface_id}'",
                details={"node_id": ref.node_id, "interface_id": ref.interface_id},
            )
    known_subnets = set(topology.subnet_ids())
    for subnet_id in sorted(scope.subnet_ids):
        if subnet_id not in known_subnets:
            raise SemanticValidationError(
                f"{what} subnet_ids references unknown subnet '{subnet_id}'",
                details={"subnet_id": subnet_id},
            )
