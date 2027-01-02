"""The boundary tests of the real-scene tools of the MCP server (M3-T06).

The matrix: that the server a transport builds lists the five tools beside those of M2 and M4,
four of them read-only; that ``import_venue``, ``assemble_scene`` and ``map_walk_csv`` are offline
transforms that read no file of the host and store nothing, and refuse a document that is too
large, one that declares an entity, a path sent where a document belongs, and every argument of
the wrong shape with a 400 that names the argument; that ``create_twin_session`` opens a session
on a real store and lets the gateway's own refusals through unchanged — 404 for the venue of
another user, 403 at the boundary of a ``Live Site``, 503 for an ``Engine Backend`` this host
cannot run; and that ``experiment_detail`` answers for the user whose experiment it is and for an
Administrator, and is not found for anybody else.

Every call goes through the real :meth:`McpServer.handle_message` of the server that
:func:`~wsim.mcp.transport_stdio.build_mcp_server` builds. Nothing of the gateway is doubled: one
``GatewayService`` over a real store, three accounts signed in through the gateway itself, and the
reference engine for the runs the last tests make. The three tools that store nothing are called
with a service that fails the test if a tool so much as reads it, and with no file to open.

The metres the tests expect are the ellipsoid's own arc lengths, worked out independently of the
projection under test.
"""

from __future__ import annotations

import builtins
import io
import json
import math
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from uuid import uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from wsim.adapters.csv_walk_mapper import MAX_CSV_BYTES, MAX_CSV_ROWS
from wsim.contracts import (
    BindingMap,
    EngineBackendKind,
    ExperimentSpec,
    JobResponse,
    JobStatus,
    RealtimeEventBatch,
    ResourceNotFoundError,
    ScenarioSpec,
    TwinSceneBundle,
    TwinVenue,
    WsimError,
    sha256_bytes,
    sha256_canonical,
)
from wsim.contracts.enums import RealtimeEventType, RealtimeSourceKind
from wsim.contracts.gateway_api import ExperimentDetail, TwinSessionResponse
from wsim.gateway import GatewayService
from wsim.gateway.app import wsim_error_handler
from wsim.gateway.route_identity import SESSION_COOKIE
from wsim.mcp import DEFAULT_MAX_RESPONSE_BYTES, McpContext, McpServer
from wsim.mcp.transport_http import mcp_router
from wsim.mcp.transport_stdio import build_mcp_server
from wsim.realtime.validator import AcceptedRealtimeEvent, RealtimeEventValidator
from wsim.scene_builders.scene_assembler import MAX_GATEWAYS, MAX_TERMINALS
from wsim.scene_builders.venue_import import MAX_IMPORT_BYTES
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord
from wsim.twin.live import live_site_state

#: The twenty-two tools of M2 (eleven of discovery and scene, eleven of simulation and analysis)
#: and the five that M3 adds, as ``tools/list`` names them: by name.
M2_TOOLS = (
    "calibrate_field",
    "compare_runs",
    "compute_coverage",
    "edit_scene",
    "host_capabilities",
    "inspect_scene",
    "job_status",
    "list_constellations",
    "list_plugins",
    "list_primitives",
    "list_scenes",
    "list_venues",
    "open_in_viewport",
    "playback_query",
    "realtime_status",
    "recommend_stations",
    "save_scene",
    "save_venue",
    "submit_experiment",
    "submit_simulation",
    "validate_scene",
    "wait_for_job",
)
M3_TOOLS = (
    "assemble_scene",
    "create_twin_session",
    "experiment_detail",
    "import_venue",
    "map_walk_csv",
)
#: The tools of M3 that change nothing, and say so where a client reads it.
READ_ONLY = frozenset({"assemble_scene", "experiment_detail", "import_venue", "map_walk_csv"})

#: What each tool of M3 reads, and which of it a call cannot do without.
ARGUMENTS: dict[str, tuple[str, ...]] = {
    "import_venue": (
        "content",
        "venue_id",
        "name",
        "fmt",
        "version",
        "kind",
        "origin",
        "default_height_m",
        "height_datum",
        "seed",
    ),
    "assemble_scene": (
        "venue",
        "bundle_id",
        "name",
        "template",
        "description",
        "duration_s",
        "num_gateways",
        "num_terminals",
        "band_center_hz",
        "bandwidth_hz",
        "tx_power_dbm",
        "rate_pps",
        "enable_handover",
        "policy_params",
        "seed",
        "mac_mode",
        "ul_scheduler",
        "total_prbs",
    ),
    "map_walk_csv": (
        "content",
        "stream_id",
        "column_map",
        "node_id_map",
        "origin_lon_lat",
        "default_object_id",
        "default_dst_node_id",
        "default_height_m",
        "time_origin_iso",
        "source_note",
    ),
    "create_twin_session": ("bundle", "engine_backend", "window_ms"),
    "experiment_detail": ("experiment_id",),
}
REQUIRED: dict[str, frozenset[str]] = {
    "import_venue": frozenset({"content", "venue_id", "name"}),
    "assemble_scene": frozenset({"venue", "bundle_id", "name"}),
    "map_walk_csv": frozenset({"content"}),
    "create_twin_session": frozenset({"bundle"}),
    "experiment_detail": frozenset({"experiment_id"}),
}
#: The defaults each input schema declares, and no others.
DECLARED: dict[str, dict[str, Any]] = {
    "import_venue": {
        "version": "1.0.0",
        "kind": "campus_3d",
        "default_height_m": 12.0,
        "height_datum": "relative_to_ground",
        "seed": 1,
    },
    "assemble_scene": {
        "template": "campus_grid",
        "description": "",
        "duration_s": 10.0,
        "band_center_hz": 2.4e9,
        "bandwidth_hz": 20e6,
        "rate_pps": 20.0,
        "enable_handover": True,
        "mac_mode": "tdma",
        "ul_scheduler": "rr",
        "total_prbs": 50,
    },
    "map_walk_csv": {
        "stream_id": "csv-walk",
        "default_object_id": "probe-1",
        "default_height_m": 1.5,
        "time_origin_iso": "1970-01-01T00:00:00Z",
        "source_note": "",
    },
    "create_twin_session": {"engine_backend": "python_ref", "window_ms": 100},
    "experiment_detail": {},
}

NOT_VALID = "SCHEMA_VALIDATION_ERROR"
NOT_FOUND = "RESOURCE_NOT_FOUND"
LIVE_SITE = "SITE_BOUNDARY_LOCKED"
UNAVAILABLE = "ENGINE_UNAVAILABLE"
#: The keys of the envelope a failed call answers with.
ENVELOPE = frozenset({"error_code", "http_status", "message", "details", "hint"})
#: A job that will not change state again.
ENDED = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)
#: The shape of every refusal that names its argument.
REFUSAL = frozenset({"argument", "reason"})

#: How every account of these tests signs in.
PASSPHRASE = "the-passphrase-of-every-account-of-these-tests"

#: The WGS84 ellipsoid: its semi-major axis in metres and its flattening.
SEMI_MAJOR_AXIS_M = 6378137.0
FLATTENING = 1.0 / 298.257223563
ECCENTRICITY_SQUARED = FLATTENING * (2.0 - FLATTENING)

#: A place as a survey tool exports it: two bodies — one says how tall it is and what it is made
#: of, the other how many storeys it has — and a road between them, all in degrees.
CAMPUS: dict[str, Any] = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {"name": "Block A", "height": "18", "building:material": "glass"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [120.0, 30.0],
                        [120.001, 30.0],
                        [120.001, 30.0008],
                        [120.0, 30.0008],
                        [120.0, 30.0],
                    ]
                ],
            },
        },
        {
            "type": "Feature",
            "properties": {"name": "Block B", "building:levels": "4"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [120.0016, 30.0002],
                        [120.0024, 30.0002],
                        [120.0024, 30.0012],
                        [120.0016, 30.0012],
                        [120.0016, 30.0002],
                    ]
                ],
            },
        },
        {
            "type": "Feature",
            "properties": {"highway": "footway", "name": "Walk"},
            "geometry": {
                "type": "LineString",
                "coordinates": [[120.0005, 30.0004], [120.0012, 30.0006], [120.002, 30.0007]],
            },
        },
    ],
}
CAMPUS_TEXT = json.dumps(CAMPUS)

#: The first body and the road of the campus as OpenStreetMap writes them.
OSM_TEXT = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6" generator="these tests">
  <node id="1" lat="30.0000" lon="120.0000"/>
  <node id="2" lat="30.0000" lon="120.0010"/>
  <node id="3" lat="30.0008" lon="120.0010"/>
  <node id="4" lat="30.0008" lon="120.0000"/>
  <node id="5" lat="30.0004" lon="120.0005"/>
  <node id="6" lat="30.0006" lon="120.0012"/>
  <node id="7" lat="30.0007" lon="120.0020"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/>
    <tag k="building" v="yes"/>
    <tag k="name" v="Block A"/>
    <tag k="height" v="21.5"/>
    <tag k="building:material" v="brick"/>
  </way>
  <way id="11">
    <nd ref="5"/><nd ref="6"/><nd ref="7"/>
    <tag k="highway" v="footway"/>
  </way>
</osm>
"""

#: Where the walk below starts, in degrees: its longitude and its latitude.
LON0, LAT0 = 116.4, 39.9
#: A walk in Beijing as a survey tool exports it: three readings of one probe, the first where the
#: walk starts. Longitude comes after latitude, and the headers are the tool's own.
WGS84_CSV = (
    "time,lat,lng,rsrp,cell_id,ue_id\n"
    "2026-12-20T10:00:00Z,39.9,116.4,-80.5,cell-3,ue-7\n"
    "2026-12-20T10:00:01Z,39.9,116.401,-82.25,cell-3,ue-7\n"
    "2026-12-20T10:00:02Z,39.901,116.4,-79.0,cell-4,ue-7\n"
)
#: The same kind of walk in the metres of a local frame, with headers of its own.
ENU_CSV = "time,x_m,y_m,z_m,sinr,probe_id\n0,1.5,2.5,1.2,12.5,p1\n1,2.5,3.5,1.2,13.0,p1\n"

#: What the template of each name makes: how many gateways and terminals, and the path-loss
#: exponent of the scene.
TEMPLATES = {
    "campus_grid": ((4, 6), 3.0),
    "indoor_office": ((3, 4), 3.5),
    "corridor_handover": ((3, 2), 2.8),
}

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "guide" / "agent-workflows.md"


def metres_north(lat_deg: float, dlat_deg: float) -> float:
    """Metres along a meridian for ``dlat_deg`` of latitude around ``lat_deg``."""
    phi = math.radians(lat_deg)
    squared = ECCENTRICITY_SQUARED * math.sin(phi) ** 2
    denominator = 1.0 - squared
    curvature = SEMI_MAJOR_AXIS_M * (1.0 - ECCENTRICITY_SQUARED)
    curvature /= denominator * math.sqrt(denominator)
    return curvature * math.radians(dlat_deg)


def metres_east(lat_deg: float, dlon_deg: float) -> float:
    """Metres along a parallel for ``dlon_deg`` of longitude at ``lat_deg``."""
    phi = math.radians(lat_deg)
    curvature = SEMI_MAJOR_AXIS_M / math.sqrt(1.0 - ECCENTRICITY_SQUARED * math.sin(phi) ** 2)
    return curvature * math.cos(phi) * math.radians(dlon_deg)


def campus(note: str = "") -> str:
    """The campus document with a feature that only says ``note``: a point imports nothing."""
    padding = {
        "type": "Feature",
        "properties": {"note": note},
        "geometry": {"type": "Point", "coordinates": [120.0, 30.0]},
    }
    return json.dumps({**CAMPUS, "features": [*CAMPUS["features"], padding]}, ensure_ascii=False)


def walk_of(total_bytes: int, *, fill: str = "x", rows: int = 43) -> str:
    """A walk whose text takes exactly ``total_bytes`` of UTF-8.

    The bytes are made up by a column nothing reads, in notes of at most 100,000 characters, so
    that no field is longer than the CSV reader takes.
    """
    per_row = 100_000

    def text(notes: list[str]) -> str:
        lines = ["timestamp,longitude,latitude,rsrp_dbm,ue_id,note"]
        lines += [f"{index},116.4,39.9,-80.5,ue-7,{note}" for index, note in enumerate(notes)]
        return "\n".join(lines) + "\n"

    width = len(fill.encode("utf-8"))
    spare = total_bytes - len(text([""] * rows).encode("utf-8"))
    full, rest = divmod(spare // width, per_row)
    notes = [fill * per_row] * full + [fill * rest + "x" * (spare % width)]
    notes += [""] * (rows - full - 1)
    walked = text(notes)
    assert len(walked.encode("utf-8")) == total_bytes
    return walked


def tiny_scenario(scenario_id: str) -> dict[str, Any]:
    """The smallest scenario with packets to play back: two nodes forty metres apart, one link and
    one flow of a hundred packets a second for 0.3 s, as an agent would send it."""
    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "tx_slots": [0]}
    interface = {
        "interface_id": "rf0",
        "band_center_hz": 2.4e9,
        "bandwidth_hz": 20e6,
        "tx_power_dbm": 20.0,
        "antenna": {"type": "ant.isotropic.v1", "version": "1.0.0"},
        "protocol_stack": {"type": "mac.tdma.v1", "version": "1.0.0", "params": slot},
    }
    profile = {
        "profile_id": "node",
        "role": "terminal",
        "mobility": {"type": "mob.static.v1", "version": "1.0.0"},
        "interfaces": [interface],
    }
    return {
        "scenario_id": scenario_id,
        "duration_s": 0.3,
        "environment": {"propagation": {"type": "prop.free_space.v1", "version": "1.0.0"}},
        "node_profiles": {"node": profile},
        "nodes": {
            "a": {"node_id": "a", "profile_id": "node", "position_m": [0.0, 0.0, 1.5]},
            "b": {"node_id": "b", "profile_id": "node", "position_m": [40.0, 0.0, 1.5]},
        },
        "logical_links": {
            "a>b": {
                "link_id": "a>b",
                "src_node_id": "a",
                "src_interface_id": "rf0",
                "dst_node_id": "b",
                "dst_interface_id": "rf0",
            }
        },
        "traffic_flows": {
            "f": {
                "flow_id": "f",
                "src_node_id": "a",
                "dst_node_id": "b",
                "model": {
                    "type": "traffic.cbr.v1",
                    "version": "1.0.0",
                    "params": {"rate_pps": 100.0},
                },
                "start_s": 0.0,
                "stop_s": 0.3,
                "packet_size_bytes": 64,
                "mcs": 0,
            }
        },
        "base_seed": 7,
    }


# ---------------------------------------------------------------------------
# One real gateway, three accounts signed in through it, and how a tool is called
# ---------------------------------------------------------------------------


class Gateway(NamedTuple):
    """A gateway over a real store, the server a transport builds, and three accounts the gateway
    itself authenticated."""

    service: GatewayService
    server: McpServer
    admin: UserRecord
    owner: UserRecord
    other: UserRecord


class Answer(NamedTuple):
    """What one ``tools/call`` answered: its payload, whether it is a failure, and its text."""

    payload: dict[str, Any]
    is_error: bool
    text: str


class Unread:
    """Stands in for the gateway service: a tool that stores nothing reads nothing of it, so the
    first thing such a tool reads from the service fails the test."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a tool read {name!r} of the gateway service")


class Offline(NamedTuple):
    """How a tool that stores nothing is called: as the owner, with the service nothing reads."""

    server: McpServer
    user: UserRecord
    service: Unread

    def __call__(
        self, name: str, arguments: dict[str, Any], *, budget: int = DEFAULT_MAX_RESPONSE_BYTES
    ) -> Answer:
        return _call(self.server, self.service, self.user, name, arguments, budget=budget)


def _not_json(name: str) -> Any:
    """``json`` calls this for ``NaN``, ``Infinity`` and ``-Infinity``, which are not JSON."""
    raise ValueError(f"{name} is not a JSON value")


def _finite_everywhere(value: Any) -> None:
    """Fail if a number of ``value`` is not finite, wherever it lies."""
    if isinstance(value, float):
        assert math.isfinite(value), value
    elif isinstance(value, dict):
        for item in value.values():
            _finite_everywhere(item)
    elif isinstance(value, list):
        for item in value:
            _finite_everywhere(item)


def _call(
    server: McpServer,
    service: Any,
    user: UserRecord,
    name: str,
    arguments: dict[str, Any],
    *,
    budget: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> Answer:
    """Call ``name`` with ``arguments`` as ``user``, through the dispatcher and no shortcut.

    What comes back is read as a client reads it: the same data as text and as
    ``structuredContent``, both strict JSON inside the context budget.
    """
    context = McpContext(service=service, actor=user, max_response_bytes=budget)
    message = {
        "jsonrpc": "2.0",
        "id": 11,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    response = server.handle_message(context, message)
    assert response is not None and set(response) == {"jsonrpc", "id", "result"}, response
    assert response["id"] == 11  # a tool's failure is a result, and never a JSON-RPC error
    result: dict[str, Any] = response["result"]
    assert isinstance(result, dict) and set(result) == {"content", "structuredContent", "isError"}
    assert [block["type"] for block in result["content"]] == ["text"]
    text: str = result["content"][0]["text"]
    payload = result["structuredContent"]
    assert isinstance(payload, dict)
    assert json.loads(text, parse_constant=_not_json) == payload
    assert len(text.encode("utf-8")) <= budget
    _finite_everywhere(payload)
    return Answer(payload, result["isError"] is True, text)


def _ok(
    gateway: Gateway,
    user: UserRecord,
    name: str,
    arguments: dict[str, Any],
    *,
    budget: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """The payload of a call to the gateway that succeeded."""
    answer = _call(gateway.server, gateway.service, user, name, arguments, budget=budget)
    assert answer.is_error is False, answer.payload
    return answer.payload


def _refused(
    gateway: Gateway, user: UserRecord, name: str, arguments: dict[str, Any], code: str, status: int
) -> dict[str, Any]:
    """The envelope of a call to the gateway that should fail with ``code`` at ``status``."""
    answer = _call(gateway.server, gateway.service, user, name, arguments)
    assert answer.is_error is True, answer.payload
    assert set(answer.payload) == ENVELOPE, answer.payload
    assert answer.payload["error_code"] == code, answer.payload
    assert answer.payload["http_status"] == status, answer.payload
    assert answer.payload["message"] and answer.payload["hint"]
    return answer.payload


def _made(offline: Offline, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The payload of a call that stores nothing and succeeded."""
    answer = offline(name, arguments)
    assert answer.is_error is False, answer.payload
    return answer.payload


def _bad_request(
    offline: Offline, name: str, arguments: dict[str, Any], argument: str
) -> dict[str, Any]:
    """The envelope of a call refused with a 400 that names ``argument``."""
    answer = offline(name, arguments)
    assert answer.is_error is True, answer.payload
    assert set(answer.payload) == ENVELOPE, answer.payload
    assert answer.payload["error_code"] == NOT_VALID, answer.payload
    assert answer.payload["http_status"] == 400, answer.payload
    assert set(answer.payload["details"]) >= REFUSAL, answer.payload
    assert answer.payload["details"]["argument"] == argument, answer.payload
    return answer.payload


@pytest.fixture(scope="module")
def gateway(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Gateway]:
    """A gateway over a real store in a temporary directory, and the server a transport builds.

    Its first account is the administrator the store is opened with; the two others are created
    through the gateway, and all three are then read back from a real sign-in, as a transport reads
    a caller.
    """
    with SqliteArtifactStore(tmp_path_factory.mktemp("mcp-m3-tools") / "store") as store:
        service = GatewayService(store)
        try:
            admin = service.bootstrap_administrator("admin", PASSPHRASE)
            service.create_user(admin, "alice", PASSPHRASE, is_admin=False)
            service.create_user(admin, "bob", PASSPHRASE, is_admin=False)
            signed_in = []
            for username in ("admin", "alice", "bob"):
                session = service.sign_in(username, PASSPHRASE)
                user = service.authenticate(session_id=session.session_id)
                assert user is not None and user.username == username
                signed_in.append(user)
            yield Gateway(service, build_mcp_server(), *signed_in)
        finally:
            service.close()


@pytest.fixture
def offline(gateway: Gateway, monkeypatch: pytest.MonkeyPatch) -> Iterator[Offline]:
    """How a tool that stores nothing is called, with no file of the host that can be opened.

    An ``OSError`` and not an ``AssertionError`` is what an opening meets, so that a failure of the
    test is still reported with its source lines; what was opened is kept, and fails the test at
    the end.
    """
    opened: list[Any] = []

    def refused(path: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(path)
        raise OSError(f"no file of the host is read here: {path!r}")

    monkeypatch.setattr(builtins, "open", refused)
    monkeypatch.setattr(io, "open", refused)
    monkeypatch.setattr(os, "open", refused)
    yield Offline(gateway.server, gateway.owner, Unread())
    assert opened == [], f"a tool opened a file of the host: {opened!r}"


@pytest.fixture
def tag() -> str:
    """A short name of this test's own, so no two tests store a venue under one id."""
    return uuid4().hex[:10]


def _settled(gateway: Gateway, job_id: str, *, timeout_s: float = 180.0) -> JobResponse:
    """The job once the gateway records it as ended, read without the tools under test."""
    deadline = time.monotonic() + timeout_s
    job = gateway.service.get_job(job_id)
    while job.status not in ENDED:
        if time.monotonic() > deadline:
            raise AssertionError(f"job {job_id} did not end within {timeout_s:g} s")
        time.sleep(0.02)
        job = gateway.service.get_job(job_id)
    return job


# ---------------------------------------------------------------------------
# Registration: five tools beside the twenty-two, each with a schema that says what it needs
# ---------------------------------------------------------------------------


def test_the_server_a_transport_builds_lists_45_tools_and_says_which_of_the_new_ones_read() -> None:
    """The twenty-two tools of M2, the five of M3 and the eighteen of M4, each once. Four of the
    five of M3 change nothing and say so; the one that opens a session says nothing of the kind."""
    tools = build_mcp_server().list_tools()
    by_name = {tool["name"]: tool for tool in tools}

    assert len(tools) == 45 == len(by_name)
    assert set(M2_TOOLS) | set(M3_TOOLS) <= set(by_name)
    assert len(set(by_name) - set(M2_TOOLS) - set(M3_TOOLS)) == 18
    for name in READ_ONLY:
        assert by_name[name]["annotations"] == {"readOnlyHint": True}, name
    assert READ_ONLY | {"create_twin_session"} == set(M3_TOOLS)
    assert "annotations" not in by_name["create_twin_session"]


@pytest.mark.parametrize("name", M3_TOOLS)
def test_each_tool_declares_the_arguments_it_reads_and_no_other(name: str) -> None:
    """The input schema names every argument the tool reads, the required ones among them, says
    of each what it is and what it is for, and declares a default for exactly those that have
    one."""
    tool = next(tool for tool in build_mcp_server().list_tools() if tool["name"] == name)

    assert tool["description"].strip()
    schema = tool["inputSchema"]
    assert schema["type"] == "object"
    assert set(schema["properties"]) == set(ARGUMENTS[name])
    assert set(schema["required"]) == REQUIRED[name]
    for argument, described in schema["properties"].items():
        assert described["type"] in {"string", "integer", "number", "boolean", "object", "array"}
        assert described["description"].strip(), argument
    declared = {
        argument: described["default"]
        for argument, described in schema["properties"].items()
        if "default" in described
    }
    assert declared == DECLARED[name]
    assert not REQUIRED[name] & set(declared)


# ---------------------------------------------------------------------------
# import_venue: a Twin Venue from a document the caller sent
# ---------------------------------------------------------------------------

#: The smallest call that imports the campus.
IMPORT: dict[str, Any] = {"content": CAMPUS_TEXT, "venue_id": "campus-a", "name": "Campus A"}


def test_import_venue_makes_a_twin_venue_from_a_geojson_document_the_caller_sent(
    offline: Offline,
) -> None:
    """The polygons become obstacles and the line a route, in metres east and north of the origin
    the caller named; the venue takes the id and the name it was given."""
    answer = _made(offline, "import_venue", {**IMPORT, "origin": [120.0, 30.0]})

    # The answer is the contract's own JSON: read back by the contract and written again, it is
    # the same document.
    assert TwinVenue.model_validate(answer).model_dump(mode="json") == answer
    assert (answer["venue_id"], answer["name"]) == ("campus-a", "Campus A")
    assert (answer["version"], answer["kind"], answer["seed"]) == ("1.0.0", "campus_3d", 1)
    assert answer["site_boundary"]["has_live_site"] is False

    first, second = answer["obstacles"]
    assert [obstacle["obstacle_id"] for obstacle in answer["obstacles"]] == [
        "obstacle-0001",
        "obstacle-0002",
    ]
    assert (first["obstacle_id"], first["shape"], first["name"]) == (
        "obstacle-0001",
        "polygon",
        "Block A",
    )
    assert len(first["footprint_m"]) == 4
    assert (first["material"], first["attenuation_db"]) == ("glass", 3.0)
    across, up = metres_east(30.0, 0.001), metres_north(30.0004, 0.0008)
    # Within a ten-thousandth: the tangent plane bends an edge that runs east by under half a
    # millimetre over a hundred metres.
    assert first["size_m"] == pytest.approx([across, up, 18.0], rel=1e-4)
    # The body rises from the ground: its base is at zero and its top at its own height.
    assert first["position_m"] == pytest.approx([across / 2, up / 2, 0.0], rel=1e-4, abs=1e-9)
    # A body that says only how many storeys it has is given 3.5 m for each, and a body that names
    # no material is concrete, which a wave crosses at a loss of 12 dB.
    assert (second["material"], second["attenuation_db"]) == ("concrete", 12.0)
    assert second["size_m"][2] == pytest.approx(4 * 3.5)
    assert (second["site_locked"], second["editable"]) == (False, True)

    route, *others = answer["routes"]
    assert others == []
    assert (route["route_id"], route["closed_loop"]) == ("route-0001", False)
    assert route["waypoints_m"][0] == pytest.approx(
        [metres_east(30.0004, 0.0005), metres_north(30.0002, 0.0004), 0.0], rel=1e-4, abs=1e-9
    )
    assert len(route["waypoints_m"]) == 3

    min_x, max_x, min_y, max_y, min_z, max_z = answer["bounds_m"]
    # The bounds reach ten metres beyond everything in the venue, and ten above its tallest body.
    assert (min_x, min_y, min_z, max_z) == (-10.0, -10.0, 0.0, 28.0)
    assert max_x == pytest.approx(metres_east(30.0002, 0.0024) + 10.0, rel=1e-9)
    assert max_y == pytest.approx(metres_north(30.0006, 0.0012) + 10.0, rel=1e-4)

    note = answer["coordinate_system"]["origin_note"]
    assert note.startswith("Imported from GeoJSON.")
    assert "Origin (lon0, lat0, alt0) = (120.0, 30.0, 0.0), given by the caller." in note
    # The digest is of the text the caller sent, and of nothing else.
    assert note.endswith(f"Source SHA-256: {sha256_bytes(CAMPUS_TEXT.encode('utf-8'))}.")


def test_import_venue_makes_a_twin_venue_from_an_osm_xml_document(offline: Offline) -> None:
    """A closed way tagged ``building`` becomes an obstacle and a way tagged ``highway`` a route;
    the format is read from the document when the caller names none."""
    told = _made(offline, "import_venue", {**IMPORT, "content": OSM_TEXT, "fmt": "osm_xml"})
    found = _made(offline, "import_venue", {**IMPORT, "content": OSM_TEXT})

    assert told == found
    TwinVenue.model_validate(told)
    obstacle, *bodies = told["obstacles"]
    route, *roads = told["routes"]
    assert bodies == [] and roads == []
    assert (obstacle["obstacle_id"], obstacle["name"]) == ("obstacle-0001", "Block A")
    assert (obstacle["material"], obstacle["attenuation_db"]) == ("brick", 12.0)
    assert obstacle["size_m"] == pytest.approx(
        [metres_east(30.0, 0.001), metres_north(30.0004, 0.0008), 21.5], rel=1e-4
    )
    assert (route["route_id"], len(route["waypoints_m"])) == ("route-0001", 3)
    assert told["coordinate_system"]["origin_note"].startswith("Imported from OSM XML.")


def test_import_venue_stores_nothing_and_reads_nothing_of_the_gateway(
    offline: Offline, gateway: Gateway
) -> None:
    """The venue is answered and not stored: the library of the user is as it was, and the same
    document makes the same venue each time."""
    before = _ok(gateway, gateway.owner, "list_venues", {})

    first = _made(offline, "import_venue", IMPORT)
    second = _made(offline, "import_venue", dict(IMPORT))

    assert first == second
    assert _ok(gateway, gateway.owner, "list_venues", {}) == before
    with pytest.raises(ResourceNotFoundError):
        gateway.service.twin.get_venue(gateway.owner, "campus-a", "1.0.0")


def test_import_venue_takes_what_the_caller_says_of_the_venue(offline: Offline) -> None:
    """The kind, the version, the seed and the datum of the caller are the venue's own."""
    answer = _made(
        offline,
        "import_venue",
        {**IMPORT, "kind": "factory", "version": "2.0.0", "seed": 9, "fmt": "geojson"},
    )
    assert (answer["kind"], answer["version"], answer["seed"]) == ("factory", "2.0.0", 9)
    assert "height_datum: relative_to_ground" in answer["coordinate_system"]["origin_note"]

    above_sea = _made(offline, "import_venue", {**IMPORT, "height_datum": "amsl"})
    assert "height_datum: amsl" in above_sea["coordinate_system"]["origin_note"]
    assert "altitudes above mean sea level" in above_sea["coordinate_system"]["origin_note"]


def test_import_venue_gives_a_body_that_says_no_height_the_default_height(
    offline: Offline,
) -> None:
    """Twelve metres unless the caller names another height."""
    without = {**CAMPUS["features"][1], "properties": {"name": "Block B"}}
    document = json.dumps({**CAMPUS, "features": [without, CAMPUS["features"][2]]})

    default = _made(offline, "import_venue", {**IMPORT, "content": document})
    asked = _made(offline, "import_venue", {**IMPORT, "content": document, "default_height_m": 7.5})

    assert default["obstacles"][0]["size_m"][2] == 12.0
    assert asked["obstacles"][0]["size_m"][2] == 7.5


def test_import_venue_refuses_a_document_past_the_limit_counted_in_utf_8(offline: Offline) -> None:
    """Four mebibytes of UTF-8 at the most. A document of fewer characters than that is still too
    large when its characters take two bytes or three; one of exactly the limit is taken."""
    room = MAX_IMPORT_BYTES - len(campus().encode("utf-8"))
    at_limit = campus("x" * room)
    assert len(at_limit) == MAX_IMPORT_BYTES  # of ASCII: as many characters as bytes
    assert len(at_limit.encode("utf-8")) == MAX_IMPORT_BYTES
    assert len(_made(offline, "import_venue", {**IMPORT, "content": at_limit})["obstacles"]) == 2

    one_over = campus("x" * (room + 1))
    assert len(one_over.encode("utf-8")) == MAX_IMPORT_BYTES + 1
    refused = _bad_request(offline, "import_venue", {**IMPORT, "content": one_over}, "content")
    assert refused["details"]["reason"] == "import_too_large"
    assert refused["details"]["limit"] == MAX_IMPORT_BYTES

    for fill, width in (("é", 2), ("氵", 3)):
        # More bytes than the limit and fewer characters: a count of characters would let it pass.
        document = campus(fill * (MAX_IMPORT_BYTES // width + 1))
        assert len(document) <= MAX_IMPORT_BYTES < len(document.encode("utf-8"))
        refused = _bad_request(offline, "import_venue", {**IMPORT, "content": document}, "content")
        assert refused["details"]["reason"] == "import_too_large"


def test_import_venue_refuses_a_document_that_declares_an_entity_before_parsing_it(
    offline: Offline,
) -> None:
    """No doctype and no entity is ever expanded, so no file an entity names is ever opened."""
    doctype = OSM_TEXT.replace(
        "<osm ", '<!DOCTYPE osm [<!ENTITY x SYSTEM "file:///etc/passwd">]><osm '
    )
    entity = OSM_TEXT.replace("<osm ", "<!ENTITY x 'y'><osm ")
    lower = OSM_TEXT.replace("<osm ", "<!doctype osm><osm ")
    for document in (doctype, entity, lower):
        assert document != OSM_TEXT
        answer = offline("import_venue", {**IMPORT, "content": document})
        assert answer.is_error is True, answer.payload
        assert answer.payload["error_code"] == NOT_VALID
        assert answer.payload["http_status"] == 400
        assert answer.payload["details"]["reason"] == "xml_entity_forbidden"


def test_import_venue_reads_a_path_as_text_and_never_as_a_file(offline: Offline) -> None:
    """The content is the document. A path sent in its place is text that is neither GeoJSON nor
    OSM XML, and nothing is opened."""
    refused = _not_taken(
        offline, "import_venue", {**IMPORT, "content": "/etc/passwd"}, "unknown_format"
    )
    assert set(refused["details"]) == {"reason"}

    # A path sent under a name of its own is no content at all.
    arguments = {"path": "/etc/passwd", "venue_id": "campus-a", "name": "Campus A"}
    missing = _bad_request(offline, "import_venue", arguments, "content")
    assert missing["details"]["reason"] == "missing_argument"


@pytest.mark.parametrize(
    ("argument", "value", "reason"),
    [
        pytest.param("fmt", "kml", "not_one_of", id="fmt-unknown"),
        pytest.param("fmt", "", "not_one_of", id="fmt-empty"),
        pytest.param("fmt", 5, "wrong_type", id="fmt-number"),
        pytest.param("fmt", True, "wrong_type", id="fmt-boolean"),
        pytest.param("kind", "attic", "not_one_of", id="kind-unknown"),
        pytest.param("kind", 3, "wrong_type", id="kind-number"),
        pytest.param("kind", True, "wrong_type", id="kind-boolean"),
        pytest.param("height_datum", "wgs84", "not_one_of", id="datum-unknown"),
        pytest.param("height_datum", 0, "wrong_type", id="datum-number"),
        pytest.param("origin", [120.0], "wrong_type", id="origin-one-number"),
        pytest.param("origin", [120.0, 30.0, 0.0], "wrong_type", id="origin-three-numbers"),
        pytest.param("origin", "120,30", "wrong_type", id="origin-text"),
        pytest.param("origin", {"lon": 120.0, "lat": 30.0}, "wrong_type", id="origin-object"),
        pytest.param("origin", [True, 30.0], "wrong_type", id="origin-boolean"),
        pytest.param("origin", ["120", 30.0], "wrong_type", id="origin-text-inside"),
        pytest.param("origin", [200.0, 30.0], "out_of_range", id="origin-longitude"),
        pytest.param("origin", [120.0, -91.0], "out_of_range", id="origin-latitude"),
    ],
)
def test_import_venue_refuses_an_option_that_is_not_one_it_takes(
    offline: Offline, argument: str, value: Any, reason: str
) -> None:
    refused = _bad_request(offline, "import_venue", {**IMPORT, argument: value}, argument)
    assert refused["details"]["reason"] == reason


@pytest.mark.parametrize(
    ("argument", "value", "reason"),
    [
        pytest.param("seed", True, "wrong_type", id="seed-boolean"),
        pytest.param("seed", -1, "out_of_range", id="seed-negative"),
        pytest.param("seed", 1.5, "wrong_type", id="seed-fraction"),
        pytest.param("seed", "1", "wrong_type", id="seed-text"),
        pytest.param("default_height_m", True, "wrong_type", id="height-boolean"),
        pytest.param("default_height_m", 0, "out_of_range", id="height-zero"),
        pytest.param("default_height_m", -3.0, "out_of_range", id="height-negative"),
        pytest.param("default_height_m", "12", "wrong_type", id="height-text"),
        pytest.param("version", "", "empty", id="version-empty"),
        pytest.param("version", 2, "wrong_type", id="version-number"),
    ],
)
def test_import_venue_refuses_a_seed_a_height_or_a_version_that_makes_no_sense(
    offline: Offline, argument: str, value: Any, reason: str
) -> None:
    """A ``bool`` is neither a whole number nor a count of metres, whatever Python reads it as:
    the importer alone would take ``seed: true`` for a seed of one."""
    refused = _bad_request(offline, "import_venue", {**IMPORT, argument: value}, argument)
    assert refused["details"]["reason"] == reason


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf, 10**400])
@pytest.mark.parametrize("argument", ["default_height_m", "origin"])
def test_import_venue_refuses_a_number_that_is_not_finite(
    offline: Offline, argument: str, value: float
) -> None:
    """NaN, an infinity and a whole number too large for any float reach no projection."""
    given = [value, 30.0] if argument == "origin" else value
    refused = _bad_request(offline, "import_venue", {**IMPORT, argument: given}, argument)
    assert refused["details"]["reason"] == "out_of_range"


@pytest.mark.parametrize("argument", sorted(REQUIRED["import_venue"]))
@pytest.mark.parametrize("sent", ["null", "omitted"])
def test_a_required_argument_of_import_venue_cannot_be_left_out_or_sent_null(
    offline: Offline, argument: str, sent: str
) -> None:
    arguments = {key: value for key, value in IMPORT.items() if key != argument}
    if sent == "null":
        arguments[argument] = None
    refused = _bad_request(offline, "import_venue", arguments, argument)
    assert refused["details"]["reason"] == "missing_argument"


@pytest.mark.parametrize("argument", ["venue_id", "name"])
@pytest.mark.parametrize(
    ("value", "reason"), [("", "empty"), (5, "wrong_type"), (True, "wrong_type")]
)
def test_import_venue_refuses_an_id_or_a_name_that_is_empty_or_not_text(
    offline: Offline, argument: str, value: Any, reason: str
) -> None:
    refused = _bad_request(offline, "import_venue", {**IMPORT, argument: value}, argument)
    assert refused["details"]["reason"] == reason


@pytest.mark.parametrize("value", [5, True, [], {}, b"<osm/>"])
def test_import_venue_refuses_a_document_that_is_not_text(offline: Offline, value: Any) -> None:
    refused = _bad_request(offline, "import_venue", {**IMPORT, "content": value}, "content")
    assert refused["details"]["reason"] == "wrong_type"


def test_import_venue_takes_null_for_an_option_left_out(offline: Offline) -> None:
    """A client that sends every optional property of the schema as ``null`` is heard as one that
    sent the required ones alone."""
    named = {
        name: None for name in ARGUMENTS["import_venue"] if name not in REQUIRED["import_venue"]
    }
    assert _made(offline, "import_venue", {**IMPORT, **named}) == _made(
        offline, "import_venue", IMPORT
    )


@pytest.mark.parametrize("argument", ["content", "name"])
def test_import_venue_refuses_text_that_is_not_utf8(offline: Offline, argument: str) -> None:
    """A string that cannot be written as UTF-8 is not text a document or a name is made of."""
    value = CAMPUS_TEXT + "\ud800" if argument == "content" else "N\ud800ame"
    refused = _bad_request(offline, "import_venue", {**IMPORT, argument: value}, argument)
    assert refused["details"]["reason"] == "not_utf8"


# ---------------------------------------------------------------------------
# assemble_scene: a scene laid out in a Twin Venue by a template
# ---------------------------------------------------------------------------

#: What a call that assembles a scene cannot do without, beside its venue.
ASSEMBLE: dict[str, Any] = {"bundle_id": "campus-a-scene", "name": "Scene A"}


def imported(offline: Offline) -> dict[str, Any]:
    """A Twin Venue as ``import_venue`` answers it: what ``assemble_scene`` is given."""
    return _made(offline, "import_venue", IMPORT)


def _built(gateway: Gateway, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """What a tool that stores nothing answers the owner, called with nothing of the gateway."""
    return _made(Offline(gateway.server, gateway.owner, Unread()), name, arguments)


def _bad_call(
    gateway: Gateway, user: UserRecord, name: str, arguments: dict[str, Any], argument: str
) -> dict[str, Any]:
    """The envelope of a call to the gateway refused with a 400 that names ``argument``."""
    answer = _call(gateway.server, gateway.service, user, name, arguments)
    assert answer.is_error is True, answer.payload
    assert set(answer.payload) == ENVELOPE, answer.payload
    assert (answer.payload["error_code"], answer.payload["http_status"]) == (NOT_VALID, 400)
    assert set(answer.payload["details"]) >= REFUSAL, answer.payload
    assert answer.payload["details"]["argument"] == argument, answer.payload
    return answer.payload


def _not_taken(
    offline: Offline, name: str, arguments: dict[str, Any], reason: str
) -> dict[str, Any]:
    """The envelope of a call the builder itself refused: a typed 400 that names the reason."""
    answer = offline(name, arguments)
    assert answer.is_error is True, answer.payload
    assert set(answer.payload) == ENVELOPE, answer.payload
    assert (answer.payload["error_code"], answer.payload["http_status"]) == (NOT_VALID, 400)
    assert answer.payload["details"]["reason"] == reason
    return answer.payload


def _of_kind(scenario: dict[str, Any], *kinds: str) -> list[str]:
    """The ids of the nodes of ``scenario`` whose metadata names one of ``kinds``."""
    return sorted(
        node_id
        for node_id, node in scenario["nodes"].items()
        if node["metadata"]["terminal_type"] in kinds
    )


def _radios(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    """Every radio interface of every node profile of ``scenario``."""
    return [
        radio for profile in scenario["node_profiles"].values() for radio in profile["interfaces"]
    ]


#: The power each of two templates has its gateways and its terminals send with, in dBm.
POWERS = {"campus_grid": (30.0, 20.0), "indoor_office": (20.0, 15.0)}


@pytest.mark.parametrize("template", sorted(TEMPLATES))
def test_assemble_scene_lays_out_a_scene_in_an_imported_venue_for_each_template(
    offline: Offline, template: str
) -> None:
    """Every template makes a scene that runs in the venue: as many gateways and terminals as it
    gives, one radio each in the band, joined by links, with traffic and the handover policy."""
    (gateways, terminals), exponent = TEMPLATES[template]
    venue = imported(offline)

    scene = _made(offline, "assemble_scene", {**ASSEMBLE, "venue": venue, "template": template})

    # The answer is the contract's own JSON, and names the venue by the digest of the document
    # ``import_venue`` answered — the digest ``save_venue`` stores it under.
    assert TwinSceneBundle.model_validate(scene).model_dump(mode="json") == scene
    assert (scene["bundle_id"], scene["name"], scene["description"]) == (
        "campus-a-scene",
        "Scene A",
        "",
    )
    assert scene["venue"] == {
        "venue_id": "campus-a",
        "version": "1.0.0",
        "sha256": sha256_canonical(venue),
    }
    assert scene["timeline_actions"] == []

    scenario = scene["scenario"]
    assert (scenario["scenario_id"], scenario["duration_s"], scenario["base_seed"]) == (
        "campus-a-scene",
        10.0,
        1,
    )
    assert scenario["environment"]["propagation"]["params"] == {"exponent": exponent}
    stations = _of_kind(scenario, "base_station")
    devices = _of_kind(scenario, "pedestrian", "vehicle")
    assert (len(stations), len(devices)) == (gateways, terminals)
    assert stations == [f"gw_{index}" for index in range(gateways)]
    assert devices == [f"term_{index}" for index in range(terminals)]

    min_x, max_x, min_y, max_y, min_z, max_z = venue["bounds_m"]
    for node_id, node in scenario["nodes"].items():
        x, y, z = node["position_m"]
        assert min_x <= x <= max_x and min_y <= y <= max_y and min_z <= z <= max_z, node_id
    assert all(
        (radio["interface_id"], radio["band_center_hz"], radio["bandwidth_hz"])
        == (
            "rf0",
            2.4e9,
            20e6,
        )
        for radio in _radios(scenario)
    )
    # The gateways send with the power of their template, and the terminals with theirs.
    if template in POWERS:
        of_gateways, of_terminals = POWERS[template]
        gateway_radio = scenario["node_profiles"]["gateway"]["interfaces"][0]
        assert gateway_radio["tx_power_dbm"] == of_gateways
        assert {radio["tx_power_dbm"] for radio in _radios(scenario)} == {
            of_gateways,
            of_terminals,
        }

    # In a venue with a route every terminal walks it, at the pace its template gives it.
    assert {scenario["nodes"][device]["metadata"]["route_id"] for device in devices} == {
        "route-0001"
    }
    # The route is walked at the pace a route is given when none is named, 1 m/s: its walkers are
    # pedestrians whatever the template.
    assert {scenario["nodes"][device]["metadata"]["terminal_type"] for device in devices} == {
        "pedestrian"
    }
    for device in devices:
        profile = scenario["node_profiles"][scenario["nodes"][device]["profile_id"]]
        assert profile["mobility"]["type"] == "mob.waypoints.v1"

    # Every terminal is linked to every gateway, up and down; the gateways are joined to their
    # neighbours on the layout as peers, each way.
    links = list(scenario["logical_links"].values())
    access = {
        (link["src_node_id"], link["dst_node_id"])
        for link in links
        if link["link_role"] == "access"
    }
    assert access == {(a, b) for a in devices for b in stations} | {
        (a, b) for a in stations for b in devices
    }
    relay = [link for link in links if link["link_role"] == "relay"]
    assert len(relay) % 2 == 0 and len(relay) >= 2 * (gateways - 1)
    assert all(
        link["src_node_id"] in stations and link["dst_node_id"] in stations for link in relay
    )
    assert len(access) + len(relay) == len(links)

    flows = scenario["traffic_flows"]
    assert sorted(flow["src_node_id"] for flow in flows.values()) == devices
    assert all(flow["model"]["params"] == {"rate_pps": 20.0} for flow in flows.values())
    assert all(flow["dst_node_id"] in stations for flow in flows.values())

    (handover,) = scenario["plugin_bindings"].values()
    assert handover["plugin_id"] == "plugins_examples.handover_a3"
    assert (handover["params"], handover["trigger"]["kind"]) == ({}, "periodic")


def test_assemble_scene_takes_what_the_caller_says_of_the_scene(offline: Offline) -> None:
    """The counts, the band, the power, the traffic, the seed and the policy's parameters."""
    asked = {
        "venue": imported(offline),
        "bundle_id": "asked-scene",
        "name": "Asked scene",
        "description": "As asked",
        "duration_s": 2.5,
        "num_gateways": 2,
        "num_terminals": 3,
        "band_center_hz": 3.5e9,
        "bandwidth_hz": 10e6,
        "tx_power_dbm": 23.0,
        "rate_pps": 5.0,
        "policy_params": {"hysteresis_db": 6.0, "time_to_trigger_s": 0.5},
        "seed": 11,
    }
    scenario = _made(offline, "assemble_scene", asked)["scenario"]

    assert (scenario["duration_s"], scenario["base_seed"]) == (2.5, 11)
    assert (len(_of_kind(scenario, "base_station")), len(scenario["traffic_flows"])) == (2, 3)
    assert {
        (radio["band_center_hz"], radio["bandwidth_hz"], radio["tx_power_dbm"])
        for radio in _radios(scenario)
    } == {(3.5e9, 10e6, 23.0)}
    assert all(
        (flow["model"]["params"], flow["stop_s"]) == ({"rate_pps": 5.0}, 2.5)
        for flow in scenario["traffic_flows"].values()
    )
    assert scenario["plugin_bindings"]["handover"]["params"] == {
        "hysteresis_db": 6.0,
        "time_to_trigger_s": 0.5,
    }

    # Without the handover no policy is bound.
    plain = _made(
        offline,
        "assemble_scene",
        {**asked, "enable_handover": False, "policy_params": {}},
    )
    assert plain["scenario"]["plugin_bindings"] == {}
    assert plain["description"] == "As asked"


@pytest.mark.parametrize("venue", [{}, {"venue_id": "v"}])
def test_assemble_scene_refuses_a_venue_that_is_not_a_twin_venue(
    offline: Offline, venue: Any
) -> None:
    refused = _bad_request(offline, "assemble_scene", {**ASSEMBLE, "venue": venue}, "venue")
    assert refused["details"]["reason"] == "malformed"
    assert refused["details"]["errors"]
    assert all(set(error) == {"field", "message", "type"} for error in refused["details"]["errors"])


@pytest.mark.parametrize("venue", [[], "x", 5, True])
def test_assemble_scene_refuses_a_venue_that_is_not_an_object(offline: Offline, venue: Any) -> None:
    refused = _bad_request(offline, "assemble_scene", {**ASSEMBLE, "venue": venue}, "venue")
    assert refused["details"]["reason"] == "wrong_type"


def test_assemble_scene_refuses_a_venue_that_breaks_its_contract_without_echoing_it(
    offline: Offline,
) -> None:
    """The refusal names the field at fault, and sends back nothing of what was sent."""
    venue = {
        "venue_id": "v",
        "version": "1.0.0",
        "name": "A venue",
        "kind": "campus_3d",
        "bounds_m": [0.0, 10.0, 0.0, 10.0, 5.0, 1.0],
        "description": "a marker nothing of the answer repeats",
    }
    refused = _bad_request(offline, "assemble_scene", {**ASSEMBLE, "venue": venue}, "venue")

    assert refused["details"]["reason"] == "malformed"
    # The contract refuses the venue as a whole, and names the field in what it says of it.
    (fault,) = refused["details"]["errors"]
    assert (fault["field"], fault["type"]) == ("venue", "value_error")
    assert "bounds_m" in fault["message"]
    assert "a marker nothing of the answer repeats" not in json.dumps(refused)


@pytest.mark.parametrize(
    ("argument", "value", "reason"),
    [
        pytest.param("template", "grid", "not_one_of", id="template-unknown"),
        pytest.param("template", "", "not_one_of", id="template-empty"),
        pytest.param("template", 5, "wrong_type", id="template-number"),
        pytest.param("template", True, "wrong_type", id="template-boolean"),
        pytest.param("template", ["campus_grid"], "wrong_type", id="template-list"),
        pytest.param("num_gateways", True, "wrong_type", id="gateways-boolean"),
        pytest.param("num_terminals", False, "wrong_type", id="terminals-boolean"),
        pytest.param("num_gateways", 2.0, "wrong_type", id="gateways-float"),
        pytest.param("num_terminals", "3", "wrong_type", id="terminals-text"),
        pytest.param("num_gateways", 0, "out_of_range", id="gateways-zero"),
        pytest.param("num_gateways", -1, "out_of_range", id="gateways-negative"),
        pytest.param("num_gateways", MAX_GATEWAYS + 1, "out_of_range", id="gateways-too-many"),
        pytest.param("num_terminals", 0, "out_of_range", id="terminals-zero"),
        pytest.param("num_terminals", MAX_TERMINALS + 1, "out_of_range", id="terminals-too-many"),
        pytest.param("duration_s", True, "wrong_type", id="duration-boolean"),
        pytest.param("duration_s", "10", "wrong_type", id="duration-text"),
        pytest.param("duration_s", 0, "out_of_range", id="duration-zero"),
        pytest.param("duration_s", -1.0, "out_of_range", id="duration-negative"),
        pytest.param("duration_s", math.nan, "out_of_range", id="duration-nan"),
        pytest.param("duration_s", math.inf, "out_of_range", id="duration-infinite"),
        pytest.param("duration_s", 10**400, "out_of_range", id="duration-beyond-every-float"),
        pytest.param("band_center_hz", False, "wrong_type", id="band-boolean"),
        pytest.param("band_center_hz", 0, "out_of_range", id="band-zero"),
        pytest.param("bandwidth_hz", True, "wrong_type", id="bandwidth-boolean"),
        pytest.param("bandwidth_hz", -1.0, "out_of_range", id="bandwidth-negative"),
        pytest.param("tx_power_dbm", False, "wrong_type", id="power-boolean"),
        pytest.param("tx_power_dbm", "12", "wrong_type", id="power-text"),
        pytest.param("tx_power_dbm", math.inf, "out_of_range", id="power-infinite"),
        pytest.param("rate_pps", True, "wrong_type", id="rate-boolean"),
        pytest.param("rate_pps", 0, "out_of_range", id="rate-zero"),
        pytest.param("enable_handover", 1, "wrong_type", id="handover-number"),
        pytest.param("enable_handover", "yes", "wrong_type", id="handover-text"),
        pytest.param("enable_handover", 0, "wrong_type", id="handover-zero"),
        pytest.param("seed", True, "wrong_type", id="seed-boolean"),
        pytest.param("seed", -1, "out_of_range", id="seed-negative"),
        pytest.param("seed", 1.0, "wrong_type", id="seed-float"),
        pytest.param("policy_params", [], "wrong_type", id="policy-list"),
        pytest.param("policy_params", "x", "wrong_type", id="policy-text"),
        pytest.param("policy_params", 5, "wrong_type", id="policy-number"),
        pytest.param("description", 5, "wrong_type", id="description-number"),
        pytest.param("description", True, "wrong_type", id="description-boolean"),
        pytest.param("bundle_id", "", "empty", id="bundle-id-empty"),
        pytest.param("bundle_id", 5, "wrong_type", id="bundle-id-number"),
        pytest.param("name", "", "empty", id="name-empty"),
    ],
)
def test_assemble_scene_refuses_an_argument_of_the_wrong_shape(
    offline: Offline, argument: str, value: Any, reason: str
) -> None:
    """A ``bool`` is never a count or a number, and a number that is not finite is outside every
    range: none of them reaches the scene."""
    arguments = {**ASSEMBLE, "venue": imported(offline), argument: value}
    refused = _bad_request(offline, "assemble_scene", arguments, argument)
    assert refused["details"]["reason"] == reason


@pytest.mark.parametrize(
    ("argument", "value", "reason"),
    [
        pytest.param("policy_params", {"nope": 1.0}, "invalid_policy_params", id="no-such-key"),
        pytest.param("policy_params", {"hysteresis_db": "3"}, "invalid_policy_params", id="text"),
        pytest.param(
            "policy_params", {"hysteresis_db": True}, "invalid_policy_params", id="boolean"
        ),
        pytest.param(
            "policy_params", {"hysteresis_db": math.nan}, "invalid_policy_params", id="nan"
        ),
        pytest.param(
            "policy_params", {"hysteresis_db": [10**400]}, "invalid_policy_params", id="list"
        ),
        pytest.param(
            "policy_params",
            {"hysteresis_db": 10**400},
            "invalid_policy_params",
            id="beyond-every-float",
        ),
        pytest.param(
            "policy_params",
            {"hysteresis_db": -(10**400)},
            "invalid_policy_params",
            id="below-every-float",
        ),
        pytest.param(
            "policy_params", {"destination_node_id": ""}, "invalid_policy_params", id="no-name"
        ),
        pytest.param("name", " ", "invalid_option", id="blank-name"),
    ],
)
def test_assemble_scene_passes_on_what_the_assembler_refuses(
    offline: Offline, argument: str, value: Any, reason: str
) -> None:
    """The parameters are checked against the schema the handover policy declares. A whole number
    greater than any float is refused as cleanly as the rest, and never as an internal error."""
    arguments = {**ASSEMBLE, "venue": imported(offline), argument: value}
    _not_taken(offline, "assemble_scene", arguments, reason)


@pytest.mark.parametrize("argument", sorted(REQUIRED["assemble_scene"]))
@pytest.mark.parametrize("sent", ["null", "omitted"])
def test_a_required_argument_of_assemble_scene_cannot_be_left_out_or_sent_null(
    offline: Offline, argument: str, sent: str
) -> None:
    arguments: dict[str, Any] = {**ASSEMBLE, "venue": imported(offline)}
    del arguments[argument]
    if sent == "null":
        arguments[argument] = None
    refused = _bad_request(offline, "assemble_scene", arguments, argument)
    assert refused["details"]["reason"] == "missing_argument"


def test_assemble_scene_stores_nothing_and_makes_the_same_scene_each_time(
    offline: Offline, gateway: Gateway
) -> None:
    before = _ok(gateway, gateway.owner, "list_scenes", {})
    venue = imported(offline)

    first = _made(offline, "assemble_scene", {**ASSEMBLE, "venue": venue})
    second = _made(offline, "assemble_scene", {**ASSEMBLE, "venue": dict(venue)})

    assert first == second
    assert _ok(gateway, gateway.owner, "list_scenes", {}) == before


def test_assemble_scene_takes_null_for_an_option_left_out(offline: Offline) -> None:
    named = {
        name: None for name in ARGUMENTS["assemble_scene"] if name not in REQUIRED["assemble_scene"]
    }
    venue = imported(offline)
    assert _made(offline, "assemble_scene", {"venue": venue, **ASSEMBLE, **named}) == _made(
        offline, "assemble_scene", {**ASSEMBLE, "venue": venue}
    )


def test_a_scene_too_large_for_the_context_budget_is_cut_back_and_says_so(offline: Offline) -> None:
    """A scene of every gateway and terminal a scene holds is assembled. What does not fit the
    budget is cut back, or replaced by a summary that always fits, and the answer says so."""
    largest = {
        **ASSEMBLE,
        "venue": imported(offline),
        "num_gateways": MAX_GATEWAYS,
        "num_terminals": MAX_TERMINALS,
    }
    answer = offline("assemble_scene", largest)
    assert answer.is_error is False, answer.payload
    assert answer.payload["truncated"] is True
    assert answer.payload["hint"]
    assert max(answer.payload.get(key, 0) for key in ("total_bytes", "original_bytes")) > (
        DEFAULT_MAX_RESPONSE_BYTES
    )

    narrow = offline("assemble_scene", {**ASSEMBLE, "venue": imported(offline)}, budget=4096)
    assert narrow.is_error is False and narrow.payload["truncated"] is True
    assert narrow.payload["original_bytes"] > 4096 and narrow.payload["preview"]


# ---------------------------------------------------------------------------
# map_walk_csv: a measured walk from the CSV of a walk test
# ---------------------------------------------------------------------------

#: The keys of the answer of ``map_walk_csv``.
WALK = frozenset(
    {
        "binding_map",
        "measured_walk",
        "link_rows",
        "data_origin",
        "origin_note",
        "source_sha256",
        "row_count",
        "detected_columns",
    }
)
EPOCH = "1970-01-01T00:00:00.000000Z"


def _walk(answer: dict[str, Any]) -> RealtimeEventBatch:
    return RealtimeEventBatch.model_validate(answer["measured_walk"])


def _places(answer: dict[str, Any]) -> list[list[float]]:
    """Where each reading of a mapped walk says the probe stood, in the order of the rows."""
    return [
        event.payload["position_m"]
        for event in _walk(answer).events
        if event.event_type is RealtimeEventType.KINEMATICS
    ]


def test_map_walk_csv_turns_a_walk_test_in_degrees_into_a_measured_walk(offline: Offline) -> None:
    """Each row is one reading: where the probe stood, projected from the origin the caller
    named, and what it measured there; and a link row beside it."""
    answer = _made(offline, "map_walk_csv", {"content": WGS84_CSV, "origin_lon_lat": [LON0, LAT0]})

    assert set(answer) == WALK
    assert answer["row_count"] == 3
    assert answer["detected_columns"] == {
        "timestamp": "time",
        "lon": "lng",
        "lat": "lat",
        "object_id": "ue_id",
        "dst_node_id": "cell_id",
        "rsrp_dbm": "rsrp",
    }
    walk = _walk(answer)
    assert (walk.stream_id, walk.source_kind) == ("csv-walk", RealtimeSourceKind.REPLAY)
    assert [event.event_type for event in walk.events] == [
        RealtimeEventType.KINEMATICS,
        RealtimeEventType.RF_MEASUREMENT,
    ] * 3
    assert [event.event_id for event in walk.events[:2]] == [
        "csv-walk-pos-0000",
        "csv-walk-rf-0000",
    ]
    assert _places(answer) == [
        pytest.approx([0.0, 0.0, 1.5], abs=1e-6),
        pytest.approx([metres_east(LAT0, 0.001), 0.0, 1.5], rel=1e-9, abs=1e-3),
        pytest.approx([0.0, metres_north(LAT0, 0.001), 1.5], rel=1e-6, abs=1e-3),
    ]
    readings = [
        event.payload
        for event in walk.events
        if event.event_type is RealtimeEventType.RF_MEASUREMENT
    ]
    assert readings == [{"rsrp_dbm": -80.5}, {"rsrp_dbm": -82.25}, {"rsrp_dbm": -79.0}]
    stamps = [f"2026-12-20T10:00:0{second}.000000Z" for second in range(3)]
    assert [event.timestamp_utc for event in walk.events[::2]] == stamps
    assert answer["binding_map"] == {
        "raw_to_node_id": {"ue-7": "ue-7", "cell-3": "cell-3", "cell-4": "cell-4"},
        "raw_to_interface_id": {},
        "raw_time_origin_iso": EPOCH,
    }
    assert answer["link_rows"] == [
        {"timestamp": stamp, "src_node_id": "ue-7", "dst_node_id": cell, "rsrp_dbm": rsrp}
        for stamp, cell, rsrp in zip(
            stamps, ("cell-3", "cell-3", "cell-4"), (-80.5, -82.25, -79.0), strict=True
        )
    ]
    assert answer["source_sha256"] == sha256_bytes(WGS84_CSV.encode("utf-8"))

    note = answer["origin_note"]
    assert note.startswith("Mapped from a walk-test CSV.")
    assert f"Origin (lon0, lat0, alt0) = ({LON0}, {LAT0}, 0.0), given by the caller." in note
    assert "every reading stands 1.5 m up." in note
    assert note.endswith(f"Source SHA-256: {answer['source_sha256']}.")
    assert answer["data_origin"] == {
        "kind": "collected_data",
        "computed_by": "measurement",
        "asked_of": None,
        "is_estimate": False,
        "note": note,
    }

    # The platform reads the two documents together: the events name their object as the
    # collector did, and the Binding Map translates the name.
    validator = RealtimeEventValidator(BindingMap.model_validate(answer["binding_map"]))
    for index, event in enumerate(walk.events):
        checked = validator.check(event, index=index, now_utc=datetime(2026, 12, 25, tzinfo=UTC))
        assert isinstance(checked, AcceptedRealtimeEvent)
        assert checked.node_id == "ue-7"


def test_map_walk_csv_takes_a_walk_test_in_local_metres_and_what_the_caller_maps(
    offline: Offline,
) -> None:
    """Positions in metres are taken as they are; the column map, the id map, the default
    destination and the time origin are the caller's."""
    answer = _made(
        offline,
        "map_walk_csv",
        {
            "content": ENU_CSV,
            "stream_id": "walk-enu",
            "column_map": {"sinr_db": "sinr"},
            "node_id_map": {"p1": "ue-1"},
            "default_dst_node_id": "gNB-1",
            "source_note": "survey of 2026-12",
            "time_origin_iso": "2026-12-20T10:00:00Z",
        },
    )
    walk = _walk(answer)

    assert (walk.stream_id, walk.events[0].event_id) == ("walk-enu", "walk-enu-pos-0000")
    assert _places(answer) == [[1.5, 2.5, 1.2], [2.5, 3.5, 1.2]]
    stamps = ["2026-12-20T10:00:00.000000Z", "2026-12-20T10:00:01.000000Z"]
    assert [event.timestamp_utc for event in walk.events[::2]] == stamps
    assert {event.object_id for event in walk.events} == {"p1"}
    assert answer["detected_columns"] == {
        "timestamp": "time",
        "x": "x_m",
        "y": "y_m",
        "z": "z_m",
        "object_id": "probe_id",
        "sinr_db": "sinr",
    }
    assert answer["binding_map"] == {
        "raw_to_node_id": {"p1": "ue-1", "gNB-1": "gNB-1"},
        "raw_to_interface_id": {},
        "raw_time_origin_iso": stamps[0],
    }
    assert answer["link_rows"] == [
        {"timestamp": stamp, "src_node_id": "ue-1", "dst_node_id": "gNB-1", "sinr_db": sinr}
        for stamp, sinr in zip(stamps, (12.5, 13.0), strict=True)
    ]
    assert (answer["row_count"], answer["source_sha256"]) == (
        2,
        sha256_bytes(ENU_CSV.encode("utf-8")),
    )
    assert "Positions are given in a local ENU frame" in answer["origin_note"]
    assert "Heights are read from the z column." in answer["origin_note"]
    assert answer["data_origin"]["note"] == f"survey of 2026-12; {answer['origin_note']}"


def test_map_walk_csv_takes_2500_readings_and_refuses_one_more(offline: Offline) -> None:
    """A walk of the most readings a batch holds is answered, cut to the events that fit the
    budget; one reading more is refused."""

    def walk(count: int) -> str:
        header = "timestamp,longitude,latitude,rsrp_dbm\n"
        return header + "".join(f"{index},116.4,39.9,-80.5\n" for index in range(count))

    at_limit = _made(offline, "map_walk_csv", {"content": walk(MAX_CSV_ROWS)})
    assert (at_limit["row_count"], at_limit["truncated"]) == (MAX_CSV_ROWS, True)
    # What is kept of the events is a prefix of them, whatever the budget leaves room for.
    events = at_limit["measured_walk"]["events"]
    assert len(events) < 2 * MAX_CSV_ROWS
    assert [event["seq"] for event in events] == list(range(len(events)))

    refused = _not_taken(
        offline, "map_walk_csv", {"content": walk(MAX_CSV_ROWS + 1)}, "too_many_rows"
    )
    assert refused["details"]["limit"] == MAX_CSV_ROWS


def test_map_walk_csv_refuses_a_csv_past_the_limit_counted_in_utf_8(offline: Offline) -> None:
    """Four mebibytes of UTF-8 at the most, counted in bytes and not in characters."""
    at_limit = _made(offline, "map_walk_csv", {"content": walk_of(MAX_CSV_BYTES)})
    assert at_limit["row_count"] == 43

    refused = _bad_request(
        offline, "map_walk_csv", {"content": walk_of(MAX_CSV_BYTES + 1)}, "content"
    )
    assert (refused["details"]["reason"], refused["details"]["limit"]) == (
        "csv_too_large",
        MAX_CSV_BYTES,
    )

    # Fewer characters than the limit, and more bytes: each note takes three bytes a character.
    fewer = walk_of(MAX_CSV_BYTES + 300_000, fill="氵")
    assert len(fewer) <= MAX_CSV_BYTES < len(fewer.encode("utf-8"))
    refused = _bad_request(offline, "map_walk_csv", {"content": fewer}, "content")
    assert refused["details"]["reason"] == "csv_too_large"


@pytest.mark.parametrize("cell", ["nan", "NaN", "inf", "-inf", "Infinity", "1e999"])
@pytest.mark.parametrize("column", ["rsrp", "lng"])
def test_map_walk_csv_refuses_a_cell_that_is_not_a_finite_number(
    offline: Offline, cell: str, column: str
) -> None:
    """A reading or a coordinate that is NaN or infinite reaches no walk, and no answer."""
    reading = "-80.5" if column == "lng" else cell
    coordinate = cell if column == "lng" else "116.4"
    content = f"time,lat,lng,rsrp\n2026-12-20T10:00:00Z,39.9,{coordinate},{reading}\n"
    reason = "invalid_coordinate" if column == "lng" else "invalid_number"
    refused = _not_taken(offline, "map_walk_csv", {"content": content}, reason)
    assert refused["details"]["row"] == 0
    assert refused["details"]["column"] == column


def test_map_walk_csv_reads_a_path_as_text_and_never_as_a_file(offline: Offline) -> None:
    """The content is the CSV. A path sent in its place is a line of one header and no reading,
    and nothing is opened."""
    refused = _not_taken(offline, "map_walk_csv", {"content": "/etc/passwd"}, "empty_csv")
    assert "at least one reading" in refused["message"]

    missing = _bad_request(offline, "map_walk_csv", {"path": "/etc/passwd"}, "content")
    assert missing["details"]["reason"] == "missing_argument"


def test_map_walk_csv_refuses_a_csv_that_lacks_a_column_a_walk_needs(offline: Offline) -> None:
    """A timestamp, a whole position, and at least one RF metric."""
    lacking = (
        ("longitude,latitude,rsrp_dbm\n116.4,39.9,-80.5\n", ["timestamp"]),
        ("timestamp,longitude,rsrp_dbm\n0,116.4,-80.5\n", ["lat"]),
        ("timestamp,x_m,rsrp_dbm\n0,1.5,-80.5\n", ["y"]),
    )
    for content, missing in lacking:
        refused = _not_taken(offline, "map_walk_csv", {"content": content}, "missing_column")
        assert refused["details"]["missing"] == missing
    no_metric = _not_taken(
        offline,
        "map_walk_csv",
        {"content": "timestamp,longitude,latitude\n0,116.4,39.9\n"},
        "missing_column",
    )
    assert "rsrp_dbm" in no_metric["details"]["missing"]


@pytest.mark.parametrize(
    ("argument", "value", "reason"),
    [
        pytest.param("column_map", "x", "wrong_type", id="column-map-text"),
        pytest.param("column_map", [], "wrong_type", id="column-map-list"),
        pytest.param("column_map", {"timestamp": 5}, "wrong_type", id="column-map-number"),
        pytest.param("column_map", {"timestamp": None}, "wrong_type", id="column-map-null"),
        pytest.param("node_id_map", ["p1"], "wrong_type", id="node-map-list"),
        pytest.param("node_id_map", {"p1": 7}, "wrong_type", id="node-map-number"),
        pytest.param("node_id_map", "p1=ue-1", "wrong_type", id="node-map-text"),
        pytest.param("origin_lon_lat", [116.4], "wrong_type", id="origin-one-number"),
        pytest.param("origin_lon_lat", [116.4, 39.9, 0.0], "wrong_type", id="origin-three"),
        pytest.param("origin_lon_lat", "116.4,39.9", "wrong_type", id="origin-text"),
        pytest.param(
            "origin_lon_lat", {"lon": 116.4, "lat": 39.9}, "wrong_type", id="origin-object"
        ),
        pytest.param("origin_lon_lat", [True, 39.9], "wrong_type", id="origin-boolean"),
        pytest.param("origin_lon_lat", [200.0, 39.9], "out_of_range", id="origin-longitude"),
        pytest.param("origin_lon_lat", [116.4, 91.0], "out_of_range", id="origin-latitude"),
        pytest.param("origin_lon_lat", [math.nan, 39.9], "out_of_range", id="origin-nan"),
        pytest.param("default_height_m", True, "wrong_type", id="height-boolean"),
        pytest.param("default_height_m", "1.5", "wrong_type", id="height-text"),
        pytest.param("default_height_m", math.nan, "out_of_range", id="height-nan"),
        pytest.param("default_height_m", 10**400, "out_of_range", id="height-beyond-every-float"),
        pytest.param("stream_id", 5, "wrong_type", id="stream-number"),
        pytest.param("stream_id", "", "empty", id="stream-empty"),
        pytest.param("default_object_id", 5, "wrong_type", id="object-number"),
        pytest.param("default_object_id", "", "empty", id="object-empty"),
        pytest.param("default_dst_node_id", 5, "wrong_type", id="destination-number"),
        pytest.param("time_origin_iso", 5, "wrong_type", id="time-origin-number"),
        pytest.param("time_origin_iso", "", "empty", id="time-origin-empty"),
        pytest.param("source_note", 5, "wrong_type", id="note-number"),
        pytest.param("source_note", True, "wrong_type", id="note-boolean"),
    ],
)
def test_map_walk_csv_refuses_an_argument_of_the_wrong_shape(
    offline: Offline, argument: str, value: Any, reason: str
) -> None:
    refused = _bad_request(
        offline, "map_walk_csv", {"content": WGS84_CSV, argument: value}, argument
    )
    assert refused["details"]["reason"] == reason


@pytest.mark.parametrize(
    ("argument", "value", "reason"),
    [
        pytest.param("column_map", {"nope": "time"}, "invalid_option", id="a-field-of-no-csv"),
        pytest.param(
            "column_map", {"timestamp": "no_such_header"}, "missing_column", id="no-column"
        ),
        pytest.param("column_map", {"timestamp": " "}, "invalid_option", id="a-blank-name"),
        pytest.param("node_id_map", {"ue-7": " "}, "invalid_option", id="a-blank-node"),
        pytest.param("time_origin_iso", "yesterday", "invalid_option", id="no-instant"),
        pytest.param("stream_id", " ", "invalid_option", id="a-blank-stream"),
        pytest.param("default_dst_node_id", " ", "invalid_option", id="a-blank-destination"),
    ],
)
def test_map_walk_csv_passes_on_what_the_mapper_refuses(
    offline: Offline, argument: str, value: Any, reason: str
) -> None:
    """What only the mapper can judge is refused by the mapper, and the refusal is passed on."""
    _not_taken(offline, "map_walk_csv", {"content": WGS84_CSV, argument: value}, reason)


@pytest.mark.parametrize("sent", ["null", "omitted"])
def test_map_walk_csv_needs_its_content(offline: Offline, sent: str) -> None:
    arguments: dict[str, Any] = {"content": None} if sent == "null" else {}
    refused = _bad_request(offline, "map_walk_csv", arguments, "content")
    assert refused["details"]["reason"] == "missing_argument"


@pytest.mark.parametrize("value", [5, True, [], {}, b"time,lat,lng\n"])
def test_map_walk_csv_refuses_a_document_that_is_not_text(offline: Offline, value: Any) -> None:
    refused = _bad_request(offline, "map_walk_csv", {"content": value}, "content")
    assert refused["details"]["reason"] == "wrong_type"


def test_map_walk_csv_takes_null_for_an_option_left_out(offline: Offline) -> None:
    named = {
        name: None for name in ARGUMENTS["map_walk_csv"] if name not in REQUIRED["map_walk_csv"]
    }
    assert _made(offline, "map_walk_csv", {"content": WGS84_CSV, **named}) == _made(
        offline, "map_walk_csv", {"content": WGS84_CSV}
    )


def test_map_walk_csv_stores_nothing_and_makes_the_same_walk_each_time(
    offline: Offline, gateway: Gateway
) -> None:
    """The walk is answered and pushed to no stream."""
    before = _ok(gateway, gateway.owner, "realtime_status", {})

    first = _made(offline, "map_walk_csv", {"content": WGS84_CSV})
    second = _made(offline, "map_walk_csv", {"content": WGS84_CSV})

    assert first == second
    assert _ok(gateway, gateway.owner, "realtime_status", {}) == before
    assert gateway.service.realtime_store.list_streams(viewer=gateway.owner) == []


# ---------------------------------------------------------------------------
# create_twin_session: a Twin session opened on a scene
# ---------------------------------------------------------------------------


class Site(NamedTuple):
    """What the owner stored through the tools: a venue imported and a scene assembled in it, and
    the same with a ``Live Site`` that locks the scene's first station."""

    venue: dict[str, Any]
    scene: dict[str, Any]
    locked: dict[str, Any]
    locked_scene: dict[str, Any]


@pytest.fixture(scope="module")
def site(gateway: Gateway) -> Site:
    """The owner's venues and scenes, stored as an agent stores them."""
    venue = _built(gateway, "import_venue", {**IMPORT, "venue_id": "site-venue"})
    stored = _ok(gateway, gateway.owner, "save_venue", {"venue": venue})
    scene = _built(
        gateway, "assemble_scene", {"venue": venue, "bundle_id": "site-scene", "name": "The site"}
    )
    assert scene["venue"]["sha256"] == stored["sha256"]

    # A venue that locks a node must name the factory default of its site, or no scene is taken
    # for it at all. The digest is that of the site as the assembled scene has it.
    boundary: dict[str, Any] = {
        "has_live_site": True,
        "locked_node_ids": ["gw_0"],
        "locked_obstacle_ids": [],
        "boundary_statement": "the site is read only",
        "factory_default_snapshot_sha256": None,
    }
    declared = {**venue, "venue_id": "locked-venue", "site_boundary": boundary}
    assembled = {"bundle_id": "locked-scene", "name": "The locked site"}
    first = _built(gateway, "assemble_scene", {**assembled, "venue": declared})
    state = live_site_state(
        TwinVenue.model_validate(declared), TwinSceneBundle.model_validate(first)
    )
    assert set(state["base_stations"]) == {"gw_0"}
    locked = {
        **declared,
        "site_boundary": {**boundary, "factory_default_snapshot_sha256": sha256_canonical(state)},
    }
    _ok(gateway, gateway.owner, "save_venue", {"venue": locked})
    locked_scene = _built(gateway, "assemble_scene", {**assembled, "venue": locked})
    return Site(venue, scene, locked, locked_scene)


def _sessions_of(gateway: Gateway, user: UserRecord) -> set[str]:
    return {opened.session_id for opened in gateway.service.twin.list_sessions(user)}


def _without_its_locked_station(scene: dict[str, Any]) -> dict[str, Any]:
    """``scene`` with the station of its venue's ``Live Site`` left out of its scenario."""
    scenario = scene["scenario"]
    nodes = {node_id: node for node_id, node in scenario["nodes"].items() if node_id != "gw_0"}
    return {
        **scene,
        "bundle_id": "a-scene-without-its-station",
        "scenario": {**scenario, "nodes": nodes},
    }


def test_create_twin_session_opens_a_session_on_a_scene_assembled_from_an_imported_venue(
    gateway: Gateway, site: Site
) -> None:
    """The answer is the session as the gateway reads it back, on the engine and with the window
    that were asked for, and the session's working state is the scene."""
    before = _sessions_of(gateway, gateway.owner)

    opened = _ok(gateway, gateway.owner, "create_twin_session", {"bundle": site.scene})

    assert set(opened) == set(TwinSessionResponse.model_fields)
    TwinSessionResponse.model_validate(opened)
    read = gateway.service.twin.get_session(gateway.owner, opened["session_id"])
    assert read.model_dump(mode="json") == opened
    assert (opened["engine_backend"], opened["window_ms"]) == ("python_ref", 100)
    assert opened["owner_user_id"] == gateway.owner.user_id
    assert opened["venue"] == site.scene["venue"]
    assert (opened["latest_edit_seq"], opened["base_run_id"]) == (None, None)
    record = gateway.service.twin_store.get_session(
        opened["session_id"], requester_user_id=gateway.owner.user_id, is_admin=False
    )
    assert record.scene == TwinSceneBundle.model_validate(site.scene)

    asked = _ok(
        gateway,
        gateway.owner,
        "create_twin_session",
        {"bundle": site.scene, "engine_backend": "python_ref", "window_ms": 250},
    )
    # Each call opens a session of its own: the tool changes what is stored.
    assert (asked["engine_backend"], asked["window_ms"]) == ("python_ref", 250)
    assert asked["session_id"] != opened["session_id"]
    assert _sessions_of(gateway, gateway.owner) == before | {
        opened["session_id"],
        asked["session_id"],
    }


def test_create_twin_session_does_not_find_the_venue_of_another_user(
    gateway: Gateway, site: Site
) -> None:
    """Another user's venue is not found, exactly as a version nobody stored is; nothing of the
    answer says whose it is, and no session is opened."""
    before = _sessions_of(gateway, gateway.other)
    venue = site.scene["venue"]

    theirs = _refused(
        gateway, gateway.other, "create_twin_session", {"bundle": site.scene}, NOT_FOUND, 404
    )
    nowhere = _refused(
        gateway,
        gateway.other,
        "create_twin_session",
        {"bundle": {**site.scene, "venue": {**venue, "version": "9.9.9"}}},
        NOT_FOUND,
        404,
    )

    assert theirs["details"] == {"venue_id": venue["venue_id"], "version": venue["version"]}
    assert nowhere["details"] == {"venue_id": venue["venue_id"], "version": "9.9.9"}
    assert theirs["hint"] == nowhere["hint"]
    for envelope in (theirs, nowhere):
        text = json.dumps(envelope)
        assert gateway.owner.user_id not in text
        assert gateway.owner.username not in text
    assert _sessions_of(gateway, gateway.other) == before


def test_create_twin_session_refuses_a_scene_that_changes_the_live_site(
    gateway: Gateway, site: Site
) -> None:
    """A scene that leaves the ``Live Site`` as its factory default has it opens a session; one
    that leaves a locked station out is refused with 403, and changes nothing."""
    kept = _ok(gateway, gateway.owner, "create_twin_session", {"bundle": site.locked_scene})
    assert kept["venue"] == site.locked_scene["venue"]

    before = _sessions_of(gateway, gateway.owner)
    refused = _refused(
        gateway,
        gateway.owner,
        "create_twin_session",
        {"bundle": _without_its_locked_station(site.locked_scene)},
        LIVE_SITE,
        403,
    )

    assert refused["details"]["reason"] == "live_site_changed"
    assert refused["details"]["venue_id"] == site.locked["venue_id"]
    assert any("gw_0" in violation for violation in refused["details"]["violations"])
    assert _sessions_of(gateway, gateway.owner) == before


def test_create_twin_session_passes_on_the_refusal_of_a_backend_this_host_cannot_run(
    gateway: Gateway, site: Site
) -> None:
    """An ``Engine Backend`` that cannot run here is refused with 503 by the gateway, and the
    refusal reaches the caller as it was raised."""
    offered = {status.backend: status.available for status in gateway.service.engine_backends()}
    if offered[EngineBackendKind.NS3_5G_LENA]:
        pytest.skip("the ns-3 engine can run on this host, so its refusal cannot be shown")
    refused = _refused(
        gateway,
        gateway.owner,
        "create_twin_session",
        {"bundle": site.scene, "engine_backend": "ns3_5g_lena"},
        UNAVAILABLE,
        503,
    )
    assert refused["details"] == {"engine_backend": "ns3_5g_lena", "reason": "not_configured"}
    assert "host_capabilities" in refused["hint"]


@pytest.mark.parametrize(
    ("argument", "value", "reason"),
    [
        pytest.param("engine_backend", "quantum", "not_one_of", id="backend-unknown"),
        pytest.param("engine_backend", "", "not_one_of", id="backend-empty"),
        pytest.param("engine_backend", 5, "wrong_type", id="backend-number"),
        pytest.param("engine_backend", True, "wrong_type", id="backend-boolean"),
        pytest.param("window_ms", 0, "out_of_range", id="window-zero"),
        pytest.param("window_ms", -1, "out_of_range", id="window-negative"),
        pytest.param("window_ms", True, "wrong_type", id="window-boolean"),
        pytest.param("window_ms", "100", "wrong_type", id="window-text"),
        pytest.param("window_ms", 1.5, "wrong_type", id="window-fraction"),
    ],
)
def test_create_twin_session_refuses_a_backend_or_a_window_that_makes_no_sense(
    gateway: Gateway, site: Site, argument: str, value: Any, reason: str
) -> None:
    before = _sessions_of(gateway, gateway.owner)
    refused = _bad_call(
        gateway,
        gateway.owner,
        "create_twin_session",
        {"bundle": site.scene, argument: value},
        argument,
    )
    assert refused["details"]["reason"] == reason
    assert _sessions_of(gateway, gateway.owner) == before


@pytest.mark.parametrize(
    "bundle",
    [
        pytest.param({}, id="empty"),
        pytest.param({"bundle_id": "a-scene"}, id="no-scenario"),
        pytest.param(
            {
                "bundle_id": "a-scene",
                "name": "A scene",
                "venue": {"venue_id": "v", "version": "1.0.0", "sha256": "0" * 64},
            },
            id="still-no-scenario",
        ),
    ],
)
def test_create_twin_session_refuses_a_bundle_that_is_not_a_twin_scene_bundle(
    gateway: Gateway, bundle: Any
) -> None:
    before = _sessions_of(gateway, gateway.owner)
    refused = _bad_call(gateway, gateway.owner, "create_twin_session", {"bundle": bundle}, "bundle")
    assert refused["details"]["reason"] == "malformed"
    assert refused["details"]["errors"]
    assert _sessions_of(gateway, gateway.owner) == before


@pytest.mark.parametrize("bundle", [[], "x", 5, True])
def test_create_twin_session_refuses_a_bundle_that_is_not_an_object(
    gateway: Gateway, bundle: Any
) -> None:
    refused = _bad_call(gateway, gateway.owner, "create_twin_session", {"bundle": bundle}, "bundle")
    assert refused["details"]["reason"] == "wrong_type"


@pytest.mark.parametrize("sent", ["null", "omitted"])
def test_create_twin_session_needs_its_bundle(gateway: Gateway, sent: str) -> None:
    arguments: dict[str, Any] = {"bundle": None} if sent == "null" else {}
    refused = _bad_call(gateway, gateway.owner, "create_twin_session", arguments, "bundle")
    assert refused["details"]["reason"] == "missing_argument"


def test_create_twin_session_takes_null_for_an_option_left_out(
    gateway: Gateway, site: Site
) -> None:
    opened = _ok(
        gateway,
        gateway.owner,
        "create_twin_session",
        {"bundle": site.scene, "engine_backend": None, "window_ms": None},
    )
    assert (opened["engine_backend"], opened["window_ms"]) == ("python_ref", 100)


# ---------------------------------------------------------------------------
# experiment_detail: one Experiment with its variants
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def experiment(gateway: Gateway) -> str:
    """An experiment of the owner's that ran to its end: two seeds of one scenario, submitted
    through the tool an agent submits with."""
    experiment_id = "m3-t06-experiment"
    experiment = {
        "experiment_id": experiment_id,
        "scenario": tiny_scenario(f"{experiment_id}-scenario"),
        "seed_list": [7, 8],
    }
    job = _ok(gateway, gateway.owner, "submit_experiment", {"experiment": experiment})
    ended = _settled(gateway, job["job_id"])
    assert ended.status is JobStatus.SUCCEEDED and ended.target_ref_id == experiment_id, ended
    return experiment_id


def test_experiment_detail_answers_an_experiment_with_its_variants(
    gateway: Gateway, experiment: str
) -> None:
    """One variant for each seed: the run it made, how it ended, and what it measured."""
    detail = _ok(gateway, gateway.owner, "experiment_detail", {"experiment_id": experiment})

    assert ExperimentDetail.model_validate(detail).model_dump(mode="json") == detail
    assert (detail["status"], detail["scenario_id"]) == ("succeeded", f"{experiment}-scenario")
    assert detail["submitted_by_user_id"] == gateway.owner.user_id
    assert (detail["run_count"], detail["succeeded_run_count"]) == (2, 2)
    assert detail["created_at"] and detail["finished_at"]
    variants = detail["variants"]
    assert [variant["variant_id"] for variant in variants] == [
        f"{experiment}#v0000",
        f"{experiment}#v0001",
    ]
    assert [variant["seed"] for variant in variants] == [7, 8]
    for variant in variants:
        assert (variant["sweep_values"], variant["status"], variant["error"]) == (
            {},
            "succeeded",
            None,
        )
        manifest = gateway.service.store.get_run_manifest(variant["run_id"])
        assert manifest.experiment_id == experiment
        delivered = manifest.metrics_summary.total_e2e_packets_delivered
        assert delivered > 0
        assert variant["metrics"]["total_e2e_packets_delivered"] == delivered


def test_an_experiment_of_another_user_is_not_found_and_an_administrator_reads_it(
    gateway: Gateway, experiment: str
) -> None:
    """Another user is answered as for an id that was never registered; an Administrator reads
    what the owner reads."""
    theirs = _refused(
        gateway, gateway.other, "experiment_detail", {"experiment_id": experiment}, NOT_FOUND, 404
    )
    nowhere = _refused(
        gateway,
        gateway.other,
        "experiment_detail",
        {"experiment_id": "experiment-nowhere"},
        NOT_FOUND,
        404,
    )

    assert theirs["details"] == {"experiment_id": experiment}
    assert theirs["hint"] == nowhere["hint"]
    assert theirs["message"].replace(experiment, "experiment-nowhere") == nowhere["message"]
    for envelope in (theirs, nowhere):
        text = json.dumps(envelope)
        assert gateway.owner.user_id not in text
        assert gateway.owner.username not in text

    read = _ok(gateway, gateway.admin, "experiment_detail", {"experiment_id": experiment})
    assert read == _ok(gateway, gateway.owner, "experiment_detail", {"experiment_id": experiment})
    assert len(read["variants"]) == 2


def test_an_experiment_no_user_owns_is_an_administrators_alone(gateway: Gateway, tag: str) -> None:
    """An experiment archived in the store without a job belongs to nobody: it answers without
    variants, and only an Administrator finds it."""
    experiment_id = f"{tag}-unowned"
    spec = ExperimentSpec(
        experiment_id=experiment_id, scenario=ScenarioSpec.model_validate(tiny_scenario("unowned"))
    )
    gateway.service.store.save_experiment(spec, "succeeded")

    _refused(
        gateway,
        gateway.owner,
        "experiment_detail",
        {"experiment_id": experiment_id},
        NOT_FOUND,
        404,
    )
    read = _ok(gateway, gateway.admin, "experiment_detail", {"experiment_id": experiment_id})
    assert (read["submitted_by_user_id"], read["variants"], read["run_count"]) == (None, [], 0)


def test_an_unknown_experiment_is_not_found(gateway: Gateway) -> None:
    refused = _refused(
        gateway,
        gateway.owner,
        "experiment_detail",
        {"experiment_id": "experiment-nowhere"},
        NOT_FOUND,
        404,
    )
    assert refused["details"] == {"experiment_id": "experiment-nowhere"}


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        pytest.param(None, "missing_argument", id="null"),
        pytest.param("", "empty", id="empty"),
        pytest.param(7, "wrong_type", id="number"),
        pytest.param(True, "wrong_type", id="boolean"),
        pytest.param(["x"], "wrong_type", id="list"),
        pytest.param({"id": "x"}, "wrong_type", id="object"),
    ],
)
def test_experiment_detail_refuses_an_id_that_is_not_one(
    gateway: Gateway, value: Any, reason: str
) -> None:
    refused = _bad_call(
        gateway, gateway.owner, "experiment_detail", {"experiment_id": value}, "experiment_id"
    )
    assert refused["details"]["reason"] == reason


def test_experiment_detail_needs_its_id(gateway: Gateway) -> None:
    refused = _bad_call(gateway, gateway.owner, "experiment_detail", {}, "experiment_id")
    assert refused["details"]["reason"] == "missing_argument"


# ---------------------------------------------------------------------------
# What every answer looks like
# ---------------------------------------------------------------------------


def test_a_refusal_is_an_error_result_that_keeps_its_code_and_its_status(
    gateway: Gateway, offline: Offline, site: Site
) -> None:
    """A tool that fails still answers a result, never a JSON-RPC error. Its envelope keeps the
    code and the HTTP status of the platform error, in ``structuredContent`` and in the text a
    model reads alike."""
    offered = {status.backend: status.available for status in gateway.service.engine_backends()}
    refused: list[tuple[Answer, str, int]] = [
        (offline("import_venue", {**IMPORT, "content": "/etc/passwd"}), NOT_VALID, 400),
        (
            _call(
                gateway.server,
                gateway.service,
                gateway.other,
                "create_twin_session",
                {"bundle": site.scene},
            ),
            NOT_FOUND,
            404,
        ),
        (
            _call(
                gateway.server,
                gateway.service,
                gateway.owner,
                "create_twin_session",
                {"bundle": _without_its_locked_station(site.locked_scene)},
            ),
            LIVE_SITE,
            403,
        ),
    ]
    if not offered[EngineBackendKind.NS3_5G_LENA]:
        refused.append(
            (
                _call(
                    gateway.server,
                    gateway.service,
                    gateway.owner,
                    "create_twin_session",
                    {"bundle": site.scene, "engine_backend": "ns3_5g_lena"},
                ),
                UNAVAILABLE,
                503,
            )
        )

    assert [status for _, _, status in refused] == [400, 404, 403, 503][: len(refused)]
    for answer, code, status in refused:
        assert answer.is_error is True
        assert set(answer.payload) == ENVELOPE
        assert (answer.payload["error_code"], answer.payload["http_status"]) == (code, status)
        assert answer.payload["message"] and answer.payload["hint"]
        assert json.loads(answer.text, parse_constant=_not_json) == answer.payload


BOOLEAN_ARGUMENTS = [
    pytest.param("import_venue", "seed", True, id="import-seed-true"),
    pytest.param("import_venue", "seed", False, id="import-seed-false"),
    pytest.param("import_venue", "default_height_m", True, id="import-height-true"),
    pytest.param("import_venue", "default_height_m", False, id="import-height-false"),
    pytest.param("import_venue", "origin", [True, 30.0], id="import-origin-longitude"),
    pytest.param("import_venue", "origin", [120.0, False], id="import-origin-latitude"),
    pytest.param("assemble_scene", "duration_s", True, id="assemble-duration"),
    pytest.param("assemble_scene", "num_gateways", True, id="assemble-gateways-true"),
    pytest.param("assemble_scene", "num_terminals", False, id="assemble-terminals-false"),
    pytest.param("assemble_scene", "band_center_hz", True, id="assemble-band"),
    pytest.param("assemble_scene", "bandwidth_hz", False, id="assemble-bandwidth"),
    pytest.param("assemble_scene", "tx_power_dbm", False, id="assemble-power"),
    pytest.param("assemble_scene", "rate_pps", True, id="assemble-rate"),
    pytest.param("assemble_scene", "seed", False, id="assemble-seed"),
    pytest.param("map_walk_csv", "default_height_m", True, id="walk-height"),
    pytest.param("map_walk_csv", "origin_lon_lat", [True, 39.9], id="walk-origin-longitude"),
    pytest.param("map_walk_csv", "origin_lon_lat", [116.4, False], id="walk-origin-latitude"),
    pytest.param("create_twin_session", "window_ms", True, id="session-window-true"),
    pytest.param("create_twin_session", "window_ms", False, id="session-window-false"),
]


@pytest.mark.parametrize(("tool", "argument", "value"), BOOLEAN_ARGUMENTS)
def test_no_tool_takes_a_boolean_for_a_number_or_a_count(
    gateway: Gateway,
    offline: Offline,
    site: Site,
    tool: str,
    argument: str,
    value: Any,
) -> None:
    """JSON has a boolean apart from its numbers, and every count and number of these tools is
    read as one: ``false`` is no zero and ``true`` no one. Each is refused with a 400 that names
    the argument, and nothing is made."""
    baselines: dict[str, tuple[Gateway | Offline, dict[str, Any]]] = {
        "import_venue": (offline, IMPORT),
        "assemble_scene": (offline, {**ASSEMBLE, "venue": imported(offline)}),
        "map_walk_csv": (offline, {"content": WGS84_CSV}),
        "create_twin_session": (gateway, {"bundle": site.scene}),
    }
    caller, baseline = baselines[tool]
    arguments = {**baseline, argument: value}
    if caller is offline:
        refused = _bad_request(offline, tool, arguments, argument)
    else:
        before = _sessions_of(gateway, gateway.owner)
        refused = _bad_call(gateway, gateway.owner, tool, arguments, argument)
        assert _sessions_of(gateway, gateway.owner) == before
    assert refused["details"]["reason"] == "wrong_type"


def test_the_guide_counts_the_tools_it_serves_and_lists_the_five_new_ones() -> None:
    """The guide tells an agent what the server offers: the count of its tools, and a row for
    each of the five."""
    lines = GUIDE.read_text(encoding="utf-8").splitlines()

    rows = [line for line in lines if line.startswith("| `tools/list` |")]
    assert len(rows) == 1 and rows[0].startswith("| `tools/list` | The 45 tools, ")
    for tool in M3_TOOLS:
        assert [line for line in lines if line.startswith(f"| `{tool}` |")], tool
    assert not [line for line in lines if "22 tools" in line]


def test_the_workflow_of_the_guide_takes_a_place_from_its_survey_to_a_run_to_play_back(
    gateway: Gateway, tag: str
) -> None:
    """Import a venue, store it, assemble a scene in it, store the scene, open a session on it,
    run its scenario and read the run back: each step hands the next what it takes."""
    owner = gateway.owner

    venue = _built(gateway, "import_venue", {**IMPORT, "venue_id": f"{tag}-venue"})
    stored = _ok(gateway, owner, "save_venue", {"venue": venue})
    assert stored["venue"] == venue

    scene = _built(
        gateway,
        "assemble_scene",
        {
            "venue": venue,
            "bundle_id": f"{tag}-scene",
            "name": "A surveyed campus",
            "duration_s": 0.5,
        },
    )
    # The scene names the venue by the digest the library stored it under.
    assert scene["venue"]["sha256"] == stored["sha256"] == sha256_canonical(venue)
    saved = _ok(gateway, owner, "save_scene", {"bundle": scene})
    assert saved["sha256"] == sha256_canonical(scene)
    assert saved["bundle"]["bundle_id"] == f"{tag}-scene"

    opened = _ok(gateway, owner, "create_twin_session", {"bundle": scene})
    assert opened["venue"] == scene["venue"]

    job = _ok(gateway, owner, "submit_simulation", {"scenario": scene["scenario"]})
    ended = _settled(gateway, job["job_id"])
    assert ended.status is JobStatus.SUCCEEDED and ended.error_code is None, ended

    meta = _ok(gateway, owner, "playback_query", {"run_id": ended.target_ref_id})
    assert meta["scenario_id"] == f"{tag}-scene"
    assert {node["node_id"] for node in meta["nodes"]} == set(scene["scenario"]["nodes"])
    assert meta["frame_count"] == 5

    # A sweep of seeds over the same scene is one experiment, and its variants are read back.
    sweep = {
        "experiment_id": f"{tag}-experiment",
        "scenario": scene["scenario"],
        "seed_list": [7, 8],
    }
    submitted = _ok(gateway, owner, "submit_experiment", {"experiment": sweep})
    swept = _settled(gateway, submitted["job_id"])
    assert swept.status is JobStatus.SUCCEEDED and swept.error_code is None, swept
    detail = _ok(gateway, owner, "experiment_detail", {"experiment_id": swept.target_ref_id})
    assert detail["scenario_id"] == f"{tag}-scene"
    assert [(variant["seed"], variant["status"]) for variant in detail["variants"]] == [
        (7, "succeeded"),
        (8, "succeeded"),
    ]
    assert all(
        variant["metrics"]["total_e2e_packets_delivered"] > 0 for variant in detail["variants"]
    )


# ---------------------------------------------------------------------------
# Rework round 1: what no answer could carry, and what no store could hold
# ---------------------------------------------------------------------------

#: A lone surrogate written as the six characters of a JSON escape: plain ASCII in the text of a
#: document, and a character that no UTF-8 encoding can carry once the document is read.
ESCAPED_SURROGATE = "\\ud800"
#: The largest whole number a signed 64-bit integer holds: the most a store keeps for a window,
#: and the most a seed may be.
INT64_MAX = (1 << 63) - 1
#: A whole number with more digits than Python writes out for an integer.
BEYOND_DIGITS = 10**5000


def escaped(*where: str) -> str:
    """The campus document with a lone surrogate, written as a JSON escape, where ``where`` asks
    for it: in the name of its first body, or in the material the body is made of."""
    document = CAMPUS_TEXT
    for said, written in (
        ("Block A", f"{ESCAPED_SURROGATE} Block A"),
        ("glass", f"gl{ESCAPED_SURROGATE}ass"),
    ):
        if said in where:
            document = document.replace(said, written)
    return document


@pytest.mark.parametrize(
    "where", [("Block A",), ("glass",), ("Block A", "glass")], ids=["name", "material", "both"]
)
def test_import_venue_refuses_a_document_whose_text_holds_a_lone_surrogate(
    offline: Offline, where: tuple[str, ...]
) -> None:
    """The document is ASCII, so it is text; read, one of its strings is a character no encoding
    can carry, and it would reach the answer. The refusal names the document, and is not a
    failure inside the platform."""
    document = escaped(*where)
    assert document.isascii() and ESCAPED_SURROGATE in document
    said = [
        value
        for feature in json.loads(document)["features"]
        for value in feature["properties"].values()
    ]
    assert any("\ud800" in value for value in said)
    with pytest.raises(UnicodeEncodeError):
        "".join(said).encode("utf-8")

    refused = _bad_request(offline, "import_venue", {**IMPORT, "content": document}, "content")
    assert refused["details"]["reason"] == "not_utf8"


def test_import_venue_still_imports_a_document_whose_lone_surrogate_reaches_nothing(
    offline: Offline,
) -> None:
    """A string of the document that no obstacle and no route carries is not refused: it is not
    what the answer would hold."""
    # The escape is written into the text of the document itself, where a reader finds it.
    document = campus().replace('"note": ""', f'"note": "{ESCAPED_SURROGATE}"')
    assert document != campus() and document.isascii()
    assert json.loads(document)["features"][-1]["properties"]["note"] == "\ud800"

    answer = _made(offline, "import_venue", {**IMPORT, "content": document})

    assert [obstacle["obstacle_id"] for obstacle in answer["obstacles"]] == [
        "obstacle-0001",
        "obstacle-0002",
    ]


def test_import_venue_refuses_an_osm_document_naming_a_body_by_such_a_character(
    offline: Offline,
) -> None:
    """OSM XML is the other format a venue is read from. A character reference to a lone
    surrogate is not well-formed XML, and the importer refuses it before parsing."""
    document = OSM_TEXT.replace('v="Block A"', 'v="A&#xD800;B"')
    assert document != OSM_TEXT and document.isascii()
    refused = _not_taken(offline, "import_venue", {**IMPORT, "content": document}, "malformed_xml")
    assert refused["http_status"] == 400


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({"destination_node_id": "\ud800"}, id="destination"),
        pytest.param({"\ud800": 1.0}, id="key"),
        pytest.param({"hysteresis_db": [{"a": ["\ud800"]}]}, id="nested-in-a-list"),
    ],
)
def test_assemble_scene_refuses_parameters_holding_a_lone_surrogate(
    offline: Offline, value: Any
) -> None:
    """The parameters of the handover policy are whatever object the caller sends: a string of
    them that no encoding can carry is refused before the scene is built."""
    arguments = {**ASSEMBLE, "venue": imported(offline), "policy_params": value}
    refused = _bad_request(offline, "assemble_scene", arguments, "policy_params")
    assert refused["details"]["reason"] == "not_utf8"


def test_assemble_scene_refuses_a_venue_holding_a_lone_surrogate(offline: Offline) -> None:
    """The venue is read as its contract, which takes such a name; the scene could not be made
    from it without a failure inside the platform."""
    venue = imported(offline)
    named = [dict(obstacle, name="\ud800") for obstacle in venue["obstacles"]]
    routed = [dict(route, name="\ud800") for route in venue["routes"]]

    for document in ({**venue, "obstacles": named}, {**venue, "routes": routed}):
        arguments = {**ASSEMBLE, "venue": document}
        refused = _bad_request(offline, "assemble_scene", arguments, "venue")
        assert refused["details"]["reason"] == "not_utf8"


def test_create_twin_session_refuses_a_scene_holding_a_lone_surrogate_and_opens_nothing(
    gateway: Gateway, site: Site
) -> None:
    """Such a string would reach the store, which cannot write it: the scene is refused before
    the gateway is asked, and no session is opened."""
    before = _sessions_of(gateway, gateway.owner)

    scene = {**site.scene, "description": "\ud800"}
    refused = _bad_call(gateway, gateway.owner, "create_twin_session", {"bundle": scene}, "bundle")

    assert refused["details"]["reason"] == "not_utf8"
    assert _sessions_of(gateway, gateway.owner) == before


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("time,lat,lng,rsrp\n0,39.9,116.4,\ud800\n", id="in-a-cell"),
        pytest.param("time,lat,lng,rsrp\ud800\n0,39.9,116.4,-80\n", id="in-a-header"),
    ],
)
def test_map_walk_csv_refuses_a_csv_holding_a_lone_surrogate(
    offline: Offline, content: str
) -> None:
    """A CSV is read as the text it is, so such a character is met in the content itself, before
    anything is mapped."""
    refused = _bad_request(offline, "map_walk_csv", {"content": content}, "content")
    assert refused["details"]["reason"] == "not_utf8"


@pytest.fixture(scope="module")
def http(gateway: Gateway) -> Iterator[tuple[TestClient, dict[str, str]]]:
    """The MCP route alone, served as the gateway serves it over Streamable HTTP, and the headers
    of the owner, who calls with an access token of their own."""
    headers_of_owner = {
        "Authorization": (
            "Bearer "
            + gateway.service.create_access_token(gateway.admin, gateway.owner.user_id, "tests")[1]
        )
    }

    def bearer_of(request: Request) -> str | None:
        scheme, _, value = request.headers.get("Authorization", "").partition(" ")
        return value if scheme.lower() == "bearer" and value else None

    def resolve(request: Request) -> UserRecord | None:
        return gateway.service.authenticate(
            session_id=request.cookies.get(SESSION_COOKIE), token=bearer_of(request)
        )

    application = FastAPI()
    application.add_exception_handler(WsimError, wsim_error_handler)
    application.include_router(
        mcp_router(gateway.service, resolve_user=resolve, bearer_token=bearer_of)
    )
    with TestClient(application) as client:
        yield client, headers_of_owner


def _posted(
    http: tuple[TestClient, dict[str, str]], name: str, arguments: dict[str, Any], *, req_id: int
) -> dict[str, Any]:
    """The ``result`` of one ``tools/call`` posted to ``/mcp`` as the owner."""
    client, headers = http
    message = {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    # No encoding can carry a lone surrogate: a client sends it as the JSON escape, in ASCII.
    body = json.dumps(message, ensure_ascii=True).encode("utf-8")
    assert body.isascii()
    response = client.post(
        "/mcp", content=body, headers={**headers, "Content-Type": "application/json"}
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"jsonrpc", "id", "result"} and body["id"] == req_id, body
    result: dict[str, Any] = body["result"]
    return result


def test_over_http_no_such_call_is_answered_as_a_failure_inside_the_platform(
    gateway: Gateway, http: tuple[TestClient, dict[str, str]], site: Site
) -> None:
    """Over the real route, with the lone surrogates travelling as the JSON escapes they are,
    each call that reached a raw error is answered with a 400 that names its argument."""
    venue = _built(gateway, "import_venue", IMPORT)
    calls = [
        ("import_venue", {**IMPORT, "content": escaped("Block A", "glass")}, "content"),
        (
            "assemble_scene",
            {**ASSEMBLE, "venue": venue, "policy_params": {"destination_node_id": "\ud800"}},
            "policy_params",
        ),
        ("create_twin_session", {"bundle": site.scene, "window_ms": 2**63}, "window_ms"),
        ("import_venue", {**IMPORT, "seed": 2**63}, "seed"),
    ]
    for req_id, (name, arguments, argument) in enumerate(calls, start=1):
        result = _posted(http, name, arguments, req_id=req_id)
        assert result["isError"] is True, result
        envelope = result["structuredContent"]
        assert (envelope["error_code"], envelope["http_status"]) == (NOT_VALID, 400), envelope
        assert envelope["details"]["argument"] == argument
        assert json.loads(result["content"][0]["text"]) == envelope

    answered = _posted(http, "import_venue", IMPORT, req_id=len(calls) + 1)
    assert answered["isError"] is False and answered["structuredContent"]["obstacles"]


@pytest.mark.parametrize(
    "window_ms",
    [
        pytest.param(INT64_MAX + 1, id="one-past"),
        pytest.param(10**400, id="ten-to-the-400"),
        pytest.param(BEYOND_DIGITS, id="too-many-digits"),
        pytest.param(-BEYOND_DIGITS, id="negative-with-too-many-digits"),
    ],
)
def test_create_twin_session_refuses_a_window_no_store_could_hold(
    gateway: Gateway, site: Site, window_ms: int
) -> None:
    """The store keeps a window in a signed 64-bit integer. A greater one is refused with a 400
    before the store is asked, and not by the store failing."""
    before = _sessions_of(gateway, gateway.owner)
    refused = _bad_call(
        gateway,
        gateway.owner,
        "create_twin_session",
        {"bundle": site.scene, "window_ms": window_ms},
        "window_ms",
    )
    assert refused["details"]["reason"] == "out_of_range"
    assert (refused["details"]["minimum"], refused["details"]["maximum"]) == (1, INT64_MAX)
    # The refusal states the bound exactly, and not as a rounded power of ten.
    assert f"at most {INT64_MAX}," in refused["message"]
    assert len(refused["message"]) < 200
    assert _sessions_of(gateway, gateway.owner) == before


def test_create_twin_session_takes_the_largest_window_a_store_holds(
    gateway: Gateway, site: Site
) -> None:
    opened = _ok(
        gateway,
        gateway.owner,
        "create_twin_session",
        {"bundle": site.scene, "window_ms": INT64_MAX},
    )
    assert opened["window_ms"] == INT64_MAX
    read = gateway.service.twin.get_session(gateway.owner, opened["session_id"])
    assert read.window_ms == INT64_MAX


@pytest.mark.parametrize("tool", ["import_venue", "assemble_scene"])
@pytest.mark.parametrize(
    "seed",
    [
        pytest.param(INT64_MAX + 1, id="one-past"),
        pytest.param(10**4000, id="four-thousand-digits"),
        pytest.param(BEYOND_DIGITS, id="too-many-digits"),
        pytest.param(-(10**4000), id="negative-of-four-thousand-digits"),
        pytest.param(-BEYOND_DIGITS, id="negative-with-too-many-digits"),
    ],
)
def test_no_tool_takes_a_seed_greater_than_any_integer_of_64_bits(
    offline: Offline, tool: str, seed: int
) -> None:
    """A seed is written out to derive a stream from it, and written into the answer: one of
    more digits than Python writes is refused with a 400, whatever its sign."""
    baseline: dict[str, dict[str, Any]] = {
        "import_venue": IMPORT,
        "assemble_scene": {**ASSEMBLE, "venue": imported(offline)},
    }
    refused = _bad_request(offline, tool, {**baseline[tool], "seed": seed}, "seed")
    assert refused["details"]["reason"] == "out_of_range"
    assert (refused["details"]["minimum"], refused["details"]["maximum"]) == (0, INT64_MAX)
    assert len(refused["message"]) < 200


@pytest.mark.parametrize("tool", ["import_venue", "assemble_scene"])
def test_the_largest_seed_of_64_bits_is_taken(offline: Offline, tool: str) -> None:
    baseline: dict[str, dict[str, Any]] = {
        "import_venue": IMPORT,
        "assemble_scene": {**ASSEMBLE, "venue": imported(offline)},
    }
    answer = _made(offline, tool, {**baseline[tool], "seed": INT64_MAX})
    seed = answer["seed"] if tool == "import_venue" else answer["scenario"]["base_seed"]
    assert seed == INT64_MAX


@pytest.mark.parametrize("argument", ["num_gateways", "num_terminals"])
@pytest.mark.parametrize("value", [BEYOND_DIGITS, -BEYOND_DIGITS], ids=["positive", "negative"])
def test_a_count_of_too_many_digits_is_refused_without_being_written_out(
    offline: Offline, argument: str, value: int
) -> None:
    """The refusal itself must be made: the digits of such a number are not written into it,
    which is what Python refuses to do."""
    arguments = {**ASSEMBLE, "venue": imported(offline), argument: value}
    refused = _bad_request(offline, "assemble_scene", arguments, argument)
    assert refused["details"]["reason"] == "out_of_range"
    assert "bits" in refused["message"] and len(refused["message"]) < 200


@pytest.mark.parametrize(
    "seed", [INT64_MAX + 1, BEYOND_DIGITS], ids=["one-past", "too-many-digits"]
)
def test_assemble_scene_refuses_a_venue_whose_seed_no_scene_could_be_seeded_with(
    offline: Offline, seed: int
) -> None:
    """Where no seed is given the scene takes the venue's own, and the venue is written out to
    be named by its digest: a seed beyond any integer of 64 bits is refused there as well."""
    venue = {**imported(offline), "seed": seed}
    for arguments in ({**ASSEMBLE, "venue": venue}, {**ASSEMBLE, "venue": venue, "seed": 1}):
        refused = _bad_request(offline, "assemble_scene", arguments, "venue")
        assert refused["details"]["reason"] == "out_of_range"
        assert refused["details"]["field"] == "seed"


@pytest.mark.parametrize(
    "seed",
    [
        pytest.param(2**63, id="one-past"),
        pytest.param(BEYOND_DIGITS, id="too-many-digits"),
        pytest.param(-BEYOND_DIGITS, id="negative-with-too-many-digits"),
    ],
)
def test_create_twin_session_refuses_a_scene_whose_seed_no_store_could_keep(
    gateway: Gateway, site: Site, seed: int
) -> None:
    """The seed of the scene is written into the store with the scene, and a run of the session
    derives its streams from it: one beyond any integer of 64 bits is refused before the
    gateway is asked, and no session is opened."""
    before = _sessions_of(gateway, gateway.owner)
    scenario = {**site.scene["scenario"], "base_seed": seed}
    arguments = {"bundle": {**site.scene, "scenario": scenario}}
    refused = _bad_call(gateway, gateway.owner, "create_twin_session", arguments, "bundle")
    assert refused["details"]["reason"] == "out_of_range"
    assert refused["details"]["field"] == "scenario.base_seed"
    assert len(refused["message"]) < 200
    assert _sessions_of(gateway, gateway.owner) == before


def test_create_twin_session_takes_the_largest_seed_of_64_bits(
    gateway: Gateway, site: Site
) -> None:
    scenario = {**site.scene["scenario"], "base_seed": INT64_MAX}
    opened = _ok(
        gateway,
        gateway.owner,
        "create_twin_session",
        {"bundle": {**site.scene, "scenario": scenario}},
    )
    record = gateway.service.twin_store.get_session(
        opened["session_id"], requester_user_id=gateway.owner.user_id, is_admin=False
    )
    assert record.scene.scenario.base_seed == INT64_MAX


def test_the_schemas_declare_the_largest_window_and_seed_the_tools_take() -> None:
    bounded: dict[tuple[str, str], tuple[int, int]] = {}
    listed = {tool["name"]: tool for tool in build_mcp_server().list_tools()}
    for name in M3_TOOLS:
        for argument, described in listed[name]["inputSchema"]["properties"].items():
            if argument in {"seed", "window_ms"}:
                bounded[(name, argument)] = (
                    described["minimum"],
                    described["maximum"],
                )
    assert bounded == {
        ("import_venue", "seed"): (0, INT64_MAX),
        ("assemble_scene", "seed"): (0, INT64_MAX),
        ("create_twin_session", "window_ms"): (1, INT64_MAX),
    }
