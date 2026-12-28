"""``wsim gpu-bench`` through its two public seams: the ``wsim`` command line and ``run_gpu_bench``.

Every case runs a small workload, and none reads a time: the times and the memory a report gives
are free to differ from one run to the next, and nothing else in it may.

Most cases need a host without NVIDIA CUDA, whose compute backend is therefore NumPy. They make
``import torch`` fail for their own duration, so the device probe reports NumPy on every machine
and the cases read the same on a CUDA server as on a Mac without PyTorch.
"""

from __future__ import annotations

import dataclasses
import json
import math
import sys
from types import ModuleType
from typing import Any, cast

import numpy as np
import pytest
from typer.testing import CliRunner

from wsim.cli.gpu_bench import run_gpu_bench
from wsim.cli.main import app
from wsim.compute import ComputeBackend, resolve_backend
from wsim.contracts import EngineUnavailableError

KERNELS = ["coupling", "orbit_visibility", "ray_aabb"]
FLAGS = ["--json", "--nodes", "--satellites", "--rays", "--boxes", "--chunk-size", "--require-cuda"]
#: What the report says of the compute backend and of the run: these keys, and no others.
REPORT_KEYS = {
    "backend",
    "device",
    "gpu_model",
    "cuda_version",
    "torch_version",
    "numpy_version",
    "cache_tag",
    "deterministic_flags",
    "fallback_reason",
    "parity_ok",
    "workloads",
    "kernels",
    "notes",
}
#: What the report says of one kernel: these keys, and no others.
KERNEL_KEYS = {
    "name",
    "elapsed_ms",
    "numpy_elapsed_ms",
    "speedup_vs_numpy",
    "max_abs_error",
    "mismatch_count",
    "parity_ok",
    "peak_memory_bytes",
}
#: A workload small enough to run in well under a second on the CPU.
SMALL = [
    "--nodes",
    "32",
    "--satellites",
    "32",
    "--rays",
    "64",
    "--boxes",
    "16",
    "--chunk-size",
    "16",
]
#: The CUDA compute backend as a server with an NVIDIA H100 resolves it.
CUDA = ComputeBackend(
    backend_kind="cuda",
    device="cuda:0",
    gpu_model="NVIDIA H100 80GB HBM3",
    cuda_version="12.4",
    torch_version="2.5.1+cu124",
    numpy_version=np.__version__,
    fallback_reason=None,
    deterministic_flags={"torch.use_deterministic_algorithms": True},
    cache_tag="cuda:torch=2.5.1%2Bcu124:gpu=NVIDIA%20H100%2080GB%20HBM3:fp64:det",
)


@pytest.fixture
def without_torch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Makes ``import torch`` fail, as on a host without PyTorch."""
    monkeypatch.setitem(sys.modules, "torch", cast(ModuleType, None))


def _not_json(token: str) -> None:
    raise AssertionError(f"{token} is not strict JSON")


def strict_json(text: str) -> Any:
    """The one JSON document ``text`` holds; ``NaN`` and ``Infinity`` do not parse."""
    return json.loads(text, parse_constant=_not_json)


def findings(report: Any) -> Any:
    """A report without the times and the memory it took: what a repeat of it must give again."""
    kernels = tuple(
        dataclasses.replace(
            kernel,
            elapsed_ms=0.0,
            numpy_elapsed_ms=0.0,
            speedup_vs_numpy=None,
            peak_memory_bytes=0,
        )
        for kernel in report.kernels
    )
    return dataclasses.replace(report, kernels=kernels)


# --------------------------------------------------------------------------
# The command line
# --------------------------------------------------------------------------


def test_help_documents_every_flag_and_both_failures() -> None:
    answered = CliRunner().invoke(app, ["gpu-bench", "--help"])

    assert answered.exit_code == 0, answered.output
    for flag in FLAGS:
        assert flag in answered.stdout, flag
    for code in ("SCHEMA_VALIDATION_ERROR", "ENGINE_UNAVAILABLE"):
        assert code in answered.stdout, code


def test_json_gives_one_report_of_the_host_s_compute_backend(without_torch: None) -> None:
    answered = CliRunner().invoke(app, ["gpu-bench", *SMALL, "--json"])

    assert answered.exit_code == 0, answered.output
    report = strict_json(answered.stdout)  # all of standard output is the one document
    assert set(report) == REPORT_KEYS
    assert report["backend"] == "numpy"
    assert report["device"] == "cpu"
    assert isinstance(report["fallback_reason"], str) and report["fallback_reason"]
    assert report["cache_tag"]
    assert report["deterministic_flags"] == {}
    assert report["gpu_model"] is None
    assert report["cuda_version"] is None
    assert report["torch_version"] is None
    assert report["numpy_version"] == np.__version__
    assert report["parity_ok"] is True
    assert report["workloads"] == {
        "nodes": 32,
        "satellites": 32,
        "rays": 64,
        "boxes": 16,
        "chunk_size": 16,
        "ground": 16,
        "los_satellites": 32,
    }
    assert isinstance(report["notes"], list)
    assert any("tracemalloc" in note for note in report["notes"])

    assert [kernel["name"] for kernel in report["kernels"]] == KERNELS
    for kernel in report["kernels"]:
        assert set(kernel) == KERNEL_KEYS
        assert kernel["max_abs_error"] == 0.0
        assert kernel["mismatch_count"] == 0
        assert kernel["parity_ok"] is True
        for what in ("elapsed_ms", "numpy_elapsed_ms"):
            assert math.isfinite(kernel[what]) and kernel[what] >= 0.0, (kernel["name"], what)
        peak = kernel["peak_memory_bytes"]
        assert math.isfinite(peak) and peak >= 0, kernel["name"]
        speedup = kernel["speedup_vs_numpy"]
        assert (speedup is None) or (math.isfinite(speedup) and speedup > 0.0), kernel["name"]


def test_without_json_the_summary_names_the_backend_and_each_kernel(
    without_torch: None,
) -> None:
    answered = CliRunner().invoke(app, ["gpu-bench", *SMALL])

    assert answered.exit_code == 0, answered.output
    assert not answered.stdout.lstrip().startswith("{")
    assert "backend=numpy" in answered.stdout
    assert resolve_backend().cache_tag in answered.stdout
    assert "parity=ok" in answered.stdout
    for name in KERNELS:
        assert name in answered.stdout, name


@pytest.mark.parametrize("mode", [[], ["--json"]], ids=["summary", "json"])
def test_require_cuda_refuses_a_host_without_cuda(without_torch: None, mode: list[str]) -> None:
    answered = CliRunner().invoke(app, ["gpu-bench", "--require-cuda", *mode])

    assert answered.exit_code == 1
    assert isinstance(answered.exception, SystemExit)  # an error that was handled, no traceback
    if mode:
        envelope = strict_json(answered.stdout)
        assert envelope["error_code"] == "ENGINE_UNAVAILABLE"
        assert envelope["details"]["required_backend"] == "cuda"
    else:
        assert answered.stdout == ""  # no report was printed: NumPy did not stand in
        assert answered.stderr.startswith("ENGINE_UNAVAILABLE:")


@pytest.mark.parametrize("mode", [[], ["--json"]], ids=["summary", "json"])
@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--nodes", "0"),
        ("--nodes", "-5"),
        ("--satellites", "0"),
        ("--rays", "0"),
        ("--boxes", "0"),
        ("--chunk-size", "0"),
        ("--chunk-size", "-1"),
    ],
)
def test_a_size_below_one_is_a_validation_error(flag: str, value: str, mode: list[str]) -> None:
    answered = CliRunner().invoke(app, ["gpu-bench", flag, value, *mode])

    assert answered.exit_code == 1
    assert isinstance(answered.exception, SystemExit)  # an error that was handled, no traceback
    field = flag.removeprefix("--").replace("-", "_")
    if mode:
        envelope = strict_json(answered.stdout)
        assert envelope["error_code"] == "SCHEMA_VALIDATION_ERROR"
        assert envelope["details"]["field"] == field
    else:
        assert answered.stdout == ""
        assert answered.stderr.startswith("SCHEMA_VALIDATION_ERROR:")
        assert flag in answered.stderr


def test_the_smallest_workload_runs_one_row_at_a_time(without_torch: None) -> None:
    answered = CliRunner().invoke(
        app,
        [
            "gpu-bench",
            "--nodes",
            "1",
            "--satellites",
            "1",
            "--rays",
            "1",
            "--boxes",
            "1",
            "--chunk-size",
            "1",
            "--json",
        ],
    )

    assert answered.exit_code == 0, answered.output
    report = strict_json(answered.stdout)
    assert report["parity_ok"] is True
    assert [kernel["name"] for kernel in report["kernels"]] == KERNELS
    assert report["workloads"] == {
        "nodes": 1,
        "satellites": 1,
        "rays": 1,
        "boxes": 1,
        "chunk_size": 1,
        "ground": 1,
        "los_satellites": 1,
    }


# --------------------------------------------------------------------------
# The runner
# --------------------------------------------------------------------------


def test_the_same_sizes_give_the_same_findings_twice() -> None:
    first = run_gpu_bench(nodes=8, satellites=8, rays=16, boxes=4, chunk_size=4)
    second = run_gpu_bench(nodes=8, satellites=8, rays=16, boxes=4, chunk_size=4)

    assert findings(first) == findings(second)
    assert first.parity_ok is True


def test_a_cuda_backend_without_pytorch_refuses_and_never_answers_with_numpy(
    without_torch: None,
) -> None:
    with pytest.raises(EngineUnavailableError) as refused:
        run_gpu_bench(4, 4, 4, 2, 2, backend=CUDA)

    assert refused.value.error_code == "ENGINE_UNAVAILABLE"
    assert refused.value.details["backend_kind"] == "cuda"
