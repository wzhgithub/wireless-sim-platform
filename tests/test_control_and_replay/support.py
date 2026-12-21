"""Builders, plugin doubles and readers for the control bridge / GPU pool / replay tests.

Everything here is plain deterministic data: no wall-clock time, no global RNG (the plugins that
deliberately misbehave say so in their name). Scenarios are compiled through the real
``wsim.compiler.compile_scenario`` (Seam S1) and executed through ``wsim.runtime.run_simulation``
(Seam S2) on the reference engine.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BindingMap,
    BuildPlan,
    ChannelAuthorityMode,
    ControlExecutionMode,
    ControlScope,
    DataBindingEntry,
    DirtyGraphKind,
    EnvironmentSpec,
    ExecutionIsolation,
    HeterogeneousNodeSpec,
    InterfaceTargetRef,
    InterferencePruningPolicy,
    JammerSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PacketEventRecord,
    PluginBinding,
    PluginKind,
    PluginManifest,
    RadioInterfaceSpec,
    RunManifest,
    ScenarioSpec,
    ScheduledKnobCommit,
    StagePlacement,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
)
from wsim.contracts.protocols import ArtifactStore, ControlStepHook
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.store import SqliteArtifactStore

PRIMITIVE_VERSION = "1.0.0"
#: Importable by a worker process under the same dotted name this test package uses.
PLUGINS = f"{__package__}.worker_plugins"
#: ``(center_hz, bandwidth_hz)``: the access band the victims and the jammer share.
ACCESS_BAND = (2.4e9, 20e6)
#: A victim band clear of the jammer's ``[2.39, 2.41] GHz``.
HOP_BAND = (2.43e9, 20e6)
SLOT = {"frame_duration_s": 0.05, "slots_per_frame": 10}
AIRTIME_S = 24 * 8 / 1e6 + 512 * 8 / 4e6
NOISE_DBM = -174.0 + 10.0 * math.log10(20e6) + 5.0
CLOSED_OBJECT_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False}


# --------------------------------------------------------------------------
# Scenario builders
# --------------------------------------------------------------------------


def model(model_type: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=model_type, version=PRIMITIVE_VERSION, params=params)


def interface(
    interface_id: str = "rf0",
    band: tuple[float, float] = ACCESS_BAND,
    *,
    tx_power_dbm: float = 20.0,
    stack: str = "mac.tdma.v1",
    stack_params: Mapping[str, Any] | None = None,
    antenna: str = "ant.isotropic.v1",
    antenna_params: Mapping[str, Any] | None = None,
    channel_mode: ChannelAuthorityMode = ChannelAuthorityMode.PHYSICAL_MODEL,
) -> RadioInterfaceSpec:
    center_hz, bandwidth_hz = band
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=center_hz,
        bandwidth_hz=bandwidth_hz,
        tx_power_dbm=tx_power_dbm,
        antenna=model(antenna, **dict(antenna_params or {})),
        protocol_stack=model(stack, **dict(stack_params or {})),
        channel_mode=channel_mode,
    )


def profile(profile_id: str, role: NodeRole, *interfaces: RadioInterfaceSpec) -> NodeProfile:
    return NodeProfile(
        profile_id=profile_id,
        role=role,
        mobility=model("mob.static.v1"),
        interfaces=interfaces if interfaces else (interface(),),
    )


def terminal_profile(
    profile_id: str = "terminal",
    *,
    tx_power_dbm: float = 20.0,
    stack_params: Mapping[str, Any] | None = None,
    band: tuple[float, float] = ACCESS_BAND,
    antenna: str = "ant.isotropic.v1",
    antenna_params: Mapping[str, Any] | None = None,
    channel_mode: ChannelAuthorityMode = ChannelAuthorityMode.PHYSICAL_MODEL,
) -> NodeProfile:
    return profile(
        profile_id,
        NodeRole.TERMINAL,
        interface(
            "rf0",
            band,
            tx_power_dbm=tx_power_dbm,
            stack_params=stack_params,
            antenna=antenna,
            antenna_params=antenna_params,
            channel_mode=channel_mode,
        ),
    )


def jammer_profile(
    *, band: tuple[float, float] = ACCESS_BAND, tx_power_dbm: float = 30.0
) -> NodeProfile:
    return profile(
        "jammer",
        NodeRole.JAMMER,
        interface("rf0", band, tx_power_dbm=tx_power_dbm, stack="mac.tx_only.v1"),
    )


class ScenarioBuilder:
    """Fluent builder of a scenario whose primitives come from the reference manifest."""

    def __init__(self, scenario_id: str, *, duration_s: float = 1.0) -> None:
        self.scenario_id = scenario_id
        self.duration_s = duration_s
        self.propagation = model("prop.log_distance.v1", exponent=3.0)
        self.profiles: dict[str, NodeProfile] = {}
        self.nodes: dict[str, HeterogeneousNodeSpec] = {}
        self.links: dict[str, LogicalLinkSpec] = {}
        self.flows: dict[str, TrafficFlowSpec] = {}
        self.jammers: dict[str, JammerSpec] = {}
        self.data_bindings: list[DataBindingEntry] = []
        self.bindings: dict[str, PluginBinding] = {}

    def with_profiles(self, *profiles: NodeProfile) -> ScenarioBuilder:
        for item in profiles:
            self.profiles[item.profile_id] = item
        return self

    def with_node(
        self, node_id: str, profile_id: str, position: tuple[float, float, float]
    ) -> ScenarioBuilder:
        self.nodes[node_id] = HeterogeneousNodeSpec(
            node_id=node_id, profile_id=profile_id, position_m=position
        )
        return self

    def with_link(
        self, src: str, dst: str, *, link_id: str | None = None, role: LinkRole = LinkRole.ACCESS
    ) -> ScenarioBuilder:
        name = link_id or f"{src}>{dst}"
        self.links[name] = LogicalLinkSpec(
            link_id=name,
            src_node_id=src,
            src_interface_id="rf0",
            dst_node_id=dst,
            dst_interface_id="rf0",
            link_role=role,
        )
        return self

    def with_flow(
        self, flow_id: str, src: str, dst: str, *, rate_pps: float = 10.0
    ) -> ScenarioBuilder:
        self.flows[flow_id] = TrafficFlowSpec(
            flow_id=flow_id,
            src_node_id=src,
            dst_node_id=dst,
            model=model("traffic.cbr.v1", rate_pps=rate_pps),
            start_s=0.0,
            stop_s=self.duration_s,
        )
        return self

    def with_jammer(
        self, jammer_id: str, node_id: str, *, waveform: str = "jammer.barrage.v1"
    ) -> ScenarioBuilder:
        self.jammers[jammer_id] = JammerSpec(
            jammer_id=jammer_id, node_id=node_id, interface_id="rf0", waveform=model(waveform)
        )
        return self

    def with_propagation(self, model_type: str, **params: Any) -> ScenarioBuilder:
        self.propagation = model(model_type, **params)
        return self

    def with_data_binding(self, asset: Any, binding_map: BindingMap) -> ScenarioBuilder:
        self.data_bindings.append(
            DataBindingEntry(
                asset_id=asset.asset_id, asset_version=asset.version, binding_map=binding_map
            )
        )
        return self

    def with_control(
        self,
        instance_id: str,
        manifest: PluginManifest,
        *,
        scope: ControlScope | None = None,
        trigger: TriggerPolicy | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> ScenarioBuilder:
        self.bindings[instance_id] = control_binding(
            instance_id, manifest, scope=scope, trigger=trigger, params=params
        )
        return self

    def build(self, *, base_seed: int = 42) -> ScenarioSpec:
        return ScenarioSpec(
            scenario_id=self.scenario_id,
            duration_s=self.duration_s,
            environment=EnvironmentSpec(propagation=self.propagation),
            node_profiles=self.profiles,
            nodes=self.nodes,
            logical_links=self.links,
            traffic_flows=self.flows,
            jammers=self.jammers,
            interference_pruning=InterferencePruningPolicy(),
            data_bindings=tuple(self.data_bindings),
            plugin_bindings=self.bindings,
            base_seed=base_seed,
        )


def jammed_link(*, duration_s: float = 0.6) -> ScenarioBuilder:
    """``a -> b`` on the access band under a barrage jammer that shares exactly that band."""
    builder = ScenarioBuilder("jammed-link", duration_s=duration_s).with_profiles(
        terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]}),
        terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
        jammer_profile(band=(2.4e9, 20e6)),
    )
    builder.with_node("a", "node-a", (0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", (60.0, 0.0, 1.5))
    builder.with_node("j", "jammer", (60.0, 80.0, 10.0))
    builder.with_link("a", "b")
    builder.with_flow("f", "a", "b")
    builder.with_jammer("barrage", "j")
    return builder


def quiet_link(*, duration_s: float) -> ScenarioBuilder:
    """Two nodes and a Logical Link, no traffic: a topology for the engine and nothing to send."""
    builder = ScenarioBuilder("quiet-link", duration_s=duration_s).with_profiles(terminal_profile())
    builder.with_node("a", "terminal", (0.0, 0.0, 1.5))
    builder.with_node("b", "terminal", (60.0, 0.0, 1.5))
    builder.with_link("a", "b")
    return builder


def plain_link(*, duration_s: float = 1.0, rate_pps: float = 10.0) -> ScenarioBuilder:
    """``a -> b`` at 60 m on the access band under the physical model, with one CBR flow."""
    builder = ScenarioBuilder("plain-link", duration_s=duration_s).with_profiles(
        terminal_profile("node-a", stack_params={**SLOT, "tx_slots": [0]}),
        terminal_profile("node-b", stack_params={**SLOT, "tx_slots": [5]}),
    )
    builder.with_node("a", "node-a", (0.0, 0.0, 1.5))
    builder.with_node("b", "node-b", (60.0, 0.0, 1.5))
    builder.with_link("a", "b")
    builder.with_flow("f", "a", "b", rate_pps=rate_pps)
    return builder


def pair_grid(node_count: int, *, duration_s: float) -> ScenarioBuilder:
    """``node_count`` terminals in ``node_count / 2`` independent links, spaced 200 m apart."""
    builder = ScenarioBuilder("pair-grid", duration_s=duration_s).with_profiles(
        terminal_profile("terminal", stack_params={**SLOT, "tx_slots": [0]}),
        terminal_profile("peer", stack_params={**SLOT, "tx_slots": [5]}),
    )
    for index in range(node_count // 2):
        x = 200.0 * index
        builder.with_node(f"t{index:02d}", "terminal", (x, 0.0, 1.5))
        builder.with_node(f"p{index:02d}", "peer", (x + 60.0, 0.0, 1.5))
        builder.with_link(f"t{index:02d}", f"p{index:02d}")
    return builder


# --------------------------------------------------------------------------
# Control plugin manifests and bindings
# --------------------------------------------------------------------------


def control_manifest(
    plugin_id: str,
    *,
    stage: str,
    writes_knobs: Sequence[str] = (),
    reads_topics: Sequence[str] = (),
    writes_topics: Sequence[str] = (),
    requires_observables: Sequence[str] = (),
    isolation: ExecutionIsolation = ExecutionIsolation.IN_PROCESS,
    execution_mode: ControlExecutionMode = ControlExecutionMode.CENTRALIZED,
    decision_delay_s: float = 0.0,
    # Generous on purpose: only the fallback tests lower it, so a loaded shared host cannot make a
    # healthy plugin miss a budget that is not what those tests are about.
    timeout_ms: int = 5000,
    entrypoint: str | None = None,
    config_schema: dict[str, Any] | None = None,
) -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version="1.0.0",
        kind=PluginKind.CONTROL_POLICY,
        entrypoint=entrypoint or f"{plugin_id.replace('.', '_')}:Policy",
        dependencies_lock_hash=f"lock-{plugin_id}",
        config_schema=config_schema if config_schema is not None else CLOSED_OBJECT_SCHEMA,
        requires_observables=tuple(requires_observables),
        writes_knobs=tuple(writes_knobs),
        reads_blackboard_topics=tuple(reads_topics),
        writes_blackboard_topics=tuple(writes_topics),
        isolation=isolation,
        execution_mode=execution_mode,
        stage=StagePlacement(stage_name=stage),
        decision_delay_s=decision_delay_s,
        timeout_ms=timeout_ms,
    )


def control_binding(
    instance_id: str,
    manifest: PluginManifest,
    *,
    scope: ControlScope | None = None,
    trigger: TriggerPolicy | None = None,
    params: Mapping[str, Any] | None = None,
) -> PluginBinding:
    return PluginBinding(
        instance_id=instance_id,
        plugin_id=manifest.plugin_id,
        plugin_version=manifest.version,
        scope=scope if scope is not None else ControlScope(all_nodes=True),
        trigger=trigger
        if trigger is not None
        else TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0),
        params=dict(params or {}),
    )


def victims_scope() -> ControlScope:
    """The two Radio Interfaces of the jammed link."""
    return ControlScope(
        interface_refs=(
            InterfaceTargetRef(node_id="a", interface_id="rf0"),
            InterfaceTargetRef(node_id="b", interface_id="rf0"),
        )
    )


def registry(*manifests: PluginManifest) -> dict[tuple[str, str], PluginManifest]:
    return {(item.plugin_id, item.version): item for item in manifests}


# --------------------------------------------------------------------------
# Seams S1 / S2
# --------------------------------------------------------------------------


def compile_plan(
    spec: ScenarioSpec,
    plugins: Mapping[tuple[str, str], PluginManifest],
    **compiler_kwargs: Any,
) -> BuildPlan:
    return compile_scenario(
        spec, reference_capability_manifest(), plugins=dict(plugins), **compiler_kwargs
    )


def store_plan(plan: BuildPlan, store: ArtifactStore) -> BuildPlan:
    store.save_build_plan(plan)
    return plan


def run(
    plan: BuildPlan,
    store: SqliteArtifactStore,
    hook: ControlStepHook | None = None,
    **kwargs: Any,
) -> RunManifest:
    """Execute ``plan`` on the reference engine through Seam S2, under ``hook`` when given."""
    from wsim.runtime import run_simulation

    return run_simulation(plan, ReferenceDiscreteEventAdapter(), store, control_hook=hook, **kwargs)


def stored_object(store: SqliteArtifactStore, category: str, digest: str) -> Any:
    from wsim.runtime import trace_uri

    return store.verify_file_sha256(trace_uri(category, digest), digest)


def read_trace(manifest: RunManifest, store: SqliteArtifactStore) -> tuple[PacketEventRecord, ...]:
    from wsim.runtime import read_packet_trace_parquet

    digest = manifest.artifact_checksums["packet_trace"]
    return read_packet_trace_parquet(stored_object(store, "packet_trace", digest))


def read_events(manifest: RunManifest, store: SqliteArtifactStore) -> tuple[Any, ...]:
    from wsim.runtime import read_event_trace_parquet

    digest = manifest.artifact_checksums["event_trace"]
    return read_event_trace_parquet(stored_object(store, "event_trace", digest))


def events_of(manifest: RunManifest, store: SqliteArtifactStore, kind: str) -> list[Any]:
    return [event for event in read_events(manifest, store) if event.event_kind == kind]


def read_control_log(manifest: RunManifest, store: SqliteArtifactStore) -> tuple[Any, ...]:
    from wsim.runtime import read_control_replay_parquet

    uri = manifest.control_replay_log_uri
    assert uri is not None, "the run archived no control replay log"
    return read_control_replay_parquet(
        store.verify_file_sha256(uri, manifest.artifact_checksums["control_replay_log"])
    )


def knob_commit(
    target_id: str,
    knob_id: str,
    value: Any,
    *,
    apply_at_s: float,
    dirty: Iterable[DirtyGraphKind] | None = None,
    source: str = "test-hook",
) -> ScheduledKnobCommit:
    spec = next(knob for knob in reference_capability_manifest().knobs if knob.knob_id == knob_id)
    return ScheduledKnobCommit(
        apply_at_s=apply_at_s,
        target_id=target_id,
        knob_id=knob_id,
        value=value,
        apply_boundary=spec.apply_boundary,
        dirty_graphs=tuple(dirty) if dirty is not None else spec.dirty_graphs,
        source_instance_id=source,
    )


SPEED_OF_LIGHT_MPS = 299_792_458.0


def free_space_path_loss_db(distance_m: float, frequency_hz: float) -> float:
    return 20.0 * math.log10(4.0 * math.pi * distance_m * frequency_hz / SPEED_OF_LIGHT_MPS)


def log_distance_path_loss_db(
    distance_m: float, frequency_hz: float, *, exponent: float = 3.0
) -> float:
    """``PL(d0) + 10·n·log10(d/d0)`` with ``d0 = 1 m``: the scenario's propagation model."""
    return free_space_path_loss_db(1.0, frequency_hz) + 10.0 * exponent * math.log10(distance_m)


def clean_sinr_db(frequency_hz: float, *, distance_m: float = 60.0) -> float:
    """SINR of the unjammed link at ``frequency_hz``."""
    return 20.0 - log_distance_path_loss_db(distance_m, frequency_hz) - NOISE_DBM


class CommitSpy(ReferenceDiscreteEventAdapter):
    """The reference engine, recording every ``ScheduledKnobCommit`` it is handed."""

    def __init__(self) -> None:
        super().__init__()
        self.commits: list[ScheduledKnobCommit] = []

    def apply_knob_commit(self, commit: ScheduledKnobCommit) -> None:
        self.commits.append(commit)
        super().apply_knob_commit(commit)


def value_of(record: PacketEventRecord, name: str) -> float:
    """A measured field of a packet record; the record must have been adjudicated."""
    value = getattr(record, name)
    assert value is not None, f"record {record.lineage.transmission_id} has no {name}"
    return float(value)
