"""Seam S4: the Digital Twin from end to end, over a real gateway and the reference engine.

Six flows, each made the way the Web Console makes it, with nothing doubled:

1. a virtual site — 滨江科创园 — from its venue to a run, the three tiers of its playback, a live
   edit estimated and then recomputed, its coverage field and the change in it, and its export;
2. a real site with a Live Site connected — the laboratory — whose equipment is read and never
   changed: a change to it is refused and written down, its field is calibrated by a measured
   walk, and the site is found at its factory default;
3. live data in the Real-Time Event IDL v1: pushed over HTTP and over a WebSocket, bound to a
   node, refused when malformed, delivered to a subscriber, and kept from anyone but its owner;
4. the algorithm engines compared, a fourth one registered while the platform runs by an
   Administrator alone, a job's six stages on record, and the scheduler widened, paused and resumed;
5. the High-Speed Heterogeneous Network preset, and a request for an engine this host cannot run
   that is refused rather than run on another;
6. the built pages of the console, served by the gateway under its strict security policy.
"""

from __future__ import annotations

import csv
import io
import itertools
import json
import re
from collections import Counter
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse
from test_twin_services.support import envelope

from plugins_examples.twin_algorithms import MC_FM, RA_CTC, VI_RT
from wsim.contracts import PluginKind, PluginManifest, TwinSceneBundle, sha256_canonical
from wsim.realtime import MAX_INGEST_BYTES

from .conftest import CONSOLE_DIRECTORY, Gateway
from .extra_algorithm import ENTRYPOINT, PLUGIN_ID, PLUGIN_VERSION
from .support import (
    CAMPUS_RUN_S,
    CAMPUS_SCENE,
    LAB_RUN_S,
    LAB_SCENE,
    kinematics,
    live_edit,
    open_session,
    run_from_the_beginning,
    scene_run_for,
    wait_for_job,
)

TWIN = "/api/v1/twin"
REALTIME = "/api/v1/realtime"
SCHEDULER = "/api/v1/admin/scheduler"
PIPELINE_STAGES = [
    "gateway_ingest",
    "compile_validate",
    "materialize",
    "engine_run",
    "analyze_verify",
    "archive",
]
CONTAINERIZED_ENGINE = "ns3_5g_lena"

#: The nine routes at which the console's registry mounts the Digital Twin's pages.
CONSOLE_TWIN_ROUTES = (
    "/twin",
    "/twin/workbench",
    "/twin/playback",
    "/twin/high-speed",
    "/twin/algorithms",
    "/twin/pipeline",
    "/twin/datacenter",
    "/twin/realtime",
    "/twin/demos",
)

#: The nodes of each of the two large scenes, by the role of each one's profile. The campus has
#: five base stations, which carry its cells, and the core gateway they hand its traffic to.
CAMPUS_NODES = {"gateway": 1, "relay": 5, "terminal": 200}
CORRIDOR_NODES = {
    "gateway": 20,
    "terminal": 1_000,
    "relay": 40,
    "passive_monitor": 30,
    "jammer": 10,
}

_streams = itertools.count(1)


def stream_id() -> str:
    """The id of a stream this run of the live-data flow may call its own.

    A stream's events and counts are kept by the gateway that took them, for as long as it runs,
    and one gateway serves every run of this module's tests: a run that reused an id would begin
    with the events of the run before it.
    """
    return f"campus-live-{next(_streams)}"


def shipped_scene(client: TestClient, bundle_id: str) -> TwinSceneBundle:
    """A scene the platform ships, as the gateway answers it to ``client``."""
    answered = client.get(f"{TWIN}/scenes/{bundle_id}")
    assert answered.status_code == 200, answered.text
    return TwinSceneBundle.model_validate(answered.json()["bundle"])


def nodes_by_role(scene: TwinSceneBundle) -> Counter[str]:
    """The nodes of a scene counted by the role of each one's profile."""
    roles = {key: profile.role.value for key, profile in scene.scenario.node_profiles.items()}
    return Counter(roles[node.profile_id] for node in scene.scenario.nodes.values())


def grid_over(venue: dict[str, Any], step_m: float) -> dict[str, Any]:
    """A grid over the ground a venue covers, a point every ``step_m`` metres."""
    min_x, max_x, min_y, max_y = venue["bounds_m"][:4]
    return {"bounds_m": [min_x, max_x, min_y, max_y], "step_m": step_m}


def policies_of(answer: Any) -> dict[str, tuple[str, ...]]:
    """The directives of a response's Content-Security-Policy, each with what it allows."""
    policy = answer.headers["content-security-policy"]
    lines = [line.split() for line in policy.split(";") if line.strip()]
    return {words[0]: tuple(words[1:]) for words in lines}


def _untimed(estimate: dict[str, Any]) -> dict[str, Any]:
    """An estimate without the one field that says how long its route took on this host."""
    return {key: value for key, value in estimate.items() if key != "elapsed_ms"}


def newest_record(client: TestClient) -> int:
    """The id of the audit's newest record, or 0 before it holds any: where a test's own records
    begin."""
    newest: list[dict[str, Any]] = client.get("/api/v1/audit", params={"limit": 1}).json()
    return int(newest[0]["record_id"]) if newest else 0


def audit_newer_than(client: TestClient, cursor: int, **filters: str) -> list[dict[str, Any]]:
    """The audit's records newer than the record ``cursor``, oldest first.

    A listing holds one page of the newest records and pages backwards from there, so what one
    page holds depends on how many records were written before it: by the rest of the module, and
    by an earlier run of the same test on the gateway the module shares. A test reads its own
    records from where they begin instead, whatever lies behind them.
    """
    newer: list[dict[str, Any]] = []
    before: dict[str, int] = {}
    while True:
        page: list[dict[str, Any]] = client.get(
            "/api/v1/audit", params={**filters, "limit": 1000, **before}
        ).json()
        for record in page:
            if record["record_id"] <= cursor:
                return list(reversed(newer))
            newer.append(record)
        if len(page) < 1000:
            return list(reversed(newer))
        before = {"before": int(page[-1]["record_id"])}


def assert_strictly_secured(answer: Any) -> None:
    """``answer`` carries a policy that lets the console load, connect to and run nothing but its
    own files: no inline script, nothing from another site, nothing run through ``eval``."""
    policy = policies_of(answer)
    assert policy["default-src"] == ("'self'",)
    assert policy["script-src"] == ("'self'",)
    assert policy["connect-src"] == ("'self'",)
    assert policy["object-src"] == ("'none'",)
    assert policy["frame-ancestors"] == ("'none'",)


# --------------------------------------------------------------------------
# 1. A virtual site
# --------------------------------------------------------------------------


def test_a_virtual_site_from_its_venue_to_its_playback_a_live_edit_and_its_export(
    as_alice: TestClient,
) -> None:
    listed = as_alice.get(f"{TWIN}/venues")
    assert listed.status_code == 200, listed.text
    campus = next(item for item in listed.json()["venues"] if item["venue_id"] == "campus-binjiang")
    assert campus["name"] == "滨江科创园"
    assert campus["owner_user_id"] is None  # the platform's, and so everyone's to open

    answered = as_alice.get(f"{TWIN}/venues/campus-binjiang/versions/{campus['version']}")
    assert answered.status_code == 200, answered.text
    venue = answered.json()["venue"]
    # The park of the reference page: 63 buildings in its core and 249 around them.
    assert len(venue["obstacles"]) == 312
    assert sum(1 for obstacle in venue["obstacles"] if obstacle["name"] == "核心楼") == 63
    assert len(venue["routes"]) == 32
    # A virtual site: nothing in it belongs to a Live Site, so everything in it may be changed.
    assert venue["site_boundary"]["has_live_site"] is False

    scene = shipped_scene(as_alice, CAMPUS_SCENE)
    assert scene.venue.venue_id == "campus-binjiang"
    counts = nodes_by_role(scene)
    assert dict(counts) == CAMPUS_NODES

    session = open_session(as_alice, scene_run_for(scene, CAMPUS_RUN_S))
    session_id = str(session["session_id"])
    assert session["engine_backend"] == "python_ref" and session["window_ms"] == 100
    job = run_from_the_beginning(as_alice, session_id)
    run_id = str(job["result"]["run_id"])
    manifest = as_alice.get(f"/api/v1/runs/{run_id}").json()["manifest"]
    assert manifest["engine_backend"] == "python_ref"

    # The playback, tier by tier: the shape of the run, then its windows a page at a time, then
    # one node in one window.
    meta = as_alice.get(f"{TWIN}/runs/{run_id}/playback/meta")
    assert meta.status_code == 200, meta.text
    shape = meta.json()
    windows = round(CAMPUS_RUN_S * 1000 / 100)
    assert shape["run_id"] == run_id and shape["window_ms"] == 100
    assert shape["frame_count"] == windows and len(shape["nodes"]) == sum(counts.values())
    page = as_alice.get(
        f"{TWIN}/runs/{run_id}/playback/frames", params={"from_idx": 0, "limit": 10}
    )
    assert page.status_code == 200, page.text
    assert [frame["window_index"] for frame in page.json()["frames"]] == list(range(10))
    assert page.json()["total_frames"] == windows and page.json()["next_from_idx"] == 10
    first = page.json()["frames"][0]
    stations = CAMPUS_NODES["gateway"] + CAMPUS_NODES["relay"]
    assert first["network"] and len(first["stations"]) == stations
    assert len(first["terminals"]) == CAMPUS_NODES["terminal"]
    detail = as_alice.get(
        f"{TWIN}/runs/{run_id}/playback/detail", params={"node_id": "bs-0", "window_idx": 5}
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["node_id"] == "bs-0" and detail.json()["window_idx"] == 5

    # A live edit: estimated at once, then recomputed exactly, and the exact run is another run.
    edit = live_edit(
        session_id,
        run_id,
        1,
        1.0,
        {
            "target_kind": "radio_interface",
            "target_id": "bs-0/rf0",
            "field": "tx_power_dbm",
            "value": 21.0,
        },
    )
    estimated = as_alice.post(f"{TWIN}/sessions/{session_id}/estimate", json=edit)
    assert estimated.status_code == 200, estimated.text
    at_once = estimated.json()
    assert at_once["is_estimate"] is True and at_once["edit_seq"] == 1
    assert at_once["base_run_id"] == run_id and at_once["estimate"]
    taken = as_alice.post(f"{TWIN}/sessions/{session_id}/recompute", json=edit)
    assert taken.status_code == 202, taken.text
    # The same estimate, apart from what each route measured of its own time.
    assert _untimed(taken.json()["estimate"]) == _untimed(at_once["estimate"])
    exact = wait_for_job(as_alice, str(taken.json()["job_id"]))
    assert exact["status"] == "succeeded", exact
    exact_run_id = str(exact["result"]["run_id"])
    assert exact_run_id != run_id
    standing = as_alice.get(f"{TWIN}/sessions/{session_id}/recompute/1").json()
    assert standing["status"] == "succeeded" and standing["run_id"] == exact_run_id
    assert as_alice.get(f"{TWIN}/sessions/{session_id}").json()["latest_edit_seq"] == 1

    # The coverage of the park with one station turned down, and by how much it changed.
    grid = grid_over(venue, 50.0)
    computed = as_alice.post(
        f"{TWIN}/coverage",
        params={"session_id": session_id},
        json={"venue_id": "campus-binjiang", "grid": grid},
    )
    baseline = as_alice.post(
        f"{TWIN}/coverage",
        params={"bundle_id": CAMPUS_SCENE},
        json={"venue_id": "campus-binjiang", "grid": grid},
    )
    assert computed.status_code == 200, computed.text
    assert baseline.status_code == 200, baseline.text
    field = computed.json()
    assert field["source"] == "builtin_ray_caster" and field["venue_id"] == "campus-binjiang"
    # 1,792 m by 1,536 m, a point every 50 m: a row for each of 31 steps in y, 36 values in a row.
    assert len(field["values"]) == 31 and all(len(row) == 36 for row in field["values"])
    delta = as_alice.post(
        f"{TWIN}/coverage/delta",
        json={
            "current_field_id": field["field_id"],
            "baseline_field_id": baseline.json()["field_id"],
        },
    )
    assert delta.status_code == 200, delta.text
    change = delta.json()
    # Turning one station down lowers the field somewhere and raises it nowhere.
    assert change["min_delta_db"] < 0.0 and change["mean_delta_db"] < 0.0
    assert change["max_delta_db"] <= 1e-9

    # The run as a document, in either format, naming its confidence and the digest of its manifest.
    as_csv = as_alice.get(f"{TWIN}/runs/{run_id}/export", params={"format": "csv"})
    as_json = as_alice.get(f"{TWIN}/runs/{run_id}/export", params={"format": "json"})
    assert as_csv.status_code == 200, as_csv.text
    assert as_csv.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(as_csv.text)))
    assert rows and {row["run_id"] for row in rows} == {run_id}
    assert {row["confidence_level"] for row in rows} == {manifest["confidence_level"]}
    assert {row["manifest_sha256"] for row in rows} == {sha256_canonical(manifest)}
    assert as_json.status_code == 200, as_json.text
    document = as_json.json()
    assert document["run"]["manifest_sha256"] == sha256_canonical(manifest)
    assert document["run"]["confidence_level"] == manifest["confidence_level"]
    assert len(document["frames"]) == windows


# --------------------------------------------------------------------------
# 2. A real site with a Live Site connected
# --------------------------------------------------------------------------


def test_a_live_connected_site_is_read_never_changed_calibrated_and_at_its_factory_default(
    as_alice: TestClient, as_admin: TestClient, gateway: Gateway
) -> None:
    listed = as_alice.get(f"{TWIN}/venues").json()["venues"]
    version = next(item["version"] for item in listed if item["venue_id"] == "lab-studio")
    answered = as_alice.get(f"{TWIN}/venues/lab-studio/versions/{version}")
    assert answered.status_code == 200, answered.text
    lab = answered.json()["venue"]
    boundary = lab["site_boundary"]
    assert boundary["has_live_site"] is True
    assert boundary["locked_node_ids"] == ["rru-live-1", "rru-live-2"]
    assert boundary["locked_obstacle_ids"] == ["partition"]
    assert re.fullmatch(r"[0-9a-f]{64}", boundary["factory_default_snapshot_sha256"])
    # What the laboratory ships with: three walks measured on the site and eleven ray fields.
    shipped = Counter(reference["kind"] for reference in lab["precomputed_fields"])
    assert (shipped["measured_walk"], shipped["ray_field"]) == (3, 11)

    scene = shipped_scene(as_alice, LAB_SCENE)
    session_id = str(open_session(as_alice, scene_run_for(scene, LAB_RUN_S))["session_id"])
    run_id = str(run_from_the_beginning(as_alice, session_id)["result"]["run_id"])

    # The audit's records from this point on are this run's own. An earlier run of this test on
    # the gateway the module shares left refusals of its own before it, and a listing of the
    # audit holds a page of the newest records only.
    cursor = newest_record(as_admin)

    # What belongs to the site: its two RRUs and its partition. A change to any of them is
    # refused on the route that only estimates, as on the one that queues a recomputation.
    changes = (
        {"target_kind": "node", "target_id": "rru-live-1", "field": "enabled", "value": False},
        {
            "target_kind": "radio_interface",
            "target_id": "rru-live-1/rf0",
            "field": "tx_power_dbm",
            "value": 40.0,
        },
        {
            "target_kind": "node",
            "target_id": "rru-live-2",
            "field": "position_m",
            "value": [1.0, 6.0, 2.8],
        },
        {"target_kind": "obstacle", "target_id": "partition", "op": "remove"},
        {
            "target_kind": "obstacle",
            "target_id": "partition",
            "field": "size_m",
            "value": [1.0, 1.0, 1.0],
        },
    )
    for patch in changes:
        for route in ("estimate", "recompute"):
            edit = live_edit(session_id, run_id, 1, 0.5, patch)
            body = envelope(
                as_alice.post(f"{TWIN}/sessions/{session_id}/{route}", json=edit),
                403,
                "SITE_BOUNDARY_LOCKED",
            )
            assert body["details"]["reason"] == "live_site_changed"

    refusals = [
        record
        for record in audit_newer_than(as_admin, cursor, user_id=gateway.alice.user_id)
        if record["outcome"] == "failure"
    ]
    # Each change was refused on both routes, and each refusal was written down once.
    assert len(refusals) == 2 * len(changes)
    for record in refusals:
        assert record["action"] in {"estimate", "recompute"}
        assert record["detail"]["reason"] == "SITE_BOUNDARY_LOCKED"
        assert record["detail"]["venue_id"] == "lab-studio"
    # The refusal failed closed: the session has taken no edit, and queues no recomputation.
    after = as_alice.get(f"{TWIN}/sessions/{session_id}").json()
    assert after["latest_edit_seq"] is None and after["base_run_id"] == run_id
    standing = as_alice.get(f"{TWIN}/sessions/{session_id}/recompute")
    assert standing.status_code == 404

    # The site's own measurement corrects the model: a field of the laboratory, fitted to a walk
    # a person made through it, is a field calibrated by what was measured.
    field = as_alice.post(
        f"{TWIN}/coverage",
        params={"session_id": session_id},
        json={"venue_id": "lab-studio", "grid": grid_over(lab, 1.0)},
    )
    assert field.status_code == 200, field.text
    fitted = as_alice.post(
        f"{TWIN}/coverage/bias-regression",
        json={
            "venue_id": "lab-studio",
            "field_id": field.json()["field_id"],
            "asset_id": "walk-test-1",
            "asset_version": version,
        },
    )
    assert fitted.status_code == 200, fitted.text
    fit = fitted.json()
    assert fit["confidence_level"] == "hybrid_calibrated"
    assert fit["sample_count"] > 20
    assert fit["mae_db"] >= 0.0 and fit["rmse_db"] + 1e-9 >= fit["mae_db"]
    assert fit["corrected_field_id"] not in (None, field.json()["field_id"])

    restored = as_alice.post(f"{TWIN}/sessions/{session_id}/restore-site")
    assert restored.status_code == 200, restored.text
    site = restored.json()
    assert site["restored_node_ids"] == ["rru-live-1", "rru-live-2"]
    # Nothing of the site was ever changed, so there was nothing to put back.
    assert site["changed"] is False and site["at_factory_default"] is True
    assert site["live_site_snapshot_sha256"] == boundary["factory_default_snapshot_sha256"]


# --------------------------------------------------------------------------
# 3. Live data in the Real-Time Event IDL v1
# --------------------------------------------------------------------------


def test_live_events_are_taken_in_bound_delivered_and_kept_from_anyone_but_their_owner(
    as_alice: TestClient, as_bob: TestClient, as_admin: TestClient
) -> None:
    stream = stream_id()
    created = as_alice.post(
        f"{REALTIME}/streams",
        json={
            "config": {
                "stream_id": stream,
                "binding_map": {"raw_to_node_id": {"VEH-01": "veh-00", "PED-001": "ped-000"}},
            }
        },
    )
    assert created.status_code == 201, created.text
    pushed_to = f"{REALTIME}/streams/{stream}/events"
    snapshot_at = f"{REALTIME}/streams/{stream}/snapshot"
    rejections_at = f"{REALTIME}/streams/{stream}/rejections"
    events_at = f"{REALTIME}/streams/{stream}/events"

    def taken_in() -> list[int]:
        """The numbers of the events the stream took in, oldest first."""
        listed: list[dict[str, Any]] = as_alice.get(events_at).json()
        return [record["event"]["seq"] for record in listed]

    def refused_reasons() -> list[str]:
        """Why each event the stream refused was refused, sorted."""
        refused: list[dict[str, Any]] = as_alice.get(rejections_at).json()
        return sorted(item["reason"] for item in refused)

    batch = {
        "schema_version": "1.0",
        "stream_id": stream,
        "events": [
            kinematics(1, "VEH-01", (10.0, 20.0, 1.5)),
            kinematics(2, "PED-001", (5.0, 5.0, 1.2)),
        ],
    }
    pushed = as_alice.post(pushed_to, json=batch)
    assert pushed.status_code == 200, pushed.text
    assert _counted(pushed.json()) == (2, 2, 0)

    # A push holds good and bad events alike: each bad one is refused on its own, with its reason,
    # and the good ones around it are taken in.
    off_the_map = kinematics(4, "VEH-01", (11.0, 20.0, 1.5))
    off_the_map["payload"] = {"position_m": [float("nan"), 1.0, 1.0]}
    lines = [
        json.dumps(kinematics(3, "VEH-01", (10.5, 20.0, 1.5))),
        "this line is not JSON",
        json.dumps(off_the_map),
        json.dumps(kinematics(5, "NOBODY-01", (1.0, 1.0, 1.0))),
    ]
    mixed = as_alice.post(
        pushed_to, content="\n".join(lines), headers={"content-type": "application/x-ndjson"}
    )
    assert mixed.status_code == 200, mixed.text
    assert _counted(mixed.json()) == (4, 1, 3)

    snapshot = as_alice.get(snapshot_at)
    assert snapshot.status_code == 200, snapshot.text
    assert _counted(snapshot.json()) == (6, 3, 3)
    # Each event taken in was bound to a node of the campus scene by the stream's Binding Map.
    assert {entity["node_id"] for entity in snapshot.json()["entities"]} == {"veh-00", "ped-000"}
    assert taken_in() == [1, 2, 3]
    # A line that is not JSON and an event that cannot be read as an event are both refused as an
    # envelope that is not valid; an event of an object the stream's Binding Map does not name is
    # refused as an unknown object. Nothing of the three reached the stream's entities.
    assert refused_reasons() == ["invalid_envelope", "invalid_envelope", "unknown_object"]

    # What arrives later reaches a subscriber as it arrives.
    with as_alice.websocket_connect(f"{REALTIME}/streams/{stream}/subscribe") as subscriber:
        later = as_alice.post(pushed_to, json=[kinematics(6, "VEH-01", (12.0, 20.0, 1.5))])
        assert later.status_code == 200, later.text
        delivered = json.loads(subscriber.receive_text())
    assert delivered["stream_id"] == stream and delivered["node_id"] == "veh-00"
    assert delivered["event"]["seq"] == 6 and delivered["status"] == "live"

    # A collector may push over a WebSocket instead of over HTTP. Every frame it sends is
    # answered over the same socket with what the platform made of it, and what it takes in
    # reaches the stream exactly as a push over HTTP does: a subscriber is brought it, the
    # stream's entities and counts hold it, and it is among the events the stream lists.
    with (
        as_alice.websocket_connect(f"{REALTIME}/streams/{stream}/subscribe") as subscriber,
        as_alice.websocket_connect(f"{REALTIME}/streams/{stream}/ingest") as collector,
    ):
        collector.send_text(json.dumps(kinematics(7, "VEH-01", (13.0, 20.0, 1.5))))
        acknowledged = json.loads(collector.receive_text())
        delivered = json.loads(subscriber.receive_text())
    assert acknowledged["stream_id"] == stream
    assert _counted(acknowledged) == (1, 1, 0)
    assert (acknowledged["stale"], acknowledged["future"], acknowledged["rejections"]) == (
        0,
        0,
        [],
    )
    assert delivered["event"]["seq"] == 7 and delivered["status"] == "live"
    assert delivered["node_id"] == "veh-00"
    assert _counted(as_alice.get(snapshot_at).json()) == (8, 5, 3)
    assert taken_in() == [1, 2, 3, 6, 7]

    with as_alice.websocket_connect(f"{REALTIME}/streams/{stream}/ingest") as collector:
        # A frame that cannot be read is answered as a push over HTTP is: received and refused,
        # with its reason, and nothing of it reaches the stream's entities.
        collector.send_text("this frame is not JSON")
        unreadable = json.loads(collector.receive_text())
        collector.send_text(json.dumps(off_the_map))
        not_a_position = json.loads(collector.receive_text())

        # A frame is refused whole, with an error envelope, where nothing of it is read: one
        # that names another stream than the socket it was sent to, and one larger than a push
        # may be.
        another_stream = {
            "schema_version": "1.0",
            "stream_id": "another-stream",
            "events": [kinematics(9, "VEH-01", (15.0, 20.0, 1.5))],
        }
        collector.send_text(json.dumps(another_stream))
        refused_whole = json.loads(collector.receive_text())
        collector.send_text("x" * (MAX_INGEST_BYTES + 1))
        too_large = json.loads(collector.receive_text())

    for answer in (unreadable, not_a_position):
        assert answer["stream_id"] == stream
        assert _counted(answer) == (1, 0, 1)
        assert [item["reason"] for item in answer["rejections"]] == ["invalid_envelope"]
    # Both refused frames are among the stream's refusals, and neither added a live event.
    assert _counted(as_alice.get(snapshot_at).json()) == (10, 5, 5)
    assert refused_reasons() == ["invalid_envelope"] * 4 + ["unknown_object"]
    assert taken_in() == [1, 2, 3, 6, 7]

    for answer, reason in ((refused_whole, "another_stream"), (too_large, "too_many_bytes")):
        assert set(answer) == {"error_code", "message", "details"}
        assert answer["error_code"] == "SCHEMA_VALIDATION_ERROR"
        assert answer["details"]["reason"] == reason
    assert too_large["details"]["limit_bytes"] == MAX_INGEST_BYTES
    # Nothing of either was received or counted: the stream stands as the refused frames left it.
    assert _counted(as_alice.get(snapshot_at).json()) == (10, 5, 5)

    # The stream is Alice's. To Bob it does not exist: he cannot read it, nothing he sends to it
    # is taken in, whether over HTTP or over a socket, and a subscription or a push of his over a
    # socket is refused before the socket is accepted.
    envelope(as_bob.get(snapshot_at), 404, "RESOURCE_NOT_FOUND")
    envelope(
        as_bob.post(pushed_to, json=[kinematics(10, "VEH-01", (16.0, 20.0, 1.5))]),
        404,
        "RESOURCE_NOT_FOUND",
    )
    assert as_bob.get(f"{REALTIME}/streams").json()["streams"] == []
    for socket in ("subscribe", "ingest"):
        with (
            pytest.raises(WebSocketDenialResponse) as refused_handshake,
            as_bob.websocket_connect(f"{REALTIME}/streams/{stream}/{socket}"),
        ):
            pass
        assert refused_handshake.value.status_code == 404
    # Ten events reached the stream and five are live, all Alice's; five were refused.
    assert _counted(as_alice.get(snapshot_at).json()) == (10, 5, 5)

    # A poller makes the gateway send requests to an address. It is an Administrator's alone, and
    # never sends them to an address of the host's own network, such as a cloud's metadata service.
    poller = {
        "config": {
            "poller_id": "metadata",
            "stream_id": stream,
            "url": "http://169.254.169.254/latest/meta-data",
            "poll_interval_ms": 250.0,
        }
    }
    envelope(as_alice.post(f"{REALTIME}/pollers", json=poller), 403, "FORBIDDEN")
    refused_poller = as_admin.post(f"{REALTIME}/pollers", json=poller)
    assert refused_poller.status_code in (400, 422)
    envelope(refused_poller, refused_poller.status_code, "SCHEMA_VALIDATION_ERROR")
    assert as_admin.get(f"{REALTIME}/pollers").json()["pollers"] == []


def _counted(snapshot: dict[str, Any]) -> tuple[int, int, int]:
    """What a push or a snapshot says was received, is live, and was refused."""
    return (snapshot["received"], snapshot["live"], snapshot["rejected"])


# --------------------------------------------------------------------------
# 4. The algorithms, the pipeline and the scheduler
# --------------------------------------------------------------------------


def test_the_registered_algorithms_are_compared_and_an_administrator_adds_a_fourth(
    as_own_alice: TestClient, as_own_admin: TestClient
) -> None:
    """The algorithms registered with the platform, and one more registered while it runs.

    The test has a gateway of its own: an algorithm stays registered with the gateway that took
    it for as long as that gateway runs, so on the gateway the module shares this test could
    register its algorithm once only.
    """

    def offered() -> dict[str, dict[str, Any]]:
        listed = as_own_alice.get(f"{TWIN}/algorithms").json()["algorithms"]
        return {item["algorithm_id"]: item for item in listed}

    before = offered()
    assert {VI_RT, MC_FM, RA_CTC} <= set(before)
    for algorithm_id in (VI_RT, MC_FM, RA_CTC):
        assert before[algorithm_id]["metric_names"] and before[algorithm_id]["param_schema"]

    # Each of the three is run through its four steps, and the three are compared on one input.
    one = as_own_alice.post(
        f"{TWIN}/algorithms/run", json={"algorithm_id": MC_FM, "params": {"samples": 30}}
    )
    compared = as_own_alice.post(
        f"{TWIN}/algorithms/compare",
        json={"algorithm_ids": [VI_RT, MC_FM, RA_CTC], "params": {}},
    )
    assert one.status_code == 200, one.text
    assert one.json()["result"]["provenance"] == "demo_script_reference"
    assert compared.status_code == 200, compared.text
    results = compared.json()["results"]
    assert {result["algorithm_id"] for result in results} == {VI_RT, MC_FM, RA_CTC}
    for result in results:
        assert [step["index"] for step in result["pipeline"]] == [0, 1, 2, 3]
        # Each step ran, or was skipped where it had nothing to compare with (the archive curve
        # that RA-CTC is set beside when one is named).
        assert all(step["status"] in {"succeeded", "skipped"} for step in result["pipeline"])
        assert result["metrics"]

    # An algorithm of a group's own: registered while the platform runs, from the class its
    # manifest's entrypoint names, by an Administrator alone.
    assert PLUGIN_ID not in before
    manifest = PluginManifest(
        plugin_id=PLUGIN_ID,
        version=PLUGIN_VERSION,
        kind=PluginKind.ALGORITHM_BENCHMARK,
        entrypoint=ENTRYPOINT,
        config_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {"points": {"type": "integer", "default": 400}},
        },
        dependencies_lock_hash=sha256_canonical({}),
    )
    registration = {"manifest": manifest.model_dump(mode="json")}
    envelope(as_own_alice.post(f"{TWIN}/algorithms/register", json=registration), 403, "FORBIDDEN")
    assert PLUGIN_ID not in offered()
    registered = as_own_admin.post(f"{TWIN}/algorithms/register", json=registration)
    assert registered.status_code == 201, registered.text
    assert registered.json()["algorithm_id"] == PLUGIN_ID
    assert offered()[PLUGIN_ID]["plugin_version"] == PLUGIN_VERSION

    # From then on it runs like the others: the same request gives the same result.
    request = {"algorithm_id": PLUGIN_ID, "params": {"points": 1000}}
    run = as_own_alice.post(f"{TWIN}/algorithms/run", json=request)
    again = as_own_alice.post(f"{TWIN}/algorithms/run", json=request)
    assert run.status_code == 200, run.text
    metrics = run.json()["result"]["metrics"]
    assert 0.0 < metrics["covered_share"]["value"] < 1.0
    assert again.json()["result"]["metrics"] == metrics
    envelope(
        as_own_alice.post(
            f"{TWIN}/algorithms/run", json={"algorithm_id": PLUGIN_ID, "params": {"nope": 1}}
        ),
        400,
        "SCHEMA_VALIDATION_ERROR",
    )


def test_a_job_leaves_six_stages_on_record_and_an_administrator_holds_the_scheduler(
    as_alice: TestClient, as_admin: TestClient, gateway: Gateway
) -> None:
    before = as_admin.get(SCHEDULER).json()
    cursor = newest_record(as_admin)
    # The gateway serves the tests of this module: it is left running, and as wide as it was.
    try:
        # An Administrator alone holds the scheduler.
        envelope(as_alice.get(SCHEDULER), 403, "FORBIDDEN")
        envelope(as_alice.patch(SCHEDULER, json={"paused": True}), 403, "FORBIDDEN")
        envelope(as_alice.post(f"{SCHEDULER}/diagnostic-step"), 403, "FORBIDDEN")

        widened = as_admin.patch(SCHEDULER, json={"max_job_workers": before["max_job_workers"] + 1})
        paused = as_admin.patch(SCHEDULER, json={"paused": True})
        assert widened.status_code == 200 and widened.json()["max_job_workers"] == (
            before["max_job_workers"] + 1
        )
        assert paused.status_code == 200 and paused.json()["paused"] is True

        # While the scheduler is paused, the smallest job there is waits.
        queued = as_admin.post(f"{SCHEDULER}/diagnostic-step")
        assert queued.status_code == 202, queued.text
        job_id = str(queued.json()["job_id"])
        assert as_admin.get(f"/api/v1/jobs/{job_id}").json()["status"] == "pending"

        # Resumed, it starts and passes through all six stages of the pipeline, a record for each.
        resumed = as_admin.patch(SCHEDULER, json={"paused": False})
        assert resumed.status_code == 200 and resumed.json()["paused"] is False
        job = wait_for_job(as_admin, job_id)
        assert job["status"] == "succeeded", job
        records = as_admin.get(f"{TWIN}/pipeline/events", params={"job_id": job_id}).json()
        assert [record["stage"] for record in records] == PIPELINE_STAGES
        assert all(record["status"] == "succeeded" for record in records)
        assert {record["run_id"] for record in records} == {job["result"]["run_id"]}
        assert {record["trace_id"] for record in records} == {job["result"]["trace_id"]}
        assert records[0]["api_path"] == f"{SCHEDULER}/diagnostic-step"
    finally:
        if as_admin.get(SCHEDULER).json()["paused"]:
            as_admin.patch(SCHEDULER, json={"paused": False})
        as_admin.patch(SCHEDULER, json={"max_job_workers": before["max_job_workers"]})

    after = as_admin.get(SCHEDULER).json()
    assert after["paused"] is False
    assert after["max_job_workers"] == before["max_job_workers"]
    # Each change made was written down, with what it changed from and to.
    written = audit_newer_than(as_admin, cursor, action="scheduler_control")
    changes = [
        record["detail"]["changes"]
        for record in written
        if record["outcome"] == "success" and record["user_id"] == gateway.admin.user_id
    ]
    assert {
        "max_job_workers": {"from": before["max_job_workers"], "to": before["max_job_workers"] + 1}
    } in changes
    assert {"paused": {"from": False, "to": True}} in changes
    assert {"paused": {"from": True, "to": False}} in changes


# --------------------------------------------------------------------------
# 5. The High-Speed Heterogeneous Network preset, and an engine this host cannot run
# --------------------------------------------------------------------------


def test_the_high_speed_preset_and_an_engine_this_host_cannot_run_is_refused(
    as_alice: TestClient,
) -> None:
    preset = as_alice.get(f"{TWIN}/presets/high-speed-heterogeneous")
    assert preset.status_code == 200, preset.text
    bundle = preset.json()["bundle"]
    scene = TwinSceneBundle.model_validate(bundle)
    assert dict(nodes_by_role(scene)) == CORRIDOR_NODES
    assert len(scene.scenario.nodes) == sum(CORRIDOR_NODES.values()) == 1_100
    assert scene.scenario.duration_s == 60.0
    assert scene.venue.venue_id == "high-speed-hetero"

    engines = {item["backend"]: item for item in as_alice.get(f"{TWIN}/engines").json()["backends"]}
    assert engines["python_ref"]["available"] is True
    containerized = engines[CONTAINERIZED_ENGINE]
    if containerized["available"]:
        pytest.skip("this host can run the containerized engine, so its refusal cannot be shown")

    sessions_before = as_alice.get(f"{TWIN}/sessions").json()
    jobs_before = as_alice.get("/api/v1/jobs").json()
    runs_before = as_alice.get("/api/v1/runs").json()
    # A session that names the engine this host cannot run is not opened.
    refused = as_alice.post(
        f"{TWIN}/sessions",
        json={"bundle": bundle, "engine_backend": CONTAINERIZED_ENGINE, "window_ms": 100},
    )
    body = envelope(refused, 503, "ENGINE_UNAVAILABLE")
    assert body["details"]["engine_backend"] == CONTAINERIZED_ENGINE
    # A job that names it is refused too.
    refused_job = as_alice.post(
        "/api/v1/jobs",
        json={
            "job_kind": "single_run",
            "engine_backend": CONTAINERIZED_ENGINE,
            "scenario": bundle["scenario"],
        },
    )
    envelope(refused_job, 503, "ENGINE_UNAVAILABLE")

    # Nothing fell back to the reference engine. No session was opened; the job is on record as
    # one that could not run, and never as one that ran on another engine; no run was made.
    assert as_alice.get(f"{TWIN}/sessions").json() == sessions_before
    jobs_after = as_alice.get("/api/v1/jobs").json()
    known = {job["job_id"] for job in jobs_before}
    assert [job["job_id"] for job in jobs_after if job["job_id"] not in known] != []
    for job in jobs_after:
        if job["job_id"] not in known:
            assert job["status"] == "cancelled" and job["error_code"] == "ENGINE_UNAVAILABLE"
            # What the job's record holds is why it could not run, never a run.
            assert "run_id" not in job.get("result", {})
    assert as_alice.get("/api/v1/runs").json() == runs_before


# --------------------------------------------------------------------------
# 6. The built pages of the console
# --------------------------------------------------------------------------


def test_the_built_console_is_served_under_the_strict_security_policy(
    anonymous: TestClient,
) -> None:
    assert CONSOLE_DIRECTORY.is_dir(), "the console's pages were never built"

    front_door = anonymous.get("/")
    deep_link = anonymous.get("/twin/workbench", headers={"Accept": "text/html"})
    assert front_door.status_code == 200, front_door.text
    assert front_door.headers["content-type"].startswith("text/html")
    # The console routes its own pages: a deep link is answered with the one page it is built of.
    assert deep_link.status_code == 200 and deep_link.text == front_door.text
    assert_strictly_secured(front_door)
    assert_strictly_secured(deep_link)

    page = front_door.text
    # Every script is one of the console's own files: none is written inside the page, and
    # nothing the page names comes from another site.
    scripts = re.findall(r"<script\b[^>]*>", page)
    script_files = [re.search(r'\bsrc="(/[^"]*)"', tag) for tag in scripts]
    assert scripts and all(script_files)
    references = re.findall(r'\b(?:src|href)="([^"]*)"', page)
    assert references and all(reference.startswith("/") for reference in references)
    for reference in references:
        served = anonymous.get(reference)
        assert served.status_code == 200, reference
        assert_strictly_secured(served)

    # What the page loads is a build that mounts the Digital Twin's nine routes.
    stylesheet = anonymous.get("/assets/" + _named(page, "stylesheet")).text
    assert not re.search(r"@import\b", stylesheet)
    assert not re.search(r"url\(\s*[\"']?(?:https?:)?//", stylesheet)
    script = anonymous.get("/assets/" + _named(page, "script")).text
    for route in CONSOLE_TWIN_ROUTES:
        assert re.search(r"[`\"']" + re.escape(route) + r"[`\"']", script), route
    assert not re.search(r"\b(?:import|fetch)\(\s*[\"'`]https?:", script)

    # The API lives under /api and is never answered from the pages' directory.
    assert anonymous.get("/api").status_code == 404
    assert anonymous.get("/assets/there-is-no-such-file.js").status_code == 404


def _named(page: str, kind: str) -> str:
    """The console's own file of ``kind`` that its page loads, as the page names it."""
    pattern = (
        r'<script\b[^>]*\bsrc="(/assets/[^"]*)"'
        if kind == "script"
        else r'<link\b[^>]*\bhref="(/assets/[^"]*\.css)"'
    )
    found = re.search(pattern, page)
    assert found is not None, f"the page names no {kind} of its own"
    return found.group(1)[len("/assets/") :]
