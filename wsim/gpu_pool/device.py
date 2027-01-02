"""Compute-device detection for the inference pool: PyTorch / CUDA are detected, never required.

The pool dispatches batches deterministically on a CPU/NumPy backend whatever host it runs on.
Heavy GPU frameworks stay optional: this module reports whether PyTorch, CUDA (or Apple MPS) and
CuPy are importable so a caller can record them as provenance — ``RunManifest.gpu_model``,
``RunManifest.cuda_version`` — without the runner environment depending on any of them.

Detection is read-only: it imports a framework when it is installed and asks it what hardware it
sees. It never allocates on a device, never raises, and never influences a decision.

A ``Control Policy Plugin`` that computes with a model is handed one of these devices
(:func:`model_compute_device`, ADR-0016): CUDA where PyTorch reports it and the CPU elsewhere. A
copy of a policy that never computes a batch — the one the control bridge keeps to answer a
pooled or isolated policy's fallbacks — is handed the CPU of the same host instead
(:func:`cpu_compute_device`), so that none of its weights go to the device outside the pool's
slots. Nothing here imports PyTorch when it is not installed.
"""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from types import ModuleType
from typing import Any

import numpy as np

#: Backends :func:`detect_compute_device` may report.
NUMPY_BACKEND = "numpy"
TORCH_CPU_BACKEND = "torch-cpu"
TORCH_CUDA_BACKEND = "torch-cuda"
TORCH_MPS_BACKEND = "torch-mps"


@dataclass(frozen=True)
class ComputeDevice:
    """What acceleration this host offers to batched inference, as far as it can be detected."""

    backend: str
    device: str
    gpu_model: str | None = None
    torch_version: str | None = None
    cuda_version: str | None = None
    cupy_version: str | None = None
    numpy_version: str = ""
    gpu_count: int = 0
    available_devices: tuple[str, ...] = ()

    def torch_device(self) -> Any:
        """The ``torch.device`` this names, when PyTorch is importable and this is one of its
        devices (``cuda:0``, ``cpu``); ``None`` when PyTorch is not installed.

        Making the object touches no hardware: a policy calls this once, when the platform hands
        it the device, and moves its weights and its batches there.
        """
        if not self.backend.startswith("torch-"):
            return None
        torch = _optional_module("torch")
        make = _answers(torch, "device") if torch is not None else None
        return make(self.device) if make is not None else None


def _text(value: object) -> str | None:
    return None if value is None else str(value)


def _answers(module: ModuleType, *path: str) -> Callable[..., object] | None:
    """``module.path.to.method`` when it is a callable, else ``None``."""
    target: object = module
    for name in path:
        target = getattr(target, name, None)
        if target is None:
            return None
    return target if callable(target) else None


def _try(call: Callable[[], object], default: object = None) -> object:
    try:
        return call()
    except Exception:
        return default


def _optional_module(name: str) -> ModuleType | None:
    """Import an optional framework; a missing or broken one counts as absent."""
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def detect_compute_device() -> ComputeDevice:
    """Describe the compute device a ``SharedGpuInferencePool`` runs on.

    The result is ``numpy`` unless PyTorch is installed, in which case it names the accelerator
    PyTorch reports (``cuda`` first, then Apple ``mps``, otherwise the CPU). Nothing here fails
    when a framework is missing or broken: an unusable optional framework is simply not reported.
    """
    detected = ComputeDevice(backend=NUMPY_BACKEND, device="cpu", numpy_version=np.__version__)
    torch = _optional_module("torch")
    if torch is not None:
        detected = _describe_torch(detected, torch)
    cupy = _optional_module("cupy")
    if cupy is not None:
        detected = replace(detected, cupy_version=_text(getattr(cupy, "__version__", None)))
    return detected


def visible_cuda_devices() -> tuple[str, ...]:
    """CUDA device strings visible to this process, respecting ``CUDA_VISIBLE_DEVICES``."""
    env_spec = os.environ.get("CUDA_VISIBLE_DEVICES")
    if env_spec is not None and env_spec.strip() in {"", "-1"}:
        return ()
    torch = _optional_module("torch")
    if torch is None:
        return ()
    cuda_available = _answers(torch, "cuda", "is_available")
    if cuda_available is None or not bool(_try(cuda_available, False)):
        return ()
    device_count = _answers(torch, "cuda", "device_count")
    raw_count = _try(device_count, 1) if device_count is not None else 1
    count = raw_count if isinstance(raw_count, int) else 1
    return tuple(f"cuda:{index}" for index in range(max(count, 0)))


def cuda_memory_info(device: str = "cuda:0") -> tuple[int, int] | None:
    """Return ``(free_bytes, total_bytes)`` for ``device`` when CUDA is active, else ``None``."""
    torch = _optional_module("torch")
    if torch is None:
        return None
    cuda_available = _answers(torch, "cuda", "is_available")
    if cuda_available is None or not bool(_try(cuda_available, False)):
        return None
    mem_get_info = _answers(torch, "cuda", "mem_get_info")
    if mem_get_info is None:
        return None
    result = _try(lambda: mem_get_info(device))
    if isinstance(result, tuple) and len(result) == 2:
        return int(result[0]), int(result[1])
    return None


def release_cuda_cache() -> bool:
    """Release cached PyTorch CUDA allocator blocks when CUDA is active; safe no-op elsewhere."""
    torch = _optional_module("torch")
    if torch is None:
        return False
    cuda_available = _answers(torch, "cuda", "is_available")
    if cuda_available is None or not bool(_try(cuda_available, False)):
        return False
    empty_cache = _answers(torch, "cuda", "empty_cache")
    if empty_cache is None:
        return False
    _try(empty_cache)
    return True


def _describe_torch(detected: ComputeDevice, torch: ModuleType) -> ComputeDevice:
    version = _text(getattr(torch, "__version__", None))
    cuda_version = _text(getattr(getattr(torch, "version", None), "cuda", None))
    cuda_available = _answers(torch, "cuda", "is_available")
    if cuda_available is not None and bool(_try(cuda_available, False)):
        device_count_fn = _answers(torch, "cuda", "device_count")
        raw_count = _try(device_count_fn, 1) if device_count_fn is not None else 1
        count = max(raw_count if isinstance(raw_count, int) else 1, 1)
        devices = tuple(f"cuda:{index}" for index in range(count))
        device_name = _answers(torch, "cuda", "get_device_name")
        name = _try(lambda: str(device_name(0))) if device_name is not None else None
        return ComputeDevice(
            backend=TORCH_CUDA_BACKEND,
            device=devices[0],
            gpu_model=_text(name),
            torch_version=version,
            cuda_version=cuda_version,
            numpy_version=detected.numpy_version,
            gpu_count=count,
            available_devices=devices,
        )
    mps_available = _answers(torch, "backends", "mps", "is_available")
    if mps_available is not None and bool(_try(mps_available, False)):
        return replace(detected, backend=TORCH_MPS_BACKEND, device="mps", torch_version=version)
    return replace(detected, backend=TORCH_CPU_BACKEND, torch_version=version)


def model_compute_device(detected: ComputeDevice | None = None) -> ComputeDevice:
    """The device a ``Control Policy Plugin`` that computes with a model is handed (ADR-0016).

    CUDA where PyTorch reports it, and the CPU elsewhere — with PyTorch where it is installed
    (``torch-cpu``), with NumPy where it is not (``numpy``). Apple's MPS, which
    :func:`detect_compute_device` reports for provenance, is not handed to a policy: the owner's
    decision names CUDA and the CPU, and a policy is to compute the same actions wherever it runs.

    ``detected`` is what :func:`detect_compute_device` found; it is detected here when not given.
    Nothing is raised: a framework that cannot be imported leaves the policy on the CPU.
    """
    if detected is None:
        detected = detect_compute_device()
    if detected.backend == TORCH_CUDA_BACKEND:
        return detected
    if detected.backend in (TORCH_CPU_BACKEND, TORCH_MPS_BACKEND):
        return replace(detected, backend=TORCH_CPU_BACKEND, device="cpu")
    return replace(detected, backend=NUMPY_BACKEND, device="cpu")


def cpu_compute_device(detected: ComputeDevice | None = None) -> ComputeDevice:
    """The CPU of the host ``detected`` describes, with the framework it has (ADR-0009).

    This is what a copy of a ``Control Policy Plugin`` that never computes a batch is handed. The
    control bridge builds one such copy for every policy whose batches are computed elsewhere —
    by the :class:`~wsim.gpu_pool.SharedGpuInferencePool`, by a worker process — to answer its
    fallbacks. Handed the host's device, that copy would move its weights to it, outside the
    pool's slots and for the life of the run, for nothing. The device is the one
    :func:`model_compute_device` hands with the accelerator left out: ``torch-cpu`` where PyTorch
    is installed, ``numpy`` where it is not.

    ``detected`` is what :func:`detect_compute_device` found, or a device a host hands its
    policies; it is detected here when not given. Nothing is raised.
    """
    if detected is None:
        detected = detect_compute_device()
    if detected.backend == TORCH_CUDA_BACKEND:
        detected = replace(
            detected, backend=TORCH_CPU_BACKEND, device="cpu", gpu_model=None, cuda_version=None
        )
    return model_compute_device(detected)
