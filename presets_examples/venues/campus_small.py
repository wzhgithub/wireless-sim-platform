"""小园区 — the small three-dimensional campus of research subject four.

It is the smallest place the Digital Twin can show, and it shows the one thing a flat
scenario cannot: that a building comes between a terminal and its base station. One base
station stands on a rooftop in the south-west; Pedestrian A walks a loop around the central
building, and Terminal B stands still on the far side of the park. Thirteen buildings stand
in the park, the one in the middle the tallest and the one that occludes.

Pedestrian A walks the long side of the loop for the whole run. The loop itself is kept in
the venue (``pedestrian-a-loop``) and named in the node's ``metadata``: the engine follows a
list of waypoints only once the waypoint mobility primitive exists, and until then the node
moves in a straight line, which is the first side of that loop.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from presets_examples.venues._common import (
    Band,
    Position,
    access_pair,
    base_station_radio,
    building,
    flow,
    node,
    profile,
    radio,
    ring,
    route,
    scenario,
    scenery,
    straight_line,
)
from wsim.contracts import (
    BindingMap,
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
    VenueSceneryItem,
    sha256_canonical,
)

VENUE_ID = "campus-small"
VENUE_NAME = "小园区"
VENUE_VERSION = "1.0.0"
SCENARIO_ID = VENUE_ID
BUNDLE_ID = "campus-small-walk"
SEED = 42

#: Every built-in scene runs a minute, which is six hundred statistics windows of 100 ms.
DURATION_S = 60.0

#: Band n78, as one 20 MHz block of it.
ACCESS_BAND: Band = (3.5e9, 20e6)

#: The speed Pedestrian A walks at, in metres per second.
WALK_SPEED_MPS = 1.4

#: The access frame: one transmit slot for each Radio Interface of the park, and room for more.
ACCESS_TDMA: Mapping[str, float] = {"frame_duration_s": 0.05, "slots_per_frame": 16}

#: The modulation a terminal sends with. A terminal far from the base station is heard at
#: a modest signal-to-noise ratio, which only the most robust modulation carries cleanly.
UPLINK_MCS = 0

_SUBNET = "cs-air"
_BASE_STATION_ID = "bs-1"
_PEDESTRIAN_ID = "pedestrian-a"
_FIXED_TERMINAL_ID = "terminal-b"
_LOOP_ID = "pedestrian-a-loop"

#: The thirteen buildings of the park: where each stands, how large, how tall, and how much a
#: wave loses in crossing it. ``b-center`` is the building that occludes.
_BUILDINGS: tuple[tuple[str, str, float, float, float, float, float, float], ...] = (
    # id, name, x, y, size_x, size_y, height, attenuation_db
    ("b-center", "中心楼", 200.0, 150.0, 40.0, 30.0, 40.0, 18.0),
    ("b-nw", "西北楼", 60.0, 240.0, 30.0, 24.0, 24.0, 14.0),
    ("b-n", "北楼", 200.0, 255.0, 26.0, 22.0, 30.0, 15.0),
    ("b-ne", "东北楼", 340.0, 240.0, 30.0, 24.0, 21.0, 14.0),
    ("b-w", "西楼", 45.0, 150.0, 22.0, 26.0, 27.0, 15.0),
    ("b-e", "东楼", 355.0, 150.0, 22.0, 26.0, 24.0, 14.0),
    ("b-sw", "西南楼", 60.0, 60.0, 30.0, 24.0, 24.0, 14.0),
    ("b-s", "南楼", 200.0, 45.0, 26.0, 22.0, 18.0, 13.0),
    ("b-se", "东南楼", 340.0, 60.0, 30.0, 24.0, 30.0, 15.0),
    ("b-inw", "内西北楼", 125.0, 215.0, 22.0, 18.0, 20.0, 12.0),
    ("b-ine", "内东北楼", 275.0, 215.0, 22.0, 18.0, 16.0, 12.0),
    ("b-isw", "内西南楼", 125.0, 85.0, 22.0, 18.0, 22.0, 12.0),
    ("b-ise", "内东南楼", 275.0, 85.0, 22.0, 18.0, 19.0, 12.0),
)

#: The building whose roof the base station stands on, and the height of its mast.
_BASE_STATION_ROOF = "b-sw"
_MAST_HEIGHT_M = 4.0

#: The corners of the loop Pedestrian A walks, on the ground.
_LOOP: tuple[Position, ...] = ring(140.0, 110.0, 260.0, 190.0, 1.5)
_FIXED_TERMINAL_POSITION: Position = (318.0, 222.0, 1.5)

_RIVERSIDE_TREES: tuple[tuple[float, float], ...] = (
    (40.0, 22.0),
    (100.0, 30.0),
    (180.0, 24.0),
    (240.0, 24.0),
    (310.0, 26.0),
    (370.0, 34.0),
)


def _park_buildings() -> tuple[VenueObstacle, ...]:
    return tuple(
        building(obstacle_id, name, x, y, size_x, size_y, height, attenuation_db=attenuation)
        for obstacle_id, name, x, y, size_x, size_y, height, attenuation in _BUILDINGS
    )


def _base_station_position() -> Position:
    [roof] = [item for item in _park_buildings() if item.obstacle_id == _BASE_STATION_ROOF]
    x, y, centre_z = roof.position_m
    return (x, y, centre_z + roof.size_m[2] / 2.0 + _MAST_HEIGHT_M)


def _scenery() -> tuple[VenueSceneryItem, ...]:
    river = scenery(
        "river",
        "river",
        "滨江",
        points=((0.0, 12.0), (150.0, 22.0), (300.0, 14.0), (400.0, 24.0)),
        attributes={"width_m": "14"},
    )
    lawn = scenery(
        "lawn-centre", "green", "中心草坪", position=(200.0, 150.0, 0.0), size=(96.0, 86.0, 0.0)
    )
    trees = tuple(
        scenery(f"tree-{index}", "tree", "行道树", position=(x, y, 0.0), size=(6.0, 6.0, 8.0))
        for index, (x, y) in enumerate(_RIVERSIDE_TREES)
    )
    label = scenery("label-park", "label", "小园区", position=(200.0, 292.0, 0.0))
    return (river, lawn, *trees, label)


def build_campus_small_venue() -> TwinVenue:
    """The small campus: its bounds, its thirteen buildings, its river and its walking loop."""
    return TwinVenue(
        venue_id=VENUE_ID,
        version=VENUE_VERSION,
        name=VENUE_NAME,
        kind=VenueKind.CAMPUS_3D,
        seed=SEED,
        description="A park of thirteen buildings, with one base station and a walking loop"
        " around the building at its centre.",
        bounds_m=(0.0, 400.0, 0.0, 300.0, 0.0, 90.0),
        coordinate_system=VenueCoordinateSystem(
            origin_note="The park's south-west corner is (0, 0); x runs east and y runs north."
        ),
        obstacles=_park_buildings(),
        scenery=_scenery(),
        routes=(
            route(_LOOP_ID, "行人 A 的环线", _LOOP, closed_loop=True, speed_mps=WALK_SPEED_MPS),
        ),
    )


def campus_small_profiles() -> dict[str, NodeProfile]:
    """The three ``Node Profile``s of the park: its base station, Pedestrian A and Terminal B."""
    terminal_radio = radio("rf0", ACCESS_BAND, tx_power_dbm=23.0, mac_params=ACCESS_TDMA)
    return {
        "cs-base-station": profile(
            "cs-base-station",
            NodeRole.GATEWAY,
            base_station_radio("rf0", ACCESS_BAND, tx_power_dbm=30.0, **ACCESS_TDMA),
        ),
        "cs-pedestrian": profile(
            "cs-pedestrian",
            NodeRole.TERMINAL,
            terminal_radio,
            mobility=straight_line((WALK_SPEED_MPS, 0.0, 0.0)),
        ),
        "cs-fixed-terminal": profile("cs-fixed-terminal", NodeRole.TERMINAL, terminal_radio),
    }


def build_campus_small_scenario() -> ScenarioSpec:
    """The park's network: Pedestrian A and Terminal B send to the base station, which answers A."""
    nodes = (
        node(
            _BASE_STATION_ID,
            "cs-base-station",
            _base_station_position(),
            _SUBNET,
            metadata={"terminal_type": "base_station"},
        ),
        node(
            _PEDESTRIAN_ID,
            "cs-pedestrian",
            _LOOP[0],
            _SUBNET,
            metadata={
                "terminal_type": "pedestrian",
                "route_id": _LOOP_ID,
                "speed_mps": str(WALK_SPEED_MPS),
            },
        ),
        node(
            _FIXED_TERMINAL_ID,
            "cs-fixed-terminal",
            _FIXED_TERMINAL_POSITION,
            _SUBNET,
            metadata={"terminal_type": "fixed"},
        ),
    )
    links = (
        *access_pair(_PEDESTRIAN_ID, _BASE_STATION_ID),
        *access_pair(_FIXED_TERMINAL_ID, _BASE_STATION_ID),
    )
    flows: tuple[TrafficFlowSpec, ...] = (
        flow(
            "pedestrian-a-up",
            _PEDESTRIAN_ID,
            _BASE_STATION_ID,
            rate_pps=5.0,
            stop_s=DURATION_S,
            poisson=True,
            mcs=UPLINK_MCS,
        ),
        flow(
            "terminal-b-up",
            _FIXED_TERMINAL_ID,
            _BASE_STATION_ID,
            rate_pps=2.0,
            stop_s=DURATION_S,
            mcs=UPLINK_MCS,
        ),
        flow("bs-1-down", _BASE_STATION_ID, _PEDESTRIAN_ID, rate_pps=2.0, stop_s=DURATION_S),
    )
    return scenario(
        SCENARIO_ID,
        duration_s=DURATION_S,
        path_loss_exponent=3.0,
        profiles=campus_small_profiles().values(),
        nodes=nodes,
        links=links,
        flows=flows,
        base_seed=SEED,
    )


def build_campus_small_bundle(venue: TwinVenue | None = None) -> TwinSceneBundle:
    """The park as a scene: Pedestrian A's walk, with readings taken of A and of Terminal B."""
    venue = venue if venue is not None else build_campus_small_venue()
    readings: Sequence[TimelineAction] = (
        TimelineAction(
            action_id="sample-a-10",
            kind="sample",
            at_s=10.0,
            target_id=_PEDESTRIAN_ID,
            params={"metric": "sinr_db"},
        ),
        TimelineAction(
            action_id="sample-b-20",
            kind="sample",
            at_s=20.0,
            target_id=_FIXED_TERMINAL_ID,
            params={"metric": "rx_power_dbm"},
        ),
        TimelineAction(
            action_id="sample-a-30",
            kind="sample",
            at_s=30.0,
            target_id=_PEDESTRIAN_ID,
            params={"metric": "sinr_db"},
        ),
    )
    return TwinSceneBundle(
        bundle_id=BUNDLE_ID,
        name="小园区：行人 A 环绕中心楼",
        description="Pedestrian A walks around the central building while Terminal B stands"
        " still. A reading is taken of each as A passes behind the building.",
        venue=TwinVenueRef(
            venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
        ),
        scenario=build_campus_small_scenario(),
        timeline_actions=tuple(readings),
        binding_map=BindingMap(
            raw_to_node_id={"A": _PEDESTRIAN_ID, "B": _FIXED_TERMINAL_ID},
            raw_to_interface_id={"rf": "rf0"},
            raw_time_origin_iso="2026-11-18T09:00:00.000Z",
        ),
    )
