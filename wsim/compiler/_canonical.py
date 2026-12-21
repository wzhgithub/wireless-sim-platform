"""Canonical form of an expanded ``ScenarioSpec``.

Several tuple-valued contract fields are set-like selectors whose element order carries no
meaning (``ControlScope.node_ids``, ``NodeProfile.interfaces``, ``DataBindingEntry`` lists, ...).
Sorting and de-duplicating them makes the expanded canonical ``ScenarioSpec`` — and therefore
``scenario_canonical_digest`` — a function of what the scenario *means*, never of the order in
which an author happened to list entries. Order-significant tuples (``preset_refs`` application
order and the x/y/z ``position_m``) are preserved untouched.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from wsim.contracts.models import (
    ControlScope,
    InterfaceTargetRef,
    ModelSpecRef,
    NodeProfile,
    RadioInterfaceSpec,
    ScenarioSpec,
    canonical_json_bytes,
)


def model_ref_key(ref: ModelSpecRef) -> tuple[str, str, str]:
    """Total-order key for a ``ModelSpecRef`` (params compared by canonical JSON)."""
    return ref.type, ref.version, canonical_json_bytes(ref.params).decode("utf-8")


def interface_ref_key(ref: InterfaceTargetRef) -> tuple[str, str]:
    return ref.node_id, ref.interface_id


def _sorted_unique(values: Iterable[Any], key: Callable[[Any], Any]) -> tuple[Any, ...]:
    """Sort ``values`` by ``key`` and drop entries for which ``key`` collides."""
    return tuple(sorted({key(value): value for value in values}.values(), key=key))


def canonical_control_scope(scope: ControlScope) -> ControlScope:
    """Sort and de-duplicate every set-like selector of a ``ControlScope``."""
    return ControlScope(
        node_ids=tuple(sorted(set(scope.node_ids))),
        interface_refs=_sorted_unique(scope.interface_refs, key=interface_ref_key),
        subnet_ids=tuple(sorted(set(scope.subnet_ids))),
        roles=tuple(sorted(set(scope.roles))),
        all_nodes=scope.all_nodes,
    )


def canonical_profile(profile: NodeProfile) -> NodeProfile:
    """Sort a profile's Radio Interfaces by id and each interface's extra stacks by model key."""

    def canonical_interface(interface: RadioInterfaceSpec) -> RadioInterfaceSpec:
        return interface.model_copy(
            update={
                "extra_protocol_stacks": _sorted_unique(
                    interface.extra_protocol_stacks, key=model_ref_key
                )
            }
        )

    # Sorted, deliberately NOT de-duplicated: two Radio Interfaces sharing an id is an authoring
    # error the structural validator must see, not something canonicalisation may repair.
    interfaces = sorted(
        (canonical_interface(interface) for interface in profile.interfaces),
        key=lambda interface: interface.interface_id,
    )
    return profile.model_copy(update={"interfaces": tuple(interfaces)})


def canonical_scenario(spec: ScenarioSpec) -> ScenarioSpec:
    """Return ``spec`` with every order-insensitive tuple sorted, de-duplicated, and rebuilt."""
    return spec.model_copy(
        update={
            "node_profiles": {
                profile_id: canonical_profile(profile)
                for profile_id, profile in sorted(spec.node_profiles.items())
            },
            "nodes": {
                node_id: node.model_copy(update={"subnet_ids": tuple(sorted(set(node.subnet_ids)))})
                for node_id, node in sorted(spec.nodes.items())
            },
            "logical_links": dict(sorted(spec.logical_links.items())),
            "traffic_flows": dict(sorted(spec.traffic_flows.items())),
            "jammers": dict(sorted(spec.jammers.items())),
            "faults": {
                fault_id: fault.model_copy(
                    update={"target_scope": canonical_control_scope(fault.target_scope)}
                )
                for fault_id, fault in sorted(spec.faults.items())
            },
            "data_bindings": _sorted_unique(
                spec.data_bindings,
                key=lambda binding: (
                    binding.asset_id,
                    binding.asset_version,
                    canonical_json_bytes(binding).decode("utf-8"),
                ),
            ),
            "plugin_bindings": {
                instance_id: binding.model_copy(
                    update={"scope": canonical_control_scope(binding.scope)}
                )
                for instance_id, binding in sorted(spec.plugin_bindings.items())
            },
            "remove_ids": {
                section: tuple(sorted(set(ids))) for section, ids in sorted(spec.remove_ids.items())
            },
        }
    )
