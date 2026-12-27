"""The Sionna RT adapter against the Sionna RT installed on this host.

``test_geometry_propagation.py`` shows the adapter speaking the interface of sionna-rt 2.2.1 to a
stand-in that mirrors it. Here the package itself traces the scenes, in a process of its own
(``installed_sionna_rt_trace.py``), because importing it sets the back end of Mitsuba for the
whole process: once on Dr.Jit's LLVM back end, which runs on a CPU, and once on the back end Sionna
RT picks for the host, which is CUDA on a server with an NVIDIA GPU. Where Sionna RT is not
installed, or has no back end it can start, a test is skipped and says so: a host without it is
the case the fallback tests cover.

The scene is a hall 10 m by 20 m by 10 m standing between two stations. ``a`` is at ground level
and, on its mast, 30 m up; ``b`` is 100 m away behind the hall and ``c`` is 60 m away clear of it.

Seams: the materializer's ``CHANNEL_TRACE_TENSOR``, read with the platform's own readers.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from plugins_examples.geometry_propagation import METHOD_METADATA_KEY
from plugins_examples.sionna_rt_adapter import FALLBACK_REASON_KEY, is_sionna_rt_available
from wsim.contracts import MaterializedIrKind, VenueObstacle
from wsim.materializer import read_ir_parquet

HERE = Path(__file__).parent
REPOSITORY = HERE.parents[1]
HELPER = HERE / "installed_sionna_rt_trace.py"

#: Dr.Jit's back end for processors: the one Sionna RT runs on where there is no GPU.
CPU_VARIANT = "llvm_ad_mono_polarized"
#: A budget for starting Sionna RT, which brings up a GPU framework, and tracing three scenes.
START_AND_TRACE_S = 300.0

FREQUENCY_HZ = 2.4e9
SPEED_OF_LIGHT_MPS = 299_792_458.0
HALL = VenueObstacle(
    obstacle_id="hall", position_m=(50.0, 0.0, 5.0), size_m=(10.0, 20.0, 10.0), attenuation_db=15.0
)
AT_GROUND = (0.0, 0.0, 1.5)
ON_THE_MAST = (0.0, 0.0, 30.0)
BEHIND_THE_HALL = (100.0, 0.0, 1.5)
CLEAR_OF_IT = (0.0, 60.0, 1.5)


def free_space_loss_db(distance_m: float) -> float:
    return 20.0 * math.log10(4.0 * math.pi * distance_m * FREQUENCY_HZ / SPEED_OF_LIGHT_MPS)


def scene(*, bodies: tuple[VenueObstacle, ...] = (), **sionna: Any) -> dict[str, Any]:
    """What the adapter is given: the links of the scene, the bodies in their way and the
    parameters of its Sionna RT path."""
    links = [
        {
            "src_node_id": "a",
            "src_interface_id": "rf0",
            "dst_node_id": destination,
            "dst_interface_id": "rf0",
            "src_position_m": list(source),
            "dst_position_m": list(target),
        }
        for destination, source, target in (
            ("b", AT_GROUND, BEHIND_THE_HALL),
            ("c", AT_GROUND, CLEAR_OF_IT),
            ("d", ON_THE_MAST, BEHIND_THE_HALL),
        )
    ]
    return {
        "frequency_hz": FREQUENCY_HZ,
        "sample_times_s": [0.0, 1.0],
        "links": links,
        "obstacles": [body.model_dump(mode="json") for body in bodies],
        **sionna,
    }


#: The three scenes: nothing in the way; the hall in the way of ``b`` with the default depth of
#: one interaction; the same with two, which lets a path cross the hall's two surfaces.
JOBS: list[tuple[str, dict[str, Any]]] = [
    ("clear", scene()),
    ("through-one", scene(bodies=(HALL,))),
    ("through-two", scene(bodies=(HALL,), sionna_max_depth=2)),
]


def trace(
    jobs: list[tuple[str, dict[str, Any]]], out_root: Path, variant: str = ""
) -> dict[str, Any] | None:
    """Trace ``jobs`` with the Sionna RT of this host into ``<out_root>/<name>/``.

    Returns what the helper reports, among it the back end Mitsuba ran on, or ``None`` where
    Sionna RT cannot run on this host.
    """
    out_root.mkdir(parents=True, exist_ok=True)
    jobs_path = out_root / "jobs.json"
    jobs_path.write_text(json.dumps(jobs), encoding="utf-8")
    argv = [sys.executable, str(HELPER), str(jobs_path), str(out_root)]
    if variant:
        argv += ["--variant", variant]
    run = subprocess.run(
        argv, capture_output=True, text=True, timeout=START_AND_TRACE_S, check=False, cwd=REPOSITORY
    )
    if run.returncode == 3:
        return None
    assert run.returncode == 0, f"Sionna RT started but the adapter failed:\n{run.stderr}"
    report: dict[str, Any] = json.loads(run.stdout.strip().splitlines()[-1])
    return report


class Traced:
    """One trace the installed Sionna RT wrote, as the platform reads it."""

    def __init__(self, directory: Path) -> None:
        (self.path,) = directory.glob("*.parquet")
        self.table = read_ir_parquet(
            path=self.path,
            expected_kind=MaterializedIrKind.CHANNEL_TRACE_TENSOR,
            expected_schema_version="1.0",
        )
        self.metadata = {
            key.decode(): value.decode()
            for key, value in (pq.read_schema(self.path).metadata or {}).items()
        }

    def losses(self, destination: str) -> list[float]:
        return sorted(
            row["path_loss_db"]
            for row in self.table.to_pylist()
            if row["dst_node_id"] == destination
        )

    def digest(self) -> str:
        return hashlib.sha256(self.path.read_bytes()).hexdigest()


def traced(out_root: Path) -> dict[str, Traced]:
    return {name: Traced(out_root / name) for name, _ in JOBS}


@pytest.fixture(scope="module")
def cpu(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Traced]:
    """The three scenes traced on this host's processor, through the adapter."""
    if not is_sionna_rt_available():
        pytest.skip("Sionna RT is not installed on this host")
    out_root = tmp_path_factory.mktemp("sionna-cpu")
    report = trace(JOBS, out_root, CPU_VARIANT)
    if report is None:
        pytest.skip(f"this host has no Dr.Jit back end named {CPU_VARIANT!r} for Sionna RT")
    assert report["variant"] == CPU_VARIANT
    return traced(out_root)


def test_on_the_processor_sionna_rt_traces_a_link_as_the_free_space_loss_to_within_single_precision(
    cpu: dict[str, Traced],
) -> None:
    clear = cpu["clear"]

    assert clear.metadata[METHOD_METADATA_KEY] == "sionna_rt"
    assert FALLBACK_REASON_KEY not in clear.metadata
    # Sionna RT works in single precision, so its losses are the free-space ones to a few
    # hundred-thousandths of a decibel, and no further.
    assert clear.losses("b") == pytest.approx([free_space_loss_db(100.0)] * 2, abs=1e-3)
    assert clear.losses("c") == pytest.approx([free_space_loss_db(60.0)] * 2, abs=1e-3)
    assert clear.losses("d") == pytest.approx(
        [free_space_loss_db(math.dist(ON_THE_MAST, BEHIND_THE_HALL))] * 2, abs=1e-3
    )


def test_a_link_through_a_body_has_no_path_at_one_interaction_and_the_trace_falls_back_saying_so(
    cpu: dict[str, Traced],
) -> None:
    through = cpu["through-one"]

    # The hall has two surfaces on the way through, and a wave bends around one edge at a time:
    # with one interaction allowed, ``b`` behind the hall is reached by no path.
    assert through.metadata[METHOD_METADATA_KEY] == "builtin_ray_caster"
    assert through.metadata[FALLBACK_REASON_KEY] == (
        "sionna_rt_no_path: Sionna RT found no path from a to b with sionna_max_depth 1"
    )


def test_with_two_interactions_sionna_rt_traces_a_link_through_a_body_at_the_cost_of_its_material(
    cpu: dict[str, Traced],
) -> None:
    through = cpu["through-two"]

    assert through.metadata[METHOD_METADATA_KEY] == "sionna_rt"
    assert FALLBACK_REASON_KEY not in through.metadata
    # Two surfaces of concrete are crossed: the link costs more than free space, and far less
    # than the 15 dB the venue's own attenuation would charge once.
    (through_b, *_) = through.losses("b")
    excess_db = through_b - free_space_loss_db(100.0)
    assert 6.0 < excess_db < 30.0
    # The link that passes nowhere near the hall is as it was without it, to single precision.
    assert through.losses("c") == pytest.approx(cpu["clear"].losses("c"), abs=1e-3)


def test_sionna_rt_gives_the_same_trace_on_the_processor_in_every_run(
    cpu: dict[str, Traced], tmp_path: Path
) -> None:
    """A second process, a second solver: the same bytes in every trace file."""
    out_root = tmp_path / "again"
    if trace(JOBS, out_root, CPU_VARIANT) is None:
        pytest.skip(f"this host has no Dr.Jit back end named {CPU_VARIANT!r} for Sionna RT")

    for name, _ in JOBS:
        assert Traced(out_root / name).digest() == cpu[name].digest(), name


def test_on_the_back_end_sionna_rt_picks_for_the_host_it_traces_the_same_links(
    cpu: dict[str, Traced], tmp_path: Path
) -> None:
    """The gateway does not choose a back end: Sionna RT does. On a server with an NVIDIA GPU
    this is the CUDA path, the one the deployment is for."""
    if not is_sionna_rt_available():
        pytest.skip("Sionna RT is not installed on this host")
    out_root = tmp_path / "host"
    if trace(JOBS, out_root) is None:
        pytest.skip("Sionna RT cannot start on this host")

    clear = Traced(out_root / "clear")
    assert clear.metadata[METHOD_METADATA_KEY] == "sionna_rt"
    for destination in ("b", "c", "d"):
        assert clear.losses(destination) == pytest.approx(
            cpu["clear"].losses(destination), abs=1e-2
        ), destination
