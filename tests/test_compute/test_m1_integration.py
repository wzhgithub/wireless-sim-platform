"""The CUDA compute foundation from end to end: every module of M1 together, on the compute backend
this host really has, with nothing standing in for any of them.

The seams are public ones: ``wsim.compute`` (``resolve_backend``, ``ComputeBackend``,
``GpuBudgetArbiter``), its three kernels, the engine and plugin modules that compute with them
(``wsim.engine_ref.channel``, ``wsim.engine_ref.satellites``,
``plugins_examples.geometry_propagation``, ``plugins_examples.sionna_rt_adapter``), and the
``wsim gpu-bench`` command line, run as a process of its own.

What is expected comes from elsewhere than the modules under test: the mathematics of
``wsim.engine_ref.orbits`` taken one satellite and one pair at a time, the rules of the coupling
written out by hand, the geometry of a venue worked out in advance, and the knife-edge loss of
ITU-R P.526.

The host decides where the work runs and nothing else. Every kernel is given the compute backend
the host resolved to, which is NumPy on a machine without NVIDIA CUDA and CUDA on a server that has
one, so each case reads the same on both. Where a case can only be put to a host of one kind, it
says so and steps aside on the other.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from numpy.testing import assert_allclose, assert_array_equal

from plugins_examples.geometry_propagation import (
    BUILTIN_METHOD,
    METHOD_METADATA_KEY,
    OCCLUSIONS_METADATA_KEY,
    GeometryPropagationMaterializer,
)
from plugins_examples.sionna_rt_adapter import (
    DISABLED,
    FALLBACK_REASON_KEY,
    NOT_INSTALLED,
    SionnaRtMaterializer,
    is_sionna_rt_available,
)
from wsim.compiler import compile_scenario
from wsim.compute import ArbiterStats, ComputeBackend, GpuBudgetArbiter, resolve_backend
from wsim.compute.kernels import coupling, orbit_visibility, ray_aabb
from wsim.contracts import (
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    InterferencePruningPolicy,
    LinkRole,
    LogicalLinkSpec,
    MaterializedIrKind,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
    VenueObstacle,
)
from wsim.contracts.constellation import Constellation, OrbitalShell
from wsim.contracts.models import OrbitSlot
from wsim.engine_ref import reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.dual_graph import CouplingEdge, CouplingSnapshot, InterferenceCouplingGraph
from wsim.engine_ref.orbits import (
    EARTH_RADIUS_M,
    initial_phase_deg,
    is_visible,
    plane_raan_deg,
    to_local_frame,
)
from wsim.engine_ref.orbits import elevation_deg as elevation_seen_from
from wsim.engine_ref.primitives import IsotropicAntenna
from wsim.engine_ref.satellites import CANDIDATE_MARGIN_DEG, SCAN_CELL_DEG, ground_origin_of
from wsim.engine_ref.world import LoadedIrs, SimulationWorld
from wsim.gpu_pool.device import TORCH_CUDA_BACKEND, detect_compute_device
from wsim.materializer import IR_SCHEMA_VERSION, read_ir_parquet
from wsim.store.rng import SeededRng

#: What a kernel gives for one workload: its arrays, in a fixed order.
KernelOutputs = tuple[npt.NDArray[Any], ...]
#: How a materializer is asked for a trace into a directory: it answers its kind, file and version.
Materialize = Callable[[Path], tuple[MaterializedIrKind, Path, str]]
#: A coupling of one ``Radio Interface`` into another, as ``(transmitter, receiver)`` by target id.
Pair = tuple[str, str]


def refuse(token: str) -> None:
    """``NaN`` and ``Infinity`` are not JSON: a document holding either is refused."""
    raise AssertionError(f"{token} is not strict JSON")


# --------------------------------------------------------------------------
# The compute backend of the host
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def backend() -> ComputeBackend:
    """The compute backend of this host, resolved once for the whole module."""
    return resolve_backend()


def read_back(cache_tag: str) -> tuple[str, ...]:
    """The pieces of a cache tag, each read back from its percent-encoding."""
    return tuple(unquote(piece) for piece in cache_tag.split(":"))


def test_this_host_is_given_one_compute_backend_that_says_exactly_what_it_is(
    backend: ComputeBackend,
) -> None:
    """``resolve_backend`` names the compute backend of this host from what its hardware reports,
    and every field of it is read against that report. Asked again, it gives the same answer:
    nothing in it depends on when the host was asked."""
    probe = detect_compute_device()  # the hardware, asked directly
    on_cuda = probe.backend == TORCH_CUDA_BACKEND

    assert resolve_backend() == backend
    assert backend.backend_kind == ("cuda" if on_cuda else "numpy")
    assert backend.device == (probe.device if on_cuda else "cpu")
    # A host that computes on the CPU is always told what kept it from CUDA; a CUDA host is not.
    assert (backend.fallback_reason is None) is on_cuda
    assert backend.numpy_version == probe.numpy_version
    # The tag names the compute backend first of all, and float64 under deterministic settings.
    assert backend.cache_tag.startswith(f"{backend.backend_kind}:")
    assert backend.cache_tag.endswith(":fp64:det")

    if on_cuda:

        def named(value: str | None) -> str:
            """What a cache tag says where the probe found no version and no GPU name."""
            return "@none" if value is None else value

        assert (backend.gpu_model, backend.cuda_version, backend.torch_version) == (
            probe.gpu_model,
            probe.cuda_version,
            probe.torch_version,
        )
        assert read_back(backend.cache_tag) == (
            "cuda",
            f"torch={named(probe.torch_version)}",
            f"gpu={named(probe.gpu_model)}",
            "fp64",
            "det",
        )
        flags = backend.deterministic_flags
        # TF32 is switched off and deterministic algorithms switched on, so that a result depends
        # on the run's inputs alone and not on the GPU that computed it.
        assert flags.get("torch.use_deterministic_algorithms") is True
        switched_off = [name for name, made in flags.items() if name.endswith("allow_tf32")]
        assert switched_off and all(flags[name] is False for name in switched_off)
        assert all(made is (not name.endswith("allow_tf32")) for name, made in flags.items())
    else:
        assert (backend.gpu_model, backend.cuda_version, backend.torch_version) == (
            None,
            None,
            None,
        )
        assert backend.deterministic_flags == {}
        assert read_back(backend.cache_tag) == ("numpy", backend.numpy_version, "fp64", "det")
        reason = backend.fallback_reason
        assert reason is not None
        assert "NVIDIA CUDA is not available on this host" in reason
        assert "NumPy" in reason


# --------------------------------------------------------------------------
# A world with satellites, through the engine
# --------------------------------------------------------------------------

S_BAND: tuple[float, float] = (2e9, 20e6)
"""The service link, in S band, where the figures of 3GPP are."""
KA_BAND: tuple[float, float] = (20e9, 100e6)
"""The feeder link, in Ka band."""
OTHER_BAND: tuple[float, float] = (5.9e9, 20e6)
"""A band that shares spectrum with neither of the other two."""

SPEED_OF_LIGHT_MPS = 299_792_458.0

POLAR_SHELL = OrbitalShell.model_validate(
    {
        "shell_id": "polar",
        "altitude_km": 550.0,
        "inclination_deg": 90.0,
        "plane_count": 1,
        "satellites_per_plane": 36,
        "raan_offset_deg": 120.0,
        "phase_offset_deg": 0.0,
    }
)
"""One plane of 36 satellites 550 km up, a tenth of a turn apart, over the park's meridian. At the
start the satellite 30° along its orbit stands at the zenith of the park; those 20° and 40° along
stand 20° above its horizon, those 10° and 50° along 3° above it, and every other below it."""

PARK_SKY = Constellation.model_validate(
    {
        "constellation_id": "m1-park",
        "version": "1.0.0",
        "name": "M1 公园星座",
        "service_band": "S",
        "feeder_band": "Ka",
        "shells": [POLAR_SHELL.model_dump(mode="json")],
    }
)
"""A ``Constellation`` of the polar shell with a ``Transparent Payload``, which declares no
``Inter-Satellite Link``."""

SATELLITES = tuple(f"sat-{index:02d}" for index in range(POLAR_SHELL.satellites_per_plane))
"""Every satellite of the shell as a ``Satellite Node``, in the order of its id."""

DISH = {"max_gain_db": 40.0, "beamwidth_3db_deg": 60.0, "pointing_el_deg": 90.0}
"""The antenna of the gateway: a dish pointed at the zenith."""

LOUD_LOSS, FAINT_LOSS = 1.0, 2.0
"""The exponent of the log-distance loss of the two worlds. Under 1.0 a satellite's transmission
reaches the ground far above the ``I/N`` rule; under 2.0 it falls under it, while a terminal a
hundred metres from another still reaches it."""


def model(kind: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=kind, version="1.0.0", params=params)


def radio(
    interface_id: str, band: tuple[float, float], power_dbm: float = 20.0, **antenna: Any
) -> RadioInterfaceSpec:
    """A ``Radio Interface`` in ``band``, with an isotropic antenna or the one ``antenna`` names."""
    pattern = model("ant.directional.v1", **antenna) if antenna else model("ant.isotropic.v1")
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=band[0],
        bandwidth_hz=band[1],
        tx_power_dbm=power_dbm,
        antenna=pattern,
        protocol_stack=model("mac.tdma.v1"),
    )


def interface_of(node_id: str, interface_id: str = "rf0") -> str:
    """The target id of a node's ``Radio Interface``."""
    return f"iface:{node_id}:{interface_id}"


def node_of(target_id: str) -> str:
    """The node whose ``Radio Interface`` a target id names."""
    return target_id.removeprefix("iface:").split(":", maxsplit=1)[0]


def park_world(loss_exponent: float, *, refresh_interval_s: float = 0.1) -> SimulationWorld:
    """A world under :data:`PARK_SKY`, built by the compiler and by the engine and not run.

    On the ground stand a terminal at the park with a link up to the satellite at its zenith, a
    terminal 60 km north that no link joins, two terminals 141 km apart that a link joins, two more
    in :data:`OTHER_BAND` that only each other can hear, and a gateway whose dish hears the feeder
    links. One terminal is linked also to a satellite the Earth keeps below its horizon. Every
    satellite carries the service band and the feeder band.
    """
    terminal = NodeProfile(
        profile_id="terminal",
        role=NodeRole.TERMINAL,
        mobility=model("mob.static.v1"),
        interfaces=(radio("rf0", S_BAND),),
    )
    other = terminal.model_copy(
        update={"profile_id": "other", "interfaces": (radio("rf0", OTHER_BAND),)}
    )
    satellite = NodeProfile(
        profile_id="satellite",
        role=NodeRole.SATELLITE,
        mobility=model("mob.orbit.v1"),
        interfaces=(radio("service", S_BAND, 30.0), radio("feeder", KA_BAND, 30.0)),
    )
    gateway = NodeProfile(
        profile_id="gateway",
        role=NodeRole.GATEWAY,
        mobility=model("mob.static.v1"),
        interfaces=(radio("rf0", KA_BAND, **DISH),),
    )
    nodes = {
        "ue-park": HeterogeneousNodeSpec(
            node_id="ue-park", profile_id="terminal", position_m=(0.0, 0.0, 1.5)
        ),
        "ue-north": HeterogeneousNodeSpec(
            node_id="ue-north", profile_id="terminal", position_m=(0.0, 60_000.0, 1.5)
        ),
        "ue-far": HeterogeneousNodeSpec(
            node_id="ue-far", profile_id="terminal", position_m=(100_000.0, 100_000.0, 1.5)
        ),
        "ue-other": HeterogeneousNodeSpec(
            node_id="ue-other", profile_id="other", position_m=(400.0, 0.0, 1.5)
        ),
        "other-peer": HeterogeneousNodeSpec(
            node_id="other-peer", profile_id="other", position_m=(500.0, 100.0, 1.5)
        ),
        "gw": HeterogeneousNodeSpec(
            node_id="gw", profile_id="gateway", position_m=(0.0, 0.0, 20.0)
        ),
    }
    nodes.update(
        {
            name: HeterogeneousNodeSpec(
                node_id=name,
                profile_id="satellite",
                orbit=OrbitSlot(
                    shell_id=POLAR_SHELL.shell_id, plane_index=0, satellite_index=index
                ),
            )
            for index, name in enumerate(SATELLITES)
        }
    )
    links = {
        "service-up": ("ue-park", "rf0", "sat-03", "service", LinkRole.SERVICE),
        "service-down": ("sat-03", "service", "ue-park", "rf0", LinkRole.SERVICE),
        "access-up": ("ue-far", "rf0", "ue-park", "rf0", LinkRole.ACCESS),
        "access-down": ("ue-park", "rf0", "ue-far", "rf0", LinkRole.ACCESS),
        "other-up": ("ue-other", "rf0", "other-peer", "rf0", LinkRole.ACCESS),
        "other-down": ("other-peer", "rf0", "ue-other", "rf0", LinkRole.ACCESS),
        "feeder-up": ("gw", "rf0", "sat-03", "feeder", LinkRole.FEEDER),
        "feeder-down": ("sat-03", "feeder", "gw", "rf0", LinkRole.FEEDER),
        # A link is observed whether or not it can be travelled: this one never can.
        "to-the-hidden": ("ue-far", "rf0", "sat-20", "service", LinkRole.SERVICE),
    }
    spec = ScenarioSpec(
        scenario_id="m1-park",
        duration_s=1.0,
        environment=EnvironmentSpec(
            propagation=model("prop.log_distance.v1", exponent=loss_exponent)
        ),
        node_profiles={
            profile.profile_id: profile for profile in (terminal, other, satellite, gateway)
        },
        nodes=nodes,
        logical_links={
            name: LogicalLinkSpec(
                link_id=name,
                src_node_id=source,
                src_interface_id=source_interface,
                dst_node_id=target,
                dst_interface_id=target_interface,
                link_role=role,
            )
            for name, (source, source_interface, target, target_interface, role) in links.items()
        },
        interference_pruning=InterferencePruningPolicy(),
        base_seed=42,
    ).model_copy(update={"constellation_ref": PARK_SKY.ref})
    manifest = reference_capability_manifest()
    plan = compile_scenario(
        spec, manifest, constellations={(PARK_SKY.constellation_id, PARK_SKY.version): PARK_SKY}
    )
    return SimulationWorld(
        plan,
        irs=LoadedIrs(),
        seed=42,
        phy=PhyConfig(),
        knobs={knob.knob_id: knob for knob in manifest.knobs},
        coupling_refresh_interval_s=refresh_interval_s,
    )


@pytest.fixture(scope="module", name="parks")
def parks_fixture() -> dict[float, SimulationWorld]:
    """A world over the park for each of the two losses, built once for the whole module."""
    return {LOUD_LOSS: park_world(LOUD_LOSS), FAINT_LOSS: park_world(FAINT_LOSS)}


def pairs(edges: tuple[CouplingEdge, ...]) -> set[Pair]:
    """The ``(transmitter, receiver)`` pairs of a coupling graph's edges."""
    return {(edge.src_id, edge.dst_id) for edge in edges}


def kernel_keeps(
    snapshot: CouplingSnapshot, policy: InterferencePruningPolicy, backend: ComputeBackend
) -> set[Pair]:
    """The pairs the pruning kernel keeps in ``snapshot`` under ``policy``."""
    kept = coupling.coupling_prune_mask(
        snapshot.candidate,
        snapshot.overlap_hz,
        snapshot.tx_psd_dbm_hz,
        snapshot.noise_dbm,
        snapshot.coupling_db,
        snapshot.rx_gain_db,
        snapshot.distance_m,
        min_i_over_n_db=policy.min_i_over_n_db,
        min_rx_interference_dbm=policy.min_rx_interference_dbm,
        max_distance_m=policy.max_distance_m,
        backend=backend,
    )
    sources, receivers = np.nonzero(kept)
    return {
        (snapshot.ids[source], snapshot.ids[receiver])
        for source, receiver in zip(sources.tolist(), receivers.tolist(), strict=True)
    }


def satellites_in_sight(world: SimulationWorld) -> set[str]:
    """The ``Satellite Node`` s of ``world`` that a node on the ground has in sight now."""
    ids = tuple(item.target_id for item in world.interfaces)
    sight = world.satellites.line_of_sight(ids)
    assert sight is not None
    rows = [row for row, item in enumerate(world.interfaces) if item.node.node_id in SATELLITES]
    columns = [
        column
        for column, item in enumerate(world.interfaces)
        if item.node.node_id not in SATELLITES
    ]
    seen = sight[np.ix_(rows, columns)].any(axis=1)
    return {
        world.interfaces[row].node.node_id
        for row, in_sight in zip(rows, seen.tolist(), strict=True)
        if in_sight
    }


def test_every_satellite_of_a_world_stands_where_the_orbit_kernel_places_it(
    parks: dict[float, SimulationWorld], backend: ComputeBackend
) -> None:
    """The places of a world's satellites are those the orbit kernel computes for their ``Orbit`` s:
    the same to the bit, in the frame fixed to the Earth and in the frame of the scenario, with the
    satellites taken in chunks that do not divide them."""
    world = parks[LOUD_LOSS]
    count = POLAR_SHELL.satellites_per_plane
    orbits = orbit_visibility.OrbitArrays(
        altitude_m=np.full(count, POLAR_SHELL.altitude_km * 1000.0),
        inclination_deg=np.full(count, POLAR_SHELL.inclination_deg),
        raan_deg=np.full(count, plane_raan_deg(POLAR_SHELL, 0)),
        phase_deg=np.asarray([initial_phase_deg(POLAR_SHELL, 0, index) for index in range(count)]),
    )
    origin = ground_origin_of(world.scenario)

    for at_s in (0.0, 123.45):
        positions, velocities = orbit_visibility.compute_walker_positions(
            orbits, at_s, chunk_size=7, backend=backend
        )
        for index, satellite_id in enumerate(SATELLITES):
            state = world.satellites.satellite_state(satellite_id, at_s)
            assert_array_equal(positions[index], state.position_m)
            assert_array_equal(velocities[index], state.velocity_mps)
            # Where the engine reads a node's place: metres east, north and up from the origin.
            assert_array_equal(
                to_local_frame(positions[index], *origin),
                world.nodes[satellite_id].position_at(at_s),
            )


def test_the_coupling_snapshot_measures_every_pair_as_the_coupling_kernel_does(
    parks: dict[float, SimulationWorld], backend: ComputeBackend
) -> None:
    """The geometry and the bands in a ``ChannelAuthority``'s snapshot are what the coupling kernel
    computes for the same ``Radio Interface`` s, and each is right by hand besides."""
    world = parks[LOUD_LOSS]
    snapshot = world.channel.coupling_snapshot()
    ids = snapshot.ids
    assert ids == tuple(item.target_id for item in world.interfaces)
    assert snapshot.candidate.shape == snapshot.coupling_db.shape == (len(ids), len(ids))

    positions = world.interface_positions()
    geometry = coupling.pairwise_geometry(positions, positions, backend=backend)
    assert_array_equal(snapshot.distance_m, geometry.distance_m)
    # Each distance is the one taken by hand, pair by pair.
    by_hand: npt.NDArray[Any] = np.asarray(
        [[math.dist(source, target) for target in positions] for source in positions]
    )
    assert_allclose(snapshot.distance_m, by_hand, rtol=1e-12, atol=1e-12)
    # Two ``Radio Interface`` s of one node stand in one place, and are no pair.
    service, feeder = (
        ids.index(interface_of("sat-03", "service")),
        ids.index(interface_of("sat-03", "feeder")),
    )
    assert snapshot.distance_m[service, feeder] == 0.0
    assert not snapshot.candidate[service, feeder]

    centers = np.asarray([item.center_freq_hz for item in world.interfaces], dtype=np.float64)
    widths = np.asarray([item.bandwidth_hz for item in world.interfaces], dtype=np.float64)
    bands = coupling.compute_band_overlap(centers, widths, centers, widths, backend=backend)
    assert_array_equal(snapshot.low_hz, bands.low_hz)
    assert_array_equal(snapshot.high_hz, bands.high_hz)
    # The band two radios share is what is left of one inside the other, taken by hand.
    low = np.maximum(
        centers[:, None] - widths[:, None] / 2.0, centers[None, :] - widths[None, :] / 2.0
    )
    high = np.minimum(
        centers[:, None] + widths[:, None] / 2.0, centers[None, :] + widths[None, :] / 2.0
    )
    shared = high > low
    assert_array_equal(snapshot.overlap_hz > 0.0, shared)
    assert_array_equal(np.where(shared, low, 0.0), snapshot.low_hz)
    assert_array_equal(np.where(shared, high, 0.0), snapshot.high_hz)
    park, north, gateway = (ids.index(interface_of(name)) for name in ("ue-park", "ue-north", "gw"))
    assert snapshot.overlap_hz[park, north] == S_BAND[1]
    assert snapshot.overlap_hz[park, gateway] == 0.0  # S band and Ka band share nothing
    assert not snapshot.candidate[park, gateway]

    # The loss of each pair follows from the distance the kernel measured, by the scenario's model.
    exponent = float(world.scenario.environment.propagation.params["exponent"])
    reference_db = 20.0 * np.log10(4.0 * np.pi * centers / SPEED_OF_LIGHT_MPS)
    loss_db = reference_db[:, None] + 10.0 * exponent * np.log10(
        np.maximum(snapshot.distance_m, 1.0)
    )
    isotropic = np.asarray(
        [
            row
            for row, item in enumerate(world.interfaces)
            if isinstance(item.antenna, IsotropicAntenna)
        ],
        dtype=np.intp,
    )
    assert_allclose(-snapshot.coupling_db[isotropic, :], loss_db[isotropic, :], rtol=1e-12)

    # The gateway's dish gives its greatest gain to the satellite at its zenith, and far less to
    # any other.
    satellite_rows = np.asarray(
        [row for row, item in enumerate(world.interfaces) if item.node.node_id in SATELLITES],
        dtype=np.intp,
    )
    heard = snapshot.rx_gain_db[satellite_rows, gateway]
    assert heard.max() == pytest.approx(DISH["max_gain_db"])
    assert world.interfaces[satellite_rows[int(np.argmax(heard))]].node.node_id == "sat-03"
    assert heard.min() < heard.max() - 10.0


def test_the_sight_between_the_satellites_and_the_ground_is_what_the_orbits_say(
    parks: dict[float, SimulationWorld], backend: ComputeBackend
) -> None:
    """Which satellites a node on the ground has in sight is decided, pair by pair, by the
    mathematics of orbits, and the kernel, given what the world gives it, decides the same. The
    engine keeps every pair the Earth hides out of the candidates of the coupling."""
    world = parks[LOUD_LOSS]
    at_s = world.now
    ids = tuple(item.target_id for item in world.interfaces)
    sight = world.satellites.line_of_sight(ids)
    assert sight is not None
    rows = [row for row, item in enumerate(world.interfaces) if item.node.node_id in SATELLITES]
    columns = [
        column
        for column, item in enumerate(world.interfaces)
        if item.node.node_id not in SATELLITES
    ]

    from_orbits: npt.NDArray[Any] = np.asarray(
        [
            [
                is_visible(
                    world.satellites.satellite_state(world.interfaces[row].node.node_id, at_s),
                    *world.satellites.latitude_longitude(
                        world.interfaces[column].node.node_id, at_s
                    ),
                    min_elevation_deg=0.0,
                )
                for column in columns
            ]
            for row in rows
        ],
        dtype=np.bool_,
    )
    seen = sight[np.ix_(rows, columns)]
    assert_array_equal(seen, from_orbits)
    assert_array_equal(sight[np.ix_(columns, rows)], from_orbits.T)

    satellites_at = np.asarray(
        [
            world.satellites.satellite_state(world.interfaces[row].node.node_id, at_s).position_m
            for row in rows
        ]
    )
    ground_at = np.asarray(
        [
            world.satellites.ground_position_m(world.interfaces[column].node.node_id, at_s)
            for column in columns
        ]
    )
    by_the_kernel = orbit_visibility.compute_visibility_matrix(
        ground_at, satellites_at, backend=backend
    )
    assert_array_equal(seen, by_the_kernel.clear_los.T)
    # The kernel gives each pair by ground and satellite; the sight above was read by satellite and
    # ground. The slant range is the distance between the two places, and sight follows elevation.
    ranges: npt.NDArray[Any] = np.asarray(
        [[math.dist(satellite, place) for satellite in satellites_at] for place in ground_at]
    )
    assert_allclose(by_the_kernel.slant_range_m, ranges, rtol=1e-12)
    assert_array_equal(by_the_kernel.clear_los, by_the_kernel.elevation_deg >= 0.0)

    # A ``Transparent Payload`` declares no ``Inter-Satellite Link``: two satellites are no pair,
    # and the Earth stands between no two nodes on the ground.
    assert not sight[np.ix_(rows, rows)].any()
    assert sight[np.ix_(columns, columns)].all()
    # Some satellites stand over the park and the Earth hides the others: both are put to the test.
    assert 0 < int(from_orbits.any(axis=1).sum()) < len(rows)

    # A pair the Earth hides is never a candidate of the coupling.
    snapshot = world.channel.coupling_snapshot()
    assert not (snapshot.candidate & ~sight).any()


def test_a_terminal_s_candidates_are_the_satellites_over_its_cell_and_those_it_is_linked_to(
    parks: dict[float, SimulationWorld],
) -> None:
    """A node on the ground observes the satellites that stand within the candidate margin of the
    minimum elevation as seen from the centre of its cell of the grid, and those it is linked to,
    whether or not it can see them."""
    world = parks[LOUD_LOSS]
    at_s = world.now
    ground = [item.node.node_id for item in world.interfaces if item.node.node_id not in SATELLITES]

    for node_id in dict.fromkeys(ground):
        latitude, longitude = world.satellites.latitude_longitude(node_id, at_s)
        centre = (
            (math.floor(latitude / SCAN_CELL_DEG) + 0.5) * SCAN_CELL_DEG,
            (math.floor(longitude / SCAN_CELL_DEG) + 0.5) * SCAN_CELL_DEG,
        )
        over_the_cell = {
            satellite_id
            for satellite_id in SATELLITES
            if elevation_seen_from(
                world.satellites.satellite_state(satellite_id, at_s).position_m, *centre
            )
            >= PARK_SKY.min_elevation_deg - CANDIDATE_MARGIN_DEG
        }
        linked = {link.satellite_node_id for link in world.satellites.links_of(node_id)}
        assert world.satellites.candidates_of(node_id, at_s) == tuple(
            sorted(linked | over_the_cell)
        )

    # The terminal linked to a hidden satellite observes it; the one at the park, linked to
    # another, observes what stands over its cell.
    assert "sat-20" in world.satellites.candidates_of("ue-far", at_s)
    assert "sat-20" not in world.satellites.candidates_of("ue-park", at_s)
    assert "sat-03" in world.satellites.candidates_of("ue-park", at_s)


RULES: dict[str, InterferencePruningPolicy] = {
    "the scenario's rule": InterferencePruningPolicy(),
    "a distance limit": InterferencePruningPolicy(max_distance_m=100e3),
    "a floor of received power": InterferencePruningPolicy(min_rx_interference_dbm=-80.0),
    "a stricter I over N": InterferencePruningPolicy(min_i_over_n_db=6.0),
}
"""The rule of the scenario, and the same with each of its optional thresholds set."""


@pytest.mark.parametrize("policy", RULES.values(), ids=list(RULES))
@pytest.mark.parametrize(
    "loss", [LOUD_LOSS, FAINT_LOSS], ids=["a loss that carries", "a loss that fades"]
)
def test_the_coupling_graph_keeps_the_pairs_the_pruning_kernel_keeps(
    parks: dict[float, SimulationWorld],
    backend: ComputeBackend,
    loss: float,
    policy: InterferencePruningPolicy,
) -> None:
    """For the snapshot of a real world, the ``Interference Coupling`` graph the engine builds and
    the mask the pruning kernel computes name the same pairs, rule by rule. Nothing that is kept
    breaks the rule it passed."""
    world = parks[loss]
    snapshot = world.channel.coupling_snapshot()

    graph = InterferenceCouplingGraph()
    graph.rebuild(snapshot, policy)
    kept = pairs(graph.edges())
    assert kept == kernel_keeps(snapshot, policy, backend)

    mask = np.zeros_like(snapshot.candidate)
    for source, receiver in kept:
        mask[snapshot.ids.index(source), snapshot.ids.index(receiver)] = True
    sources, receivers = np.nonzero(mask)
    with np.errstate(divide="ignore", invalid="ignore"):
        in_band_dbm = (
            snapshot.tx_psd_dbm_hz[sources]
            + snapshot.coupling_db[sources, receivers]
            + snapshot.rx_gain_db[sources, receivers]
            + 10.0 * np.log10(snapshot.overlap_hz[sources, receivers])
        )
    assert snapshot.candidate[sources, receivers].all()
    assert (in_band_dbm - snapshot.noise_dbm[receivers] >= policy.min_i_over_n_db).all()
    if policy.min_rx_interference_dbm is not None:
        assert (in_band_dbm >= policy.min_rx_interference_dbm).all()
    if policy.max_distance_m is not None:
        assert (snapshot.distance_m[sources, receivers] <= policy.max_distance_m).all()

    if policy == world.scenario.interference_pruning:
        # The graph the engine built itself, and the one it keeps when only the pairs around some
        # ``Radio Interface`` s are looked at again, are the kernel's too.
        assert pairs(world.coupling_edges()) == kept
        graph.recompute(snapshot, policy, (snapshot.ids[0], snapshot.ids[len(snapshot.ids) // 2]))
        assert pairs(graph.edges()) == kept


def test_the_coupling_is_pruned_by_physics_and_by_the_earth_and_never_by_the_logical_links(
    parks: dict[float, SimulationWorld], backend: ComputeBackend
) -> None:
    """A satellite couples into a terminal that no ``Logical Link`` joins it to; it stops coupling
    when its power no longer passes the rule, and the Earth hides it from the coupling altogether
    (ADR-0004)."""
    loud, faint = parks[LOUD_LOSS], parks[FAINT_LOSS]
    other_band = {interface_of("ue-other"), interface_of("other-peer")}

    def touches_a_satellite(pair: Pair) -> bool:
        return any(node_of(target_id) in SATELLITES for target_id in pair)

    loud_pairs = pairs(loud.coupling_edges())
    unlinked = (interface_of("sat-03", "service"), interface_of("ue-north"))
    assert unlinked in loud_pairs
    # Under a loss that fades the same satellite's transmission passes the rule no longer, while two
    # terminals close to each other in a band of their own still couple.
    faint_pairs = pairs(faint.coupling_edges())
    assert faint_pairs and not any(touches_a_satellite(pair) for pair in faint_pairs)
    assert {
        (interface_of("ue-other"), interface_of("other-peer")),
        (interface_of("other-peer"), interface_of("ue-other")),
    } <= faint_pairs

    # A satellite the Earth hides couples with nobody, under either loss; nor does a radio in a band
    # shared with nobody couple with a radio outside that band.
    hidden = set(SATELLITES) - satellites_in_sight(loud)
    assert hidden
    for world in (loud, faint):
        assert hidden <= set(SATELLITES) - satellites_in_sight(world)
        for source, receiver in pairs(world.coupling_edges()):
            assert not {node_of(source), node_of(receiver)} & hidden
            assert {source, receiver} <= other_band or not {source, receiver} & other_band

    # The Earth's cut is what keeps them out. A hidden satellite and a node on the ground that
    # share band make a pair fit in every other way; given such pairs back as candidates, and
    # changed in nothing else, the same rule keeps some of them.
    snapshot = loud.channel.coupling_snapshot()
    sight = loud.satellites.line_of_sight(snapshot.ids)
    assert sight is not None
    hidden_interfaces = np.asarray(
        [node_of(item.target_id) in hidden for item in loud.interfaces], dtype=np.bool_
    )
    ground = np.asarray(
        [node_of(item.target_id) not in SATELLITES for item in loud.interfaces], dtype=np.bool_
    )
    transmitters = np.asarray([item.may_transmit for item in loud.interfaces], dtype=np.bool_)
    receivers = np.asarray([item.can_receive for item in loud.interfaces], dtype=np.bool_)
    owners = np.asarray([node_of(item.target_id) for item in loud.interfaces])
    hidden_pairs = (hidden_interfaces[:, None] & ground[None, :]) | (
        ground[:, None] & hidden_interfaces[None, :]
    )
    cut_by_the_earth = (
        hidden_pairs
        & transmitters[:, None]
        & receivers[None, :]
        & (owners[:, None] != owners[None, :])
        & (snapshot.overlap_hz > 0.0)
        & ~snapshot.candidate
    )
    rule = loud.scenario.interference_pruning
    given_back = dataclasses.replace(snapshot, candidate=snapshot.candidate | cut_by_the_earth)
    beyond = kernel_keeps(given_back, rule, backend) - kernel_keeps(snapshot, rule, backend)
    assert beyond
    assert beyond <= {
        (snapshot.ids[source], snapshot.ids[receiver])
        for source, receiver in np.argwhere(cut_by_the_earth)
    }
    # The terminal linked to the hidden satellite would couple into it, were the Earth not there.
    assert (interface_of("ue-far"), interface_of("sat-20", "service")) in beyond

    # The two graphs are apart: there are couplings that no link joins, and links that carry no
    # coupling, as the one to the hidden satellite.
    linked = {
        (
            interface_of(link.src_node_id, link.src_interface_id),
            interface_of(link.dst_node_id, link.dst_interface_id),
        )
        for link in loud.logical.links.values()
    }
    assert loud_pairs - linked
    assert (interface_of("ue-far"), interface_of("sat-20", "service")) in linked - loud_pairs


def test_the_coupling_of_a_world_follows_its_satellites_as_the_run_goes_on(
    backend: ComputeBackend,
) -> None:
    """The engine rebuilds the coupling as its satellites move. A satellite overhead couples into a
    terminal; once the Earth hides it, it couples with nobody, and what the engine kept is still
    what the kernel keeps."""
    world = park_world(LOUD_LOSS, refresh_interval_s=20.0)
    coupling_pair = (interface_of("sat-03", "service"), interface_of("ue-north"))
    assert coupling_pair in pairs(world.coupling_edges())

    # A satellite 550 km up takes about 5,730 s to go round, so in 480 s it moves 30° along its
    # orbit: the one at the zenith of the park sinks 30° away from it, far below its horizon.
    before = satellites_in_sight(world)
    world.run_until(480.0)

    assert world.now == 480.0
    assert world.satellites.is_visible("ue-park", "sat-03", world.now) is False
    assert coupling_pair not in pairs(world.coupling_edges())
    assert "sat-03" not in world.satellites.candidates_of("ue-north", world.now)
    after = satellites_in_sight(world)
    assert "sat-03" in before and "sat-03" not in after
    # Other satellites have risen over the same ground in its place.
    assert after - before

    snapshot = world.channel.coupling_snapshot()
    assert pairs(world.coupling_edges()) == kernel_keeps(
        snapshot, world.scenario.interference_pruning, backend
    )


# --------------------------------------------------------------------------
# A venue's trace, through the built-in ray caster
# --------------------------------------------------------------------------

FREQUENCY_HZ = 2.4e9
AT = (0.0, 0.0, 1.5)
"""Where every link of the venue starts."""
TIMES = tuple(float(second) for second in range(9))
"""The sample times of the trace, one second apart."""

PLATE = VenueObstacle(
    obstacle_id="plate",
    position_m=(50.0, 0.0, 5.0),
    size_m=(4.0, 30.0, 10.0),
    rotation_deg=(0.0, 80.0, 0.0),
    attenuation_db=12.0,
)
"""A plate 4 m thick and 10 m high, turned 80° about y: it leans almost flat along x."""
SLAB = VenueObstacle(
    obstacle_id="slab",
    position_m=(50.0, 30.0, 5.0),
    size_m=(4.0, 20.0, 10.0),
    rotation_deg=(0.0, 0.0, 30.0),
    attenuation_db=15.0,
)
"""A slab 20 m long, turned 30° about z."""
COURT = VenueObstacle(
    obstacle_id="court",
    shape="polygon",
    position_m=(0.0, 0.0, 0.0),
    size_m=(1.0, 1.0, 8.0),
    footprint_m=(
        (80.0, -40.0),
        (100.0, -40.0),
        (100.0, -20.0),
        (92.0, -20.0),
        (92.0, -32.0),
        (80.0, -32.0),
    ),
    attenuation_db=9.0,
)
"""An L-shaped building between x = 80 m and 100 m and between y = -40 m and -20 m, 8 m high.
Its notch, which is no part of it, is the rectangle from x = 80 m to 92 m and y = -32 m to -20 m."""
COLUMN = VenueObstacle(
    obstacle_id="column",
    shape="cylinder",
    position_m=(20.0, 40.0, 6.0),
    size_m=(2.0, 2.0, 12.0),
    material="metal",
    attenuation_db=30.0,
)
BILLBOARD = VenueObstacle(
    obstacle_id="billboard",
    position_m=(40.0, -60.0, 2.5),
    size_m=(10.0, 1.0, 5.0),
    attenuation_db=60.0,
)
"""A very opaque board 5 m high, on a bearing of its own: a wave goes around it rather than through
it, and no other link of the venue passes near it."""
DEPOT = VenueObstacle(
    obstacle_id="depot",
    position_m=(300.0, 300.0, 3.0),
    size_m=(20.0, 20.0, 6.0),
    attenuation_db=8.0,
)
"""A body that no segment of the trace comes near."""
BODIES = (PLATE, SLAB, COURT, COLUMN, BILLBOARD, DEPOT)
BODIES_BY_ID = {body.obstacle_id: body for body in BODIES}
#: The venue as a scenario may name it: the plate twice, for a venue may name a body twice.
VENUE = (*BODIES, PLATE)

STILL: dict[str, tuple[float, float, float]] = {
    # Along x, past the plate: one ray under it, one through it and one over it.
    "low": (100.0, 0.0, 1.5),
    "through": (100.0, 0.0, 7.0),
    "over": (100.0, 0.0, 13.5),
    # The slab: one ray through its middle, one through the corner its turn moved into the way.
    "centre": (100.0, 60.0, 1.5),
    "corner": (100.0, 84.0, 1.5),
    # The court: one ray through its south wing, one that ends in its notch.
    "court": (110.0, -39.6, 1.5),
    "notch": (90.0, -29.25, 1.5),
    "column": (40.0, 80.0, 1.5),
    "billboard": (80.0, -120.0, 1.5),
}
"""Where each link whose ends stand still ends."""
BLOCKED_BY = {
    "through": "plate",
    "centre": "slab",
    "corner": "slab",
    "court": "court",
    "column": "column",
    "billboard": "billboard",
}
#: The body that blocks each link that stands still. ``low``, ``over`` and ``notch`` are clear.
WALK_START = (110.0, -58.0, 1.5)
WALK = {
    "type": "mob.waypoints.v1",
    "version": "1.0.0",
    "params": {
        "waypoints_m": [[0.0, 0.0, 0.0], [0.0, 40.0, 0.0]],
        "speed_mps": 5.0,
        "closed_loop": False,
    },
}
#: The receiver of the walking link starts 110 m east and 58 m south, and walks 40 m north at
#: 5 m/s. Its ray from ``a`` passes under the court at the first sample time and above it at the
#: last; in between it crosses the court's south wing, and then its east wing.
WALK_BLOCKED = (1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0)
#: The sample times at which the walking link crosses the court.


def walk_end(at_s: float) -> tuple[float, float, float]:
    """Where the receiver of the walking link stands at ``at_s``."""
    return (WALK_START[0], WALK_START[1] + 5.0 * at_s, WALK_START[2])


def sample(link: str, at_s: float) -> str:
    """The key of one blocked sample in the trace's record of what each sample met."""
    return f"a/rf0>{link}/rf0@{at_s}"


def free_space_loss_db(distance_m: float) -> float:
    """The free-space loss of ``distance_m`` at the frequency of these traces."""
    return 20.0 * math.log10(4.0 * math.pi * distance_m * FREQUENCY_HZ / SPEED_OF_LIGHT_MPS)


def knife_edge_loss_db(height_m: float, near_m: float, far_m: float) -> float:
    """The loss over the edge of a knife-edge obstacle, ITU-R P.526, written out here: the edge
    stands ``height_m`` above the line from a point ``near_m`` before it to one ``far_m`` after."""
    wavelength_m = SPEED_OF_LIGHT_MPS / FREQUENCY_HZ
    nu = height_m * math.sqrt(2.0 / wavelength_m * (1.0 / near_m + 1.0 / far_m))
    return 6.9 + 20.0 * math.log10(math.sqrt((nu - 0.1) ** 2 + 1.0) + nu - 0.1)


def venue_parameters(venue: tuple[VenueObstacle, ...]) -> dict[str, Any]:
    """The parameters of a trace: a link from ``a`` to each place of :data:`STILL`, the walking
    link, and ``venue`` as the bodies in their way."""
    links: list[dict[str, Any]] = [
        {
            "src_node_id": "a",
            "src_interface_id": "rf0",
            "dst_node_id": name,
            "dst_interface_id": "rf0",
            "src_position_m": list(AT),
            "dst_position_m": list(end),
        }
        for name, end in STILL.items()
    ]
    walker = {**links[0], "dst_node_id": "walker", "dst_position_m": list(WALK_START)}
    walker["dst_mobility"] = WALK
    return {
        "frequency_hz": FREQUENCY_HZ,
        "sample_times_s": list(TIMES),
        "links": [*links, walker],
        "obstacles": [body.model_dump(mode="json") for body in venue],
    }


def traced(materialize: Materialize, out: Path) -> tuple[pa.Table, dict[str, str], bytes]:
    """The trace ``materialize`` writes into ``out``, read with the platform's own reader: its
    table, the metadata of its file, and its very bytes."""
    out.mkdir(parents=True, exist_ok=True)
    kind, path, version = materialize(out)
    assert kind is MaterializedIrKind.CHANNEL_TRACE_TENSOR
    assert version == IR_SCHEMA_VERSION
    table = read_ir_parquet(path=path, expected_kind=kind, expected_schema_version=version)
    metadata = {
        key.decode(): value.decode() for key, value in (pq.read_schema(path).metadata or {}).items()
    }
    return table, metadata, path.read_bytes()


def test_a_venue_s_trace_charges_each_link_what_its_bodies_cost_it(tmp_path: Path) -> None:
    """A ``CHANNEL_TRACE_TENSOR`` of a venue holds, at every sample time, the loss of the distance
    plus what the bodies the link crosses cost the wave. What each blocked sample met is kept in
    the file's metadata beside the trace."""
    # The broad phase is worth one call of the ray-AABB kernel from sixteen segments and bodies on.
    # This trace casts 18 segments against 6 bodies: nine links that stand still, and the walking
    # one at each of nine sample times.
    assert (len(STILL) + len(TIMES)) * len(BODIES) >= 16

    table, metadata, _ = traced(
        lambda out: GeometryPropagationMaterializer().materialize_into(
            venue_parameters(VENUE), out
        ),
        tmp_path / "venue",
    )
    rows = table.to_pylist()
    # A row for every link at every sample time, all written by the model.
    assert len(rows) == (len(STILL) + 1) * len(TIMES)
    assert {(row["src_node_id"], row["dst_node_id"]) for row in rows} == {
        ("a", name) for name in (*STILL, "walker")
    }
    assert {row["sample_source"] for row in rows} == {"model"}

    assert metadata[METHOD_METADATA_KEY] == BUILTIN_METHOD
    met: dict[str, dict[str, Any]] = json.loads(
        metadata[OCCLUSIONS_METADATA_KEY], parse_constant=refuse
    )
    blocked_by = {**BLOCKED_BY, "walker": "court"}
    blocked_samples = {(name, at_s) for name in STILL if name in blocked_by for at_s in TIMES}
    blocked_samples |= {("walker", at_s) for at_s in WALK_BLOCKED}
    assert set(met) == {sample(name, at_s) for name, at_s in blocked_samples}
    for name, at_s in sorted(blocked_samples):
        found = met[sample(name, at_s)]
        body = BODIES_BY_ID[blocked_by[name]]
        # The body is named once and charged once, however often the venue names it.
        assert found["occluding_obstacle_ids"] == [body.obstacle_id]
        assert found["penetration_db"] == body.attenuation_db
        # The wave takes the cheaper of going through the bodies and going around their edges.
        assert found["total_attenuation_db"] == min(
            found["penetration_db"], found["diffraction_db"]
        )
    # The depot stands in no segment's way, and blocks nobody.
    crossed = {name for found in met.values() for name in found["occluding_obstacle_ids"]}
    assert crossed == set(BLOCKED_BY.values())

    # Every path loss is the free-space loss of the link's distance at that time, plus what was met.
    for row in rows:
        name, at_s = row["dst_node_id"], float(row["sim_time_s"])
        end = walk_end(at_s) if name == "walker" else STILL[name]
        attenuation_db = met.get(sample(name, at_s), {}).get("total_attenuation_db", 0.0)
        assert row["path_loss_db"] == pytest.approx(
            free_space_loss_db(math.dist(AT, end)) + attenuation_db, rel=1e-12
        )

    # The turn of the plate decides. Its least box with walls along the venue's axes reaches, from
    # the centre of the plate, 2·cos80° + 5·sin80° along x and 2·sin80° + 5·cos80° along z, so
    # that it spans z from 2.16 m to 7.84 m.
    across = 2.0 * math.cos(math.radians(80.0)) + 5.0 * math.sin(math.radians(80.0))
    up_and_down = 2.0 * math.sin(math.radians(80.0)) + 5.0 * math.cos(math.radians(80.0))
    assert (across, up_and_down) == pytest.approx((5.271, 2.838), abs=1e-3)
    for name in ("through", "over"):
        # Halfway along the ray, where it passes the centre of the plate along x.
        halfway_x = (AT[0] + STILL[name][0]) / 2.0
        halfway_z = (AT[2] + STILL[name][2]) / 2.0
        assert 50.0 - across < halfway_x < 50.0 + across
        assert 5.0 - up_and_down < halfway_z < 5.0 + up_and_down
    # Both rays pass through that box, where nothing but the plate's own turned shape can tell
    # them apart: ``through`` crosses the plate, and ``over`` passes above it.
    assert sample("through", TIMES[0]) in met
    assert sample("over", TIMES[0]) not in met
    assert sample("low", TIMES[0]) not in met

    # ``corner`` passes the slab's square footprint, x = 48..52 m and y = 20..40 m, above its
    # northern face; turned, the slab's corner stands in the ray's way.
    slope = STILL["corner"][1] / STILL["corner"][0]
    assert slope * 48.0 > 40.0 and slope * 52.0 > 40.0
    assert met[sample("corner", TIMES[0])]["occluding_obstacle_ids"] == ["slab"]

    # ``court`` and ``notch`` both pass through the court's least box, x = 80..100 m and
    # y = -40..-20 m. ``notch`` ends inside the notch, and crosses nothing.
    notch_x, notch_y, _ = STILL["notch"]
    assert 80.0 < notch_x < 92.0 and -32.0 < notch_y < -20.0
    assert sample("court", TIMES[0]) in met
    assert sample("notch", TIMES[0]) not in met

    # Through the billboard costs 60 dB. Over its top edge, 5 m up, for a path that meets the
    # billboard as far from ``a`` as from its far end, ITU-R P.526 gives the rest: the wave goes
    # around, and that is what is charged.
    around = met[sample("billboard", TIMES[0])]
    reach = math.hypot(BILLBOARD.position_m[0], BILLBOARD.position_m[1])
    assert around["diffraction_db"] == pytest.approx(
        knife_edge_loss_db(5.0 - AT[2], reach, reach), abs=1e-9
    )
    assert around["total_attenuation_db"] == around["diffraction_db"]
    assert around["diffraction_db"] < around["penetration_db"] == BILLBOARD.attenuation_db
    # Through the plate costs 12 dB, and going around its edge would cost more.
    through = met[sample("through", TIMES[0])]
    assert through["total_attenuation_db"] == through["penetration_db"] == PLATE.attenuation_db


def test_a_body_the_venue_names_twice_is_crossed_once(tmp_path: Path) -> None:
    """A venue may name a body twice. The trace crosses it once, as though it were named once: the
    same rows, the same record of what each sample met, and the same file to the byte."""
    _, once_metadata, once_written = traced(
        lambda out: GeometryPropagationMaterializer().materialize_into(
            venue_parameters(BODIES), out
        ),
        tmp_path / "once",
    )
    _, twice_metadata, twice_written = traced(
        lambda out: GeometryPropagationMaterializer().materialize_into(
            venue_parameters(VENUE), out
        ),
        tmp_path / "twice",
    )

    assert twice_metadata == once_metadata
    assert twice_written == once_written


def assert_handed_to_the_caster(parameters: dict[str, Any], reason: str, root: Path) -> None:
    """The trace ``SionnaRtMaterializer`` writes for ``parameters`` is the one the built-in ray
    caster writes, with the reason it was handed over added to the metadata of its file."""
    caster_table, caster_metadata, _ = traced(
        lambda out: GeometryPropagationMaterializer().materialize_into(parameters, out),
        root / "caster",
    )
    handed_table, handed_metadata, _ = traced(
        lambda out: SionnaRtMaterializer().materialize(
            parameters, {}, SeededRng(0, "m1-integration"), out
        ),
        root / "handed",
    )

    assert handed_metadata == {**caster_metadata, FALLBACK_REASON_KEY: reason}
    assert handed_metadata[METHOD_METADATA_KEY] == BUILTIN_METHOD
    assert OCCLUSIONS_METADATA_KEY in handed_metadata
    assert handed_table.to_pylist() == caster_table.to_pylist()
    assert handed_table.equals(caster_table, check_metadata=False)


def test_sionna_rt_that_is_absent_hands_the_trace_to_the_builtin_caster(tmp_path: Path) -> None:
    """Where Sionna RT is not installed, ``SionnaRtMaterializer`` writes what the built-in ray
    caster writes for the same parameters, and says in the file why it did."""
    if is_sionna_rt_available():
        pytest.skip("Sionna RT is installed on this host: its absence cannot be put to the test")

    assert_handed_to_the_caster(venue_parameters(VENUE), NOT_INSTALLED, tmp_path)


def test_sionna_rt_switched_off_hands_the_trace_to_the_builtin_caster(tmp_path: Path) -> None:
    """Switched off by its parameter, ``SionnaRtMaterializer`` hands the trace to the built-in ray
    caster on every host, installed or not, and says so in the file."""
    assert_handed_to_the_caster(
        {**venue_parameters(VENUE), "use_sionna_rt": False}, DISABLED, tmp_path
    )


# --------------------------------------------------------------------------
# One GPU budget, shared by six threads
# --------------------------------------------------------------------------

THREADS, TASKS_PER_THREAD = 6, 10
"""Six threads, ten tasks each, behind one budget."""
SLOTS, BUDGET_BYTES = 2, 200
"""The budget they share: two permits, and two hundred bytes between them."""
FAILING_TASK = 5
"""The one task that fails inside its permit."""
#: How long a task may wait for its permit. The tasks hold theirs for a kernel call each, so a
#: wait that reached this would be a hang and not a slow host.
PERMIT_WAIT_S = 120.0


class DeliberateFailure(Exception):
    """Raised by one task inside its permit, to see the permit given back on the way out."""


def coupling_task(task: int, backend: ComputeBackend) -> KernelOutputs:
    """The pruning kernel on arrays that follow from the number of the task alone."""
    count = 4 + task % 5
    grid = np.arange(count * count, dtype=np.float64).reshape(count, count)
    overlap_hz = 1e6 * (1.0 + (grid + task) % 3.0)
    overlap_hz[grid % 7.0 == 3.0] = 0.0  # some pairs share no band
    kept = coupling.coupling_prune_mask(
        (grid + task) % 4.0 != 1.0,
        overlap_hz,
        -60.0 + 0.5 * np.arange(count, dtype=np.float64) - (task % 9),
        -95.0 + 0.25 * np.arange(count, dtype=np.float64) + (task % 4),
        -150.0 + 0.9 * grid + (task % 11),
        3.0 * ((grid + task) % 5.0),
        100.0 + 7.0 * grid + task,
        min_i_over_n_db=-6.0,
        min_rx_interference_dbm=-80.0,
        max_distance_m=1000.0,
        backend=backend,
    )
    return (kept,)


def orbit_task(task: int, backend: ComputeBackend) -> KernelOutputs:
    """The orbit kernel on satellites and places that follow from the number of the task alone."""
    count = 3 + task % 6
    number = np.arange(count, dtype=np.float64)
    orbits = orbit_visibility.OrbitArrays(
        altitude_m=550e3 + 25e3 * ((number + task) % 5.0),
        inclination_deg=30.0 + (7.0 * number + task) % 67.0,
        raan_deg=(40.0 * number + 11.0 * task) % 360.0,
        phase_deg=(53.0 * number + 17.0 * task) % 360.0,
    )
    chunk_size = 1 + task % 4
    positions, velocities = orbit_visibility.compute_walker_positions(
        orbits, 600.0 + 13.5 * task, chunk_size=chunk_size, backend=backend
    )
    steps = np.arange(3 * (2 + task % 4), dtype=np.float64).reshape(-1, 3)
    directions = 1.0 + (steps + task) % 3.0
    ground = EARTH_RADIUS_M * directions / np.linalg.norm(directions, axis=-1, keepdims=True)
    sight = orbit_visibility.compute_visibility_matrix(
        ground, positions, min_elevation_deg=10.0, chunk_size=chunk_size, backend=backend
    )
    return positions, velocities, sight.elevation_deg, sight.slant_range_m, sight.clear_los


def ray_task(task: int, backend: ComputeBackend) -> KernelOutputs:
    """The ray-AABB kernel on segments and boxes that follow from the number of the task alone."""
    rays, boxes = 5 + task % 7, 3 + task % 3
    starts = ((np.arange(3 * rays, dtype=np.float64).reshape(rays, 3) + task) % 11.0) - 5.0
    headings = (
        (np.arange(3 * rays, dtype=np.float64).reshape(rays, 3) * (1 + task % 5)) % 7.0
    ) - 3.0
    headings[::4] = 0.0  # segments of no length meet nothing
    headings[1::5] = (1.0, 0.0, 0.0)  # segments that move along x alone
    lower = ((np.arange(3 * boxes, dtype=np.float64).reshape(boxes, 3) + task) % 9.0) - 4.0
    sizes = 1.0 + (np.arange(3 * boxes, dtype=np.float64).reshape(boxes, 3) + task) % 4.0
    met = ray_aabb.intersect_rays_aabbs(
        starts,
        starts + headings,
        ray_aabb.AabbArrays(min_m=lower, max_m=lower + sizes),
        chunk_size=1 + task % 3,
        backend=backend,
    )
    return met.hit, met.t_enter, met.t_exit


def work(task: int, backend: ComputeBackend) -> KernelOutputs:
    """What task ``task`` computes inside its permit: one of the three kernels, on its arrays."""
    if task % 3 == 0:
        return coupling_task(task, backend)
    if task % 3 == 1:
        return orbit_task(task, backend)
    return ray_task(task, backend)


class Held:
    """What the tasks themselves saw: how many permits, holding how many of their bytes, were held
    at once.

    The tasks count it inside their permits, apart from the arbiter's own reading of itself, so
    that the two can be held against each other.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.slots = 0
        self.vram_bytes = 0
        self.peak_slots = 0
        self.peak_vram_bytes = 0

    def enter(self, vram_bytes: int) -> None:
        with self._lock:
            self.slots += 1
            self.vram_bytes += vram_bytes
            self.peak_slots = max(self.peak_slots, self.slots)
            self.peak_vram_bytes = max(self.peak_vram_bytes, self.vram_bytes)

    def leave(self, vram_bytes: int) -> None:
        with self._lock:
            self.slots -= 1
            self.vram_bytes -= vram_bytes


def test_six_threads_share_one_gpu_budget_without_exceeding_it_or_leaking_any(
    backend: ComputeBackend,
) -> None:
    """Six threads run ten tasks each behind one ``GpuBudgetArbiter``, each inside a permit, and
    one of the tasks fails inside its.

    No more is ever held than the arbiter was given, whichever way it is counted; while the whole
    budget is held, every request waits; nothing is left held at the end, the failed task's permit
    included; and what each task computed is what one thread computes without the arbiter.
    """
    arbiter = GpuBudgetArbiter(max_slots=SLOTS, max_vram_bytes=BUDGET_BYTES)
    held = Held()
    results: dict[int, KernelOutputs] = {}
    failed: list[int] = []
    together = threading.Barrier(THREADS + 1)

    def worker(thread: int) -> None:
        for index in range(TASKS_PER_THREAD):
            task = thread * TASKS_PER_THREAD + index
            if index == 0:
                together.wait(timeout=60.0)  # the six threads ask for the budget together
            # A Python ``int`` of bytes: the whole budget for the task that fails, less for others.
            vram_bytes = BUDGET_BYTES if task == FAILING_TASK else 1 + (task * 37) % BUDGET_BYTES
            try:
                with arbiter.acquire(vram_bytes, timeout_s=PERMIT_WAIT_S):
                    held.enter(vram_bytes)
                    try:
                        if task == FAILING_TASK:
                            raise DeliberateFailure(task)
                        results[task] = work(task, backend)
                    finally:
                        held.leave(vram_bytes)
            except DeliberateFailure:
                failed.append(task)

    # The whole budget is held before any task asks for a part of it.
    kept = [arbiter.acquire(BUDGET_BYTES // SLOTS) for _ in range(SLOTS)]
    assert arbiter.stats() == ArbiterStats(
        max_slots=SLOTS,
        active_slots=SLOTS,
        max_vram_bytes=BUDGET_BYTES,
        used_vram_bytes=BUDGET_BYTES,
        waiting_count=0,
        peak_active_slots=SLOTS,
        peak_used_vram_bytes=BUDGET_BYTES,
        total_acquired=len(kept),
        total_timeouts=0,
    )
    with ThreadPoolExecutor(max_workers=THREADS) as pool:
        running = [pool.submit(worker, thread) for thread in range(THREADS)]
        try:
            together.wait(timeout=60.0)
            # Nothing fits beside the whole budget, so every task has to wait its turn. The reading
            # is taken again until all six are in the queue, or the minute is up.
            deadline = time.monotonic() + 60.0
            while arbiter.stats().waiting_count < THREADS and time.monotonic() < deadline:
                time.sleep(0.001)
            queued = arbiter.stats()
            assert queued.waiting_count == THREADS
            assert (queued.active_slots, queued.used_vram_bytes) == (SLOTS, BUDGET_BYTES)
            assert (held.slots, held.vram_bytes) == (0, 0)
        finally:
            for lease in kept:
                lease.release()
        for submitted in running:
            submitted.result()

    every_task = THREADS * TASKS_PER_THREAD
    assert failed == [FAILING_TASK]
    assert sorted(results) == [task for task in range(every_task) if task != FAILING_TASK]
    stats = arbiter.stats()
    # Nothing of the budget is left held, by the tasks that finished no more than by the failed one.
    assert (stats.active_slots, stats.used_vram_bytes, stats.waiting_count) == (0, 0, 0)
    assert stats.peak_active_slots <= SLOTS
    assert stats.peak_used_vram_bytes <= BUDGET_BYTES
    assert stats.total_acquired == every_task + len(kept)
    assert stats.total_timeouts == 0
    # The tasks' own count of what they held at once stays inside the budget as well.
    assert held.peak_slots <= SLOTS
    assert held.peak_vram_bytes <= BUDGET_BYTES
    assert (held.slots, held.vram_bytes) == (0, 0)

    # What a task computed behind the arbiter, in its thread, is what one thread computes without
    # it. A ``nan`` in the same place on both sides is agreement, as in the entry of a segment
    # that meets no box.
    for task, found in results.items():
        for got, expected in zip(found, work(task, backend), strict=True):
            assert_array_equal(got, expected, err_msg=f"task {task}")
    # The work was real: among the booleans the three kernels gave, some are set and some are not.
    every: npt.NDArray[Any] = np.concatenate(
        [got.ravel() for found in results.values() for got in found if got.dtype == np.bool_]
    )
    assert every.any()
    assert not every.all()


# --------------------------------------------------------------------------
# The command line, as a process of its own
# --------------------------------------------------------------------------

KERNELS = ("coupling", "orbit_visibility", "ray_aabb")
SMALL = (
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
)
#: A workload that runs in well under a second on a processor.
PROCESS_S = 300.0
#: How long the command may take to start and to finish: a process start is slow on a loaded host.


def wsim_command() -> list[str]:
    """``wsim`` as a process runs it.

    The script beside this interpreter is the entry point of the code under test, and is taken
    first. Where the environment has none, ``wsim`` is looked for on ``PATH``; failing both, the
    interpreter is given the command line's module.
    """
    script = Path(sys.executable).parent / ("wsim.exe" if os.name == "nt" else "wsim")
    if script.is_file():
        return [str(script)]
    found = shutil.which("wsim")
    if found is not None:
        return [found]
    return [sys.executable, "-c", "from wsim.cli.main import app; app()"]


def gpu_bench(*arguments: str) -> subprocess.CompletedProcess[str]:
    """``wsim gpu-bench`` with ``arguments``, run as a process of its own."""
    return subprocess.run(
        [*wsim_command(), "gpu-bench", *arguments],
        capture_output=True,
        text=True,
        timeout=PROCESS_S,
        check=False,
    )


def strict_json(text: str) -> Any:
    """The one JSON document ``text`` holds; ``NaN`` and ``Infinity`` do not parse."""
    return json.loads(text, parse_constant=refuse)


def test_the_command_line_reports_this_host_s_compute_backend_in_strict_json(
    backend: ComputeBackend,
) -> None:
    """``wsim gpu-bench --json`` prints one strict JSON document and nothing on standard error: the
    compute backend this host resolved to, and the three kernels each held to NumPy."""
    answered = gpu_bench(*SMALL, "--json")

    assert answered.returncode == 0, answered.stderr
    assert answered.stderr == ""
    report = strict_json(answered.stdout)
    described = {
        "backend": backend.backend_kind,
        "device": backend.device,
        "gpu_model": backend.gpu_model,
        "cuda_version": backend.cuda_version,
        "torch_version": backend.torch_version,
        "numpy_version": backend.numpy_version,
        "cache_tag": backend.cache_tag,
        "deterministic_flags": backend.deterministic_flags,
        "fallback_reason": backend.fallback_reason,
    }
    assert {name: report[name] for name in described} == described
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
    assert [kernel["name"] for kernel in report["kernels"]] == list(KERNELS)
    for kernel in report["kernels"]:
        assert kernel["parity_ok"] is True
        assert kernel["mismatch_count"] == 0
        assert math.isfinite(kernel["max_abs_error"]) and kernel["max_abs_error"] >= 0.0
        assert math.isfinite(kernel["elapsed_ms"]) and kernel["elapsed_ms"] >= 0.0
        assert kernel["peak_memory_bytes"] >= 0


def test_require_cuda_refuses_a_host_without_nvidia_cuda(backend: ComputeBackend) -> None:
    """On a host without NVIDIA CUDA, ``--require-cuda`` ends the command with status 1 and an
    ``ENGINE_UNAVAILABLE`` envelope. No report is printed: NumPy never stands in for CUDA."""
    if backend.backend_kind == "cuda":
        pytest.skip("NVIDIA CUDA is the compute backend of this host: there is nothing to refuse")

    answered = gpu_bench("--require-cuda", "--json")

    assert answered.returncode == 1
    assert answered.stderr == ""
    envelope = strict_json(answered.stdout)
    assert envelope["error_code"] == "ENGINE_UNAVAILABLE"
    assert envelope["details"]["required_backend"] == "cuda"
    assert envelope["details"]["resolved_backend"] == backend.backend_kind
    assert "kernels" not in envelope
