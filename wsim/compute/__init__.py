"""The compute layer the tensor kernels run on: one CUDA-first compute backend, one GPU budget."""

from wsim.compute.arbiter import (
    ArbiterStats,
    GpuArbiterRegistry,
    GpuBudgetArbiter,
    GpuLease,
    acquire_host_gpu_lease,
    default_gpu_arbiter,
    set_default_gpu_arbiter,
)
from wsim.compute.backend import (
    ComputeBackend,
    ComputeBackendKind,
    cuda_memory_info,
    release_cuda_cache,
    resolve_backend,
    visible_cuda_devices,
)

__all__ = [
    "ArbiterStats",
    "ComputeBackend",
    "ComputeBackendKind",
    "GpuArbiterRegistry",
    "GpuBudgetArbiter",
    "GpuLease",
    "acquire_host_gpu_lease",
    "cuda_memory_info",
    "default_gpu_arbiter",
    "release_cuda_cache",
    "resolve_backend",
    "set_default_gpu_arbiter",
    "visible_cuda_devices",
]
