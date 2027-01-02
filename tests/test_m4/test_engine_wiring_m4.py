"""The M4 wiring of the reference engine (M4-T05): a beam target set on the geometry steers the
beams the engine reads, a checkpoint keeps it, and the three opt-in ``Engine Primitive`` s of the
M4 pure modules are declared and built.

A ``Satellite Node`` is read by its beams where a run decides by them: which ``Beam`` holds a
terminal (where its grant goes and whether it is served), what the terminal observes of the
satellite, and — by the channel of TR 38.811 — the loss and the gain its packets are judged with.
:meth:`wsim.engine_ref.satellites.SatelliteGeometry.set_beam_target` moves all of them together: the
target is kept by the geometry and given to the channel that judges the packets, so the beams that
say where a grant goes are the beams that judge it. Nothing steers a satellite until a target is
set for it, and a satellite without one is read exactly as before, to the bit.

The scenes are built as the engine builds a world — a satellite at 550 km over the park at the
start of the run, or two — with terminals on the ground and the channel of TR 38.811.
``tests/test_m4`` is not a package, so this file imports nothing from another test directory.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import FrozenInstanceError
from typing import Any

import numpy as np
import numpy.typing as npt
import pytest

from wsim.compiler import compile_scenario, validate_against_schema
from wsim.contracts import (
    CapabilityMismatchError,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PrimitiveCategory,
    RadioInterfaceSpec,
    ScenarioSpec,
    SchemaValidationError,
)
from wsim.contracts.constellation import Constellation, OrbitalShell
from wsim.contracts.models import OrbitSlot
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.beams import (
    layout_of,
    satellite_axes,
    steer_uv_toward,
    steered_layout,
    uv_coordinates,
)
from wsim.engine_ref.capability import (
    EW_PROFILE_PRIMITIVE,
    NTN_RAIN_PRIMITIVE,
    TERRAIN_DEM_PRIMITIVE,
)
from wsim.engine_ref.checkpoint_state import STATE_FORMAT, export_state, import_state
from wsim.engine_ref.ntn_link import NtnLinks, RadioLeg, in_band_db
from wsim.engine_ref.ntn_rain import RainAttenuationResult, rain_attenuation_db
from wsim.engine_ref.orbits import (
    SatelliteState,
    ground_position_m,
    satellite_state,
    to_local_frame,
)
from wsim.engine_ref.primitives import (
    EwProfileParams,
    NtnPropagation,
    NtnRainParams,
    TerrainDemParams,
    build_ew_profile,
    build_ntn_rain,
    build_propagation,
    build_terrain_dem,
    build_waveform,
)
from wsim.engine_ref.terrain_dem import DemGrid
from wsim.engine_ref.world import InterfaceRuntime, LoadedIrs, SimulationWorld

Vector = npt.NDArray[np.float64]

#: ``(center, width)`` of the service links of the scenes, in S band.
S_BAND = (2.0e9, 20.0e6)
#: The radius of the Earth in metres, as the orbits of the engine take it.
EARTH_RADIUS_M = 6_371_000.0
#: Where the origin of the scenes' positions stands on Earth: the park.
PARK = (30.0, 120.0)
CONSTELLATION_REF = "test-orbit@1.0.0"
ALTITUDE_M = 550_000.0
#: The phase at which a satellite of the scenes stands at the zenith of the park at the start.
OVERHEAD_PHASE_DEG = 30.0
#: A further 30° of phase along the orbit: this satellite's sub-satellite point is 30° of arc
#: from the park, past its horizon, so that the park does not see it.
FAR_PHASE_DEG = 60.0
#: The greatest angle off the nadir a beam target takes when none is named.
DEFAULT_LIMIT_DEG = 30.0
#: An angle at which a beam is taken to stand on the axis of its target, in degrees.
AIM_TOLERANCE_DEG = 1e-6
#: A gain at which a place is taken to stand on the axis of a beam, in decibels.
AXIS_TOLERANCE_DB = 1e-6


# ---------------------------------------------------------------------------
# Scenes: places on the ground, satellites, and a world of the reference engine
# ---------------------------------------------------------------------------


def _model(kind: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=kind, version="1.0.0", params=params)


def _radio(interface_id: str) -> RadioInterfaceSpec:
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=S_BAND[0],
        bandwidth_hz=S_BAND[1],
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


def satellite_at(phase_offset_deg: float) -> SatelliteState:
    """The state at the start of the run of a satellite a shell places at ``phase_offset_deg``,
    by the orbits alone."""
    return satellite_state(_shell("polar", phase_offset_deg), 0, 0, 0.0)


def ground_point_at_elevation(elevation_deg: float) -> tuple[float, float]:
    """A place on the ground, south of the park on its meridian, from which the satellite over the
    park is seen at ``elevation_deg``: ``(latitude, longitude)`` in degrees, by the law of sines in
    the triangle of the satellite, the place and the centre of the Earth."""
    radius_m = EARTH_RADIUS_M + ALTITUDE_M
    off_nadir = math.asin(EARTH_RADIUS_M * math.cos(math.radians(elevation_deg)) / radius_m)
    central_deg = 90.0 - elevation_deg - math.degrees(off_nadir)
    return (PARK[0] - central_deg, PARK[1])


def _latitude_longitude(place: Vector) -> tuple[float, float]:
    """Where ``place`` stands on Earth, as ``(latitude, longitude)`` in degrees."""
    radius = float(np.linalg.norm(place))
    return (
        math.degrees(math.asin(float(place[2]) / radius)),
        math.degrees(math.atan2(float(place[1]), float(place[0]))),
    )


#: Where the satellite over the park is seen at 60° of elevation: 27.4° off its nadir, past the
#: outermost of its beams and inside the default greatest angle of 30°.
NEAR = ground_point_at_elevation(60.0)
#: Where it is seen at 30° of elevation: 52.9° off its nadir, farther than the default allows.
FAR = ground_point_at_elevation(30.0)
#: Where it is seen at 15° of elevation: 62.8° off its nadir, from where steering the beams by
#: 70° carries beams on the far side to the rim of the UV plane.
LOW = ground_point_at_elevation(15.0)
#: The sub-satellite point, at the start of the run, of the satellite 30° of phase further along.
SUB_POINT = _latitude_longitude(np.asarray(satellite_at(FAR_PHASE_DEG).position_m))
#: 1.2° of arc from that point towards the park: about 133 km, past the footprint of the beams
#: the satellite lays out about its nadir.
BESIDE = (SUB_POINT[0] + math.copysign(1.2, PARK[0] - SUB_POINT[0]), PARK[1])


def _unit(vector: Vector) -> Vector:
    return vector / float(np.linalg.norm(vector))


def _direction_of(uv: tuple[float, float], axes: tuple[Vector, Vector, Vector]) -> Vector:
    """The direction a beam pointed at ``uv`` of the UV plane is sent along, in the frame fixed to
    the Earth: ``u·ê_u + v·ê_v − sqrt(1 − u² − v²)·ê_zenith``."""
    u, v = uv
    u_axis, v_axis, zenith = axes
    return u * u_axis + v * v_axis - math.sqrt(1.0 - u * u - v * v) * zenith


def _angle_deg(first: Vector, second: Vector) -> float:
    """The angle between two directions, by the arc tangent of their cross product over their dot
    product: the arc cosine of a dot product cannot tell an angle below about a millionth of a
    degree from nought."""
    return math.degrees(
        math.atan2(float(np.linalg.norm(np.cross(first, second))), float(first @ second))
    )


def _where_the_axis_meets_the_ground(
    uv: tuple[float, float], state: SatelliteState
) -> tuple[float, float] | None:
    """Where a beam pointed at ``uv`` of the UV plane of the satellite in ``state`` reaches the
    ground — the nearer point where its axis meets the sphere of the Earth — or ``None`` for a
    beam pointed above the horizon, whose axis meets no ground."""
    place = np.asarray(state.position_m, dtype=np.float64)
    axis = _direction_of(uv, satellite_axes(state))
    along = float(place @ axis)
    reach = along * along - (float(place @ place) - EARTH_RADIUS_M**2)
    if reach < 0.0:
        return None
    return _latitude_longitude(place + (-along - math.sqrt(reach)) * axis)


def _in_the_parks_frame(place: Vector) -> tuple[float, float, float]:
    local = to_local_frame(place, *PARK)
    return (float(local[0]), float(local[1]), float(local[2]))


class Scene:
    """A world of the reference engine under the channel of TR 38.811: one satellite for each
    phase it was built with — ``sat-1``, ``sat-2``, ... — and a ``Terminal Node`` at each place
    of ``terminals``, under its key, joined to every satellite by a ``Service Link``."""

    def __init__(
        self,
        terminals: dict[str, tuple[float, float]],
        *,
        phases: tuple[float, ...] = (OVERHEAD_PHASE_DEG,),
    ) -> None:
        self.terminals = dict(terminals)
        self.phases = phases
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
        for node_id, place in terminals.items():
            nodes[node_id] = HeterogeneousNodeSpec(
                node_id=node_id,
                profile_id="terminal",
                position_m=_in_the_parks_frame(ground_position_m(*place)),
            )
            for satellite_id in satellite_ids:
                for source, destination in ((node_id, satellite_id), (satellite_id, node_id)):
                    links[f"{source}>{destination}"] = LogicalLinkSpec(
                        link_id=f"{source}>{destination}",
                        src_node_id=source,
                        src_interface_id="service" if source == satellite_id else "rf0",
                        dst_node_id=destination,
                        dst_interface_id="service" if destination == satellite_id else "rf0",
                        link_role=LinkRole.SERVICE,
                    )
        spec = ScenarioSpec(
            scenario_id="engine-wiring",
            duration_s=4.0,
            environment=EnvironmentSpec(propagation=_model("prop.ntn_38_811.v1")),
            node_profiles={
                "terminal": NodeProfile(
                    profile_id="terminal",
                    role=NodeRole.TERMINAL,
                    mobility=_model("mob.static.v1"),
                    interfaces=(_radio("rf0"),),
                ),
                "satellite": NodeProfile(
                    profile_id="satellite",
                    role=NodeRole.SATELLITE,
                    mobility=_model("mob.orbit.v1"),
                    interfaces=(_radio("service"),),
                ),
            },
            nodes=nodes,
            logical_links=links,
        ).model_copy(update={"constellation_ref": CONSTELLATION_REF})
        manifest = reference_capability_manifest()
        self.plan = compile_scenario(
            spec, manifest, constellations={(sky.constellation_id, sky.version): sky}
        )
        self.seed = spec.base_seed
        # A world as the reference engine builds one that holds no ``Materialized IR``.
        self.world = SimulationWorld(
            self.plan,
            irs=LoadedIrs(),
            seed=spec.base_seed,
            phy=PhyConfig(),
            knobs={knob.knob_id: knob for knob in manifest.knobs},
            coupling_refresh_interval_s=0.1,
        )

    def fresh(self) -> Scene:
        """A world built from the same plan and seed, as an engine builds one to resume a run."""
        return Scene(self.terminals, phases=self.phases)

    def interface_of(self, node_id: str) -> InterfaceRuntime:
        """The one Radio Interface of the node ``node_id``."""
        return self.world.interface((node_id, "service" if node_id.startswith("sat-") else "rf0"))

    def steer(
        self,
        target: Any,
        satellite_id: str = "sat-1",
        *,
        max_off_nadir_deg: Any = DEFAULT_LIMIT_DEG,
    ) -> None:
        self.world.satellites.set_beam_target(
            satellite_id, target, max_off_nadir_deg=max_off_nadir_deg
        )

    def place_of(self, node_id: str, *, at_s: float = 0.0) -> Vector:
        """Where the node ``node_id`` stands at ``at_s``, in the frame fixed to the Earth."""
        return self.world.satellites.ground_position_m(node_id, at_s)


#: What the engine reads for a node on the ground under one satellite: the ``Beam`` the geometry
#: says holds the node, what the node observes of the satellite, the power the channel gives a
#: transmission from the node to the satellite, and whether the channel says that leg stands.
Reading = tuple[Any, Any, float, bool]


def read(scene: Scene, node_id: str, satellite_id: str = "sat-1", *, at_s: float = 0.0) -> Reading:
    world = scene.world
    node, satellite = scene.interface_of(node_id), scene.interface_of(satellite_id)
    return (
        world.satellites.beam_of(satellite_id, node_id, at_s),
        world.satellites.observation_of(node_id, satellite_id, at_s),
        world.channel.synthetic_rx_power_dbm(node, satellite, at_s),
        world.channel.leg_is_up(RadioLeg(satellite, node), at_s),
    )


def service_layout() -> Any:
    """The beams of the scenes' satellites in their service band, as the constellation lays them
    out: 19 beams about the nadir."""
    return layout_of(_constellation(("shell-0", OVERHEAD_PHASE_DEG)), 550.0, band="S")


def target_of(scene: Scene, node_id: str) -> list[float]:
    """Where the node ``node_id`` stands, as a checkpoint writes it."""
    return [float(value) for value in scene.place_of(node_id)]


# ---------------------------------------------------------------------------
# Steering: what a beam target moves
# ---------------------------------------------------------------------------


def test_a_beam_target_moves_the_beams_so_that_the_central_beam_holds_the_target() -> None:
    """The park stands in the central beam of the satellite at its zenith. A terminal that sees the
    satellite at 60° of elevation is in sight of it and 27.4° off its nadir, outside every one of
    the nineteen beams: no beam holds it, it receives no power, and the channel lets no leg of it
    stand. A beam target set for the satellite at that terminal moves its beams as a whole: the
    terminal stands on the axis of the central beam, with the beam's greatest gain, receives
    power, and its leg stands. The park, which the beams have left, is held by none of them."""
    scene = Scene({"park": PARK, "near": NEAR})
    layout = service_layout()

    before = {node_id: read(scene, node_id) for node_id in ("park", "near")}

    assert before["park"][0] is not None and before["park"][0].index == 0
    near = before["near"]
    assert near[1].elevation_deg == pytest.approx(60.0, abs=1e-6)
    assert near[1].visible is True
    assert near[0] is None and near[1].beam is None and near[1].rx_power_dbm is None
    assert near[2:] == (float("-inf"), False)

    scene.steer(scene.place_of("near"))

    held = read(scene, "near")
    assert held[0] is not None and held[0].index == 0
    assert held[0].off_axis_deg < AIM_TOLERANCE_DEG
    assert held[0].gain_db == pytest.approx(layout.tx_max_gain_db, abs=AXIS_TOLERANCE_DB)
    assert held[1].beam == held[0]
    assert held[1].rx_power_dbm is not None and math.isfinite(held[1].rx_power_dbm)
    assert math.isfinite(held[2]) and held[3] is True
    left = read(scene, "park")
    assert left[0] is None and left[1].beam is None and left[1].rx_power_dbm is None
    assert left[2:] == (float("-inf"), False)
    # The beams that say where a grant goes and the beams that judge a packet are the same beams.
    assert held[0].index == held[1].beam.index


def test_a_target_beyond_the_greatest_angle_holds_the_central_beam_at_that_angle() -> None:
    """The target sees the satellite at 30° of elevation, 52.9° off its nadir. With the greatest
    angle left at its default of 30° the satellite holds its beams 30° off the nadir on the
    target's azimuth: the central beam then meets the ground where a second terminal stands, on
    its axis, while the target stands outside every beam. Given 60°, the central beam holds the
    target itself."""
    state = satellite_at(OVERHEAD_PHASE_DEG)
    held_place = _where_the_axis_meets_the_ground(
        steer_uv_toward(state, ground_position_m(*FAR), max_off_nadir_deg=DEFAULT_LIMIT_DEG), state
    )
    assert held_place is not None
    scene = Scene({"far": FAR, "held": held_place})
    satellite = scene.world.satellites.satellite_state("sat-1", 0.0)
    towards = _unit(scene.place_of("far") - satellite.position_m)
    assert _angle_deg(towards, -satellite_axes(satellite)[2]) == pytest.approx(52.8639, abs=1e-3)

    scene.steer(scene.place_of("far"))

    held = read(scene, "held")
    assert held[0] is not None and held[0].index == 0
    assert held[0].off_axis_deg < AIM_TOLERANCE_DEG
    far = read(scene, "far")
    assert far[0] is None and far[1].beam is None and far[3] is False

    scene.steer(scene.place_of("far"), max_off_nadir_deg=60.0)

    reached = read(scene, "far")
    assert reached[0] is not None and reached[0].index == 0
    assert reached[0].off_axis_deg < AIM_TOLERANCE_DEG
    assert reached[3] is True


def test_taking_a_beam_target_away_leaves_every_reading_as_it_was_to_the_bit() -> None:
    scene = Scene({"park": PARK, "near": NEAR})
    ids = ("park", "near")

    before = {node_id: read(scene, node_id) for node_id in ids}
    scene.steer(scene.place_of("near"))
    assert read(scene, "near")[3] is True

    scene.steer(None)

    assert {node_id: read(scene, node_id) for node_id in ids} == before
    assert scene.world.satellites.beam_target_of("sat-1") is None
    assert scene.world.satellites.export_beam_targets() == {}
    # Taking away a target a second time, or one that was never set, changes nothing.
    scene.steer(None)
    assert {node_id: read(scene, node_id) for node_id in ids} == before


def test_a_beam_target_belongs_to_its_own_satellite() -> None:
    """Two satellites stand 30° of phase apart. A target set for the first steers its beams in the
    geometry and in the channel alike, and nothing of the second changes."""
    scene = Scene({"near": NEAR, "beside": BESIDE}, phases=(OVERHEAD_PHASE_DEG, FAR_PHASE_DEG))
    pairs = (("near", "sat-1"), ("near", "sat-2"), ("beside", "sat-1"), ("beside", "sat-2"))

    before = {pair: read(scene, *pair) for pair in pairs}

    scene.steer(scene.place_of("near"))

    assert read(scene, "near", "sat-1")[3] is True
    # The other satellite is read as it was, by the geometry and by the channel alike.
    untouched = pairs[2:]
    assert {pair: read(scene, *pair) for pair in untouched} == {
        pair: before[pair] for pair in untouched
    }
    assert scene.world.satellites.beam_target_of("sat-2") is None


def test_the_channel_that_judges_packets_is_given_the_beam_target_and_its_greatest_angle() -> None:
    """The channel of the world reads the target with the greatest angle the caller named, as a
    ``NtnLinks`` of the test's own reads it when given the same by hand. The target is 27.4° off
    the nadir and the angle named is 27°, so the beams stop short of it: the terminal is served
    off the axis of the central beam, and the reading is not that of a channel steered the whole
    way. Taking the target away on the geometry takes it away from the channel too."""
    scene = Scene({"near": NEAR})
    world = scene.world
    node, satellite = scene.interface_of("near"), scene.interface_of("sat-1")
    target, short = scene.place_of("near"), 27.0
    by_hand = NtnLinks(world, NtnPropagation())
    whole_way = NtnLinks(world, NtnPropagation())

    def budget(links: NtnLinks) -> float:
        """The power the channel gives a transmission from the terminal, from what ``links`` reads:
        its power, the antennas' gains, the share of the band and the loss of the link."""
        return float(
            node.tx_power_dbm
            + world.gains(node, satellite, 0.0)[0]
            + in_band_db(node, satellite)
            - links.loss_db(node, satellite, 0.0, frequency_hz=node.center_freq_hz)
            + links.satellite_gain_db(node, satellite, 0.0, receiving=True)
        )

    assert read(scene, "near")[2:] == (float("-inf"), False)
    assert by_hand.serves(node, satellite, 0.0) is False

    scene.steer(target, max_off_nadir_deg=short)
    by_hand.set_beam_target("sat-1", target, max_off_nadir_deg=short)
    whole_way.set_beam_target("sat-1", target)

    steered = read(scene, "near")
    assert steered[3] is True
    assert steered[2] == pytest.approx(budget(by_hand), abs=1e-9)
    assert by_hand.serves(node, satellite, 0.0) is True
    assert budget(by_hand) != pytest.approx(budget(whole_way))
    assert 0.3 < steered[0].off_axis_deg < 0.5

    scene.steer(None)

    assert read(scene, "near")[2:] == (float("-inf"), False)


def test_two_worlds_read_a_steered_satellite_alike_however_its_targets_were_set_in_order() -> None:
    """A beam target is state and not a sequence of calls: two worlds built from one plan read a
    satellite alike to the bit, whatever order their targets were set in, and neither reads a clock
    or draws a number to place its beams."""
    first = Scene({"near": NEAR, "beside": BESIDE}, phases=(OVERHEAD_PHASE_DEG, FAR_PHASE_DEG))
    second = first.fresh()
    pairs = (("near", "sat-1"), ("beside", "sat-1"), ("near", "sat-2"), ("beside", "sat-2"))

    first.steer(first.place_of("near"))
    first.steer(first.place_of("beside"), "sat-2", max_off_nadir_deg=12.5)
    second.steer(second.place_of("beside"), "sat-2", max_off_nadir_deg=12.5)
    second.steer(second.place_of("near"))

    for at_s in (0.0, 0.25, 1.0):
        assert {pair: read(first, *pair, at_s=at_s) for pair in pairs} == {
            pair: read(second, *pair, at_s=at_s) for pair in pairs
        }
    assert read(first, "beside", "sat-2")[3] is True


def test_a_satellite_steered_far_keeps_the_numbers_of_its_beams_about_the_nadir() -> None:
    """A beam keeps its number when its satellite is steered, whatever beams the steering leaves
    out. A target seen at 15° of elevation is 62.8° off the nadir, and steering by 70° towards it
    carries beams on the far side to the rim of the UV plane, where no beam can be sent: the
    steered layout has fewer beams than the one about the nadir, and the beams after one left out
    would be numbered differently by their place in it. A grant, a count of ``Cell Handover`` s by
    beam and the timing of Release 17 name a beam by that number."""
    state = satellite_at(OVERHEAD_PHASE_DEG)
    layout = service_layout()
    centre = steer_uv_toward(state, ground_position_m(*LOW), max_off_nadir_deg=70.0)
    moved = steered_layout(layout, centre)
    assert moved.count < layout.count
    # A terminal where the axis of each steered beam that reaches the ground meets it.
    places = {"low": LOW}
    for row in moved.boresights:
        reached = _where_the_axis_meets_the_ground((float(row[0]), float(row[1])), state)
        if reached is not None:
            places[f"axis-{len(places)}"] = reached
    scene = Scene(places)
    axes = satellite_axes(state)

    scene.steer(ground_position_m(*LOW), max_off_nadir_deg=70.0)

    central = scene.world.satellites.beam_of("sat-1", "low", 0.0)
    assert central is not None and central.index == 0
    renamed = 0
    for node_id in places:
        held = scene.world.satellites.beam_of("sat-1", node_id, 0.0)
        if held is None:
            continue
        u, v = (
            float(value)
            for value in uv_coordinates(state.position_m, axes, scene.place_of(node_id))
        )
        # Where the place would stand among the beams if they had not been moved.
        unmoved = layout.beam_at(u - centre[0], v - centre[1])
        assert unmoved is not None, node_id
        assert held.index == unmoved.index, node_id
        by_place = moved.beam_at(u, v)
        assert by_place is not None, node_id
        renamed += by_place.index != held.index
    assert renamed > 0


def test_a_target_not_towards_the_nadir_is_refused_by_the_geometry_and_the_channel() -> None:
    """A beam target is read at each instant, and is taken when it is set whatever it is. A target
    that is not towards the nadir from the satellite — its own place, or one at or above the plane
    through it at right angles to its zenith — is refused with ``ValueError`` where a node that has
    the satellite above its horizon is read: by the geometry and by the channel, from the one
    function. A node with the satellite below its horizon is read as standing in no beam.

    A place on the ground is always towards the nadir from a satellite. The park lies beyond the
    horizon of the second satellite, and a beam target there is read: the geometry holds the beams
    towards it as far as the greatest angle allows, and the channel reads them as a ``NtnLinks``
    given the same target reads them."""
    scene = Scene({"park": PARK, "rim": _rim()}, phases=(OVERHEAD_PHASE_DEG, FAR_PHASE_DEG))
    world = scene.world
    satellite, rim = scene.interface_of("sat-2"), scene.interface_of("rim")
    assert world.satellites.observation_of("rim", "sat-2", 0.0).elevation_deg == pytest.approx(
        15.5, abs=0.5
    )
    state = world.satellites.satellite_state("sat-2", 0.0)

    for refused, message in (
        (state.position_m, "apart from the satellite"),
        (2.0 * state.position_m, "towards the nadir"),
    ):
        scene.steer(refused, "sat-2")
        with pytest.raises(ValueError, match=message):
            world.satellites.observation_of("rim", "sat-2", 0.0)
        with pytest.raises(ValueError, match=message):
            world.channel.leg_is_up(RadioLeg(satellite, rim), 0.0)
        below = world.satellites.observation_of("park", "sat-2", 0.0)
        assert below.elevation_deg < 0.0 and below.beam is None

    limit = 70.0
    scene.steer(scene.place_of("park"), "sat-2", max_off_nadir_deg=limit)

    towards = steered_layout(
        service_layout(),
        steer_uv_toward(state, scene.place_of("park"), max_off_nadir_deg=limit),
    )
    u, v = (
        float(value)
        for value in uv_coordinates(state.position_m, satellite_axes(state), scene.place_of("rim"))
    )
    expected = towards.beam_at(u, v)
    seen = world.satellites.observation_of("rim", "sat-2", 0.0)
    assert (seen.beam is not None) is (expected is not None)
    if seen.beam is not None and expected is not None:
        assert (seen.beam.off_axis_deg, seen.beam.gain_db) == (
            expected.off_axis_deg,
            expected.gain_db,
        )
    by_hand = NtnLinks(world, NtnPropagation())
    by_hand.set_beam_target("sat-2", scene.place_of("park"), max_off_nadir_deg=limit)
    assert world.channel.leg_is_up(RadioLeg(satellite, rim), 0.0) == by_hand.serves(
        rim, satellite, 0.0
    )


def _rim() -> tuple[float, float]:
    """A place 12° of arc from the sub-satellite point of the further satellite, towards the park:
    the satellite is seen there at about 15° of elevation, and the park is 30° of arc from the
    sub-satellite point."""
    return (SUB_POINT[0] + (PARK[0] - SUB_POINT[0]) * 12.0 / 30.0, PARK[1])


REFUSED_TARGETS: list[Any] = [
    (math.nan, 0.0, 0.0),
    (0.0, math.inf, 0.0),
    (0.0, 0.0, -math.inf),
    (True, 0.0, 0.0),
    (0.0, False, 0.0),
    (0.0, 0.0, np.bool_(True)),
    (0.0, 0.0),
    (1.0, 2.0, 3.0, 4.0),
    (1.0,),
    5.0,
    "park",
    [[1.0], [2.0], [3.0]],
    (1.0, 2.0, "3.0"),
    (1.0, 2.0, None),
    {"x": 1.0, "y": 2.0, "z": 3.0},
]

REFUSED_ANGLES: list[Any] = [
    -0.5,
    -1e-12,
    90.0,
    89.0001,
    179.0,
    math.nan,
    math.inf,
    True,
    False,
    "30",
    None,
    30 + 0j,
]


def _id(value: Any) -> str:
    return repr(value)


@pytest.mark.parametrize("target", REFUSED_TARGETS, ids=_id)
def test_a_beam_target_that_cannot_be_read_is_refused_and_changes_nothing(target: Any) -> None:
    scene = Scene({"near": NEAR})
    scene.steer(scene.place_of("near"))
    steered = read(scene, "near")
    assert steered[3] is True

    with pytest.raises(ValueError):
        scene.steer(target)

    assert read(scene, "near") == steered
    assert scene.world.satellites.beam_target_of("sat-1") == (
        tuple(target_of(scene, "near")),
        DEFAULT_LIMIT_DEG,
    )


@pytest.mark.parametrize("limit", REFUSED_ANGLES, ids=_id)
def test_a_greatest_angle_outside_zero_to_89_degrees_is_refused_and_changes_nothing(
    limit: Any,
) -> None:
    scene = Scene({"near": NEAR})
    scene.steer(scene.place_of("near"))
    steered = read(scene, "near")

    with pytest.raises(ValueError):
        scene.steer(scene.place_of("near"), max_off_nadir_deg=limit)

    assert read(scene, "near") == steered
    # The angle is read even where the target is taken away: the call is refused as a whole.
    with pytest.raises(ValueError):
        scene.steer(None, max_off_nadir_deg=limit)
    assert read(scene, "near") == steered


@pytest.mark.parametrize("limit", [0.0, 89.0], ids=_id)
def test_the_greatest_angle_takes_its_two_ends(limit: float) -> None:
    scene = Scene({"near": NEAR})

    scene.steer(scene.place_of("near"), max_off_nadir_deg=limit)

    assert scene.world.satellites.beam_target_of("sat-1") == (
        tuple(target_of(scene, "near")),
        limit,
    )


def test_an_unknown_satellite_is_refused_even_when_a_target_is_taken_away() -> None:
    scene = Scene({"near": NEAR})
    scene.steer(scene.place_of("near"))
    written = scene.world.satellites.export_beam_targets()

    with pytest.raises(ValueError, match="sat-9"):
        scene.steer(scene.place_of("near"), "sat-9")
    with pytest.raises(ValueError, match="sat-9"):
        scene.steer(None, "sat-9")
    with pytest.raises(ValueError, match="sat-9"):
        scene.world.satellites.beam_target_of("sat-9")

    assert (
        scene.world.satellites.export_beam_targets()
        == written
        == {"sat-1": {"max_off_nadir_deg": DEFAULT_LIMIT_DEG, "target_m": target_of(scene, "near")}}
    )


def test_a_beam_target_is_plain_sorted_data_that_reads_back_into_the_geometry_and_the_channel() -> (
    None
):
    scene = Scene({"near": NEAR, "beside": BESIDE}, phases=(OVERHEAD_PHASE_DEG, FAR_PHASE_DEG))
    world = scene.world
    pairs = (("near", "sat-1"), ("beside", "sat-1"), ("near", "sat-2"), ("beside", "sat-2"))
    assert world.satellites.export_beam_targets() == {}
    assert world.satellites.beam_target_of("sat-1") is None
    before = {pair: read(scene, *pair) for pair in pairs}

    scene.steer(scene.place_of("near"))
    scene.steer(scene.place_of("beside"), "sat-2", max_off_nadir_deg=12.5)
    written = world.satellites.export_beam_targets()

    assert list(written) == sorted(written) == ["sat-1", "sat-2"]
    assert written == {
        "sat-1": {"max_off_nadir_deg": DEFAULT_LIMIT_DEG, "target_m": target_of(scene, "near")},
        "sat-2": {"max_off_nadir_deg": 12.5, "target_m": target_of(scene, "beside")},
    }
    assert json.loads(json.dumps(written)) == written
    assert world.satellites.beam_target_of("sat-2") == (tuple(target_of(scene, "beside")), 12.5)
    steered = {pair: read(scene, *pair) for pair in pairs}
    assert steered["near", "sat-1"][3] is True and steered["beside", "sat-2"][3] is True
    assert steered["beside", "sat-2"] != before["beside", "sat-2"]

    # Read into another world built from the same plan, the table steers it as the first is.
    other = scene.fresh()
    assert other.world.satellites.export_beam_targets() == {}  # a target is its own world's

    other.world.satellites.import_beam_targets(written)

    assert other.world.satellites.export_beam_targets() == written
    assert {pair: read(other, *pair) for pair in pairs} == steered
    # Read a second time, the table changes nothing more.
    other.world.satellites.import_beam_targets(written)
    assert {pair: read(other, *pair) for pair in pairs} == steered
    # An empty table takes every target away.
    scene.world.satellites.import_beam_targets({})

    assert scene.world.satellites.export_beam_targets() == {}
    assert {pair: read(scene, *pair) for pair in pairs} == before


def test_a_beam_target_is_kept_apart_from_its_callers_own_vector() -> None:
    scene = Scene({"near": NEAR})
    other = scene.fresh()
    given = scene.place_of("near")
    scene.steer(given)
    stored = scene.world.satellites.beam_target_of("sat-1")

    assert stored is not None and stored == (tuple(target_of(scene, "near")), DEFAULT_LIMIT_DEG)
    given[:] = 0.0  # what the caller does afterwards with its own vector

    assert scene.world.satellites.beam_target_of("sat-1") == stored
    assert read(scene, "near")[3] is True
    assert other.world.satellites.export_beam_targets() == {}


UNSOUND_TABLES: list[Any] = [
    [],
    None,
    "sat-1",
    {"sat-9": {"max_off_nadir_deg": 30.0, "target_m": [1.0, 2.0, 3.0]}},
    {7: {"max_off_nadir_deg": 30.0, "target_m": [1.0, 2.0, 3.0]}},
    {"sat-1": None},
    {"sat-1": [1.0, 2.0, 3.0, 30.0]},
    {"sat-1": {"target_m": [1.0, 2.0, 3.0]}},
    {"sat-1": {"max_off_nadir_deg": 30.0}},
    {"sat-1": {"max_off_nadir_deg": 30.0, "target_m": [1.0, 2.0, 3.0], "tilt_deg": 0.0}},
    {"sat-1": {"max_off_nadir_deg": 30.0, "target_m": [1.0, 2.0, math.nan]}},
    {"sat-1": {"max_off_nadir_deg": 30.0, "target_m": [1.0, 2.0, math.inf]}},
    {"sat-1": {"max_off_nadir_deg": 30.0, "target_m": [True, 2.0, 3.0]}},
    {"sat-1": {"max_off_nadir_deg": 30.0, "target_m": [1.0, 2.0]}},
    {"sat-1": {"max_off_nadir_deg": 30.0, "target_m": "1,2,3"}},
    {"sat-1": {"max_off_nadir_deg": -1.0, "target_m": [1.0, 2.0, 3.0]}},
    {"sat-1": {"max_off_nadir_deg": 90.0, "target_m": [1.0, 2.0, 3.0]}},
    {"sat-1": {"max_off_nadir_deg": math.nan, "target_m": [1.0, 2.0, 3.0]}},
    {"sat-1": {"max_off_nadir_deg": True, "target_m": [1.0, 2.0, 3.0]}},
    {"sat-1": {"max_off_nadir_deg": "30", "target_m": [1.0, 2.0, 3.0]}},
]


@pytest.mark.parametrize("table", UNSOUND_TABLES, ids=_id)
def test_a_table_of_beam_targets_that_is_not_sound_is_refused_whole(table: Any) -> None:
    """Nothing of a table that is not sound is taken: with a sound entry beside an unsound one the
    sound one is not taken either, and the targets in force stay, in the geometry and in the
    channel alike."""
    scene = Scene({"near": NEAR})
    scene.steer(scene.place_of("near"))
    steered = read(scene, "near")
    sound = {"sat-1": {"max_off_nadir_deg": 5.0, "target_m": [1.0, 2.0, 3.0]}}

    with pytest.raises(SchemaValidationError):
        scene.world.satellites.import_beam_targets(table)
    with pytest.raises(SchemaValidationError):
        scene.world.satellites.import_beam_targets(
            {**sound, **table} if isinstance(table, dict) else table
        )

    assert scene.world.satellites.beam_target_of("sat-1") == (
        tuple(target_of(scene, "near")),
        DEFAULT_LIMIT_DEG,
    )
    assert read(scene, "near") == steered


# ---------------------------------------------------------------------------
# A checkpoint
# ---------------------------------------------------------------------------


def test_a_checkpoint_carries_the_beam_targets_into_a_resumed_world() -> None:
    """A run without a beam target writes the state it wrote before the targets were kept. With
    one, the state carries it as plain data, and a world built from the same plan and given that
    state holds the target and reads the satellite as the saved run does — the geometry and the
    channel alike — and goes on to the run's own measures."""
    scene = Scene({"park": PARK, "near": NEAR})
    assert "satellite_beam_targets" not in export_state(scene.world)
    scene.steer(scene.place_of("near"))
    scene.world.run_until(1.5)

    state = export_state(scene.world)

    assert state["format"] == STATE_FORMAT
    assert state["satellite_beam_targets"] == {
        "sat-1": {"max_off_nadir_deg": DEFAULT_LIMIT_DEG, "target_m": target_of(scene, "near")}
    }
    assert (
        json.loads(json.dumps(state["satellite_beam_targets"])) == state["satellite_beam_targets"]
    )
    resumed = scene.fresh()
    import_state(resumed.world, state, sim_time_s=1.5)
    assert resumed.world.now == 1.5
    assert (
        resumed.world.satellites.export_beam_targets()
        == scene.world.satellites.export_beam_targets()
    )

    scene.world.run_until(2.5)
    resumed.world.run_until(2.5)

    for at_s in (1.5, 1.7, 2.5):
        assert {
            pair: read(resumed, *pair, at_s=at_s) for pair in (("park", "sat-1"), ("near", "sat-1"))
        } == {
            pair: read(scene, *pair, at_s=at_s) for pair in (("park", "sat-1"), ("near", "sat-1"))
        }
    assert resumed.world.results().terminal_service == scene.world.results().terminal_service
    assert resumed.world.results().terminal_service[0].served_s == pytest.approx(2.5)


def test_a_checkpoint_whose_beam_targets_are_unsound_leaves_the_world_as_it_was() -> None:
    """A state is checked whole before its world is touched: one whose table of beam targets is
    not sound is refused, and the world keeps the run state and the targets it had."""
    scene = Scene({"near": NEAR})
    scene.steer(scene.place_of("near"))
    scene.world.run_until(0.5)
    sound = export_state(scene.world)
    fresh = scene.fresh()
    fresh.steer(fresh.place_of("near"), max_off_nadir_deg=8.0)
    fresh.world.run_until(0.5)
    before = export_state(fresh.world)
    steered = read(fresh, "near", at_s=0.5)

    for table in UNSOUND_TABLES:
        with pytest.raises(SchemaValidationError):
            import_state(fresh.world, {**sound, "satellite_beam_targets": table}, sim_time_s=0.5)
        assert export_state(fresh.world) == before
        assert read(fresh, "near", at_s=0.5) == steered

    import_state(fresh.world, sound, sim_time_s=0.5)

    assert fresh.world.satellites.export_beam_targets() == sound["satellite_beam_targets"]
    assert fresh.world.satellites.beam_target_of("sat-1") == (
        tuple(target_of(fresh, "near")),
        DEFAULT_LIMIT_DEG,
    )
    assert read(fresh, "near", at_s=0.5)[3] is True


def test_a_checkpoint_written_before_beam_targets_were_kept_resumes_with_none() -> None:
    scene = Scene({"park": PARK, "near": NEAR})
    plain = scene.fresh()
    scene.steer(scene.place_of("near"))
    scene.world.run_until(0.5)
    plain.world.run_until(0.5)
    legacy = {
        name: value
        for name, value in export_state(scene.world).items()
        if name != "satellite_beam_targets"
    }

    resumed = scene.fresh()
    import_state(resumed.world, legacy, sim_time_s=0.5)

    assert resumed.world.now == 0.5
    assert resumed.world.satellites.export_beam_targets() == {}
    assert read(resumed, "near", at_s=0.5) == read(plain, "near", at_s=0.5)


def test_a_staged_checkpoint_that_carries_beam_targets_resumes_a_run_that_is_served(
    tmp_path: Any,
) -> None:
    """A checkpoint taken at the start of a run, carrying the beam targets a world of the same
    plan holds, resumes into an engine that serves a terminal no beam about the nadir reaches for
    the whole of the run. The same checkpoint without them resumes into a run where the terminal
    is never served."""
    scene = Scene({"near": NEAR})
    adapter = ReferenceDiscreteEventAdapter()
    adapter.prepare(scene.plan, {}, scene.seed)
    path = tmp_path / "start.json"
    adapter.save_checkpoint(path)
    document = json.loads(path.read_text(encoding="utf-8"))
    assert "satellite_beam_targets" not in document["state"]
    scene.steer(scene.place_of("near"))
    document["state"]["satellite_beam_targets"] = scene.world.satellites.export_beam_targets()
    steered_path = tmp_path / "steered.json"
    steered_path.write_text(json.dumps(document), encoding="utf-8")

    def resumed(from_path: Any) -> list[Any]:
        engine = ReferenceDiscreteEventAdapter()
        engine.load_checkpoint(from_path, hashlib.sha256(from_path.read_bytes()).hexdigest())
        engine.prepare(scene.plan, {}, scene.seed)
        engine.step_until(2.0)
        return list(engine.collect_results().terminal_service)

    plain, steered = resumed(path), resumed(steered_path)
    assert [record.node_id for record in plain] == ["near"]
    assert plain[0].served_s == 0.0 and plain[0].service_share == 0.0
    assert steered[0].served_s == pytest.approx(2.0)
    assert steered[0].service_share == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# The three opt-in primitives of the M4 pure modules
# ---------------------------------------------------------------------------

OPT_IN = (EW_PROFILE_PRIMITIVE, TERRAIN_DEM_PRIMITIVE, NTN_RAIN_PRIMITIVE)


def test_the_opt_in_primitives_are_declared_as_closed_schemas_asking_for_what_they_read() -> None:
    manifest = reference_capability_manifest()
    declared = {item.primitive_id: item for item in manifest.primitives}

    assert declared[EW_PROFILE_PRIMITIVE].category is PrimitiveCategory.JAMMER
    assert declared[TERRAIN_DEM_PRIMITIVE].category is PrimitiveCategory.CHANNEL
    assert declared[NTN_RAIN_PRIMITIVE].category is PrimitiveCategory.CHANNEL
    assert {declared[name].version for name in OPT_IN} == {"1.0.0"}
    schemas = {name: declared[name].params_json_schema for name in OPT_IN}
    for name, schema in schemas.items():
        assert schema["type"] == "object" and schema["additionalProperties"] is False, name
        with pytest.raises(SchemaValidationError, match="failed JSON Schema validation"):
            validate_against_schema({"__unknown__": 1}, schema, subject=name)
    # The rain takes no parameter: the clear sky.
    validate_against_schema({}, schemas[NTN_RAIN_PRIMITIVE], subject="rain")
    # A digital elevation model is nothing without its grid, and an electronic-warfare profile
    # nothing without the kind of jammer it is and what that kind reads.
    for name in (TERRAIN_DEM_PRIMITIVE, EW_PROFILE_PRIMITIVE):
        with pytest.raises(SchemaValidationError, match="failed JSON Schema validation"):
            validate_against_schema({}, schemas[name], subject=name)
    grid = {"elevations_m": [[0.0, 8.0], [3.0, 0.0]], "origin_xy_m": [0.0, 0.0], "step_m": 10.0}
    validate_against_schema({"dem": grid}, schemas[TERRAIN_DEM_PRIMITIVE], subject="terrain")
    with pytest.raises(SchemaValidationError):
        validate_against_schema(
            {"dem": {**grid, "step_m": 0.0}}, schemas[TERRAIN_DEM_PRIMITIVE], subject="terrain"
        )
    sweep = {"band_low_hz": 2.0e9, "band_high_hz": 2.1e9, "sweep_period_s": 1e-3}
    sound_profiles: list[dict[str, Any]] = [
        {"profile": "sweep", **sweep},
        {"profile": "reactive", "dwell_s": 1e-3},
        {"profile": "follower", "jam_bandwidth_hz": 1e6},
    ]
    for sound in sound_profiles:
        validate_against_schema(sound, schemas[EW_PROFILE_PRIMITIVE], subject="profile")
    unsound_profiles: list[dict[str, Any]] = [
        sweep,  # no kind of jammer is named
        {"profile": "sweep", "band_low_hz": 2.0e9, "band_high_hz": 2.1e9},  # no period to sweep in
        {"dwell_s": 1e-3},  # no kind of jammer is named
        {"profile": "reactive"},  # no dwell
        {"profile": "follower"},  # no bandwidth
        {"profile": "barrage", **sweep},
        {"profile": "sweep", **sweep, "sweep_bandwidth_hz": 0.0},
    ]
    for unsound in unsound_profiles:
        with pytest.raises(SchemaValidationError):
            validate_against_schema(unsound, schemas[EW_PROFILE_PRIMITIVE], subject="profile")


def test_the_opt_in_primitives_build_frozen_parameters_that_read_their_pure_modules() -> None:
    clear = build_ntn_rain(_model(NTN_RAIN_PRIMITIVE))
    assert clear == NtnRainParams()
    assert (clear.rain_rate_mm_h, clear.rain_height_km, clear.station_height_km) == (0.0, 3.0, 0.0)
    assert clear.polarization_tilt_deg == 45.0
    assert clear.attenuation_db(20.0, 30.0) == RainAttenuationResult(0.0, 0.0, 0.0)
    wet = build_ntn_rain(_model(NTN_RAIN_PRIMITIVE, rain_rate_mm_h=30.0))
    assert wet.attenuation_db(20.0, 30.0) == rain_attenuation_db(20.0, 30.0, 30.0)
    assert wet.attenuation_db(20.0, 30.0).attenuation_db > 1.0
    tilted = build_ntn_rain(
        _model(
            NTN_RAIN_PRIMITIVE,
            rain_rate_mm_h=30.0,
            rain_height_km=5.0,
            station_height_km=1.0,
            polarization_tilt_deg=90.0,
        )
    )
    assert tilted.attenuation_db(20.0, 45.0) == rain_attenuation_db(
        20.0, 30.0, 45.0, rain_height_km=5.0, station_height_km=1.0, polarization_tilt_deg=90.0
    )
    assert tilted.attenuation_db(20.0, 45.0) != wet.attenuation_db(20.0, 45.0)

    grid = {"elevations_m": [[0.0, 0.0, 0.0]] * 3, "origin_xy_m": [0.0, 0.0], "step_m": 10.0}
    flat = build_terrain_dem(_model(TERRAIN_DEM_PRIMITIVE, dem=grid))
    assert flat.grid == DemGrid(np.zeros((3, 3)), (0.0, 0.0), 10.0)
    assert flat.k_factor == pytest.approx(4.0 / 3.0) and flat.num_samples == 64
    open_sight = flat.los_loss((5.0, 5.0, 10.0), (15.0, 5.0, 10.0), 2.0e9)
    assert open_sight.is_los is True and open_sight.diffraction_loss_db == 0.0
    ridge = {"elevations_m": [[0.0, 50.0, 0.0]], "origin_xy_m": [0.0, 0.0], "step_m": 10.0}
    ridged = build_terrain_dem(
        _model(TERRAIN_DEM_PRIMITIVE, dem=ridge, k_factor=1.0, num_samples=8)
    )
    assert ridged.k_factor == 1.0 and ridged.num_samples == 8
    blocked = ridged.los_loss((0.0, 0.0, 10.0), (20.0, 0.0, 10.0), 2.0e9)
    assert blocked.is_los is False
    assert blocked.max_obstruction_m == pytest.approx(40.0, abs=1e-3)
    assert blocked.diffraction_loss_db > 6.0

    band = (2.0e9, 2.1e9)
    whole = build_ew_profile(
        _model(
            EW_PROFILE_PRIMITIVE,
            profile="sweep",
            band_low_hz=band[0],
            band_high_hz=band[1],
            sweep_period_s=1e-3,
        )
    )
    assert whole.profile == "sweep" and whole.reaction_delay_s == 0.0
    assert whole.band_at(0.0) == band  # a window as wide as the band fills it and does not move
    narrow = build_ew_profile(
        _model(
            EW_PROFILE_PRIMITIVE,
            profile="sweep",
            band_low_hz=band[0],
            band_high_hz=band[1],
            sweep_bandwidth_hz=1.0e7,
            sweep_period_s=1e-3,
        )
    )
    bottom = narrow.band_at(0.0)
    assert band[0] < bottom[0] < bottom[1] < band[1]
    assert bottom[1] - bottom[0] == pytest.approx(1.0e7)
    assert narrow.band_at(1e-3) == bottom  # the sweep returns to the bottom once per period
    quarter = narrow.band_at(2.5e-4)
    assert bottom[0] < quarter[0] < quarter[1] < band[1]
    assert quarter[1] - quarter[0] == pytest.approx(1.0e7)
    reactive = build_ew_profile(
        _model(
            EW_PROFILE_PRIMITIVE,
            profile="reactive",
            reaction_delay_s=1.0e-3,
            dwell_s=2.0e-3,
        )
    )
    assert reactive.active_at(1.5e-3, signal_detected_at_s=0.0) is True
    assert reactive.active_at(3.0e-3, signal_detected_at_s=0.0) is False
    assert reactive.active_at(0.5e-3, signal_detected_at_s=0.0) is False
    follower = build_ew_profile(
        _model(
            EW_PROFILE_PRIMITIVE,
            profile="follower",
            jam_bandwidth_hz=2.0e6,
            tracking_error_hz=1.0e5,
        )
    )
    assert follower.band_about(2.05e9) == pytest.approx((2.0491e9, 2.0511e9))
    # What is read for one kind of jammer is refused for another.
    with pytest.raises(ValueError, match="sweep"):
        reactive.band_at(0.0)
    with pytest.raises(ValueError, match="reactive"):
        whole.active_at(0.0, signal_detected_at_s=0.0)

    for params, name in (
        (wet, "rain_rate_mm_h"),
        (ridged, "k_factor"),
        (narrow, "sweep_period_s"),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(params, name, 1.0)


def test_the_opt_in_primitives_refuse_what_their_pure_modules_cannot_read() -> None:
    unsound_rain: list[dict[str, Any]] = [
        {"rain_rate_mm_h": -1.0},
        {"rain_rate_mm_h": 501.0},
        {"rain_height_km": -1.0},
        {"station_height_km": -0.5},
        {"polarization_tilt_deg": math.nan},
        {"rain_rate_mm_h": True},
        {"rain_rate_mm_h": "30"},
    ]
    for unsound in unsound_rain:
        with pytest.raises(SchemaValidationError) as refused:
            build_ntn_rain(_model(NTN_RAIN_PRIMITIVE, **unsound))
        assert next(iter(unsound)) in str(refused.value)
    grid = {"elevations_m": [[0.0]], "origin_xy_m": [0.0, 0.0], "step_m": 10.0}
    unsound_terrain: list[dict[str, Any]] = [
        {},
        {"dem": "flat"},
        {"dem": {**grid, "elevations_m": [[0.0, 1.0], [0.0]]}},
        {"dem": {**grid, "elevations_m": [[math.nan]]}},
        {"dem": {**grid, "step_m": 0.0}},
        {"dem": {**grid, "step_m": -1.0}},
        {"dem": {**grid, "origin_xy_m": [0.0]}},
        {"dem": {**grid, "tilt_deg": 1.0}},
        {"dem": grid, "k_factor": 0.0},
        {"dem": grid, "k_factor": math.inf},
        {"dem": grid, "num_samples": 1},
        {"dem": grid, "num_samples": 64.0},
        {"dem": grid, "num_samples": True},
    ]
    for unsound in unsound_terrain:
        with pytest.raises(SchemaValidationError):
            build_terrain_dem(_model(TERRAIN_DEM_PRIMITIVE, **unsound))
    sweep = {"band_low_hz": 2.0e9, "band_high_hz": 2.1e9, "sweep_period_s": 1e-3}
    unsound_profile: list[dict[str, Any]] = [
        {"profile": "barrage", **sweep},
        sweep,  # no kind of jammer is named
        {"profile": 1, **sweep},
        {**sweep, "band_high_hz": 2.0e9},
        {**sweep, "band_low_hz": -1.0},
        {**sweep, "sweep_bandwidth_hz": 2.0e8},
        {**sweep, "sweep_bandwidth_hz": 0.0},
        {**sweep, "sweep_period_s": math.inf},
        {"profile": "reactive", "dwell_s": 0.0},
        {"profile": "reactive", "dwell_s": -1.0e-3},
        {"profile": "reactive", "dwell_s": 1.0e-3, "reaction_delay_s": -1.0},
        {"profile": "follower", "jam_bandwidth_hz": 0.0},
        {"profile": "follower", "jam_bandwidth_hz": 1.0e6, "tracking_error_hz": math.nan},
    ]
    for unsound in unsound_profile:
        with pytest.raises(SchemaValidationError):
            build_ew_profile(_model(EW_PROFILE_PRIMITIVE, **unsound))


def test_a_model_slot_that_names_an_opt_in_primitive_where_it_is_not_read_is_refused() -> None:
    """M5 wires the three M4 opt-in primitives directly into ``build_propagation`` and
    ``build_waveform`` while still refusing unknown primitive versions (e.g. 1.1.0)."""
    assert isinstance(build_propagation(_model(NTN_RAIN_PRIMITIVE)), NtnRainParams)
    grid = {"elevations_m": [[0.0, 0.0], [0.0, 0.0]], "origin_xy_m": [0.0, 0.0], "step_m": 10.0}
    assert isinstance(build_propagation(_model(TERRAIN_DEM_PRIMITIVE, dem=grid)), TerrainDemParams)
    assert isinstance(
        build_waveform(_model(EW_PROFILE_PRIMITIVE, profile="reactive", dwell_s=0.01)),
        EwProfileParams,
    )
    for name, builder in (
        (NTN_RAIN_PRIMITIVE, build_propagation),
        (TERRAIN_DEM_PRIMITIVE, build_propagation),
        (EW_PROFILE_PRIMITIVE, build_waveform),
    ):
        with pytest.raises(CapabilityMismatchError):
            builder(ModelSpecRef(type=name, version="1.1.0", params={}))


def test_nothing_that_was_there_changed_when_the_opt_in_primitives_were_added() -> None:
    """The opt-in primitives change nothing that was there: the channel of TR 38.811 and the
    waveforms are built as before, and the adapter names the version it named."""
    from wsim.engine_ref.capability import ADAPTER_VERSION

    assert build_propagation(_model("prop.ntn_38_811.v1")) == NtnPropagation()
    assert ADAPTER_VERSION == "1.3.0"
