"""A walk-test CSV mapped into a measured walk, a ``Binding Map`` and link rows (M3-T05).

Every CSV is written here: nothing is fetched and nothing is read from disk, since a caller
hands over the text itself. The metres the tests expect are the ellipsoid's arc lengths, worked
out independently of the projection under test, and that projection called directly. The fit at
the end is the real one of :mod:`wsim.twin.coverage`, on a field written here.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import FrozenInstanceError, fields
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

import pytest

from wsim.adapters import csv_walk_mapper
from wsim.adapters.csv_walk_mapper import (
    DEFAULT_HEADER_ALIASES,
    MAX_CSV_BYTES,
    MAX_CSV_ROWS,
    MappedWalkCsv,
    map_walk_csv,
)
from wsim.contracts import (
    MAX_EVENTS_PER_BATCH,
    BindingMap,
    CoverageFieldResponse,
    CoverageGridSpec,
    RealtimeEventBatch,
    SchemaValidationError,
    sha256_bytes,
    sha256_canonical,
)
from wsim.contracts.enums import (
    ConfidenceLevel,
    RealtimeEventType,
    RealtimeSourceKind,
)
from wsim.materializer.ir_formats import CHANNEL_SCALAR_MEASUREMENTS
from wsim.realtime.validator import (
    AcceptedRealtimeEvent,
    RealtimeEventValidator,
    parse_event_timestamp,
    time_origin,
)
from wsim.scene_builders import wgs84_to_enu
from wsim.twin.coverage import (
    CoverageService,
    MeasuredPoint,
    MeasuredWalk,
    measured_points_of,
)
from wsim.twin.origin import MEASUREMENT, DataOrigin

# A place in Beijing, as the venue importer's tests take it.
LON0 = 116.4
LAT0 = 39.9
SEMI_MAJOR_AXIS_M = 6378137.0
FLATTENING = 1.0 / 298.257223563
ECCENTRICITY_SQUARED = FLATTENING * (2.0 - FLATTENING)

#: The instant every numeric timestamp counts from when a test names none, as the mapper writes
#: an instant: to the microsecond, in UTC.
EPOCH = "1970-01-01T00:00:00.000000Z"
#: The fields that say where a reading was taken.
PLACE_FIELDS = ("lon", "lat", "alt", "x", "y", "z")
#: The fields that carry a reading, as a channel trace names them.
RF_FIELDS = (
    "rsrp_dbm",
    "sinr_db",
    "path_loss_db",
    "ref_signal_power_dbm",
    "noise_plus_interference_dbm",
)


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


def document(header: str, *rows: Iterable[object]) -> str:
    """A CSV as text: ``header`` on its first line, then one line for each of ``rows``."""
    lines = [header, *(",".join(str(value) for value in row) for row in rows)]
    return "\n".join(lines) + "\n"


def mapped(raw: str | bytes, **options: Any) -> MappedWalkCsv:
    """``raw`` mapped, with ``options`` naming any argument of ``map_walk_csv``."""
    return map_walk_csv(raw, **options)


def refused(call: Callable[[], object], reason: str) -> SchemaValidationError:
    """Run ``call``: it must raise a ``SchemaValidationError`` of ``reason``, answering 400."""
    with pytest.raises(SchemaValidationError) as raised:
        call()
    assert raised.value.http_status == 400
    assert raised.value.details["reason"] == reason
    return raised.value


def positions(walk: MappedWalkCsv) -> list[list[Any]]:
    """Where each ``kinematics`` event says the probe stood, in the order of the rows."""
    return [
        event.payload["position_m"]
        for event in walk.measured_walk.events
        if event.event_type is RealtimeEventType.KINEMATICS
    ]


def readings(walk: MappedWalkCsv) -> list[dict[str, Any]]:
    """What each ``rf_measurement`` event carries, in the order of the rows."""
    return [
        event.payload
        for event in walk.measured_walk.events
        if event.event_type is RealtimeEventType.RF_MEASUREMENT
    ]


def stamps(walk: MappedWalkCsv) -> list[str]:
    """The timestamp of every event, in the order of the batch."""
    return [event.timestamp_utc for event in walk.measured_walk.events]


#: A walk in Beijing as a survey tool exports it: three readings of one probe, the first where
#: the walk starts. Longitude comes after latitude, and the headers are the tool's own.
WGS84_ROWS = (
    ("2026-12-20T10:00:00Z", LAT0, LON0, -80.5, "cell-3", "ue-7"),
    ("2026-12-20T10:00:01Z", LAT0, LON0 + 0.001, -82.25, "cell-3", "ue-7"),
    ("2026-12-20T10:00:02Z", LAT0 + 0.001, LON0, -79.0, "cell-4", "ue-7"),
)
WGS84_CSV = document("time,lat,lng,rsrp,cell_id,ue_id", *WGS84_ROWS)

#: A walk in metres east and north of wherever the survey started.
LOCAL_CSV = document(
    "timestamp,x_m,y_m,rsrp_dbm,sinr_db,path_loss_db",
    ("2026-12-20T10:00:00Z", 12.5, -3.25, -88.5, 12.25, 140.5),
    ("2026-12-20T10:00:01Z", 13.5, -3.25, -87.0, 13.5, 139.0),
)


def enu_of(
    lat: float, lon: float, height: float = 1.5, origin: tuple[float, float] = (LON0, LAT0)
) -> tuple[float, float, float]:
    """Where a place is in the walk's frame, by the projection itself."""
    return wgs84_to_enu(
        lon,
        lat,
        height,
        origin_lon_deg=origin[0],
        origin_lat_deg=origin[1],
        origin_alt_m=0.0,
    )


# --------------------------------------------------------------------------
# What a mapping is made of
# --------------------------------------------------------------------------


def test_the_limits_the_header_table_and_the_public_names_are_what_the_specification_names() -> (
    None
):
    assert MAX_CSV_BYTES == 4 * 1024 * 1024
    assert MAX_CSV_ROWS * 2 == MAX_EVENTS_PER_BATCH
    assert csv_walk_mapper.__all__ == [
        "MAX_CSV_BYTES",
        "MAX_CSV_ROWS",
        "DEFAULT_HEADER_ALIASES",
        "MappedWalkCsv",
        "map_walk_csv",
    ]
    assert DEFAULT_HEADER_ALIASES == {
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
    # A header is matched in lower case without the spaces around it: an alias written another
    # way could never be found.
    aliases = [alias for names in DEFAULT_HEADER_ALIASES.values() for alias in names]
    assert [alias for alias in aliases if alias != alias.strip().lower()] == []
    # No header names two fields, and a link trace's measurements are all fields of a walk.
    assert len(set(aliases)) == len(aliases)
    assert set(CHANNEL_SCALAR_MEASUREMENTS) <= set(DEFAULT_HEADER_ALIASES) - set(PLACE_FIELDS)
    assert set(RF_FIELDS) == set(DEFAULT_HEADER_ALIASES) - set(PLACE_FIELDS) - {
        "timestamp",
        "object_id",
        "dst_node_id",
    }


def test_the_header_table_cannot_be_changed_through_the_mapping_that_holds_it() -> None:
    table = cast(Any, DEFAULT_HEADER_ALIASES)

    with pytest.raises(TypeError):
        table["timestamp"] = ("later",)
    with pytest.raises(TypeError):
        del table["lon"]
    assert isinstance(DEFAULT_HEADER_ALIASES, MappingProxyType)
    assert all(type(names) is tuple for names in DEFAULT_HEADER_ALIASES.values())


def test_a_mapping_is_frozen_and_names_its_parts_as_the_specification_does() -> None:
    assert [field.name for field in fields(MappedWalkCsv)] == [
        "binding_map",
        "measured_walk",
        "link_rows",
        "data_origin",
        "origin_note",
        "source_sha256",
        "row_count",
        "detected_columns",
    ]

    result = mapped(LOCAL_CSV)

    for name in ("binding_map", "row_count", "detected_columns"):
        with pytest.raises(FrozenInstanceError):
            setattr(result, name, None)
    assert isinstance(result.measured_walk, RealtimeEventBatch)
    assert isinstance(result.binding_map, BindingMap)
    assert isinstance(result.data_origin, DataOrigin)
    assert type(result.link_rows) is tuple and type(result.link_rows[0]) is dict
    assert type(result.detected_columns) is dict


def test_one_mapping_keeps_its_own_rows_apart_from_another_of_the_same_csv() -> None:
    first = mapped(LOCAL_CSV)
    second = mapped(LOCAL_CSV)

    first.link_rows[0]["rsrp_dbm"] = 0.0
    first.detected_columns["timestamp"] = "changed"
    first.measured_walk.events[1].payload.clear()

    assert second.link_rows[0]["rsrp_dbm"] == -88.5
    assert second.detected_columns["timestamp"] == "timestamp"
    assert second.measured_walk.events[1].payload == {
        "path_loss_db": 140.5,
        "sinr_db": 12.25,
        "rsrp_dbm": -88.5,
    }


def test_the_same_csv_read_twice_with_the_same_options_makes_the_same_walk() -> None:
    options: dict[str, Any] = {
        "column_map": {"rsrp_dbm": "rsrp", "object_id": "ue_id"},
        "node_id_map": {"ue-7": "ue-7", "cell-3": "gnb-3", "cell-4": "gnb-4"},
    }
    first = mapped(WGS84_CSV, **options)
    second = mapped(WGS84_CSV.encode("utf-8"), **options)

    assert second == first
    assert sha256_canonical(second.measured_walk) == sha256_canonical(first.measured_walk)

    # The order a mapping was written in says nothing about the mapping.
    reordered = {name: dict(reversed(list(given.items()))) for name, given in options.items()}
    assert mapped(WGS84_CSV, **reordered) == first


def test_a_source_note_is_kept_in_front_of_what_the_mapping_says_of_itself() -> None:
    result = mapped(WGS84_CSV, source_note="Campus survey, handset A")

    assert result.data_origin.note == f"Campus survey, handset A; {result.origin_note}"
    assert mapped(WGS84_CSV).data_origin.note == mapped(WGS84_CSV).origin_note


# --------------------------------------------------------------------------
# Where the probe stood
# --------------------------------------------------------------------------


def test_a_walk_exported_in_degrees_is_detected_and_projected_as_wgs84_to_enu_projects_it() -> None:
    result = mapped(WGS84_CSV)
    expected = [enu_of(lat, lon) for _, lat, lon, _, _, _ in WGS84_ROWS]

    assert result.detected_columns == {
        "timestamp": "time",
        "lat": "lat",
        "lon": "lng",
        "rsrp_dbm": "rsrp",
        "dst_node_id": "cell_id",
        "object_id": "ue_id",
    }
    assert positions(result) == [list(place) for place in expected]
    # The metres are the ellipsoid's own. The first reading stands at the origin. The second is
    # one arc of a parallel east of it and the third one arc of a meridian north of it.
    assert expected[0] == pytest.approx((0.0, 0.0, 1.5), abs=1e-6)
    assert expected[1] == pytest.approx((metres_east(LAT0, 0.001), 0.0, 1.5), abs=1e-2)
    assert expected[2] == pytest.approx((0.0, metres_north(LAT0, 0.001), 1.5), abs=1e-2)

    # What the walk is read for: one reading of each row, where the probe stood and its RSRP.
    assert result.row_count == 3
    assert measured_points_of(result.measured_walk) == [
        MeasuredPoint(position_m=place, rsrp_dbm=row[3])
        for place, row in zip(expected, WGS84_ROWS, strict=True)
    ]


def test_a_walk_exported_in_degrees_is_a_replay_of_paired_events_under_the_default_stream() -> None:
    result = mapped(WGS84_CSV)
    events = result.measured_walk.events

    assert result.measured_walk.stream_id == "csv-walk"
    assert result.measured_walk.source_kind is RealtimeSourceKind.REPLAY
    assert [event.event_type for event in events] == [
        RealtimeEventType.KINEMATICS,
        RealtimeEventType.RF_MEASUREMENT,
    ] * 3
    assert [(event.seq, event.event_id) for event in events] == [
        (0, "csv-walk-pos-0000"),
        (1, "csv-walk-rf-0000"),
        (2, "csv-walk-pos-0001"),
        (3, "csv-walk-rf-0001"),
        (4, "csv-walk-pos-0002"),
        (5, "csv-walk-rf-0002"),
    ]
    # The two events of a row name one object at one instant, which is how they are paired.
    assert {event.object_id for event in events} == {"ue-7"}
    assert stamps(result)[::2] == stamps(result)[1::2]
    assert all(event.interface_id is None for event in events)
    assert [event.payload for event in events if event.seq % 2 == 0] == [
        {"position_m": place} for place in positions(result)
    ]
    assert readings(result) == [{"rsrp_dbm": -80.5}, {"rsrp_dbm": -82.25}, {"rsrp_dbm": -79.0}]


def test_a_walk_exported_in_degrees_binds_its_ids_and_becomes_link_rows_and_a_measurement() -> None:
    result = mapped(WGS84_CSV)

    assert result.binding_map == BindingMap(
        raw_to_node_id={"ue-7": "ue-7", "cell-3": "cell-3", "cell-4": "cell-4"},
        raw_time_origin_iso=EPOCH,
    )
    assert result.binding_map.raw_to_interface_id == {}
    assert result.link_rows == (
        {
            "timestamp": "2026-12-20T10:00:00.000000Z",
            "src_node_id": "ue-7",
            "dst_node_id": "cell-3",
            "rsrp_dbm": -80.5,
        },
        {
            "timestamp": "2026-12-20T10:00:01.000000Z",
            "src_node_id": "ue-7",
            "dst_node_id": "cell-3",
            "rsrp_dbm": -82.25,
        },
        {
            "timestamp": "2026-12-20T10:00:02.000000Z",
            "src_node_id": "ue-7",
            "dst_node_id": "cell-4",
            "rsrp_dbm": -79.0,
        },
    )
    assert result.data_origin == DataOrigin(
        kind="collected_data",
        computed_by=MEASUREMENT,
        note=result.origin_note,
    )
    assert result.data_origin.computed_by == "measurement"
    assert result.data_origin.is_estimate is False and result.data_origin.fell_back is False


def test_the_origin_note_of_degrees_names_the_origin_the_flat_earth_and_the_digest() -> None:
    result = mapped(WGS84_CSV)

    assert result.source_sha256 == sha256_bytes(WGS84_CSV.encode("utf-8"))
    note = result.origin_note
    assert f"({LON0!r}, {LAT0!r}, 0.0)" in note
    assert "the first reading" in note
    assert "(lon, lat)" in note and "WGS84" in note and "ENU" in note
    assert "Flat-Earth assumption" in note
    assert result.source_sha256 in note


def test_a_walk_exported_in_local_metres_is_taken_as_it_is_at_the_default_height() -> None:
    result = mapped(LOCAL_CSV, default_height_m=2.0)

    assert result.detected_columns == {
        "timestamp": "timestamp",
        "x": "x_m",
        "y": "y_m",
        "rsrp_dbm": "rsrp_dbm",
        "sinr_db": "sinr_db",
        "path_loss_db": "path_loss_db",
    }
    assert positions(result) == [[12.5, -3.25, 2.0], [13.5, -3.25, 2.0]]
    assert result.link_rows == (
        {
            "timestamp": "2026-12-20T10:00:00.000000Z",
            "src_node_id": "probe-1",
            "dst_node_id": "",
            "path_loss_db": 140.5,
            "sinr_db": 12.25,
            "rsrp_dbm": -88.5,
        },
        {
            "timestamp": "2026-12-20T10:00:01.000000Z",
            "src_node_id": "probe-1",
            "dst_node_id": "",
            "path_loss_db": 139.0,
            "sinr_db": 13.5,
            "rsrp_dbm": -87.0,
        },
    )
    assert readings(result) == [
        {"path_loss_db": 140.5, "sinr_db": 12.25, "rsrp_dbm": -88.5},
        {"path_loss_db": 139.0, "sinr_db": 13.5, "rsrp_dbm": -87.0},
    ]
    assert result.binding_map == BindingMap(
        raw_to_node_id={"probe-1": "probe-1"}, raw_time_origin_iso=EPOCH
    )
    assert result.origin_note == (
        "Mapped from a walk-test CSV. Positions are given in a local ENU frame (x east, y north,"
        " z up, in metres) and are taken as they are: nothing is projected. The CSV names no"
        " height, so every reading stands 2.0 m up. Source SHA-256:"
        f" {result.source_sha256}."
    )


def test_the_default_height_is_a_finite_number_and_may_be_zero_or_below_the_ground() -> None:
    assert [place[2] for place in positions(mapped(LOCAL_CSV))] == [1.5, 1.5]
    assert [place[2] for place in positions(mapped(LOCAL_CSV, default_height_m=0.0))] == [0.0, 0.0]
    below = mapped(LOCAL_CSV, default_height_m=-1.25)

    assert [place[2] for place in positions(below)] == [-1.25, -1.25]
    assert "stands -1.25 m up" in below.origin_note


@pytest.mark.parametrize("height", [True, False, float("nan"), float("inf"), "1.5", None, 1 + 0j])
def test_a_default_height_that_is_not_a_finite_number_is_refused(height: Any) -> None:
    refused(lambda: mapped(LOCAL_CSV, default_height_m=height), "invalid_option")


def test_a_column_map_names_a_vendors_headers_and_a_node_map_its_ids() -> None:
    # No header of this export is a name the mapper knows, and its ids are the vendor's.
    vendor = document(
        "UTC,LonX,LatY,MeasPwr,ServePCI,DevID",
        ("2026-12-20T10:00:00Z", LON0, LAT0, -80.5, "PCI-41", "DEV-9"),
        ("2026-12-20T10:00:01Z", LON0 + 0.001, LAT0, -82.25, "PCI-41", "DEV-9"),
    )
    columns = {
        "timestamp": "UTC",
        "lon": "LonX",
        "lat": "LatY",
        "rsrp_dbm": "MeasPwr",
        "dst_node_id": "ServePCI",
        "object_id": "DevID",
    }
    refused(lambda: mapped(vendor), "missing_column")

    result = mapped(vendor, column_map=columns, node_id_map={"DEV-9": "ue-9"}, stream_id="site-a")

    assert result.detected_columns == columns
    assert positions(result) == [list(enu_of(LAT0, LON0)), list(enu_of(LAT0, LON0 + 0.001))]
    # An id the node map does not name keeps its own name.
    assert result.binding_map == BindingMap(
        raw_to_node_id={"DEV-9": "ue-9", "PCI-41": "PCI-41"}, raw_time_origin_iso=EPOCH
    )
    assert result.link_rows[0] == {
        "timestamp": "2026-12-20T10:00:00.000000Z",
        "src_node_id": "ue-9",
        "dst_node_id": "PCI-41",
        "rsrp_dbm": -80.5,
    }
    # The events name their object as the CSV did, and the two of a reading share that name and
    # their instant, which is how they are paired.
    events = result.measured_walk.events
    assert {event.object_id for event in events} == {"DEV-9"}
    assert [(event.object_id, event.timestamp_utc) for event in events[::2]] == [
        (event.object_id, event.timestamp_utc) for event in events[1::2]
    ]
    assert result.measured_walk.stream_id == "site-a"
    assert [event.event_id for event in result.measured_walk.events[:2]] == [
        "site-a-pos-0000",
        "site-a-rf-0000",
    ]

    both = mapped(vendor, column_map=columns, node_id_map={"DEV-9": "ue-9", "PCI-41": "gnb-41"})

    assert both.binding_map.raw_to_node_id == {"DEV-9": "ue-9", "PCI-41": "gnb-41"}
    assert both.link_rows[0]["src_node_id"] == "ue-9"
    assert both.link_rows[0]["dst_node_id"] == "gnb-41"


def test_a_column_map_is_matched_as_headers_are_without_regard_to_case_or_spaces() -> None:
    vendor = document("UTC,LonX,LatY,MeasPwr", ("2026-12-20T10:00:00Z", LON0, LAT0, -80.5))

    result = mapped(
        vendor,
        column_map={"timestamp": " utc ", "lon": "LONX", "lat": "Laty ", "rsrp_dbm": "measpwr"},
    )

    assert result.row_count == 1
    assert result.detected_columns == {
        "timestamp": "UTC",
        "lon": "LonX",
        "lat": "LatY",
        "rsrp_dbm": "MeasPwr",
    }


def test_a_column_map_overrides_what_the_headers_would_have_detected() -> None:
    # ``level`` is no alias, and ``rsrp`` is the alias that would have been taken.
    level = document("time,x,y,rsrp,level", ("0", 0.0, 0.0, -90.0, -70.0))

    by_level = mapped(level, column_map={"rsrp_dbm": "level"})

    assert by_level.detected_columns == {
        "timestamp": "time",
        "x": "x",
        "y": "y",
        "rsrp_dbm": "level",
    }
    assert readings(by_level) == [{"rsrp_dbm": -70.0}]

    # A header the map claims is no longer found by its own alias.
    swapped = mapped(
        document("time,x,y,rsrp,sinr", ("0", 0.0, 0.0, -90.0, 5.0)),
        column_map={"rsrp_dbm": "sinr"},
    )

    assert swapped.detected_columns == {"timestamp": "time", "x": "x", "y": "y", "rsrp_dbm": "sinr"}
    assert readings(swapped) == [{"rsrp_dbm": 5.0}]

    # The fields the map does not name are still detected.
    degrees = mapped(WGS84_CSV, column_map={"rsrp_dbm": "rsrp"})

    assert degrees.detected_columns["rsrp_dbm"] == "rsrp"
    assert degrees.detected_columns["timestamp"] == "time"


def test_of_two_headers_that_name_one_field_the_first_is_taken() -> None:
    result = mapped(
        document(
            "timestamp,time,lat,lon,rsrp_dbm,rsrp",
            ("2026-12-20T10:00:00Z", 99, LAT0, LON0, -80.0, -95.0),
        )
    )

    assert result.detected_columns == {
        "timestamp": "timestamp",
        "lat": "lat",
        "lon": "lon",
        "rsrp_dbm": "rsrp_dbm",
    }
    assert readings(result) == [{"rsrp_dbm": -80.0}]


def test_headers_are_matched_without_regard_to_case_or_spaces_and_cells_are_trimmed() -> None:
    result = mapped(
        document(
            ' Time , LAT ,lng," RSRP "',
            (" 2026-12-20T10:00:00Z ", f" {LAT0} ", LON0, " -80.5 "),
        )
    )

    assert result.detected_columns == {
        "timestamp": " Time ",
        "lat": " LAT ",
        "lon": "lng",
        "rsrp_dbm": " RSRP ",
    }
    assert stamps(result) == ["2026-12-20T10:00:00.000000Z"] * 2
    assert positions(result) == [list(enu_of(LAT0, LON0))]
    assert readings(result) == [{"rsrp_dbm": -80.5}]


def test_line_endings_blank_lines_and_a_column_without_a_name_are_not_part_of_a_walk() -> None:
    # A spreadsheet's export: the row numbers in a column that has no header, lines that end in
    # CRLF, and a blank line after the headers and at the end.
    numbered = document(
        ",time,lat,lng,rsrp,cell_id,ue_id",
        *((number, *row) for number, row in enumerate(WGS84_ROWS, start=1)),
    )
    spreadsheet = numbered.replace("\n", "\r\n").replace("\r\n", "\r\n\r\n", 1) + "\r\n"
    plain = mapped(WGS84_CSV)

    result = mapped(spreadsheet)

    assert result.detected_columns == plain.detected_columns
    assert result.measured_walk == plain.measured_walk
    assert result.link_rows == plain.link_rows
    assert result.row_count == 3
    assert result.source_sha256 == sha256_bytes(spreadsheet.encode("utf-8"))
    assert result.source_sha256 != plain.source_sha256


def test_when_a_csv_has_degrees_and_local_metres_the_degrees_are_read_and_the_note_says_so() -> (
    None
):
    both = document("time,lat,lon,x,y,rsrp_dbm", ("0", LAT0, LON0, 500.0, 500.0, -90.0))

    degrees = mapped(both)

    assert positions(degrees) == [pytest.approx([0.0, 0.0, 1.5], abs=1e-6)]
    assert set(degrees.detected_columns) == {"timestamp", "lat", "lon", "rsrp_dbm"}
    assert "(lon, lat) was read" in degrees.origin_note and "(x, y) were not" in degrees.origin_note

    # Local metres are read when the column map asks for them.
    metres = mapped(both, column_map={"x": "x", "y": "y"})

    assert positions(metres) == [[500.0, 500.0, 1.5]]
    assert set(metres.detected_columns) == {"timestamp", "x", "y", "rsrp_dbm"}
    assert "(x, y) was read" in metres.origin_note and "(lon, lat) was not" in metres.origin_note
    # Asked for by name alone, local metres are read once ``y`` is detected beside ``x``.
    asked = mapped(both, column_map={"x": "x"})

    assert positions(asked) == [[500.0, 500.0, 1.5]]

    # Asked for by name, they are needed in full even where degrees are complete.
    refused(
        lambda: mapped(
            document("time,lat,lon,x,rsrp_dbm", ("0", LAT0, LON0, 500.0, -90.0)),
            column_map={"x": "x"},
        ),
        "missing_column",
    )


def test_an_origin_the_caller_names_is_the_origin_and_the_note_says_so() -> None:
    origin = (LON0 - 0.001, LAT0 - 0.001)
    expected = [enu_of(lat, lon, origin=origin) for _, lat, lon, _, _, _ in WGS84_ROWS]

    result = mapped(WGS84_CSV, origin_lon_lat=origin)

    assert positions(result) == [list(place) for place in expected]
    assert f"({origin[0]!r}, {origin[1]!r}, 0.0)" in result.origin_note
    assert "given by the caller" in result.origin_note
    assert "the first reading" not in result.origin_note


def test_an_altitude_column_gives_the_height_in_degrees_and_a_z_column_in_metres() -> None:
    degrees = mapped(
        document(
            "time,lat,lon,alt,rsrp_dbm",
            ("0", LAT0, LON0, 10.0, -90.0),
            ("1", LAT0, LON0 + 0.0001, 20.0, -89.0),
        )
    )

    # The origin's altitude is zero, so a reading's height is its own altitude.
    assert [place[2] for place in positions(degrees)] == pytest.approx([10.0, 20.0], abs=1e-3)
    assert "alt" in degrees.detected_columns
    assert "alt column" in degrees.origin_note

    metres = mapped(document("time,x,y,z,rsrp_dbm", ("0", 0.0, 0.0, -2.5, -90.0)))

    assert positions(metres) == [[0.0, 0.0, -2.5]]
    assert "z column" in metres.origin_note


@pytest.mark.parametrize("lon", [180.0, -180.0])
@pytest.mark.parametrize("lat", [90.0, -90.0])
def test_the_edges_of_the_world_are_places_too(lon: float, lat: float) -> None:
    result = mapped(document("time,lat,lon,rsrp_dbm", ("0", lat, lon, -90.0)))

    assert positions(result) == [pytest.approx([0.0, 0.0, 1.5], abs=1e-6)]


def test_a_reading_more_than_half_the_world_of_longitude_from_the_origin_is_refused() -> None:
    far = document(
        "time,lat,lon,rsrp_dbm",
        ("0", LAT0, LON0, -90.0),
        ("1", LAT0, LON0 - 181.0, -89.0),
    )

    refused(lambda: mapped(far), "too_wide")

    alone = document("time,lat,lon,rsrp_dbm", ("1", LAT0, LON0 - 181.0, -89.0))

    # The same longitude is a place like any other when the walk starts there.
    assert mapped(alone).row_count == 1


def test_without_an_object_column_a_reading_is_the_default_objects_mapped_like_any_other() -> None:
    result = mapped(
        document("time,x,y,rsrp_dbm", ("0", 0.0, 0.0, -90.0)),
        default_object_id="probe-9",
        default_dst_node_id="cell-1",
        node_id_map={"probe-9": "ue-9"},
    )

    # The events name the default object as it was given to the mapper; the map translates it.
    assert {event.object_id for event in result.measured_walk.events} == {"probe-9"}
    assert result.binding_map == BindingMap(
        raw_to_node_id={"probe-9": "ue-9", "cell-1": "cell-1"}, raw_time_origin_iso=EPOCH
    )
    assert result.link_rows[0]["src_node_id"] == "ue-9"
    assert result.link_rows[0]["dst_node_id"] == "cell-1"


# --------------------------------------------------------------------------
# When each reading was taken
# --------------------------------------------------------------------------


def test_numeric_seconds_count_from_the_time_origin_and_are_written_as_utc_instants() -> None:
    csv = document(
        "time,x,y,rsrp_dbm",
        (0, 0.0, 0.0, -90.0),
        (1.5, 1.0, 0.0, -89.0),
        (240, 2.0, 0.0, -88.0),
    )

    result = mapped(csv, time_origin_iso="2026-03-01T08:00:00+08:00")

    assert stamps(result)[::2] == [
        "2026-03-01T00:00:00.000000Z",
        "2026-03-01T00:00:01.500000Z",
        "2026-03-01T00:04:00.000000Z",
    ]
    assert [row["timestamp"] for row in result.link_rows] == stamps(result)[::2]
    assert result.binding_map.raw_time_origin_iso == "2026-03-01T00:00:00.000000Z"


@pytest.mark.parametrize(
    ("written", "expected"),
    [
        ("2026-12-20T10:00:00Z", "2026-12-20T10:00:00.000000Z"),
        ("2026-12-20T18:00:00+08:00", "2026-12-20T10:00:00.000000Z"),
        ("2026-12-20 10:00:00", "2026-12-20T10:00:00.000000Z"),
        ("2026-12-20T10:00:00.5", "2026-12-20T10:00:00.500000Z"),
        ("2026-12-20T10:00:00.123456789Z", "2026-12-20T10:00:00.123456Z"),
    ],
)
def test_an_iso_timestamp_is_written_as_the_same_instant_in_utc(
    written: str, expected: str
) -> None:
    result = mapped(document("timestamp,x,y,rsrp_dbm", (written, 0.0, 0.0, -90.0)))

    assert stamps(result) == [expected, expected]
    assert result.link_rows[0]["timestamp"] == expected
    assert expected.endswith("Z")


def test_every_timestamp_is_an_instant_the_event_idl_reads_and_the_origin_is_one_too() -> None:
    result = mapped(document("time,rsrp_dbm,x,y", (0, -90.0, 0.0, 0.0), (61.25, -89.0, 1.0, 0.0)))

    assert all(stamp.endswith("Z") for stamp in stamps(result))
    assert [parse_event_timestamp(stamp) for stamp in stamps(result)] == [
        datetime(1970, 1, 1, tzinfo=UTC),
        datetime(1970, 1, 1, tzinfo=UTC),
        datetime(1970, 1, 1, 0, 1, 1, 250000, tzinfo=UTC),
        datetime(1970, 1, 1, 0, 1, 1, 250000, tzinfo=UTC),
    ]
    assert time_origin(result.binding_map) == datetime(1970, 1, 1, tzinfo=UTC)


def test_readings_whole_and_fractional_seconds_apart_come_out_in_the_order_taken() -> None:
    # ``measured_points_of`` sorts its readings by their timestamps as text. A stamp written to
    # the microsecond every time sorts as its instant comes.
    result = mapped(
        document(
            "time,x,y,rsrp_dbm",
            (0, 0.0, 0.0, -90.0),
            (0.5, 1.0, 0.0, -89.0),
            (1, 2.0, 0.0, -88.0),
            (1.5, 3.0, 0.0, -87.0),
        )
    )

    points = measured_points_of(result.measured_walk)

    assert [point.rsrp_dbm for point in points] == [-90.0, -89.0, -88.0, -87.0]
    assert [point.position_m[0] for point in points] == [0.0, 1.0, 2.0, 3.0]


# --------------------------------------------------------------------------
# The text a CSV comes as
# --------------------------------------------------------------------------


def a_csv_of_exactly(size: int) -> str:
    """A valid CSV of :data:`MAX_CSV_ROWS` readings that is ``size`` bytes, padded through a
    column nothing reads. No field is longer than the CSV reader takes."""
    header = "time,x,y,rsrp_dbm,note"
    rows = [f"{index},{index % 7}.0,0.0,{-90.0 + index % 5}," for index in range(MAX_CSV_ROWS)]
    spare = size - len(header) - 1 - sum(len(row) + 1 for row in rows)
    each, rest = divmod(spare, MAX_CSV_ROWS)
    notes = ["x" * each] * MAX_CSV_ROWS
    notes[-1] += "x" * rest
    lines = (row + note + "\n" for row, note in zip(rows, notes, strict=True))
    return header + "\n" + "".join(lines)


def a_long_walk(count: int) -> str:
    """A CSV of ``count`` readings along a row, none at the instant of another."""
    rows = [(float(index), float(index % 7), 0.0, -90.0 + (index % 5)) for index in range(count)]
    return document("time,x,y,rsrp_dbm", *rows)


def test_a_csv_of_the_most_bytes_allowed_is_read_and_one_byte_more_is_refused() -> None:
    at_most = a_csv_of_exactly(MAX_CSV_BYTES)

    assert len(at_most.encode("utf-8")) == MAX_CSV_BYTES
    assert mapped(at_most).row_count == MAX_CSV_ROWS

    refused(lambda: mapped(at_most + "\n"), "csv_too_large")
    refused(lambda: mapped(b"x" * (MAX_CSV_BYTES + 1)), "csv_too_large")
    refused(lambda: mapped("x" * (MAX_CSV_BYTES + 1)), "csv_too_large")
    # A character is counted in the bytes it takes in UTF-8, which is three for this one: half
    # the limit of them is fewer characters than the limit and more bytes than it.
    refused(lambda: mapped("€" * (MAX_CSV_BYTES // 2)), "csv_too_large")


def test_a_walk_of_the_most_readings_allowed_is_mapped_into_as_many_events_as_a_batch_holds() -> (
    None
):
    result = mapped(a_long_walk(MAX_CSV_ROWS))
    last = result.measured_walk.events[-1]

    assert result.row_count == MAX_CSV_ROWS
    assert len(result.link_rows) * 2 == len(result.measured_walk.events) == MAX_EVENTS_PER_BATCH
    assert len(measured_points_of(result.measured_walk)) == MAX_CSV_ROWS
    assert (last.seq, last.event_id) == (MAX_EVENTS_PER_BATCH - 1, "csv-walk-rf-2499")


def test_one_reading_more_than_allowed_is_refused_before_any_event_is_made() -> None:
    refused(lambda: mapped(a_long_walk(MAX_CSV_ROWS + 1)), "too_many_rows")

    # A blank line is no reading.
    assert mapped(a_long_walk(MAX_CSV_ROWS) + "\n\n").row_count == MAX_CSV_ROWS


@pytest.mark.parametrize(
    "raw",
    [
        b"time,lat,lon,rsrp_dbm\n0,\xff\xfe\n",
        b"\xff\xfe" + "time,lat,lon,rsrp_dbm".encode("utf-16-le"),
        "\ud800",
    ],
)
def test_text_that_is_not_utf8_is_refused(raw: Any) -> None:
    refused(lambda: mapped(raw), "not_utf8")


@pytest.mark.parametrize(
    "raw",
    [
        b"time,lat\x00,lon,rsrp_dbm\n",
        "time,lat\x00,lon,rsrp_dbm\n",
        WGS84_CSV.encode("utf-16-le"),
        WGS84_CSV.encode("utf-16-be"),
    ],
)
def test_text_with_a_null_byte_is_refused(raw: Any) -> None:
    refused(lambda: mapped(raw), "null_byte_forbidden")


@pytest.mark.parametrize(
    "raw",
    [
        None,
        7,
        bytearray(WGS84_CSV.encode("utf-8")),
        memoryview(WGS84_CSV.encode("utf-8")),
        Path("walk.csv"),
    ],
)
def test_a_csv_given_as_anything_but_text_or_bytes_is_refused_and_nothing_is_read(raw: Any) -> None:
    refused(lambda: mapped(raw), "invalid_source_type")


def test_a_byte_order_mark_is_taken_off_before_the_digest_and_the_reading() -> None:
    plain = mapped(WGS84_CSV)
    marked = mapped(b"\xef\xbb\xbf" + WGS84_CSV.encode("utf-8"))
    as_text = mapped("\ufeff" + WGS84_CSV)

    assert marked == plain
    assert as_text == plain
    assert plain.source_sha256 == sha256_bytes(WGS84_CSV.encode("utf-8"))
    assert plain.source_sha256 != sha256_bytes(b"\xef\xbb\xbf" + WGS84_CSV.encode("utf-8"))


@pytest.mark.parametrize(
    "raw",
    ["", "\n", " \n\n", "time,lat,lon,rsrp_dbm", "time,lat,lon,rsrp_dbm\n\n", b"", b"\xef\xbb\xbf"],
)
def test_a_csv_with_no_reading_in_it_is_refused(raw: Any) -> None:
    refused(lambda: mapped(raw), "empty_csv")


@pytest.mark.parametrize(
    "header",
    ["time,lat,lon,rsrp,time", "time,lat,lon,RSRP, rsrp ", "timestamp,lat,lon,,rsrp_dbm,"],
)
def test_two_columns_with_one_name_are_refused(header: str) -> None:
    # The last header names two columns nothing at all, which is one name given twice.
    row = ("0",) * (header.count(",") + 1)

    refused(lambda: mapped(document(header, row)), "malformed_csv")


@pytest.mark.parametrize(
    "rows",
    [
        (("0", 0.0, -90.0),),
        (("0", 0.0, 0.0, -90.0, "extra"),),
        (("0", 0.0, 0.0, -90.0), ("1", 0.0, 0.0)),
    ],
)
def test_a_row_with_another_number_of_fields_than_its_header_is_refused(
    rows: tuple[tuple[object, ...], ...],
) -> None:
    refused(lambda: mapped(document("time,x,y,rsrp_dbm", *rows)), "malformed_csv")


def test_a_field_beyond_what_the_csv_reader_takes_is_refused_and_not_raised() -> None:
    long = document("time,x,y,rsrp_dbm,note", (0, 0.0, 0.0, -90.0, "x" * 200_000))

    refused(lambda: mapped(long), "malformed_csv")


# --------------------------------------------------------------------------
# The columns a CSV gives
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "missing"),
    [
        ("lat,lon,rsrp_dbm", "timestamp"),
        ("time,lon,rsrp_dbm", "lat"),
        ("time,lat,rsrp_dbm", "lon"),
        ("time,x,rsrp_dbm", "y"),
        ("time,y,rsrp_dbm", "x"),
        ("time,rsrp_dbm", "lon"),
        ("time,lat,lon", "rsrp_dbm"),
    ],
)
def test_a_csv_without_a_column_a_walk_needs_is_refused(header: str, missing: str) -> None:
    row = ("0",) * (header.count(",") + 1)

    raised = refused(lambda: mapped(document(header, row)), "missing_column")

    assert missing in raised.details["missing"]


@pytest.mark.parametrize("columns", [{"timestamp": "utc"}, {"alt": "alt"}])
def test_a_column_map_naming_a_header_the_csv_does_not_have_is_refused(columns: Any) -> None:
    csv = document("time,x,y,rsrp_dbm", ("0", 0.0, 0.0, -90.0))

    refused(lambda: mapped(csv, column_map=columns), "missing_column")


@pytest.mark.parametrize(
    "columns",
    [
        {"power": "rsrp_dbm"},
        {"Timestamp": "time"},
        {"timestamp": ""},
        {"timestamp": "  "},
        {"timestamp": 3},
        {"": "time"},
        {3: "time"},
        [("timestamp", "time")],
        "timestamp=time",
    ],
)
def test_a_column_map_that_is_not_field_names_to_header_names_is_refused(columns: Any) -> None:
    csv = document("time,x,y,rsrp_dbm", ("0", 0.0, 0.0, -90.0))

    refused(lambda: mapped(csv, column_map=columns), "invalid_option")


BAD_OPTIONS: list[dict[str, Any]] = [
    {"stream_id": ""},
    {"stream_id": "  "},
    {"stream_id": 1},
    {"default_object_id": ""},
    {"default_object_id": None},
    {"default_object_id": True},
    {"default_dst_node_id": ""},
    {"default_dst_node_id": 7},
    {"origin_lon_lat": (181.0, 0.0)},
    {"origin_lon_lat": (0.0, -91.0)},
    {"origin_lon_lat": (True, 0.0)},
    {"origin_lon_lat": (float("nan"), 0.0)},
    {"origin_lon_lat": (float("inf"), 0.0)},
    {"origin_lon_lat": (LON0,)},
    {"origin_lon_lat": (LON0, LAT0, 0.0)},
    {"origin_lon_lat": "116.4,39.9"},
    {"origin_lon_lat": LON0},
    {"node_id_map": {"ue-7": ""}},
    {"node_id_map": {"": "ue-7"}},
    {"node_id_map": {1: "ue-7"}},
    {"node_id_map": {True: "ue-7"}},
    {"node_id_map": [("ue-7", "node-7")]},
    {"source_note": 5},
]


@pytest.mark.parametrize("options", BAD_OPTIONS)
def test_an_option_that_makes_no_sense_is_refused(options: dict[str, Any]) -> None:
    refused(lambda: mapped(WGS84_CSV, **options), "invalid_option")


@pytest.mark.parametrize(
    "origin", ["", "not a time", "2026-12-29", "2026-13-01T00:00:00Z", 0, None]
)
def test_a_time_origin_that_is_not_an_instant_is_refused(origin: Any) -> None:
    refused(lambda: mapped(LOCAL_CSV, time_origin_iso=origin), "invalid_option")


# --------------------------------------------------------------------------
# The values in a row
# --------------------------------------------------------------------------


NOT_NUMBERS = [
    ("rsrp_dbm", "NaN"),
    ("rsrp_dbm", "inf"),
    ("rsrp_dbm", "-inf"),
    ("rsrp_dbm", "1e999"),
    ("rsrp_dbm", ""),
    ("rsrp_dbm", " "),
    ("rsrp_dbm", "-90 dBm"),
    ("rsrp_dbm", "1_0"),
    ("rsrp_dbm", "١٢"),
    ("sinr_db", "abc"),
    ("path_loss_db", ""),
    ("ref_signal_power_dbm", "inf"),
    ("noise_plus_interference_dbm", "nan"),
]


@pytest.mark.parametrize(("field", "cell"), NOT_NUMBERS)
def test_a_metric_that_is_not_a_finite_number_is_refused(field: str, cell: str) -> None:
    csv = document(f"time,x,y,{field}", ("0", 0.0, 0.0, cell))

    raised = refused(lambda: mapped(csv), "invalid_number")

    assert (raised.details["row"], raised.details["field"]) == (0, field)


NOT_PLACES = [
    ("time,lon,lat,rsrp_dbm", ("0", 181.0, 0.0, -90.0)),
    ("time,lon,lat,rsrp_dbm", ("0", 0.0, -91.0, -90.0)),
    ("time,lon,lat,rsrp_dbm", ("0", "NaN", 0.0, -90.0)),
    ("time,lon,lat,rsrp_dbm", ("0", 0.0, "inf", -90.0)),
    ("time,lon,lat,rsrp_dbm", ("0", "", 0.0, -90.0)),
    ("time,lon,lat,rsrp_dbm", ("0", 0.0, "north", -90.0)),
    ("time,lat,lon,alt,rsrp_dbm", ("0", LAT0, LON0, "1e999", -90.0)),
    ("time,x,y,rsrp_dbm", ("0", "-inf", 0.0, -90.0)),
    ("time,x,y,rsrp_dbm", ("0", 0.0, "", -90.0)),
    ("time,x,y,z,rsrp_dbm", ("0", 0.0, 0.0, "nan", -90.0)),
]


@pytest.mark.parametrize(("header", "row"), NOT_PLACES)
def test_a_place_that_is_not_a_finite_number_in_its_range_is_refused(
    header: str, row: tuple[object, ...]
) -> None:
    raised = refused(lambda: mapped(document(header, row)), "invalid_coordinate")

    assert raised.details["row"] == 0


def test_a_refusal_names_the_row_a_bad_value_stood_in() -> None:
    csv = document(
        "time,x,y,rsrp_dbm", (0, 0.0, 0.0, -90.0), (1, 0.0, 0.0, -89.0), (2, 0.0, 0.0, "x")
    )

    raised = refused(lambda: mapped(csv), "invalid_number")

    assert (raised.details["row"], raised.details["column"]) == (2, "rsrp_dbm")


def test_a_row_that_names_no_object_or_no_serving_cell_is_refused() -> None:
    no_object = document("time,x,y,rsrp_dbm,ue_id", ("0", 0.0, 0.0, -90.0, "  "))
    no_cell = document("time,x,y,rsrp_dbm,cell_id", ("0", 0.0, 0.0, -90.0, ""))

    refused(lambda: mapped(no_object), "invalid_id")
    refused(lambda: mapped(no_cell), "invalid_id")


NOT_TIMESTAMPS = [
    "not a time",
    "2026-13-01T00:00:00Z",
    "2026-02-30T00:00:00Z",
    "2026-12-29",
    "2026-12-29T24:00:00Z",
    "",
    "-1",
    "-0.5",
    "nan",
    "inf",
    "1e999",
    "1e12",
    "1_0",
    "0x10",
    "١٢",
]


@pytest.mark.parametrize("cell", NOT_TIMESTAMPS)
def test_a_timestamp_that_is_neither_an_instant_nor_seconds_from_the_origin_is_refused(
    cell: str,
) -> None:
    csv = document("time,x,y,rsrp_dbm", (cell, 0.0, 0.0, -90.0))

    refused(lambda: mapped(csv), "invalid_timestamp")


def test_two_readings_of_one_object_at_one_instant_are_refused() -> None:
    """``measured_points_of`` pairs a reading by its object and its timestamp, so a second row
    with the same two would replace the first without a word."""
    same_instant = document(
        "time,x,y,rsrp_dbm,ue_id",
        (0, 0.0, 0.0, -90.0, "ue-7"),
        (0, 1.0, 0.0, -91.0, "ue-7"),
    )

    raised = refused(lambda: mapped(same_instant), "duplicate_timestamp")

    assert (raised.details["row"], raised.details["object_id"]) == (1, "ue-7")

    # One instant written two ways is one instant.
    two_ways = document(
        "timestamp,x,y,rsrp_dbm,ue_id",
        ("2026-12-20T10:00:00Z", 0.0, 0.0, -90.0, "ue-7"),
        ("2026-12-20T18:00:00+08:00", 1.0, 0.0, -91.0, "ue-7"),
    )
    refused(lambda: mapped(two_ways), "duplicate_timestamp")

    # Two probes at one instant are two readings.
    two_probes = mapped(
        document(
            "time,x,y,rsrp_dbm,ue_id",
            (0, 0.0, 0.0, -90.0, "ue-7"),
            (0, 1.0, 0.0, -91.0, "ue-8"),
        )
    )

    assert len(measured_points_of(two_probes.measured_walk)) == 2
    assert two_probes.binding_map.raw_to_node_id == {"ue-7": "ue-7", "ue-8": "ue-8"}

    # Two of the vendor's devices that are one node of the scenario are two probes still.
    one_node = mapped(
        document(
            "time,x,y,rsrp_dbm,ue_id",
            (0, 0.0, 0.0, -90.0, "DEV-1"),
            (0, 1.0, 0.0, -91.0, "DEV-2"),
        ),
        node_id_map={"DEV-1": "ue-1", "DEV-2": "ue-1"},
    )

    assert len(measured_points_of(one_node.measured_walk)) == 2
    assert one_node.binding_map.raw_to_node_id == {"DEV-1": "ue-1", "DEV-2": "ue-1"}
    assert {row["src_node_id"] for row in one_node.link_rows} == {"ue-1"}


# --------------------------------------------------------------------------
# What the walk feeds
# --------------------------------------------------------------------------


def test_the_batch_round_trips_through_its_own_json_and_loses_no_reading() -> None:
    result = mapped(
        WGS84_CSV, node_id_map={"ue-7": "probe-7", "cell-3": "gnb-3", "cell-4": "gnb-4"}
    )

    again = RealtimeEventBatch.model_validate_json(result.measured_walk.model_dump_json())

    assert again == result.measured_walk
    assert measured_points_of(again) == measured_points_of(result.measured_walk)
    assert [event.object_id for event in again.events] == ["ue-7"] * 6
    assert result.link_rows[0]["dst_node_id"] == "gnb-3"
    assert result.binding_map.raw_to_node_id == {
        "ue-7": "probe-7",
        "cell-3": "gnb-3",
        "cell-4": "gnb-4",
    }


def test_the_batch_and_its_binding_map_pass_the_realtime_idl_together_when_ids_are_translated() -> (
    None
):
    """An event names its object as the CSV did, and the ``Binding Map`` returned with the batch
    translates it: the Real-Time Event IDL then binds every event of the batch to its node."""
    result = mapped(
        document(
            "time,x,y,rsrp_dbm,sinr_db,ue_id,cell_id",
            ("0", 0.0, 0.0, -90.0, 5.0, "UE-7", "cell-3"),
        ),
        node_id_map={"UE-7": "ue-7", "cell-3": "gnb-3"},
    )
    validator = RealtimeEventValidator(result.binding_map)

    assert result.binding_map.raw_to_node_id == {"UE-7": "ue-7", "cell-3": "gnb-3"}
    assert {event.object_id for event in result.measured_walk.events} == {"UE-7"}
    assert result.link_rows[0]["src_node_id"] == "ue-7"
    assert result.link_rows[0]["dst_node_id"] == "gnb-3"
    for index, event in enumerate(result.measured_walk.events):
        checked = validator.check(event, index=index, now_utc=datetime(2026, 12, 25, tzinfo=UTC))

        assert isinstance(checked, AcceptedRealtimeEvent)
        assert checked.node_id == "ue-7"
        assert checked.sim_time_s == 0.0


@pytest.mark.parametrize("field", RF_FIELDS[1:])
def test_a_walk_with_no_rsrp_still_carries_the_readings_it_has(field: str) -> None:
    result = mapped(document(f"time,x,y,{field}", (0, 0.0, 0.0, 12.5)))
    events = result.measured_walk.events

    assert result.row_count == 1
    assert result.link_rows == (
        {"timestamp": EPOCH, "src_node_id": "probe-1", "dst_node_id": "", field: 12.5},
    )
    assert readings(result) == [{field: 12.5}]
    assert [event.event_type for event in events] == [
        RealtimeEventType.KINEMATICS,
        RealtimeEventType.RF_MEASUREMENT,
    ]
    # Nothing measured a reference-signal power, so there is no reading to calibrate a field on.
    assert measured_points_of(result.measured_walk) == []


def test_a_walk_mapped_from_a_csv_calibrates_a_field_as_a_recorded_measurement() -> None:
    """The fit the gateway makes, made for real. The readings are a field's own values off by six
    decibels, so the line fitted from the field to them has slope one and intercept minus six."""
    values = tuple(
        tuple(-60.0 - 0.4 * column - 0.1 * row for column in range(11)) for row in range(3)
    )
    field = CoverageFieldResponse(
        field_id="walk-fit",
        venue_id="venue",
        venue_version="1",
        grid=CoverageGridSpec(bounds_m=(0.0, 10.0, 0.0, 2.0), step_m=1.0),
        source="builtin_ray_caster",
        values=values,
        confidence_level=ConfidenceLevel.MODEL_ASSUMPTION,
    )
    rows: list[tuple[object, ...]] = []
    for row in range(3):
        for column in range(11):
            rows.append((len(rows), float(column), float(row), values[row][column] - 6.0))
    batch = mapped(document("time,x,y,rsrp_dbm", *rows)).measured_walk
    walk = MeasuredWalk(
        walk_id="walk",
        points=tuple(measured_points_of(batch)),
        measurement_kind="recorded",
    )
    service = CoverageService()

    fit = service.fit_measured_bias(field, walk)

    assert fit.sample_count == 33
    assert fit.held_out_count == 11 and fit.held_out_by == "group"
    assert fit.slope == pytest.approx(1.0, abs=1e-9)
    assert fit.intercept_db == pytest.approx(-6.0, abs=1e-9)
    assert fit.mae_db == pytest.approx(0.0, abs=1e-9)
    assert fit.held_out_mae_db == pytest.approx(0.0, abs=1e-9)
    assert fit.measurement_kind == "recorded"

    # The field corrected by the line is what was measured, at every point of the grid.
    corrected = service.field_of("walk-fit-calibrated")

    assert fit.corrected_field_id == "walk-fit-calibrated"
    assert corrected is not None and corrected.source == "measured_calibrated"
    assert corrected.values[2][10] == pytest.approx(values[2][10] - 6.0, abs=1e-8)
