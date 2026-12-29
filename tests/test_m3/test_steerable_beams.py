"""Steerable satellite beams and the tracking dish of a ground station (M3-T04).

The ``Beam`` s of a ``Satellite Node`` lie about the nadir, where the constellation's preset lays
them out, and nothing here moves them unless a caller asks. Three pure functions in
:mod:`wsim.engine_ref.beams` do the geometry: :func:`~wsim.engine_ref.beams.steer_uv_toward`
finds the place on a satellite's UV plane that a beam must point at to reach a target,
:func:`~wsim.engine_ref.beams.steered_layout` moves a whole layout of beams there, and
:func:`~wsim.engine_ref.beams.ground_tracking_gain_db` gives the gain of a ``Feeder Station``'s
dish that follows a satellite. :class:`wsim.engine_ref.ntn_link.NtnLinks` reads the first two for
a satellite it was given a beam target for, and for no other.

Each is shown first on the geometry of the orbits alone, then on a world of the reference engine:
a ``SimulationWorld`` built as the engine builds it — a satellite at 550 km over the park at the
start of the run, or two — with nodes on the ground and the channel of TR 38.811 read over it by a
``NtnLinks`` of the test's own. The default is pinned throughout: a satellite without a beam
target is read by its beams about the nadir, and a target taken away again leaves the readings as
they were, bit for bit.

The channel is what a beam target moves. Where a terminal's grant goes and which beam a view says
holds it are read by the geometry from the layout about the nadir, and are not steered here.

``tests/test_m3`` is not a package, so this file imports nothing from another test directory.
"""

from __future__ import annotations

import math
from dataclasses import FrozenInstanceError, dataclass
from typing import Any

import numpy as np
import numpy.typing as npt
import pytest

from wsim.compiler import compile_scenario
from wsim.contracts import (
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    ScenarioSpec,
)
from wsim.contracts.constellation import Constellation, OrbitalShell
from wsim.contracts.models import OrbitSlot
from wsim.engine_ref import reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.beams import (
    BeamLayout,
    beam_layout,
    ground_tracking_gain_db,
    layout_of,
    satellite_axes,
    steer_uv_toward,
    steered_layout,
    uv_coordinates,
)
from wsim.engine_ref.ntn_channel import (
    SatelliteParameterSet,
    atmospheric_gas_attenuation_db,
    beam_gain_db,
    free_space_path_loss_db_38_811,
    ray_from_satellite,
)
from wsim.engine_ref.ntn_link import NtnLinks
from wsim.engine_ref.orbits import (
    EARTH_RADIUS_M,
    SatelliteState,
    ground_position_m,
    satellite_state,
    to_local_frame,
)
from wsim.engine_ref.primitives import NtnPropagation
from wsim.engine_ref.world import InterfaceRuntime, LoadedIrs, SimulationWorld

Vector = npt.NDArray[np.float64]
#: ``(served, gain of the satellite on transmit, its gain on receive, loss)`` of one link.
Reading = tuple[bool, float, float, float]

#: ``(center, width)`` of the service link of the scenes, in S band.
S_BAND = (2e9, 20e6)
#: ``(center, width)`` of a feeder link, in Ka band.
KA_BAND = (20e9, 100e6)
#: Where the origin of the scenes' positions stands on Earth: the park.
PARK = (30.0, 120.0)
#: The constellation of the scenes, as a scenario names it.
CONSTELLATION_REF = "test-orbit@1.0.0"
ALTITUDE_M = 550_000.0
#: The least elevation at which a station of the constellation sees a satellite.
MINIMUM_ELEVATION_DEG = 10.0
#: The phase at which a satellite of the scenes stands at the zenith of the park at the start.
OVERHEAD_PHASE_DEG = 30.0
#: Half a degree behind it: about 55 km south of the park's zenith.
TRAILING_PHASE_DEG = 29.5
#: The elevation at which the target of the scenes sees the satellite over the park: 52.9° off
#: its nadir, where no beam that lies about the nadir reaches.
TARGET_ELEVATION_DEG = 30.0
#: An angle at which a steered beam is taken to aim at its target, in degrees.
AIM_TOLERANCE_DEG = 1e-6
#: A gain at which a place is taken to stand on the axis of a beam, in decibels.
AXIS_TOLERANCE_DB = 1e-6

# ---------------------------------------------------------------------------
# Scenes: places on the ground, satellites, and a world of the reference engine
# ---------------------------------------------------------------------------


def _id(value: Any) -> str:
    return repr(value)


def _model(kind: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=kind, version="1.0.0", params=params)


def _radio(interface_id: str, band: tuple[float, float]) -> RadioInterfaceSpec:
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=band[0],
        bandwidth_hz=band[1],
        tx_power_dbm=20.0,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=_model("mac.tdma.v1"),
    )


def _shell(shell_id: str, phase_offset_deg: float) -> OrbitalShell:
    """A satellite at 550 km on a polar orbit in the plane of the park's meridian. The frames
    coincide at the start, so a satellite 30° along its orbit stands over the park."""
    return OrbitalShell.model_validate(
        {
            "shell_id": shell_id,
            "altitude_km": 550.0,
            "inclination_deg": 90.0,
            "plane_count": 1,
            "satellites_per_plane": 1,
            "raan_offset_deg": 120.0,
            "phase_offset_deg": phase_offset_deg,
        }
    )


def _constellation(*phases: tuple[str, float]) -> Constellation:
    return Constellation(
        constellation_id="test-orbit",
        version="1.0.0",
        name="测试星座",
        service_band="S",
        feeder_band="Ka",
        shells=tuple(_shell(shell_id, phase) for shell_id, phase in phases),
    )


def satellite_at(phase_offset_deg: float, at_s: float = 0.0) -> SatelliteState:
    """The state at ``at_s`` of a satellite a shell places at ``phase_offset_deg``, by the orbits
    alone."""
    return satellite_state(_shell("polar", phase_offset_deg), 0, 0, at_s)


def ground_point_at_elevation(elevation_deg: float) -> Vector:
    """A place on the ground, south of the park on its meridian, from which the satellite over the
    park is seen at ``elevation_deg`` — by the law of sines in the triangle of the satellite, the
    place and the centre of the Earth: ``(R + h)·sin θ = R·cos(el)``, with ``θ`` the angle off the
    nadir, so the angle at the centre of the Earth is ``90° − el − θ``."""
    radius_m = EARTH_RADIUS_M + ALTITUDE_M
    off_nadir = math.asin(EARTH_RADIUS_M * math.cos(math.radians(elevation_deg)) / radius_m)
    central_deg = 90.0 - elevation_deg - math.degrees(off_nadir)
    return ground_position_m(PARK[0] - central_deg, PARK[1])


#: Where the target of the scenes stands: on the ground, 7.1° of arc south of the park.
TARGET = ground_point_at_elevation(TARGET_ELEVATION_DEG)


def service_layout() -> BeamLayout:
    """The beams of the scenes' satellites in their service band, as the constellation lays them
    out: 19 beams about the nadir, of Set 1 of TR 38.821 at the orbit of 600 km."""
    return layout_of(_constellation(("shell-0", OVERHEAD_PHASE_DEG)), 550.0, band="S")


def _unit(vector: Vector) -> Vector:
    return vector / float(np.linalg.norm(vector))


def _boresight_towards(uv: tuple[float, float], axes: tuple[Vector, Vector, Vector]) -> Vector:
    """The direction a beam pointed at ``uv`` of the UV plane is sent along, in the frame fixed to
    the Earth: ``u·ê_u + v·ê_v − sqrt(1 − u² − v²)·ê_zenith``."""
    u, v = uv
    u_axis, v_axis, zenith = axes
    return u * u_axis + v * v_axis - math.sqrt(1.0 - u * u - v * v) * zenith


def _angle_deg(first: Vector, second: Vector) -> float:
    """The angle between two directions, by the arc tangent of their cross product over their dot
    product: the arc cosine of the dot product cannot tell an angle below about a millionth of a
    degree from nought."""
    return math.degrees(
        math.atan2(float(np.linalg.norm(np.cross(first, second))), float(first @ second))
    )


def _off_nadir_deg(state: SatelliteState, place: Vector) -> float:
    """The angle of ``place`` off the nadir of the satellite in ``state``, by the orbits alone."""
    uv = uv_coordinates(state.position_m, satellite_axes(state), place)
    return math.degrees(math.asin(math.hypot(float(uv[0]), float(uv[1]))))


def _place_off_nadir(state: SatelliteState, off_nadir_deg: float) -> Vector:
    """A place a thousand kilometres from the satellite in ``state``, the given angle off its
    nadir and 35° round from its ``u`` axis towards ``v``."""
    u_axis, v_axis, zenith = satellite_axes(state)
    off_nadir, azimuth = math.radians(off_nadir_deg), math.radians(35.0)
    across = math.cos(azimuth) * u_axis + math.sin(azimuth) * v_axis
    direction = math.sin(off_nadir) * across - math.cos(off_nadir) * zenith
    return np.asarray(state.position_m, dtype=np.float64) + 1.0e6 * direction


# ---------------------------------------------------------------------------
# Steering: the place on the UV plane a beam is pointed at
# ---------------------------------------------------------------------------


def test_a_steered_boresight_aims_at_a_ground_target_far_off_the_nadir() -> None:
    """The satellite stands at the zenith of the park and the target on the ground where it is seen
    at 30° of elevation: 52.9° off the nadir, where no beam that lies about the nadir reaches. The
    boresight steered towards it is the target's own place on the UV plane — it is within the 60° a
    beam may be tilted — and a beam sent along it passes within a millionth of a degree of the
    target."""
    state = satellite_at(OVERHEAD_PHASE_DEG)
    axes = satellite_axes(state)

    center = steer_uv_toward(state, TARGET)

    assert center == pytest.approx((-0.045837, -0.795885), abs=1e-6)
    uv = uv_coordinates(state.position_m, axes, TARGET)
    assert center == (float(uv[0]), float(uv[1]))
    assert math.degrees(math.asin(math.hypot(*center))) == pytest.approx(52.8639, abs=1e-3)
    towards_target = _unit(TARGET - state.position_m)
    assert _angle_deg(_boresight_towards(center, axes), towards_target) < AIM_TOLERANCE_DEG


def test_a_boresight_is_held_at_its_greatest_angle_off_the_nadir() -> None:
    """A target 70° off the nadir lies beyond the 60° a beam may be tilted by default, and beyond
    the 30° asked of it here. The boresight is then held at that greatest angle, on the azimuth of
    the target: its distance from the origin of the UV plane, ``sqrt(u² + v²)``, is the sine of
    the angle and no more. A target within the greatest angle is reached as it stands."""
    state = satellite_at(OVERHEAD_PHASE_DEG)
    far = _place_off_nadir(state, 70.0)

    held = steer_uv_toward(state, far, max_off_nadir_deg=30.0)
    default = steer_uv_toward(state, far)

    assert math.hypot(*held) == pytest.approx(math.sin(math.radians(30.0)), abs=1e-12)
    assert math.hypot(*held) <= math.sin(math.radians(30.0)) + 1e-12
    assert math.hypot(*default) == pytest.approx(math.sin(math.radians(60.0)), abs=1e-12)
    for steered in (held, default):
        radius = math.hypot(*steered)
        assert steered[0] / radius == pytest.approx(math.cos(math.radians(35.0)), abs=1e-12)
        assert steered[1] / radius == pytest.approx(math.sin(math.radians(35.0)), abs=1e-12)
    reached = math.sin(math.radians(20.0))
    near = steer_uv_toward(state, _place_off_nadir(state, 20.0), max_off_nadir_deg=30.0)
    assert near == pytest.approx(
        (reached * math.cos(math.radians(35.0)), reached * math.sin(math.radians(35.0))), abs=1e-12
    )


@pytest.mark.parametrize("limit", [21, 45.5, 89.999, np.float64(60.0), np.int64(21)])
def test_a_greatest_angle_that_does_not_bind_leaves_a_boresight_where_the_target_is(
    limit: float,
) -> None:
    """A target is reached exactly while it stands within the greatest angle, whatever number
    writes the angle; the boresight is then the target's own place on the UV plane."""
    state = satellite_at(OVERHEAD_PHASE_DEG)
    target = _place_off_nadir(state, 20.0)
    uv = uv_coordinates(state.position_m, satellite_axes(state), target)

    steered = steer_uv_toward(state, target, max_off_nadir_deg=limit)

    assert steered == (float(uv[0]), float(uv[1]))
    assert math.hypot(*steered) <= math.sin(math.radians(float(limit))) + 1e-12


def test_the_point_beneath_the_satellite_and_a_boresight_held_at_no_tilt_are_the_nadir() -> None:
    state = satellite_at(OVERHEAD_PHASE_DEG)

    beneath = steer_uv_toward(state, ground_position_m(*PARK))
    held = steer_uv_toward(state, TARGET, max_off_nadir_deg=0.0)

    assert beneath == pytest.approx((0.0, 0.0), abs=1e-12)
    assert held == (0.0, 0.0)


REFUSED_ANGLES: list[Any] = [
    math.nan,
    math.inf,
    -math.inf,
    True,
    False,
    np.bool_(True),
    -0.5,
    90.0,
    179.0,
    "30",
    None,
    30 + 0j,
]


@pytest.mark.parametrize("limit", REFUSED_ANGLES, ids=_id)
def test_a_greatest_angle_that_is_not_a_number_below_ninety_degrees_is_refused(limit: Any) -> None:
    state = satellite_at(OVERHEAD_PHASE_DEG)

    with pytest.raises(ValueError):
        steer_uv_toward(state, TARGET, max_off_nadir_deg=limit)


def test_a_target_that_is_not_a_finite_place_apart_from_the_satellite_is_refused() -> None:
    """A target must be a finite place, written as three components, other than the satellite's
    own and on the Earth's side of the plane of its horizon."""
    state = satellite_at(OVERHEAD_PHASE_DEG)
    position = np.asarray(state.position_m, dtype=np.float64)
    zenith = _unit(position)
    u_axis, _, _ = satellite_axes(state)
    targets: list[Any] = [
        (math.nan, 0.0, 0.0),
        (math.inf, 0.0, 0.0),
        (0.0, 0.0, -math.inf),
        (1.0, 2.0),
        (1.0, 2.0, 3.0, 4.0),
        5.0,
        ((1.0, 2.0), (3.0, 4.0)),
        [[1.0], [2.0], [3.0]],
        None,
        "somewhere",
        [1.0, 2.0, "three"],
        tuple(position),
        tuple(position + 1.0e6 * zenith),  # above the plane of the satellite's horizon
        tuple(position + 1.0e5 * u_axis + zenith),  # the far side of that plane, a metre up
    ]

    for target in targets:
        with pytest.raises(ValueError):
            steer_uv_toward(state, target)


def test_a_satellite_that_stands_still_or_at_the_centre_of_the_earth_has_no_uv_plane() -> None:
    position = satellite_at(OVERHEAD_PHASE_DEG).position_m
    still = SatelliteState(position_m=position, velocity_mps=np.zeros(3))
    centred = SatelliteState(position_m=np.zeros(3), velocity_mps=np.asarray((0.0, 7.6e3, 0.0)))

    with pytest.raises(ValueError):
        steer_uv_toward(still, TARGET)
    with pytest.raises(ValueError):
        steer_uv_toward(centred, TARGET)


# ---------------------------------------------------------------------------
# A layout of beams moved as a whole
# ---------------------------------------------------------------------------


def test_a_steered_layout_holds_its_central_beam_where_asked_and_its_rings_about_it() -> None:
    """The central beam stands at the place asked, exactly, and every other beam keeps its place
    about the central beam. The antenna the layout carries is the same."""
    layout = service_layout()
    center = (-0.04583728581956116, -0.7958849929896196)

    steered = steered_layout(layout, center)

    assert steered.count == layout.count == 19
    assert tuple(steered.boresights[0]) == center
    np.testing.assert_allclose(
        steered.boresights[1:] - steered.boresights[0],
        layout.boresights[1:] - layout.boresights[0],
        rtol=0.0,
        atol=1e-15,
    )
    assert steered.half_power_beamwidth_deg == layout.half_power_beamwidth_deg
    assert steered.tx_max_gain_db == layout.tx_max_gain_db
    assert steered.rx_max_gain_db == layout.rx_max_gain_db
    assert steered.cell_radius == layout.cell_radius
    assert steered.parameter_set == layout.parameter_set
    assert steered.orbit == layout.orbit
    assert steered.g_over_t_db_per_k == layout.g_over_t_db_per_k


def test_a_layout_whose_central_beam_is_not_at_the_nadir_is_moved_as_a_whole() -> None:
    """TR 38.821 points the central beam of the geostationary orbit at its target, 45° up, and not
    at the nadir. Steered to a place, such a layout has its central beam there and its other beams
    where they stood about that beam."""
    geostationary = beam_layout(35_786.0, parameter_set=SatelliteParameterSet.SET_1, band="S")
    assert tuple(geostationary.boresights[0]) == pytest.approx((0.107, 0.0))

    moved = steered_layout(geostationary, (0.5, 0.0))

    assert tuple(moved.boresights[0]) == (0.5, 0.0)
    np.testing.assert_allclose(
        moved.boresights[1:] - moved.boresights[0],
        geostationary.boresights[1:] - geostationary.boresights[0],
        rtol=0.0,
        atol=1e-15,
    )


def test_steering_a_layout_leaves_the_layout_it_reads_as_it_was() -> None:
    layout = service_layout()
    before = layout.boresights.copy()
    central_before = layout.beam_at(0.0, 0.0)

    steered = steered_layout(layout, steer_uv_toward(satellite_at(OVERHEAD_PHASE_DEG), TARGET))

    assert central_before is not None and central_before.index == 0
    assert np.array_equal(layout.boresights, before)
    assert steered is not layout
    assert not np.shares_memory(steered.boresights, layout.boresights)
    assert layout.beam_at(0.0, 0.0) == central_before
    # What came back shares nothing with the layout it was read from, and is frozen as a layout is.
    steered.boresights[0, 0] = 0.5
    assert np.array_equal(layout.boresights, before)
    with pytest.raises(FrozenInstanceError):
        steered.tx_max_gain_db = 0.0  # type: ignore[misc]


def test_beams_that_the_move_would_carry_to_the_rim_of_the_uv_plane_are_left_out() -> None:
    """Steered close to the rim of the UV plane, the beams that would reach the rim or go beyond it
    are left out: a direction there has no component towards the Earth left to be sent along. The
    central beam is kept wherever inside the rim it was asked to stand, and every other beam kept
    stands strictly inside it."""
    layout = service_layout()
    center = (0.95, 0.0)

    steered = steered_layout(layout, center)

    shifted = layout.boresights - layout.boresights[0] + np.asarray(center)
    inside = [
        index for index, (u, v) in enumerate(shifted) if index == 0 or u * u + v * v < 1.0 - 1e-12
    ]
    assert 0 in inside and 1 in inside
    assert 6 not in inside  # the neighbour towards the rim
    assert steered.count == len(inside) < layout.count
    np.testing.assert_array_equal(steered.boresights, shifted[inside])
    assert all(u * u + v * v < 1.0 - 1e-12 for u, v in steered.boresights[1:])

    at_the_rim = steered_layout(layout, (0.999_999_999, 0.0))

    assert tuple(at_the_rim.boresights[0]) == (0.999_999_999, 0.0)
    assert all(u * u + v * v < 1.0 - 1e-12 for u, v in at_the_rim.boresights[1:])
    assert (at_the_rim.directions[:, 2] < 0.0).all()


@pytest.mark.parametrize(
    "center",
    [
        (math.nan, 0.0),
        (0.0, math.inf),
        (-math.inf, 0.0),
        (1.0, 0.0),
        (0.0, -1.0),
        (0.6, 0.8),
        (0.99, 0.15),
        (True, 0.0),
        (0.5,),
        (0.5, 0.5, 0.5),
        None,
        "centre",
    ],
    ids=_id,
)
def test_a_centre_outside_the_unit_disc_or_that_cannot_be_read_is_refused(center: Any) -> None:
    with pytest.raises(ValueError):
        steered_layout(service_layout(), center)


# ---------------------------------------------------------------------------
# The dish of a station on the ground that follows a satellite
# ---------------------------------------------------------------------------


def satellite_over_the_park() -> Vector:
    """A satellite ``ALTITUDE_M`` above the park, along its zenith."""
    return ground_position_m(*PARK, ALTITUDE_M)


def _dish_gain(
    ground: Vector,
    satellite: Vector,
    *,
    pointing_error_deg: float = 0.0,
    min_elevation_deg: float = 0.0,
) -> float:
    """The gain of a dish of 40 dBi and 0.2° between the two places."""
    return ground_tracking_gain_db(
        ground,
        satellite,
        max_gain_db=40.0,
        half_power_beamwidth_deg=0.2,
        pointing_error_deg=pointing_error_deg,
        min_elevation_deg=min_elevation_deg,
    )


def _dish_gain_as_sent(
    ground: Any,
    satellite: Any,
    *,
    max_gain_db: Any,
    half_power_beamwidth_deg: Any,
    pointing_error_deg: Any = 0.0,
    min_elevation_deg: Any = 0.0,
) -> float:
    """``ground_tracking_gain_db`` on arguments typed as whatever a caller may send."""
    return ground_tracking_gain_db(
        ground,
        satellite,
        max_gain_db=max_gain_db,
        half_power_beamwidth_deg=half_power_beamwidth_deg,
        pointing_error_deg=pointing_error_deg,
        min_elevation_deg=min_elevation_deg,
    )


@pytest.mark.parametrize(
    ("max_gain_db", "beamwidth_deg"), [(40.0, 0.2), (51.0, 0.4011), (30.0, 4.4127)]
)
def test_a_tracking_dish_gives_its_greatest_gain_on_its_axis_and_half_power_half_a_beamwidth_off(
    max_gain_db: float, beamwidth_deg: float
) -> None:
    """A dish that follows a satellite exactly gives its greatest gain. Half a beamwidth off —
    where its pointing is out by that much — it gives half the power, 3 dB less, as TR 38.811
    clause 6.4.1 draws the pattern of a beam; further off, less still."""
    ground = ground_position_m(*PARK)
    satellite = satellite_over_the_park()
    gains = [
        ground_tracking_gain_db(
            ground,
            satellite,
            max_gain_db=max_gain_db,
            half_power_beamwidth_deg=beamwidth_deg,
            pointing_error_deg=error_deg,
        )
        for error_deg in (0.0, beamwidth_deg / 2.0, beamwidth_deg)
    ]

    assert gains[0] == max_gain_db
    assert gains[1] == pytest.approx(max_gain_db + 10.0 * math.log10(0.5), abs=1e-6)
    assert gains[1] == pytest.approx(max_gain_db - 3.0, abs=0.02)
    assert gains[2] < gains[1] < gains[0]


def test_a_satellite_below_the_least_elevation_a_dish_follows_it_to_is_given_no_gain() -> None:
    """A dish follows a satellite from the least elevation of the constellation, 10°, upwards. From
    a place where the satellite over the park stands at 5°, the dish gives it no gain; with no
    least elevation the dish follows it down to its horizon. The elevation is read exactly: the
    gain turns on within a millionth of a degree either side of 5°."""
    satellite = satellite_over_the_park()
    place = ground_point_at_elevation(5.0)

    assert _dish_gain(place, satellite, min_elevation_deg=MINIMUM_ELEVATION_DEG) == float("-inf")
    assert _dish_gain(place, satellite, min_elevation_deg=5.0 + 1e-6) == float("-inf")
    assert _dish_gain(place, satellite, min_elevation_deg=5.0 - 1e-6) == 40.0
    assert _dish_gain(place, satellite) == 40.0
    # The satellite on the far side of the Earth is under the horizon of every dish at the park.
    far_side = ground_position_m(-PARK[0], -PARK[1], ALTITUDE_M)
    assert _dish_gain(ground_position_m(*PARK), far_side) == float("-inf")


def test_what_a_tracking_dish_cannot_read_is_refused() -> None:
    ground = ground_position_m(*PARK)
    satellite = satellite_over_the_park()
    refused: list[dict[str, Any]] = [
        {"ground": (math.nan, 0.0, 0.0)},
        {"ground": (math.inf, 0.0, 0.0)},
        {"ground": (0.0, 0.0)},
        {"ground": (0.0, 0.0, 0.0, 0.0)},
        {"ground": 5.0},
        {"ground": None},
        {"ground": (0.0, 0.0, 0.0)},  # the centre of the Earth has no zenith
        {"ground": tuple(satellite)},  # the satellite's own place
        {"satellite": (math.nan, 0.0, ALTITUDE_M)},
        {"satellite": (0.0, 0.0)},
        {"satellite": "above"},
        {"max_gain_db": math.nan},
        {"max_gain_db": math.inf},
        {"max_gain_db": True},
        {"half_power_beamwidth_deg": 0.0},
        {"half_power_beamwidth_deg": -0.2},
        {"half_power_beamwidth_deg": math.nan},
        {"half_power_beamwidth_deg": math.inf},
        {"half_power_beamwidth_deg": 180.0},
        {"half_power_beamwidth_deg": True},
        {"pointing_error_deg": -0.1},
        {"pointing_error_deg": math.nan},
        {"pointing_error_deg": math.inf},
        {"pointing_error_deg": False},
        {"min_elevation_deg": math.nan},
    ]

    for change in refused:
        arguments: dict[str, Any] = {
            "ground": ground,
            "satellite": satellite,
            "max_gain_db": 40.0,
            "half_power_beamwidth_deg": 0.2,
        }
        arguments.update(change)
        # Every argument is passed on as it was written, so that the refusal is the function's own.
        with pytest.raises(ValueError):
            _dish_gain_as_sent(**arguments)


# ---------------------------------------------------------------------------
# In the engine: the channel of a satellite steered towards a target
# ---------------------------------------------------------------------------


def _in_the_parks_frame(place: Vector) -> tuple[float, float, float]:
    local = to_local_frame(place, *PARK)
    return (float(local[0]), float(local[1]), float(local[2]))


@dataclass(frozen=True)
class Scene:
    """A world of the reference engine under the channel of TR 38.811, with a ``NtnLinks`` reading
    it: one satellite for each phase the scene was built with — ``sat-1``, ``sat-2``, ... — and the
    nodes on the ground it was built with."""

    world: SimulationWorld
    links: NtnLinks
    satellites: dict[str, InterfaceRuntime]
    ground: dict[str, InterfaceRuntime]

    def reading(self, ground_id: str, satellite_id: str = "sat-1", *, at_s: float = 0.0) -> Reading:
        return reading(self.links, self.ground[ground_id], self.satellites[satellite_id], at_s=at_s)

    def steer(
        self, target: Vector | None, satellite_id: str = "sat-1", *, max_off_nadir_deg: float = 60.0
    ) -> None:
        self.links.set_beam_target(satellite_id, target, max_off_nadir_deg=max_off_nadir_deg)


def reading(
    links: NtnLinks, ground: InterfaceRuntime, satellite: InterfaceRuntime, *, at_s: float = 0.0
) -> Reading:
    """What the channel reads for the link between ``ground`` and ``satellite`` at ``at_s``:
    whether the satellite serves the ground node, its gain towards it on transmit and on receive,
    and the loss of the link in S band."""
    return (
        links.serves(ground, satellite, at_s),
        links.satellite_gain_db(ground, satellite, at_s, receiving=False),
        links.satellite_gain_db(ground, satellite, at_s, receiving=True),
        links.loss_db(ground, satellite, at_s, frequency_hz=S_BAND[0]),
    )


def scene(
    terminals: dict[str, Vector],
    gateways: dict[str, Vector] | None = None,
    *,
    phases: tuple[float, ...] = (OVERHEAD_PHASE_DEG,),
) -> Scene:
    """A world under the channel of TR 38.811: a satellite for each phase in ``phases``, a
    ``Terminal Node`` at each place of ``terminals``, under its key, joined to every satellite by
    a ``Service Link`` in S band, and a gateway at each place of ``gateways``."""
    sky = _constellation(*((f"shell-{index}", phase) for index, phase in enumerate(phases)))
    satellite_ids = [f"sat-{index}" for index in range(1, len(phases) + 1)]
    nodes: dict[str, HeterogeneousNodeSpec] = {
        satellite_id: HeterogeneousNodeSpec(
            node_id=satellite_id,
            profile_id="satellite",
            orbit=OrbitSlot(shell_id=f"shell-{index}", plane_index=0, satellite_index=0),
        )
        for index, satellite_id in enumerate(satellite_ids)
    }
    links: dict[str, LogicalLinkSpec] = {}
    for ground_id, place in terminals.items():
        nodes[ground_id] = HeterogeneousNodeSpec(
            node_id=ground_id, profile_id="terminal", position_m=_in_the_parks_frame(place)
        )
        for satellite_id in satellite_ids:
            links[f"{ground_id}>{satellite_id}"] = LogicalLinkSpec(
                link_id=f"{ground_id}>{satellite_id}",
                src_node_id=ground_id,
                src_interface_id="rf0",
                dst_node_id=satellite_id,
                dst_interface_id="service",
                link_role=LinkRole.SERVICE,
            )
            links[f"{satellite_id}>{ground_id}"] = LogicalLinkSpec(
                link_id=f"{satellite_id}>{ground_id}",
                src_node_id=satellite_id,
                src_interface_id="service",
                dst_node_id=ground_id,
                dst_interface_id="rf0",
                link_role=LinkRole.SERVICE,
            )
    for ground_id, place in (gateways or {}).items():
        nodes[ground_id] = HeterogeneousNodeSpec(
            node_id=ground_id, profile_id="gateway", position_m=_in_the_parks_frame(place)
        )
    spec = ScenarioSpec(
        scenario_id="steerable-beams",
        duration_s=0.1,
        environment=EnvironmentSpec(propagation=_model("prop.ntn_38_811.v1")),
        node_profiles={
            "terminal": NodeProfile(
                profile_id="terminal",
                role=NodeRole.TERMINAL,
                mobility=_model("mob.static.v1"),
                interfaces=(_radio("rf0", S_BAND),),
            ),
            "gateway": NodeProfile(
                profile_id="gateway",
                role=NodeRole.GATEWAY,
                mobility=_model("mob.static.v1"),
                interfaces=(_radio("rf0", KA_BAND),),
            ),
            "satellite": NodeProfile(
                profile_id="satellite",
                role=NodeRole.SATELLITE,
                mobility=_model("mob.orbit.v1"),
                interfaces=(_radio("service", S_BAND),),
            ),
        },
        nodes=nodes,
        logical_links=links,
    ).model_copy(update={"constellation_ref": CONSTELLATION_REF})
    manifest = reference_capability_manifest()
    plan = compile_scenario(
        spec, manifest, constellations={(sky.constellation_id, sky.version): sky}
    )
    # A world as the reference engine builds one that holds no ``Materialized IR``.
    world = SimulationWorld(
        plan,
        irs=LoadedIrs(),
        seed=spec.base_seed,
        phy=PhyConfig(),
        knobs={knob.knob_id: knob for knob in manifest.knobs},
        coupling_refresh_interval_s=0.1,
    )
    by_target = world.by_target
    ground_ids = [*terminals, *(gateways or {})]
    return Scene(
        world=world,
        links=NtnLinks(world, NtnPropagation()),
        satellites={
            satellite_id: by_target[f"iface:{satellite_id}:service"]
            for satellite_id in satellite_ids
        },
        ground={ground_id: by_target[f"iface:{ground_id}:rf0"] for ground_id in ground_ids},
    )


def read_by_the_nadir_layout(
    place: Vector, state: SatelliteState, layout: BeamLayout
) -> tuple[bool, float, float]:
    """``(served, gain on transmit, gain on receive)`` of the beams of ``layout`` towards ``place``
    as the satellite in ``state`` sees it, worked out from the layout and the orbits alone: the
    beam whose axis is nearest to the place, at the place's angle off it."""
    toward = _unit(place - state.position_m)
    axes = np.stack(satellite_axes(state))
    cosines = np.clip(layout.directions @ axes @ toward, -1.0, 1.0)
    off_axis_deg = float(np.min(np.degrees(np.arccos(cosines))))
    gains = [
        float(
            beam_gain_db(
                off_axis_deg,
                max_gain_db=max_gain_db,
                half_power_beamwidth_deg=layout.half_power_beamwidth_deg,
            )
        )
        for max_gain_db in (layout.tx_max_gain_db, layout.rx_max_gain_db)
    ]
    return off_axis_deg <= layout.half_power_beamwidth_deg / 2.0, gains[0], gains[1]


def test_an_unsteered_satellite_misses_a_target_far_off_its_nadir_and_a_steered_one_serves_it() -> (
    None
):
    """The terminal stands where the satellite over the park is seen at 30° of elevation: in sight
    of the satellite, 993 km from it, and outside every beam, the footprint of the nineteen being
    about 190 km across. The satellite does not serve it and its link has an infinite loss. With the
    beams steered at the terminal the axis of the central beam passes within a millionth of a degree
    of it: the satellite serves it, its antenna gives the beam's greatest gain on transmit and on
    receive, and the loss of the link is the one of TR 38.811 over the slant range."""
    world_scene = scene({"ue": TARGET})
    world = world_scene.world
    ground, satellite = world_scene.ground["ue"], world_scene.satellites["sat-1"]
    target = world.satellites.ground_position_m("ue", 0.0)
    layout = service_layout()

    seen = world.satellites.observation_of("ue", "sat-1", 0.0)
    assert seen.elevation_deg == pytest.approx(TARGET_ELEVATION_DEG, abs=1e-6)
    assert seen.slant_range_m == pytest.approx(992_778.4, abs=0.1)
    assert seen.visible is True
    assert seen.beam is None  # in no beam that lies about the nadir

    served, tx_gain, _, loss = world_scene.reading("ue")
    assert served is False
    assert loss == float("inf")
    assert tx_gain < layout.tx_max_gain_db - 40.0
    coupling = world_scene.links.coupling_loss_db(ground, satellite, 0.0, frequency_hz=S_BAND[0])
    assert coupling == float("inf")

    world_scene.steer(target)

    served, tx_gain, rx_gain, loss = world_scene.reading("ue")
    assert served is True
    assert tx_gain == pytest.approx(layout.tx_max_gain_db, abs=AXIS_TOLERANCE_DB)
    assert rx_gain == pytest.approx(layout.rx_max_gain_db, abs=AXIS_TOLERANCE_DB)
    assert math.isfinite(loss)
    state = world.satellites.satellite_state("sat-1", 0.0)
    axis = _boresight_towards(steer_uv_toward(state, target), satellite_axes(state))
    assert _angle_deg(axis, _unit(target - state.position_m)) < AIM_TOLERANCE_DEG
    # In sight and inside the pattern, the coupling is the free space loss with the gases.
    coupling = world_scene.links.coupling_loss_db(ground, satellite, 0.0, frequency_hz=S_BAND[0])
    assert coupling == pytest.approx(
        free_space_path_loss_db_38_811(seen.slant_range_m, S_BAND[0])
        + atmospheric_gas_attenuation_db(S_BAND[0], seen.elevation_deg),
        abs=1e-6,
    )


def test_taking_a_beam_target_away_leaves_the_readings_as_they_were_bit_for_bit() -> None:
    """One terminal under the central beam of the satellite at the park's zenith and the target far
    to the south. A beam target moves the satellite's beams to the target: the target is served
    and the park, which no beam holds any more, is not. Taking the target away gives both terminals
    the readings they had before, equal to the last bit — an infinite loss included."""
    park = ground_position_m(*PARK)
    world_scene = scene({"ue": TARGET, "park": park})
    layout = service_layout()
    target = world_scene.world.satellites.ground_position_m("ue", 0.0)
    ids = ("ue", "park")

    before = {ground_id: world_scene.reading(ground_id) for ground_id in ids}

    assert before["park"][:3] == (True, layout.tx_max_gain_db, layout.rx_max_gain_db)
    world_scene.steer(target)
    assert world_scene.reading("ue")[0] is True
    assert world_scene.reading("park")[0] is False

    world_scene.steer(None)

    assert {ground_id: world_scene.reading(ground_id) for ground_id in ids} == before
    # Clearing a target a second time, or one that was never set, is clearing nothing.
    world_scene.steer(None)
    world_scene.steer(None, "sat-1")
    assert {ground_id: world_scene.reading(ground_id) for ground_id in ids} == before


def test_the_rings_of_a_steered_layout_follow_its_central_beam() -> None:
    """Steering moves a layout as a whole. Each of the six beams about the central one meets the
    ground at a place of its own, and a terminal standing there is on the axis of that beam. Before
    the target is set no satellite beam holds any of them; once it is, each is served at its beam's
    greatest gain."""
    state = satellite_at(OVERHEAD_PHASE_DEG)
    axes = satellite_axes(state)
    steered = steered_layout(service_layout(), steer_uv_toward(state, TARGET))
    places: dict[str, Vector] = {}
    for index in range(1, 7):
        u, v = (float(value) for value in steered.boresights[index])
        slant_range_m, _ = ray_from_satellite(u, v, ALTITUDE_M)
        place = state.position_m + _boresight_towards((u, v), axes) * slant_range_m
        places[f"ring-{index}"] = np.asarray(place, dtype=np.float64)
    world_scene = scene(places)
    layout = service_layout()
    assert all(world_scene.reading(ground_id)[0] is False for ground_id in places)

    world_scene.steer(TARGET)

    for ground_id in places:
        served, tx_gain, rx_gain, loss = world_scene.reading(ground_id)
        assert served is True
        assert tx_gain == pytest.approx(layout.tx_max_gain_db, abs=AXIS_TOLERANCE_DB)
        assert rx_gain == pytest.approx(layout.rx_max_gain_db, abs=AXIS_TOLERANCE_DB)
        assert math.isfinite(loss)


def test_a_beam_target_is_read_at_no_more_than_its_greatest_angle_off_the_nadir() -> None:
    """The target is 52.9° off the nadir. Asked to tilt no further than 30°, the satellite holds
    its beams 30° off the nadir on the target's azimuth: the target is then 22.9° off the axis of
    the central beam and 14.9° off the nearest beam of all, outside every beam, and is not served;
    the satellite's antenna still gives it the gain of that nearest beam. Asked for no tilt at
    all, the beams stay where they lie without a target, and the readings are the same to the
    bit."""
    world_scene = scene({"ue": TARGET})
    state = world_scene.world.satellites.satellite_state("sat-1", 0.0)
    axes = satellite_axes(state)
    off_nadir = _off_nadir_deg(state, TARGET)
    layout = service_layout()
    unsteered = world_scene.reading("ue")
    assert off_nadir == pytest.approx(52.8639, abs=1e-3)

    world_scene.steer(TARGET, max_off_nadir_deg=30.0)

    held = steer_uv_toward(state, TARGET, max_off_nadir_deg=30.0)
    axis = _boresight_towards(held, axes)
    towards_target = _unit(TARGET - state.position_m)
    assert _angle_deg(axis, -axes[2]) == pytest.approx(30.0, abs=1e-9)
    assert _angle_deg(axis, towards_target) == pytest.approx(off_nadir - 30.0, abs=1e-9)
    served, tx_gain, _, loss = world_scene.reading("ue")
    assert served is False
    assert loss == float("inf")
    # The gain towards a place is that of the beam whose axis is nearest to it: here one of the
    # ring beams, which stand towards the target about the central beam.
    steered = steered_layout(layout, held)
    nearest = min(
        _angle_deg(_boresight_towards((float(u), float(v)), axes), towards_target)
        for u, v in steered.boresights
    )
    assert nearest > layout.half_power_beamwidth_deg / 2.0
    assert tx_gain == pytest.approx(
        beam_gain_db(
            nearest,
            max_gain_db=layout.tx_max_gain_db,
            half_power_beamwidth_deg=layout.half_power_beamwidth_deg,
        ),
        abs=1e-4,
    )

    world_scene.steer(TARGET, max_off_nadir_deg=0.0)

    assert world_scene.reading("ue") == unsteered


def test_a_satellite_keeps_its_beams_on_a_target_on_the_ground_as_it_flies() -> None:
    """The satellite travels north at 7.6 km/s while the target stands still, so the target slides
    from 52.9° off its nadir to 57.8° half a minute on and 61.1° a minute on. The central beam
    follows it at each instant while it stands within the 60° a beam may be tilted by default. A
    minute on it is beyond that angle: the beam is held at 60°, and the target stands a degree off
    its axis — inside the beam's half-power contour, at less than the beam's greatest gain. Let the
    beams tilt 70°, and the central beam reaches the target again."""
    world_scene = scene({"ue": TARGET})
    layout = service_layout()
    world_scene.steer(TARGET)
    world = world_scene.world

    for at_s, off_nadir in ((0.0, 52.8639), (30.0, 57.8122), (60.0, 61.1150)):
        state = world.satellites.satellite_state("sat-1", at_s)
        assert _off_nadir_deg(state, TARGET) == pytest.approx(off_nadir, abs=1e-3)
    for at_s in (0.0, 30.0):
        served, tx_gain, _, loss = world_scene.reading("ue", at_s=at_s)
        assert served is True
        assert tx_gain == pytest.approx(layout.tx_max_gain_db, abs=AXIS_TOLERANCE_DB)
        assert math.isfinite(loss)

    a_minute_on = 60.0
    state = world.satellites.satellite_state("sat-1", a_minute_on)
    axis = _boresight_towards(steer_uv_toward(state, TARGET), satellite_axes(state))
    assert _angle_deg(axis, _unit(TARGET - state.position_m)) == pytest.approx(1.1150, abs=1e-4)
    served, tx_gain, _, loss = world_scene.reading("ue", at_s=a_minute_on)
    assert served is True
    assert math.isfinite(loss)
    assert tx_gain == pytest.approx(layout.gain_towards(1.1150), abs=1e-4)
    assert layout.tx_max_gain_db - 40.0 < tx_gain < layout.tx_max_gain_db - 0.1

    world_scene.steer(TARGET, max_off_nadir_deg=70.0)
    served, tx_gain, _, _ = world_scene.reading("ue", at_s=a_minute_on)
    assert served is True
    assert tx_gain == pytest.approx(layout.tx_max_gain_db, abs=AXIS_TOLERANCE_DB)


def test_a_satellite_without_a_beam_target_is_read_by_its_beams_about_the_nadir() -> None:
    """With no beam target — the default, and what every satellite has until something sets one —
    the channel reads the beams as the constellation lays them out about the nadir. For a terminal
    under the central beam, one 89 km south of it and off the axis of every beam, the target at 30°
    of elevation and a place at 5°, what the channel reads is worked out here from the layout and
    the orbits alone. A fresh ``NtnLinks`` over the same world reads the same."""
    park = ground_position_m(*PARK)
    places = {
        "park": park,
        "south": ground_point_at_elevation(80.0),
        "target": TARGET,
        "low": ground_point_at_elevation(5.0),
    }
    world_scene = scene(places)
    state = world_scene.world.satellites.satellite_state("sat-1", 0.0)
    layout = service_layout()
    fresh = NtnLinks(world_scene.world, NtnPropagation())

    assert layout.count == 19
    for ground_id, place in places.items():
        served, tx_gain, rx_gain = read_by_the_nadir_layout(place, state, layout)
        read = world_scene.reading(ground_id)
        assert read[0] is served
        assert read[1] == pytest.approx(tx_gain, abs=1e-9)
        assert read[2] == pytest.approx(rx_gain, abs=1e-9)
        ground, satellite = world_scene.ground[ground_id], world_scene.satellites["sat-1"]
        assert read == reading(fresh, ground, satellite)
    # The park alone stands inside a beam. The others are in sight of the satellite and in none
    # of its beams, and their links have an infinite loss.
    assert world_scene.reading("park")[:3] == (True, layout.tx_max_gain_db, layout.rx_max_gain_db)
    assert math.isfinite(world_scene.reading("park")[3])
    for ground_id in ("south", "target", "low"):
        assert world_scene.reading(ground_id)[0] is False
        assert world_scene.reading(ground_id)[3] == float("inf")
    gains = [world_scene.reading(ground_id)[1] for ground_id in ("park", "south", "target")]
    assert gains[0] > gains[1] > gains[2]


def test_a_beam_target_belongs_to_one_satellite_of_one_links() -> None:
    """Two satellites stand over the park half a degree of phase apart; the target is seen at 30°
    from one and at 32° from the other, and neither reaches it with the beams about its nadir. A
    target set for the first steers that satellite of that ``NtnLinks`` and nothing else: the other
    satellite of the same links reads as before, and so does each of the two on other ``NtnLinks``
    over the same world."""
    world_scene = scene({"ue": TARGET}, phases=(OVERHEAD_PHASE_DEG, TRAILING_PHASE_DEG))
    world = world_scene.world
    ground = world_scene.ground["ue"]
    first, second = world_scene.satellites["sat-1"], world_scene.satellites["sat-2"]
    others = [NtnLinks(world, NtnPropagation()) for _ in range(2)]
    ids = ("sat-1", "sat-2")

    before = {satellite_id: world_scene.reading("ue", satellite_id) for satellite_id in ids}

    assert [before[satellite_id][0] for satellite_id in ids] == [False, False]
    world_scene.steer(TARGET)
    assert world_scene.reading("ue", "sat-1")[0] is True
    assert world_scene.reading("ue", "sat-2") == before["sat-2"]
    for other in others:
        assert reading(other, ground, first) == before["sat-1"]
        assert reading(other, ground, second) == before["sat-2"]
    # A target for what is not a satellite of the world reaches none of them.
    world_scene.steer(TARGET, "sat-9")
    assert world_scene.reading("ue", "sat-1")[0] is True
    assert world_scene.reading("ue", "sat-2") == before["sat-2"]


def test_a_steered_satellite_is_read_alike_at_every_ask_and_by_every_links_given_the_target() -> (
    None
):
    world_scene = scene({"ue": TARGET, "park": ground_position_m(*PARK)})
    world_scene.steer(TARGET)
    again = NtnLinks(world_scene.world, NtnPropagation())
    again.set_beam_target("sat-1", TARGET)
    ids = ("ue", "park")

    first = {ground_id: world_scene.reading(ground_id) for ground_id in ids}
    elsewhere = {
        ground_id: reading(again, world_scene.ground[ground_id], world_scene.satellites["sat-1"])
        for ground_id in ids
    }

    assert first["ue"][0] is True
    for _ in range(3):
        assert {ground_id: world_scene.reading(ground_id) for ground_id in ids} == first
    assert elsewhere == first


def test_a_beam_target_that_cannot_be_read_is_refused_and_changes_nothing() -> None:
    """A target that is not a finite place written as three components, or a greatest angle that is
    not a number below 90°, is refused and leaves in force what was set before."""
    world_scene = scene({"ue": TARGET})
    world_scene.steer(TARGET)
    steered = world_scene.reading("ue")
    assert steered[0] is True
    refused: list[Any] = [
        (math.nan, 0.0, 0.0),
        (math.inf, 0.0, 0.0),
        (0.0, 0.0, -math.inf),
        (0.0, 0.0),
        (1.0, 2.0, 3.0, 4.0),
        5.0,
        "park",
        [[1.0], [2.0], [3.0]],
    ]

    for target in refused:
        with pytest.raises(ValueError):
            world_scene.steer(target)
        assert world_scene.reading("ue") == steered
    for limit in REFUSED_ANGLES:
        with pytest.raises(ValueError):
            world_scene.steer(TARGET, max_off_nadir_deg=limit)
        assert world_scene.reading("ue") == steered
    # ``None`` is not a target to refuse: it takes the target away.
    world_scene.steer(None)
    assert world_scene.reading("ue")[0] is False


def test_the_dish_of_a_feeder_station_follows_a_satellite_down_to_the_least_elevation() -> None:
    """A gateway at the park has the satellite at its zenith at the start of the run. The gain of
    its dish tracking the satellite is the dish's greatest gain, and 3 dB less with a pointing
    error of half a beamwidth — the figures of the pure gain over the places the world itself gives
    the two. A station where the satellite stands at 5° is below the constellation's least
    elevation of 10°: its dish does not follow the satellite and gives no gain, pointing or not."""
    world_scene = scene(
        {"low": ground_point_at_elevation(5.0)}, gateways={"gw": ground_position_m(*PARK)}
    )
    links, world = world_scene.links, world_scene.world
    gateway, station = world_scene.ground["gw"], world_scene.ground["low"]
    satellite = world_scene.satellites["sat-1"]

    seen = world.satellites.observation_of("gw", "sat-1", 0.0)
    assert seen.elevation_deg == pytest.approx(90.0, abs=1e-6)
    on_axis = links.feeder_tracking_gain_db(
        gateway, satellite, 0.0, max_gain_db=40.0, half_power_beamwidth_deg=0.2
    )
    half_power = links.feeder_tracking_gain_db(
        gateway,
        satellite,
        0.0,
        max_gain_db=40.0,
        half_power_beamwidth_deg=0.2,
        pointing_error_deg=0.1,
    )

    assert on_axis == 40.0
    assert half_power == pytest.approx(40.0 + 10.0 * math.log10(0.5), abs=1e-6)
    assert on_axis == ground_tracking_gain_db(
        world.satellites.ground_position_m("gw", 0.0),
        world.satellites.satellite_state("sat-1", 0.0).position_m,
        max_gain_db=40.0,
        half_power_beamwidth_deg=0.2,
        min_elevation_deg=MINIMUM_ELEVATION_DEG,
    )
    for pointing_error_deg in (0.0, 0.1):
        assert links.feeder_tracking_gain_db(
            station,
            satellite,
            0.0,
            max_gain_db=40.0,
            half_power_beamwidth_deg=0.2,
            pointing_error_deg=pointing_error_deg,
        ) == float("-inf")
    with pytest.raises(ValueError):
        links.feeder_tracking_gain_db(
            gateway, satellite, 0.0, max_gain_db=40.0, half_power_beamwidth_deg=0.0
        )
    with pytest.raises(ValueError):
        links.feeder_tracking_gain_db(
            gateway,
            satellite,
            0.0,
            max_gain_db=40.0,
            half_power_beamwidth_deg=0.2,
            pointing_error_deg=-0.1,
        )
