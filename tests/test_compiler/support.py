"""Builders and in-memory doubles shared by the Scenario Compiler seam tests.

Everything here is plain deterministic data or a recording test double: no wall-clock time, no
global RNG, no filesystem writes.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from wsim.contracts import (
    ApplyBoundary,
    BindingMap,
    BuildPlan,
    ChannelAuthorityMode,
    CollectedDataAsset,
    ControlExecutionMode,
    ControlKnobSpec,
    ControlScope,
    CpuArch,
    DataAlignmentPolicy,
    DataAssetKind,
    DataBindingEntry,
    DeterministicRng,
    DirtyGraphKind,
    EngineCapabilityManifest,
    EnvironmentSpec,
    ExperimentSpec,
    FaultSpec,
    GapPolicy,
    HeterogeneousNodeSpec,
    IdempotencyConflictError,
    JammerSpec,
    JobRecord,
    KnobTargetLevel,
    LinkRole,
    LogicalLinkSpec,
    MaterializedIrArtifact,
    MaterializedIrKind,
    MaterializedPlugin,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    OutOfRangePolicy,
    PluginBinding,
    PluginKind,
    PluginManifest,
    PresetRef,
    PrimitiveCategory,
    PrimitiveSchema,
    RadioInterfaceSpec,
    ResourceNotFoundError,
    RunManifest,
    ScenarioPreset,
    ScenarioSpec,
    StagePlacement,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
    WsimError,
    sha256_canonical,
)

N_NODES = 64
PRIMITIVE_VERSION = "1.0.0"
DURATION_S = 10.0

ACCESS_BAND = (2.4e9, 20e6)
BACKHAUL_BAND = (5.8e9, 40e6)

OBJECT_SCHEMA: dict[str, Any] = {"type": "object"}
CLOSED_OBJECT_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False}
PROPAGATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "exponent": {"type": "number", "minimum": 1.0, "maximum": 6.0},
        "reference_distance_m": {"type": "number", "exclusiveMinimum": 0},
    },
    "required": ["exponent"],
    "additionalProperties": False,
}
TRAFFIC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"rate_pps": {"type": "number", "exclusiveMinimum": 0}},
    "required": ["rate_pps"],
    "additionalProperties": False,
}

DEFAULT_OBSERVABLES: dict[str, dict[str, Any]] = {
    "interference_dbm": {"type": "number"},
    "queue_depth": {"type": "integer", "minimum": 0},
    "sinr_db": {"type": "number"},
}

# --------------------------------------------------------------------------
# EngineCapabilityManifest
# --------------------------------------------------------------------------


def _primitive(
    primitive_id: str,
    category: PrimitiveCategory,
    schema: dict[str, Any] | None = None,
    *,
    version: str = PRIMITIVE_VERSION,
) -> PrimitiveSchema:
    return PrimitiveSchema(
        primitive_id=primitive_id,
        category=category,
        version=version,
        params_json_schema=schema or OBJECT_SCHEMA,
    )


DEFAULT_PRIMITIVES: tuple[PrimitiveSchema, ...] = (
    _primitive("ant.isotropic.v1", PrimitiveCategory.ANTENNA),
    _primitive("fault.permanent.v1", PrimitiveCategory.FAULT),
    _primitive("jam.wideband.v1", PrimitiveCategory.JAMMER),
    _primitive("mac.tdma.v1", PrimitiveCategory.MAC, CLOSED_OBJECT_SCHEMA),
    _primitive("mac.tx_only.v1", PrimitiveCategory.MAC, CLOSED_OBJECT_SCHEMA),
    _primitive("mob.static.v1", PrimitiveCategory.MOBILITY),
    _primitive("prop.log_distance.v1", PrimitiveCategory.CHANNEL, PROPAGATION_SCHEMA),
    _primitive("prop.passthrough.v1", PrimitiveCategory.CHANNEL, CLOSED_OBJECT_SCHEMA),
    _primitive("traffic.cbr.v1", PrimitiveCategory.TRAFFIC, TRAFFIC_SCHEMA),
)


def _knob(
    knob_id: str, level: KnobTargetLevel, boundary: ApplyBoundary, *dirty: DirtyGraphKind
) -> ControlKnobSpec:
    return ControlKnobSpec(
        knob_id=knob_id,
        value_json_schema={"type": "number"},
        target_level=level,
        apply_boundary=boundary,
        dirty_graphs=dirty or (DirtyGraphKind.NONE,),
    )


TX_POWER_KNOB = "radio.tx_power_dbm"
CENTER_FREQ_KNOB = "radio.center_freq_hz"
NODE_SLEEP_KNOB = "node.sleep"
SUBNET_FRAME_KNOB = "subnet.frame_duration_s"
GLOBAL_INR_KNOB = "global.min_i_over_n_db"

DEFAULT_KNOBS: tuple[ControlKnobSpec, ...] = (
    _knob(
        TX_POWER_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_TX_BOUNDARY,
        DirtyGraphKind.INTERFERENCE_GRAPH,
    ),
    _knob(
        CENTER_FREQ_KNOB,
        KnobTargetLevel.INTERFACE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        DirtyGraphKind.INTERFERENCE_GRAPH,
        DirtyGraphKind.LOGICAL_GRAPH,
    ),
    _knob(
        NODE_SLEEP_KNOB,
        KnobTargetLevel.NODE,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        DirtyGraphKind.LOGICAL_GRAPH,
    ),
    _knob(
        SUBNET_FRAME_KNOB,
        KnobTargetLevel.SUBNET,
        ApplyBoundary.NEXT_FRAME_BOUNDARY,
        DirtyGraphKind.LOGICAL_GRAPH,
    ),
    _knob(
        GLOBAL_INR_KNOB,
        KnobTargetLevel.GLOBAL,
        ApplyBoundary.IMMEDIATE_WITH_CHUNK_SPLIT,
        DirtyGraphKind.INTERFERENCE_GRAPH,
    ),
)


def engine_manifest(
    *,
    api: str = "1.0.0",
    extra_primitives: Sequence[PrimitiveSchema] = (),
    extra_knobs: Sequence[ControlKnobSpec] = (),
    without: Iterable[str] = (),
) -> EngineCapabilityManifest:
    """Target engine: the default primitives/observables/knobs, optionally extended or pruned."""
    dropped = set(without)
    primitives = tuple(
        p for p in (*DEFAULT_PRIMITIVES, *extra_primitives) if p.primitive_id not in dropped
    )
    knobs = tuple(k for k in (*DEFAULT_KNOBS, *extra_knobs) if k.knob_id not in dropped)
    observables = {
        name: schema for name, schema in DEFAULT_OBSERVABLES.items() if name not in dropped
    }
    return EngineCapabilityManifest(
        engine_capability_api=api,
        ns3_baseline_id="ns3-3.43-wsim-test",
        cpu_arch=CpuArch.LINUX_ARM64,
        supported_ir_versions={kind: "1.0" for kind in MaterializedIrKind},
        primitives=primitives,
        observables=observables,
        knobs=knobs,
    )


def model(model_type: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=model_type, version=PRIMITIVE_VERSION, params=params)


# --------------------------------------------------------------------------
# ScenarioSpec
# --------------------------------------------------------------------------


def interface(
    interface_id: str,
    band: tuple[float, float] = ACCESS_BAND,
    *,
    tx_power_dbm: float = 20.0,
    stack: str = "mac.tdma.v1",
    channel_mode: ChannelAuthorityMode = ChannelAuthorityMode.PHYSICAL_MODEL,
    extra_stacks: Sequence[ModelSpecRef] = (),
) -> RadioInterfaceSpec:
    center_hz, bandwidth_hz = band
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=center_hz,
        bandwidth_hz=bandwidth_hz,
        tx_power_dbm=tx_power_dbm,
        antenna=model("ant.isotropic.v1"),
        protocol_stack=model(stack),
        channel_mode=channel_mode,
        extra_protocol_stacks=tuple(extra_stacks),
    )


def terminal_profile(
    *,
    tx_power_dbm: float = 18.0,
    channel_mode: ChannelAuthorityMode = ChannelAuthorityMode.PHYSICAL_MODEL,
) -> NodeProfile:
    return NodeProfile(
        profile_id="terminal",
        role=NodeRole.TERMINAL,
        mobility=model("mob.static.v1"),
        interfaces=(interface("rf0", tx_power_dbm=tx_power_dbm, channel_mode=channel_mode),),
    )


def relay_profile() -> NodeProfile:
    return NodeProfile(
        profile_id="relay",
        role=NodeRole.RELAY,
        mobility=model("mob.static.v1"),
        interfaces=(
            interface("rf0", tx_power_dbm=20.0),
            interface("rf1", BACKHAUL_BAND, tx_power_dbm=23.0),
        ),
    )


def gateway_profile() -> NodeProfile:
    return NodeProfile(
        profile_id="gateway",
        role=NodeRole.GATEWAY,
        mobility=model("mob.static.v1"),
        interfaces=(interface("rf0", BACKHAUL_BAND), interface("rf1", BACKHAUL_BAND)),
    )


def monitor_profile() -> NodeProfile:
    return NodeProfile(
        profile_id="monitor",
        role=NodeRole.PASSIVE_MONITOR,
        mobility=model("mob.static.v1"),
        interfaces=(interface("rf0", tx_power_dbm=0.0),),
    )


def jammer_profile(stack: str = "mac.tx_only.v1") -> NodeProfile:
    return NodeProfile(
        profile_id="jammer",
        role=NodeRole.JAMMER,
        mobility=model("mob.static.v1"),
        interfaces=(interface("rf0", (2.4e9, 60e6), tx_power_dbm=30.0, stack=stack),),
    )


def node(
    node_id: str,
    profile_id: str,
    *subnet_ids: str,
    position: tuple[float, float, float] = (0.0, 0.0, 1.5),
) -> HeterogeneousNodeSpec:
    return HeterogeneousNodeSpec(
        node_id=node_id,
        profile_id=profile_id,
        subnet_ids=subnet_ids,
        position_m=position,
    )


def link(
    link_id: str, src: str, src_interface: str, dst: str, dst_interface: str, role: LinkRole
) -> LogicalLinkSpec:
    return LogicalLinkSpec(
        link_id=link_id,
        src_node_id=src,
        src_interface_id=src_interface,
        dst_node_id=dst,
        dst_interface_id=dst_interface,
        link_role=role,
    )


TERMINALS = [f"t{index:02d}" for index in range(52)]
RELAYS = ["r0", "r1", "r2", "r3"]
GATEWAYS = ["g0", "g1"]
MONITORS = ["m0", "m1", "m2", "m3"]
JAMMERS = ["j0", "j1"]
# 52 access + 52 backup ring + 8 relay + 2 backbone + 13 monitor = 127 ≈ 2N logical links.
LINK_COUNT = 127
# 52*1 terminal + 4*2 relay + 2*2 gateway + 4 monitor + 2 jammer Radio Interfaces.
INTERFACE_COUNT = 70
SUBNETS = ("alpha", "bravo", "core", "red")


def physical_scenario(*, inherit_preset: bool = False) -> ScenarioSpec:
    """64 heterogeneous nodes across five roles, ~2N logical links, pure PHYSICAL_MODEL."""
    own_profiles: dict[str, NodeProfile] = {
        "gateway": gateway_profile(),
        "monitor": monitor_profile(),
        "jammer": jammer_profile(),
    }
    if inherit_preset:
        # ID-keyed override: the scenario replaces the preset's terminal profile wholesale.
        own_profiles["terminal"] = terminal_profile(tx_power_dbm=21.0)
    else:
        own_profiles["terminal"] = terminal_profile()
        own_profiles["relay"] = relay_profile()

    nodes: dict[str, HeterogeneousNodeSpec] = {}
    links: dict[str, LogicalLinkSpec] = {}
    for index, terminal in enumerate(TERMINALS):
        subnet = "alpha" if index % 2 == 0 else "bravo"
        nodes[terminal] = node(
            terminal,
            "terminal",
            subnet,
            position=(float(index % 8) * 120.0, float(index // 8) * 120.0, 1.5),
        )
    for relay in RELAYS:
        subnet = "alpha" if relay in ("r0", "r1") else "bravo"
        nodes[relay] = node(relay, "relay", subnet, "core", position=(600.0, 600.0, 25.0))
    for gateway in GATEWAYS:
        nodes[gateway] = node(gateway, "gateway", "core", position=(600.0, 1200.0, 30.0))
    for index, monitor in enumerate(MONITORS):
        nodes[monitor] = node(monitor, "monitor", "alpha" if index % 2 == 0 else "bravo")
    for jammer in JAMMERS:
        nodes[jammer] = node(jammer, "jammer", "red", position=(900.0, 900.0, 10.0))

    for index, terminal in enumerate(TERMINALS):
        access_relay = "r0" if index % 2 == 0 else "r2"
        links[f"access-{terminal}"] = link(
            f"access-{terminal}", terminal, "rf0", access_relay, "rf0", LinkRole.ACCESS
        )
        next_terminal = TERMINALS[(index + 1) % len(TERMINALS)]
        links[f"ring-{terminal}"] = link(
            f"ring-{terminal}", terminal, "rf0", next_terminal, "rf0", LinkRole.BACKUP
        )
    for relay in RELAYS:
        for gateway in GATEWAYS:
            links[f"relay-{relay}-{gateway}"] = link(
                f"relay-{relay}-{gateway}", relay, "rf1", gateway, "rf0", LinkRole.RELAY
            )
    links["backbone-g0-g1"] = link("backbone-g0-g1", "g0", "rf1", "g1", "rf1", LinkRole.BACKBONE)
    links["backbone-g1-g0"] = link("backbone-g1-g0", "g1", "rf1", "g0", "rf1", LinkRole.BACKBONE)
    for index in range(0, len(TERMINALS), 4):
        links[f"monitor-{index:02d}"] = link(
            f"monitor-{index:02d}",
            TERMINALS[index],
            "rf0",
            MONITORS[index // 4 % len(MONITORS)],
            "rf0",
            LinkRole.BACKUP,
        )

    flows = {
        f"flow-{index:02d}": TrafficFlowSpec(
            flow_id=f"flow-{index:02d}",
            src_node_id=TERMINALS[index],
            dst_node_id=TERMINALS[(index + 25) % len(TERMINALS)],
            model=model("traffic.cbr.v1", rate_pps=50.0),
            start_s=0.0,
            stop_s=DURATION_S,
        )
        for index in range(0, len(TERMINALS), 7)
    }
    return ScenarioSpec(
        scenario_id="heterogeneous-64",
        duration_s=DURATION_S,
        preset_refs=(PresetRef(preset_id=BACKBONE_PRESET_ID, version=BACKBONE_PRESET_VERSION),)
        if inherit_preset
        else (),
        environment=EnvironmentSpec(propagation=model("prop.log_distance.v1", exponent=3.0)),
        node_profiles=own_profiles,
        nodes=nodes,
        logical_links=links,
        traffic_flows=flows,
        jammers={
            "wideband-j0": JammerSpec(
                jammer_id="wideband-j0",
                node_id="j0",
                interface_id="rf0",
                waveform=model("jam.wideband.v1", duty_cycle=1.0),
            )
        },
        faults={
            "relay-r1-offline": FaultSpec(
                fault_id="relay-r1-offline",
                target_scope=ControlScope(node_ids=("r1",)),
                rule=model("fault.permanent.v1"),
            )
        },
    )


BACKBONE_PRESET_ID = "wsim.tdma-backbone"
BACKBONE_PRESET_VERSION = "1.0.0"


def backbone_preset() -> ScenarioPreset:
    return ScenarioPreset(
        preset_id=BACKBONE_PRESET_ID,
        version=BACKBONE_PRESET_VERSION,
        node_profiles={"relay": relay_profile(), "terminal": terminal_profile(tx_power_dbm=18.0)},
    )


# --------------------------------------------------------------------------
# Control Policy plugins
# --------------------------------------------------------------------------

SENSING_PLUGIN_ID = "spectrum.sensing"
POWER_PLUGIN_ID = "spectrum.power_control"
OCCUPANCY_TOPIC = "spectrum_occupancy"

PERIODIC_100_MS = TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0)
ALL_NODES = ControlScope(all_nodes=True)


def control_manifest(
    plugin_id: str,
    *,
    stage: str | None = None,
    placement: StagePlacement | None = None,
    version: str = "1.0.0",
    writes_knobs: Sequence[str] = (),
    reads_blackboard_topics: Sequence[str] = (),
    writes_blackboard_topics: Sequence[str] = (),
    engine_capability_api: str = ">=1.0.0,<2.0.0",
    requires_primitives: Sequence[str] = (),
    requires_observables: Sequence[str] = (),
    requires_knobs: Sequence[str] = (),
    config_schema: dict[str, Any] | None = None,
) -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version=version,
        kind=PluginKind.CONTROL_POLICY,
        entrypoint=f"{plugin_id.replace('.', '_')}:Policy",
        dependencies_lock_hash=f"lock-{plugin_id}-{version}",
        config_schema=config_schema or CLOSED_OBJECT_SCHEMA,
        engine_capability_api=engine_capability_api,
        requires_primitives=tuple(requires_primitives),
        requires_observables=tuple(requires_observables),
        requires_knobs=tuple(requires_knobs),
        execution_mode=ControlExecutionMode.CENTRALIZED,
        stage=placement
        if placement is not None
        else None
        if stage is None
        else StagePlacement(stage_name=stage),
        writes_knobs=tuple(writes_knobs),
        reads_blackboard_topics=tuple(reads_blackboard_topics),
        writes_blackboard_topics=tuple(writes_blackboard_topics),
    )


def sensing_manifest() -> PluginManifest:
    return control_manifest(
        SENSING_PLUGIN_ID,
        stage="sensing",
        writes_blackboard_topics=(OCCUPANCY_TOPIC,),
        requires_observables=("interference_dbm", "sinr_db"),
    )


def power_control_manifest() -> PluginManifest:
    return control_manifest(
        POWER_PLUGIN_ID,
        stage="spectrum_control",
        writes_knobs=(TX_POWER_KNOB,),
        reads_blackboard_topics=(OCCUPANCY_TOPIC,),
        requires_knobs=(TX_POWER_KNOB,),
    )


def control_binding(
    instance_id: str,
    plugin_id: str,
    *,
    scope: ControlScope = ALL_NODES,
    trigger: TriggerPolicy | None = PERIODIC_100_MS,
    params: Mapping[str, Any] | None = None,
    version: str = "1.0.0",
) -> PluginBinding:
    return PluginBinding(
        instance_id=instance_id,
        plugin_id=plugin_id,
        plugin_version=version,
        scope=scope,
        trigger=trigger,
        params=dict(params or {}),
    )


def with_bindings(spec: ScenarioSpec, *bindings: PluginBinding) -> ScenarioSpec:
    merged = {**spec.plugin_bindings, **{binding.instance_id: binding for binding in bindings}}
    return spec.model_copy(update={"plugin_bindings": merged})


def happy_plugins() -> dict[tuple[str, str], PluginManifest]:
    return {
        (SENSING_PLUGIN_ID, "1.0.0"): sensing_manifest(),
        (POWER_PLUGIN_ID, "1.0.0"): power_control_manifest(),
    }


def happy_scenario() -> ScenarioSpec:
    """The happy-path scenario: preset inheritance + sensing → spectrum_control handoff."""
    return with_bindings(
        physical_scenario(inherit_preset=True),
        control_binding("sensing", SENSING_PLUGIN_ID),
        control_binding("power_control", POWER_PLUGIN_ID),
    )


ANALYZER_PLUGIN_ID = "analyzer.delivery_stats"


def analyzer_manifest(
    plugin_id: str = ANALYZER_PLUGIN_ID, *, version: str = "1.0.0"
) -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version=version,
        kind=PluginKind.ANALYZER,
        entrypoint=f"{plugin_id.replace('.', '_')}:analyze",
        dependencies_lock_hash=f"lock-{plugin_id}-{version}",
        config_schema=CLOSED_OBJECT_SCHEMA,
    )


def analyzer_binding(
    instance_id: str = "reporter", plugin_id: str = ANALYZER_PLUGIN_ID
) -> PluginBinding:
    return control_binding(instance_id, plugin_id, scope=ControlScope(), trigger=None)


def compile_happy(**overrides: Any) -> BuildPlan:
    from wsim.compiler import compile_scenario

    arguments: dict[str, Any] = {
        "presets": {(BACKBONE_PRESET_ID, BACKBONE_PRESET_VERSION): backbone_preset()},
        "plugins": happy_plugins(),
    }
    arguments.update(overrides)
    return compile_scenario(happy_scenario(), engine_manifest(), **arguments)


# --------------------------------------------------------------------------
# Order-insensitive re-serialisation (determinism checks)
# --------------------------------------------------------------------------

SET_LIKE_FIELDS = frozenset(
    {
        "data_bindings",
        "extra_protocol_stacks",
        "interface_refs",
        "interfaces",
        "node_ids",
        "roles",
        "subnet_ids",
    }
)


def _shuffle(value: Any, rng: random.Random, field: str = "") -> Any:
    if isinstance(value, dict):
        items = [(key, _shuffle(item, rng, key)) for key, item in value.items()]
        rng.shuffle(items)
        return dict(items)
    if isinstance(value, list):
        elements = [_shuffle(item, rng, field) for item in value]
        if field in SET_LIKE_FIELDS:
            rng.shuffle(elements)
        return elements
    return value


def shuffled_copy(spec: ScenarioSpec, seed: int) -> ScenarioSpec:
    """Same scenario, re-serialised with shuffled mapping keys and set-like tuples."""
    rng = random.Random(seed)
    return ScenarioSpec.model_validate(_shuffle(spec.model_dump(mode="json"), rng))


# --------------------------------------------------------------------------
# Collected Data Assets
# --------------------------------------------------------------------------


def trace_asset(
    asset_id: str = "field-link-01",
    *,
    version: str = "1.0.0",
    kind: DataAssetKind = DataAssetKind.LINK_LOSS_OR_SNR,
    reference_power: bool = False,
    noise_plus_interference: bool = False,
    full_psd: bool = False,
) -> CollectedDataAsset:
    return CollectedDataAsset(
        asset_id=asset_id,
        version=version,
        kind=kind,
        uri=f"memory://assets/{asset_id}/{version}",
        sha256=sha256_canonical({"asset_id": asset_id, "version": version, "kind": kind.value}),
        has_reference_signal_power_s=reference_power,
        has_noise_plus_interference=noise_plus_interference,
        has_full_psd=full_psd,
    )


def trace_binding(
    asset: CollectedDataAsset,
    *,
    node_ids: Sequence[str] = (),
    interface_ids: Sequence[str] = (),
    gap_policy: GapPolicy = GapPolicy.FAIL_FAST,
    out_of_range_policy: OutOfRangePolicy = OutOfRangePolicy.FAIL_FAST,
) -> DataBindingEntry:
    return DataBindingEntry(
        asset_id=asset.asset_id,
        asset_version=asset.version,
        binding_map=BindingMap(
            raw_to_node_id={f"raw-node-{index}": value for index, value in enumerate(node_ids)},
            raw_to_interface_id={
                f"raw-if-{index}": value for index, value in enumerate(interface_ids)
            },
        ),
        alignment=DataAlignmentPolicy(
            gap_policy=gap_policy, out_of_range_policy=out_of_range_policy
        ),
    )


def link_replay_scenario(
    *,
    mode: ChannelAuthorityMode,
    propagation: ModelSpecRef,
    with_jammer: bool = False,
    with_interferer: bool = False,
    interferer_band: tuple[float, float] = ACCESS_BAND,
    **asset_flags: Any,
) -> tuple[ScenarioSpec, dict[tuple[str, str], CollectedDataAsset]]:
    """A measured link ``a → b`` on the access band, optionally under co-channel interference.

    ``with_jammer`` mounts a co-channel jammer on node ``red``; ``with_interferer`` adds a second
    independent physical-model link ``c → d`` whose transmitter listens on ``interferer_band``.
    """
    asset = trace_asset(**asset_flags)
    profiles: dict[str, NodeProfile] = {
        "measured": terminal_profile(channel_mode=mode).model_copy(
            update={"profile_id": "measured"}
        )
    }
    nodes = {"a": node("a", "measured"), "b": node("b", "measured")}
    links = {"ab": link("ab", "a", "rf0", "b", "rf0", LinkRole.ACCESS)}
    jammers: dict[str, JammerSpec] = {}
    if with_interferer:
        profiles["interferer"] = NodeProfile(
            profile_id="interferer",
            role=NodeRole.TERMINAL,
            mobility=model("mob.static.v1"),
            interfaces=(interface("rf0", interferer_band),),
        )
        nodes["c"] = node("c", "interferer")
        nodes["d"] = node("d", "interferer")
        links["cd"] = link("cd", "c", "rf0", "d", "rf0", LinkRole.ACCESS)
    if with_jammer:
        profiles["jammer"] = jammer_profile()
        nodes["red"] = node("red", "jammer", "red")
        jammers["red-wideband"] = JammerSpec(
            jammer_id="red-wideband",
            node_id="red",
            interface_id="rf0",
            waveform=model("jam.wideband.v1", duty_cycle=1.0),
        )
    spec = ScenarioSpec(
        scenario_id="link-replay",
        duration_s=DURATION_S,
        environment=EnvironmentSpec(propagation=propagation),
        node_profiles=profiles,
        nodes=nodes,
        logical_links=links,
        jammers=jammers,
        data_bindings=(trace_binding(asset, node_ids=("a", "b"), interface_ids=("rf0",)),),
    )
    return spec, {(asset.asset_id, asset.version): asset}


PASSTHROUGH = model("prop.passthrough.v1")
SYNTHETIC = model("prop.log_distance.v1", exponent=3.0)


# --------------------------------------------------------------------------
# In-memory doubles for injected protocols
# --------------------------------------------------------------------------


class MemoryStore:
    """ArtifactStore double: only the read paths the compiler may use, plus plan persistence."""

    def __init__(
        self,
        *,
        presets: Mapping[tuple[str, str], ScenarioPreset] | None = None,
        plugins: Mapping[tuple[str, str], PluginManifest] | None = None,
        assets: Mapping[tuple[str, str], CollectedDataAsset] | None = None,
    ) -> None:
        self.presets = dict(presets or {})
        self.plugins = dict(plugins or {})
        self.assets = dict(assets or {})
        self.saved_build_plans: list[BuildPlan] = []
        self.verified_assets: list[tuple[str, str]] = []
        self.calls: list[str] = []
        self.corrupt_assets: set[str] = set()
        self.rejects_duplicate_plans = False
        self.missing_plan_is_none = False

    def _unexpected(self, name: str) -> AssertionError:
        return AssertionError(f"compile_scenario must not call ArtifactStore.{name}")

    def put_bytes(self, category: str, data: bytes, suffix: str = ".bin") -> tuple[str, str]:
        raise self._unexpected("put_bytes")

    def verify_file_sha256(self, uri: str, expected_sha256: str) -> Path:
        self.calls.append("verify_file_sha256")
        self.verified_assets.append((uri, expected_sha256))
        if any(uri.startswith(corrupt) for corrupt in self.corrupt_assets):
            raise FileNotFoundError(f"asset content missing for {uri}")
        return Path(uri)

    def register_asset(self, asset: CollectedDataAsset) -> None:
        raise self._unexpected("register_asset")

    def get_asset(self, asset_id: str, version: str) -> CollectedDataAsset:
        self.calls.append("get_asset")
        return self._require(self.assets, (asset_id, version), "asset")

    def register_preset(self, preset: ScenarioPreset) -> str:
        raise self._unexpected("register_preset")

    def get_preset(self, preset_id: str, version: str) -> ScenarioPreset:
        self.calls.append("get_preset")
        return self._require(self.presets, (preset_id, version), "preset")

    def list_presets(self) -> list[tuple[str, str, str]]:
        raise self._unexpected("list_presets")

    def register_plugin(self, manifest: PluginManifest) -> str:
        raise self._unexpected("register_plugin")

    def get_plugin(self, plugin_id: str, version: str) -> PluginManifest:
        self.calls.append("get_plugin")
        return self._require(self.plugins, (plugin_id, version), "plugin")

    def get_cached_ir(self, cache_key_sha256: str) -> MaterializedIrArtifact | None:
        raise self._unexpected("get_cached_ir")

    def put_cached_ir(
        self,
        artifact: MaterializedIrArtifact,
        plugin_id: str,
        plugin_version: str,
        hardware_profile_tag: str,
    ) -> None:
        raise self._unexpected("put_cached_ir")

    def save_build_plan(self, plan: BuildPlan) -> None:
        self.calls.append("save_build_plan")
        if self.rejects_duplicate_plans and any(
            saved.build_plan_digest == plan.build_plan_digest for saved in self.saved_build_plans
        ):
            raise IdempotencyConflictError(
                f"build plan '{plan.build_plan_digest}' is already stored"
            )
        self.saved_build_plans.append(plan)

    def get_build_plan(self, build_plan_digest: str) -> BuildPlan:
        """Return the stored plan, raising for a miss (or returning None when configured to)."""
        self.calls.append("get_build_plan")
        for saved in self.saved_build_plans:
            if saved.build_plan_digest == build_plan_digest:
                return saved
        if self.missing_plan_is_none:
            return None  # type: ignore[return-value]  # deliberately non-conforming store
        raise ResourceNotFoundError(
            f"build plan '{build_plan_digest}' is not stored",
            details={"build_plan_digest": build_plan_digest},
        )

    def save_experiment(self, spec: ExperimentSpec, status: str) -> None:
        raise self._unexpected("save_experiment")

    def update_experiment_status(self, experiment_id: str, status: str) -> None:
        raise self._unexpected("update_experiment_status")

    def save_run_manifest(self, manifest: RunManifest) -> None:
        raise self._unexpected("save_run_manifest")

    def get_run_manifest(self, run_id: str) -> RunManifest:
        raise self._unexpected("get_run_manifest")

    def list_runs(self, experiment_id: str | None = None) -> list[RunManifest]:
        raise self._unexpected("list_runs")

    def save_job(self, job: JobRecord) -> None:
        raise self._unexpected("save_job")

    def get_job(self, job_id: str) -> JobRecord:
        raise self._unexpected("get_job")

    def get_job_by_idempotency_key(self, idempotency_key: str) -> JobRecord | None:
        raise self._unexpected("get_job_by_idempotency_key")

    @staticmethod
    def _require[V](table: Mapping[tuple[str, str], V], key: tuple[str, str], kind: str) -> V:
        """Look up a registered resource the way the authoritative store does (404 when absent)."""
        try:
            return table[key]
        except KeyError:
            raise ResourceNotFoundError(
                f"{kind} '{key[0]}@{key[1]}' is not registered",
                details={f"{kind}_id": key[0], "version": key[1]},
            ) from None


@dataclass(frozen=True)
class MaterializationCall:
    plugin_id: str
    plugin_version: str
    params_sha256: str
    upstream_asset_ids: tuple[str, ...]
    seed: int
    hardware_profile_tag: str
    no_cache: bool


class RecordingMaterializer:
    """Materializer double: content-addresses every invocation, never touches disk.

    ``cache_hit`` and ``uri_scheme`` vary the call-local facts a real cache would change between
    runs; ``salt`` changes the artifact content itself.
    """

    def __init__(
        self,
        *,
        cache_hit: bool = False,
        uri_scheme: str = "memory",
        salt: str = "",
    ) -> None:
        self.calls: list[MaterializationCall] = []
        self._cache_hit = cache_hit
        self._uri_scheme = uri_scheme
        self._salt = salt

    def resolve_or_materialize(
        self,
        plugin: MaterializedPlugin,
        manifest: PluginManifest,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        seed: int,
        hardware_profile_tag: str = "cpu-generic",
        no_cache: bool = False,
    ) -> MaterializedIrArtifact:
        params_sha256 = sha256_canonical(params)
        self.calls.append(
            MaterializationCall(
                plugin_id=manifest.plugin_id,
                plugin_version=manifest.version,
                params_sha256=params_sha256,
                upstream_asset_ids=tuple(sorted(upstream_assets)),
                seed=seed,
                hardware_profile_tag=hardware_profile_tag,
                no_cache=no_cache,
            )
        )
        cache_key = sha256_canonical(
            {
                "params": params_sha256,
                "plugin_id": manifest.plugin_id,
                "plugin_version": manifest.version,
                "seed": seed,
                "upstream": sorted(upstream_assets),
                "salt": self._salt,
            }
        )
        kind = manifest.produces_ir_kind or MaterializedIrKind.ANTENNA_GAIN_GRID
        return MaterializedIrArtifact(
            ir_id=f"{kind.value}:{cache_key[:16]}",
            kind=kind,
            ir_schema_version="1.0",
            cache_key_sha256=cache_key,
            artifact_sha256=sha256_canonical({"cache_key": cache_key, "kind": kind.value}),
            uri=f"{self._uri_scheme}://ir/{cache_key}",
            cache_hit=self._cache_hit,
        )


class GridMaterializedPlugin:
    """MaterializedPlugin double: a pure function returning a placeholder artifact path."""

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        return MaterializedIrKind.ANTENNA_GAIN_GRID, out_dir / "antenna_gain_grid.parquet", "1.0"


def materialized_manifest(
    plugin_id: str = "ant.custom_beam",
    *,
    version: str = "1.0.0",
    kind: MaterializedIrKind = MaterializedIrKind.ANTENNA_GAIN_GRID,
    config_schema: dict[str, Any] | None = None,
) -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version=version,
        kind=PluginKind.MATERIALIZED_MODEL,
        entrypoint=f"{plugin_id.replace('.', '_')}:materialize",
        dependencies_lock_hash=f"lock-{plugin_id}-{version}",
        config_schema=config_schema or CLOSED_OBJECT_SCHEMA,
        produces_ir_kind=kind,
    )


def assert_error[E: WsimError](
    exc_info: pytest.ExceptionInfo[E], error_code: str, http_status: int
) -> E:
    """Assert the stable machine error code and HTTP status of a raised domain error."""
    assert exc_info.value.error_code == error_code
    assert exc_info.value.http_status == http_status
    return exc_info.value
