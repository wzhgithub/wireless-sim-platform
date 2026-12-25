"""滨江科创园 — the Binjiang science park: a district of 312 buildings with five rooftop base
stations and 200 terminals.

The park is laid out as a grid of building lots with a road between every row and every
column, a river along its southern edge, and trees along the roads. Five base stations stand
on the roofs of five of the buildings. Of the 200 terminals, 144 walk closed loops around
the blocks, 32 drive the ring avenues and 24 are fixed cameras at street corners; each sends
its traffic to the base station nearest it.

The vehicles drive in a straight line for the whole run, along the avenue each of them starts
on. The loops the pedestrians walk, and the rings the vehicles drive once the engine can
follow waypoints, are kept in the venue's routes and named in each node's ``metadata``.
"""

from __future__ import annotations

from collections.abc import Mapping

from presets_examples.venues._common import (
    Band,
    Position,
    along,
    base_station_radio,
    building,
    flow,
    link,
    nearest,
    node,
    path_length,
    profile,
    radio,
    ring,
    route,
    scenario,
    scenery,
    snap,
    straight_line,
)
from wsim.contracts import (
    BindingMap,
    HeterogeneousNodeSpec,
    LogicalLinkSpec,
    NodeProfile,
    NodeRole,
    ScenarioSpec,
    TimelineAction,
    TrafficFlowSpec,
    TwinSceneBundle,
    TwinVenue,
    TwinVenueRef,
    VenueCoordinateSystem,
    VenueKind,
    VenueObstacle,
    VenueRoute,
    VenueSceneryItem,
    sha256_canonical,
)
from wsim.store import SeededRng

VENUE_ID = "campus-binjiang"
VENUE_NAME = "滨江科创园"
VENUE_VERSION = "1.0.0"
SCENARIO_ID = VENUE_ID
BUNDLE_ID = "campus-binjiang"
SEED = 42

#: Every built-in scene runs a minute, which is six hundred statistics windows of 100 ms.
DURATION_S = 60.0

BOUNDS_M: tuple[float, float, float, float, float, float] = (0.0, 1000.0, 0.0, 600.0, 0.0, 120.0)

#: The district: rows and columns of building lots, and so the number of its buildings.
ROWS = 12
COLUMNS = 26
BUILDING_COUNT = ROWS * COLUMNS

BASE_STATION_COUNT = 5
PEDESTRIAN_COUNT = 144
VEHICLE_COUNT = 32
CAMERA_COUNT = 24
TERMINAL_COUNT = PEDESTRIAN_COUNT + VEHICLE_COUNT + CAMERA_COUNT

#: Band n78, as one 20 MHz block of it. The access frame gives a transmit slot to every Radio
#: Interface of the park and leaves room for a few more, so no two of them share a slot.
ACCESS_BAND: Band = (3.5e9, 20e6)
ACCESS_TDMA: Mapping[str, float] = {"frame_duration_s": 0.2, "slots_per_frame": 256}

#: How a terminal reports: in the most robust modulation, which alone carries a pedestrian
#: or a camera at the edge of a cell cleanly, and in packets short enough to leave the air
#: within the transmit slot. A packet is on the air for 0.192 ms and then for its bytes at
#: the modulation's rate, and a slot of the access frame is 0.78 ms.
UPLINK_MCS = 0
UPLINK_PACKET_BYTES = 64

WALK_SPEED_MPS = 1.3
#: 30 km/h, the park's speed limit.
DRIVE_SPEED_MPS = snap(30.0 / 3.6, 3)

_SUBNET = "bj-air"

#: The lots whose roofs carry the base stations: four towards the corners and one at the centre.
BASE_STATION_LOTS: tuple[tuple[int, int], ...] = ((6, 2), (19, 2), (13, 6), (6, 9), (19, 9))
_MAST_HEIGHT_M = 4.0

#: The south-west lot of each block a pedestrian loop goes around: a loop encloses nine lots.
_PEDESTRIAN_LOOP_ANCHORS: tuple[tuple[int, int], ...] = (
    (1, 0),
    (10, 0),
    (20, 0),
    (1, 7),
    (10, 7),
    (20, 7),
)
_PEDESTRIANS_PER_LOOP = PEDESTRIAN_COUNT // len(_PEDESTRIAN_LOOP_ANCHORS)

#: The street crossings the fixed cameras stand at, as ``(column, row)`` of the crossing.
_CAMERA_CROSSINGS: tuple[tuple[int, int], ...] = (
    (4, 1),
    (9, 1),
    (14, 1),
    (19, 1),
    (4, 4),
    (9, 4),
    (14, 4),
    (19, 4),
    (4, 7),
    (9, 7),
    (14, 7),
    (19, 7),
    (4, 10),
    (9, 10),
    (14, 10),
    (19, 10),
    (6, 2),
    (16, 2),
    (6, 5),
    (16, 5),
    (6, 8),
    (16, 8),
    (6, 11),
    (16, 11),
)
_CAMERA_HEIGHT_M = 6.0

#: Where the vehicles start on their avenue: the ring avenue they belong to, which way they
#: drive, the x they start from, the step between two of them, and the lane they drive in.
_DRIVES: tuple[tuple[str, str, float, float, float], ...] = (
    ("vehicle-ring-inner", "east", 238.0, 8.0, 182.5),
    ("vehicle-ring-inner", "west", 706.0, -8.0, 441.5),
    ("vehicle-ring-outer", "east", 58.0, 60.0, 94.5),
    ("vehicle-ring-outer", "west", 958.0, -60.0, 573.5),
)
_VEHICLES_PER_AVENUE = VEHICLE_COUNT // len(_DRIVES)


def road_x(column: int) -> float:
    """Where the road between two columns of lots runs, as its x coordinate."""
    return 22.0 + 36.0 * column


def road_y(row: int) -> float:
    """Where the road between two rows of lots runs, as its y coordinate."""
    return 48.0 + 44.0 * row


def lot_centre(column: int, row: int) -> tuple[float, float]:
    """Where the building of one lot stands."""
    return 40.0 + 36.0 * column, 70.0 + 44.0 * row


#: The ring avenues, as the rectangle of streets each runs along.
_INNER_RING: tuple[Position, ...] = ring(road_x(6), road_y(3), road_x(19), road_y(9), 0.5)
_OUTER_RING: tuple[Position, ...] = ring(road_x(1), road_y(1), road_x(26), road_y(12), 0.5)


# -- the venue ------------------------------------------------------------------


def park_buildings() -> tuple[VenueObstacle, ...]:
    """The 312 buildings of the district, each with a height and an attenuation of its own.

    Both are drawn from the venue's seeded streams, building by building in the order the lots
    are numbered, so a building keeps its height whatever else is built after it.
    """
    heights = SeededRng(SEED, f"venue/{VENUE_ID}/height")
    walls = SeededRng(SEED, f"venue/{VENUE_ID}/walls")
    buildings: list[VenueObstacle] = []
    for row in range(ROWS):
        for column in range(COLUMNS):
            x, y = lot_centre(column, row)
            buildings.append(
                building(
                    f"b-{row:02d}-{column:02d}",
                    f"{row + 1:02d} 区 {column + 1:02d} 号楼",
                    x,
                    y,
                    24.0,
                    30.0,
                    snap(heights.uniform(15.0, 60.0), 1),
                    attenuation_db=snap(walls.uniform(10.0, 18.0), 1),
                )
            )
    return tuple(buildings)


def base_station_positions() -> dict[str, Position]:
    """Where each base station stands: on a mast on the roof of its building."""
    roofs = {obstacle.obstacle_id: obstacle for obstacle in park_buildings()}
    stations: dict[str, Position] = {}
    for index, (column, row) in enumerate(BASE_STATION_LOTS):
        roof = roofs[f"b-{row:02d}-{column:02d}"]
        x, y, centre_z = roof.position_m
        stations[f"bs-{index}"] = (x, y, centre_z + roof.size_m[2] / 2.0 + _MAST_HEIGHT_M)
    return stations


def pedestrian_loops() -> dict[str, tuple[Position, ...]]:
    """The six closed loops the pedestrians walk, one just inside the streets around a block."""
    loops: dict[str, tuple[Position, ...]] = {}
    for index, (column, row) in enumerate(_PEDESTRIAN_LOOP_ANCHORS):
        corners = ring(road_x(column), road_y(row), road_x(column + 3), road_y(row + 3), 1.5)
        loops[f"ped-loop-{index}"] = tuple((x + 3.0, y + 3.0, z) for x, y, z in corners)
    return loops


def venue_routes() -> tuple[VenueRoute, ...]:
    """The park's routes: the six pedestrian loops and the two ring avenues, all closed."""
    loops = [
        route(
            route_id, f"步行环线 {index + 1}", corners, closed_loop=True, speed_mps=WALK_SPEED_MPS
        )
        for index, (route_id, corners) in enumerate(pedestrian_loops().items())
    ]
    avenues = (
        route(
            "vehicle-ring-inner",
            "内环大道",
            _INNER_RING,
            closed_loop=True,
            speed_mps=DRIVE_SPEED_MPS,
        ),
        route(
            "vehicle-ring-outer",
            "外环大道",
            _OUTER_RING,
            closed_loop=True,
            speed_mps=DRIVE_SPEED_MPS,
        ),
    )
    return (*loops, *avenues)


def _streets() -> tuple[VenueSceneryItem, ...]:
    """Every street of the grid, the four that make up the inner ring avenue being the widest."""
    east_west = []
    for row in range(ROWS + 1):
        avenue = road_y(row) in (road_y(3), road_y(9))
        east_west.append(
            scenery(
                f"road-e-w-{row:02d}",
                "road",
                position=(500.0, road_y(row), 0.0),
                size=(964.0, 14.0 if avenue else 8.0, 0.0),
                attributes={"lanes": "4" if avenue else "2", "speed_kmh": "30"},
            )
        )
    north_south = [
        scenery(
            f"road-n-s-{column:02d}",
            "road",
            position=(road_x(column), 312.0, 0.0),
            size=(14.0 if column in (6, 19) else 8.0, 528.0, 0.0),
            attributes={"lanes": "4" if column in (6, 19) else "2", "speed_kmh": "30"},
        )
        for column in range(COLUMNS + 1)
    ]
    return (*east_west, *north_south)


def _medians() -> tuple[VenueSceneryItem, ...]:
    strips = (
        ((472.0, road_y(3), 0.0), (468.0, 2.0, 0.0)),
        ((472.0, road_y(9), 0.0), (468.0, 2.0, 0.0)),
        ((road_x(6), 312.0, 0.0), (2.0, 264.0, 0.0)),
        ((road_x(19), 312.0, 0.0), (2.0, 264.0, 0.0)),
    )
    return tuple(
        scenery(f"median-{index}", "green", "内环大道中隔带", position=centre, size=size)
        for index, (centre, size) in enumerate(strips)
    )


def _trees() -> tuple[VenueSceneryItem, ...]:
    """Trees along every other street, and willows along the river."""
    roadside = [(row, 60.0 + 72.0 * step) for row in range(0, ROWS + 1, 2) for step in range(13)]
    riverside = [(0, 36.0 * step) for step in range(1, 15)]
    placed = [(x, road_y(row) - 6.5, 8.0) for row, x in roadside] + [
        (x, 40.0, 7.0) for _, x in riverside
    ]
    return tuple(
        scenery(
            f"tree-{index:03d}",
            "tree",
            "滨江柳树" if index >= len(roadside) else "行道树",
            position=(x, y, 0.0),
            size=(6.0, 6.0, height),
        )
        for index, (x, y, height) in enumerate(placed)
    )


def _scenery() -> tuple[VenueSceneryItem, ...]:
    river = scenery(
        "river",
        "river",
        "滨江",
        points=(
            (0.0, 26.0),
            (180.0, 24.0),
            (330.0, 34.0),
            (520.0, 32.0),
            (700.0, 22.0),
            (1000.0, 28.0),
        ),
        attributes={"width_m": "14"},
    )
    gates = (
        scenery("label-south-gate", "label", "滨江科创园南门", position=(500.0, 6.0, 0.0)),
        scenery("label-north-gate", "label", "滨江科创园北门", position=(500.0, 592.0, 0.0)),
    )
    return (*_streets(), *_medians(), river, *_trees(), *gates)


def build_campus_binjiang_venue() -> TwinVenue:
    """The Binjiang science park: 312 buildings, its streets, river and trees, and its routes."""
    return TwinVenue(
        venue_id=VENUE_ID,
        version=VENUE_VERSION,
        name=VENUE_NAME,
        kind=VenueKind.CAMPUS_3D,
        seed=SEED,
        description="A district of 312 buildings on a grid of streets, with a river along its"
        " south edge and five rooftop base stations.",
        bounds_m=BOUNDS_M,
        coordinate_system=VenueCoordinateSystem(
            origin_note="The park's south-west corner is (0, 0); x runs east and y runs north."
        ),
        obstacles=park_buildings(),
        scenery=_scenery(),
        routes=venue_routes(),
    )


# -- the network ----------------------------------------------------------------


def binjiang_profiles() -> dict[str, NodeProfile]:
    """The park's ``Node Profile``s: a base station, a pedestrian, a camera, and a vehicle for
    each direction of the avenues."""
    terminal = radio("rf0", ACCESS_BAND, tx_power_dbm=23.0, mac_params=ACCESS_TDMA)
    driven = radio("rf0", ACCESS_BAND, tx_power_dbm=23.0, mac_params=ACCESS_TDMA)
    return {
        "bj-base-station": profile(
            "bj-base-station",
            NodeRole.GATEWAY,
            base_station_radio("rf0", ACCESS_BAND, tx_power_dbm=30.0, **ACCESS_TDMA),
        ),
        "bj-pedestrian": profile("bj-pedestrian", NodeRole.TERMINAL, terminal),
        "bj-camera": profile("bj-camera", NodeRole.TERMINAL, terminal),
        "bj-vehicle-east": profile(
            "bj-vehicle-east",
            NodeRole.TERMINAL,
            driven,
            mobility=straight_line((DRIVE_SPEED_MPS, 0.0, 0.0)),
        ),
        "bj-vehicle-west": profile(
            "bj-vehicle-west",
            NodeRole.TERMINAL,
            driven,
            mobility=straight_line((-DRIVE_SPEED_MPS, 0.0, 0.0)),
        ),
    }


def park_terminals() -> tuple[HeterogeneousNodeSpec, ...]:
    """The park's 200 terminals, where each of them stands when the run begins."""
    terminals: list[HeterogeneousNodeSpec] = []

    for loop_index, (loop_id, corners) in enumerate(pedestrian_loops().items()):
        perimeter = path_length(corners, closed=True)
        for index in range(_PEDESTRIANS_PER_LOOP):
            distance = perimeter * index / _PEDESTRIANS_PER_LOOP
            terminals.append(
                node(
                    f"ped-{loop_index * _PEDESTRIANS_PER_LOOP + index:03d}",
                    "bj-pedestrian",
                    along(corners, distance, closed=True),
                    _SUBNET,
                    metadata={
                        "terminal_type": "pedestrian",
                        "route_id": loop_id,
                        "speed_mps": str(WALK_SPEED_MPS),
                    },
                )
            )
    for avenue_index, (ring_id, direction, start_x, step_x, lane_y) in enumerate(_DRIVES):
        for index in range(_VEHICLES_PER_AVENUE):
            terminals.append(
                node(
                    f"veh-{avenue_index * _VEHICLES_PER_AVENUE + index:02d}",
                    f"bj-vehicle-{direction}",
                    (start_x + step_x * index, lane_y, 0.5),
                    _SUBNET,
                    metadata={
                        "terminal_type": "vehicle",
                        "route_id": ring_id,
                        "direction": direction,
                        "speed_mps": str(DRIVE_SPEED_MPS),
                    },
                )
            )
    for index, (column, row) in enumerate(_CAMERA_CROSSINGS):
        terminals.append(
            node(
                f"cam-{index:02d}",
                "bj-camera",
                (road_x(column), road_y(row), _CAMERA_HEIGHT_M),
                _SUBNET,
                metadata={"terminal_type": "fixed_camera"},
            )
        )
    return tuple(terminals)


def _serving_station(
    terminal: HeterogeneousNodeSpec,
    spec_profiles: Mapping[str, NodeProfile],
    stations: Mapping[str, Position],
) -> str:
    """The base station nearest to a terminal: to where it stands, or, for one that drives, to
    the middle of the road it covers during the run."""
    x, y, z = terminal.position_m
    mobility = spec_profiles[terminal.profile_id].mobility
    if mobility.type == "mob.linear.v1":
        half_run = DURATION_S / 2.0
        vx, vy, _ = mobility.params["velocity_mps"]
        x, y = x + vx * half_run, y + vy * half_run
    return nearest((x, y, z), stations)


def _traffic_of(terminal: HeterogeneousNodeSpec, station_id: str) -> TrafficFlowSpec:
    kind = terminal.metadata["terminal_type"]
    rate_pps, arrives_at_random = {
        "pedestrian": (1.0, True),
        "vehicle": (3.0, True),
        "fixed_camera": (4.0, False),
    }[kind]
    return flow(
        f"{terminal.node_id}-up",
        terminal.node_id,
        station_id,
        rate_pps=rate_pps,
        stop_s=DURATION_S,
        poisson=arrives_at_random,
        packet_size_bytes=UPLINK_PACKET_BYTES,
        mcs=UPLINK_MCS,
    )


def build_campus_binjiang_scenario() -> ScenarioSpec:
    """The park's network: 200 terminals, each sending to the base station nearest it."""
    profiles = binjiang_profiles()
    stations = base_station_positions()
    base_stations = (
        node(
            station_id,
            "bj-base-station",
            position,
            _SUBNET,
            metadata={"terminal_type": "base_station"},
        )
        for station_id, position in stations.items()
    )
    terminals = park_terminals()
    links: list[LogicalLinkSpec] = []
    flows: list[TrafficFlowSpec] = []
    for terminal in terminals:
        station_id = _serving_station(terminal, profiles, stations)
        links.append(link(f"{terminal.node_id}-up", terminal.node_id, station_id))
        flows.append(_traffic_of(terminal, station_id))
    return scenario(
        SCENARIO_ID,
        duration_s=DURATION_S,
        path_loss_exponent=3.0,
        profiles=profiles.values(),
        nodes=(*base_stations, *terminals),
        links=links,
        flows=flows,
        base_seed=SEED,
    )


def build_campus_binjiang_bundle(venue: TwinVenue | None = None) -> TwinSceneBundle:
    """The park as a scene: its 200 terminals at work, with a reading taken of each kind."""
    venue = venue if venue is not None else build_campus_binjiang_venue()
    readings = (
        TimelineAction(
            action_id="sample-cam-00",
            kind="sample",
            at_s=10.0,
            target_id="cam-00",
            params={"metric": "sinr_db"},
        ),
        TimelineAction(
            action_id="sample-veh-00",
            kind="sample",
            at_s=25.0,
            target_id="veh-00",
            params={"metric": "rsrp_dbm"},
        ),
        TimelineAction(
            action_id="sample-ped-000",
            kind="sample",
            at_s=40.0,
            target_id="ped-000",
            params={"metric": "sinr_db"},
        ),
    )
    return TwinSceneBundle(
        bundle_id=BUNDLE_ID,
        name="滨江科创园：五座楼顶基站下的园区业务",
        description="Two hundred terminals — pedestrians, vehicles and fixed cameras — send"
        " their traffic to five rooftop base stations across a district of 312 buildings.",
        venue=TwinVenueRef(
            venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
        ),
        scenario=build_campus_binjiang_scenario(),
        timeline_actions=readings,
        binding_map=BindingMap(
            raw_to_node_id={"CAM-01": "cam-00", "VEH-01": "veh-00", "PED-001": "ped-000"},
            raw_to_interface_id={"rf": "rf0"},
            raw_time_origin_iso="2026-11-18T09:00:00.000Z",
        ),
    )
