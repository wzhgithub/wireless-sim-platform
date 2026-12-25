"""``AlgorithmBenchmarkPlugin``: three algorithms benchmarked against one another.

The comparison page of the Digital Twin sets three algorithms side by side — VI-RT, MC-FM and
RA-CTC — beside whatever a research group registers later. Each is a plugin of kind
``ALGORITHM_BENCHMARK`` behind the one seam of
``wsim.contracts.protocols.AlgorithmBenchmarkPlugin``:
the same input, the same parameters and the same seed give the same result on every host.

What is here is the **reference implementation of each algorithm's demonstration script**, and a
result says so in ``provenance`` (``demo_script_reference``): these are working models of the
methods, not trained weights and not the research itself. Where a benchmark draws on the
platform's own data its provenance says that instead: ``archive_curve`` when it was set beside an
archived curve, and ``ns3_5g_lena`` when the run it read was made by the containerized engine.

Each benchmark runs in four steps, and each step is reported as it happened: what it was given and
what it produced, each by digest, and how long it took. A timing is measured on this host, and is
the one part of a result that differs from one run to the next. Every other number says where it
comes from: ``measured`` on this host, ``modelled`` by the algorithm's own model, or ``archived``,
read from a curve archived earlier.

The plugins read what they benchmark through :class:`BenchmarkData`, the one door they have to the
store: the packets of a run, the obstacles of a venue, and an archived curve. A plugin draws no
random number of its own: every one comes from the ``DeterministicRng`` it is handed.
"""

from __future__ import annotations

import dataclasses
import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

from plugins_examples.geometry_propagation import _body, trace_ray_occlusion
from wsim.contracts import (
    ConfidenceLevel,
    DeterministicRng,
    PacketEventRecord,
    PluginKind,
    PluginManifest,
    RunManifest,
    VenueObstacle,
    sha256_canonical,
)
from wsim.contracts.twin import (
    AlgorithmBenchmarkInput,
    AlgorithmBenchmarkResult,
    AlgorithmCurve,
    AlgorithmMetric,
    AlgorithmPipelineStep,
    AlgorithmStepStatus,
)

PLUGIN_VERSION = "1.0.0"

VI_RT = "plugins_examples.virt_rt_benchmark"
MC_FM = "plugins_examples.mc_fm_benchmark"
RA_CTC = "plugins_examples.ra_ctc_benchmark"

#: Provenance of a result made by the reference implementation of a demonstration script.
DEMO_SCRIPT = "demo_script_reference"
#: Provenance of a result set beside a curve archived from an earlier simulation or a trial.
ARCHIVE_CURVE = "archive_curve"
#: Provenance of a result drawn from a run made by the containerized ``ns-3 + 5G-LENA`` engine.
NS3_5G_LENA = "ns3_5g_lena"

PROVENANCES = (DEMO_SCRIPT, ARCHIVE_CURVE, NS3_5G_LENA)

Array = npt.NDArray[np.float64]


# ---------------------------------------------------------------------------
# What a benchmark reads, and how it reports a step
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BenchRun:
    """A finished run as a benchmark reads it."""

    manifest: RunManifest
    records: tuple[PacketEventRecord, ...]

    def sinr_by_window(self, window_ms: int, windows: int) -> Array:
        """The mean effective SINR of each of the run's first ``windows`` windows, in dB.

        A window in which nothing was transmitted keeps the mean of the window before it, so that
        the series has a value everywhere; the first keeps 0 dB until something was transmitted.
        """
        window_s = window_ms / 1000.0
        sums = np.zeros(windows)
        counts = np.zeros(windows)
        for record in self.records:
            if record.effective_sinr_db is None:
                continue
            window = int(record.sim_time_s / window_s + 1e-9)
            if window < windows:
                sums[window] += record.effective_sinr_db
                counts[window] += 1.0
        # Carry the last known mean forward through the windows that hold nothing.
        series = np.zeros(windows)
        last = 0.0
        for window in range(windows):
            if counts[window] > 0.0:
                last = sums[window] / counts[window]
            series[window] = last
        return series


class BenchmarkData(Protocol):
    """What a benchmark reads of the platform: the only door a plugin has to the store."""

    def run(self, run_id: str) -> BenchRun | None:
        """A finished run; ``None`` when the store holds none of that id."""
        ...

    def venue_obstacles(self, venue_id: str) -> tuple[VenueObstacle, ...]:
        """The obstacles of a venue; none when the store holds no such venue."""
        ...

    def archive(self, dataset_uri: str, dataset_sha256: str | None) -> Any:
        """The curves of an archived curve asset, checked against ``dataset_sha256`` when given."""
        ...


def _plain(value: Any) -> Any:
    """``value`` as canonical JSON writes it: an array as a list, and no number that is not
    finite."""
    if isinstance(value, np.ndarray):
        return _plain(value.tolist())
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, np.generic):
        return _plain(value.item())
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _plain(dataclasses.asdict(value))
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


class _Pipeline:
    """Runs the four steps of one benchmark and keeps how each went."""

    def __init__(self, names: tuple[tuple[str, str], ...]) -> None:
        self._names = names
        self.steps: list[AlgorithmPipelineStep] = []

    def run(
        self,
        index: int,
        given: Any,
        work: Callable[[], Any],
        reported: Callable[[Any], Any] | None = None,
    ) -> Any:
        """Run the step ``index`` of the pipeline over ``given``; return what it produced.

        ``reported`` says what of the product the step's digest is taken of. A step that also
        measures time leaves its timings out of that, so that two runs of one request give one
        digest for what the step worked out, however long each took.
        """
        step_id, label = self._names[index]
        started = time.perf_counter()
        try:
            produced = work()
        except Exception as error:
            self._record(index, step_id, label, given, None, started, "failed")
            raise error
        self._record(
            index,
            step_id,
            label,
            given,
            produced if reported is None else reported(produced),
            started,
            "succeeded",
        )
        return produced

    def skip(self, index: int, given: Any, because: Any) -> None:
        """Record the step ``index`` as one there was nothing to do for."""
        step_id, label = self._names[index]
        self._record(index, step_id, label, given, because, time.perf_counter(), "skipped")

    def _record(
        self,
        index: int,
        step_id: str,
        label: str,
        given: Any,
        produced: Any,
        started: float,
        status: AlgorithmStepStatus,
    ) -> None:
        self.steps.append(
            AlgorithmPipelineStep(
                step_id=step_id,
                index=index,
                label=label,
                status=status,
                input_sha256=sha256_canonical(_plain(given)),
                output_sha256=None if produced is None else sha256_canonical(_plain(produced)),
                elapsed_ms=max((time.perf_counter() - started) * 1000.0, 0.0),
            )
        )


def _measured(value: float, unit: str = "") -> AlgorithmMetric:
    return AlgorithmMetric(value=float(value), origin="measured", unit=unit)


def _modelled(value: float, unit: str = "") -> AlgorithmMetric:
    return AlgorithmMetric(value=float(value), origin="modelled", unit=unit)


def _archived(value: float, unit: str = "") -> AlgorithmMetric:
    return AlgorithmMetric(value=float(value), origin="archived", unit=unit)


def _curve(values: Sequence[float], origin: str, label: str, unit: str = "") -> AlgorithmCurve:
    finite = [float(value) if math.isfinite(value) else 0.0 for value in values]
    return AlgorithmCurve(values=tuple(finite), origin=origin, unit=unit, label=label)  # type: ignore[arg-type]


def _finish(
    algorithm_id: str,
    name: str,
    provenance: str,
    inputs: AlgorithmBenchmarkInput,
    params: Mapping[str, Any],
    pipeline: _Pipeline,
    metrics: Mapping[str, AlgorithmMetric],
    curves: Mapping[str, AlgorithmCurve],
    started: float,
) -> AlgorithmBenchmarkResult:
    return AlgorithmBenchmarkResult(
        algorithm_id=algorithm_id,
        algorithm_version=PLUGIN_VERSION,
        provenance=provenance,
        metrics=dict(metrics),
        curves=dict(curves),
        pipeline=tuple(pipeline.steps),
        params=dict(params),
        input=inputs,
        elapsed_ms=max((time.perf_counter() - started) * 1000.0, 0.0),
        confidence_level=(
            ConfidenceLevel.MODEL_ASSUMPTION
            if provenance == DEMO_SCRIPT
            else ConfidenceLevel.HYBRID_CALIBRATED
        ),
    )


# ---------------------------------------------------------------------------
# VI-RT: dynamic paths, solved incrementally
# ---------------------------------------------------------------------------


class VirtRtBenchmark:
    """VI-RT: the paths of a scene traced again as its receivers move, by solving only what changed.

    The demonstration this follows has fixed transmitters and many receivers, some standing still
    and some moving, and asks what every path costs at each frame. A full solver traces every path
    at every frame. An incremental one traces a path again only when one of its ends has moved
    since it was last traced, by more than a tolerance, and keeps what it found for the rest. Both
    are run here for every frame and timed, and the field they give is checked to be the same.
    """

    algorithm_id = VI_RT
    name = "VI-RT: dynamic paths, solved incrementally"
    metric_names = ("incremental_ms", "full_ms", "speedup", "rays_reused", "rays_traced", "frames")

    def __init__(self, data: BenchmarkData) -> None:
        self._data = data

    def run_benchmark(
        self, inputs: AlgorithmBenchmarkInput, params: dict[str, Any], rng: DeterministicRng
    ) -> AlgorithmBenchmarkResult:
        started = time.perf_counter()
        frames = int(params.get("frames", 12))
        rays = int(params.get("rays", 120))
        move_m = float(params.get("move_m", 1.0))
        tolerance_m = float(params.get("reuse_tolerance_m", 0.5))
        pipeline = _Pipeline(
            (
                ("load_scene", "Load the venue and lay out the rays"),
                ("detect_changes", "Find the paths that change as the scene moves"),
                ("trace_paths", "Trace every frame, in full and incrementally"),
                ("assemble_field", "Assemble the field of every frame and compare the two"),
            )
        )
        scene = pipeline.run(
            0,
            {"venue_id": inputs.venue_id, "rays": rays, "frames": frames},
            lambda: _layout(self._data, inputs.venue_id, rays, rng),
        )
        changes = pipeline.run(
            1,
            {"frames": frames, "move_m": move_m, "reuse_tolerance_m": tolerance_m},
            lambda: {"moving_rays": int(scene.movers.sum()), "frames": frames},
        )
        del changes
        traced = pipeline.run(
            2,
            {"rays": rays, "frames": frames},
            lambda: _trace_frames(scene, frames, move_m, tolerance_m),
            reported=lambda outcome: {
                "incremental_field": outcome["incremental_field"],
                "rays_reused": outcome["reused"],
                "rays_traced": outcome["traced"],
            },
        )
        pipeline.run(
            3,
            {"frames": frames},
            lambda: {
                "last_field": traced["incremental_field"][-1],
                "same_as_full": traced["incremental_field"] == traced["full_field"],
            },
        )
        incremental_ms = float(traced["incremental_ms"].sum())
        full_ms = float(traced["full_ms"].sum())
        return _finish(
            self.algorithm_id,
            self.name,
            DEMO_SCRIPT,
            inputs,
            params,
            pipeline,
            {
                "incremental_ms": _measured(incremental_ms, "ms"),
                "full_ms": _measured(full_ms, "ms"),
                "speedup": _measured(full_ms / incremental_ms if incremental_ms > 0.0 else 0.0),
                "rays_reused": _measured(traced["reused"], "rays"),
                "rays_traced": _measured(traced["traced"], "rays"),
                "frames": _modelled(frames, "frames"),
            },
            {
                "incremental_ms": _curve(
                    traced["incremental_ms"], "measured", "VI-RT per frame", "ms"
                ),
                "full_ms": _curve(traced["full_ms"], "measured", "full trace per frame", "ms"),
            },
            started,
        )


@dataclass(frozen=True)
class _Scene:
    transmitters: npt.NDArray[np.float64]
    receivers: npt.NDArray[np.float64]
    movers: npt.NDArray[np.bool_]
    forms: dict[str, Any]
    spheres: tuple[Any, ...]
    by_id: dict[str, Any]


def _layout(data: BenchmarkData, venue_id: str | None, rays: int, rng: DeterministicRng) -> _Scene:
    """Where the benchmark's transmitters and receivers stand.

    The bodies are the venue's when the store holds that venue, and a reference scene of twelve
    blocks otherwise. Every other receiver moves: the ones that stand still are the paths an
    incremental solver can keep from one frame to the next.
    """
    obstacles = data.venue_obstacles(venue_id) if venue_id else ()
    if not obstacles:
        obstacles = _reference_blocks()
    from wsim.twin._radio import bounding_spheres

    transmitters = np.array(
        [[0.0, 0.0, 25.0], [400.0, 0.0, 25.0], [0.0, 300.0, 25.0], [400.0, 300.0, 25.0]]
    )
    receivers = np.array(
        [[rng.uniform(0.0, 400.0), rng.uniform(0.0, 300.0), 1.5] for _ in range(rays)]
    ).reshape(rays, 3)
    movers = np.zeros(rays, dtype=bool)
    movers[1::2] = True
    forms = {obstacle.obstacle_id: _body(obstacle) for obstacle in obstacles}
    spheres = tuple(sphere for sphere in bounding_spheres(obstacles) if sphere.obstacle_id in forms)
    return _Scene(
        transmitters,
        receivers,
        movers,
        forms,
        spheres,
        {s.obstacle_id: forms[s.obstacle_id] for s in spheres},
    )


def _reference_blocks() -> tuple[VenueObstacle, ...]:
    return tuple(
        VenueObstacle(
            obstacle_id=f"block-{index:02d}",
            name=f"block {index}",
            position_m=(40.0 + 80.0 * (index % 5), 60.0 + 90.0 * (index // 5), 15.0),
            size_m=(30.0, 30.0, 30.0),
            attenuation_db=15.0,
        )
        for index in range(12)
    )


def _trace_frames(scene: _Scene, frames: int, move_m: float, tolerance_m: float) -> dict[str, Any]:
    """Trace every frame twice — once solving only what changed, once in full — timing each."""
    receivers = scene.receivers.copy()
    step = np.array([move_m, 0.0, 0.0])
    known: list[float | None] = [None] * len(receivers)
    moved = np.zeros(len(receivers))
    incremental_ms: list[float] = []
    full_ms: list[float] = []
    incremental_field: list[list[float]] = []
    full_field: list[list[float]] = []
    reused = traced = 0
    for _ in range(frames):
        receivers[scene.movers] += step
        moved[scene.movers] += move_m
        clock = time.perf_counter()
        frame: list[float] = []
        for index in range(len(receivers)):
            if moved[index] <= tolerance_m and known[index] is not None:
                reused += 1
                frame.append(known[index] or 0.0)
                continue
            traced += 1
            cost = _cost(scene, index, receivers)
            known[index] = cost
            frame.append(cost)
        incremental_ms.append((time.perf_counter() - clock) * 1000.0)
        incremental_field.append(frame)
        moved[:] = 0.0
        clock = time.perf_counter()
        whole: list[float] = []
        for index in range(len(receivers)):
            whole.append(_cost(scene, index, receivers))
        full_ms.append((time.perf_counter() - clock) * 1000.0)
        full_field.append(whole)
    return {
        "incremental_ms": np.asarray(incremental_ms),
        "full_ms": np.asarray(full_ms),
        "incremental_field": incremental_field,
        "full_field": full_field,
        "reused": reused,
        "traced": traced,
    }


def _cost(scene: _Scene, index: int, receivers: npt.NDArray[np.float64]) -> float:
    """What the bodies of the scene cost the path from a receiver to the transmitter it faces."""
    start = scene.transmitters[index % len(scene.transmitters)]
    end = receivers[index]
    near = [
        scene.by_id[sphere.obstacle_id]
        for sphere in scene.spheres
        if _distance_to_segment(sphere.center, start, end) <= sphere.radius
    ]
    if not near:
        return 0.0
    return float(trace_ray_occlusion(start, end, near, frequency_hz=2.4e9).total_attenuation_db)


def _distance_to_segment(point: Any, start: Any, end: Any) -> float:
    origin, target, where = (np.asarray(item, dtype=np.float64) for item in (start, end, point))
    heading = target - origin
    length = float(heading @ heading)
    if length <= 0.0:
        return float(np.linalg.norm(where - origin))
    along = min(max(float((where - origin) @ heading) / length, 0.0), 1.0)
    return float(np.linalg.norm(where - (origin + along * heading)))


# ---------------------------------------------------------------------------
# MC-FM: a wireless field reconstructed from sparse samples
# ---------------------------------------------------------------------------


class McFmBenchmark:
    """MC-FM: a wireless field reconstructed from a few samples, beside three simpler ways.

    A field is known at a handful of points — where a walk measured it — and wanted everywhere.
    The demonstration this follows reconstructs it four ways and scores each against the field
    where it is truly known: MC-FM (here a smooth correction that carries each sample's residual to
    the points around it, the reference of the script's flow-matching model), inverse-distance
    weighting, the nearest sample, and a plane fitted to the samples. The error of each is the mean
    absolute error, the same normalised by the range of the field, and the root mean square error.
    """

    algorithm_id = MC_FM
    name = "MC-FM: a wireless field reconstructed from sparse samples"
    metric_names = ("mae_db", "nmae", "rmse_db", "samples")

    def __init__(self, data: BenchmarkData | None = None) -> None:
        del data  # the field is modelled; nothing is read from the store

    def run_benchmark(
        self, inputs: AlgorithmBenchmarkInput, params: dict[str, Any], rng: DeterministicRng
    ) -> AlgorithmBenchmarkResult:
        started = time.perf_counter()
        grid = int(params.get("grid", 20))
        samples = int(params.get("samples", 40))
        kernel_m = float(params.get("kernel_m", 60.0))
        pipeline = _Pipeline(
            (
                ("make_field", "Make the field that is to be reconstructed"),
                ("sample_field", "Sample the field where it was measured"),
                ("reconstruct", "Reconstruct the field four ways"),
                ("score", "Score each reconstruction against the field"),
            )
        )
        truth = pipeline.run(0, {"grid": grid}, lambda: _truth_field(grid))
        where, values = pipeline.run(
            1, {"samples": samples}, lambda: _sample_points(grid, samples, rng)
        )
        methods = pipeline.run(
            2,
            {"methods": _METHODS, "kernel_m": kernel_m},
            lambda: {name: _reconstruct(name, where, values, grid, kernel_m) for name in _METHODS},
        )
        scored = pipeline.run(3, {"holdout": int(truth.size)}, lambda: _score(methods, truth))
        best = scored["mc_fm"]
        return _finish(
            self.algorithm_id,
            self.name,
            DEMO_SCRIPT,
            inputs,
            params,
            pipeline,
            {
                "mae_db": _modelled(best["mae"], "dB"),
                "nmae": _modelled(best["nmae"]),
                "rmse_db": _modelled(best["rmse"], "dB"),
                "samples": _modelled(samples, "points"),
                **{
                    f"{method}_{name}": _modelled(errors[name], "dB" if name != "nmae" else "")
                    for method, errors in scored.items()
                    for name in ("mae", "nmae", "rmse")
                },
            },
            {
                f"{method}_error_db": _curve(
                    errors["absolute"], "modelled", f"{method} error", "dB"
                )
                for method, errors in scored.items()
            },
            started,
        )


_METHODS = ("mc_fm", "idw", "nearest", "plane")
_SIDE_M = 400.0


def _truth_field(grid: int) -> Array:
    """A field over a square: a wave losing with distance, with a ripple standing in for the
    standing waves of a room."""
    axis = np.linspace(0.0, _SIDE_M, grid)
    x, y = np.meshgrid(axis, axis)
    distance = np.maximum(np.hypot(x - 200.0, y - 200.0), 1.0)
    return -40.0 - 30.0 * np.log10(distance) + 3.0 * np.sin(x / 23.0) * np.cos(y / 31.0)


def _sample_points(grid: int, samples: int, rng: DeterministicRng) -> tuple[Array, Array]:
    """The grid cells where the field was sampled, spread by a seeded draw, and the value in
    each."""
    truth = _truth_field(grid)
    cells = np.asarray(
        [[int(rng.integers(0, grid)), int(rng.integers(0, grid))] for _ in range(samples)],
        dtype=np.float64,
    )
    return cells, truth[cells[:, 1].astype(int), cells[:, 0].astype(int)]


def _reconstruct(method: str, cells: Array, values: Array, grid: int, kernel_m: float) -> Array:
    """The whole field, made from the samples by one of the four methods, cell by cell."""
    cell_m = _SIDE_M / max(grid - 1, 1)
    rows, columns = np.meshgrid(np.arange(grid), np.arange(grid), indexing="ij")
    points_m = np.stack((columns.ravel() * cell_m, rows.ravel() * cell_m), axis=1)
    samples_m = cells * cell_m
    distances = np.linalg.norm(points_m[:, None, :] - samples_m[None, :, :], axis=2)
    if method == "nearest":
        return values[np.argmin(distances, axis=1)].reshape(grid, grid).astype(np.float64)
    if method == "idw":
        weights = 1.0 / np.maximum(distances, 1e-6) ** 2
        weighted = (weights * values[None, :]).sum(axis=1) / weights.sum(axis=1)
        return np.asarray(weighted.reshape(grid, grid), dtype=np.float64)
    design = np.column_stack((np.ones(len(samples_m)), samples_m))
    coefficients = np.linalg.lstsq(design, values, rcond=None)[0]
    plane = (np.column_stack((np.ones(len(points_m)), points_m)) @ coefficients).reshape(grid, grid)
    if method == "plane":
        return plane
    # MC-FM's reference: the plane, plus a smooth correction that carries each sample's residual —
    # what the plane misses there — to the cells around it, weighted by a kernel of its distance.
    residual = values - design @ coefficients
    kernel = np.exp(-(distances**2) / (2.0 * kernel_m**2))
    total = kernel.sum(axis=1)
    correction = np.where(
        total > 0.0, (kernel * residual[None, :]).sum(axis=1) / np.maximum(total, 1e-12), 0.0
    )
    return (plane.ravel() + correction).reshape(grid, grid)


def _score(methods: Mapping[str, Array], truth: Array) -> dict[str, dict[str, Any]]:
    """Each method's error against the true field over every cell."""
    span = float(truth.max() - truth.min()) or 1.0
    scored: dict[str, dict[str, Any]] = {}
    for name in _METHODS:
        absolute = np.abs(methods[name] - truth).ravel()
        scored[name] = {
            "mae": float(absolute.mean()),
            "nmae": float(absolute.mean() / span),
            "rmse": float(np.sqrt((absolute**2).mean())),
            "absolute": absolute,
        }
    return scored


# ---------------------------------------------------------------------------
# RA-CTC: the channel coupled with the traffic
# ---------------------------------------------------------------------------


class RaCtcBenchmark:
    """RA-CTC: how the channel and the traffic of a scene act on each other, window by window.

    A terminal is offered packets at a steady rate. What gets through depends on what the channel
    can carry — the ratio it hears, turned into bits by the Shannon bound and capped by what its
    resource blocks carry — and what does not get through waits in its queue. The demonstration
    this follows runs that model over 250 statistics windows and sets it beside a curve archived
    from an ``ns-3`` run of the same queue model.

    Given a run, the channel is the ratio that run's packets met, window by window; given an
    archived curve, the model is set beside it and the error between the two is reported.
    """

    algorithm_id = RA_CTC
    name = "RA-CTC: the channel coupled with the traffic"
    metric_names = (
        "windows",
        "mean_queue_packets",
        "mean_throughput_mbps",
        "dropped_packets",
        "archive_queue_mae",
        "archive_queue_rmse",
        "archive_throughput_mae",
        "archive_throughput_rmse",
    )

    def __init__(self, data: BenchmarkData) -> None:
        self._data = data

    def run_benchmark(
        self, inputs: AlgorithmBenchmarkInput, params: dict[str, Any], rng: DeterministicRng
    ) -> AlgorithmBenchmarkResult:
        started = time.perf_counter()
        windows = int(params.get("windows", 250))
        arrivals_pps = float(params.get("arrivals_pps", 5.0))
        packet_bytes = int(params.get("packet_bytes", 1024))
        blocks = int(params.get("prbs", 50))
        provenance = DEMO_SCRIPT
        pipeline = _Pipeline(
            (
                ("load_channel", "Load the channel of every window"),
                ("couple", "Carry the offered traffic over the channel"),
                ("compare_archive", "Set the model beside an archived curve"),
                ("report", "Report the queue and the throughput of every window"),
            )
        )
        run = self._data.run(inputs.run_id) if inputs.run_id else None
        if run is not None and run.manifest.engine_backend.value == "ns3_5g_lena":
            provenance = NS3_5G_LENA
        channel = pipeline.run(
            0,
            {"run_id": inputs.run_id, "windows": windows},
            lambda: (
                run.sinr_by_window(100, windows) if run is not None else _model_sinr(windows, rng)
            ),
        )
        traffic = pipeline.run(
            1,
            {"arrivals_pps": arrivals_pps, "packet_bytes": packet_bytes, "prbs": blocks},
            lambda: _queue_model(channel, windows, arrivals_pps, packet_bytes, blocks),
        )
        archive: Any = None
        if inputs.dataset_uri:
            archive = self._data.archive(inputs.dataset_uri, inputs.dataset_sha256)
        compared = (
            _compare_archive(archive, traffic)
            if archive is not None
            else {"compared": False, "reason": "no archived curve was given"}
        )
        if archive is None:
            pipeline.skip(2, {"dataset_uri": inputs.dataset_uri}, compared)
        else:
            pipeline.run(2, {"dataset_uri": inputs.dataset_uri}, lambda: compared)
            if compared.get("compared"):
                provenance = ARCHIVE_CURVE
        pipeline.run(
            3,
            {"windows": windows},
            lambda: {"queue": traffic["queue"], "throughput": traffic["throughput"]},
        )
        metrics: dict[str, AlgorithmMetric] = {
            "windows": _modelled(windows, "windows"),
            "mean_queue_packets": _modelled(traffic["queue"].mean(), "packets"),
            "mean_throughput_mbps": _modelled(traffic["throughput"].mean(), "Mbit/s"),
            "dropped_packets": _modelled(float(traffic["dropped"].sum()), "packets"),
        }
        curves: dict[str, AlgorithmCurve] = {
            "queue_depth_packets": _curve(traffic["queue"], "modelled", "RA-CTC queue", "packets"),
            "throughput_mbps": _curve(
                traffic["throughput"], "modelled", "RA-CTC throughput", "Mbit/s"
            ),
        }
        for name, value in compared.items():
            if name.startswith("archive_") and isinstance(value, float):
                metrics[name] = _archived(value, "packets" if "queue" in name else "Mbit/s")
        series_of_archive = compared.get("archive_series")
        archive_series: Mapping[str, Any] = (
            series_of_archive if isinstance(series_of_archive, dict) else {}
        )
        for name, series in archive_series.items():
            curves[f"archive_{name}"] = _curve(series, "archived", f"archived {name}")
        return _finish(
            self.algorithm_id,
            self.name,
            provenance,
            inputs,
            params,
            pipeline,
            metrics,
            curves,
            started,
        )


def _model_sinr(windows: int, rng: DeterministicRng) -> Array:
    """The channel of a modelled scene: a steady ratio with slow fades, drawn from a seeded
    stream."""
    fades = np.asarray([rng.gauss(10.0, 3.0) for _ in range(windows // 10 + 1)])
    return np.repeat(fades, 10)[:windows]


def _queue_model(
    sinr_db: Array, windows: int, arrivals_pps: float, packet_bytes: int, blocks: int
) -> dict[str, Array]:
    """What a terminal gets through over ``sinr_db``, and what waits for it, window by window.

    A window is 100 ms. The channel carries the lesser of the Shannon bound over a 20 MHz carrier
    and what ``blocks`` resource blocks carry at the ratio's efficiency; a queue longer than
    ``_QUEUE_LIMIT_PACKETS`` drops what arrives on top.
    """
    window_s = 0.1
    ratio = 10.0 ** (np.asarray(sinr_db, dtype=np.float64)[:windows] / 10.0)
    efficiency = np.log2(1.0 + ratio)
    capacity_bps = np.minimum(20e6 * efficiency, blocks * 180e3 * efficiency)
    offered_bits = arrivals_pps * packet_bytes * 8.0 * window_s
    served = np.zeros(windows)
    queue = np.zeros(windows)
    dropped = np.zeros(windows)
    waiting_bits = 0.0
    for window in range(windows):
        room = _QUEUE_LIMIT_PACKETS * packet_bytes * 8.0 - waiting_bits
        taken = min(offered_bits, max(room, 0.0))
        dropped[window] = (offered_bits - taken) / (packet_bytes * 8.0)
        waiting_bits += taken
        sent_bits = min(waiting_bits, float(capacity_bps[window]) * window_s)
        waiting_bits -= sent_bits
        served[window] = sent_bits / window_s / 1e6
        queue[window] = waiting_bits / (packet_bytes * 8.0)
    return {"queue": queue, "throughput": served, "dropped": dropped}


#: How many packets a terminal's queue holds before what arrives on top is dropped.
_QUEUE_LIMIT_PACKETS = 200.0

_QUEUE_METRICS = ("queue_depth_packets", "queue_depth", "queue_depth_mb")
_THROUGHPUT_METRICS = ("throughput_mbps", "throughput")


def _compare_archive(archive: Any, traffic: Mapping[str, Array]) -> dict[str, Any]:
    """The model's queue and throughput beside an archived curve's, and the error between them."""
    compared: dict[str, Any] = {"compared": False}
    series: dict[str, Any] = {}
    for names, ours, prefix in (
        (_QUEUE_METRICS, traffic["queue"], "archive_queue"),
        (_THROUGHPUT_METRICS, traffic["throughput"], "archive_throughput"),
    ):
        for name in names:
            curve = next(
                (item for item in getattr(archive, "curves", ()) if item.metric_name == name), None
            )
            if curve is None or not curve.values:
                continue
            archived = curve.values
            length = min(len(archived), len(ours))
            error = np.asarray(archived[:length], dtype=np.float64) - ours[:length]
            compared[f"{prefix}_mae"] = float(np.abs(error).mean())
            compared[f"{prefix}_rmse"] = float(np.sqrt((error**2).mean()))
            series[name] = archived
            compared["compared"] = True
            break
    compared["archive_series"] = series
    return compared


# ---------------------------------------------------------------------------
# The manifests
# ---------------------------------------------------------------------------


def _manifest(
    plugin_id: str, entrypoint: str, schema: dict[str, Any], description: str
) -> PluginManifest:
    return PluginManifest(
        plugin_id=plugin_id,
        version=PLUGIN_VERSION,
        kind=PluginKind.ALGORITHM_BENCHMARK,
        entrypoint=entrypoint,
        config_schema={**schema, "description": description},
        dependencies_lock_hash=sha256_canonical({"requirements": ["numpy>=2.0", "pyarrow>=18.0"]}),
    )


_INTEGER = {"type": "integer", "minimum": 1}
_NUMBER = {"type": "number"}


def virt_rt_manifest() -> PluginManifest:
    """The ``PluginManifest`` of the VI-RT benchmark."""
    return _manifest(
        VI_RT,
        f"{VI_RT}:VirtRtBenchmark",
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "frames": {**_INTEGER, "default": 12, "maximum": 200},
                "rays": {**_INTEGER, "default": 120, "maximum": 2000},
                "move_m": {**_NUMBER, "exclusiveMinimum": 0, "default": 1.0},
                "reuse_tolerance_m": {**_NUMBER, "minimum": 0, "default": 0.5},
            },
        },
        "VI-RT: trace a moving scene's paths again by solving only what changed.",
    )


def mc_fm_manifest() -> PluginManifest:
    """The ``PluginManifest`` of the MC-FM benchmark."""
    return _manifest(
        MC_FM,
        f"{MC_FM}:McFmBenchmark",
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "grid": {**_INTEGER, "default": 20, "maximum": 80},
                "samples": {**_INTEGER, "default": 40, "maximum": 2000},
                "kernel_m": {**_NUMBER, "exclusiveMinimum": 0, "default": 60.0},
            },
        },
        "MC-FM: reconstruct a wireless field from sparse samples and score four methods.",
    )


def ra_ctc_manifest() -> PluginManifest:
    """The ``PluginManifest`` of the RA-CTC benchmark."""
    return _manifest(
        RA_CTC,
        f"{RA_CTC}:RaCtcBenchmark",
        {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "windows": {**_INTEGER, "default": 250, "maximum": 2000},
                "arrivals_pps": {**_NUMBER, "exclusiveMinimum": 0, "default": 5.0},
                "packet_bytes": {**_INTEGER, "default": 1024},
                "prbs": {**_INTEGER, "default": 50, "maximum": 400},
            },
        },
        "RA-CTC: carry offered traffic over a channel window by window, beside an archived curve.",
    )


BENCHMARKS: dict[str, tuple[Callable[[], PluginManifest], str]] = {
    VI_RT: (virt_rt_manifest, VirtRtBenchmark.name),
    MC_FM: (mc_fm_manifest, McFmBenchmark.name),
    RA_CTC: (ra_ctc_manifest, RaCtcBenchmark.name),
}

__all__ = [
    "ARCHIVE_CURVE",
    "BENCHMARKS",
    "BenchRun",
    "BenchmarkData",
    "DEMO_SCRIPT",
    "MC_FM",
    "NS3_5G_LENA",
    "PLUGIN_VERSION",
    "PROVENANCES",
    "RA_CTC",
    "VI_RT",
    "McFmBenchmark",
    "RaCtcBenchmark",
    "VirtRtBenchmark",
    "mc_fm_manifest",
    "ra_ctc_manifest",
    "virt_rt_manifest",
]
