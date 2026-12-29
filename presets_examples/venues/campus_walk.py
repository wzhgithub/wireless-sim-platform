"""步行园区 — the campus of the reference page 课题四, as the page's own code lays it out: one
station on a mast, a pedestrian who walks 80 m, a terminal that stands still, and one building
between them (the record's Q25 and the convention of Round 2: the page's scene is the engine's
reference case, made into one ``Twin Venue`` and one ``Scenario Preset``).

Where the geometry comes from
-----------------------------
The place is the reference page ``课题四_三维园区行人与虚拟终端业务孪生.html`` under
``docs/reference/twin-console/`` (ADR-0014). Unlike the park, the page embeds no venue document:
its place is drawn by hand-written code. Thirteen campus buildings, six cars and eight benches
are literals there, twelve lamps are placed by one line, and its 118 trees and the ring of thirty
buildings around the campus are drawn from a seeded generator. Everything below is copied from
the page or replays its generator, so nothing here reads the page when the module is imported:
the gateway's image carries the package and not ``docs/``. The tests under
``tests/test_twin_store/`` hold this module to the page.

The page's frame is ``(along the street, height, depth)``. The venue's is ``(x, y, height)``: x
is the page's first coordinate, and a thing's y here is the negative of its depth there, as it is
for the park of the other reference page. The station's mast stands at the origin.

What the venue document holds, and what it cannot
-------------------------------------------------
The document holds the buildings, the roads, the grass, the trees, the mast and the pedestrian's
walk. The venue contract has no kind for a car, a lamp or a bench, so those are kept here as data
(:data:`CARS`, :data:`LAMPS`, :data:`BENCHES`), in the venue's frame, for the day it has; the
sidewalks and paved lots the page paints have no kind either and are not kept.

The network
-----------
The network is the page's: a station whose antenna stands 15 m up the mast, Pedestrian A, who
walks 80 m along the depth of 80 m at 1.6 m/s with a terminal 1.5 m above the ground, and Terminal
B, which stands still at (-48, 1.5, 45) in the page's frame. Each sends uplink to the station and
the station answers each of them.

The page schedules its uplink slot by slot, 50 Physical Resource Blocks a slot, and hands each
group of ten to Pedestrian A or Terminal B in turn: alike, or with two turns of A to one of B. Two
scenes run that network. The one the platform ships keeps the page's turns as fixed turns of the
engine's own TDMA frame: every second slot is an uplink slot and the station sends downlink in the
slots between, as the page alternates its slots; of the uplink slots the two terminals take five
each in ten. The ``Scenario Preset`` ``presets_examples/campus_walk.yaml`` holds the same profiles
and, beside them, the turn that favours the pedestrian.

The other scene runs the page's own kind of scheduler, the uplink a station grants
(``mac.ul_grant.v1``): the station divides each slot of 1 ms into the page's 50 blocks and grants
them to whichever terminal has something to send, by an equal turn (``rr``) or by proportionally
fair order (``pf``). A slot holds two of the page's packets where a turn of the frame carries one.
:func:`build_campus_walk_granted_scenario` builds it for either order, on the profiles of
:func:`campus_walk_granted_profiles`.

The page has A send six packets of 100 bytes a millisecond up and one down, and B five up and two
down. The engine sends one packet a turn, so the scene keeps the page's proportions and its load —
A asks for a fifth more than the equal turn carries, B for exactly its turn — at the engine's scale.

The loss of a link
------------------
The page loses ``43 + 30·log10(d)`` dB over a clear path and 16 dB more behind the building. The
first is a log-distance law of exponent 3 from one metre, and that is the law the scene gives the
engine's own propagation, which follows the pedestrian as it walks. The engine's own propagation
has no blockage in it: a building's cost reaches the engine only as a channel trace made before the
run. The scene this module ships to the Digital Twin runs the walk under the page's law of
distance alone. The two examples under ``scenarios_examples/`` carry the blockage as well: they
bind the built-in ray caster, which casts a ray for each link at every sample time from where the
pedestrian then stands. The preset's tests check the blockage at three stations of the walk, where
the pedestrian stands still (``tests/test_engine_ref_twin/test_campus_walk_stations.py``), and in
one run of the walk (``tests/test_engine_ref_twin/test_campus_walk_blockage.py``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import NamedTuple

from presets_examples.venues._common import (
    Band,
    Position,
    access_pair,
    building,
    column,
    flow,
    model,
    node,
    profile,
    radio,
    route,
    scenery,
    snap,
)
from wsim.contracts import (
    BindingMap,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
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
from wsim.store import SeededRng

VENUE_ID = "campus-walk"
VENUE_NAME = "步行园区"
VENUE_VERSION = "1.0.0"
BUNDLE_ID = VENUE_ID

#: The page's seed, its ``standard.seed``: the only seed it names. The losses of the walls of its
#: buildings, which the page does not give, are drawn from the venue's own stream that starts here.
VENUE_SEED = 42

#: Every built-in scene runs a minute, which is six hundred statistics windows of 100 ms. The walk
#: takes the page's 50 s; the pedestrian then stands at the end of it.
DURATION_S = 60.0

#: Band n78, as one 20 MHz block of it, the band every built-in place uses.
ACCESS_BAND: Band = (3.5e9, 20e6)

#: How fast Pedestrian A walks, and how far: the page's 80 m at 1.6 m/s.
WALK_SPEED_MPS = 1.6
WALK_LENGTH_M = 80.0
#: Where the page measures a terminal: 1.5 m above the ground.
TERMINAL_HEIGHT_M = 1.5

#: Where the station's antenna stands: the page's ``tower``, 15 m up the mast at the origin.
STATION_POSITION: Position = (0.0, 0.0, 15.0)
#: Where Terminal B stands: the page's ``still``.
FIXED_TERMINAL_POSITION: Position = (-48.0, -45.0, TERMINAL_HEIGHT_M)
#: Where Pedestrian A sets out: the west end of the walk.
WALK_START: Position = (-40.0, -80.0, TERMINAL_HEIGHT_M)

#: Where of the walk the page has A behind the central building: from 16 m west of the mast to
#: 16 m east of it. By the page's own ``clipBox``, the ray from the antenna to A meets the
#: building's near face — 30 m of the 80 m along — at three eighths of A's x, and that point is
#: within the building's half-width of 6 m while A is within 16 m of the mast. The page counts
#: the two instants at which the ray only grazes the building's edge; a ray caster that wants a
#: crossing does not, and a walking terminal passes each of them.
BEHIND_FROM_X = -16.0
BEHIND_TO_X = 16.0
#: The same stretch by the clock of the walk: A sets out from x = -40 at 1.6 m/s, so it is from
#: 15 s to 35 s of the walk.
BEHIND_FROM_S = (BEHIND_FROM_X - WALK_START[0]) / WALK_SPEED_MPS
BEHIND_TO_S = (BEHIND_TO_X - WALK_START[0]) / WALK_SPEED_MPS

#: What the page charges a path that crosses the building between the station and a terminal.
BLOCKAGE_LOSS_DB = 16.0

#: The page's law of distance, ``43 + 30·log10(d)`` dB: a log-distance law of exponent 3 from
#: one metre, where the loss is 43 dB.
PAGE_PATH_LOSS: Mapping[str, float] = {
    "exponent": 3.0,
    "reference_distance_m": 1.0,
    "reference_loss_db": 43.0,
}

#: The frame the scene shares the band by: twenty slots of a millisecond. The even slots are
#: uplink slots, the odd ones the station's.
FRAME: Mapping[str, object] = {"frame_duration_s": 0.02, "slots_per_frame": 20}
#: The uplink slots of Pedestrian A and of Terminal B under the turn that treats them alike.
PEDESTRIAN_SLOTS: tuple[int, ...] = (0, 4, 8, 12, 16)
FIXED_TERMINAL_SLOTS: tuple[int, ...] = (2, 6, 10, 14, 18)
STATION_SLOTS: tuple[int, ...] = tuple(range(1, 20, 2))
#: The uplink slots under the turn that favours the pedestrian: three of A to two of B, where the
#: page's weighted policy takes two groups of A to one of B.
PEDESTRIAN_FIRST_SLOTS: tuple[int, ...] = (0, 2, 6, 8, 12, 14)
FIXED_SECOND_SLOTS: tuple[int, ...] = (4, 10, 16, 18)

#: A packet carries the page's 100 bytes, in the modulation that leaves a clean link clean and a
#: blocked one impaired.
PACKET_BYTES = 100
MCS = 2

#: What the terminals and the station transmit with: a handset's nominal power, and the platform's
#: own base-station antenna on the mast.
TERMINAL_TX_POWER_DBM = 23.0
STATION_TX_POWER_DBM = 23.0
#: The platform's base-station antenna: 15 dBi at its peak and 120 degrees wide, pointed straight
#: down from the mast. (In the engine's frame, where z is up, that is an elevation of -90 degrees.)
STATION_ANTENNA: Mapping[str, float] = {
    "pointing_el_deg": -90.0,
    "max_gain_db": 15.0,
    "beamwidth_3db_deg": 120.0,
    "front_to_back_db": 20.0,
}

#: The page's traffic, in packets a millisecond: A sends six up and one down, B five up and two
#: down. A terminal of the engine sends one packet a turn, so the scene asks for the same load at
#: the engine's scale: the equal turn carries a terminal five packets in twenty milliseconds, and
#: A asks for a fifth more than that, as it does of the page's turn.
PAGE_PACKETS_PER_MS: Mapping[str, float] = {"a-up": 6.0, "a-down": 1.0, "b-up": 5.0, "b-down": 2.0}
#: The packets a second the scene asks of each uplink under the equal turn.
UPLINK_A_PPS = 300.0
UPLINK_B_PPS = 250.0
DOWNLINK_A_PPS = 50.0
DOWNLINK_B_PPS = 100.0

_SUBNET = "cw-air"
_STATION_ID = "gnb-01"
_PEDESTRIAN_ID = "pedestrian-a"
_FIXED_TERMINAL_ID = "terminal-b"
_WALK_ID = "pedestrian-a-walk"

#: The venue's bounds. The ring stands about the point (0, -30) of the venue, 125 m to 165 m from
#: it, so the bounds reach 192 m from that point on the ground, 64 m above it and to the ground.
BOUNDS_M: tuple[float, float, float, float, float, float] = (
    -192.0,
    192.0,
    -222.0,
    162.0,
    0.0,
    64.0,
)

# -- what the page draws -----------------------------------------------------------

#: The thirteen campus buildings of the page, as it lists them: ``(x, depth, width, depth extent,
#: height)``, in its own frame.
_CAMPUS: tuple[tuple[float, float, float, float, float], ...] = (
    (-36.0, 17.0, 20.0, 12.0, 11.0),
    (-77.0, 20.0, 16.0, 26.0, 26.0),
    (35.0, 16.0, 23.0, 13.0, 16.0),
    (77.0, 36.0, 22.0, 30.0, 21.0),
    (83.0, -17.0, 26.0, 18.0, 30.0),
    (-46.0, -38.0, 27.0, 21.0, 15.0),
    (6.0, -42.0, 32.0, 18.0, 25.0),
    (42.0, -46.0, 19.0, 33.0, 19.0),
    (-92.0, 77.0, 20.0, 24.0, 14.0),
    (92.0, 88.0, 26.0, 24.0, 15.0),
    (-83.0, -38.0, 15.0, 15.0, 27.0),
    (19.0, 111.0, 28.0, 12.0, 9.0),
    (-23.0, 112.0, 31.0, 14.0, 10.0),
)

#: The building that occludes: 12 m by 18 m and 12 m high, centred where the page centres it.
_CENTRE_BUILDING: tuple[float, float, float, float, float] = (0.0, 39.0, 12.0, 18.0, 12.0)

#: The mast of the station: its diameter and its height, as the page draws it.
_MAST_DIAMETER_M = 0.84
_MAST_HEIGHT_M = 16.0

#: The roads of the page's ground: a 12.76 m carriageway on each line it paints, 240 m long.
_ROAD_WIDTH_M = 12.76
_ROAD_LENGTH_M = 240.0
#: The two roads that run down the ground, at these x.
_ROADS_DOWN_X: tuple[float, float] = (-59.0, 59.0)
#: The three that run across it, at these depths.
_ROADS_ACROSS_DEPTH: tuple[float, float, float] = (-11.0, 64.0, 117.0)
#: The page's ground: 240 m by 240 m of grass from x = -120 and depth -85.
_GROUND_CENTRE: tuple[float, float] = (0.0, -35.0)
_GROUND_SIZE_M = 240.0

#: The seed the page grows its trees with, and the one it draws its ring of buildings with.
_TREE_SEED = 129
_RING_SEED = 969
_RING_COUNT = 30
_RING_CENTRE_DEPTH = 30.0
_RING_RADIUS_M = (125.0, 165.0)


def to_venue(x: float, depth: float) -> tuple[float, float]:
    """A point of the page's ground, by its frame, in the venue's frame: the same x, and the
    depth with its sign turned."""
    return float(x), -float(depth)


class _PageRandom:
    """The page's generator, replayed: a 32-bit linear congruential one that returns the state it
    reaches over 2^32, as the page's ``rnd()`` does."""

    __slots__ = ("_state",)

    def __init__(self, seed: int) -> None:
        self._state = seed

    def next(self) -> float:
        self._state = (1664525 * self._state + 1013904223) % 4294967296
        return self._state / 4294967296.0


def _js_round(value: float) -> int:
    """Half rounded up, as JavaScript rounds; Python rounds half to even."""
    return math.floor(value + 0.5)


def _window_draws(width: float, depth: float, height: float, *, main: bool) -> int:
    """How many times the page's ``block()`` draws a random number for a building: twice for its
    colours, then once for every window of every floor."""
    floors = max(1, _js_round(height / 3.6))
    draws = 0 if main else 2
    for _ in range(floors):
        for side in range(4):
            across = depth if side % 2 else width
            draws += math.floor(across / (1.64 if main else 3.2))
    return draws


def trees() -> tuple[tuple[float, float, float, float], ...]:
    """The trees the page grows, as ``(x, depth, crown radius, height)`` in its own frame.

    The page plants them in four passes along its streets and lawns, each at a jittered place and
    with a jittered size drawn from its generator in the order it draws them.
    """
    random = _PageRandom(_TREE_SEED)
    grown: list[tuple[float, float, float, float]] = []

    def plant(x: float, depth: float, scale: float = 1.0) -> None:
        radius = scale * (1.52 + random.next() * 0.84)
        height = scale * (4.1 + random.next() * 2.4)
        grown.append((x, depth, radius, height))

    x = -49.0
    while x < 55.0:
        if abs(x) > 6:
            plant(x, 54.0 + random.next() * 0.6, 0.88)
        if abs(x) > 4 and abs(x + 46.0) > 6:
            plant(x + 2.0, 72.8 + random.next() * 0.65, 0.84)
        if abs(x) > 4:
            plant(x, -3.1, 1.08)
        plant(x + 1.0, 89.5 + random.next() * 1.7, 1.05)
        x += 8.5
    for x in (-20.0, 20.0, -49.0, 49.0):
        for depth in (12.0, 26.0, 35.0, 45.0):
            if not (x == -49.0 and depth > 30.0):
                plant(x + (random.next() - 0.5) * 5.0, depth)
    for x in (-32.0, -27.0, -23.0, 23.0, 27.0, 34.0):
        plant(x, 34.0 + random.next() * 3.0)
        if x > 0:
            plant(x + 1.0, 42.0 + random.next() * 6.0)
    for index in range(12):
        for sign in (-1.0, 1.0):
            plant(sign * (68.0 + random.next() * 2.0), index * 9.0 - 15.0, 1.14)
            plant(index * 9.0 - 51.0, -24.0 if sign == -1.0 else 98.0)
    return tuple(grown)


def ring_buildings() -> tuple[tuple[float, float, float, float, float], ...]:
    """The thirty buildings the page sets around its campus, as ``(x, depth, width, depth extent,
    height)`` in its own frame.

    It draws them after it has drawn the thirteen campus buildings, from the same generator, so
    the generator is first taken past every number those buildings drew.
    """
    random = _PageRandom(_RING_SEED)
    for _x, _depth, width, extent, height in _CAMPUS:
        for _ in range(_window_draws(width, extent, height, main=False)):
            random.next()
    drawn = []
    for index in range(_RING_COUNT):
        radius = 125.0 + random.next() * 40.0
        angle = index * 2.0 * math.pi / _RING_COUNT
        height = 10.0 + random.next() * 37.0
        width = 12.0 + random.next() * 27.0
        extent = 11.0 + random.next() * 18.0
        drawn.append(
            (
                snap(radius * math.sin(angle)),
                snap(_RING_CENTRE_DEPTH + radius * math.cos(angle)),
                snap(width),
                snap(extent),
                # Two decimals, so that half the height is a number of three: the building's
                # centre is half its height up, and its foot stays exactly on the ground.
                snap(height, 2),
            )
        )
    return tuple(drawn)


# -- the furniture the venue document has no kind for --------------------------------


class Placed(NamedTuple):
    """Something the page draws at a point of its ground: where, in the venue's frame."""

    x: float
    y: float


class Car(NamedTuple):
    """A car the page parks on its ground: where it stands, in the venue's frame, and the colour
    the page paints it."""

    x: float
    y: float
    colour: str


#: The six cars the page parks, by the page's numbers and colours.
CARS: tuple[Car, ...] = (
    Car(-34.0, -62.5, "#5379a8"),
    Car(-15.0, -68.5, "#e5eeeb"),
    Car(20.0, -65.65, "#344d68"),
    Car(41.0, -59.6, "#e9e7e1"),
    Car(22.0, 13.0, "#d4e2e5"),
    Car(-2.0, 8.0, "#566c80"),
)
#: The twelve lamps the page plants: six along the depth of 71.45, each with another two metres
#: east of it along the depth of 56.8.
LAMPS: tuple[Placed, ...] = tuple(
    Placed(*to_venue(lamp_x, depth))
    for lamp_x in (-44.0, -25.0, -9.0, 9.0, 25.0, 44.0)
    for lamp_x, depth in ((lamp_x, 71.45), (lamp_x + 2.0, 56.8))
)
#: The eight benches the page sets out.
BENCHES: tuple[Placed, ...] = tuple(
    Placed(*to_venue(x, depth))
    for x, depth in (
        (-32.0, 76.15),
        (-12.0, 76.15),
        (12.0, 76.15),
        (32.0, 76.15),
        (-46.0, 43.4),
        (-26.0, 51.0),
        (27.0, 31.0),
        (9.0, 51.0),
    )
)


# -- the venue ---------------------------------------------------------------------


def campus_buildings() -> tuple[VenueObstacle, ...]:
    """The thirteen campus buildings, the one in the centre that occludes, and the thirty of the
    ring, each where the page puts it and with its footprint and height.

    The page fixes the loss of one building only: the one that occludes costs a wave 16 dB. The
    others draw theirs from the venue's seeded stream, building by building in the page's order,
    so a building keeps its loss whatever else is built after it.
    """
    walls = SeededRng(VENUE_SEED, f"venue/{VENUE_ID}/walls")
    campus = tuple(
        building(
            f"campus-{index:02d}",
            "园区楼",
            *to_venue(x, depth),
            width,
            extent,
            height,
            attenuation_db=snap(walls.uniform(10.0, 18.0), 1),
        )
        for index, (x, depth, width, extent, height) in enumerate(_CAMPUS, start=1)
    )
    x, depth, width, extent, height = _CENTRE_BUILDING
    centre = building(
        "centre-building",
        "中心楼",
        *to_venue(x, depth),
        width,
        extent,
        height,
        attenuation_db=BLOCKAGE_LOSS_DB,
    )
    ring = tuple(
        building(
            f"ring-{index:02d}",
            "外围楼",
            *to_venue(x, depth),
            width,
            extent,
            height,
            attenuation_db=snap(walls.uniform(10.0, 18.0), 1),
        )
        for index, (x, depth, width, extent, height) in enumerate(ring_buildings(), start=1)
    )
    return (*campus, centre, *ring)


def station_mast() -> VenueObstacle:
    """The mast the station stands on: a thin column at the origin that costs a wave nothing, as
    the page lets nothing but the central building block a link."""
    return column(
        "station-mast",
        "基站天线杆",
        0.0,
        0.0,
        _MAST_DIAMETER_M,
        _MAST_HEIGHT_M,
        attenuation_db=0.0,
    )


def _roads() -> tuple[VenueSceneryItem, ...]:
    def road(scenery_id: str, x: float, y: float, across: float, along: float) -> VenueSceneryItem:
        return scenery(
            scenery_id,
            "road",
            position=(x, y, 0.0),
            size=(across, along, 0.0),
            attributes={"lanes": "4"},
        )

    down = tuple(
        road(f"road-down-{index}", x, _GROUND_CENTRE[1], _ROAD_WIDTH_M, _ROAD_LENGTH_M)
        for index, x in enumerate(_ROADS_DOWN_X)
    )
    across = tuple(
        road(
            f"road-across-{index}",
            _GROUND_CENTRE[0],
            -depth,
            _ROAD_LENGTH_M,
            _ROAD_WIDTH_M,
        )
        for index, depth in enumerate(_ROADS_ACROSS_DEPTH)
    )
    return (*down, *across)


def _scenery() -> tuple[VenueSceneryItem, ...]:
    ground = scenery(
        "ground",
        "green",
        "园区草坪",
        position=(*_GROUND_CENTRE, 0.0),
        size=(_GROUND_SIZE_M, _GROUND_SIZE_M, 0.0),
    )
    grown = tuple(
        scenery(
            f"tree-{index:03d}",
            "tree",
            position=(snap(x), snap(-depth), 0.0),
            # As wide as the crowns the page draws on either side of its trunk, as deep as the
            # farthest of them reaches behind it, and as tall as its top crown.
            size=(snap(2.32 * radius, 2), snap(1.92 * radius, 2), snap(height, 3)),
        )
        for index, (x, depth, radius, height) in enumerate(trees())
    )
    label = scenery("label-park", "label", VENUE_NAME, position=(0.0, 62.0, 0.0))
    return (ground, *_roads(), *grown, label)


def build_campus_walk_venue() -> TwinVenue:
    """The walking campus: its buildings, the ring around them, its roads, grass and trees, the
    station's mast and the pedestrian's walk."""
    return TwinVenue(
        venue_id=VENUE_ID,
        version=VENUE_VERSION,
        name=VENUE_NAME,
        kind=VenueKind.CAMPUS_3D,
        seed=VENUE_SEED,
        description="按参考页面「课题四」的代码重建的园区："
        "一座基站立在原点的天线杆上，天线离地 15 m；"
        "行人 A 沿着一条 80 m 长的路行走，固定终端 B 站在 "
        # In the venue's frame, where the page's depth is turned round; the page has (-48, 45).
        f"({FIXED_TERMINAL_POSITION[0]:g}, {FIXED_TERMINAL_POSITION[1]:g})；"
        "园区里有 13 栋楼，正中的中心楼高 12 m，只有它遮挡链路；"
        "外围有 30 栋楼围成一圈。",
        bounds_m=BOUNDS_M,
        coordinate_system=VenueCoordinateSystem(
            origin_note="The station's mast is (0, 0), as in the reference page: x runs along the"
            " page's street and y is the negative of the page's depth, in metres."
        ),
        obstacles=(*campus_buildings(), station_mast()),
        scenery=_scenery(),
        routes=(
            route(
                _WALK_ID,
                "行人 A 的步行路线",
                ((*to_venue(-40.0, 80.0), 0.0), (*to_venue(40.0, 80.0), 0.0)),
                speed_mps=WALK_SPEED_MPS,
            ),
        ),
    )


# -- the network -------------------------------------------------------------------


def _station_radio() -> RadioInterfaceSpec:
    return radio(
        "rf0",
        ACCESS_BAND,
        tx_power_dbm=STATION_TX_POWER_DBM,
        antenna="ant.directional.v1",
        antenna_params=STATION_ANTENNA,
        # A slot table is a list in the scenario, as the primitive's schema wants it.
        mac_params={**FRAME, "tx_slots": list(STATION_SLOTS)},
    )


def _terminal_radio(tx_slots: Sequence[int]) -> RadioInterfaceSpec:
    return radio(
        "rf0",
        ACCESS_BAND,
        tx_power_dbm=TERMINAL_TX_POWER_DBM,
        mac_params={**FRAME, "tx_slots": list(tx_slots)},
    )


def _walking() -> ModelSpecRef:
    return model(
        "mob.waypoints.v1",
        waypoints_m=[[0.0, 0.0, 0.0], [WALK_LENGTH_M, 0.0, 0.0]],
        speed_mps=WALK_SPEED_MPS,
        closed_loop=False,
    )


def campus_walk_profiles() -> dict[str, NodeProfile]:
    """The five ``Node Profile``s of the scene: the station, and Pedestrian A and Terminal B under
    each of the two turns — ``cw-pedestrian`` with ``cw-fixed-terminal`` for the turn that treats
    the two alike, and ``cw-pedestrian-first`` with ``cw-fixed-second`` for the turn that favours
    the pedestrian."""
    return {
        "cw-base-station": profile("cw-base-station", NodeRole.GATEWAY, _station_radio()),
        "cw-pedestrian": profile(
            "cw-pedestrian",
            NodeRole.TERMINAL,
            _terminal_radio(PEDESTRIAN_SLOTS),
            mobility=_walking(),
        ),
        "cw-fixed-terminal": profile(
            "cw-fixed-terminal", NodeRole.TERMINAL, _terminal_radio(FIXED_TERMINAL_SLOTS)
        ),
        "cw-pedestrian-first": profile(
            "cw-pedestrian-first",
            NodeRole.TERMINAL,
            _terminal_radio(PEDESTRIAN_FIRST_SLOTS),
            mobility=_walking(),
        ),
        "cw-fixed-second": profile(
            "cw-fixed-second", NodeRole.TERMINAL, _terminal_radio(FIXED_SECOND_SLOTS)
        ),
    }


#: The profile each terminal takes under each turn: the pedestrian's and the fixed terminal's.
PROFILES_OF_THE_TURN: Mapping[str, tuple[str, str]] = {
    "alike": ("cw-pedestrian", "cw-fixed-terminal"),
    "pedestrian_first": ("cw-pedestrian-first", "cw-fixed-second"),
}
#: The id of the scene's scenario under each turn.
SCENARIO_IDS: Mapping[str, str] = {
    "alike": "campus-walk",
    "pedestrian_first": "campus-walk-pedestrian-first",
}

#: The uplink a station grants, as the engine names it, and the two orders it grants in: ``rr``, an
#: equal turn, which is the page's alike turn (等权轮询), and ``pf``, by proportional fairness.
UL_GRANT_MAC = "mac.ul_grant.v1"
GRANTED_SCHEDULERS: tuple[str, ...] = ("rr", "pf")
#: A slot of the granted uplink and the blocks the station divides it into: the page's own numbers.
GRANTED_SLOT_S = 0.001
GRANTED_TOTAL_PRBS = 50
#: How the scene on the granted uplink is named under each order.
GRANTED_NAMES: Mapping[str, str] = {"rr": "等权轮询", "pf": "比例公平"}

#: The profile the station of the shipped scene mounts.
_STATION_PROFILE = "cw-base-station"
#: The profile ids of the scene on the granted uplink: the station that grants, and the pedestrian
#: and the fixed terminal that wait for its grants.
GRANTING_STATION_PROFILE = "cw-granting-station"
GRANTED_PEDESTRIAN_PROFILE = "cw-granted-pedestrian"
GRANTED_FIXED_PROFILE = "cw-granted-fixed-terminal"


def _granting_station_radio(scheduler: str) -> RadioInterfaceSpec:
    """The station's radio on the granted uplink: it grants the page's 50 blocks of each slot by
    ``scheduler``."""
    return radio(
        "rf0",
        ACCESS_BAND,
        tx_power_dbm=STATION_TX_POWER_DBM,
        antenna="ant.directional.v1",
        antenna_params=STATION_ANTENNA,
        mac=UL_GRANT_MAC,
        mac_params={
            "scheduler": scheduler,
            "total_prbs": GRANTED_TOTAL_PRBS,
            "slot_duration_s": GRANTED_SLOT_S,
        },
    )


def _granted_terminal_radio() -> RadioInterfaceSpec:
    """A terminal's radio on the granted uplink. It names no slot and no order of its own: they are
    the station's, and a terminal sends only with a grant."""
    return radio("rf0", ACCESS_BAND, tx_power_dbm=TERMINAL_TX_POWER_DBM, mac=UL_GRANT_MAC)


def campus_walk_granted_profiles(scheduler: str = "rr") -> dict[str, NodeProfile]:
    """The three ``Node Profile`` s of the scene on an uplink the station grants: the station, which
    grants by ``scheduler`` — ``"rr"`` by an equal turn or ``"pf"`` by proportional fairness — and
    Pedestrian A and Terminal B, which send uplink only with its grants."""
    return {
        GRANTING_STATION_PROFILE: profile(
            GRANTING_STATION_PROFILE, NodeRole.GATEWAY, _granting_station_radio(scheduler)
        ),
        GRANTED_PEDESTRIAN_PROFILE: profile(
            GRANTED_PEDESTRIAN_PROFILE,
            NodeRole.TERMINAL,
            _granted_terminal_radio(),
            mobility=_walking(),
        ),
        GRANTED_FIXED_PROFILE: profile(
            GRANTED_FIXED_PROFILE, NodeRole.TERMINAL, _granted_terminal_radio()
        ),
    }


def _network(station: str, pedestrian: str, fixed: str) -> dict[str, HeterogeneousNodeSpec]:
    """The page's three nodes, each mounting the profile named for it: the station on the mast,
    Pedestrian A at the west end of its walk and Terminal B where the page stands it."""
    return {
        item.node_id: item
        for item in (
            node(
                _STATION_ID,
                station,
                STATION_POSITION,
                _SUBNET,
                metadata={"terminal_type": "base_station"},
            ),
            node(
                _PEDESTRIAN_ID,
                pedestrian,
                WALK_START,
                _SUBNET,
                metadata={
                    "terminal_type": "pedestrian",
                    "route_id": _WALK_ID,
                    "speed_mps": str(WALK_SPEED_MPS),
                },
            ),
            node(
                _FIXED_TERMINAL_ID,
                fixed,
                FIXED_TERMINAL_POSITION,
                _SUBNET,
                metadata={"terminal_type": "fixed"},
            ),
        )
    }


def _links() -> dict[str, LogicalLinkSpec]:
    """Each terminal joined to the station both ways: an uplink and a downlink."""
    return {
        link.link_id: link
        for link in (
            *access_pair(_PEDESTRIAN_ID, _STATION_ID),
            *access_pair(_FIXED_TERMINAL_ID, _STATION_ID),
        )
    }


def _traffic() -> dict[str, TrafficFlowSpec]:
    """The page's traffic at the engine's scale, each flow to the station or from it."""
    return {
        item.flow_id: item
        for item in (
            flow(
                "a-up",
                _PEDESTRIAN_ID,
                _STATION_ID,
                rate_pps=UPLINK_A_PPS,
                stop_s=DURATION_S,
                packet_size_bytes=PACKET_BYTES,
                mcs=MCS,
            ),
            flow(
                "b-up",
                _FIXED_TERMINAL_ID,
                _STATION_ID,
                rate_pps=UPLINK_B_PPS,
                stop_s=DURATION_S,
                packet_size_bytes=PACKET_BYTES,
                mcs=MCS,
            ),
            flow(
                "a-down",
                _STATION_ID,
                _PEDESTRIAN_ID,
                rate_pps=DOWNLINK_A_PPS,
                stop_s=DURATION_S,
                packet_size_bytes=PACKET_BYTES,
                mcs=MCS,
            ),
            flow(
                "b-down",
                _STATION_ID,
                _FIXED_TERMINAL_ID,
                rate_pps=DOWNLINK_B_PPS,
                stop_s=DURATION_S,
                packet_size_bytes=PACKET_BYTES,
                mcs=MCS,
            ),
        )
    }


def _page_network(
    scenario_id: str, profiles: Mapping[str, NodeProfile], mounted: tuple[str, str, str]
) -> ScenarioSpec:
    """The page's network run by the engine under the page's law of distance. The station, the
    pedestrian and the fixed terminal mount the three profiles that ``mounted`` names, taken from
    ``profiles``."""
    return ScenarioSpec(
        scenario_id=scenario_id,
        duration_s=DURATION_S,
        environment=EnvironmentSpec(propagation=model("prop.log_distance.v1", **PAGE_PATH_LOSS)),
        node_profiles=dict(profiles),
        nodes=_network(*mounted),
        logical_links=_links(),
        traffic_flows=_traffic(),
        base_seed=VENUE_SEED,
    )


def build_campus_walk_scenario(turn: str = "alike") -> ScenarioSpec:
    """The page's network run by the engine: Pedestrian A walks its route and Terminal B stands
    still, each sending uplink to the station, which answers each of them, under the page's law of
    distance.

    ``turn`` is ``"alike"`` for the turn that treats the two terminals alike, the scene the
    platform ships, or ``"pedestrian_first"`` for the turn that favours the pedestrian.
    """
    pedestrian, fixed = PROFILES_OF_THE_TURN[turn]
    return _page_network(
        SCENARIO_IDS[turn],
        campus_walk_profiles(),
        (_STATION_PROFILE, pedestrian, fixed),
    )


def build_campus_walk_granted_scenario(scheduler: str = "rr") -> ScenarioSpec:
    """The page's network on an uplink the station grants: the same three nodes, links and traffic
    as the shipped scene, with the station dividing each slot into the page's 50 blocks and granting
    them to the terminals that have something to send.

    ``scheduler`` is ``"rr"`` for an equal turn or ``"pf"`` for proportional fairness.
    """
    return _page_network(
        f"{VENUE_ID}-granted-{scheduler}",
        campus_walk_granted_profiles(scheduler),
        (GRANTING_STATION_PROFILE, GRANTED_PEDESTRIAN_PROFILE, GRANTED_FIXED_PROFILE),
    )


def _readings() -> tuple[TimelineAction, ...]:
    """A reading taken of each terminal as A passes behind the building, and of A again once it has
    passed it. A is behind the building from :data:`BEHIND_FROM_S` s to :data:`BEHIND_TO_S` s of its
    walk, by the page's own geometry; the first readings are taken in the middle of that stretch."""
    return (
        TimelineAction(
            action_id="sample-a-27",
            kind="sample",
            at_s=27.0,
            target_id=_PEDESTRIAN_ID,
            params={"metric": "sinr_db"},
        ),
        TimelineAction(
            action_id="sample-b-27",
            kind="sample",
            at_s=27.0,
            target_id=_FIXED_TERMINAL_ID,
            params={"metric": "rx_power_dbm"},
        ),
        TimelineAction(
            action_id="sample-a-45",
            kind="sample",
            at_s=45.0,
            target_id=_PEDESTRIAN_ID,
            params={"metric": "sinr_db"},
        ),
    )


def _bundle_over(venue: TwinVenue, scenario: ScenarioSpec, **named: str) -> TwinSceneBundle:
    """A scene of the campus made into a ``Twin Scene Bundle`` over ``venue``, with the readings of
    the walk and the map of the page's two names."""
    return TwinSceneBundle(
        venue=TwinVenueRef(
            venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
        ),
        scenario=scenario,
        timeline_actions=_readings(),
        binding_map=BindingMap(
            raw_to_node_id={"A": _PEDESTRIAN_ID, "B": _FIXED_TERMINAL_ID},
            raw_to_interface_id={"rf": "rf0"},
            raw_time_origin_iso="2026-11-18T09:00:00.000Z",
        ),
        **named,
    )


def build_campus_walk_bundle(venue: TwinVenue | None = None) -> TwinSceneBundle:
    """The page's scene: Pedestrian A's walk, with a reading taken of each terminal as A passes
    behind the building and of A again once it has passed it."""
    venue = venue if venue is not None else build_campus_walk_venue()
    return _bundle_over(
        venue,
        build_campus_walk_scenario(),
        bundle_id=BUNDLE_ID,
        name="步行园区：行人 A 从中心楼后走过",
        description="按参考页面「课题四」重建的步行园区：一座基站、沿路行走 80 m 的行人 A、"
        "站立不动的固定终端 B，各自向基站发送上行业务，基站再向它们发送下行数据。"
        "链路损耗按页面形式的对数距离模型由引擎计算；楼宇遮挡不由引擎自身的传播模型计算。",
    )


def build_campus_walk_granted_bundle(
    venue: TwinVenue | None = None, scheduler: str = "rr"
) -> TwinSceneBundle:
    """The page's scene on an uplink the station grants, in the order ``scheduler`` names (``"rr"``
    or ``"pf"``): the same walk and the same readings as the shipped scene, with the station
    granting the page's 50 blocks of each slot instead of the terminals taking fixed turns."""
    venue = venue if venue is not None else build_campus_walk_venue()
    return _bundle_over(
        venue,
        build_campus_walk_granted_scenario(scheduler),
        bundle_id=f"{BUNDLE_ID}-granted-{scheduler}",
        name=f"步行园区：基站调度上行（{GRANTED_NAMES[scheduler]}）",
        description="按参考页面「课题四」重建的步行园区，上行由基站逐时隙授予："
        "一座基站把每个时隙的 50 个物理资源块授予行人 A 与固定终端 B；"
        "行人 A 沿路行走 80 m，固定终端 B 站立不动；基站再向它们发送下行数据。"
        "链路损耗按页面形式的对数距离模型由引擎计算；楼宇遮挡不由引擎自身的传播模型计算。",
    )
