"""Seam S4: the Digital Twin's routes over the gateway — its catalog as the gateway seeds it, the
``Live Site`` boundary held from the wire, and a live edit taken, superseded and resumed from a
checkpoint."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_gateway_and_cli.support import EngineProbe

from plugins_examples.twin_algorithms import mc_fm_manifest
from presets_examples.venues import build_builtin_catalog
from presets_examples.venues.lab_studio import VENUE_VERSION as LAB_VERSION
from wsim.contracts import (
    PluginKind,
    TwinSceneBundle,
    TwinVenue,
    sha256_canonical,
)
from wsim.gateway import GatewayService, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import BuiltinCatalog, TwinStore

from .conftest import Accounts, bearer, open_service
from .support import (
    base_run_of,
    envelope,
    open_small_session,
    small_scene,
    small_venue,
    wait_for_job,
)

CSRF_HEADER = "X-CSRF-Token"


def park_of(catalog: BuiltinCatalog) -> tuple[TwinVenue, TwinSceneBundle]:
    """The park's venue and the scene the platform ships in it, from ``catalog``."""
    venue = next(venue for venue in catalog.venues if venue.venue_id == "campus-binjiang")
    scene = next(bundle for bundle in catalog.bundles if bundle.venue.venue_id == venue.venue_id)
    return venue, scene


def warnings_of(caplog: pytest.LogCaptureFixture) -> list[str]:
    """What the gateway's own module wrote at ``WARNING``, one message per record."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and record.name == "wsim.gateway.service"
    ]


# --------------------------------------------------------------------------
# The catalog the gateway seeds
# --------------------------------------------------------------------------


def test_the_gateway_seeds_what_the_platform_ships_when_it_opens(as_alice: TestClient) -> None:
    """Five venues of the Digital Twin and the corridor of the high-speed preset, twelve scenes
    and five vocabularies are there for the first user who asks."""
    venues = as_alice.get("/api/v1/twin/venues").json()["venues"]
    assert {venue["venue_id"] for venue in venues} == {
        "campus-binjiang",
        "campus-small",
        "campus-walk",
        "lab-studio",
        "factory-demo",
        "high-speed-hetero",
    }
    assert all(venue["owner_user_id"] is None for venue in venues)
    scenes = as_alice.get("/api/v1/twin/scenes").json()["bundles"]
    assert len(scenes) == 12 and all(scene["owner_user_id"] is None for scene in scenes)
    profiles = as_alice.get("/api/v1/twin/terminology").json()["profiles"]
    assert {profile["profile"]["profile_id"] for profile in profiles} == {
        "canonical",
        "campus-binjiang",
        "lab-workbench",
        "subject-4-3gpp",
        "high-speed-hetero",
    }
    lab = as_alice.get(f"/api/v1/twin/venues/lab-studio/versions/{LAB_VERSION}").json()
    assert lab["venue"]["site_boundary"]["locked_node_ids"] == ["rru-live-1", "rru-live-2"]
    assert lab["sha256"] == sha256_canonical(lab["venue"])


def test_the_gateway_starts_on_a_store_seeded_with_an_earlier_scene_under_a_shipped_name(
    store: SqliteArtifactStore, accounts: Accounts, caplog: pytest.LogCaptureFixture
) -> None:
    """A scene of the library is kept and never replaced. A store seeded by an earlier build
    therefore holds that build's scene under the name this build ships a changed scene under —
    the park's terminals move now, where they stood still — and refuses the shipped one. The
    gateway says which scene it could not store and why, starts all the same, still reads the
    earlier scene under that name, and puts the rest of what the platform ships into the store.

    The earlier scene is the shipped one under another description: all the store can tell of a
    scene is its name, its content and that it is the platform's own, with no owner.
    """
    catalog = build_builtin_catalog()
    venue, shipped = park_of(catalog)
    earlier = shipped.model_copy(update={"description": "上一版交付的滨江科创园场景。"})
    with TwinStore(store) as twin:
        twin.save_venue(venue)
        twin.save_scene_bundle(earlier)

    with caplog.at_level(logging.WARNING, logger="wsim.gateway.service"):
        service = open_service(store)
    try:
        assert service.twin_store.get_scene_bundle(shipped.bundle_id) == earlier
        assert service.twin_store.get_scene_bundle_record(shipped.bundle_id).owner_user_id is None
        # The scene after the refused one in the catalog, and every vocabulary, are stored too.
        assert [item.bundle_id for item in service.twin_store.list_scene_bundles()] == sorted(
            bundle.bundle_id for bundle in catalog.bundles
        )
        assert len(service.twin_store.list_venues()) == len(catalog.venues)
        assert len(service.twin_store.list_terminology_profiles()) == len(catalog.profiles)
        client = TestClient(
            create_gateway_app(service=service), headers=bearer(store, accounts.alice)
        )
        read = client.get(f"/api/v1/twin/scenes/{shipped.bundle_id}")
        assert read.status_code == 200, read.text
        assert read.json()["bundle"] == earlier.model_dump(mode="json")
        assert read.json()["owner_user_id"] is None and read.json()["sha256"] == sha256_canonical(
            earlier
        )
    finally:
        service.close()

    [said] = warnings_of(caplog)
    assert shipped.bundle_id in said
    assert sha256_canonical(earlier) in said and sha256_canonical(shipped) in said


def test_the_gateway_starts_when_a_user_s_scene_stands_under_a_shipped_name(
    store: SqliteArtifactStore, accounts: Accounts, caplog: pytest.LogCaptureFixture
) -> None:
    """A user may have saved a scene of their own under the name the platform only now ships a
    scene under. The user's scene is kept, as anyone's is, and the gateway says whose scene
    stands in the way as it starts without the shipped one under that name."""
    catalog = build_builtin_catalog()
    venue, shipped = park_of(catalog)
    alice = accounts.alice
    mine = shipped.model_copy(update={"description": "Alice 自己的滨江科创园场景。"})
    with TwinStore(store) as twin:
        twin.save_venue(venue)
        twin.save_scene_bundle(
            mine, owner_user_id=alice.user_id, requester_user_id=alice.user_id, is_admin=False
        )

    with caplog.at_level(logging.WARNING, logger="wsim.gateway.service"):
        service = open_service(store)
    try:
        record = service.twin_store.get_scene_bundle_record(
            shipped.bundle_id, requester_user_id=alice.user_id, is_admin=False
        )
        assert record.bundle == mine and record.owner_user_id == alice.user_id
        assert len(service.twin_store.list_scene_bundles()) == len(catalog.bundles)
    finally:
        service.close()

    [said] = warnings_of(caplog)
    assert shipped.bundle_id in said and alice.user_id in said


def test_a_seeded_gateway_makes_the_high_speed_preset_live(as_alice: TestClient) -> None:
    """The standard preset is twenty base stations and a thousand terminals over sixty seconds."""
    preset = as_alice.get("/api/v1/twin/presets/high-speed-heterogeneous")

    assert preset.status_code == 200, preset.text
    scenario = preset.json()["bundle"]["scenario"]
    assert len(scenario["nodes"]) == 1020 or len(scenario["nodes"]) == 1100
    assert scenario["duration_s"] == 60.0
    assert preset.json()["bundle"]["venue"]["venue_id"] == "high-speed-hetero"


def test_a_venue_version_is_stored_once_and_never_replaced(as_alice: TestClient) -> None:
    venue = small_venue(live_site=False).model_dump(mode="json")

    first = as_alice.post("/api/v1/twin/venues", json={"venue": venue})
    again = as_alice.post("/api/v1/twin/venues", json={"venue": venue})

    assert first.status_code == 201 and first.json()["owner_user_id"] is not None
    assert again.status_code == 201 and again.json()["sha256"] == first.json()["sha256"]
    changed = {**venue, "name": "Another name"}
    refused = as_alice.post("/api/v1/twin/venues", json={"venue": changed})
    envelope(refused, 409, "ARTIFACT_INTEGRITY_ERROR")


def test_a_new_version_of_a_venue_may_not_unlock_its_live_site(as_alice: TestClient) -> None:
    venue = small_venue()
    assert (
        as_alice.post(
            "/api/v1/twin/venues", json={"venue": venue.model_dump(mode="json")}
        ).status_code
        == 201
    )
    thinner = venue.model_copy(
        update={
            "version": "1.0.1",
            "site_boundary": venue.site_boundary.model_copy(update={"locked_node_ids": ()}),
        }
    )

    refused = as_alice.post("/api/v1/twin/venues", json={"venue": thinner.model_dump(mode="json")})

    body = envelope(refused, 403, "SITE_BOUNDARY_LOCKED")
    assert "bs-1" in body["details"]["violations"][0]
    audit = as_alice.get("/api/v1/audit")  # an ordinary user may not read the audit records
    assert audit.status_code == 403


def test_an_appearance_model_is_stored_by_its_digest_and_served_back(as_alice: TestClient) -> None:
    document = b'{"asset":{"version":"2.0"},"scenes":[]}'
    upload = {"filename": "lab.gltf"}

    stored = as_alice.post(
        "/api/v1/twin/venues/small-venue/gltf?filename=lab.gltf",
        content=document,
        headers={"content-type": "model/gltf+json"},
    )
    assert stored.status_code == 201, stored.text
    body = stored.json()
    assert body["sha256"] == sha256_canonical_bytes(document) and body["size_bytes"] == len(
        document
    )

    served = as_alice.get(f"/api/v1/twin/gltf/{body['sha256']}")
    assert served.status_code == 200 and served.content == document
    assert served.headers["content-type"] == "model/gltf+json"
    envelope(as_alice.get("/api/v1/twin/gltf/" + "0" * 64), 404, "RESOURCE_NOT_FOUND")
    envelope(
        as_alice.post(
            "/api/v1/twin/venues/small-venue/gltf",
            content=b"<html>not a model</html>",
            headers={"content-type": "model/gltf+json"},
        ),
        400,
        "SCHEMA_VALIDATION_ERROR",
    )
    del upload


def sha256_canonical_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def test_a_changed_scene_is_saved_under_an_id_of_its_own_and_the_library_keeps_its_copy(
    as_alice: TestClient,
) -> None:
    shipped = as_alice.get("/api/v1/twin/scenes/lab-studio-patrol-marked-walks").json()["bundle"]
    changed = {**shipped, "name": "The laboratory, as Alice sees it"}

    saved = as_alice.post("/api/v1/twin/scenes", json={"bundle": changed})

    assert saved.status_code == 201, saved.text
    kept = saved.json()
    assert kept["bundle"]["bundle_id"] != shipped["bundle_id"]
    assert kept["bundle"]["bundle_id"].startswith("lab-studio-patrol-marked-walks-")
    assert kept["owner_user_id"] is not None
    # The scene the platform ships is as it was, and still everyone's.
    again = as_alice.get("/api/v1/twin/scenes/lab-studio-patrol-marked-walks").json()
    assert again["bundle"] == shipped and again["owner_user_id"] is None
    # Saving the changed scene again finds it, under the id it was given.
    repeated = as_alice.post("/api/v1/twin/scenes", json={"bundle": kept["bundle"]})
    assert (
        repeated.status_code == 201
        and repeated.json()["bundle"]["bundle_id"] == kept["bundle"]["bundle_id"]
    )


def test_a_scene_that_moves_a_live_site_station_is_refused_and_the_refusal_is_audited(
    as_alice: TestClient, as_admin: TestClient, accounts: Any
) -> None:
    assert (
        as_alice.post(
            "/api/v1/twin/venues", json={"venue": small_venue().model_dump(mode="json")}
        ).status_code
        == 201
    )
    scene = small_scene(small_venue())
    moved = scene.model_copy(
        update={
            "scenario": scene.scenario.model_copy(
                update={
                    "nodes": {
                        **scene.scenario.nodes,
                        "bs-1": scene.scenario.nodes["bs-1"].model_copy(
                            update={"position_m": (41.0, 50.0, 8.0)}
                        ),
                    }
                }
            )
        }
    )

    refused = as_alice.post("/api/v1/twin/scenes", json={"bundle": moved.model_dump(mode="json")})

    body = envelope(refused, 403, "SITE_BOUNDARY_LOCKED")
    assert body["details"]["reason"] == "live_site_changed"
    audit = as_admin.get("/api/v1/audit", params={"action": "save_scene"}).json()
    refusal = [record for record in audit if record["user_id"] == accounts.alice.user_id][-1]
    assert refusal["outcome"] == "failure" and refusal["detail"]["reason"] == "SITE_BOUNDARY_LOCKED"


def test_a_terminology_profile_is_stored_and_read_back(as_alice: TestClient) -> None:
    profile = {
        "profile_id": "alices-words",
        "version": "1",
        "name": "Alice's words",
        "aliases": {"terminal node": [" handset "]},
    }

    saved = as_alice.post("/api/v1/twin/terminology", json={"profile": profile})

    assert saved.status_code == 201, saved.text
    # The term is kept under one key however it is spelled; a label is kept as it was given.
    assert saved.json()["profile"]["aliases"] == {"terminal node": [" handset "]}
    read = as_alice.get("/api/v1/twin/terminology/alices-words", params={"version": "1"})
    assert read.status_code == 200 and read.json()["sha256"] == saved.json()["sha256"]
    # A profile that calls a terminal a user is refused: the word belongs to the signed-in human.
    refused = as_alice.post(
        "/api/v1/twin/terminology",
        json={
            "profile": {**profile, "profile_id": "wrong", "aliases": {"terminal node": ["用户"]}}
        },
    )
    assert refused.status_code == 400


def test_the_engines_of_this_host_are_listed_with_whether_they_can_run(
    as_alice: TestClient,
) -> None:
    offered = {
        item["backend"]: item for item in as_alice.get("/api/v1/twin/engines").json()["backends"]
    }

    assert set(offered) == {"python_ref", "ns3_5g_lena"}
    assert offered["python_ref"]["available"] is True
    assert offered["ns3_5g_lena"]["available"] is False
    assert offered["ns3_5g_lena"]["reason"] == "not_configured"


def test_a_session_asking_for_an_engine_this_host_cannot_run_is_refused(
    as_alice: TestClient,
) -> None:
    venue = small_venue(live_site=False)
    as_alice.post("/api/v1/twin/venues", json={"venue": venue.model_dump(mode="json")})
    scene = small_scene(venue)

    refused = as_alice.post(
        "/api/v1/twin/sessions",
        json={"bundle": scene.model_dump(mode="json"), "engine_backend": "ns3_5g_lena"},
    )

    envelope(refused, 503, "ENGINE_UNAVAILABLE")


def test_the_field_dictionary_is_read_from_the_models_and_the_trace_schemas(
    as_alice: TestClient,
) -> None:
    dictionary = as_alice.get("/api/v1/twin/data-dictionary").json()

    sources = {source["source_id"]: source for source in dictionary["sources"]}
    assert set(sources) >= {
        "engine_manifest",
        "packet_trace",
        "event_trace",
        "playback_frame",
        "realtime_event",
    }
    assert dictionary["engine_capability_api"] == "1.0.0"
    paths = {(field["source_id"], field["path"]) for field in dictionary["fields"]}
    assert ("packet_trace", "effective_sinr_db") in paths
    assert ("playback_frame", "terminals[].rsrp_dbm") in paths
    assert ("realtime_event", "events[].payload") in paths
    assert any(path.startswith("knobs.node.enabled") for _, path in paths)
    units = {
        field["path"]: field["unit"]
        for field in dictionary["fields"]
        if field["source_id"] == "event_trace"
    }
    assert units["sim_time_s"] == "s"
    for source in sources.values():
        assert source["field_count"] == sum(
            1 for field in dictionary["fields"] if field["source_id"] == source["source_id"]
        )


def test_an_algorithm_registered_over_http_is_listed_and_run_at_once(
    as_admin: TestClient, as_alice: TestClient
) -> None:
    from wsim.contracts import PluginManifest

    manifest = PluginManifest(
        plugin_id="tests.http_benchmark",
        version="0.1.0",
        kind=PluginKind.ALGORITHM_BENCHMARK,
        entrypoint="test_twin_services.http_benchmark_plugin:HttpBenchmark",
        config_schema={"type": "object", "additionalProperties": False, "properties": {}},
        dependencies_lock_hash=sha256_canonical({}),
    )
    assert "tests.http_benchmark" not in {
        a["algorithm_id"] for a in as_alice.get("/api/v1/twin/algorithms").json()["algorithms"]
    }

    registered = as_admin.post(
        "/api/v1/twin/algorithms/register", json={"manifest": manifest.model_dump(mode="json")}
    )

    assert registered.status_code == 201, registered.text
    offered = {
        a["algorithm_id"]: a for a in as_alice.get("/api/v1/twin/algorithms").json()["algorithms"]
    }
    assert offered["tests.http_benchmark"]["name"] == "The benchmark registered over HTTP"
    run = as_alice.post(
        "/api/v1/twin/algorithms/run", json={"algorithm_id": "tests.http_benchmark"}
    )
    assert run.status_code == 200, run.text
    assert run.json()["result"]["metrics"]["answer"]["value"] == 42
    assert run.json()["result"]["algorithm_version"] == "0.1.0"
    # Registering is an Administrator's alone.
    envelope(
        as_alice.post(
            "/api/v1/twin/algorithms/register", json={"manifest": manifest.model_dump(mode="json")}
        ),
        403,
        "FORBIDDEN",
    )


def test_the_built_in_algorithms_are_run_and_compared_over_http(as_alice: TestClient) -> None:
    listed = as_alice.get("/api/v1/twin/algorithms").json()["algorithms"]
    ids = [item["algorithm_id"] for item in listed]
    assert mc_fm_manifest().plugin_id in ids

    one = as_alice.post(
        "/api/v1/twin/algorithms/run",
        json={"algorithm_id": mc_fm_manifest().plugin_id, "params": {"samples": 30}},
    )
    both = as_alice.post("/api/v1/twin/algorithms/compare", json={"algorithm_ids": ids[:2]})

    assert one.status_code == 200, one.text
    assert one.json()["result"]["provenance"] == "demo_script_reference"
    assert [step["status"] for step in one.json()["result"]["pipeline"]] == ["succeeded"] * 4
    assert both.status_code == 200 and len(both.json()["results"]) == 2
    envelope(
        as_alice.post("/api/v1/twin/algorithms/run", json={"algorithm_id": "nobody"}),
        404,
        "RESOURCE_NOT_FOUND",
    )
    envelope(
        as_alice.post(
            "/api/v1/twin/algorithms/run",
            json={"algorithm_id": mc_fm_manifest().plugin_id, "params": {"nope": 1}},
        ),
        400,
        "SCHEMA_VALIDATION_ERROR",
    )


# --------------------------------------------------------------------------
# The Live Site boundary
# --------------------------------------------------------------------------


@pytest.fixture
def lab_session(as_alice: TestClient) -> dict[str, Any]:
    """A session of Alice's on a small venue whose station ``bs-1`` and wall belong to a Live
    Site."""
    return open_small_session(as_alice)


def test_switching_off_a_live_site_station_is_refused_on_every_route_and_audited(
    as_alice: TestClient, as_admin: TestClient, accounts: Any, lab_session: dict[str, Any]
) -> None:
    session_id = lab_session["session_id"]
    run = base_run_of(as_alice, session_id)
    run_id = run["result"]["run_id"]
    for patch in (
        {"target_kind": "node", "target_id": "bs-1", "field": "enabled", "value": False},
        {
            "target_kind": "radio_interface",
            "target_id": "bs-1/rf0",
            "field": "tx_power_dbm",
            "value": 40.0,
        },
        {
            "target_kind": "node",
            "target_id": "bs-1",
            "field": "position_m",
            "value": [41.0, 50.0, 8.0],
        },
        {"target_kind": "obstacle", "target_id": "wall", "op": "remove"},
    ):
        edit = {
            "session_id": session_id,
            "edit_seq": 1,
            "base_run_id": run_id,
            "edit_time_s": 0.5,
            "delta_patch": [patch],
        }
        for route in ("estimate", "recompute"):
            body = envelope(
                as_alice.post(f"/api/v1/twin/sessions/{session_id}/{route}", json=edit),
                403,
                "SITE_BOUNDARY_LOCKED",
            )
            assert body["details"]["reason"] == "live_site_changed"
    # Nothing of the session moved: no edit was taken, and no job was made.
    assert as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()["latest_edit_seq"] is None
    audit = as_admin.get("/api/v1/audit", params={"action": "recompute_twin_session"}).json()
    assert [record for record in audit if record["user_id"] == accounts.alice.user_id] == []
    refusals = as_admin.get("/api/v1/audit").json()
    refused = [
        record
        for record in refusals
        if record["user_id"] == accounts.alice.user_id and record["outcome"] == "failure"
    ]
    assert len(refused) == 8 and all(
        record["detail"]["reason"] == "SITE_BOUNDARY_LOCKED" for record in refused
    )


def test_restoring_the_live_site_reports_it_as_the_factory_default(
    as_alice: TestClient, lab_session: dict[str, Any]
) -> None:
    session_id = lab_session["session_id"]

    restored = as_alice.post(f"/api/v1/twin/sessions/{session_id}/restore-site")

    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["restored_node_ids"] == ["bs-1"]
    assert body["at_factory_default"] is True and body["changed"] is False
    assert body["live_site_snapshot_sha256"] == body["factory_default_snapshot_sha256"]
    envelope(
        as_alice.post(
            "/api/v1/twin/sessions/{session_id}/restore-site".replace(
                "{session_id}", "twin-nowhere"
            )
        ),
        404,
        "RESOURCE_NOT_FOUND",
    )


def test_a_recommendation_never_offers_to_switch_off_a_live_site_station(
    as_alice: TestClient, lab_session: dict[str, Any]
) -> None:
    session_id = lab_session["session_id"]

    answer = as_alice.post("/api/v1/twin/recommend-stations", json={"session_id": session_id})
    refused = as_alice.post(
        "/api/v1/twin/recommend-stations",
        json={"session_id": session_id, "candidate_station_ids": ["bs-1"]},
    )

    assert answer.status_code == 200, answer.text
    assert all("bs-1" in candidate["station_ids"] for candidate in answer.json()["candidates"])
    body = envelope(refused, 403, "SITE_BOUNDARY_LOCKED")
    assert body["details"]["violations"] == ["bs-1"]


# --------------------------------------------------------------------------
# A live edit: taken, superseded, resumed
# --------------------------------------------------------------------------


def runtime_edit(
    session_id: str, base_run_id: str, edit_seq: int, at_s: float, **patch: Any
) -> dict[str, Any]:
    change = {
        "target_kind": "node",
        "target_id": "bs-2",
        "field": "enabled",
        "value": False,
        **patch,
    }
    return {
        "session_id": session_id,
        "edit_seq": edit_seq,
        "base_run_id": base_run_id,
        "edit_time_s": at_s,
        "delta_patch": [change],
    }


def test_a_runtime_edit_is_recomputed_from_the_nearest_checkpoint_before_it(
    as_alice: TestClient, lab_session: dict[str, Any]
) -> None:
    session_id = lab_session["session_id"]
    base = base_run_of(as_alice, session_id)
    base_run_id = base["result"]["run_id"]
    assert [checkpoint["sim_time_s"] for checkpoint in base["result"]["checkpoints"]] == [1.0]

    taken = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/recompute",
        json=runtime_edit(session_id, base_run_id, 1, 1.5),
    )

    assert taken.status_code == 202, taken.text
    body = taken.json()
    assert body["resumed_from_s"] == 1.0 and body["superseded_job_ids"] == []
    assert body["estimate"]["is_estimate"] is True and body["estimate"]["coverage_ratio"] == 1.0
    job = wait_for_job(as_alice, body["job_id"])
    assert job["status"] == "succeeded", job
    assert job["result"]["resumed_from_s"] == 1.0
    run_id = job["result"]["run_id"]
    manifest = as_alice.get(f"/api/v1/runs/{run_id}").json()["manifest"]
    assert manifest["parent_run_id"] == base_run_id
    assert (
        manifest["engine_backend"] == "python_ref" and manifest["venue_ref"] == "small-venue@1.0.0"
    )
    assert manifest["window_ms"] == 100
    # The edit was applied at its moment, and is on the run's control log.
    log = as_alice.get(f"/api/v1/runs/{run_id}/control-decisions").json()
    entries = [entry for entry in log["entries"] if entry["stage_name"] == "twin_live_edit"]
    assert [entry["sim_time_s"] for entry in entries] == [1.5]  # applied once, at its moment
    assert entries[0]["actions"][0]["knob_writes"] == {"node.enabled": False}
    # The session now shows that run, and the edit is on record.
    session = as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()
    assert (session["latest_edit_seq"], session["base_run_id"]) == (1, run_id)
    status = as_alice.get(f"/api/v1/twin/sessions/{session_id}/recompute/1").json()
    assert (status["status"], status["run_id"], status["resumed_from_s"]) == (
        "succeeded",
        run_id,
        1.0,
    )


def test_an_edit_to_the_layout_of_the_scene_starts_the_run_again(
    as_alice: TestClient, lab_session: dict[str, Any]
) -> None:
    session_id = lab_session["session_id"]
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]
    edit = runtime_edit(
        session_id,
        base_run_id,
        1,
        1.5,
        target_kind="node",
        target_id="ue-2",
        field="position_m",
        value=[150.0, 50.0, 1.5],
    )

    taken = as_alice.post(f"/api/v1/twin/sessions/{session_id}/recompute", json=edit)

    assert taken.status_code == 202, taken.text
    assert taken.json()["resumed_from_s"] is None
    job = wait_for_job(as_alice, taken.json()["job_id"])
    assert job["status"] == "succeeded", job
    manifest = as_alice.get(f"/api/v1/runs/{job['result']['run_id']}").json()["manifest"]
    assert manifest["parent_run_id"] is None
    assert (
        manifest["build_plan_digest"]
        != as_alice.get(f"/api/v1/runs/{base_run_id}").json()["manifest"]["build_plan_digest"]
    )
    assert [checkpoint["sim_time_s"] for checkpoint in job["result"]["checkpoints"]] == [1.0]


def test_an_edit_that_a_later_one_superseded_is_refused_and_cancels_nothing(
    as_alice: TestClient, lab_session: dict[str, Any]
) -> None:
    session_id = lab_session["session_id"]
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]
    assert (
        as_alice.post(
            f"/api/v1/twin/sessions/{session_id}/recompute",
            json=runtime_edit(session_id, base_run_id, 2, 1.0),
        ).status_code
        == 202
    )
    job_of_edit_2 = as_alice.get(f"/api/v1/twin/sessions/{session_id}/recompute/2").json()["job_id"]

    refused = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/recompute",
        json=runtime_edit(session_id, base_run_id, 1, 1.5),
    )

    body = envelope(refused, 422, "SEMANTIC_VALIDATION_ERROR")
    assert body["details"]["reason"] == "superseded_edit"
    assert as_alice.get(f"/api/v1/jobs/{job_of_edit_2}").json()["status"] in (
        "pending",
        "running",
        "succeeded",
    )
    envelope(
        as_alice.post(
            f"/api/v1/twin/sessions/{session_id}/estimate",
            json={**runtime_edit(session_id, base_run_id, 3, 0.5), "session_id": "twin-other"},
        ),
        400,
        "SCHEMA_VALIDATION_ERROR",
    )


def test_rapid_edits_cancel_every_superseded_recompute_and_leave_the_newest(
    as_alice: TestClient, as_admin: TestClient, lab_session: dict[str, Any]
) -> None:
    """Six edits arrive together, each superseding the ones before it. Whatever order they reach
    the gateway in, every recomputation but the newest ends cancelled — each cancelled once — and
    the newest is the one that runs."""
    session_id = lab_session["session_id"]
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]
    # The scheduler is paused, so that every recomputation waits and can be superseded.
    assert as_admin.patch("/api/v1/admin/scheduler", json={"paused": True}).status_code == 200
    edits = 6
    answers: dict[int, Any] = {}
    lock = threading.Lock()
    barrier = threading.Barrier(edits)

    def send(edit_seq: int) -> None:
        barrier.wait(timeout=30.0)
        response = as_alice.post(
            f"/api/v1/twin/sessions/{session_id}/recompute",
            json=runtime_edit(session_id, base_run_id, edit_seq, 1.0 + edit_seq / 10),
        )
        with lock:
            answers[edit_seq] = response

    try:
        threads = [
            threading.Thread(target=send, args=(edit_seq,)) for edit_seq in range(1, edits + 1)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120.0)
        assert len(answers) == edits

        accepted = sorted(seq for seq, response in answers.items() if response.status_code == 202)
        assert accepted == list(range(1, edits + 1)) or accepted[-1] == edits
        for _seq, response in answers.items():
            if response.status_code != 202:
                assert response.json()["details"]["reason"] == "superseded_edit"
        newest = answers[edits].json()["job_id"]
        jobs = {
            seq: as_alice.get(f"/api/v1/jobs/{answers[seq].json()['job_id']}").json()
            for seq in accepted
        }
        # Each earlier job is cancelled, and each is named as superseded by exactly one later edit.
        # It is a later edit's answer that names a cancelled job — the newest's, usually.
        superseded = [
            job_id for seq in accepted for job_id in answers[seq].json()["superseded_job_ids"]
        ]
        cancelled = {jobs[seq]["job_id"] for seq in accepted if seq != edits}
        assert all(jobs[seq]["status"] == "cancelled" for seq in accepted if seq != edits)
        assert sorted(superseded) == sorted(cancelled)
        assert jobs[edits]["job_id"] == newest and jobs[edits]["status"] == "pending"
        assert (
            as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()["latest_edit_seq"] == edits
        )
    finally:
        as_admin.patch("/api/v1/admin/scheduler", json={"paused": False})
    finished = wait_for_job(as_alice, newest)
    assert finished["status"] == "succeeded", finished
    # Once the scheduler resumed, nothing that was cancelled came back to life. Each superseded
    # job is still cancelled, with no stage a worker runs written for it, and the session shows
    # the newest edit's run — not that of an edit which merely waited in the queue.
    for seq in accepted:
        if seq == edits:
            continue
        job = as_alice.get(f"/api/v1/jobs/{jobs[seq]['job_id']}").json()
        assert job["status"] == "cancelled", job
        stages = {
            record["stage"]
            for record in as_alice.get(
                "/api/v1/twin/pipeline/events", params={"job_id": job["job_id"]}
            ).json()
        }
        assert not stages & {"engine_run", "analyze_verify", "archive"}, stages
    session = as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()
    assert session["latest_edit_seq"] == edits
    assert session["base_run_id"] == finished["result"]["run_id"]


def test_a_recomputation_that_is_running_when_a_later_edit_arrives_is_cancelled(
    store: SqliteArtifactStore, accounts: Any
) -> None:
    """A job already running when it is superseded is marked cancelled at once, and stops at the
    next instant the runner checks; its result is never written over the cancellation."""
    probe = EngineProbe()
    probe.gate = threading.Event()
    service = GatewayService(store, executor=RunExecutor(engine_factory=probe))
    app = create_gateway_app(service=service)
    from test_gateway_and_cli.support import make_access_token

    try:
        with TestClient(
            app, headers={"Authorization": "Bearer " + make_access_token(store, accounts.alice)}
        ) as alice:
            session_id = open_small_session(alice)["session_id"]
            queued = alice.post(f"/api/v1/twin/sessions/{session_id}/run")
            probe.gate.set()  # the base run may go
            base_run_id = wait_for_job(alice, queued.json()["job_id"])["result"]["run_id"]
            probe.gate = threading.Event()  # the next run will be held inside its first step
            first = alice.post(
                f"/api/v1/twin/sessions/{session_id}/recompute",
                json=runtime_edit(session_id, base_run_id, 1, 1.5),
            ).json()
            deadline = threading.Event()
            _wait_until(
                lambda: alice.get(f"/api/v1/jobs/{first['job_id']}").json()["status"] == "running"
            )
            del deadline

            second = alice.post(
                f"/api/v1/twin/sessions/{session_id}/recompute",
                json=runtime_edit(session_id, base_run_id, 2, 1.5),
            )

            assert second.status_code == 202, second.text
            assert second.json()["superseded_job_ids"] == [first["job_id"]]
            assert alice.get(f"/api/v1/jobs/{first['job_id']}").json()["status"] == "cancelled"
            probe.gate.set()
            stopped = wait_for_job(alice, first["job_id"])
            assert stopped["status"] == "cancelled" and stopped["result"]["reason"] == "superseded"
            assert wait_for_job(alice, second.json()["job_id"])["status"] == "succeeded"
            assert alice.get(f"/api/v1/twin/sessions/{session_id}").json()["latest_edit_seq"] == 2
    finally:
        probe.gate.set()
        service.close()


def _wait_until(condition: Callable[[], bool], *, timeout_s: float = 60.0) -> None:
    import time

    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("the gateway did not reach the expected state in time")
        time.sleep(0.01)


def test_playback_and_export_of_a_sessions_run(
    as_alice: TestClient, lab_session: dict[str, Any]
) -> None:
    run_id = base_run_of(as_alice, lab_session["session_id"])["result"]["run_id"]

    meta = as_alice.get(f"/api/v1/twin/runs/{run_id}/playback/meta")
    frames = as_alice.get(
        f"/api/v1/twin/runs/{run_id}/playback/frames", params={"from_idx": 5, "limit": 3}
    )
    detail = as_alice.get(
        f"/api/v1/twin/runs/{run_id}/playback/detail", params={"window_idx": 3, "node_id": "ue-1"}
    )

    assert meta.status_code == 200 and meta.json()["frame_count"] == 20
    assert [node["node_id"] for node in meta.json()["nodes"]] == [
        "bs-1",
        "bs-2",
        "jam",
        "ue-1",
        "ue-2",
    ]
    assert [frame["window_index"] for frame in frames.json()["frames"]] == [5, 6, 7]
    assert frames.json()["next_from_idx"] == 8
    assert detail.status_code == 200 and detail.json()["packets"]
    envelope(
        as_alice.get(
            f"/api/v1/twin/runs/{run_id}/playback/detail",
            params={"window_idx": 99, "node_id": "ue-1"},
        ),
        404,
        "RESOURCE_NOT_FOUND",
    )
    envelope(
        as_alice.get(f"/api/v1/twin/runs/{run_id}/playback/frames", params={"limit": 0}),
        400,
        "SCHEMA_VALIDATION_ERROR",
    )
    csv = as_alice.get(f"/api/v1/twin/runs/{run_id}/export", params={"format": "csv"})
    document = as_alice.get(f"/api/v1/twin/runs/{run_id}/export", params={"format": "json"})
    manifest = as_alice.get(f"/api/v1/runs/{run_id}").json()["manifest"]
    assert csv.status_code == 200 and csv.headers["content-type"].startswith("text/csv")
    assert csv.text.splitlines()[0].startswith(
        "run_id,confidence_level,manifest_sha256,engine_backend,"
    )
    assert sha256_canonical(manifest) in csv.text and manifest["confidence_level"] in csv.text
    exported = document.json()
    assert exported["run"]["manifest_sha256"] == sha256_canonical(manifest)
    assert exported["run"]["confidence_level"] == manifest["confidence_level"]
    assert len(exported["frames"]) == 20


def test_coverage_compare_and_correlation_over_http(
    as_alice: TestClient, lab_session: dict[str, Any]
) -> None:
    session_id = lab_session["session_id"]
    run_id = base_run_of(as_alice, session_id)["result"]["run_id"]
    grid = {"bounds_m": [0.0, 200.0, 0.0, 100.0], "step_m": 20.0}

    field = as_alice.post(
        "/api/v1/twin/coverage",
        params={"session_id": session_id},
        json={"venue_id": "small-venue", "grid": grid},
    )
    quiet = as_alice.post(
        "/api/v1/twin/coverage",
        params={"bundle_id": "small-scene"},
        json={"venue_id": "small-venue", "grid": grid},
    )

    assert field.status_code == 200, field.text
    assert field.json()["source"] == "builtin_ray_caster" and len(field.json()["values"]) == 6
    delta = as_alice.post(
        "/api/v1/twin/coverage/delta",
        json={
            "current_field_id": field.json()["field_id"],
            "baseline_field_id": quiet.json()["field_id"],
        },
    )
    assert delta.status_code == 200 and delta.json()["mean_delta_db"] == 0.0
    compared = as_alice.post("/api/v1/twin/compare", json={"run_ids": [run_id, run_id]})
    assert compared.status_code == 200 and compared.json()["baseline_run_id"] == run_id
    report = as_alice.get(
        f"/api/v1/twin/runs/{run_id}/correlation",
        params={"metric": "effective_throughput_mbps", "node_id": "ue-1"},
    )
    assert report.status_code == 200 and report.json()["primary_factor"] is None
    recommended = as_alice.post("/api/v1/twin/recommend-stations", json={"session_id": session_id})
    assert recommended.status_code == 200 and recommended.json()["is_estimate"] is True
