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
* :class:`ModelPolicy` / :func:`hand_device` / :func:`model_compute_device` — the interface by which
  a ``Control Policy Plugin`` says it computes with a model and is handed the device the host has
  (ADR-0016): CUDA where PyTorch reports it, the CPU elsewhere.
  :func:`cpu_compute_device` is the CPU of the same host, handed to a copy of a policy that never
  computes a batch.
"""

from wsim.gpu_pool.batched import DeterministicMlp, array_backend, stack_observations
from wsim.gpu_pool.device import (
    ComputeDevice,
    cpu_compute_device,
    detect_compute_device,
    model_compute_device,
)
from wsim.gpu_pool.model_policy import (
    ModelPolicy,
    ModelPolicyBinding,
    computes_with_model,
    hand_device,
)
from wsim.gpu_pool.pool import PolicyFactory, SharedGpuInferencePool

__all__ = [
    "ComputeDevice",
    "DeterministicMlp",
    "ModelPolicy",
    "ModelPolicyBinding",
    "PolicyFactory",
    "SharedGpuInferencePool",
    "array_backend",
    "computes_with_model",
    "cpu_compute_device",
    "detect_compute_device",
    "hand_device",
    "model_compute_device",
    "stack_observations",
]
