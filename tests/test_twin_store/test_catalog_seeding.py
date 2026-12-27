"""Seam S3 — the built-in catalog put into a store.

``seed_builtin_twin_catalog`` stores what the platform ships: five venues, eleven scenes and
five vocabularies, with the documents the laboratory's venue names. Running it again must
find all of it there and change nothing, not even a timestamp.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from presets_examples.venues import build_builtin_catalog, build_campus_binjiang_venue
from presets_examples.venues.lab_studio import VENUE_VERSION as LAB_VERSION
from wsim.contracts import ArtifactIntegrityError, TwinVenueRef, sha256_canonical
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import TwinStore, seed_builtin_twin_catalog

from .conftest import Accounts, as_user, build_venue, bundle_of, count_rows

TWIN_TABLES = (
    "venues",
    "twin_scene_bundles",
    "terminology_profiles",
    "twin_sessions",
    "twin_snapshots",
)


def snapshot(store: SqliteArtifactStore) -> dict[str, list[tuple[object, ...]]]:
    """Every row of the twin tables, as they stand."""
    with closing(sqlite3.connect(store.db_path)) as raw:
        return {
            table: [tuple(row) for row in raw.execute(f"SELECT * FROM {table} ORDER BY 1, 2")]
            for table in TWIN_TABLES
        }


def field_objects(store: SqliteArtifactStore) -> list[str]:
    folder = store.root / "objects" / "twin_fields"
    return sorted(path.name for path in folder.rglob("*.json")) if folder.exists() else []


# -- what seeding stores ---------------------------------------------------------


def test_seeding_stores_every_venue_scene_and_vocabulary_the_platform_ships(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    catalog = build_builtin_catalog()

    seeded = seed_builtin_twin_catalog(twin)

    assert seeded == catalog
    # Listings are in order of their id; the catalog is in the order the overview shows.
    assert sorted(summary.venue_id for summary in twin.list_venues()) == sorted(
        venue.venue_id for venue in catalog.venues
    )
    assert sorted(summary.bundle_id for summary in twin.list_scene_bundles()) == sorted(
        bundle.bundle_id for bundle in catalog.bundles
    )
    assert len(catalog.venues) == 5
    assert len(catalog.bundles) == 11
    assert len(catalog.profiles) == 5
    for venue in catalog.venues:
        assert twin.get_venue(venue.venue_id, venue.version) == venue
    for bundle in catalog.bundles:
        assert twin.get_scene_bundle(bundle.bundle_id) == bundle
        assert twin.get_venue_record(bundle.venue.venue_id, bundle.venue.version).sha256 == (
            bundle.venue.sha256
        )
    assert count_rows(artifact_store, "venues") == 5
    assert count_rows(artifact_store, "twin_scene_bundles") == 11
    assert count_rows(artifact_store, "terminology_profiles") == 5


def test_the_laboratory_fields_are_in_the_store_and_named_by_its_venue(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    seed_builtin_twin_catalog(twin)
    lab = twin.get_venue("lab-studio", LAB_VERSION)

    walks = [ref for ref in lab.precomputed_fields if ref.kind == "measured_walk"]
    assert len(walks) == 3
    assert len([ref for ref in lab.precomputed_fields if ref.kind == "ray_field"]) == 11
    for ref in lab.precomputed_fields:
        assert artifact_store.verify_file_sha256(ref.uri, ref.artifact_sha256).is_file()
    assert len(field_objects(artifact_store)) == 14


def test_a_seeded_scene_can_be_opened_as_a_session_and_names_a_venue_that_is_stored(
    twin: TwinStore,
) -> None:
    seed_builtin_twin_catalog(twin)

    for summary in twin.list_scene_bundles():
        session = twin.create_session(twin.get_scene_bundle(summary.bundle_id))

        assert (
            session.scene.venue.sha256
            == twin.get_venue_record(summary.venue_id, summary.venue_version).sha256
        )
        assert session.owner_user_id is None
    assert len(twin.list_sessions()) == 11


def test_what_the_platform_ships_belongs_to_no_user_and_so_every_user_sees_it(
    twin: TwinStore, accounts: Accounts
) -> None:
    seed_builtin_twin_catalog(twin)
    alice = as_user(accounts.alice.user_id)

    assert len(twin.list_venues(**alice)) == 5
    assert len(twin.list_scene_bundles(**alice)) == 11
    assert len(twin.list_terminology_profiles(**alice)) == 5
    assert twin.get_venue("lab-studio", LAB_VERSION, **alice).name == "实验室"
    assert twin.get_site_boundary("lab-studio", LAB_VERSION, **alice).locked_node_ids == (
        "rru-live-1",
        "rru-live-2",
    )


# -- seeding again ---------------------------------------------------------------


def test_seeding_twice_changes_nothing_not_even_a_timestamp(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    seed_builtin_twin_catalog(twin)
    before = snapshot(artifact_store)
    fields_before = field_objects(artifact_store)

    seed_builtin_twin_catalog(twin)
    seed_builtin_twin_catalog(twin)

    assert snapshot(artifact_store) == before
    assert field_objects(artifact_store) == fields_before
    assert len(field_objects(artifact_store)) == 14


def test_a_store_seeded_before_is_left_as_it_is_by_a_store_opened_again(
    store_root: Path,
) -> None:
    with SqliteArtifactStore(store_root) as store, TwinStore(store) as twin:
        seed_builtin_twin_catalog(twin)
    with SqliteArtifactStore(store_root) as store, TwinStore(store) as reopened:
        before = snapshot(store)

        seed_builtin_twin_catalog(reopened)

        assert snapshot(store) == before


def test_seeding_is_refused_rather_than_replacing_a_builtin_venue_that_holds_other_content(
    twin: TwinStore,
) -> None:
    """A stored version is immutable for the platform's own records as for anyone's."""
    other = build_venue("campus-small", name="改名的小园区")
    twin.save_venue(other)

    with pytest.raises(ArtifactIntegrityError) as refused:
        seed_builtin_twin_catalog(twin)

    assert refused.value.http_status == 409
    assert twin.get_venue("campus-small", "1.0.0") == other


def test_a_store_seeded_before_the_park_was_rebuilt_takes_the_rebuilt_park_beside_the_old_one(
    twin: TwinStore,
) -> None:
    """A stored version of a venue and a stored scene keep the content they were first stored
    with. The park was rebuilt from the reference page after it was first shipped, so it comes as
    a version of its own and its scene under a name of its own: a store that holds the earlier
    ones is still seeded, and keeps them."""
    earlier = build_venue("campus-binjiang", "1.0.0", name="滨江科创园")
    twin.save_venue(earlier)
    twin.save_scene_bundle(bundle_of(earlier, bundle_id="campus-binjiang"))

    seed_builtin_twin_catalog(twin)

    assert twin.get_venue("campus-binjiang", "1.0.0") == earlier
    rebuilt = twin.get_venue("campus-binjiang", "2.0.0")
    assert rebuilt.name == "滨江科创园" and len(rebuilt.obstacles) == 312
    assert twin.get_scene_bundle("campus-binjiang").venue.version == "1.0.0"
    assert twin.get_scene_bundle("campus-binjiang-uplink-grant").venue == TwinVenueRef(
        venue_id="campus-binjiang", version="2.0.0", sha256=sha256_canonical(rebuilt)
    )


def test_a_store_seeded_before_the_park_moved_takes_the_park_beside_the_earlier_scene(
    twin: TwinStore,
) -> None:
    """The park's scene changed after it was shipped from the reference page: its pedestrians and
    vehicles walk and drive its routes now, and are handed from station to station. A scene of the
    library is kept under its name for the content it was first stored with, so the park is
    shipped under a name of its own. A store that holds the earlier scene is still seeded, and
    keeps the earlier scene under the earlier name."""
    rebuilt = build_campus_binjiang_venue()
    twin.save_venue(rebuilt)
    earlier = bundle_of(rebuilt, bundle_id="campus-binjiang-riverfront")
    twin.save_scene_bundle(earlier)

    seed_builtin_twin_catalog(twin)

    assert twin.get_scene_bundle("campus-binjiang-riverfront") == earlier
    park = twin.get_scene_bundle("campus-binjiang-uplink-grant")
    assert park == next(
        bundle
        for bundle in build_builtin_catalog().bundles
        if bundle.venue.venue_id == "campus-binjiang"
    )
    assert park.venue == TwinVenueRef(
        venue_id="campus-binjiang", version="2.0.0", sha256=sha256_canonical(rebuilt)
    )
    assert "handover" in park.scenario.plugin_bindings


def test_a_store_seeded_before_the_uplink_was_granted_takes_that_park_beside_the_moving_one(
    twin: TwinStore,
) -> None:
    """The park's scene changed again once its stations granted the uplink: its access, its
    backhaul and its traffic are not what the moving park's were. So the park that grants is
    shipped under a name of its own, as the moving park was. A store that holds the moving park
    under the name it was first shipped with is still seeded, keeps it under that name, and holds
    the park that grants beside it, bound to the park's venue by its digest."""
    rebuilt = build_campus_binjiang_venue()
    twin.save_venue(rebuilt)
    moving = bundle_of(rebuilt, bundle_id="campus-binjiang-handover")
    twin.save_scene_bundle(moving)

    seed_builtin_twin_catalog(twin)

    assert twin.get_scene_bundle("campus-binjiang-handover") == moving
    granting = twin.get_scene_bundle("campus-binjiang-uplink-grant")
    assert granting == next(
        bundle
        for bundle in build_builtin_catalog().bundles
        if bundle.bundle_id == "campus-binjiang-uplink-grant"
    )
    assert granting.venue == TwinVenueRef(
        venue_id="campus-binjiang", version="2.0.0", sha256=sha256_canonical(rebuilt)
    )
    # It is the park whose stations grant the uplink: the access interface of each of the five
    # mounts the MAC that grants it.
    spec = granting.scenario
    for index in range(5):
        access, backhaul = spec.node_profiles[spec.nodes[f"bs-{index}"].profile_id].interfaces
        assert access.protocol_stack.type == "mac.ul_grant.v1"
        assert backhaul.protocol_stack.type == "mac.tdma.v1"
