"""Seam S3 — twin sessions and their snapshots.

A session is the workbench a user has open on a scene: working state, which changes as the
scene is edited, and which is kept apart from the scene library, where what a user meant to
keep is stored. A snapshot is the state of one session at one virtual time.
"""

from __future__ import annotations

import pytest

from wsim.contracts import (
    ArtifactIntegrityError,
    EngineBackendKind,
    ForbiddenError,
    NodeRole,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
    TwinSnapshot,
    sha256_canonical,
)
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import TwinStore

from .conftest import (
    Accounts,
    as_admin,
    as_user,
    build_lab_venue,
    build_venue,
    bundle_of,
    rows_of,
    store_run,
)

LAB_NODES = {
    "rru-live-1": NodeRole.GATEWAY,
    "rru-live-2": NodeRole.GATEWAY,
    "rru-3": NodeRole.GATEWAY,
    "dog-01": NodeRole.TERMINAL,
}

STATE = {
    "camera": {"azimuth_deg": 45.0, "distance_m": 24.0},
    "selected": ["dog-01", "rru-live-1"],
    "layers": {"coverage": True, "access_lines": False},
}


def snapshot_of(
    session_id: str, snapshot_id: str = "snap-1", sim_time_s: float = 30.0, **changes: object
) -> TwinSnapshot:
    return TwinSnapshot(
        snapshot_id=snapshot_id,
        name=f"At {sim_time_s} s",
        session_id=session_id,
        sim_time_s=sim_time_s,
        state=STATE,
    ).model_copy(update=changes)


# -- opening a session -------------------------------------------------------------


def test_a_session_is_opened_on_a_scene_and_reads_back_with_its_settings(twin: TwinStore) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    scene = bundle_of(venue)

    session = twin.create_session(scene)

    assert session.session_id
    assert session.scene == scene
    assert session.scene.venue == scene.venue
    assert session.owner_user_id is None
    assert session.engine_backend is EngineBackendKind.PYTHON_REF
    assert session.window_ms == 100
    assert session.latest_edit_seq is None
    assert session.base_run_id is None
    assert session.created_at and session.updated_at
    assert twin.get_session(session.session_id) == session


def test_a_session_takes_the_engine_and_the_statistics_window_it_is_opened_with(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    venue = build_venue()
    twin.save_venue(venue)

    session = twin.create_session(
        bundle_of(venue), engine_backend=EngineBackendKind.NS3_5G_LENA, window_ms=250
    )

    assert (session.engine_backend, session.window_ms) == (EngineBackendKind.NS3_5G_LENA, 250)
    assert rows_of(artifact_store, "twin_sessions", "engine_backend", "window_ms") == [
        ("ns3_5g_lena", 250)
    ]


@pytest.mark.parametrize("window_ms", [0, -100])
def test_a_session_is_refused_a_window_of_no_time(twin: TwinStore, window_ms: int) -> None:
    """A window of zero milliseconds divides a run into nothing."""
    venue = build_venue()
    twin.save_venue(venue)

    with pytest.raises(SchemaValidationError) as refused:
        twin.create_session(bundle_of(venue), window_ms=window_ms)

    assert refused.value.http_status == 400


def test_a_session_gets_an_id_of_its_own_unless_one_is_given(twin: TwinStore) -> None:
    venue = build_venue()
    twin.save_venue(venue)

    named = twin.create_session(bundle_of(venue), session_id="session-1")
    first = twin.create_session(bundle_of(venue))
    second = twin.create_session(bundle_of(venue))

    assert named.session_id == "session-1"
    assert first.session_id != second.session_id
    assert len(twin.list_sessions()) == 3


def test_opening_a_session_again_under_the_same_id_keeps_the_first(twin: TwinStore) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    scene = bundle_of(venue)
    opened = twin.create_session(scene, session_id="session-1")

    again = twin.create_session(scene, session_id="session-1")

    assert again == opened
    with pytest.raises(ArtifactIntegrityError) as refused:
        twin.create_session(bundle_of(venue, bundle_id="another-scene"), session_id="session-1")
    assert refused.value.http_status == 409
    assert twin.get_session("session-1") == opened


def test_a_session_is_opened_only_on_a_scene_whose_venue_is_stored(twin: TwinStore) -> None:
    with pytest.raises(ResourceNotFoundError) as refused:
        twin.create_session(bundle_of(build_venue()))

    assert refused.value.http_status == 404
    assert twin.list_sessions() == []


def test_a_session_is_opened_only_on_a_scene_that_names_its_venue_as_it_is_stored(
    twin: TwinStore,
) -> None:
    venue = build_venue()
    twin.save_venue(venue)

    with pytest.raises(SemanticValidationError) as refused:
        twin.create_session(bundle_of(venue, digest="f" * 64))

    assert refused.value.details["reason"] == "venue_digest_mismatch"
    assert twin.list_sessions() == []


def test_a_session_is_not_opened_on_a_scene_that_leaves_a_locked_node_out_of_a_live_site(
    twin: TwinStore,
) -> None:
    """The boundary is checked where a scene is bound to its venue, opening a session included."""
    twin.save_venue(build_lab_venue())
    without_live = bundle_of(
        build_lab_venue(),
        nodes={node_id: role for node_id, role in LAB_NODES.items() if node_id != "rru-live-2"},
    )

    with pytest.raises(SemanticValidationError) as refused:
        twin.create_session(without_live)

    assert refused.value.details["missing_locked_node_ids"] == ["rru-live-2"]
    assert twin.list_sessions() == []


def test_a_session_is_working_state_and_stays_out_of_the_scene_library(twin: TwinStore) -> None:
    """Nothing a user meant to keep is stored in a session, and a session is never a saved scene."""
    venue = build_venue()
    twin.save_venue(venue)
    twin.save_scene_bundle(bundle_of(venue))
    twin.create_session(bundle_of(venue, bundle_id="scratch-work"))

    assert [summary.bundle_id for summary in twin.list_scene_bundles()] == ["scene-1"]
    assert len(twin.list_sessions()) == 1
    assert (
        twin.find_scene_bundles_by_sha256(
            sha256_canonical(twin.get_session(twin.list_sessions()[0].session_id).scene)
        )
        == []
    )


def test_a_session_that_is_not_stored_is_not_registered(twin: TwinStore) -> None:
    with pytest.raises(ResourceNotFoundError) as refused:
        twin.get_session("nowhere")

    assert refused.value.http_status == 404
    assert refused.value.details == {"session_id": "nowhere"}


# -- who sees and changes a session ------------------------------------------------


def test_sessions_are_seen_by_their_owner_and_by_administrators_and_by_no_other_user(
    twin: TwinStore, accounts: Accounts
) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    twin.create_session(bundle_of(venue, bundle_id="builtin"))
    mine = twin.create_session(
        bundle_of(venue, bundle_id="scratch"), owner_user_id=accounts.alice.user_id
    )

    def session_ids(user_id: str | None, *, is_admin: bool) -> list[str]:
        return [
            summary.session_id
            for summary in twin.list_sessions(requester_user_id=user_id, is_admin=is_admin)
        ]

    assert len(session_ids(accounts.alice.user_id, is_admin=False)) == 2
    assert len(session_ids(accounts.bob.user_id, is_admin=False)) == 1
    assert len(session_ids(accounts.admin.user_id, is_admin=True)) == 2
    with pytest.raises(ResourceNotFoundError):
        twin.get_session(mine.session_id, requester_user_id=accounts.bob.user_id, is_admin=False)


def test_a_session_opened_by_an_ordinary_user_belongs_to_that_user(
    twin: TwinStore, accounts: Accounts
) -> None:
    venue = build_venue()
    twin.save_venue(venue)

    session = twin.create_session(
        bundle_of(venue), requester_user_id=accounts.alice.user_id, is_admin=False
    )

    assert session.owner_user_id == accounts.alice.user_id


def test_a_session_is_changed_by_its_owner_or_an_administrator_and_by_no_one_else(
    twin: TwinStore, accounts: Accounts
) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    alice, bob, admin = accounts.alice.user_id, accounts.bob.user_id, accounts.admin.user_id
    mine = twin.create_session(bundle_of(venue), owner_user_id=accounts.alice.user_id)
    builtin = twin.create_session(bundle_of(venue, bundle_id="builtin"))

    with pytest.raises(ResourceNotFoundError):
        twin.update_session(mine.session_id, window_ms=200, requester_user_id=bob, is_admin=False)
    as_alice = as_user(alice)
    of_admin = as_admin(admin)
    assert twin.update_session(mine.session_id, window_ms=200, **as_alice).window_ms == 200
    assert twin.update_session(mine.session_id, window_ms=250, **of_admin).window_ms == 250
    with pytest.raises(ForbiddenError) as refused:
        twin.update_session(builtin.session_id, window_ms=200, **as_alice)
    assert refused.value.http_status == 403
    assert twin.get_session(builtin.session_id).window_ms == 100


# -- changing a session -----------------------------------------------------------


def test_a_session_takes_a_new_scene_and_its_columns_follow_it(twin: TwinStore) -> None:
    venue = build_venue()
    second = build_venue(version="2.0.0", name="小园区（二期）")
    for each in (venue, second):
        twin.save_venue(each)
    session = twin.create_session(bundle_of(venue))

    changed = twin.update_session(session.session_id, scene=bundle_of(second))

    assert changed.scene == bundle_of(second)
    assert twin.get_session(session.session_id) == changed
    assert (
        twin.list_sessions(venue_id="campus", venue_version="2.0.0")[0].session_id
        == session.session_id
    )


def test_a_session_cannot_be_changed_to_a_scene_that_leaves_a_locked_node_out_of_a_live_site(
    twin: TwinStore,
) -> None:
    twin.save_venue(build_lab_venue())
    session = twin.create_session(bundle_of(build_lab_venue(), nodes=LAB_NODES))
    without_live = bundle_of(
        build_lab_venue(),
        nodes={node_id: role for node_id, role in LAB_NODES.items() if node_id != "rru-live-1"},
    )

    with pytest.raises(SemanticValidationError) as refused:
        twin.update_session(session.session_id, scene=without_live)

    assert refused.value.details["missing_locked_node_ids"] == ["rru-live-1"]
    assert twin.get_session(session.session_id) == session


def test_the_edit_number_of_a_session_only_moves_forward(twin: TwinStore) -> None:
    """``latest_edit_seq`` is what tells an edit that a later one has superseded it; a number
    that went back would make a superseded edit look current."""
    venue = build_venue()
    twin.save_venue(venue)
    session_id = twin.create_session(bundle_of(venue)).session_id

    assert twin.update_session(session_id, latest_edit_seq=7).latest_edit_seq == 7
    for superseded in (3, 7):
        with pytest.raises(SemanticValidationError) as refused:
            twin.update_session(session_id, latest_edit_seq=superseded)
        assert refused.value.http_status == 422
        assert refused.value.details["latest_edit_seq"] == 7
    with pytest.raises(SchemaValidationError):
        twin.update_session(session_id, latest_edit_seq=0)
    assert twin.update_session(session_id, latest_edit_seq=8).latest_edit_seq == 8


@pytest.mark.parametrize("offered", [True, 1.5], ids=["a_boolean", "a_fraction"])
def test_an_edit_number_that_is_not_a_whole_number_is_refused(
    twin: TwinStore, offered: object
) -> None:
    """``True`` reads as the number one and a fraction is no number of an edit. Neither may be
    written, and neither may be found out only once the session is read back."""
    venue = build_venue()
    twin.save_venue(venue)
    session_id = twin.create_session(bundle_of(venue)).session_id

    with pytest.raises(SchemaValidationError) as refused:
        twin.update_session(session_id, latest_edit_seq=offered)  # type: ignore[arg-type]

    assert refused.value.http_status == 400
    assert twin.get_session(session_id).latest_edit_seq is None
    assert twin.update_session(session_id, latest_edit_seq=1).latest_edit_seq == 1


def test_a_session_may_name_a_stored_run_as_its_base_run_and_no_other(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    scene = bundle_of(venue)
    session_id = twin.create_session(scene).session_id
    store_run(artifact_store, scene.scenario, "run-1")

    with pytest.raises(ResourceNotFoundError) as refused:
        twin.update_session(session_id, base_run_id="run-missing")

    assert refused.value.http_status == 404
    assert twin.update_session(session_id, base_run_id="run-1").base_run_id == "run-1"
    assert twin.get_session(session_id).base_run_id == "run-1"


# -- snapshots ---------------------------------------------------------------------


def test_a_snapshot_is_saved_in_its_session_and_reads_back_exactly(twin: TwinStore) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    session_id = twin.create_session(bundle_of(venue)).session_id
    snapshot = snapshot_of(session_id)

    record = twin.save_snapshot(snapshot)

    assert record.snapshot == snapshot
    assert record.created_at
    assert twin.get_snapshot("snap-1") == snapshot
    assert twin.get_snapshot("snap-1").state == STATE
    assert twin.get_snapshot_record("snap-1") == record


def test_a_snapshot_may_name_the_run_that_was_playing_and_no_other(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    scene = bundle_of(venue)
    session_id = twin.create_session(scene).session_id

    with pytest.raises(ResourceNotFoundError) as refused:
        twin.save_snapshot(snapshot_of(session_id, run_id="run-missing"))

    assert refused.value.http_status == 404
    store_run(artifact_store, scene.scenario, "run-1")
    saved = twin.save_snapshot(snapshot_of(session_id, run_id="run-1"))
    assert saved.snapshot.run_id == "run-1"


def test_a_snapshot_is_saved_only_in_a_session_that_is_stored_and_the_requester_may_see(
    twin: TwinStore, accounts: Accounts
) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    session_id = twin.create_session(
        bundle_of(venue), owner_user_id=accounts.bob.user_id
    ).session_id
    with pytest.raises(ResourceNotFoundError):
        twin.save_snapshot(snapshot_of("no-such-session"))
    with pytest.raises(ResourceNotFoundError):
        twin.save_snapshot(
            snapshot_of(session_id),
            requester_user_id=accounts.alice.user_id,
            is_admin=False,
        )

    assert twin.list_snapshots(session_id) == []


def test_a_snapshot_of_another_users_session_is_not_registered_for_other_users(
    twin: TwinStore, accounts: Accounts
) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    session_id = twin.create_session(
        bundle_of(venue), owner_user_id=accounts.alice.user_id
    ).session_id
    twin.save_snapshot(snapshot_of(session_id))
    as_bob = as_user(accounts.bob.user_id)

    with pytest.raises(ResourceNotFoundError):
        twin.get_snapshot("snap-1", **as_bob)
    with pytest.raises(ResourceNotFoundError):
        twin.list_snapshots(session_id, **as_bob)
    assert [record.snapshot.snapshot_id for record in twin.list_snapshots(session_id)] == ["snap-1"]


def test_snapshots_are_listed_for_their_session_in_virtual_time_order(twin: TwinStore) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    first = twin.create_session(bundle_of(venue), session_id="session-1").session_id
    second = twin.create_session(
        bundle_of(venue, bundle_id="scratch"), session_id="session-2"
    ).session_id
    for snapshot_id, sim_time_s in (("late", 30.0), ("early", 10.0), ("middle", 20.0)):
        twin.save_snapshot(snapshot_of(first, snapshot_id, sim_time_s))
    twin.save_snapshot(snapshot_of(second, "elsewhere", 5.0))

    listed = twin.list_snapshots(first)

    assert [(record.snapshot.snapshot_id, record.snapshot.sim_time_s) for record in listed] == [
        ("early", 10.0),
        ("middle", 20.0),
        ("late", 30.0),
    ]
    assert [record.snapshot.snapshot_id for record in twin.list_snapshots(second)] == ["elsewhere"]
    with pytest.raises(ResourceNotFoundError):
        twin.list_snapshots("no-such-session")


def test_the_same_snapshot_is_stored_once_and_its_id_cannot_hold_another(twin: TwinStore) -> None:
    venue = build_venue()
    twin.save_venue(venue)
    session_id = twin.create_session(bundle_of(venue)).session_id
    snapshot = snapshot_of(session_id)
    first = twin.save_snapshot(snapshot)

    again = twin.save_snapshot(snapshot)
    with pytest.raises(ArtifactIntegrityError) as refused:
        twin.save_snapshot(snapshot_of(session_id, sim_time_s=31.0))

    assert again == first
    assert refused.value.http_status == 409
    assert twin.get_snapshot("snap-1") == snapshot
    assert len(twin.list_snapshots(session_id)) == 1


def test_a_snapshot_that_is_not_stored_is_not_registered(twin: TwinStore) -> None:
    with pytest.raises(ResourceNotFoundError) as refused:
        twin.get_snapshot("nowhere")

    assert refused.value.http_status == 404
