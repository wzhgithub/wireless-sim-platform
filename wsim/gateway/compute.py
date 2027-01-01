"""The compute host's GPU inference slots: bounded together, warm across jobs, and arbitrated.

:class:`HostGpuSlots` owns one persistent warm :class:`~wsim.gpu_pool.SharedGpuInferencePool` and
coordinates execution slots and VRAM leases through a :class:`~wsim.compute.GpuBudgetArbiter`
(ADR-0017). Model weights are loaded and bound to the accelerator once per slot and reused across
jobs, while each job receives a lightweight :class:`HostMultiplexedPool` lease bounded by
``min(slots, total_slots)`` that tracks its own batch statistics without tearing down the shared
host pool when the job finishes.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from wsim.compute.arbiter import ArbiterStats, GpuBudgetArbiter, default_gpu_arbiter
from wsim.contracts import GpuPoolStats
from wsim.contracts.errors import ControlTimeoutError
from wsim.contracts.ipc import TickBatchRequest, TickBatchResponse
from wsim.contracts.protocols import GpuInferencePool
from wsim.gpu_pool import (
    ComputeDevice,
    ModelPolicyBinding,
    PolicyFactory,
    SharedGpuInferencePool,
)

__all__ = ["HostGpuSlots", "HostMultiplexedPool"]


class HostGpuSlots:
    """The GPU inference slots of one compute host, kept warm and arbitrated across jobs."""

    def __init__(
        self,
        total_slots: int,
        *,
        policies: Mapping[tuple[str, str], PolicyFactory],
        device: ComputeDevice,
        arbiter: GpuBudgetArbiter | None = None,
    ) -> None:
        if total_slots < 1:
            raise ValueError("total_slots must be a positive integer")
        self.total_slots = total_slots
        self._policies = dict(policies)
        self._device = device
        self._arbiter = arbiter if arbiter is not None else GpuBudgetArbiter(max_slots=total_slots)
        self._warm_pool = SharedGpuInferencePool(
            max_slots=total_slots,
            policies=self._policies,
            device=self._device,
            pool_id=f"host-warm:{total_slots}",
        )
        self._lock = threading.Lock()
        self._in_use = 0

    @property
    def arbiter(self) -> GpuBudgetArbiter:
        """The ``GpuBudgetArbiter`` coordinating slots and VRAM for this host."""
        return self._arbiter

    def slots_in_use(self) -> int:
        """Exact count of inference batches currently holding a host slot."""
        with self._lock:
            return self._in_use

    def arbiter_stats(self) -> ArbiterStats:
        """Current telemetry snapshot of the underlying ``GpuBudgetArbiter``."""
        return self._arbiter.stats()

    def _enter_slot(self) -> None:
        with self._lock:
            self._in_use += 1

    def _leave_slot(self) -> None:
        with self._lock:
            self._in_use = max(self._in_use - 1, 0)

    def close(self) -> None:
        """Shut down the persistent warm host inference pool."""
        self._warm_pool.close()

    @contextmanager
    def job_pool(self, slots: int) -> Iterator[GpuInferencePool]:
        """A per-job inference lease bounded by ``min(slots, total_slots)`` on the warm pool.

        Closing the returned handle ends only the job's lease; the warm pool and loaded model
        weights stay resident for subsequent jobs.
        """
        granted = min(max(slots, 1), self.total_slots)
        pool = HostMultiplexedPool(
            self._warm_pool,
            self._arbiter,
            self.total_slots,
            job_slots=granted,
            on_enter=self._enter_slot,
            on_leave=self._leave_slot,
        )
        try:
            yield pool
        finally:
            pool.close()


class HostMultiplexedPool:
    """One job's inference pool: bounded by its own slot cap, served on the host's warm pool."""

    def __init__(
        self,
        pool: SharedGpuInferencePool,
        arbiter: GpuBudgetArbiter | None,
        host_slots: int,
        *,
        job_slots: int | None = None,
        on_enter: object = None,
        on_leave: object = None,
    ) -> None:
        self._pool = pool
        self._arbiter = arbiter if arbiter is not None else default_gpu_arbiter()
        self._host_slots = host_slots
        self._job_max_slots = host_slots if job_slots is None else min(job_slots, host_slots)
        self._job_permits = threading.BoundedSemaphore(self._job_max_slots)
        self._on_enter = on_enter if callable(on_enter) else None
        self._on_leave = on_leave if callable(on_leave) else None
        self._stats_lock = threading.Lock()
        self._active = 0
        self._peak = 0
        self._batches = 0
        self._targets = 0
        self._closed = False

    def submit_batch(
        self, request: TickBatchRequest, *, timeout_s: float | None = None
    ) -> TickBatchResponse:
        """Serve ``request`` once a job slot and host arbiter lease are free within budget."""
        budget_s = request.timeout_ms / 1000.0 if timeout_s is None else timeout_s
        if not budget_s > 0.0:
            raise ValueError("timeout_s must be positive: the host never waits without a bound")
        deadline = time.monotonic() + budget_s
        if not self._job_permits.acquire(timeout=budget_s):
            raise _saturated(request, budget_s, self._host_slots)
        try:
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0.0:
                raise _saturated(request, budget_s, self._host_slots)
            try:
                lease = self._arbiter.acquire(0, timeout_s=remaining_s)
            except ControlTimeoutError as error:
                raise _saturated(request, budget_s, self._host_slots) from error
            with lease:
                if self._on_enter is not None:
                    self._on_enter()
                with self._stats_lock:
                    self._active += 1
                    self._peak = max(self._peak, self._active)
                try:
                    rem = deadline - time.monotonic()
                    if rem <= 0.0:
                        raise _saturated(request, budget_s, self._host_slots)
                    response = self._pool.submit_batch(request, timeout_s=rem)
                    with self._stats_lock:
                        self._batches += 1
                        self._targets += len(request.target_views)
                    return response
                finally:
                    with self._stats_lock:
                        self._active -= 1
                    if self._on_leave is not None:
                        self._on_leave()
        finally:
            self._job_permits.release()

    def stats(self) -> GpuPoolStats:
        with self._stats_lock:
            return GpuPoolStats(
                max_slots=self._job_max_slots,
                active_slots=self._active,
                peak_concurrent_slots=self._peak,
                total_batches_served=self._batches,
                total_targets_served=self._targets,
            )

    def model_policies(self) -> dict[tuple[str, str], ModelPolicyBinding]:
        """Device and weight digests bound by the warm host pool (recorded in ``RunManifest``)."""
        return self._pool.model_policies()

    def close(self) -> None:
        self._closed = True


def _saturated(request: TickBatchRequest, budget_s: float, host_slots: int) -> ControlTimeoutError:
    return ControlTimeoutError(
        f"all {host_slots} GPU inference slot(s) of this host stayed busy for"
        f" {budget_s * 1000.0:g} ms, so {request.request_id} could not be served",
        details={
            "reason": "host_gpu_slots_saturated",
            "request_id": request.request_id,
            "instance_id": request.instance_id,
            "host_gpu_worker_slots": host_slots,
        },
    )
