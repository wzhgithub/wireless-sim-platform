"""The compute host's GPU inference slots: bounded together, shared fairly, accounted per job.

A job that runs ``shared_gpu_pool`` control policies gets an inference pool of its own — an
experiment one bounded by its ``gpu_worker_slots``, any other job one of a single slot — so a job
never exceeds the slots it asked for. Left at that, concurrent jobs would each claim their slots
and together exhaust the accelerator, which is the very thing ``gpu_worker_slots`` exists to
prevent (ADR-0009).

:class:`HostGpuSlots` is the host's answer. It owns a permit per GPU inference slot the host has
(:data:`HealthResponse.gpu_worker_slots`). Every pool it hands out takes one of those permits for
the time a batch is actually being served, and gives it back the moment the batch is done. So at
most that many batches run on the accelerator at any instant, whatever number of jobs hold pools;
jobs that need no accelerator never wait for a permit; and jobs time-multiplex the slots instead of
queueing behind one another.

Waiting for a permit spends the batch's own request budget, so a host whose slots stay busy makes
the control bridge take its fallback action exactly as a saturated single pool would — never a hang.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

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
    """The GPU inference slots of one compute host, lent to job pools batch by batch."""

    def __init__(
        self,
        total_slots: int,
        *,
        policies: Mapping[tuple[str, str], PolicyFactory],
        device: ComputeDevice,
    ) -> None:
        if total_slots < 1:
            raise ValueError("total_slots must be a positive integer")
        self.total_slots = total_slots
        self._policies = dict(policies)
        self._device = device
        self._permits = threading.Semaphore(total_slots)

    @contextmanager
    def job_pool(self, slots: int) -> Iterator[GpuInferencePool]:
        """An inference pool for the duration of one job, bounded by ``min(slots, total_slots)``.

        The pool is closed afterwards. A job asking for more slots than the host has gets all the
        host has.
        """
        granted = min(slots, self.total_slots)
        pool = HostMultiplexedPool(
            SharedGpuInferencePool(
                max_slots=granted,
                policies=self._policies,
                device=self._device,
                pool_id=f"host-slots:{granted}",
            ),
            self._permits,
            self.total_slots,
        )
        try:
            yield pool
        finally:
            pool.close()


class HostMultiplexedPool:
    """One job's inference pool: its own slot bound, served on the host's slots."""

    def __init__(
        self,
        pool: SharedGpuInferencePool,
        host_permits: threading.Semaphore,
        host_slots: int,
    ) -> None:
        self._pool = pool
        self._permits = host_permits
        self._host_slots = host_slots

    def submit_batch(
        self, request: TickBatchRequest, *, timeout_s: float | None = None
    ) -> TickBatchResponse:
        """Serve ``request`` once a host slot is free, within the batch's own time budget."""
        budget_s = request.timeout_ms / 1000.0 if timeout_s is None else timeout_s
        if not budget_s > 0.0:
            raise ValueError("timeout_s must be positive: the host never waits without a bound")
        deadline = time.monotonic() + budget_s
        if not self._permits.acquire(timeout=budget_s):
            raise _saturated(request, budget_s, self._host_slots)
        try:
            remaining_s = deadline - time.monotonic()
            if remaining_s <= 0.0:
                raise _saturated(request, budget_s, self._host_slots)
            return self._pool.submit_batch(request, timeout_s=remaining_s)
        finally:
            self._permits.release()

    def stats(self) -> GpuPoolStats:
        return self._pool.stats()

    def model_policies(self) -> dict[tuple[str, str], ModelPolicyBinding]:
        """What the pool served here handed each policy that computes with a model: the device and
        the digest of the weights, by ``(plugin_id, plugin_version)``.

        A run's manifest records this (``RunManifest.model_policies``), read through the control
        bridge after the run. Forwarded, the record names the device the pool actually computed
        the batches on — the device the gateway built this host's pools on, slot by slot; without
        it, the bridge would have to infer the device from what it sees of the host.
        """
        return self._pool.model_policies()

    def close(self) -> None:
        self._pool.close()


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
