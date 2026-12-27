"""Measured runs of the two scenes the Digital Twin ships at scale (seam S4, measured).

The campus of 滨江科创园 and the corridor of the High-Speed Heterogeneous Network are run for
sixty seconds of virtual time on the reference engine, through a real gateway, and what the run
costs is read from the gateway's own records: how long the scenario took to compile, how long
the engine took, how much memory the process held at its most, and how quickly a page of the
windowed playback is answered and how large it is.

The measurement is one function, :func:`measure_scene`, so that a test and the command line
read the same numbers. From the repository's root::

    uv run python -m tests.test_e2e_twin.benchmark                     # both scenes, 60 s
    uv run python -m tests.test_e2e_twin.benchmark --scenes campus-binjiang-uplink-grant \
        --duration-s 5
    uv run python -m tests.test_e2e_twin.benchmark --trace-memory --json scale.json

The command line stands on the platform's own packages alone, as a deployment does: it takes
nothing from the helpers of the other test suites, which are importable only under pytest.

``--trace-memory`` also follows every allocation the interpreter makes (``tracemalloc``), which
reports the peak of what Python allocated where a process's resident set cannot say so. It
slows the engine down several times over, so the durations measured beside it are not the
durations of an untraced run, and a run with it says so in ``memory_was_traced``.

A process's resident set is read as its greatest since the process began (``ru_maxrss``), which
never falls: measured after an earlier run in the same process, a run can show no growth at all.
"""

from __future__ import annotations

import argparse
import json
import resource
import statistics
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI

from wsim.contracts import EngineBackendKind, NodeRole, TwinSceneBundle
from wsim.gateway import GatewayService, create_gateway_app
from wsim.gateway.identity import bootstrap_administrator, create_access_token
from wsim.store import SqliteArtifactStore

from .support import scene_run_for

if TYPE_CHECKING:
    # Only the annotations name the test client here, and :func:`_gateway` imports it where a
    # client is made: its import makes the test client's library print a notice of its own
    # deprecation, which a request for this command's help need not read.
    from fastapi.testclient import TestClient

#: The scene of the campus (滨江科创园) and the preset of the high-speed corridor, by bundle id.
CAMPUS_SCENE = "campus-binjiang-uplink-grant"
HIGH_SPEED_SCENE = "high-speed-hetero"
SCALE_SCENES = (CAMPUS_SCENE, HIGH_SPEED_SCENE)

#: The administrator whose client measures, on a store of the measurement's own.
BENCHMARK_ADMINISTRATOR = "scale-benchmark"
ADMINISTRATOR_PASSWORD = "scale-benchmark's-own-store"

#: How long the two scenes run, in virtual time, as the platform ships them.
SHIPPED_DURATION_S = 60.0

#: The statistics window the console plays a run back in, and how many windows a page holds.
SCALE_WINDOW_MS = 100
PLAYBACK_PAGE = 60

#: The stages of the job pipeline whose time the benchmark reports, in the order they run.
STAGES = ("compile_validate", "materialize", "engine_run", "analyze_verify", "archive")

#: How long to follow a job before the measurement gives up. The high-speed corridor takes
#: minutes on the reference engine; the budget is generous because a shared host is slower still.
JOB_TIMEOUT_S = 7_200.0

#: How a page of frames is refused as too slow: the brief's bound, two seconds for sixty windows.
PAGE_LATENCY_BOUND_S = 2.0


@dataclass(frozen=True)
class ScaleBenchmark:
    """What one measured run of one scene cost, and what its playback answers."""

    scene_id: str
    venue_id: str
    duration_s: float
    nodes: int
    base_stations: int
    """The nodes whose profile is a base station's, a gateway's or a relay's (GLOSSARY.md): a
    gateway that terminals send to directly, and a relay that carries a cell for them."""
    terminals: int
    """The nodes whose profile is a terminal's; a scene's other nodes are neither."""
    window_ms: int
    frames: int
    """The windows the run was aggregated into: ``duration_s`` divided by ``window_ms``."""
    job_wall_s: float
    """From the request that queued the run to the moment its job ended."""
    stage_s: dict[str, float]
    """How long each stage of the job pipeline took, as the gateway recorded it."""
    resident_before_mb: float
    """The process's resident set before the run, as its greatest since the process began."""
    resident_peak_mb: float
    """The process's resident set at its greatest by the end of the run."""
    traced_peak_mb: float | None
    """The most the interpreter had allocated at any moment of the run; ``None`` unless traced."""
    memory_was_traced: bool
    meta_latency_ms: float
    meta_bytes: int
    page_latency_ms: list[float] = field(default_factory=list)
    """Each page of the playback, from the first window to the last: how long it took to answer."""
    page_bytes: list[int] = field(default_factory=list)
    detail_latency_ms: float = 0.0
    export_csv_s: float = 0.0
    export_json_s: float = 0.0
    export_csv_bytes: int = 0
    export_json_bytes: int = 0
    network_kpis: dict[str, Any] = field(default_factory=dict)
    """The network's readings over the last window of the run."""

    @property
    def resident_growth_mb(self) -> float:
        """How much the run grew the process's resident set at its most: nothing, when an earlier
        run in the same process had already taken the process to as much."""
        return self.resident_peak_mb - self.resident_before_mb

    @property
    def pages(self) -> int:
        return len(self.page_latency_ms)

    @property
    def worst_page_latency_ms(self) -> float:
        return max(self.page_latency_ms, default=0.0)

    @property
    def largest_page_bytes(self) -> int:
        return max(self.page_bytes, default=0)

    def as_dict(self) -> dict[str, Any]:
        """The measurement as the command line prints it and a report keeps it."""
        kept = asdict(self)
        kept["resident_growth_mb"] = round(self.resident_growth_mb, 1)
        kept["worst_page_latency_ms"] = round(self.worst_page_latency_ms, 1)
        kept["largest_page_bytes"] = self.largest_page_bytes
        return kept


@contextmanager
def _gateway() -> Iterator[tuple[GatewayService, TestClient]]:
    """A gateway over a store of its own, on the reference engine and the official plugins, and an
    administrator's client of it — closed when the block ends."""
    from fastapi.testclient import TestClient

    with (
        tempfile.TemporaryDirectory() as scratch,
        SqliteArtifactStore(Path(scratch) / "store") as store,
    ):
        administrator = bootstrap_administrator(
            store, BENCHMARK_ADMINISTRATOR, ADMINISTRATOR_PASSWORD
        )
        _, token = create_access_token(
            store, administrator, administrator.user_id, "scale-benchmark"
        )
        service = GatewayService(store)
        try:
            application: FastAPI = create_gateway_app(service=service)
            with TestClient(
                application,
                headers={"Authorization": f"Bearer {token}"},
            ) as client:
                yield service, client
        finally:
            service.close()


def _resident_mb() -> float:
    """The process's resident set at its greatest since it began, in mebibytes."""
    largest = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports the figure in bytes, Linux in kibibytes.
    return largest / (1024 * 1024) if sys.platform == "darwin" else largest / 1024


def scene_of(client: TestClient, scene_id: str) -> TwinSceneBundle:
    """A scene the platform ships, as the gateway answers it: the corridor by its preset route,
    every other by the scene library."""
    if scene_id == HIGH_SPEED_SCENE:
        response = client.get("/api/v1/twin/presets/high-speed-heterogeneous")
    else:
        response = client.get(f"/api/v1/twin/scenes/{scene_id}")
    assert response.status_code == 200, response.text
    return TwinSceneBundle.model_validate(response.json()["bundle"])


def _wait_for_job(client: TestClient, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + JOB_TIMEOUT_S
    while time.monotonic() < deadline:
        job: dict[str, Any] = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish in {JOB_TIMEOUT_S:g} s")


def _nodes_with_role(scene: TwinSceneBundle, role: NodeRole) -> int:
    """The nodes of a scene whose profile has ``role``."""
    roles = {key: profile.role for key, profile in scene.scenario.node_profiles.items()}
    return sum(1 for node in scene.scenario.nodes.values() if roles.get(node.profile_id) == role)


def measure_scene(
    scene_id: str,
    *,
    duration_s: float = SHIPPED_DURATION_S,
    window_ms: int = SCALE_WINDOW_MS,
    page_size: int = PLAYBACK_PAGE,
    trace_memory: bool = False,
) -> ScaleBenchmark:
    """Run ``scene_id`` for ``duration_s`` of virtual time through a real gateway and measure it.

    The run is the one the console's workbench makes: a twin session on the scene, computed
    exactly from the beginning on the reference engine. Its durations are the gateway's own
    records of the job's stages. Its memory is the process's resident set at its most, and —
    only when ``trace_memory`` is asked for — the interpreter's allocations at their most, which
    slows the run down and makes its durations those of a traced run.
    """
    with _gateway() as (_, client):
        scene = scene_run_for(scene_of(client, scene_id), duration_s)
        opened = client.post(
            "/api/v1/twin/sessions",
            json={
                "bundle": scene.model_dump(mode="json"),
                "engine_backend": EngineBackendKind.PYTHON_REF.value,
                "window_ms": window_ms,
            },
        )
        assert opened.status_code == 201, opened.text
        session_id: str = opened.json()["session_id"]

        resident_before = _resident_mb()
        if trace_memory:
            tracemalloc.start()
        try:
            queued_at = time.perf_counter()
            queued = client.post(f"/api/v1/twin/sessions/{session_id}/run")
            assert queued.status_code == 202, queued.text
            job = _wait_for_job(client, str(queued.json()["job_id"]))
            job_wall_s = time.perf_counter() - queued_at
            traced_peak = (
                tracemalloc.get_traced_memory()[1] / (1024 * 1024) if trace_memory else None
            )
        finally:
            if tracemalloc.is_tracing():
                tracemalloc.stop()
        assert job["status"] == "succeeded", job
        resident_peak = _resident_mb()

        records = client.get(
            "/api/v1/twin/pipeline/events", params={"job_id": job["job_id"]}
        ).json()
        stage_s = {
            record["stage"]: round(record["elapsed_ms"] / 1000, 3)
            for record in records
            if record["stage"] in STAGES
        }
        run_id = str(job["result"]["run_id"])

        started = time.perf_counter()
        meta = client.get(f"/api/v1/twin/runs/{run_id}/playback/meta")
        meta_latency_ms = (time.perf_counter() - started) * 1000
        assert meta.status_code == 200, meta.text

        page_latency_ms: list[float] = []
        page_bytes: list[int] = []
        last: dict[str, Any] = {}
        from_idx = 0
        while True:
            started = time.perf_counter()
            page = client.get(
                f"/api/v1/twin/runs/{run_id}/playback/frames",
                params={"from_idx": from_idx, "limit": page_size},
            )
            page_latency_ms.append((time.perf_counter() - started) * 1000)
            assert page.status_code == 200, page.text
            page_bytes.append(len(page.content))
            last = page.json()
            if not last["frames"] or last["next_from_idx"] is None:
                break
            from_idx = int(last["next_from_idx"])

        started = time.perf_counter()
        detail = client.get(
            f"/api/v1/twin/runs/{run_id}/playback/detail",
            params={"node_id": "bs-0", "window_idx": max(0, meta.json()["frame_count"] // 2)},
        )
        detail_latency_ms = (time.perf_counter() - started) * 1000
        assert detail.status_code == 200, detail.text

        exports: dict[str, tuple[float, int]] = {}
        for document_format in ("csv", "json"):
            started = time.perf_counter()
            exported = client.get(
                f"/api/v1/twin/runs/{run_id}/export", params={"format": document_format}
            )
            exports[document_format] = (time.perf_counter() - started, len(exported.content))
            assert exported.status_code == 200, exported.text

        return ScaleBenchmark(
            scene_id=scene_id,
            venue_id=scene.venue.venue_id,
            duration_s=scene.scenario.duration_s,
            nodes=len(scene.scenario.nodes),
            base_stations=_nodes_with_role(scene, NodeRole.GATEWAY)
            + _nodes_with_role(scene, NodeRole.RELAY),
            terminals=_nodes_with_role(scene, NodeRole.TERMINAL),
            window_ms=window_ms,
            frames=int(meta.json()["frame_count"]),
            job_wall_s=round(job_wall_s, 3),
            stage_s=stage_s,
            resident_before_mb=round(resident_before, 1),
            resident_peak_mb=round(resident_peak, 1),
            traced_peak_mb=None if traced_peak is None else round(traced_peak, 1),
            memory_was_traced=trace_memory,
            meta_latency_ms=round(meta_latency_ms, 1),
            meta_bytes=len(meta.content),
            page_latency_ms=[round(each, 1) for each in page_latency_ms],
            page_bytes=page_bytes,
            detail_latency_ms=round(detail_latency_ms, 1),
            export_csv_s=round(exports["csv"][0], 3),
            export_json_s=round(exports["json"][0], 3),
            export_csv_bytes=exports["csv"][1],
            export_json_bytes=exports["json"][1],
            network_kpis=dict(last["frames"][-1]["network"]) if last.get("frames") else {},
        )


def summary_line(measured: ScaleBenchmark) -> str:
    """One line that says what a measured run cost."""
    stages = "  ".join(
        f"{name}={measured.stage_s.get(name, 0.0):.2f}s"
        for name in STAGES
        if name in measured.stage_s
    )
    traced = (
        "untraced"
        if measured.traced_peak_mb is None
        else f"{measured.traced_peak_mb:.0f} MiB allocated"
    )
    return (
        f"{measured.scene_id} ({measured.nodes} nodes: {measured.base_stations} base stations,"
        f" {measured.terminals} terminals,"
        f" {measured.nodes - measured.base_stations - measured.terminals} of other kinds) for"
        f" {measured.duration_s:g} s"
        f" in windows of {measured.window_ms} ms: {measured.frames} frames\n"
        f"    job {measured.job_wall_s:.2f} s wall  [{stages}]\n"
        f"    memory: resident set {measured.resident_before_mb:.0f} MiB before,"
        f" {measured.resident_peak_mb:.0f} MiB at most (+{measured.resident_growth_mb:.0f} MiB);"
        f" peak {traced}\n"
        f"    playback meta: {measured.meta_latency_ms:.0f} ms,"
        f" {measured.meta_bytes / 1024:.0f} KiB\n"
        f"    playback pages of {PLAYBACK_PAGE} frames: {measured.pages} pages,"
        f" {statistics.mean(measured.page_latency_ms) if measured.page_latency_ms else 0.0:.0f} ms"
        f" mean, {measured.worst_page_latency_ms:.0f} ms at most,"
        f" {measured.largest_page_bytes / (1024 * 1024):.1f} MiB at most a page\n"
        f"    playback detail: {measured.detail_latency_ms:.0f} ms;"
        f" export csv {measured.export_csv_s:.2f} s / {measured.export_csv_bytes / 1024:.0f} KiB,"
        f" json {measured.export_json_s:.2f} s"
        f" / {measured.export_json_bytes / (1024 * 1024):.1f} MiB"
    )


def main(argv: list[str] | None = None) -> int:
    """The command line: measure each scene named and print what its run cost."""
    parser = argparse.ArgumentParser(
        prog="uv run python -m tests.test_e2e_twin.benchmark",
        description=__doc__.split("\n\n", 1)[0],
    )
    parser.add_argument(
        "--scenes",
        nargs="+",
        default=list(SCALE_SCENES),
        choices=SCALE_SCENES,
        help="the scenes to run (default: both)",
    )
    parser.add_argument(
        "--duration-s",
        type=float,
        default=SHIPPED_DURATION_S,
        help=f"virtual seconds to run each scene for (default: {SHIPPED_DURATION_S:g})",
    )
    parser.add_argument(
        "--trace-memory",
        action="store_true",
        help="also follow the interpreter's allocations, which slows the run several times over",
    )
    parser.add_argument("--json", type=Path, default=None, help="also write every measurement here")
    arguments = parser.parse_args(argv)

    measured = []
    for scene_id in arguments.scenes:
        print(f"running {scene_id} for {arguments.duration_s:g} s ...", flush=True)
        started = time.perf_counter()
        one = measure_scene(
            scene_id, duration_s=arguments.duration_s, trace_memory=arguments.trace_memory
        )
        print(f"done in {time.perf_counter() - started:.1f} s of wall time", flush=True)
        print(summary_line(one), flush=True)
        measured.append(one)
    if arguments.json is not None:
        arguments.json.write_text(
            json.dumps({"measurements": [one.as_dict() for one in measured]}, indent=2),
            encoding="utf-8",
        )
        print(f"wrote {arguments.json}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
