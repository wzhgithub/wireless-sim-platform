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
