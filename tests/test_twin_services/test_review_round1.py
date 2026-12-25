"""What the first review of T06 found, held from the wire (seam S4).

Each test here is one finding of that review: a recomputation that was cancelled while it waited
coming back to life, two edits overwriting one run, another user's private archive curve read
through an algorithm, an administrator's route importing code before refusing, the locks of a
``Live Site`` passed by, a venue id taken over by another user, an edit's engine ignored, numbers
that no grid or window can hold, spreadsheet formulas in a CSV export, and an edit that crashed
instead of being refused.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_engine_lena.conftest import HERE, StubRig, install_executable
from test_engine_lena.support import publish_outputs
from test_gateway_and_cli.support import (
    ScenarioBuilder,
    interface,
    make_access_token,
    profile,
    terminal_profile,
)

from wsim.adapters import adapter_for, ingest_asset
from wsim.contracts import (
    ArtifactIntegrityError,
    BindingMap,
    DataAlignmentPolicy,
    DataAssetKind,
    JobStageEvent,
    NodeRole,
    PluginKind,
    PluginManifest,
    RunnerState,
    sha256_canonical,
)
from wsim.contracts.twin import TwinSceneBundle
from wsim.gateway import GatewayService, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.scheduler.pipeline import export_stage_events
from wsim.store import SqliteArtifactStore

from .support import (
    base_run_of,
    envelope,
    open_small_session,
    small_scene,
    small_venue,
    wait_for_job,
)
from .test_gateway_twin import runtime_edit

SCHEDULER = "/api/v1/admin/scheduler"
#: The stages a worker runs once it has claimed a job. The two before them — ``gateway_ingest``,
#: and ``compile_validate`` with ``materialize`` — are written while the request that submits the
#: job is answered, before there is a job waiting in the queue.
WORKER_STAGES = {"engine_run", "analyze_verify", "archive"}


def stage_events(client: TestClient, job_id: str) -> list[dict[str, Any]]:
    answer: list[dict[str, Any]] = client.get(
        "/api/v1/twin/pipeline/events", params={"job_id": job_id}
    ).json()
    return answer


def audit_of(client: TestClient, action: str) -> list[dict[str, Any]]:
    """The audit records of one action, newest first."""
    answer: list[dict[str, Any]] = client.get("/api/v1/audit", params={"action": action}).json()
    return answer


# --------------------------------------------------------------------------
# 1. A cancelled recomputation never comes back to life
# --------------------------------------------------------------------------


def test_a_recomputation_cancelled_while_it_waited_is_never_run_when_the_scheduler_resumes(
    as_alice: TestClient, as_admin: TestClient
) -> None:
    """Edit 1 waits behind a paused scheduler; edit 2 supersedes it. Resuming the scheduler must
    not run edit 1's job: it stays cancelled, has no call record written for it after it was
    cancelled, and never becomes the session's run."""
    session_id = open_small_session(as_alice)["session_id"]
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]
    as_admin.patch(SCHEDULER, json={"paused": True})
    first = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/recompute",
        json=runtime_edit(session_id, base_run_id, 1, 1.0),
    ).json()
    second = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/recompute",
        json=runtime_edit(session_id, base_run_id, 2, 1.1),
    ).json()
    assert second["superseded_job_ids"] == [first["job_id"]]
    recorded_before_resume = stage_events(as_alice, first["job_id"])
    assert as_alice.get(f"/api/v1/jobs/{first['job_id']}").json()["status"] == "cancelled"

    as_admin.patch(SCHEDULER, json={"paused": False})
    newest = wait_for_job(as_alice, second["job_id"])

    assert newest["status"] == "succeeded", newest
    superseded = as_alice.get(f"/api/v1/jobs/{first['job_id']}").json()
    assert superseded["status"] == "cancelled"
    assert superseded["result"]["reason"] == "superseded"
    # Nothing was written for the superseded job once it was cancelled: no stage a worker runs.
    assert stage_events(as_alice, first["job_id"]) == recorded_before_resume
    assert not {record["stage"] for record in recorded_before_resume} & WORKER_STAGES
    session = as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()
    assert session["base_run_id"] == newest["result"]["run_id"]
    assert session["latest_edit_seq"] == 2


# --------------------------------------------------------------------------
# 2. Two edits that continue the same run each get a run of their own
# --------------------------------------------------------------------------


def power_edit(
    session_id: str, base_run_id: str, edit_seq: int, tx_power_dbm: float
) -> dict[str, Any]:
    return runtime_edit(
        session_id,
        base_run_id,
        edit_seq,
        1.5,
        target_kind="radio_interface",
        target_id="bs-2/rf0",
        field="tx_power_dbm",
        value=tx_power_dbm,
    )


def test_two_edits_that_continue_the_same_run_each_get_a_run_of_their_own(
    as_alice: TestClient, service: GatewayService
) -> None:
    """Both edits continue the session's first run from its checkpoint, so they share a plan, a
    seed and a parent. Each must still archive a run of its own: the first must not be overwritten
    by the second, and their call records must not be mixed."""
    session_id = open_small_session(as_alice)["session_id"]
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]

    first = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/recompute",
        json=power_edit(session_id, base_run_id, 1, -25.0),
    )

    assert first.status_code == 202, first.text
    first_job = wait_for_job(as_alice, first.json()["job_id"])
    assert first_job["status"] == "succeeded", first_job
    # The second edit continues the same first run, not the first edit's: both go on from one
    # checkpoint of one run, and so share everything a run id is made of.
    second = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/recompute",
        json=power_edit(session_id, base_run_id, 2, 40.0),
    )

    assert second.status_code == 202, second.text
    jobs = [first_job, wait_for_job(as_alice, second.json()["job_id"])]
    assert [job["status"] for job in jobs] == ["succeeded", "succeeded"], jobs
    first_run, second_run = (job["result"]["run_id"] for job in jobs)
    assert first_run != second_run
    manifests = [
        as_alice.get(f"/api/v1/runs/{run}").json()["manifest"] for run in (first_run, second_run)
    ]
    assert [m["parent_run_id"] for m in manifests] == [base_run_id, base_run_id]
    assert [m["runner_state"] for m in manifests] == ["succeeded", "succeeded"]
    for job, run in zip(jobs, (first_run, second_run), strict=True):
        records = as_alice.get("/api/v1/twin/pipeline/events", params={"run_id": run}).json()
        assert {record["job_id"] for record in records} == {job["job_id"]}
        assert records[-1]["response_summary"]["run_id"] == run
    # Both edits were made to the second station's Radio Interface, which shares its profile with
    # the first — a station the venue's Live Site locks. The edit reaches the second station alone.
    scenario = service.twin_store.get_session(session_id).scene.scenario
    assert scenario.node_profiles["station"].interfaces[0].tx_power_dbm == 30.0
    edited = scenario.node_profiles[scenario.nodes["bs-2"].profile_id]
    assert edited.interfaces[0].tx_power_dbm == 40.0


def test_an_edit_that_changes_a_user_s_own_venue_names_the_new_version_as_it_is_stored(
    as_alice: TestClient,
) -> None:
    """An edit that adds an obstacle makes a new version of the venue. The session's scene names
    that version by the digest the store keeps it under, so that the scene and the venue agree.

    The venue has a ``Live Site`` whose factory default is named by a digest, and that digest was
    taken over the venue's first version: a later version of the same place, with the site as it
    was, is still measured against it, and is not refused as if the site had changed."""
    session_id = open_small_session(as_alice)["session_id"]
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]
    edit = {
        "session_id": session_id,
        "edit_seq": 1,
        "base_run_id": base_run_id,
        "edit_time_s": 1.0,
        "delta_patch": [
            {
                "target_kind": "obstacle",
                "target_id": "shed",
                "op": "add",
                "value": {
                    "obstacle_id": "shed",
                    "name": "a shed",
                    "shape": "box",
                    "position_m": [120.0, 60.0, 1.5],
                    "size_m": [6.0, 4.0, 3.0],
                    "rotation_deg": [0.0, 0.0, 0.0],
                    "footprint_m": None,
                    "material": "concrete",
                    "attenuation_db": 6.0,
                    "editable": True,
                    "site_locked": False,
                },
            }
        ],
    }

    taken = as_alice.post(f"/api/v1/twin/sessions/{session_id}/recompute", json=edit)

    assert taken.status_code == 202, taken.text
    assert wait_for_job(as_alice, taken.json()["job_id"])["status"] == "succeeded"
    session = as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()
    assert session["venue"]["venue_id"] == "small-venue"
    assert session["venue"]["version"] != "1.0.0"
    stored = as_alice.get(
        f"/api/v1/twin/venues/{session['venue']['venue_id']}/versions/{session['venue']['version']}"
    ).json()
    assert stored["sha256"] == session["venue"]["sha256"]
    assert "shed" in [obstacle["obstacle_id"] for obstacle in stored["venue"]["obstacles"]]


def test_a_finished_run_is_not_replaced_by_one_that_was_cancelled_or_by_other_content(
    store: SqliteArtifactStore,
) -> None:
    """A run's record is kept once it has succeeded: a later attempt at the same run that was
    cancelled, or that computed something else, is refused and leaves the record as it was."""
    from test_gateway_and_cli.support import plain_link

    manifest = RunExecutor().run_scenario(plain_link(duration_s=0.2), store)

    cancelled = manifest.model_copy(update={"runner_state": RunnerState.CANCELLED})
    other = manifest.model_copy(update={"termination_reason": "something else"})
    for refused in (cancelled, other):
        with pytest.raises(ArtifactIntegrityError):
            store.save_run_manifest(refused)
    assert store.get_run_manifest(manifest.run_id) == manifest
    store.save_run_manifest(manifest)  # the very same record is kept as it is
    assert store.get_run_manifest(manifest.run_id) == manifest


# --------------------------------------------------------------------------
# 3. Another user's archive curve is not read by an algorithm
# --------------------------------------------------------------------------


def upload_archive(client: TestClient, asset_id: str) -> str:
    """Upload a queue-model archive as the client's asset; return the digest of its content."""
    rows = [
        {"window_index": index, "queue_depth_packets": round(4.0 + (index % 9) / 4.0, 3)}
        for index in range(250)
    ]
    uploaded = client.post(
        "/api/v1/assets",
        data={
            "adapter": "archive_curve",
            "asset_id": asset_id,
            "version": "1",
            "binding_map": "{}",
        },
        files={"file": (f"{asset_id}.json", json.dumps(rows).encode(), "application/json")},
    )
    assert uploaded.status_code == 201, uploaded.text
    return str(uploaded.json()["sha256"])


def test_another_users_private_archive_curve_is_not_found_through_the_algorithms(
    as_alice: TestClient, as_bob: TestClient, as_admin: TestClient, store: SqliteArtifactStore
) -> None:
    from plugins_examples.twin_algorithms import RA_CTC

    digest = upload_archive(as_alice, "alices-queue")

    for named in (digest, "alices-queue@1"):
        request = {
            "algorithm_id": RA_CTC,
            "input": {"dataset_uri": named, "dataset_sha256": digest},
        }
        refused = as_bob.post("/api/v1/twin/algorithms/run", json=request)
        envelope(refused, 404, "RESOURCE_NOT_FOUND")
        compared = as_bob.post(
            "/api/v1/twin/algorithms/compare",
            json={"algorithm_ids": [RA_CTC], "input": request["input"]},
        )
        envelope(compared, 404, "RESOURCE_NOT_FOUND")

    own = as_alice.post(
        "/api/v1/twin/algorithms/run",
        json={"algorithm_id": RA_CTC, "input": {"dataset_uri": digest, "dataset_sha256": digest}},
    )
    assert own.status_code == 200, own.text
    assert own.json()["result"]["provenance"] == "archive_curve"

    # An asset that belongs to nobody is the administrators': an ordinary user does not find it.
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as work:
        raw = Path(work) / "platform-queue.json"
        raw.write_text(
            json.dumps([{"window_index": i, "queue_depth_packets": 1.0} for i in range(5)])
        )
        platform = ingest_asset(
            adapter_for(DataAssetKind.ARCHIVE_CURVE),
            str(raw),
            "platform-queue",
            "1",
            BindingMap(),
            DataAlignmentPolicy(),
            store,
        )
    request = {
        "algorithm_id": RA_CTC,
        "input": {"dataset_uri": platform.sha256, "dataset_sha256": platform.sha256},
    }
    envelope(as_bob.post("/api/v1/twin/algorithms/run", json=request), 404, "RESOURCE_NOT_FOUND")
    assert as_admin.post("/api/v1/twin/algorithms/run", json=request).status_code == 200


# --------------------------------------------------------------------------
# 4. An administrator's route refuses before it imports anything
# --------------------------------------------------------------------------


def test_registering_an_algorithm_is_refused_before_anything_is_imported(
    as_alice: TestClient, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Registering an algorithm loads a module into the gateway's process. For someone who is not
    an Administrator that must never get as far as the import."""
    from pathlib import Path

    marker = Path(tmp_path) / "the-module-was-imported"
    package = Path(tmp_path) / "review_probe"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "plugin.py").write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('imported', encoding='utf-8')\n\n\n"
        "class Probe:\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    manifest = PluginManifest(
        plugin_id="tests.review_probe",
        version="0.1.0",
        kind=PluginKind.ALGORITHM_BENCHMARK,
        entrypoint="review_probe.plugin:Probe",
        config_schema={"type": "object", "additionalProperties": False, "properties": {}},
        dependencies_lock_hash=sha256_canonical({}),
    )

    refused = as_alice.post(
        "/api/v1/twin/algorithms/register",
        json={
            "manifest": manifest.model_dump(mode="json"),
            "entrypoint": "review_probe.plugin:Probe",
        },
    )

    envelope(refused, 403, "FORBIDDEN")
    assert not marker.exists()
    assert "tests.review_probe" not in {
        item["algorithm_id"]
        for item in as_alice.get("/api/v1/twin/algorithms").json()["algorithms"]
    }


# --------------------------------------------------------------------------
# 5. The locks of a Live Site hold on every route
# --------------------------------------------------------------------------


def test_a_new_version_of_a_venue_may_not_change_a_locked_obstacle(
    as_alice: TestClient, as_admin: TestClient, accounts: Any
) -> None:
    venue = small_venue()
    assert (
        as_alice.post(
            "/api/v1/twin/venues", json={"venue": venue.model_dump(mode="json")}
        ).status_code
        == 201
    )
    wall = venue.obstacles[0]
    assert wall.obstacle_id == "wall"
    site = venue.site_boundary
    changes: dict[str, Any] = {
        "no factory digest": site.model_copy(update={"factory_default_snapshot_sha256": None}),
        "another factory digest": site.model_copy(
            update={"factory_default_snapshot_sha256": "0" * 64}
        ),
        "another boundary statement": site.model_copy(
            update={"boundary_statement": "anything goes"}
        ),
    }
    for index, (_kind, changed) in enumerate(changes.items()):
        new_version = venue.model_copy(
            update={"version": f"2.0.{index + 1}", "site_boundary": changed}
        )

        refused = as_alice.post(
            "/api/v1/twin/venues", json={"venue": new_version.model_dump(mode="json")}
        )

        envelope(refused, 403, "SITE_BOUNDARY_LOCKED")
    changes = {
        "moved": wall.model_copy(update={"position_m": (101.0, 50.0, 2.0)}),
        "resized": wall.model_copy(update={"size_m": (1.0, 40.0, 5.0)}),
        "thinner": wall.model_copy(update={"attenuation_db": 3.0}),
        "renamed": wall.model_copy(update={"name": "a wall that is not the site's"}),
    }
    for index, (kind, changed) in enumerate(changes.items()):
        new_version = venue.model_copy(
            update={"version": f"1.0.{index + 1}", "obstacles": (changed,)}
        )

        refused = as_alice.post(
            "/api/v1/twin/venues", json={"venue": new_version.model_dump(mode="json")}
        )

        body = envelope(refused, 403, "SITE_BOUNDARY_LOCKED")
        assert "wall" in " ".join(body["details"]["violations"]), kind
    refusals = [
        record
        for record in audit_of(as_admin, "save_venue")
        if record["user_id"] == accounts.alice.user_id
    ]
    assert len(refusals) == 7
    assert all(record["outcome"] == "failure" for record in refusals)
    # A new version that leaves the site alone is the owner's to store.
    renamed = venue.model_copy(update={"version": "2.0.0", "name": "The same place, renamed"})
    assert (
        as_alice.post(
            "/api/v1/twin/venues", json={"venue": renamed.model_dump(mode="json")}
        ).status_code
        == 201
    )


def scene_with_a_second_station_interface(
    scene: TwinSceneBundle, *, rf1_power_dbm: float
) -> TwinSceneBundle:
    """The small scene with a second Radio Interface on every station."""
    station = scene.scenario.node_profiles["station"]
    with_second = station.model_copy(
        update={"interfaces": (*station.interfaces, interface("rf1", tx_power_dbm=rf1_power_dbm))}
    )
    scenario = scene.scenario.model_copy(
        update={"node_profiles": {**scene.scenario.node_profiles, "station": with_second}}
    )
    return scene.model_copy(update={"scenario": scenario})


def test_a_scene_that_changes_a_locked_station_s_second_interface_is_refUSED(
    as_alice: TestClient, as_admin: TestClient, accounts: Any
) -> None:
    venue = small_venue()
    assert (
        as_alice.post(
            "/api/v1/twin/venues", json={"venue": venue.model_dump(mode="json")}
        ).status_code
        == 201
    )
    scene = small_scene(venue)
    baseline = scene_with_a_second_station_interface(scene, rf1_power_dbm=27.0)
    assert (
        as_alice.post(
            "/api/v1/twin/scenes", json={"bundle": baseline.model_dump(mode="json")}
        ).status_code
        == 201
    )
    opened = as_alice.post(
        "/api/v1/twin/sessions", json={"bundle": baseline.model_dump(mode="json")}
    )
    assert opened.status_code == 201, opened.text
    louder = scene_with_a_second_station_interface(scene, rf1_power_dbm=40.0)

    refused = as_alice.post("/api/v1/twin/scenes", json={"bundle": louder.model_dump(mode="json")})

    body = envelope(refused, 403, "SITE_BOUNDARY_LOCKED")
    assert "bs-1" in " ".join(body["details"]["violations"])
    as_session = as_alice.post(
        "/api/v1/twin/sessions", json={"bundle": louder.model_dump(mode="json")}
    )
    envelope(as_session, 403, "SITE_BOUNDARY_LOCKED")
    refusals = [
        record
        for record in audit_of(as_admin, "save_scene")
        if record["user_id"] == accounts.alice.user_id and record["outcome"] == "failure"
    ]
    assert refusals and refusals[0]["detail"]["violations"]


def moved_station(scene: TwinSceneBundle) -> TwinSceneBundle:
    """The scene with its first station — which the venue's Live Site locks — moved far away."""
    scenario = scene.scenario
    return scene.model_copy(
        update={
            "scenario": scenario.model_copy(
                update={
                    "nodes": {
                        **scenario.nodes,
                        "bs-1": scenario.nodes["bs-1"].model_copy(
                            update={"position_m": (999.0, 999.0, 99.0)}
                        ),
                    }
                }
            )
        }
    )


def refusing_refusals_of(client: TestClient, user_id: str, action: str) -> list[dict[str, Any]]:
    return [
        record
        for record in audit_of(client, action)
        if record["user_id"] == user_id
        and record["outcome"] == "failure"
        and record["detail"]["reason"] == "SITE_BOUNDARY_LOCKED"
    ]


def test_a_venue_that_locks_stations_without_naming_its_factory_default_admits_no_scene(
    as_alice: TestClient, as_admin: TestClient, accounts: Any
) -> None:
    """A venue that locks nodes of its Live Site and names no factory default for them leaves the
    gateway nothing to verify a scene against. No scene is stored for such a venue and no session
    is opened on one — not even the first scene, which would otherwise become its own baseline,
    nor a session on a scene that was never stored; both refusals are written down. A venue that
    names the digest takes the scene as it is, and refuses one that moves the locked station."""
    venue = small_venue().model_copy(
        update={
            "venue_id": "no-digest-venue",
            "site_boundary": small_venue().site_boundary.model_copy(
                update={"factory_default_snapshot_sha256": None}
            ),
        }
    )
    assert (
        as_alice.post(
            "/api/v1/twin/venues", json={"venue": venue.model_dump(mode="json")}
        ).status_code
        == 201
    )
    scene = small_scene(venue)

    for candidate in (scene, moved_station(scene)):
        refused = as_alice.post(
            "/api/v1/twin/scenes", json={"bundle": candidate.model_dump(mode="json")}
        )
        envelope(refused, 403, "SITE_BOUNDARY_LOCKED")
        refused = as_alice.post(
            "/api/v1/twin/sessions",
            json={"bundle": candidate.model_dump(mode="json"), "engine_backend": "python_ref"},
        )
        envelope(refused, 403, "SITE_BOUNDARY_LOCKED")

    alice = accounts.alice.user_id
    assert len(refusing_refusals_of(as_admin, alice, "save_scene")) == 2
    assert len(refusing_refusals_of(as_admin, alice, "open_session")) == 2
    listed = as_alice.get("/api/v1/twin/scenes", params={"venue_id": "no-digest-venue"})
    assert listed.status_code == 200 and listed.json()["bundles"] == []

    # The same place with its factory default named: the scene as it is may be stored, and one
    # that moves the locked station is refused on every route.
    named = small_venue()
    assert (
        as_alice.post(
            "/api/v1/twin/venues", json={"venue": named.model_dump(mode="json")}
        ).status_code
        == 201
    )
    intact = small_scene(named)
    assert (
        as_alice.post(
            "/api/v1/twin/scenes", json={"bundle": intact.model_dump(mode="json")}
        ).status_code
        == 201
    )
    envelope(
        as_alice.post(
            "/api/v1/twin/scenes", json={"bundle": moved_station(intact).model_dump(mode="json")}
        ),
        403,
        "SITE_BOUNDARY_LOCKED",
    )


def test_a_user_may_not_add_versions_to_a_venue_that_is_not_theirs(
    as_alice: TestClient, as_bob: TestClient
) -> None:
    open_small_session(as_alice)  # stores the venue ``small-venue`` as Alice's

    under_alices = small_venue(live_site=False).model_copy(
        update={"venue_id": "small-venue", "version": "9.9.9"}
    )
    refused = as_bob.post(
        "/api/v1/twin/venues", json={"venue": under_alices.model_dump(mode="json")}
    )

    envelope(refused, 404, "RESOURCE_NOT_FOUND")
    platform = as_bob.get("/api/v1/twin/venues/campus-binjiang/versions/1.0.0").json()["venue"]
    squat = {**platform, "version": "0.0.1-squat"}
    refused = as_bob.post("/api/v1/twin/venues", json={"venue": squat})
    envelope(refused, 403, "FORBIDDEN")
    # The platform's venue is as it was, and Alice can still add a version of her own.
    listed = as_bob.get("/api/v1/twin/venues", params={"venue_id": "campus-binjiang"}).json()
    assert [item["version"] for item in listed["venues"]] == ["1.0.0"]
    own = small_venue().model_copy(update={"version": "1.0.1"})
    assert (
        as_alice.post(
            "/api/v1/twin/venues", json={"venue": own.model_dump(mode="json")}
        ).status_code
        == 201
    )


def test_a_user_s_edit_that_changes_a_platform_venue_makes_that_user_s_own_copy(
    as_alice: TestClient,
) -> None:
    """A user editing an obstacle of a venue the platform ships must neither change what everyone
    is shown nor be stopped from editing: the edit is made in a copy of the venue that is theirs."""
    scene = as_alice.get("/api/v1/twin/scenes/campus-small-walk").json()["bundle"]
    opened = as_alice.post("/api/v1/twin/sessions", json={"bundle": scene})
    assert opened.status_code == 201, opened.text
    session_id = opened.json()["session_id"]
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]
    edit = runtime_edit(
        session_id,
        base_run_id,
        1,
        1.0,
        target_kind="obstacle",
        target_id="b-center",
        field="attenuation_db",
        value=30.0,
    )

    taken = as_alice.post(f"/api/v1/twin/sessions/{session_id}/recompute", json=edit)

    assert taken.status_code == 202, taken.text
    job = wait_for_job(as_alice, taken.json()["job_id"])
    assert job["status"] == "succeeded", job
    session = as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()
    copy_id = session["venue"]["venue_id"]
    assert copy_id != "campus-small" and copy_id.startswith("campus-small")
    copy = as_alice.get(
        f"/api/v1/twin/venues/{copy_id}/versions/{session['venue']['version']}"
    ).json()
    assert copy["owner_user_id"] is not None
    assert [
        obstacle["attenuation_db"]
        for obstacle in copy["venue"]["obstacles"]
        if obstacle["obstacle_id"] == "b-center"
    ] == [30.0]
    listed = as_alice.get("/api/v1/twin/venues", params={"venue_id": "campus-small"}).json()
    assert [item["version"] for item in listed["venues"]] == ["1.0.0"]

    # A second edit of the place is made in the same copy, as another version of it.
    second = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/recompute",
        json=runtime_edit(
            session_id,
            job["result"]["run_id"],
            2,
            1.5,
            target_kind="obstacle",
            target_id="b-center",
            field="attenuation_db",
            value=12.0,
        ),
    )

    assert second.status_code == 202, second.text
    assert wait_for_job(as_alice, second.json()["job_id"])["status"] == "succeeded"
    session = as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()
    assert session["venue"]["venue_id"] == copy_id
    copy_versions = as_alice.get("/api/v1/twin/venues", params={"venue_id": copy_id}).json()
    assert len(copy_versions["venues"]) == 2
    assert copy_versions["venues"][0]["owner_user_id"] is not None
    listed = as_alice.get("/api/v1/twin/venues", params={"venue_id": "campus-small"}).json()
    assert [item["version"] for item in listed["venues"]] == ["1.0.0"]


# --------------------------------------------------------------------------
# 7. An edit names the engine it will run on
# --------------------------------------------------------------------------


def test_an_edit_naming_an_engine_this_host_cannot_run_is_refUSED_and_runs_nothing(
    as_alice: TestClient,
) -> None:
    session_id = open_small_session(as_alice)["session_id"]
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]

    refused = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/recompute",
        json={**runtime_edit(session_id, base_run_id, 1, 1.0), "engine_backend": "ns3_5g_lena"},
    )

    envelope(refused, 503, "ENGINE_UNAVAILABLE")
    session = as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()
    assert session["latest_edit_seq"] is None
    envelope(
        as_alice.get(f"/api/v1/twin/sessions/{session_id}/recompute/1"), 404, "RESOURCE_NOT_FOUND"
    )


def test_an_edit_to_the_layout_of_a_session_on_the_containerized_engine_is_compiled_for_that_engine(
    tmp_path: Any,
    store: SqliteArtifactStore,
    accounts: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The two engines do not run the same primitives. An edit to the layout of a session is
    compiled for the engine the session runs on, and is refused (422) before anything is changed
    when that engine cannot run the edited scene — where the Python engine takes the same edit."""
    from test_engine_lena.support import lena_manifest

    from wsim.contracts import EngineBackendKind, VenueRoute

    rig = StubRig(
        install_executable(tmp_path / "bin" / "wsim-lena-runner", HERE / "stub_lena_runner.py"),
        tmp_path,
    )
    for name, value in rig.environment.items():
        monkeypatch.setenv(name, value)
    # This engine offers less than the Python one: it has no mobility along waypoints.
    narrower = lena_manifest().model_dump(mode="json")
    narrower["primitives"] = [
        item for item in narrower["primitives"] if item["primitive_id"] != "mob.waypoints.v1"
    ]
    rig.manifest_path.write_text(json.dumps(narrower), encoding="utf-8")
    executor = RunExecutor(lena_config=rig.config())
    service = GatewayService(store, executor=executor)
    app = create_gateway_app(service=service)
    route = VenueRoute(
        route_id="loop",
        name="A loop",
        waypoints_m=((120.0, 50.0, 1.5), (150.0, 70.0, 1.5)),
        closed_loop=True,
    )
    venue = small_venue(live_site=False).model_copy(update={"routes": (route,)})
    scene = small_scene(venue, duration_s=0.5)
    follows_route = {
        "target_kind": "node",
        "target_id": "ue-2",
        "field": "route_id",
        "value": "loop",
    }
    try:
        with TestClient(
            app, headers={"Authorization": "Bearer " + make_access_token(store, accounts.alice)}
        ) as alice:
            venue_stored = alice.post(
                "/api/v1/twin/venues", json={"venue": venue.model_dump(mode="json")}
            )
            assert venue_stored.status_code == 201, venue_stored.text
            opened = alice.post(
                "/api/v1/twin/sessions",
                json={"bundle": scene.model_dump(mode="json"), "engine_backend": "ns3_5g_lena"},
            )
            assert opened.status_code == 201, opened.text
            session_id = str(opened.json()["session_id"])
            # The stand-in engine publishes the files of a run from a directory it is told of.
            plan = executor.compile(
                scene.scenario, store, engine_backend=EngineBackendKind.NS3_5G_LENA
            )
            publish_outputs(rig.outputs, plan, scene.scenario.base_seed)
            base_run_id = wait_for_job(
                alice, alice.post(f"/api/v1/twin/sessions/{session_id}/run").json()["job_id"]
            )["result"]["run_id"]
            edit = {
                "session_id": session_id,
                "edit_seq": 1,
                "base_run_id": base_run_id,
                "edit_time_s": 0.2,
                "engine_backend": "ns3_5g_lena",
                "delta_patch": [follows_route],
            }

            refused = alice.post(f"/api/v1/twin/sessions/{session_id}/recompute", json=edit)

            envelope(refused, 422, "CAPABILITY_MISMATCH")
            assert (
                alice.get(f"/api/v1/twin/sessions/{session_id}").json()["latest_edit_seq"] is None
            )
            envelope(
                alice.get(f"/api/v1/twin/sessions/{session_id}/recompute/1"),
                404,
                "RESOURCE_NOT_FOUND",
            )
        # The same edit on a session that runs on the Python engine — which has that mobility —
        # is taken.
        with TestClient(
            app, headers={"Authorization": "Bearer " + make_access_token(store, accounts.bob)}
        ) as bob:
            bobs = small_venue(live_site=False).model_copy(
                update={"venue_id": "bobs-venue", "routes": (route,)}
            )
            assert (
                bob.post(
                    "/api/v1/twin/venues", json={"venue": bobs.model_dump(mode="json")}
                ).status_code
                == 201
            )
            opened = bob.post(
                "/api/v1/twin/sessions",
                json={"bundle": small_scene(bobs, duration_s=0.5).model_dump(mode="json")},
            )
            assert opened.status_code == 201, opened.text
            session_id = str(opened.json()["session_id"])
            base_run_id = wait_for_job(
                bob, bob.post(f"/api/v1/twin/sessions/{session_id}/run").json()["job_id"]
            )["result"]["run_id"]

            taken = bob.post(
                f"/api/v1/twin/sessions/{session_id}/recompute",
                json={
                    **edit,
                    "session_id": session_id,
                    "base_run_id": base_run_id,
                    "engine_backend": "python_ref",
                },
            )

            assert taken.status_code == 202, taken.text
    finally:
        service.close()


# --------------------------------------------------------------------------
# 8. Numbers no grid or window can hold are refused
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "grid",
    [
        {"bounds_m": [0.0, 200.0, 0.0, 100.0], "step_m": 1e-320},
        {"bounds_m": [0.0, 1e308, 0.0, 1e308], "step_m": 1.0},
        {"bounds_m": [-1e308, 1e308, 0.0, 1.0], "step_m": 1e-300},
    ],
)
def test_a_coverage_grid_that_cannot_be_evaluated_is_refUSED_rather_than_a_server_error(
    as_alice: TestClient, grid: dict[str, Any]
) -> None:
    open_small_session(as_alice, live_site=False)

    answer = as_alice.post(
        "/api/v1/twin/coverage",
        params={"bundle_id": "small-scene"},
        json={"venue_id": "small-venue", "grid": grid},
    )

    envelope(answer, 400, "SCHEMA_VALIDATION_ERROR")


def test_a_statistics_window_that_no_run_can_hold_is_refUSED_rather_than_a_server_error(
    as_alice: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from wsim.twin import replay

    session_id = open_small_session(as_alice)["session_id"]
    run_id = base_run_of(as_alice, session_id)["result"]["run_id"]
    routes = (
        f"/api/v1/twin/runs/{run_id}/playback/meta",
        f"/api/v1/twin/runs/{run_id}/playback/frames",
        f"/api/v1/twin/runs/{run_id}/playback/detail?node_id=ue-1&window_idx=0",
    )

    for route in routes:
        envelope(
            as_alice.get(route, params={"window_ms": "1" + "0" * 400}),
            400,
            "SCHEMA_VALIDATION_ERROR",
        )
        envelope(as_alice.get(route, params={"window_ms": "0"}), 400, "SCHEMA_VALIDATION_ERROR")

    # A window so short that the frames would need more cells than a playback holds is refused
    # before anything is allocated for them.
    monkeypatch.setattr(replay, "MAX_REPLAY_CELLS", 1000)
    envelope(
        as_alice.get(f"/api/v1/twin/runs/{run_id}/playback/meta", params={"window_ms": "1"}),
        400,
        "SCHEMA_VALIDATION_ERROR",
    )
    assert as_alice.get(f"/api/v1/twin/runs/{run_id}/playback/meta").status_code == 200


# --------------------------------------------------------------------------
# 9. A CSV export does not carry spreadsheet formulas
# --------------------------------------------------------------------------


def test_cells_that_a_spreadsheet_would_read_as_a_formula_are_neutralised_in_csv_exports(
    as_alice: TestClient,
) -> None:
    station = profile("station", NodeRole.GATEWAY, interface("rf0", tx_power_dbm=30.0))
    scenario = (
        ScenarioBuilder("formula-cells", duration_s=0.3)
        .with_profiles(station, terminal_profile("phone", tx_power_dbm=20.0))
        .with_node("=2+5", "station", (40.0, 50.0, 8.0))
        .with_node('\t=HYPERLINK("x")', "phone", (60.0, 50.0, 1.5))
        .with_link('\t=HYPERLINK("x")', "=2+5")
        .with_flow("up", '\t=HYPERLINK("x")', "=2+5")
        .build()
    )
    submitted = as_alice.post(
        "/api/v1/jobs",
        json={"job_kind": "single_run", "scenario": scenario.model_dump(mode="json")},
    )
    assert submitted.status_code == 201, submitted.text
    run_id = wait_for_job(as_alice, submitted.json()["job_id"])["result"]["run_id"]

    exported = as_alice.get(f"/api/v1/twin/runs/{run_id}/export", params={"format": "csv"})

    assert exported.status_code == 200, exported.text[:300]
    rows = list(csv.reader(io.StringIO(exported.text)))
    node_ids = {row[rows[0].index("node_id")] for row in rows[1:]}
    assert "'=2+5" in node_ids
    assert '\'\t=HYPERLINK("x")' in node_ids
    assert not any(node_id.startswith("=2") for node_id in node_ids)
    served = {row[rows[0].index("serving_node_id")] for row in rows[1:]} - {""}
    assert served == {"'=2+5"}
    assert not any(name.startswith("=") for name in node_ids | served)
    # The same rule holds for the pipeline's own export.
    event = JobStageEvent(
        event_id=1,
        job_id="+1",
        run_id="@cmd",
        trace_id="=1+1",
        stage="gateway_ingest",
        status="succeeded",
        api_path=" +SUM(A1)",
        started_at="2026-12-25T10:00:00.000000Z",
        finished_at="2026-12-25T10:00:00.001000Z",
        elapsed_ms=1.5,
        request_summary={"note": "=2+5"},
    )
    document = export_stage_events([event], "csv")
    header, row = list(csv.reader(io.StringIO(document.content)))[:2]
    for column in ("job_id", "run_id", "trace_id", "api_path"):
        assert (
            row[header.index(column)]
            == "'"
            + {"job_id": "+1", "run_id": "@cmd", "trace_id": "=1+1", "api_path": " +SUM(A1)"}[
                column
            ]
        )
    # A number is a number, and a summary is a document: neither is rewritten.
    assert row[header.index("elapsed_ms")] == "1.500"
    assert row[header.index("request_summary")] == json.dumps(
        {"note": "=2+5"}, sort_keys=True, ensure_ascii=False
    )


# --------------------------------------------------------------------------
# 10. An edit that cannot be made is refused, never a server error
# --------------------------------------------------------------------------


def session_with_a_steerable_terminal(as_alice: TestClient) -> str:
    """A session whose terminals have a directional antenna, so that one can be pointed."""
    venue = small_venue()
    assert (
        as_alice.post(
            "/api/v1/twin/venues", json={"venue": venue.model_dump(mode="json")}
        ).status_code
        == 201
    )
    scene = small_scene(venue)
    phone = scene.scenario.node_profiles["phone"]
    steerable = phone.model_copy(
        update={"interfaces": (interface("rf0", tx_power_dbm=20.0, antenna="ant.directional.v1"),)}
    )
    scenario = scene.scenario.model_copy(
        update={"node_profiles": {**scene.scenario.node_profiles, "phone": steerable}}
    )
    bundle = scene.model_copy(update={"scenario": scenario})
    opened = as_alice.post("/api/v1/twin/sessions", json={"bundle": bundle.model_dump(mode="json")})
    assert opened.status_code == 201, opened.text
    return str(opened.json()["session_id"])


def pointing(session_id: str, base_run_id: str, edit_seq: int, value: Any) -> dict[str, Any]:
    return runtime_edit(
        session_id,
        base_run_id,
        edit_seq,
        1.0,
        target_kind="radio_interface",
        target_id="ue-1/rf0",
        field="pointing_az_deg",
        value=value,
    )


def test_pointing_a_terminal_s_antenna_is_a_clean_edit(
    as_alice: TestClient, service: GatewayService
) -> None:
    session_id = session_with_a_steerable_terminal(as_alice)
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]

    estimated = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/estimate",
        json=pointing(session_id, base_run_id, 1, 35.0),
    )
    taken = as_alice.post(
        f"/api/v1/twin/sessions/{session_id}/recompute",
        json=pointing(session_id, base_run_id, 1, 35.0),
    )

    assert estimated.status_code == 200, estimated.text
    assert taken.status_code == 202, taken.text
    job = wait_for_job(as_alice, taken.json()["job_id"])
    assert job["status"] == "succeeded", job
    # Where the antenna looks is kept as a parameter of the antenna's own model.
    scenario = service.twin_store.get_session(session_id).scene.scenario
    antenna = scenario.node_profiles[scenario.nodes["ue-1"].profile_id].interfaces[0].antenna
    assert antenna.params["pointing_az_deg"] == 35.0


def test_pointing_an_antenna_that_cannot_be_pointed_is_refUSED_not_a_server_error(
    as_alice: TestClient,
) -> None:
    session_id = open_small_session(as_alice)["session_id"]
    base_run_id = base_run_of(as_alice, session_id)["result"]["run_id"]

    for value in (35.0, "due north"):
        for route in ("estimate", "recompute"):
            answer = as_alice.post(
                f"/api/v1/twin/sessions/{session_id}/{route}",
                json=pointing(session_id, base_run_id, 1, value),
            )
            envelope(answer, 400, "SCHEMA_VALIDATION_ERROR")
    assert as_alice.get(f"/api/v1/twin/sessions/{session_id}").json()["latest_edit_seq"] is None


@pytest.mark.parametrize(
    "patch",
    [{"max_job_workers": True}, {"paused": "yes"}, {"max_job_workers": "3"}, {"paused": 1}],
)
def test_the_scheduler_refuses_values_that_only_look_like_a_limit_or_a_switch(
    as_admin: TestClient, patch: dict[str, Any]
) -> None:
    before = as_admin.get(SCHEDULER).json()

    refused = as_admin.patch(SCHEDULER, json=patch)

    envelope(refused, 400, "SCHEMA_VALIDATION_ERROR")
    after = as_admin.get(SCHEDULER).json()
    assert (after["max_job_workers"], after["paused"]) == (
        before["max_job_workers"],
        before["paused"],
    )
