"""``wsim gpu-bench``: the three tensor kernels of the CUDA compute foundation, run once on this
host's compute backend as a self-check and as a benchmark.

Each kernel runs on the compute backend the host resolved to and on NumPy. The report names the
compute backend, and gives for each kernel the time of the two runs, how far the two results stand
apart, and the memory the run on the compute backend allocated.

* The workloads are synthetic and each is drawn from ``np.random.default_rng(0)``: two runs at the
  same sizes give the same report but for the times and the memory. The only clock read is
  :func:`time.perf_counter`.
* ``speedup_vs_numpy`` is the NumPy time over the other. Where the compute backend is NumPy the two
  runs are the same computation, and the quotient measures the noise of the clock.
* ``parity_ok`` holds the numbers to the kernel's bound — ``rtol=atol=1e-12`` for ``coupling``,
  ``1e-9`` in metres and in degrees for ``orbit_visibility``, ``1e-12`` for the entry and the exit
  of ``ray_aabb`` — and every boolean to be the same. ``max_abs_error`` is the greatest difference
  and ``mismatch_count`` the number of entries that differ with no distance to measure.
* ``peak_memory_bytes`` is ``torch.cuda.max_memory_allocated()`` after
  ``torch.cuda.reset_peak_memory_stats()`` on the CUDA compute backend. Everywhere else no such
  counter exists: it is the growth of the peak ``tracemalloc`` saw, which counts what Python
  allocated, NumPy's arrays among it.
"""

from __future__ import annotations

import dataclasses
import importlib
import time
import tracemalloc
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
import typer

from wsim.cli.common import JSON_OUTPUT, emit, handles_errors
from wsim.compute import ComputeBackend, ComputeBackendKind, resolve_backend
from wsim.compute.kernels import coupling, orbit_visibility, ray_aabb
from wsim.contracts import SchemaValidationError
from wsim.engine_ref.orbits import EARTH_RADIUS_M

__all__ = ["GpuBenchReport", "KernelReport", "gpu_bench_command", "run_gpu_bench"]

#: What a kernel gives for one workload: its arrays, in a fixed order.
Outputs = tuple[npt.NDArray[Any], ...]
#: A workload: its arrays drawn once, computed on whichever compute backend it is given.
Workload = Callable[[ComputeBackend], Outputs]
#: The most places on the ground that look at the satellites, and the most satellites whose pairs
#: are judged for whether the Earth stands between them.
MAX_GROUND, MAX_LOS_SATELLITES = 16, 256


@dataclass(frozen=True)
class KernelReport:
    """What one kernel cost on one workload, and how far it stood from NumPy."""

    name: str
    elapsed_ms: float
    numpy_elapsed_ms: float
    speedup_vs_numpy: float | None
    max_abs_error: float
    mismatch_count: int
    parity_ok: bool
    peak_memory_bytes: int


@dataclass(frozen=True)
class GpuBenchReport:
    """What ``wsim gpu-bench`` found: the compute backend, the sizes it ran, a report per kernel."""

    backend: ComputeBackendKind
    device: str
    gpu_model: str | None
    cuda_version: str | None
    torch_version: str | None
    numpy_version: str
    cache_tag: str
    deterministic_flags: dict[str, bool]
    fallback_reason: str | None
    parity_ok: bool
    workloads: dict[str, int]
    kernels: tuple[KernelReport, ...]
    notes: tuple[str, ...]


def _coupling(nodes: int) -> Workload:
    """``nodes`` transmitters against ``nodes`` receivers scattered over a venue 1.5 km across, on
    three channels about 3.5 GHz."""
    rng = np.random.default_rng(0)
    sources, receivers = np.asarray(
        rng.uniform([-750.0, -750.0, 1.0], [750.0, 750.0, 25.0], (2, nodes, 3)),
        dtype=np.float64,
    )
    centers = 3.5e9 + 20e6 * np.asarray(rng.integers(0, 3, (2, nodes)), dtype=np.float64)
    widths = 20e6 * np.asarray(rng.integers(1, 3, (2, nodes)), dtype=np.float64)
    src_centers, dst_centers = centers
    src_widths, dst_widths = widths
    tx_psd = np.asarray(rng.uniform(-63.0, -57.0, nodes), dtype=np.float64)
    rx_gain = np.asarray(rng.uniform(0.0, 20.0, (nodes, nodes)), dtype=np.float64)
    coupling_db = np.asarray(rng.uniform(-130.0, -60.0, (nodes, nodes)), dtype=np.float64)
    noise = np.asarray(rng.uniform(-97.0, -93.0, nodes), dtype=np.float64)
    candidate = np.asarray(rng.random((nodes, nodes))) < 0.5

    def run(backend: ComputeBackend) -> Outputs:
        geometry = coupling.pairwise_geometry(sources, receivers, backend=backend)
        bands = coupling.compute_band_overlap(
            src_centers, src_widths, dst_centers, dst_widths, backend=backend
        )
        power = coupling.compute_in_band_power_dbm(
            tx_psd, coupling_db, rx_gain, bands.overlap_hz, backend=backend
        )
        kept = coupling.coupling_prune_mask(
            candidate,
            bands.overlap_hz,
            tx_psd,
            noise,
            coupling_db,
            rx_gain,
            geometry.distance_m,
            min_i_over_n_db=-6.0,
            max_distance_m=1000.0,
            backend=backend,
        )
        return (*dataclasses.astuple(geometry), *dataclasses.astuple(bands), power, kept)

    return run


def _orbit_visibility(satellites: int, ground: int, los: int, chunk_size: int) -> Workload:
    """``satellites`` satellites on circular orbits 500 km to 1,200 km up, seen from ``ground``
    places on the ground, with the ``los`` first of them judged pair by pair.

    The orbits stay low on purpose: below 8,390 km from the centre of the Earth one float64 ulp of
    a place is 9.3e-10 m, inside the 1e-9 m the kernel is held to.
    """
    rng = np.random.default_rng(0)
    altitude, inclination, raan, phase = np.asarray(
        rng.uniform([500e3, 30.0, 0.0, 0.0], [1200e3, 98.0, 360.0, 360.0], (satellites, 4)),
        dtype=np.float64,
    ).T
    orbits = orbit_visibility.OrbitArrays(altitude, inclination, raan, phase)
    directions = np.asarray(rng.normal(size=(ground, 3)), dtype=np.float64)
    places = EARTH_RADIUS_M * directions / np.linalg.norm(directions, axis=-1, keepdims=True)

    def run(backend: ComputeBackend) -> Outputs:
        positions, velocities = orbit_visibility.compute_walker_positions(
            orbits, 600.0, chunk_size=chunk_size, backend=backend
        )
        sight = orbit_visibility.compute_visibility_matrix(
            places, positions, min_elevation_deg=10.0, chunk_size=chunk_size, backend=backend
        )
        pairs = orbit_visibility.compute_inter_satellite_los(
            positions[:los], chunk_size=chunk_size, backend=backend
        )
        return positions, velocities, *dataclasses.astuple(sight), pairs

    return run


def _ray_aabb(rays: int, boxes: int, chunk_size: int) -> Workload:
    """``rays`` segments crossing a venue 200 m by 200 m and 20 m up, every seventh of them along
    the x axis alone, against ``boxes`` boxes standing in it."""
    rng = np.random.default_rng(0)
    starts = np.asarray(
        rng.uniform([-100.0, -100.0, 0.0], [100.0, 100.0, 20.0], (rays, 3)), dtype=np.float64
    )
    directions = np.asarray(rng.normal(size=(rays, 3)), dtype=np.float64)
    directions /= np.linalg.norm(directions, axis=-1, keepdims=True)
    directions[::7] = (1.0, 0.0, 0.0)
    lengths = np.asarray(rng.uniform(10.0, 250.0, (rays, 1)), dtype=np.float64)
    lower = np.asarray(
        rng.uniform([-95.0, -95.0, 0.0], [92.0, 92.0, 12.0], (boxes, 3)), dtype=np.float64
    )
    sizes = np.asarray(rng.uniform(1.0, 8.0, (boxes, 3)), dtype=np.float64)
    aabbs = ray_aabb.AabbArrays(min_m=lower, max_m=lower + sizes)

    def run(backend: ComputeBackend) -> Outputs:
        met = ray_aabb.intersect_rays_aabbs(
            starts, starts + lengths * directions, aabbs, chunk_size=chunk_size, backend=backend
        )
        return dataclasses.astuple(met)

    return run


def _differences(
    outputs: Outputs, reference: Outputs, rtol: float, atol: float
) -> tuple[float, int, bool]:
    """How far ``outputs`` stand from ``reference``: the greatest absolute difference between their
    numbers, how many of their other entries differ, and whether they agree.

    Numbers agree where they differ by at most ``atol + rtol`` times the reference, and a boolean
    only by being the same. Two results that are both undefined — ``nan``, as the entry and the
    exit of a segment that meets no box — agree, and so do two that are both infinite.
    """
    worst, mismatches, agreed = 0.0, 0, True
    for got, want in zip(outputs, reference, strict=True):
        if got.dtype == np.bool_:
            mismatches += int(np.count_nonzero(got != want))
            continue
        with np.errstate(invalid="ignore"):
            same = (got == want) | (np.isnan(got) & np.isnan(want))
            error = np.where(same, 0.0, np.abs(got - want))
        # A number against a nan has no distance to report: it is counted, as a boolean is.
        counted = ~np.isfinite(error)
        mismatches += int(np.count_nonzero(counted))
        worst = max(worst, float(np.where(counted, 0.0, error).max(initial=0.0)))
        # Where both are nan the tolerance is nan too: the two agreeing is what counts.
        agreed &= bool(np.all(same | (error <= atol + rtol * np.abs(want))))
    return worst, mismatches, agreed and mismatches == 0


def _memory_of(run: Workload, backend: ComputeBackend) -> int:
    """The memory ``run`` allocates on ``backend``, in a run of its own.

    On the CUDA compute backend it is the most PyTorch had allocated on the device since its
    statistics were reset. Elsewhere it is the growth of the peak ``tracemalloc`` saw from the
    start of the run; tracing is stopped afterwards only where this function started it.
    """
    if backend.backend_kind == "cuda":
        torch = importlib.import_module("torch")
        torch.cuda.reset_peak_memory_stats(backend.device)
        run(backend)
        return int(torch.cuda.max_memory_allocated(backend.device))
    tracing = tracemalloc.is_tracing()
    if not tracing:
        tracemalloc.start()
    try:
        baseline = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        run(backend)
        return tracemalloc.get_traced_memory()[1] - baseline
    finally:
        if not tracing:
            tracemalloc.stop()


def _measure(
    name: str,
    run: Workload,
    bounds: tuple[float, float],
    backend: ComputeBackend,
    reference: ComputeBackend,
) -> KernelReport:
    """One kernel on its workload: timed on ``backend`` and on NumPy, held against it, and measured
    for memory.

    The kernel runs four times. The first run is untimed, so that no timed run pays for loading a
    library or a device. The last is measured for memory: ``tracemalloc`` slows what it watches, so
    it wraps no timed run.
    """
    run(backend)
    started = time.perf_counter()
    outputs = run(backend)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    started = time.perf_counter()
    expected = run(reference)
    numpy_elapsed_ms = (time.perf_counter() - started) * 1000.0
    worst, mismatches, agreed = _differences(outputs, expected, *bounds)
    return KernelReport(
        name=name,
        elapsed_ms=elapsed_ms,
        numpy_elapsed_ms=numpy_elapsed_ms,
        speedup_vs_numpy=None if elapsed_ms == 0.0 else numpy_elapsed_ms / elapsed_ms,
        max_abs_error=worst,
        mismatch_count=mismatches,
        parity_ok=agreed,
        peak_memory_bytes=_memory_of(run, backend),
    )


def _notes(backend: ComputeBackend) -> tuple[str, ...]:
    """What a reader of the report must be told to read it right."""
    cuda = backend.backend_kind == "cuda"
    memory = (
        "the most PyTorch had allocated on the CUDA device, by torch.cuda.max_memory_allocated()"
        " after torch.cuda.reset_peak_memory_stats()"
        if cuda
        else "the growth of the tracemalloc peak: what Python allocated, NumPy's arrays among it"
    )
    notes = [f"peak_memory_bytes is {memory}."]
    if cuda:
        notes.append(
            "PyTorch's deterministic CUDA mode may require CUBLAS_WORKSPACE_CONFIG=:4096:8 in the"
            " environment before PyTorch is first imported."
        )
    if backend.backend_kind == "numpy":
        notes.append(
            "The compute backend resolved to NumPy, so both timed runs are the same computation:"
            " speedup_vs_numpy is the noise of the clock around 1, not a speedup, and parity_ok"
            " holds each kernel against a second run of itself."
        )
    return tuple(notes)


def run_gpu_bench(
    nodes: int,
    satellites: int,
    rays: int,
    boxes: int,
    chunk_size: int,
    *,
    require_cuda: bool = False,
    backend: ComputeBackend | None = None,
) -> GpuBenchReport:
    """Run the benchmark, as ``wsim gpu-bench`` does, and return its report.

    ``backend`` is the compute backend that runs it; left unset, it is the one the host resolves
    to, and ``require_cuda`` holds that to NVIDIA CUDA. Where the host has none,
    :class:`~wsim.contracts.errors.EngineUnavailableError` is raised: nothing is computed on NumPy
    in its place.
    """
    sizes = dict(nodes=nodes, satellites=satellites, rays=rays, boxes=boxes, chunk_size=chunk_size)
    for name, value in sizes.items():
        if not isinstance(value, int) or value < 1:
            raise SchemaValidationError(
                f"--{name.replace('_', '-')} must be a whole number of 1 or more, not {value!r}",
                details={"field": name, "reason": "not_a_size"},
            )
    backend = resolve_backend(require_cuda=require_cuda) if backend is None else backend
    ground, los = min(nodes, MAX_GROUND), min(satellites, MAX_LOS_SATELLITES)
    workloads: dict[str, tuple[Workload, tuple[float, float]]] = {
        "coupling": (_coupling(nodes), (1e-12, 1e-12)),
        "orbit_visibility": (_orbit_visibility(satellites, ground, los, chunk_size), (0.0, 1e-9)),
        "ray_aabb": (_ray_aabb(rays, boxes, chunk_size), (0.0, 1e-12)),
    }
    reference = resolve_backend(prefer_cuda=False)  # the NumPy compute backend, on every host
    kernels = tuple(
        _measure(name, run, bounds, backend, reference) for name, (run, bounds) in workloads.items()
    )
    return GpuBenchReport(
        backend=backend.backend_kind,
        device=backend.device,
        gpu_model=backend.gpu_model,
        cuda_version=backend.cuda_version,
        torch_version=backend.torch_version,
        numpy_version=backend.numpy_version,
        cache_tag=backend.cache_tag,
        deterministic_flags=dict(backend.deterministic_flags),
        fallback_reason=backend.fallback_reason,
        parity_ok=all(kernel.parity_ok for kernel in kernels),
        workloads={**sizes, "ground": ground, "los_satellites": los},
        kernels=kernels,
        notes=_notes(backend),
    )


def describe(report: GpuBenchReport) -> str:
    """The report as a person reads it: the compute backend, a line per kernel, and the notes."""
    parity = "ok" if report.parity_ok else "FAILED"
    lines = [
        f"wsim gpu-bench: backend={report.backend} device={report.device}"
        f" cache_tag={report.cache_tag} parity={parity}"
    ]
    if report.fallback_reason is not None:
        lines.append(f"  {report.fallback_reason}")
    lines.append(
        f"  {'kernel':<17}{'ms':>12}{'numpy ms':>12}{'x numpy':>9}{'max abs error':>14}"
        f"{'mismatches':>11}{'peak MiB':>10}"
    )
    for kernel in report.kernels:
        speedup = "n/a" if kernel.speedup_vs_numpy is None else f"{kernel.speedup_vs_numpy:.3f}"
        lines.append(
            f"  {kernel.name:<17}{kernel.elapsed_ms:>12.3f}{kernel.numpy_elapsed_ms:>12.3f}"
            f"{speedup:>9}{kernel.max_abs_error:>14.3e}{kernel.mismatch_count:>11}"
            f"{kernel.peak_memory_bytes / 2**20:>10.1f}"
        )
    lines.extend(f"  {note}" for note in report.notes)
    return "\n".join(lines)


NODES: int = typer.Option(512, "--nodes", help="Nodes the coupling kernel pairs, each with each.")
SATELLITES: int = typer.Option(
    1024, "--satellites", help="Satellites of the orbit visibility kernel."
)
RAYS: int = typer.Option(4096, "--rays", help="Segments the ray-AABB kernel casts.")
BOXES: int = typer.Option(
    256, "--boxes", help="Boxes the ray-AABB kernel judges each segment against."
)
CHUNK_SIZE: int = typer.Option(
    1024, "--chunk-size", help="Rows a kernel takes at a time; it changes no number."
)
REQUIRE_CUDA: bool = typer.Option(
    False, "--require-cuda", help="Refuse to run unless the compute backend is NVIDIA CUDA."
)


@handles_errors
def gpu_bench_command(
    nodes: int = NODES,
    satellites: int = SATELLITES,
    rays: int = RAYS,
    boxes: int = BOXES,
    chunk_size: int = CHUNK_SIZE,
    require_cuda: bool = REQUIRE_CUDA,
    json_output: bool = JSON_OUTPUT,
) -> None:
    """Run the three tensor kernels of the CUDA compute foundation on this host's compute backend.

    Each kernel runs on the compute backend the host resolves to and on NumPy. The report gives
    for each the time of the two runs, the speedup against NumPy, the greatest difference from the
    NumPy result, and the memory the run on the compute backend allocated. The arrays are the same
    at the same sizes on every run and every host; only the times and the memory vary.

    Exit codes: 0 once the report is printed, whatever parity_ok says; 1 when a size is not a whole
    number of 1 or more (SCHEMA_VALIDATION_ERROR), or when --require-cuda is given on a host whose
    compute backend is not NVIDIA CUDA (ENGINE_UNAVAILABLE: NumPy never stands in for it).
    """
    report = run_gpu_bench(nodes, satellites, rays, boxes, chunk_size, require_cuda=require_cuda)
    emit(dataclasses.asdict(report), json_output, lambda: describe(report))
