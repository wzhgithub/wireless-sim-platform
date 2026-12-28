"""A ``measured walk`` mapped from the CSV a walk test exports.

Nothing is fetched and nothing is read from disk: a caller hands over the text of one CSV, as
text or as UTF-8 bytes, and the same text with the same options always makes the same walk. Only
the standard library is used, beside the projection of :mod:`wsim.scene_builders`.

What becomes what:

* Each data row is one reading: where the probe stood, and what it measured there.
* The readings are a :class:`~wsim.contracts.RealtimeEventBatch` — a ``measured_walk`` — of two
  events per row. A ``kinematics`` event carries ``position_m``, and an ``rf_measurement`` event
  the RF metrics the CSV has. The two name one object, by the id the CSV gave it, at one
  instant, which is how :func:`wsim.twin.coverage.measured_points_of` pairs them into a reading.
  The batch is a ``replay``, as what was recorded before a run is.
* Each row is also a link row, under the names a ``LINK_LOSS_OR_SNR`` asset gives them:
  ``timestamp``, ``src_node_id``, ``dst_node_id`` and the metrics. The link rows name nodes by
  their canonical ids.
* A ``Binding Map`` says which canonical node each id of the CSV became, and the instant that
  the numeric timestamps of the CSV count from. As the Real-Time Event IDL has it, the events
  name their object as the collector did and the ``Binding Map`` translates it, so the two are
  taken in together by :class:`wsim.realtime.RealtimeEventValidator`.

Which column is which is found from the headers through :data:`DEFAULT_HEADER_ALIASES`, without
regard to case or to the spaces around them, or is named in ``column_map``, which is matched the
same way. A header that the map claims is not found again by its alias.

A position arrives as ``(lon, lat)`` in degrees or as local ``(x, y)`` in metres. Degrees are
projected from WGS84 onto the local ENU tangent plane of an origin — the one the caller names,
or else the first reading's — by :func:`~wsim.scene_builders.wgs84_to_enu`. Metres are taken as
they are. Where a CSV gives both, the degrees are read unless the column map asks for the metres.
The height of a reading is its ``alt`` or ``z`` column, or else ``default_height_m``. What came
of this is written into ``origin_note``, so that the metres of the walk can be read.

A timestamp is ISO-8601 text — read as UTC where it names no zone — or a number of seconds from
``time_origin_iso``. Each is written as an instant in UTC, to the microsecond.

Every refusal is a :class:`~wsim.contracts.SchemaValidationError`, which answers 400, whose
``details`` name a ``reason`` and, where a row is at fault, the ``row``. Refused are a CSV that
is too large, not UTF-8, holds a null byte, has no reading, is malformed or holds more readings
than :data:`MAX_CSV_ROWS`; a column a walk needs and the CSV lacks; an option that makes no
sense; a timestamp, a coordinate or a metric that is not what it should be; a row that names no
object; and a second reading of one object at one instant, which would replace the first.

A walk whose CSV has neither ``rsrp_dbm`` nor ``sinr_db`` keeps its ``rf_measurement`` events.
The Real-Time Event IDL asks a live site's ``rf_measurement`` for one of ``rsrp_dbm``,
``sinr_db`` and ``rx_power_dbm``, so it would refuse those events were they pushed to a stream.
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from numbers import Real
from types import MappingProxyType
from typing import Any, Literal

from wsim.contracts import (
    BindingMap,
    RealtimeEvent,
    RealtimeEventBatch,
    SchemaValidationError,
    sha256_bytes,
)
from wsim.contracts.enums import RealtimeEventType, RealtimeSourceKind
from wsim.materializer.ir_formats import CHANNEL_SCALAR_MEASUREMENTS
from wsim.scene_builders import wgs84_to_enu
from wsim.twin.origin import MEASUREMENT, DataOrigin

__all__ = [
    "MAX_CSV_BYTES",
    "MAX_CSV_ROWS",
    "DEFAULT_HEADER_ALIASES",
    "MappedWalkCsv",
    "map_walk_csv",
]

#: The most bytes a CSV may have, counted in UTF-8.
MAX_CSV_BYTES = 4 * 1024 * 1024
#: The most readings a CSV may hold. Each is two events, and a batch holds at most 5,000.
MAX_CSV_ROWS = 2500

#: For each field a CSV may give, the headers that name it, written as a header is matched: in
#: lower case, and without the spaces around it. Of several columns that name one field, the
#: first is the one read.
DEFAULT_HEADER_ALIASES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "timestamp": ("timestamp", "timestamp_utc", "time", "ts", "utc_time", "datetime"),
        "lon": ("lon", "lon_deg", "longitude", "lng"),
        "lat": ("lat", "lat_deg", "latitude"),
        "alt": ("alt", "alt_m", "altitude", "ele", "elevation"),
        "x": ("x", "x_m", "east_m"),
        "y": ("y", "y_m", "north_m"),
        "z": ("z", "z_m", "up_m", "height_m"),
        "object_id": (
            "object_id",
            "ue_id",
            "device_id",
            "node_id",
            "probe_id",
            "src_node_id",
            "imsi",
        ),
        "dst_node_id": (
            "dst_node_id",
            "cell_id",
            "serving_cell",
            "serving_node_id",
            "pci",
            "bs_id",
            "station_id",
        ),
        "rsrp_dbm": ("rsrp_dbm", "rsrp", "rx_power_dbm", "signal_dbm"),
        "sinr_db": ("sinr_db", "sinr", "snr_db", "snr"),
        "path_loss_db": ("path_loss_db", "path_loss", "pl_db"),
        "ref_signal_power_dbm": ("ref_signal_power_dbm", "s_dbm"),
        "noise_plus_interference_dbm": (
            "noise_plus_interference_dbm",
            "ni_dbm",
            "interference_plus_noise_dbm",
        ),
    }
)

#: The field each header names.
_FIELD_OF = {alias: field for field, aliases in DEFAULT_HEADER_ALIASES.items() for alias in aliases}

#: How a position may be given, and the fields of each.
Frame = Literal["degrees", "metres"]
_DEGREES = ("lon", "lat")
_METRES = ("x", "y")
#: The fields that belong to a position in each form: where it is, and how high.
_FIELDS_OF: Mapping[Frame, tuple[str, ...]] = MappingProxyType(
    {"degrees": (*_DEGREES, "alt"), "metres": (*_METRES, "z")}
)

#: The RF metrics a reading may carry, in the order they are written: the scalar measurements of
#: a channel trace, as a ``LINK_LOSS_OR_SNR`` asset names them, then the reference-signal power a
#: walk reads.
_METRICS = (*CHANNEL_SCALAR_MEASUREMENTS, "rsrp_dbm")

#: A number as a cell of a CSV may hold one: ASCII digits alone, with a sign, a fraction and an
#: exponent. Python's own ``float`` would also read ``1_0`` and the digits of other scripts.
_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
#: An instant as ISO-8601 writes it: a date, ``T`` or a space, a time to the second, an optional
#: fraction of a second, and a zone, which is ``Z`` or an offset of hours and minutes.
_INSTANT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:Z|[+-][0-9]{2}:[0-9]{2})?"
)


@dataclass(frozen=True, slots=True)
class MappedWalkCsv:
    """What one CSV was mapped into.

    ``detected_columns`` names, for each field that was read, the header of its column as the
    CSV writes it. ``data_origin`` says the readings are a derivation from a ``Collected Data
    Asset``, and carries ``origin_note`` behind the caller's ``source_note`` where there is one.
    """

    binding_map: BindingMap
    measured_walk: RealtimeEventBatch
    link_rows: tuple[dict[str, Any], ...]
    data_origin: DataOrigin
    origin_note: str
    source_sha256: str
    row_count: int
    detected_columns: dict[str, str]


# ---------------------------------------------------------------------------
# 1. Refusals, the caller's options and the text of the CSV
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


def _name(value: object, what: str) -> str:
    """A caller's option that is a name, which is not blank."""
    if not isinstance(value, str) or not value.strip():
        raise _refused("invalid_option", f"{what} is a name that is not blank")
    return value


def _names_of(value: object, what: str) -> dict[str, str] | None:
    """A caller's mapping of names to names, in which no key and no value is blank; ``None``
    where the caller gave none."""
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise _refused("invalid_option", f"{what} maps names to names")
    given = dict(value)
    for named in (*given, *given.values()):
        if not isinstance(named, str) or not named.strip():
            raise _refused(
                "invalid_option", f"every key and every value of {what} is a name that is not blank"
            )
    return given


def _longitude_latitude(value: object) -> tuple[float, float] | None:
    """The ``(lon, lat)`` in degrees a caller names as an origin, or ``None``."""
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence) or len(value) != 2:
        raise _refused("invalid_option", "origin_lon_lat is a longitude and a latitude, in degrees")
    lon, lat = _finite(value[0]), _finite(value[1])
    if lon is None or lat is None or abs(lon) > 180.0 or abs(lat) > 90.0:
        raise _refused("invalid_option", "origin_lon_lat is a longitude and a latitude, in degrees")
    return lon, lat


def _too_large() -> SchemaValidationError:
    return _refused("csv_too_large", f"a CSV is at most {MAX_CSV_BYTES} bytes", limit=MAX_CSV_BYTES)


def _not_utf8() -> SchemaValidationError:
    return _refused("not_utf8", "a CSV is UTF-8 text")


def _source(raw: object) -> tuple[str, bytes]:
    """The CSV as UTF-8 text without its byte order mark, and the bytes of that text.

    The bytes are only digested, so that a CSV given as text and the same CSV given as bytes
    have one digest. A null byte is refused: a CSV written in UTF-16 without its byte order mark
    reads as UTF-8 with a null byte between two of its letters.
    """
    if isinstance(raw, str):
        if len(raw) > MAX_CSV_BYTES:
            raise _too_large()
        try:
            data = raw.encode("utf-8")
        except UnicodeEncodeError:
            raise _not_utf8() from None
    elif isinstance(raw, bytes):
        data = raw
    else:
        raise _refused("invalid_source_type", "a CSV is given as text or as bytes")
    if len(data) > MAX_CSV_BYTES:
        raise _too_large()
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _not_utf8() from None
    if "\x00" in text:
        raise _refused("null_byte_forbidden", "a CSV holds no null byte")
    return text, data


# ---------------------------------------------------------------------------
# 2. The CSV: its headers, its rows and the column of each field
# ---------------------------------------------------------------------------


def _table(text: str) -> tuple[list[str], list[list[str]]]:
    """The headers of a CSV and its data rows. A line that holds nothing at all is passed over.

    Each row is refused as soon as it is met when it has another number of fields than the
    header, when a field of it is longer than the CSV reader takes — which it reports with an
    error of its own — or when the readings are already as many as :data:`MAX_CSV_ROWS`.
    """
    reader = csv.reader(io.StringIO(text, newline=""))
    header: list[str] | None = None
    rows: list[list[str]] = []
    try:
        for row in reader:
            if not row:
                continue
            if header is None:
                header = row
            elif len(row) != len(header):
                raise _refused(
                    "malformed_csv",
                    f"line {reader.line_num} has {len(row)} fields where the header has"
                    f" {len(header)}",
                    line=reader.line_num,
                )
            elif len(rows) == MAX_CSV_ROWS:
                raise _refused(
                    "too_many_rows",
                    f"a CSV holds at most {MAX_CSV_ROWS} readings",
                    limit=MAX_CSV_ROWS,
                )
            else:
                rows.append(row)
    except csv.Error:
        raise _refused("malformed_csv", "the text is not a CSV the reader can take in") from None
    if header is None or not rows:
        raise _refused("empty_csv", "a CSV has a line of headers and at least one reading")
    return header, rows


def _names(header: list[str]) -> list[str]:
    """Each header as it is matched. Two columns with one name between them are refused."""
    names = [name.strip().lower() for name in header]
    seen: set[str] = set()
    for column, name in enumerate(names):
        if name in seen:
            raise _refused(
                "malformed_csv", f"column {column} is named like a column before it: {name!r}"
            )
        seen.add(name)
    return names


def _columns(names: list[str], explicit: Mapping[str, str]) -> dict[str, int]:
    """For each field the CSV gives, the place of its column.

    What ``explicit`` names comes first, each field in the order of :data:`DEFAULT_HEADER_ALIASES`,
    so that the order the mapping was written in changes nothing. The search through the
    aliases then passes over a header that the mapping has claimed.
    """
    at = {name: column for column, name in enumerate(names)}
    chosen: dict[str, int] = {}
    for field in DEFAULT_HEADER_ALIASES:
        if field in explicit:
            header = explicit[field].strip().lower()
            if header not in at:
                raise _refused(
                    "missing_column",
                    f"column_map names the header {explicit[field]!r} for {field!r}, and the CSV"
                    " has no column of that name",
                    field=field,
                    header=explicit[field],
                    missing=[field],
                )
            chosen[field] = at[header]
    claimed = set(chosen.values())
    for column, name in enumerate(names):
        found = _FIELD_OF.get(name)
        if column not in claimed and found is not None and found not in chosen:
            chosen[found] = column
    return chosen


def _frame(chosen: Mapping[str, int], explicit: Mapping[str, str]) -> Frame:
    """The form in which the positions of a CSV are read.

    Degrees are read where they are complete, unless the column map asks for local metres, which
    are then needed in full. Metres are read where the degrees are not complete and they are.
    A CSV with one of a pair and not the other is refused: half a position is none.
    """
    absent = {
        frame: [field for field in pair if field not in chosen]
        for frame, pair in (("degrees", _DEGREES), ("metres", _METRES))
    }
    missing: list[str]
    if "x" in explicit or "y" in explicit:
        if not absent["metres"]:
            return "metres"
        missing = absent["metres"]
    elif not absent["degrees"]:
        return "degrees"
    elif not absent["metres"]:
        return "metres"
    else:
        missing = next(
            (absent[frame] for frame in absent if len(absent[frame]) == 1),
            [*_DEGREES, *_METRES],
        )
    raise _refused(
        "missing_column",
        "a position is given as (lon, lat) in degrees or as (x, y) in metres",
        missing=missing,
    )


def _cell(row: list[str], header: list[str], at: Mapping[str, int], field: str) -> tuple[str, str]:
    """The cell of ``row`` under ``field``, and the header of that column."""
    column = at[field]
    return row[column], header[column]


# ---------------------------------------------------------------------------
# 3. What a cell says: a number, a place, an instant, a name
# ---------------------------------------------------------------------------


def _number(cell: str, column: str, reason: str, field: str, row: int) -> float:
    """A cell as a finite number, or a refusal of ``reason`` that says where the cell is."""
    text = cell.strip()
    if _NUMBER.fullmatch(text) is not None:
        value = float(text)
        if math.isfinite(value):
            return value
    raise _refused(
        reason,
        f"column {column!r} must hold a finite number; data row {row} holds {cell!r}",
        row=row,
        field=field,
        column=column,
    )


def _place(cell: str, column: str, field: str, row: int) -> float:
    """A cell that says where a reading was taken, in degrees or in metres."""
    value = _number(cell, column, "invalid_coordinate", field, row)
    limit = {"lon": 180.0, "lat": 90.0}.get(field)
    if limit is not None and abs(value) > limit:
        raise _refused(
            "invalid_coordinate",
            f"column {column!r} must hold a {field} from {-limit:g} to {limit:g}; data row"
            f" {row} holds {cell!r}",
            row=row,
            field=field,
            column=column,
        )
    return value


def _instant(text: str) -> datetime | None:
    """ISO-8601 text as an instant in UTC, or ``None`` when it is not that.

    Text that names no zone is read as UTC, as a walk test's clock is taken to be the campaign's.
    """
    if _INSTANT.fullmatch(text) is None:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        # Shaped like an instant, but one that names no day of the calendar, such as February 30.
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _moment(cell: str, column: str, origin: datetime, row: int) -> datetime:
    """When a reading was taken: ISO-8601 text, or a number of seconds from ``origin``."""
    text = cell.strip()
    written = _instant(text)
    if written is not None:
        return written
    if _NUMBER.fullmatch(text) is not None:
        seconds = float(text)
        if math.isfinite(seconds) and seconds >= 0.0:
            try:
                return origin + timedelta(seconds=seconds)
            except (OverflowError, ValueError):
                pass  # More seconds than the calendar holds.
    raise _refused(
        "invalid_timestamp",
        f"column {column!r} must hold an ISO-8601 timestamp or a number of seconds, zero or"
        f" more, from the time origin; data row {row} holds {cell!r}",
        row=row,
        column=column,
    )


def _written(moment: datetime) -> str:
    """An instant in UTC to the microsecond, ending in ``Z``.

    Every timestamp is written to one width. :func:`wsim.twin.coverage.measured_points_of` orders
    the readings of a walk by their timestamps as text, and a timestamp written long only where
    it has a fraction would sort after a whole second that came later.
    """
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _named(cell: str, column: str, field: str, row: int) -> str:
    """A cell that names an object or a cell of the network, which is not blank."""
    identifier = cell.strip()
    if not identifier:
        raise _refused(
            "invalid_id",
            f"column {column!r} must name something in every row; data row {row} is blank",
            row=row,
            field=field,
            column=column,
        )
    return identifier


# ---------------------------------------------------------------------------
# 4. The mapping
# ---------------------------------------------------------------------------


def _note_of_degrees(
    centre: tuple[float, float],
    named: bool,
    has_altitude: bool,
    has_metres: bool,
    height: float,
    digest: str,
) -> str:
    """What a reader of a walk mapped from degrees needs to know to give its metres a meaning."""
    origin = "given by the caller" if named else "the first reading's position"
    sentences = [
        "Mapped from a walk-test CSV. Positions arrive as (lon, lat) in degrees and are projected"
        " from WGS84 onto a local ENU tangent plane (x east, y north, z up, in metres)."
        f" Origin (lon0, lat0, alt0) = ({centre[0]!r}, {centre[1]!r}, 0.0), {origin}."
    ]
    if has_altitude:
        sentences.append(
            "Heights are altitudes above the WGS84 ellipsoid, read from the alt column. The"
            " origin's altitude is zero, so a reading stands as far up as it is high."
        )
    else:
        sentences.append(f"The CSV names no altitude, so every reading stands {height} m up.")
    sentences.append(
        "Flat-Earth assumption: the walk is taken for a flat plane, which holds only near the"
        " origin."
    )
    if has_metres:
        sentences.append(
            "The CSV gives local (x, y) columns as well: (lon, lat) was read and (x, y) were not."
        )
    sentences.append(f"Source SHA-256: {digest}.")
    return " ".join(sentences)


def _note_of_metres(has_height: bool, has_degrees: bool, height: float, digest: str) -> str:
    """What a reader of a walk mapped from local metres needs to know about them."""
    sentences = [
        "Mapped from a walk-test CSV. Positions are given in a local ENU frame (x east, y north,"
        " z up, in metres) and are taken as they are: nothing is projected."
    ]
    if has_height:
        sentences.append("Heights are read from the z column.")
    else:
        sentences.append(f"The CSV names no height, so every reading stands {height} m up.")
    if has_degrees:
        sentences.append(
            "The CSV gives (lon, lat) columns as well: (x, y) was read, as the column map names"
            " it, and (lon, lat) was not."
        )
    sentences.append(f"Source SHA-256: {digest}.")
    return " ".join(sentences)


def map_walk_csv(
    raw: str | bytes,
    *,
    stream_id: str = "csv-walk",
    column_map: Mapping[str, str] | None = None,
    node_id_map: Mapping[str, str] | None = None,
    origin_lon_lat: tuple[float, float] | None = None,
    default_object_id: str = "probe-1",
    default_dst_node_id: str | None = None,
    default_height_m: float = 1.5,
    time_origin_iso: str = "1970-01-01T00:00:00Z",
    source_note: str = "",
) -> MappedWalkCsv:
    """Map the CSV ``raw`` into a measured walk, a ``Binding Map`` and link rows.

    ``raw`` is the CSV itself, as text or as UTF-8 bytes, of at most :data:`MAX_CSV_BYTES`. A
    byte order mark is taken off it before anything else is done with it. Nothing is read from
    disk. The batch takes ``stream_id`` for its own, and each of its events is named after it.

    ``column_map`` names, for each field it gives, the header of the column that holds the field,
    and overrides what the headers would have been found to be. A field it does not name is
    still found through :data:`DEFAULT_HEADER_ALIASES`. ``node_id_map`` names the canonical node
    of each raw id of the CSV; an id it does not name keeps its own name. The events of the
    batch name their object by the raw id, as the Real-Time Event IDL has it, and the ``Binding
    Map`` returned with them translates it; the link rows carry the canonical ids.

    Without an ``object_id`` column every reading is ``default_object_id``. Without a
    ``dst_node_id`` column no link row has a destination, unless ``default_dst_node_id`` names
    one.

    A position given in degrees is projected from the origin ``origin_lon_lat``, or from where
    the first reading was taken where none is named. A position given in metres is not
    projected. A reading with no ``alt`` or ``z`` column stands ``default_height_m`` up.

    A timestamp written as a number counts seconds from ``time_origin_iso``; one written as
    ISO-8601 text is an instant of its own. The origin is written into the ``Binding Map`` as
    an instant in UTC.

    ``source_note``, where one is given, stands in front of the mapping's own note in the
    ``Data Origin`` of the result.

    Whatever is refused raises :class:`~wsim.contracts.SchemaValidationError`; the module says
    what is refused, and with which ``reason``.
    """
    stream = _name(stream_id, "stream_id")
    default_object = _name(default_object_id, "default_object_id")
    default_target = None
    if default_dst_node_id is not None:
        default_target = _name(default_dst_node_id, "default_dst_node_id")
    height = _finite(default_height_m)
    if height is None:
        raise _refused("invalid_option", "default_height_m is a finite number of metres")
    origin = _instant(_name(time_origin_iso, "time_origin_iso"))
    if origin is None:
        raise _refused("invalid_option", "time_origin_iso is an ISO-8601 timestamp")
    if not isinstance(source_note, str):
        raise _refused("invalid_option", "source_note is text")
    named = _longitude_latitude(origin_lon_lat)
    explicit = _names_of(column_map, "column_map") or {}
    unknown = sorted(field for field in explicit if field not in DEFAULT_HEADER_ALIASES)
    if unknown:
        raise _refused(
            "invalid_option",
            "column_map names fields a CSV cannot give: " + ", ".join(unknown),
            unknown=unknown,
        )
    nodes = _names_of(node_id_map, "node_id_map")

    text, data = _source(raw)
    header, rows = _table(text)
    chosen = _columns(_names(header), explicit)
    if "timestamp" not in chosen:
        raise _refused("missing_column", "a CSV has a column of timestamps", missing=["timestamp"])
    frame = _frame(chosen, explicit)
    metrics = [field for field in _METRICS if field in chosen]
    if not metrics:
        raise _refused(
            "missing_column",
            "a CSV has at least one column of RF metrics: one of " + ", ".join(_METRICS),
            missing=list(_METRICS),
        )
    # The columns of the form of position that is not read are not read either.
    other: Frame = "metres" if frame == "degrees" else "degrees"
    at = {field: column for field, column in chosen.items() if field not in _FIELDS_OF[other]}

    def canonical(raw_id: str) -> str:
        """The node an id of the CSV names: the one ``node_id_map`` gives it, or itself."""
        return raw_id if nodes is None else nodes.get(raw_id, raw_id)

    # Where degrees are projected from. Until the first reading is read it is a placeholder,
    # which no reading is projected onto before then.
    centre = (0.0, 0.0) if named is None else named
    events: list[RealtimeEvent] = []
    link_rows: list[dict[str, Any]] = []
    bound: dict[str, str] = {}
    taken: set[tuple[str, str]] = set()
    for index, row in enumerate(rows):
        moment = _moment(*_cell(row, header, at, "timestamp"), origin, index)
        position: list[float]
        if frame == "degrees":
            lon = _place(*_cell(row, header, at, "lon"), "lon", index)
            lat = _place(*_cell(row, header, at, "lat"), "lat", index)
            up = height
            if "alt" in at:
                up = _place(*_cell(row, header, at, "alt"), "alt", index)
            if named is None and index == 0:
                centre = lon, lat
            if abs(lon - centre[0]) > 180.0:
                raise _refused(
                    "too_wide",
                    f"the longitude of data row {index}, {lon!r}, is more than 180 degrees from"
                    f" that of the origin, {centre[0]!r}",
                    row=index,
                )
            # The origin's altitude is zero, so that a reading stands as far up as it is high.
            position = list(
                wgs84_to_enu(
                    lon,
                    lat,
                    up,
                    origin_lon_deg=centre[0],
                    origin_lat_deg=centre[1],
                    origin_alt_m=0.0,
                )
            )
        else:
            up = height
            if "z" in at:
                up = _place(*_cell(row, header, at, "z"), "z", index)
            x = _place(*_cell(row, header, at, "x"), "x", index)
            y = _place(*_cell(row, header, at, "y"), "y", index)
            position = [x, y, up]

        if "object_id" in at:
            raw_object = _named(*_cell(row, header, at, "object_id"), "object_id", index)
        else:
            raw_object = default_object
        object_id = canonical(raw_object)
        bound[raw_object] = object_id
        target = ""
        if "dst_node_id" in at:
            raw_target = _named(*_cell(row, header, at, "dst_node_id"), "dst_node_id", index)
            target = canonical(raw_target)
            bound[raw_target] = target
        elif default_target is not None:
            target = canonical(default_target)
            bound[default_target] = target

        values = {
            field: _number(*_cell(row, header, at, field), "invalid_number", field, index)
            for field in metrics
        }
        # The two events of a reading are paired by the object they name and their instant, so
        # a second row with the same two would replace the first without a word.
        stamp = _written(moment)
        key = (raw_object, stamp)
        if key in taken:
            raise _refused(
                "duplicate_timestamp",
                f"data row {index} gives {raw_object!r} a second reading at {stamp}, which"
                " would replace an earlier one",
                row=index,
                object_id=raw_object,
                timestamp_utc=stamp,
            )
        taken.add(key)
        events.append(
            RealtimeEvent(
                event_id=f"{stream}-pos-{index:04d}",
                seq=2 * index,
                timestamp_utc=stamp,
                object_id=raw_object,
                event_type=RealtimeEventType.KINEMATICS,
                payload={"position_m": position},
            )
        )
        events.append(
            RealtimeEvent(
                event_id=f"{stream}-rf-{index:04d}",
                seq=2 * index + 1,
                timestamp_utc=stamp,
                object_id=raw_object,
                event_type=RealtimeEventType.RF_MEASUREMENT,
                payload=dict(values),
            )
        )
        link_rows.append(
            {"timestamp": stamp, "src_node_id": object_id, "dst_node_id": target, **values}
        )

    digest = sha256_bytes(data)
    if frame == "degrees":
        note = _note_of_degrees(
            centre,
            named is not None,
            "alt" in at,
            "x" in chosen and "y" in chosen,
            height,
            digest,
        )
    else:
        note = _note_of_metres("z" in at, "lon" in chosen and "lat" in chosen, height, digest)
    return MappedWalkCsv(
        binding_map=BindingMap(raw_to_node_id=bound, raw_time_origin_iso=_written(origin)),
        measured_walk=RealtimeEventBatch(
            stream_id=stream,
            source_kind=RealtimeSourceKind.REPLAY,
            events=tuple(events),
        ),
        link_rows=tuple(link_rows),
        data_origin=DataOrigin(
            kind="collected_data",
            computed_by=MEASUREMENT,
            note=note if not source_note else f"{source_note}; {note}",
        ),
        origin_note=note,
        source_sha256=digest,
        row_count=len(rows),
        detected_columns={
            field: header[at[field]] for field in DEFAULT_HEADER_ALIASES if field in at
        },
    )
