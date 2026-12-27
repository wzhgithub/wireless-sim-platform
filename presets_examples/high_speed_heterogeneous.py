"""高速异构 — the standard preset of the High-Speed Heterogeneous Network simulation.

A high-speed corridor twelve kilometres long carries a railway, a highway beside it and the
plaza of one station. Twenty base stations stand along it, one every 600 m. A thousand
heterogeneous terminals use it — 300 pedestrians, 500 in vehicles (four trains and three
hundred cars), 100 UAVs and 100 fixed cameras — with eighty nodes in support of them: 40
dual-interface relays where the base stations cannot reach, 30 passive monitors, and 10
jammers. That is 1,100 nodes, and the scene runs for sixty seconds.

Every vehicle moves in a straight line for the whole run, at its real speed: a train at
350 km/h covers nearly six kilometres of the corridor. The routes they follow once the engine
can track waypoints — the train lines, the UAV patrols and the pedestrians' loop around the
plaza — are kept in the venue and named in each node's ``metadata``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping

from presets_examples.venues._common import (
    Band,
    Position,
    base_station_radio,
    building,
    column,
    flow,
    link,
    model,
    nearest,
    node,
    profile,
    radio,
    reaches,
    ring,
    route,
    scenario,
    scenery,
    snap,
    straight_line,
)
from wsim.contracts import (
    BindingMap,
    ControlScope,
    FaultSpec,
    HeterogeneousNodeSpec,
    InterfaceTargetRef,
    JammerSpec,
    LinkRole,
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

VENUE_ID = "high-speed-hetero"
VENUE_NAME = "高速异构走廊"
VENUE_VERSION = "1.0.0"
SCENARIO_ID = "high-speed-hetero"
BUNDLE_ID = "high-speed-hetero"
SEED = 42

#: The standard scale of the preset, and how long it runs.
BASE_STATION_COUNT = 20
PEDESTRIAN_COUNT = 300
VEHICLE_COUNT = 500
TRAIN_UE_COUNT = 200
CAR_COUNT = VEHICLE_COUNT - TRAIN_UE_COUNT
UAV_COUNT = 100
CAMERA_COUNT = 100
TERMINAL_COUNT = PEDESTRIAN_COUNT + VEHICLE_COUNT + UAV_COUNT + CAMERA_COUNT
RELAY_COUNT = 40
MONITOR_COUNT = 30
JAMMER_COUNT = 10
NODE_COUNT = BASE_STATION_COUNT + TERMINAL_COUNT + RELAY_COUNT + MONITOR_COUNT + JAMMER_COUNT
DURATION_S = 60.0

#: The corridor: its west end, its east end, and how far it reaches on either side.
WEST_END_M = -600.0
EAST_END_M = 12_600.0
HALF_WIDTH_M = 800.0
BOUNDS_M: tuple[float, float, float, float, float, float] = (
    WEST_END_M,
    EAST_END_M,
    -HALF_WIDTH_M,
    HALF_WIDTH_M,
    0.0,
    500.0,
)

#: The base stations: one every 600 m from x = 0, on 25 m masts beside the railway.
STATION_SPACING_M = 600.0
STATION_Y_M = 40.0
STATION_HEIGHT_M = 25.0

#: The railway, the highway beside it and the plaza of the station at the corridor's middle.
RAIL_Y_M = 0.0
HIGHWAY_Y_M = 60.0
STATION_X_M = STATION_SPACING_M * BASE_STATION_COUNT / 2.0
PLAZA_CENTRE: Position = (STATION_X_M, -300.0, 1.5)

#: How fast things move: a train at 350 km/h, a car at 120 km/h, a UAV at 20 m/s, a
#: pedestrian at 1.2 m/s.
TRAIN_SPEED_MPS = snap(350.0 / 3.6, 3)
CAR_SPEED_MPS = snap(120.0 / 3.6, 3)
UAV_SPEED_MPS = 20.0
WALK_SPEED_MPS = 1.2


def station_x(index: int) -> float:
    """Where base station ``index`` stands along the corridor."""
    return STATION_SPACING_M * index


def station_id(index: int) -> str:
    return f"bs-{index:02d}"


# -- the corridor -----------------------------------------------------------------


def corridor_obstacles() -> tuple[VenueObstacle, ...]:
    """The terrain and the structures of the corridor that a wave must pass: a station hall,
    four overpasses, five hills, a tunnel and the noise barriers along the highway."""
    hall = building(
        "station-hall",
        "车站",
        STATION_X_M,
        -150.0,
        300.0,
        80.0,
        25.0,
        attenuation_db=16.0,
    )
    overpasses = tuple(
        building(
            f"overpass-{index}",
            f"{index + 1} 号高架",
            x,
            0.0,
            24.0,
            320.0,
            3.0,
            attenuation_db=12.0,
            base_m=9.0,
        )
        for index, x in enumerate((1800.0, 4200.0, 7800.0, 10200.0))
    )
    hills = tuple(
        column(f"hill-{index}", f"{index + 1} 号山丘", x, -520.0, 500.0, 90.0, attenuation_db=20.0)
        for index, x in enumerate((1500.0, 3700.0, 6400.0, 8900.0, 11400.0))
    )
    tunnel = (
        building(
            "tunnel-north-wall", "隧道北墙", 9300.0, 9.0, 600.0, 2.0, 10.0, attenuation_db=30.0
        ),
        building(
            "tunnel-south-wall", "隧道南墙", 9300.0, -9.0, 600.0, 2.0, 10.0, attenuation_db=30.0
        ),
        building(
            "tunnel-roof", "隧道顶", 9300.0, 0.0, 600.0, 20.0, 2.0, attenuation_db=30.0, base_m=9.0
        ),
    )
    barriers = tuple(
        building(
            f"barrier-{index}",
            f"{index + 1} 段声屏障",
            x,
            HIGHWAY_Y_M + 14.0,
            1100.0,
            0.5,
            4.0,
            attenuation_db=8.0,
        )
        for index, x in enumerate(
            (0.0, 1200.0, 2400.0, 3600.0, 4800.0, 6000.0, 7200.0, 8400.0, 9600.0, 10800.0, 12000.0)
        )
    )
    return (hall, *overpasses, *hills, *tunnel, *barriers)


def corridor_scenery() -> tuple[VenueSceneryItem, ...]:
    """The railway, the highway, a river the line bridges, the plaza, and its name."""
    rails = (
        scenery(
            "rail-eastbound",
            "road",
            "上行线",
            points=((WEST_END_M, 2.0), (EAST_END_M, 2.0)),
            attributes={"gauge_mm": "1435", "speed_kmh": "350"},
        ),
        scenery(
            "rail-westbound",
            "road",
            "下行线",
            points=((WEST_END_M, -2.0), (EAST_END_M, -2.0)),
            attributes={"gauge_mm": "1435", "speed_kmh": "350"},
        ),
    )
    roads = (
        scenery(
            "highway-eastbound",
            "road",
            "高速东行",
            points=((WEST_END_M, 62.0), (EAST_END_M, 62.0)),
            attributes={"speed_kmh": "120"},
        ),
        scenery(
            "highway-westbound",
            "road",
            "高速西行",
            points=((WEST_END_M, 58.0), (EAST_END_M, 58.0)),
            attributes={"speed_kmh": "120"},
        ),
    )
    river = scenery(
        "river",
        "river",
        "跨线河",
        points=((5100.0, -800.0), (5300.0, 0.0), (5400.0, 400.0), (5500.0, 800.0)),
        attributes={"width_m": "60"},
    )
    plaza = scenery(
        "plaza",
        "green",
        "站前广场",
        position=(PLAZA_CENTRE[0], PLAZA_CENTRE[1], 0.0),
        size=(260.0, 160.0, 0.0),
    )
    trees = tuple(
        scenery(
            f"tree-{index:03d}",
            "tree",
            position=(x, HIGHWAY_Y_M + 24.0, 0.0),
            size=(8.0, 8.0, 10.0),
        )
        for index, x in enumerate(range(-400, 12_600, 400))
    )
    label = scenery(
        "label-station", "label", "高速异构走廊中央车站", position=(STATION_X_M, -420.0, 0.0)
    )
    return (*rails, *roads, river, plaza, *trees, label)


def corridor_routes() -> tuple[VenueRoute, ...]:
    """The train lines, the highway, the UAV patrols and the loop around the station plaza."""
    lines = (
        route(
            "train-eastbound",
            "上行列车",
            ((WEST_END_M, 2.0, 3.0), (EAST_END_M, 2.0, 3.0)),
            speed_mps=TRAIN_SPEED_MPS,
        ),
        route(
            "train-westbound",
            "下行列车",
            ((EAST_END_M, -2.0, 3.0), (WEST_END_M, -2.0, 3.0)),
            speed_mps=TRAIN_SPEED_MPS,
        ),
        route(
            "highway-eastbound",
            "高速东行",
            ((WEST_END_M, 62.0, 1.0), (EAST_END_M, 62.0, 1.0)),
            speed_mps=CAR_SPEED_MPS,
        ),
        route(
            "highway-westbound",
            "高速西行",
            ((EAST_END_M, 58.0, 1.0), (WEST_END_M, 58.0, 1.0)),
            speed_mps=CAR_SPEED_MPS,
        ),
    )
    patrols = (
        route(
            "uav-patrol-east",
            "东行无人机巡检航线",
            ring(0.0, -300.0, 1000.0, 200.0, 100.0),
            closed_loop=True,
            speed_mps=UAV_SPEED_MPS,
        ),
        route(
            "uav-patrol-west",
            "西行无人机巡检航线",
            (
                (11000.0, 200.0, 100.0),
                (10000.0, 200.0, 100.0),
                (10000.0, -300.0, 100.0),
                (11000.0, -300.0, 100.0),
            ),
            closed_loop=True,
            speed_mps=UAV_SPEED_MPS,
        ),
        route(
            "uav-patrol-north",
            "北向无人机巡检航线",
            (
                (1000.0, -600.0, 100.0),
                (1000.0, -200.0, 100.0),
                (500.0, -200.0, 100.0),
                (500.0, -600.0, 100.0),
            ),
            closed_loop=True,
            speed_mps=UAV_SPEED_MPS,
        ),
        route(
            "uav-patrol-south",
            "南向无人机巡检航线",
            (
                (500.0, 200.0, 100.0),
                (500.0, -200.0, 100.0),
                (1000.0, -200.0, 100.0),
                (1000.0, 200.0, 100.0),
            ),
            closed_loop=True,
            speed_mps=UAV_SPEED_MPS,
        ),
    )
    forecourts = tuple(
        route(
            f"ped-loop-{station}",
            f"{station_id(station)} 站前环线",
            ring(
                station_x(station) - 45.0,
                -105.0,
                station_x(station) + 45.0,
                -15.0,
                1.5,
            ),
            closed_loop=True,
            speed_mps=WALK_SPEED_MPS,
        )
        for station in range(BASE_STATION_COUNT)
    )
    return (*lines, *patrols, *forecourts)


def build_high_speed_venue() -> TwinVenue:
    """The corridor: its bounds, its terrain and structures, and the routes through it."""
    return TwinVenue(
        venue_id=VENUE_ID,
        version=VENUE_VERSION,
        name=VENUE_NAME,
        kind=VenueKind.HIGH_SPEED_CORRIDOR,
        seed=SEED,
        description="A high-speed corridor twelve kilometres long, with a railway, a highway"
        " and twenty base stations along them.",
        bounds_m=BOUNDS_M,
        coordinate_system=VenueCoordinateSystem(
            origin_note="x runs along the corridor from its western end; the railway is y = 0."
        ),
        obstacles=corridor_obstacles(),
        scenery=corridor_scenery(),
        routes=corridor_routes(),
    )


# -- the network -----------------------------------------------------------------

#: Band n78 as one 20 MHz block, for access; a separate band joins the base stations.
ACCESS_BAND: Band = (3.5e9, 20e6)
BACKBONE_BAND: Band = (5.8e9, 40e6)
#: The access frame gives a transmit slot of its own to every Radio Interface of the
#: corridor — 1,090 of them transmit on this band — so that no two speak at once until
#: the engine schedules resources block by block.
ACCESS_TDMA: Mapping[str, float] = {"frame_duration_s": 0.55, "slots_per_frame": 1152}
BACKBONE_CSMA: Mapping[str, float] = {"contention_window_slots": 31}

#: A terminal is joined to every base station that comes this close to it while the run lasts,
#: so that it has a link to whichever serves it as it moves; and to any relay this close to
#: where it starts, for where the base stations cannot reach.
STATION_REACH_M = 900.0
RELAY_REACH_M = 300.0

#: Couplings between Radio Interfaces further apart than this are left out of the
#: ``Interference Coupling`` graph: across twelve kilometres they could not be measured.
MAX_INTERFERENCE_DISTANCE_M = 1500.0

#: How a terminal reports: in the most robust modulation, and in packets short enough to
#: leave the air within the transmit slot. A packet is on the air for 0.192 ms and then
#: for its bytes at the modulation's rate, and a slot of the access frame is 0.48 ms.
UPLINK_MCS = 0
UPLINK_PACKET_BYTES = 32

#: A jammer transmits with the power of a terminal. Heard above the noise by the stations
#: beside it, it is not stronger than a terminal near its own station: while one is on the
#: air it is the terminals at the edge of the two cells flanking it that cannot get through.
JAMMER_TX_POWER_DBM = 20.0

AIR_SUBNET = "hs-access"
BACKBONE_SUBNET = "hs-backbone"
RED_SUBNET = "hs-red"

#: Where the four trains are when the run begins — the leading car of each — and which way
#: each goes. Two run east and two run west, so that each half of the corridor has a train.
_TRAINS: tuple[tuple[str, Position, Position], ...] = (
    ("train-eastbound", (-500.0, 2.0, 3.0), (TRAIN_SPEED_MPS, 0.0, 0.0)),
    ("train-eastbound", (5900.0, 2.0, 3.0), (TRAIN_SPEED_MPS, 0.0, 0.0)),
    ("train-westbound", (11900.0, -2.0, 3.0), (-TRAIN_SPEED_MPS, 0.0, 0.0)),
    ("train-westbound", (5500.0, -2.0, 3.0), (-TRAIN_SPEED_MPS, 0.0, 0.0)),
)
_UE_PER_TRAIN = TRAIN_UE_COUNT // len(_TRAINS)
#: How far apart two UEs aboard one train sit.
_TRAIN_UE_SPACING_M = 8.0

_UAV_HEIGHT_M = 100.0
_CAMERA_HEIGHT_M = 8.0
_CAMERA_OFFSETS_M: tuple[float, ...] = (-120.0, -60.0, 0.0, 60.0, 120.0)
_CAMERAS_PER_STATION = CAMERA_COUNT // BASE_STATION_COUNT
_PEDESTRIANS_PER_STATION = PEDESTRIAN_COUNT // BASE_STATION_COUNT
_PEDESTRIAN_RING_CENTRE_Y_M = -60.0
_PEDESTRIAN_RING_RADIUS_M = 45.0

#: The relays stand between consecutive base stations: a row beside the railway and a row
#: beside the highway. The monitors stand along the railway, and the jammers north of it.
RELAYS_PER_ROW = RELAY_COUNT // 2
_RELAY_ROWS_Y_M: tuple[float, float] = (-20.0, 120.0)
_RELAY_HEIGHT_M = 12.0
_MONITOR_Y_M = -15.0
_JAMMER_Y_M = 200.0
_JAMMER_HEIGHT_M = 30.0


def _moved(position: Position, velocity: Position) -> Position:
    """Where something gets to in the whole run, moving at one velocity."""
    x, y, z = position
    vx, vy, vz = velocity
    return (
        snap(x + vx * DURATION_S),
        snap(y + vy * DURATION_S),
        snap(z + vz * DURATION_S),
    )


def station_positions() -> dict[str, Position]:
    return {
        station_id(index): (station_x(index), STATION_Y_M, STATION_HEIGHT_M)
        for index in range(BASE_STATION_COUNT)
    }


def relay_positions() -> dict[str, Position]:
    """Where each relay stands: between two base stations, beside the railway or the highway."""
    return {
        f"relay-{index:02d}": (
            station_x(index % RELAYS_PER_ROW) + STATION_SPACING_M / 2.0,
            _RELAY_ROWS_Y_M[index // RELAYS_PER_ROW],
            _RELAY_HEIGHT_M,
        )
        for index in range(RELAY_COUNT)
    }


def monitor_positions() -> dict[str, Position]:
    span = (EAST_END_M - WEST_END_M) / (MONITOR_COUNT - 1)
    return {
        f"mon-{index:02d}": (WEST_END_M + span * index, _MONITOR_Y_M, 3.0)
        for index in range(MONITOR_COUNT)
    }


def jammer_positions() -> dict[str, Position]:
    """Where each jammer stands: one between every second pair of base stations, off to the
    north of the highway. None is near a base station, so that while one is on the air it is
    the terminals at the edge of the cells beside it that suffer, and not a whole cell."""
    return {
        f"jam-{index:02d}": (
            STATION_SPACING_M / 2.0 + 2.0 * STATION_SPACING_M * index,
            _JAMMER_Y_M,
            _JAMMER_HEIGHT_M,
        )
        for index in range(JAMMER_COUNT)
    }


# -- the terminals ---------------------------------------------------------------

_Terminal = tuple[str, str, Position, Mapping[str, str]]


def train_ues() -> Iterator[_Terminal]:
    """The 200 UEs aboard the four trains, each sitting 8 m behind the one before it."""
    for train_index, (route_id, head, velocity) in enumerate(_TRAINS):
        for seat in range(_UE_PER_TRAIN):
            yield (
                f"ue-veh-{train_index * _UE_PER_TRAIN + seat:03d}",
                _profile_of_speed(velocity),
                (head[0] + _TRAIN_UE_SPACING_M * seat, head[1], head[2]),
                {
                    "terminal_type": "vehicle",
                    "on_board": "train",
                    "route_id": route_id,
                    "speed_mps": str(abs(velocity[0])),
                },
            )


def car_ues() -> Iterator[_Terminal]:
    """The 300 UEs in cars on the highway: half going each way, spread along its whole length."""
    per_direction = CAR_COUNT // 2
    # The last car going east starts where it still ends inside the corridor, and so does the
    # last going west.
    span = (EAST_END_M - WEST_END_M - CAR_SPEED_MPS * DURATION_S) / (per_direction - 1)
    for index in range(per_direction):
        yield (
            f"ue-veh-{TRAIN_UE_COUNT + index:03d}",
            "hs-car-east",
            (WEST_END_M + span * index, 62.0, 1.0),
            {
                "terminal_type": "vehicle",
                "on_board": "car",
                "route_id": "highway-eastbound",
                "speed_mps": str(CAR_SPEED_MPS),
            },
        )
    for index in range(CAR_COUNT - per_direction):
        yield (
            f"ue-veh-{TRAIN_UE_COUNT + per_direction + index:03d}",
            "hs-car-west",
            (EAST_END_M - span * index, 58.0, 1.0),
            {
                "terminal_type": "vehicle",
                "on_board": "car",
                "route_id": "highway-westbound",
                "speed_mps": str(CAR_SPEED_MPS),
            },
        )


def _profile_of_speed(velocity: Position) -> str:
    return "hs-train-east" if velocity[0] > 0 else "hs-train-west"


def uavs() -> Iterator[_Terminal]:
    """The 100 UAVs: a quarter flying each way, along the corridor or across it, at 100 m."""
    per_heading = UAV_COUNT // 4
    along = (EAST_END_M - WEST_END_M - UAV_SPEED_MPS * DURATION_S) / (per_heading - 1)
    across = (2.0 * HALF_WIDTH_M - UAV_SPEED_MPS * DURATION_S) / (per_heading - 1)
    headings: tuple[tuple[str, Callable[[int], Position], str], ...] = (
        (
            "hs-uav-east",
            lambda i: (WEST_END_M + along * i, -300.0 + 16.0 * i, _UAV_HEIGHT_M),
            "uav-patrol-east",
        ),
        (
            "hs-uav-west",
            lambda i: (EAST_END_M - along * i, 300.0 - 16.0 * i, _UAV_HEIGHT_M),
            "uav-patrol-west",
        ),
        (
            "hs-uav-north",
            lambda i: (300.0 + 500.0 * i, -HALF_WIDTH_M + across * i, _UAV_HEIGHT_M),
            "uav-patrol-north",
        ),
        (
            "hs-uav-south",
            lambda i: (300.0 + 500.0 * i, HALF_WIDTH_M - across * i, _UAV_HEIGHT_M),
            "uav-patrol-south",
        ),
    )
    for heading_index, (profile_id, place, route_id) in enumerate(headings):
        for index in range(per_heading):
            yield (
                f"ue-uav-{heading_index * per_heading + index:03d}",
                profile_id,
                place(index),
                {"terminal_type": "uav", "route_id": route_id, "speed_mps": str(UAV_SPEED_MPS)},
            )


def cameras() -> Iterator[_Terminal]:
    """The 100 fixed cameras: five around each base station, watching the railway."""
    for station in range(BASE_STATION_COUNT):
        for offset_index, offset in enumerate(_CAMERA_OFFSETS_M):
            yield (
                f"ue-cam-{station * _CAMERAS_PER_STATION + offset_index:03d}",
                "hs-camera",
                (station_x(station) + offset, -30.0, _CAMERA_HEIGHT_M),
                {
                    "terminal_type": "fixed_camera",
                    "route_id": f"ped-loop-{station}",
                    "serving_base_station": station_id(station),
                },
            )


def pedestrians() -> Iterator[_Terminal]:
    """The 300 pedestrians: fifteen walking a loop around each base station's forecourt."""
    for station in range(BASE_STATION_COUNT):
        for index in range(_PEDESTRIANS_PER_STATION):
            angle = 2.0 * math.pi * index / _PEDESTRIANS_PER_STATION
            yield (
                f"ue-ped-{station * _PEDESTRIANS_PER_STATION + index:03d}",
                "hs-pedestrian",
                (
                    snap(station_x(station) + _PEDESTRIAN_RING_RADIUS_M * math.cos(angle)),
                    snap(_PEDESTRIAN_RING_CENTRE_Y_M + _PEDESTRIAN_RING_RADIUS_M * math.sin(angle)),
                    1.5,
                ),
                {
                    "terminal_type": "pedestrian",
                    "route_id": f"ped-loop-{station}",
                    "speed_mps": str(WALK_SPEED_MPS),
                    "serving_base_station": station_id(station),
                },
            )


def all_terminals() -> tuple[_Terminal, ...]:
    """The thousand terminals of the corridor, by their id, profile, position and metadata."""
    return (*pedestrians(), *train_ues(), *car_ues(), *uavs(), *cameras())


# -- profiles, nodes, links and traffic -------------------------------------------

#: How fast each moving kind of terminal goes, by the ``Node Profile`` that moves it.
_MOVING: Mapping[str, Position] = {
    "hs-train-east": (TRAIN_SPEED_MPS, 0.0, 0.0),
    "hs-train-west": (-TRAIN_SPEED_MPS, 0.0, 0.0),
    "hs-car-east": (CAR_SPEED_MPS, 0.0, 0.0),
    "hs-car-west": (-CAR_SPEED_MPS, 0.0, 0.0),
    "hs-uav-east": (UAV_SPEED_MPS, 0.0, 0.0),
    "hs-uav-west": (-UAV_SPEED_MPS, 0.0, 0.0),
    "hs-uav-north": (0.0, UAV_SPEED_MPS, 0.0),
    "hs-uav-south": (0.0, -UAV_SPEED_MPS, 0.0),
}

#: The traffic of each kind of terminal, as packets a second and whether they arrive at random.
_TRAFFIC: Mapping[str, tuple[float, bool]] = {
    "pedestrian": (0.5, True),
    "vehicle": (1.0, True),
    "uav": (1.0, True),
    "fixed_camera": (1.5, False),
}


def high_speed_profiles() -> dict[str, NodeProfile]:
    """A ``Node Profile`` for every kind of node of the corridor."""
    carried = radio("rf0", ACCESS_BAND, tx_power_dbm=20.0, mac_params=ACCESS_TDMA)
    onboard = radio("rf0", ACCESS_BAND, tx_power_dbm=23.0, mac_params=ACCESS_TDMA)
    backbone = radio(
        "rf1", BACKBONE_BAND, tx_power_dbm=30.0, mac="mac.csma.v1", mac_params=BACKBONE_CSMA
    )
    profiles: dict[str, NodeProfile] = {
        "hs-base-station": profile(
            "hs-base-station",
            NodeRole.GATEWAY,
            base_station_radio("rf0", ACCESS_BAND, tx_power_dbm=30.0, **ACCESS_TDMA),
            backbone,
        ),
        # A relay forwards between the two subnets it belongs to, so it mounts two Radio
        # Interfaces: one for the terminals it serves, one for the base station it reaches.
        "hs-relay": profile(
            "hs-relay",
            NodeRole.RELAY,
            radio("rf0", ACCESS_BAND, tx_power_dbm=23.0, mac_params=ACCESS_TDMA),
            backbone,
        ),
        "hs-pedestrian": profile("hs-pedestrian", NodeRole.TERMINAL, carried),
        "hs-camera": profile("hs-camera", NodeRole.TERMINAL, carried),
        # A monitor only listens: it transmits nothing.
        "hs-monitor": profile(
            "hs-monitor",
            NodeRole.PASSIVE_MONITOR,
            radio("rf0", ACCESS_BAND, tx_power_dbm=0.0, mac_params=ACCESS_TDMA),
        ),
        # A jammer transmits and never receives.
        "hs-jammer": profile(
            "hs-jammer",
            NodeRole.JAMMER,
            radio("rf0", ACCESS_BAND, tx_power_dbm=JAMMER_TX_POWER_DBM, mac="mac.tx_only.v1"),
        ),
    }
    for profile_id, velocity in _MOVING.items():
        profiles[profile_id] = profile(
            profile_id, NodeRole.TERMINAL, onboard, mobility=straight_line(velocity)
        )
    return profiles


def high_speed_nodes() -> tuple[HeterogeneousNodeSpec, ...]:
    """The 1,100 nodes of the corridor: 20 base stations, 1,000 terminals and 80 in support."""
    base_stations = tuple(
        node(
            station_id,
            "hs-base-station",
            position,
            AIR_SUBNET,
            BACKBONE_SUBNET,
            metadata={"terminal_type": "base_station"},
        )
        for station_id, position in station_positions().items()
    )
    relays = tuple(
        node(
            relay_id,
            "hs-relay",
            position,
            AIR_SUBNET,
            BACKBONE_SUBNET,
            metadata={"terminal_type": "relay"},
        )
        for relay_id, position in relay_positions().items()
    )
    monitors = tuple(
        node(
            monitor_id,
            "hs-monitor",
            position,
            AIR_SUBNET,
            metadata={"terminal_type": "passive_monitor"},
        )
        for monitor_id, position in monitor_positions().items()
    )
    jammers = tuple(
        node(jammer_id, "hs-jammer", position, RED_SUBNET, metadata={"terminal_type": "jammer"})
        for jammer_id, position in jammer_positions().items()
    )
    terminals = tuple(
        node(node_id, profile_id, position, AIR_SUBNET, metadata=metadata)
        for node_id, profile_id, position, metadata in all_terminals()
    )
    return (*base_stations, *relays, *monitors, *jammers, *terminals)


def high_speed_links() -> tuple[LogicalLinkSpec, ...]:
    """Every ``Logical Link`` of the corridor.

    A terminal is joined to each base station it comes near while the run lasts, and to each
    relay near where it starts; a relay is joined to the base station nearest it; the base
    stations are joined to their neighbours; and a few terminals name each monitor, so that
    the monitor receives what they send.
    """
    stations = station_positions()
    relays = relay_positions()
    links: list[LogicalLinkSpec] = []
    for node_id, profile_id, start, _ in all_terminals():
        velocity = _MOVING.get(profile_id, (0.0, 0.0, 0.0))
        end = _moved(start, velocity)
        for station, position in stations.items():
            if reaches(start, end, position, STATION_REACH_M):
                links.append(link(f"{node_id}-{station}-up", node_id, station))
        for relay, position in relays.items():
            if math.dist(start[:2], position[:2]) <= RELAY_REACH_M:
                links.append(link(f"{node_id}-{relay}-up", node_id, relay))
    for relay, position in relays.items():
        links.append(
            link(
                f"{relay}-backhaul",
                relay,
                nearest(position, stations),
                src_interface="rf1",
                dst_interface="rf1",
                role=LinkRole.RELAY,
            )
        )
    for index in range(BASE_STATION_COUNT - 1):
        for here, there in (
            (station_id(index), station_id(index + 1)),
            (station_id(index + 1), station_id(index)),
        ):
            links.append(
                link(
                    f"{here}-{there}-backbone",
                    here,
                    there,
                    src_interface="rf1",
                    dst_interface="rf1",
                    role=LinkRole.BACKBONE,
                )
            )
    pedestrians_by_id = {node_id: start for node_id, _, start, _ in pedestrians()}
    for monitor, position in monitor_positions().items():
        for walker in sorted(
            pedestrians_by_id, key=lambda w: math.dist(pedestrians_by_id[w][:2], position[:2])
        )[:2]:
            links.append(link(f"{walker}-{monitor}-monitor", walker, monitor, role=LinkRole.BACKUP))
    return tuple(links)


def serving_windows(
    start: Position, velocity: Position | None, stations: Mapping[str, Position]
) -> tuple[tuple[str, float, float], ...]:
    """The base stations that serve a terminal in turn, each with the time it does.

    A terminal that stands still is served by the station nearest it for the whole run. One
    that moves is served, at every moment, by whichever station is then nearest on the
    ground, so it passes from one to the next: the run is divided into one span per station,
    in order, with no gap and no overlap between two spans. ``(station_id, from_s, to_s)`` is
    returned for each.

    Where a terminal that moves in a straight line passes from one station to another is
    found without stepping along its path. Its squared distance to a station is a quadratic
    in time whose leading term is the same for every station, since all share the terminal's
    velocity; so the difference between two stations' squared distances is a straight line in
    time, and the terminal passes from one to the other where that line meets zero.
    """
    if velocity is None:
        return ((nearest(start, stations), 0.0, DURATION_S),)
    vx, vy = velocity[0], velocity[1]
    # Each station's offset from the terminal at the start, as the terminal sees it, and
    # that offset's squared length. The offset grows with the terminal's velocity.
    offsets = {station: (start[0] - x, start[1] - y) for station, (x, y, _) in stations.items()}
    squared = {station: dx * dx + dy * dy for station, (dx, dy) in offsets.items()}
    serving = nearest(start, stations)
    spans: list[tuple[str, float, float]] = []
    from_s = 0.0
    while True:
        # The earliest moment after ``from_s`` at which another station becomes the nearer.
        handover_s, successor = DURATION_S, ""
        here = offsets[serving]
        for station, there in offsets.items():
            # squared distance(station) - squared distance(serving), as a line in time. A
            # station whose line rises never becomes the nearer one after now.
            slope = 2.0 * ((there[0] - here[0]) * vx + (there[1] - here[1]) * vy)
            if station == serving or slope >= 0.0:
                continue
            crossing_s = (squared[serving] - squared[station]) / slope
            if crossing_s < handover_s or (crossing_s == handover_s and station < successor):
                handover_s, successor = crossing_s, station
        to_s = min(handover_s, DURATION_S)
        if to_s > from_s:
            spans.append((serving, from_s, to_s))
        if handover_s >= DURATION_S:
            return tuple(spans)
        serving, from_s = successor, handover_s


def high_speed_flows() -> tuple[TrafficFlowSpec, ...]:
    """The traffic of the thousand terminals: each sends to the station serving it at the time.

    A moving terminal therefore has a flow to each station it passes, one that lasts exactly
    as long as that station is the nearest, which is how it is handed on from station to
    station until the engine decides handovers itself.
    """
    stations = station_positions()
    flows: list[TrafficFlowSpec] = []
    for node_id, profile_id, start, metadata in all_terminals():
        rate_pps, at_random = _TRAFFIC[metadata["terminal_type"]]
        for station, from_s, to_s in serving_windows(start, _MOVING.get(profile_id), stations):
            flows.append(
                flow(
                    f"{node_id}-{station}-up",
                    node_id,
                    station,
                    rate_pps=rate_pps,
                    start_s=from_s,
                    stop_s=to_s,
                    poisson=at_random,
                    packet_size_bytes=UPLINK_PACKET_BYTES,
                    mcs=UPLINK_MCS,
                )
            )
    return tuple(flows)


def high_speed_jammers() -> dict[str, JammerSpec]:
    """Six barrage jammers and four pulsed ones, each on the air for a short part of the run.

    They are on the air in two episodes, so that a run shows the corridor both with them and
    without: the barrage jammers together for fifteen seconds in the first half of the run,
    and the pulsed ones for eight seconds towards its end.
    """
    jammers = {}
    for index in range(JAMMER_COUNT):
        barrage = index < 6
        jammers[f"jammer-{index:02d}"] = JammerSpec(
            jammer_id=f"jammer-{index:02d}",
            node_id=f"jam-{index:02d}",
            interface_id="rf0",
            waveform=model("jammer.barrage.v1")
            if barrage
            else model("jammer.pulsed.v1", pulse_period_s=0.2, duty_cycle=0.3),
            start_s=15.0 if barrage else 40.0,
            stop_s=30.0 if barrage else 48.0,
        )
    return jammers


#: The backbone between two base stations goes down for ten seconds in the middle of the run.
_BACKBONE_OUTAGE = FaultSpec(
    fault_id="backbone-09-10-outage",
    target_scope=ControlScope(
        interface_refs=(
            InterfaceTargetRef(node_id="bs-09", interface_id="rf1"),
            InterfaceTargetRef(node_id="bs-10", interface_id="rf1"),
        )
    ),
    rule=model("fault.link_outage.v1", start_s=30.0, end_s=40.0),
)


def build_high_speed_scenario() -> ScenarioSpec:
    """The corridor's network: its nodes, links, traffic, jammers and one fault."""
    return scenario(
        SCENARIO_ID,
        duration_s=DURATION_S,
        path_loss_exponent=2.8,
        profiles=high_speed_profiles().values(),
        nodes=high_speed_nodes(),
        links=high_speed_links(),
        flows=high_speed_flows(),
        base_seed=SEED,
        jammers=high_speed_jammers(),
        faults={"backbone-09-10-outage": _BACKBONE_OUTAGE},
        max_interference_distance_m=MAX_INTERFERENCE_DISTANCE_M,
    )


def build_high_speed_bundle(venue: TwinVenue | None = None) -> TwinSceneBundle:
    """The standard preset as a scene: the corridor's thousand terminals, with readings taken
    of a train, a car and a UAV as they pass."""
    venue = venue if venue is not None else build_high_speed_venue()
    return TwinSceneBundle(
        bundle_id=BUNDLE_ID,
        name="高速异构：二十座基站与一千个异构终端的六十秒",
        description="Twenty base stations along a high-speed corridor serve a thousand"
        " heterogeneous terminals — pedestrians, trains, cars, UAVs and cameras — with"
        " relays, monitors and jammers among them, for sixty seconds.",
        venue=TwinVenueRef(
            venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
        ),
        scenario=build_high_speed_scenario(),
        timeline_actions=(
            TimelineAction(
                action_id="sample-train-10",
                kind="sample",
                at_s=10.0,
                target_id="ue-veh-000",
                params={"metric": "sinr_db"},
            ),
            TimelineAction(
                action_id="sample-uav-20",
                kind="sample",
                at_s=20.0,
                target_id="ue-uav-000",
                params={"metric": "rsrp_dbm"},
            ),
            TimelineAction(
                action_id="sample-train-30",
                kind="sample",
                at_s=30.0,
                target_id="ue-veh-000",
                params={"metric": "sinr_db"},
            ),
            TimelineAction(
                action_id="sample-car-40",
                kind="sample",
                at_s=40.0,
                target_id="ue-veh-200",
                params={"metric": "rsrp_dbm"},
            ),
        ),
        binding_map=BindingMap(
            raw_to_node_id={
                "TRAIN-E1-01": "ue-veh-000",
                "CAR-000": "ue-veh-200",
                "UAV-000": "ue-uav-000",
            },
            raw_to_interface_id={"rf": "rf0"},
            raw_time_origin_iso="2026-11-20T08:00:00.000Z",
        ),
    )
