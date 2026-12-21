"""Canonical resolved-target identifiers (shared-context.md §3 ruling).

The Scenario Compiler, the runtime Tick-Batched Control Bridge, and the Simulation Engine all
address control targets with the same strings, so the format lives in exactly one place.
"""

from __future__ import annotations

from wsim.contracts.enums import KnobTargetLevel

NODE_TARGET_PREFIX = "node:"
INTERFACE_TARGET_PREFIX = "iface:"
SUBNET_TARGET_PREFIX = "subnet:"
GLOBAL_TARGET_ID = "global"


def node_target_id(node_id: str) -> str:
    return f"{NODE_TARGET_PREFIX}{node_id}"


def interface_target_id(node_id: str, interface_id: str) -> str:
    return f"{INTERFACE_TARGET_PREFIX}{node_id}:{interface_id}"


def subnet_target_id(subnet_id: str) -> str:
    return f"{SUBNET_TARGET_PREFIX}{subnet_id}"


def target_level_of(target_id: str) -> KnobTargetLevel | None:
    """Return the ``KnobTargetLevel`` addressed by a canonical target id (``None`` if malformed)."""
    if target_id == GLOBAL_TARGET_ID:
        return KnobTargetLevel.GLOBAL
    if target_id.startswith(NODE_TARGET_PREFIX) and len(target_id) > len(NODE_TARGET_PREFIX):
        return KnobTargetLevel.NODE
    if (
        target_id.startswith(INTERFACE_TARGET_PREFIX)
        and ":" in target_id[len(INTERFACE_TARGET_PREFIX) :]
    ):
        return KnobTargetLevel.INTERFACE
    if target_id.startswith(SUBNET_TARGET_PREFIX) and len(target_id) > len(SUBNET_TARGET_PREFIX):
        return KnobTargetLevel.SUBNET
    return None
