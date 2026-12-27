"""Seam S1 and Seam S3 — the venues the platform ships.

Five ``Twin Venue`` documents come with the Digital Twin, and a sixth with the High-Speed
Heterogeneous Network simulation. Each is built by plain deterministic code, so the tests
below say what each venue holds, and that building it twice gives one document with one
digest.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping

import pytest

from presets_examples.high_speed_heterogeneous import build_high_speed_venue
from presets_examples.venues import (
    build_all_builtin_venues,
    build_builtin_catalog,
    build_builtin_catalog_fresh,
    build_campus_binjiang_venue,
    build_campus_small_venue,
    build_campus_walk_venue,
    build_factory_venue,
    build_lab_fields,
    build_lab_venue,
    lab_field_uri,
    live_site_default_state,
    store_lab_fields,
)
from presets_examples.venues.campus_binjiang import reference_document
from presets_examples.venues.lab_studio import VENUE_VERSION as LAB_VERSION
from wsim.contracts import (
    ArtifactIntegrityError,
    CoverageFieldResponse,
    RealtimeEventBatch,
    RealtimeSourceKind,
    SiteBoundaryConfig,
    TwinVenue,
    VenueKind,
    sha256_bytes,
    sha256_canonical,
)
from wsim.store import SqliteArtifactStore

VENUE_BUILDERS: Mapping[str, Callable[[], TwinVenue]] = {
    "campus-binjiang": build_campus_binjiang_venue,
    "campus-small": build_campus_small_venue,
    "campus-walk": build_campus_walk_venue,
    "lab-studio": build_lab_venue,
    "factory-demo": build_factory_venue,
    "high-speed-hetero": build_high_speed_venue,
}


def inside(venue: TwinVenue, position: tuple[float, ...]) -> bool:
    """Whether a point lies within a venue's bounds."""
    min_x, max_x, min_y, max_y, min_z, max_z = venue.bounds_m
    x, y, z = position
    return min_x <= x <= max_x and min_y <= y <= max_y and min_z <= z <= max_z


# -- what is shipped --------------------------------------------------------


def test_the_platform_ships_five_twin_venues_and_the_corridor_of_the_high_speed_preset() -> None:
    venues = build_all_builtin_venues()

    assert [(venue.venue_id, venue.kind) for venue in venues] == [
        ("campus-binjiang", VenueKind.CAMPUS_3D),
        ("campus-small", VenueKind.CAMPUS_3D),
        ("campus-walk", VenueKind.CAMPUS_3D),
        ("lab-studio", VenueKind.INDOOR_LAB),
        ("factory-demo", VenueKind.FACTORY),
        ("high-speed-hetero", VenueKind.HIGH_SPEED_CORRIDOR),
    ]
    assert [venue.name for venue in venues] == [
        "滨江科创园",
        "小园区",
        "步行园区",
        "实验室",
        "厂房",
        "高速异构走廊",
    ]
    # The park was rebuilt from the reference page after it was first shipped, and the
    # laboratory's walks were marked as synthetic reference data after it was first shipped. A
    # stored version of a venue keeps the content it was first stored with, so each is a version
    # of its own.
    assert [venue.version for venue in venues] == [
        "2.0.0",
        "1.0.0",
        "1.0.0",
        LAB_VERSION,
        "1.0.0",
        "1.0.0",
    ]


@pytest.mark.parametrize("venue_id", list(VENUE_BUILDERS))
def test_a_venue_built_twice_is_one_document_with_one_digest(venue_id: str) -> None:
    build = VENUE_BUILDERS[venue_id]

    first, again = build(), build()

    assert again == first
    assert sha256_canonical(first) == sha256_canonical(again)
    assert first.venue_id == venue_id


def test_the_catalog_a_process_shares_is_what_its_builders_make_again() -> None:
    """The catalog is built once and then shared, so that a process need not assemble it
    again for every store it seeds. This builds it again from the builders and compares, and
    computes the laboratory's fields again, so that sharing it cannot hide a builder that
    gives a different document on another day."""
    shared = build_builtin_catalog()

    assert build_builtin_catalog() is shared
    assert build_builtin_catalog_fresh() == shared
    laboratory = next(venue for venue in shared.venues if venue.venue_id == "lab-studio")
    assert tuple(field.ref for field in build_lab_fields()) == laboratory.precomputed_fields


@pytest.mark.parametrize("venue_id", list(VENUE_BUILDERS))
def test_every_thing_a_venue_holds_stands_inside_it(venue_id: str) -> None:
    venue = VENUE_BUILDERS[venue_id]()
    min_x, max_x, min_y, max_y, _, max_z = venue.bounds_m

    for obstacle in venue.obstacles:
        x, y, z = obstacle.position_m
        # A box or a cylinder is centred on its position; a polygon rises from it.
        half = 0.0 if obstacle.footprint_m is not None else obstacle.size_m[2] / 2.0
        assert min_x <= x <= max_x and min_y <= y <= max_y, obstacle.obstacle_id
        bottom = z - half
        assert bottom >= -1e-6 and bottom + obstacle.size_m[2] <= max_z + 1e-6, obstacle.obstacle_id
    for item in venue.scenery:
        assert inside(venue, item.position_m), item.scenery_id
    for venue_route in venue.routes:
        assert all(inside(venue, point) for point in venue_route.waypoints_m), venue_route.route_id


def test_only_a_venue_with_a_live_site_locks_anything() -> None:
    for venue in build_all_builtin_venues():
        boundary = venue.site_boundary

        if not boundary.has_live_site:
            assert boundary == SiteBoundaryConfig()
        assert bool(boundary.locked_node_ids) is boundary.has_live_site
        assert {o.obstacle_id for o in venue.obstacles if o.site_locked} == set(
            boundary.locked_obstacle_ids
        )


# -- 滨江科创园 -------------------------------------------------------------


@pytest.fixture(scope="module")
def binjiang() -> TwinVenue:
    return build_campus_binjiang_venue()


#: The core of the district as the reference page bounds it: x from -400 to 400 and z from -288
#: to 288, which is y from -288 to 288 in the venue's frame.
CORE_OF_THE_REFERENCE_M = (-400.0, 400.0, -288.0, 288.0)


def test_binjiang_holds_the_63_core_buildings_and_the_249_backdrop_buildings_of_the_reference(
    binjiang: TwinVenue,
) -> None:
    """The reference page holds 63 buildings in the core of its district and 249 more as the
    backdrop around it. They stand where the page places them, with its footprints and heights.

    The page's frame has X east and Z south; the venue's has x east and y north. A building's y is
    therefore the negative of its z on the page.
    """
    document = reference_document()
    core = [record for record in document["buildings"] if record["core"]]
    backdrop = [record for record in document["buildings"] if not record["core"]]
    by_id = {obstacle.obstacle_id: obstacle for obstacle in binjiang.obstacles}

    assert (len(core), len(backdrop)) == (63, 249)
    assert len(by_id) == 312
    assert all(obstacle.shape == "box" for obstacle in binjiang.obstacles)
    assert all(obstacle.editable and not obstacle.site_locked for obstacle in binjiang.obstacles)
    assert all(obstacle.attenuation_db > 0 for obstacle in binjiang.obstacles)

    for record in core:
        obstacle = by_id[record["id"]]
        assert obstacle.position_m == (record["x"], -record["z"], record["h"] / 2)
        assert obstacle.size_m == (record["w"], record["d"], record["h"])
    for record in backdrop:
        obstacle = by_id[record["id"]]
        assert obstacle.position_m == (record["x"], -record["z"], record["h"] / 2)
        assert obstacle.size_m == (record["w"], record["d"], record["h"])

    # Three of the page's buildings by the page's own numbers: its first core building, which
    # carries the north-western site; the first of the backdrop; and its last building.
    assert by_id["BLD-001"].position_m == (-349.0, 239.0, 39.0)
    assert by_id["BLD-001"].size_m == (49.0, 42.0, 78.0)
    assert by_id["BLD-064"].position_m == (-832.0, 672.0, 12.5)
    assert by_id["BLD-064"].size_m == (37.0, 31.0, 25.0)
    assert by_id["BLD-312"].position_m == (672.0, -672.0, 18.0)
    assert by_id["BLD-312"].size_m == (43.0, 40.0, 36.0)

    # Every core building lies whole inside the core, and no backdrop building stands in it.
    min_x, max_x, min_y, max_y = CORE_OF_THE_REFERENCE_M
    for record in core:
        assert min_x <= record["x"] - record["w"] / 2, record["id"]
        assert record["x"] + record["w"] / 2 <= max_x, record["id"]
        assert min_y <= -record["z"] - record["d"] / 2, record["id"]
        assert -record["z"] + record["d"] / 2 <= max_y, record["id"]
    for record in backdrop:
        inside_core = (
            record["x"] - record["w"] / 2 < max_x
            and record["x"] + record["w"] / 2 > min_x
            and -record["z"] - record["d"] / 2 < max_y
            and -record["z"] + record["d"] / 2 > min_y
        )
        assert not inside_core, record["id"]


#: The east-west street the page paints through its north backdrop, between the rows of backdrop
#: buildings it places at z = -480 and z = -384. It is not in the page's document: measured in the
#: page's ground texture, which draws four pixels to the metre, its two carriageways run from
#: z = -439.5 to -424, so its centre is 431.75 m north of the origin.
NORTH_BACKDROP_STREET_Y_M = 431.75


def test_binjiang_draws_the_streets_parks_river_and_trees_of_the_reference(
    binjiang: TwinVenue,
) -> None:
    """The page draws its streets as a grid of five lines across and six down, one more across its
    north backdrop, its river along the south with two bridges over it, three parks and 1,474 trees.
    The streets are the 19 m carriageways of its ground; the sidewalks beside them have no kind a
    venue holds."""
    document = reference_document()
    drawn = Counter(item.kind for item in binjiang.scenery)
    assert drawn == Counter({"tree": 1474, "road": 16, "green": 4, "river": 1})

    roads = [item for item in binjiang.scenery if item.kind == "road"]
    east_west = [item for item in roads if item.size_m[0] > item.size_m[1]]
    north_south = [item for item in roads if item.size_m[1] > item.size_m[0]]
    assert sorted(item.position_m[1] for item in east_west) == sorted(
        [-float(z) for z in document["streetsZ"]] + [NORTH_BACKDROP_STREET_Y_M]
    )
    assert all(item.size_m == (1792.0, 19.0, 0.0) for item in east_west)
    assert sorted({item.position_m[0] for item in north_south}) == [
        float(x) for x in document["streetsX"]
    ]
    assert all(item.size_m[0] in (19.0, 24.0) for item in north_south)

    # The street of the north backdrop by the page's own measure, across the whole width of the
    # venue like the avenues of the core. No building stands on it, as on no other street: it runs
    # between the two rows of the backdrop.
    [backdrop_street] = [
        item for item in east_west if item.position_m[1] == NORTH_BACKDROP_STREET_Y_M
    ]
    assert backdrop_street.scenery_id == "road-north-backdrop"
    assert backdrop_street.position_m == (0.0, 431.75, 0.0)
    for item in roads:
        for obstacle in binjiang.obstacles:
            across = (item.size_m[0] + obstacle.size_m[0]) / 2
            along = (item.size_m[1] + obstacle.size_m[1]) / 2
            over_building = (
                abs(item.position_m[0] - obstacle.position_m[0]) < across
                and abs(item.position_m[1] - obstacle.position_m[1]) < along
            )
            assert not over_building, (item.scenery_id, obstacle.obstacle_id)

    # The river: 177 m of water from y = -496.5 to -319.5, across the whole venue; and the two
    # bridges that carry the streets at x = -240 and x = 240 over it.
    [river] = [item for item in binjiang.scenery if item.kind == "river"]
    assert river.position_m == (0.0, -408.0, 0.0)
    assert river.size_m == (1792.0, 177.0, 0.0)
    bridges = [item for item in north_south if item.size_m[0] == 24.0]
    assert sorted(item.position_m[0] for item in bridges) == [-240.0, 240.0]
    assert all(
        item.position_m[1] == -408.0 and item.size_m == (24.0, 177.0, 0.0) for item in bridges
    )

    # The three parks take whole blocks — a block is 160 m by 144 m between the streets' lines,
    # and a park's lawn is what remains inside the 16 m sidewalks — and a green strip runs along
    # the river's north bank.
    greens = sorted(
        (item.position_m[:2], item.size_m[:2]) for item in binjiang.scenery if item.kind == "green"
    )
    assert greens == [
        ((-160.0, 72.0), (128.0, 112.0)),
        ((0.0, -304.0), (1792.0, 13.0)),
        ((0.0, -72.0), (128.0, 112.0)),
        ((320.0, 72.0), (128.0, 112.0)),
    ]

    trees = [item for item in binjiang.scenery if item.kind == "tree"]
    assert len(trees) == len(document["trees"])
    for tree, (x, z, height, _kind) in zip(trees, document["trees"], strict=True):
        assert tree.position_m == (x, -z, 0.0)
        assert tree.size_m[2] == height


def test_binjiang_keeps_the_32_loops_of_the_reference_as_routes(binjiang: TwinVenue) -> None:
    """The page lays 24 loops a walker goes around a block on and 8 loops a car drives on the
    streets. Each is kept as a closed route through the page's own points."""
    document = reference_document()
    routes = {venue_route.route_id: venue_route for venue_route in binjiang.routes}

    assert sorted(routes) == sorted(record["id"] for record in document["routes"])
    assert len(routes) == 32
    for record in document["routes"]:
        venue_route = routes[record["id"]]
        assert venue_route.closed_loop
        assert len(venue_route.waypoints_m) == len(record["points"]) == 28
        assert venue_route.waypoints_m == tuple((x, -z, 0.0) for x, z in record["points"])

    # The first walking loop, by the page's numbers: it rounds the corners of the block between
    # x = -400 and -240 and z = -288 and -144, 13 m inside the streets' lines.
    assert routes["walk-00"].waypoints_m[0] == (-256.5, 275.0, 0.0)
    assert routes["walk-00"].waypoints_m[-1] == (-383.5, 275.0, 0.0)
    assert routes["road-00"].waypoints_m[0] == (390.0, 290.2, 0.0)

    walking = [venue_route for key, venue_route in routes.items() if key.startswith("walk-")]
    driving = [venue_route for key, venue_route in routes.items() if key.startswith("road-")]
    assert (len(walking), len(driving)) == (24, 8)
    assert min(venue_route.default_speed_mps for venue_route in driving) > max(
        venue_route.default_speed_mps for venue_route in walking
    )
    assert all(1.0 < venue_route.default_speed_mps < 2.0 for venue_route in walking)


def test_binjiang_is_bounded_so_that_it_holds_the_backdrop_around_its_core(
    binjiang: TwinVenue,
) -> None:
    """The core of the page is 800 m by 576 m about the origin, as its bounds say. The backdrop
    buildings stand well outside the core, so the venue's bounds reach beyond them: on each axis
    as far from the centre as the farthest building or tree of the page, rounded up to a multiple
    of 64 m, and the same on both sides of the centre."""
    assert binjiang.bounds_m == (-896.0, 896.0, -768.0, 768.0, 0.0, 128.0)
    assert binjiang.kind is VenueKind.CAMPUS_3D
    assert binjiang.site_boundary == SiteBoundaryConfig()
    assert binjiang.seed == 261218
    assert "centre" in binjiang.coordinate_system.origin_note

    min_x, max_x, min_y, max_y, min_z, max_z = binjiang.bounds_m
    assert (-min_x, max_x, -min_y, max_y) == (896.0, 896.0, 768.0, 768.0)
    assert min_x < -400.0 and max_x > 400.0 and min_y < -288.0 and max_y > 288.0

    reached_x = [
        obstacle.position_m[0] + side * obstacle.size_m[0] / 2
        for obstacle in binjiang.obstacles
        for side in (-1.0, 1.0)
    ] + [item.position_m[0] for item in binjiang.scenery if item.kind == "tree"]
    reached_y = [
        obstacle.position_m[1] + side * obstacle.size_m[1] / 2
        for obstacle in binjiang.obstacles
        for side in (-1.0, 1.0)
    ] + [item.position_m[1] for item in binjiang.scenery if item.kind == "tree"]
    assert all(min_x <= value <= max_x for value in reached_x)
    assert all(min_y <= value <= max_y for value in reached_y)
    # Nothing reaches the next 64 m out on either axis, and the rectangle 64 m nearer the centre
    # would leave something outside.
    assert 832.0 <= max(abs(value) for value in reached_x) < 896.0
    assert 704.0 <= max(abs(value) for value in reached_y) < 768.0
    assert min_z == 0.0
    assert max_z >= max(
        obstacle.position_m[2] + obstacle.size_m[2] / 2 for obstacle in binjiang.obstacles
    )


# -- 小园区 -------------------------------------------------------------------


def test_the_small_campus_holds_13_buildings_with_one_in_the_middle_that_occludes() -> None:
    venue = build_campus_small_venue()

    assert len(venue.obstacles) == 13
    [centre] = [obstacle for obstacle in venue.obstacles if obstacle.obstacle_id == "b-center"]
    assert centre.position_m[:2] == (200.0, 150.0)
    assert centre.attenuation_db >= max(o.attenuation_db for o in venue.obstacles)
    assert venue.kind is VenueKind.CAMPUS_3D


def test_the_small_campus_keeps_the_loop_pedestrian_a_walks_around_the_central_building() -> None:
    venue = build_campus_small_venue()
    [loop] = venue.routes

    assert loop.route_id == "pedestrian-a-loop"
    assert loop.closed_loop is True
    assert loop.default_speed_mps == 1.4
    xs = [point[0] for point in loop.waypoints_m]
    ys = [point[1] for point in loop.waypoints_m]
    assert min(xs) < 180.0 < 220.0 < max(xs)
    assert min(ys) < 135.0 < 165.0 < max(ys)


# -- 实验室 --------------------------------------------------------------------


def test_the_lab_is_17_85_by_6_90_metres_and_its_live_site_is_never_changed() -> None:
    venue = build_lab_venue()

    assert venue.bounds_m == (0.0, 17.85, 0.0, 6.9, 0.0, 3.2)
    assert venue.kind is VenueKind.INDOOR_LAB
    boundary = venue.site_boundary
    assert boundary.has_live_site is True
    assert boundary.locked_node_ids == ("rru-live-1", "rru-live-2")
    assert boundary.boundary_statement == "不修改现场设备"
    assert boundary.factory_default_snapshot_sha256 == sha256_canonical(live_site_default_state())
    locked = [obstacle for obstacle in venue.obstacles if obstacle.site_locked]
    assert [obstacle.obstacle_id for obstacle in locked] == list(boundary.locked_obstacle_ids)
    assert "partition" in boundary.locked_obstacle_ids
    assert all(not obstacle.editable for obstacle in locked)


def test_the_lab_keeps_a_route_for_each_of_its_two_robot_dogs() -> None:
    venue = build_lab_venue()
    routes = {venue_route.route_id: venue_route for venue_route in venue.routes}

    assert {"dog-01-patrol", "dog-02-patrol"} <= set(routes)
    west, east = routes["dog-01-patrol"], routes["dog-02-patrol"]
    assert west.closed_loop and east.closed_loop
    assert max(point[0] for point in west.waypoints_m) < 8.85
    assert min(point[0] for point in east.waypoints_m) > 9.05


def test_the_lab_ships_the_factory_default_state_of_its_live_site() -> None:
    state = live_site_default_state()

    assert set(state["base_stations"]) == {"rru-live-1", "rru-live-2"}
    assert state["boundary_statement"] == "不修改现场设备"
    assert live_site_default_state() == state


def test_the_lab_ships_three_measured_walks_and_eleven_ray_fields_with_stable_digests() -> None:
    venue = build_lab_venue()
    fields = {field.ref.field_id: field for field in build_lab_fields()}

    walks = [ref.field_id for ref in venue.precomputed_fields if ref.kind == "measured_walk"]
    ray_fields = [ref for ref in venue.precomputed_fields if ref.kind == "ray_field"]
    assert walks == ["walk-test-1", "walk-test-2", "walk-test-3"]
    assert len(ray_fields) == 11
    assert len(venue.precomputed_fields) == 14
    assert {ref.field_id for ref in venue.precomputed_fields} == set(fields)

    for ref in venue.precomputed_fields:
        payload = fields[ref.field_id].payload
        assert sha256_bytes(payload) == ref.artifact_sha256, ref.field_id
        assert ref.uri == lab_field_uri(payload)
        assert ref.source_note


def test_a_measured_walk_is_a_replay_in_the_event_idl_the_laboratory_page_imports() -> None:
    fields = {field.ref.field_id: field for field in build_lab_fields()}

    walk = fields["walk-test-1"]

    assert walk.ref.kind == "measured_walk"
    assert isinstance(walk.document, RealtimeEventBatch)
    assert walk.document.source_kind is RealtimeSourceKind.REPLAY
    events = walk.document.events
    kinds = {event.event_type.value for event in events}
    assert kinds == {"kinematics", "rf_measurement"}
    positions = [
        event.payload["position_m"] for event in events if event.event_type.value == "kinematics"
    ]
    readouts = [
        event.payload["rsrp_dbm"] for event in events if event.event_type.value == "rf_measurement"
    ]
    assert len(positions) >= 30 and len(readouts) == len(positions)
    assert all(-120.0 < value < -20.0 for value in readouts)
    stamps = [event.timestamp_utc for event in events]
    assert stamps == sorted(stamps)


def test_a_ray_field_is_a_coverage_field_over_the_floor_of_the_laboratory() -> None:
    fields = {field.ref.field_id: field for field in build_lab_fields()}

    field = fields["rt-all-2g4"]

    assert isinstance(field.document, CoverageFieldResponse)
    assert field.ref.method
    assert field.ref.center_freq_hz == 2.4e9
    assert field.document.grid.bounds_m == (0.0, 17.85, 0.0, 6.9)
    assert field.document.grid.step_m == 0.25
    assert field.document.metric == "rsrp_dbm"
    values = field.document.values
    assert len(values) == 28 and all(len(row) == 72 for row in values)
    flattest = [value for row in values for value in row]
    assert max(flattest) > min(flattest) + 20.0


def test_the_lab_fields_are_kept_in_a_store_by_one_call_and_found_by_their_references(
    artifact_store: SqliteArtifactStore,
) -> None:
    venue = build_lab_venue()

    refs = store_lab_fields(artifact_store)
    again = store_lab_fields(artifact_store)

    assert refs == tuple(venue.precomputed_fields)
    assert again == refs
    for ref in refs:
        assert artifact_store.verify_file_sha256(ref.uri, ref.artifact_sha256).is_file()
    with pytest.raises(ArtifactIntegrityError):
        artifact_store.verify_file_sha256(refs[0].uri, "0" * 64)


# -- 厂房 -----------------------------------------------------------------------


def test_the_factory_is_a_hall_of_machines_with_an_agv_aisle_and_a_forklift_route() -> None:
    venue = build_factory_venue()

    assert venue.kind is VenueKind.FACTORY
    assert venue.site_boundary == SiteBoundaryConfig()
    assert venue.bounds_m == (0.0, 120.0, 0.0, 72.0, 0.0, 12.0)
    assert len(venue.obstacles) >= 20
    assert any(obstacle.material == "metal" for obstacle in venue.obstacles)
    assert any(obstacle.shape == "cylinder" for obstacle in venue.obstacles)
    assert {"agv-patrol-1", "agv-patrol-2", "forklift-route"} <= {
        venue_route.route_id for venue_route in venue.routes
    }
