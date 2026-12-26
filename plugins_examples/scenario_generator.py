r"""``ScenarioGeneratorPlugin`` example: a heterogeneous two-tier network of 64 or more nodes.

One ``generate(params, rng) -> ScenarioSpec`` call lays out a complete scenario that the reference
engine runs as it is::

                     bravo terminals (CSMA, backhaul band)
                           |
                     gateways  o===o                 (core subnet)
                    /          |
               relays  (TDMA access side + CSMA backhaul side)
              /    |    \         …  one cluster per relay
     alpha terminals, 8 on a 60 m ring around their relay

With the defaults that is 4 relays + 32 alpha terminals + 2 gateways + 24 bravo terminals + 2
passive monitors = 64 nodes of five roles over two Radio Interface bands, joined by 124
``Logical Links`` — about ``2N``. Every position is the deterministic layout plus a small jitter
drawn from the injected ``DeterministicRng``, node by node in a fixed order — so the same
parameters and seed give the same ``ScenarioSpec`` on every host, and adding a node never moves
another one.

Nothing here depends on how the engine is implemented: the generator only assembles
``Engine Primitive`` references and ``Plugin Binding`` instances. ``control="marl_power"`` binds
the reference per-target
power policy, and ``directional_backhaul=True`` gives each relay's backhaul Radio Interface a
directional antenna aimed at the gateways — an antenna the
:mod:`plugins_examples.patch_antenna` plugin can supply through a binding of its own.
"""

from __future__ import annotations

import math
from typing import Any

from wsim.contracts import (
    ControlScope,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    InterferencePruningPolicy,
    JammerSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PluginBinding,
    PluginKind,
    PluginManifest,
    RadioInterfaceSpec,
    ScenarioSpec,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
    sha256_canonical,
)

#: ``plugin_id`` of the example, for the manifest and the plugin registry.
MESH_GENERATOR = "plugins_examples.mesh_scenario_generator"
#: ``plugin_id`` of the reference per-target power policy, bound by ``control="marl_power"``.
MARL_POWER = "plugins_examples.per_target_marl_power"

ACCESS_BAND = (2.4e9, 20e6)
BACKHAUL_BAND = (5.8e9, 40e6)
#: Access-side TDMA: one TX slot per Radio Interface, so a cluster is collision-free.
ACCESS_TDMA = {"frame_duration_s": 0.05, "slots_per_frame": 40}
BACKHAUL_CSMA = {"contention_window_slots": 31}
PRIMITIVE_VERSION = "1.0.0"
#: Distance of the relays from the centre, where the gateways and (optionally) a jammer sit.
RELAY_RING_RADIUS_M = 64.0

CONFIG_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "scenario_id": {"type": "string", "minLength": 1},
        "clusters": {"type": "integer", "minimum": 1},
        "terminals_per_cluster": {"type": "integer", "minimum": 1},
        "bravo_terminals": {"type": "integer", "minimum": 0},
        "gateways": {"type": "integer", "minimum": 1},
        "monitors": {"type": "integer", "minimum": 0},
        "duration_s": {"type": "number", "exclusiveMinimum": 0},
        "base_seed": {"type": "integer", "minimum": 0},
        "position_jitter_m": {"type": "number", "minimum": 0, "maximum": 5},
        "with_jammer": {"type": "boolean"},
        "jammer_start_s": {"type": "number", "minimum": 0},
        "directional_backhaul": {"type": "boolean"},
        "control": {"enum": ["none", "marl_power"]},
    },
}

DEFAULTS: dict[str, Any] = {
    "scenario_id": "mesh-64",
    "clusters": 4,
    "terminals_per_cluster": 8,
    "bravo_terminals": 24,
    "gateways": 2,
    "monitors": 2,
    "duration_s": 2.0,
    "base_seed": 42,
    "position_jitter_m": 2.0,
    "with_jammer": False,
    "jammer_start_s": 0.0,
    "directional_backhaul": False,
    "control": "none",
}


def _model(model_type: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=model_type, version=PRIMITIVE_VERSION, params=params)


def _interface(
    interface_id: str,
    band: tuple[float, float],
    *,
    tx_power_dbm: float,
    stack: str,
    stack_params: dict[str, Any],
    antenna: str = "ant.isotropic.v1",
    antenna_params: dict[str, Any] | None = None,
) -> RadioInterfaceSpec:
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=band[0],
        bandwidth_hz=band[1],
        tx_power_dbm=tx_power_dbm,
        antenna=_model(antenna, **(antenna_params or {})),
        protocol_stack=_model(stack, **stack_params),
    )


def _access_interface(tx_power_dbm: float = 20.0) -> RadioInterfaceSpec:
    return _interface(
        "rf0",
        ACCESS_BAND,
        tx_power_dbm=tx_power_dbm,
        stack="mac.tdma.v1",
        stack_params=dict(ACCESS_TDMA),
    )


def _backhaul_interface(
    interface_id: str = "rf0", tx_power_dbm: float = 30.0
) -> RadioInterfaceSpec:
    return _interface(
        interface_id,
        BACKHAUL_BAND,
        tx_power_dbm=tx_power_dbm,
        stack="mac.csma.v1",
        stack_params=dict(BACKHAUL_CSMA),
    )


def _profile(profile_id: str, role: NodeRole, *interfaces: RadioInterfaceSpec) -> NodeProfile:
    return NodeProfile(
        profile_id=profile_id, role=role, mobility=_model("mob.static.v1"), interfaces=interfaces
    )


def mesh_profiles() -> dict[str, NodeProfile]:
    """The Node Profiles of the mesh: alpha terminal, relay, gateway, bravo terminal, monitor."""
    return {
        "mesh-alpha-terminal": _profile(
            "mesh-alpha-terminal", NodeRole.TERMINAL, _access_interface()
        ),
        "mesh-relay": _profile(
            "mesh-relay",
            NodeRole.RELAY,
            _access_interface(tx_power_dbm=22.0),
            _backhaul_interface("rf1"),
        ),
        "mesh-gateway": _profile("mesh-gateway", NodeRole.GATEWAY, _backhaul_interface()),
        "mesh-bravo-terminal": _profile(
            "mesh-bravo-terminal", NodeRole.TERMINAL, _backhaul_interface(tx_power_dbm=20.0)
        ),
        "mesh-monitor": _profile(
            "mesh-monitor", NodeRole.PASSIVE_MONITOR, _access_interface(tx_power_dbm=0.0)
        ),
    }


def jammer_profile() -> NodeProfile:
    """A barrage jammer on the access band, mounting the transmit-only MAC a jammer must."""
    return _profile(
        "mesh-jammer",
        NodeRole.JAMMER,
        _interface("rf0", ACCESS_BAND, tx_power_dbm=30.0, stack="mac.tx_only.v1", stack_params={}),
    )


class MeshScenarioGenerator:
    """``generate(params, rng) -> ScenarioSpec``: the reference ≥ 64-node scenario generator."""

    def generate(self, params: dict[str, Any], rng: Any) -> ScenarioSpec:
        settings = {name: params.get(name, default) for name, default in DEFAULTS.items()}
        clusters, per_cluster = int(settings["clusters"]), int(settings["terminals_per_cluster"])
        gateways, jitter = int(settings["gateways"]), float(settings["position_jitter_m"])
        duration_s = float(settings["duration_s"])
        nodes: dict[str, HeterogeneousNodeSpec] = {}
        links: dict[str, LogicalLinkSpec] = {}

        def place(
            node_id: str, profile_id: str, x: float, y: float, z: float, *subnets: str
        ) -> None:
            if jitter:  # a private draw per node, in the fixed order nodes are created
                x, y = x + rng.uniform(-jitter, jitter), y + rng.uniform(-jitter, jitter)
            nodes[node_id] = HeterogeneousNodeSpec(
                node_id=node_id, profile_id=profile_id, subnet_ids=subnets, position_m=(x, y, z)
            )

        def link(
            name: str, src: str, src_interface: str, dst: str, dst_interface: str, role: LinkRole
        ) -> None:
            links[name] = LogicalLinkSpec(
                link_id=name,
                src_node_id=src,
                src_interface_id=src_interface,
                dst_node_id=dst,
                dst_interface_id=dst_interface,
                link_role=role,
            )

        # Gateways sit on a short line through the centre; relays on a ring around it.
        gateway_ids = [f"g{index}" for index in range(gateways)]
        gateway_y = {
            gateway_id: 16.0 * (index - (gateways - 1) / 2.0)
            for index, gateway_id in enumerate(gateway_ids)
        }
        for gateway_id, y in gateway_y.items():
            place(gateway_id, "mesh-gateway", 0.0, y, 30.0, "core")

        relay_ids = [f"r{index}" for index in range(clusters)]
        relay_xy: dict[str, tuple[float, float]] = {}
        for index, relay_id in enumerate(relay_ids):
            angle = 2.0 * math.pi * index / clusters
            relay_xy[relay_id] = (
                RELAY_RING_RADIUS_M * math.cos(angle),
                RELAY_RING_RADIUS_M * math.sin(angle),
            )
            place(relay_id, "mesh-relay", *relay_xy[relay_id], 25.0, "alpha", "core")

        # Alpha terminals: a ring around each relay, linked to it and to their ring neighbour.
        # Up to ten clusters of ten terminals, a terminal is ``a{cluster}{index}``: ``a10`` is the
        # first terminal of the second cluster. Beyond that the two numbers would run together —
        # ``a115`` would be the sixteenth terminal of the first cluster and the sixth of the
        # eleventh — so an underscore keeps them apart: ``a13_7``.
        separator = "_" if clusters > 10 or per_cluster > 10 else ""
        alpha_sources: list[str] = []
        for cluster, relay_id in enumerate(relay_ids):
            center_x, center_y = relay_xy[relay_id]
            ring = [f"a{cluster}{separator}{index}" for index in range(per_cluster)]
            alpha_sources.append(ring[0])
            for index, terminal in enumerate(ring):
                angle = 2.0 * math.pi * index / per_cluster
                place(
                    terminal,
                    "mesh-alpha-terminal",
                    center_x + 60.0 * math.cos(angle),
                    center_y + 60.0 * math.sin(angle),
                    1.5,
                    "alpha",
                )
                link(f"{terminal}-up", terminal, "rf0", relay_id, "rf0", LinkRole.ACCESS)
                if per_cluster > 1:  # a terminal alone on its ring is not its own backup
                    link(
                        f"{terminal}-ring",
                        terminal,
                        "rf0",
                        ring[(index + 1) % per_cluster],
                        "rf0",
                        LinkRole.BACKUP,
                    )

        # Bravo terminals: rings around the gateways, one link each.
        bravo = [f"b{index:02d}" for index in range(int(settings["bravo_terminals"]))]
        per_gateway = math.ceil(len(bravo) / gateways)
        for index, terminal in enumerate(bravo):
            gateway_id = gateway_ids[index % gateways]
            angle = 2.0 * math.pi * (index // gateways) / max(per_gateway, 1)
            place(
                terminal,
                "mesh-bravo-terminal",
                70.0 * math.cos(angle),
                gateway_y[gateway_id] + 70.0 * math.sin(angle),
                1.5,
                "bravo",
            )
            link(f"{gateway_id}-{terminal}", gateway_id, "rf0", terminal, "rf0", LinkRole.ACCESS)
            neighbour = _ring_neighbour(index, bravo, gateways)
            if neighbour != index:  # the only terminal behind its gateway has no ring neighbour
                link(
                    f"{terminal}-ring",
                    terminal,
                    "rf0",
                    bravo[neighbour],
                    "rf0",
                    LinkRole.BACKUP,
                )

        # Backhaul: every relay reaches every gateway; the gateways form a backbone.
        for relay_id in relay_ids:
            for gateway_id in gateway_ids:
                link(f"{relay_id}-{gateway_id}", relay_id, "rf1", gateway_id, "rf0", LinkRole.RELAY)
        for lower, upper in zip(gateway_ids, gateway_ids[1:], strict=False):
            link(f"{lower}-{upper}", lower, "rf0", upper, "rf0", LinkRole.BACKBONE)
            link(f"{upper}-{lower}", upper, "rf0", lower, "rf0", LinkRole.BACKBONE)

        # Passive monitors only listen: a few alpha terminals name them as a backup link.
        monitors = [f"m{index}" for index in range(int(settings["monitors"]))]
        for index, monitor in enumerate(monitors):
            spread = 150.0 * index / max(len(monitors) - 1, 1) if len(monitors) > 1 else 0.0
            place(monitor, "mesh-monitor", -75.0 + spread, -45.0, 10.0, "alpha")
        for monitor, terminal in zip(monitors, alpha_sources, strict=False):
            link(f"{terminal}-{monitor}", terminal, "rf0", monitor, "rf0", LinkRole.BACKUP)

        profiles = mesh_profiles()
        if settings["directional_backhaul"]:
            # One profile per relay: a directional backhaul antenna needs its own boresight.
            for relay_id, (x, y) in relay_xy.items():
                pointing = math.degrees(math.atan2(-y, -x)) % 360.0  # towards the gateways
                profiles[f"mesh-relay-{relay_id}"] = _profile(
                    f"mesh-relay-{relay_id}",
                    NodeRole.RELAY,
                    _access_interface(tx_power_dbm=22.0),
                    _interface(
                        "rf1",
                        BACKHAUL_BAND,
                        tx_power_dbm=30.0,
                        stack="mac.csma.v1",
                        stack_params=dict(BACKHAUL_CSMA),
                        antenna="ant.directional.v1",
                        antenna_params={"pointing_az_deg": pointing},
                    ),
                )
                nodes[relay_id] = nodes[relay_id].model_copy(
                    update={"profile_id": f"mesh-relay-{relay_id}"}
                )
            del profiles["mesh-relay"]

        jammers: dict[str, JammerSpec] = {}
        if settings["with_jammer"]:
            profiles["mesh-jammer"] = jammer_profile()
            place("jammer", "mesh-jammer", 0.0, 0.0, 10.0, "red")
            jammers["mesh-jammer"] = JammerSpec(
                jammer_id="mesh-jammer",
                node_id="jammer",
                interface_id="rf0",
                waveform=_model("jammer.barrage.v1"),
                start_s=float(settings["jammer_start_s"]),
            )

        destinations = _destinations(bravo, len(alpha_sources))
        pairs = list(zip(alpha_sources, destinations, strict=True)) if destinations else []
        flows = {
            f"f{index}": TrafficFlowSpec(
                flow_id=f"f{index}",
                src_node_id=source,
                dst_node_id=destination,
                model=_model("traffic.cbr.v1", rate_pps=10.0),
                start_s=0.0,
                stop_s=duration_s,
            )
            for index, (source, destination) in enumerate(pairs)
        }
        bindings: dict[str, PluginBinding] = {}
        if settings["control"] == "marl_power":
            bindings["marl-power"] = PluginBinding(
                instance_id="marl-power",
                plugin_id=MARL_POWER,
                plugin_version="1.0.0",
                scope=ControlScope(subnet_ids=("alpha",)),
                trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=200.0),
                params={},
            )
        return ScenarioSpec(
            scenario_id=str(settings["scenario_id"]),
            duration_s=duration_s,
            environment=EnvironmentSpec(propagation=_model("prop.log_distance.v1", exponent=3.0)),
            node_profiles=profiles,
            nodes=nodes,
            logical_links=links,
            traffic_flows=flows,
            jammers=jammers,
            interference_pruning=InterferencePruningPolicy(),
            plugin_bindings=bindings,
            base_seed=int(settings["base_seed"]),
        )


def _ring_neighbour(index: int, bravo: list[str], gateways: int) -> int:
    """The next bravo terminal served by the same gateway as ``bravo[index]`` (wrapping around)."""
    ring = [position for position in range(len(bravo)) if position % gateways == index % gateways]
    return ring[(ring.index(index) + 1) % len(ring)]


def _destinations(bravo: list[str], count: int) -> list[str]:
    """``count`` bravo destinations spread over the gateways (repeated when there are fewer)."""
    if not bravo:
        return []
    return [bravo[(7 * index) % len(bravo)] for index in range(count)]


def mesh_generator_manifest() -> PluginManifest:
    """The ``PluginManifest`` under which the generator is registered."""
    return PluginManifest(
        plugin_id=MESH_GENERATOR,
        version="1.0.0",
        kind=PluginKind.SCENARIO_GENERATOR,
        entrypoint="plugins_examples.scenario_generator:MeshScenarioGenerator",
        config_schema=CONFIG_SCHEMA,
        dependencies_lock_hash=sha256_canonical({"requirements": []}),
    )


__all__ = [
    "ACCESS_BAND",
    "ACCESS_TDMA",
    "BACKHAUL_BAND",
    "BACKHAUL_CSMA",
    "CONFIG_SCHEMA",
    "DEFAULTS",
    "MESH_GENERATOR",
    "MeshScenarioGenerator",
    "jammer_profile",
    "mesh_generator_manifest",
    "mesh_profiles",
]
