"""Physics / topology semantics checked before any simulation compute starts.

* structural invariants of nodes, interfaces, links, flows, jammers and faults;
* the mutually exclusive ``ChannelAuthorityMode`` contract and the ``ΔPSD`` math guard — a
  traced Radio Interface is covered by a measured asset or by a bound channel tracer, a
  trace a tracer computes is graded as a model's, never as a measurement, and each end of a
  traced link stands where its node stands and moves as its Node Profile moves it;
* the low-frequency ``TriggerPolicy`` whitelist;
* minimum ``confidence_level`` grading across all inputs.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from wsim.compiler._naming import (
    ORBIT_MOBILITY,
    STATION_GRANTED_UPLINK_MAC,
    is_orbit_mobility,
    is_passthrough_propagation_model,
    is_raw_per_packet_trigger,
    is_rx_capable_mac,
    is_station_granted_uplink_mac,
)
from wsim.compiler._topology import (
    MountedInterface,
    ScenarioTopology,
    require_interface,
    require_node,
)
from wsim.contracts.constellation import NTN_TIMING_PARAMETER as NTN_TIMING
from wsim.contracts.constellation import Constellation
from wsim.contracts.enums import (
    ChannelAuthorityMode,
    ConfidenceLevel,
    DataAssetKind,
    GapPolicy,
    LinkRole,
    NodeRole,
    OutOfRangePolicy,
    PrimitiveCategory,
    TriggerKind,
)
from wsim.contracts.errors import (
    ChannelAuthorityConflictError,
    SemanticValidationError,
    TriggerPolicyViolationError,
)
from wsim.contracts.models import (
    CollectedDataAsset,
    DataBindingEntry,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    OrbitSlot,
    ScenarioSpec,
    TriggerPolicy,
)

# Alignment policies that invent a value instead of failing: they cap confidence at the floor.
_FALLBACK_GAP_POLICIES = (GapPolicy.FALLBACK_MODEL, GapPolicy.HOLD_LAST)
# A node that forwards between several subnets needs one Radio Interface per subnet.
_MULTI_SUBNET_FORWARDING_ROLES = (NodeRole.GATEWAY, NodeRole.RELAY)
#: The roles through which a node grants the uplink of a cell.
_STATION_ROLES = (NodeRole.GATEWAY, NodeRole.RELAY)


@dataclass(frozen=True)
class BoundAsset:
    """A scenario data binding together with its resolved ``CollectedDataAsset`` record."""

    binding: DataBindingEntry
    asset: CollectedDataAsset


@dataclass(frozen=True)
class ChannelEvidence:
    """How many receiving Radio Interfaces adjudicate from each source of a channel.

    A receiver under a measured trace is counted as measured where a bound ``Collected Data Asset``
    stands behind it, and as computed where only a channel tracer's binding does: the trace is
    then cast from a scene, which is a model's estimate and not a measurement. The rest adjudicate
    from the environment's physical propagation model.
    """

    measured_receivers: int
    physical_receivers: int
    computed_receivers: int = 0
    """Receiving Radio Interfaces whose trace a bound channel tracer computes, with nothing
    measured behind them."""


#: The ``Materialized Plugin`` s that compute a ``CHANNEL_TRACE_TENSOR`` from a scene: the built-in
#: ray caster and the Sionna RT adapter. A ``MEASURED_LOSS_TRACE`` Radio Interface that a binding of
#: one of them traces a link to is covered by that binding. Its trace is computed and not measured
#: (the record's Q23: nothing is passed off as a measurement), so it needs no ``Collected Data
#: Asset`` behind it; the run's ``Data Origin`` names the tracer.
CHANNEL_TRACER_PLUGIN_IDS: tuple[str, ...] = (
    "plugins_examples.geometry_propagation",
    "plugins_examples.sionna_rt_channel",
)
#: The mobility of a node that stands where the scenario places it. A traced link follows such a
#: node without naming a mobility for its end.
STILL_MOBILITY = "mob.static.v1"
#: The mobility the channel tracers follow — a route and a speed — and the only one they do.
ROUTE_MOBILITY = "mob.waypoints.v1"
#: How far, in metres, an end of a traced link may lie from its node before the two are taken to
#: disagree: a micrometre, far below what moves a trace and above the noise of a number written
#: twice.
_PLACE_TOLERANCE_M = 1e-6


def binding_covers(binding: DataBindingEntry, node_id: str, interface_id: str) -> bool:
    """True when a binding map addresses the Radio Interface ``(node_id, interface_id)``.

    Each mapped axis of the ``Binding Map`` is a filter and an unmapped axis is a wildcard: an
    asset bound with node mappings only covers every Radio Interface of those nodes.
    """
    binding_map = binding.binding_map
    mapped_nodes = set(binding_map.raw_to_node_id.values())
    mapped_interfaces = set(binding_map.raw_to_interface_id.values())
    return (not mapped_nodes or node_id in mapped_nodes) and (
        not mapped_interfaces or interface_id in mapped_interfaces
    )


def traced_links(spec: ScenarioSpec) -> tuple[Mapping[str, Any], ...]:
    """Every link the scenario's bound channel tracers trace, in binding and link order.

    The parameters of every binding of a plugin of :data:`CHANNEL_TRACER_PLUGIN_IDS` are read as
    the tracers' shared schema writes them: a ``links`` list whose entries name a source and a
    destination Radio Interface. Through ``compile_scenario`` they have been validated against
    the plugin's schema by the time this is read.
    """
    return tuple(
        link
        for _, binding in sorted(spec.plugin_bindings.items())
        if binding.plugin_id in CHANNEL_TRACER_PLUGIN_IDS
        for link in _as_links(binding.params.get("links"))
    )


def _as_links(value: Any) -> list[Mapping[str, Any]]:
    """A tracer's ``links`` as the mappings among them; what is no mapping is not a link."""
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def trace_covers(link: Mapping[str, Any], node_id: str, interface_id: str) -> bool:
    """True when a traced link ends at the Radio Interface ``(node_id, interface_id)``.

    A trace is read by its receiver's ``ChannelAuthorityMode``, so a link covers an interface as
    its destination. An empty interface id in the link is a wildcard for that node's interfaces,
    as it is where the engine reads the trace.
    """
    destination_interface = link.get("dst_interface_id", "")
    if not isinstance(destination_interface, str):
        return False
    return str(link.get("dst_node_id")) == node_id and destination_interface in ("", interface_id)


def channel_traced(links: Sequence[Mapping[str, Any]], mount: MountedInterface) -> bool:
    """Whether a channel tracer traces a link to ``mount``, so that its loss is a computed
    trace's."""
    return mount.spec.channel_mode is ChannelAuthorityMode.MEASURED_LOSS_TRACE and any(
        trace_covers(link, mount.node_id, mount.interface_id) for link in links
    )


def check_traced_links(topology: ScenarioTopology) -> None:
    """Every link a channel tracer traces is cast from where its ends stand, so each end of a
    traced link must be its node.

    A link carries a copy of each end's place and, where the node moves, of its mobility, and the
    tracer follows the copy and not the node. The copy is checked against the scenario: an end's
    ``src_position_m`` or ``dst_position_m`` is the node's ``position_m``, and its
    ``src_mobility`` or ``dst_mobility`` is the mobility of the node's ``Node Profile``, written
    as that profile writes it and named wherever the profile moves the node, since the tracers
    follow a route and a speed (:data:`ROUTE_MOBILITY`) and nothing else. A link that disagrees is
    refused: a node moved or re-routed in the scenario, with its link left as it was, would
    otherwise run on a loss cast from where the node no longer stands, and nothing would say so.
    The two are changed together.

    Through ``compile_scenario`` the links have been validated against the tracer's schema by the
    time this is read. A node the scenario does not have is refused here, since no place can be
    read without it; a Node Profile it does not have is left to :func:`check_structure`.
    """
    for instance_id, binding in sorted(topology.spec.plugin_bindings.items()):
        if binding.plugin_id not in CHANNEL_TRACER_PLUGIN_IDS:
            continue
        for index, link in enumerate(_as_links(binding.params.get("links"))):
            for end in ("src", "dst"):
                _check_traced_end(topology, instance_id, index + 1, link, end)


def _check_traced_end(
    topology: ScenarioTopology,
    instance_id: str,
    index: int,
    link: Mapping[str, Any],
    end: str,
) -> None:
    """Refuse the ``end`` of traced link number ``index`` that is not where and as its node is."""
    spec = topology.spec
    node_id = link.get(f"{end}_node_id")
    where = f"traced link {index} of plugin binding '{instance_id}'"
    details: dict[str, Any] = {"instance_id": instance_id, "link": index, "end": end}
    node = spec.nodes.get(str(node_id)) if isinstance(node_id, str) else None
    if node is None:
        raise SemanticValidationError(
            f"{where} names {end} node {node_id!r}, which is no node of the scenario",
            details={**details, "node_id": node_id},
        )
    details["node_id"] = node_id
    placed = link.get(f"{end}_position_m")
    if not _same_place(placed, node.position_m):
        raise SemanticValidationError(
            f"{where} places its {end} end '{node_id}' at {placed!r}, where node '{node_id}' does"
            f" not stand: the node is at {list(node.position_m)!r}. A traced link is cast from"
            f" where its ends stand, so its {end}_position_m must be the node's position_m, and"
            " the two are moved together",
            details={
                **details,
                "link_position_m": placed,
                "node_position_m": list(node.position_m),
            },
        )
    profile = topology.profile_of(str(node_id))
    if profile is None:
        return  # an unknown Node Profile is reported by check_structure
    details["profile_id"] = profile.profile_id
    details["profile_mobility"] = profile.mobility.model_dump(mode="json")
    named = link.get(f"{end}_mobility")
    details["link_mobility"] = dict(named) if isinstance(named, Mapping) else named
    if named is None:
        if profile.mobility.type == STILL_MOBILITY:
            return
        unfollowed = (
            f"{where} holds its {end} end '{node_id}' still, but Node Profile"
            f" '{profile.profile_id}' moves that node by '{profile.mobility.type}'"
        )
        if profile.mobility.type != ROUTE_MOBILITY:
            raise SemanticValidationError(
                f"{unfollowed}. The channel tracers follow a route and a speed"
                f" ({ROUTE_MOBILITY}) and nothing else, so a link to a node moved in any other way"
                " cannot be traced where the node stands",
                details=details,
            )
        raise SemanticValidationError(
            f"{unfollowed}: name the profile's mobility as {end}_mobility, or the trace is cast"
            " from where the node no longer stands after the first sample",
            details=details,
        )
    if not _same_mobility(named, profile.mobility):
        raise SemanticValidationError(
            f"{where} moves its {end} end '{node_id}' by {dict(named)!r}, which is not the"
            f" mobility of Node Profile '{profile.profile_id}'"
            f" ({profile.mobility.model_dump(mode='json')!r}). A traced link follows the copy it"
            " carries and not the node, so the two are changed together",
            details=details,
        )


def _same_place(placed: Any, position_m: tuple[float, float, float]) -> bool:
    """Whether ``placed`` is the point ``position_m``, to within :data:`_PLACE_TOLERANCE_M`."""
    if not isinstance(placed, (list, tuple)) or len(placed) != len(position_m):
        return False
    try:
        return all(
            math.isclose(float(given), stood, rel_tol=0.0, abs_tol=_PLACE_TOLERANCE_M)
            for given, stood in zip(placed, position_m, strict=True)
        )
    except (TypeError, ValueError):
        return False


def _same_mobility(named: Mapping[str, Any], mobility: ModelSpecRef) -> bool:
    """Whether the mobility a link names for an end is ``mobility``, as the scenario writes
    it: the same type, the same version and the same parameters."""
    return (
        named.get("type") == mobility.type
        and named.get("version") == mobility.version
        and named.get("params", {}) == mobility.params
    )


def check_keyed_sections(spec: ScenarioSpec) -> None:
    """Every ID-keyed section of the expanded scenario must be keyed by its entry's stable ID."""
    sections: tuple[tuple[str, Mapping[str, Any], str], ...] = (
        ("faults", spec.faults, "fault_id"),
        ("jammers", spec.jammers, "jammer_id"),
        ("logical_links", spec.logical_links, "link_id"),
        ("node_profiles", spec.node_profiles, "profile_id"),
        ("nodes", spec.nodes, "node_id"),
        ("plugin_bindings", spec.plugin_bindings, "instance_id"),
        ("traffic_flows", spec.traffic_flows, "flow_id"),
    )
    for section, entries, id_field in sections:
        for key, entry in entries.items():
            entry_id: str = getattr(entry, id_field)
            if entry_id != key:
                raise SemanticValidationError(
                    f"{section} is not ID-keyed: key '{key}' holds an entry whose {id_field} "
                    f"is '{entry_id}'",
                    details={"section": section, "key": key, "entry_id": entry_id},
                )


def check_structure(topology: ScenarioTopology) -> None:
    """Enforce node / interface / link / flow / jammer structural invariants."""
    spec = topology.spec
    for profile_id, profile in sorted(spec.node_profiles.items()):
        _check_profile_interfaces(profile_id, profile)

    for node_id, node in sorted(spec.nodes.items()):
        node_profile = spec.node_profiles.get(node.profile_id)
        if node_profile is None:
            raise SemanticValidationError(
                f"node '{node_id}' references unknown Node Profile '{node.profile_id}'",
                details={"node_id": node_id, "profile_id": node.profile_id},
            )
        subnet_count = len(set(node.subnet_ids))
        under_equipped = (
            node_profile.role in _MULTI_SUBNET_FORWARDING_ROLES
            and subnet_count >= 2
            and len(node_profile.interfaces) < 2
        )
        if under_equipped:
            raise SemanticValidationError(
                f"node '{node_id}' is a multi-subnet {node_profile.role.value} spanning "
                f"{subnet_count} subnets, but Node Profile '{node.profile_id}' mounts only "
                f"{len(node_profile.interfaces)} Radio Interface(s); at least 2 are required",
                details={
                    "node_id": node_id,
                    "profile_id": node.profile_id,
                    "subnet_count": subnet_count,
                },
            )

    for link_id, link in sorted(spec.logical_links.items()):
        label = f"logical link '{link_id}'"
        require_interface(topology, link.src_node_id, link.src_interface_id, f"{label} source")
        require_interface(topology, link.dst_node_id, link.dst_interface_id, f"{label} destination")
        if (link.src_node_id, link.src_interface_id) == (link.dst_node_id, link.dst_interface_id):
            raise SemanticValidationError(
                f"{label} connects Radio Interface '{link.src_node_id}/{link.src_interface_id}' "
                "to itself",
                details={"link_id": link_id},
            )

    for flow_id, flow in sorted(spec.traffic_flows.items()):
        label = f"traffic flow '{flow_id}'"
        require_node(topology, flow.src_node_id, f"{label} source")
        require_node(topology, flow.dst_node_id, f"{label} destination")
        if flow.src_node_id == flow.dst_node_id:
            raise SemanticValidationError(
                f"{label} starts and ends at the same node '{flow.src_node_id}'",
                details={"flow_id": flow_id, "node_id": flow.src_node_id},
            )
        if flow.start_s >= flow.stop_s:
            raise SemanticValidationError(
                f"{label} has start_s={flow.start_s} >= stop_s={flow.stop_s}",
                details={"flow_id": flow_id, "start_s": flow.start_s, "stop_s": flow.stop_s},
            )

    for jammer_id, jammer in sorted(spec.jammers.items()):
        require_interface(topology, jammer.node_id, jammer.interface_id, f"jammer '{jammer_id}'")
        if jammer.stop_s is not None and jammer.start_s >= jammer.stop_s:
            raise SemanticValidationError(
                f"jammer '{jammer_id}' has start_s={jammer.start_s} >= stop_s={jammer.stop_s}",
                details={
                    "jammer_id": jammer_id,
                    "start_s": jammer.start_s,
                    "stop_s": jammer.stop_s,
                },
            )


def _check_profile_interfaces(profile_id: str, profile: NodeProfile) -> None:
    counts = Counter(interface.interface_id for interface in profile.interfaces)
    duplicated = sorted(interface_id for interface_id, count in counts.items() if count > 1)
    if duplicated:
        raise SemanticValidationError(
            f"Node Profile '{profile_id}' declares Radio Interface id(s) more than once: "
            + ", ".join(f"'{interface_id}'" for interface_id in duplicated),
            details={"profile_id": profile_id, "interface_ids": duplicated},
        )
    for interface in profile.interfaces:
        if interface.band_center_hz - interface.bandwidth_hz / 2.0 <= 0.0:
            raise SemanticValidationError(
                f"Node Profile '{profile_id}' Radio Interface '{interface.interface_id}' has "
                f"bandwidth_hz={interface.bandwidth_hz} wider than 2 * band_center_hz="
                f"{interface.band_center_hz}, producing a non-positive lower band edge",
                details={
                    "profile_id": profile_id,
                    "interface_id": interface.interface_id,
                    "band_center_hz": interface.band_center_hz,
                    "bandwidth_hz": interface.bandwidth_hz,
                },
            )
        if interface.protocol_stack.type == "mac.tdma.v1":
            params = interface.protocol_stack.params
            slots_per_frame = params.get("slots_per_frame")
            tx_slots = params.get("tx_slots")
            if isinstance(slots_per_frame, int) and isinstance(tx_slots, list):
                invalid = [
                    slot
                    for slot in tx_slots
                    if isinstance(slot, int) and (slot < 0 or slot >= slots_per_frame)
                ]
                if invalid:
                    raise SemanticValidationError(
                        f"Node Profile '{profile_id}' Radio Interface '{interface.interface_id}' "
                        f"declares TDMA tx_slots {invalid} outside [0, {slots_per_frame})",
                        details={
                            "profile_id": profile_id,
                            "interface_id": interface.interface_id,
                            "slots_per_frame": slots_per_frame,
                            "invalid_tx_slots": invalid,
                        },
                    )


# ---------------------------------------------------------------------------
# Satellites (ADR-0015)
# ---------------------------------------------------------------------------

#: For each link role that joins a ``Satellite Node``, the ends it may have, as ``(its source is a
#: satellite, its destination is a satellite)``. A `Service Link` and a `Feeder Link` join a
#: satellite to a node on the ground, in either direction; an `Inter-Satellite Link` joins two
#: satellites.
_SATELLITE_LINK_ROLES: dict[LinkRole, tuple[tuple[bool, bool], ...]] = {
    LinkRole.SERVICE: ((True, False), (False, True)),
    LinkRole.FEEDER: ((True, False), (False, True)),
    LinkRole.INTER_SATELLITE: ((True, True),),
}


def check_satellites(topology: ScenarioTopology, constellation: Constellation | None) -> None:
    """Check what must hold of the ``Satellite Node`` s of a scenario and of their links.

    A satellite's place is not its own to give (ADR-0015): it is the satellite of the
    ``Constellation`` the node claims, so the claim must name a shell the constellation has and a
    plane and a place in it that exist, and no two nodes may claim one satellite. A ``Satellite
    Node`` is the only node that mounts the mobility of an orbit and the only one that claims a
    satellite, and it gives itself no ``position_m``. The links of the roles a satellite has —
    ``SERVICE``, ``FEEDER`` and ``INTER_SATELLITE`` — reach a satellite at the right end. A link of
    any other role is checked as it always was, whatever nodes it joins.
    """
    spec = topology.spec
    for profile_id, profile in sorted(spec.node_profiles.items()):
        is_satellite = profile.role is NodeRole.SATELLITE
        if is_satellite != is_orbit_mobility(profile.mobility.type):
            raise SemanticValidationError(
                f"Node Profile '{profile_id}' has role {profile.role.value} but mounts mobility"
                f" '{profile.mobility.type}': a Satellite Node mounts {ORBIT_MOBILITY}, the"
                " mobility of an orbit, and no other node does",
                details={
                    "profile_id": profile_id,
                    "role": profile.role.value,
                    "mobility": profile.mobility.type,
                },
            )

    shells = {shell.shell_id: shell for shell in constellation.shells} if constellation else {}
    claimed: dict[tuple[str, int, int], str] = {}
    for node_id in topology.node_ids:
        node = spec.nodes[node_id]
        node_profile = topology.profile_of(node_id)
        if node_profile is None:
            continue  # an unknown profile is reported by check_structure
        if node.orbit is None:
            if node_profile.role is NodeRole.SATELLITE:
                raise SemanticValidationError(
                    f"node '{node_id}' is a Satellite Node and claims no satellite of a"
                    " constellation: give it an orbit",
                    details={"node_id": node_id},
                )
            continue
        if node_profile.role is not NodeRole.SATELLITE:
            raise SemanticValidationError(
                f"node '{node_id}' is a {node_profile.role.value} and claims a satellite: only a"
                " Satellite Node has an orbit",
                details={"node_id": node_id, "role": node_profile.role.value},
            )
        if any(coordinate != 0.0 for coordinate in node.position_m):
            raise SemanticValidationError(
                f"node '{node_id}' is a Satellite Node and gives itself position_m"
                f" {list(node.position_m)}: a satellite's place is its orbit's, and position_m"
                " stays at the origin",
                details={"node_id": node_id, "position_m": list(node.position_m)},
            )
        if constellation is None:
            raise SemanticValidationError(
                f"node '{node_id}' is a Satellite Node, but the scenario names no constellation:"
                " give it a constellation_ref",
                details={"node_id": node_id, "constellation_ref": None},
            )
        orbit = node.orbit
        shell = shells.get(orbit.shell_id)
        if shell is None:
            raise SemanticValidationError(
                f"node '{node_id}' claims a satellite of orbital shell '{orbit.shell_id}', which"
                f" constellation '{constellation.ref}' does not have: its shells are"
                f" {', '.join(sorted(shells))}",
                details={
                    "node_id": node_id,
                    "shell_id": orbit.shell_id,
                    "constellation_ref": constellation.ref,
                },
            )
        if orbit.plane_index >= shell.plane_count or orbit.satellite_index >= (
            shell.satellites_per_plane
        ):
            raise SemanticValidationError(
                f"node '{node_id}' claims plane {orbit.plane_index} satellite"
                f" {orbit.satellite_index} of orbital shell '{shell.shell_id}', which has planes"
                f" 0 to {shell.plane_count - 1} of satellites 0 to"
                f" {shell.satellites_per_plane - 1}",
                details={
                    "node_id": node_id,
                    "shell_id": shell.shell_id,
                    "plane_index": orbit.plane_index,
                    "satellite_index": orbit.satellite_index,
                },
            )
        key = (orbit.shell_id, orbit.plane_index, orbit.satellite_index)
        other = claimed.setdefault(key, node_id)
        if other != node_id:
            raise SemanticValidationError(
                f"nodes '{other}' and '{node_id}' claim one satellite: plane {orbit.plane_index}"
                f" satellite {orbit.satellite_index} of orbital shell '{orbit.shell_id}'",
                details={
                    "node_ids": sorted((other, node_id)),
                    "shell_id": orbit.shell_id,
                    "plane_index": orbit.plane_index,
                    "satellite_index": orbit.satellite_index,
                },
            )

    for link_id, link in sorted(spec.logical_links.items()):
        if link.link_role not in _SATELLITE_LINK_ROLES:
            continue
        ends = tuple(
            _is_satellite(topology, node_id) for node_id in (link.src_node_id, link.dst_node_id)
        )
        if ends not in _SATELLITE_LINK_ROLES[link.link_role]:
            raise SemanticValidationError(
                f"logical link '{link_id}' is a {link.link_role.value} link, which joins a"
                f" Satellite Node to a node on the ground, but it joins '{link.src_node_id}' to"
                f" '{link.dst_node_id}'",
                details={
                    "link_id": link_id,
                    "link_role": link.link_role.value,
                    "src_node_id": link.src_node_id,
                    "dst_node_id": link.dst_node_id,
                },
            )
        if link.link_role is LinkRole.INTER_SATELLITE:
            _check_grid_neighbours(topology, constellation, link_id, link)

    if spec.satellite_routing_interval_s is not None and (
        constellation is None or not constellation.is_regenerative
    ):
        raise SemanticValidationError(
            "the scenario names satellite_routing_interval_s, which is how often the rule of"
            " routing of a Constellation with a Regenerative Payload is computed again, but the"
            " scenario is made with"
            + (" no constellation" if constellation is None else " a transparent one")
            + ": a Transparent Payload has no rule of routing",
            details={
                "satellite_routing_interval_s": spec.satellite_routing_interval_s,
                "constellation_ref": None if constellation is None else constellation.ref,
            },
        )


def _check_grid_neighbours(
    topology: ScenarioTopology,
    constellation: Constellation | None,
    link_id: str,
    link: LogicalLinkSpec,
) -> None:
    """An ``Inter-Satellite Link`` joins two satellites that are neighbours in the grid of the
    constellation (ADR-0015; Q44): the constellation declares its links, and the two satellites
    the link joins stand next to one another in the pattern — in one plane of one shell, next to
    one another round the plane, or in two planes that stand next to one another, at the same
    place in each. Which pairs those are follows from the ephemerides alone, so the engine can
    read the pattern of the links from where the satellites are, and a scenario declares no link
    the pattern does not have."""
    links = None if constellation is None else constellation.inter_satellite_links
    if links is None:
        raise SemanticValidationError(
            f"logical link '{link_id}' is an inter_satellite link, but the scenario is made with"
            + (
                " no constellation: a Constellation with a Regenerative Payload declares its"
                " Inter-Satellite Links"
                if constellation is None
                else f" constellation '{constellation.ref}', which declares no inter_satellite"
                " links: a Transparent Payload uses none, and a Regenerative Payload declares the"
                " pattern of its links"
            ),
            details={
                "link_id": link_id,
                "constellation_ref": None if constellation is None else constellation.ref,
            },
        )
    assert constellation is not None  # a constellation that declares its links, checked above
    first = topology.spec.nodes[link.src_node_id].orbit
    second = topology.spec.nodes[link.dst_node_id].orbit
    assert first is not None and second is not None  # both ends are Satellite Nodes, checked above
    shell = next((item for item in constellation.shells if item.shell_id == first.shell_id), None)
    around = 0 if shell is None else shell.satellites_per_plane
    if not _are_neighbours_in_the_grid(first, second, around=around):
        raise SemanticValidationError(
            f"logical link '{link_id}' joins '{link.src_node_id}' (plane {first.plane_index},"
            f" satellite {first.satellite_index} of '{first.shell_id}') to '{link.dst_node_id}'"
            f" (plane {second.plane_index}, satellite {second.satellite_index} of"
            f" '{second.shell_id}'), which are not neighbours in the grid of constellation"
            f" '{constellation.ref}': a link joins two satellites next to one another in one"
            " plane, or at one place in two planes that stand next to one another",
            details={
                "link_id": link_id,
                "constellation_ref": constellation.ref,
                "src_node_id": link.src_node_id,
                "dst_node_id": link.dst_node_id,
            },
        )


def _are_neighbours_in_the_grid(first: OrbitSlot, second: OrbitSlot, *, around: int = 0) -> bool:
    """Whether two satellites stand next to one another in the ``grid`` pattern: in one plane of
    one shell, next to one another round the plane — whose last satellite stands next to its first
    — or in two planes that stand next to one another, at the same place in each. ``around`` is
    how many satellites the plane carries."""
    if first.shell_id != second.shell_id:
        return False
    if first.plane_index == second.plane_index:
        apart = abs(first.satellite_index - second.satellite_index)
        return apart == 1 or (around >= 3 and apart == around - 1)
    return (
        first.satellite_index == second.satellite_index
        and abs(first.plane_index - second.plane_index) == 1
    )


def check_ntn_timing(topology: ScenarioTopology, constellation: Constellation | None) -> None:
    """The timing of the radio interface of Release 17 is declared under ``ntn_timing`` of a MAC
    primitive and exists only in a scenario that names a ``Constellation`` (ADR-0015, "The timing
    of the radio interface"): declared anywhere else, the scenario is refused before any compute,
    since there is no satellite link for it to time."""
    if constellation is not None:
        return
    for profile_id, profile in sorted(topology.spec.node_profiles.items()):
        for interface in profile.interfaces:
            declared = interface.protocol_stack.params.get(NTN_TIMING)
            if declared is None:
                continue
            raise SemanticValidationError(
                f"Radio Interface '{profile_id}/{interface.interface_id}' declares the"
                f" timing of the radio interface under '{NTN_TIMING}', but the scenario names no"
                " constellation:"
                " the timing of Release 17 is that of a satellite link. Give the scenario"
                " a"
                " constellation_ref, or leave the declaration out",
                details={
                    "profile_id": profile_id,
                    "interface_id": interface.interface_id,
                    "parameter": NTN_TIMING,
                },
            )


def _is_satellite(topology: ScenarioTopology, node_id: str) -> bool:
    profile = topology.profile_of(node_id)
    return profile is not None and profile.role is NodeRole.SATELLITE


def check_protocol_stacks(
    profiles: Sequence[tuple[str, NodeProfile]],
    category_of: Callable[[ModelSpecRef], PrimitiveCategory | None],
) -> None:
    """At most one MAC per Radio Interface; a ``JAMMER`` never mounts a receive-capable MAC."""
    for profile_id, profile in sorted(profiles):
        for interface in profile.interfaces:
            stacks = (interface.protocol_stack, *interface.extra_protocol_stacks)
            macs = [ref for ref in stacks if category_of(ref) is PrimitiveCategory.MAC]
            location = f"Radio Interface '{profile_id}/{interface.interface_id}'"
            if len(macs) > 1:
                raise SemanticValidationError(
                    f"{location} mounts conflicting MAC primitives: "
                    + ", ".join(sorted(ref.type for ref in macs))
                    + "; at most one MAC may be mounted on a Radio Interface",
                    details={
                        "profile_id": profile_id,
                        "interface_id": interface.interface_id,
                        "mac_primitives": sorted(ref.type for ref in macs),
                    },
                )
            if profile.role is NodeRole.JAMMER:
                receiving = sorted(ref.type for ref in macs if is_rx_capable_mac(ref.type))
                if receiving:
                    raise SemanticValidationError(
                        f"JAMMER Node Profile '{profile_id}' mounts receive-capable MAC "
                        + ", ".join(f"'{mac}'" for mac in receiving)
                        + f" on {location}; a jammer may only mount transmit-only MAC primitives",
                        details={
                            "profile_id": profile_id,
                            "interface_id": interface.interface_id,
                            "mac_primitives": receiving,
                        },
                    )


def check_station_granted_uplink(topology: ScenarioTopology) -> None:
    """``mac.ul_grant.v1`` is mounted at both ends of every link, or at neither.

    A terminal that mounts the MAC transmits only with a grant of its station, so a link from it
    must end at a ``Base Station`` that mounts the MAC too — otherwise it would wait for ever; and
    a station that grants the uplink must receive only from terminals that mount it, since one
    that transmits by its own schedule would speak over the grants.
    """
    for link_id, link in sorted(topology.spec.logical_links.items()):
        source = topology.mount(link.src_node_id, link.src_interface_id)
        target = topology.mount(link.dst_node_id, link.dst_interface_id)
        if source is None or target is None:
            continue  # a dangling end is reported by check_structure
        source_grants = is_station_granted_uplink_mac(source.spec.protocol_stack.type)
        target_grants = is_station_granted_uplink_mac(target.spec.protocol_stack.type)
        source_role = topology.profile_of(source.node_id)
        target_role = topology.profile_of(target.node_id)
        terminal_waits = (
            source_grants
            and source_role is not None
            and source_role.role is NodeRole.TERMINAL
            and (target_role is None or target_role.role not in _STATION_ROLES)
        )
        if source_grants == target_grants and not terminal_waits:
            continue
        raise SemanticValidationError(
            f"logical link '{link_id}' joins Radio Interface"
            f" '{source.node_id}/{source.interface_id}', which mounts"
            f" {source.spec.protocol_stack.type}, to Radio Interface"
            f" '{target.node_id}/{target.interface_id}', which mounts"
            f" {target.spec.protocol_stack.type}: {STATION_GRANTED_UPLINK_MAC} is mounted at both"
            " ends of a link, by a station that grants the uplink and a terminal that waits for"
            " its grants, or at neither",
            details={
                "link_id": link_id,
                "source": source.target_id,
                "source_mac": source.spec.protocol_stack.type,
                "target": target.target_id,
                "target_mac": target.spec.protocol_stack.type,
            },
        )


def co_channel_interferers(
    topology: ScenarioTopology, receiver: MountedInterface
) -> tuple[str, ...]:
    """Label every transmission that can inject interference into ``receiver``.

    A transmission couples when it is not addressed to the receiver, originates on another node,
    and — unless band-overlap pruning is switched off — shares spectrum with the receiver. The
    wanted transmitter of a link into the receiver is therefore never an interferer for that
    link, but the same transmitter becomes one if it also transmits anywhere else.
    """
    spec = topology.spec
    require_band_overlap = spec.interference_pruning.require_band_overlap

    def couples(source: MountedInterface) -> bool:
        return not require_band_overlap or source.band.overlaps(receiver.band)

    sources: set[str] = set()
    for link_id, link in spec.logical_links.items():
        if (link.dst_node_id, link.dst_interface_id) == (receiver.node_id, receiver.interface_id):
            continue
        source = topology.mount(link.src_node_id, link.src_interface_id)
        if source is not None and source.node_id != receiver.node_id and couples(source):
            sources.add(f"logical link '{link_id}' ({source.node_id}/{source.interface_id})")
    for jammer_id, jammer in spec.jammers.items():
        source = topology.mount(jammer.node_id, jammer.interface_id)
        if source is not None and source.node_id != receiver.node_id and couples(source):
            sources.add(f"jammer '{jammer_id}' ({source.node_id}/{source.interface_id})")
    return tuple(sorted(sources))


def check_channel_authority(
    topology: ScenarioTopology,
    assets: Sequence[BoundAsset],
    *,
    propagation: ModelSpecRef,
) -> ChannelEvidence:
    """Enforce the mutually exclusive ``ChannelAuthorityMode`` contract on every mounted interface.

    * ``MEASURED_LOSS_TRACE``: the trace is the only loss authority, so the environment
      propagation model must be passthrough (no synthetic path loss or fading on the link).
    * ``MEASURED_SINR_TRACE``: when co-channel interference has to be injected, the bound asset
      must carry the ``ΔPSD`` inputs — reference signal power ``S(t)`` and either the
      noise-plus-interference floor or the full PSD (ADR-0006).

    A Radio Interface under a measured mode must have a trace behind it. A measured one stands
    behind it as a bound ``LINK_LOSS_OR_SNR`` ``Collected Data Asset`` that covers it. A computed
    one stands behind a ``MEASURED_LOSS_TRACE`` interface as a binding of a channel tracer
    (:data:`CHANNEL_TRACER_PLUGIN_IDS`) that traces a link to it: the trace is then cast from a
    scene, is an estimate and not a measurement, and is graded so. Before a traced link is taken
    to cover anything, each of its ends is checked against its node (:func:`check_traced_links`):
    a trace covers an interface only while it is cast from where that interface's node stands.

    Returns how many *receiving* interfaces adjudicate through measured traces, through computed
    ones and through a physical model, which is the channel evidence used to grade
    ``confidence_level``.
    """

    def covering(mount: MountedInterface, kind: DataAssetKind) -> list[BoundAsset]:
        return [
            bound
            for bound in assets
            if bound.asset.kind is kind
            and binding_covers(bound.binding, mount.node_id, mount.interface_id)
        ]

    def labels(mounts: Sequence[MountedInterface]) -> str:
        return ", ".join(f"'{mount.node_id}/{mount.interface_id}'" for mount in mounts)

    check_traced_links(topology)
    traced = traced_links(topology.spec)
    measured_mounts = [
        mount
        for mount in topology.all_mounts()
        if mount.spec.channel_mode is not ChannelAuthorityMode.PHYSICAL_MODEL
    ]
    unbacked = [
        mount
        for mount in measured_mounts
        if not covering(mount, DataAssetKind.LINK_LOSS_OR_SNR) and not channel_traced(traced, mount)
    ]
    if unbacked:
        raise ChannelAuthorityConflictError(
            f"Radio Interface(s) {labels(unbacked)} use a measured ChannelAuthorityMode but no "
            "bound LINK_LOSS_OR_SNR Collected Data Asset covers them, and no binding of a channel "
            f"tracer ({', '.join(CHANNEL_TRACER_PLUGIN_IDS)}) traces a link to them",
            details={"interfaces": [f"{m.node_id}/{m.interface_id}" for m in unbacked]},
        )

    loss_traces = [
        mount
        for mount in measured_mounts
        if mount.spec.channel_mode is ChannelAuthorityMode.MEASURED_LOSS_TRACE
    ]
    fallback = topology.spec.environment.fallback_propagation
    if fallback is not None and is_passthrough_propagation_model(fallback.type):
        raise ChannelAuthorityConflictError(
            "environment.fallback_propagation cannot be a passthrough propagation model; "
            "declare a synthetic propagation model to back hybrid interfaces or FALLBACK_MODEL",
            details={"fallback_propagation": fallback.type},
        )
    for mount in topology.all_mounts():
        iface_prop = mount.spec.propagation
        if iface_prop is None:
            continue
        if is_passthrough_propagation_model(iface_prop.type):
            raise ChannelAuthorityConflictError(
                f"Radio Interface '{mount.node_id}/{mount.interface_id}' cannot override "
                "propagation with a passthrough model",
                details={
                    "interface": f"{mount.node_id}/{mount.interface_id}",
                    "propagation_model": iface_prop.type,
                },
            )
        if mount.spec.channel_mode is ChannelAuthorityMode.MEASURED_LOSS_TRACE:
            raise ChannelAuthorityConflictError(
                f"Radio Interface '{mount.node_id}/{mount.interface_id}' uses "
                "ChannelAuthorityMode MEASURED_LOSS_TRACE and cannot also set a per-interface "
                "synthetic propagation override; use environment.fallback_propagation for gap "
                "fallback instead",
                details={
                    "channel_mode": ChannelAuthorityMode.MEASURED_LOSS_TRACE.value,
                    "interface": f"{mount.node_id}/{mount.interface_id}",
                    "propagation_model": iface_prop.type,
                },
            )
    if loss_traces and not is_passthrough_propagation_model(propagation.type):
        raise ChannelAuthorityConflictError(
            f"Radio Interface(s) {labels(loss_traces)} use ChannelAuthorityMode "
            "MEASURED_LOSS_TRACE together with the synthetic propagation model "
            f"'{propagation.type}'; the measured trace must be the only loss authority on the "
            "link, so the environment propagation model must be passthrough",
            details={
                "channel_mode": ChannelAuthorityMode.MEASURED_LOSS_TRACE.value,
                "interfaces": [f"{m.node_id}/{m.interface_id}" for m in loss_traces],
                "propagation_model": propagation.type,
            },
        )

    for mount in measured_mounts:
        if mount.spec.channel_mode is not ChannelAuthorityMode.MEASURED_SINR_TRACE:
            continue
        sources = co_channel_interferers(topology, mount)
        if not sources:
            continue
        backing = [
            *covering(mount, DataAssetKind.LINK_LOSS_OR_SNR),
            *covering(mount, DataAssetKind.INTERFERENCE_PSD),
        ]
        has_reference = any(bound.asset.has_reference_signal_power_s for bound in backing)
        has_noise = any(bound.asset.has_noise_plus_interference for bound in backing)
        has_psd = any(bound.asset.has_full_psd for bound in backing)
        if not (has_reference and (has_noise or has_psd)):
            missing = [] if has_reference else ["has_reference_signal_power_s"]
            if not (has_noise or has_psd):
                missing.append("(has_noise_plus_interference or has_full_psd)")
            raise ChannelAuthorityConflictError(
                f"Radio Interface '{mount.node_id}/{mount.interface_id}' uses ChannelAuthorityMode "
                "MEASURED_SINR_TRACE under co-channel interference, but its bound asset lacks "
                + " and ".join(missing)
                + "; superposing ΔPSD on a measured trace (1/SINR_new = 1/SINR_old + ΔI/S) "
                "is undefined without them. Co-channel sources: " + ", ".join(sources),
                details={
                    "channel_mode": ChannelAuthorityMode.MEASURED_SINR_TRACE.value,
                    "interface": f"{mount.node_id}/{mount.interface_id}",
                    "co_channel_sources": list(sources),
                    "has_reference_signal_power_s": has_reference,
                    "has_noise_plus_interference": has_noise,
                    "has_full_psd": has_psd,
                },
            )

    receivers = [mount for mount in topology.all_mounts() if topology.is_receiver(mount)]

    def measured_by_an_asset(mount: MountedInterface) -> bool:
        return mount.spec.channel_mode is not ChannelAuthorityMode.PHYSICAL_MODEL and bool(
            covering(mount, DataAssetKind.LINK_LOSS_OR_SNR)
        )

    return ChannelEvidence(
        measured_receivers=sum(measured_by_an_asset(mount) for mount in receivers),
        physical_receivers=sum(
            mount.spec.channel_mode is ChannelAuthorityMode.PHYSICAL_MODEL for mount in receivers
        ),
        computed_receivers=sum(
            channel_traced(traced, mount) and not measured_by_an_asset(mount) for mount in receivers
        ),
    )


def check_trigger_policy(instance_id: str, trigger: TriggerPolicy | None) -> None:
    """Enforce the low-frequency whitelist on one ``CONTROL_POLICY`` binding's trigger.

    * ``periodic`` needs an ``interval_ms`` (the contract already bounds it to ``> 0``);
    * ``frame_boundary`` needs nothing further;
    * ``windowed_event`` needs a non-empty ``event_kind`` and a ``min_cooldown_ms`` — the cooldown
      is what bounds the trigger's rate, so an event trigger without one is a raw callback;
    * a ``CONTROL_POLICY`` binding must always state a trigger: no trigger means no declared
      decision point and must never degrade into an implicit per-tick callback;
    * an ``event_kind`` naming a raw per-packet callback is rejected whatever the trigger kind.

    Every violated rule is reported in one error.
    """
    if trigger is None:
        raise TriggerPolicyViolationError(
            f"control policy binding '{instance_id}' declares no TriggerPolicy; a "
            "CONTROL_POLICY binding must state an explicit low-frequency trigger (periodic, "
            "frame_boundary, or cooldown-guarded windowed_event)",
            details={"instance_id": instance_id, "trigger_kind": None},
        )

    kind = trigger.kind.value
    details: dict[str, Any] = {"instance_id": instance_id, "trigger_kind": kind}
    reasons: list[str] = []
    event_kind = (trigger.event_kind or "").strip()
    if event_kind:
        details["event_kind"] = trigger.event_kind

    if event_kind and is_raw_per_packet_trigger(event_kind):
        reasons.append(
            f"uses the raw per-packet trigger event '{trigger.event_kind}' (per-packet Python "
            "callbacks are forbidden on the control path; name a windowed event such as "
            "'jamming_detected' or 'sinr_window_below_threshold')"
        )
    if trigger.kind is TriggerKind.PERIODIC and trigger.interval_ms is None:
        reasons.append(
            "uses a periodic trigger without interval_ms (a positive interval is required)"
        )
    if trigger.kind is TriggerKind.WINDOWED_EVENT:
        if not event_kind:
            reasons.append("uses a windowed_event trigger without a non-empty event_kind")
        if trigger.min_cooldown_ms is None:
            reasons.append(
                "uses a windowed_event trigger without min_cooldown_ms (a positive cooldown is "
                "required to bound its rate)"
            )
    if reasons:
        raise TriggerPolicyViolationError(
            f"control policy binding '{instance_id} " + "; ".join(reasons), details=details
        )


def fallback_policies(spec: ScenarioSpec) -> tuple[str, ...]:
    """Label every data binding whose alignment policy fabricates or extrapolates values."""
    policies: list[str] = []
    for binding in spec.data_bindings:
        label = f"asset '{binding.asset_id}@{binding.asset_version}'"
        if binding.alignment.gap_policy in _FALLBACK_GAP_POLICIES:
            policies.append(f"{label} gap_policy={binding.alignment.gap_policy.value}")
        if binding.alignment.out_of_range_policy is OutOfRangePolicy.CLAMP_UNSCALED:
            policies.append(
                f"{label} out_of_range_policy={binding.alignment.out_of_range_policy.value}"
            )
    return tuple(sorted(policies))


def grade_confidence(
    evidence: ChannelEvidence,
    *,
    calibrated_irs: int,
    model_irs: int,
    fallback_policies: tuple[str, ...],
) -> ConfidenceLevel:
    """Return the minimum ``confidence_level`` across all inputs: the weakest link sets the grade.

    * ``EXTRAPOLATED_OR_FALLBACK`` — any binding may hold, model or clamp its way past a gap;
    * ``HYBRID_CALIBRATED`` — measured evidence is mixed with modelled evidence (a physical
      propagation receiver, a trace a channel tracer computed, a model-only Materialized IR) or
      comes through a plugin calibrated from measured assets;
    * ``MEASURED_REPLAY`` — every receiving interface adjudicates from a measured trace;
    * ``MODEL_ASSUMPTION`` — nothing measured contributes to the physics.
    """
    if fallback_policies:
        return ConfidenceLevel.EXTRAPOLATED_OR_FALLBACK
    if calibrated_irs > 0:
        return ConfidenceLevel.HYBRID_CALIBRATED
    measured = evidence.measured_receivers > 0
    modelled = evidence.physical_receivers > 0 or evidence.computed_receivers > 0 or model_irs > 0
    if measured:
        return ConfidenceLevel.HYBRID_CALIBRATED if modelled else ConfidenceLevel.MEASURED_REPLAY
    return ConfidenceLevel.MODEL_ASSUMPTION
