"""Frozen FastAPI Remote Job Gateway DTOs (DGX Spark <-> x64+5090 compute host)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    ConfigDict,
    Field,
    NonNegativeFloat,
    PositiveFloat,
    PositiveInt,
    StrictBool,
)

from wsim.contracts.enums import (
    CpuArch,
    DataAssetKind,
    EngineBackendKind,
    JobKind,
    JobStatus,
    ReplayMode,
    VenueKind,
)
from wsim.contracts.models import (
    BuildPlan,
    ControlAction,
    ExperimentSpec,
    FrozenModel,
    PacketEventRecord,
    RunManifest,
    ScenarioPreset,
    ScenarioSpec,
    SimulationMetricsSummary,
)
from wsim.contracts.realtime import RealtimePollerConfig, RealtimeStreamConfig
from wsim.contracts.twin import (
    AlgorithmBenchmarkInput,
    AlgorithmBenchmarkResult,
    AlgorithmSummary,
    CoverageGridSpec,
    EngineBackendStatus,
    Sha256Hex,
    TerminologyProfile,
    TwinFrozenModel,
    TwinSceneBundle,
    TwinSnapshot,
    TwinVenue,
    TwinVenueRef,
)


class ErrorEnvelope(FrozenModel):
    error_code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class HealthResponse(FrozenModel):
    status: str = "ok"
    host_arch: CpuArch
    gpu_model: str | None = None
    gpu_worker_slots: int = 1


class PresetCreateRequest(FrozenModel):
    preset: ScenarioPreset


class PresetSummary(FrozenModel):
    preset_id: str
    version: str
    sha256: str


class ValidateRequest(FrozenModel):
    scenario: ScenarioSpec
    no_cache: bool = False


class ValidateResponse(FrozenModel):
    valid: bool
    build_plan: BuildPlan | None = None
    error: ErrorEnvelope | None = None


class ScenarioGenerateRequest(FrozenModel):
    """The parameters of the platform's scenario generator; every one may be left out.

    The parameters are those of the generator's own declared rules (the ``config_schema`` of
    ``plugins_examples.mesh_scenario_generator``), so a parameter the generator does not know
    and a value it cannot work with are both refused here, before anything is generated.
    """

    model_config = ConfigDict(extra="forbid")

    scenario_id: str | None = Field(default=None, min_length=1)
    clusters: int | None = Field(default=None, ge=1)
    terminals_per_cluster: int | None = Field(default=None, ge=1)
    bravo_terminals: int | None = Field(default=None, ge=0)
    gateways: int | None = Field(default=None, ge=1)
    monitors: int | None = Field(default=None, ge=0)
    duration_s: float | None = Field(default=None, gt=0.0)
    base_seed: int | None = Field(default=None, ge=0)
    position_jitter_m: float | None = Field(default=None, ge=0.0, le=5.0)
    # A switch is a switch: "yes" or "true" as text is refused, not read as a flag that is on.
    with_jammer: StrictBool | None = None
    jammer_start_s: float | None = Field(default=None, ge=0.0)
    directional_backhaul: StrictBool | None = None
    control: Literal["none", "marl_power"] | None = None


class ScenarioGenerateResponse(FrozenModel):
    scenario: ScenarioSpec
    parameters: dict[str, Any]


class JobSubmitRequest(FrozenModel):
    job_kind: JobKind
    submitted_host: str = "dgx-spark"
    scenario: ScenarioSpec | None = None
    experiment: ExperimentSpec | None = None
    parent_run_id: str | None = None
    replay_mode: ReplayMode = ReplayMode.LIVE_REEXEC
    no_cache: bool = False
    # The Digital Twin (ADR-0013). Every field below has a default, so that a submission made
    # before it existed asks for what it always asked for.
    engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF
    """The engine to run the job on. A name the platform does not have is refused here."""
    venue_ref: str | None = None
    """The ``Twin Venue`` to run the scenario in, as ``venue_id@version``."""
    window_ms: int = Field(default=100, gt=0)
    """Length of the statistics windows to aggregate the run into, in milliseconds."""
    checkpoint_run_id: str | None = Field(default=None, min_length=1)
    """A finished run whose checkpoint the new run starts from, when the engine keeps one."""
    checkpoint_time_s: float | None = Field(default=None, ge=0.0)
    """The virtual time of that checkpoint; ``None`` to start from the first one there is."""


class JobResponse(FrozenModel):
    job_id: str
    idempotency_key: str
    job_kind: JobKind
    status: JobStatus
    target_ref_id: str = ""
    submitted_host: str = "local"
    error_code: str | None = None
    result: dict[str, Any] = Field(default_factory=dict)
    submitted_by_user_id: str | None = None
    """The user the job belongs to; ``None`` only for a job of the pre-console era."""


class SignInRequest(FrozenModel):
    """The credentials the console's sign-in page posts."""

    username: str
    password: str


class UserResponse(FrozenModel):
    """One account as the API answers it: never its ``password_hash``."""

    user_id: str
    username: str
    is_admin: bool
    is_active: bool
    created_at: str


class SignInResponse(FrozenModel):
    user: UserResponse


class UserCreateRequest(FrozenModel):
    """A new account an administrator opens."""

    username: str
    password: str
    is_admin: bool = False


class UserPatchRequest(FrozenModel):
    """The changes an administrator makes to an account; every field is optional."""

    password: str | None = None
    is_active: bool | None = None
    is_admin: bool | None = None


class AccessTokenCreateRequest(FrozenModel):
    """One access token of a user, named so its owner can tell it apart later."""

    name: str = Field(min_length=1)


class AccessTokenSummary(FrozenModel):
    """One access token as the API answers it: never its ``token_hash``."""

    token_id: str
    user_id: str
    name: str
    created_at: str
    last_used_at: str | None = None
    revoked_at: str | None = None


class AccessTokenCreatedResponse(FrozenModel):
    """A token just created: its record, and the value shown once, never stored."""

    token: AccessTokenSummary
    value: str


class AuditResponse(FrozenModel):
    """One append-only audit record as the audit page reads it."""

    record_id: int
    occurred_at: str
    user_id: str | None = None
    action: str
    outcome: str
    detail: dict[str, Any] = Field(default_factory=dict)


class RunResponse(FrozenModel):
    manifest: RunManifest


class RunMetricsResponse(FrozenModel):
    run_id: str
    confidence_level: str
    metrics: SimulationMetricsSummary
    analysis_reports: dict[str, Any] = Field(default_factory=dict)


class ReproduceRequest(FrozenModel):
    replay_mode: ReplayMode = ReplayMode.ACTION_LOG_REPLAY
    submitted_host: str = "dgx-spark"


# ---------------------------------------------------------------------------
# The Web Console: listings of what a user may see, and the data of one run
# ---------------------------------------------------------------------------


class ExperimentSummary(FrozenModel):
    """One experiment of the console's listing: its state and what became of its runs."""

    experiment_id: str
    status: str
    run_count: int
    succeeded_run_count: int
    submitted_by_user_id: str | None = None
    """The user the experiment belongs to; ``None`` only for one of the pre-console era."""
    created_at: str
    finished_at: str | None = None
    """When the experiment ended; ``None`` while it is still running."""


class ExperimentVariant(FrozenModel):
    """One run of an experiment's sweep, as the comparison table and the line chart read it."""

    variant_id: str
    index: int
    sweep_values: dict[str, Any] = Field(default_factory=dict)
    seed: int
    status: str
    run_id: str | None = None
    metrics: SimulationMetricsSummary | None = None
    error: ErrorEnvelope | None = None


class ExperimentDetail(FrozenModel):
    """One experiment with its variants: what the console's comparison view is drawn from."""

    experiment_id: str
    status: str
    scenario_id: str
    submitted_by_user_id: str | None = None
    created_at: str
    finished_at: str | None = None
    run_count: int
    succeeded_run_count: int
    variants: list[ExperimentVariant] = Field(default_factory=list)


class RunSummary(FrozenModel):
    """One run of the console's listing: what it was, how it ended, and what it measured."""

    run_id: str
    scenario_id: str
    experiment_id: str | None = None
    runner_state: str
    termination_reason: str
    confidence_level: str
    metrics: SimulationMetricsSummary = Field(default_factory=SimulationMetricsSummary)


class FailureReasonCount(FrozenModel):
    """How many hops of one run failed for one unified failure reason."""

    reason: str
    count: int


class SinrSeries(FrozenModel):
    """SINR over time as ``(time in seconds, effective SINR in dB)`` pairs, in trace order."""

    delivered: list[list[float]] = Field(default_factory=list)
    lost: list[list[float]] = Field(default_factory=list)


class RunChartsResponse(FrozenModel):
    """The data of a run's two charts, computed on the host from its packet trace."""

    run_id: str
    failure_reasons: list[FailureReasonCount] = Field(default_factory=list)
    sinr_over_time: SinrSeries = Field(default_factory=SinrSeries)


class ControlDecisionEntry(FrozenModel):
    """One control decision: when, by which policy instance, to which targets, writing what."""

    sim_time_s: float
    stage_name: str
    instance_id: str
    target_ids: list[str] = Field(default_factory=list)
    actions: list[ControlAction] = Field(default_factory=list)
    fallback_triggered: bool = False
    fallback_reason: str = ""


class ControlDecisionsPage(FrozenModel):
    """One page of a run's control decisions, offset into the run's control replay log."""

    run_id: str
    total: int
    offset: int
    entries: list[ControlDecisionEntry] = Field(default_factory=list)


class PacketTracePage(FrozenModel):
    """One page of a run's packet records, offset into the run's packet trace."""

    run_id: str
    total: int
    offset: int
    limit: int
    records: list[PacketEventRecord] = Field(default_factory=list)


class HostStatusResponse(FrozenModel):
    """How busy the compute host is, as its own counts tell it — no invented measurements."""

    host_arch: CpuArch
    gpu_model: str | None = None
    jobs_pending: int
    jobs_running: int
    max_job_workers: int
    gpu_worker_slots: int
    gpu_slots_in_use: int | None = None
    """Inference slots holding a batch right now; ``None`` when the gateway cannot tell."""


class AssetSummary(FrozenModel):
    """One Collected Data Asset as the console's asset page lists it.

    ``usable_as_measured_sinr_trace`` says whether the asset carries the fields a measured
    SINR trace needs — a reference signal power and a noise-plus-interference floor or a
    full PSD — which is what lets a ``MEASURED_SINR_TRACE`` Radio Interface superpose a
    delta PSD on it.
    """

    asset_id: str
    version: str
    kind: DataAssetKind
    sha256: str
    owner_user_id: str | None = None
    """The user the asset belongs to; ``None`` for an asset ingested from the command line,
    which belongs to the administrators."""

    created_at: str
    """When the asset was ingested, as UTC ISO-8601 text."""

    has_reference_signal_power_s: bool = False
    has_noise_plus_interference: bool = False
    has_full_psd: bool = False
    usable_as_measured_sinr_trace: bool = False


# ---------------------------------------------------------------------------
# The Digital Twin (ADR-0013): venues, scenes, sessions and snapshots; realtime streams and
# pollers; algorithm benchmarks; terminology profiles; the engine backends
#
# What a request carries and what an answer repeats is a contract model from
# ``wsim.contracts.twin`` or ``wsim.contracts.realtime``. A response adds only what the store
# knows and a document does not: who owns a record, the digest it is stored under, and when it
# was made. Each of these is a ``TwinFrozenModel``: a request and an answer are refused a number
# that is not finite, as the twin contracts they carry are.
# ---------------------------------------------------------------------------


class TwinVenueUpsertRequest(TwinFrozenModel):
    """A Twin Venue to store: a new version, or the same version written again."""

    venue: TwinVenue


class TwinVenueResponse(TwinFrozenModel):
    venue: TwinVenue
    sha256: Sha256Hex
    """The canonical digest of the venue, under which its version is stored."""
    owner_user_id: str | None = None
    """The user the venue belongs to; ``None`` for one the platform ships."""
    created_at: str


class TwinVenueSummary(TwinFrozenModel):
    """One venue of the venue page's listing."""

    venue_id: str
    version: str
    name: str
    kind: VenueKind
    sha256: Sha256Hex
    owner_user_id: str | None = None
    created_at: str


class TwinVenueListResponse(TwinFrozenModel):
    venues: list[TwinVenueSummary] = Field(default_factory=list)


class TwinSceneBundleSaveRequest(TwinFrozenModel):
    """A scene to save to the scene library under a name."""

    bundle: TwinSceneBundle


class TwinSceneBundleResponse(TwinFrozenModel):
    bundle: TwinSceneBundle
    sha256: Sha256Hex
    """The canonical digest of the scene, under which the library finds it again."""
    owner_user_id: str | None = None
    created_at: str


class TwinSceneBundleSummary(TwinFrozenModel):
    """One saved scene of the scene library's listing."""

    bundle_id: str
    name: str
    venue_id: str
    venue_version: str
    sha256: Sha256Hex
    owner_user_id: str | None = None
    created_at: str


class TwinSceneBundleListResponse(TwinFrozenModel):
    bundles: list[TwinSceneBundleSummary] = Field(default_factory=list)


class TwinSessionCreateRequest(TwinFrozenModel):
    """A twin session to open on a scene: the engine to run it on and its statistics windows."""

    bundle: TwinSceneBundle
    engine_backend: EngineBackendKind = EngineBackendKind.PYTHON_REF
    window_ms: PositiveInt = 100


class TwinSessionResponse(TwinFrozenModel):
    """A twin session as the workbench reads it back."""

    session_id: str
    owner_user_id: str | None = None
    engine_backend: EngineBackendKind
    window_ms: PositiveInt
    venue: TwinVenueRef
    latest_edit_seq: PositiveInt | None = None
    """The number of the newest edit the session has accepted; ``None`` before the first."""
    base_run_id: str | None = None
    created_at: str
    updated_at: str


class TwinSnapshotCreateRequest(TwinFrozenModel):
    """A snapshot to save: the session, the moment, and what was on screen."""

    session_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    run_id: str | None = None
    sim_time_s: NonNegativeFloat = 0.0
    state: dict[str, Any] = Field(default_factory=dict)


class TwinSnapshotResponse(TwinFrozenModel):
    snapshot: TwinSnapshot
    created_at: str


class TwinSnapshotListResponse(TwinFrozenModel):
    snapshots: list[TwinSnapshotResponse] = Field(default_factory=list)


class CoverageRecomputeRequest(TwinFrozenModel):
    """A request to compute a coverage field over a venue's grid, by one method."""

    venue_id: str = Field(min_length=1)
    grid: CoverageGridSpec


class AlgorithmBenchmarkRunRequest(TwinFrozenModel):
    """A request to run one benchmark algorithm on an input, with values for its parameters."""

    algorithm_id: str = Field(min_length=1)
    input: AlgorithmBenchmarkInput = Field(default_factory=AlgorithmBenchmarkInput)
    params: dict[str, Any] = Field(default_factory=dict)


class AlgorithmBenchmarkRunResponse(TwinFrozenModel):
    result: AlgorithmBenchmarkResult


class AlgorithmListResponse(TwinFrozenModel):
    """Every algorithm registered with the platform, as the comparison page offers them."""

    algorithms: list[AlgorithmSummary] = Field(default_factory=list)


class AlgorithmCompareResponse(TwinFrozenModel):
    """Several algorithms' results of one input, to read side by side."""

    results: list[AlgorithmBenchmarkResult] = Field(default_factory=list)


class RealtimeStreamUpsertRequest(TwinFrozenModel):
    """A realtime stream to configure: a new one, or an existing one written again."""

    config: RealtimeStreamConfig


class RealtimeStreamResponse(TwinFrozenModel):
    config: RealtimeStreamConfig
    created_at: str
    updated_at: str


class RealtimeStreamListResponse(TwinFrozenModel):
    streams: list[RealtimeStreamResponse] = Field(default_factory=list)


class RealtimePollerCreateRequest(TwinFrozenModel):
    """A poller for an Administrator to create. The gateway checks the address for a public host
    before it stores the poller."""

    config: RealtimePollerConfig


class RealtimePollerResponse(TwinFrozenModel):
    """One poller as the API answers it: never the value of a header, only the headers' names."""

    poller_id: str
    stream_id: str
    url: str
    poll_interval_ms: PositiveFloat
    timeout_ms: PositiveInt
    header_names: list[str] = Field(default_factory=list)
    enabled: bool = True
    created_at: str
    updated_at: str


class RealtimePollerListResponse(TwinFrozenModel):
    pollers: list[RealtimePollerResponse] = Field(default_factory=list)


class TerminologyProfileUpsertRequest(TwinFrozenModel):
    """A terminology profile to store: one the platform ships a new version of, or one imported."""

    profile: TerminologyProfile


class TerminologyProfileResponse(TwinFrozenModel):
    profile: TerminologyProfile
    sha256: Sha256Hex
    owner_user_id: str | None = None
    """The user the profile belongs to; ``None`` for one the platform ships."""
    created_at: str


class TerminologyProfileListResponse(TwinFrozenModel):
    profiles: list[TerminologyProfileResponse] = Field(default_factory=list)


class EngineBackendListResponse(TwinFrozenModel):
    """Every engine backend the platform knows, and whether this host can run it."""

    backends: list[EngineBackendStatus] = Field(default_factory=list)
