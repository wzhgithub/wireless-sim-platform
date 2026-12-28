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
    sha256_bytes,
)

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
    return _Caller(venue_id, name, version, kind, seed, chosen, height, height_datum)


# ---------------------------------------------------------------------------
# 3. GeoJSON and OSM XML, read into rings and lines
# ---------------------------------------------------------------------------


def _position(place: object) -> LonLat:
    """One GeoJSON position: its longitude, then its latitude.

    An altitude after them is not read.
    """
    if not isinstance(place, (list, tuple)) or len(place) < 2:
        raise _refused("invalid_geometry", "a position is a longitude and a latitude")
    return (_number("lon_deg", place[0], 180.0), _number("lat_deg", place[1], 90.0))


def _positions(line: object) -> tuple[LonLat, ...]:
    """The places of a line or of a ring."""
    if not isinstance(line, list):
        raise _refused("invalid_geometry", "a line and a ring are lists of positions")
    return tuple(_position(place) for place in line)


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


def _read_geojson(text: str) -> tuple[list[_Feature], list[_Feature]]:
    """The bodies and the roads of a GeoJSON document.

    Only the geometry of a feature decides what it becomes; what it says in ``properties``
    says how tall a body is and what it is made of. A feature of another geometry, or one
    without a geometry, is passed over.
    """
    try:
        document = json.loads(text, parse_constant=_not_strict_json)
    except RecursionError:
        raise _refused("invalid_json", "the document is nested too deeply to be read") from None
    except ValueError:
        raise _refused("invalid_json", "the document is not strict JSON") from None
    bodies: list[_Feature] = []
    roads: list[_Feature] = []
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
            for polygon in polygons:
                rings = _listed(polygon)
                outer = rings[0] if rings else []
                bodies.append(_Feature(_positions(outer), properties))
        elif kind in ("LineString", "MultiLineString"):
            coordinates = _listed(geometry.get("coordinates"))
            lines = coordinates if kind == "MultiLineString" else [coordinates]
            for line in lines:
                roads.append(_Feature(_positions(line), properties))
    return bodies, roads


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


def _read_osm(text: str) -> tuple[list[_Feature], list[_Feature]]:
    """The bodies and the roads of an OSM XML document.

    A closed way tagged ``building``, unless the tag says ``no``, is a body. A way tagged
    ``highway`` that is not such a way is a road. A way is read through the nodes of the file
    it names: one the file does not hold, or holds without a place, is left out of it. A body
    left with fewer than three corners, or a road left with fewer than two places, is not
    imported.

    A document that declares a doctype or an entity is refused before any of it is parsed. An
    external entity would be opened wherever it points, and an entity made of other entities
    grows without end.

    The look for a declaration is made in the whole of the text, and the parser is then given
    that same text and never the bytes. Asked for bytes, a parser reads them in the encoding
    it finds in them: in a document written in UTF-16 without its byte order mark it would
    read UTF-16, where the text read as UTF-8 shows a null byte between two letters and no
    declaration. Given the bytes, it would expand what was declared while the look had found
    nothing. Such a document is refused before that, by :func:`_source`, for its null bytes.
    """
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
        # A version of Python may decline to parse text that declares an encoding. The text
        # was decoded as UTF-8 whatever the declaration says, so it is not read at all.
        raise _refused("not_utf8", "a document is UTF-8 text") from None
    if root.tag != "osm":
        raise _refused("not_osm_xml", "an OSM XML document has osm as its root element")
    nodes: dict[str, LonLat] = {}
    for element in root.findall("node"):
        identifier, place = element.get("id"), _placed(element)
        if identifier is not None and place is not None:
            nodes[identifier] = place
    bodies: list[_Feature] = []
    roads: list[_Feature] = []
    for way in root.findall("way"):
        references = [nd.get("ref") for nd in way.findall("nd")]
        tags: dict[str, str] = {}
        for tag in way.findall("tag"):
            key, value = tag.get("k"), tag.get("v")
            if key is not None and value is not None:
                tags[key] = value
        places = tuple(nodes[ref] for ref in references if ref is not None and ref in nodes)
        closed = bool(references) and references[0] == references[-1]
        building = _said(tags, "building")
        is_a_body = closed and building is not None and str(building).strip().lower() != "no"
        if is_a_body:
            bodies.append(_Feature(places, tags))
        elif _said(tags, "highway") is not None:
            roads.append(_Feature(places, tags))
    return bodies, roads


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


def _raised(properties: Mapping[str, object], caller: _Caller) -> tuple[float, float]:
    """Where a body rises from and how far: ``(base, height)``, in metres.

    Measured from the ground, a body stands on the ground whatever its height says. Measured
    from mean sea level, its height is the altitude of its top, and it stands on the altitude
    the feature gives as ``ele`` — or on the ground plane of the venue, the altitude of the
    origin, when the feature gives none.

    A feature that says how tall it is, in ``height`` or ``building:height``, is taken at its
    word. One that says only how many storeys it has, in ``building:levels`` or ``levels``, is
    given :data:`_LEVEL_HEIGHT_M` for each. One that says neither is given the default height
    the caller named.

    A height that is not a number of metres above zero is refused, and so is one that
    overflows: a number of storeys that multiplies up to more than any number holds, or a
    roof that adds up to one above the ground it stands on. The venue's bounds end at that
    roof, with a clearance of metres above it.
    """
    base = 0.0
    above_sea = caller.height_datum == "amsl"
    if above_sea:
        ground = _said(properties, "ele", "building:ele")
        if ground is not None:
            base = _quantity(ground, _METRES, "the altitude of the ground", "invalid_height")
    height = _said(properties, "height", "building:height")
    if height is None:
        levels = _said(properties, "building:levels", "levels")
        if levels is None:
            rise = caller.default_height_m
        else:
            storeys = _quantity(levels, _NUMBER, "the number of storeys", "invalid_height")
            rise = storeys * _LEVEL_HEIGHT_M
    else:
        metres = _quantity(height, _METRES, "the height", "invalid_height")
        rise = metres - base if above_sea else metres
    # The roof is where the venue's bounds end. The clearance above them is ten metres, far
    # too little to carry a finite roof over into an infinity, so a finite roof keeps them
    # finite. No other limit is set on a height.
    roof = base + rise
    if not math.isfinite(rise) or rise <= 0.0 or not math.isfinite(roof):
        raise _refused(
            "invalid_height",
            "a body rises from its base by a finite height above zero, to a finite roof",
        )
    return base, rise


def _made_of(properties: Mapping[str, object]) -> tuple[str, float]:
    """The material of a body, and what a wave loses in crossing it, in decibels.

    The material is the name the source gives, in lower case, or the default of
    ``VenueObstacle`` when it gives none. The loss is the row the table keeps for that name —
    :data:`DEFAULT_MATERIAL_ATTENUATION_DB` — and its ``default`` row when the table keeps
    none for it, as it keeps none for a body that names no material at all, unless the source
    says the loss itself, in ``attenuation_db``.
    """
    said = _said(properties, "building:material", "material")
    default = DEFAULT_MATERIAL_ATTENUATION_DB["default"]
    if said is None:
        material, attenuation = _UNNAMED_MATERIAL, default
    else:
        material = str(said).strip().lower()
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


def _origin(bodies: Sequence[_Feature], roads: Sequence[_Feature], named: LonLat | None) -> LonLat:
    """The origin: the one the caller named, or the centre of the box the features span."""
    if named is not None:
        return named
    longitudes = [lon for feature in (*bodies, *roads) for lon, _ in feature.places]
    latitudes = [lat for feature in (*bodies, *roads) for _, lat in feature.places]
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
) -> TwinVenue:
    """The venue made of ``bodies`` and ``roads``: its obstacles and routes about its origin."""
    origin = _origin(bodies, roads, caller.origin)
    obstacles: list[VenueObstacle] = []
    routes: list[VenueRoute] = []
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
        centre_x, centre_y, width, depth = _extents(points)
        base, height = _raised(body.properties, caller)
        material, attenuation = _made_of(body.properties)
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
        routes.append(
            VenueRoute(
                route_id=f"route-{len(routes) + 1:04d}",
                name=_name(road.properties),
                waypoints_m=tuple((east, north, 0.0) for east, north in _projected(places, origin)),
                closed_loop=closed,
            )
        )
    if not obstacles and not routes:
        raise _nothing_to_import()
    xs = [x for obstacle in obstacles for x, _ in obstacle.footprint_m or ()]
    ys = [y for obstacle in obstacles for _, y in obstacle.footprint_m or ()]
    xs += [x for route in routes for x, _, _ in route.waypoints_m]
    ys += [y for route in routes for _, y, _ in route.waypoints_m]
    bases = [obstacle.position_m[2] for obstacle in obstacles]
    tops = [obstacle.position_m[2] + obstacle.size_m[2] for obstacle in obstacles]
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
            coordinate_system=VenueCoordinateSystem(origin_note=note),
            obstacles=tuple(obstacles),
            routes=tuple(routes),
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
) -> TwinVenue:
    """Import a place from a GeoJSON document as a ``Twin Venue``.

    ``raw`` is the document, as text or as UTF-8 bytes, of at most :data:`MAX_IMPORT_BYTES`:
    a ``FeatureCollection`` or one ``Feature``. Its polygons become obstacles and its lines
    routes, as the module says. The venue takes ``venue_id``, ``name``, ``version``, ``kind``
    and ``seed`` as they are given.

    ``origin`` is the ``(lon, lat)`` in degrees from which the venue's metres are measured.
    Without one the centre of the box the features span is taken. A body that says neither how
    tall it is nor how many storeys it has is given ``default_height_m``.

    ``height_datum`` says how a height in the document is to be read. With
    ``"relative_to_ground"`` a height is how far a body rises, and every body stands on the
    ground. With ``"amsl"`` a height is the altitude of the top of a body above mean sea
    level, and the body stands on the altitude its feature gives as ``ele``, or on the ground
    plane of the venue when the feature gives none.

    Whatever is refused raises :class:`~wsim.contracts.SchemaValidationError`; the module
    lists the reasons. The digest of the document is written into the venue's ``origin_note``.
    """
    caller = _caller(venue_id, name, version, kind, seed, origin, default_height_m, height_datum)
    text, data = _source(raw)
    bodies, roads = _read_geojson(text)
    return _venue(bodies, roads, caller, "GeoJSON", data)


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
) -> TwinVenue:
    """Import a place from an OSM XML document as a ``Twin Venue``.

    ``raw`` is the document, as text or as UTF-8 bytes, of at most :data:`MAX_IMPORT_BYTES`,
    with ``osm`` as its root element. Its closed ways tagged ``building`` become obstacles and
    its ways tagged ``highway`` routes, as the module says. A document that declares a doctype
    or an entity is refused before any of it is parsed.

    ``origin``, ``default_height_m`` and ``height_datum`` mean what they mean for
    :func:`import_geojson_venue`, and so do the rest of the arguments and every refusal.
    """
    caller = _caller(venue_id, name, version, kind, seed, origin, default_height_m, height_datum)
    text, data = _source(raw)
    bodies, roads = _read_osm(text)
    return _venue(bodies, roads, caller, "OSM XML", data)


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
) -> TwinVenue:
    """Import a place from a document in either format as a ``Twin Venue``.

    ``fmt`` names the format, ``"geojson"`` or ``"osm_xml"``. Without it the document tells:
    one that begins with ``{`` is GeoJSON and one that begins with ``<`` is OSM XML. A format
    of any other name, and a document that begins with neither, are refused.

    Every other argument means what it means for :func:`import_geojson_venue` and
    :func:`import_osm_venue`.
    """
    caller = _caller(venue_id, name, version, kind, seed, origin, default_height_m, height_datum)
    if fmt not in (None, "geojson", "osm_xml"):
        raise _refused("unknown_format", 'a document is imported as "geojson" or as "osm_xml"')
    text, data = _source(raw)
    first = {"{": "geojson", "<": "osm_xml"}.get(text.lstrip()[:1])
    told = fmt if fmt is not None else first
    if told is None:
        raise _refused("unknown_format", "the document is neither GeoJSON nor OSM XML")
    if told == "geojson":
        bodies, roads = _read_geojson(text)
        return _venue(bodies, roads, caller, "GeoJSON", data)
    bodies, roads = _read_osm(text)
    return _venue(bodies, roads, caller, "OSM XML", data)
