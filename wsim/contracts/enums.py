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


class LinkRole(StrEnum):
    ACCESS = "access"
    RELAY = "relay"
    BACKUP = "backup"
    BACKBONE = "backbone"


class DataAssetKind(StrEnum):
    TRAJECTORY_ATTITUDE = "trajectory_attitude"
    LINK_LOSS_OR_SNR = "link_loss_or_snr"
    INTERFERENCE_PSD = "interference_psd"
    PER_BLER_TABLE = "per_bler_table"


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
