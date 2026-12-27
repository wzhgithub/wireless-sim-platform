"""Frozen domain enumerations and unified failure reason codes."""

from enum import StrEnum


class ApplyBoundary(StrEnum):
    NEXT_TX_BOUNDARY = "next_tx_boundary"
    NEXT_FRAME_BOUNDARY = "next_frame_boundary"
    IMMEDIATE_WITH_CHUNK_SPLIT = "immediate_with_chunk_split"


class DirtyGraphKind(StrEnum):
    NONE = "none"
    LOGICAL_GRAPH = "logical_graph"
    INTERFERENCE_GRAPH = "interference_graph"


class PrimitiveCategory(StrEnum):
    MAC = "mac"
    PHY = "phy"
    CHANNEL = "channel"
    ANTENNA = "antenna"
    MOBILITY = "mobility"
    TRAFFIC = "traffic"
    JAMMER = "jammer"
    FAULT = "fault"


class KnobTargetLevel(StrEnum):
    NODE = "node"
    INTERFACE = "interface"
    SUBNET = "subnet"
    GLOBAL = "global"


class ChannelAuthorityMode(StrEnum):
    PHYSICAL_MODEL = "physical_model"
    MEASURED_LOSS_TRACE = "measured_loss_trace"
    MEASURED_SINR_TRACE = "measured_sinr_trace"


class NodeRole(StrEnum):
    TERMINAL = "terminal"
    RELAY = "relay"
    GATEWAY = "gateway"
    PASSIVE_MONITOR = "passive_monitor"
    JAMMER = "jammer"
    #: A `Satellite Node` (ADR-0015): it moves along an `Orbit` and carries traffic between the
    #: ground and a `Constellation`. It is neither a relay nor a gateway: those the engine measures
    #: as base stations on the ground.
    SATELLITE = "satellite"


class LinkRole(StrEnum):
    ACCESS = "access"
    RELAY = "relay"
    BACKUP = "backup"
    BACKBONE = "backbone"
    #: A `Service Link`: the radio path between a `Satellite Node` and a `Terminal Node` (ADR-0015).
    SERVICE = "service"
    #: A `Feeder Link`: the radio path between a `Satellite Node` and a `Feeder Station`.
    FEEDER = "feeder"
    #: An `Inter-Satellite Link`: the path between two `Satellite Node`s that never reaches the
    #: ground.
    INTER_SATELLITE = "inter_satellite"


class DataAssetKind(StrEnum):
    TRAJECTORY_ATTITUDE = "trajectory_attitude"
    LINK_LOSS_OR_SNR = "link_loss_or_snr"
    INTERFERENCE_PSD = "interference_psd"
    PER_BLER_TABLE = "per_bler_table"
    #: A curve archived from an earlier simulation or field trial, kept to compare a run against.
    ARCHIVE_CURVE = "archive_curve"
    #: An `Ephemeris` — the place of each satellite at each simulation time — imported from a
    #: snapshot of two-line elements (ADR-0015).
    EPHEMERIS = "ephemeris"


class MaterializedIrKind(StrEnum):
    ANTENNA_GAIN_GRID = "antenna_gain_grid"
    CHANNEL_TRACE_TENSOR = "channel_trace_tensor"
    PER_LOOKUP_TABLE = "per_lookup_table"
    DISCRETE_EVENT_STREAM = "discrete_event_stream"


class ResampleRule(StrEnum):
    STEP_HOLD = "step_hold"
    LINEAR = "linear"
    NEAREST = "nearest"


class GapPolicy(StrEnum):
    FAIL_FAST = "fail_fast"
    HOLD_LAST = "hold_last"
    MARK_UNAVAILABLE = "mark_unavailable"
    FALLBACK_MODEL = "fallback_model"


class OutOfRangePolicy(StrEnum):
    FAIL_FAST = "fail_fast"
    CLAMP_UNSCALED = "clamp_unscaled"


class ConfidenceLevel(StrEnum):
    MEASURED_REPLAY = "measured_replay"
    HYBRID_CALIBRATED = "hybrid_calibrated"
    MODEL_ASSUMPTION = "model_assumption"
    EXTRAPOLATED_OR_FALLBACK = "extrapolated_or_fallback"


class ReplayMode(StrEnum):
    LIVE_REEXEC = "live_reexec"
    ACTION_LOG_REPLAY = "action_log_replay"


class OutputLevel(StrEnum):
    SUMMARY = "summary"
    SAMPLED_TRACE = "sampled_trace"
    DIAGNOSTIC_FULL = "diagnostic_full"


class TriggerKind(StrEnum):
    PERIODIC = "periodic"
    FRAME_BOUNDARY = "frame_boundary"
    WINDOWED_EVENT = "windowed_event"


class PluginKind(StrEnum):
    DATA_ADAPTER = "data_adapter"
    MATERIALIZED_MODEL = "materialized_model"
    SCENARIO_GENERATOR = "scenario_generator"
    CONTROL_POLICY = "control_policy"
    ANALYZER = "analyzer"
    #: An algorithm run alongside others on the same data, for the comparison page.
    ALGORITHM_BENCHMARK = "algorithm_benchmark"


class ExecutionIsolation(StrEnum):
    IN_PROCESS = "in_process"
    SUBPROCESS_IPC = "subprocess_ipc"
    SHARED_GPU_POOL = "shared_gpu_pool"


class ControlExecutionMode(StrEnum):
    CENTRALIZED = "centralized"
    PER_TARGET = "per_target"


class RunnerState(StrEnum):
    CREATED = "created"
    VALIDATING = "validating"
    VALIDATION_FAILED = "validation_failed"
    BUILDING_SCENARIO = "building_scenario"
    BUILD_FAILED = "build_failed"
    READY = "ready"
    RUNNING = "running"
    FINALIZING = "finalizing"
    SUCCEEDED = "succeeded"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    RUN_FAILED = "run_failed"
    ARTIFACT_FAILED = "artifact_failed"


class JobKind(StrEnum):
    SINGLE_RUN = "single_run"
    EXPERIMENT = "experiment"
    REPRODUCE = "reproduce"


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class CpuArch(StrEnum):
    LINUX_ARM64 = "linux/arm64"
    LINUX_AMD64 = "linux/amd64"
    DARWIN_X86_64 = "darwin/x86_64"
    DARWIN_ARM64 = "darwin/arm64"


class FailureReasonCode(StrEnum):
    """Unified failure reason codes separating MAC/topology from PHY adjudication."""

    # Logical link / MAC / routing
    UNREGISTERED = "UNREGISTERED"
    NO_ROUTE = "NO_ROUTE"
    NO_SLOT = "NO_SLOT"
    HALF_DUPLEX_BLOCKED = "HALF_DUPLEX_BLOCKED"
    LINK_OUTAGE = "LINK_OUTAGE"
    NODE_FAILED = "NODE_FAILED"
    # Unified per-packet adjudication chain (PHY)
    HEADER_SYNC_FAILED = "HEADER_SYNC_FAILED"
    LOW_SINR = "LOW_SINR"
    CRC_FAILED = "CRC_FAILED"
    JAMMING_DOMINANT = "JAMMING_DOMINANT"
    # Data asset / control fallback
    DATA_GAP_UNAVAILABLE = "DATA_GAP_UNAVAILABLE"
    CONTROL_TIMEOUT_FALLBACK = "CONTROL_TIMEOUT_FALLBACK"


class EngineBackendKind(StrEnum):
    """Which of the platform's two engine implementations runs a job (ADR-0013)."""

    #: The engine written in Python (``wsim.engine_ref``): the default, nothing to compile.
    PYTHON_REF = "python_ref"
    #: The containerized ``ns-3 + 5G-LENA`` engine, reached through the same seam.
    NS3_5G_LENA = "ns3_5g_lena"


class VenueKind(StrEnum):
    """What sort of place a ``TwinVenue`` describes."""

    CAMPUS_3D = "campus_3d"
    INDOOR_LAB = "indoor_lab"
    FACTORY = "factory"
    HIGH_SPEED_CORRIDOR = "high_speed_corridor"


class LoadLevel(StrEnum):
    """How a scenario's traffic stands against the capacity of its network (Q37).

    A ``Scenario Preset`` that is built in several levels states the one each of its scenarios
    was built for; the engine does not measure it, so a scenario that states none is unstated.
    """

    WITHIN_CAPACITY = "within_capacity"
    AT_THE_EDGE = "at_the_edge"
    OVER_CAPACITY = "over_capacity"


class RealtimeEventType(StrEnum):
    """The five kinds of ``RealtimeEvent`` of the Real-Time Event IDL v1."""

    KINEMATICS = "kinematics"
    RF_MEASUREMENT = "rf_measurement"
    LINK_TOPOLOGY = "link_topology"
    FAULT_OR_JAMMER = "fault_or_jammer"
    NODE_STATUS = "node_status"


class RealtimeSourceKind(StrEnum):
    """Where the events of a realtime stream come from."""

    LIVE_FIELD = "live_field"
    REPLAY = "replay"


class RealtimeEventStatus(StrEnum):
    """What the platform made of a ``RealtimeEvent`` once it tried to bind it to the scenario."""

    LIVE = "live"
    STALE = "stale"
    FUTURE = "future"
    REJECTED = "rejected"
