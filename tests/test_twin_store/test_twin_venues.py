"""Seam S3 — ``Twin Venue`` in the store.

A venue is kept once per version and once per content, and is seen by the user it belongs
to, by an administrator, and — when the platform ships it — by everyone.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from wsim.contracts import (
    ArtifactIntegrityError,
    ForbiddenError,
    ResourceNotFoundError,
    ScenarioPreset,
    VenueKind,
    WsimError,
    sha256_canonical,
)
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import TwinStore

from .conftest import Accounts, as_admin, as_user, build_lab_venue, build_venue


def venue_ids(twin: TwinStore, user_id: str | None, *, is_admin: bool) -> list[str]:
    """The venues ``user_id`` lists, in the store's order."""
    return [
        summary.venue_id
        for summary in twin.list_venues(requester_user_id=user_id, is_admin=is_admin)
    ]


def rows(artifact_store: SqliteArtifactStore, statement: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(artifact_store.db_path)) as raw:
        return [tuple(row) for row in raw.execute(statement)]


# -- kept once per version and once per content ----------------------------------


def test_a_venue_is_stored_under_the_digest_of_its_content_and_read_back_unchanged(
    twin: TwinStore,
) -> None:
    venue = build_venue()

    digest = twin.save_venue(venue)

    assert digest == sha256_canonical(venue)
    assert twin.get_venue("campus", "1.0.0") == venue


def test_a_venue_survives_the_store_being_closed_and_opened_again(store_root: Path) -> None:
    venue = build_venue()
    with SqliteArtifactStore(store_root) as store, TwinStore(store) as twin:
        twin.save_venue(venue)

    with SqliteArtifactStore(store_root) as store, TwinStore(store) as reopened:
        assert reopened.get_venue("campus", "1.0.0") == venue


def test_saving_the_same_venue_again_changes_nothing(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    venue = build_venue()
    first = twin.save_venue(venue)

    again = twin.save_venue(venue)

    assert again == first
    assert rows(artifact_store, "SELECT venue_id, version, sha256 FROM venues") == [
        ("campus", "1.0.0", first)
    ]


def test_the_same_version_of_a_venue_is_refused_when_its_content_differs(
    twin: TwinStore,
) -> None:
    stored = build_venue()
    twin.save_venue(stored)

    with pytest.raises(ArtifactIntegrityError) as refused:
        twin.save_venue(stored.model_copy(update={"name": "另一个名字"}))

    assert refused.value.http_status == 409
    assert refused.value.details["reason"] == "immutable_version_conflict"
    assert twin.get_venue("campus", "1.0.0") == stored


def test_a_new_version_of_a_venue_is_stored_beside_the_earlier_one(twin: TwinStore) -> None:
    twin.save_venue(build_venue())
    second = build_venue(version="2.0.0", name="小园区（二期）")

    twin.save_venue(second)

    assert twin.get_venue("campus", "2.0.0") == second
    assert [summary.version for summary in twin.list_venues()] == ["1.0.0", "2.0.0"]


def test_a_digest_that_is_already_kept_under_another_version_is_refused(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    """Two versions that differ in nothing are one venue, stored once."""
    venue = build_venue()
    with closing(sqlite3.connect(artifact_store.db_path)) as raw:
        # A row the store's own API cannot write: another version filed under this digest.
        raw.execute(
            "INSERT INTO venues (venue_id, version, kind, name, sha256, venue_json)"
            " VALUES ('campus', '9.9.9', 'campus_3d', 'decoy', ?, '{}')",
            (sha256_canonical(venue),),
        )
        raw.commit()

    with pytest.raises(ArtifactIntegrityError) as refused:
        twin.save_venue(venue)

    assert refused.value.http_status == 409
    assert refused.value.details["reason"] == "duplicate_content"
    # Nothing was stored: the decoy is the only version of the venue the store holds.
    assert [(s.venue_id, s.version) for s in twin.list_venues()] == [("campus", "9.9.9")]


def test_a_venue_may_be_filed_under_an_owner_who_is_registered(
    twin: TwinStore, accounts: Accounts
) -> None:
    venue = build_venue()

    digest = twin.save_venue(venue, owner_user_id=accounts.alice.user_id)

    record = twin.get_venue_record("campus", "1.0.0")
    assert (record.venue, record.sha256, record.owner_user_id) == (
        venue,
        digest,
        accounts.alice.user_id,
    )
    assert record.created_at


def test_a_venue_cannot_be_filed_under_a_user_who_is_not_registered(twin: TwinStore) -> None:
    with pytest.raises(ResourceNotFoundError) as refused:
        twin.save_venue(build_venue(), owner_user_id="nobody")

    assert refused.value.http_status == 404
    assert refused.value.details["user_id"] == "nobody"
    assert twin.list_venues() == []


@pytest.mark.parametrize(("venue_id", "version"), [("campus", "2.0.0"), ("nowhere", "1.0.0")])
def test_a_venue_that_is_not_stored_is_not_registered(
    twin: TwinStore, venue_id: str, version: str
) -> None:
    twin.save_venue(build_venue())

    with pytest.raises(ResourceNotFoundError) as refused:
        twin.get_venue(venue_id, version)

    assert refused.value.http_status == 404
    assert refused.value.details == {"venue_id": venue_id, "version": version}


def test_a_venue_read_from_a_record_that_is_no_venue_is_an_integrity_error(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    twin.save_venue(build_venue())
    with closing(sqlite3.connect(artifact_store.db_path)) as raw:
        raw.execute('UPDATE venues SET venue_json = \'{"venue_id": "campus"}\'')
        raw.commit()

    with pytest.raises(ArtifactIntegrityError) as refused:
        twin.get_venue("campus", "1.0.0")

    assert refused.value.http_status == 409
    assert refused.value.details["reason"] == "malformed_record"


# -- listed as summaries ----------------------------------------------------------


def test_venues_are_listed_by_id_and_version_without_their_documents(
    twin: TwinStore,
) -> None:
    zeta = build_venue("zeta", name="最晚的园区")
    second = build_venue("alpha", "2.0.0", name="甲园区二期")
    first = build_venue("alpha", "1.0.0", name="甲园区")
    for venue in (zeta, second, first):
        twin.save_venue(venue)

    summaries = twin.list_venues()

    assert [(s.venue_id, s.version, s.name) for s in summaries] == [
        ("alpha", "1.0.0", "甲园区"),
        ("alpha", "2.0.0", "甲园区二期"),
        ("zeta", "1.0.0", "最晚的园区"),
    ]
    assert [s.sha256 for s in summaries] == [
        sha256_canonical(first),
        sha256_canonical(second),
        sha256_canonical(zeta),
    ]
    assert {s.kind for s in summaries} == {VenueKind.CAMPUS_3D}
    assert all(s.owner_user_id is None and s.created_at for s in summaries)
    assert not any("venue_json" in field for field in type(summaries[0]).model_fields)


def test_venues_are_listed_for_one_venue_or_one_kind(twin: TwinStore) -> None:
    twin.save_venue(build_venue("alpha", name="甲园区"))
    twin.save_venue(build_venue("alpha", "2.0.0", name="甲园区二期"))
    twin.save_venue(build_lab_venue())

    of_alpha = twin.list_venues(venue_id="alpha")
    laboratories = twin.list_venues(kind=VenueKind.INDOOR_LAB)

    assert [summary.version for summary in of_alpha] == ["1.0.0", "2.0.0"]
    assert [summary.venue_id for summary in laboratories] == ["lab-studio"]


# -- who sees whose venues --------------------------------------------------------


def test_an_ordinary_user_sees_their_own_venues_and_the_ones_the_platform_ships(
    twin: TwinStore, accounts: Accounts
) -> None:
    twin.save_venue(build_venue("builtin", name="内置园区"))
    twin.save_venue(build_venue("mine", name="我的园区"), owner_user_id=accounts.alice.user_id)
    twin.save_venue(build_venue("bobs", name="鲍勃的园区"), owner_user_id=accounts.bob.user_id)

    assert venue_ids(twin, accounts.alice.user_id, is_admin=False) == ["builtin", "mine"]
    assert venue_ids(twin, accounts.bob.user_id, is_admin=False) == ["bobs", "builtin"]
    assert venue_ids(twin, None, is_admin=True) == ["bobs", "builtin", "mine"]
    assert venue_ids(twin, accounts.admin.user_id, is_admin=True) == ["bobs", "builtin", "mine"]
    mine = twin.get_venue("mine", "1.0.0", requester_user_id=accounts.alice.user_id, is_admin=False)
    assert mine == build_venue("mine", name="我的园区")


def test_a_caller_who_is_neither_a_user_nor_an_administrator_sees_only_what_the_platform_ships(
    twin: TwinStore, accounts: Accounts
) -> None:
    twin.save_venue(build_venue("builtin", name="内置园区"))
    twin.save_venue(build_venue("mine", name="我的园区"), owner_user_id=accounts.alice.user_id)

    assert venue_ids(twin, None, is_admin=False) == ["builtin"]


def test_an_ordinary_user_is_told_that_another_users_private_venue_is_not_registered(
    twin: TwinStore, accounts: Accounts
) -> None:
    twin.save_venue(build_venue("bobs", name="鲍勃的园区"), owner_user_id=accounts.bob.user_id)
    as_alice = as_user(accounts.alice.user_id)

    with pytest.raises(ResourceNotFoundError) as refused:
        twin.get_venue("bobs", "1.0.0", **as_alice)
    with pytest.raises(ResourceNotFoundError):
        twin.get_venue_record("bobs", "1.0.0", **as_alice)

    assert refused.value.http_status == 404
    assert refused.value.details == {"venue_id": "bobs", "version": "1.0.0"}


def test_an_administrator_sees_the_venue_of_every_user(twin: TwinStore, accounts: Accounts) -> None:
    bobs = build_venue("bobs", name="鲍勃的园区")
    twin.save_venue(bobs, owner_user_id=accounts.bob.user_id)
    of_admin = as_admin(accounts.admin.user_id)

    assert twin.get_venue("bobs", "1.0.0", **of_admin) == bobs
    assert twin.get_venue_record("bobs", "1.0.0", **of_admin).owner_user_id == accounts.bob.user_id


# -- who may save a venue, and under whom -----------------------------------------


def test_a_venue_saved_by_an_ordinary_user_belongs_to_that_user(
    twin: TwinStore, accounts: Accounts
) -> None:
    """A venue with no owner belongs to the platform and is shown to everyone, so a user's
    own venue is never filed without one."""
    venue = build_venue("implicit", name="省略所有者")

    digest = twin.save_venue(venue, requester_user_id=accounts.alice.user_id, is_admin=False)

    assert digest == sha256_canonical(venue)
    assert twin.get_venue_record("implicit", "1.0.0").owner_user_id == accounts.alice.user_id


def test_an_ordinary_user_cannot_file_a_venue_under_another_user(
    twin: TwinStore, accounts: Accounts
) -> None:
    with pytest.raises(ForbiddenError) as refused:
        twin.save_venue(
            build_venue("stolen", name="别人的园区"),
            owner_user_id=accounts.bob.user_id,
            requester_user_id=accounts.alice.user_id,
            is_admin=False,
        )

    assert refused.value.http_status == 403
    assert twin.list_venues() == []


def test_a_caller_who_is_neither_a_user_nor_an_administrator_cannot_save_a_venue(
    twin: TwinStore,
) -> None:
    with pytest.raises(ForbiddenError) as refused:
        twin.save_venue(build_venue(), requester_user_id=None, is_admin=False)

    assert refused.value.http_status == 403
    assert twin.list_venues() == []


def test_an_administrator_may_file_a_venue_under_another_user_or_under_the_platform(
    twin: TwinStore, accounts: Accounts
) -> None:
    of_admin = as_admin(accounts.admin.user_id)
    twin.save_venue(
        build_venue("for-bob", name="鲍勃的园区"),
        owner_user_id=accounts.bob.user_id,
        **of_admin,
    )
    twin.save_venue(build_venue("builtin", name="内置园区"), **of_admin)

    assert twin.get_venue_record("for-bob", "1.0.0").owner_user_id == accounts.bob.user_id
    assert twin.get_venue_record("builtin", "1.0.0").owner_user_id is None


def test_saving_a_venue_again_never_hands_it_to_another_owner(
    twin: TwinStore, accounts: Accounts
) -> None:
    venue = build_venue("mine", name="我的园区")
    twin.save_venue(venue, owner_user_id=accounts.alice.user_id)

    twin.save_venue(venue, owner_user_id=accounts.bob.user_id)

    assert twin.get_venue_record("mine", "1.0.0").owner_user_id == accounts.alice.user_id


def test_a_version_that_exists_cannot_be_replaced_by_a_user_who_may_not_see_it(
    twin: TwinStore, accounts: Accounts
) -> None:
    """A version is immutable for everyone: who cannot see it cannot overwrite it either."""
    twin.save_venue(build_venue("bobs", name="鲍勃的园区"), owner_user_id=accounts.bob.user_id)

    with pytest.raises(ArtifactIntegrityError) as refused:
        twin.save_venue(
            build_venue("bobs", name="改名"),
            requester_user_id=accounts.alice.user_id,
            is_admin=False,
        )

    assert refused.value.http_status == 409
    assert twin.get_venue("bobs", "1.0.0").name == "鲍勃的园区"


# -- one database with the artifact store -----------------------------------------


def test_the_twin_tables_live_in_the_authoritative_database_beside_the_earlier_tables(
    store_root: Path,
) -> None:
    preset = ScenarioPreset(preset_id="baseline", version="1.0.0")
    venue = build_venue()
    with SqliteArtifactStore(store_root) as store:
        store.register_preset(preset)
        with TwinStore(store) as twin:
            twin.save_venue(venue)

    with SqliteArtifactStore(store_root) as store, TwinStore(store) as twin:
        assert store.list_presets() == [("baseline", "1.0.0", sha256_canonical(preset))]
        assert twin.get_venue("campus", "1.0.0") == venue


def test_a_twin_store_that_is_closed_reports_a_clear_error(
    artifact_store: SqliteArtifactStore,
) -> None:
    twin = TwinStore(artifact_store)
    twin.close()

    with pytest.raises(WsimError, match="closed"):
        twin.list_venues()
