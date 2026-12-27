"""步行园区 is the campus of the reference page 课题四, laid out as the page's own code lays it
out (the record's Q25: the page's scene is the engine's reference case).

The page embeds no venue document. Its place is drawn by about a thousand lines of hand-written
JavaScript: thirteen campus buildings, six cars and eight benches as literals, twelve lamps by one
line, and its trees and the ring of thirty buildings around them drawn from a seeded generator.
These tests read the literals from the page itself and hold the venue to them; what the page's
generator drew is held to numbers the page gives, and to the shape the page draws it in.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pytest

from presets_examples.venues import (
    build_all_builtin_venues,
    build_campus_walk_bundle,
    build_campus_walk_scenario,
    build_campus_walk_venue,
)
from presets_examples.venues import campus_walk as walk
from wsim.contracts import (
    NodeRole,
    SiteBoundaryConfig,
    TwinVenue,
    VenueKind,
    sha256_canonical,
)

PAGE = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "reference"
    / "twin-console"
    / "课题四_三维园区行人与虚拟终端业务孪生.html"
)
PAGE_TEXT = PAGE.read_text(encoding="utf-8")


#: The page's frame is (along the street, height, depth). The venue's is (x, y, height) with
#: y the negative of the page's depth, as for the park of the other reference page.
def to_venue(x: float, z: float) -> tuple[float, float]:
    return float(x), -float(z)


def page_array(name: str) -> list[list[float]]:
    """The numbers of the page's literal ``name = [[...], ...]``, each inner bracket one row.

    A literal that holds a colour (``0x5379a8``) gives it as an integer.
    """
    match = re.search(rf"\b{name}=\[(\s*\[.*?)\];", PAGE_TEXT, flags=re.DOTALL)
    assert match is not None, f"the page no longer holds a literal {name}"
    return [
        [float(cell) if not cell.startswith("0x") else int(cell, 16) for cell in row.split(",")]
        for row in re.findall(r"\[([^\[\]]+)\]", match.group(1))
    ]


@pytest.fixture(scope="module")
def venue() -> TwinVenue:
    return build_campus_walk_venue()


@pytest.fixture(scope="module")
def builders() -> dict[str, Callable[[], TwinVenue]]:
    return {"campus-walk": build_campus_walk_venue}


# -- what the page draws, by its own numbers --------------------------------------


def test_the_page_holds_the_literals_these_tests_read_from_it() -> None:
    """What the tests below hold the venue to is read from the page: its literals are where this
    module expects them, and they say what the venue's builders are held to."""
    campus = page_array("campus")

    assert len(campus) == 13
    assert campus[0] == [-36.0, 17.0, 20.0, 12.0, 11.0]
    assert campus[-1] == [-23.0, 112.0, 31.0, 14.0, 10.0]
    assert len(page_array("cars")) == 6
    assert len(page_array("benches")) == 8
    assert "for(let j=0;j<30;j++)" in PAGE_TEXT  # the ring of thirty buildings
    assert "block(0,39,12,18,height,true)" in PAGE_TEXT  # the building that occludes
    assert "const tower=[0,15,0], still=[-48,1.5,45], bMin=[-6,0,30]" in PAGE_TEXT


def test_the_venue_holds_the_13_campus_buildings_where_the_page_draws_them(
    venue: TwinVenue,
) -> None:
    by_id = {obstacle.obstacle_id: obstacle for obstacle in venue.obstacles}

    assert [f"campus-{index:02d}" for index in range(1, 14)] == [
        obstacle.obstacle_id
        for obstacle in venue.obstacles
        if obstacle.obstacle_id.startswith("campus-")
    ]
    for index, (x, z, width, depth, height) in enumerate(page_array("campus"), start=1):
        obstacle = by_id[f"campus-{index:02d}"]
        assert obstacle.shape == "box"
        assert obstacle.position_m == (x, -z, height / 2)
        assert obstacle.size_m == (width, depth, height)
        assert 10.0 <= obstacle.attenuation_db <= 18.0


def test_the_building_that_occludes_is_the_pages_by_its_size_its_place_and_its_loss(
    venue: TwinVenue,
) -> None:
    """The page draws one building 12 m by 18 m and 12 m high at the depth of 39 m, and charges a
    path it crosses 16 dB — the only building it lets block a link."""
    [centre] = [
        obstacle for obstacle in venue.obstacles if obstacle.obstacle_id == "centre-building"
    ]

    assert centre.position_m == (0.0, -39.0, 6.0)
    assert centre.size_m == (12.0, 18.0, 12.0)
    assert centre.attenuation_db == 16.0
    assert walk.BLOCKAGE_LOSS_DB == 16.0
    # It is the only building whose loss the page fixes; every other one draws its own.
    others = [obstacle for obstacle in venue.obstacles if obstacle.obstacle_id != "centre-building"]
    assert len({obstacle.attenuation_db for obstacle in others}) > 1


def page_has_a_behind_the_building(x: float) -> bool:
    """The page's own answer for A at ``x`` of its walk: its ``clipBox`` over the segment from its
    tower to its terminal and the box from ``bMin`` to ``[6, height, 48]``, in its frame. The
    segment meets the box or it does not, and an edge counts as a meeting."""
    lower, upper = (-6.0, 0.0, 30.0), (6.0, 12.0, 48.0)
    start, end = (0.0, 15.0, 0.0), (x, 1.5, 80.0)
    enter, leave = 0.0, 1.0
    for axis in range(3):
        span = end[axis] - start[axis]
        if abs(span) < 1e-9:  # the segment runs along the slab, or not at all
            if not lower[axis] <= start[axis] <= upper[axis]:
                return False
            continue
        near, far = (lower[axis] - start[axis]) / span, (upper[axis] - start[axis]) / span
        enter, leave = max(enter, min(near, far)), min(leave, max(near, far))
    return enter <= leave


def test_the_page_has_a_behind_the_building_16_m_either_side_of_the_mast() -> None:
    """Where the page's own rule puts A behind the building on its walk, the venue says the same:
    from x = -16 to x = 16, which at 1.6 m/s from x = -40 is from 15 s to 35 s of the walk. The
    scene's readings are taken in the middle of that stretch and after it."""
    assert "clipBox(tower,pos,bMin,[6,config.height,48])" in PAGE_TEXT
    assert "return i?still:[-40+80*f,1.5,80]" in PAGE_TEXT
    assert "duration:50,height:12" in PAGE_TEXT
    every_half_metre = [-40.0 + step * 0.5 for step in range(161)]
    behind = [x for x in every_half_metre if page_has_a_behind_the_building(x)]

    # The ray from the antenna meets the building's near face at three eighths of A's x: inside
    # its half-width of 6 m down to 16 m from the mast either side, the edges included.
    assert (behind[0], behind[-1]) == (-16.0, 16.0)
    assert not page_has_a_behind_the_building(-16.5) and not page_has_a_behind_the_building(16.5)
    assert (behind[0], behind[-1]) == (walk.BEHIND_FROM_X, walk.BEHIND_TO_X)
    assert walk.WALK_LENGTH_M / walk.WALK_SPEED_MPS == 50.0  # the page's duration
    assert (walk.BEHIND_FROM_S, walk.BEHIND_TO_S) == (15.0, 35.0)

    readings = [action.at_s for action in build_campus_walk_bundle().timeline_actions]
    assert walk.BEHIND_FROM_S < readings[0] < walk.BEHIND_TO_S
    assert walk.BEHIND_TO_S < readings[-1] < walk.DURATION_S


def test_the_ring_holds_30_buildings_around_the_campus_as_the_page_drew_them(
    venue: TwinVenue,
) -> None:
    """The page scatters thirty buildings around its campus, each between 125 m and 165 m from
    the point (0, 30) in its frame, 10 m to 47 m high. Three of them by the page's own numbers."""
    ring = [obstacle for obstacle in venue.obstacles if obstacle.obstacle_id.startswith("ring-")]

    assert [obstacle.obstacle_id for obstacle in ring] == [
        f"ring-{index:02d}" for index in range(1, 31)
    ]
    for obstacle in ring:
        x, y, middle = obstacle.position_m
        width, depth, height = obstacle.size_m
        assert 125.0 <= (x * x + (y + 30.0) ** 2) ** 0.5 <= 165.0, obstacle.obstacle_id
        assert 10.0 <= height <= 47.0
        assert 12.0 <= width <= 39.0 and 11.0 <= depth <= 29.0
        assert middle == pytest.approx(height / 2, abs=1e-3)
    by_id = {obstacle.obstacle_id: obstacle for obstacle in ring}
    # The first stands due north of the ring's centre in the page's frame, 162.7 m from it; the
    # sixteenth due south of it, 163.2 m; the thirtieth the lowest of them.
    assert by_id["ring-01"].position_m == (0.0, -192.689, 12.035)
    assert by_id["ring-01"].size_m == (26.889, 15.125, 24.07)
    assert by_id["ring-16"].position_m == (0.0, 133.178, 10.805)
    assert by_id["ring-16"].size_m == (29.185, 15.132, 21.61)
    assert by_id["ring-30"].position_m == (-29.049, -166.666, 5.1)
    assert by_id["ring-30"].size_m == (22.849, 15.806, 10.2)


def test_the_trees_are_the_118_the_page_grew_and_stand_where_it_grew_them(venue: TwinVenue) -> None:
    trees = [item for item in venue.scenery if item.kind == "tree"]

    assert [item.scenery_id for item in trees] == [f"tree-{index:03d}" for index in range(118)]
    for tree in trees:
        x, y, z = tree.position_m
        across, deep, height = tree.size_m
        assert z == 0.0
        assert 0.0 < deep < across and height > 0.0  # wider than deep, as the page draws a tree
    first, middle, last = trees[0], trees[60], trees[-1]
    assert first.position_m == (-49.0, -54.172, 0.0) and first.size_m[2] == 3.918
    assert middle.position_m == (47.843, -45.0, 0.0) and middle.size_m[2] == 4.5
    assert last.position_m == (48.0, -98.0, 0.0) and last.size_m[2] == 5.027


def test_the_venue_draws_the_roads_and_the_ground_of_the_page(venue: TwinVenue) -> None:
    """Two roads run down the page's ground at x = -59 and x = 59 and three across it, each
    12.76 m wide, as the page paints them over grass."""
    roads = [item for item in venue.scenery if item.kind == "road"]
    down = sorted(item.position_m[0] for item in roads if item.size_m[1] > item.size_m[0])
    across = sorted(item.position_m[1] for item in roads if item.size_m[0] > item.size_m[1])

    assert down == [-59.0, 59.0]
    assert across == [-117.0, -64.0, 11.0]
    assert all(item.size_m in ((12.76, 240.0, 0.0), (240.0, 12.76, 0.0)) for item in roads)
    greens = [item for item in venue.scenery if item.kind == "green"]
    assert [(item.position_m, item.size_m) for item in greens] == [
        ((0.0, -35.0, 0.0), (240.0, 240.0, 0.0))
    ]


def test_the_station_mast_stands_at_the_pages_origin_and_costs_a_wave_nothing(
    venue: TwinVenue,
) -> None:
    [mast] = [obstacle for obstacle in venue.obstacles if obstacle.obstacle_id == "station-mast"]

    assert mast.shape == "cylinder"
    assert mast.position_m == (0.0, 0.0, 8.0)
    assert mast.size_m == (0.84, 0.84, 16.0)
    assert mast.attenuation_db == 0.0


def test_the_route_is_the_pedestrians_80_metre_walk_at_the_pages_speed(venue: TwinVenue) -> None:
    [route] = venue.routes

    assert route.route_id == "pedestrian-a-walk"
    assert route.closed_loop is False
    assert route.default_speed_mps == 1.6
    assert route.waypoints_m == ((-40.0, -80.0, 0.0), (40.0, -80.0, 0.0))


def test_the_venues_description_names_terminal_b_where_the_venue_stands_it(
    venue: TwinVenue,
) -> None:
    """The description is what the console shows of the venue, so the place it gives Terminal B is
    the venue's, where the page's depth is turned round: the page stands B at (-48, 45) and the
    venue at (-48, -45), 48 m west of the mast and 45 m south of it, between the mast and A's
    walk."""
    x_m, y_m, _height_m = walk.FIXED_TERMINAL_POSITION

    assert f"固定终端 B 站在 ({x_m:g}, {y_m:g})" in venue.description
    assert f"({x_m:g}, {-y_m:g})" not in venue.description


def test_the_furniture_of_the_page_is_kept_in_its_own_numbers(venue: TwinVenue) -> None:
    """The venue contract has no kind for a car, a lamp or a bench, so the venue document cannot
    draw them yet. The page's places for them are kept beside it, in the venue's frame, for the
    day it can."""
    drawn = [(x, -depth, f"#{colour:06x}") for x, depth, colour in page_array("cars")]
    assert drawn == [(car.x, car.y, car.colour) for car in walk.CARS]
    assert [(x, -depth) for x, depth in page_array("benches")] == [
        (bench.x, bench.y) for bench in walk.BENCHES
    ]
    assert len(walk.CARS) == 6 and len(walk.BENCHES) == 8 and len(walk.LAMPS) == 12
    # The page plants its lamps by one line: a row at one depth, and another two metres east of
    # each of them at a nearer depth.
    planted = re.search(
        r"for\(let x of \[([^\]]+)\]\)lamps\.push\(\[x,([\d.]+)\],\[x\+(\d+),([\d.]+)\]\);",
        PAGE_TEXT,
    )
    assert planted is not None
    xs = [float(value) for value in planted.group(1).split(",")]
    expected = [
        place
        for x in xs
        for place in (
            (x, -float(planted.group(2))),
            (x + float(planted.group(3)), -float(planted.group(4))),
        )
    ]
    assert [(lamp.x, lamp.y) for lamp in walk.LAMPS] == expected
    for car in walk.CARS:
        assert re.fullmatch(r"#[0-9a-f]{6}", car.colour)


# -- the venue as a document --------------------------------------------------------


def test_the_venue_is_bounded_to_hold_the_ring_and_is_a_plain_campus(venue: TwinVenue) -> None:
    min_x, max_x, min_y, max_y, min_z, max_z = venue.bounds_m

    assert (min_x, max_x, min_y, max_y, min_z, max_z) == (-192.0, 192.0, -222.0, 162.0, 0.0, 64.0)
    assert venue.venue_id == "campus-walk"
    assert venue.name == "步行园区"
    assert venue.version == "1.0.0"
    assert venue.kind is VenueKind.CAMPUS_3D
    assert venue.seed == 42  # the page's own seed, ``standard.seed``
    assert venue.site_boundary == SiteBoundaryConfig()
    assert "negative" in venue.coordinate_system.origin_note
    assert len(venue.obstacles) == 13 + 1 + 30 + 1
    assert Counter(item.kind for item in venue.scenery) == Counter(
        {"tree": 118, "road": 5, "green": 1, "label": 1}
    )

    for obstacle in venue.obstacles:
        x, y, middle = obstacle.position_m
        half = 0.0 if obstacle.footprint_m is not None else obstacle.size_m[2] / 2
        assert min_x <= x <= max_x and min_y <= y <= max_y, obstacle.obstacle_id
        assert middle - half >= 0.0 and middle + half <= max_z, obstacle.obstacle_id
    for item in venue.scenery:
        assert min_x <= item.position_m[0] <= max_x and min_y <= item.position_m[1] <= max_y


def test_a_venue_built_twice_is_one_document_with_one_digest(
    builders: dict[str, Callable[[], TwinVenue]],
) -> None:
    for venue_id, build in builders.items():
        first, again = build(), build()

        assert again == first
        assert sha256_canonical(first) == sha256_canonical(again)
        assert first.venue_id == venue_id


def test_the_walk_campus_is_shipped_after_the_small_campus() -> None:
    venues = [shipped.venue_id for shipped in build_all_builtin_venues()]

    assert venues.index("campus-walk") == venues.index("campus-small") + 1
    assert len(venues) == 6


# -- the scene made in it -----------------------------------------------------------


def test_the_scene_is_the_pages_network_where_the_page_puts_it(venue: TwinVenue) -> None:
    """One station on the mast with its antenna 15 m up, Pedestrian A at the west end of its walk
    and Terminal B where the page stands it, each joined to the station both ways."""
    spec = build_campus_walk_scenario()
    station = spec.nodes["gnb-01"]
    pedestrian = spec.nodes["pedestrian-a"]
    fixed = spec.nodes["terminal-b"]

    assert spec.scenario_id == "campus-walk"
    assert spec.duration_s == 60.0
    assert station.position_m == (0.0, 0.0, 15.0)
    assert spec.node_profiles[station.profile_id].role is NodeRole.GATEWAY
    assert pedestrian.position_m == (-40.0, -80.0, 1.5)
    assert fixed.position_m == (-48.0, -45.0, 1.5)
    assert spec.node_profiles[fixed.profile_id].mobility.type == "mob.static.v1"
    walking = spec.node_profiles[pedestrian.profile_id].mobility
    assert walking.type == "mob.waypoints.v1"
    assert walking.params["waypoints_m"] == [[0.0, 0.0, 0.0], [80.0, 0.0, 0.0]]
    assert walking.params["speed_mps"] == 1.6
    assert walking.params["closed_loop"] is False
    assert pedestrian.metadata["route_id"] == "pedestrian-a-walk"
    assert sorted(spec.logical_links) == [
        "gnb-01-pedestrian-a-down",
        "gnb-01-terminal-b-down",
        "pedestrian-a-gnb-01-up",
        "terminal-b-gnb-01-up",
    ]
    for node in (station, pedestrian, fixed):
        assert venue.bounds_m[0] <= node.position_m[0] <= venue.bounds_m[1]
        assert venue.bounds_m[2] <= node.position_m[1] <= venue.bounds_m[3]


def test_the_loss_of_a_link_is_the_pages_own_law_under_the_engines_propagation() -> None:
    """The page loses 43 + 30·log10(d) dB over a clear path. That is a log-distance law of
    exponent 3 from one metre, where the loss is 43 dB, and it is the law the scene gives the
    engine's own propagation model."""
    propagation = build_campus_walk_scenario().environment.propagation

    assert propagation.type == "prop.log_distance.v1"
    assert propagation.params == {
        "exponent": 3.0,
        "reference_distance_m": 1.0,
        "reference_loss_db": 43.0,
    }


def test_the_traffic_is_the_pages_by_its_proportions_and_its_packets() -> None:
    """The page has Pedestrian A send 6 packets a millisecond up and 1 down, and Terminal B 5 up
    and 2 down, of 100 bytes each. A terminal of the engine sends one packet a turn, so the scene
    keeps the page's proportions and its load — A asks for a fifth more than its equal turn
    carries, B for exactly its turn — at the engine's scale."""
    flows = build_campus_walk_scenario().traffic_flows

    assert sorted(flows) == ["a-down", "a-up", "b-down", "b-up"]
    up = {flow_id: flows[flow_id].model.params["rate_pps"] for flow_id in ("a-up", "b-up")}
    down = {flow_id: flows[flow_id].model.params["rate_pps"] for flow_id in ("a-down", "b-down")}
    assert up == {"a-up": 300.0, "b-up": 250.0}
    assert down == {"a-down": 50.0, "b-down": 100.0}
    assert up["a-up"] / up["b-up"] == pytest.approx(6 / 5)
    assert down["b-down"] / down["a-down"] == 2.0
    assert all(flow.packet_size_bytes == 100 for flow in flows.values())
    assert all(flow.model.type == "traffic.cbr.v1" for flow in flows.values())
    assert all(flow.stop_s == 60.0 for flow in flows.values())
    assert {flows[flow_id].src_node_id for flow_id in up} == {"pedestrian-a", "terminal-b"}
    assert {flows[flow_id].dst_node_id for flow_id in down} == {"pedestrian-a", "terminal-b"}


def test_the_turns_of_the_uplink_are_shared_alike_and_the_station_sends_between_them() -> None:
    """The scene's frame gives every second slot to the uplink and the ones between to the
    station's downlink, as the page alternates its slots. Of the uplink slots Pedestrian A and
    Terminal B take five each out of ten: the turn that treats them alike."""
    spec = build_campus_walk_scenario()
    slots = {
        profile_id: profile.interfaces[0].protocol_stack.params
        for profile_id, profile in spec.node_profiles.items()
    }

    for params in slots.values():
        assert params["frame_duration_s"] == 0.02
        assert params["slots_per_frame"] == 20
    uplink = set(slots["cw-pedestrian"]["tx_slots"]) | set(slots["cw-fixed-terminal"]["tx_slots"])
    station = set(slots["cw-base-station"]["tx_slots"])
    assert uplink == set(range(0, 20, 2))
    assert station == set(range(1, 20, 2))
    assert (
        len(slots["cw-pedestrian"]["tx_slots"]) == len(slots["cw-fixed-terminal"]["tx_slots"]) == 5
    )


def test_the_scene_is_made_into_a_bundle_over_its_venue() -> None:
    venue = build_campus_walk_venue()
    bundle = build_campus_walk_bundle(venue)
    again = build_campus_walk_bundle(build_campus_walk_venue())

    assert bundle.bundle_id == "campus-walk"
    assert bundle.name.startswith("步行园区：")
    assert bundle.venue.venue_id == venue.venue_id
    assert bundle.venue.sha256 == sha256_canonical(venue)
    assert bundle.scenario == build_campus_walk_scenario()
    assert again == bundle
    assert [action.kind for action in bundle.timeline_actions] == ["sample"] * 3
    assert all(action.target_id in bundle.scenario.nodes for action in bundle.timeline_actions)
    assert max(action.at_s for action in bundle.timeline_actions) < 60.0
