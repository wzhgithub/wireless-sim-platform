"""The boundary tests of the simulation, coverage and twin analysis tools (M2-T03).

The matrix: that the eleven tools are registered under their names; that a submission answers at
once with its job, and that a job, a run, a session, a stream, a scene or a venue of another
user's is not found by whoever else asks for it, whatever they already know; that an argument of
the wrong shape is refused as a schema error before anything is looked up; and that a real run can
be followed from its submission to its playback, its comparison and the console link that opens it.

Everything runs for real: one ``GatewayService`` over a temporary ``SqliteArtifactStore``, three
accounts the gateway itself authenticates, the reference engine for the runs, and
``McpServer.handle_message`` for every call. Nothing stands in for any of them, and the tools are
reached only through their public seam: what ``tools/call`` answers.
"""

from __future__ import annotations

import json
import math
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from wsim.contracts import (
    BindingMap,
    EngineBackendKind,
    EnvironmentSpec,
    ExperimentSpec,
    HeterogeneousNodeSpec,
    JobKind,
    JobResponse,
    JobStatus,
    JobSubmitRequest,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    RealtimeEvent,
    RealtimeEventBatch,
    RealtimeEventType,
    RealtimeStreamConfig,
    ScenarioSpec,
    SchedulerControlPatch,
    TrafficFlowSpec,
    TwinVenue,
    TwinVenueRef,
    VenueKind,
    sha256_canonical,
)
from wsim.contracts.twin import CoverageGridSpec
from wsim.gateway import GatewayService, identity
from wsim.gateway.constellation_view import list_constellations
from wsim.gateway.passwords import hash_password
from wsim.mcp import DEFAULT_MAX_RESPONSE_BYTES, McpContext, McpServer
from wsim.mcp.tools_sim import register_sim_tools
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

#: The eleven tools, by name, as ``tools/list`` answers them.
TOOLS: tuple[str, ...] = (
    "calibrate_field",
    "compare_runs",
    "compute_coverage",
    "job_status",
    "open_in_viewport",
    "playback_query",
    "realtime_status",
    "recommend_stations",
    "submit_experiment",
    "submit_simulation",
    "wait_for_job",
)
#: The tools that change nothing, and say so where a client reads it.
READERS: tuple[str, ...] = (
    "compare_runs",
    "job_status",
    "open_in_viewport",
    "playback_query",
    "realtime_status",
    "wait_for_job",
)
NOT_FOUND = "RESOURCE_NOT_FOUND"
NOT_VALID = "SCHEMA_VALIDATION_ERROR"
LIVE_SITE = "SITE_BOUNDARY_LOCKED"
#: A job that will not change state again.
ENDED: tuple[JobStatus, ...] = (
    JobStatus.SUCCEEDED,
    JobStatus.FAILED,
    JobStatus.CANCELLED,
)

#: The hash of the test accounts' secret, made once: hashing is deliberately slow.
_SECRET_HASH = hash_password("m2-t03-tests")
#: An instant a realtime event is stamped with, and the clock the ingest judged it at.
_NOW = datetime(2026, 12, 25, 10, 30, 0, 100000, tzinfo=UTC)
_STAMP = "2026-12-25T10:30:00.100Z"
#: A grid over the small campus: twenty points, in four rows of five.
CAMPUS_GRID: dict[str, Any] = {
    "bounds_m": [0.0, 400.0, 0.0, 300.0],
    "step_m": 100.0,
    "method": "builtin_ray_caster",
}
#: A request to fit the laboratory's strongest-signal field to the first walk the laboratory ships.
LAB_CALIBRATION: dict[str, Any] = {
    "venue_id": "lab-studio",
    "field_id": "rt-all-2g4",
    "asset_id": "walk-test-1",
    "asset_version": "1.1.0",
}


# --------------------------------------------------------------------------
# What the tests run on
# --------------------------------------------------------------------------


def tiny_scenario(scenario_id: str) -> dict[str, Any]:
    """The smallest scenario with packets to play back: two nodes forty metres apart, one link and
    one flow of a hundred packets a second for 0.3 s — three windows of 100 ms — exactly as an
    agent would send it."""
    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "tx_slots": [0]}
    interface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
        protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0", params=slot),
    )
    node = NodeProfile(
        profile_id="node",
        role=NodeRole.TERMINAL,
        mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0"),
        interfaces=(interface,),
    )
    return ScenarioSpec(
        scenario_id=scenario_id,
        duration_s=0.3,
        environment=EnvironmentSpec(
            propagation=ModelSpecRef(type="prop.free_space.v1", version="1.0.0")
        ),
        node_profiles={"node": node},
        nodes={
            "a": HeterogeneousNodeSpec(node_id="a", profile_id="node", position_m=(0.0, 0.0, 1.5)),
            "b": HeterogeneousNodeSpec(node_id="b", profile_id="node", position_m=(40.0, 0.0, 1.5)),
        },
        logical_links={
            "a>b": LogicalLinkSpec(
                link_id="a>b",
                src_node_id="a",
                src_interface_id="rf0",
                dst_node_id="b",
                dst_interface_id="rf0",
            )
        },
        traffic_flows={
            "f": TrafficFlowSpec(
                flow_id="f",
                src_node_id="a",
                dst_node_id="b",
                model=ModelSpecRef(
                    type="traffic.cbr.v1", version="1.0.0", params={"rate_pps": 100.0}
                ),
                start_s=0.0,
                stop_s=0.3,
                packet_size_bytes=64,
                mcs=0,
            )
        },
        base_seed=7,
    ).model_dump(mode="json")


def _laboratory(venue_id: str, version: str) -> TwinVenue:
    """A plain venue over the laboratory's ground, without a Live Site, for a user to store."""
    return TwinVenue(
        venue_id=venue_id,
        version=version,
        name=f"The laboratory {venue_id}",
        kind=VenueKind.INDOOR_LAB,
        bounds_m=(0.0, 17.85, 0.0, 6.9, 0.0, 3.2),
    )


@dataclass(frozen=True)
class Rig:
    """One gateway, the server whose tools are under test, and three accounts of that gateway."""

    service: GatewayService
    server: McpServer
    owner: UserRecord
    other: UserRecord
    admin: UserRecord

    def context(self, actor: UserRecord) -> McpContext:
        return McpContext(service=self.service, actor=actor)


def _account(
    store: SqliteArtifactStore, service: GatewayService, username: str, *, admin: bool
) -> UserRecord:
    """An account of the store, as the gateway itself identifies it by one of its access tokens."""
    created = store.create_user(username, _SECRET_HASH, is_admin=admin)
    _, token = identity.create_access_token(store, created, created.user_id, "mcp tests")
    actor = service.authenticate(token=token)
    assert actor is not None and actor.username == username
    return actor


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Rig]:
    """A real gateway over a temporary store, its built-in venues seeded, and the server."""
    root = tmp_path_factory.mktemp("mcp-sim-tools")
    with SqliteArtifactStore(root / "store") as store:
        service = GatewayService(store)
        try:
            server = McpServer()
            register_sim_tools(server)
            yield Rig(
                service=service,
                server=server,
                owner=_account(store, service, "owner", admin=False),
                other=_account(store, service, "other", admin=False),
                admin=_account(store, service, "admin", admin=True),
            )
        finally:
            service.close()


def _settled(rig: Rig, job_id: str, *, timeout_s: float = 120.0) -> JobResponse:
    """The job once the gateway records it as ended, read without the tools under test."""
    deadline = time.monotonic() + timeout_s
    job = rig.service.get_job(job_id)
    while job.status not in ENDED:
        if time.monotonic() > deadline:
            raise AssertionError(f"job {job_id} did not end within {timeout_s:g} s")
        time.sleep(0.02)
        job = rig.service.get_job(job_id)
    return job


def _run_of(rig: Rig, actor: UserRecord, scenario_id: str) -> JobResponse:
    """A single run of ``actor``'s that succeeded, submitted as the gateway's own API submits it."""
    request = JobSubmitRequest(
        job_kind=JobKind.SINGLE_RUN,
        scenario=ScenarioSpec.model_validate(tiny_scenario(scenario_id)),
    )
    job = _settled(rig, rig.service.submit_job(request, None, actor=actor).job_id)
    assert job.status is JobStatus.SUCCEEDED, job
    return job


@pytest.fixture(scope="module")
def finished(rig: Rig) -> JobResponse:
    """A run of the owner's that succeeded."""
    return _run_of(rig, rig.owner, "m2-t03-run")


@pytest.fixture(scope="module")
def second(rig: Rig) -> JobResponse:
    """A second run of the owner's, of another scenario, that succeeded."""
    return _run_of(rig, rig.owner, "m2-t03-second-run")


@pytest.fixture(scope="module")
def others_run(rig: Rig) -> JobResponse:
    """A run that belongs to another user.

    Its scenario is named apart from the owner's because a run is named by what it runs:
    the same scenario run by two users is one run, which the job of each of them names.
    """
    return _run_of(rig, rig.other, "m2-t03-other-run")


@dataclass(frozen=True)
class Private:
    """What belongs to another user alone: a scene, and a venue of two versions with a field."""

    scene_id: str
    venue_id: str
    field_id: str


@pytest.fixture(scope="module")
def private(rig: Rig) -> Private:
    """A scene, and a venue of two versions with a scene and a coverage field, stored by another
    user as the gateway's own API stores them."""
    twin = rig.service.twin
    shipped = twin.get_scene(rig.other, "campus-small-walk").bundle
    twin.save_scene(
        rig.other,
        shipped.model_copy(update={"bundle_id": "other-private-scene", "name": "A private scene"}),
    )
    for version in ("1.0.0", "1.1.0"):
        twin.save_venue(rig.other, _laboratory("other-lab", version))
    newest = _laboratory("other-lab", "1.1.0")
    laboratory = twin.get_scene(rig.other, "lab-studio-patrol-marked-walks").bundle
    twin.save_scene(
        rig.other,
        laboratory.model_copy(
            update={
                "bundle_id": "other-lab-scene",
                "venue": TwinVenueRef(
                    venue_id="other-lab",
                    version="1.1.0",
                    sha256=sha256_canonical(newest),
                ),
            }
        ),
    )
    field = rig.service.twin_analyses.coverage_field(
        rig.other, "other-lab", CoverageGridSpec(bounds_m=(0.0, 17.85, 0.0, 6.9), step_m=0.25)
    )
    return Private(scene_id="other-private-scene", venue_id="other-lab", field_id=field.field_id)


@pytest.fixture(scope="module")
def lab_session(rig: Rig) -> str:
    """A session of the owner's on the laboratory's scene, whose Live Site locks stations."""
    bundle = rig.service.twin.get_scene(rig.owner, "lab-studio-patrol-marked-walks").bundle
    opened = rig.service.twin.create_session(rig.owner, bundle, EngineBackendKind.PYTHON_REF, 100)
    return opened.session_id


@pytest.fixture(scope="module")
def streams(rig: Rig) -> tuple[str, str]:
    """A stream of the owner's that took one event in, and one of another user's that took none."""
    binding = BindingMap(
        raw_to_node_id={"probe-01": "node-probe-01"}, raw_to_interface_id={"rf0": "nr0"}
    )
    for actor, stream_id in ((rig.owner, "owner-site"), (rig.other, "other-site")):
        config = RealtimeStreamConfig(stream_id=stream_id, binding_map=binding)
        rig.service.realtime_store.save_stream(config, viewer=actor)
    event = RealtimeEvent(
        event_id="evt-000000",
        seq=0,
        timestamp_utc=_STAMP,
        object_id="probe-01",
        event_type=RealtimeEventType.KINEMATICS,
        payload={"position_m": [8.25, 3.4, 0.5]},
    )
    batch = RealtimeEventBatch(stream_id="owner-site", events=(event,))
    rig.service.realtime.ingest_batch("owner-site", batch, now_utc=_NOW)
    return "owner-site", "other-site"


@contextmanager
def _scheduler_paused(rig: Rig) -> Iterator[None]:
    """While the block runs, an Administrator holds the scheduler: a job submitted inside it waits
    as long as the test needs, and runs when the block ends."""
    rig.service.control_scheduler(rig.admin, SchedulerControlPatch(paused=True))
    try:
        yield
    finally:
        rig.service.control_scheduler(rig.admin, SchedulerControlPatch(paused=False))


# --------------------------------------------------------------------------
# Calling the tools
# --------------------------------------------------------------------------


def _call(rig: Rig, actor: UserRecord, tool: str, **arguments: Any) -> dict[str, Any]:
    """What ``tools/call`` answers ``actor``; a call the server itself refuses fails the test.

    The answer carries its payload twice, as text for a model and as data for a client, and the
    two must say the same thing.
    """
    message: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }
    answer = rig.server.handle_message(rig.context(actor), message)
    assert answer is not None and "result" in answer, answer
    result: dict[str, Any] = answer["result"]
    payload: dict[str, Any] = result["structuredContent"]
    assert json.loads(result["content"][0]["text"]) == payload
    return result


def _answer(rig: Rig, actor: UserRecord, tool: str, **arguments: Any) -> dict[str, Any]:
    """The payload of a call that succeeded."""
    result = _call(rig, actor, tool, **arguments)
    assert result["isError"] is False, result
    payload: dict[str, Any] = result["structuredContent"]
    return payload


def _refusal(
    rig: Rig, actor: UserRecord, tool: str, code: str, status: int, **arguments: Any
) -> dict[str, Any]:
    """The envelope of a call that was refused with ``code``, at the status its code stands for."""
    result = _call(rig, actor, tool, **arguments)
    assert result["isError"] is True, result
    payload: dict[str, Any] = result["structuredContent"]
    assert payload["error_code"] == code, payload
    assert payload["http_status"] == status, payload
    assert payload["message"] and payload["hint"]
    return payload


def _listed(rig: Rig) -> list[dict[str, Any]]:
    """The tools as ``tools/list`` answers them."""
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    answer = rig.server.handle_message(rig.context(rig.owner), message)
    assert answer is not None
    tools: list[dict[str, Any]] = answer["result"]["tools"]
    return tools


# --------------------------------------------------------------------------
# What is registered
# --------------------------------------------------------------------------


def test_the_eleven_tools_are_registered_under_their_names_in_order(rig: Rig) -> None:
    tools = _listed(rig)

    assert [tool["name"] for tool in tools] == list(TOOLS)
    assert _listed(rig) == tools  # the same server lists its tools the same way every time
    assert all(tool["description"] for tool in tools)


def test_every_tool_declares_an_object_schema_and_only_the_readers_say_they_read(
    rig: Rig,
) -> None:
    by_name = {tool["name"]: tool for tool in _listed(rig)}

    for name in TOOLS:
        schema = by_name[name]["inputSchema"]
        assert schema["type"] == "object"
        assert set(schema.get("required", ())) <= set(schema["properties"])
        claims_to_read = by_name[name].get("annotations", {}).get("readOnlyHint") is True
        assert claims_to_read == (name in READERS)


def test_the_contracts_of_the_object_arguments_are_declared_in_the_schemas(rig: Rig) -> None:
    """From ``tools/list`` alone an agent learns what a grid, a calibration and a recommendation."""
    by_name = {tool["name"]: tool for tool in _listed(rig)}

    grid = by_name["compute_coverage"]["inputSchema"]["properties"]["grid"]
    assert grid["required"] == ["bounds_m", "step_m"]
    assert set(grid["properties"]) == {"bounds_m", "step_m", "height_m", "method"}

    calibration = by_name["calibrate_field"]["inputSchema"]
    assert calibration["properties"]["request"]["required"] == [
        "venue_id",
        "field_id",
        "asset_id",
        "asset_version",
    ]
    # A definition a contract names is read from the root of the schema, where JSON Schema looks.
    assert calibration["$defs"]["BindingMap"]["type"] == "object"
    assert "$defs" not in calibration["properties"]["request"]

    recommendation = by_name["recommend_stations"]["inputSchema"]["properties"]["request"]
    assert recommendation["required"] == ["session_id"]


# --------------------------------------------------------------------------
# Submitting a job and following it
# --------------------------------------------------------------------------


def test_submit_simulation_answers_with_the_job_at_once_while_the_scheduler_holds_it(
    rig: Rig,
) -> None:
    """The scheduler held, nothing can start a run: the answer is the job exactly as it was
    admitted, naming who submitted it and under which key."""
    with _scheduler_paused(rig):
        job = _answer(
            rig,
            rig.owner,
            "submit_simulation",
            scenario=tiny_scenario("m2-t03-held"),
            idempotency_key="m2-t03-held",
        )

        assert job["status"] == "pending" and job["job_kind"] == "single_run"
    assert job["submitted_by_user_id"] == rig.owner.user_id
    assert job["idempotency_key"] == "m2-t03-held"
    assert job["target_ref_id"] == "" and job["error_code"] is None


def test_what_a_submission_names_reaches_the_job_and_its_run(rig: Rig) -> None:
    """The engine a submission names runs the job, and what else it names is written where the
    gateway writes what a job was given: the call record of its admission."""
    job = _answer(
        rig,
        rig.owner,
        "submit_simulation",
        scenario=tiny_scenario("m2-t03-named"),
        engine_backend="python_ref",
        venue_ref="campus-small@1.0.0",
        window_ms=50,
    )

    ended = _settled(rig, job["job_id"])
    assert ended.status is JobStatus.SUCCEEDED, ended
    manifest = rig.service.store.get_run_manifest(ended.target_ref_id)
    assert manifest.engine_backend is EngineBackendKind.PYTHON_REF
    admitted = [
        event
        for event in rig.service.pipeline_events(rig.owner, job_id=job["job_id"])
        if event.stage == "gateway_ingest"
    ]
    assert [event.request_summary["venue_ref"] for event in admitted] == ["campus-small@1.0.0"]
    assert [event.request_summary["window_ms"] for event in admitted] == [50]


def test_job_status_answers_the_owner_and_an_administrator(rig: Rig, finished: JobResponse) -> None:
    for actor in (rig.owner, rig.admin):
        job = _answer(rig, actor, "job_status", job_id=finished.job_id)

        assert job["job_id"] == finished.job_id and job["status"] == "succeeded"
        assert job["target_ref_id"] == finished.target_ref_id
        assert job["submitted_by_user_id"] == rig.owner.user_id


def test_job_status_does_not_say_whose_job_it_is_to_anybody_else(
    rig: Rig, finished: JobResponse
) -> None:
    """Another user's job and a job that does not exist are refused alike: nothing in the refusal
    tells one from the other, or names the owner or the run."""
    hidden = _refusal(rig, rig.other, "job_status", NOT_FOUND, 404, job_id=finished.job_id)
    unknown = _refusal(rig, rig.other, "job_status", NOT_FOUND, 404, job_id="job-nobody-submitted")

    assert hidden["message"] == f"job job_id={finished.job_id!r} is not registered"
    assert hidden["details"] == {"job_id": finished.job_id}
    assert unknown["details"] == {"job_id": "job-nobody-submitted"}
    assert {key: value for key, value in hidden.items() if key not in ("message", "details")} == {
        key: value for key, value in unknown.items() if key not in ("message", "details")
    }
    shown = json.dumps(hidden)
    assert rig.owner.user_id not in shown and finished.target_ref_id not in shown


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({}, id="missing"),
        pytest.param({"job_id": None}, id="null"),
        pytest.param({"job_id": 7}, id="a-number"),
        pytest.param({"job_id": ["job-1"]}, id="a-list"),
    ],
)
def test_job_status_refuses_a_job_id_that_is_not_text(rig: Rig, arguments: dict[str, Any]) -> None:
    refused = _refusal(rig, rig.owner, "job_status", NOT_VALID, 400, **arguments)

    assert refused["details"]["argument"] == "job_id"


def test_wait_for_job_follows_a_run_that_starts_while_it_waits(rig: Rig) -> None:
    """The job is waiting for the scheduler when the wait begins, and ends while the wait lasts."""
    with _scheduler_paused(rig):
        job = _answer(rig, rig.owner, "submit_simulation", scenario=tiny_scenario("m2-t03-waited"))
        assert job["status"] == "pending"
        release = threading.Timer(
            0.3, rig.service.control_scheduler, (rig.admin, SchedulerControlPatch(paused=False))
        )
        release.daemon = True
        release.start()
        waited = _answer(
            rig,
            rig.owner,
            "wait_for_job",
            job_id=job["job_id"],
            timeout_s=60.0,
            poll_interval_s=0.02,
        )
        release.join()

    assert set(waited) == {"job", "timed_out"}
    assert waited["timed_out"] is False
    assert waited["job"]["job_id"] == job["job_id"]
    assert waited["job"]["status"] == "succeeded"
    assert waited["job"]["target_ref_id"].startswith("run-")


def test_wait_for_job_gives_up_at_its_deadline_and_says_so(rig: Rig) -> None:
    with _scheduler_paused(rig):
        job = _answer(rig, rig.owner, "submit_simulation", scenario=tiny_scenario("m2-t03-idle"))
        started = time.monotonic()
        waited = _answer(
            rig,
            rig.owner,
            "wait_for_job",
            job_id=job["job_id"],
            timeout_s=0.2,
            poll_interval_s=0.02,
        )
        elapsed = time.monotonic() - started

    assert waited["timed_out"] is True
    assert waited["job"] == job  # the job as it stands: the job as it was admitted
    assert elapsed >= 0.2 and elapsed < 5.0


def test_wait_for_job_answers_at_once_for_a_job_that_has_already_ended(
    rig: Rig, finished: JobResponse
) -> None:
    started = time.monotonic()
    waited = _answer(rig, rig.owner, "wait_for_job", job_id=finished.job_id, timeout_s=0.05)
    elapsed = time.monotonic() - started

    assert waited["timed_out"] is False
    assert waited["job"]["status"] == "succeeded"
    assert elapsed < 5.0


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(0, id="zero"),
        pytest.param(-1, id="negative"),
        pytest.param(61, id="over-sixty"),
        pytest.param("10", id="text"),
        pytest.param(True, id="a-boolean"),
        pytest.param([1], id="a-list"),
        pytest.param(float("nan"), id="not-a-number"),
        pytest.param(float("inf"), id="infinite"),
    ],
)
def test_wait_for_job_refuses_a_timeout_it_cannot_keep(
    rig: Rig, finished: JobResponse, value: Any
) -> None:
    refused = _refusal(
        rig, rig.owner, "wait_for_job", NOT_VALID, 400, job_id=finished.job_id, timeout_s=value
    )

    assert refused["details"]["argument"] == "timeout_s"


def test_wait_for_job_keeps_the_timeouts_it_is_asked_for(rig: Rig, finished: JobResponse) -> None:
    for timeout_s in (0.001, 60):
        waited = _answer(
            rig, rig.owner, "wait_for_job", job_id=finished.job_id, timeout_s=timeout_s
        )

        assert waited["timed_out"] is False


@pytest.mark.parametrize(
    "value", [0.0, 5.0, "0.1", False], ids=["zero", "over-two", "text", "a-boolean"]
)
def test_wait_for_job_refuses_a_polling_interval_it_cannot_keep(
    rig: Rig, finished: JobResponse, value: Any
) -> None:
    refused = _refusal(
        rig,
        rig.owner,
        "wait_for_job",
        NOT_VALID,
        400,
        job_id=finished.job_id,
        poll_interval_s=value,
    )

    assert refused["details"]["argument"] == "poll_interval_s"


def test_wait_for_job_does_not_wait_for_another_users_job(rig: Rig, finished: JobResponse) -> None:
    started = time.monotonic()
    _refusal(rig, rig.other, "wait_for_job", NOT_FOUND, 404, job_id=finished.job_id, timeout_s=30)
    elapsed = time.monotonic() - started

    assert elapsed < 5.0


def test_an_administrator_waits_for_anybodys_job(rig: Rig, finished: JobResponse) -> None:
    waited = _answer(rig, rig.admin, "wait_for_job", job_id=finished.job_id)

    assert waited["timed_out"] is False
    assert waited["job"]["submitted_by_user_id"] == rig.owner.user_id


# --------------------------------------------------------------------------
# Submitting an experiment
# --------------------------------------------------------------------------


def test_submit_experiment_answers_with_the_job_at_once_and_the_experiment_runs(
    rig: Rig,
) -> None:
    experiment = ExperimentSpec(
        experiment_id="m2-t03-experiment",
        scenario=ScenarioSpec.model_validate(tiny_scenario("m2-t03-experiment")),
        seed_list=(7, 8),
    ).model_dump(mode="json")
    with _scheduler_paused(rig):
        job = _answer(rig, rig.owner, "submit_experiment", experiment=experiment)

        assert job["status"] == "pending" and job["job_kind"] == "experiment"
    assert job["submitted_by_user_id"] == rig.owner.user_id

    ended = _settled(rig, job["job_id"])
    assert ended.status is JobStatus.SUCCEEDED
    assert ended.target_ref_id == "m2-t03-experiment"
    assert ended.result["run_count"] == 2  # one run for each seed


#: What is sent in place of a scenario, and whether the refusal lists the fields of an object
#: that is one but does not meet the contract.
NOT_A_SCENARIO = [
    pytest.param({}, False, id="missing"),
    pytest.param({"scenario": None}, False, id="null"),
    pytest.param({"scenario": "a sends to b"}, False, id="not-an-object"),
    pytest.param({"scenario": {"scenario_id": "x"}}, True, id="half-written"),
    pytest.param({"scenario": {"scenario_id": "x", "duration_s": 0.3}}, True, id="no-environment"),
]


@pytest.mark.parametrize("arguments, names_fields", NOT_A_SCENARIO)
def test_submit_simulation_refuses_a_scenario_that_is_not_one(
    rig: Rig, arguments: dict[str, Any], names_fields: bool
) -> None:
    """A malformed scenario is refused before any job is recorded. Where an object is a
    scenario that does not meet the contract, the refusal names the fields that are wrong."""
    before = len(rig.service.store.list_jobs(rig.owner.user_id, limit=500))

    refused = _refusal(rig, rig.owner, "submit_simulation", NOT_VALID, 400, **arguments)

    assert refused["details"]["argument"] == "scenario"
    assert ("errors" in refused["details"]) is names_fields
    if names_fields:
        wrong = [error["field"] for error in refused["details"]["errors"]]
        assert "environment" in wrong
    assert len(rig.service.store.list_jobs(rig.owner.user_id, limit=500)) == before


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({}, id="missing"),
        pytest.param({"experiment": "two seeds"}, id="not-an-object"),
        pytest.param({"experiment": {}}, id="empty"),
        pytest.param({"experiment": {"experiment_id": "x"}}, id="without-a-scenario"),
    ],
)
def test_submit_experiment_refuses_an_experiment_that_is_not_one(
    rig: Rig, arguments: dict[str, Any]
) -> None:
    before = len(rig.service.store.list_jobs(rig.owner.user_id, limit=500))

    refused = _refusal(rig, rig.owner, "submit_experiment", NOT_VALID, 400, **arguments)

    assert refused["details"]["argument"] == "experiment"
    assert len(rig.service.store.list_jobs(rig.owner.user_id, limit=500)) == before


def test_a_scenario_the_host_cannot_run_is_refused_with_the_platforms_own_refusal(
    rig: Rig,
) -> None:
    """What the compiler refuses is the compiler's refusal, in the compiler's own words."""
    unknown = ModelSpecRef(type="prop.no-such-model.v1", version="1.0.0")
    scenario = ScenarioSpec.model_validate(tiny_scenario("m2-t03-unrunnable")).model_copy(
        update={"environment": EnvironmentSpec(propagation=unknown)}
    )

    refused = _refusal(
        rig,
        rig.owner,
        "submit_simulation",
        "CAPABILITY_MISMATCH",
        422,
        scenario=scenario.model_dump(mode="json"),
    )

    assert "argument" not in refused["details"]


def test_a_submission_refuses_an_engine_no_job_can_run_on(rig: Rig) -> None:
    refused = _refusal(
        rig,
        rig.owner,
        "submit_simulation",
        NOT_VALID,
        400,
        scenario=tiny_scenario("m2-t03-engine"),
        engine_backend="ns-2",
    )

    assert refused["details"]["argument"] == "engine_backend"


def test_a_submission_refuses_statistics_windows_that_hold_no_time(rig: Rig) -> None:
    refused = _refusal(
        rig,
        rig.owner,
        "submit_simulation",
        NOT_VALID,
        400,
        scenario=tiny_scenario("m2-t03-windows"),
        window_ms=0,
    )

    assert refused["details"]["argument"] == "window_ms"


# --------------------------------------------------------------------------
# Coverage and its calibration
# --------------------------------------------------------------------------


def test_compute_coverage_computes_a_field_over_a_built_in_venue(rig: Rig) -> None:
    field = _answer(rig, rig.owner, "compute_coverage", venue_id="campus-small", grid=CAMPUS_GRID)

    assert field["venue_id"] == "campus-small" and field["venue_version"] == "1.0.0"
    assert field["field_id"].startswith("coverage-campus-small-")
    assert field["source"] == "builtin_ray_caster"
    assert field["metric"] == "rsrp_dbm" and field["unit"] == "dBm"
    assert field["confidence_level"] == "model_assumption"
    assert {key: field["grid"][key] for key in CAMPUS_GRID} == CAMPUS_GRID
    assert len(field["values"]) == 4  # a row for each step of 100 m in y, from 0 to 300
    assert all(len(row) == 5 for row in field["values"])  # and five steps in x, from 0 to 400
    assert all(math.isfinite(value) for row in field["values"] for value in row)

    named = _answer(
        rig,
        rig.owner,
        "compute_coverage",
        venue_id="campus-small",
        grid=CAMPUS_GRID,
        bundle_id="campus-small-walk",
    )
    assert named["field_id"] == field["field_id"]  # the scene the venue is opened with


def test_a_coverage_field_too_large_for_the_context_is_cut_to_its_first_rows_and_says_so(
    rig: Rig,
) -> None:
    """A field of 61 rows does not fit the context budget: the server keeps what fits and says
    what it left out, while what the field is stays whole."""
    grid = {**CAMPUS_GRID, "step_m": 5.0}

    result = _call(rig, rig.owner, "compute_coverage", venue_id="campus-small", grid=grid)
    field: dict[str, Any] = result["structuredContent"]

    assert result["isError"] is False
    assert field["truncated"] is True and field["omitted_items"] > 0
    assert len(field["values"]) + field["omitted_items"] == 61
    assert all(len(row) == 81 for row in field["values"])
    assert field["field_id"].startswith("coverage-campus-small-")
    assert field["venue_id"] == "campus-small" and field["source"] == "builtin_ray_caster"
    assert field["metric"] == "rsrp_dbm" and field["unit"] == "dBm"
    # The budget is spent on the payload, which the answer carries twice: as text and as data.
    size = len(json.dumps(field, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert size <= DEFAULT_MAX_RESPONSE_BYTES


def test_compute_coverage_does_not_find_a_venue_there_is_no_scene_of_or_another_users(
    rig: Rig, private: Private
) -> None:
    rig.service.twin.save_venue(rig.owner, _laboratory("owner-bare", "1.0.0"))

    for venue_id in ("venue-nobody-stored", "owner-bare", private.venue_id):
        _refusal(
            rig, rig.owner, "compute_coverage", NOT_FOUND, 404, venue_id=venue_id, grid=CAMPUS_GRID
        )


NOT_A_GRID = [
    pytest.param({}, id="missing"),
    pytest.param({"grid": 20}, id="not-an-object"),
    pytest.param({"grid": {}}, id="empty"),
    pytest.param({"grid": {"bounds_m": [0.0, 400.0, 0.0, 300.0]}}, id="without-a-step"),
    pytest.param({"grid": {"step_m": 10.0}}, id="without-bounds"),
    pytest.param({"grid": {"bounds_m": [400.0, 0.0, 0.0, 300.0], "step_m": 10.0}}, id="backwards"),
    pytest.param({"grid": {"bounds_m": [0, 400, 0, 300], "step_m": 0}}, id="a-step-of-zero"),
]


@pytest.mark.parametrize("arguments", NOT_A_GRID)
def test_compute_coverage_refuses_a_grid_that_is_not_one(
    rig: Rig, arguments: dict[str, Any]
) -> None:
    refused = _refusal(
        rig, rig.owner, "compute_coverage", NOT_VALID, 400, venue_id="campus-small", **arguments
    )

    assert refused["details"]["argument"] == "grid"


def test_compute_coverage_does_not_compute_from_another_users_session(
    rig: Rig, lab_session: str
) -> None:
    _refusal(
        rig,
        rig.other,
        "compute_coverage",
        NOT_FOUND,
        404,
        venue_id="lab-studio",
        grid={"bounds_m": [0.0, 17.85, 0.0, 6.9], "step_m": 1.0},
        session_id=lab_session,
    )


def test_a_grid_larger_than_a_field_may_hold_is_refused_as_the_analysis_refuses_it(
    rig: Rig,
) -> None:
    grid = {**CAMPUS_GRID, "step_m": 2.0}

    refused = _refusal(
        rig, rig.owner, "compute_coverage", NOT_VALID, 400, venue_id="campus-small", grid=grid
    )

    assert "20000" in refused["message"]


def test_calibrate_field_fits_a_shipped_field_to_a_walk_the_venue_ships(rig: Rig) -> None:
    fit = _answer(rig, rig.owner, "calibrate_field", request=LAB_CALIBRATION)

    assert fit["field_id"] == "rt-all-2g4"
    assert fit["sample_count"] > 0
    assert fit["corrected_field_id"] == "rt-all-2g4-calibrated"


def test_calibrate_field_does_not_find_a_field_a_walk_or_a_venue_there_is_none_of(
    rig: Rig, private: Private
) -> None:
    for changed in (
        {"field_id": "no-such-field"},
        {"asset_id": "no-such-walk"},
        {"venue_id": private.venue_id},
    ):
        request = {**LAB_CALIBRATION, **changed}
        _refusal(rig, rig.owner, "calibrate_field", NOT_FOUND, 404, request=request)


def test_calibrate_field_does_not_fit_a_field_that_is_not_of_the_venue_named(
    rig: Rig, private: Private
) -> None:
    """The gateway keeps the coverage fields computed on it, for every caller alike. A walk is
    fitted to a field of its own venue only, so the walk of a venue the caller may read is never
    set against a field of a venue they may not."""
    request = {**LAB_CALIBRATION, "field_id": private.field_id}

    refused = _refusal(rig, rig.owner, "calibrate_field", NOT_FOUND, 404, request=request)

    assert refused["details"] == {"field_id": private.field_id, "venue_id": "lab-studio"}


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({}, id="missing"),
        pytest.param({"request": "rt-all-2g4"}, id="not-an-object"),
        pytest.param({"request": {}}, id="empty"),
        pytest.param({"request": {**LAB_CALIBRATION, "field_id": ""}}, id="a-blank-field"),
    ],
)
def test_calibrate_field_refuses_a_request_that_is_not_one(
    rig: Rig, arguments: dict[str, Any]
) -> None:
    refused = _refusal(rig, rig.owner, "calibrate_field", NOT_VALID, 400, **arguments)

    assert refused["details"]["argument"] == "request"


# --------------------------------------------------------------------------
# Runs side by side, and which stations to leave on
# --------------------------------------------------------------------------


def test_compare_runs_puts_real_runs_side_by_side_against_a_baseline(
    rig: Rig, finished: JobResponse, second: JobResponse
) -> None:
    run_id, other_run = finished.target_ref_id, second.target_ref_id

    compared = _answer(
        rig, rig.owner, "compare_runs", run_ids=[other_run, run_id], baseline_run_id=run_id
    )
    assert compared["baseline_run_id"] == run_id
    assert [run["run_id"] for run in compared["runs"]] == [other_run, run_id]
    assert compared["comparable"] is True
    assert set(compared["deltas"]) == {other_run}

    alone = _answer(rig, rig.owner, "compare_runs", run_ids=[run_id])
    assert [run["run_id"] for run in alone["runs"]] == [run_id]


def test_compare_runs_refuses_run_ids_that_are_not_a_list_of_names(rig: Rig) -> None:
    not_a_list: tuple[dict[str, Any], ...] = (
        {},
        {"run_ids": "run-1"},
        {"run_ids": []},
        {"run_ids": [7]},
        {"run_ids": [""]},
        {"run_ids": [None]},
    )
    for arguments in not_a_list:
        refused = _refusal(rig, rig.owner, "compare_runs", NOT_VALID, 400, **arguments)

        assert refused["details"]["argument"] == "run_ids"


def test_compare_runs_does_not_find_another_users_run(
    rig: Rig, finished: JobResponse, others_run: JobResponse
) -> None:
    run_id, hidden = finished.target_ref_id, others_run.target_ref_id

    _refusal(rig, rig.owner, "compare_runs", NOT_FOUND, 404, run_ids=[hidden])
    _refusal(
        rig, rig.owner, "compare_runs", NOT_FOUND, 404, run_ids=[run_id], baseline_run_id=hidden
    )
    _refusal(rig, rig.owner, "compare_runs", NOT_FOUND, 404, run_ids=["run-nobody-made"])


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param({}, id="missing"),
        pytest.param({"request": "walk-test-1"}, id="not-an-object"),
        pytest.param({"request": {}}, id="empty"),
    ],
)
def test_recommend_stations_refuses_a_request_that_is_not_one(
    rig: Rig, arguments: dict[str, Any]
) -> None:
    refused = _refusal(rig, rig.owner, "recommend_stations", NOT_VALID, 400, **arguments)

    assert refused["details"]["argument"] == "request"


def test_recommend_stations_does_not_find_another_users_session_or_none_at_all(
    rig: Rig, lab_session: str
) -> None:
    _refusal(
        rig, rig.other, "recommend_stations", NOT_FOUND, 404, request={"session_id": lab_session}
    )
    _refusal(
        rig,
        rig.owner,
        "recommend_stations",
        NOT_FOUND,
        404,
        request={"session_id": "no-such-session"},
    )


def test_recommend_stations_refuses_to_switch_off_a_live_site_station(
    rig: Rig, lab_session: str
) -> None:
    refused = _refusal(
        rig,
        rig.owner,
        "recommend_stations",
        LIVE_SITE,
        403,
        request={"session_id": lab_session, "candidate_station_ids": ["rru-live-1", "rru-3"]},
    )

    assert refused["details"]["violations"] == ["rru-live-1"]
    assert refused["details"]["reason"] == "live_site_changed"


def test_recommend_stations_recommends_for_the_owners_own_session(
    rig: Rig, lab_session: str
) -> None:
    recommended = _answer(rig, rig.owner, "recommend_stations", request={"session_id": lab_session})

    assert recommended["is_estimate"] is True
    assert recommended["combinations_evaluated"] == 16  # the four branches that are not locked
    assert set(recommended["recommended"]["station_ids"]) >= {"rru-live-1", "rru-live-2"}


# --------------------------------------------------------------------------
# The playback of a run
# --------------------------------------------------------------------------


def test_playback_query_reads_a_finished_run_in_its_three_tiers(
    rig: Rig, finished: JobResponse
) -> None:
    run_id = finished.target_ref_id

    meta = _answer(rig, rig.owner, "playback_query", run_id=run_id)
    assert meta["run_id"] == run_id and meta["scenario_id"] == "m2-t03-run"
    assert meta["frame_count"] == 3 and meta["window_ms"] == 100
    assert {node["node_id"] for node in meta["nodes"]} == {"a", "b"}

    page = _answer(rig, rig.owner, "playback_query", run_id=run_id, mode="frames", limit=10)
    assert page["total_frames"] == 3 and page["next_from_idx"] is None
    assert [frame["window_index"] for frame in page["frames"]] == [0, 1, 2]

    detail = _answer(
        rig, rig.owner, "playback_query", run_id=run_id, mode="detail", window_idx=0, node_id="a"
    )
    assert detail["window_idx"] == 0 and detail["node_id"] == "a"
    assert detail["packets"]
    assert {packet["src_node_id"] for packet in detail["packets"]} == {"a"}


def test_playback_query_pages_the_frames_of_a_long_run(rig: Rig, finished: JobResponse) -> None:
    run_id = finished.target_ref_id

    first = _answer(rig, rig.owner, "playback_query", run_id=run_id, mode="frames", limit=2)
    assert [frame["window_index"] for frame in first["frames"]] == [0, 1]
    assert first["next_from_idx"] == 2

    rest = _answer(
        rig, rig.owner, "playback_query", run_id=run_id, mode="frames", from_idx=2, limit=2
    )
    assert [frame["window_index"] for frame in rest["frames"]] == [2]
    assert rest["next_from_idx"] is None


def test_playback_query_folds_the_run_into_windows_of_another_length(
    rig: Rig, finished: JobResponse
) -> None:
    meta = _answer(rig, rig.owner, "playback_query", run_id=finished.target_ref_id, window_ms=50)

    assert meta["frame_count"] == 6 and meta["window_ms"] == 50


@pytest.mark.parametrize(
    "arguments, at_fault",
    [
        pytest.param({"limit": 0}, "limit", id="no-frames"),
        pytest.param({"limit": 21}, "limit", id="more-than-a-page"),
        pytest.param({"limit": "10"}, "limit", id="limit-as-text"),
        pytest.param({"limit": True}, "limit", id="limit-as-a-boolean"),
        pytest.param({"from_idx": -1}, "from_idx", id="before-the-start"),
        pytest.param({"mode": "summary"}, "mode", id="no-such-tier"),
        pytest.param({"window_ms": 0}, "window_ms", id="windows-of-nothing"),
        pytest.param({"window_ms": 60001}, "window_ms", id="windows-too-long"),
    ],
)
def test_playback_query_refuses_a_page_it_cannot_read(
    rig: Rig, finished: JobResponse, arguments: dict[str, Any], at_fault: str
) -> None:
    refused = _refusal(
        rig,
        rig.owner,
        "playback_query",
        NOT_VALID,
        400,
        run_id=finished.target_ref_id,
        **arguments,
    )

    assert refused["details"]["argument"] == at_fault


def test_playback_query_needs_a_window_and_a_node_for_the_detail(
    rig: Rig, finished: JobResponse
) -> None:
    run_id = finished.target_ref_id
    for arguments in (
        {"mode": "detail"},
        {"mode": "detail", "window_idx": 0},
        {"mode": "detail", "node_id": "a"},
        {"mode": "detail", "window_idx": 0, "node_id": ""},
    ):
        refused = _refusal(
            rig, rig.owner, "playback_query", NOT_VALID, 400, run_id=run_id, **arguments
        )

        assert refused["details"]["reason"] == "missing_argument"
        assert refused["details"]["missing"]


def test_playback_query_does_not_find_another_users_run_or_a_window_the_run_lacks(
    rig: Rig, finished: JobResponse, others_run: JobResponse
) -> None:
    run_id, hidden = finished.target_ref_id, others_run.target_ref_id

    for mode, extra in (
        ("meta", {}),
        ("frames", {}),
        ("detail", {"window_idx": 0, "node_id": "a"}),
    ):
        _refusal(
            rig, rig.other, "playback_query", NOT_FOUND, 404, run_id=run_id, mode=mode, **extra
        )
    _refusal(rig, rig.owner, "playback_query", NOT_FOUND, 404, run_id="run-nobody-made")
    _refusal(
        rig,
        rig.owner,
        "playback_query",
        NOT_FOUND,
        404,
        run_id=hidden,
    )
    _refusal(
        rig,
        rig.owner,
        "playback_query",
        NOT_FOUND,
        404,
        run_id=run_id,
        mode="detail",
        window_idx=99,
        node_id="a",
    )


# --------------------------------------------------------------------------
# The realtime streams
# --------------------------------------------------------------------------


def test_realtime_status_lists_the_streams_of_the_caller_alone_with_their_counts(
    rig: Rig, streams: tuple[str, str]
) -> None:
    own, theirs = streams

    listed = _answer(rig, rig.owner, "realtime_status")
    assert listed["count"] == 1
    assert [stream["config"]["stream_id"] for stream in listed["streams"]] == ["owner-site"]
    assert {"config", "created_at", "updated_at", "counters"} <= set(listed["streams"][0])
    assert listed["streams"][0]["counters"]["received"] == 1
    assert listed["streams"][0]["counters"]["live"] == 1

    others = _answer(rig, rig.other, "realtime_status")
    assert others["count"] == 1
    assert [stream["config"]["stream_id"] for stream in others["streams"]] == ["other-site"]
    assert others["streams"][0]["counters"]["received"] == 0

    every = _answer(rig, rig.admin, "realtime_status")
    assert every["count"] == 2
    assert {stream["config"]["stream_id"] for stream in every["streams"]} == {own, theirs}


def test_realtime_status_reads_one_stream_and_its_snapshot(
    rig: Rig, streams: tuple[str, str]
) -> None:
    own, _ = streams

    read = _answer(rig, rig.owner, "realtime_status", stream_id=own)

    assert set(read) == {"stream", "snapshot"}
    assert read["stream"]["config"]["stream_id"] == own
    assert read["snapshot"]["stream_id"] == own
    assert read["snapshot"]["received"] == 1 and read["snapshot"]["live"] == 1
    assert [entity["node_id"] for entity in read["snapshot"]["entities"]] == ["node-probe-01"]


def test_realtime_status_does_not_find_another_users_stream_or_none_at_all(
    rig: Rig, streams: tuple[str, str]
) -> None:
    own, _ = streams

    _refusal(rig, rig.other, "realtime_status", NOT_FOUND, 404, stream_id=own)
    _refusal(rig, rig.owner, "realtime_status", NOT_FOUND, 404, stream_id="no-such-stream")
    refused = _refusal(rig, rig.owner, "realtime_status", NOT_VALID, 400, stream_id=7)
    assert refused["details"]["argument"] == "stream_id"


# --------------------------------------------------------------------------
# The link that opens a target in the Web Console
# --------------------------------------------------------------------------


def test_open_in_viewport_links_to_what_the_caller_may_read(
    rig: Rig, finished: JobResponse
) -> None:
    constellation = list_constellations()[0].ref
    run_id = finished.target_ref_id
    wanted: tuple[tuple[str, str, dict[str, Any], str, dict[str, Any]], ...] = (
        ("run", run_id, {}, "/twin/playback", {"run_id": run_id}),
        (
            "run",
            run_id,
            {"window_idx": 2},
            "/twin/playback",
            {"run_id": run_id, "window_idx": 2},
        ),
        ("scene", "campus-small-walk", {}, "/twin/workbench", {"bundle_id": "campus-small-walk"}),
        ("venue", "lab-studio", {}, "/twin", {"venue": "lab-studio", "version": "1.1.0"}),
        (
            "venue",
            "lab-studio",
            {"version": "1.1.0"},
            "/twin",
            {"venue": "lab-studio", "version": "1.1.0"},
        ),
        (
            "constellation",
            constellation,
            {},
            "/constellation-view",
            {"constellation": constellation},
        ),
    )

    for kind, target_id, extra, path, params in wanted:
        link = _answer(rig, rig.owner, "open_in_viewport", kind=kind, target_id=target_id, **extra)

        parts = urlsplit(link["url_path"])
        assert (parts.scheme, parts.netloc, parts.path) == ("", "", path)
        assert parse_qs(parts.query) == {key: [str(value)] for key, value in params.items()}
        assert link == {
            "kind": kind,
            "target_id": target_id,
            "url_path": link["url_path"],
            "params": params,
        }


def test_a_venue_is_linked_at_its_newest_version_unless_another_is_named(
    rig: Rig, private: Private
) -> None:
    newest = _answer(rig, rig.other, "open_in_viewport", kind="venue", target_id=private.venue_id)
    assert newest["params"] == {"venue": private.venue_id, "version": "1.1.0"}

    older = _answer(
        rig,
        rig.other,
        "open_in_viewport",
        kind="venue",
        target_id=private.venue_id,
        version="1.0.0",
    )
    assert older["params"]["version"] == "1.0.0"

    _refusal(
        rig,
        rig.other,
        "open_in_viewport",
        NOT_FOUND,
        404,
        kind="venue",
        target_id=private.venue_id,
        version="9.9.9",
    )


def test_open_in_viewport_does_not_link_what_the_caller_may_not_read(
    rig: Rig, others_run: JobResponse, private: Private
) -> None:
    hidden = [
        ("run", others_run.target_ref_id, {}),
        ("scene", private.scene_id, {}),
        ("venue", private.venue_id, {}),
        ("venue", private.venue_id, {"version": "1.1.0"}),
    ]
    unknown = [
        ("run", "run-nobody-made"),
        ("scene", "scene-nobody-saved"),
        ("venue", "venue-nobody-stored"),
        ("constellation", "no-such-constellation"),
    ]

    for kind, target_id, extra in hidden:
        _refusal(
            rig,
            rig.owner,
            "open_in_viewport",
            NOT_FOUND,
            404,
            kind=kind,
            target_id=target_id,
            **extra,
        )
    for kind, target_id in unknown:
        _refusal(rig, rig.owner, "open_in_viewport", NOT_FOUND, 404, kind=kind, target_id=target_id)


def test_open_in_viewport_refuses_a_kind_it_has_no_link_for_and_arguments_of_the_wrong_shape(
    rig: Rig,
) -> None:
    for arguments in (
        {"kind": "station", "target_id": "x"},
        {"target_id": "x"},
        {"kind": 5, "target_id": "x"},
        {"kind": "run"},
        {"kind": "run", "target_id": "x", "window_idx": -1},
        {"kind": "run", "target_id": "x", "window_idx": "1"},
    ):
        refused = _refusal(rig, rig.owner, "open_in_viewport", NOT_VALID, 400, **arguments)

        assert refused["details"]["argument"] in {"kind", "target_id", "window_idx"}


def test_a_viewport_link_is_relative_and_encodes_what_it_names(rig: Rig) -> None:
    """A venue id may hold whatever a user typed, including what a query string gives a meaning
    to: the link carries it as one value."""
    venue_id = "owner venue & venue=2"

    rig.service.twin.save_venue(rig.owner, _laboratory(venue_id, "1.0.0"))
    link = _answer(rig, rig.owner, "open_in_viewport", kind="venue", target_id=venue_id)

    parts = urlsplit(link["url_path"])
    assert (parts.scheme, parts.netloc, parts.path) == ("", "", "/twin")
    assert parse_qs(parts.query) == {"venue": [venue_id], "version": ["1.0.0"]}
    assert link["params"] == {"venue": venue_id, "version": "1.0.0"}
