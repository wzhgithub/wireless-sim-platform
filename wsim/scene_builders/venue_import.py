"""A ``Twin Venue`` imported offline from GeoJSON or from OSM XML.

Nothing is fetched and nothing is read from disk. A caller hands over one document, as text
or as bytes, and receives a :class:`~wsim.contracts.TwinVenue` that the gateway stores as it
is. The standard library alone is used, and the same document always makes the same venue.

What becomes what:

* A ``Polygon`` in GeoJSON, and each part of a ``MultiPolygon``, is an obstacle of shape
  ``polygon`` whose ``footprint_m`` is its outer ring in metres. A polygon that names a
  ``highway`` is an area of road and not a body. In OSM XML a closed way tagged ``building``
  is such an obstacle too.
* A ``LineString``, each part of a ``MultiLineString``, and a way tagged ``highway`` is a route
  at ground level.

Obstacles are named ``obstacle-0001`` onwards and routes ``route-0001`` onwards, in the order
of the document. Each is editable and belongs to no ``Live Site``.

Coordinates arrive as ``(lon, lat)`` in degrees, as GeoJSON writes them, and are projected
onto the local tangent plane of the WGS84 ellipsoid at the origin: see :func:`wgs84_to_enu`.
The origin is the one the caller names or, failing that, the centre of the box the features
span. :attr:`~wsim.contracts.VenueCoordinateSystem.origin_note` records all of this with the
digest of the document.

A polygon rises from ``position_m[2]`` by ``size_m[2]``, as ``VenueObstacle`` says: its base is
at the one and its top at their sum. A body whose height is measured from the ground therefore
has ``position_m[2] == 0.0`` and spans heights from nothing to its own.

Every refusal is a :class:`~wsim.contracts.SchemaValidationError`, which answers 400, whose
``details`` name a ``reason``. Refused are a document that is too large, not UTF-8, that holds
a null byte, not strict JSON, malformed, not of its format, or without a body and a road in
it; an XML document that declares a doctype or an entity, so that no external entity is ever
opened and no entity is ever expanded; a coordinate outside the world; a height or an
attenuation that makes no sense; and more obstacles, routes or corners than the limits allow.
A feature of another geometry, one that covers no ground, or one that goes nowhere is passed
over in silence.
"""

from __future__ import annotations

import json
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from numbers import Real
from types import MappingProxyType
from typing import Any, Literal

from pydantic import ValidationError

from wsim.contracts import (
    SchemaValidationError,
    TwinVenue,
    VenueCoordinateSystem,
    VenueKind,
    VenueObstacle,
    VenueRoute,
    VenueSceneryItem,
    sha256_bytes,
)

#: Canonical ITU-R P.2040 material normalization map for raw OSM/GeoJSON tags.
ITU_MATERIAL_ALIASES: Mapping[str, str] = MappingProxyType(
    {
        "concrete": "concrete",
        "reinforced_concrete": "concrete",
        "cement_block": "concrete",
        "plaster": "concrete",
        "stucco": "concrete",
        "brick": "brick",
        "masonry": "brick",
        "stone": "brick",
        "sandstone": "brick",
        "limestone": "brick",
        "granite": "concrete",
        "marble": "concrete",
        "glass": "glass",
        "mirror": "glass",
        "glazing": "glass",
        "wood": "wood",
        "timber": "wood",
        "plywood": "wood",
        "metal": "metal",
        "steel": "metal",
        "aluminium": "metal",
        "aluminum": "metal",
        "copper": "metal",
        "iron": "metal",
        "zinc": "metal",
    }
)


def normalize_itu_material(raw: str | None) -> str:
    """Normalize an arbitrary OSM/GeoJSON material string to an ITU-R P.2040 material."""
    if raw is None:
        return "concrete"
    cleaned = raw.strip().lower()
    if not cleaned:
        return "concrete"
    return ITU_MATERIAL_ALIASES.get(cleaned, "concrete")


#: What a wave loses in crossing a wall of each material, in decibels. ``default`` is the row
#: taken for a material the table does not name.
DEFAULT_MATERIAL_ATTENUATION_DB: Mapping[str, float] = MappingProxyType(
    {
        "concrete": 15.0,
        "brick": 12.0,
        "glass": 3.0,
        "wood": 6.0,
        "metal": 25.0,
        "stone": 14.0,
        "default": 12.0,
    }
)

#: The most bytes a document may have.
MAX_IMPORT_BYTES = 4 * 1024 * 1024
#: The most obstacles a venue may be given.
MAX_OBSTACLES = 2000
#: The most corners a ring may have.
MAX_VERTICES_PER_RING = 512
#: The most routes a venue may be given.
MAX_ROUTES = 500
#: The most scenery items a venue may be given.
MAX_SCENERY = 1000

#: The WGS84 ellipsoid: its semi-major axis in metres and its flattening.
WGS84_SEMI_MAJOR_AXIS_M = 6378137.0
WGS84_FLATTENING = 1.0 / 298.257223563
_ECCENTRICITY_SQUARED = WGS84_FLATTENING * (2.0 - WGS84_FLATTENING)

#: A place on the Earth as GeoJSON writes it: the longitude in degrees, then the latitude.
LonLat = tuple[float, float]

#: The height of one storey, for a building that says how many it has and not how tall it is.
_LEVEL_HEIGHT_M = 3.5
#: The material of a body that names none: the default of ``VenueObstacle``, and one that the
#: Sionna RT tracer knows.
_UNNAMED_MATERIAL = "concrete"
#: How far the bounds of a venue reach beyond everything in it, in metres.
_BOUNDS_MARGIN_M = 10.0
#: How much room the bounds leave above the tallest body, in metres.
_ROOF_CLEARANCE_M = 10.0
#: A ring that covers less ground than this, in square degrees of longitude and latitude, covers
#: none: nothing a person would call a body is that small.
_MIN_FOOTPRINT_AREA_DEG2 = 1e-12
#: A length written as a number of metres, with or without its unit.
_METRES = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*(?:m|meters?|metres?)?", re.IGNORECASE)
#: A count, such as a number of storeys or of decibels, written as a number.
_NUMBER = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))")


# ---------------------------------------------------------------------------
# 1. Numbers, refusals and the projection
# ---------------------------------------------------------------------------


def _refused(reason: str, message: str, **details: Any) -> SchemaValidationError:
    """A refusal that answers 400 and whose ``details`` name its ``reason``."""
    return SchemaValidationError(message, details={"reason": reason, **details})


def _finite(value: object) -> float | None:
    """``value`` as a finite float, or ``None`` when it is no number or is not finite.

    A ``bool`` is not a number here, whatever Python's own ``isinstance`` says of it.
    """
    if isinstance(value, bool) or not isinstance(value, Real):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _number(name: str, value: object, limit: float) -> float:
    """``value`` as a finite number no further from zero than ``limit``, or a refusal."""
    number = _finite(value)
    if number is None or abs(number) > limit:
        raise _refused(
            "invalid_coordinate", f"{name} must be a finite number within its range", field=name
        )
    return number


def _ecef_m(lon_rad: float, lat_rad: float, alt_m: float) -> tuple[float, float, float]:
    """A place on the WGS84 ellipsoid, in metres from the centre of the Earth."""
    sin_lat, cos_lat = math.sin(lat_rad), math.cos(lat_rad)
    cos_lon, sin_lon = math.cos(lon_rad), math.sin(lon_rad)
    squared = _ECCENTRICITY_SQUARED * sin_lat * sin_lat
    # The radius of curvature of the ellipsoid from east to west, at this latitude.
    curvature = WGS84_SEMI_MAJOR_AXIS_M / math.sqrt(1.0 - squared)
    return (
        (curvature + alt_m) * cos_lat * cos_lon,
        (curvature + alt_m) * cos_lat * sin_lon,
        (curvature * (1.0 - _ECCENTRICITY_SQUARED) + alt_m) * sin_lat,
    )


def wgs84_to_enu(
    lon_deg: float,
    lat_deg: float,
    alt_m: float,
    *,
    origin_lon_deg: float,
    origin_lat_deg: float,
    origin_alt_m: float = 0.0,
) -> tuple[float, float, float]:
    """A place given in WGS84 degrees, in metres east, north and up from an origin.

    The plane is the one that touches the WGS84 ellipsoid at the origin; its axes point east,
    north and up there. It stands in for the neighbourhood of the origin: over the extent of a
    campus its metres match the ellipsoid to well under a millimetre.

    A longitude comes before its latitude, as in GeoJSON. Each argument must be a finite
    number: a longitude from -180 to 180, a latitude from -90 to 90, and an altitude of any
    size. Anything else — a ``bool``, a string, NaN or an infinity — is refused.
    """
    lon = math.radians(_number("lon_deg", lon_deg, 180.0))
    lat = math.radians(_number("lat_deg", lat_deg, 90.0))
    alt = _number("alt_m", alt_m, math.inf)
    origin_lon = math.radians(_number("origin_lon_deg", origin_lon_deg, 180.0))
    origin_lat = math.radians(_number("origin_lat_deg", origin_lat_deg, 90.0))
    origin_alt = _number("origin_alt_m", origin_alt_m, math.inf)
    x, y, z = _ecef_m(lon, lat, alt)
    x0, y0, z0 = _ecef_m(origin_lon, origin_lat, origin_alt)
    dx, dy, dz = x - x0, y - y0, z - z0
    sin_lat, cos_lat = math.sin(origin_lat), math.cos(origin_lat)
    sin_lon, cos_lon = math.sin(origin_lon), math.cos(origin_lon)
    east = -sin_lon * dx + cos_lon * dy
    north = -sin_lat * cos_lon * dx - sin_lat * sin_lon * dy + cos_lat * dz
    up = cos_lat * cos_lon * dx + cos_lat * sin_lon * dy + sin_lat * dz
    # Adding zero turns a negative zero, which a document would carry as ``-0.0``, into zero.
    return (east + 0.0, north + 0.0, up + 0.0)


# ---------------------------------------------------------------------------
# 2. The document, what a feature says of itself, and the caller's options
# ---------------------------------------------------------------------------


def _too_large() -> SchemaValidationError:
    return _refused(
        "import_too_large",
        f"a document is at most {MAX_IMPORT_BYTES} bytes",
        limit=MAX_IMPORT_BYTES,
    )


def _source(raw: object) -> tuple[str, bytes]:
    """A document as UTF-8 text without its byte order mark, and the bytes of that text.

    The bytes are only digested. The XML parser is given the text, and so is the look for a
    doctype or an entity, so that what is looked at and what is parsed are one and the same.
    The bytes as they arrived are never parsed: a parser would read them in whatever encoding
    it found in them, and so might read another document than the one that was looked at.

    A null byte is refused here. Every byte of a document written in UTF-16 without its byte
    order mark is valid UTF-8 as well, so such a document is read as UTF-8 with a null byte
    between two of its letters, where no declaration can be recognised.
    """
    if isinstance(raw, str):
        if len(raw) > MAX_IMPORT_BYTES:
            raise _too_large()
        try:
            data = raw.encode("utf-8")
        except UnicodeEncodeError:
            raise _refused("not_utf8", "a document is UTF-8 text") from None
    elif isinstance(raw, bytes):
        data = raw
    else:
        raise _refused("invalid_source_type", "a document is given as text or as bytes")
    if len(data) > MAX_IMPORT_BYTES:
        raise _too_large()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _refused("not_utf8", "a document is UTF-8 text") from None
    if "\x00" in text:
        raise _refused(
            "null_byte_forbidden",
            "a document holds no null byte, as one written in UTF-16 without its byte order"
            " mark does when it is read as UTF-8",
        )
    return text, data


def _said(properties: Mapping[str, object], *keys: str) -> object | None:
    """What the first of ``keys`` says that is neither missing, null nor blank."""
    for key in keys:
        value = properties.get(key)
        if value is not None and (not isinstance(value, str) or value.strip()):
            return value
    return None


def _quantity(value: object, pattern: re.Pattern[str], what: str, reason: str) -> float:
    """The number in what a property or a tag says, as ``15``, ``"15 m"`` or ``"15m"``."""
    number = _finite(value)
    if number is None and isinstance(value, str):
        matched = pattern.fullmatch(value.strip())
        number = None if matched is None else _finite(float(matched.group(1)))
    if number is None:
        raise _refused(reason, f"{what} must be a finite number")
    return number


def _name(properties: Mapping[str, object]) -> str:
    """The name a feature gives itself, or nothing."""
    name = properties.get("name")
    return name if isinstance(name, str) else ""


@dataclass(frozen=True, slots=True)
class _Feature:
    """A ring or a line as the source gives it: places in degrees, and what is said of it."""

    places: tuple[LonLat, ...]
    properties: Mapping[str, object]
    altitudes_m: tuple[float, ...] = ()
    holes: tuple[tuple[LonLat, ...], ...] = ()
    scenery_kind: Literal["road", "river", "green", "tree"] | None = None


@dataclass(frozen=True, slots=True)
class _Caller:
    """What the caller says of the venue, apart from its document."""

    venue_id: str
    name: str
    version: str
    kind: VenueKind
    seed: int
    origin: LonLat | None
    default_height_m: float
    height_datum: Literal["relative_to_ground", "amsl"]
    normalize_materials: bool = False
    preserve_holes: bool = False


def _longitude_latitude(value: object) -> LonLat:
    """A longitude and a latitude given together, or a refusal."""
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 2:
        raise _refused("invalid_origin", "an origin is a longitude and a latitude, in degrees")
    return (
        _number("origin_lon_deg", value[0], 180.0),
        _number("origin_lat_deg", value[1], 90.0),
    )


def _caller(
    venue_id: str,
    name: str,
    version: str,
    kind: VenueKind,
    seed: int,
    origin: tuple[float, float] | None,
    default_height_m: float,
    height_datum: Literal["relative_to_ground", "amsl"],
    *,
    normalize_materials: bool = False,
    preserve_holes: bool = False,
) -> _Caller:
    """The caller's options. Those that mean something on their own are refused at once when
    they make none; the rest are left to the ``TwinVenue`` that is built from them."""
    height = _finite(default_height_m)
    if height is None or height <= 0.0:
        raise _refused(
            "invalid_default_height", "a default height is a number of metres above zero"
        )
    if height_datum not in ("relative_to_ground", "amsl"):
        raise _refused(
            "invalid_height_datum", 'heights are measured "relative_to_ground" or "amsl"'
        )
    chosen = None if origin is None else _longitude_latitude(origin)
    return _Caller(
        venue_id,
        name,
        version,
        kind,
        seed,
        chosen,
        height,
        height_datum,
        normalize_materials=bool(normalize_materials),
        preserve_holes=bool(preserve_holes),
    )


# ---------------------------------------------------------------------------
# 3. GeoJSON and OSM XML, read into rings and lines
# ---------------------------------------------------------------------------


def _position(place: object) -> LonLat:
    """One GeoJSON position: its longitude, then its latitude."""
    lon, lat, _ = _position_3d(place)
    return (lon, lat)


def _position_3d(place: object) -> tuple[float, float, float | None]:
    """One GeoJSON position with optional 3rd altitude coordinate in metres."""
    if not isinstance(place, (list, tuple)) or len(place) < 2:
        raise _refused("invalid_geometry", "a position is a longitude and a latitude")
    lon = _number("lon_deg", place[0], 180.0)
    lat = _number("lat_deg", place[1], 90.0)
    alt = _number("alt_m", place[2], math.inf) if len(place) >= 3 else None
    return (lon, lat, alt)


def _positions(line: object) -> tuple[LonLat, ...]:
    """The places of a line or of a ring."""
    places, _ = _positions_with_alt(line)
    return places


def _positions_with_alt(line: object) -> tuple[tuple[LonLat, ...], tuple[float, ...]]:
    """The places of a line or ring and any 3D altitudes when every coordinate provides one."""
    if not isinstance(line, list):
        raise _refused("invalid_geometry", "a line and a ring are lists of positions")
    parsed = [_position_3d(place) for place in line]
    places = tuple((lon, lat) for lon, lat, _ in parsed)
    if parsed and all(alt is not None for _, _, alt in parsed):
        return places, tuple(float(alt) for _, _, alt in parsed if alt is not None)
    return places, ()


def _not_strict_json(name: str) -> Any:
    """Refuse ``NaN`` and ``Infinity``, which Python reads and JSON does not have."""
    raise _refused("invalid_json", "the document is not strict JSON")


def _features(document: object) -> list[Mapping[str, object]]:
    """The features of a GeoJSON document, which is a ``FeatureCollection`` or one ``Feature``."""
    if not isinstance(document, dict):
        raise _refused("invalid_geojson", "a GeoJSON document is a FeatureCollection or a Feature")
    kind = document.get("type")
    if kind == "FeatureCollection":
        members = document.get("features")
        if not isinstance(members, list):
            raise _refused("invalid_geojson", "a FeatureCollection holds its features in a list")
    elif kind == "Feature":
        members = [document]
    else:
        raise _refused("invalid_geojson", "a GeoJSON document is a FeatureCollection or a Feature")
    features: list[Mapping[str, object]] = []
    for member in members:
        if not isinstance(member, dict) or member.get("type") != "Feature":
            raise _refused("invalid_geojson", "every member of a FeatureCollection is a Feature")
        features.append(member)
    return features


def _listed(value: object) -> list[Any]:
    """A JSON array, or a refusal: the coordinates of a geometry are given in arrays."""
    if not isinstance(value, list):
        raise _refused("invalid_geometry", "the coordinates of a geometry are given in arrays")
    return value


def _scenery_kind_of(
    properties: Mapping[str, object], *, is_point: bool = False, is_line: bool = False
) -> Literal["road", "river", "green", "tree"] | None:
    """Identify non-building scenery features (water/river, parks/green, trees)."""
    building = _said(properties, "building")
    if building is not None and str(building).strip().lower() != "no":
        return None
    natural = str(_said(properties, "natural") or "").strip().lower()
    if is_point:
        return "tree" if natural == "tree" else None
    waterway = _said(properties, "waterway")
    if waterway is not None or natural in ("water", "riverbank", "wetland"):
        return "river"
    if is_line:
        return None
    leisure = str(_said(properties, "leisure") or "").strip().lower()
    landuse = str(_said(properties, "landuse") or "").strip().lower()
    if (
        leisure in ("park", "garden", "pitch", "nature_reserve")
        or landuse in ("grass", "meadow", "forest", "recreation_ground", "village_green")
        or natural in ("wood", "grassland", "scrub")
    ):
        return "green"
    return None


def _read_geojson(text: str) -> tuple[list[_Feature], list[_Feature], list[_Feature]]:
    """The bodies, the roads and the scenery of a GeoJSON document."""
    try:
        document = json.loads(text, parse_constant=_not_strict_json)
    except RecursionError:
        raise _refused("invalid_json", "the document is nested too deeply to be read") from None
    except ValueError:
        raise _refused("invalid_json", "the document is not strict JSON") from None
    bodies: list[_Feature] = []
    roads: list[_Feature] = []
    scenery: list[_Feature] = []
    for feature in _features(document):
        geometry = feature.get("geometry")
        if geometry is None:
            continue
        properties = feature.get("properties")
        if properties is None:
            properties = {}
        if not isinstance(geometry, dict) or not isinstance(properties, dict):
            raise _refused(
                "invalid_geojson", "the geometry and the properties of a feature are objects"
            )
        kind = geometry.get("type")
        if kind in ("Polygon", "MultiPolygon"):
            if _said(properties, "highway") is not None:
                continue
            coordinates = _listed(geometry.get("coordinates"))
            polygons = coordinates if kind == "MultiPolygon" else [coordinates]
            sc_kind = _scenery_kind_of(properties)
            for polygon in polygons:
                rings = _listed(polygon)
                outer_raw = rings[0] if rings else []
                outer_places, outer_alts = _positions_with_alt(outer_raw)
                hole_rings = tuple(_positions(ring) for ring in rings[1:])
                if sc_kind is not None:
                    scenery.append(
                        _Feature(
                            outer_places,
                            properties,
                            altitudes_m=outer_alts,
                            scenery_kind=sc_kind,
                        )
                    )
                else:
                    bodies.append(
                        _Feature(
                            outer_places,
                            properties,
                            altitudes_m=outer_alts,
                            holes=hole_rings,
                        )
                    )
        elif kind in ("LineString", "MultiLineString"):
            coordinates = _listed(geometry.get("coordinates"))
            lines = coordinates if kind == "MultiLineString" else [coordinates]
            sc_kind = _scenery_kind_of(properties, is_line=True)
            for line in lines:
                line_places, line_alts = _positions_with_alt(line)
                if sc_kind == "river":
                    scenery.append(
                        _Feature(
                            line_places, properties, altitudes_m=line_alts, scenery_kind="river"
                        )
                    )
                else:
                    roads.append(_Feature(line_places, properties, altitudes_m=line_alts))
        elif kind == "Point":
            sc_kind = _scenery_kind_of(properties, is_point=True)
            if sc_kind == "tree":
                lon, lat, alt = _position_3d(geometry.get("coordinates"))
                scenery.append(
                    _Feature(
                        ((lon, lat),),
                        properties,
                        altitudes_m=() if alt is None else (alt,),
                        scenery_kind="tree",
                    )
                )
    return bodies, roads, scenery


def _read_attribute(attribute: str) -> object:
    """The number an attribute gives, or the attribute itself when it gives none."""
    try:
        return float(attribute)
    except ValueError:
        return attribute


def _placed(node: ET.Element[str]) -> LonLat | None:
    """Where an OSM node stands, as ``(lon, lat)``.

    ``None`` for a node the file gives no place for, which is how a file names a node that
    lies outside what was exported. A node that gives one of its two coordinates and not the
    other is refused.
    """
    latitude, longitude = node.get("lat"), node.get("lon")
    if latitude is None and longitude is None:
        return None
    if latitude is None or longitude is None:
        raise _refused("invalid_coordinate", "a node gives both its latitude and its longitude")
    return (
        _number("lon_deg", _read_attribute(longitude), 180.0),
        _number("lat_deg", _read_attribute(latitude), 90.0),
    )


def _stitch_ways(segments: Sequence[tuple[LonLat, ...]]) -> list[tuple[LonLat, ...]]:
    """Stitch closed or multi-part OSM member ways into closed rings."""
    rings: list[tuple[LonLat, ...]] = []
    open_chains: list[list[LonLat]] = []
    for seg in segments:
        if len(seg) < 2:
            continue
        if len(seg) >= 4 and seg[0] == seg[-1]:
            rings.append(seg)
        else:
            open_chains.append(list(seg))
    while open_chains:
        chain = open_chains.pop(0)
        progressed = True
        while progressed and (len(chain) < 4 or chain[0] != chain[-1]):
            progressed = False
            for idx, other in enumerate(open_chains):
                if chain[-1] == other[0]:
                    chain.extend(other[1:])
                    open_chains.pop(idx)
                    progressed = True
                    break
                if chain[-1] == other[-1]:
                    chain.extend(reversed(other[:-1]))
                    open_chains.pop(idx)
                    progressed = True
                    break
        if len(chain) >= 4 and chain[0] == chain[-1]:
            rings.append(tuple(chain))
    return rings


def _read_osm(text: str) -> tuple[list[_Feature], list[_Feature], list[_Feature]]:
    """The bodies, the roads and the scenery of an OSM XML document."""
    upper = text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise _refused(
            "xml_entity_forbidden", "an OSM XML document declares no doctype and no entity"
        )
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise _refused("malformed_xml", "the document is not well-formed XML") from None
    except ValueError:
        raise _refused("not_utf8", "a document is UTF-8 text") from None
    if root.tag != "osm":
        raise _refused("not_osm_xml", "an OSM XML document has osm as its root element")
    nodes: dict[str, LonLat] = {}
    scenery: list[_Feature] = []
    for element in root.findall("node"):
        identifier, place = element.get("id"), _placed(element)
        if identifier is not None and place is not None:
            nodes[identifier] = place
            ntags: dict[str, str] = {}
            for t in element.findall("tag"):
                tk, tv = t.get("k"), t.get("v")
                if tk is not None and tv is not None:
                    ntags[tk] = tv
            if ntags and _scenery_kind_of(ntags, is_point=True) == "tree":
                scenery.append(_Feature((place,), ntags, scenery_kind="tree"))
    bodies: list[_Feature] = []
    roads: list[_Feature] = []
    ways_by_id: dict[str, tuple[tuple[LonLat, ...], bool, dict[str, str]]] = {}
    for way in root.findall("way"):
        references = [nd.get("ref") for nd in way.findall("nd")]
        tags: dict[str, str] = {}
        for tag in way.findall("tag"):
            key, value = tag.get("k"), tag.get("v")
            if key is not None and value is not None:
                tags[key] = value
        places = tuple(nodes[ref] for ref in references if ref is not None and ref in nodes)
        closed = bool(references) and references[0] == references[-1]
        wid = way.get("id")
        if wid is not None:
            ways_by_id[wid] = (places, closed, tags)

    consumed_ways: set[str] = set()
    relation_bodies: list[_Feature] = []
    for rel in root.findall("relation"):
        rtags: dict[str, str] = {}
        for tag in rel.findall("tag"):
            key, value = tag.get("k"), tag.get("v")
            if key is not None and value is not None:
                rtags[key] = value
        if str(rtags.get("type", "")).strip().lower() != "multipolygon":
            continue
        btag = _said(rtags, "building")
        sc_kind = _scenery_kind_of(rtags)
        if (btag is None or str(btag).strip().lower() == "no") and sc_kind is None:
            continue
        outers: list[tuple[LonLat, ...]] = []
        inners: list[tuple[LonLat, ...]] = []
        merged_outer_tags: dict[str, str] = {}
        for member in rel.findall("member"):
            if member.get("type") != "way":
                continue
            ref = member.get("ref")
            if ref is None or ref not in ways_by_id:
                continue
            wplaces, _, wtags = ways_by_id[ref]
            role = (member.get("role") or "outer").strip().lower()
            if role in ("outer", ""):
                outers.append(wplaces)
                for k, v in wtags.items():
                    merged_outer_tags.setdefault(k, v)
                if _said(wtags, "building") is None:
                    consumed_ways.add(ref)
            elif role == "inner":
                inners.append(wplaces)
                if _said(wtags, "building") is None:
                    consumed_ways.add(ref)
        outer_rings = _stitch_ways(outers)
        inner_rings = tuple(_stitch_ways(inners))
        combined_tags = {**merged_outer_tags, **rtags}
        for oring in outer_rings:
            if sc_kind is not None:
                scenery.append(_Feature(oring, combined_tags, scenery_kind=sc_kind))
            else:
                relation_bodies.append(_Feature(oring, combined_tags, holes=inner_rings))

    for wid_elem in root.findall("way"):
        wid = wid_elem.get("id")
        if wid is not None and wid in consumed_ways:
            continue
        references = [nd.get("ref") for nd in wid_elem.findall("nd")]
        tags = {
            tag.get("k"): tag.get("v")  # type: ignore[misc]
            for tag in wid_elem.findall("tag")
            if tag.get("k") is not None and tag.get("v") is not None
        }
        places = tuple(nodes[ref] for ref in references if ref is not None and ref in nodes)
        closed = bool(references) and references[0] == references[-1]
        building = _said(tags, "building")
        is_a_body = closed and building is not None and str(building).strip().lower() != "no"
        if is_a_body:
            bodies.append(_Feature(places, tags))
        elif _said(tags, "highway") is not None:
            roads.append(_Feature(places, tags))
        else:
            sc_kind = _scenery_kind_of(tags, is_line=not closed)
            if sc_kind is not None:
                scenery.append(_Feature(places, tags, scenery_kind=sc_kind))
    bodies.extend(relation_bodies)
    return bodies, roads, scenery


# ---------------------------------------------------------------------------
# 4. The venue: rings into obstacles, lines into routes
# ---------------------------------------------------------------------------


def _corners(places: Sequence[LonLat]) -> tuple[list[LonLat], bool]:
    """The places of a ring or of a line, and whether the last of them returns to the first.

    A place that follows itself is kept once. The return to the first place is left out of the
    places: it closes a ring or a loop, and is not a corner of either.
    """
    distinct: list[LonLat] = []
    for place in places:
        if not distinct or distinct[-1] != place:
            distinct.append(place)
    closed = len(distinct) > 1 and distinct[0] == distinct[-1]
    if closed:
        distinct.pop()
    return distinct, closed


def _projected(places: Sequence[LonLat], origin: LonLat) -> list[tuple[float, float]]:
    """The places in metres east and north of the origin."""
    return [
        wgs84_to_enu(lon, lat, 0.0, origin_lon_deg=origin[0], origin_lat_deg=origin[1])[:2]
        for lon, lat in places
    ]


def _area(places: Sequence[tuple[float, float]]) -> float:
    """The ground a ring covers, in the square units of its coordinates. It is found about the
    ring's first corner and summed exactly, so that corners lying on one line cover nothing."""
    x0, y0 = places[0]
    following = [*places[1:], places[0]]
    doubled = math.fsum(
        (x - x0) * (next_y - y0) - (next_x - x0) * (y - y0)
        for (x, y), (next_x, next_y) in zip(places, following, strict=True)
    )
    return abs(doubled) / 2.0


def _covers_ground(places: Sequence[LonLat]) -> bool:
    """Whether a ring in degrees encloses some ground: three corners at least, and an area.

    The question is asked of the ring as the source wrote it and not of its image on the
    tangent plane. A line of the one bends on the other by a fraction of a millimetre, which
    would be enough to pass for ground there.
    """
    return len(places) >= 3 and _area(places) >= _MIN_FOOTPRINT_AREA_DEG2


def _extents(points: Sequence[tuple[float, float]]) -> tuple[float, float, float, float]:
    """The least box with walls along the venue's axes that holds a ring in metres: where its
    centre stands, its width and its depth."""
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    centre = ((max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0)
    return (*centre, max(xs) - min(xs), max(ys) - min(ys))


def _signed_area(places: Sequence[tuple[float, float]]) -> float:
    x0, y0 = places[0]
    following = [*places[1:], places[0]]
    doubled = math.fsum(
        (x - x0) * (next_y - y0) - (next_x - x0) * (y - y0)
        for (x, y), (next_x, next_y) in zip(places, following, strict=True)
    )
    return doubled / 2.0


def _cut_courtyard_holes(
    outer: list[tuple[float, float]], holes: Sequence[list[tuple[float, float]]]
) -> list[tuple[float, float]]:
    """Splice courtyard inner rings into ``outer`` via opposite-winding keyhole bridges."""
    ring = list(outer)
    outer_sign = 1.0 if _signed_area(ring) >= 0.0 else -1.0
    for raw_hole in holes:
        if len(raw_hole) < 3 or _area(raw_hole) <= 1e-6:
            continue
        hole = list(raw_hole)
        hole_sign = 1.0 if _signed_area(hole) >= 0.0 else -1.0
        if hole_sign == outer_sign:
            hole.reverse()
        best_o = 0
        best_h = 0
        best_d2 = math.inf
        for oi, (ox, oy) in enumerate(ring):
            for hi, (hx, hy) in enumerate(hole):
                d2 = (ox - hx) ** 2 + (oy - hy) ** 2
                if d2 < best_d2:
                    best_d2 = d2
                    best_o = oi
                    best_h = hi
        ordered_hole = hole[best_h:] + hole[:best_h] + [hole[best_h]]
        spliced = ring[: best_o + 1] + ordered_hole + [ring[best_o]] + ring[best_o + 1 :]
        if len(spliced) <= MAX_VERTICES_PER_RING:
            ring = spliced
    return ring


def _raised(
    properties: Mapping[str, object], caller: _Caller, altitudes_m: Sequence[float] = ()
) -> tuple[float, float]:
    """Where a body rises from and how far: ``(base, height)``, in metres."""
    base = 0.0
    above_sea = caller.height_datum == "amsl"
    if above_sea:
        ground = _said(properties, "ele", "building:ele")
        if ground is not None:
            base = _quantity(ground, _METRES, "the altitude of the ground", "invalid_height")
        elif altitudes_m:
            base = float(min(altitudes_m))
    min_h_raw = _said(properties, "min_height", "building:min_height")
    min_lvl_raw = _said(properties, "building:min_level", "min_level")
    min_offset = 0.0
    if min_h_raw is not None:
        min_offset = _quantity(min_h_raw, _METRES, "the minimum height", "invalid_height")
        if min_offset < 0.0:
            raise _refused("invalid_height", "min_height must be non-negative")
    elif min_lvl_raw is not None:
        min_lvls = _quantity(min_lvl_raw, _NUMBER, "the minimum level", "invalid_height")
        if min_lvls < 0.0:
            raise _refused("invalid_height", "building:min_level must be non-negative")
        min_offset = min_lvls * _LEVEL_HEIGHT_M

    height = _said(properties, "height", "building:height")
    if height is None:
        levels = _said(properties, "building:levels", "levels")
        if levels is None:
            rise = (
                caller.default_height_m - min_offset
                if min_offset > 0.0
                else caller.default_height_m
            )
        else:
            storeys = _quantity(levels, _NUMBER, "the number of storeys", "invalid_height")
            rise = storeys * _LEVEL_HEIGHT_M - min_offset
    else:
        metres = _quantity(height, _METRES, "the height", "invalid_height")
        rise = (metres - base if above_sea else metres) - min_offset
    base += min_offset
    roof = base + rise
    if not math.isfinite(rise) or rise <= 0.0 or not math.isfinite(roof):
        raise _refused(
            "invalid_height",
            "a body rises from its base by a finite height above zero, to a finite roof",
        )
    return base, rise


def _made_of(properties: Mapping[str, object], *, normalize: bool = False) -> tuple[str, float]:
    """The material of a body, and what a wave loses in crossing it, in decibels."""
    said = _said(properties, "building:material", "material")
    default = DEFAULT_MATERIAL_ATTENUATION_DB["default"]
    if said is None:
        material = _UNNAMED_MATERIAL
        attenuation = DEFAULT_MATERIAL_ATTENUATION_DB["concrete"] if normalize else default
    else:
        raw_mat = str(said).strip().lower()
        material = normalize_itu_material(raw_mat) if normalize else raw_mat
        attenuation = DEFAULT_MATERIAL_ATTENUATION_DB.get(material, default)
    override = _said(properties, "attenuation_db")
    if override is not None:
        attenuation = _quantity(override, _NUMBER, "the attenuation", "invalid_attenuation")
        if attenuation < 0.0:
            raise _refused("invalid_attenuation", "a wave loses nothing or more in crossing a body")
    return material, attenuation


def _nothing_to_import() -> SchemaValidationError:
    return _refused(
        "no_usable_features", "the document holds neither a body that covers ground nor a road"
    )


def _origin(
    bodies: Sequence[_Feature],
    roads: Sequence[_Feature],
    named: LonLat | None,
    scenery: Sequence[_Feature] = (),
) -> LonLat:
    """The origin: the one the caller named, or the centre of the box the features span."""
    if named is not None:
        return named
    longitudes = [lon for feature in (*bodies, *roads, *scenery) for lon, _ in feature.places]
    latitudes = [lat for feature in (*bodies, *roads, *scenery) for _, lat in feature.places]
    if not longitudes:
        raise _nothing_to_import()
    if max(longitudes) - min(longitudes) > 180.0:
        raise _refused("too_wide", "the features lie within half the world of one another")
    return (
        (max(longitudes) + min(longitudes)) / 2.0,
        (max(latitudes) + min(latitudes)) / 2.0,
    )


def _origin_note(source: str, origin: LonLat, named: bool, datum: str, data: bytes) -> str:
    """What a reader of the venue needs to know to give its metres a meaning."""
    centre = "given by the caller" if named else "the centre of the box the features span"
    measured = {
        "relative_to_ground": "heights are measured from the ground, on which every body stands",
        "amsl": "heights are altitudes above mean sea level",
    }[datum]
    return (
        f"Imported from {source}. Coordinates arrive as (lon, lat) in degrees and are projected"
        " from WGS84 onto a local ENU tangent plane (x east, y north, z up, in metres)."
        f" Origin (lon0, lat0, alt0) = ({origin[0]!r}, {origin[1]!r}, 0.0), {centre}."
        f" height_datum: {datum}, which is to say {measured}."
        " Flat-Earth assumption: the venue is taken for a flat plane, which holds only near"
        f" the origin. Source SHA-256: {sha256_bytes(data)}."
    )


def _described(error: ValidationError) -> str:
    """What Pydantic refused, field by field."""
    complaints = []
    for item in error.errors():
        where = ".".join(str(part) for part in item["loc"])
        complaints.append(f"{where}: {item['msg']}")
    return "; ".join(complaints)


def _venue(
    bodies: Sequence[_Feature],
    roads: Sequence[_Feature],
    caller: _Caller,
    source: str,
    data: bytes,
    scenery_features: Sequence[_Feature] = (),
) -> TwinVenue:
    """The venue made of ``bodies`` and ``roads``: its obstacles and routes about its origin."""
    origin = _origin(bodies, roads, caller.origin, scenery_features)
    obstacles: list[VenueObstacle] = []
    routes: list[VenueRoute] = []
    scenery_items: list[VenueSceneryItem] = []
    for body in bodies:
        corners, _ = _corners(body.places)
        if len(corners) > MAX_VERTICES_PER_RING:
            raise _refused(
                "too_many_vertices",
                f"a ring has at most {MAX_VERTICES_PER_RING} corners",
                limit=MAX_VERTICES_PER_RING,
            )
        if not _covers_ground(body.places):
            continue
        if len(obstacles) == MAX_OBSTACLES:
            raise _refused(
                "too_many_obstacles",
                f"a venue holds at most {MAX_OBSTACLES} obstacles",
                limit=MAX_OBSTACLES,
            )
        points = _projected(corners, origin)
        if caller.preserve_holes and body.holes:
            hole_pts = [
                _projected(_corners(hole)[0], origin) for hole in body.holes if _covers_ground(hole)
            ]
            if hole_pts:
                points = _cut_courtyard_holes(points, hole_pts)
        centre_x, centre_y, width, depth = _extents(points)
        base, height = _raised(body.properties, caller, body.altitudes_m)
        material, attenuation = _made_of(body.properties, normalize=caller.normalize_materials)
        obstacles.append(
            VenueObstacle(
                obstacle_id=f"obstacle-{len(obstacles) + 1:04d}",
                name=_name(body.properties),
                shape="polygon",
                # The base of the body: a polygon rises from position_m[2] by size_m[2].
                position_m=(centre_x, centre_y, base),
                size_m=(width, depth, height),
                footprint_m=tuple(points),
                material=material,
                attenuation_db=attenuation,
            )
        )
    for road in roads:
        places, closed = _corners(road.places)
        if len(places) < 2:
            continue
        if len(routes) == MAX_ROUTES:
            raise _refused(
                "too_many_routes", f"a venue holds at most {MAX_ROUTES} routes", limit=MAX_ROUTES
            )
        has_3d = len(road.altitudes_m) >= len(places) and any(
            alt != 0.0 for alt in road.altitudes_m
        )
        projected_xy = _projected(places, origin)
        if has_3d:
            waypoints = tuple(
                (east, north, float(road.altitudes_m[idx]))
                for idx, (east, north) in enumerate(projected_xy)
            )
        else:
            waypoints = tuple((east, north, 0.0) for east, north in projected_xy)
        routes.append(
            VenueRoute(
                route_id=f"route-{len(routes) + 1:04d}",
                name=_name(road.properties),
                waypoints_m=waypoints,
                closed_loop=closed,
            )
        )
    for sc in scenery_features:
        if sc.scenery_kind is None or len(scenery_items) >= MAX_SCENERY:
            continue
        if sc.scenery_kind == "tree":
            if not sc.places:
                continue
            east, north = _projected(sc.places[:1], origin)[0]
            z = float(sc.altitudes_m[0]) if sc.altitudes_m else 0.0
            scenery_items.append(
                VenueSceneryItem(
                    scenery_id=f"scenery-{len(scenery_items) + 1:04d}",
                    kind="tree",
                    name=_name(sc.properties),
                    position_m=(east, north, z),
                    size_m=(3.0, 3.0, 6.0),
                )
            )
        else:
            sc_places, _ = _corners(sc.places)
            if len(sc_places) < 2:
                continue
            pts = _projected(sc_places, origin)
            cx, cy, w, d = _extents(pts)
            scenery_items.append(
                VenueSceneryItem(
                    scenery_id=f"scenery-{len(scenery_items) + 1:04d}",
                    kind=sc.scenery_kind,
                    name=_name(sc.properties),
                    position_m=(cx, cy, 0.0),
                    size_m=(max(w, 0.0), max(d, 0.0), 0.0),
                    points_m=tuple(pts),
                )
            )
    if not obstacles and not routes:
        raise _nothing_to_import()
    xs = [x for obstacle in obstacles for x, _ in obstacle.footprint_m or ()]
    ys = [y for obstacle in obstacles for _, y in obstacle.footprint_m or ()]
    xs += [x for route in routes for x, _, _ in route.waypoints_m]
    ys += [y for route in routes for _, y, _ in route.waypoints_m]
    for item in scenery_items:
        if item.points_m:
            xs += [x for x, _ in item.points_m]
            ys += [y for _, y in item.points_m]
        else:
            xs.append(item.position_m[0])
            ys.append(item.position_m[1])
    bases = [obstacle.position_m[2] for obstacle in obstacles]
    bases += [z for route in routes for _, _, z in route.waypoints_m]
    tops = [obstacle.position_m[2] + obstacle.size_m[2] for obstacle in obstacles]
    tops += [z for route in routes for _, _, z in route.waypoints_m]
    bounds_m = (
        min(xs) - _BOUNDS_MARGIN_M,
        max(xs) + _BOUNDS_MARGIN_M,
        min(ys) - _BOUNDS_MARGIN_M,
        max(ys) + _BOUNDS_MARGIN_M,
        min([0.0, *bases]),
        max([0.0, *tops]) + _ROOF_CLEARANCE_M,
    )
    named = caller.origin is not None
    note = _origin_note(source, origin, named, caller.height_datum, data)
    try:
        return TwinVenue(
            venue_id=caller.venue_id,
            version=caller.version,
            name=caller.name,
            kind=caller.kind,
            seed=caller.seed,
            bounds_m=bounds_m,
            coordinate_system=VenueCoordinateSystem(
                origin_note=note,
                origin_wgs84=(origin[0], origin[1], 0.0),
            ),
            obstacles=tuple(obstacles),
            routes=tuple(routes),
            scenery=tuple(scenery_items),
        )
    except ValidationError as error:
        message = "what was asked for is not a Twin Venue: " + _described(error)
        raise _refused("invalid_venue", message) from None


# ---------------------------------------------------------------------------
# 5. The importers
# ---------------------------------------------------------------------------


def import_geojson_venue(
    raw: str | bytes,
    *,
    venue_id: str,
    name: str,
    version: str = "1.0.0",
    kind: VenueKind = VenueKind.CAMPUS_3D,
    origin: tuple[float, float] | None = None,
    default_height_m: float = 12.0,
    height_datum: Literal["relative_to_ground", "amsl"] = "relative_to_ground",
    seed: int = 1,
    normalize_materials: bool = False,
    preserve_holes: bool = False,
) -> TwinVenue:
    """Import a place from a GeoJSON document as a ``Twin Venue``."""
    caller = _caller(
        venue_id,
        name,
        version,
        kind,
        seed,
        origin,
        default_height_m,
        height_datum,
        normalize_materials=normalize_materials,
        preserve_holes=preserve_holes,
    )
    text, data = _source(raw)
    bodies, roads, scenery = _read_geojson(text)
    return _venue(bodies, roads, caller, "GeoJSON", data, scenery)


def import_osm_venue(
    raw: str | bytes,
    *,
    venue_id: str,
    name: str,
    version: str = "1.0.0",
    kind: VenueKind = VenueKind.CAMPUS_3D,
    origin: tuple[float, float] | None = None,
    default_height_m: float = 12.0,
    height_datum: Literal["relative_to_ground", "amsl"] = "relative_to_ground",
    seed: int = 1,
    normalize_materials: bool = False,
    preserve_holes: bool = False,
) -> TwinVenue:
    """Import a place from an OSM XML document as a ``Twin Venue``."""
    caller = _caller(
        venue_id,
        name,
        version,
        kind,
        seed,
        origin,
        default_height_m,
        height_datum,
        normalize_materials=normalize_materials,
        preserve_holes=preserve_holes,
    )
    text, data = _source(raw)
    bodies, roads, scenery = _read_osm(text)
    return _venue(bodies, roads, caller, "OSM XML", data, scenery)


def import_venue(
    raw: str | bytes,
    *,
    fmt: Literal["geojson", "osm_xml"] | None = None,
    venue_id: str,
    name: str,
    version: str = "1.0.0",
    kind: VenueKind = VenueKind.CAMPUS_3D,
    origin: tuple[float, float] | None = None,
    default_height_m: float = 12.0,
    height_datum: Literal["relative_to_ground", "amsl"] = "relative_to_ground",
    seed: int = 1,
    normalize_materials: bool = False,
    preserve_holes: bool = False,
) -> TwinVenue:
    """Import a place from a document in either format as a ``Twin Venue``."""
    caller = _caller(
        venue_id,
        name,
        version,
        kind,
        seed,
        origin,
        default_height_m,
        height_datum,
        normalize_materials=normalize_materials,
        preserve_holes=preserve_holes,
    )
    if fmt not in (None, "geojson", "osm_xml"):
        raise _refused("unknown_format", 'a document is imported as "geojson" or as "osm_xml"')
    text, data = _source(raw)
    first = {"{": "geojson", "<": "osm_xml"}.get(text.lstrip()[:1])
    told = fmt if fmt is not None else first
    if told is None:
        raise _refused("unknown_format", "the document is neither GeoJSON nor OSM XML")
    if told == "geojson":
        bodies, roads, scenery = _read_geojson(text)
        return _venue(bodies, roads, caller, "GeoJSON", data, scenery)
    bodies, roads, scenery = _read_osm(text)
    return _venue(bodies, roads, caller, "OSM XML", data, scenery)
