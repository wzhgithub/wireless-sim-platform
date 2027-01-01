"""Frozen Pydantic v2 domain models and canonical digest utilities."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer

from wsim.contracts.enums import (
    ApplyBoundary,
    ChannelAuthorityMode,
    ConfidenceLevel,
    ControlExecutionMode,
    CpuArch,
    DataAssetKind,
    DirtyGraphKind,
    EngineBackendKind,
    ExecutionIsolation,
    FailureReasonCode,
    GapPolicy,
    JobKind,
    JobStatus,
    KnobTargetLevel,
    LinkRole,
    LoadLevel,
    MaterializedIrKind,
    NodeRole,
    OutOfRangePolicy,
    OutputLevel,
    PluginKind,
    PrimitiveCategory,
    ReplayMode,
    ResampleRule,
    RunnerState,
    TriggerKind,
)

if TYPE_CHECKING:
    # A ``Constellation`` is a document apart from the ``ScenarioSpec`` (ADR-0015) and is defined
    # beside the models of the twin, which import this module: it is named here as a string and
    # bound to the ``BuildPlan`` at the foot of ``wsim.contracts.constellation``.
    from wsim.contracts.constellation import Constellation, PayloadKind


class FrozenModel(BaseModel):
    """Immutable, strictly validated contract model (forbids unknown fields)."""

    model_config = ConfigDict(frozen=True, extra="forbid")


def _to_canonical_obj(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {
            str(k): _to_canonical_obj(v) for k, v in sorted(value.items(), key=lambda x: str(x[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_to_canonical_obj(v) for v in value]
    return value


def canonical_json_bytes(value: Any) -> bytes:
    """Serialize any model or JSON-compatible structure into deterministic UTF-8 JSON bytes."""
    normalized = _to_canonical_obj(value)
    return json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_canonical(value: Any) -> str:
    return sha256_bytes(canonical_json_bytes(value))


# ---------------------------------------------------------------------------
# 1. Engine Capability Manifest & Control Knobs
# ---------------------------------------------------------------------------


class PrimitiveSchema(FrozenModel):
    primitive_id: str = Field(min_length=1)
    category: PrimitiveCategory
    version: str = Field(min_length=1)
    params_json_schema: dict[str, Any] = Field(default_factory=dict)


class ControlKnobSpec(FrozenModel):
    knob_id: str = Field(min_length=1)
    value_json_schema: dict[str, Any] = Field(default_factory=dict)
    target_level: KnobTargetLevel
    apply_boundary: ApplyBoundary
    dirty_graphs: tuple[DirtyGraphKind, ...] = (DirtyGraphKind.NONE,)


class EngineCapabilityManifest(FrozenModel):
    """Versioned self-description exported by a Simulation Engine build."""

    engine_capability_api: str = Field(min_length=1)
    ns3_baseline_id: str = Field(min_length=1)
    cpu_arch: CpuArch
    supported_ir_versions: dict[MaterializedIrKind, str]
    primitives: tuple[PrimitiveSchema, ...]
    observables: dict[str, dict[str, Any]] = Field(default_factory=dict)
    knobs: tuple[ControlKnobSpec, ...] = ()


# ---------------------------------------------------------------------------
# 2. Heterogeneous Nodes, Dual-Graph, Channel Authority & First-Class Domains
# ---------------------------------------------------------------------------


class ModelSpecRef(FrozenModel):
    """Unified model slot pointing to an Engine Primitive or a Materialized Plugin."""

    type: str = Field(min_length=1)
    version: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


class RadioInterfaceSpec(FrozenModel):
    interface_id: str = Field(min_length=1)
    band_center_hz: float = Field(gt=0)
    bandwidth_hz: float = Field(gt=0)
    tx_power_dbm: float
    antenna: ModelSpecRef
    protocol_stack: ModelSpecRef
    per_table_ref: str | None = None
    channel_mode: ChannelAuthorityMode = ChannelAuthorityMode.PHYSICAL_MODEL
    extra_protocol_stacks: tuple[ModelSpecRef, ...] = ()
    # M5 additive per-interface overrides (ADR-0017). Omitted from canonical JSON while None so
    # earlier specs preserve their exact digests.
    propagation: ModelSpecRef | None = None
    noise_figure_db: float | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_interface_overrides(self, handler: SerializerFunctionWrapHandler) -> Any:
        written = handler(self)
        if isinstance(written, dict):
            if self.propagation is None:
                written.pop("propagation", None)
            if self.noise_figure_db is None:
                written.pop("noise_figure_db", None)
        return written


class NodeProfile(FrozenModel):
    profile_id: str = Field(min_length=1)
    role: NodeRole
    mobility: ModelSpecRef
    interfaces: tuple[RadioInterfaceSpec, ...] = Field(min_length=1)


class OrbitSlot(FrozenModel):
    """Which ``Satellite Node`` of a ``Constellation`` a node is: its place in an ``Orbital Shell``.

    The shell is named by ``shell_id``, and the satellite by its plane and its place in that plane,
    both counted from zero. Where that satellite is at each simulation time follows from the
    shell's own numbers and nothing else (ADR-0015, "Ephemerides").
    """

    shell_id: str = Field(min_length=1)
    plane_index: int = Field(ge=0)
    satellite_index: int = Field(ge=0)


class HeterogeneousNodeSpec(FrozenModel):
    node_id: str = Field(min_length=1)
    profile_id: str = Field(min_length=1)
    subnet_ids: tuple[str, ...] = ()
    position_m: tuple[float, float, float] = (0.0, 0.0, 0.0)
    metadata: dict[str, str] = Field(default_factory=dict)
    # Non-Terrestrial Networks (ADR-0015). While it is ``None`` the field is left out of what the
    # node writes, so that a node written before satellites keeps its digest.
    orbit: OrbitSlot | None = None
    """The satellite of the scenario's ``Constellation`` this node is.

    ``None`` for a node on the ground. A node that claims a satellite has no place of its own: its
    ``position_m`` stays at the origin and the engine takes its place from its ``Orbit``.
    """

    @model_serializer(mode="wrap")
    def _leave_out_an_orbit_the_node_does_not_claim(
        self, handler: SerializerFunctionWrapHandler
    ) -> Any:
        written = handler(self)
        if self.orbit is None and isinstance(written, dict):
            written.pop("orbit", None)
        return written


class LogicalLinkSpec(FrozenModel):
    link_id: str = Field(min_length=1)
    src_node_id: str = Field(min_length=1)
    src_interface_id: str = Field(min_length=1)
    dst_node_id: str = Field(min_length=1)
    dst_interface_id: str = Field(min_length=1)
    link_role: LinkRole = LinkRole.ACCESS


class InterferencePruningPolicy(FrozenModel):
    require_band_overlap: bool = True
    min_rx_interference_dbm: float | None = None
    min_i_over_n_db: float = -10.0
    max_distance_m: float | None = Field(default=None, gt=0)


class EnvironmentSpec(FrozenModel):
    propagation: ModelSpecRef
    noise_figure_db: float = 5.0
    ambient_psd_dbm_hz: float = -174.0
    # M5 additive fallback / hybrid propagation model (ADR-0017). Omitted when None so earlier
    # ScenarioSpec digests stay bit-identical.
    fallback_propagation: ModelSpecRef | None = None

    @model_serializer(mode="wrap")
    def _omit_unset_fallback_propagation(self, handler: SerializerFunctionWrapHandler) -> Any:
        written = handler(self)
        if self.fallback_propagation is None and isinstance(written, dict):
            written.pop("fallback_propagation", None)
        return written


class TrafficFlowSpec(FrozenModel):
    flow_id: str = Field(min_length=1)
    src_node_id: str = Field(min_length=1)
    dst_node_id: str = Field(min_length=1)
    model: ModelSpecRef
    start_s: float = Field(ge=0.0)
    stop_s: float = Field(gt=0.0)
    packet_size_bytes: int = Field(default=512, gt=0)
    mcs: int = Field(default=2, ge=0)


class JammerSpec(FrozenModel):
    jammer_id: str = Field(min_length=1)
    node_id: str = Field(min_length=1)
    interface_id: str = Field(min_length=1)
    waveform: ModelSpecRef
    start_s: float = Field(default=0.0, ge=0.0)
    stop_s: float | None = None


class InterfaceTargetRef(FrozenModel):
    node_id: str = Field(min_length=1)
    interface_id: str = Field(min_length=1)


class ControlScope(FrozenModel):
    """Explicit target scope expanded statically during BuildPlan compilation."""

    node_ids: tuple[str, ...] = ()
    interface_refs: tuple[InterfaceTargetRef, ...] = ()
    subnet_ids: tuple[str, ...] = ()
    roles: tuple[NodeRole, ...] = ()
    all_nodes: bool = False


class FaultSpec(FrozenModel):
    fault_id: str = Field(min_length=1)
    target_scope: ControlScope
    rule: ModelSpecRef


# ---------------------------------------------------------------------------
# 3. Collected Data Assets, 4 Canonical Materialized IRs & Cache
# ---------------------------------------------------------------------------


class DataAlignmentPolicy(FrozenModel):
    epoch_offset_s: float = 0.0
    resample: ResampleRule = ResampleRule.STEP_HOLD
    gap_policy: GapPolicy = GapPolicy.FAIL_FAST
    out_of_range_policy: OutOfRangePolicy = OutOfRangePolicy.FAIL_FAST


class BindingMap(FrozenModel):
    raw_to_node_id: dict[str, str] = Field(default_factory=dict)
    raw_to_interface_id: dict[str, str] = Field(default_factory=dict)
    raw_time_origin_iso: str = ""


class CollectedDataAsset(FrozenModel):
    asset_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    kind: DataAssetKind
    uri: str = Field(min_length=1)
    sha256: str = Field(min_length=64, max_length=64)
    schema_version: str = "1.0"
    unit_map: dict[str, str] = Field(default_factory=dict)
    has_reference_signal_power_s: bool = False
    has_noise_plus_interference: bool = False
    has_full_psd: bool = False
    source_note: str = ""


class DataBindingEntry(FrozenModel):
    asset_id: str = Field(min_length=1)
    asset_version: str = Field(min_length=1)
    binding_map: BindingMap = Field(default_factory=BindingMap)
    alignment: DataAlignmentPolicy = Field(default_factory=DataAlignmentPolicy)


class MaterializationCacheKey(FrozenModel):
    plugin_id: str = Field(min_length=1)
    plugin_version: str = Field(min_length=1)
    dependencies_lock_hash: str = Field(min_length=1)
    canonical_params_sha256: str = Field(min_length=64, max_length=64)
    upstream_asset_digests: tuple[str, ...] = ()
    materialization_seed: int = 0
    hardware_profile_tag: str = "cpu-generic"


class MaterializedIrArtifact(FrozenModel):
    ir_id: str = Field(min_length=1)
    kind: MaterializedIrKind
    ir_schema_version: str = "1.0"
    cache_key_sha256: str = Field(min_length=64, max_length=64)
    artifact_sha256: str = Field(min_length=64, max_length=64)
    uri: str = Field(min_length=1)
    cache_hit: bool = False


# ---------------------------------------------------------------------------
# 4. Plugins, Triggers, Presets, ScenarioSpec, ExperimentSpec, BuildPlan, RunManifest
# ---------------------------------------------------------------------------


class TriggerPolicy(FrozenModel):
    kind: TriggerKind
    interval_ms: float | None = Field(default=None, gt=0)
    event_kind: str | None = None
    min_cooldown_ms: float | None = Field(default=None, gt=0)


class PluginBinding(FrozenModel):
    instance_id: str = Field(min_length=1)
    plugin_id: str = Field(min_length=1)
    plugin_version: str = Field(min_length=1)
    scope: ControlScope = Field(default_factory=ControlScope)
    trigger: TriggerPolicy | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class StagePlacement(FrozenModel):
    stage_name: str = Field(min_length=1)
    after: tuple[str, ...] = ()
    before: tuple[str, ...] = ()


class PluginManifest(FrozenModel):
    plugin_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    kind: PluginKind
    isolation: ExecutionIsolation = ExecutionIsolation.IN_PROCESS
    entrypoint: str = Field(min_length=1)
    sdk_api: str = "1.0.0"
    engine_capability_api: str = ">=1.0.0,<2.0.0"
    config_schema: dict[str, Any] = Field(default_factory=dict)
    dependencies_lock_hash: str = Field(min_length=1)
    requires_primitives: tuple[str, ...] = ()
    requires_observables: tuple[str, ...] = ()
    requires_knobs: tuple[str, ...] = ()
    produces_ir_kind: MaterializedIrKind | None = None
    requires_gpu: bool = False
    execution_mode: ControlExecutionMode | None = None
    stage: StagePlacement | None = None
    writes_knobs: tuple[str, ...] = ()
    reads_blackboard_topics: tuple[str, ...] = ()
    writes_blackboard_topics: tuple[str, ...] = ()
    decision_delay_s: float = Field(default=0.0, ge=0.0)
    timeout_ms: int = Field(default=500, gt=0)


class LockedPlugin(FrozenModel):
    plugin_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    kind: PluginKind
    manifest_sha256: str = Field(min_length=64, max_length=64)
    dependencies_lock_hash: str = Field(min_length=1)


class PresetRef(FrozenModel):
    preset_id: str = Field(min_length=1)
    version: str = Field(min_length=1)


class ScenarioPreset(FrozenModel):
    """Declarative bundle composed strictly via stable-ID keyed merge/override."""

    preset_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    node_profiles: dict[str, NodeProfile] = Field(default_factory=dict)
    plugin_bindings: dict[str, PluginBinding] = Field(default_factory=dict)
    default_analyzers: dict[str, PluginBinding] = Field(default_factory=dict)
    remove_ids: dict[str, tuple[str, ...]] = Field(default_factory=dict)


class GroundOrigin(FrozenModel):
    """Where the origin of a scenario's positions stands on Earth.

    The engine reads a node's ``position_m`` in the frame of a place — metres from the origin,
    ``x`` to the east, ``y`` to the north and ``z`` up — and this says which place. The Earth is a
    sphere of 6,371 km, as in TR 38.811.
    """

    latitude_deg: float = Field(ge=-90.0, le=90.0)
    longitude_deg: float = Field(ge=-180.0, le=180.0)


class ScenarioSpec(FrozenModel):
    scenario_id: str = Field(min_length=1)
    version: str = "1.0.0"
    duration_s: float = Field(gt=0.0)
    preset_refs: tuple[PresetRef, ...] = ()
    environment: EnvironmentSpec
    node_profiles: dict[str, NodeProfile] = Field(default_factory=dict)
    nodes: dict[str, HeterogeneousNodeSpec] = Field(default_factory=dict)
    logical_links: dict[str, LogicalLinkSpec] = Field(default_factory=dict)
    traffic_flows: dict[str, TrafficFlowSpec] = Field(default_factory=dict)
    jammers: dict[str, JammerSpec] = Field(default_factory=dict)
    faults: dict[str, FaultSpec] = Field(default_factory=dict)
    interference_pruning: InterferencePruningPolicy = Field(
        default_factory=InterferencePruningPolicy
    )
    data_bindings: tuple[DataBindingEntry, ...] = ()
    plugin_bindings: dict[str, PluginBinding] = Field(default_factory=dict)
    remove_ids: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    output_level: OutputLevel = OutputLevel.SAMPLED_TRACE
    base_seed: int = 42
    # Data Origin (ADR-0016). The field has a default, and is left out of what a scenario writes
    # while it is ``False`` (by the serializer below), so that a scenario written before it reads
    # as it did and keeps the digest it had.
    requires_sionna_rt: bool = False
    """Whether the scenario requires Sionna RT to compute its channel.

    ``False`` unless set: the scenario compiles on every host, and each of its channel traces is
    computed by the tracer its binding names. ``True`` says the scenario requires Sionna RT. The
    compiler then checks that the host has it, as it checks the primitives the scenario requires,
    and refuses the scenario where Sionna RT is absent; nothing of it falls back to the built-in
    ray caster there. On a host that has Sionna RT nothing is rewritten either: a trace is
    computed by the tracer the scenario binds, and the Sionna RT adapter traces with Sionna RT by
    its own default.
    """
    # Non-Terrestrial Networks (ADR-0015). The fields are left out of what a scenario writes while
    # they are ``None``, as the run manifest leaves out its ``constellation_ref``, so that a
    # scenario written before satellites keeps the digest it had.
    constellation_ref: str | None = Field(default=None, pattern=r"\S")
    """The ``Constellation`` the scenario was made with, as ``constellation_id@version``.

    ``None`` for a scenario on the ground. The constellation is a document apart from the scenario,
    as a ``Twin Venue`` is; the compiler resolves the reference and writes the document on the
    ``BuildPlan``. A scenario that declares a ``Satellite Node`` must name one.
    """
    ground_origin: GroundOrigin | None = None
    """Where the origin of the scenario's ``position_m`` stands on Earth.

    ``None`` stands for the assumed place of the park — near 30° north and 120° east — which is
    where the venues of the twin are taken to stand (ADR-0015, "The ground"). A satellite scenario
    says so when it uses another place.
    """
    doppler_residual_hz: float | None = Field(default=None, allow_inf_nan=False)
    """What remains of the ``Carrier Doppler Shift`` on a ``Service Link`` after the terminal has
    compensated it, in hertz.

    ``None`` is zero: the terminal compensates the shift exactly. The value is a quantity a
    ``Control Policy Plugin`` reads beside the shift itself, as the observable
    ``satellite_carrier_doppler_residual_hz`` (ADR-0015, "Delay and Doppler"); it changes nothing
    the engine computes.
    """
    timing_advance_residual_s: float | None = Field(default=None, allow_inf_nan=False)
    """What remains of the timing advance after the terminal has compensated the round trip of its
    path, in seconds (Release 17; ADR-0015, "The timing of the radio interface").

    ``None`` is zero: the terminal computes its advance from its own position and the satellite's
    ephemeris exactly, and the gateway hears it in its frame. A value is an error of the terminal's
    advance: the gateway hears its uplink that much away from the frame, and a ``Control Policy
    Plugin`` reads it as the observable ``satellite_timing_advance_residual_s``. It applies to a
    Radio Interface that declares the timing under ``ntn_timing`` of its MAC primitive.
    """
    satellite_routing_interval_s: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)
    """How often the rule of routing of a ``Constellation`` with a ``Regenerative Payload`` is
    computed again, in seconds.

    ``None`` is one second: the engine computes each satellite's next hop towards each ``Feeder
    Station`` over the ``Inter-Satellite Link`` s at that cadence and not at every slot
    (ADR-0015, "Inter-satellite links and their routing"). The rule is the constellation's, never
    a ``Control Policy Plugin``'s; this says only how often it is looked at.
    """

    # The Load Level (Q37). The field has a default, and is left out of what a scenario writes
    # while it is ``None`` (by the serializer below), so that a scenario written before it reads
    # as it did and keeps the digest it had.
    load_level: LoadLevel | None = None
    """The ``Load Level`` the scenario's traffic was built for, when it states one (Q37); ``None``
    when it does not. The engine does not read it: it scales nothing, and a preset that offers
    several levels builds a scenario for each."""

    @model_serializer(mode="wrap")
    def _leave_out_what_a_scenario_does_not_name(
        self, handler: SerializerFunctionWrapHandler
    ) -> Any:
        written = handler(self)
        if isinstance(written, dict):
            if not self.requires_sionna_rt:
                written.pop("requires_sionna_rt", None)
            if self.constellation_ref is None:
                written.pop("constellation_ref", None)
            if self.ground_origin is None:
                written.pop("ground_origin", None)
            if self.doppler_residual_hz is None:
                written.pop("doppler_residual_hz", None)
            if self.timing_advance_residual_s is None:
                written.pop("timing_advance_residual_s", None)
            if self.satellite_routing_interval_s is None:
                written.pop("satellite_routing_interval_s", None)
            if self.load_level is None:
                written.pop("load_level", None)
        return written


class ExperimentSpec(FrozenModel):
    experiment_id: str = Field(min_length=1)
    scenario: ScenarioSpec
    sweep_params: dict[str, list[Any]] = Field(default_factory=dict)
    seed_list: tuple[int, ...] = (42,)
    max_cpu_workers: int = Field(default=4, ge=1)
    gpu_worker_slots: int = Field(default=1, ge=1)
    target_host: Literal["local", "compute_gateway"] = "local"
    baseline_run_id: str | None = None


class ControlStageSlot(FrozenModel):
    stage_name: str = Field(min_length=1)
    instance_ids: tuple[str, ...]


class BuildPlan(FrozenModel):
    """Deterministic execution blueprint compiled from ScenarioSpec + EngineCapabilityManifest."""

    build_plan_digest: str = Field(min_length=64, max_length=64)
    scenario_canonical_digest: str = Field(min_length=64, max_length=64)
    engine_capability_api: str = Field(min_length=1)
    expanded_scenario: ScenarioSpec
    creation_order: tuple[str, ...]
    resolved_plugins: tuple[LockedPlugin, ...] = ()
    resolved_assets: tuple[CollectedDataAsset, ...] = ()
    materialized_irs: tuple[MaterializedIrArtifact, ...] = ()
    control_dag: tuple[ControlStageSlot, ...] = ()
    scoped_knob_owners: dict[str, str] = Field(default_factory=dict)
    scoped_blackboard_owners: dict[str, str] = Field(default_factory=dict)
    confidence_level: ConfidenceLevel = ConfidenceLevel.MODEL_ASSUMPTION
    # Non-Terrestrial Networks (ADR-0015). Left out of what a plan writes while it is ``None``.
    constellation: Constellation | None = None
    """The ``Constellation`` the scenario named, as the compiler resolved it.

    ``None`` for a plan made on the ground. A plan carries the whole document and not only its
    reference, so that a run made from the plan — or reproduced from it — is made under the sky
    it was compiled under, whatever a preset says later. The constellation does not widen the
    ``ScenarioSpec``: it is a document apart, and this is where the two meet.
    """

    @model_serializer(mode="wrap")
    def _leave_out_a_constellation_the_plan_does_not_carry(
        self, handler: SerializerFunctionWrapHandler
    ) -> Any:
        written = handler(self)
        if self.constellation is None and isinstance(written, dict):
            written.pop("constellation", None)
        return written


# ---------------------------------------------------------------------------
# 5. Runtime State, Lineage, Actions, Replay & RunManifest
# ---------------------------------------------------------------------------


class PacketLineage(FrozenModel):
    flow_id: str = Field(min_length=1)
    flow_packet_id: str = Field(min_length=1)
    hop_id: int = Field(ge=0)
    transmission_id: str = Field(min_length=1)
    attempt_id: int = Field(ge=1)


class PacketEventRecord(FrozenModel):
    sim_time_s: float = Field(ge=0.0)
    lineage: PacketLineage
    src_node_id: str
    src_interface_id: str
    dst_node_id: str
    dst_interface_id: str
    delivered_hop: bool
    delivered_e2e: bool
    rx_power_dbm: float | None = None
    interference_dbm: float | None = None
    noise_dbm: float | None = None
    effective_sinr_db: float | None = None
    per: float | None = None
    failure_reason: FailureReasonCode | None = None
    rng_stream_id: str = ""


class ControlAction(FrozenModel):
    target_id: str = Field(min_length=1)
    knob_writes: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


class ScheduledKnobCommit(FrozenModel):
    apply_at_s: float = Field(ge=0.0)
    target_id: str = Field(min_length=1)
    knob_id: str = Field(min_length=1)
    value: Any
    apply_boundary: ApplyBoundary
    dirty_graphs: tuple[DirtyGraphKind, ...] = (DirtyGraphKind.NONE,)
    source_instance_id: str = Field(min_length=1)


class SimViewSnapshot(FrozenModel):
    sim_time_s: float = Field(ge=0.0)
    target_id: str = Field(min_length=1)
    node_metrics: dict[str, float] = Field(default_factory=dict)
    interface_state: dict[str, Any] = Field(default_factory=dict)
    queue_depth: int = 0
    recent_sinr_db: float | None = None
    recent_interference_dbm: float | None = None
    active_neighbors: tuple[str, ...] = ()
    extra: dict[str, Any] = Field(default_factory=dict)


class ControlReplayEntry(FrozenModel):
    sim_time_s: float = Field(ge=0.0)
    stage_name: str
    instance_id: str
    target_ids: tuple[str, ...]
    actions: tuple[ControlAction, ...] = ()
    blackboard_writes: dict[str, Any] = Field(default_factory=dict)
    fallback_triggered: bool = False
    fallback_reason: str = ""


class SimulationMetricsSummary(FrozenModel):
    total_e2e_packets_sent: int = 0
    total_e2e_packets_delivered: int = 0
    e2e_delivery_ratio: float = 0.0
    total_hop_transmissions: int = 0
    total_hop_successes: int = 0
    mean_e2e_delay_ms: float = 0.0
    mean_sinr_db: float | None = None
    failure_reason_counts: dict[str, int] = Field(default_factory=dict)
    interference_edges_evaluated: int = 0
    control_decisions_count: int = 0
    control_fallback_count: int = 0


class TerminalServiceRecord(FrozenModel):
    """The measures of one ``Terminal Node`` in a run over a ``Constellation`` (ADR-0015,
    "Consequences").

    A terminal has service while the ``Satellite Node`` that serves it is in sight of it — at or
    above the constellation's minimum elevation, with the Earth not between them — and one of its
    ``Beam`` s holds the terminal. That is when the satellite grants the terminal ``Physical
    Resource Block`` s and the terminal receives its power; a satellite in sight of a terminal
    that stands in none of its beams gives it neither, and the terminal has no service. The beams
    govern what the terminal is granted in both directions: an interface that schedules
    ``mac.prb_ofdma.v1``, the satellite's or the terminal's own, is given no block for a
    ``Service Link`` while no beam holds the terminal, and the terminal's packets wait for one. A
    terminal that transmits in slots of its own sends as its slots say, and the ``Unified
    Per-Packet Adjudication Chain`` judges its packets. Each beam
    covers a few tens of kilometres and moves with its satellite, so a terminal is held by a
    satellite's beams for seconds of a pass that lasts minutes. ``service_share`` is the share of
    the run's time it had service, ``served_s`` and ``no_service_s`` the seconds on each side,
    which add up to the run's duration. Its ``Cell Handover`` s by beam — passages from one
    ``Beam`` of its satellite to the next, as the beams sweep over it — and its ``Satellite
    Handover`` s are counted apart, in ``beam_handover_count`` and ``satellite_handover_count``.
    Its traffic is counted over the flows it is an end of: the packets sent, those that arrived
    intact at their final destination, the share lost, the rate at which the intact ones arrived
    (the ``Effective Throughput``) and their mean delay from generation to delivery.
    """

    node_id: str = Field(min_length=1)
    service_share: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)
    served_s: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    no_service_s: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    beam_handover_count: int = Field(default=0, ge=0)
    satellite_handover_count: int = Field(default=0, ge=0)
    packets_sent: int = Field(default=0, ge=0)
    packets_delivered: int = Field(default=0, ge=0)
    loss_ratio: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)
    throughput_bps: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    mean_delay_ms: float | None = Field(default=None, allow_inf_nan=False)
    # The timing of the radio interface (Release 17; ADR-0015). Every field has a default, so that
    # a record written before the timing was built reads as it did.
    uplink_harq_active_s: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    """The seconds of the run in which the terminal had a transport block of its uplink in flight
    or ready to send — the slot of its grant come — under the timing of Release 17. Zero for a
    terminal whose Radio Interface declares no timing."""
    uplink_harq_wait_s: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    """The seconds of the run in which the terminal had a transport block of its uplink ready and
    could send none: every HARQ process held one whose feedback had not come back. Zero for a
    terminal whose Radio Interface declares no timing."""
    uplink_harq_wait_share: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)
    """That time as a share of the seconds in which the terminal had a transport block to send."""
    downlink_harq_active_s: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    """The seconds of the run in which the gateway had a transport block for the terminal in flight
    or ready, under the timing of Release 17."""
    downlink_harq_wait_s: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)
    """The same as ``uplink_harq_wait_s``, for the transport blocks the gateway had for the
    terminal: every HARQ process of the downlink held one whose acknowledgement had not come
    back."""
    downlink_harq_wait_share: float = Field(default=0.0, ge=0.0, le=1.0, allow_inf_nan=False)


class SimulationRunOutput(FrozenModel):
    metrics_summary: SimulationMetricsSummary
    packet_records: tuple[PacketEventRecord, ...] = ()
    control_replay_entries: tuple[ControlReplayEntry, ...] = ()
    termination_reason: str = "completed"
    warnings: tuple[str, ...] = ()
    # Non-Terrestrial Networks (ADR-0015). Empty for a scenario on the ground, so that a run's
    # results are as they were.
    terminal_service: tuple[TerminalServiceRecord, ...] = ()
    """The measures of each terminal linked to a satellite, by node id."""


Tracer = Literal["sionna_rt", "builtin_ray_caster", "measured", "estimate"]
"""Who computed a channel trace or a ``Coverage Field`` — its ``Data Origin`` (ADR-0016): Sionna
RT, the built-in ray caster, a measurement, or an estimate by a model."""


class PolicyModelRecord(FrozenModel):
    """The device a ``Control Policy Plugin`` that computes with a model ran on (ADR-0016).

    A policy says it computes with a model by offering ``bind_device``; the platform then hands it
    the device the host has — CUDA where PyTorch reports it, the CPU elsewhere — and records here
    what it handed.
    """

    device: str = Field(min_length=1)
    """Where the policy's batch was computed: ``cuda:0`` or ``cpu``."""
    backend: str = Field(min_length=1)
    """What computed it there: ``torch-cuda``, ``torch-cpu`` or ``numpy``."""
    model_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    """The content digest of the weights the policy computed with, when it declares one."""


class RunManifest(FrozenModel):
    run_id: str = Field(min_length=1)
    scenario_id: str = Field(min_length=1)
    experiment_id: str | None = None
    parent_run_id: str | None = None
    engine_image_digest: str = Field(min_length=1)
    ns3_baseline_id: str = Field(min_length=1)
    engine_capability_api: str = Field(min_length=1)
    sdk_version: str = Field(min_length=1)
    cpu_arch: CpuArch
    gpu_model: str | None = None
    cuda_version: str | None = None
    replay_mode: ReplayMode = ReplayMode.LIVE_REEXEC
    scenario_canonical_digest: str = Field(min_length=64, max_length=64)
    build_plan_digest: str = Field(min_length=64, max_length=64)
    locked_plugins: tuple[LockedPlugin, ...] = ()
    asset_digests: dict[str, str] = Field(default_factory=dict)
    materialized_ir_digests: dict[str, str] = Field(default_factory=dict)
    rng_allocation_rule: str = "sha256(base_seed:stream_key)"
    base_seed: int = 42
    control_replay_log_uri: str | None = None
    pruning_threshold_snapshot: InterferencePruningPolicy = Field(
        default_factory=InterferencePruningPolicy
    )
    runner_state: RunnerState = RunnerState.SUCCEEDED
    termination_reason: str = "completed"
    confidence_level: ConfidenceLevel = ConfidenceLevel.MODEL_ASSUMPTION
    metrics_summary: SimulationMetricsSummary = Field(default_factory=SimulationMetricsSummary)
    artifact_checksums: dict[str, str] = Field(default_factory=dict)
    # The Digital Twin (ADR-0013). Every field below has a default, so that a manifest recorded
    # before it existed reads as it always did.
    engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF
    """Which engine implementation ran the run."""
    venue_ref: str | None = None
    """The ``Twin Venue`` the run was made in, as ``venue_id@version``.

    ``None`` for a run of a scenario alone.
    """
    window_ms: int = Field(default=100, gt=0)
    """Length of the statistics windows the playback aggregates a run into, in milliseconds."""
    # Non-Terrestrial Networks (ADR-0015). While a field here is empty — ``None`` or ``()`` — it
    # is left out of what the manifest writes: by the serializer below, and not by
    # ``Field(exclude_if=...)``, which only pydantic 2.12 and later understand where the project
    # declares 2.10. So a manifest recorded before satellites, or before the measures of service,
    # is written back as it was.
    constellation_ref: str | None = Field(default=None, pattern=r"\S")
    """The ``Constellation`` the run was made with, as ``constellation_id@version``.

    ``None`` for a run on the ground. The constellation itself is a document apart from the
    scenario, as a ``Twin Venue`` is, and is not written into the manifest.
    """
    terminal_service: tuple[TerminalServiceRecord, ...] = ()
    """The measures of each terminal linked to a satellite in the run (ADR-0015, "Consequences"):
    its share of time with service, its seconds without, its changes of beam and of satellite kept
    apart, and its throughput, delay and loss.

    Empty for a run on the ground, and then left out of what the manifest writes — as a
    constellation the run does not name is — so that a manifest recorded before the measures
    existed is written back as it was.
    """
    satellite_payload: PayloadKind | None = None
    """The payload of the satellites of the ``Constellation`` the run was made with: a
    ``Transparent Payload`` or a ``Regenerative Payload`` (ADR-0015, "Two payloads").

    ``None`` for a run on the ground, and then left out of what the manifest writes. A run over a
    ``Regenerative Payload`` is judged at the satellite and again on each leg beyond it, so a
    result names the payload it was made under.
    """
    # Data Origin (ADR-0016). Every field below has a default, so that a manifest recorded
    # before it existed reads as it always did.
    tracers: tuple[Tracer, ...] = ()
    """Who computed the channel traces the run used, each once, in alphabetical order.

    A run that used no channel trace computes its channel from its propagation model, and
    says ``estimate``. Empty only on a manifest recorded before this was written, or on that of
    a failed run whose traces could not be read, which the run's error says.
    """
    tracer_fallback_reasons: tuple[str, ...] = ()
    """Why a trace the scenario asked of Sionna RT was computed by the built-in ray caster
    instead, each reason once, in alphabetical order; empty when no trace fell back.

    The reasons are those of ``plugins_examples.sionna_rt_adapter``: Sionna RT not installed on
    the host, unable to trace the scene, or finding no path for a link of it. An invocation that
    switched Sionna RT off asked for the built-in ray caster, and is not a fallback.
    """
    # Batched AI inference (ADR-0016). Added with a default, so that a manifest recorded before it
    # existed reads as a run that scheduled no such policy.
    model_policies: dict[str, PolicyModelRecord] = Field(default_factory=dict)
    """``"plugin_id@version"`` -> the device each ``Control Policy Plugin`` that computes with a
    model ran on, and the digest of the weights it ran.

    Empty for a run that scheduled none.
    """

    @model_serializer(mode="wrap")
    def _leave_out_what_the_run_does_not_have(self, handler: SerializerFunctionWrapHandler) -> Any:
        written = handler(self)
        if isinstance(written, dict):
            if self.constellation_ref is None:
                written.pop("constellation_ref", None)
            if not self.terminal_service:
                written.pop("terminal_service", None)
            if self.satellite_payload is None:
                written.pop("satellite_payload", None)
        return written


class JobRecord(FrozenModel):
    job_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    job_kind: JobKind
    target_ref_id: str = ""
    submitted_host: str = "local"
    status: JobStatus = JobStatus.PENDING
    error_code: str | None = None
    result: dict[str, Any] = Field(default_factory=dict)
    # The user who submitted the job. None only for jobs created before the platform
    # had users; they belong to the first administrator once one exists.
    submitted_by_user_id: str | None = Field(default=None, min_length=1)
    # The Digital Twin (ADR-0013). Every field below has a default, so that a job recorded
    # before it existed reads as it always did.
    engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF
    """Which engine implementation the job asked for."""
    session_id: str | None = Field(default=None, min_length=1)
    """The twin session the job belongs to; ``None`` for a job submitted outside a session."""
    edit_seq: int | None = Field(default=None, ge=1)
    """The number of the session edit this job recomputes, counted from one; ``None`` for none."""
