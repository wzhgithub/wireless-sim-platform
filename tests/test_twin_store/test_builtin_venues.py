"""Seam S1 and Seam S3 — the venues the platform ships.

Four ``Twin Venue`` documents come with the Digital Twin, and a fifth with the High-Speed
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
    build_factory_venue,
    build_lab_fields,
    build_lab_venue,
    lab_field_uri,
    live_site_default_state,
    store_lab_fields,
)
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


def test_the_platform_ships_four_twin_venues_and_the_corridor_of_the_high_speed_preset() -> None:
    venues = build_all_builtin_venues()

    assert [(venue.venue_id, venue.kind) for venue in venues] == [
        ("campus-binjiang", VenueKind.CAMPUS_3D),
        ("campus-small", VenueKind.CAMPUS_3D),
        ("lab-studio", VenueKind.INDOOR_LAB),
        ("factory-demo", VenueKind.FACTORY),
        ("high-speed-hetero", VenueKind.HIGH_SPEED_CORRIDOR),
    ]
    assert [venue.name for venue in venues] == [
        "滨江科创园",
        "小园区",
        "实验室",
        "厂房",
        "高速异构走廊",
    ]
    assert all(venue.version == "1.0.0" for venue in venues)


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


def test_binjiang_holds_312_buildings_beside_roads_a_river_and_trees(binjiang: TwinVenue) -> None:
    assert len(binjiang.obstacles) == 312
    assert len({obstacle.obstacle_id for obstacle in binjiang.obstacles}) == 312
    assert all(obstacle.shape == "box" for obstacle in binjiang.obstacles)
    assert all(obstacle.editable and not obstacle.site_locked for obstacle in binjiang.obstacles)
    assert all(obstacle.attenuation_db > 0 for obstacle in binjiang.obstacles)
    assert len({obstacle.size_m[2] for obstacle in binjiang.obstacles}) > 50

    drawn = Counter(item.kind for item in binjiang.scenery)
    assert drawn["road"] >= 40
    assert drawn["river"] == 1
    assert drawn["tree"] >= 50
    assert drawn["green"] >= 4
    assert drawn["label"] >= 1


def test_binjiang_keeps_closed_loops_for_its_pedestrians_and_its_vehicles(
    binjiang: TwinVenue,
) -> None:
    loops = {venue_route.route_id: venue_route for venue_route in binjiang.routes}

    assert sorted(loops) == [
        "ped-loop-0",
        "ped-loop-1",
        "ped-loop-2",
        "ped-loop-3",
        "ped-loop-4",
        "ped-loop-5",
        "vehicle-ring-inner",
        "vehicle-ring-outer",
    ]
    assert all(venue_route.closed_loop for venue_route in loops.values())
    assert all(len(venue_route.waypoints_m) >= 3 for venue_route in loops.values())
    assert loops["vehicle-ring-inner"].default_speed_mps > loops["ped-loop-0"].default_speed_mps


def test_binjiang_is_a_campus_one_kilometre_wide(binjiang: TwinVenue) -> None:
    assert binjiang.bounds_m == (0.0, 1000.0, 0.0, 600.0, 0.0, 120.0)
    assert binjiang.kind is VenueKind.CAMPUS_3D
    assert binjiang.site_boundary == SiteBoundaryConfig()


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
