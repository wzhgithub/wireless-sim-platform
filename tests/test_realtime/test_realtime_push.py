"""What a pushed body may look like, and how large a push may be."""

from __future__ import annotations

import json

import pytest

from wsim.contracts import RealtimeSourceKind, SchemaValidationError
from wsim.realtime import MAX_INGEST_BYTES, RealtimeIngestService

from .conftest import STREAM_ID, event, ndjson

BATCH = {
    "schema_version": "1.0",
    "stream_id": STREAM_ID,
    "source_kind": "live_field",
    "events": [event(1), event(2)],
}


def pushed(document: object) -> bytes:
    return json.dumps(document).encode("utf-8")


# ---------------------------------------------------------------------------
# the shapes a push may have
# ---------------------------------------------------------------------------


def test_a_json_batch_object_is_taken_in_with_its_own_envelope(
    service: RealtimeIngestService,
) -> None:
    result = service.ingest_ndjson(STREAM_ID, pushed(BATCH))

    assert (result.received, result.live, result.rejected) == (2, 2, 0)
    assert [record.source_kind for record in service.recent_events(STREAM_ID)] == [
        RealtimeSourceKind.LIVE_FIELD
    ] * 2


def test_a_json_batch_says_where_its_events_come_from(service: RealtimeIngestService) -> None:
    replayed = service.ingest_ndjson(STREAM_ID, pushed({**BATCH, "source_kind": "replay"}))

    assert replayed.live == 2
    assert {record.source_kind for record in service.recent_events(STREAM_ID)} == {
        RealtimeSourceKind.REPLAY
    }


def test_a_json_batch_that_names_no_source_kind_is_taken_in_as_the_one_the_pusher_named(
    service: RealtimeIngestService,
) -> None:
    quiet = {name: value for name, value in BATCH.items() if name != "source_kind"}

    result = service.ingest_ndjson(STREAM_ID, pushed(quiet), source_kind=RealtimeSourceKind.REPLAY)

    assert result.live == 2
    assert {record.source_kind for record in service.recent_events(STREAM_ID)} == {
        RealtimeSourceKind.REPLAY
    }


def test_a_json_batch_may_leave_out_its_version_and_its_stream(
    service: RealtimeIngestService,
) -> None:
    result = service.ingest_ndjson(STREAM_ID, pushed({"events": [event(1)]}))

    assert (result.received, result.live) == (1, 1)


def test_a_bare_array_of_events_is_taken_in_as_a_batch(service: RealtimeIngestService) -> None:
    result = service.ingest_ndjson(STREAM_ID, pushed([event(1), event(2)]))

    assert (result.received, result.live) == (2, 2)
    assert [record.index for record in service.recent_events(STREAM_ID)] == [0, 1]


def test_a_single_event_on_its_own_is_taken_in_as_a_batch_of_one(
    service: RealtimeIngestService,
) -> None:
    result = service.ingest_ndjson(STREAM_ID, pushed(event(1)))

    assert (result.received, result.live) == (1, 1)


def test_the_same_events_taken_in_as_ndjson_and_as_a_json_batch_are_taken_in_alike(
    service: RealtimeIngestService,
) -> None:
    events = [event(number, object_id="rru-1") for number in range(1, 4)]
    first = service.ingest_ndjson(STREAM_ID, pushed({"events": events}))
    service.snapshot(STREAM_ID)

    second = service.ingest_ndjson(STREAM_ID, ndjson(events))

    assert (first.received, first.live, first.rejected) == (second.received, second.live, 0)
    assert [record.event for record in service.recent_events(STREAM_ID)][3:] == [
        record.event for record in service.recent_events(STREAM_ID)[:3]
    ]


def test_ndjson_tolerates_blank_lines_carriage_returns_and_a_final_newline(
    service: RealtimeIngestService,
) -> None:
    body = b"\n" + pushed(event(1)) + b"\r\n\n   \n" + pushed(event(2)) + b"\r\n"

    result = service.ingest_ndjson(STREAM_ID, body)

    assert (result.received, result.live, result.rejected) == (2, 2, 0)
    assert [record.index for record in service.recent_events(STREAM_ID)] == [0, 1]


def test_a_body_that_starts_with_a_byte_order_mark_is_read_like_any_other(
    service: RealtimeIngestService,
) -> None:
    result = service.ingest_ndjson(STREAM_ID, b"\xef\xbb\xbf" + pushed(BATCH))

    assert (result.received, result.live) == (2, 2)


@pytest.mark.parametrize("body", [b"", b"\n", b"  \n \n"], ids=["empty", "a_newline", "blanks"])
def test_an_empty_body_takes_nothing_in(service: RealtimeIngestService, body: bytes) -> None:
    result = service.ingest_ndjson(STREAM_ID, body)

    assert (result.received, result.live, result.rejected) == (0, 0, 0)
    assert service.snapshot(STREAM_ID).received == 0


@pytest.mark.parametrize(
    "value", [b"42", b'"a string"', b"null", b"true"], ids=["a_number", "text", "null", "a_boolean"]
)
def test_a_body_holding_one_json_value_that_is_no_event_is_one_refused_event(
    service: RealtimeIngestService, value: bytes
) -> None:
    result = service.ingest_ndjson(STREAM_ID, value)

    assert (result.received, result.rejected) == (1, 1)
    assert result.rejections[0].reason == "invalid_envelope"


# ---------------------------------------------------------------------------
# a body that is broken
# ---------------------------------------------------------------------------


def test_a_truncated_line_is_refused_on_its_own_and_the_lines_around_it_are_taken_in(
    service: RealtimeIngestService,
) -> None:
    whole = pushed(event(2))

    result = service.ingest_ndjson(
        STREAM_ID,
        ndjson([event(1)]) + b"\n" + whole[: len(whole) // 2] + b"\n" + ndjson([event(3)]),
    )

    assert (result.received, result.live, result.rejected) == (3, 2, 1)
    [refusal] = result.rejections
    assert (refusal.index, refusal.reason, refusal.event_id) == (1, "invalid_envelope", "")
    assert "not JSON" in refusal.message
    assert [record.event.seq for record in service.recent_events(STREAM_ID)] == [1, 3]


def test_an_event_that_is_not_an_object_inside_a_batch_is_refused_on_its_own(
    service: RealtimeIngestService,
) -> None:
    result = service.ingest_ndjson(STREAM_ID, pushed({"events": [1, event(2), None]}))

    assert (result.received, result.live, result.rejected) == (3, 1, 2)
    assert [refusal.index for refusal in result.rejections] == [0, 2]


@pytest.mark.parametrize(
    ("envelope", "where"),
    [
        ({"schema_version": "2.0", "events": [event(1)]}, "schema_version"),
        ({"schema_version": 1, "events": []}, "schema_version"),
        ({"stream_id": "elsewhere", "events": [event(1)]}, "stream_id"),
        ({"source_kind": "simulation", "events": [event(1)]}, "source_kind"),
        ({"events": "not a list"}, "events"),
        ({"events": {"0": event(1)}}, "events"),
        ({"events": [], "extra": 1}, "extra"),
    ],
    ids=[
        "another_version_of_the_idl",
        "a_version_that_is_not_text",
        "another_stream",
        "a_source_that_is_neither_live_nor_a_replay",
        "events_that_are_not_an_array",
        "an_object_where_the_events_should_be",
        "a_field_the_envelope_does_not_declare",
    ],
)
def test_a_batch_envelope_that_breaks_the_idl_is_refused_as_a_whole(
    service: RealtimeIngestService, envelope: dict[str, object], where: str
) -> None:
    with pytest.raises(SchemaValidationError) as excinfo:
        service.ingest_ndjson(STREAM_ID, pushed(envelope))

    assert excinfo.value.http_status == 400
    assert where in excinfo.value.message
    assert service.snapshot(STREAM_ID).received == 0


def test_a_body_that_is_not_utf_8_text_is_refused(service: RealtimeIngestService) -> None:
    with pytest.raises(SchemaValidationError) as excinfo:
        service.ingest_ndjson(STREAM_ID, b"\xff\xfe" + ndjson([event(1)]))

    assert excinfo.value.http_status == 400
    assert excinfo.value.details["reason"] == "not_utf8_text"
    assert service.snapshot(STREAM_ID).received == 0


# ---------------------------------------------------------------------------
# how large a push may be
# ---------------------------------------------------------------------------


def test_a_push_at_the_byte_limit_is_taken_in_and_one_byte_more_is_refused_whole(
    service: RealtimeIngestService,
) -> None:
    document = pushed({"events": [event(1)]})
    at_the_limit = document + b" " * (MAX_INGEST_BYTES - len(document))

    taken = service.ingest_ndjson(STREAM_ID, at_the_limit)

    assert len(at_the_limit) == MAX_INGEST_BYTES == 8 * 1024 * 1024
    assert (taken.received, taken.live) == (1, 1)
    with pytest.raises(SchemaValidationError) as excinfo:
        service.ingest_ndjson(STREAM_ID, at_the_limit + b" ")

    assert excinfo.value.http_status == 400
    assert excinfo.value.details["limit_bytes"] == MAX_INGEST_BYTES
    assert excinfo.value.details["size_bytes"] == MAX_INGEST_BYTES + 1
    assert service.snapshot(STREAM_ID).received == 1


def test_a_push_past_the_byte_limit_is_refused_before_it_is_read(
    service: RealtimeIngestService,
) -> None:
    with pytest.raises(SchemaValidationError):
        service.ingest_ndjson(STREAM_ID, b" " * (MAX_INGEST_BYTES + 1))

    with pytest.raises(SchemaValidationError):
        service.ingest_ndjson(STREAM_ID, ndjson([event(number) for number in range(9_000)]))

    assert service.snapshot(STREAM_ID).received == 0


def test_five_thousand_events_are_taken_in_and_one_more_is_refused_whole(
    service: RealtimeIngestService,
) -> None:
    five_thousand = [event(number) for number in range(5_000)]

    taken = service.ingest_ndjson(STREAM_ID, ndjson(five_thousand))

    assert (taken.received, taken.live, taken.rejected) == (5_000, 5_000, 0)
    assert len(service.snapshot(STREAM_ID).entities) == 1
    with pytest.raises(SchemaValidationError) as excinfo:
        service.ingest_ndjson(STREAM_ID, ndjson([*five_thousand, event(5_000)]))

    assert excinfo.value.http_status == 400
    assert excinfo.value.details["limit_events"] == 5_000
    assert service.snapshot(STREAM_ID).received == 5_000


@pytest.mark.parametrize("shape", ["batch", "array"])
def test_one_event_past_the_count_limit_is_refused_whole_in_every_shape(
    service: RealtimeIngestService, shape: str
) -> None:
    too_many = [event(number) for number in range(5_001)]
    document: object = {"events": too_many} if shape == "batch" else too_many

    with pytest.raises(SchemaValidationError) as excinfo:
        service.ingest_ndjson(STREAM_ID, pushed(document))

    assert excinfo.value.details["reason"] == "too_many_events"
    assert service.snapshot(STREAM_ID).received == 0
