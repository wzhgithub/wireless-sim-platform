"""``Realtime Ingest`` through its public seam: what becomes of each event of a batch."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from wsim.contracts import (
    BindingMap,
    RealtimeEvent,
    RealtimeEventStatus,
    RealtimeEventType,
    RealtimeSourceKind,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
)
from wsim.realtime import (
    RealtimeIngestService,
    RealtimeStore,
    RealtimeStreamCounters,
)

from .conftest import (
    LAB_BINDING,
    NOW,
    NOW_TEXT,
    STREAM_ID,
    at,
    batch_of,
    configure,
    event,
    ndjson,
    push,
)

LIVE, STALE, FUTURE = (
    RealtimeEventStatus.LIVE,
    RealtimeEventStatus.STALE,
    RealtimeEventStatus.FUTURE,
)

#: One well-formed payload for each of the five event types of the IDL.
FIVE_TYPES: dict[str, dict[str, Any]] = {
    "kinematics": {
        "position_m": [8.25, 3.4, 0.5],
        "velocity_mps": [1.2, 0.0, 0.0],
        "attitude_deg": [0.0, 0.0, 90.0],
    },
    "rf_measurement": {
        "rsrp_dbm": -85.5,
        "sinr_db": 12.0,
        "neighbors": [{"cell_id": "cell-2", "rsrp_dbm": -91.0, "sinr_db": 4.0}],
    },
    "link_topology": {
        "action": "handover",
        "serving_node_id": "rru-2",
        "previous_node_id": "rru-1",
        "reason": "a3",
    },
    "fault_or_jammer": {
        "action": "jammer_on",
        "tx_power_dbm": 30.0,
        "center_freq_hz": 3.5e9,
        "bandwidth_hz": 2.0e7,
        "note": "range jammer",
    },
    "node_status": {
        "metrics": {"cpu_pct": 41.5, "state": "active", "uplink_ok": True},
        "queue_depth": 3,
        "prb_used": 12,
        "prb_total": 50,
        "throughput_mbps": 4.25,
        "battery_pct": 77.0,
    },
}

POSITION = {"position_m": [1.0, 2.0, 3.0]}


# ---------------------------------------------------------------------------
# the five event types, and the entity each of them reports on
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("interface", [None, "rf0", "rf1"], ids=["node", "rf0", "rf1"])
@pytest.mark.parametrize("event_type", [kind.value for kind in RealtimeEventType])
def test_each_event_type_is_taken_in_and_is_the_latest_report_of_its_entity(
    service: RealtimeIngestService, event_type: str, interface: str | None
) -> None:
    payload = FIVE_TYPES[event_type]
    changes = {} if interface is None else {"interface_id": interface}

    result = push(service, [event(1, event_type=event_type, payload=payload, **changes)])

    assert (result.stream_id, result.received, result.live, result.stale, result.future) == (
        STREAM_ID,
        1,
        1,
        0,
        0,
    )
    assert (result.rejected, result.rejections) == (0, ())
    snapshot = service.snapshot(STREAM_ID)
    assert (snapshot.received, snapshot.live, snapshot.last_event_timestamp_utc) == (1, 1, at())
    assert snapshot.last_ingested_at_utc == NOW_TEXT
    [state] = snapshot.entities
    assert (state.stream_id, state.node_id) == (STREAM_ID, "node-dog-01")
    assert state.interface_id == (
        None if interface is None else LAB_BINDING.raw_to_interface_id[interface]
    )
    assert state.status is LIVE
    assert state.payloads == {event_type: payload}
    assert (state.last_seq, state.last_event_timestamp_utc, state.last_ingested_at_utc) == (
        1,
        at(),
        NOW_TEXT,
    )


def test_a_kinematics_event_places_its_entity_and_says_how_it_moves(
    service: RealtimeIngestService,
) -> None:
    push(
        service,
        [
            event(
                1,
                payload={
                    "position_m": [1, 2.5, 0],
                    "velocity_mps": [1.5, 0, -0.25],
                    "attitude_deg": [2, 3, 90],
                    "speed_mps": 1.52,
                    "waypoint_index": 4,
                },
            )
        ],
    )

    [state] = service.snapshot(STREAM_ID).entities
    assert state.position_m == (1.0, 2.5, 0.0)
    assert state.velocity_mps == (1.5, 0.0, -0.25)


def test_an_entity_that_reported_no_velocity_has_none(service: RealtimeIngestService) -> None:
    push(service, [event(1)])

    [state] = service.snapshot(STREAM_ID).entities
    assert state.position_m == (8.25, 3.4, 0.5)
    assert state.velocity_mps is None


def test_an_entity_keeps_the_latest_payload_of_each_type_it_reported(
    service: RealtimeIngestService,
) -> None:
    push(
        service,
        [
            event(1),
            event(2, event_type="rf_measurement", payload={"rsrp_dbm": -80.0}),
            event(3, event_type="rf_measurement", payload={"sinr_db": 9.0}),
        ],
    )

    [state] = service.snapshot(STREAM_ID).entities
    assert state.position_m == (8.25, 3.4, 0.5)
    assert state.payloads == {
        "kinematics": {"position_m": [8.25, 3.4, 0.5]},
        "rf_measurement": {"sinr_db": 9.0},
    }
    assert state.last_seq == 3


def test_a_validated_batch_is_taken_in_as_it_is(service: RealtimeIngestService) -> None:
    batch = batch_of(
        [event(1), event(2, event_type="node_status", payload={"metrics": {"up": True}})]
    )

    result = service.ingest_batch(STREAM_ID, batch)

    assert (result.received, result.live, result.rejected) == (2, 2, 0)
    assert service.snapshot(STREAM_ID).entities[0].last_seq == 2


def test_a_stream_that_has_taken_nothing_in_stands_empty(
    service: RealtimeIngestService,
) -> None:
    snapshot = service.snapshot(STREAM_ID)

    assert snapshot.stream_id == STREAM_ID
    assert (snapshot.received, snapshot.live, snapshot.stale, snapshot.future) == (0, 0, 0, 0)
    assert (snapshot.rejected, snapshot.last_event_timestamp_utc) == (0, None)
    assert (snapshot.last_ingested_at_utc, snapshot.entities) == (None, ())
    assert service.recent_events(STREAM_ID) == ()
    assert service.recent_rejections(STREAM_ID) == ()


# ---------------------------------------------------------------------------
# the Binding Map
# ---------------------------------------------------------------------------


def test_an_object_the_binding_map_does_not_name_is_refused_on_its_own(
    service: RealtimeIngestService,
) -> None:
    result = push(service, [event(1), event(2, object_id="stranger"), event(3)])

    assert (result.received, result.live, result.rejected) == (3, 2, 1)
    [refusal] = result.rejections
    assert (refusal.index, refusal.event_id, refusal.object_id) == (1, "evt-000002", "stranger")
    assert refusal.reason == "unknown_object"
    assert "stranger" in refusal.message
    assert service.snapshot(STREAM_ID).entities[0].last_seq == 3


def test_an_interface_the_binding_map_does_not_name_is_refused_on_its_own(
    service: RealtimeIngestService,
) -> None:
    result = push(service, [event(1, interface_id="wifi0")])

    [refusal] = result.rejections
    assert (result.rejected, refusal.index, refusal.object_id, refusal.reason) == (
        1,
        0,
        "dog-01",
        "unknown_interface",
    )
    assert service.snapshot(STREAM_ID).entities == ()


def test_without_a_binding_map_the_collectors_own_ids_are_already_canonical(
    realtime_store: RealtimeStore, service: RealtimeIngestService
) -> None:
    configure(realtime_store, "plain", binding_map=BindingMap())

    result = push(service, [event(1, interface_id="rf0")], stream_id="plain")

    assert result.live == 1
    [state] = service.snapshot("plain").entities
    assert (state.node_id, state.interface_id) == ("dog-01", "rf0")


def test_two_radio_interfaces_of_one_node_keep_a_state_each(
    service: RealtimeIngestService,
) -> None:
    push(
        service,
        [
            event(
                1,
                object_id="rru-1",
                interface_id="rf0",
                event_type="rf_measurement",
                payload={"rsrp_dbm": -70.0},
            ),
            event(
                2,
                object_id="rru-1",
                interface_id="rf1",
                event_type="rf_measurement",
                payload={"rsrp_dbm": -90.0},
            ),
            event(
                3, object_id="rru-1", event_type="node_status", payload={"metrics": {"up": True}}
            ),
        ],
    )

    snapshot = service.snapshot(STREAM_ID)
    assert [state.interface_id for state in snapshot.entities] == [None, "nr0", "nr1"]
    assert [state.payloads for state in snapshot.entities] == [
        {"node_status": {"metrics": {"up": True}}},
        {"rf_measurement": {"rsrp_dbm": -70.0}},
        {"rf_measurement": {"rsrp_dbm": -90.0}},
    ]
    assert {state.node_id for state in snapshot.entities} == {"node-rru-1"}


def test_a_stream_whose_binding_map_names_a_time_origin_places_its_events_on_the_simulation_clock(
    realtime_store: RealtimeStore, service: RealtimeIngestService
) -> None:
    configure(
        realtime_store,
        "epoch",
        binding_map=BindingMap(raw_time_origin_iso="2026-12-25T10:30:00Z"),
    )

    push(
        service,
        [event(1, timestamp_utc="2026-12-25T10:30:01.250Z")],
        stream_id="epoch",
    )
    push(service, [event(1)])

    [placed] = service.recent_events("epoch")
    assert placed.sim_time_s == pytest.approx(1.25)
    [unplaced] = service.recent_events(STREAM_ID)
    assert unplaced.sim_time_s is None


# ---------------------------------------------------------------------------
# time: what counts as a timestamp, and whether an event is live, stale or future
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("offset_ms", "stale_after_ms", "future_tolerance_ms", "expected"),
    [
        (0, 10_000, 0, LIVE),
        (-9_000, 10_000, 0, LIVE),
        (-10_000, 10_000, 0, LIVE),
        (-10_001, 10_000, 0, STALE),
        (-3_600_000, 10_000, 0, STALE),
        (1, 10_000, 0, FUTURE),
        (499, 10_000, 500, LIVE),
        (500, 10_000, 500, LIVE),
        (501, 10_000, 500, FUTURE),
        (-2_000, 1_000, 0, STALE),
    ],
    ids=[
        "now",
        "inside_the_window",
        "as_old_as_the_window",
        "older_than_the_window",
        "an_hour_old",
        "ahead_of_the_clock",
        "inside_the_tolerance",
        "as_far_ahead_as_the_tolerance",
        "farther_ahead_than_the_tolerance",
        "another_window",
    ],
)
def test_an_event_is_live_stale_or_future_by_its_distance_from_the_clock(
    realtime_store: RealtimeStore,
    service: RealtimeIngestService,
    offset_ms: int,
    stale_after_ms: float,
    future_tolerance_ms: float,
    expected: RealtimeEventStatus,
) -> None:
    configure(
        realtime_store,
        "timed",
        stale_after_ms=stale_after_ms,
        future_tolerance_ms=future_tolerance_ms,
    )

    result = push(service, [event(1, timestamp_utc=at(offset_ms))], stream_id="timed")

    counted = {status: getattr(result, status.value) for status in RealtimeEventStatus}
    assert counted[expected] == 1
    assert sum(counted.values()) == result.received == 1
    assert service.snapshot("timed").entities[0].status is expected


def test_an_events_status_is_judged_against_the_clock_the_caller_names(
    service: RealtimeIngestService,
) -> None:
    result = push(service, [event(1)], now_utc=NOW + timedelta(seconds=11))

    assert (result.live, result.stale) == (0, 1)
    # What the stream took in does not change with the clock; what it holds does (see below).
    assert service.snapshot(STREAM_ID).entities[0].status is LIVE


def test_an_entity_counts_as_stale_once_its_last_report_is_older_than_the_window(
    service: RealtimeIngestService,
) -> None:
    push(service, [event(1)])

    at_the_edge = service.snapshot(STREAM_ID, now_utc=NOW + timedelta(seconds=10))
    past_the_edge = service.snapshot(STREAM_ID, now_utc=NOW + timedelta(seconds=10, milliseconds=1))

    assert service.snapshot(STREAM_ID).entities[0].status is LIVE
    assert at_the_edge.entities[0].status is LIVE
    assert past_the_edge.entities[0].status is STALE
    # The counts say how each event was taken in, and the clock does not change them.
    assert (past_the_edge.received, past_the_edge.live, past_the_edge.stale) == (1, 1, 0)


@pytest.mark.parametrize(
    "timestamp",
    [
        "2026-12-25T10:30:00.100",
        "2026-12-25 10:30:00Z",
        "2026-12-25",
        "2026-12-25T10:30:00.100+0000",
        "2026-12-25T10:30:00+00",
        "20261225T103000Z",
        "2026-13-45T10:30:00Z",
        "2026-12-25T25:30:00Z",
        "yesterday",
        "1769058600.1",
        "2026-12-25T10:30:00.100Z ",
    ],
    ids=[
        "no_zone",
        "a_space_for_the_t",
        "a_date",
        "a_zone_without_its_colon",
        "a_zone_of_hours_alone",
        "the_basic_format",
        "no_such_month",
        "no_such_hour",
        "words",
        "seconds_since_the_epoch",
        "trailing_space",
    ],
)
def test_a_timestamp_that_is_not_iso_8601_utc_text_is_refused(
    service: RealtimeIngestService, timestamp: str
) -> None:
    result = push(service, [event(1, timestamp_utc=timestamp)])

    [refusal] = result.rejections
    assert (result.rejected, refusal.index, refusal.event_id, refusal.reason) == (
        1,
        0,
        "evt-000001",
        "invalid_timestamp",
    )


@pytest.mark.parametrize(
    "timestamp",
    [
        "2026-12-25T10:30:00.100Z",
        "2026-12-25T10:30:00.100+00:00",
        "2026-12-25T10:30:00.1Z",
        "2026-12-25T10:30:00.100000000Z",
        "2026-12-25T18:30:00.100+08:00",
        "2026-12-25T05:30:00.100-05:00",
    ],
    ids=["zulu", "utc_offset", "a_tenth", "nine_digits", "east_of_utc", "west_of_utc"],
)
def test_a_timestamp_that_names_a_utc_instant_in_any_zone_is_read_as_that_instant(
    service: RealtimeIngestService, timestamp: str
) -> None:
    result = push(service, [event(1, timestamp_utc=timestamp)])

    assert (result.received, result.live) == (1, 1)
    # The event keeps the time as its collector wrote it.
    assert service.snapshot(STREAM_ID).entities[0].last_event_timestamp_utc == timestamp


# ---------------------------------------------------------------------------
# the envelope of an event
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "where"),
    [
        ({"seq": -1}, "seq"),
        ({"seq": 1.5}, "seq"),
        ({"seq": None}, "seq"),
        ({"event_id": ""}, "event_id"),
        ({"object_id": ""}, "object_id"),
        ({"object_id": "   "}, "object_id"),
        ({"timestamp_utc": ""}, "timestamp_utc"),
        ({"event_type": "heartbeat"}, "event_type"),
        ({"payload": [8.25, 3.4, 0.5]}, "payload"),
        ({"collector": "lab"}, "collector"),
        ({"interface_id": ""}, "interface_id"),
    ],
    ids=[
        "a_negative_sequence",
        "a_fractional_sequence",
        "no_sequence",
        "no_event_id",
        "no_object",
        "a_blank_object",
        "no_timestamp",
        "a_sixth_type",
        "a_payload_that_is_not_an_object",
        "a_field_the_envelope_does_not_declare",
        "a_blank_interface",
    ],
)
def test_an_event_that_is_not_a_well_formed_envelope_is_refused_naming_what_is_wrong(
    service: RealtimeIngestService, changes: dict[str, Any], where: str
) -> None:
    result = push(service, [event(1, **changes), event(2)])

    [refusal] = result.rejections
    assert (result.received, result.live, result.rejected) == (2, 1, 1)
    assert (refusal.index, refusal.reason) == (0, "invalid_envelope")
    # The refusal names the event where the event named itself.
    assert refusal.event_id == changes.get("event_id", "evt-000001")
    assert where in refusal.message


def test_a_line_that_is_not_an_event_object_is_refused_and_the_lines_after_it_are_taken_in(
    service: RealtimeIngestService,
) -> None:
    body = b'"not an event"\n' + ndjson([event(2)])

    result = service.ingest_ndjson(STREAM_ID, body)

    assert (result.received, result.live, result.rejected) == (2, 1, 1)
    assert result.rejections[0].model_dump(exclude={"message"}) == {
        "index": 0,
        "event_id": "",
        "object_id": "",
        "reason": "invalid_envelope",
    }


@pytest.mark.parametrize(
    "not_finite",
    [b"NaN", b"Infinity", b"-Infinity"],
)
def test_a_number_that_is_not_finite_is_refused_wherever_the_event_holds_it(
    service: RealtimeIngestService, not_finite: bytes
) -> None:
    envelope = (
        b'{"event_id":"evt-000001","seq":1,"timestamp_utc":"%b","object_id":"dog-01",'
        b'"event_type":"kinematics","payload":{"position_m":[8.25,NaN,0.5],"speed_mps":%b}}'
        % (at().encode("ascii"), not_finite)
    )

    result = service.ingest_ndjson(STREAM_ID, envelope + b"\n" + ndjson([event(2)]))

    [refusal] = result.rejections
    assert (result.received, result.live, result.rejected) == (2, 1, 1)
    assert (refusal.index, refusal.event_id, refusal.reason) == (
        0,
        "evt-000001",
        "invalid_envelope",
    )
    # The refusal says where a number is not finite.
    assert any(field in refusal.message for field in ("position_m", "speed_mps"))


# ---------------------------------------------------------------------------
# the payloads of the five event types
# ---------------------------------------------------------------------------


PAYLOAD_REFUSALS: list[tuple[str, dict[str, Any], str]] = [
    ("kinematics", {}, "position_m"),
    ("kinematics", {"position_m": [1.0, 2.0]}, "position_m"),
    ("kinematics", {"position_m": [1.0, 2.0, 3.0, 4.0]}, "position_m"),
    ("kinematics", {"position_m": [1.0, "2.0", 3.0]}, "position_m"),
    ("kinematics", {"position_m": [1.0, True, 3.0]}, "position_m"),
    ("kinematics", {"position_m": "1,2,3"}, "position_m"),
    ("kinematics", {**POSITION, "velocity_mps": [1.0, 2.0]}, "velocity_mps"),
    ("kinematics", {**POSITION, "attitude_deg": "level"}, "attitude_deg"),
    ("kinematics", {**POSITION, "speed_mps": -0.5}, "speed_mps"),
    ("kinematics", {**POSITION, "speed_mps": "fast"}, "speed_mps"),
    ("kinematics", {**POSITION, "waypoint_index": -1}, "waypoint_index"),
    ("kinematics", {**POSITION, "waypoint_index": 1.5}, "waypoint_index"),
    ("kinematics", {**POSITION, "waypoint_index": True}, "waypoint_index"),
    ("rf_measurement", {}, "rsrp_dbm"),
    ("rf_measurement", {"rsrq_db": -10.0}, "rsrp_dbm"),
    ("rf_measurement", {"interference_dbm": -90.0}, "rsrp_dbm"),
    ("rf_measurement", {"rsrp_dbm": "-80.0"}, "rsrp_dbm"),
    ("rf_measurement", {"sinr_db": True}, "sinr_db"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "rsrq_db": "high"}, "rsrq_db"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "center_freq_hz": 0}, "center_freq_hz"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "center_freq_hz": -3.5e9}, "center_freq_hz"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "serving_cell_id": ""}, "serving_cell_id"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "serving_cell_id": 7}, "serving_cell_id"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "neighbors": "cell-2"}, "neighbors"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "neighbors": [None]}, "neighbors"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "neighbors": [{"rsrp_dbm": -91.0}]}, "cell_id"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "neighbors": [{"cell_id": "cell-2"}]}, "rsrp_dbm"),
    (
        "rf_measurement",
        {"rsrp_dbm": -80.0, "neighbors": [{"cell_id": "", "rsrp_dbm": -91.0}]},
        "cell_id",
    ),
    (
        "rf_measurement",
        {"rsrp_dbm": -80.0, "neighbors": [{"cell_id": "c", "sinr_db": 3.0}]},
        "rsrp_dbm",
    ),
    (
        "rf_measurement",
        {"rsrp_dbm": -80.0, "neighbors": [{"cell_id": "c", "rsrp_dbm": -91.0, "sinr_db": "3"}]},
        "sinr_db",
    ),
    ("link_topology", {}, "action"),
    ("link_topology", {"action": "ping"}, "action"),
    ("link_topology", {"action": "LINK_UP"}, "action"),
    ("link_topology", {"action": "link_up", "serving_node_id": ""}, "serving_node_id"),
    ("link_topology", {"action": "link_up", "peer_node_id": 7}, "peer_node_id"),
    ("link_topology", {"action": "link_up", "reason": 3}, "reason"),
    ("fault_or_jammer", {}, "action"),
    ("fault_or_jammer", {"action": "explode"}, "action"),
    ("fault_or_jammer", {"action": "jammer_on", "tx_power_dbm": "30"}, "tx_power_dbm"),
    ("fault_or_jammer", {"action": "jammer_on", "center_freq_hz": 0}, "center_freq_hz"),
    ("fault_or_jammer", {"action": "jammer_on", "bandwidth_hz": 0}, "bandwidth_hz"),
    ("fault_or_jammer", {"action": "jammer_on", "bandwidth_hz": -2.0e7}, "bandwidth_hz"),
    ("fault_or_jammer", {"action": "node_down", "note": 5}, "note"),
    ("node_status", {}, "metrics"),
    ("node_status", {"metrics": {}}, "metrics"),
    ("node_status", {"metrics": []}, "metrics"),
    ("node_status", {"metrics": {"cpu": [1, 2]}}, "cpu"),
    ("node_status", {"metrics": {"cpu": None}}, "cpu"),
    ("node_status", {"metrics": {"cpu": {"load": 1}}}, "cpu"),
    ("node_status", {"metrics": {"cpu": 12.5}, "queue_depth": -1}, "queue_depth"),
    ("node_status", {"metrics": {"cpu": 12.5}, "queue_depth": 2.5}, "queue_depth"),
    ("node_status", {"metrics": {"cpu": 12.5}, "prb_used": 2.5}, "prb_used"),
    ("node_status", {"metrics": {"cpu": 12.5}, "prb_total": -3}, "prb_total"),
    ("node_status", {"metrics": {"cpu": 12.5}, "prb_total": "50"}, "prb_total"),
    ("node_status", {"metrics": {"cpu": 12.5}, "throughput_mbps": -1.0}, "throughput_mbps"),
    ("node_status", {"metrics": {"cpu": 12.5}, "battery_pct": 150.0}, "battery_pct"),
    ("node_status", {"metrics": {"cpu": 12.5}, "battery_pct": -1.0}, "battery_pct"),
]


@pytest.mark.parametrize(
    ("event_type", "payload", "where"),
    PAYLOAD_REFUSALS,
    ids=[f"{index:02d}_{where}" for index, (_, _, where) in enumerate(PAYLOAD_REFUSALS)],
)
def test_a_payload_that_breaks_the_rules_of_its_type_is_refused_naming_the_field(
    service: RealtimeIngestService, event_type: str, payload: dict[str, Any], where: str
) -> None:
    result = push(service, [event(1, event_type=event_type, payload=payload), event(2)])

    [refusal] = result.rejections
    assert (result.received, result.live, result.rejected) == (2, 1, 1)
    assert (refusal.index, refusal.reason) == (0, "invalid_payload")
    assert where in refusal.message


@pytest.mark.parametrize(
    ("event_type", "payload"),
    [
        ("kinematics", {**POSITION, "speed_mps": 0, "waypoint_index": 0}),
        ("kinematics", {**POSITION, "velocity_mps": None, "speed_mps": None}),
        ("rf_measurement", {"sinr_db": 12}),
        ("rf_measurement", {"rx_power_dbm": -70.0}),
        (
            "rf_measurement",
            {
                "rsrp_dbm": -80.0,
                "rsrq_db": -9.0,
                "interference_dbm": -90.0,
                "noise_dbm": -95.0,
                "center_freq_hz": 3.5e9,
                "serving_cell_id": "cell-1",
                "neighbors": [],
            },
        ),
        ("rf_measurement", {"rsrp_dbm": -80.0, "a_field_the_idl_does_not_define": "kept"}),
        ("rf_measurement", {"rsrp_dbm": -80.0, "noise_dbm": None}),
        (
            "link_topology",
            {
                "action": "link_down",
                "peer_node_id": "rru-2",
                "peer_interface_id": "rf1",
                "reason": "",
            },
        ),
        ("fault_or_jammer", {"action": "node_up"}),
        ("link_topology", {"action": "link_up", "peer_interface_id": None}),
        ("node_status", {"metrics": {"up": True, "note": ""}}),
        (
            "node_status",
            {
                "metrics": {"queue": 1},
                "queue_depth": 0,
                "prb_used": 0,
                "prb_total": 51,
                "throughput_mbps": 0.0,
                "battery_pct": 100,
            },
        ),
    ],
)
def test_a_payload_that_carries_what_its_type_allows_is_taken_in(
    service: RealtimeIngestService, event_type: str, payload: dict[str, Any]
) -> None:
    result = push(service, [event(1, event_type=event_type, payload=payload)])

    assert (result.received, result.live, result.rejected) == (1, 1, 0)


@pytest.mark.parametrize("action", ["handover", "link_up", "link_down"])
def test_each_link_topology_action_is_taken_in(service: RealtimeIngestService, action: str) -> None:
    result = push(service, [event(1, event_type="link_topology", payload={"action": action})])

    assert result.live == 1


@pytest.mark.parametrize(
    "action",
    ["node_down", "node_up", "link_outage", "link_restore", "jammer_on", "jammer_off"],
)
def test_each_fault_or_jammer_action_is_taken_in(
    service: RealtimeIngestService, action: str
) -> None:
    result = push(service, [event(1, event_type="fault_or_jammer", payload={"action": action})])

    assert result.live == 1


# ---------------------------------------------------------------------------
# one bad event does not take the rest of its batch with it
# ---------------------------------------------------------------------------


def test_one_bad_event_does_not_take_the_rest_of_its_batch_with_it(
    service: RealtimeIngestService,
) -> None:
    not_finite = (
        b'{"event_id":"evt-000007","seq":7,"timestamp_utc":"%b","object_id":"dog-01",'
        b'"event_type":"kinematics","payload":{"position_m":[8.25,3.4,NaN]}}' % at().encode()
    )
    events = [
        event(1),  # live
        event(2, timestamp_utc=at(-30_000)),  # stale
        event(3, timestamp_utc=at(5_000)),  # future
        event(4, object_id="stranger"),  # the Binding Map names no such object
        event(5, timestamp_utc="2026-12-25T10:30:00"),  # names no zone
        event(6, payload={}),  # names no position
    ]

    result = service.ingest_ndjson(
        STREAM_ID, ndjson(events) + b"\n" + not_finite + b"\n" + ndjson([event(8)])
    )

    assert (result.received, result.live, result.stale, result.future, result.rejected) == (
        8,
        2,
        1,
        1,
        4,
    )
    assert [(refusal.index, refusal.event_id, refusal.reason) for refusal in result.rejections] == [
        (3, "evt-000004", "unknown_object"),
        (4, "evt-000005", "invalid_timestamp"),
        (5, "evt-000006", "invalid_payload"),
        (6, "evt-000007", "invalid_envelope"),
    ]
    assert [(refusal.object_id, bool(refusal.message)) for refusal in result.rejections] == [
        ("stranger", True),
        ("dog-01", True),
        ("dog-01", True),
        ("dog-01", True),
    ]
    # Every sound event reached the stream, the ones after the bad ones too.
    assert [record.event.seq for record in service.recent_events(STREAM_ID)] == [1, 2, 3, 8]
    assert service.snapshot(STREAM_ID).received == 8


# ---------------------------------------------------------------------------
# events that arrive out of order
# ---------------------------------------------------------------------------


def test_an_event_older_than_what_its_entity_already_reported_is_counted_and_does_not_move_it(
    service: RealtimeIngestService,
) -> None:
    push(service, [event(9, timestamp_utc=at(-100))])

    late = push(
        service, [event(4, timestamp_utc=at(-600), payload={"position_m": [1.0, 1.0, 1.0]})]
    )

    assert (late.received, late.live, late.rejected) == (1, 1, 0)
    [state] = service.snapshot(STREAM_ID).entities
    assert (state.last_seq, state.position_m, state.last_event_timestamp_utc) == (
        9,
        (8.25, 3.4, 0.5),
        at(-100),
    )
    [record] = service.recent_events(STREAM_ID)[1:]
    assert (record.event.seq, record.out_of_order) == (4, True)
    assert service.recent_events(STREAM_ID)[0].out_of_order is False
    assert service.counters(STREAM_ID).out_of_order == 1


def test_an_event_that_repeats_the_newest_report_is_a_late_duplicate_and_not_a_new_report(
    service: RealtimeIngestService,
) -> None:
    push(service, [event(5)])
    again = push(service, [event(5)])

    assert (again.received, again.live) == (1, 1)
    assert service.snapshot(STREAM_ID).received == 2
    assert service.snapshot(STREAM_ID).entities[0].last_seq == 5
    assert service.counters(STREAM_ID).out_of_order == 1


def test_the_report_that_is_newest_in_time_is_the_one_an_entity_holds(
    service: RealtimeIngestService,
) -> None:
    push(service, [event(10, timestamp_utc=at(-200))])
    push(service, [event(11, timestamp_utc=at(-700))])

    [state] = service.snapshot(STREAM_ID).entities
    assert (state.last_seq, state.last_event_timestamp_utc) == (10, at(-200))
    assert service.counters(STREAM_ID).out_of_order == 1


def test_a_late_event_of_an_entity_that_reported_nothing_yet_is_its_first_report(
    service: RealtimeIngestService,
) -> None:
    result = push(service, [event(1, object_id="rru-1", timestamp_utc=at(-30_000))])

    assert (result.stale, result.rejected) == (1, 0)
    [state] = service.snapshot(STREAM_ID).entities
    assert (state.node_id, state.last_seq, state.status) == ("node-rru-1", 1, STALE)
    assert service.counters(STREAM_ID).out_of_order == 0


def test_counters_account_for_every_event_a_stream_took_in(
    service: RealtimeIngestService,
) -> None:
    push(service, [event(3)])
    push(service, [event(4), event(2, object_id="stranger")])

    assert service.counters(STREAM_ID) == RealtimeStreamCounters(
        stream_id=STREAM_ID, received=3, live=2, rejected=1, out_of_order=0
    )
    with pytest.raises(ResourceNotFoundError):
        service.counters("nowhere")


# ---------------------------------------------------------------------------
# what a stream keeps: its newest events and the reasons it refused others
# ---------------------------------------------------------------------------


def test_recent_events_hold_the_newest_events_of_a_stream_up_to_a_bound(
    service: RealtimeIngestService,
) -> None:
    push(service, [event(1), event(2)])
    push(service, [event(3), event(4), event(5)])

    newest_three = service.recent_events(STREAM_ID, limit=3)
    assert [record.event.seq for record in newest_three] == [3, 4, 5]
    assert [record.index for record in newest_three] == [0, 1, 2]
    assert newest_three[0].stream_id == STREAM_ID
    assert newest_three[0].node_id == "node-dog-01"
    assert newest_three[0].status is LIVE
    assert newest_three[0].ingested_at_utc == NOW_TEXT
    assert newest_three[0].event_time_utc == at()
    assert [record.event.seq for record in service.recent_events(STREAM_ID)] == [1, 2, 3, 4, 5]

    with pytest.raises(ValueError):
        service.recent_events(STREAM_ID, limit=0)


def test_a_stream_keeps_only_a_bounded_number_of_recent_events(
    realtime_store: RealtimeStore,
) -> None:
    configure(realtime_store)
    bounded = RealtimeIngestService(realtime_store, clock=lambda: NOW, recent_capacity=3)
    try:
        push(bounded, [event(number) for number in range(1, 6)])
    finally:
        bounded.close()

    assert [record.event.seq for record in bounded.recent_events(STREAM_ID, limit=10)] == [3, 4, 5]


def test_the_reasons_a_stream_refused_events_for_are_kept_for_the_panel_to_show(
    service: RealtimeIngestService,
) -> None:
    push(service, [event(1, object_id="stranger"), event(2, timestamp_utc="nope")])

    kept = service.recent_rejections(STREAM_ID)
    assert [(refusal.index, refusal.reason) for refusal in kept] == [
        (0, "unknown_object"),
        (1, "invalid_timestamp"),
    ]
    assert service.recent_rejections(STREAM_ID, limit=1) == kept[1:]


def test_events_pushed_as_a_replay_say_so_and_a_stream_says_where_its_events_come_from(
    realtime_store: RealtimeStore, service: RealtimeIngestService
) -> None:
    configure(realtime_store, "replayed", source_kind=RealtimeSourceKind.REPLAY)

    push(
        service,
        [event(1, timestamp_utc="2026-01-01T00:00:00Z")],
        stream_id="replayed",
        now_utc=datetime(2026, 1, 1, tzinfo=UTC),
        source_kind=RealtimeSourceKind.REPLAY,
    )

    [record] = service.recent_events("replayed")
    assert record.source_kind.value == "replay"
    assert service.snapshot("replayed").source_kind.value == "replay"


def test_two_streams_keep_their_events_and_entities_apart(
    realtime_store: RealtimeStore, service: RealtimeIngestService
) -> None:
    configure(realtime_store, "other")

    push(service, [event(1)])
    push(service, [event(2, object_id="rru-1")], stream_id="other")

    assert [state.node_id for state in service.snapshot(STREAM_ID).entities] == ["node-dog-01"]
    assert [state.node_id for state in service.snapshot("other").entities] == ["node-rru-1"]
    assert [record.event.seq for record in service.recent_events(STREAM_ID)] == [1]
    assert [record.event.seq for record in service.recent_events("other")] == [2]
    assert service.counters(STREAM_ID).received == 1
    assert service.counters("other").received == 1


# ---------------------------------------------------------------------------
# streams that take no events in
# ---------------------------------------------------------------------------


def test_events_for_a_stream_that_is_not_configured_are_not_taken_in(
    service: RealtimeIngestService,
) -> None:
    with pytest.raises(ResourceNotFoundError) as excinfo:
        push(service, [event(1)], stream_id="nowhere")

    assert excinfo.value.details["stream_id"] == "nowhere"
    with pytest.raises(ResourceNotFoundError):
        service.snapshot("nowhere")
    with pytest.raises(ResourceNotFoundError):
        service.recent_events("nowhere")


def test_a_disabled_stream_takes_no_events_in(
    realtime_store: RealtimeStore, service: RealtimeIngestService
) -> None:
    configure(realtime_store, "off", enabled=False)

    with pytest.raises(SemanticValidationError) as excinfo:
        push(service, [event(1)], stream_id="off")

    assert excinfo.value.details["reason"] == "stream_disabled"
    snapshot = service.snapshot("off")
    assert (snapshot.enabled, snapshot.received, snapshot.entities) == (False, 0, ())


def test_a_batch_that_names_another_stream_is_refused(service: RealtimeIngestService) -> None:
    elsewhere = batch_of([event(1)], stream_id="elsewhere")

    with pytest.raises(SchemaValidationError) as excinfo:
        service.ingest_batch(STREAM_ID, elsewhere)

    assert excinfo.value.details["stream_id"] == "elsewhere"
    assert service.snapshot(STREAM_ID).received == 0


def test_a_clock_that_names_no_zone_is_refused(service: RealtimeIngestService) -> None:
    with pytest.raises(SchemaValidationError):
        push(service, [event(1)], now_utc=NOW.replace(tzinfo=None))

    with pytest.raises(SchemaValidationError):
        service.snapshot(STREAM_ID, now_utc=NOW.replace(tzinfo=None))


def test_a_batch_constructed_past_the_limit_is_refused_before_any_event_is_read(
    service: RealtimeIngestService,
) -> None:
    events = tuple(RealtimeEvent.model_validate(event(number)) for number in range(5_001))
    oversized = batch_of([]).model_construct(stream_id=STREAM_ID, events=events)

    with pytest.raises(SchemaValidationError):
        service.ingest_batch(STREAM_ID, oversized)

    assert service.snapshot(STREAM_ID).received == 0


def test_batches_pushed_at_the_same_time_are_all_accounted_for(
    realtime_store: RealtimeStore, service: RealtimeIngestService
) -> None:
    configure(realtime_store, "fleet", binding_map=BindingMap())

    def burst(thread: int) -> int:
        batch = batch_of(
            [
                event(thread * 100 + number, object_id=f"drone-{thread}-{number}")
                for number in range(50)
            ],
            stream_id="fleet",
        )
        return service.ingest_batch("fleet", batch).received

    with ThreadPoolExecutor(max_workers=8) as pool:
        received = list(pool.map(burst, range(8)))

    assert received == [50] * 8
    snapshot = service.snapshot("fleet")
    assert (snapshot.received, snapshot.live, snapshot.rejected) == (400, 400, 0)
    assert len(snapshot.entities) == 400
    assert len(service.recent_events("fleet", limit=5_000)) == 400


# ---------------------------------------------------------------------------
# numbers too large to be numbers, and a boolean where a number should be
# ---------------------------------------------------------------------------

#: An integer that Python holds exactly and that a float64 cannot hold at all.
HUGE = 10**400

TOO_LARGE: list[tuple[str, dict[str, Any], str]] = [
    ("kinematics", {"position_m": [HUGE, 0, 0]}, "position_m"),
    ("kinematics", {"position_m": [0, 0, -HUGE]}, "position_m"),
    ("kinematics", {**POSITION, "velocity_mps": [1.0, HUGE, 0.0]}, "velocity_mps"),
    ("kinematics", {**POSITION, "attitude_deg": [HUGE, 0, 0]}, "attitude_deg"),
    ("kinematics", {**POSITION, "speed_mps": HUGE}, "speed_mps"),
    ("kinematics", {**POSITION, "waypoint_index": HUGE}, "waypoint_index"),
    ("rf_measurement", {"rsrp_dbm": HUGE}, "rsrp_dbm"),
    ("rf_measurement", {"sinr_db": HUGE}, "sinr_db"),
    ("rf_measurement", {"rx_power_dbm": HUGE}, "rx_power_dbm"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "rsrq_db": HUGE}, "rsrq_db"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "interference_dbm": HUGE}, "interference_dbm"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "noise_dbm": HUGE}, "noise_dbm"),
    ("rf_measurement", {"rsrp_dbm": -80.0, "center_freq_hz": HUGE}, "center_freq_hz"),
    (
        "rf_measurement",
        {"rsrp_dbm": HUGE, "neighbors": [{"cell_id": "c", "rsrp_dbm": -91}]},
        "rsrp_dbm",
    ),
    (
        "rf_measurement",
        {"rsrp_dbm": -80, "neighbors": [{"cell_id": "c", "rsrp_dbm": HUGE}]},
        "rsrp_dbm",
    ),
    ("fault_or_jammer", {"action": "jammer_on", "tx_power_dbm": HUGE}, "tx_power_dbm"),
    ("fault_or_jammer", {"action": "jammer_on", "center_freq_hz": HUGE}, "center_freq_hz"),
    ("fault_or_jammer", {"action": "jammer_on", "bandwidth_hz": HUGE}, "bandwidth_hz"),
    ("node_status", {"metrics": {"cpu_pct": HUGE}}, "cpu_pct"),
    ("node_status", {"metrics": {"up": True}, "queue_depth": HUGE}, "queue_depth"),
    ("node_status", {"metrics": {"up": True}, "prb_used": HUGE}, "prb_used"),
    ("node_status", {"metrics": {"up": True}, "prb_total": HUGE}, "prb_total"),
    ("node_status", {"metrics": {"up": True}, "throughput_mbps": HUGE}, "throughput_mbps"),
    ("node_status", {"metrics": {"up": True}, "battery_pct": HUGE}, "battery_pct"),
]


@pytest.mark.parametrize(
    ("event_type", "payload", "where"),
    TOO_LARGE,
    ids=[f"{index:02d}_{where}" for index, (_, _, where) in enumerate(TOO_LARGE)],
)
def test_an_integer_too_large_to_be_a_number_in_a_numeric_field_refuses_its_event_alone(
    service: RealtimeIngestService, event_type: str, payload: dict[str, Any], where: str
) -> None:
    """Python holds an integer of any size. One too large to be a float64 must not crash the
    batch: its event alone is refused, and the events around it are taken in."""
    result = push(service, [event(1), event(2, event_type=event_type, payload=payload), event(3)])

    assert (result.received, result.live, result.rejected) == (3, 2, 1)
    [refusal] = result.rejections
    assert (refusal.index, refusal.reason) == (1, "invalid_payload")
    assert where in refusal.message
    assert [record.event.seq for record in service.recent_events(STREAM_ID)] == [1, 3]
    assert service.snapshot(STREAM_ID).entities[0].last_seq == 3


def test_an_integer_too_large_to_be_a_number_refuses_its_event_alone_in_a_json_batch(
    service: RealtimeIngestService,
) -> None:
    events = [event(1), event(2, payload={"position_m": [HUGE, 0, 0]}), event(3)]

    result = service.ingest_ndjson(STREAM_ID, json.dumps({"events": events}).encode())

    assert (result.received, result.live, result.rejected) == (3, 2, 1)
    assert result.rejections[0].reason == "invalid_payload"


def test_numbers_at_the_edge_of_what_a_float_holds_are_still_taken_in(
    service: RealtimeIngestService,
) -> None:
    largest = 1.7976931348623157e308

    result = push(
        service,
        [event(1, payload={"position_m": [2**53, -(2**53), largest], "speed_mps": 0})],
    )

    assert (result.received, result.live, result.rejected) == (1, 1, 0)
    [state] = service.snapshot(STREAM_ID).entities
    assert state.position_m == (float(2**53), float(-(2**53)), largest)


@pytest.mark.parametrize("shape", ["ndjson", "json_batch"])
def test_a_boolean_where_the_sequence_number_should_be_is_refused(
    service: RealtimeIngestService, shape: str
) -> None:
    """Read leniently, ``"seq": true`` would become the sequence number 1."""
    events = [event(1), {**event(2), "seq": True}, event(3)]
    body = ndjson(events) if shape == "ndjson" else json.dumps({"events": events}).encode("utf-8")

    result = service.ingest_ndjson(STREAM_ID, body)

    assert (result.received, result.live, result.rejected) == (3, 2, 1)
    [refusal] = result.rejections
    assert (refusal.index, refusal.reason) == (1, "invalid_envelope")
    assert "seq" in refusal.message and "boolean" in refusal.message
    assert [record.event.seq for record in service.recent_events(STREAM_ID)] == [1, 3]
