"""Read-only index over an expanded ``ScenarioSpec``: nodes, mounted Radio Interfaces, subnets."""

from __future__ import annotations

from dataclasses import dataclass

from wsim.compiler._target_ids import interface_target_id
from wsim.contracts.enums import NodeRole
from wsim.contracts.errors import SemanticValidationError
from wsim.contracts.models import NodeProfile, RadioInterfaceSpec, ScenarioSpec


@dataclass(frozen=True)
class Band:
    """Occupied spectrum ``[low_hz, high_hz]`` of a Radio Interface."""

    low_hz: float
    high_hz: float

    def overlaps(self, other: Band) -> bool:
        """True when the bands share positive bandwidth (merely touching edges do not overlap)."""
        return self.low_hz < other.high_hz and other.low_hz < self.high_hz


@dataclass(frozen=True)
class MountedInterface:
    """A Radio Interface instantiated on a scenario node through its Node Profile."""

    node_id: str
    interface_id: str
    spec: RadioInterfaceSpec

    @property
    def target_id(self) -> str:
        return interface_target_id(self.node_id, self.interface_id)

    @property
    def band(self) -> Band:
        half = self.spec.bandwidth_hz / 2.0
        return Band(self.spec.band_center_hz - half, self.spec.band_center_hz + half)


class ScenarioTopology:
    """Indexed view of a scenario; tolerant of dangling references so validators can report them."""

    def __init__(self, spec: ScenarioSpec) -> None:
        self._spec = spec
        mounts: dict[str, list[MountedInterface]] = {}
        for node_id, node in spec.nodes.items():
            profile = spec.node_profiles.get(node.profile_id)
            if profile is not None:
                mounts[node_id] = [
                    MountedInterface(node_id, interface.interface_id, interface)
                    for interface in profile.interfaces
                ]
        self._mounts = {
            node_id: tuple(sorted(entries, key=lambda mount: mount.interface_id))
            for node_id, entries in sorted(mounts.items())
        }
        self._receivers = frozenset(
            (link.dst_node_id, link.dst_interface_id) for link in spec.logical_links.values()
        )

    @property
    def spec(self) -> ScenarioSpec:
        return self._spec

    @property
    def node_ids(self) -> tuple[str, ...]:
        return tuple(self._spec.nodes)

    def profile_of(self, node_id: str) -> NodeProfile | None:
        node = self._spec.nodes.get(node_id)
        if node is None:
            return None
        return self._spec.node_profiles.get(node.profile_id)

    def mounts_of(self, node_id: str) -> tuple[MountedInterface, ...]:
        return self._mounts.get(node_id, ())

    def mount(self, node_id: str, interface_id: str) -> MountedInterface | None:
        return next(
            (mount for mount in self.mounts_of(node_id) if mount.interface_id == interface_id),
            None,
        )

    def all_mounts(self) -> tuple[MountedInterface, ...]:
        return tuple(mount for node_id in self.node_ids for mount in self.mounts_of(node_id))

    def is_receiver(self, mount: MountedInterface) -> bool:
        """True when at least one logical link delivers into this Radio Interface."""
        return (mount.node_id, mount.interface_id) in self._receivers

    def subnet_ids(self) -> tuple[str, ...]:
        return tuple(sorted({s for node in self._spec.nodes.values() for s in node.subnet_ids}))

    def nodes_in_subnet(self, subnet_id: str) -> tuple[str, ...]:
        return tuple(
            node_id
            for node_id in self.node_ids
            if subnet_id in self._spec.nodes[node_id].subnet_ids
        )

    def nodes_with_role(self, role: NodeRole) -> tuple[str, ...]:
        profiles = [self.profile_of(node_id) for node_id in self.node_ids]
        return tuple(
            node_id
            for node_id, profile in zip(self.node_ids, profiles, strict=True)
            if profile is not None and profile.role is role
        )


def require_node(topology: ScenarioTopology, node_id: str, what: str) -> None:
    if node_id not in topology.spec.nodes:
        raise SemanticValidationError(
            f"{what} references unknown node '{node_id}'", details={"node_id": node_id}
        )


def require_interface(
    topology: ScenarioTopology, node_id: str, interface_id: str, what: str
) -> None:
    require_node(topology, node_id, what)
    if topology.mount(node_id, interface_id) is None:
        raise SemanticValidationError(
            f"{what} references unknown Radio Interface '{node_id}/{interface_id}'",
            details={"node_id": node_id, "interface_id": interface_id},
        )
