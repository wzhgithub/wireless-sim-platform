"""Frozen Protocol interfaces defining all five public seams and plugin contracts."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

from wsim.contracts.enums import MaterializedIrKind, ReplayMode
from wsim.contracts.ipc import GpuPoolStats, TickBatchRequest, TickBatchResponse
from wsim.contracts.models import (
    BindingMap,
    BuildPlan,
    CollectedDataAsset,
    ControlAction,
    ControlReplayEntry,
    DataAlignmentPolicy,
    EngineCapabilityManifest,
    ExperimentSpec,
    JobRecord,
    MaterializedIrArtifact,
    PluginManifest,
    RunManifest,
    ScenarioPreset,
    ScenarioSpec,
    ScheduledKnobCommit,
    SimulationRunOutput,
    SimViewSnapshot,
)
from wsim.contracts.twin import AlgorithmBenchmarkInput, AlgorithmBenchmarkResult


class DeterministicRng(Protocol):
    @property
    def stream_id(self) -> str: ...

    def random(self) -> float: ...

    def uniform(self, low: float, high: float) -> float: ...

    def gauss(self, mu: float, sigma: float) -> float: ...

    def integers(self, low: int, high: int) -> int: ...

    def fork(self, sub_key: str) -> DeterministicRng: ...


class ReadOnlyBlackboard(Protocol):
    def get(self, target_id: str, topic: str, default: Any = None) -> Any: ...

    def snapshot(self) -> dict[str, Any]: ...


class DataAdapterPlugin(Protocol):
    def convert(
        self,
        raw_uri: str,
        asset_id: str,
        version: str,
        binding: BindingMap,
        policy: DataAlignmentPolicy,
        out_dir: Path,
    ) -> CollectedDataAsset: ...


class MaterializedPlugin(Protocol):
    """Pure deterministic function compiling custom wireless models into Materialized IR."""

    def materialize(
        self,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        rng: DeterministicRng,
        out_dir: Path,
    ) -> tuple[MaterializedIrKind, Path, str]:
        """Return (ir_kind, artifact_path, ir_schema_version)."""
        ...


class ScenarioGeneratorPlugin(Protocol):
    def generate(self, params: dict[str, Any], rng: DeterministicRng) -> ScenarioSpec: ...


class ControlPolicyPlugin(Protocol):
    """Tick-Batched runtime control policy contract."""

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        """Return (actions_by_target, updated_states_by_target, blackboard_writes)."""
        ...

    def fallback_batch(
        self,
        sim_time_s: float,
        target_ids: tuple[str, ...],
        reason: str,
    ) -> dict[str, ControlAction]: ...


class AnalyzerPlugin(Protocol):
    def analyze(self, run_manifest: RunManifest, parquet_dir: Path) -> dict[str, Any]: ...


class ControlStepHook(Protocol):
    """Seam between SimulationRunner/Engine and the runtime Tick-Batched Control Bridge."""

    def next_decision_time(self, after_s: float, duration_s: float) -> float | None: ...

    def execute_decision_point(
        self,
        sim_time_s: float,
        engine: SimulationEngineAdapter,
    ) -> list[ScheduledKnobCommit]: ...

    def replay_entries(self) -> list[ControlReplayEntry]: ...

    def close(self) -> None: ...


class SimulationEngineAdapter(Protocol):
    """Unified engine seam implemented by ReferenceDiscreteEventAdapter."""

    def capability_manifest(self) -> EngineCapabilityManifest: ...

    def engine_image_digest(self) -> str: ...

    def prepare(
        self,
        build_plan: BuildPlan,
        ir_paths: dict[str, Path],
        seed: int,
    ) -> None: ...

    def step_until(self, target_time_s: float) -> None: ...

    def snapshot_views(self, target_ids: Sequence[str]) -> dict[str, SimViewSnapshot]: ...

    def apply_knob_commit(self, commit: ScheduledKnobCommit) -> None: ...

    def collect_results(self) -> SimulationRunOutput: ...

    def close(self) -> None: ...


class CheckpointableEngineAdapter(SimulationEngineAdapter, Protocol):
    """The engine seam as an engine keeps checkpoints: one that can save its state at the virtual
    time it has reached and take that state back.

    A live edit of a scene is recomputed from the checkpoint nearest before it rather than from
    the start, when the engine holds one. An engine that keeps none does not implement this, and
    is still an engine.

    ``load_checkpoint`` may be called at two moments. On an engine that is prepared and holding a
    run, it restores the state of that run. It may also be called before ``prepare``, on an engine
    that holds nothing yet: the engine then takes note of the checkpoint, and ``prepare`` starts
    the run from it. A backend that runs in another process, as the container of ``ns-3 +
    5G-LENA`` does, needs the second moment, because its checkpoint is mounted with the run's
    directory before the run is assembled. A caller that cannot tell which kind of engine it
    holds therefore calls ``load_checkpoint`` before ``prepare``, which both kinds take.
    """

    def save_checkpoint(self, out_path: Path) -> tuple[float, str]:
        """Write the engine's state to ``out_path``; return the virtual time it was taken at and
        the SHA-256 of what was written."""
        ...

    def load_checkpoint(self, checkpoint_path: Path, expected_sha256: str) -> float:
        """Restore the state a checkpoint holds, once its content matches ``expected_sha256``;
        return the virtual time it was taken at."""
        ...


class AlgorithmBenchmarkPlugin(Protocol):
    """An algorithm run on the platform's data beside other algorithms, for the comparison page.

    A plugin of this kind is registered under a ``PluginManifest`` of kind ``ALGORITHM_BENCHMARK``,
    whose ``config_schema`` describes ``params``: the comparison page draws its parameter
    controls from that schema. The same input, the same parameters and the same seed give the
    same result, on every host.
    """

    def run_benchmark(
        self,
        inputs: AlgorithmBenchmarkInput,
        params: dict[str, Any],
        rng: DeterministicRng,
    ) -> AlgorithmBenchmarkResult:
        """Run the algorithm on ``inputs`` with ``params``, drawing every random number it needs
        from ``rng``."""
        ...


class ArtifactStore(Protocol):
    """Authoritative SQLite + content-addressed artifact store seam."""

    def put_bytes(self, category: str, data: bytes, suffix: str = ".bin") -> tuple[str, str]:
        """Write immutable bytes under category; return (uri, sha256)."""
        ...

    def verify_file_sha256(self, uri: str, expected_sha256: str) -> Path: ...

    def register_asset(self, asset: CollectedDataAsset) -> None: ...

    def get_asset(self, asset_id: str, version: str) -> CollectedDataAsset: ...

    def register_preset(self, preset: ScenarioPreset) -> str: ...

    def get_preset(self, preset_id: str, version: str) -> ScenarioPreset: ...

    def list_presets(self) -> list[tuple[str, str, str]]: ...

    def register_plugin(self, manifest: PluginManifest) -> str: ...

    def get_plugin(self, plugin_id: str, version: str) -> PluginManifest: ...

    def get_cached_ir(self, cache_key_sha256: str) -> MaterializedIrArtifact | None: ...

    def put_cached_ir(
        self,
        artifact: MaterializedIrArtifact,
        plugin_id: str,
        plugin_version: str,
        hardware_profile_tag: str,
    ) -> None: ...

    def save_build_plan(self, plan: BuildPlan) -> None: ...

    def get_build_plan(self, build_plan_digest: str) -> BuildPlan: ...

    def save_experiment(self, spec: ExperimentSpec, status: str) -> None: ...

    def update_experiment_status(self, experiment_id: str, status: str) -> None: ...

    def save_run_manifest(self, manifest: RunManifest) -> None: ...

    def get_run_manifest(self, run_id: str) -> RunManifest: ...

    def list_runs(self, experiment_id: str | None = None) -> list[RunManifest]: ...

    def save_job(self, job: JobRecord) -> None: ...

    def get_job(self, job_id: str) -> JobRecord: ...

    def get_job_by_idempotency_key(self, idempotency_key: str) -> JobRecord | None: ...


class Materializer(Protocol):
    def resolve_or_materialize(
        self,
        plugin: MaterializedPlugin,
        manifest: PluginManifest,
        params: dict[str, Any],
        upstream_assets: dict[str, CollectedDataAsset],
        seed: int,
        hardware_profile_tag: str = "cpu-generic",
        no_cache: bool = False,
    ) -> MaterializedIrArtifact: ...


class GpuInferencePool(Protocol):
    def submit_batch(self, request: TickBatchRequest) -> TickBatchResponse: ...

    def stats(self) -> GpuPoolStats: ...

    def close(self) -> None: ...


class RunSimulator(Protocol):
    def __call__(
        self,
        build_plan: BuildPlan,
        engine_adapter: SimulationEngineAdapter,
        store: ArtifactStore,
        *,
        replay_mode: ReplayMode = ReplayMode.LIVE_REEXEC,
        parent_run_id: str | None = None,
        experiment_id: str | None = None,
        control_hook: ControlStepHook | None = None,
    ) -> RunManifest: ...
