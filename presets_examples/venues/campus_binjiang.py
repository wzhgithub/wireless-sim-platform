"""滨江科创园 — the Binjiang science park as the reference page lays it out: a core of 63
buildings inside a backdrop of 249, five rooftop base stations and 200 terminals.

Where the geometry comes from
-----------------------------
The place is the reference page ``docs/reference/twin-console/数字孪生实验室_滨江科创园.html``
(ADR-0014). The page embeds its venue as one JSON document, the identifier ``riverfront-v1``, and
``scripts/extract_binjiang_venue.py`` copies that document into ``data/binjiang_riverfront.json``
beside this module. Everything below is built from the copy, so nothing reads the page when the
module is imported: the gateway's image carries the package and not ``docs/``. Running the script
again makes the copy from the page.

The page's frame is kept. The district's centre is the origin, x runs east and y runs north, in
metres. The page writes Z south, so a thing's y here is the negative of its z there.

What the document holds, and what the page only draws
-----------------------------------------------------
The document gives the streets of the core as lines (five across and six down), three parks by
their centres, every building's place, footprint and height, 1,474 trees, the five sites with the
roof each stands on, 32 routes and 200 terminals placed on them by a phase. The page draws the
rest into a ground texture and its three-dimensional scene; those measures are written below as
the constants the page draws them with: a street's 19 m carriageway, the street it paints through
its north backdrop, the river and its two bridges.

What the venue contract has no kind for is left out: the sidewalks, the paved lots and lawns inside
the blocks, the paths, the pond, the pitch and the plaza of the parks, the riverside promenade,
the railings and the street lamps, and the five facade styles of the buildings.

The network
-----------
The network is the park's as it was before the place was rebuilt. Of the 200 terminals, 144 are
pedestrians, 32 are vehicles and 24 are fixed cameras. The stations stand on the five sites of the
page, on a mast 4 m above the roof each site names.

A pedestrian walks the loop the page starts it on and a vehicle drives its ring, each from its own
place on its route, at the page's own speed for it, by the engine's waypoint mobility
(``mob.waypoints.v1``): the terminal's position is where the page starts it, and the corners of
its loop are kept as offsets from there, so the terminal goes round its loop and comes back to
where it began. Each pedestrian and vehicle therefore has a ``Node Profile`` of its own, named for
it, which also lets the twin change the speed of one terminal without touching another. A camera
stands where the page places it, 4.4 m up its pole.

Which station serves a terminal is still fixed when the scenario is built: a camera sends to the
base station nearest to it, and a pedestrian or a vehicle to the one that stays nearest to it over
the whole of its route during the run, and each keeps its station for the whole run. A handover
decided from the terminal's measurements by the engine's
A3 policy (``plugins_examples.handover_a3``) needs the engine to deliver a packet at whichever
gateway serves its sender: today a packet whose flow ends at one gateway and reaches another, as
one does after a handover, is forwarded towards its destination and recorded ``NO_ROUTE`` when no
path leads there, as none does between the park's stations. Until the engine settles that, the
park's scene binds no handover policy.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from presets_examples.venues._common import (
    Band,
    Position,
    along,
    base_station_radio,
    building,
    flow,
    link,
    loop_from,
    node,
    path_length,
    profile,
    radio,
    route,
    scenario,
    scenery,
    snap,
    waypoint_loop,
)
from wsim.contracts import (
    BindingMap,
    HeterogeneousNodeSpec,
    LogicalLinkSpec,
    ModelSpecRef,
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
#: The park was rebuilt from the reference page after it was first shipped as 1.0.0. The store
#: keeps a version of a venue for the content it was first stored with, so the rebuilt park is a
#: version of its own, and a store that holds the earlier one keeps it.
VENUE_VERSION = "2.0.0"
SCENARIO_ID = VENUE_ID
#: The scene of the rebuilt park, under a name of its own for the same reason as the version.
BUNDLE_ID = "campus-binjiang-riverfront"

#: The identifier of the reference page's document, and the copy of it shipped beside this module.
DOCUMENT_ID = "riverfront-v1"
_DATA_FILE = Path(__file__).resolve().parent / "data" / "binjiang_riverfront.json"

#: The seed the reference page generated the place with. The venue's own seeded stream — the
#: attenuation of the walls of its buildings — starts from it.
VENUE_SEED = 261218
#: The base seed of the park's scenario, as it has been: the arrivals of its traffic are drawn
#: from it, so the traffic is the same as before the place was rebuilt.
SEED = 42

#: Every built-in scene runs a minute, which is six hundred statistics windows of 100 ms.
DURATION_S = 60.0

#: The venue's bounds. On each axis they reach from the centre as far as the farthest building or
#: tree of the reference, rounded up to a multiple of 64 m, and as far on both sides of the
#: centre. The core the page bounds, 800 m by 576 m, is at their centre. The backdrop buildings
#: stand outside the core, from x = -855 to 695 and from z = -692 to 692, and the trees reach a
#: little farther still, to x = -866 and z = -708.
BOUNDS_M: tuple[float, float, float, float, float, float] = (
    -896.0,
    896.0,
    -768.0,
    768.0,
    0.0,
    128.0,
)

# -- what the page draws, which its document does not hold ----------------------

#: A street's carriageway as the page's ground draws it: 19 m wide, centred on the street's line.
#: The sidewalk on either side has no kind a venue holds.
STREET_WIDTH_M = 19.0

#: How far the edge of a block stands from the line of the street that bounds it: the carriageway
#: and a sidewalk on either side of it. A park fills its block up to this edge.
BLOCK_EDGE_M = 16.0

#: The river the page lays along the south of the core, from y = -496.5 to -319.5: 177 m of water,
#: written as its southern and its northern bank.
RIVER_Y_M = (-496.5, -319.5)

#: The street the page paints through its north backdrop, between the rows of backdrop buildings
#: the document places at z = -480 and z = -384. The document does not list it. Measured in the
#: page's ground texture, which draws four pixels to the metre, its two carriageways run from
#: z = -439.5 to -424, so its centre is 431.75 m north of the origin. It is drawn like the streets
#: of the core.
NORTH_BACKDROP_STREET_Y_M = 431.75

#: The two streets that cross the river, at x = -240 and x = 240, on bridges of this width.
BRIDGE_X_M = (-240.0, 240.0)
BRIDGE_WIDTH_M = 24.0

#: The strip of grass with trees that runs along the river's north bank, from y = -310.5 to
#: -297.5, written as its southern and its northern edge.
RIVERSIDE_GREEN_Y_M = (-310.5, -297.5)

#: What the page draws in each of its three parks, by the style each park is listed with.
PARK_FEATURES = ("湖面公园", "球场公园", "广场公园")

# -- the network ----------------------------------------------------------------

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

#: Where the page measures a terminal's antenna: 1.5 m up for a walker or a car, and 4.4 m for
#: a camera on its pole.
MOVER_HEIGHT_M = 1.5
CAMERA_HEIGHT_M = 4.4

_SUBNET = "bj-air"

#: How high a base station's antenna stands above the roof it is mounted on.
_MAST_HEIGHT_M = 4.0


# -- the reference document -----------------------------------------------------


def reference_document() -> dict[str, Any]:
    """The venue document of the reference page, as its copy beside this module holds it: the
    place by the page's own names and numbers, in the page's frame, where Z runs south."""
    shipped: dict[str, Any] = json.loads(_DATA_FILE.read_text(encoding="utf-8"))
    return shipped["venue"]


def to_venue(x: float, z: float) -> tuple[float, float]:
    """A point of the reference page, where Z runs south, in the venue's frame, where y runs
    north: the same east-west coordinate, and the north-south one with its sign turned."""
    north = -float(z)
    return float(x), 0.0 if north == 0.0 else north


def station_id(index: int) -> str:
    """The id of the base station on the page's ``index``-th site."""
    return f"bs-{index}"


# -- the venue ------------------------------------------------------------------


def park_buildings() -> tuple[VenueObstacle, ...]:
    """The 312 buildings of the reference — 63 in the core of the district and 249 around them as
    its backdrop — at the places, footprints and heights the page gives them.

    The page gives a building no material and no attenuation. As before the place was rebuilt,
    each building's attenuation is drawn from the venue's seeded stream, building by building in
    the page's order, so a building keeps its attenuation whatever else is built after it.
    """
    walls = SeededRng(VENUE_SEED, f"venue/{VENUE_ID}/walls")
    buildings: list[VenueObstacle] = []
    for record in reference_document()["buildings"]:
        x, y = to_venue(record["x"], record["z"])
        buildings.append(
            building(
                record["id"],
                "核心楼" if record["core"] else "背景楼",
                x,
                y,
                float(record["w"]),
                float(record["d"]),
                float(record["h"]),
                attenuation_db=snap(walls.uniform(10.0, 18.0), 1),
            )
        )
    return tuple(buildings)


def park_sites() -> dict[str, tuple[Position, str]]:
    """Where each of the five base stations stands, with the district the page names its site, in
    the page's order: ``{"bs-0": ((x, y, z), "西北研发区"), ...}``.

    A station stands at its site's own place over the footprint of the core building the site
    names, on a mast :data:`_MAST_HEIGHT_M` above that roof.
    """
    document = reference_document()
    roofs = {record["id"]: record for record in document["buildings"]}
    sites: dict[str, tuple[Position, str]] = {}
    for index, site in enumerate(document["sites"]):
        x, y = to_venue(site["x"], site["z"])
        roof_top = float(roofs[site["roof"]]["h"])
        sites[station_id(index)] = ((x, y, snap(roof_top + _MAST_HEIGHT_M)), site["district"])
    return sites


def venue_routes() -> tuple[VenueRoute, ...]:
    """The 32 routes of the reference: 24 loops a walker goes around a block on and 8 loops a car
    drives on the streets, each through the page's own points.

    A route's default speed is the mean of the speeds the page gives the terminals it places on
    the route; the terminals keep their own speeds, which differ from one another.
    """
    document = reference_document()
    speeds: list[list[float]] = [[] for _ in document["routes"]]
    for user in document["users"]:
        if user["kind"] != "cam":
            speeds[user["route"]].append(float(user["speed"]))
    routes: list[VenueRoute] = []
    numbered: Counter[str] = Counter()
    for index, record in enumerate(document["routes"]):
        kind = "步行环线" if record["id"].startswith("walk-") else "车行环路"
        numbered[kind] += 1
        routes.append(
            route(
                record["id"],
                f"{kind} {numbered[kind]}",
                [(*to_venue(x, z), 0.0) for x, z in record["points"]],
                closed_loop=True,
                speed_mps=snap(sum(speeds[index]) / len(speeds[index])),
            )
        )
    return tuple(routes)


def _street(
    scenery_id: str, x: float, y: float, across_m: float, along_m: float, **attributes: str
) -> VenueSceneryItem:
    """A carriageway centred on ``(x, y)``, ``across_m`` from west to east and ``along_m`` from
    north to south."""
    return scenery(
        scenery_id,
        "road",
        position=(x, y, 0.0),
        size=(across_m, along_m, 0.0),
        attributes=attributes,
    )


def _streets(document: dict[str, Any]) -> tuple[VenueSceneryItem, ...]:
    """The page's streets: five carriageways across the venue on the lines of ``streetsZ``, six
    down on the lines of ``streetsX``, and the one the page paints through its north backdrop,
    each centred on the line it is drawn on.

    The outermost of the six, and the two at x = -240 and 240, run down to the river's bank; those
    two cross the river on bridges and run on to the south edge of the venue. The other two end at
    the kerb of the last street before the river, as the page draws them.
    """
    min_x, max_x, min_y, max_y, _, _ = BOUNDS_M
    south_bank, north_bank = RIVER_Y_M
    width = max_x - min_x

    across = [
        _street(f"road-east-west-{index}", 0.0, -float(z), width, STREET_WIDTH_M, lanes="4")
        for index, z in enumerate(document["streetsZ"])
    ]
    backdrop = _street(
        "road-north-backdrop",
        0.0,
        NORTH_BACKDROP_STREET_Y_M,
        width,
        STREET_WIDTH_M,
        lanes="4",
    )
    lines = [float(x) for x in document["streetsX"]]
    reaches_the_bank = (lines[0], lines[-1], *BRIDGE_X_M)
    kerb_y = -float(document["streetsZ"][-1]) - STREET_WIDTH_M / 2.0
    down: list[VenueSceneryItem] = []
    for index, x in enumerate(lines):
        end_y = north_bank if x in reaches_the_bank else kerb_y
        down.append(
            _street(
                f"road-north-south-{index}",
                x,
                (max_y + end_y) / 2.0,
                STREET_WIDTH_M,
                max_y - end_y,
                lanes="4",
            )
        )
    for x in BRIDGE_X_M:
        side = "west" if x < 0.0 else "east"
        down.append(
            _street(
                f"bridge-{side}",
                x,
                (north_bank + south_bank) / 2.0,
                BRIDGE_WIDTH_M,
                north_bank - south_bank,
                lanes="2",
            )
        )
        down.append(
            _street(
                f"road-south-of-the-river-{side}",
                x,
                (south_bank + min_y) / 2.0,
                STREET_WIDTH_M,
                south_bank - min_y,
                lanes="4",
            )
        )
    return (*across, backdrop, *down)


def _greens(document: dict[str, Any]) -> tuple[VenueSceneryItem, ...]:
    """The page's three parks, each the lawn of one whole block, and the strip of grass along the
    river's north bank."""
    min_x, max_x, _, _, _, _ = BOUNDS_M
    lines_x = [float(x) for x in document["streetsX"]]
    lines_z = [float(z) for z in document["streetsZ"]]
    block = (
        lines_x[1] - lines_x[0] - 2.0 * BLOCK_EDGE_M,
        lines_z[1] - lines_z[0] - 2.0 * BLOCK_EDGE_M,
    )
    parks = [
        scenery(
            f"park-{index}",
            "green",
            PARK_FEATURES[style],
            position=(*to_venue(x, z), 0.0),
            size=(*block, 0.0),
        )
        for index, (x, z, style) in enumerate(document["parks"])
    ]
    south_edge, north_edge = RIVERSIDE_GREEN_Y_M
    riverside = scenery(
        "riverside-green",
        "green",
        "滨江绿带",
        position=(0.0, (south_edge + north_edge) / 2.0, 0.0),
        size=(max_x - min_x, north_edge - south_edge, 0.0),
    )
    return (*parks, riverside)


def _river() -> VenueSceneryItem:
    """The river along the south of the core, across the whole width of the venue."""
    min_x, max_x, _, _, _, _ = BOUNDS_M
    south_bank, north_bank = RIVER_Y_M
    return scenery(
        "river",
        "river",
        "滨江",
        position=(0.0, (north_bank + south_bank) / 2.0, 0.0),
        size=(max_x - min_x, north_bank - south_bank, 0.0),
        attributes={"width_m": "177"},
    )


def _trees(document: dict[str, Any]) -> tuple[VenueSceneryItem, ...]:
    """The page's trees, each as wide as it is tall less a little: the page draws a tree as three
    crossed planes 0.89 of its height across."""
    trees: list[VenueSceneryItem] = []
    for index, (x, z, height, _kind) in enumerate(document["trees"]):
        across = snap(0.89 * float(height), 2)
        trees.append(
            scenery(
                f"tree-{index:04d}",
                "tree",
                position=(*to_venue(x, z), 0.0),
                size=(across, across, snap(float(height), 2)),
            )
        )
    return tuple(trees)


def _scenery() -> tuple[VenueSceneryItem, ...]:
    document = reference_document()
    return (*_streets(document), *_greens(document), _river(), *_trees(document))


def build_campus_binjiang_venue() -> TwinVenue:
    """The Binjiang science park: the buildings, streets, parks, river and trees of the reference
    page, and its 32 routes."""
    return TwinVenue(
        venue_id=VENUE_ID,
        version=VENUE_VERSION,
        name=VENUE_NAME,
        kind=VenueKind.CAMPUS_3D,
        seed=VENUE_SEED,
        description="按参考页面内嵌的场所数据重建的园区：核心区 800 m × 576 m，63 栋核心楼，"
        "外围 249 栋背景楼；街道排成 6 × 5 的网格，共 20 个街区，其中 3 个是公园；南面是滨江，"
        "两座桥跨过江面。",
        bounds_m=BOUNDS_M,
        coordinate_system=VenueCoordinateSystem(
            origin_note="The district's centre is (0, 0), as in the reference page: x runs east"
            " and y runs north, where the page's z runs south."
        ),
        obstacles=park_buildings(),
        scenery=_scenery(),
        routes=venue_routes(),
    )


# -- the network ----------------------------------------------------------------


def _numbered(document: dict[str, Any], kind: str) -> list[tuple[str, dict[str, Any]]]:
    """The page's terminals of one ``kind``, each with the id the park gives it, in the page's
    order: walkers are ``ped-000`` onward, cars ``veh-00`` onward and cameras ``cam-00`` onward."""
    prefix, width = {"walk": ("ped", 3), "car": ("veh", 2), "cam": ("cam", 2)}[kind]
    return [
        (f"{prefix}-{number:0{width}d}", user)
        for number, user in enumerate(user for user in document["users"] if user["kind"] == kind)
    ]


def _movers() -> tuple[tuple[NodeProfile, HeterogeneousNodeSpec], ...]:
    """The park's pedestrians and vehicles with the ``Node Profile`` each moves by, in the page's
    order: the walkers first, then the cars.

    A terminal stands where the page starts it, at its phase of the way round its route, and goes
    round the route from there at the speed the page gives it. Its profile holds the corners of
    the route as offsets from that place, so one route serves every terminal on it, wherever each
    of them starts.
    """
    document = reference_document()
    routes = {item.route_id: item.waypoints_m for item in venue_routes()}
    movers: list[tuple[NodeProfile, HeterogeneousNodeSpec]] = []
    for kind, terminal_type in (("walk", "pedestrian"), ("car", "vehicle")):
        for terminal_id, user in _numbered(document, kind):
            route_id = document["routes"][user["route"]]["id"]
            waypoints = routes[route_id]
            speed = float(user["speed"])
            start, corners = loop_from(
                waypoints, float(user["phase"]) * path_length(waypoints, closed=True)
            )
            profile_id = f"bj-{terminal_type}-{terminal_id.split('-', 1)[1]}"
            movers.append(
                (
                    profile(
                        profile_id,
                        NodeRole.TERMINAL,
                        radio("rf0", ACCESS_BAND, tx_power_dbm=23.0, mac_params=ACCESS_TDMA),
                        mobility=waypoint_loop(corners, speed_mps=speed),
                    ),
                    node(
                        terminal_id,
                        profile_id,
                        (start[0], start[1], MOVER_HEIGHT_M),
                        _SUBNET,
                        metadata={
                            "terminal_type": terminal_type,
                            "route_id": route_id,
                            "route_phase": str(user["phase"]),
                            "speed_mps": str(user["speed"]),
                        },
                    ),
                )
            )
    return tuple(movers)


def binjiang_profiles() -> dict[str, NodeProfile]:
    """The park's ``Node Profile``s: a base station, a camera, and one for each pedestrian and each
    vehicle, named for it, that walks or drives its own route at its own speed."""
    return {
        "bj-base-station": profile(
            "bj-base-station",
            NodeRole.GATEWAY,
            base_station_radio("rf0", ACCESS_BAND, tx_power_dbm=30.0, **ACCESS_TDMA),
        ),
        "bj-camera": profile(
            "bj-camera",
            NodeRole.TERMINAL,
            radio("rf0", ACCESS_BAND, tx_power_dbm=23.0, mac_params=ACCESS_TDMA),
        ),
        **{own.profile_id: own for own, _ in _movers()},
    }


def park_terminals() -> tuple[HeterogeneousNodeSpec, ...]:
    """The park's 200 terminals, where the reference page starts each of them.

    A pedestrian or a vehicle stands at its phase of the way round its route and moves on from
    there on a ``Node Profile`` of its own; a camera stands at its fixed point, 4.4 m up its pole.
    Each pedestrian and vehicle keeps its route, its phase on it and its own speed in its
    ``metadata``.
    """
    document = reference_document()
    cameras = [
        node(
            terminal_id,
            "bj-camera",
            (*to_venue(user["xy"][0], user["xy"][1]), CAMERA_HEIGHT_M),
            _SUBNET,
            metadata={"terminal_type": "fixed_camera"},
        )
        for terminal_id, user in _numbered(document, "cam")
    ]
    return (*(terminal for _, terminal in _movers()), *cameras)


#: Instants of the run at which a mover's place is read to choose the station that serves it.
_SERVING_SAMPLES = 16


def _run_positions(terminal: HeterogeneousNodeSpec, mobility: ModelSpecRef) -> tuple[Position, ...]:
    """Where a terminal stands at instants spread evenly over the run, its first and last
    included: where it was placed when it does not move, and otherwise along its loop, read off
    the corners and the speed its profile's mobility holds."""
    x, y, z = terminal.position_m
    if mobility.type != "mob.waypoints.v1":
        return ((x, y, z),)
    corners = [(0.0, 0.0, 0.0), *(tuple(point) for point in mobility.params["waypoints_m"])]
    speed = float(mobility.params["speed_mps"])
    placed: list[Position] = []
    for sample in range(_SERVING_SAMPLES + 1):
        along_x, along_y, _ = along(
            corners, speed * DURATION_S * sample / _SERVING_SAMPLES, closed=True
        )
        placed.append((x + along_x, y + along_y, z))
    return tuple(placed)


def _serving_station(
    terminal: HeterogeneousNodeSpec,
    spec_profiles: Mapping[str, NodeProfile],
    stations: Mapping[str, Position],
) -> str:
    """The base station that serves a terminal for the whole run.

    A camera is served by the station nearest to where it stands. A pedestrian or a vehicle keeps
    one station while it goes round its route, so it is served by the station that stays nearest
    at its farthest: of the five, the one whose greatest distance from the terminal over the run
    is the least.
    """
    places = _run_positions(terminal, spec_profiles[terminal.profile_id].mobility)
    return min(
        stations,
        key=lambda station: (
            max(math.dist(place[:2], stations[station][:2]) for place in places),
            station,
        ),
    )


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
    sites = park_sites()
    stations = {placed: position for placed, (position, _district) in sites.items()}
    base_stations = tuple(
        node(
            placed,
            "bj-base-station",
            position,
            _SUBNET,
            metadata={"terminal_type": "base_station", "district": district},
        )
        for placed, (position, district) in sites.items()
    )
    terminals = park_terminals()
    links: list[LogicalLinkSpec] = []
    flows: list[TrafficFlowSpec] = []
    for terminal in terminals:
        chosen = _serving_station(terminal, profiles, stations)
        links.append(link(f"{terminal.node_id}-up", terminal.node_id, chosen))
        flows.append(_traffic_of(terminal, chosen))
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
        name="滨江科创园：滨河园区与五座楼顶基站",
        description="按参考页面内嵌的场所数据重建的滨江科创园：核心区 63 栋楼，外围 249 栋背景楼，"
        "街道排成 6 × 5 的网格，南面是滨江。144 名行人、32 辆车和 24 路固定监控共 200 个终端，"
        "各自把上行业务发给离它最近的楼顶基站。",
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
