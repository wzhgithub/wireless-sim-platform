"""Seam S3 — the scene library, and the boundary of a ``Live Site`` where a scene is bound.

A scene is kept under its name once, and may be kept under several names. What it may
contain is decided by the venue it names, read from the store: a scene that leaves out a
node the venue locks, or that names a venue version by a digest the store does not hold, is
refused when it is saved — not later, when something tries to change the site.
"""

from __future__ import annotations

import pytest

from wsim.contracts import (
    ArtifactIntegrityError,
    NodeRole,
    ResourceNotFoundError,
    SemanticValidationError,
    SiteBoundaryConfig,
    TerminologyProfile,
    TwinSceneBundle,
    sha256_canonical,
)
from wsim.store.twin_store import TwinStore

from .conftest import LAB_BOUNDARY, Accounts, as_user, build_lab_venue, build_venue, bundle_of

LAB_NODES = {
    "rru-live-1": NodeRole.GATEWAY,
    "rru-live-2": NodeRole.GATEWAY,
    "rru-3": NodeRole.GATEWAY,
    "dog-01": NodeRole.TERMINAL,
}


def lab_scene(**changes: object) -> TwinSceneBundle:
    """A scene of the laboratory that holds both its live base stations."""
    return bundle_of(build_lab_venue(), nodes=LAB_NODES).model_copy(update=changes)


def test_a_scene_is_stored_with_its_venue_and_read_back_unchanged(twin: TwinStore) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    scene = bundle_of(venue)

    digest = twin.save_scene_bundle(scene)

    assert digest == sha256_canonical(scene)
    assert twin.get_scene_bundle("scene-1") == scene
    record = twin.get_scene_bundle_record("scene-1")
    assert (record.sha256, record.owner_user_id) == (digest, None)
    assert record.created_at


def test_saving_the_same_scene_again_changes_nothing(twin: TwinStore) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    scene = bundle_of(venue)
    first = twin.save_scene_bundle(scene)

    again = twin.save_scene_bundle(scene)

    assert again == first
    assert [summary.bundle_id for summary in twin.list_scene_bundles()] == ["scene-1"]


def test_a_scene_id_cannot_be_made_to_hold_another_scene(twin: TwinStore) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    stored = bundle_of(venue)
    twin.save_scene_bundle(stored)

    with pytest.raises(ArtifactIntegrityError) as refused:
        twin.save_scene_bundle(
            bundle_of(venue, bundle_id="scene-1", nodes={"bs-1": NodeRole.GATEWAY})
        )

    assert refused.value.http_status == 409
    assert twin.get_scene_bundle("scene-1") == stored


def test_a_digest_finds_the_scene_stored_under_it_and_no_other(twin: TwinStore) -> None:
    """A scene's digest is the digest of its whole document, so it names one scene: a copy
    saved under another name, or with another network, is another scene with another digest."""
    venue = build_venue()
    twin.save_venue(venue)
    scene = bundle_of(venue)
    renamed = scene.model_copy(update={"bundle_id": "scene-2", "name": "同一条路线的副本"})
    other_network = bundle_of(venue, bundle_id="another-walk", nodes={"bs-1": NodeRole.GATEWAY})
    for each in (scene, renamed, other_network):
        twin.save_scene_bundle(each)

    def names_with_digest(digest: str) -> list[str]:
        return [summary.bundle_id for summary in twin.find_scene_bundles_by_sha256(digest)]

    assert names_with_digest(sha256_canonical(scene)) == ["scene-1"]
    assert names_with_digest(sha256_canonical(renamed)) == ["scene-2"]
    assert names_with_digest(sha256_canonical(other_network)) == ["another-walk"]
    assert twin.find_scene_bundles_by_sha256("f" * 64) == []


def test_scenes_are_listed_as_summaries_for_one_venue_or_every_venue(twin: TwinStore) -> None:
    campus = build_venue()
    lab = build_lab_venue()
    for venue in (campus, lab):
        twin.save_venue(venue)
    twin.save_scene_bundle(bundle_of(campus, bundle_id="b-walk"))
    twin.save_scene_bundle(bundle_of(campus, bundle_id="a-walk"))
    twin.save_scene_bundle(lab_scene())

    everything = twin.list_scene_bundles()
    of_campus = twin.list_scene_bundles(venue_id="campus")
    of_one_version = twin.list_scene_bundles(venue_id="campus", venue_version="1.0.0")

    assert [summary.bundle_id for summary in everything] == ["a-walk", "b-walk", "scene-1"]
    assert [summary.bundle_id for summary in of_campus] == ["a-walk", "b-walk"]
    assert [(s.bundle_id, s.name, s.venue_id, s.venue_version) for s in of_one_version] == [
        ("a-walk", "A walk through 小园区", "campus", "1.0.0"),
        ("b-walk", "A walk through 小园区", "campus", "1.0.0"),
    ]
    assert of_campus[0].sha256 == sha256_canonical(twin.get_scene_bundle("a-walk"))
    assert not any("scene_json" in field for field in type(of_campus[0]).model_fields)


def test_a_scene_that_is_not_stored_is_not_registered(twin: TwinStore) -> None:
    with pytest.raises(ResourceNotFoundError) as refused:
        twin.get_scene_bundle("nowhere")

    assert refused.value.http_status == 404
    assert refused.value.details == {"bundle_id": "nowhere"}


# -- the venue a scene names ------------------------------------------------------


def test_a_scene_is_refused_while_the_venue_version_it_names_is_not_stored(twin: TwinStore) -> None:
    with pytest.raises(ResourceNotFoundError) as refused:
        twin.save_scene_bundle(bundle_of(build_venue()))

    assert refused.value.http_status == 404
    assert refused.value.details["venue_id"] == "campus"
    assert "save it before" in refused.value.message


def test_a_scene_is_refused_when_it_names_its_venue_by_a_digest_the_store_does_not_hold(
    twin: TwinStore,
) -> None:
    """A scene names one version of a venue by content; another content is another version."""
    venue = build_venue()
    twin.save_venue(venue)
    scene = bundle_of(venue, digest="f" * 64)

    with pytest.raises(SemanticValidationError) as refused:
        twin.save_scene_bundle(scene)

    assert refused.value.http_status == 422
    assert refused.value.details["reason"] == "venue_digest_mismatch"
    assert twin.list_scene_bundles() == []


def test_a_scene_cannot_be_saved_by_a_user_who_may_not_see_its_venue(
    twin: TwinStore, accounts: Accounts
) -> None:
    twin.save_venue(build_venue(), owner_user_id=accounts.bob.user_id)

    with pytest.raises(ResourceNotFoundError) as refused:
        twin.save_scene_bundle(
            bundle_of(build_venue()),
            requester_user_id=accounts.alice.user_id,
            is_admin=False,
        )

    assert refused.value.http_status == 404
    assert twin.list_scene_bundles() == []


def test_a_scene_is_seen_by_its_owner_by_administrators_and_by_all_when_the_platform_ships_it(
    twin: TwinStore, accounts: Accounts
) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    twin.save_scene_bundle(bundle_of(venue, bundle_id="builtin"))
    twin.save_scene_bundle(bundle_of(venue, bundle_id="mine"), owner_user_id=accounts.alice.user_id)
    twin.save_scene_bundle(bundle_of(venue, bundle_id="bobs"), owner_user_id=accounts.bob.user_id)

    def scene_ids(user_id: str | None, *, is_admin: bool) -> list[str]:
        return [
            summary.bundle_id
            for summary in twin.list_scene_bundles(requester_user_id=user_id, is_admin=is_admin)
        ]

    assert scene_ids(accounts.alice.user_id, is_admin=False) == ["builtin", "mine"]
    assert scene_ids(accounts.bob.user_id, is_admin=False) == ["bobs", "builtin"]
    assert scene_ids(accounts.admin.user_id, is_admin=True) == ["bobs", "builtin", "mine"]
    # A digest finds a scene for whoever may see it, and nothing for whoever may not.
    bobs_scene = sha256_canonical(bundle_of(venue, bundle_id="bobs"))
    as_alice = as_user(accounts.alice.user_id)
    assert twin.find_scene_bundles_by_sha256(bobs_scene, **as_alice) == []
    assert [
        summary.bundle_id
        for summary in twin.find_scene_bundles_by_sha256(bobs_scene, is_admin=True)
    ] == ["bobs"]
    with pytest.raises(ResourceNotFoundError):
        twin.get_scene_bundle("bobs", requester_user_id=accounts.alice.user_id, is_admin=False)


def test_a_scene_saved_by_an_ordinary_user_belongs_to_that_user(
    twin: TwinStore, accounts: Accounts
) -> None:
    twin.save_venue(build_venue())

    twin.save_scene_bundle(
        bundle_of(build_venue()), requester_user_id=accounts.alice.user_id, is_admin=False
    )

    assert twin.get_scene_bundle_record("scene-1").owner_user_id == accounts.alice.user_id


# -- the boundary of a Live Site, where the scene is bound ------------------------


def test_a_scene_of_a_live_site_is_stored_when_every_locked_node_is_in_it(twin: TwinStore) -> None:
    twin.save_venue(build_lab_venue())

    twin.save_scene_bundle(lab_scene())

    assert twin.get_scene_bundle("scene-1") == lab_scene()


@pytest.mark.parametrize("missing", ["rru-live-1", "rru-live-2"])
def test_a_scene_of_a_live_site_is_refused_while_a_locked_node_is_missing(
    twin: TwinStore, missing: str
) -> None:
    """The boundary is the venue's: a scene that leaves out a live base station would be a
    scene in which that station is gone from the site."""
    twin.save_venue(build_lab_venue())
    without_it = {node_id: role for node_id, role in LAB_NODES.items() if node_id != missing}

    with pytest.raises(SemanticValidationError) as refused:
        twin.save_scene_bundle(bundle_of(build_lab_venue(), nodes=without_it))

    assert refused.value.http_status == 422
    assert refused.value.details["missing_locked_node_ids"] == [missing]
    assert refused.value.details["venue_id"] == "lab-studio"
    assert twin.list_scene_bundles() == []


def test_a_scene_of_a_place_without_a_live_site_is_stored_whatever_nodes_it_has(
    twin: TwinStore,
) -> None:
    venue = build_venue()
    twin.save_venue(venue)

    twin.save_scene_bundle(bundle_of(venue, nodes={"bs-1": NodeRole.GATEWAY}))

    assert twin.get_venue("campus", "1.0.0").site_boundary == SiteBoundaryConfig()


def test_the_boundary_of_a_live_site_is_read_from_the_stored_venue(twin: TwinStore) -> None:
    twin.save_venue(build_lab_venue())

    boundary = twin.get_site_boundary("lab-studio", build_lab_venue().version)

    assert boundary == LAB_BOUNDARY
    assert boundary.boundary_statement == "不修改现场设备"


def test_a_place_without_a_live_site_locks_nothing(twin: TwinStore) -> None:
    twin.save_venue(build_venue())

    assert twin.get_site_boundary("campus", "1.0.0") == SiteBoundaryConfig()


def test_the_boundary_of_a_venue_that_is_not_stored_is_not_found(twin: TwinStore) -> None:
    with pytest.raises(ResourceNotFoundError):
        twin.get_site_boundary("nowhere", "1.0.0")


# -- terminology profiles ---------------------------------------------------------


def profile_of(
    profile_id: str,
    version: str = "1.0.0",
    aliases: dict[str, tuple[str, ...]] | None = None,
) -> TerminologyProfile:
    return TerminologyProfile(
        profile_id=profile_id,
        version=version,
        name="实验室工作台",
        description="The words the laboratory's researchers use",
        aliases=aliases or {},
    )


def test_a_terminology_profile_is_stored_under_its_digest_and_read_back_unchanged(
    twin: TwinStore,
) -> None:
    profile = profile_of(
        "lab", aliases={"Terminal Node": ("机器狗", "AGV"), "User": ("登录操作员",)}
    )

    digest = twin.save_terminology_profile(profile)

    assert digest == sha256_canonical(profile)
    assert twin.get_terminology_profile("lab", "1.0.0") == profile
    record = twin.get_terminology_profile_record("lab", "1.0.0")
    assert (record.sha256, record.owner_user_id, record.created_at) == (
        digest,
        None,
        record.created_at,
    )


def test_the_same_terminology_profile_is_stored_once_and_its_version_is_immutable(
    twin: TwinStore,
) -> None:
    profile = profile_of("lab", aliases={"User": ("登录操作员",)})
    first = twin.save_terminology_profile(profile)

    again = twin.save_terminology_profile(profile)
    with pytest.raises(ArtifactIntegrityError) as refused:
        twin.save_terminology_profile(profile_of("lab", aliases={"User": ("平台用户",)}))

    assert again == first
    assert refused.value.http_status == 409
    assert twin.get_terminology_profile("lab", "1.0.0") == profile


def test_a_new_version_of_a_profile_is_stored_beside_the_earlier_one(twin: TwinStore) -> None:
    twin.save_terminology_profile(profile_of("lab", aliases={"User": ("登录操作员",)}))
    second = profile_of("lab", "2.0.0", aliases={"User": ("平台用户",)})

    twin.save_terminology_profile(second)

    assert twin.get_terminology_profile("lab", "2.0.0") == second
    assert [record.profile.version for record in twin.list_terminology_profiles()] == [
        "1.0.0",
        "2.0.0",
    ]


def test_terminology_profiles_are_listed_and_seen_by_their_owner(
    twin: TwinStore, accounts: Accounts
) -> None:
    twin.save_terminology_profile(profile_of("builtin"))
    twin.save_terminology_profile(profile_of("mine"), owner_user_id=accounts.alice.user_id)

    assert [record.profile.profile_id for record in twin.list_terminology_profiles()] == [
        "builtin",
        "mine",
    ]
    alice = as_user(accounts.alice.user_id)
    assert [record.profile.profile_id for record in twin.list_terminology_profiles(**alice)] == [
        "builtin",
        "mine",
    ]
    with pytest.raises(ResourceNotFoundError):
        twin.get_terminology_profile(
            "mine", "1.0.0", requester_user_id=accounts.bob.user_id, is_admin=False
        )


def test_a_terminology_profile_saved_by_an_ordinary_user_belongs_to_that_user(
    twin: TwinStore, accounts: Accounts
) -> None:
    twin.save_terminology_profile(
        profile_of("mine"), requester_user_id=accounts.alice.user_id, is_admin=False
    )

    assert (
        twin.get_terminology_profile_record("mine", "1.0.0").owner_user_id == accounts.alice.user_id
    )
