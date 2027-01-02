"""The compute backend the tensor kernels run on: NVIDIA CUDA where there is one, NumPy elsewhere.

The platform computes on one GPU ecosystem, PyTorch on NVIDIA CUDA. :func:`resolve_backend` names
the compute backend a host gives the tensor kernels, and nothing else in ``wsim`` decides it
again. An NVIDIA CUDA Linux server gets ``"cuda"``. Every other machine, a developer's Mac among
them, gets ``"numpy"``, or PyTorch's CPU compute backend where a caller asks for that. Apple's MPS
is never used to compute with.

No host is left guessing, and none is lied to. A compute backend that is not CUDA carries the
``fallback_reason`` that says why, and its ``cache_tag`` cannot be mistaken for a CUDA one, so an
artefact computed on one device is never served as one computed on the other.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from types import ModuleType
from typing import Literal
from urllib.parse import quote

import numpy as np

from wsim.contracts.errors import EngineUnavailableError
from wsim.gpu_pool.device import (
    NUMPY_BACKEND,
    TORCH_CPU_BACKEND,
    TORCH_CUDA_BACKEND,
    TORCH_MPS_BACKEND,
    ComputeDevice,
    cuda_memory_info,
    detect_compute_device,
    release_cuda_cache,
    visible_cuda_devices,
)

__all__ = [
    "ComputeBackend",
    "ComputeBackendKind",
    "cuda_memory_info",
    "release_cuda_cache",
    "resolve_backend",
    "visible_cuda_devices",
]

#: The kinds of compute backend. Apple's MPS is not one of them.
ComputeBackendKind = Literal["cuda", "torch_cpu", "numpy"]

#: The PyTorch settings that switch TF32 off, by their path from the ``torch`` module.
_TF32_SETTINGS: tuple[tuple[str, ...], ...] = (
    ("backends", "cuda", "matmul", "allow_tf32"),
    ("backends", "cudnn", "allow_tf32"),
)

#: What a cache tag says where the probe got no version or no GPU name. It holds an ``@``, which
#: :func:`urllib.parse.quote` always encodes, so no version and no GPU name is ever made into it.
_UNNAMED = "@none"


@dataclass(frozen=True)
class ComputeBackend:
    """Which device computes for a caller, and under which settings.

    ``device`` is ``"cuda:0"`` for the CUDA compute backend and ``"cpu"`` for every other.
    ``gpu_model`` and ``cuda_version`` are those of the device in use, so they are ``None`` unless
    the compute backend is CUDA.

    ``fallback_reason`` is ``None`` for the CUDA compute backend and nothing else: a host that
    computes on the CPU is always told what kept it from CUDA.

    ``deterministic_flags`` names, by their PyTorch path, each setting that was made to compute
    repeatably, with the value it was given. It is empty where no PyTorch compute backend was
    chosen.

    ``cache_tag`` identifies what computes: the compute backend, the library and its version, and
    for CUDA the GPU model, in float64 under deterministic settings. Artefacts computed by
    different compute backends, library versions or GPU models never share a tag. The version and
    the GPU model are percent-encoded in it, and ``urllib.parse.unquote`` gives them back.
    """

    backend_kind: ComputeBackendKind
    device: str
    gpu_model: str | None
    cuda_version: str | None
    torch_version: str | None
    numpy_version: str
    fallback_reason: str | None
    deterministic_flags: dict[str, bool]
    cache_tag: str


def _optional_module(name: str) -> ModuleType | None:
    """Import an optional framework; a missing or broken one counts as absent."""
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def _setting_owner(torch: ModuleType, path: tuple[str, ...]) -> object | None:
    """The object that carries ``torch.path``'s last name, or ``None`` where the path is absent."""
    owner: object = torch
    for name in path[:-1]:
        owner = getattr(owner, name, None)
        if owner is None:
            return None
    return owner


def _enforce_determinism(torch: ModuleType) -> dict[str, bool]:
    """Make PyTorch compute repeatably, and report each setting that was made.

    TF32 is switched off. It lets a GPU multiply in a shorter mantissa, which makes a float32
    result depend on the GPU that produced it. Deterministic algorithms are switched on, so an
    operation with more than one way to compute raises instead of picking one.

    Each setting is made only where this PyTorch build has it and accepts it. The ones made are
    returned by their PyTorch names with the values they were given, so a caller sees exactly what
    the process was promised. The settings belong to the whole process, not to the caller.
    """
    flags: dict[str, bool] = {}
    for path in _TF32_SETTINGS:
        owner = _setting_owner(torch, path)
        if owner is None:
            continue
        with suppress(Exception):
            if hasattr(owner, path[-1]):
                setattr(owner, path[-1], False)
                flags["torch." + ".".join(path)] = False
    use_deterministic_algorithms: object = getattr(torch, "use_deterministic_algorithms", None)
    if callable(use_deterministic_algorithms):
        with suppress(Exception):
            use_deterministic_algorithms(True)
            flags["torch.use_deterministic_algorithms"] = True
    return flags


def _module_version(module: ModuleType) -> str | None:
    version: object = getattr(module, "__version__", None)
    return None if version is None else str(version)


def _no_cuda_reason(probe: ComputeDevice) -> str:
    """Why this host offers no CUDA, from what its probe reported."""
    if probe.backend == TORCH_MPS_BACKEND:
        reported = (
            "'torch-mps', the host offering Apple MPS, which the platform does not compute with"
        )
    elif probe.backend == TORCH_CPU_BACKEND:
        reported = "'torch-cpu', PyTorch being installed without CUDA"
    elif probe.backend == NUMPY_BACKEND:
        reported = "'numpy', PyTorch not being installed"
    else:
        reported = f"{probe.backend!r}, which is not NVIDIA CUDA"
    return f"NVIDIA CUDA is not available on this host: the device probe reports {reported}."


def _cuda_left_unused(prefer_cuda: bool, probe: ComputeDevice) -> str:
    """Why CUDA is not the compute backend chosen: it was not preferred, or the host has none."""
    if not prefer_cuda:
        return "CUDA is left unused because prefer_cuda is False."
    return _no_cuda_reason(probe)


def _token(value: str | None) -> str:
    """A version or a GPU name as one piece of a cache tag.

    The value is percent-encoded, as a URL path is: letters, digits, ``.``, ``_``, ``-`` and ``~``
    stay, and every other character becomes ``%`` and two hexadecimal digits. Two values
    therefore never give the same piece, and :func:`urllib.parse.unquote` gives a piece back its
    value. A space, a ``+``, a slash, and the tag's own ``:`` and ``=`` are all encoded, so no
    value can break a tag into different pieces.

    A value the probe did not get is :data:`_UNNAMED`, which no value is ever encoded to.
    """
    if value is None:
        return _UNNAMED
    return quote(value, safe="._-")


def _backend(
    kind: ComputeBackendKind,
    numpy_version: str,
    reason: str | None,
    flags: dict[str, bool],
    *,
    device: str = "cpu",
    torch_version: str | None = None,
    gpu_model: str | None = None,
    cuda_version: str | None = None,
) -> ComputeBackend:
    if kind == "cuda":
        cache_tag = f"cuda:torch={_token(torch_version)}:gpu={_token(gpu_model)}:fp64:det"
    elif kind == "torch_cpu":
        cache_tag = f"torch_cpu:torch={_token(torch_version)}:fp64:det"
    else:
        cache_tag = f"numpy:{_token(numpy_version)}:fp64:det"
    return ComputeBackend(
        backend_kind=kind,
        device=device,
        gpu_model=gpu_model,
        cuda_version=cuda_version,
        torch_version=torch_version,
        numpy_version=numpy_version,
        fallback_reason=reason,
        deterministic_flags=flags,
        cache_tag=cache_tag,
    )


def resolve_backend(
    prefer_cuda: bool = True,
    require_cuda: bool = False,
    *,
    allow_torch_cpu: bool = False,
    device_index: int = 0,
    device_probe: Callable[[], ComputeDevice] | None = None,
) -> ComputeBackend:
    """Name the compute backend this host gives the tensor kernels.

    The host is described by ``device_probe``, or by
    :func:`wsim.gpu_pool.device.detect_compute_device` where no probe is given, and that
    description decides:

    * ``"cuda"`` where CUDA is preferred and the probe reports NVIDIA CUDA;
    * ``"torch_cpu"`` where it does not, PyTorch imports, and ``allow_torch_cpu`` asks for its
      CPU compute backend;
    * ``"numpy"`` everywhere else.

    Nothing falls back silently. Every compute backend other than CUDA carries a
    ``fallback_reason`` that says which case applied.

    Resolving to a PyTorch compute backend switches TF32 off and deterministic algorithms on for
    the whole process; ``deterministic_flags`` records which of those settings were made.

    ``require_cuda`` holds the result to CUDA: where any other compute backend would be returned,
    :class:`~wsim.contracts.errors.EngineUnavailableError` is raised instead. A caller that needs
    a GPU is thus never handed the CPU in its place. Together with ``prefer_cuda=False`` it always
    refuses, since no CUDA compute backend is then selected whatever the host has.

    No clock and no random source is read: the same probe result and the same arguments give the
    same compute backend, however often they are asked.
    """
    probe = detect_compute_device() if device_probe is None else device_probe()
    numpy_version = probe.numpy_version or np.__version__
    use_cuda = prefer_cuda and probe.backend == TORCH_CUDA_BACKEND
    torch = _optional_module("torch") if use_cuda or allow_torch_cpu else None
    flags = {} if torch is None else _enforce_determinism(torch)

    if use_cuda:
        devices = probe.available_devices or (probe.device,)
        chosen_device = (
            devices[device_index]
            if 0 <= device_index < len(devices)
            else f"cuda:{max(device_index, 0)}"
        )
        backend = _backend(
            "cuda",
            numpy_version,
            None,
            flags,
            device=chosen_device,
            torch_version=probe.torch_version,
            gpu_model=probe.gpu_model,
            cuda_version=probe.cuda_version,
        )
    elif torch is not None:
        reason = _cuda_left_unused(prefer_cuda, probe)
        backend = _backend(
            "torch_cpu",
            numpy_version,
            reason + " Computing with PyTorch on the CPU in float64, as allow_torch_cpu asks.",
            flags,
            torch_version=probe.torch_version or _module_version(torch),
        )
    else:
        reason = _cuda_left_unused(prefer_cuda, probe)
        if allow_torch_cpu:
            reason += " PyTorch could not be imported, so its CPU compute backend is unavailable."
        backend = _backend("numpy", numpy_version, reason + " Computing with NumPy in float64.", {})

    if require_cuda and backend.backend_kind != "cuda":
        raise EngineUnavailableError(
            f"NVIDIA CUDA is required, but the compute backend resolved to "
            f"{backend.backend_kind!r} instead: {backend.fallback_reason}",
            details={
                "required_backend": "cuda",
                "probe_backend": probe.backend,
                "resolved_backend": backend.backend_kind,
            },
        )
    return backend
