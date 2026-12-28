"""The compute backend a host resolves to (seam: ``resolve_backend`` / ``ComputeBackend``).

Every probe result is injected: these tests decide nothing from the machine they run on, so the
CUDA and the NumPy paths are exercised alike on a host that has no PyTorch and no GPU. Nothing in
``wsim.compute`` is patched; the one stand-in is for the optional ``torch`` package itself, put in
front of the import system the way an installed package would be.
"""

from __future__ import annotations

import dataclasses
import importlib
import sys
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import FrozenInstanceError
from types import ModuleType
from typing import Any, cast
from urllib.parse import unquote

import numpy as np
import pytest

from wsim.compute import ComputeBackend, resolve_backend
from wsim.contracts.errors import EngineUnavailableError, WsimError
from wsim.gpu_pool.device import (
    NUMPY_BACKEND,
    TORCH_CPU_BACKEND,
    TORCH_CUDA_BACKEND,
    TORCH_MPS_BACKEND,
    ComputeDevice,
    detect_compute_device,
)


def probe_of(device: ComputeDevice) -> Callable[[], ComputeDevice]:
    """A probe that always reports ``device``."""

    def probe() -> ComputeDevice:
        return device

    return probe


#: What ``detect_compute_device`` reports on a host without PyTorch.
NUMPY_PROBE = ComputeDevice(backend=NUMPY_BACKEND, device="cpu", numpy_version=np.__version__)
#: What ``detect_compute_device`` reports on an NVIDIA CUDA Linux server.
CUDA_PROBE = ComputeDevice(
    backend=TORCH_CUDA_BACKEND,
    device="cuda:0",
    gpu_model="NVIDIA H100 80GB HBM3",
    torch_version="2.5.1+cu124",
    cuda_version="12.4",
    numpy_version=np.__version__,
)
#: What it reports on an Apple Silicon Mac that has PyTorch.
MPS_PROBE = ComputeDevice(
    backend=TORCH_MPS_BACKEND,
    device="mps",
    torch_version="2.5.1",
    numpy_version=np.__version__,
)
#: What it reports on a machine that has PyTorch and no GPU of any kind.
CPU_PROBE = ComputeDevice(
    backend=TORCH_CPU_BACKEND,
    device="cpu",
    torch_version="2.5.1+cpu",
    numpy_version=np.__version__,
)


def test_a_backend_carries_what_the_seam_promises() -> None:
    backend = resolve_backend(device_probe=probe_of(CUDA_PROBE))

    assert isinstance(backend, ComputeBackend)
    assert [field.name for field in dataclasses.fields(ComputeBackend)] == [
        "backend_kind",
        "device",
        "gpu_model",
        "cuda_version",
        "torch_version",
        "numpy_version",
        "fallback_reason",
        "deterministic_flags",
        "cache_tag",
    ]


def test_numpy_probe_falls_back_to_numpy_and_says_why() -> None:
    backend = resolve_backend(device_probe=probe_of(NUMPY_PROBE))

    assert backend.backend_kind == "numpy"
    assert backend.fallback_reason is not None and backend.fallback_reason != ""
    assert backend.cache_tag.startswith("numpy:")
    assert backend.device == "cpu"


def test_require_cuda_without_cuda_is_refused_as_engine_unavailable() -> None:
    with pytest.raises(EngineUnavailableError) as refused:
        resolve_backend(require_cuda=True, device_probe=probe_of(NUMPY_PROBE))

    assert isinstance(refused.value, WsimError)
    assert refused.value.http_status == 503
    assert refused.value.error_code == "ENGINE_UNAVAILABLE"


def test_cuda_probe_resolves_to_cuda_with_no_fallback() -> None:
    backend = resolve_backend(device_probe=probe_of(CUDA_PROBE))

    assert backend.backend_kind == "cuda"
    assert backend.fallback_reason is None
    assert backend.cache_tag.startswith("cuda:")
    assert backend.device == "cuda:0"
    assert backend.gpu_model == CUDA_PROBE.gpu_model
    assert backend.cuda_version == CUDA_PROBE.cuda_version
    assert backend.torch_version == CUDA_PROBE.torch_version


def test_cuda_host_satisfies_require_cuda() -> None:
    backend = resolve_backend(require_cuda=True, device_probe=probe_of(CUDA_PROBE))

    assert backend.backend_kind == "cuda"


def test_mps_probe_is_no_gpu_backend_and_falls_back_to_numpy() -> None:
    backend = resolve_backend(device_probe=probe_of(MPS_PROBE))

    assert backend.backend_kind == "numpy"
    assert backend.device == "cpu"
    assert backend.gpu_model is None and backend.cuda_version is None
    reason = backend.fallback_reason
    assert reason is not None and reason != ""
    assert "mps" in reason.lower(), reason
    assert "numpy" in reason.lower(), reason
    assert backend.cache_tag.startswith("numpy:")


def set_attributes(module: ModuleType, **attributes: object) -> None:
    """Give a module of the stand-in its settings, by name.

    Written as a loop because the two checkers disagree about the plain form: the linter asks for
    ``module.name = value`` where the name is fixed, and the type checker rejects it.
    """
    for key, value in attributes.items():
        setattr(module, key, value)


def module_of(name: str, **attributes: object) -> ModuleType:
    """A package or submodule, with the attributes a stand-in for ``torch`` needs."""
    module = ModuleType(name)
    set_attributes(module, **attributes)
    return module


class TorchStandIn:
    """Stands in for the optional ``torch`` package and remembers what was asked of it.

    It starts the way PyTorch does: TF32 allowed, deterministic algorithms off.
    """

    def __init__(self) -> None:
        self.deterministic_calls: list[bool] = []
        self.matmul = module_of("torch.backends.cuda.matmul", allow_tf32=True)
        self.cudnn = module_of("torch.backends.cudnn", allow_tf32=True)
        self.module = module_of(
            "torch",
            __version__="2.5.1+stand-in",
            backends=module_of(
                "torch.backends",
                cuda=module_of("torch.backends.cuda", matmul=self.matmul),
                cudnn=self.cudnn,
            ),
            use_deterministic_algorithms=self.use_deterministic_algorithms,
        )

    def use_deterministic_algorithms(self, enabled: bool, warn_only: bool = False) -> None:
        self.deterministic_calls.append(enabled)


@pytest.fixture
def torch() -> Iterator[TorchStandIn]:
    """Puts the stand-in where ``import torch`` looks, for this test alone."""
    stand_in = TorchStandIn()
    saved, sys.modules["torch"] = sys.modules.get("torch"), stand_in.module
    yield stand_in
    if saved is None:
        del sys.modules["torch"]
    else:
        sys.modules["torch"] = saved


@pytest.fixture
def no_torch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Makes ``import torch`` fail for this test alone, as on a host without PyTorch."""
    monkeypatch.setitem(sys.modules, "torch", cast(ModuleType, None))


TF32_OFF = {
    "torch.backends.cuda.matmul.allow_tf32": False,
    "torch.backends.cudnn.allow_tf32": False,
}
DETERMINISTIC_ON = {"torch.use_deterministic_algorithms": True}


def test_cuda_backend_switches_tf32_off_and_deterministic_algorithms_on(
    torch: TorchStandIn,
) -> None:
    backend = resolve_backend(device_probe=probe_of(CUDA_PROBE))

    assert torch.matmul.allow_tf32 is False
    assert torch.cudnn.allow_tf32 is False
    assert torch.deterministic_calls == [True]
    assert backend.deterministic_flags == TF32_OFF | DETERMINISTIC_ON


def test_determinism_settings_are_asserted_again_at_every_resolution(torch: TorchStandIn) -> None:
    resolve_backend(device_probe=probe_of(CUDA_PROBE))
    # Something else in the process has loosened the settings since.
    set_attributes(torch.matmul, allow_tf32=True)
    set_attributes(torch.cudnn, allow_tf32=True)

    backend = resolve_backend(device_probe=probe_of(CUDA_PROBE))

    assert torch.matmul.allow_tf32 is False
    assert torch.cudnn.allow_tf32 is False
    assert backend.deterministic_flags == TF32_OFF | DETERMINISTIC_ON


def test_numpy_backend_leaves_the_torch_settings_alone(torch: TorchStandIn) -> None:
    backend = resolve_backend(device_probe=probe_of(NUMPY_PROBE))

    assert backend.backend_kind == "numpy"
    assert backend.deterministic_flags == {}
    assert torch.matmul.allow_tf32 is True
    assert torch.cudnn.allow_tf32 is True
    assert torch.deterministic_calls == []


def test_only_the_settings_a_torch_build_has_are_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    matmul = module_of("torch.backends.cuda.matmul", allow_tf32=True)
    reduced = module_of(
        "torch",
        backends=module_of("torch.backends", cuda=module_of("torch.backends.cuda", matmul=matmul)),
    )
    monkeypatch.setitem(sys.modules, "torch", reduced)

    backend = resolve_backend(device_probe=probe_of(CUDA_PROBE))

    assert backend.backend_kind == "cuda"
    assert matmul.allow_tf32 is False
    assert backend.deterministic_flags == {
        "torch.backends.cuda.matmul.allow_tf32": False,
    }


def test_a_setting_torch_refuses_is_not_recorded_as_applied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(enabled: bool) -> None:
        raise RuntimeError("this build cannot promise deterministic algorithms")

    stand_in = TorchStandIn()
    set_attributes(stand_in.module, use_deterministic_algorithms=refuse)
    monkeypatch.setitem(sys.modules, "torch", stand_in.module)

    backend = resolve_backend(device_probe=probe_of(CUDA_PROBE))

    assert backend.backend_kind == "cuda"
    assert stand_in.matmul.allow_tf32 is False
    assert backend.deterministic_flags == TF32_OFF


EVERY_PROBE = [CUDA_PROBE, MPS_PROBE, CPU_PROBE, NUMPY_PROBE]


@pytest.mark.parametrize("probe", EVERY_PROBE, ids=lambda probe: probe.backend)
def test_prefer_cuda_off_resolves_to_numpy_whatever_the_host(probe: ComputeDevice) -> None:
    first = resolve_backend(prefer_cuda=False, device_probe=probe_of(probe))
    second = resolve_backend(prefer_cuda=False, device_probe=probe_of(probe))

    assert first.backend_kind == "numpy"
    assert first.device == "cpu"
    assert first.gpu_model is None and first.cuda_version is None
    assert first.fallback_reason is not None and "prefer_cuda" in first.fallback_reason
    assert first.cache_tag.startswith("numpy:")
    assert first == second


@pytest.mark.parametrize("probe", EVERY_PROBE, ids=lambda probe: probe.backend)
def test_allow_torch_cpu_without_torch_stays_numpy_and_says_why(
    probe: ComputeDevice, no_torch: None
) -> None:
    backend = resolve_backend(prefer_cuda=False, allow_torch_cpu=True, device_probe=probe_of(probe))

    assert backend.backend_kind == "numpy"
    reason = backend.fallback_reason
    assert reason is not None and "imported" in reason, reason
    assert backend.cache_tag.startswith("numpy:")


@pytest.mark.parametrize(
    "probe", [CUDA_PROBE, MPS_PROBE, CPU_PROBE], ids=lambda probe: probe.backend
)
def test_allow_torch_cpu_with_torch_gives_torch_cpu_on_the_cpu(
    probe: ComputeDevice, torch: TorchStandIn
) -> None:
    backend = resolve_backend(prefer_cuda=False, allow_torch_cpu=True, device_probe=probe_of(probe))

    assert backend.backend_kind == "torch_cpu"
    assert backend.device == "cpu"
    assert backend.gpu_model is None and backend.cuda_version is None
    assert backend.torch_version == probe.torch_version
    assert backend.fallback_reason is not None and backend.fallback_reason != ""
    assert backend.cache_tag.startswith("torch_cpu:")
    assert torch.matmul.allow_tf32 is False
    assert torch.cudnn.allow_tf32 is False
    assert torch.deterministic_calls == [True]
    assert backend.deterministic_flags == TF32_OFF | DETERMINISTIC_ON


def test_allow_torch_cpu_does_not_displace_cuda(torch: TorchStandIn) -> None:
    backend = resolve_backend(allow_torch_cpu=True, device_probe=probe_of(CUDA_PROBE))

    assert backend.backend_kind == "cuda"
    assert backend.fallback_reason is None


@pytest.mark.parametrize("allow_torch_cpu", [False, True])
def test_require_cuda_refuses_when_cuda_is_not_selected(allow_torch_cpu: bool) -> None:
    for probe, prefer_cuda in ((CUDA_PROBE, False), (MPS_PROBE, True), (CPU_PROBE, True)):
        with pytest.raises(EngineUnavailableError) as refused:
            resolve_backend(
                prefer_cuda=prefer_cuda,
                require_cuda=True,
                allow_torch_cpu=allow_torch_cpu,
                device_probe=probe_of(probe),
            )

        assert refused.value.http_status == 503


#: Every character a cache tag is made of: what ``quote`` leaves or encodes, and the tag's own
#: ``:`` and ``=``. No space, slash, plus sign or other character outside them.
TAG_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-~%:=")


def cuda_probe(gpu_model: str | None, torch_version: str | None = "2.5.1+cu124") -> ComputeDevice:
    return ComputeDevice(
        backend=TORCH_CUDA_BACKEND,
        device="cuda:0",
        gpu_model=gpu_model,
        torch_version=torch_version,
        cuda_version="12.4",
        numpy_version=np.__version__,
    )


def test_cache_tag_names_backend_library_and_gpu() -> None:
    cuda = resolve_backend(device_probe=probe_of(CUDA_PROBE))
    numpy = resolve_backend(device_probe=probe_of(NUMPY_PROBE))

    assert cuda.cache_tag == "cuda:torch=2.5.1%2Bcu124:gpu=NVIDIA%20H100%2080GB%20HBM3:fp64:det"
    assert numpy.cache_tag == f"numpy:{np.__version__}:fp64:det"


def test_torch_cpu_cache_tag_names_the_torch_version(torch: TorchStandIn) -> None:
    backend = resolve_backend(
        prefer_cuda=False, allow_torch_cpu=True, device_probe=probe_of(CPU_PROBE)
    )

    assert backend.cache_tag == "torch_cpu:torch=2.5.1%2Bcpu:fp64:det"


def test_cache_tags_of_the_three_kinds_never_collide(torch: TorchStandIn) -> None:
    tags = {
        resolve_backend(device_probe=probe_of(CUDA_PROBE)).cache_tag,
        resolve_backend(
            prefer_cuda=False, allow_torch_cpu=True, device_probe=probe_of(CPU_PROBE)
        ).cache_tag,
        resolve_backend(device_probe=probe_of(CPU_PROBE)).cache_tag,
        resolve_backend(device_probe=probe_of(MPS_PROBE)).cache_tag,
        resolve_backend(device_probe=probe_of(NUMPY_PROBE)).cache_tag,
    }

    # The three NumPy resolutions share one tag on purpose: they compute with the same NumPy,
    # and why a host fell back to it changes no number.
    assert len(tags) == 3
    assert sorted(tag.split(":", 1)[0] for tag in tags) == ["cuda", "numpy", "torch_cpu"]


def test_cache_tag_separates_gpu_models() -> None:
    h100 = resolve_backend(device_probe=probe_of(cuda_probe("NVIDIA H100 80GB HBM3")))
    a100 = resolve_backend(device_probe=probe_of(cuda_probe("NVIDIA A100-SXM4-80GB")))

    assert h100.cache_tag != a100.cache_tag
    assert ":gpu=NVIDIA%20A100-SXM4-80GB:" in a100.cache_tag


def test_cache_tag_separates_library_versions() -> None:
    older = ComputeDevice(backend=NUMPY_BACKEND, device="cpu", numpy_version="1.26.4")
    newer = resolve_backend(device_probe=probe_of(NUMPY_PROBE))
    old_torch = resolve_backend(device_probe=probe_of(cuda_probe("NVIDIA H100", "2.5.0+cu121")))

    assert resolve_backend(device_probe=probe_of(older)).cache_tag != newer.cache_tag
    assert ":torch=2.5.0%2Bcu121:" in old_torch.cache_tag


def test_cache_tag_stays_one_plain_token_whatever_the_names_hold() -> None:
    awkward = cuda_probe("NVIDIA GeForce RTX 4090 / 24 GB", "2.5.1+cu124 (debug)")

    backend = resolve_backend(device_probe=probe_of(awkward))

    assert backend.cache_tag == (
        "cuda:torch=2.5.1%2Bcu124%20%28debug%29"
        ":gpu=NVIDIA%20GeForce%20RTX%204090%20%2F%2024%20GB:fp64:det"
    )
    assert set(backend.cache_tag) <= TAG_CHARACTERS


def test_cache_tag_never_carries_an_empty_segment() -> None:
    unnamed = resolve_backend(device_probe=probe_of(cuda_probe(None, None)))
    bare = ComputeDevice(backend=NUMPY_BACKEND, device="cpu")
    numpy = resolve_backend(device_probe=probe_of(bare))

    # Where the probe got nothing, the tag says so in a piece of its own rather than in none.
    assert unnamed.cache_tag == "cuda:torch=@none:gpu=@none:fp64:det"
    assert numpy.numpy_version == np.__version__
    assert numpy.cache_tag == f"numpy:{np.__version__}:fp64:det"


def gpu_piece(tag: str) -> str:
    """The piece of a CUDA cache tag that was made from the GPU model."""
    return tag.split(":gpu=", 1)[1].removesuffix(":fp64:det")


def tags_of(*models: str | None) -> list[str]:
    return [resolve_backend(device_probe=probe_of(cuda_probe(model))).cache_tag for model in models]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("A B", "A_B", id="space-vs-underscore"),
        pytest.param(None, "unknown", id="unnamed-vs-called-unknown"),
        pytest.param(None, "", id="unnamed-vs-named-nothing"),
    ],
)
def test_cache_tags_tell_apart_gpu_models_that_differ(
    first: str | None, second: str | None
) -> None:
    assert tags_of(first)[0] != tags_of(second)[0]


def test_cache_tags_tell_apart_torch_versions_that_differ() -> None:
    built = resolve_backend(device_probe=probe_of(cuda_probe("NVIDIA H100", "2.5.1+cu124")))
    spaced = resolve_backend(device_probe=probe_of(cuda_probe("NVIDIA H100", "2.5.1 cu124")))

    assert built.cache_tag != spaced.cache_tag


def test_no_gpu_name_can_be_mistaken_for_a_gpu_left_unnamed() -> None:
    unnamed = tags_of(None)[0]

    # Whatever stands for "the probe got no name" must not also be what some name is turned into,
    # not even the name that spells that very piece of the tag.
    impostor = tags_of(gpu_piece(unnamed))[0]

    assert impostor != unnamed


@pytest.mark.parametrize("name", ["x:fp64:det", "a=b", "NVIDIA H100 80GB HBM3"])
def test_a_gpu_name_cannot_forge_the_structure_of_a_cache_tag(name: str) -> None:
    tag = tags_of(name)[0]

    assert tag.startswith("cuda:torch=2.5.1")
    assert tag.endswith(":fp64:det")
    assert tag.count(":") == 4
    assert tag.count("=") == 2
    assert ":" not in gpu_piece(tag)
    assert "=" not in gpu_piece(tag)


def test_a_piece_of_a_cache_tag_gives_back_the_name_it_was_made_from() -> None:
    name = "NVIDIA GeForce RTX 4090 / 24 GB (OEM)"

    tag = tags_of(name)[0]

    # Encoded and not merely altered: a piece that can be turned back into its name cannot be
    # the piece of any other name.
    assert gpu_piece(tag) != name
    assert unquote(gpu_piece(tag)) == name


def test_a_probe_spelling_its_backend_otherwise_is_no_evidence_of_cuda() -> None:
    loosely_spelled = ComputeDevice(
        backend="cuda", device="cuda:0", gpu_model="NVIDIA H100", cuda_version="12.4"
    )

    backend = resolve_backend(device_probe=probe_of(loosely_spelled))
    with pytest.raises(EngineUnavailableError):
        resolve_backend(require_cuda=True, device_probe=probe_of(loosely_spelled))

    assert backend.backend_kind == "numpy"
    assert backend.fallback_reason is not None and "'cuda'" in backend.fallback_reason


def test_the_probe_is_asked_once_per_resolution() -> None:
    calls: list[int] = []

    def probe() -> ComputeDevice:
        calls.append(1)
        return NUMPY_PROBE

    resolve_backend(device_probe=probe)
    with pytest.raises(EngineUnavailableError):
        resolve_backend(require_cuda=True, device_probe=probe)

    # A refusal is a complete answer too: the host was asked once for it.
    assert calls == [1, 1]


def test_a_backend_cannot_be_changed_after_it_is_resolved() -> None:
    backend = resolve_backend(device_probe=probe_of(CUDA_PROBE))

    with pytest.raises(FrozenInstanceError):
        backend.backend_kind = "numpy"  # type: ignore[misc]


@pytest.fixture
def torch_settings_restored() -> Iterator[None]:
    """Puts back the settings a real PyTorch had, where one is installed.

    Resolving through the real probe configures the real PyTorch, and those settings belong to
    the whole process; the other test suites that compute with PyTorch keep theirs.
    """
    try:
        real: ModuleType | None = importlib.import_module("torch")
    except Exception:
        real = None
    saved: tuple[object, object, object, object] | None = None
    if real is not None:
        with suppress(Exception):
            saved = (
                real.backends.cuda.matmul.allow_tf32,
                real.backends.cudnn.allow_tf32,
                real.are_deterministic_algorithms_enabled(),
                real.is_deterministic_algorithms_warn_only_enabled(),
            )
    yield
    if real is not None and saved is not None:
        with suppress(Exception):
            real.backends.cuda.matmul.allow_tf32 = saved[0]
            real.backends.cudnn.allow_tf32 = saved[1]
            real.use_deterministic_algorithms(saved[2], warn_only=saved[3])


def test_without_an_injected_probe_the_host_is_asked_through_detect_compute_device(
    torch_settings_restored: None,
) -> None:
    detected = detect_compute_device()

    backend = resolve_backend()

    assert backend.device != "mps"
    assert backend.numpy_version == np.__version__
    if detected.backend == TORCH_CUDA_BACKEND:
        assert backend.backend_kind == "cuda"
        assert backend.gpu_model == detected.gpu_model
        assert backend.cuda_version == detected.cuda_version
    else:
        assert backend.backend_kind == "numpy"
        assert backend.fallback_reason is not None and backend.fallback_reason != ""


FLAG_COMBINATIONS = [
    (prefer_cuda, require_cuda, allow_torch_cpu)
    for prefer_cuda in (False, True)
    for require_cuda in (False, True)
    for allow_torch_cpu in (False, True)
]


@pytest.mark.parametrize("torch_present", [False, True])
@pytest.mark.parametrize("probe", EVERY_PROBE, ids=lambda probe: probe.backend)
def test_every_probe_and_every_flag_resolve_as_the_rules_say(
    probe: ComputeDevice, torch_present: bool, request: pytest.FixtureRequest
) -> None:
    """The whole decision table: four probes, eight flag combinations, PyTorch there or not."""
    request.getfixturevalue("torch" if torch_present else "no_torch")
    kinds_seen: set[str] = set()

    for prefer_cuda, require_cuda, allow_torch_cpu in FLAG_COMBINATIONS:
        arguments: dict[str, Any] = {
            "prefer_cuda": prefer_cuda,
            "require_cuda": require_cuda,
            "allow_torch_cpu": allow_torch_cpu,
            "device_probe": probe_of(probe),
        }
        on_cuda = prefer_cuda and probe.backend == TORCH_CUDA_BACKEND
        on_torch_cpu = allow_torch_cpu and torch_present and not on_cuda
        expected = "cuda" if on_cuda else ("torch_cpu" if on_torch_cpu else "numpy")

        # Preconditions and refusal: CUDA held to is CUDA had or nothing returned.
        if require_cuda and expected != "cuda":
            with pytest.raises(EngineUnavailableError) as refused:
                resolve_backend(**arguments)
            assert refused.value.http_status == 503
            continue

        backend = resolve_backend(**arguments)
        again = resolve_backend(**arguments)
        kinds_seen.add(backend.backend_kind)

        # State.
        assert backend.backend_kind == expected
        assert backend.device == ("cuda:0" if expected == "cuda" else "cpu")
        # Postconditions: only CUDA needs no excuse, and the same question gets the same answer.
        assert (backend.fallback_reason is None) == (expected == "cuda")
        assert backend == again
        # A PyTorch backend is configured only where there is a PyTorch to configure.
        assert backend.deterministic_flags == (
            TF32_OFF | DETERMINISTIC_ON if torch_present and expected != "numpy" else {}
        )
        # Invariants: the cache tag says which backend computed.
        assert backend.cache_tag.startswith(f"{expected}:")

    # Over the eight flag combinations put to one probe on one host.
    assert kinds_seen <= {"cuda", "torch_cpu", "numpy"}
    assert ("cuda" in kinds_seen) == (probe.backend == TORCH_CUDA_BACKEND)
    assert ("torch_cpu" in kinds_seen) == torch_present
