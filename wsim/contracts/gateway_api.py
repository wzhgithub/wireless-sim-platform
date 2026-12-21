"""Frozen FastAPI Remote Job Gateway DTOs (DGX Spark <-> x64+5090 compute host)."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from wsim.contracts.enums import CpuArch, JobKind, JobStatus, ReplayMode
from wsim.contracts.models import (
    BuildPlan,
    ExperimentSpec,
    FrozenModel,
    RunManifest,
    ScenarioPreset,
    ScenarioSpec,
    SimulationMetricsSummary,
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


class JobSubmitRequest(FrozenModel):
    job_kind: JobKind
    submitted_host: str = "dgx-spark"
    scenario: ScenarioSpec | None = None
    experiment: ExperimentSpec | None = None
    parent_run_id: str | None = None
    replay_mode: ReplayMode = ReplayMode.LIVE_REEXEC
    no_cache: bool = False


class JobResponse(FrozenModel):
    job_id: str
    idempotency_key: str
    job_kind: JobKind
    status: JobStatus
    target_ref_id: str = ""
    submitted_host: str = "local"
    error_code: str | None = None
    result: dict[str, Any] = Field(default_factory=dict)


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
