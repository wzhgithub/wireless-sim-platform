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
The network is the park's as it was before the place was rebuilt, with the core its traffic ends
at. Of the 200 terminals, 144 are pedestrians, 32 are vehicles and 24 are fixed cameras. The
stations stand on the five sites of the page, on a mast 4 m above the roof each site names, and
carry the park's five cells; the core gateway stands on the roof of the central site, under the
mast of its station, and every station hands what it receives to the core over a backhaul of its
own on another band.

A pedestrian walks the loop the page starts it on and a vehicle drives its ring, each from its own
place on its route, at the page's own speed for it, by the engine's waypoint mobility
(``mob.waypoints.v1``): the terminal's position is where the page starts it, and the corners of
its loop are kept as offsets from there, so the terminal goes round its loop and comes back to
where it began. Each pedestrian and vehicle therefore has a ``Node Profile`` of its own, named for
it, which also lets the twin change the speed of one terminal without touching another. A camera
stands where the page places it, 4.4 m up its pole.

Which station serves a terminal is decided while the run lasts. A camera is linked to the station
nearest to it. A pedestrian or a vehicle is linked to all five stations, the one nearest to where
the page starts it named first, since the engine takes the first of a terminal's ``Logical Link``s
as its ``Serving Base Station`` until a routing change says otherwise; from there the engine's A3
policy (``plugins_examples.handover_a3``), asked every 200 ms what the terminal measures of its
neighbouring cells, hands it to whichever it hears better for long enough. A terminal's traffic
ends at the core, so it reaches the core through whichever station serves it: before a handover
and after it alike. The core is there for the handover, and it is a decision taken rather than a
change to the engine: the engine forwards a packet that reaches a gateway other than the one its
flow names only over a path between the two, and no ``Logical Link`` joins the park's stations, so
with five gateways and no core every packet a terminal sent after a handover would be recorded
``NO_ROUTE`` at the station it was handed to. The stations are therefore ``RELAY`` nodes and the
core the park's one ``GATEWAY``; the other way, five gateways that the engine routes between, is
left to a change of the engine's. The ``Interference Coupling`` of a terminal is built from the band
and the received power and never from its links (ADR-0004), so the station a terminal is handed to
is coupled with it already.

The park's access is an uplink the stations grant (``mac.ul_grant.v1``): each station divides
every slot of its cell into ``Physical Resource Blocks`` and grants them, in turn, to the terminals
attached to it that have something to send, and a terminal transmits only with a grant. So each
station shows a ``Resource Utilisation`` and a ``Carrying Efficiency``. The park is built in three
``Load Level`` s (Q37): within capacity, which is the default, at the edge, and over it; the level
scales the traffic of every terminal, and the factors are chosen against the blocks the stations
have (``README.md``).
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from presets_examples.venues._common import (
    BASE_STATION_ACCESS_ANTENNA,
    Band,
    Position,
    building,
    flow,
    link,
    loop_from,
    nearest,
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
    ControlScope,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    NodeProfile,
    NodeRole,
    PluginBinding,
    RadioInterfaceSpec,
    ScenarioSpec,
    TimelineAction,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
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
from wsim.contracts.enums import LoadLevel
from wsim.store import SeededRng

VENUE_ID = "campus-binjiang"
VENUE_NAME = "滨江科创园"
#: The park was rebuilt from the reference page after it was first shipped as 1.0.0. The store
#: keeps a version of a venue for the content it was first stored with, so the rebuilt park is a
#: version of its own, and a store that holds the earlier one keeps it.
VENUE_VERSION = "2.0.0"
SCENARIO_ID = VENUE_ID
#: The scene of the park whose stations grant the uplink. The store keeps the name of a scene for
#: the content it was first stored with, as it keeps a version of a venue, so a scene of the park
#: that changes is shipped under a name of its own, named for what happens in it: the rebuilt park
#: with its terminals standing still is ``campus-binjiang-riverfront``, the park that moves and
#: hands its terminals over while they transmit in slots of their own is
#: ``campus-binjiang-handover``, and this one is stored beside both in a store seeded before its
#: stations granted the uplink.
BUNDLE_ID = "campus-binjiang-uplink-grant"
#: The MAC by which the stations of the park grant the uplink and the terminals wait for grants.
GRANTED_UPLINK = "mac.ul_grant.v1"
#: The identifier of the scene of each ``Load Level``.
BUNDLE_IDS: Mapping[LoadLevel, str] = {
    LoadLevel.WITHIN_CAPACITY: BUNDLE_ID,
    LoadLevel.AT_THE_EDGE: "campus-binjiang-handover-at-the-edge",
    LoadLevel.OVER_CAPACITY: "campus-binjiang-handover-over-capacity",
}

#: How much traffic each ``Load Level`` offers (Q37), as a multiple of the traffic the park's
#: terminals were first given: a pedestrian a packet a second, a vehicle three and a camera four.
#: The factors are chosen against the blocks the stations have. A station grants at most six
#: packets in a slot of 5 ms — 1,200 a second, 48 of the 50 blocks of every slot — and the busiest
#: of the five, the station on the central site, is handed about a third of the park's traffic.
#: Measured over ten seconds of a run:
#:
#: * within capacity, ``2`` — the busiest station is granted a fifth of its blocks and the others
#:   a seventh or less, and the terminals' queues stay empty between reports;
#: * at the edge, ``5`` — the busiest station is granted 94 of every 100 of its blocks and the
#:   others about half or fewer; its terminals wait a few slots for a grant, but their queues do
#:   not grow;
#: * over it, ``12`` — every station is granted at least 94 of every 100 of its blocks, and the
#:   terminals' queues grow for as long as the run lasts.
#:
#: The five cells share one channel, so the more a station grants the more its terminals' packets
#: meet the packets of other cells at the station; ``README.md`` says what that does to the
#: ``Carrying Efficiency``.
LOAD_FACTOR: Mapping[LoadLevel, float] = {
    LoadLevel.WITHIN_CAPACITY: 2.0,
    LoadLevel.AT_THE_EDGE: 5.0,
    LoadLevel.OVER_CAPACITY: 12.0,
}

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

#: Band n78, as one 20 MHz block of it, shared by the five cells of the park.
ACCESS_BAND: Band = (3.5e9, 20e6)
#: The access of the park: the station grants the uplink. It divides each slot of
#: :data:`ACCESS_SLOT_S` into :data:`ACCESS_TOTAL_PRBS` ``Physical Resource Block`` s and grants
#: them to the terminals attached to it that have something to send, in turn (``rr``). A packet is
#: on the air for 0.704 ms, 8 of the 50 blocks of a 5 ms slot, so six fit in a slot, 48 of its 50
#: blocks: a station can grant its terminals 1,200 packets a second. Two blocks of a full slot
#: are left over — a seventh packet would need 56 — which is the most these packets can make of a
#: slot. A terminal that mounts the MAC transmits only with a grant.
ACCESS_SLOT_S = 0.005
ACCESS_TOTAL_PRBS = 50
#: The five cells share the channel, as the terminals must hear every station to be handed over
#: from one to another; so two terminals transmitting at once in different cells interfere with
#: each other's station. The stations' slot grids are staggered by this much from one station to
#: the next, so that the grants of a lightly loaded cell do not begin on the same symbols as the
#: grants of its neighbours. A cell that is full still shares the channel with the others.
ACCESS_SLOT_STAGGER_S = 0.001

#: How a terminal reports: in the most robust modulation, which alone carries a pedestrian
#: or a camera at the edge of a cell cleanly, and in packets short enough for six to leave the
#: air within one slot of the access. A packet is on the air for 0.192 ms and then for its bytes
#: at the modulation's rate: 0.704 ms in all, of a slot of 5 ms.
UPLINK_MCS = 0
UPLINK_PACKET_BYTES = 64

#: A camera reports four times a second; the reports of the 24 cameras are spread over one
#: period of that rate.
CAMERA_REPORT_PERIOD_S = 0.25

#: Where the page measures a terminal's antenna: 1.5 m up for a walker or a car, and 4.4 m for
#: a camera on its pole.
MOVER_HEIGHT_M = 1.5
CAMERA_HEIGHT_M = 4.4

_SUBNET = "bj-air"

#: How high a base station's antenna stands above the roof it is mounted on.
_MAST_HEIGHT_M = 4.0

# -- the core and the backhaul --------------------------------------------------

#: The id of the core gateway every terminal's traffic ends at.
CORE_ID = "core"
#: The page's site whose roof carries the core: the central one, 中央创新区, from which no other
#: site is farther than 443 m. The core stands on that roof, at the foot of its station's mast.
CORE_SITE_INDEX = 2
_BACKHAUL_SUBNET = "bj-backhaul"

#: The bands of the backhauls that join the five stations to the core: 5.8 GHz, one channel of
#: 20 MHz for each station, apart from the access band, so that a station handing a packet to the
#: core never interferes with what it or another station receives from the terminals, nor with
#: what the core receives from another station. The core has a Radio Interface on each channel.
BACKHAUL_BANDWIDTH_HZ = 20e6
BACKHAUL_CHANNELS_HZ: tuple[float, ...] = (5.74e9, 5.765e9, 5.79e9, 5.815e9, 5.84e9)
BACKHAUL_TX_POWER_DBM = 30.0

#: A backhaul sends one packet in every slot of its own, and a slot is 0.72 ms: 0.704 ms for the
#: packet of the park to be on the air and 16 µs to spare. So a station can hand the core 1,389
#: packets a second, more than the 1,200 its access can grant, and the access, not the backhaul,
#: is what a ``Load Level`` is measured against. A station's access interface sends nothing
#: itself, since no traffic in the park goes down to a terminal, and the core's interfaces send
#: nothing at all.
BACKHAUL_SLOT_S = 0.00072
_BACKHAUL_FRAME: Mapping[str, float | int] = {
    "frame_duration_s": BACKHAUL_SLOT_S,
    "slots_per_frame": 1,
}

#: The backhaul antenna of a station: a dish of 30 dBi and 6° of beamwidth, as a dish of 0.6 m
#: has at 5.8 GHz, pointed from the station at the core. The station farthest from the core is
#: 443 m away, where its 30 dBm would arrive at −100 dBm without the dish, under the −96 dBm of
#: noise in 20 MHz; with it, at −70 dBm.
BACKHAUL_DISH: Mapping[str, float] = {
    "max_gain_db": 30.0,
    "beamwidth_3db_deg": 6.0,
    "front_to_back_db": 30.0,
}

#: The engine's own handover policy, ``plugins_examples/handover_a3.py``, which decides from a
#: terminal's measurements of its neighbouring cells which station serves it, and how often it is
#: asked. Its thresholds are the policy's defaults, which are the reference page's own: a
#: neighbour 3 dB stronger than the serving station for 1 s.
HANDOVER_PLUGIN_ID = "plugins_examples.handover_a3"
HANDOVER_PLUGIN_VERSION = "1.0.0"
HANDOVER_INSTANCE_ID = "handover"
HANDOVER_INTERVAL_MS = 200.0


# -- the reference document -----------------------------------------------------


def reference_document() -> dict[str, Any]:
    """The venue document of the reference page, as its copy beside this module holds it: the
    place by the page's own names and numbers, in the page's frame, where Z runs south."""
    shipped: dict[str, Any] = json.loads(_DATA_FILE.read_text(encoding="utf-8"))
    venue: dict[str, Any] = shipped["venue"]
    return venue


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
                        radio("rf0", ACCESS_BAND, tx_power_dbm=23.0, mac=GRANTED_UPLINK),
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


def access_grant(station: int) -> Mapping[str, float | int | str]:
    """The parameters of the uplink the station ``station`` (in the page's order of the sites)
    grants: slots of :data:`ACCESS_SLOT_S` and :data:`ACCESS_TOTAL_PRBS` blocks, granted in turn,
    opening :data:`ACCESS_SLOT_STAGGER_S` later for each station after the first."""
    return {
        "slot_duration_s": ACCESS_SLOT_S,
        "total_prbs": ACCESS_TOTAL_PRBS,
        "scheduler": "rr",
        "slot_offset_s": station * ACCESS_SLOT_STAGGER_S,
    }


def station_profile_id(index: int) -> str:
    """The id of the ``Node Profile`` of the base station on the page's ``index``-th site. Each
    station has one of its own: its backhaul dish is pointed from where the station stands, and
    it has a slot of its own in the backhaul frame."""
    return f"bj-base-station-{index}"


def core_position() -> Position:
    """Where the core stands: on the roof of the central site, at the foot of its station's mast."""
    x, y, mast_top = park_sites()[station_id(CORE_SITE_INDEX)][0]
    return (x, y, snap(mast_top - _MAST_HEIGHT_M))


def _dish_towards(position: Position, core: Position) -> Mapping[str, float]:
    """A backhaul dish on a station at ``position``, pointed at the core at ``core``: the dish's
    pattern and the direction it is pointed in, as the engine's antenna takes them."""
    dx, dy, dz = (core[axis] - position[axis] for axis in range(3))
    return {
        **BACKHAUL_DISH,
        "pointing_az_deg": snap(math.degrees(math.atan2(dy, dx)) % 360.0),
        "pointing_el_deg": snap(math.degrees(math.atan2(dz, math.hypot(dx, dy)))),
    }


def _backhaul(position: Position, core: Position, channel: int) -> RadioInterfaceSpec:
    """The backhaul Radio Interface of the station at ``position``: the channel of its own, a slot
    to itself in every frame, and a dish pointed at the core."""
    return radio(
        "rf1",
        (BACKHAUL_CHANNELS_HZ[channel], BACKHAUL_BANDWIDTH_HZ),
        tx_power_dbm=BACKHAUL_TX_POWER_DBM,
        mac_params={**_BACKHAUL_FRAME, "tx_slots": [0]},
        antenna="ant.directional.v1",
        antenna_params=_dish_towards(position, core),
    )


def _core_interfaces() -> tuple[RadioInterfaceSpec, ...]:
    """The Radio Interfaces of the core: one for each backhaul channel, each receiving its own
    station and transmitting in no slot."""
    return tuple(
        radio(
            f"rf{channel}",
            (center_hz, BACKHAUL_BANDWIDTH_HZ),
            tx_power_dbm=0.0,
            mac_params={**_BACKHAUL_FRAME, "tx_slots": []},
        )
        for channel, center_hz in enumerate(BACKHAUL_CHANNELS_HZ)
    )


def binjiang_profiles() -> dict[str, NodeProfile]:
    """The park's ``Node Profile``s: a base station for each of the five sites, with the access
    radio that grants its uplink and its backhaul to the core; the core, which receives the five
    backhauls and sends nothing; a camera; and one for each pedestrian and each vehicle, named for
    it, that walks or drives its own route at its own speed."""
    sites = park_sites()
    core = core_position()
    stations = {
        station_profile_id(index): profile(
            station_profile_id(index),
            NodeRole.RELAY,
            radio(
                "rf0",
                ACCESS_BAND,
                tx_power_dbm=30.0,
                antenna=BASE_STATION_ACCESS_ANTENNA[0],
                antenna_params=BASE_STATION_ACCESS_ANTENNA[1],
                mac=GRANTED_UPLINK,
                mac_params=dict(access_grant(index)),
            ),
            _backhaul(position, core, index),
        )
        for index, (position, _district) in enumerate(sites.values())
    }
    return {
        **stations,
        "bj-core": profile("bj-core", NodeRole.GATEWAY, *_core_interfaces()),
        "bj-camera": profile(
            "bj-camera",
            NodeRole.TERMINAL,
            radio("rf0", ACCESS_BAND, tx_power_dbm=23.0, mac=GRANTED_UPLINK),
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


def park_links() -> tuple[LogicalLinkSpec, ...]:
    """Every ``Logical Link`` of the park.

    A camera is linked to the station nearest to it and a mover to all five stations, the nearest
    first, as :func:`_stations_of` says; a link is named for its terminal, for the station's place
    in that order and for the station, so that the nearest station's link comes first in id order
    too. Each station is joined to the core over its backhaul, into the interface of the core
    that listens on the station's own channel.
    """
    stations = {placed: position for placed, (position, _district) in park_sites().items()}
    links = [
        link(f"{terminal.node_id}-{rank}-{station}", terminal.node_id, station)
        for terminal in park_terminals()
        for rank, station in enumerate(_stations_of(terminal, stations))
    ]
    links.extend(
        link(
            f"{station}-core",
            station,
            CORE_ID,
            src_interface="rf1",
            dst_interface=f"rf{channel}",
            role=LinkRole.BACKBONE,
        )
        for channel, station in enumerate(stations)
    )
    return tuple(links)


def _stations_of(terminal: HeterogeneousNodeSpec, stations: Mapping[str, Position]) -> list[str]:
    """The stations a terminal is linked to, the one that serves it when the run begins first.

    The engine takes the first of a terminal's ``Logical Link``s, in id order, as its ``Serving
    Base Station`` until a handover names another, so the station nearest to where the terminal
    stands comes first. A camera stands still and is linked to that station alone. A pedestrian or
    a vehicle is linked to all five, since the handover policy may move it to any of them.
    """
    nearest_station = nearest(terminal.position_m, stations)
    if terminal.metadata["terminal_type"] == "fixed_camera":
        return [nearest_station]
    return [nearest_station, *(other for other in sorted(stations) if other != nearest_station)]


def _traffic_of(terminal: HeterogeneousNodeSpec, load_level: LoadLevel) -> TrafficFlowSpec:
    """A terminal's uplink at a ``Load Level``: it ends at the core, so that it is carried by
    whichever station serves the terminal when each of its packets is sent."""
    kind = terminal.metadata["terminal_type"]
    rate_pps, arrives_at_random = {
        "pedestrian": (1.0, True),
        "vehicle": (3.0, True),
        "fixed_camera": (4.0, False),
    }[kind]
    # A camera reports at a constant rate, from its own phase of the period: were every camera to
    # start together, each station would have several reports waiting at the same instant.
    first_report_s = 0.0
    if kind == "fixed_camera":
        first_report_s = int(terminal.node_id.split("-")[1]) * CAMERA_REPORT_PERIOD_S / CAMERA_COUNT
    return flow(
        f"{terminal.node_id}-up",
        terminal.node_id,
        CORE_ID,
        rate_pps=rate_pps * LOAD_FACTOR[load_level],
        stop_s=DURATION_S,
        start_s=first_report_s,
        poisson=arrives_at_random,
        packet_size_bytes=UPLINK_PACKET_BYTES,
        mcs=UPLINK_MCS,
    )


def park_flows(load_level: LoadLevel = LoadLevel.WITHIN_CAPACITY) -> tuple[TrafficFlowSpec, ...]:
    """The uplink of each of the park's 200 terminals at a ``Load Level``, by the kind of terminal
    it is."""
    return tuple(_traffic_of(terminal, load_level) for terminal in park_terminals())


def handover_binding() -> PluginBinding:
    """The park's binding of the A3 handover policy: over every terminal of the park, asked every
    200 ms, with the policy's own thresholds."""
    return PluginBinding(
        instance_id=HANDOVER_INSTANCE_ID,
        plugin_id=HANDOVER_PLUGIN_ID,
        plugin_version=HANDOVER_PLUGIN_VERSION,
        scope=ControlScope(roles=(NodeRole.TERMINAL,)),
        trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=HANDOVER_INTERVAL_MS),
        params={},
    )


def build_campus_binjiang_scenario(
    load_level: LoadLevel = LoadLevel.WITHIN_CAPACITY,
) -> ScenarioSpec:
    """The park's network at a ``Load Level``: 200 terminals, each sending its uplink to the core
    through whichever of the five base stations the engine's handover policy keeps as the best it
    hears, and each sending ``LOAD_FACTOR[load_level]`` times the traffic it was first given."""
    sites = park_sites()
    base_stations = tuple(
        node(
            placed,
            station_profile_id(index),
            position,
            _SUBNET,
            _BACKHAUL_SUBNET,
            metadata={"terminal_type": "base_station", "district": district},
        )
        for index, (placed, (position, district)) in enumerate(sites.items())
    )
    core = node(
        CORE_ID,
        "bj-core",
        core_position(),
        _BACKHAUL_SUBNET,
        metadata={
            "terminal_type": "core_gateway",
            "district": sites[station_id(CORE_SITE_INDEX)][1],
        },
    )
    return scenario(
        SCENARIO_ID,
        duration_s=DURATION_S,
        path_loss_exponent=3.0,
        profiles=binjiang_profiles().values(),
        nodes=(*base_stations, core, *park_terminals()),
        links=park_links(),
        flows=park_flows(load_level),
        base_seed=SEED,
        plugin_bindings={HANDOVER_INSTANCE_ID: handover_binding()},
        load_level=load_level,
    )


#: The scene of each ``Load Level`` of the park, by name. The one within capacity says what happens
#: in it, as its identifier does, so that a store holding the moving park under its earlier name
#: tells the two apart in the scene picker; the other two were first shipped with the uplink
#: granted, and are named for their level.
SCENE_NAMES: Mapping[LoadLevel, str] = {
    LoadLevel.WITHIN_CAPACITY: "滨江科创园：行人车辆移动与基站切换（上行由基站调度）",
    LoadLevel.AT_THE_EDGE: "滨江科创园：行人车辆移动与基站切换（临界）",
    LoadLevel.OVER_CAPACITY: "滨江科创园：行人车辆移动与基站切换（过载）",
}
_LEVEL_NOTES: Mapping[LoadLevel, str] = {
    LoadLevel.WITHIN_CAPACITY: "",
    LoadLevel.AT_THE_EDGE: "业务量设在临界档：最忙的基站几乎用尽了它能够分配的资源块。",
    LoadLevel.OVER_CAPACITY: "业务量设为过载：终端要发的多于基站能够分配的资源块，"
    "终端处的排队持续增长。",
}


def build_campus_binjiang_bundles(
    venue: TwinVenue | None = None,
) -> tuple[TwinSceneBundle, ...]:
    """The park as a scene at each of its three ``Load Level`` s, within capacity first."""
    return tuple(
        build_campus_binjiang_bundle(venue, load_level=level)
        for level in (LoadLevel.WITHIN_CAPACITY, LoadLevel.AT_THE_EDGE, LoadLevel.OVER_CAPACITY)
    )


def build_campus_binjiang_bundle(
    venue: TwinVenue | None = None, *, load_level: LoadLevel = LoadLevel.WITHIN_CAPACITY
) -> TwinSceneBundle:
    """The park as a scene at one ``Load Level``: its 200 terminals at work, handed from station
    to station as they move, with a reading taken of each kind."""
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
        bundle_id=BUNDLE_IDS[load_level],
        name=SCENE_NAMES[load_level],
        description="按参考页面内嵌的场所数据重建的滨江科创园：核心区 63 栋楼，外围 249 栋背景楼，"
        "街道排成 6 × 5 的网格，南面是滨江。144 名行人、32 辆车和 24 路固定监控共 200 个终端："
        "固定监控接入离它最近的楼顶基站；行人和车辆从离它们最近的基站接入，沿路线移动时由引擎"
        "按终端的测量结果决定切换到哪座基站。各基站按终端的请求分配上行资源块，把收到的上行数据"
        "交给园区的核心网关。" + _LEVEL_NOTES[load_level],
        venue=TwinVenueRef(
            venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
        ),
        scenario=build_campus_binjiang_scenario(load_level),
        timeline_actions=readings,
        binding_map=BindingMap(
            raw_to_node_id={"CAM-01": "cam-00", "VEH-01": "veh-00", "PED-001": "ped-000"},
            raw_to_interface_id={"rf": "rf0"},
            raw_time_origin_iso="2026-11-18T09:00:00.000Z",
        ),
    )
