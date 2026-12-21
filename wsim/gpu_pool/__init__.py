"""Shared GPU Inference Pool (Seam S4): bounded inference slots multiplexed across Runners.

Public seams
------------
* :class:`SharedGpuInferencePool` — the ``GpuInferencePool`` every ``shared_gpu_pool`` control
  plugin is served by: at most ``max_slots`` batches in flight, one policy object per slot,
  accurate ``GpuPoolStats``, and responses that depend on nothing but the request.
* :func:`detect_compute_device` / :class:`ComputeDevice` — optional PyTorch / CUDA / CuPy
  detection for provenance; the runner itself never needs them.
* :func:`stack_observations`, :class:`DeterministicMlp`, :func:`array_backend` — the
  deterministic vectorised primitives a batched policy computes with (NumPy everywhere, CuPy where
  it is installed).
"""

from wsim.gpu_pool.batched import DeterministicMlp, array_backend, stack_observations
from wsim.gpu_pool.device import ComputeDevice, detect_compute_device
from wsim.gpu_pool.pool import PolicyFactory, SharedGpuInferencePool

__all__ = [
    "ComputeDevice",
    "DeterministicMlp",
    "PolicyFactory",
    "SharedGpuInferencePool",
    "array_backend",
    "detect_compute_device",
    "stack_observations",
]
