"""The realtime streams and pollers of the authoritative store: who may read them, and what is
never said about them."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest

from wsim.contracts import (
    BindingMap,
    ForbiddenError,
    RealtimePollerConfig,
    RealtimeStreamConfig,
    ResourceNotFoundError,
    SchemaValidationError,
    WsimError,
)
from wsim.realtime import RealtimeStore, StoredRealtimePoller
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

from .conftest import LAB_BINDING, STREAM_ID

#: What a poller's authorization header holds. It must never be said outside the poller itself.
SECRET = "Bearer s3cr3t-token-9f2a"
TOKEN = "tok-7"
HEADERS = {"Authorization": SECRET, "X-Site-Token": TOKEN}
COLLECTOR = "https://collector.example/events"
OTHER_COLLECTOR = "https://other-collector.example/events"


def stream(stream_id: str = STREAM_ID, **fields: Any) -> RealtimeStreamConfig:
    return RealtimeStreamConfig(stream_id=stream_id, **fields)


def poller(**changes: Any) -> RealtimePollerConfig:
    fields: dict[str, Any] = {
        "poller_id": "lab-poller",
        "stream_id": STREAM_ID,
        "url": COLLECTOR,
        "poll_interval_ms": 250.0,
        "timeout_ms": 1500,
        "headers": dict(HEADERS),
    }
    return RealtimePollerConfig(**{**fields, **changes})


# Three accounts: two ordinary Users and an Administrator.
@pytest.fixture
def alice(authority: SqliteArtifactStore) -> UserRecord:
    authority.create_user("alice", "x" * 64, is_admin=False)
    made = authority.get_user_by_username("alice")
    assert made is not None
    return made


@pytest.fixture
def bob(authority: SqliteArtifactStore) -> UserRecord:
    authority.create_user("bob", "x" * 64, is_admin=False)
    made = authority.get_user_by_username("bob")
    assert made is not None
    return made


@pytest.fixture
def root(authority: SqliteArtifactStore) -> UserRecord:
    authority.create_user("root", "x" * 64, is_admin=True)
    made = authority.get_user_by_username("root")
    assert made is not None
    return made


@pytest.fixture
def lab(realtime_store: RealtimeStore) -> None:
    realtime_store.save_stream(stream())


def what_is_said(refused: BaseException) -> str:
    return repr(refused) + str(getattr(refused, "details", None))


# ---------------------------------------------------------------------------
# streams
# ---------------------------------------------------------------------------


def test_a_stream_is_kept_and_read_back_as_it_was_stored(realtime_store: RealtimeStore) -> None:
    config = stream(
        name="Laboratory",
        binding_map=LAB_BINDING,
        stale_after_ms=2_500.0,
        future_tolerance_ms=250.0,
    )

    stored = realtime_store.save_stream(config)

    assert stored.config == config
    assert stored.owner_user_id is None
    assert stored.created_at == stored.updated_at
    assert datetime.fromisoformat(stored.created_at).tzinfo is not None
    assert realtime_store.stream_config(STREAM_ID) == config


def test_a_disabled_stream_is_kept_disabled(realtime_store: RealtimeStore) -> None:
    realtime_store.save_stream(stream(enabled=False, source_kind="replay"))

    stored = realtime_store.stream_config(STREAM_ID)

    assert (stored.enabled, stored.source_kind.value) == (False, "replay")


def test_a_stream_survives_the_store_being_closed_and_opened_again(
    authority: SqliteArtifactStore,
    realtime_store: RealtimeStore,
    alice: UserRecord,
    root: UserRecord,
) -> None:
    realtime_store.save_stream(stream(name="Laboratory"), viewer=alice)
    realtime_store.close()

    reopened = RealtimeStore(authority)
    try:
        stored = reopened.get_stream(STREAM_ID, viewer=root)
    finally:
        reopened.close()

    assert stored.config == stream(name="Laboratory")
    assert stored.owner_user_id == alice.user_id


def test_the_realtime_store_writes_to_its_two_tables_and_to_no_other(
    authority: SqliteArtifactStore, realtime_store: RealtimeStore, root: UserRecord
) -> None:
    def rows_of_every_table() -> dict[str, int]:
        with sqlite3.connect(authority.db_path) as conn:
            names = [
                name
                for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                if name != "sqlite_sequence"
            ]
            return {
                name: conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in names
            }

    before = rows_of_every_table()

    realtime_store.save_stream(stream())
    realtime_store.save_poller(poller(), viewer=root)

    after = rows_of_every_table()
    assert set(after) == set(before)
    assert {name for name in before if before[name] != after[name]} == {
        "realtime_streams",
        "realtime_pollers",
    }

    realtime_store.delete_poller("lab-poller", viewer=root)
    realtime_store.save_poller(poller(), viewer=root)

    assert rows_of_every_table() == after
    # Nothing was registered in the authoritative store's own records.
    assert authority.list_assets() == []


def test_a_stream_whose_binding_map_names_a_time_origin_that_is_no_timestamp_is_refused(
    realtime_store: RealtimeStore,
) -> None:
    origin = BindingMap(raw_time_origin_iso="the start of the walk")

    with pytest.raises(SchemaValidationError) as excinfo:
        realtime_store.save_stream(stream(binding_map=origin))

    assert excinfo.value.details["field"] == "raw_time_origin_iso"
    with pytest.raises(ResourceNotFoundError):
        realtime_store.stream_config(STREAM_ID)


def test_a_store_is_not_opened_on_a_database_that_lacks_the_realtime_tables(tmp_path: Path) -> None:
    bare = tmp_path / "bare.sqlite3"
    bare.touch()

    class NeverApplied:
        """Stands for a store that never applied the frozen schema."""

        db_path = bare

    with pytest.raises(WsimError) as excinfo:
        RealtimeStore(cast("SqliteArtifactStore", NeverApplied()))

    assert excinfo.value.details["missing_tables"] == ["realtime_streams", "realtime_pollers"]


# ---------------------------------------------------------------------------
# who may read a stream
# ---------------------------------------------------------------------------


def test_a_user_reads_their_own_streams_and_an_administrator_reads_every_stream(
    realtime_store: RealtimeStore, alice: UserRecord, bob: UserRecord, root: UserRecord
) -> None:
    realtime_store.save_stream(stream("lab"), viewer=alice)
    realtime_store.save_stream(stream("line"), viewer=bob)
    realtime_store.save_stream(stream("platform"))

    def ids(viewer: UserRecord) -> list[str]:
        return [one.config.stream_id for one in realtime_store.list_streams(viewer=viewer)]

    assert ids(alice) == ["lab"]
    assert ids(bob) == ["line"]
    assert ids(root) == ["lab", "line", "platform"]


def test_another_users_stream_is_not_found_to_a_user_exactly_as_an_unknown_one_is(
    realtime_store: RealtimeStore, alice: UserRecord, bob: UserRecord
) -> None:
    realtime_store.save_stream(stream("lab"), viewer=alice)

    refusals = []
    for stream_id in ("lab", "nowhere"):
        with pytest.raises(ResourceNotFoundError) as excinfo:
            realtime_store.get_stream(stream_id, viewer=bob)
        refusals.append(excinfo.value)

    assert [refusal.details for refusal in refusals] == [
        {"stream_id": "lab"},
        {"stream_id": "nowhere"},
    ]
    assert [refusal.error_code for refusal in refusals] == ["RESOURCE_NOT_FOUND"] * 2
    assert [refusal.http_status for refusal in refusals] == [404, 404]


def test_a_stream_with_no_owner_belongs_to_the_administrators(
    realtime_store: RealtimeStore, alice: UserRecord, root: UserRecord
) -> None:
    realtime_store.save_stream(stream("platform"))

    with pytest.raises(ResourceNotFoundError):
        realtime_store.get_stream("platform", viewer=alice)
    assert realtime_store.get_stream("platform", viewer=root).config.stream_id == "platform"


def test_a_user_writes_their_own_stream_again_and_may_not_write_anyone_elses(
    realtime_store: RealtimeStore, alice: UserRecord, bob: UserRecord
) -> None:
    first = realtime_store.save_stream(stream(name="first"), viewer=alice)

    rewritten = realtime_store.save_stream(stream(name="again"), viewer=alice)

    assert rewritten.config.name == "again"
    assert rewritten.owner_user_id == alice.user_id
    assert rewritten.created_at == first.created_at
    with pytest.raises(ResourceNotFoundError):
        realtime_store.save_stream(stream(), viewer=bob)
    assert realtime_store.get_stream(STREAM_ID, viewer=alice).config.name == "again"


def test_writing_a_stream_again_does_not_hand_it_to_somebody_else(
    realtime_store: RealtimeStore, alice: UserRecord, root: UserRecord
) -> None:
    realtime_store.save_stream(stream(), viewer=alice)
    realtime_store.save_stream(stream("platform"))

    realtime_store.save_stream(stream(name="by the administrator"), viewer=root)
    realtime_store.save_stream(stream("platform", name="again"), viewer=root)

    assert realtime_store.get_stream(STREAM_ID, viewer=root).owner_user_id == alice.user_id
    assert realtime_store.get_stream("platform", viewer=root).owner_user_id is None


def test_reading_a_stream_needs_who_is_asking(realtime_store: RealtimeStore) -> None:
    realtime_store.save_stream(stream())

    with pytest.raises(TypeError):
        realtime_store.get_stream(STREAM_ID)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        realtime_store.list_streams()  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# pollers
# ---------------------------------------------------------------------------


def test_a_poller_is_stored_for_its_stream_and_shown_by_its_headers_names(
    realtime_store: RealtimeStore, root: UserRecord, lab: None
) -> None:
    stored = realtime_store.save_poller(poller(), viewer=root)

    assert stored == StoredRealtimePoller(
        poller_id="lab-poller",
        stream_id=STREAM_ID,
        url=COLLECTOR,
        poll_interval_ms=250.0,
        timeout_ms=1500,
        header_names=("Authorization", "X-Site-Token"),
        enabled=True,
        created_by_user_id=root.user_id,
        created_at=stored.created_at,
        updated_at=stored.updated_at,
    )
    assert realtime_store.get_poller("lab-poller", viewer=root) == stored
    assert realtime_store.list_pollers(viewer=root) == [stored]
    assert realtime_store.list_pollers(viewer=root, stream_id=STREAM_ID) == [stored]
    assert realtime_store.list_pollers(viewer=root, stream_id="another") == []


def test_only_an_administrator_may_store_a_poller(
    realtime_store: RealtimeStore, alice: UserRecord, root: UserRecord, lab: None
) -> None:
    with pytest.raises(ForbiddenError) as excinfo:
        realtime_store.save_poller(poller(), viewer=alice)

    assert (excinfo.value.error_code, excinfo.value.http_status) == ("FORBIDDEN", 403)
    assert excinfo.value.details["poller_id"] == "lab-poller"
    with pytest.raises(ResourceNotFoundError):
        realtime_store.get_poller("lab-poller", viewer=root)


def test_a_poller_is_read_by_an_administrator_and_by_whoever_stored_it(
    realtime_store: RealtimeStore, alice: UserRecord, bob: UserRecord, root: UserRecord, lab: None
) -> None:
    realtime_store.save_poller(poller(), viewer=root)
    realtime_store.save_poller(poller(poller_id="platform-poller"))

    assert realtime_store.get_poller("lab-poller", viewer=root).poller_id == "lab-poller"
    assert realtime_store.get_poller("platform-poller", viewer=root).poller_id == "platform-poller"
    assert [one.poller_id for one in realtime_store.list_pollers(viewer=root)] == [
        "lab-poller",
        "platform-poller",
    ]
    for poller_id in ("lab-poller", "platform-poller"):
        with pytest.raises(ResourceNotFoundError):
            realtime_store.get_poller(poller_id, viewer=bob)
        with pytest.raises(ResourceNotFoundError):
            realtime_store.get_poller(poller_id, viewer=alice)


def test_a_poller_for_a_stream_that_is_not_configured_is_refused(
    realtime_store: RealtimeStore, root: UserRecord
) -> None:
    with pytest.raises(ResourceNotFoundError) as excinfo:
        realtime_store.save_poller(poller(stream_id="nowhere"), viewer=root)

    assert excinfo.value.details == {"stream_id": "nowhere"}


def test_a_poller_written_again_for_a_stream_that_is_not_configured_is_refused(
    realtime_store: RealtimeStore, root: UserRecord, lab: None
) -> None:
    realtime_store.save_poller(poller(), viewer=root)

    with pytest.raises(ResourceNotFoundError) as excinfo:
        realtime_store.save_poller(poller(stream_id="nowhere"), viewer=root)

    assert excinfo.value.details == {"stream_id": "nowhere"}
    # The poller is as it was, still fetching for the stream that is configured.
    assert realtime_store.poller_config("lab-poller").stream_id == STREAM_ID


def test_writing_a_poller_again_changes_where_and_how_often_it_fetches(
    realtime_store: RealtimeStore, root: UserRecord, lab: None
) -> None:
    first = realtime_store.save_poller(poller(), viewer=root)

    rewritten = realtime_store.save_poller(
        poller(url=OTHER_COLLECTOR, poll_interval_ms=5_000.0, headers={}), viewer=root
    )

    assert (rewritten.url, rewritten.poll_interval_ms, rewritten.header_names) == (
        OTHER_COLLECTOR,
        5_000.0,
        (),
    )
    assert (rewritten.created_at, rewritten.created_by_user_id) == (
        first.created_at,
        root.user_id,
    )
    assert realtime_store.poller_config("lab-poller").headers == {}


def test_another_users_poller_may_not_be_written_again(
    realtime_store: RealtimeStore, alice: UserRecord, root: UserRecord, lab: None
) -> None:
    realtime_store.save_poller(poller(poller_id="theirs"), viewer=root)

    # A User who is not an Administrator may not store a poller at all, and an Administrator
    # who did not store this one may read it but does not own it.
    with pytest.raises(ForbiddenError):
        realtime_store.save_poller(poller(poller_id="theirs"), viewer=alice)
    assert realtime_store.get_poller("theirs", viewer=root).poll_interval_ms == 250.0


def test_a_disabled_poller_is_kept_and_left_out_of_the_ones_to_run(
    realtime_store: RealtimeStore, root: UserRecord, lab: None
) -> None:
    realtime_store.save_poller(poller(), viewer=root)
    realtime_store.save_poller(poller(poller_id="off", enabled=False), viewer=root)

    assert realtime_store.poller_ids() == ("lab-poller",)
    assert realtime_store.poller_ids(enabled_only=False) == ("lab-poller", "off")
    assert realtime_store.get_poller("off", viewer=root).enabled is False
    assert realtime_store.poller_config("off").enabled is False


def test_a_poller_is_removed_by_an_administrator_and_by_whoever_stored_it(
    realtime_store: RealtimeStore, bob: UserRecord, root: UserRecord, lab: None
) -> None:
    realtime_store.save_poller(poller(), viewer=root)

    with pytest.raises(ResourceNotFoundError):
        realtime_store.delete_poller("lab-poller", viewer=bob)
    realtime_store.delete_poller("lab-poller", viewer=root)

    with pytest.raises(ResourceNotFoundError):
        realtime_store.get_poller("lab-poller", viewer=root)
    with pytest.raises(ResourceNotFoundError):
        realtime_store.delete_poller("lab-poller", viewer=root)
    with pytest.raises(ResourceNotFoundError):
        realtime_store.poller_config("lab-poller")
    assert realtime_store.poller_ids() == ()
    # The stream the poller fetched for is still configured.
    assert realtime_store.get_stream(STREAM_ID, viewer=root).config.stream_id == STREAM_ID


def test_an_unknown_poller_has_no_configuration(realtime_store: RealtimeStore) -> None:
    with pytest.raises(ResourceNotFoundError) as excinfo:
        realtime_store.poller_config("nowhere")

    assert excinfo.value.details == {"poller_id": "nowhere"}


# ---------------------------------------------------------------------------
# what is never said about a poller's headers
# ---------------------------------------------------------------------------


def test_what_a_pollers_headers_hold_is_said_nowhere_but_to_the_poller_that_sends_it(
    realtime_store: RealtimeStore,
    alice: UserRecord,
    bob: UserRecord,
    root: UserRecord,
    lab: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")

    realtime_store.save_poller(poller(), viewer=root)
    realtime_store.save_poller(poller(poll_interval_ms=1_000.0), viewer=root)
    shown = [
        realtime_store.get_poller("lab-poller", viewer=root),
        *realtime_store.list_pollers(viewer=root),
    ]
    unsaid: list[str] = []
    for refused_by in (
        lambda: realtime_store.get_poller("lab-poller", viewer=bob),
        lambda: realtime_store.save_poller(poller(), viewer=alice),
        lambda: realtime_store.delete_poller("nowhere", viewer=root),
        lambda: realtime_store.poller_config("nowhere"),
    ):
        with pytest.raises(WsimError) as excinfo:
            refused_by()
        unsaid.extend([what_is_said(excinfo.value), repr(excinfo.value.to_dict())])
    realtime_store.delete_poller("lab-poller", viewer=root)

    said = "".join(one.model_dump_json() for one in shown)
    assert all(secret not in said for secret in (SECRET, TOKEN))
    assert all(secret not in text for secret in (SECRET, TOKEN) for text in unsaid)
    assert all(secret not in caplog.text for secret in (SECRET, TOKEN))
    assert all(secret not in repr(realtime_store) for secret in (SECRET, TOKEN))


def test_the_one_place_a_pollers_headers_are_read_back(
    realtime_store: RealtimeStore, root: UserRecord, lab: None
) -> None:
    realtime_store.save_poller(poller(), viewer=root)

    config = realtime_store.poller_config("lab-poller")

    assert config == poller()
    assert config.headers == HEADERS


# ---------------------------------------------------------------------------
# many threads at once
# ---------------------------------------------------------------------------


def test_streams_saved_from_many_threads_at_once_are_all_kept(
    realtime_store: RealtimeStore, root: UserRecord
) -> None:
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(
                lambda number: realtime_store.save_stream(stream(f"stream-{number:03d}")),
                range(40),
            )
        )

    assert len(realtime_store.list_streams(viewer=root)) == 40


def test_streams_read_from_many_threads_at_once_are_always_read_whole(
    realtime_store: RealtimeStore, alice: UserRecord, bob: UserRecord, root: UserRecord
) -> None:
    realtime_store.save_stream(stream(name="Laboratory"), viewer=alice)

    def read(number: int) -> tuple[object, ...]:
        mine = realtime_store.get_stream(STREAM_ID, viewer=alice)
        everything = realtime_store.get_stream(STREAM_ID, viewer=root)
        with pytest.raises(ResourceNotFoundError):
            realtime_store.get_stream(STREAM_ID, viewer=bob)
        return (mine.config, everything.owner_user_id, number)

    with ThreadPoolExecutor(max_workers=8) as pool:
        read_back = list(pool.map(read, range(80)))

    assert all(one[:2] == (stream(name="Laboratory"), alice.user_id) for one in read_back)


# ---------------------------------------------------------------------------
# headers a poller must not be given
# ---------------------------------------------------------------------------

#: Values with a character that has no place in an HTTP header: a line break would let one
#: header carry another, and the others are control characters.
ILLEGAL_HEADER_VALUES = [
    "s3cr3t\r\nInjected: 1",
    "Bearer tok\n",
    "Bearer tok\r",
    "s3cr3t\x00",
    "s3cr3t\x01",
    "s3cr3t\x1f",
    "s3cr3t\x7f",
]
ILLEGAL_HEADER_NAMES = ["X-Token\r\nInjected: y", "X-Token\n", "X-Token\x00", "X-Token\x7f"]


@pytest.mark.parametrize(
    "value",
    ILLEGAL_HEADER_VALUES,
    ids=[f"control_{index}" for index in range(len(ILLEGAL_HEADER_VALUES))],
)
def test_a_header_value_with_a_control_character_is_refused_when_a_poller_is_stored(
    realtime_store: RealtimeStore, root: UserRecord, lab: None, value: str
) -> None:
    realtime_store.save_poller(poller(), viewer=root)

    with pytest.raises(SchemaValidationError) as excinfo:
        realtime_store.save_poller(
            poller(headers={"Authorization": value, "X-Site-Token": TOKEN}), viewer=root
        )

    assert (excinfo.value.http_status, excinfo.value.details["reason"]) == (400, "illegal_header")
    assert excinfo.value.details["header"] == "Authorization"
    # The refusal names the header, and never what it held.
    said = excinfo.value.message + repr(excinfo.value.details) + repr(excinfo.value.to_dict())
    assert all(piece not in said for piece in ("s3cr3t", "Injected", "tok"))
    # Writing the poller again with such a header changes nothing: it is as it was.
    assert realtime_store.poller_config("lab-poller").headers == HEADERS


@pytest.mark.parametrize("name", ILLEGAL_HEADER_NAMES)
def test_a_header_name_with_a_control_character_is_refused_when_a_poller_is_stored(
    realtime_store: RealtimeStore, root: UserRecord, lab: None, name: str
) -> None:
    realtime_store.save_poller(poller(), viewer=root)

    with pytest.raises(SchemaValidationError) as excinfo:
        realtime_store.save_poller(poller(headers={name: "v"}), viewer=root)

    assert excinfo.value.details["reason"] == "illegal_header"
    assert realtime_store.poller_config("lab-poller").headers == HEADERS
    # A name is not a secret, but it is written escaped, so that it cannot break a log line.
    said = excinfo.value.message
    assert all(ord(character) >= 32 for character in said)
    assert "X-Token" in said
    assert realtime_store.poller_config("lab-poller").headers == HEADERS
