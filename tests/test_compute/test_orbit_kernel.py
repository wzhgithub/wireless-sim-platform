"""The kernel of orbits and visibility (seam: ``wsim.compute.kernels.orbit_visibility``, and the
``SatelliteGeometry`` of the engine that computes with it).

The expected values come from the mathematics of :mod:`wsim.engine_ref.orbits`, one satellite and
one pair at a time, and from closed forms written out here: never from the kernel under test.

This host decides nothing. Every kernel is given its ``ComputeBackend`` — the NumPy one, whose
arithmetic every host has, or one that names PyTorch — except where a test asks what comes of
giving none. PyTorch is not installed where these tests were written, and no GPU is assumed
anywhere: for the PyTorch compute backends the optional
``torch`` package is stood in for by a small module that keeps NumPy arrays and records what is
handed to it, the way the tests of the compute backend stand in for it. What is checked through
the stand-in is what the kernel does around the device — that it imports PyTorch only when asked,
computes in float64 on the device named, and hands the device no more than a chunk at a time —
and not how PyTorch itself computes.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import math
import subprocess
import sys
import tracemalloc
import warnings
from collections.abc import Iterator
from dataclasses import FrozenInstanceError
from types import ModuleType
from typing import Any, cast

import numpy as np
import numpy.typing as npt
import pytest
from numpy.testing import assert_allclose, assert_array_equal

from wsim.compiler import compile_scenario
from wsim.compute import ComputeBackend, ComputeBackendKind, resolve_backend
from wsim.compute.kernels.orbit_visibility import (
    OrbitArrays,
    VisibilityResult,
    compute_inter_satellite_los,
    compute_visibility_matrix,
    compute_walker_positions,
)
from wsim.contracts import (
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    InterferencePruningPolicy,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
)
from wsim.contracts.constellation import Constellation, OrbitalShell
from wsim.contracts.errors import EngineUnavailableError, SchemaValidationError, WsimError
from wsim.contracts.models import GroundOrigin, OrbitSlot
from wsim.engine_ref import reference_capability_manifest, satellites
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.orbits import (
    EARTH_RADIUS_M,
    SatelliteState,
    circular_orbit_state,
    ground_position_m,
    initial_phase_deg,
    is_visible,
    line_of_sight_is_clear,
    local_axes,
    plane_raan_deg,
    satellite_state,
    slant_range_m,
)
from wsim.engine_ref.orbits import elevation_deg as elevation_seen_from
from wsim.engine_ref.satellites import (
    CANDIDATE_MARGIN_DEG,
    SCAN_CELL_DEG,
    SamplingBudget,
    SatelliteGeometry,
)
from wsim.engine_ref.world import LoadedIrs, SimulationWorld
from wsim.gpu_pool.device import NUMPY_BACKEND, ComputeDevice

#: The side of a chunk that leaves the work whole: one chunk for everything.
WHOLE = 10_000

LEO = OrbitalShell.model_validate(
    {
        "shell_id": "leo",
        "altitude_km": 550.0,
        "inclination_deg": 53.0,
        "plane_count": 8,
        "satellites_per_plane": 20,
        "phasing_factor_f": 1,
    }
)
"""A low orbit in eight planes: 160 satellites, a Walker delta pattern turned by one step."""
MEO = OrbitalShell.model_validate(
    {
        "shell_id": "meo",
        "altitude_km": 8000.0,
        "inclination_deg": 55.0,
        "plane_count": 3,
        "satellites_per_plane": 5,
        "raan_offset_deg": 40.0,
        "phase_offset_deg": 17.0,
    }
)
"""A medium orbit in three planes: 15 satellites."""
GEO = OrbitalShell.model_validate(
    {
        "shell_id": "geo",
        "altitude_km": 35786.0,
        "inclination_deg": 0.0,
        "plane_count": 1,
        "satellites_per_plane": 1,
    }
)
"""One geostationary satellite, which stays over the same meridian."""
SHELLS = (LEO, MEO, GEO)
#: The instants sampled: the start of the simulation, a fractional one, and one sidereal day.
INSTANTS = (0.0, 123.45, 86_164.0905)


def numpy_backend() -> ComputeBackend:
    """The compute backend of a host that has no PyTorch and no GPU."""
    probe = ComputeDevice(backend=NUMPY_BACKEND, device="cpu", numpy_version=np.__version__)
    return resolve_backend(device_probe=lambda: probe)


NUMPY = numpy_backend()


def orbits_of(shell: OrbitalShell) -> OrbitArrays:
    """The orbits of every satellite of ``shell``, a satellite at a time, in the order
    ``(plane, satellite)`` in which :func:`wsim.engine_ref.orbits.satellite_state` names them."""
    places = [
        (plane, index)
        for plane in range(shell.plane_count)
        for index in range(shell.satellites_per_plane)
    ]
    return OrbitArrays(
        altitude_m=np.full(len(places), shell.altitude_km * 1000.0),
        inclination_deg=np.full(len(places), shell.inclination_deg),
        raan_deg=np.array([plane_raan_deg(shell, plane) for plane, _ in places]),
        phase_deg=np.array([initial_phase_deg(shell, plane, index) for plane, index in places]),
    )


def expected_states(
    orbits: OrbitArrays, sim_time_s: float
) -> list[tuple[npt.NDArray[np.float64], ...]]:
    """Where the mathematics of orbits puts every satellite of ``orbits`` at ``sim_time_s``, one
    call of :func:`wsim.engine_ref.orbits.circular_orbit_state` to a satellite."""
    return [
        (
            state.position_m,
            state.velocity_mps,
        )
        for state in (
            circular_orbit_state(altitude, inclination, raan, phase, sim_time_s)
            for altitude, inclination, raan, phase in zip(
                orbits.altitude_m.tolist(),
                orbits.inclination_deg.tolist(),
                orbits.raan_deg.tolist(),
                orbits.phase_deg.tolist(),
                strict=True,
            )
        )
    ]


# ---------------------------------------------------------------------------
# The place of a satellite
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sim_time_s", INSTANTS)
@pytest.mark.parametrize("shell", SHELLS, ids=["leo", "meo", "geo"])
def test_places_and_velocities_match_the_closed_form_of_the_orbits(
    shell: OrbitalShell, sim_time_s: float
) -> None:
    orbits = orbits_of(shell)

    positions_m, velocities_mps = compute_walker_positions(orbits, sim_time_s, backend=NUMPY)

    expected = expected_states(orbits, sim_time_s)
    assert positions_m.shape == velocities_mps.shape == (len(expected), 3)
    assert_allclose(positions_m, [state[0] for state in expected], atol=1e-9, rtol=0.0)
    assert_allclose(velocities_mps, [state[1] for state in expected], atol=1e-9, rtol=0.0)


def test_the_places_are_those_the_satellite_nodes_of_a_shell_are_built_at() -> None:
    """The kernel is given the four numbers of an orbit; a ``Satellite Node`` is built from its
    place in its ``Orbital Shell``. The two must agree on where every satellite stands, a sidereal
    day in, when the Earth is back where it started and a low satellite has gone round fifteen
    times."""
    orbits = orbits_of(LEO)
    sim_time_s = INSTANTS[-1]

    positions_m, _ = compute_walker_positions(orbits, sim_time_s, backend=NUMPY)

    expected = [
        satellite_state(LEO, plane, index, sim_time_s).position_m
        for plane in range(LEO.plane_count)
        for index in range(LEO.satellites_per_plane)
    ]
    assert_allclose(positions_m, expected, atol=1e-9, rtol=0.0)


@pytest.mark.parametrize("sim_time_s", INSTANTS)
@pytest.mark.parametrize("shell", SHELLS, ids=["leo", "meo", "geo"])
def test_every_satellite_keeps_the_radius_of_its_orbit(
    shell: OrbitalShell, sim_time_s: float
) -> None:
    orbits = orbits_of(shell)

    positions_m, _ = compute_walker_positions(orbits, sim_time_s, backend=NUMPY)

    radii = np.linalg.norm(positions_m, axis=-1)
    assert_allclose(radii, EARTH_RADIUS_M + orbits.altitude_m, atol=1e-6, rtol=0.0)


@pytest.mark.parametrize("sim_time_s", INSTANTS)
def test_places_and_velocities_do_not_depend_on_the_chunk(sim_time_s: float) -> None:
    orbits = orbits_of(LEO)
    count = len(orbits.altitude_m)

    taken = [
        compute_walker_positions(orbits, sim_time_s, chunk_size=chunk, backend=NUMPY)
        for chunk in (1, 7, 64, count)
    ]

    for positions_m, velocities_mps in taken:
        assert_array_equal(positions_m, taken[-1][0])
        assert_array_equal(velocities_mps, taken[-1][1])


def test_a_constellation_without_satellites_has_no_place_to_stand() -> None:
    orbits = OrbitArrays(
        altitude_m=np.zeros(0),
        inclination_deg=np.zeros(0),
        raan_deg=np.zeros(0),
        phase_deg=np.zeros(0),
    )

    positions_m, velocities_mps = compute_walker_positions(orbits, 0.0, backend=NUMPY)

    assert positions_m.shape == velocities_mps.shape == (0, 3)
    assert positions_m.dtype == velocities_mps.dtype == np.float64


# ---------------------------------------------------------------------------
# What a place on the ground sees of a satellite
# ---------------------------------------------------------------------------

PLACES = ((30.25, 120.25), (0.0, 0.0), (-33.9, 151.2), (78.2, 15.6), (-54.3, 3.4))
"""Five places on Earth: the park, the equator at Greenwich, Sydney, above the Arctic Circle and
the Southern Ocean."""
#: An elevation at the mask is visible: the tolerance the engine judges a mask with, folded into
#: the mask itself so that the kernel's plain comparison judges as the engine does.
AT_THE_MASK_DEG = -1e-9


def grounds_of(places: tuple[tuple[float, float], ...]) -> npt.NDArray[np.float64]:
    return np.array([ground_position_m(latitude, longitude) for latitude, longitude in places])


@pytest.mark.parametrize("sim_time_s", INSTANTS)
@pytest.mark.parametrize("shell", SHELLS, ids=["leo", "meo", "geo"])
def test_what_each_place_sees_of_each_satellite_is_what_the_orbits_say(
    shell: OrbitalShell, sim_time_s: float
) -> None:
    orbits = orbits_of(shell)
    positions_m, _ = compute_walker_positions(orbits, sim_time_s, backend=NUMPY)
    grounds = grounds_of(PLACES)

    seen = compute_visibility_matrix(
        grounds, positions_m, min_elevation_deg=AT_THE_MASK_DEG, backend=NUMPY
    )

    assert_allclose(
        seen.elevation_deg,
        [
            [elevation_seen_from(position, latitude, longitude) for position in positions_m]
            for latitude, longitude in PLACES
        ],
        atol=1e-9,
        rtol=0.0,
    )
    # The slant range to a digit: the mathematics of orbits takes it as the length of one vector,
    # by a sum of its own; the two differ by one unit in the last place, 4 nanometres at the
    # range of a medium orbit.
    assert_allclose(
        seen.slant_range_m,
        [
            [slant_range_m(position, latitude, longitude) for position in positions_m]
            for latitude, longitude in PLACES
        ],
        atol=0.0,
        rtol=1e-15,
    )
    # A satellite is in sight when it stands above the horizon — at the mask, within the
    # tolerance — with the Earth not between: one answer per pair, and never another one.
    expected = [
        [
            is_visible(
                SatelliteState(position, np.zeros(3)), latitude, longitude, min_elevation_deg=0.0
            )
            for position in positions_m
        ]
        for latitude, longitude in PLACES
    ]
    assert_array_equal(seen.clear_los, expected)


@pytest.mark.parametrize("sim_time_s", INSTANTS)
def test_whether_the_earth_stands_between_a_place_and_a_satellite_is_what_the_orbits_say(
    sim_time_s: float,
) -> None:
    """With the mask at the nadir every satellite passes it, and what is left is the Earth: the
    kernel's answer for each pair is that of the mathematics of orbits, exactly."""
    positions_m, _ = compute_walker_positions(orbits_of(LEO), sim_time_s, backend=NUMPY)
    grounds = grounds_of(PLACES)

    seen = compute_visibility_matrix(grounds, positions_m, min_elevation_deg=-90.0, backend=NUMPY)

    assert_array_equal(
        seen.clear_los,
        [
            [line_of_sight_is_clear(ground, position) for position in positions_m]
            for ground in grounds
        ],
    )


def satellite_above_the_park(angle_deg: float, altitude_m: float) -> npt.NDArray[np.float64]:
    """A satellite ``altitude_m`` above the ground, ``angle_deg`` east of the park as the centre of
    the Earth sees them: ``0`` is the park's zenith and ``90`` a quarter of the way round."""
    park = ground_position_m(*PLACES[0])
    east = local_axes(*PLACES[0])[0]
    up = park / np.linalg.norm(park)
    angle = math.radians(angle_deg)
    return (EARTH_RADIUS_M + altitude_m) * (math.cos(angle) * up + math.sin(angle) * east)


def elevation_from_the_triangle(angle_deg: float, altitude_m: float) -> float:
    """The elevation of a satellite seen from the point beneath its zenith, by the law of the
    sines in the triangle of the place, the centre of the Earth and the satellite."""
    radius = EARTH_RADIUS_M + altitude_m
    angle = math.radians(angle_deg)
    distance = math.sqrt(
        EARTH_RADIUS_M**2 + radius**2 - 2.0 * EARTH_RADIUS_M * radius * math.cos(angle)
    )
    return math.degrees(math.asin((radius * math.cos(angle) - EARTH_RADIUS_M) / distance))


ALTITUDE_M = 550_000.0
#: Where the horizon of the park cuts the orbit of a satellite 550 km up, in degrees of the angle
#: at the centre of the Earth: the line of sight is there tangent to the Earth.
HORIZON_ANGLE_DEG = math.degrees(math.acos(EARTH_RADIUS_M / (EARTH_RADIUS_M + ALTITUDE_M)))


def test_a_satellite_at_the_zenith_is_seen_at_ninety_degrees() -> None:
    park = grounds_of(PLACES[:1])

    seen = compute_visibility_matrix(
        park, satellite_above_the_park(0.0, ALTITUDE_M)[None], backend=NUMPY
    )

    assert seen.elevation_deg[0, 0] == pytest.approx(90.0, abs=1e-9)
    assert seen.slant_range_m[0, 0] == pytest.approx(ALTITUDE_M, abs=1e-6)
    assert seen.clear_los[0, 0]


@pytest.mark.parametrize("side", ["above", "below"])
def test_a_satellite_at_the_horizon_is_in_sight_on_one_side_of_it_only(side: str) -> None:
    """Two hundredths of a degree either side of the horizon, about 24 km apart: the satellite
    above it is seen at a small positive elevation and is in sight; the one below is not in sight,
    though nothing but the Earth's curvature — not the Earth itself — keeps the park from it."""
    park = grounds_of(PLACES[:1])
    sign = -1.0 if side == "above" else 1.0
    angle = HORIZON_ANGLE_DEG + sign * 0.02
    expected = elevation_from_the_triangle(angle, ALTITUDE_M)

    seen = compute_visibility_matrix(
        park, satellite_above_the_park(angle, ALTITUDE_M)[None], backend=NUMPY
    )

    assert seen.elevation_deg[0, 0] == pytest.approx(expected, abs=1e-9)
    assert (seen.elevation_deg[0, 0] > 0.0) == (side == "above")
    assert seen.clear_los[0, 0] == (side == "above")


def test_a_satellite_exactly_at_the_horizon_is_in_sight_as_the_engine_judges_a_mask() -> None:
    """On the horizon the elevation is zero to within the rounding of the arithmetic, either side
    of it: the engine judges a mask with a tolerance, and a satellite at the horizon is in sight
    by it."""
    park = grounds_of(PLACES[:1])

    seen = compute_visibility_matrix(
        park,
        satellite_above_the_park(HORIZON_ANGLE_DEG, ALTITUDE_M)[None],
        min_elevation_deg=AT_THE_MASK_DEG,
        backend=NUMPY,
    )

    assert seen.elevation_deg[0, 0] == pytest.approx(0.0, abs=1e-9)
    assert seen.clear_los[0, 0]


def test_the_satellite_over_the_antipode_of_a_place_is_never_in_sight_of_it() -> None:
    park = grounds_of(PLACES[:1])
    antipode = satellite_above_the_park(180.0, ALTITUDE_M)[None]

    below_every_mask = compute_visibility_matrix(
        park, antipode, min_elevation_deg=-90.0, backend=NUMPY
    )

    assert below_every_mask.elevation_deg[0, 0] == pytest.approx(-90.0, abs=1e-9)
    assert below_every_mask.slant_range_m[0, 0] == pytest.approx(
        2.0 * EARTH_RADIUS_M + ALTITUDE_M, abs=1e-6
    )
    assert not below_every_mask.clear_los[0, 0]


def test_a_place_at_the_centre_of_the_earth_and_a_satellite_standing_on_it_are_not_in_sight() -> (
    None
):
    """Two geometries with no line of sight to speak of: a place at the centre of the Earth, and a
    satellite at the place itself. Neither raises nor warns; neither is in sight, and every value
    returned is a number. The same place and the same satellite overhead are in sight as ever."""
    park = grounds_of(PLACES[:1])[0]
    overhead = satellite_above_the_park(0.0, ALTITUDE_M)
    grounds = np.array([np.zeros(3), park])
    satellites = np.array([park, overhead])

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        seen = compute_visibility_matrix(grounds, satellites, backend=NUMPY)

    # [place, satellite]: the centre of the Earth with either satellite, and the park with the
    # satellite standing on it.
    assert not seen.clear_los[[0, 0, 1], [0, 1, 0]].any()
    assert seen.clear_los[1, 1]
    assert np.isfinite(seen.elevation_deg).all()
    assert np.isfinite(seen.slant_range_m).all()
    assert (seen.elevation_deg >= -90.0).all()
    assert (seen.slant_range_m >= 0.0).all()
    assert seen.slant_range_m[1, 0] == 0.0  # the satellite standing on the place


@pytest.mark.parametrize("chunk_size", [1, 7, 64, WHOLE])
def test_what_a_place_sees_does_not_depend_on_the_chunk(chunk_size: int) -> None:
    positions_m, _ = compute_walker_positions(orbits_of(LEO), 123.45, backend=NUMPY)
    grounds = grounds_of(PLACES)

    taken = [
        compute_visibility_matrix(
            grounds,
            positions_m,
            min_elevation_deg=AT_THE_MASK_DEG,
            chunk_size=chunk,
            backend=NUMPY,
        )
        for chunk in (chunk_size, 3, WHOLE)
    ]

    for seen in taken:
        assert_array_equal(seen.elevation_deg, taken[-1].elevation_deg)
        assert_array_equal(seen.slant_range_m, taken[-1].slant_range_m)
        assert_array_equal(seen.clear_los, taken[-1].clear_los)


@pytest.mark.parametrize("sim_time_s", INSTANTS)
def test_raising_the_minimum_elevation_only_takes_satellites_out_of_sight(
    sim_time_s: float,
) -> None:
    positions_m, _ = compute_walker_positions(orbits_of(MEO), sim_time_s, backend=NUMPY)
    grounds = grounds_of(PLACES)

    masks = [
        compute_visibility_matrix(
            grounds, positions_m, min_elevation_deg=mask, backend=NUMPY
        ).clear_los
        for mask in (-1e-9, 0.0, 10.0, 45.0, 90.0)
    ]

    for lower, higher in zip(masks, masks[1:], strict=False):
        assert not (higher & ~lower).any()


def test_what_a_place_sees_is_given_in_the_shape_and_the_range_promised() -> None:
    positions_m, _ = compute_walker_positions(orbits_of(GEO), 0.0, backend=NUMPY)
    grounds = grounds_of(PLACES)

    seen = compute_visibility_matrix(grounds, positions_m, backend=NUMPY)

    assert isinstance(seen, VisibilityResult)
    assert (
        seen.elevation_deg.shape
        == seen.slant_range_m.shape
        == seen.clear_los.shape
        == (
            len(PLACES),
            1,
        )
    )
    assert seen.elevation_deg.dtype == seen.slant_range_m.dtype == np.float64
    assert seen.clear_los.dtype == np.bool_
    assert ((seen.elevation_deg >= -90.0) & (seen.elevation_deg <= 90.0)).all()
    assert (seen.slant_range_m >= 0.0).all()
    with pytest.raises(FrozenInstanceError):
        seen.clear_los = np.zeros((1, 1), dtype=np.bool_)  # type: ignore[misc]


def test_places_without_satellites_and_satellites_without_places_see_nothing() -> None:
    positions_m, _ = compute_walker_positions(orbits_of(MEO), 0.0, backend=NUMPY)
    grounds = grounds_of(PLACES)
    none = np.zeros((0, 3))

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        without_satellites = compute_visibility_matrix(grounds, none, backend=NUMPY)
        without_places = compute_visibility_matrix(none, positions_m, backend=NUMPY)
        without_either = compute_visibility_matrix(none, none, backend=NUMPY)

    for seen, shape in (
        (without_satellites, (len(PLACES), 0)),
        (without_places, (0, len(positions_m))),
        (without_either, (0, 0)),
    ):
        assert seen.elevation_deg.shape == seen.slant_range_m.shape == seen.clear_los.shape == shape
        assert seen.elevation_deg.dtype == seen.slant_range_m.dtype == np.float64
        assert seen.clear_los.dtype == np.bool_


# ---------------------------------------------------------------------------
# Whether two satellites see each other
# ---------------------------------------------------------------------------


def four_satellites() -> npt.NDArray[np.float64]:
    """Four satellites 550 km up: one over the park, one ten degrees east of it — about 1,200 km
    away — one over the antipode of the park, and one a quarter of the way round the Earth, on the
    horizon of the first."""
    radius = EARTH_RADIUS_M + ALTITUDE_M
    park = grounds_of(PLACES[:1])[0]
    up = park / np.linalg.norm(park)
    east = local_axes(*PLACES[0])[0]
    angle = math.radians(10.0)
    return np.array(
        [
            radius * up,
            radius * (math.cos(angle) * up + math.sin(angle) * east),
            -radius * up,
            radius * east,
        ]
    )


def test_satellites_near_each_other_see_each_other_and_the_earth_hides_the_others() -> None:
    """Of the four, only the first two see each other. Between the first and the third the line
    passes through the centre of the Earth; to the fourth, a quarter of the way round, it passes
    1,500 km below the ground; and from the second, the third and the fourth are each more than
    half the Earth away."""
    seen = compute_inter_satellite_los(four_satellites(), backend=NUMPY)

    assert_array_equal(
        seen,
        [
            [False, True, False, False],
            [True, False, False, False],
            [False, False, False, False],
            [False, False, False, False],
        ],
    )


@pytest.mark.parametrize("sim_time_s", INSTANTS)
@pytest.mark.parametrize("shell", SHELLS, ids=["leo", "meo", "geo"])
def test_whether_two_satellites_see_each_other_is_what_the_orbits_say(
    shell: OrbitalShell, sim_time_s: float
) -> None:
    positions_m, _ = compute_walker_positions(orbits_of(shell), sim_time_s, backend=NUMPY)

    seen = compute_inter_satellite_los(positions_m, backend=NUMPY)

    # The mathematics of orbits warns of a line of no length, which is what joins a satellite to
    # itself; there it gives ``False``, as the kernel does.
    with np.errstate(divide="ignore", invalid="ignore"):
        expected = [
            [line_of_sight_is_clear(first, second) for second in positions_m]
            for first in positions_m
        ]

    assert_array_equal(seen, expected)


def test_two_satellites_see_each_other_or_neither_sees_the_other() -> None:
    """Sight between two satellites is one thing seen from either end: the answer of the first
    about the second is the answer of the second about the first, for every pair."""
    for shell in (LEO, MEO):
        positions_m, _ = compute_walker_positions(orbits_of(shell), 123.45, backend=NUMPY)

        seen = compute_inter_satellite_los(positions_m, chunk_size=7, backend=NUMPY)

        assert_array_equal(seen, seen.T)


def test_no_satellite_is_in_sight_of_itself() -> None:
    """The line from a satellite to itself has no length and goes nowhere: the diagonal is never
    in sight, not even where two satellites stand at one place and could be taken for each
    other."""
    positions_m = four_satellites()

    seen = compute_inter_satellite_los(positions_m, backend=NUMPY)
    together = compute_inter_satellite_los(
        np.array([positions_m[0], positions_m[0]]), backend=NUMPY
    )

    assert not np.diag(seen).any()
    assert not together.any()


@pytest.mark.parametrize("chunk_size", [1, 3, WHOLE])
def test_whether_satellites_see_each_other_does_not_depend_on_the_chunk(chunk_size: int) -> None:
    positions_m, _ = compute_walker_positions(orbits_of(LEO), 123.45, backend=NUMPY)
    count = len(positions_m)

    taken = [
        compute_inter_satellite_los(positions_m, chunk_size=chunk, backend=NUMPY)
        for chunk in (chunk_size, count // 3, count)
    ]

    for seen in taken:
        assert_array_equal(seen, taken[-1])


def test_a_constellation_without_satellites_sees_nothing_of_itself() -> None:
    seen = compute_inter_satellite_los(np.zeros((0, 3)), backend=NUMPY)

    assert seen.shape == (0, 0)
    assert seen.dtype == np.bool_


def test_what_is_held_at_once_is_bounded_by_the_chunk_and_not_by_the_matrices() -> None:
    """A hundred places and two hundred satellites make twenty thousand pairs. Computed tile by
    tile, eight rows at a time, the work holds little beyond the result; computed whole, it holds
    several arrays of every pair."""
    grounds = grounds_of(PLACES * 20)
    satellites, _ = compute_walker_positions(orbits_of(LEO), 123.45, backend=NUMPY)
    satellites = np.vstack([satellites, satellites[:40]])
    assert len(grounds) == 100 and len(satellites) == 200

    def held(chunk_size: int) -> float:
        """The most memory the NumPy backend held while computing the matrix."""
        tracemalloc.start()
        try:
            compute_visibility_matrix(grounds, satellites, chunk_size=chunk_size, backend=NUMPY)
            return float(tracemalloc.get_traced_memory()[1])
        finally:
            tracemalloc.stop()

    in_tiles, whole = held(8), held(WHOLE)

    assert in_tiles * 3.0 < whole


# ---------------------------------------------------------------------------
# What is refused
# ---------------------------------------------------------------------------


def a_satellite() -> npt.NDArray[np.float64]:
    positions_m, _ = compute_walker_positions(orbits_of(GEO), 0.0, backend=NUMPY)
    return positions_m


def kernel_calls(**argument: Any) -> list[Any]:
    """The three kernels, each waiting for ``argument`` and nothing else."""
    positions_m = a_satellite()
    grounds = grounds_of(PLACES[:1])
    orbits = orbits_of(GEO)
    return [
        lambda: compute_walker_positions(orbits, 0.0, backend=NUMPY, **argument),
        lambda: compute_visibility_matrix(grounds, positions_m, backend=NUMPY, **argument),
        lambda: compute_inter_satellite_los(positions_m, backend=NUMPY, **argument),
    ]


@pytest.mark.parametrize("chunk_size", [0, -1, True, False, 1.5])
def test_a_chunk_size_that_is_not_a_count_of_one_or_more_rows_is_refused(chunk_size: Any) -> None:
    """Zero and less are no chunk; ``True`` and ``1.5`` are not a count of rows. Each kernel
    refuses them before computing anything, with the error a client's bad request gets."""
    for call in kernel_calls(chunk_size=chunk_size):
        with pytest.raises(SchemaValidationError) as refused:
            call()

        assert isinstance(refused.value, WsimError)
        assert refused.value.http_status == 400
        assert refused.value.error_code == "SCHEMA_VALIDATION_ERROR"


def test_orbits_given_column_by_column_of_different_lengths_are_refused() -> None:
    orbits = OrbitArrays(
        altitude_m=np.zeros(3),
        inclination_deg=np.zeros(2),
        raan_deg=np.zeros(3),
        phase_deg=np.zeros(3),
    )

    with pytest.raises(SchemaValidationError):
        compute_walker_positions(orbits, 0.0, backend=NUMPY)


@pytest.mark.parametrize(
    "shape",
    [(3,), (2, 2), (2, 4), (2, 3, 1), (1, 2, 3)],
    ids=["flat", "short", "wide", "deep", "two"],
)
def test_positions_not_given_as_places_of_three_coordinates_are_refused(
    shape: tuple[int, ...],
) -> None:
    positions_m = np.zeros(shape)

    for call in (
        lambda: compute_visibility_matrix(positions_m, a_satellite(), backend=NUMPY),
        lambda: compute_visibility_matrix(grounds_of(PLACES[:1]), positions_m, backend=NUMPY),
        lambda: compute_inter_satellite_los(positions_m, backend=NUMPY),
    ):
        with pytest.raises(SchemaValidationError):
            call()


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, "now"])
def test_an_instant_that_is_not_a_finite_number_is_refused(value: Any) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        compute_walker_positions(orbits_of(GEO), value, backend=NUMPY)

    assert refused.value.http_status == 400


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, "ten"])
def test_a_minimum_elevation_that_is_not_a_finite_number_is_refused(value: Any) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        compute_visibility_matrix(
            grounds_of(PLACES[:1]), a_satellite(), min_elevation_deg=value, backend=NUMPY
        )

    assert refused.value.http_status == 400


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_a_position_that_is_not_a_finite_number_is_refused(value: float) -> None:
    places = grounds_of(PLACES[:2])
    places[1, 2] = value
    satellites = a_satellite()
    satellites[0, 1] = value

    for call in (
        lambda: compute_visibility_matrix(places, a_satellite(), backend=NUMPY),
        lambda: compute_visibility_matrix(grounds_of(PLACES[:1]), satellites, backend=NUMPY),
        lambda: compute_inter_satellite_los(
            np.array([*a_satellite(), satellites[0]]), backend=NUMPY
        ),
    ):
        with pytest.raises(SchemaValidationError):
            call()


@pytest.mark.parametrize(
    ("field", "value"),
    [("altitude_m", -1.0), ("altitude_m", math.nan), ("altitude_m", math.inf)],
)
def test_an_orbit_without_an_altitude_that_is_a_finite_height_is_refused(
    field: str, value: float
) -> None:
    columns = {
        "altitude_m": [550_000.0, 550_000.0],
        "inclination_deg": [53.0, 53.0],
        "raan_deg": [0.0, 90.0],
        "phase_deg": [0.0, 45.0],
    }
    columns[field][1] = value
    orbits = OrbitArrays(
        altitude_m=np.array(columns["altitude_m"]),
        inclination_deg=np.array(columns["inclination_deg"]),
        raan_deg=np.array(columns["raan_deg"]),
        phase_deg=np.array(columns["phase_deg"]),
    )

    with pytest.raises(SchemaValidationError):
        compute_walker_positions(orbits, 0.0, backend=NUMPY)


def test_orbits_given_as_one_table_instead_of_four_columns_are_refused() -> None:
    orbits = OrbitArrays(
        altitude_m=np.zeros((2, 2)),
        inclination_deg=np.zeros(4),
        raan_deg=np.zeros(4),
        phase_deg=np.zeros(4),
    )

    with pytest.raises(SchemaValidationError):
        compute_walker_positions(orbits, 0.0, backend=NUMPY)


def test_what_is_refused_is_left_as_it_was_given() -> None:
    """A kernel refuses what it cannot compute and touches nothing: the arrays the caller gave
    are the same afterwards, digit for digit."""
    altitude_m = np.array([550_000.0, -1.0, math.nan])
    orbits = OrbitArrays(
        altitude_m=altitude_m,
        inclination_deg=np.array([53.0, 53.0, 53.0]),
        raan_deg=np.array([0.0, 90.0, 180.0]),
        phase_deg=np.array([0.0, 45.0, 90.0]),
    )
    places = grounds_of(PLACES[:2])
    places[0, 0] = math.inf
    given = altitude_m.copy(), places.copy()

    with pytest.raises(SchemaValidationError):
        compute_walker_positions(orbits, 0.0, backend=NUMPY)
    with pytest.raises(SchemaValidationError):
        compute_visibility_matrix(places, a_satellite(), backend=NUMPY)

    assert_array_equal(altitude_m, given[0])
    assert_array_equal(places, given[1])


def test_orbits_may_be_given_as_lists_and_as_whole_numbers() -> None:
    as_arrays = orbits_of(GEO)

    columns: Any = {
        "altitude_m": [35_786_000],
        "inclination_deg": [0.0],
        "raan_deg": [0.0],
        "phase_deg": [0.0],
    }

    as_lists = compute_walker_positions(OrbitArrays(**columns), 0.0, backend=NUMPY)

    assert_array_equal(as_lists[0], compute_walker_positions(as_arrays, 0.0, backend=NUMPY)[0])


# ---------------------------------------------------------------------------
# Computing with PyTorch
# ---------------------------------------------------------------------------

FLOAT64 = object()
"""What the stand-in gives its ``torch.float64``: a token no other dtype is."""


class Array:
    """A stand-in for a PyTorch tensor: the array it holds, with the operations the kernel uses."""

    def __init__(self, values: npt.NDArray[Any]) -> None:
        self.values = values

    @staticmethod
    def held(values: Any) -> npt.NDArray[np.float64]:
        return values.values if isinstance(values, Array) else np.asarray(values, dtype=np.float64)

    def __getitem__(self, key: Any) -> Array:
        return Array(self.values[key])

    def __neg__(self) -> Array:
        return Array(-self.values)

    def __add__(self, other: Any) -> Array:
        return Array(self.values + Array.held(other))

    __radd__ = __add__

    def __sub__(self, other: Any) -> Array:
        return Array(self.values - Array.held(other))

    def __rsub__(self, other: Any) -> Array:
        return Array(Array.held(other) - self.values)

    def __mul__(self, other: Any) -> Array:
        return Array(self.values * Array.held(other))

    __rmul__ = __mul__

    def __truediv__(self, other: Any) -> Array:
        return Array(self.values / Array.held(other))

    def __ge__(self, other: Any) -> Array:
        return Array(self.values >= Array.held(other))

    def __and__(self, other: Any) -> Array:
        return Array(self.values & Array.held(other))

    def masked_fill(self, mask: Array, value: float) -> Array:
        filled: npt.NDArray[Any] = np.where(mask.values, value, self.values)
        return Array(filled)

    def cpu(self) -> Array:
        return self

    def numpy(self) -> npt.NDArray[np.float64]:
        return self.values


def tensor(values: Any) -> Array:
    return Array(values)


class TorchStandIn:
    """Stands in for the optional ``torch`` package and records what the kernel hands it.

    Its tensors are NumPy arrays and its functions are NumPy's, so it computes as the NumPy
    backend does: what a test learns through it is what the kernel does around the device — not
    how PyTorch computes. Every array handed to the device is noted with the dtype and the device
    the kernel named for it.
    """

    def __init__(self) -> None:
        self.float64 = FLOAT64
        #: Whether the stand-in reports an NVIDIA CUDA device, as ``torch.cuda.is_available()``
        #: answers a real one. It is there unless a test says otherwise.
        self.cuda_available = True
        self.handed: list[tuple[object, str, int]] = []
        # The attributes are set by name in a loop: the linter refuses ``setattr`` of a fixed name
        # and the type checker refuses the plain assignment to a module.
        cuda = ModuleType("torch.cuda")
        for name, answer in {"is_available": self.cuda_is_available}.items():
            setattr(cuda, name, answer)
        module = ModuleType("torch")
        for name, function in {
            "float64": FLOAT64,
            "cuda": cuda,
            "as_tensor": self.as_tensor,
            "stack": lambda columns, dim: tensor(
                np.stack([column.values for column in columns], axis=dim)
            ),
            "sqrt": lambda values: tensor(np.sqrt(Array.held(values))),
            "sum": lambda values, dim: tensor(np.sum(Array.held(values), axis=dim)),
            "clamp": lambda values, low, high: tensor(np.clip(Array.held(values), low, high)),
            "arcsin": lambda values: tensor(np.arcsin(Array.held(values))),
            "rad2deg": lambda values: tensor(np.degrees(Array.held(values))),
            "isnan": lambda values: tensor(np.isnan(Array.held(values))),
        }.items():
            setattr(module, name, function)
        self.module = module

    def cuda_is_available(self) -> bool:
        return self.cuda_available

    def as_tensor(self, values: Any, *, dtype: object, device: str) -> Array:
        """The array copied onto the device, as a GPU would have it and as the CPU need not."""
        self.handed.append((dtype, device, len(values)))
        return Array(np.array(values, dtype=np.float64, copy=True))


@pytest.fixture
def torch(monkeypatch: pytest.MonkeyPatch) -> Iterator[TorchStandIn]:
    """Puts the stand-in where ``import torch`` looks, for this test alone."""
    stand_in = TorchStandIn()
    monkeypatch.setitem(sys.modules, "torch", stand_in.module)
    yield stand_in


@pytest.fixture
def no_pytorch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Makes ``import torch`` fail for this test alone, as on a host without PyTorch."""
    monkeypatch.setitem(sys.modules, "torch", cast(ModuleType, None))


def backend_naming(kind: ComputeBackendKind, device: str) -> ComputeBackend:
    """A compute backend that names where to compute, as a caller injects one."""
    return ComputeBackend(
        backend_kind=kind,
        device=device,
        gpu_model=None if kind != "cuda" else "a stand-in for a GPU",
        cuda_version=None,
        torch_version="2.5.1",
        numpy_version=np.__version__,
        fallback_reason=None if kind == "cuda" else "PyTorch on the CPU was asked for.",
        deterministic_flags={},
        cache_tag=f"{kind}:torch=2.5.1:fp64:det",
    )


PYTORCH_BACKENDS = [
    backend_naming("cuda", "cuda:0"),
    backend_naming("torch_cpu", "cpu"),
]


@pytest.mark.parametrize("backend", PYTORCH_BACKENDS, ids=["cuda", "torch_cpu"])
def test_asked_for_pytorch_that_is_not_installed_a_kernel_refuses_and_does_not_fall_back(
    no_pytorch: None, backend: ComputeBackend
) -> None:
    """A caller that names a PyTorch compute backend asked for that device. Where PyTorch cannot
    be imported, each of the three kernels refuses with the error of an engine that cannot run,
    and returns nothing that NumPy computed in its place."""
    positions_m, _ = compute_walker_positions(orbits_of(GEO), 0.0, backend=NUMPY)

    for call in (
        lambda: compute_walker_positions(orbits_of(GEO), 0.0, backend=backend),
        lambda: compute_visibility_matrix(grounds_of(PLACES[:1]), positions_m, backend=backend),
        lambda: compute_inter_satellite_los(positions_m, backend=backend),
    ):
        with pytest.raises(EngineUnavailableError) as refused:
            call()

        assert isinstance(refused.value, WsimError)
        assert refused.value.http_status == 503
        assert refused.value.error_code == "ENGINE_UNAVAILABLE"


def test_asked_for_cuda_where_pytorch_reports_none_a_kernel_refuses_and_does_not_fall_back(
    torch: TorchStandIn,
) -> None:
    """A caller that names the CUDA compute backend asked for a device. Where PyTorch imports but
    reports no NVIDIA CUDA, each of the three kernels refuses with the error of an engine that
    cannot run, before anything reaches the device, and computes nothing with NumPy in its
    place."""
    torch.cuda_available = False
    positions_m, _ = compute_walker_positions(orbits_of(GEO), 0.0, backend=NUMPY)
    cuda = backend_naming("cuda", "cuda:0")

    for call in (
        lambda: compute_walker_positions(orbits_of(GEO), 0.0, backend=cuda),
        lambda: compute_visibility_matrix(grounds_of(PLACES[:1]), positions_m, backend=cuda),
        lambda: compute_inter_satellite_los(positions_m, backend=cuda),
    ):
        with pytest.raises(EngineUnavailableError) as refused:
            call()

        assert isinstance(refused.value, WsimError)
        assert refused.value.http_status == 503
        assert refused.value.error_code == "ENGINE_UNAVAILABLE"
    assert torch.handed == []


def test_asked_for_cuda_where_pytorch_cannot_say_whether_a_device_is_there_a_kernel_refuses(
    monkeypatch: pytest.MonkeyPatch, torch: TorchStandIn
) -> None:
    """Whether a device is there is asked of PyTorch gently. A build without ``torch.cuda`` — or a
    stand-in for one — is a host with no CUDA to compute on, and each kernel refuses as such,
    not with an error of another kind."""
    monkeypatch.delattr(torch.module, "cuda")
    positions_m, _ = compute_walker_positions(orbits_of(GEO), 0.0, backend=NUMPY)
    cuda = backend_naming("cuda", "cuda:0")

    for call in (
        lambda: compute_walker_positions(orbits_of(GEO), 0.0, backend=cuda),
        lambda: compute_visibility_matrix(grounds_of(PLACES[:1]), positions_m, backend=cuda),
        lambda: compute_inter_satellite_los(positions_m, backend=cuda),
    ):
        with pytest.raises(EngineUnavailableError) as refused:
            call()

        assert refused.value.http_status == 503
    assert torch.handed == []


def test_pytorch_on_the_cpu_is_asked_for_no_cuda_device(torch: TorchStandIn) -> None:
    """The CUDA compute backend is the one that needs a device. With none reported, PyTorch on the
    CPU computes as it does on any host."""
    torch.cuda_available = False
    on_the_cpu = backend_naming("torch_cpu", "cpu")
    expected, _ = compute_walker_positions(orbits_of(GEO), 0.0, backend=NUMPY)

    positions_m, _ = compute_walker_positions(orbits_of(GEO), 0.0, backend=on_the_cpu)

    assert_array_equal(positions_m, expected)
    assert torch.handed


def test_without_pytorch_the_numpy_backend_computes_as_ever(no_pytorch: None) -> None:
    orbits = orbits_of(LEO)

    positions_m, velocities_mps = compute_walker_positions(orbits, 123.45, backend=NUMPY)

    expected = expected_states(orbits, 123.45)
    assert_array_equal(positions_m, [state[0] for state in expected])
    assert_array_equal(velocities_mps, [state[1] for state in expected])


@pytest.mark.parametrize("backend", PYTORCH_BACKENDS, ids=["cuda", "torch_cpu"])
def test_with_pytorch_a_kernel_computes_in_float64_on_the_device_and_never_a_whole_constellation(
    torch: TorchStandIn, backend: ComputeBackend
) -> None:
    """Through the stand-in: every array the kernel hands to PyTorch is in float64, on the device
    the compute backend named, and no longer than a chunk. The places and the satellites come back
    as the NumPy backend gives them."""
    orbits, grounds, chunk = orbits_of(LEO), grounds_of(PLACES), 37

    positions_m, velocities_mps = compute_walker_positions(
        orbits, 123.45, chunk_size=chunk, backend=backend
    )
    seen = compute_visibility_matrix(
        grounds, positions_m, min_elevation_deg=AT_THE_MASK_DEG, chunk_size=chunk, backend=backend
    )
    pairs = compute_inter_satellite_los(positions_m[:40], chunk_size=chunk, backend=backend)

    numpy_positions, numpy_velocities = compute_walker_positions(orbits, 123.45, backend=NUMPY)
    numpy_seen = compute_visibility_matrix(
        grounds, numpy_positions, min_elevation_deg=AT_THE_MASK_DEG, backend=NUMPY
    )
    assert_array_equal(positions_m, numpy_positions)
    assert_array_equal(velocities_mps, numpy_velocities)
    assert_array_equal(seen.elevation_deg, numpy_seen.elevation_deg)
    assert_array_equal(seen.slant_range_m, numpy_seen.slant_range_m)
    assert_array_equal(seen.clear_los, numpy_seen.clear_los)
    assert_array_equal(pairs, compute_inter_satellite_los(numpy_positions[:40], backend=NUMPY))

    assert torch.handed, "nothing was handed to the device"
    assert {dtype for dtype, _, _ in torch.handed} == {FLOAT64}
    assert {device for _, device, _ in torch.handed} == {backend.device}
    assert max(rows for _, _, rows in torch.handed) <= chunk


def test_the_numpy_backend_hands_pytorch_nothing(torch: TorchStandIn) -> None:
    positions_m, _ = compute_walker_positions(orbits_of(MEO), 0.0, backend=NUMPY)
    compute_visibility_matrix(grounds_of(PLACES), positions_m, backend=NUMPY)
    compute_inter_satellite_los(positions_m, backend=NUMPY)

    assert torch.handed == []


def test_where_no_backend_is_given_the_host_resolves_one_and_the_places_are_still_the_same() -> (
    None
):
    orbits = orbits_of(GEO)

    positions_m, _ = compute_walker_positions(orbits, 86_164.0905)

    assert_array_equal(positions_m, compute_walker_positions(orbits, 86_164.0905, backend=NUMPY)[0])


# ---------------------------------------------------------------------------
# The geometry of the engine, computing with the kernel
# ---------------------------------------------------------------------------

PARK_SATELLITES = {
    f"sat-{plane:03d}-{index:02d}": OrbitSlot(
        shell_id="leo", plane_index=plane, satellite_index=index
    )
    for plane in range(LEO.plane_count)
    for index in range(LEO.satellites_per_plane)
}
"""Every satellite of the low ``Orbital Shell`` as a ``Satellite Node``, in the order of its id."""
PARK_GROUNDS = {
    "ue-park": (0.0, 0.0, 1.5),
    "ue-north": (0.0, 60_000.0, 1.5),
}
"""A terminal at the park and one 60 km north of it: each in a cell of its own of the grid."""
PARK_LINKS = (("ue-park", "sat-000-00"), ("ue-north", "sat-001-05"))
#: The cell of the engine's grid over the park, as ``(latitude, longitude)`` counted in cells.
PARK_CELL = (60, 240)


def constellation(*, links_declared: bool = False) -> Constellation:
    """A ``Constellation`` of the low shell, with a ``Regenerative Payload`` and its
    ``Inter-Satellite Link`` s where ``links_declared`` says so."""
    written: dict[str, Any] = {
        "constellation_id": "test-orbit-kernel",
        "version": "1.0.0",
        "name": "轨道核",
        "service_band": "S",
        "feeder_band": "Ka",
        "shells": [LEO.model_dump(mode="json")],
    }
    if links_declared:
        written.update(payload="regenerative", inter_satellite_links={})
    return Constellation.model_validate(written)


def world_of(
    sky: Constellation | None = None,
    *,
    satellites: dict[str, OrbitSlot] | None = None,
    grounds: dict[str, tuple[float, float, float]] | None = None,
    links: tuple[tuple[str, str], ...] = (),
) -> SimulationWorld:
    """A world of ``satellites`` and ``grounds`` under ``sky``, built and not run: the engine's
    own, through its compiler, with nothing standing in for any part of it."""
    satellites = PARK_SATELLITES if satellites is None else satellites
    grounds = PARK_GROUNDS if grounds is None else grounds

    def model(model_type: str) -> ModelSpecRef:
        return ModelSpecRef(type=model_type, version="1.0.0")

    def radio(interface_id: str) -> RadioInterfaceSpec:
        return RadioInterfaceSpec(
            interface_id=interface_id,
            band_center_hz=2e9,
            bandwidth_hz=20e6,
            tx_power_dbm=20.0,
            antenna=model("ant.isotropic.v1"),
            protocol_stack=model("mac.tdma.v1"),
        )

    profiles = {
        "terminal": NodeProfile(
            profile_id="terminal",
            role=NodeRole.TERMINAL,
            mobility=model("mob.static.v1"),
            interfaces=(radio("rf0"),),
        ),
        "satellite": NodeProfile(
            profile_id="satellite",
            role=NodeRole.SATELLITE,
            mobility=model("mob.orbit.v1"),
            interfaces=(radio("service"),),
        ),
    }
    nodes = {
        node_id: HeterogeneousNodeSpec(node_id=node_id, profile_id="terminal", position_m=place)
        for node_id, place in grounds.items()
    } | {
        node_id: HeterogeneousNodeSpec(node_id=node_id, profile_id="satellite", orbit=orbit)
        for node_id, orbit in satellites.items()
    }
    spec = ScenarioSpec(
        scenario_id="orbit-kernel",
        duration_s=1.0,
        environment=EnvironmentSpec(propagation=model("prop.free_space.v1")),
        node_profiles=profiles,
        nodes=nodes,
        logical_links={
            f"link-{index}": LogicalLinkSpec(
                link_id=f"link-{index}",
                src_node_id=ground,
                src_interface_id="rf0",
                dst_node_id=satellite,
                dst_interface_id="service",
                link_role=LinkRole.SERVICE,
            )
            for index, (ground, satellite) in enumerate(links)
        },
        interference_pruning=InterferencePruningPolicy(),
        base_seed=42,
        ground_origin=GroundOrigin(latitude_deg=PLACES[0][0], longitude_deg=PLACES[0][1]),
    )
    if sky is not None:
        spec = spec.model_copy(update={"constellation_ref": sky.ref})
    manifest = reference_capability_manifest()
    plan = compile_scenario(
        spec,
        manifest,
        constellations={} if sky is None else {(sky.constellation_id, sky.version): sky},
    )
    return SimulationWorld(
        plan,
        irs=LoadedIrs(),
        seed=42,
        phy=PhyConfig(),
        knobs={knob.knob_id: knob for knob in manifest.knobs},
        coupling_refresh_interval_s=0.1,
    )


def place_of(satellite_id: str, at_s: float) -> npt.NDArray[np.float64]:
    """Where the mathematics of orbits puts the satellite ``satellite_id`` at ``at_s``."""
    orbit = PARK_SATELLITES[satellite_id]
    return satellite_state(LEO, orbit.plane_index, orbit.satellite_index, at_s).position_m


def interface_of(node_id: str) -> str:
    return f"iface:{node_id}:" + ("service" if node_id in PARK_SATELLITES else "rf0")


@pytest.mark.parametrize("at_s", INSTANTS)
def test_the_scan_of_a_cell_finds_the_satellites_the_orbits_say_stand_over_it(at_s: float) -> None:
    """From the centre of the park's cell, the scan names every satellite that stands within the
    candidate margin of the minimum elevation — the ones high over the park and the ones just
    under the minimum besides — and no other."""
    sky = constellation()
    geometry = world_of(sky).satellites
    minimum_elevation_deg = sky.min_elevation_deg
    centre = (
        (PARK_CELL[0] + 0.5) * SCAN_CELL_DEG,
        (PARK_CELL[1] + 0.5) * SCAN_CELL_DEG,
    )

    found = geometry._cell_candidates(PARK_CELL, at_s)

    expected = tuple(
        sorted(
            satellite_id
            for satellite_id in PARK_SATELLITES
            if elevation_seen_from(place_of(satellite_id, at_s), *centre)
            >= minimum_elevation_deg - CANDIDATE_MARGIN_DEG
        )
    )
    assert found == expected
    assert found, (
        "nothing stands over the park at this instant, and the scan is not put to the test"
    )


def test_a_terminal_s_candidates_are_its_cell_s_and_the_satellites_it_is_linked_to() -> None:
    world = world_of(constellation(), links=PARK_LINKS)

    for node_id, satellite_id in PARK_LINKS:
        candidates = world.satellites.candidates_of(node_id, 0.0)

        assert candidates == tuple(
            sorted({satellite_id, *world.satellites._cell_candidates(PARK_CELL, 0.0)})
        )


def test_the_sky_is_scanned_once_for_a_cell_and_an_instant_and_a_scan_observes_no_pair() -> None:
    """Each scan of a cell examines every satellite once: that is what ``sky_scans`` counts. A cell
    is not scanned again at the same instant, and nothing a scan finds is a pair observed, which
    ``pair_samples`` counts alone."""
    geometry = world_of(constellation(), links=PARK_LINKS).satellites
    every = len(PARK_SATELLITES)
    assert geometry.sampling_budget() == SamplingBudget(sky_scans=0, pair_samples=0)

    geometry._cell_candidates(PARK_CELL, 0.0)
    assert geometry.sampling_budget() == SamplingBudget(sky_scans=every, pair_samples=0)

    geometry._cell_candidates(PARK_CELL, 0.0)  # the same cell, the same instant
    geometry.candidates_of("ue-park", 0.0)  # the same cell again, through a terminal
    assert geometry.sampling_budget() == SamplingBudget(sky_scans=every, pair_samples=0)

    geometry.candidates_of("ue-north", 0.0)  # the cell to the north, at the same instant
    assert geometry.sampling_budget() == SamplingBudget(sky_scans=2 * every, pair_samples=0)

    geometry._cell_candidates(PARK_CELL, 0.1)  # the park's cell at the next instant
    assert geometry.sampling_budget() == SamplingBudget(sky_scans=3 * every, pair_samples=0)

    geometry.observe("ue-park", "sat-000-00", 0.1)
    assert geometry.sampling_budget() == SamplingBudget(sky_scans=3 * every, pair_samples=1)


@pytest.mark.parametrize("links_declared", [False, True])
def test_the_sight_the_coupling_of_a_world_with_satellites_is_cut_by_is_what_the_orbits_say(
    links_declared: bool,
) -> None:
    """A satellite and a terminal on the ground are paired where the terminal has the satellite
    above its horizon, with the Earth not between them. Two satellites are no pair — or, where
    the ``Constellation`` declares its ``Inter-Satellite Link`` s, a pair where they see each
    other. Two terminals are paired as ever."""
    world = world_of(constellation(links_declared=links_declared), links=PARK_LINKS)
    ids = tuple(
        interface_of(node_id) for node_id in ("ue-park", "sat-000-00", "ue-north", "sat-003-07")
    )

    sight = world.satellites.line_of_sight(ids)

    assert sight is not None
    nodes = [world.by_target[target_id].node for target_id in ids]
    expected = np.ones((len(ids), len(ids)), dtype=np.bool_)
    for row, first in enumerate(nodes):
        for column, second in enumerate(nodes):
            first_is_satellite = first.node_id in PARK_SATELLITES
            second_is_satellite = second.node_id in PARK_SATELLITES
            if first_is_satellite and second_is_satellite:
                in_sight = first.node_id != second.node_id and line_of_sight_is_clear(
                    place_of(first.node_id, world.now), place_of(second.node_id, world.now)
                )
                expected[row, column] = links_declared and in_sight
            elif first_is_satellite or second_is_satellite:
                satellite, terminal = (first, second) if first_is_satellite else (second, first)
                expected[row, column] = is_visible(
                    SatelliteState(place_of(satellite.node_id, world.now), np.zeros(3)),
                    *world.satellites.latitude_longitude(terminal.node_id, world.now),
                    min_elevation_deg=0.0,
                )
    assert_array_equal(sight, expected)
    assert sight.any() and not sight.all(), "every pair agrees, and the cut is not put to the test"


def test_a_world_without_satellites_has_its_coupling_cut_as_ever_by_nothing_of_sight() -> None:
    world = world_of(grounds={"ue-a": (0.0, 0.0, 1.5), "ue-b": (10.0, 0.0, 1.5)}, satellites={})

    assert world.satellites.line_of_sight(("iface:ue-a:rf0", "iface:ue-b:rf0")) is None


def test_a_scan_and_a_cut_ask_for_the_places_of_every_satellite_once_an_instant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The places of a constellation are computed once for an instant, whatever the number of
    cells scanned and of cuts made at it, and never a satellite at a time."""
    every = len(PARK_SATELLITES)
    computed: list[int] = []
    kernel = importlib.import_module("wsim.compute.kernels.orbit_visibility")
    compute = kernel.compute_walker_positions

    def counting(*args: Any, **keywords: Any) -> Any:
        computed.append(len(args[0].altitude_m))
        return compute(*args, **keywords)

    def refused(*args: Any, **keywords: Any) -> Any:
        raise AssertionError("a satellite's place was asked for one satellite at a time")

    monkeypatch.setattr(kernel, "compute_walker_positions", counting)
    world = world_of(constellation(), links=PARK_LINKS)
    geometry = world.satellites
    monkeypatch.setattr(geometry, "satellite_state", refused)
    ids = tuple(interface_of(node_id) for node_id in ("ue-park", "sat-000-00", "ue-north"))

    # The world cut its coupling once as it was built, which placed the satellites at its start.
    at_the_start = len(computed)
    assert at_the_start >= 1
    geometry.line_of_sight(ids)  # the same instant: nothing is computed again
    assert len(computed) == at_the_start

    geometry._cell_candidates(PARK_CELL, 0.3)  # a later instant, scanned twice through two cells
    geometry.candidates_of("ue-north", 0.3)
    assert len(computed) == at_the_start + 1

    geometry._cell_candidates(PARK_CELL, 0.4)  # the instant after
    assert computed[at_the_start:] == [every, every]


def test_the_geometry_computes_with_the_compute_backend_it_is_given(
    monkeypatch: pytest.MonkeyPatch, torch: TorchStandIn
) -> None:
    ids = tuple(interface_of(node_id) for node_id in ("ue-park", "sat-000-00", "ue-north"))
    # Build and query the NumPy baseline while torch is absent so ChannelAuthority (M1-T02)
    # and the lazy SatelliteGeometry backend do not resolve to the minimal TorchStandIn.
    with monkeypatch.context() as without_torch:
        without_torch.setitem(sys.modules, "torch", cast(ModuleType, None))
        world = world_of(constellation(), links=PARK_LINKS)
        with_numpy = world.satellites
        expected = with_numpy.line_of_sight(ids)
        expected_found = with_numpy._cell_candidates(PARK_CELL, 0.0)

    with_pytorch = SatelliteGeometry(world, backend=backend_naming("cuda", "cuda:0"))
    sight = with_pytorch.line_of_sight(ids)
    found = with_pytorch._cell_candidates(PARK_CELL, 0.0)

    assert_array_equal(sight, expected)
    assert found == expected_found
    assert torch.handed, "the geometry computed with NumPy instead of the compute backend given"


def test_on_the_numpy_backend_the_geometry_imports_no_pytorch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kernel reads the constants of the orbits from the engine's package. A host that
    computes with NumPy imports no PyTorch to scan the sky or to cut a coupling."""
    world = world_of(constellation(), links=PARK_LINKS)
    asked: list[str] = []

    class NoPyTorch(importlib.abc.MetaPathFinder):
        def find_spec(
            self, fullname: str, path: Any = None, target: Any = None
        ) -> importlib.machinery.ModuleSpec | None:
            if fullname == "torch" or fullname.startswith("torch."):
                asked.append(fullname)
                raise ModuleNotFoundError("PyTorch is not installed on this host")
            return None

    monkeypatch.setattr(sys, "meta_path", [NoPyTorch(), *sys.meta_path])
    geometry = SatelliteGeometry(world, backend=NUMPY)

    geometry.candidates_of("ue-park", 0.0)
    geometry.line_of_sight(tuple(interface_of(node_id) for node_id in ("ue-park", "sat-000-00")))

    assert asked == []


def test_the_kernel_can_be_imported_before_the_engine_is() -> None:
    """A tool that imports the kernel first — a benchmark of the compute backends, say — must not
    be met by a half-initialised package: the kernel reads the engine's constants, and the
    engine's geometry computes with the kernel."""
    imported = subprocess.run(
        [sys.executable, "-c", "import wsim.compute.kernels.orbit_visibility"], check=False
    )

    assert imported.returncode == 0, imported.stderr


def test_a_world_without_satellites_never_asks_what_the_host_can_compute_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The compute backend of the host is looked for the first time the kernel is to compute, and
    then once: a world without satellites never asks, and so never has PyTorch looked for on its
    behalf, and a world with satellites does not ask again at every scan."""
    asked: list[int] = []

    def counting(*args: Any, **keywords: Any) -> ComputeBackend:
        asked.append(1)
        return NUMPY

    monkeypatch.setattr(satellites, "resolve_backend", counting)

    world_of(grounds={"ue": (0.0, 0.0, 1.5)}, satellites={})
    assert asked == []

    geometry = world_of(constellation(), links=PARK_LINKS).satellites
    geometry._cell_candidates(PARK_CELL, 0.3)
    geometry.line_of_sight(tuple(interface_of(node_id) for node_id in ("ue-park", "sat-000-00")))

    assert asked == [1]
