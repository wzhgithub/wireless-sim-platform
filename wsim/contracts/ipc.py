"""Frozen Tick-Batched IPC and Shared GPU Inference Worker Pool wire contracts."""

from __future__ import annotations

from typing import Any

from pydantic import Field

from wsim.contracts.enums import ControlExecutionMode
from wsim.contracts.models import ControlAction, FrozenModel, SimViewSnapshot


class TickBatchRequest(FrozenModel):
    """Single batched control invocation for all active targets at (sim_time_s, stage)."""

    request_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    instance_id: str = Field(min_length=1)
    plugin_id: str = Field(min_length=1)
    plugin_version: str = Field(min_length=1)
    stage_name: str = Field(min_length=1)
    execution_mode: ControlExecutionMode
    sim_time_s: float = Field(ge=0.0)
    target_views: dict[str, SimViewSnapshot]
    target_states: dict[str, Any] = Field(default_factory=dict)
    blackboard_snapshot: dict[str, Any] = Field(default_factory=dict)
    target_rng_seeds: dict[str, int] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    timeout_ms: int = Field(default=500, gt=0)


class TickBatchResponse(FrozenModel):
    """Batched control actions, updated states, and ControlBlackboard writes."""

    request_id: str = Field(min_length=1)
    actions_by_target: dict[str, ControlAction] = Field(default_factory=dict)
    updated_states_by_target: dict[str, Any] = Field(default_factory=dict)
    blackboard_writes: dict[str, Any] = Field(default_factory=dict)
    elapsed_ms: float = Field(default=0.0, ge=0.0)
    worker_slot_id: str = ""


class WorkerHealth(FrozenModel):
    worker_id: str = Field(min_length=1)
    ready: bool = True
    device: str = "cpu"
    active_requests: int = 0
    total_requests: int = 0


class GpuPoolStats(FrozenModel):
    max_slots: int = Field(ge=1)
    active_slots: int = Field(ge=0)
    peak_concurrent_slots: int = Field(ge=0)
    total_batches_served: int = Field(ge=0)
    total_targets_served: int = Field(ge=0)
