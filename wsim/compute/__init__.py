"""The compute layer the tensor kernels run on: one CUDA-first compute backend, one GPU budget."""

from wsim.compute.arbiter import ArbiterStats, GpuBudgetArbiter, GpuLease
from wsim.compute.backend import ComputeBackend, ComputeBackendKind, resolve_backend

__all__ = [
    "ArbiterStats",
    "ComputeBackend",
    "ComputeBackendKind",
    "GpuBudgetArbiter",
    "GpuLease",
    "resolve_backend",
]
