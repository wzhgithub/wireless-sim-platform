"""Builders, ``Materialized IR`` writers and doubles for the engine / runner boundary tests.

Everything is plain deterministic data: no wall-clock time, no global RNG. ``Materialized IR``
files are produced through the landed ``wsim.materializer.write_ir_parquet`` and stored in the
content-addressed store exactly as a real Materialized Plugin would store them.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pyarrow as pa

from wsim.compiler import build_plan_digest_payload
from wsim.contracts import (
    ApplyBoundary,
    BindingMap,
    BuildPlan,
    ChannelAuthorityMode,
    CollectedDataAsset,
    ControlReplayEntry,
    ControlScope,
    DataAlignmentPolicy,
    DataAssetKind,
    DataBindingEntry,
    DirtyGraphKind,
    EngineCapabilityManifest,
    EnvironmentSpec,
    FailureReasonCode,
    FaultSpec,
    GapPolicy,
    HeterogeneousNodeSpec,
    InterfaceTargetRef,
    InterferencePruningPolicy,
    JammerSpec,
    LinkRole,
    LogicalLinkSpec,
    MaterializedIrArtifact,
    MaterializedIrKind,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    OutOfRangePolicy,
    PacketEventRecord,
    PluginBinding,
    PluginKind,
    PluginManifest,
    PresetRef,
    RadioInterfaceSpec,
    RunManifest,
    ScenarioPreset,
    ScenarioSpec,
    ScheduledKnobCommit,
    SimulationMetricsSummary,
    SimulationRunOutput,
    SimViewSnapshot,
    StagePlacement,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
    sha256_canonical,
)
from wsim.contracts.errors import ControlTimeoutError
from wsim.contracts.protocols import ArtifactStore, ControlStepHook, SimulationEngineAdapter
from wsim.engine_ref import reference_capability_manifest
from wsim.materializer import write_ir_parquet
from wsim.materializer.ir_formats import ir_arrow_schema

REPO_ROOT = Path(__file__).resolve().parents[2]
PRESETS_DIR = REPO_ROOT / "presets_examples"

#: ``(center_hz, bandwidth_hz)`` of the bands used throughout the tests.
ACCESS_BAND = (2.4e9, 20e6)
BACKHAUL_BAND = (5.8e9, 40e6)
#: A jammer band that fully contains the access band.
WIDE_BAND = (2.4e9, 60e6)
#: A band that does not overlap the access band.
OUT_OF_BAND = (5.8e9, 20e6)

PRIMITIVE_VERSION = "1.0.0"
SPEED_OF_LIGHT_MPS = 299_792_458.0


# --------------------------------------------------------------------------
# ScenarioSpec builders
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
    channel_mode: ChannelAuthorityMode = ChannelAuthorityMode.PHYSICAL_MODEL,
    antenna: str = "ant.isotropic.v1",
    antenna_params: Mapping[str, Any] | None = None,
    per_table_ref: str | None = None,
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
        per_table_ref=per_table_ref,
    )


def profile(
    profile_id: str,
    role: NodeRole,
    *interfaces: RadioInterfaceSpec,
    mobility: str = "mob.static.v1",
    mobility_params: Mapping[str, Any] | None = None,
) -> NodeProfile:
    return NodeProfile(
        profile_id=profile_id,
        role=role,
        mobility=model(mobility, **dict(mobility_params or {})),
        interfaces=interfaces,
    )


def terminal_profile(
    profile_id: str = "terminal",
    *,
    stack: str = "mac.tdma.v1",
    stack_params: Mapping[str, Any] | None = None,
    band: tuple[float, float] = ACCESS_BAND,
    tx_power_dbm: float = 20.0,
    channel_mode: ChannelAuthorityMode = ChannelAuthorityMode.PHYSICAL_MODEL,
    antenna: str = "ant.isotropic.v1",
    antenna_params: Mapping[str, Any] | None = None,
    per_table_ref: str | None = None,
    mobility: str = "mob.static.v1",
    mobility_params: Mapping[str, Any] | None = None,
    role: NodeRole = NodeRole.TERMINAL,
) -> NodeProfile:
    return profile(
        profile_id,
        role,
        interface(
            "rf0",
            band,
            tx_power_dbm=tx_power_dbm,
            stack=stack,
            stack_params=stack_params,
            channel_mode=channel_mode,
            antenna=antenna,
            antenna_params=antenna_params,
            per_table_ref=per_table_ref,
        ),
        mobility=mobility,
        mobility_params=mobility_params,
    )


def relay_profile(
    profile_id: str = "relay",
    *,
    access_stack: str = "mac.tdma.v1",
    backhaul_stack: str = "mac.csma.v1",
    access_band: tuple[float, float] = ACCESS_BAND,
    backhaul_band: tuple[float, float] = ACCESS_BAND,
    access_params: Mapping[str, Any] | None = None,
    backhaul_params: Mapping[str, Any] | None = None,
    role: NodeRole = NodeRole.RELAY,
) -> NodeProfile:
    """A dual-interface relay: ``rf0`` on the access side, ``rf1`` on the backhaul side."""
    return profile(
        profile_id,
        role,
        interface(
            "rf0", access_band, tx_power_dbm=22.0, stack=access_stack, stack_params=access_params
        ),
        interface(
            "rf1",
            backhaul_band,
            tx_power_dbm=22.0,
            stack=backhaul_stack,
            stack_params=backhaul_params,
        ),
    )


def jammer_profile(
    profile_id: str = "jammer",
    *,
    band: tuple[float, float] = WIDE_BAND,
    tx_power_dbm: float = 30.0,
    antenna: str = "ant.isotropic.v1",
    antenna_params: Mapping[str, Any] | None = None,
) -> NodeProfile:
    return profile(
        profile_id,
        NodeRole.JAMMER,
        interface(
            "rf0",
            band,
            tx_power_dbm=tx_power_dbm,
            stack="mac.tx_only.v1",
            antenna=antenna,
            antenna_params=antenna_params,
        ),
    )


def node(
    node_id: str,
    profile_id: str,
    *subnet_ids: str,
    position: tuple[float, float, float] = (0.0, 0.0, 1.5),
) -> HeterogeneousNodeSpec:
    return HeterogeneousNodeSpec(
        node_id=node_id, profile_id=profile_id, subnet_ids=subnet_ids, position_m=position
    )


def link(
    link_id: str,
    src: str,
    src_interface: str,
    dst: str,
    dst_interface: str,
    role: LinkRole = LinkRole.ACCESS,
) -> LogicalLinkSpec:
    return LogicalLinkSpec(
        link_id=link_id,
        src_node_id=src,
        src_interface_id=src_interface,
        dst_node_id=dst,
        dst_interface_id=dst_interface,
        link_role=role,
    )


def flow(
    flow_id: str,
    src: str,
    dst: str,
    *,
    rate_pps: float = 10.0,
    stop_s: float,
    start_s: float = 0.0,
    traffic: str = "traffic.cbr.v1",
    packet_size_bytes: int = 512,
    mcs: int = 2,
) -> TrafficFlowSpec:
    return TrafficFlowSpec(
        flow_id=flow_id,
        src_node_id=src,
        dst_node_id=dst,
        model=model(traffic, rate_pps=rate_pps),
        start_s=start_s,
        stop_s=stop_s,
        packet_size_bytes=packet_size_bytes,
        mcs=mcs,
    )


def jammer(
    jammer_id: str,
    node_id: str,
    *,
    waveform: str = "jammer.barrage.v1",
    interface_id: str = "rf0",
    start_s: float = 0.0,
    stop_s: float | None = None,
    **params: Any,
) -> JammerSpec:
    return JammerSpec(
        jammer_id=jammer_id,
        node_id=node_id,
        interface_id=interface_id,
        waveform=model(waveform, **params),
        start_s=start_s,
        stop_s=stop_s,
    )


def fault(
    fault_id: str,
    scope: ControlScope,
    rule: str = "fault.node_outage.v1",
    **params: Any,
) -> FaultSpec:
    return FaultSpec(fault_id=fault_id, target_scope=scope, rule=model(rule, **params))


def trace_asset(
    asset_id: str = "field-link-01",
    *,
    version: str = "1.0.0",
    reference_power: bool = False,
    noise_plus_interference: bool = False,
    full_psd: bool = False,
    uri: str = "memory://assets/field-link-01",
) -> CollectedDataAsset:
    return CollectedDataAsset(
        asset_id=asset_id,
        version=version,
        kind=DataAssetKind.LINK_LOSS_OR_SNR,
        uri=uri,
        sha256=sha256_canonical({"asset_id": asset_id, "version": version}),
        has_reference_signal_power_s=reference_power,
        has_noise_plus_interference=noise_plus_interference,
        has_full_psd=full_psd,
    )


class ScenarioBuilder:
    """Fluent builder of a scenario whose primitives all come from the reference manifest."""

    def __init__(self, scenario_id: str = "reference-scenario", *, duration_s: float = 2.0) -> None:
        self.scenario_id = scenario_id
        self.duration_s = duration_s
        self.environment = EnvironmentSpec(propagation=model("prop.log_distance.v1", exponent=3.0))
        self.profiles: dict[str, NodeProfile] = {}
        self.nodes: dict[str, HeterogeneousNodeSpec] = {}
        self.links: dict[str, LogicalLinkSpec] = {}
        self.flows: dict[str, TrafficFlowSpec] = {}
        self.jammers: dict[str, JammerSpec] = {}
        self.faults: dict[str, FaultSpec] = {}
        self.data_bindings: list[DataBindingEntry] = []
        self.preset_refs: list[PresetRef] = []
        self.plugin_bindings: dict[str, PluginBinding] = {}
        self.pruning = InterferencePruningPolicy()

    def with_propagation(self, propagation: str, **params: Any) -> ScenarioBuilder:
        self.environment = EnvironmentSpec(propagation=model(propagation, **params))
        return self

    def with_profiles(self, *profiles: NodeProfile) -> ScenarioBuilder:
        for item in profiles:
            self.profiles[item.profile_id] = item
        return self

    def with_node(
        self,
        node_id: str,
        profile_id: str,
        *subnet_ids: str,
        position: tuple[float, float, float] = (0.0, 0.0, 1.5),
    ) -> ScenarioBuilder:
        self.nodes[node_id] = node(node_id, profile_id, *subnet_ids, position=position)
        return self

    def with_link(
        self,
        src: str,
        src_interface: str,
        dst: str,
        dst_interface: str,
        *,
        link_id: str | None = None,
        role: LinkRole = LinkRole.ACCESS,
    ) -> ScenarioBuilder:
        name = link_id or f"{src}-{src_interface}>{dst}-{dst_interface}"
        self.links[name] = link(name, src, src_interface, dst, dst_interface, role)
        return self

    def with_flow(self, flow_id: str, src: str, dst: str, **kwargs: Any) -> ScenarioBuilder:
        kwargs.setdefault("stop_s", self.duration_s)
        self.flows[flow_id] = flow(flow_id, src, dst, **kwargs)
        return self

    def with_jammer(self, jammer_id: str, node_id: str, **kwargs: Any) -> ScenarioBuilder:
        self.jammers[jammer_id] = jammer(jammer_id, node_id, **kwargs)
        return self

    def with_fault(
        self, fault_id: str, scope: ControlScope, rule: str, **params: Any
    ) -> ScenarioBuilder:
        self.faults[fault_id] = fault(fault_id, scope, rule, **params)
        return self

    def with_trace_binding(
        self,
        asset: CollectedDataAsset,
        nodes: Sequence[str] = (),
        *,
        interfaces: Sequence[str] = (),
        gap_policy: GapPolicy = GapPolicy.FAIL_FAST,
        out_of_range_policy: OutOfRangePolicy = OutOfRangePolicy.FAIL_FAST,
    ) -> ScenarioBuilder:
        self.data_bindings.append(
            DataBindingEntry(
                asset_id=asset.asset_id,
                asset_version=asset.version,
                binding_map=BindingMap(
                    raw_to_node_id={f"raw-node-{i}": n for i, n in enumerate(nodes)},
                    raw_to_interface_id={f"raw-if-{i}": n for i, n in enumerate(interfaces)},
                ),
                alignment=DataAlignmentPolicy(
                    gap_policy=gap_policy, out_of_range_policy=out_of_range_policy
                ),
            )
        )
        return self

    def with_preset(self, preset: Any) -> ScenarioBuilder:
        self.preset_refs.append(PresetRef(preset_id=preset.preset_id, version=preset.version))
        return self

    def with_pruning(self, **kwargs: Any) -> ScenarioBuilder:
        self.pruning = InterferencePruningPolicy(**kwargs)
        return self

    def with_control_plugin(
        self,
        instance_id: str,
        manifest: PluginManifest,
        *,
        scope: ControlScope | None = None,
        trigger: TriggerPolicy | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> ScenarioBuilder:
        self.plugin_bindings[instance_id] = PluginBinding(
            instance_id=instance_id,
            plugin_id=manifest.plugin_id,
            plugin_version=manifest.version,
            scope=scope if scope is not None else ControlScope(all_nodes=True),
            trigger=trigger
            if trigger is not None
            else TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=100.0),
            params=dict(params or {}),
        )
        return self

    def build(self, *, duration_s: float | None = None, base_seed: int = 42) -> ScenarioSpec:
        return ScenarioSpec(
            scenario_id=self.scenario_id,
            duration_s=duration_s if duration_s is not None else self.duration_s,
            preset_refs=tuple(self.preset_refs),
            environment=self.environment,
            node_profiles=self.profiles,
            nodes=self.nodes,
            logical_links=self.links,
            traffic_flows=self.flows,
            jammers=self.jammers,
            faults=self.faults,
            interference_pruning=self.pruning,
            data_bindings=tuple(self.data_bindings),
            plugin_bindings=self.plugin_bindings,
            base_seed=base_seed,
        )

    @staticmethod
    def model_slots(spec: ScenarioSpec) -> Iterator[ModelSpecRef]:
        yield spec.environment.propagation
        for item in spec.node_profiles.values():
            yield item.mobility
            for mounted in item.interfaces:
                yield mounted.antenna
                yield mounted.protocol_stack
                yield from mounted.extra_protocol_stacks
        for traffic_flow in spec.traffic_flows.values():
            yield traffic_flow.model
        for scenario_jammer in spec.jammers.values():
            yield scenario_jammer.waveform
        for scenario_fault in spec.faults.values():
            yield scenario_fault.rule


def compile_scenario_with_ir(
    spec: ScenarioSpec,
    *artifacts: MaterializedIrArtifact,
    manifest: EngineCapabilityManifest | None = None,
    assets: Mapping[tuple[str, str], CollectedDataAsset] | None = None,
    plugins: Mapping[tuple[str, str], PluginManifest] | None = None,
) -> BuildPlan:
    """Compile ``spec`` (Seam S1) and attach already materialized IR artifacts to the plan.

    The compiler records IRs only through an injected ``Materializer``; the engine tests
    store IR files directly, so this helper performs the same bookkeeping the compiler does:
    the artifacts join ``materialized_irs`` and the ``build_plan_digest`` is recomputed over
    the complete plan.
    """
    from wsim.compiler import compile_scenario

    plan = compile_scenario(
        spec,
        manifest or reference_capability_manifest(),
        assets=dict(assets or {}),
        plugins=dict(plugins or {}),
    )
    return with_materialized_irs(plan, *artifacts)


def with_materialized_irs(plan: BuildPlan, *artifacts: MaterializedIrArtifact) -> BuildPlan:
    """Return ``plan`` carrying ``artifacts`` under a digest that covers them."""
    merged = {item.ir_id: item for item in plan.materialized_irs}
    merged.update({item.ir_id: item for item in artifacts})
    updated = plan.model_copy(
        update={
            "materialized_irs": tuple(sorted(merged.values(), key=lambda a: a.ir_id)),
            "build_plan_digest": "0" * 64,
        }
    )
    return updated.model_copy(
        update={"build_plan_digest": sha256_canonical(build_plan_digest_payload(updated))}
    )


def single_link_scenario(
    *,
    duration_s: float = 2.0,
    base_seed: int = 42,
    rate_pps: float = 10.0,
    distance_m: float = 100.0,
    stack: str = "mac.tdma.v1",
    stack_params: Mapping[str, Any] | None = None,
    flow_mcs: int = 2,
) -> ScenarioSpec:
    """One TDMA (or CSMA) link ``a → b`` at 100 m under the physical model."""
    builder = ScenarioBuilder("single-link", duration_s=duration_s)
    builder.with_profiles(terminal_profile(stack=stack, stack_params=stack_params))
    builder.with_node("a", "terminal", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "terminal", position=(distance_m, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=rate_pps, mcs=flow_mcs)
    return builder.build(base_seed=base_seed)


def exercising_primitive(primitive_id: str) -> Callable[[], ScenarioSpec]:
    """A scenario whose model slots reference ``primitive_id`` (and nothing non-core)."""
    builder = ScenarioBuilder(f"exercise-{primitive_id}")
    measured = primitive_id == "prop.passthrough.v1"
    terminal = terminal_profile(
        channel_mode=ChannelAuthorityMode.MEASURED_LOSS_TRACE
        if measured
        else ChannelAuthorityMode.PHYSICAL_MODEL
    )
    builder.with_profiles(terminal)
    builder.with_node("a", "terminal", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "terminal", position=(100.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("f", "a", "b", rate_pps=5.0)

    if primitive_id == "mac.csma.v1":
        builder.profiles["terminal"] = terminal_profile(stack="mac.csma.v1")
    elif primitive_id in {"mac.tx_only.v1", "jammer.barrage.v1", "jammer.pulsed.v1"}:
        builder.with_profiles(jammer_profile())
        builder.with_node("red", "jammer", "red", position=(300.0, 0.0, 10.0))
        params = (
            {"pulse_period_s": 0.002, "duty_cycle": 0.5}
            if primitive_id == "jammer.pulsed.v1"
            else {}
        )
        builder.with_jammer("red-jam", "red", waveform=primitive_id, **params)
    elif primitive_id == "prop.free_space.v1":
        builder.with_propagation("prop.free_space.v1")
    elif primitive_id == "prop.passthrough.v1":
        builder.with_propagation("prop.passthrough.v1")
        builder.with_trace_binding(trace_asset(), ("a", "b"))
    elif primitive_id == "ant.directional.v1":
        builder.profiles["terminal"] = terminal_profile(
            antenna="ant.directional.v1", antenna_params={"pointing_az_deg": 90.0}
        )
    elif primitive_id == "mob.linear.v1":
        builder.profiles["terminal"] = terminal_profile(
            mobility="mob.linear.v1", mobility_params={"velocity_mps": [1.0, 0.0, 0.0]}
        )
    elif primitive_id == "traffic.poisson.v1":
        builder.with_flow("f", "a", "b", traffic="traffic.poisson.v1", rate_pps=5.0)
    elif primitive_id == "fault.node_outage.v1":
        builder.with_fault(
            "b-off", ControlScope(node_ids=("b",)), "fault.node_outage.v1", start_s=0.5, end_s=1.0
        )
    elif primitive_id == "fault.link_outage.v1":
        builder.with_fault(
            "ab-out",
            ControlScope(
                interface_refs=(
                    InterfaceTargetRef(node_id="a", interface_id="rf0"),
                    InterfaceTargetRef(node_id="b", interface_id="rf0"),
                )
            ),
            "fault.link_outage.v1",
            start_s=0.5,
        )
    return builder.build


# --------------------------------------------------------------------------
# Materialized IR writers
# --------------------------------------------------------------------------


def antenna_grid_table(
    gain_db: Callable[[float, float], float],
    *,
    theta_step_deg: float = 10.0,
    phi_step_deg: float = 30.0,
) -> pa.Table:
    """A complete ``(theta, phi)`` grid; ``gain_db(theta_deg, phi_deg)`` is the absolute gain."""
    thetas = [float(v) for v in range(0, 181, int(theta_step_deg))]
    phis = [float(v) for v in range(0, 360, int(phi_step_deg))]
    theta = pa.array([t for t in thetas for _ in phis], type=pa.float64())
    phi = pa.array([p for _ in thetas for p in phis], type=pa.float64())
    gain = pa.array([gain_db(t, p) for t in thetas for p in phis], type=pa.float64())
    return pa.table(
        {"theta_deg": theta, "phi_deg": phi, "gain_db": gain},
        schema=ir_arrow_schema(MaterializedIrKind.ANTENNA_GAIN_GRID),
    )


def flat_antenna_grid(gain_db: float) -> pa.Table:
    return antenna_grid_table(lambda theta, phi: gain_db)


def per_table_table(curves: Mapping[int, Sequence[tuple[float, float]]]) -> pa.Table:
    """``curves``: MCS -> ``[(snr_db, per), ...]`` covering a complete (MCS, SNR) grid."""
    mcs_values = sorted(curves)
    snr_values = sorted({snr for points in curves.values() for snr, _ in points})
    columns_mcs: list[int] = []
    columns_snr: list[float] = []
    columns_per: list[float] = []
    lookup = {mcs: dict(points) for mcs, points in curves.items()}
    for mcs in mcs_values:
        for snr in snr_values:
            columns_mcs.append(mcs)
            columns_snr.append(snr)
            columns_per.append(lookup[mcs][snr])
    return pa.table(
        {
            "mcs": pa.array(columns_mcs, type=pa.int32()),
            "snr_db": pa.array(columns_snr, type=pa.float64()),
            "per": pa.array(columns_per, type=pa.float64()),
        },
        schema=ir_arrow_schema(MaterializedIrKind.PER_LOOKUP_TABLE),
    )


def stepped_per_table(
    *, mcs: int = 2, low_sinr_db: float = 5.0, per_below: float = 1.0, per_above: float = 0.0
) -> pa.Table:
    """A two-point PER table: ``per_below`` at/under ``low_sinr_db`` and ``per_above`` above it."""
    return per_table_table({mcs: [(low_sinr_db, per_below), (low_sinr_db + 10.0, per_above)]})


def event_table(events: Iterable[tuple[str, str, float, str, Mapping[str, Any]]]) -> pa.Table:
    """Rows ``(event_id, event_kind, sim_time_s, target_id, payload)``."""
    rows = sorted(events, key=lambda e: (e[2], e[0]))
    import json

    return pa.table(
        {
            "event_id": pa.array([r[0] for r in rows], type=pa.string()),
            "event_kind": pa.array([r[1] for r in rows], type=pa.string()),
            "sim_time_s": pa.array([r[2] for r in rows], type=pa.float64()),
            "target_id": pa.array([r[3] for r in rows], type=pa.string()),
            "payload_json": pa.array(
                [json.dumps(dict(r[4]), sort_keys=True) for r in rows], type=pa.string()
            ),
        },
        schema=ir_arrow_schema(MaterializedIrKind.DISCRETE_EVENT_STREAM),
    )


def channel_trace_table(rows: Sequence[Mapping[str, Any]]) -> pa.Table:
    """One row per sample with the canonical column set (missing measurements stay null)."""
    schema = ir_arrow_schema(MaterializedIrKind.CHANNEL_TRACE_TENSOR)
    columns: dict[str, list[Any]] = {name: [] for name in schema.names}
    for row in rows:
        for name in schema.names:
            columns[name].append(row.get(name))
    return pa.table(
        {name: pa.array(values, type=schema.field(name).type) for name, values in columns.items()},
        schema=schema,
    )


def store_ir(
    store: ArtifactStore, kind: MaterializedIrKind, table: pa.Table, work_dir: Path
) -> MaterializedIrArtifact:
    """Write ``table`` as a canonical IR file and archive its bytes in ``store``."""
    import tempfile

    with tempfile.TemporaryDirectory(dir=work_dir) as work:
        path = Path(work) / f"{kind.value}.parquet"
        digest = write_ir_parquet(kind, table, path)
        data = path.read_bytes()
    uri, stored_digest = store.put_bytes("ir", data, ".parquet")

    assert digest == stored_digest
    return MaterializedIrArtifact(
        ir_id=f"{kind.value}:{digest[:16]}",
        kind=kind,
        ir_schema_version="1.0",
        cache_key_sha256=sha256_canonical({"ir": digest}),
        artifact_sha256=digest,
        uri=uri,
    )


def trace_row(
    src: str,
    dst: str,
    sim_time_s: float,
    *,
    src_interface: str = "rf0",
    dst_interface: str = "rf0",
    path_loss_db: float | None = None,
    sinr_db: float | None = None,
    ref_signal_power_dbm: float | None = None,
    noise_plus_interference_dbm: float | None = None,
    ref_signal_psd: Sequence[float] | None = None,
    noise_plus_interference_psd: Sequence[float] | None = None,
    psd_freq_centers_hz: Sequence[float] | None = None,
    psd_bin_bandwidth_hz: Sequence[float] | None = None,
    sample_source: str = "measured",
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "src_node_id": src,
        "src_interface_id": src_interface,
        "dst_node_id": dst,
        "dst_interface_id": dst_interface,
        "sim_time_s": sim_time_s,
        "path_loss_db": path_loss_db,
        "sinr_db": sinr_db,
        "ref_signal_power_dbm": ref_signal_power_dbm,
        "noise_plus_interference_dbm": noise_plus_interference_dbm,
        "sample_source": sample_source,
    }
    has_psd = psd_freq_centers_hz is not None
    for name, values in (
        ("ref_signal_psd_dbm_per_hz", ref_signal_psd),
        ("noise_plus_interference_psd_dbm_per_hz", noise_plus_interference_psd),
        ("psd_freq_centers_hz", psd_freq_centers_hz),
        ("psd_bin_bandwidth_hz", psd_bin_bandwidth_hz),
    ):
        row[name] = list(values) if (has_psd and values is not None) else None
    return row


# --------------------------------------------------------------------------
# Plugins and hooks
# --------------------------------------------------------------------------


def control_manifest(
    plugin_id: str,
    *,
    stage: str,
    writes_knobs: Sequence[str] = (),
    reads_blackboard_topics: Sequence[str] = (),
    writes_blackboard_topics: Sequence[str] = (),
    requires_observables: Sequence[str] = (),
) -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version="1.0.0",
        kind=PluginKind.CONTROL_POLICY,
        entrypoint=f"{plugin_id.replace('.', '_')}:Policy",
        dependencies_lock_hash=f"lock-{plugin_id}",
        config_schema={"type": "object", "additionalProperties": False},
        requires_observables=tuple(requires_observables),
        writes_knobs=tuple(writes_knobs),
        reads_blackboard_topics=tuple(reads_blackboard_topics),
        writes_blackboard_topics=tuple(writes_blackboard_topics),
        stage=StagePlacement(stage_name=stage),
    )


def analyzer_manifest(plugin_id: str = "analyzer.delivery_stats") -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version="1.0.0",
        kind=PluginKind.ANALYZER,
        entrypoint="analyzer_delivery_stats:analyze",
        dependencies_lock_hash=f"lock-{plugin_id}",
    )


def official_plugins() -> dict[tuple[str, str], PluginManifest]:
    """Manifests of the plugins the three official presets name."""
    return {
        ("analyzer.delivery_stats", "1.0.0"): analyzer_manifest(),
        ("spectrum.sensing", "1.0.0"): control_manifest(
            "spectrum.sensing",
            stage="sensing",
            writes_blackboard_topics=("spectrum_occupancy",),
            requires_observables=("interference_dbm", "sinr_db"),
        ),
        ("spectrum.power_control", "1.0.0"): control_manifest(
            "spectrum.power_control",
            stage="spectrum_control",
            writes_knobs=("radio.tx_power_dbm",),
            reads_blackboard_topics=("spectrum_occupancy",),
        ),
        ("jam.reactive", "1.0.0"): control_manifest(
            "jam.reactive",
            stage="spectrum_control",
            writes_knobs=("radio.tx_power_dbm",),
            reads_blackboard_topics=("spectrum_occupancy",),
        ),
    }


def official_presets() -> list[ScenarioPreset]:
    from wsim.compiler import load_preset_file

    return [
        load_preset_file(path)
        for path in sorted(PRESETS_DIR.iterdir())
        if path.suffix in {".yaml", ".yml", ".json"}
    ]


def interface_target(node_id: str, interface_id: str = "rf0") -> str:
    return f"iface:{node_id}:{interface_id}"


def node_target(node_id: str) -> str:
    return f"node:{node_id}"


def knob_commit(
    target_id: str,
    knob_id: str,
    value: Any,
    *,
    apply_at_s: float,
    boundary: ApplyBoundary | None = None,
    dirty: Sequence[DirtyGraphKind] | None = None,
    source: str = "stub-policy",
) -> ScheduledKnobCommit:
    """A commit whose boundary and dirty graphs default to the reference manifest's knob spec."""
    spec = next(k for k in reference_capability_manifest().knobs if k.knob_id == knob_id)

    return ScheduledKnobCommit(
        apply_at_s=apply_at_s,
        target_id=target_id,
        knob_id=knob_id,
        value=value,
        apply_boundary=boundary if boundary is not None else spec.apply_boundary,
        dirty_graphs=tuple(dirty) if dirty is not None else spec.dirty_graphs,
        source_instance_id=source,
    )


@dataclass
class ScriptedHook(ControlStepHook):
    """A ``ControlStepHook`` double that replays a fixed schedule of decision points.

    ``plan`` maps each decision time to the commits that decision emits, delayed by
    ``decision_delay_s`` (the ``Δt`` of ADR-0005). Every call the runner performs is recorded.
    """

    plan: dict[float, list[ScheduledKnobCommit]] = field(default_factory=dict)
    decision_delay_s: float = 0.0
    targets: tuple[str, ...] = ()
    fail_at: float | None = None
    closed: bool = False
    decision_times: list[float] = field(default_factory=list)
    views: dict[float, dict[str, SimViewSnapshot]] = field(default_factory=dict)

    def next_decision_time(self, after_s: float, duration_s: float) -> float | None:
        for time_s in sorted(self.plan):
            not_yet_taken = time_s > after_s or time_s not in self.decision_times
            if not_yet_taken and time_s <= duration_s:
                return time_s
        return None

    def execute_decision_point(
        self, sim_time_s: float, engine: SimulationEngineAdapter
    ) -> list[ScheduledKnobCommit]:
        self.decision_times.append(sim_time_s)
        if self.fail_at is not None and sim_time_s >= self.fail_at:
            raise ControlTimeoutError(
                "stub policy did not answer its decision point",
                details={"sim_time_s": sim_time_s},
            )
        self.views[sim_time_s] = engine.snapshot_views(self.targets)
        return [
            commit.model_copy(update={"apply_at_s": sim_time_s + self.decision_delay_s})
            for commit in self.plan.get(sim_time_s, ())
        ]

    def replay_entries(self) -> list[ControlReplayEntry]:
        return [
            ControlReplayEntry(
                sim_time_s=time_s,
                stage_name="stub",
                instance_id="stub-policy",
                target_ids=(),
            )
            for time_s in self.decision_times
        ]

    def close(self) -> None:
        self.closed = True


@dataclass
class RecordingEngine:
    """A ``SimulationEngineAdapter`` double for runner-only tests: records calls, no physics."""

    fail_in: str | None = None
    manifest: EngineCapabilityManifest = field(default_factory=reference_capability_manifest)
    calls: list[str] = field(default_factory=list)
    commits: list[ScheduledKnobCommit] = field(default_factory=list)
    output: SimulationRunOutput = field(
        default_factory=lambda: SimulationRunOutput(metrics_summary=SimulationMetricsSummary())
    )

    def capability_manifest(self) -> EngineCapabilityManifest:
        return self.manifest

    def engine_image_digest(self) -> str:
        return "sha256:" + sha256_canonical({"engine": "RecordingEngine"})

    def prepare(self, build_plan: BuildPlan, ir_paths: dict[str, Path], seed: int) -> None:
        self.calls.append(f"prepare:{len(ir_paths)}:{seed}")
        if self.fail_in == "prepare":
            raise RuntimeError("engine exploded while building the scenario")

    def step_until(self, target_time_s: float) -> None:
        self.calls.append(f"step_until:{target_time_s:g}")
        if self.fail_in == "step_until":
            raise RuntimeError("engine exploded while advancing virtual time")

    def snapshot_views(self, target_ids: Sequence[str]) -> dict[str, SimViewSnapshot]:
        return {
            target_id: SimViewSnapshot(sim_time_s=0.0, target_id=target_id)
            for target_id in target_ids
        }

    def apply_knob_commit(self, commit: ScheduledKnobCommit) -> None:
        self.calls.append(f"apply_knob_commit:{commit.knob_id}@{commit.apply_at_s:g}")
        self.commits.append(commit)

    def collect_results(self) -> SimulationRunOutput:
        self.calls.append("collect_results")
        if self.fail_in == "collect_results":
            raise RuntimeError("engine exploded while collecting results")
        return self.output

    def close(self) -> None:
        self.calls.append("close")


# --------------------------------------------------------------------------
# Physics reference values and trace helpers
# --------------------------------------------------------------------------


def free_space_path_loss_db(distance_m: float, frequency_hz: float) -> float:
    return 20.0 * math.log10(4.0 * math.pi * distance_m * frequency_hz / SPEED_OF_LIGHT_MPS)


def log_distance_path_loss_db(
    distance_m: float,
    frequency_hz: float,
    *,
    exponent: float = 3.0,
    reference_distance_m: float = 1.0,
) -> float:
    reference = free_space_path_loss_db(reference_distance_m, frequency_hz)
    return reference + 10.0 * exponent * math.log10(distance_m / reference_distance_m)


def noise_dbm(
    bandwidth_hz: float,
    *,
    noise_figure_db: float = 5.0,
    ambient_psd_dbm_hz: float = -174.0,
) -> float:
    return float(ambient_psd_dbm_hz + 10.0 * math.log10(bandwidth_hz) + noise_figure_db)


def db_to_linear(db: float) -> float:
    return float(10.0 ** (db / 10.0))


def linear_to_db(linear: float) -> float:
    return float(10.0 * math.log10(linear))


MAC_FAILURES = frozenset(
    {
        FailureReasonCode.UNREGISTERED,
        FailureReasonCode.NO_ROUTE,
        FailureReasonCode.NO_SLOT,
        FailureReasonCode.HALF_DUPLEX_BLOCKED,
        FailureReasonCode.LINK_OUTAGE,
        FailureReasonCode.NODE_FAILED,
    }
)
PHY_FAILURES = frozenset(
    {
        FailureReasonCode.HEADER_SYNC_FAILED,
        FailureReasonCode.LOW_SINR,
        FailureReasonCode.CRC_FAILED,
        FailureReasonCode.JAMMING_DOMINANT,
    }
)
ALL_FAILURES = MAC_FAILURES | PHY_FAILURES | {FailureReasonCode.DATA_GAP_UNAVAILABLE}


def assert_close(actual: float | None, expected: float, *, tol: float = 1e-6) -> None:
    """Assert a measured value equals its analytical expectation within ``tol``."""
    assert actual is not None, f"expected {expected!r}, measured nothing"
    assert abs(actual - expected) <= tol, f"{actual!r} != {expected!r} (tolerance {tol:g})"


# --------------------------------------------------------------------------
# Seam S2 helpers
# --------------------------------------------------------------------------


def compile_plan(
    spec: ScenarioSpec,
    *artifacts: MaterializedIrArtifact,
    assets: Mapping[tuple[str, str], CollectedDataAsset] | None = None,
    plugins: Mapping[tuple[str, str], PluginManifest] | None = None,
    presets: Mapping[tuple[str, str], ScenarioPreset] | None = None,
) -> BuildPlan:
    """Compile ``spec`` through Seam S1 against the reference manifest and attach IR artifacts."""
    from wsim.compiler import compile_scenario

    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        presets=dict(presets or {}),
        plugins=dict(plugins or {}),
        assets=dict(assets or {}),
    )
    return with_materialized_irs(plan, *artifacts)


def store_plan(plan: BuildPlan, store: ArtifactStore) -> BuildPlan:
    """Persist ``plan`` so runs that reference it can be recorded."""
    store.save_build_plan(plan)
    return plan


def run(plan: BuildPlan, store: ArtifactStore, **kwargs: Any) -> RunManifest:
    """Execute ``plan`` on the reference engine through Seam S2."""
    from wsim.engine_ref import ReferenceDiscreteEventAdapter
    from wsim.runtime import run_simulation

    return run_simulation(plan, ReferenceDiscreteEventAdapter(), store, **kwargs)


def _stored(store: ArtifactStore, category: str, sha256: str) -> Path:
    from wsim.runtime.trace import trace_uri

    return store.verify_file_sha256(trace_uri(category, sha256), sha256)


def read_trace(manifest: RunManifest, store: ArtifactStore) -> tuple[PacketEventRecord, ...]:
    """Read back the packet trace a run archived."""
    from wsim.runtime import read_packet_trace_parquet

    sha256 = manifest.artifact_checksums["packet_trace"]
    return read_packet_trace_parquet(_stored(store, "packet_trace", sha256))


def read_events(manifest: RunManifest, store: ArtifactStore) -> tuple[Any, ...]:
    """Read back the engine event trace a run archived."""
    from wsim.runtime import read_event_trace_parquet

    sha256 = manifest.artifact_checksums["event_trace"]
    return read_event_trace_parquet(_stored(store, "event_trace", sha256))


def link_scenario(
    links: Sequence[tuple[str, str, str, str]],
    *,
    positions: Mapping[str, tuple[float, float, float]],
    stack: str = "mac.tdma.v1",
    distance_band: tuple[float, float] = ACCESS_BAND,
    duration_s: float = 1.0,
    tx_power_dbm: float = 20.0,
    slots: int = 10,
) -> ScenarioBuilder:
    """A builder with one single-interface profile per node named in ``links``."""
    builder = ScenarioBuilder("links", duration_s=duration_s).with_profiles(
        terminal_profile(stack=stack, tx_power_dbm=tx_power_dbm, band=distance_band)
    )
    for node_id, position in positions.items():
        builder.with_node(node_id, "terminal", position=position)
    for src, src_iface, dst, dst_iface in links:
        builder.with_link(src, src_iface, dst, dst_iface)
    return builder


# --------------------------------------------------------------------------
# Golden Case scenarios
# --------------------------------------------------------------------------

ALPHA_TERMINALS = [f"a{cluster}{index}" for cluster in range(4) for index in range(8)]
BRAVO_TERMINALS = [f"b{index:02d}" for index in range(24)]
RELAY_POSITIONS = {
    "r0": (0.0, 0.0),
    "r1": (400.0, 0.0),
    "r2": (0.0, 400.0),
    "r3": (400.0, 400.0),
}
GATEWAY_POSITIONS = {"g0": (200.0, 220.0), "g1": (200.0, 300.0)}
#: TDMA frame of GC-1: one TX slot per TDMA Radio Interface, so the access side is collision-free.
GC1_TDMA = {"frame_duration_s": 0.05, "slots_per_frame": 40}
GC1_CSMA = {"contention_window_slots": 31}


def heterogeneous_64_scenario(
    *, gateway_per_table_ref: str | None = None, duration_s: float = 2.0
) -> ScenarioSpec:
    """GC-1: 64 heterogeneous nodes (4 roles) with ~2N Logical Links around a TDMA/CSMA relay.

    Subnet ``alpha`` is a TDMA access network: 32 terminals reach 4 dual-interface relays over
    ``rf0``. Each relay bridges onto its CSMA ``rf1`` in the ``core`` backhaul band towards two
    gateways, which serve 24 CSMA terminals of subnet ``bravo``. Two passive monitors only
    listen. A flow from alpha to bravo therefore crosses three hops and two interfaces of one
    relay.
    """
    import math

    builder = ScenarioBuilder("heterogeneous-64", duration_s=duration_s)
    builder.with_propagation("prop.log_distance.v1", exponent=3.0)
    builder.with_profiles(
        terminal_profile("alpha-terminal", stack_params=GC1_TDMA, tx_power_dbm=20.0),
        relay_profile(
            "relay",
            access_band=ACCESS_BAND,
            backhaul_band=BACKHAUL_BAND,
            access_params=GC1_TDMA,
            backhaul_params=GC1_CSMA,
        ),
        terminal_profile(
            "gateway",
            stack="mac.csma.v1",
            band=BACKHAUL_BAND,
            tx_power_dbm=23.0,
            role=NodeRole.GATEWAY,
            per_table_ref=gateway_per_table_ref,
            stack_params=GC1_CSMA,
        ),
        terminal_profile(
            "bravo-terminal",
            stack="mac.csma.v1",
            band=BACKHAUL_BAND,
            tx_power_dbm=20.0,
            stack_params=GC1_CSMA,
        ),
        terminal_profile(
            "monitor", role=NodeRole.PASSIVE_MONITOR, tx_power_dbm=0.0, stack_params=GC1_TDMA
        ),
    )
    for relay_id, (center_x, center_y) in RELAY_POSITIONS.items():
        builder.with_node(relay_id, "relay", "alpha", "core", position=(center_x, center_y, 25.0))
    for cluster, relay_id in enumerate(RELAY_POSITIONS):
        center_x, center_y = RELAY_POSITIONS[relay_id]
        for index in range(8):
            terminal = f"a{cluster}{index}"
            angle = 2.0 * math.pi * index / 8.0
            builder.with_node(
                terminal,
                "alpha-terminal",
                "alpha",
                position=(
                    center_x + 60.0 * math.cos(angle),
                    center_y + 60.0 * math.sin(angle),
                    1.5,
                ),
            )
            builder.with_link(terminal, "rf0", relay_id, "rf0")
            builder.with_link(
                terminal, "rf0", f"a{cluster}{(index + 1) % 8}", "rf0", role=LinkRole.BACKUP
            )
    for gateway_id, (center_x, center_y) in GATEWAY_POSITIONS.items():
        builder.with_node(gateway_id, "gateway", "core", position=(center_x, center_y, 30.0))
        for relay_id in RELAY_POSITIONS:
            builder.with_link(relay_id, "rf1", gateway_id, "rf0", role=LinkRole.RELAY)
    builder.with_link("g0", "rf0", "g1", "rf0", role=LinkRole.BACKBONE)
    builder.with_link("g1", "rf0", "g0", "rf0", role=LinkRole.BACKBONE)
    for index, terminal in enumerate(BRAVO_TERMINALS):
        gateway_id = "g0" if index < 12 else "g1"
        center_x, center_y = GATEWAY_POSITIONS[gateway_id]
        angle = 2.0 * math.pi * (index % 12) / 12.0
        builder.with_node(
            terminal,
            "bravo-terminal",
            "bravo",
            position=(center_x + 70.0 * math.cos(angle), center_y + 70.0 * math.sin(angle), 1.5),
        )
        builder.with_link(gateway_id, "rf0", terminal, "rf0")
        neighbour = BRAVO_TERMINALS[(index + 1) % 12 if index < 12 else 12 + (index + 1) % 12]
        builder.with_link(terminal, "rf0", neighbour, "rf0", role=LinkRole.BACKUP)
    builder.with_node("m0", "monitor", "alpha", position=(30.0, 30.0, 10.0))
    builder.with_node("m1", "monitor", "alpha", position=(430.0, 430.0, 10.0))
    for terminal, monitor in (("a01", "m0"), ("a03", "m0"), ("a21", "m1"), ("a23", "m1")):
        builder.with_link(terminal, "rf0", monitor, "rf0", role=LinkRole.BACKUP)
    for index, (source, destination) in enumerate(
        [
            ("a00", "b00"),
            ("a10", "b06"),
            ("a20", "b13"),
            ("a30", "b19"),
            ("a05", "b22"),
            ("a25", "b08"),
        ]
    ):
        builder.with_flow(f"f{index}", source, destination, rate_pps=10.0)
    return builder.build()


def co_channel_scenario(
    *,
    with_interferer: bool = False,
    interferer_band: tuple[float, float] = ACCESS_BAND,
    interferer_distance_m: float = 100.0,
    with_jammer: bool = False,
    with_weak_interferer: bool = False,
    duration_s: float = 1.0,
    pruning: Mapping[str, Any] | None = None,
) -> ScenarioSpec:
    """GC-2: victim link ``a -> b`` with co-channel transmitters that share no Logical Link with it.

    ``a`` transmits in TDMA slot 0; so does every interferer, so their packets fully overlap the
    victim's. The interfering nodes talk only to their own receivers (``x -> y``, ``w -> z``).
    """
    slot = {"frame_duration_s": 0.05, "slots_per_frame": 10}
    builder = ScenarioBuilder("co-channel", duration_s=duration_s).with_profiles(
        terminal_profile("victim-a", stack_params={**slot, "tx_slots": [0]}),
        terminal_profile("victim-b", stack_params={**slot, "tx_slots": [5]}),
        terminal_profile("talker", band=interferer_band, stack_params={**slot, "tx_slots": [0]}),
        terminal_profile("listener", band=interferer_band, stack_params={**slot, "tx_slots": [6]}),
    )
    if with_jammer:
        builder.with_profiles(jammer_profile())
    builder.with_node("a", "victim-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "victim-b", position=(60.0, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("victim", "a", "b", rate_pps=10.0)
    if with_interferer:
        builder.with_node("x", "talker", position=(60.0 + interferer_distance_m, 0.0, 1.5))
        builder.with_node("y", "listener", position=(120.0 + interferer_distance_m, 0.0, 1.5))
        builder.with_link("x", "rf0", "y", "rf0")
        builder.with_flow("talker", "x", "y", rate_pps=20.0)  # one packet every TDMA frame
    if with_weak_interferer:
        # ~1072 m from the victim receiver: about -15 dB I/N, kept only by a lowered threshold.
        builder.with_node("w", "talker", position=(1132.0, 0.0, 1.5))
        builder.with_node("z", "listener", position=(1192.0, 0.0, 1.5))
        builder.with_link("w", "rf0", "z", "rf0")
        builder.with_flow("weak", "w", "z", rate_pps=20.0)
    if with_jammer:
        builder.with_node("j", "jammer", "red", position=(60.0, 80.0, 10.0))
        builder.with_jammer("barrage", "j")
    if pruning:
        builder.with_pruning(**pruning)
    return builder.build()


def assert_every_failure_is_classified(records: Sequence[PacketEventRecord], metrics: Any) -> None:
    """No packet is lost outside the chain: each record is a delivery or one classified failure."""
    assert all(record.failure_reason is None for record in records if record.delivered_hop)
    lost = [record for record in records if not record.delivered_hop]
    assert all(record.failure_reason in ALL_FAILURES for record in lost)
    counts: dict[str, int] = {}
    for record in lost:
        assert record.failure_reason is not None
        counts[record.failure_reason.value] = counts.get(record.failure_reason.value, 0) + 1
    assert metrics.failure_reason_counts == counts
    assert sum(counts.values()) == len(lost)


def coupling_pairs(adapter: Any) -> set[tuple[str, str]]:
    """``(transmitter, receiver)`` pairs of the adapter's current Interference Coupling graph."""
    return {(edge.src_id, edge.dst_id) for edge in adapter.coupling_edges()}


def value_of(record: PacketEventRecord, name: str) -> float:
    """A measured field of a packet record; the record must have been adjudicated."""
    value = getattr(record, name)
    assert value is not None, f"record {record.lineage.transmission_id} has no {name}"
    return float(value)


def store_channel_trace(
    store: ArtifactStore, rows: Sequence[Mapping[str, Any]], work_dir: Path
) -> MaterializedIrArtifact:
    """Write channel-trace rows as a canonical CHANNEL_TRACE_TENSOR IR and archive them."""
    return store_ir(
        store, MaterializedIrKind.CHANNEL_TRACE_TENSOR, channel_trace_table(rows), work_dir
    )


def measured_link_scenario(
    *,
    asset: CollectedDataAsset,
    mode: ChannelAuthorityMode,
    propagation: str = "prop.log_distance.v1",
    distance_m: float = 60.0,
    with_interferer: bool = False,
    interferer_band: tuple[float, float] = ACCESS_BAND,
    interferer_distance_m: float = 100.0,
    with_jammer: bool = False,
    per_table_ref: str | None = None,
    talker_measured: bool = False,
    gap_policy: GapPolicy = GapPolicy.FAIL_FAST,
    out_of_range_policy: OutOfRangePolicy = OutOfRangePolicy.FAIL_FAST,
    duration_s: float = 1.0,
) -> ScenarioSpec:
    """GC-3: a measured link ``a -> b`` and the co-channel sources whose interference it must add.

    ``propagation`` is the environment model: a synthetic one supplies the coupling loss of the
    interferers; ``prop.passthrough.v1`` must then declare ``interference_coupling_exponent``.
    With ``talker_measured`` the co-channel talker's own link ``x -> y`` is measured as well,
    which a passthrough environment requires of every receiver.
    """
    slot = {"frame_duration_s": 0.05, "slots_per_frame": 10}
    # Under a passthrough environment every receiver needs a traced loss, the talker's included.
    talker_mode = mode if talker_measured else ChannelAuthorityMode.PHYSICAL_MODEL
    builder = ScenarioBuilder("measured-link", duration_s=duration_s).with_profiles(
        terminal_profile(
            "measured-a",
            stack_params={**slot, "tx_slots": [0]},
            channel_mode=mode,
            per_table_ref=per_table_ref,
        ),
        terminal_profile(
            "measured-b",
            stack_params={**slot, "tx_slots": [5]},
            channel_mode=mode,
            per_table_ref=per_table_ref,
        ),
        terminal_profile(
            "talker",
            band=interferer_band,
            stack_params={**slot, "tx_slots": [0]},
            channel_mode=talker_mode,
        ),
        terminal_profile(
            "listener",
            band=interferer_band,
            stack_params={**slot, "tx_slots": [6]},
            channel_mode=talker_mode,
        ),
    )
    if propagation == "prop.passthrough.v1":
        builder.with_propagation(propagation, interference_coupling_exponent=3.0)
    else:
        builder.with_propagation(propagation, exponent=3.0)
    if with_jammer:
        builder.with_profiles(jammer_profile())
    builder.with_node("a", "measured-a", position=(0.0, 0.0, 1.5))
    builder.with_node("b", "measured-b", position=(distance_m, 0.0, 1.5))
    builder.with_link("a", "rf0", "b", "rf0")
    builder.with_flow("victim", "a", "b", rate_pps=10.0)
    if with_interferer:
        builder.with_node("x", "talker", position=(distance_m + interferer_distance_m, 0.0, 1.5))
        builder.with_node(
            "y", "listener", position=(distance_m + interferer_distance_m + 60.0, 0.0, 1.5)
        )
        builder.with_link("x", "rf0", "y", "rf0")
        builder.with_flow("talker", "x", "y", rate_pps=20.0)
    if with_jammer:
        builder.with_node("j", "jammer", "red", position=(distance_m, 80.0, 10.0))
        builder.with_jammer("barrage", "j")
    covered = ("a", "b", "x", "y") if with_interferer and talker_measured else ("a", "b")
    builder.with_trace_binding(
        asset, covered, gap_policy=gap_policy, out_of_range_policy=out_of_range_policy
    )
    return builder.build()


def measured_asset(
    *,
    reference_power: bool = False,
    noise_plus_interference: bool = False,
    full_psd: bool = False,
) -> CollectedDataAsset:
    """A LINK_LOSS_OR_SNR asset for the measured link, declaring the measurements it carries."""
    return trace_asset(
        asset_id="measured-link-01",
        reference_power=reference_power,
        noise_plus_interference=noise_plus_interference,
        full_psd=full_psd,
    )


def constant_loss_rows(
    loss_db: float, *, until_s: float = 1.0, links: Sequence[tuple[str, str]] = (("a", "b"),)
) -> list[dict[str, Any]]:
    """One path-loss sample per link at the start and one at the end of ``[0, until_s]``."""
    return [
        trace_row(src, dst, time_s, path_loss_db=loss_db)
        for src, dst in links
        for time_s in (0.0, until_s)
    ]
