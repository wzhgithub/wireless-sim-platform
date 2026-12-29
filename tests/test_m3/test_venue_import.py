"""Seam — a ``Twin Venue`` imported offline from GeoJSON and OSM XML (M3-T01).

Every document is written here: nothing is fetched, and nothing is read from disk but the
venue's own JSON schema. The metres the tests expect are the ellipsoid's arc lengths, worked
out independently of the projection under test.
"""

from __future__ import annotations

import json
import math
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import jsonschema
import pytest

from wsim import scene_builders
from wsim.contracts import (
    SchemaValidationError,
    TwinVenue,
    VenueKind,
    sha256_bytes,
    sha256_canonical,
)
from wsim.gateway.service import GatewayService
from wsim.scene_builders import (
    DEFAULT_MATERIAL_ATTENUATION_DB,
    MAX_IMPORT_BYTES,
    MAX_OBSTACLES,
    import_geojson_venue,
    import_osm_venue,
    import_venue,
    venue_import,
    wgs84_to_enu,
)
from wsim.scene_builders.venue_import import MAX_ROUTES, MAX_VERTICES_PER_RING
from wsim.scheduler import RunExecutor
from wsim.scheduler.official import official_plugins
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import TwinStore

# A place in Beijing and a square there, 0.0002 degrees on each side.
LON0 = 116.4
LAT0 = 39.9
HALF_LON = 0.0001
HALF_LAT = 0.0001
SEMI_MAJOR_AXIS_M = 6378137.0
FLATTENING = 1.0 / 298.257223563
ECCENTRICITY_SQUARED = FLATTENING * (2.0 - FLATTENING)
ARCSECOND_DEG = 1.0 / 3600.0
COORDINATE_ARGUMENTS = (
    "lon_deg",
    "lat_deg",
    "alt_m",
    "origin_lon_deg",
    "origin_lat_deg",
    "origin_alt_m",
)
VENUE_SCHEMA = Path(__file__).resolve().parents[2] / "schemas" / "twin_venue.schema.json"


def metres_north(lat_deg: float, dlat_deg: float) -> float:
    """Metres along a meridian for ``dlat_deg`` of latitude around ``lat_deg``."""
    phi = math.radians(lat_deg)
    squared = ECCENTRICITY_SQUARED * math.sin(phi) ** 2
    denominator = 1.0 - squared
    curvature = SEMI_MAJOR_AXIS_M * (1.0 - ECCENTRICITY_SQUARED)
    curvature /= denominator * math.sqrt(denominator)
    return curvature * math.radians(dlat_deg)


def metres_east(lat_deg: float, dlon_deg: float) -> float:
    """Metres along a parallel for ``dlon_deg`` of longitude at ``lat_deg``."""
    phi = math.radians(lat_deg)
    curvature = SEMI_MAJOR_AXIS_M / math.sqrt(1.0 - ECCENTRICITY_SQUARED * math.sin(phi) ** 2)
    return curvature * math.cos(phi) * math.radians(dlon_deg)


def square(
    lon: float = LON0,
    lat: float = LAT0,
    half_lon: float = HALF_LON,
    half_lat: float = HALF_LAT,
) -> list[list[float]]:
    """A square ring around ``(lon, lat)``, closed, as GeoJSON positions ``(lon, lat)``."""
    return [
        [lon - half_lon, lat - half_lat],
        [lon + half_lon, lat - half_lat],
        [lon + half_lon, lat + half_lat],
        [lon - half_lon, lat + half_lat],
        [lon - half_lon, lat - half_lat],
    ]


def feature(
    kind: str, coordinates: object, properties: Mapping[str, object] | None = None
) -> dict[str, object]:
    """One GeoJSON feature of the geometry ``kind``."""
    geometry: dict[str, object] = {"type": kind, "coordinates": coordinates}
    return {
        "type": "Feature",
        "geometry": geometry,
        "properties": dict(properties or {}),
    }


def collection(*features: Mapping[str, object]) -> str:
    """A GeoJSON ``FeatureCollection`` of ``features``, as the text a caller would hand over."""
    return json.dumps({"type": "FeatureCollection", "features": list(features)})


def import_document(raw: str | bytes, **options: Any) -> TwinVenue:
    """``raw`` imported as GeoJSON, as the campus of every test.

    ``options`` may name another id, name or version.
    """
    arguments: dict[str, Any] = {"venue_id": "campus", "name": "North Campus"}
    arguments.update(options)
    return import_geojson_venue(raw, **arguments)


def footprint_of(venue: TwinVenue, index: int = 0) -> tuple[tuple[float, float], ...]:
    """The footprint of the venue's ``index``-th obstacle."""
    footprint = venue.obstacles[index].footprint_m
    assert footprint is not None
    return footprint


def refused(call: Callable[[], object], reason: str | None = None) -> SchemaValidationError:
    """Run ``call``: it must raise a ``SchemaValidationError``, one that answers 400."""
    with pytest.raises(SchemaValidationError) as raised:
        call()
    assert raised.value.http_status == 400
    if reason is not None:
        assert raised.value.details["reason"] == reason
    return raised.value


# -- WGS84 to the local tangent plane ----------------------------------------------


@pytest.mark.parametrize(
    ("lon", "lat"),
    [(0.0, 0.0), (116.4, 39.9), (-122.1, 60.0), (10.0, -33.9), (179.9, 89.9), (-180.0, -90.0)],
)
def test_the_origin_is_the_origin_of_its_own_tangent_plane(lon: float, lat: float) -> None:
    east, north, up = wgs84_to_enu(lon, lat, 0.0, origin_lon_deg=lon, origin_lat_deg=lat)

    assert (east, north, up) == (0.0, 0.0, 0.0)
    assert [math.copysign(1.0, value) for value in (east, north, up)] == [1.0, 1.0, 1.0]


def test_a_height_above_the_origin_is_metres_up() -> None:
    above = wgs84_to_enu(LON0, LAT0, 25.0, origin_lon_deg=LON0, origin_lat_deg=LAT0)
    other_origin = wgs84_to_enu(
        LON0, LAT0, 25.0, origin_lon_deg=LON0, origin_lat_deg=LAT0, origin_alt_m=20.0
    )

    assert above == pytest.approx((0.0, 0.0, 25.0), abs=1e-6)
    assert other_origin == pytest.approx((0.0, 0.0, 5.0), abs=1e-6)


@pytest.mark.parametrize(
    ("lon", "lat"),
    [(0.0, 0.0), (116.4, 30.0), (116.4, 39.9), (-122.1, 60.0), (151.2, -33.9)],
)
def test_one_arcsecond_east_and_north_is_the_ellipsoid_arc(lon: float, lat: float) -> None:
    east, north, up = wgs84_to_enu(
        lon + ARCSECOND_DEG, lat, 0.0, origin_lon_deg=lon, origin_lat_deg=lat
    )

    assert east == pytest.approx(metres_east(lat, ARCSECOND_DEG), abs=0.05)
    assert abs(north) < 0.01
    assert abs(up) < 0.01
    east, north, up = wgs84_to_enu(
        lon, lat + ARCSECOND_DEG, 0.0, origin_lon_deg=lon, origin_lat_deg=lat
    )
    assert north == pytest.approx(metres_north(lat, ARCSECOND_DEG), abs=0.05)
    assert abs(east) < 0.01
    assert abs(up) < 0.01


def test_an_arcsecond_is_some_thirty_metres_at_mid_latitude() -> None:
    east, _, _ = wgs84_to_enu(
        LON0 + ARCSECOND_DEG, 30.0, 0.0, origin_lon_deg=LON0, origin_lat_deg=30.0
    )
    _, north, _ = wgs84_to_enu(
        LON0, 30.0 + ARCSECOND_DEG, 0.0, origin_lon_deg=LON0, origin_lat_deg=30.0
    )

    assert 25.0 < east < 31.0
    assert 25.0 < north < 31.0


def test_a_kilometre_east_and_north_is_a_kilometre() -> None:
    """The plane stays true over the extent of a campus, not only over an arcsecond."""
    dlon = 1000.0 / metres_east(LAT0, 1.0)
    dlat = 1000.0 / metres_north(LAT0, 1.0)
    east, north, _ = wgs84_to_enu(LON0 + dlon, LAT0, 0.0, origin_lon_deg=LON0, origin_lat_deg=LAT0)
    east_of_north, north, _ = wgs84_to_enu(
        LON0, LAT0 + dlat, 0.0, origin_lon_deg=LON0, origin_lat_deg=LAT0
    )

    assert east == pytest.approx(1000.0, abs=0.05)
    assert north == pytest.approx(metres_north(LAT0 + dlat / 2.0, dlat), abs=0.05)
    assert abs(east_of_north) < 0.05


def projected(**overrides: Any) -> tuple[float, float, float]:
    """The projection at the place of this file, with ``overrides`` in place of its arguments."""
    arguments: dict[str, Any] = {
        "lon_deg": LON0,
        "lat_deg": LAT0,
        "alt_m": 0.0,
        "origin_lon_deg": LON0,
        "origin_lat_deg": LAT0,
        "origin_alt_m": 0.0,
    }
    arguments.update(overrides)
    return wgs84_to_enu(
        arguments["lon_deg"],
        arguments["lat_deg"],
        arguments["alt_m"],
        origin_lon_deg=arguments["origin_lon_deg"],
        origin_lat_deg=arguments["origin_lat_deg"],
        origin_alt_m=arguments["origin_alt_m"],
    )


@pytest.mark.parametrize("field", COORDINATE_ARGUMENTS)
@pytest.mark.parametrize(
    "bad",
    [math.nan, math.inf, -math.inf, True, False, "116.4", None, [116.4]],
)
def test_a_value_that_is_not_a_finite_number_is_refused(field: str, bad: Any) -> None:
    refused(lambda: projected(**{field: bad}))


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("lon_deg", 180.5),
        ("lon_deg", -180.5),
        ("lat_deg", 90.5),
        ("lat_deg", -90.5),
        ("origin_lon_deg", 180.5),
        ("origin_lat_deg", 90.5),
    ],
)
def test_a_degree_outside_its_range_is_refused(field: str, bad: float) -> None:
    refused(lambda: projected(**{field: bad}))


def test_whole_degrees_are_coordinates_too() -> None:
    east, north, up = wgs84_to_enu(116, 39, 0, origin_lon_deg=116, origin_lat_deg=39)

    assert (east, north, up) == (0.0, 0.0, 0.0)


def test_the_limits_and_the_material_table_are_what_the_specification_names() -> None:
    assert MAX_IMPORT_BYTES == 4 * 1024 * 1024
    assert MAX_OBSTACLES == 2000
    assert MAX_VERTICES_PER_RING == 512
    assert MAX_ROUTES == 500
    assert isinstance(DEFAULT_MATERIAL_ATTENUATION_DB, MappingProxyType)
    assert dict(DEFAULT_MATERIAL_ATTENUATION_DB) == {
        "concrete": 15.0,
        "brick": 12.0,
        "glass": 3.0,
        "wood": 6.0,
        "metal": 25.0,
        "stone": 14.0,
        "default": 12.0,
    }
    with pytest.raises(TypeError):
        cast("dict[str, float]", DEFAULT_MATERIAL_ATTENUATION_DB)["glass"] = 99.0


def test_the_package_exports_its_public_names() -> None:
    assert set(scene_builders.__all__) == {
        "DEFAULT_MATERIAL_ATTENUATION_DB",
        "MAX_IMPORT_BYTES",
        "MAX_OBSTACLES",
        "MAX_VERTICES_PER_RING",
        "wgs84_to_enu",
        "import_geojson_venue",
        "import_osm_venue",
        "import_venue",
    }
    assert scene_builders.wgs84_to_enu is venue_import.wgs84_to_enu
    assert scene_builders.import_venue is venue_import.import_venue


# -- GeoJSON -----------------------------------------------------------------------


def test_a_collection_of_buildings_and_a_road_is_imported_as_obstacles_and_a_route() -> None:
    library = feature("Polygon", [square()], {"name": "Library", "height": "18 m"})
    labs = feature("Polygon", [square(lon=116.401)], {"building": "yes", "building:levels": 4})
    hall = feature("Polygon", [square(lon=116.402)], {"building": "yes"})
    walk = feature("LineString", [[116.3995, 39.9002], [116.4025, 39.9002]], {"name": "The Walk"})
    venue = import_document(collection(library, labs, hall, walk))

    assert [obstacle.obstacle_id for obstacle in venue.obstacles] == [
        "obstacle-0001",
        "obstacle-0002",
        "obstacle-0003",
    ]
    assert [obstacle.shape for obstacle in venue.obstacles] == ["polygon"] * 3
    assert [obstacle.size_m[2] for obstacle in venue.obstacles] == [18.0, 14.0, 12.0]
    assert venue.obstacles[0].name == "Library"
    assert [route.route_id for route in venue.routes] == ["route-0001"]
    (route,) = venue.routes
    assert route.name == "The Walk"
    assert route.closed_loop is False
    assert route.default_speed_mps == 1.0
    assert [point[2] for point in route.waypoints_m] == [0.0, 0.0]
    # The road runs west to east, as its longitudes rise.
    (west, _), (east, _) = [point[:2] for point in route.waypoints_m]
    assert east > west


def test_one_feature_is_imported_as_it_is_without_a_collection_around_it() -> None:
    venue = import_document(json.dumps(feature("Polygon", [square()])))

    assert len(venue.obstacles) == 1
    assert len(venue.routes) == 0


def test_a_polygon_is_its_outer_ring_in_metres_east_and_north_of_the_origin() -> None:
    ring = square()
    venue = import_document(collection(feature("Polygon", [ring])), origin=(LON0, LAT0))
    obstacle = venue.obstacles[0]

    assert footprint_of(venue) == tuple(
        wgs84_to_enu(lon, lat, 0.0, origin_lon_deg=LON0, origin_lat_deg=LAT0)[:2]
        for lon, lat in ring[:-1]
    )
    # A degree of latitude is longer than one of longitude here, so the ring is taller in y.
    assert obstacle.size_m[0] == pytest.approx(metres_east(LAT0, 2 * HALF_LON), abs=1e-3)
    assert obstacle.size_m[1] == pytest.approx(metres_north(LAT0, 2 * HALF_LAT), abs=1e-3)
    assert obstacle.size_m[0] < obstacle.size_m[1]
    assert obstacle.position_m == pytest.approx((0.0, 0.0, 0.0), abs=1e-4)
    assert obstacle.rotation_deg == (0.0, 0.0, 0.0)
    assert obstacle.editable is True
    assert obstacle.site_locked is False


def test_a_polygon_is_imported_by_its_outer_ring_and_its_holes_are_left_out() -> None:
    courtyard = square(half_lon=HALF_LON / 5.0, half_lat=HALF_LAT / 5.0)
    venue = import_document(collection(feature("Polygon", [square(), courtyard])))

    assert len(footprint_of(venue)) == 4


def test_a_multipolygon_is_imported_as_one_obstacle_for_each_of_its_parts() -> None:
    venue = import_document(
        collection(feature("MultiPolygon", [[square()], [square(lon=116.401)]]))
    )

    assert [obstacle.obstacle_id for obstacle in venue.obstacles] == [
        "obstacle-0001",
        "obstacle-0002",
    ]
    assert [obstacle.shape for obstacle in venue.obstacles] == ["polygon", "polygon"]
    west, east = footprint_of(venue), footprint_of(venue, 1)
    assert max(x for x, _ in west) < min(x for x, _ in east)


@pytest.mark.parametrize(
    ("properties", "height"),
    [
        ({"height": "18 m"}, 18.0),
        ({"height": "15m"}, 15.0),
        ({"height": "15"}, 15.0),
        ({"height": 15}, 15.0),
        ({"height": 7.5}, 7.5),
        ({"height": " 22.5 metres "}, 22.5),
        ({"building:height": "22.5 m"}, 22.5),
        ({"height": "30", "building:height": "40"}, 30.0),
    ],
)
def test_a_height_is_read_from_a_number_or_a_tag_with_a_unit(
    properties: dict[str, object], height: float
) -> None:
    venue = import_document(collection(feature("Polygon", [square()], properties)))

    assert venue.obstacles[0].size_m[2] == height


@pytest.mark.parametrize(
    ("properties", "height"),
    [
        ({"building:levels": 4}, 14.0),
        ({"building:levels": "4"}, 14.0),
        ({"levels": 2}, 7.0),
        ({"building": "yes", "building:levels": 1}, 3.5),
        ({"building": "yes"}, 12.0),
        ({}, 12.0),
    ],
)
def test_a_building_without_a_height_gets_its_levels_and_then_the_default(
    properties: dict[str, object], height: float
) -> None:
    venue = import_document(collection(feature("Polygon", [square()], properties)))

    assert venue.obstacles[0].size_m[2] == height


def test_a_building_without_a_height_takes_the_default_the_caller_names() -> None:
    venue = import_document(collection(feature("Polygon", [square()])), default_height_m=9.5)

    assert venue.obstacles[0].size_m[2] == 9.5


@pytest.mark.parametrize(
    ("properties", "material", "attenuation_db"),
    [
        ({"material": "glass"}, "glass", 3.0),
        ({"building:material": "Glass"}, "glass", 3.0),
        ({"material": "CONCRETE"}, "concrete", 15.0),
        ({"building:material": " metal "}, "metal", 25.0),
        ({"material": "brick"}, "brick", 12.0),
        ({"material": "wood"}, "wood", 6.0),
        ({"material": "stone"}, "stone", 14.0),
        ({"material": "copper"}, "copper", 12.0),
        ({"building": "yes"}, "concrete", 12.0),
        ({}, "concrete", 12.0),
    ],
)
def test_the_material_names_a_row_of_the_table_and_its_attenuation_is_taken(
    properties: dict[str, object], material: str, attenuation_db: float
) -> None:
    venue = import_document(collection(feature("Polygon", [square()], properties)))
    obstacle = venue.obstacles[0]

    assert (obstacle.material, obstacle.attenuation_db) == (material, attenuation_db)


def test_an_explicit_attenuation_overrides_the_material() -> None:
    walled = feature("Polygon", [square()], {"material": "glass", "attenuation_db": 40})
    pavilion = feature("Polygon", [square(lon=116.401)], {"attenuation_db": "0"})
    venue = import_document(collection(walled, pavilion))

    assert (venue.obstacles[0].material, venue.obstacles[0].attenuation_db) == ("glass", 40.0)
    assert venue.obstacles[1].attenuation_db == 0.0


def test_the_origin_note_records_how_the_metres_were_made() -> None:
    raw = collection(feature("Polygon", [square()]))
    venue = import_document(raw, origin=(116.5, 39.8))
    note = venue.coordinate_system.origin_note

    assert "(lon, lat)" in note
    assert "ENU" in note
    assert "WGS84" in note
    assert "(116.5, 39.8, 0.0)" in note
    assert "height_datum" in note
    assert "relative_to_ground" in note
    assert "flat-earth" in note.lower()
    assert sha256_bytes(raw.encode("utf-8")) in note
    assert venue.coordinate_system.basemap_uri is None
    assert venue.coordinate_system.basemap_sha256 is None


def test_the_digest_in_the_note_is_of_the_document_and_of_nothing_else() -> None:
    first = collection(feature("Polygon", [square()]))
    second = collection(feature("Polygon", [square(lon=116.401)]))

    first_note = import_document(first).coordinate_system.origin_note
    second_note = import_document(second).coordinate_system.origin_note

    assert sha256_bytes(first.encode("utf-8")) in first_note
    assert sha256_bytes(second.encode("utf-8")) in second_note
    assert sha256_bytes(second.encode("utf-8")) not in first_note


def ring_lonlat(
    count: int,
    radius_m: float,
    lon: float = LON0,
    lat: float = LAT0,
) -> list[list[float]]:
    """``count`` distinct positions round ``(lon, lat)`` on a circle of ``radius_m``, closed."""
    ring: list[list[float]] = []
    for index in range(count):
        angle = 2.0 * math.pi * index / count
        ring.append(
            [
                lon + math.degrees(radius_m * math.cos(angle) / metres_east(lat, 1.0)),
                lat + math.degrees(radius_m * math.sin(angle) / metres_north(lat, 1.0)),
            ]
        )
    ring.append(list(ring[0]))
    return ring


def campus_of_squares(count: int) -> str:
    """A collection of ``count`` separate four-cornered buildings on a grid."""
    features = []
    for index in range(count):
        lon = LON0 + 2.4 * HALF_LON * (index % 50)
        lat = LAT0 + 1.8 * HALF_LAT * (index // 50)
        features.append(feature("Polygon", [ring_lonlat(4, 8.0, lon=lon, lat=lat)]))
    return collection(*features)


def test_without_an_origin_the_centre_of_the_features_is_the_origin() -> None:
    venue = import_document(collection(feature("Polygon", [square(lon=116.401)])))

    xs = [x for x, _ in footprint_of(venue)]
    ys = [y for _, y in footprint_of(venue)]
    assert min(xs) == pytest.approx(-max(xs), abs=1e-4)
    assert min(ys) == pytest.approx(-max(ys), abs=1e-4)


@pytest.mark.parametrize(
    "origin",
    [
        (181.0, 39.9),
        (116.4, 91.0),
        (math.nan, 39.9),
        (True, 39.9),
        ("116.4", "39.9"),
        (116.4,),
        (116.4, 39.9, 0.0),
    ],
)
def test_an_origin_that_is_not_a_longitude_and_a_latitude_is_refused(origin: Any) -> None:
    refused(lambda: import_document(collection(feature("Polygon", [square()])), origin=origin))


def test_features_on_both_sides_of_the_antimeridian_are_refused() -> None:
    """On each side of the line the longitude jumps by 360 degrees. Taken as they are written,
    two neighbouring places would be put half a world apart."""
    west = feature("Polygon", [square(lon=179.99)])
    east = feature("Polygon", [square(lon=-179.99)])

    assert len(import_document(collection(west)).obstacles) == 1
    assert len(import_document(collection(east)).obstacles) == 1
    refused(lambda: import_document(collection(west, east)), "too_wide")


def test_the_bounds_enclose_everything_with_a_margin_and_a_roof_clearance() -> None:
    road = feature("LineString", [[116.399, 39.901], [116.403, 39.901]], {"highway": "road"})
    venue = import_document(collection(feature("Polygon", [square()], {"height": 20}), road))

    xs = [x for x, _ in footprint_of(venue)]
    xs += [x for x, _, _ in venue.routes[0].waypoints_m]
    ys = [y for _, y in footprint_of(venue)]
    ys += [y for _, y, _ in venue.routes[0].waypoints_m]
    min_x, max_x, min_y, max_y, min_z, max_z = venue.bounds_m
    assert (min_x, max_x) == pytest.approx((min(xs) - 10.0, max(xs) + 10.0))
    assert (min_y, max_y) == pytest.approx((min(ys) - 10.0, max(ys) + 10.0))
    assert (min_z, max_z) == (0.0, 30.0)


def test_the_bounds_of_a_place_with_no_building_still_leave_room_above_the_ground() -> None:
    road = feature("LineString", [[116.4, 39.9], [116.4, 39.9002]])
    venue = import_document(collection(road))

    assert venue.bounds_m[4:] == (0.0, 10.0)
    assert venue.bounds_m[0] < 0.0 < venue.bounds_m[1]


def test_the_same_document_makes_the_same_venue_every_time() -> None:
    raw = collection(
        feature("Polygon", [square()], {"height": "18 m", "material": "glass"}),
        feature("LineString", [[116.3995, 39.9002], [116.4025, 39.9002]]),
    )
    venues = (import_document(raw), import_document(raw), import_document(raw.encode("utf-8")))

    assert len({sha256_canonical(venue.model_dump(mode="json")) for venue in venues}) == 1
    assert venues[0] == venues[1] == venues[2]


def test_a_venue_takes_its_identity_from_the_caller() -> None:
    venue = import_document(
        collection(feature("Polygon", [square()])),
        venue_id="harbour",
        name="Harbour",
        version="2.0.0",
        kind=VenueKind.FACTORY,
        seed=7,
    )

    assert venue.venue_id == "harbour"
    assert venue.name == "Harbour"
    assert venue.version == "2.0.0"
    assert venue.kind is VenueKind.FACTORY
    assert venue.seed == 7
    assert venue.description == ""
    assert venue.scenery == ()
    assert venue.site_boundary.has_live_site is False


def test_a_ground_building_rises_from_the_ground() -> None:
    """A polygon rises from ``position_m[2]`` by ``size_m[2]``: the contract says so, and so the
    ray caster and the console read it. A building measured from the ground stands on the ground
    instead of floating half its height above it."""
    venue = import_document(collection(feature("Polygon", [square()], {"height": 18})))
    obstacle = venue.obstacles[0]

    assert obstacle.position_m[2] == 0.0
    assert obstacle.position_m[2] + obstacle.size_m[2] == 18.0


def test_heights_above_mean_sea_level_are_altitudes_of_the_roof() -> None:
    on_a_hill = feature("Polygon", [square()], {"height": 30, "ele": 12})
    at_sea_level = feature("Polygon", [square(lon=116.401)], {"height": 8})
    venue = import_document(collection(on_a_hill, at_sea_level), height_datum="amsl")
    hill, sea = venue.obstacles

    assert (hill.position_m[2], hill.size_m[2]) == (12.0, 18.0)
    assert (sea.position_m[2], sea.size_m[2]) == (0.0, 8.0)
    assert "height_datum" in venue.coordinate_system.origin_note
    assert "amsl" in venue.coordinate_system.origin_note


def test_a_feature_without_properties_is_imported_with_the_defaults() -> None:
    bare: dict[str, object] = {
        "type": "Feature",
        "geometry": {"type": "Polygon", "coordinates": [square()]},
        "properties": None,
    }
    obstacle = import_document(json.dumps(bare)).obstacles[0]

    assert (obstacle.name, obstacle.size_m[2], obstacle.attenuation_db) == ("", 12.0, 12.0)


def test_a_polygon_that_is_a_road_area_is_not_a_building() -> None:
    plaza = feature("Polygon", [square()], {"highway": "pedestrian"})
    venue = import_document(collection(plaza, feature("Polygon", [square(lon=116.401)])))

    assert len(venue.obstacles) == 1
    assert len(venue.routes) == 0


@pytest.mark.parametrize(
    ("kind", "coordinates"),
    [
        ("Point", [116.4, 39.9]),
        ("MultiPoint", [[116.4, 39.9]]),
        ("GeometryCollection", {"geometries": []}),
        ("torus", []),
        ("Polygon", []),
    ],
)
def test_a_geometry_that_holds_no_building_and_no_road_is_left_out(
    kind: str, coordinates: object
) -> None:
    building = feature("Polygon", [square()])
    venue = import_document(collection(feature(kind, coordinates), building))

    assert [obstacle.obstacle_id for obstacle in venue.obstacles] == ["obstacle-0001"]
    assert venue.routes == ()


def test_a_feature_without_a_geometry_is_left_out() -> None:
    empty: dict[str, object] = {"type": "Feature", "geometry": None, "properties": {}}
    venue = import_document(collection(empty, feature("Polygon", [square()])))

    assert len(venue.obstacles) == 1


def test_a_multipolygon_is_imported_by_the_parts_that_cover_ground() -> None:
    a_line = [[116.4, 39.9], [116.4002, 39.9], [116.4004, 39.9], [116.4, 39.9]]
    venue = import_document(collection(feature("MultiPolygon", [[a_line], [square()]])))

    assert [obstacle.obstacle_id for obstacle in venue.obstacles] == ["obstacle-0001"]


def test_a_ring_that_covers_no_ground_is_left_out() -> None:
    two_corners = [[116.4, 39.9], [116.4001, 39.9], [116.4, 39.9]]
    along_a_line = [[116.4, 39.9], [116.4002, 39.9], [116.4004, 39.9], [116.4, 39.9]]
    one_place = [[116.4, 39.9]] * 5
    venue = import_document(
        collection(
            feature("Polygon", [two_corners]),
            feature("Polygon", [along_a_line]),
            feature("Polygon", [one_place]),
            feature("Polygon", [[]]),
            feature("Polygon", [square()]),
        )
    )

    assert [obstacle.obstacle_id for obstacle in venue.obstacles] == ["obstacle-0001"]
    assert len(footprint_of(venue)) == 4


def test_a_line_that_goes_nowhere_is_left_out() -> None:
    venue = import_document(
        collection(
            feature("LineString", [[116.4, 39.9], [116.4, 39.9]]),
            feature("LineString", [[116.4, 39.9]]),
            feature("LineString", [[116.4, 39.9001], [116.4001, 39.9001]]),
        )
    )

    assert [route.route_id for route in venue.routes] == ["route-0001"]
    assert len(venue.routes[0].waypoints_m) == 2


def test_each_part_of_a_multilinestring_is_a_route_of_its_own() -> None:
    south = [[116.3995, 39.9002], [116.4025, 39.9002]]
    north = [[116.3995, 39.9004], [116.4025, 39.9004]]
    going_nowhere = [[116.4, 39.9]]
    lanes = feature("MultiLineString", [south, north, going_nowhere], {"highway": "footway"})
    venue = import_document(collection(lanes))

    assert [route.route_id for route in venue.routes] == ["route-0001", "route-0002"]
    assert [len(route.waypoints_m) for route in venue.routes] == [2, 2]
    first_north = venue.routes[0].waypoints_m[0][1]
    second_north = venue.routes[1].waypoints_m[0][1]
    assert second_north > first_north
    assert venue.obstacles == ()


def test_a_road_that_closes_on_itself_is_a_closed_loop() -> None:
    ring = ring_lonlat(6, 30.0)
    venue = import_document(collection(feature("LineString", ring)))

    (route,) = venue.routes
    assert route.closed_loop is True
    assert len(route.waypoints_m) == 6


@pytest.mark.parametrize(
    "raw",
    [
        '{"type": "FeatureCollection", "features": [{"type": "Feature", "geometry":'
        ' {"type": "Point", "coordinates": [NaN, 39.9]}}]}',
        '{"type": "FeatureCollection", "features": [{"type": "Feature", "geometry":'
        ' {"type": "Point", "coordinates": [Infinity, 39.9]}}]}',
        '{"type": "FeatureCollection", "features": [{"type": "Feature", "geometry":'
        ' {"type": "Point", "coordinates": [-Infinity, 39.9]}}]}',
        '{"type": "FeatureCollection", "features": [',
        "",
        "not json",
        "[" * 100_000 + "]" * 100_000,
        '{"type": "FeatureCollection", "features": [], "trailing":',
    ],
    ids=["NaN", "Infinity", "-Infinity", "truncated", "empty", "not-json", "nested", "comma"],
)
def test_text_that_is_not_strict_json_is_refused(raw: str) -> None:
    refused(lambda: import_document(raw), "invalid_json")


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        "null",
        "5",
        '"text"',
        '{"type": "GeometryCollection", "geometries": []}',
        '{"type": "FeatureCollection"}',
        '{"type": "FeatureCollection", "features": {}}',
        '{"type": "FeatureCollection", "features": [7]}',
        '{"type": "FeatureCollection", "features": [{"type": "Point", "coordinates": [1, 2]}]}',
        '{"type": "Feature", "geometry": 5}',
        '{"type": "Feature", "geometry": {"type": "Polygon"}}',
        '{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": {}}}',
        '{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[[1, 2]], 5]}}',
        '{"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[1, 2]]},'
        ' "properties": 5}',
        '{"type": "Feature", "geometry": {"type": "MultiPolygon", "coordinates": [5]}}',
        '{"type": "Feature", "geometry": {"type": "MultiLineString", "coordinates": [5]}}',
    ],
)
def test_a_document_that_is_not_a_collection_of_features_is_refused(raw: str) -> None:
    refused(lambda: import_document(raw))


@pytest.mark.parametrize(
    "position",
    [
        [181.0, 0.0],
        [0.0, 91.0],
        [True, 0.0],
        ["116.4", 39.9],
        [1e400, 0.0],
        [10**400, 0.0],
        [1.0],
        [[1.0, 2.0]],
        None,
    ],
    ids=[
        "lon-too-large",
        "lat-too-large",
        "bool",
        "string",
        "float-overflow",
        "int-overflow",
        "one-number",
        "nested",
        "null",
    ],
)
def test_a_position_that_is_not_a_longitude_and_a_latitude_is_refused(position: object) -> None:
    raw = json.dumps(
        {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [[position]]}}
            ],
        }
    )

    refused(lambda: import_document(raw))


@pytest.mark.parametrize(
    "raw",
    [
        collection(),
        collection(feature("Point", [116.4, 39.9])),
        collection(feature("Polygon", [[[116.4, 39.9], [116.4001, 39.9], [116.4, 39.9]]])),
    ],
    ids=["no-features", "a-point", "a-ring-without-area"],
)
def test_a_place_with_nothing_to_import_is_refused(raw: str) -> None:
    refused(lambda: import_document(raw), "no_usable_features")


def test_a_document_past_the_byte_limit_is_refused_and_the_limit_itself_is_read() -> None:
    raw = collection(feature("Polygon", [square()]))
    padding = " " * (MAX_IMPORT_BYTES - len(raw.encode("utf-8")))

    assert import_document(padding + raw).obstacles[0].shape == "polygon"
    refused(lambda: import_document(padding + raw + " "), "import_too_large")
    refused(lambda: import_document((padding + raw + " ").encode("utf-8")), "import_too_large")
    refused(lambda: import_document("米" * (MAX_IMPORT_BYTES // 3 + 1)), "import_too_large")


def test_one_obstacle_more_than_the_limit_is_refused_and_the_limit_itself_is_taken() -> None:
    venue = import_document(campus_of_squares(MAX_OBSTACLES))

    assert len(venue.obstacles) == MAX_OBSTACLES
    assert venue.obstacles[-1].obstacle_id == "obstacle-2000"
    assert [obstacle.obstacle_id for obstacle in venue.obstacles] == sorted(
        obstacle.obstacle_id for obstacle in venue.obstacles
    )
    refused(lambda: import_document(campus_of_squares(MAX_OBSTACLES + 1)), "too_many_obstacles")


def test_one_route_more_than_the_limit_is_refused_and_the_limit_itself_is_taken() -> None:
    def roads(count: int) -> str:
        return collection(
            *(
                feature("LineString", [[LON0, LAT0 + 0.0001 * index], [LON0 + 0.0001, LAT0]])
                for index in range(count)
            )
        )

    assert len(import_document(roads(MAX_ROUTES)).routes) == MAX_ROUTES
    refused(lambda: import_document(roads(MAX_ROUTES + 1)), "too_many_routes")


def test_a_ring_with_more_vertices_than_the_limit_is_refused_and_the_limit_is_taken() -> None:
    widest = collection(feature("Polygon", [ring_lonlat(MAX_VERTICES_PER_RING, 50.0)]))
    wider = collection(feature("Polygon", [ring_lonlat(MAX_VERTICES_PER_RING + 1, 50.0)]))

    assert len(footprint_of(import_document(widest))) == MAX_VERTICES_PER_RING
    refused(lambda: import_document(wider), "too_many_vertices")


@pytest.mark.parametrize(
    "properties",
    [
        {"height": -5},
        {"height": 0},
        {"height": "0 m"},
        {"height": "tall"},
        {"height": "50 ft"},
        {"height": "15 m; 20 m"},
        {"height": True},
        {"height": []},
        {"building:levels": -2},
        {"building:levels": 0},
        {"building:levels": "ground"},
    ],
    ids=[
        "negative",
        "zero",
        "zero-with-unit",
        "a-word",
        "feet",
        "two-heights",
        "bool",
        "list",
        "negative-levels",
        "no-levels",
        "levels-are-a-word",
    ],
)
def test_a_height_that_does_not_make_a_building_is_refused(properties: dict[str, object]) -> None:
    raw = collection(feature("Polygon", [square()], properties))

    refused(lambda: import_document(raw), "invalid_height")


@pytest.mark.parametrize(
    "attenuation_db",
    [-1, "loud", True, [3]],
    ids=["negative", "a-word", "bool", "list"],
)
def test_an_attenuation_that_is_not_a_non_negative_number_is_refused(
    attenuation_db: object,
) -> None:
    raw = collection(feature("Polygon", [square()], {"attenuation_db": attenuation_db}))

    refused(lambda: import_document(raw), "invalid_attenuation")


def test_a_number_too_large_to_be_a_number_is_refused() -> None:
    """A JSON number beyond what a float holds is read as an infinity, which no body can be
    tall by and no wall can lose. ``json.dumps`` would write it as ``Infinity``, so the
    document is written by hand."""
    ring = json.dumps(square())
    opening = '{"type": "Feature", "geometry": {"type": "Polygon", "coordinates": ['
    tall = opening + ring + ']}, "properties": {"height": 1e400}}'
    loud = opening + ring + ']}, "properties": {"attenuation_db": 1e400}}'

    refused(lambda: import_document(tall), "invalid_height")
    refused(lambda: import_document(loud), "invalid_attenuation")


@pytest.mark.parametrize(
    ("properties", "datum"),
    [
        ({"building:levels": 1e308}, "relative_to_ground"),
        ({"building:levels": 1e308}, "amsl"),
        ({"height": 1e308, "ele": -1e308}, "amsl"),
        ({"building:levels": 2.9e307, "ele": 1e308}, "amsl"),
    ],
    ids=[
        "storeys-overflow",
        "storeys-overflow-above-sea",
        "roof-above-a-sunken-ground-overflows",
        "roof-above-a-high-ground-overflows",
    ],
)
def test_a_height_that_overflows_a_number_is_refused_as_a_height(
    properties: dict[str, object], datum: Any
) -> None:
    """A number of storeys can multiply up to more than any number holds, and a roof far
    above its ground can add up to one. Such a height was once left to the venue's own
    validation, which answered with its own error instead of the importer's."""
    raw = collection(feature("Polygon", [square()], properties))

    refused(lambda: import_document(raw, height_datum=datum), "invalid_height")


def test_a_number_of_storeys_that_overflows_is_refused_in_osm_xml_too() -> None:
    nodes, refs = square_nodes()
    towering = way(1, refs, {"building": "yes", "building:levels": "6" + "0" * 307})

    refused(lambda: import_osm_document(osm(nodes, towering)), "invalid_height")


@pytest.mark.parametrize(
    "height",
    [1.79e308, sys.float_info.max],
    ids=["near-the-largest-number", "the-largest-number"],
)
def test_the_largest_finite_height_is_taken_and_keeps_the_roof_and_the_bounds_finite(
    height: float,
) -> None:
    """No upper limit is set on a height: a finite one above zero is taken, however large.

    A body measured from the ground stands on the ground, so its roof is its height and
    nothing more. The bounds end ten metres above the roof, an addition far too small to
    change a number of that size, so they stay finite as well."""
    venue = import_document(collection(feature("Polygon", [square()], {"height": height})))
    obstacle = venue.obstacles[0]

    assert obstacle.position_m[2] == 0.0
    assert obstacle.size_m[2] == height
    assert math.isfinite(obstacle.position_m[2] + obstacle.size_m[2])
    assert venue.bounds_m[4:] == (0.0, height)
    assert all(math.isfinite(value) for value in venue.bounds_m)


@pytest.mark.parametrize(
    "options",
    [
        {"venue_id": ""},
        {"name": ""},
        {"version": ""},
        {"seed": -1},
        {"seed": "seven"},
        {"kind": "shed"},
        {"default_height_m": 0.0},
        {"default_height_m": -3.0},
        {"default_height_m": math.nan},
        {"height_datum": "ground"},
    ],
    ids=[
        "no-id",
        "no-name",
        "no-version",
        "negative-seed",
        "seed-is-a-word",
        "unknown-kind",
        "no-default-height",
        "negative-default-height",
        "nan-default-height",
        "unknown-datum",
    ],
)
def test_an_option_that_does_not_make_a_venue_is_refused(options: dict[str, Any]) -> None:
    refused(lambda: import_document(collection(feature("Polygon", [square()])), **options))


def test_text_that_is_not_utf8_or_not_text_at_all_is_refused() -> None:
    not_utf8 = b'{"type": "FeatureCollection", "features": [\xff]}'
    refused(lambda: import_document(not_utf8), "not_utf8")
    nothing: object = None
    refused(lambda: import_document(cast("str | bytes", nothing)), "invalid_source_type")
    refused(lambda: import_document(cast("str | bytes", 5)), "invalid_source_type")


def test_a_byte_order_mark_is_not_part_of_the_document() -> None:
    raw = collection(feature("Polygon", [square()]))

    assert import_document(b"\xef\xbb\xbf" + raw.encode("utf-8")) == import_document(raw)
    assert import_document("\ufeff" + raw) == import_document(raw)


# -- OSM XML -----------------------------------------------------------------------


def osm(*body: str) -> str:
    """An OSM XML document with ``body`` inside its root element."""
    return '<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">' + "".join(body) + "</osm>"


def node(node_id: int, lon: float, lat: float) -> str:
    """An OSM node. The file gives its latitude before its longitude."""
    return f'<node id="{node_id}" lat="{lat}" lon="{lon}"/>'


def way(way_id: int, refs: Sequence[int], tags: Mapping[str, str] | None = None) -> str:
    """An OSM way through the nodes ``refs``, carrying ``tags``."""
    references = "".join(f'<nd ref="{ref}"/>' for ref in refs)
    labelled = "".join(f'<tag k="{key}" v="{value}"/>' for key, value in (tags or {}).items())
    return f'<way id="{way_id}">{references}{labelled}</way>'


def square_nodes(
    first: int = 1, lon: float = LON0, lat: float = LAT0
) -> tuple[str, tuple[int, ...]]:
    """The nodes at the corners of the square, and the references that close a way through them."""
    corners = [
        (lon - HALF_LON, lat - HALF_LAT),
        (lon + HALF_LON, lat - HALF_LAT),
        (lon + HALF_LON, lat + HALF_LAT),
        (lon - HALF_LON, lat + HALF_LAT),
    ]
    nodes = "".join(node(first + index, *corner) for index, corner in enumerate(corners))
    return nodes, (first, first + 1, first + 2, first + 3, first)


def import_osm_document(raw: str | bytes, **options: Any) -> TwinVenue:
    """``raw`` imported as OSM XML, as the campus of every test.

    ``options`` may name another id, name or version.
    """
    arguments: dict[str, Any] = {"venue_id": "campus", "name": "North Campus"}
    arguments.update(options)
    return import_osm_venue(raw, **arguments)


def flat(points: Iterable[tuple[float, ...]]) -> list[float]:
    """Every number of ``points``, one after another."""
    return [value for point in points for value in point]


def test_closed_building_ways_and_highway_ways_are_imported() -> None:
    nodes, refs = square_nodes()
    block = way(1, refs, {"building": "yes", "name": "Library", "height": "18 m"})
    ring_road = way(2, refs, {"highway": "service"})
    lane = way(3, (5, 6), {"highway": "footway", "name": "The Walk"})
    walk_nodes = node(5, 116.3995, 39.9002) + node(6, 116.4025, 39.9002)
    venue = import_osm_document(osm(nodes, walk_nodes, block, ring_road, lane), origin=(LON0, LAT0))

    assert [obstacle.obstacle_id for obstacle in venue.obstacles] == ["obstacle-0001"]
    assert venue.obstacles[0].shape == "polygon"
    assert venue.obstacles[0].name == "Library"
    assert venue.obstacles[0].size_m[2] == 18.0
    assert [route.route_id for route in venue.routes] == ["route-0001", "route-0002"]
    loop, walk = venue.routes
    assert (loop.closed_loop, len(loop.waypoints_m)) == (True, 4)
    assert (walk.closed_loop, walk.name) == (False, "The Walk")
    assert walk.waypoints_m == (
        (*wgs84_to_enu(116.3995, 39.9002, 0.0, origin_lon_deg=LON0, origin_lat_deg=LAT0)[:2], 0.0),
        (*wgs84_to_enu(116.4025, 39.9002, 0.0, origin_lon_deg=LON0, origin_lat_deg=LAT0)[:2], 0.0),
    )


def test_the_same_building_from_osm_xml_and_geojson_stands_in_the_same_place() -> None:
    nodes, refs = square_nodes()
    library = way(1, refs, {"building": "yes", "height": "18 m"})
    from_osm = import_osm_document(osm(nodes, library))
    heights = {"height": "18 m"}
    from_geojson = import_document(collection(feature("Polygon", [square()], heights)))

    assert from_osm.bounds_m == pytest.approx(from_geojson.bounds_m)
    assert from_osm.obstacles[0].size_m == pytest.approx(from_geojson.obstacles[0].size_m)
    east_north_of = [footprint_of(venue) for venue in (from_osm, from_geojson)]
    gaps = [
        abs(osm_value - geojson_value)
        for osm_value, geojson_value in zip(*[flat(ring) for ring in east_north_of], strict=True)
    ]
    assert max(gaps) < 1e-6


def test_ways_may_come_before_their_nodes() -> None:
    nodes, refs = square_nodes()
    block = way(1, refs, {"building": "yes"})

    ahead = import_osm_document(osm(block, nodes))
    after = import_osm_document(osm(nodes, block))

    assert (ahead.obstacles, ahead.routes, ahead.bounds_m) == (
        after.obstacles,
        after.routes,
        after.bounds_m,
    )


@pytest.mark.parametrize(
    ("tags", "height", "material", "attenuation_db"),
    [
        ({"building": "yes", "height": "18 m"}, 18.0, "concrete", 12.0),
        ({"building": "yes", "building:height": "22.5"}, 22.5, "concrete", 12.0),
        ({"building": "yes", "building:levels": "4"}, 14.0, "concrete", 12.0),
        ({"building": "yes"}, 12.0, "concrete", 12.0),
        ({"building": "yes", "building:material": "glass"}, 12.0, "glass", 3.0),
        ({"building": "yes", "material": "metal"}, 12.0, "metal", 25.0),
        (
            {"building": "yes", "building:material": "brick", "attenuation_db": "20"},
            12.0,
            "brick",
            20.0,
        ),
    ],
)
def test_osm_tags_decide_the_height_the_material_and_the_attenuation(
    tags: dict[str, str], height: float, material: str, attenuation_db: float
) -> None:
    nodes, refs = square_nodes()
    obstacle = import_osm_document(osm(nodes, way(1, refs, tags))).obstacles[0]

    assert obstacle.size_m[2] == height
    assert (obstacle.material, obstacle.attenuation_db) == (material, attenuation_db)


def test_a_way_that_is_no_building_and_no_road_is_left_out() -> None:
    nodes, refs = square_nodes()
    venue = import_osm_document(
        osm(
            nodes,
            way(1, refs, {"building": "no"}),
            way(2, (1, 2, 3), {"building": "yes"}),
            way(3, (1, 2)),
            way(4, refs, {"landuse": "residential"}),
            way(5, refs, {"building": "yes"}),
        )
    )

    assert [obstacle.obstacle_id for obstacle in venue.obstacles] == ["obstacle-0001"]
    assert venue.routes == ()


def test_a_closed_highway_way_is_a_loop_whatever_it_says_of_buildings() -> None:
    nodes, refs = square_nodes()
    plaza = way(1, refs, {"building": "no", "highway": "pedestrian"})
    venue = import_osm_document(osm(nodes, plaza))

    (route,) = venue.routes
    assert route.closed_loop is True
    assert len(route.waypoints_m) == 4
    assert venue.obstacles == ()


def test_a_way_naming_nodes_the_file_does_not_hold_is_shortened_or_left_out() -> None:
    nodes, _ = square_nodes()
    venue = import_osm_document(
        osm(
            nodes,
            way(1, (1, 2, 99, 1), {"building": "yes"}),
            way(2, (1, 99), {"highway": "path"}),
            way(3, (1, 99, 2), {"highway": "path"}),
            way(4, (1, 2, 3, 4, 1), {"building": "yes"}),
            '<node id="98"/>',
            way(5, (98, 3, 4), {"highway": "path"}),
        )
    )

    assert [obstacle.obstacle_id for obstacle in venue.obstacles] == ["obstacle-0001"]
    assert [route.route_id for route in venue.routes] == ["route-0001", "route-0002"]
    assert [len(route.waypoints_m) for route in venue.routes] == [2, 2]
    assert [point[:2] for point in venue.routes[0].waypoints_m] == [
        point[:2] for point in footprint_of(venue)[:2]
    ]


def test_an_osm_document_in_which_nothing_stands_is_refused() -> None:
    lost = way(1, (7, 8, 9, 7), {"building": "yes", "height": "12 m"})

    refused(lambda: import_osm_document(osm(lost)), "no_usable_features")


@pytest.mark.parametrize("attributes", ['lat="39.9"', 'lat="north" lon="116.4"', 'lon="116.4"'])
def test_a_node_that_gives_one_coordinate_and_not_the_other_is_refused(attributes: str) -> None:
    half_placed = f'<node id="1" {attributes}/>'
    raw = osm(half_placed, node(2, 116.5, 39.9), way(1, (1, 2), {"highway": "path"}))

    refused(lambda: import_osm_document(raw))


@pytest.mark.parametrize(
    "attributes",
    ['lat="95" lon="116.4"', 'lat="39.9" lon="200"', 'lat="39.9" lon=""', 'lat="nan" lon="0"'],
    ids=["latitude-past-the-pole", "longitude-past-the-antimeridian", "blank", "not-a-number"],
)
def test_a_node_outside_the_world_or_without_a_number_is_refused(attributes: str) -> None:
    raw = osm(f'<node id="1" {attributes}/>', way(1, (1, 1, 1), {"building": "yes"}))

    refused(lambda: import_osm_document(raw))


def test_the_predefined_xml_entities_are_read_as_text() -> None:
    nodes, refs = square_nodes()
    tagged = way(1, refs, {"building": "yes", "name": "A &amp; B &lt;C&gt; &quot;D&quot;"})
    venue = import_osm_document(osm(nodes, tagged))

    assert venue.obstacles[0].name == 'A & B <C> "D"'


@pytest.mark.parametrize(
    "declared",
    [
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>',
        '<!DOCTYPE osm [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>',
        '<!DOCTYPE osm SYSTEM "file:///etc/passwd">',
        "<!DOCTYPE osm>",
        '<!doctype osm [<!entity xxe SYSTEM "file:///etc/passwd">]>',
        '<!ENTITY xxe "expanded">',
    ],
    ids=["xxe", "xxe-in-osm", "external-dtd", "bare-doctype", "lower-case", "bare-entity"],
)
def test_a_document_that_declares_a_doctype_or_an_entity_is_refused_before_it_is_parsed(
    declared: str,
) -> None:
    body = '<osm><node id="1" lat="39.9" lon="116.4"><tag k="name" v="&xxe;"/></node></osm>'
    placed = declared + body
    # Not well-formed XML after its declaration: parsed, it would be refused as malformed instead.
    unfinished = declared + '<osm><node id="1" lat="39.9" lon="116.4">'

    refused(lambda: import_osm_document(placed), "xml_entity_forbidden")
    refused(lambda: import_osm_document(unfinished), "xml_entity_forbidden")


def test_a_billion_laughs_document_is_refused_and_never_expanded() -> None:
    laughs = (
        "<!DOCTYPE lolz ["
        '<!ENTITY lol "lol">'
        '<!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">'
        '<!ENTITY lol3 "&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;&lol2;">'
        "]>"
    )
    nodes, refs = square_nodes()
    named = way(1, refs, {"building": "yes", "name": "&lol3;"})
    error = refused(lambda: import_osm_document(laughs + osm(nodes, named)), "xml_entity_forbidden")

    assert "lol" not in error.message
    assert "lol" not in str(error.details)


def test_bytes_that_are_not_utf8_never_reach_the_xml_parser() -> None:
    nodes, refs = square_nodes()
    document = osm(nodes, way(1, refs, {"building": "yes"}))
    declared = '<!DOCTYPE osm [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>' + document

    # In UTF-16 no ASCII letter follows another, so a search for the declaration in the bytes
    # finds nothing: the document has to be decoded before it is looked at.
    assert "DOCTYPE" not in declared.encode("utf-16").decode("latin-1")
    refused(lambda: import_osm_document(declared.encode("utf-16")), "not_utf8")
    refused(lambda: import_osm_document(document.encode("utf-16")), "not_utf8")
    refused(lambda: import_osm_document(b"<osm>\xff</osm>"), "not_utf8")
    refused(lambda: import_osm_document(cast("str | bytes", None)), "invalid_source_type")


def utf16_without_mark(encoding: str) -> bytes:
    """An OSM document in UTF-16 with no byte order mark.

    It declares an entity and names it in a tag, so that a parser allowed to expand it would
    import a body called ``INJECTED``.
    """
    nodes, refs = square_nodes()
    named = way(1, refs, {"building": "yes", "name": "&xxe;"})
    body = osm(nodes, named).removeprefix('<?xml version="1.0" encoding="UTF-8"?>')
    declared = '<!DOCTYPE osm [<!ENTITY xxe "INJECTED">]>' + body
    return ('<?xml version="1.0" encoding="utf-16"?>' + declared).encode(encoding)


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_a_utf16_document_without_its_mark_is_refused_before_its_entity_is_expanded(
    encoding: str,
) -> None:
    """Every byte of such a document is below 128, so it decodes as UTF-8 with a null byte
    between two letters, and the look for a declaration finds none. A parser given the bytes
    reads them as UTF-16 all the same and expands the entity, which is what the importer once
    did."""
    raw = utf16_without_mark(encoding)

    assert b"\x00" in raw
    assert "<!DOCTYPE" not in raw.decode("utf-8").upper()
    refused(lambda: import_osm_document(raw), "null_byte_forbidden")
    refused(lambda: import_any(raw), "null_byte_forbidden")


def test_a_document_that_holds_a_null_byte_is_refused() -> None:
    """A null byte is not text. It is refused before anything else is made of the document."""
    nodes, refs = square_nodes()
    document = osm(nodes, way(1, refs, {"building": "yes"}))
    stray = document.replace("</osm>", "\x00</osm>")

    assert import_osm_document(document).obstacles[0].shape == "polygon"
    refused(lambda: import_osm_document(stray), "null_byte_forbidden")
    refused(lambda: import_osm_document(stray.encode("utf-8")), "null_byte_forbidden")
    refused(lambda: import_document("\x00" + collection()), "null_byte_forbidden")


def test_the_parser_is_given_the_text_that_was_looked_at_and_never_the_bytes() -> None:
    """What a document says of its encoding no longer decides how it is read. Given the
    bytes, the parser read this one as the Latin-1 it declares itself to be, and the name
    came out garbled; given the text, decoded as UTF-8 and looked at, it is the name."""
    nodes, refs = square_nodes()
    library = way(1, refs, {"building": "yes", "name": "图书馆"})
    body = osm(nodes, library).removeprefix('<?xml version="1.0" encoding="UTF-8"?>')
    declared = '<?xml version="1.0" encoding="ISO-8859-1"?>' + body

    assert import_osm_document(declared).obstacles[0].name == "图书馆"
    assert import_osm_document(declared.encode("utf-8")).obstacles[0].name == "图书馆"


def test_a_parser_that_will_not_read_a_declaration_is_answered_with_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A version of Python may refuse to parse text that declares an encoding. The caller is
    answered with a refusal either way, and never with the parser's own error."""

    def refuses(text: str) -> None:
        raise ValueError("Unicode strings with encoding declaration are not supported")

    monkeypatch.setattr(ET, "fromstring", refuses)

    refused(lambda: import_osm_document(A_CAMPUS_OSM), "not_utf8")


@pytest.mark.parametrize(
    "raw",
    ["<gpx/>", "<html><body/></html>", "", "   ", "<osm>", "not xml", '<?xml version="1.0"?>'],
    ids=["gpx", "html", "empty", "blank", "unclosed", "text", "declaration-alone"],
)
def test_xml_that_is_not_an_osm_document_is_refused(raw: str) -> None:
    refused(lambda: import_osm_document(raw))


def test_the_reason_a_document_is_not_osm_xml_is_named() -> None:
    refused(lambda: import_osm_document("<gpx/>"), "not_osm_xml")
    refused(lambda: import_osm_document("<osm>"), "malformed_xml")
    json_document = '{"type": "FeatureCollection", "features": []}'
    refused(lambda: import_osm_document(json_document), "malformed_xml")


def test_an_osm_document_past_its_limits_is_refused() -> None:
    nodes, refs = square_nodes()
    document = osm(nodes, way(1, refs, {"building": "yes"}))
    wide = MAX_VERTICES_PER_RING + 1
    posts = "".join(node(index, LON0, LAT0 + 1e-6 * index) for index in range(1, wide + 1))
    fenced = way(1, (*range(1, wide + 1), 1), {"building": "yes"})
    estate = (way(index, refs, {"building": "yes"}) for index in range(MAX_OBSTACLES + 2))

    assert import_osm_document(document).obstacles[0].shape == "polygon"
    refused(lambda: import_osm_document(document + " " * MAX_IMPORT_BYTES), "import_too_large")
    refused(lambda: import_osm_document(osm(posts, fenced)), "too_many_vertices")
    refused(lambda: import_osm_document(osm(nodes, *estate)), "too_many_obstacles")


def test_the_same_osm_document_makes_the_same_venue_whatever_way_it_arrives() -> None:
    nodes, refs = square_nodes()
    raw = osm(nodes, way(1, refs, {"building": "yes", "height": "18 m"}))
    arrivals = (
        raw,
        raw,
        raw.encode("utf-8"),
        b"\xef\xbb\xbf" + raw.encode("utf-8"),
        "\ufeff" + raw,
    )

    venues = [import_osm_document(arrival) for arrival in arrivals]
    assert len({sha256_canonical(venue.model_dump(mode="json")) for venue in venues}) == 1
    assert venues[0] == venues[-1]


# -- Either format, and the venue among the platform's own -------------------------


A_CAMPUS_GEOJSON = collection(
    feature("Polygon", [square()], {"name": "Library", "height": "18 m", "material": "glass"}),
    feature("Polygon", [square(lon=116.401)], {"building": "yes", "building:levels": 4}),
    feature("LineString", [[116.3995, 39.9002], [116.4025, 39.9002]], {"highway": "footway"}),
)
_A_CAMPUS_NODES, _A_CAMPUS_REFS = square_nodes()
A_CAMPUS_OSM = osm(
    _A_CAMPUS_NODES,
    node(5, 116.3995, 39.9002),
    node(6, 116.4025, 39.9002),
    way(1, _A_CAMPUS_REFS, {"building": "yes", "name": "Library", "height": "18 m"}),
    way(2, (5, 6), {"highway": "footway"}),
)


def import_any(raw: str | bytes, **options: Any) -> TwinVenue:
    """``raw`` imported in the format the document gives away or ``options`` names.

    ``options`` may also name another id, name or version.
    """
    arguments: dict[str, Any] = {"venue_id": "campus", "name": "North Campus"}
    arguments.update(options)
    return import_venue(raw, **arguments)


def test_the_format_is_told_from_the_first_character_of_the_document() -> None:
    assert import_any(A_CAMPUS_GEOJSON) == import_document(A_CAMPUS_GEOJSON)
    assert import_any(A_CAMPUS_OSM) == import_osm_document(A_CAMPUS_OSM)
    marked = b"\xef\xbb\xbf" + A_CAMPUS_OSM.encode("utf-8")
    assert import_any(marked) == import_osm_document(A_CAMPUS_OSM)


def test_space_before_the_document_decides_nothing() -> None:
    """An XML declaration must be the first thing in its document, so the document that is
    given space in front has none. Space changes the bytes of a document, and with them the
    digest in its origin note, so what stands in the venue is what is compared."""
    undeclared = A_CAMPUS_OSM.removeprefix('<?xml version="1.0" encoding="UTF-8"?>')
    spaced = (import_any(" \n\t" + undeclared), import_any("  " + A_CAMPUS_GEOJSON))
    plain = (import_osm_document(undeclared), import_document(A_CAMPUS_GEOJSON))
    for with_space, without in zip(spaced, plain, strict=True):
        assert with_space.bounds_m == without.bounds_m
        assert with_space.obstacles == without.obstacles
        assert with_space.routes == without.routes
    refused(lambda: import_any(" \n\t" + A_CAMPUS_OSM), "malformed_xml")


def test_a_named_format_is_obeyed() -> None:
    assert import_any(A_CAMPUS_GEOJSON, fmt="geojson") == import_document(A_CAMPUS_GEOJSON)
    assert import_any(A_CAMPUS_OSM, fmt="osm_xml") == import_osm_document(A_CAMPUS_OSM)
    refused(lambda: import_any(A_CAMPUS_GEOJSON, fmt="osm_xml"))
    refused(lambda: import_any(A_CAMPUS_OSM, fmt="geojson"))


@pytest.mark.parametrize("fmt", ["kml", "GEOJSON", "osm", "", " geojson"])
def test_a_format_that_does_not_exist_is_refused(fmt: Any) -> None:
    refused(lambda: import_any(A_CAMPUS_GEOJSON, fmt=fmt), "unknown_format")


@pytest.mark.parametrize("raw", ["", "   ", "[]", "null", "\ufeff "])
def test_a_document_whose_format_cannot_be_told_is_refused(raw: str) -> None:
    refused(lambda: import_any(raw), "unknown_format")


def test_the_options_reach_the_importer_of_the_format() -> None:
    options: dict[str, Any] = {
        "origin": (LON0, LAT0),
        "default_height_m": 9.0,
        "height_datum": "relative_to_ground",
        "version": "3.0.0",
        "seed": 11,
    }

    assert import_any(A_CAMPUS_GEOJSON, **options) == import_document(A_CAMPUS_GEOJSON, **options)
    assert import_any(A_CAMPUS_OSM, **options) == import_osm_document(A_CAMPUS_OSM, **options)


@pytest.mark.parametrize("raw", [A_CAMPUS_GEOJSON, A_CAMPUS_OSM], ids=["geojson", "osm_xml"])
def test_an_imported_venue_is_a_valid_twin_venue(raw: str) -> None:
    venue = import_any(raw)
    document = venue.model_dump(mode="json")

    assert TwinVenue.model_validate(document) == venue
    schema = json.loads(VENUE_SCHEMA.read_text(encoding="utf-8"))
    jsonschema.validate(instance=document, schema=schema)


def test_an_imported_venue_is_kept_by_the_twin_store(tmp_path: Path) -> None:
    venue = import_any(A_CAMPUS_OSM)
    root = tmp_path / "wsim-store"

    with SqliteArtifactStore(root) as store, TwinStore(store) as twin:
        assert twin.save_venue(venue) == sha256_canonical(venue)
        assert twin.get_venue("campus", "1.0.0") == venue
    with SqliteArtifactStore(root) as store, TwinStore(store) as reopened:
        assert reopened.get_venue("campus", "1.0.0") == venue


def test_an_imported_venue_is_kept_by_the_gateway(tmp_path: Path) -> None:
    venue = import_any(A_CAMPUS_GEOJSON)
    with SqliteArtifactStore(tmp_path / "wsim-store") as store:
        admin = store.create_user("admin", "an-opaque-hash", is_admin=True)
        executor = RunExecutor(plugins=official_plugins())
        service = GatewayService(store, executor=executor, sionna_rt=False)
        try:
            kept = service.twin.save_venue(admin, venue)
            read_back = service.twin.get_venue(admin, venue.venue_id, venue.version)
        finally:
            service.close()

    assert kept.venue == venue
    assert kept.sha256 == sha256_canonical(venue)
    assert read_back.venue == venue
