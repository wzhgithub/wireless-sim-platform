"""The boundary tests of the modeling tools of the MCP server (M4-T10).

The matrix: that ``register_modeling_tools`` puts seven tools on a server beside the twenty-seven
of M2 and M3, none named twice, and that the two which only compute say so; that
``attach_measured_walk`` attaches the readings of a CSV to a new version of a stored venue, so
that ``calibrate_field`` can then fit a field to them, and finds nothing of a venue that is
unknown or another user's; that snapshots, a ``Live Site`` and vocabularies are managed through
the real gateway, with its own refusals passed on unchanged — 404 for what belongs to another
user, 403 at the boundary of a ``Live Site``; that an appearance model travels as Base64 text and
never as a path; and that the satellite and the electronic-warfare figures are those of the pure
modules of the engine, or a 400 that names the argument where they cannot be read.

Every call goes through the real :meth:`McpServer.handle_message`. Nothing of the gateway is
doubled: one ``GatewayService`` over a real store and three accounts signed in through the
gateway itself. The tools that only compute are called with a service that fails the test if a
tool so much as reads it, and with no file to open.
"""

from __future__ import annotations

import base64
import builtins
import hashlib
import io
import json
import math
import os
import struct
import time
from collections.abc import Iterator
from typing import Any, NamedTuple
from uuid import uuid4

import numpy as np
import pytest

from presets_examples.venues.lab_studio import FIELD_CATEGORY, FIELD_SUFFIX
from wsim.adapters.csv_walk_mapper import MAX_CSV_BYTES, map_walk_csv
from wsim.contracts import (
    EngineBackendKind,
    JobStatus,
    PrecomputedFieldRef,
    RealtimeEventBatch,
    TerminologyProfile,
    TerminologyProfileResponse,
    TwinSceneBundle,
    TwinSnapshot,
    TwinVenue,
    TwinVenueSummary,
    sha256_canonical,
)
from wsim.engine_ref import military_ew
from wsim.engine_ref.beams import ground_tracking_gain_db, steer_uv_toward
from wsim.engine_ref.isl_routing import IslEdge, isl_routing_table, solve_isl_route
from wsim.engine_ref.ntn_rain import (
    RainAttenuationResult,
    doppler_precompensate,
    rain_attenuation_db,
)
from wsim.engine_ref.orbits import EARTH_RADIUS_M, SatelliteState
from wsim.engine_ref.terrain_dem import (
    DemGrid,
    TerrainLosResult,
    sample_elevation_m,
    terrain_los_loss,
)
from wsim.gateway import GatewayService
from wsim.gateway.twin import TwinRestoreSiteResponse
from wsim.mcp import DEFAULT_MAX_RESPONSE_BYTES, McpContext, McpServer
from wsim.mcp.tools_m3 import register_m3_tools
from wsim.mcp.tools_modeling import (
    MAX_DEM_SIDE,
    MAX_ISL_DESTINATIONS,
    MAX_ISL_EDGES,
    MAX_ISL_NODES,
    MAX_TERRAIN_SAMPLES,
    register_modeling_tools,
)
from wsim.mcp.tools_scene import register_scene_tools
from wsim.mcp.tools_sim import register_sim_tools
from wsim.store import SqliteArtifactStore
from wsim.store.artifacts import OBJECTS_DIRNAME
from wsim.store.identity import UserRecord
from wsim.store.twin_store import GLTF_CATEGORY
from wsim.twin.coverage import measured_points_of
from wsim.twin.live import live_site_state

#: The seven tools of M4-T10, by name.
MODELING_TOOLS = (
    "attach_measured_walk",
    "ew_terrain_compute",
    "manage_snapshot",
    "manage_terminology",
    "restore_site",
    "steer_satellite_beam",
    "upload_gltf",
)
#: The tools of M4-T10 that change nothing and say so where a client reads it.
READ_ONLY = frozenset({"ew_terrain_compute", "steer_satellite_beam"})

NOT_VALID = "SCHEMA_VALIDATION_ERROR"
NOT_FOUND = "RESOURCE_NOT_FOUND"
FORBIDDEN = "FORBIDDEN"
LIVE_SITE = "SITE_BOUNDARY_LOCKED"
CONFLICT = "ARTIFACT_INTEGRITY_ERROR"
NOT_SEMANTIC = "SEMANTIC_VALIDATION_ERROR"
INTERNAL = "INTERNAL_ERROR"
#: The keys of the envelope a failed call answers with.
ENVELOPE = frozenset({"error_code", "http_status", "message", "details", "hint"})
#: The keys every refusal of an argument carries.
REFUSAL = frozenset({"argument", "reason"})
#: A job that will not change state again.
ENDED = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)

#: How every account of these tests signs in.
PASSPHRASE = "the-passphrase-of-every-account-of-these-tests"

#: The Earth's radius and the speed of light, as the engine reads them.
R_M = float(EARTH_RADIUS_M)
C_MPS = 299_792_458.0
#: A satellite 550 km over the equator at the origin of the frame, travelling north, and a place
#: on the ground 300 km north of the point under it.
LEO_POSITION_M = [R_M + 550_000.0, 0.0, 0.0]
LEO_VELOCITY_MPS = [0.0, 7600.0, 0.0]
GROUND_M = [R_M, 0.0, 0.0]
TARGET_M = [R_M, 300_000.0, 0.0]
#: A satellite the station at ``GROUND_M`` sees 30 degrees above its horizon, towards the north.
SLANTED_M = [
    R_M + 1_000_000.0 * math.sin(math.radians(30.0)),
    1_000_000.0 * math.cos(math.radians(30.0)),
    0.0,
]

GLTF_2 = b'{"asset":{"version":"2.0"},"scenes":[{"nodes":[0]}],"nodes":[{"mesh":0}],"meshes":[]}'
MIB = 1024 * 1024


def glb(document: bytes = GLTF_2, *, binary: bytes = b"") -> bytes:
    """A GLB: the 12-byte header, a JSON chunk padded with spaces, and an optional BIN chunk."""
    json_chunk = document + b" " * (-len(document) % 4)
    bin_chunk = binary + b"\x00" * (-len(binary) % 4)
    total = 12 + 8 + len(json_chunk) + (8 + len(bin_chunk) if binary else 0)
    header = b"glTF" + struct.pack("<II", 2, total)
    chunks = struct.pack("<I", len(json_chunk)) + b"JSON" + json_chunk
    if binary:
        chunks += struct.pack("<I", len(bin_chunk)) + b"BIN\x00" + bin_chunk
    return header + chunks


def encoded(data: bytes) -> str:
    """``data`` as the standard Base64 text of it."""
    return base64.b64encode(data).decode("ascii")


#: Where a walk's readings were taken: along ``y = 50 m``, every 10 m from the origin, and what
#: the probe measured there.
WALK_X_M = tuple(10.0 * index for index in range(10))
WALK_Y_M = 50.0
WALK_RSRP_DBM = tuple(-70.0 + 0.4 * index for index in range(10))


def walk_csv(*, probe: str = "probe-9", cell: str = "cell-1") -> str:
    """The CSV of a walk test as its logger writes it: a reading a second, in local metres."""
    lines = ["time,x,y,rsrp_dbm,ue_id,cell_id"]
    for index, (east, power) in enumerate(zip(WALK_X_M, WALK_RSRP_DBM, strict=True)):
        lines.append(f"{index},{east:g},{WALK_Y_M:g},{power:g},{probe},{cell}")
    return "\n".join(lines) + "\n"


def venue_document(
    venue_id: str, *, version: str = "1.0.0", locked: bool = False
) -> dict[str, Any]:
    """A square campus of 120 m with one hall in it; where ``locked``, the hall belongs to the
    venue's ``Live Site``."""
    hall: dict[str, Any] = {
        "obstacle_id": "hall",
        "name": "The hall",
        "shape": "box",
        "position_m": [60.0, 90.0, 6.0],
        "size_m": [20.0, 12.0, 12.0],
        "material": "concrete",
        "attenuation_db": 12.0,
    }
    document: dict[str, Any] = {
        "venue_id": venue_id,
        "version": version,
        "name": "A campus",
        "kind": "campus_3d",
        "bounds_m": [0.0, 120.0, 0.0, 120.0, 0.0, 30.0],
        "obstacles": [hall],
    }
    if locked:
        document["obstacles"] = [{**hall, "editable": False, "site_locked": True}]
        document["site_boundary"] = {
            "has_live_site": True,
            "locked_node_ids": [],
            "locked_obstacle_ids": ["hall"],
            "boundary_statement": "the hall belongs to the site",
            "factory_default_snapshot_sha256": None,
        }
    return document


def profile_document(profile_id: str, *, version: str = "1.0.0") -> dict[str, Any]:
    """A vocabulary a subject of the platform might use: three terms with one label each."""
    return {
        "profile_id": profile_id,
        "version": version,
        "name": "The vocabulary of the surveyors",
        "description": "What the field team calls things.",
        "aliases": {
            "Terminal Node": ["handset"],
            "Serving Base Station": ["mast"],
            "User": ["operator"],
        },
    }


def cycle() -> dict[str, Any]:
    """An object that holds itself, which no JSON message can carry but a caller in-process can."""
    ring: dict[str, Any] = {"note": "a"}
    ring["itself"] = ring
    return ring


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


# ---------------------------------------------------------------------------
# One real gateway, three accounts signed in through it, and how a tool is called
# ---------------------------------------------------------------------------


class Rig(NamedTuple):
    """A gateway over a real store, the server the tools are registered on, and three accounts
    the gateway itself authenticated."""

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
    """Stands in for the gateway service: a tool that only computes reads nothing of it, so the
    first thing such a tool reads from the service fails the test."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a tool read {name!r} of the gateway service")


def _call(
    server: McpServer, service: Any, user: UserRecord, name: str, arguments: dict[str, Any]
) -> Answer:
    """Call ``name`` with ``arguments`` as ``user``, through the dispatcher and no shortcut.

    What comes back is read as a client reads it: the same data as text and as
    ``structuredContent``, both strict JSON inside the context budget.
    """
    context = McpContext(service=service, actor=user, max_response_bytes=DEFAULT_MAX_RESPONSE_BYTES)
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
    assert len(text.encode("utf-8")) <= DEFAULT_MAX_RESPONSE_BYTES
    _finite_everywhere(payload)
    return Answer(payload, result["isError"] is True, text)


def _ok(rig: Rig, user: UserRecord, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The payload of a call that succeeded."""
    answer = _call(rig.server, rig.service, user, name, arguments)
    assert answer.is_error is False, answer.payload
    return answer.payload


def _failed(rig: Rig, user: UserRecord, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The envelope of a call that failed."""
    answer = _call(rig.server, rig.service, user, name, arguments)
    assert answer.is_error is True, answer.payload
    assert set(answer.payload) == ENVELOPE, answer.payload
    assert answer.payload["message"] and answer.payload["hint"]
    return answer.payload


def _refused(
    rig: Rig, user: UserRecord, name: str, arguments: dict[str, Any], code: str, status: int
) -> dict[str, Any]:
    """The envelope of a call refused with ``code`` at ``status``."""
    envelope = _failed(rig, user, name, arguments)
    assert envelope["error_code"] == code, envelope
    assert envelope["http_status"] == status, envelope
    return envelope


def _details(envelope: dict[str, Any]) -> dict[str, Any]:
    """The details of an envelope, as a document in their own right."""
    details: dict[str, Any] = envelope["details"]
    return details


def _bad(
    rig: Rig,
    user: UserRecord,
    name: str,
    arguments: dict[str, Any],
    argument: str | None = None,
) -> dict[str, Any]:
    """The details of a call refused with a 400; where ``argument`` is given, the refusal names
    it."""
    envelope = _refused(rig, user, name, arguments, NOT_VALID, 400)
    details = _details(envelope)
    assert set(details) >= REFUSAL, envelope
    if argument is not None:
        assert details["argument"] == argument, envelope
    return details


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Rig]:
    """A gateway over a real store in a temporary directory, and the server the tools sit on.

    Its first account is the administrator the store is opened with; the two others are created
    through the gateway, and all three are then read back from a real sign-in, as a transport reads
    a caller. The server carries the tools of M2, of M3 and of M4-T10 together, since attaching a
    walk ends in ``calibrate_field`` and a snapshot is taken in a session the M3 tools open.
    """
    with SqliteArtifactStore(tmp_path_factory.mktemp("mcp-m4-modeling") / "store") as store:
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
            server = McpServer()
            register_scene_tools(server)
            register_sim_tools(server)
            register_m3_tools(server)
            register_modeling_tools(server)
            yield Rig(service, server, *signed_in)
        finally:
            service.close()


@pytest.fixture
def tag() -> str:
    """A short name of this test's own, so no two tests store a venue under one id."""
    return uuid4().hex[:10]


@pytest.fixture
def offline(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[McpServer, UserRecord]]:
    """How a tool that only computes is called: no service to read and no file to open.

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
    yield (rig.server, rig.owner)
    assert opened == [], f"a tool opened a file of the host: {opened!r}"


def _compute(
    offline: tuple[McpServer, UserRecord], name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """The payload of a call to a tool that only computes, which reads nothing of the gateway."""
    server, user = offline
    answer = _call(server, Unread(), user, name, arguments)
    assert answer.is_error is False, answer.payload
    return answer.payload


def _not_computed(
    offline: tuple[McpServer, UserRecord], name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """The envelope of a call to a tool that only computes, which failed."""
    server, user = offline
    answer = _call(server, Unread(), user, name, arguments)
    assert answer.is_error is True, answer.payload
    assert set(answer.payload) == ENVELOPE, answer.payload
    return answer.payload


def _not_read(
    offline: tuple[McpServer, UserRecord],
    name: str,
    arguments: dict[str, Any],
    argument: str | None = None,
) -> dict[str, Any]:
    """The details of a call to a tool that only computes and was refused with a 400; where
    ``argument`` is given, the refusal names it."""
    envelope = _not_computed(offline, name, arguments)
    assert envelope["error_code"] == NOT_VALID, envelope
    assert envelope["http_status"] == 400, envelope
    details = _details(envelope)
    assert set(details) >= REFUSAL, envelope
    if argument is not None:
        assert details["argument"] == argument, envelope
    return details


def _stored_venue(rig: Rig, user: UserRecord, venue_id: str, version: str) -> TwinVenue:
    """A stored version of a venue, as its document, read without the tool under test."""
    return rig.service.twin.get_venue(user, venue_id, version).venue


def _stored(rig: Rig, document: dict[str, Any]) -> dict[str, Any]:
    """The envelope of a venue the owner stored through the scene tools."""
    return _ok(rig, rig.owner, "save_venue", {"venue": document})


def _versions(rig: Rig, user: UserRecord, venue_id: str) -> list[str]:
    return [item.version for item in rig.service.twin.list_venues(user, venue_id=venue_id)]


def _scene_in(rig: Rig, document: dict[str, Any], bundle_id: str) -> dict[str, Any]:
    """A scene laid out in the venue ``document`` names, as the M3 tools make and store it."""
    scene = _ok(
        rig,
        rig.owner,
        "assemble_scene",
        {"venue": document, "bundle_id": bundle_id, "name": "The scene"},
    )
    stored: dict[str, Any] = _ok(rig, rig.owner, "save_scene", {"bundle": scene})["bundle"]
    return stored


def _session_on(rig: Rig, user: UserRecord, scene: dict[str, Any]) -> str:
    session_id: str = _ok(rig, user, "create_twin_session", {"bundle": scene})["session_id"]
    return session_id


# ---------------------------------------------------------------------------
# Registration: seven tools beside the twenty-seven, each with a schema that says what it needs
# ---------------------------------------------------------------------------

#: What each tool reads, and which of it a call cannot do without.
ARGUMENTS: dict[str, tuple[str, ...]] = {
    "attach_measured_walk": (
        "venue_id",
        "version",
        "new_version",
        "csv_text",
        "raw_csv",
        "field_id",
        "name",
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
    "manage_snapshot": (
        "action",
        "session_id",
        "snapshot_id",
        "name",
        "sim_time_s",
        "run_id",
        "state",
    ),
    "restore_site": ("session_id",),
    "upload_gltf": ("action", "data_base64", "filename", "sha256"),
    "manage_terminology": ("action", "profile", "profile_id", "version"),
    "steer_satellite_beam": (
        "action",
        "satellite_position_m",
        "satellite_velocity_mps",
        "target_position_m",
        "max_off_nadir_deg",
        "ground_position_m",
        "max_gain_db",
        "half_power_beamwidth_deg",
        "pointing_error_deg",
        "min_elevation_deg",
        "freq_ghz",
        "rain_rate_mm_h",
        "elevation_deg",
        "rain_height_km",
        "station_height_km",
        "polarization_tilt_deg",
        "carrier_freq_hz",
        "radial_velocity_mps",
        "velocity_estimate_error_mps",
        "edges",
        "src_id",
        "dst_id",
        "destinations",
        "objective",
        "min_capacity_mbps",
    ),
    "ew_terrain_compute": (
        "action",
        "sim_time_s",
        "band_low_hz",
        "band_high_hz",
        "sweep_bandwidth_hz",
        "sweep_period_s",
        "signal_detected_at_s",
        "reaction_delay_s",
        "dwell_s",
        "detected_center_hz",
        "jam_bandwidth_hz",
        "tracking_error_hz",
        "slot_index",
        "seed",
        "num_channels",
        "jammed_channels",
        "chip_rate_hz",
        "symbol_rate_hz",
        "rx_snr_db",
        "integration_time_s",
        "bandwidth_hz",
        "false_alarm_rate",
        "elevations_m",
        "origin_xy_m",
        "step_m",
        "nodata",
        "tx_pos_m",
        "rx_pos_m",
        "freq_hz",
        "num_samples",
        "k_factor",
    ),
}
REQUIRED: dict[str, frozenset[str]] = {
    "attach_measured_walk": frozenset({"venue_id", "version", "new_version"}),
    "manage_snapshot": frozenset({"action"}),
    "restore_site": frozenset({"session_id"}),
    "upload_gltf": frozenset({"action"}),
    "manage_terminology": frozenset({"action"}),
    "steer_satellite_beam": frozenset({"action"}),
    "ew_terrain_compute": frozenset({"action"}),
}
#: The action each tool with one takes, in the order its schema lists them.
ACTIONS: dict[str, tuple[str, ...]] = {
    "manage_snapshot": ("list", "save", "get", "delete"),
    "upload_gltf": ("upload", "meta"),
    "manage_terminology": ("list", "save", "get"),
    "steer_satellite_beam": (
        "steer_uv",
        "tracking_gain",
        "rain_attenuation",
        "doppler_precomp",
        "isl_route",
    ),
    "ew_terrain_compute": (
        "sweep_band",
        "reactive_active",
        "follower_band",
        "fhss_channel",
        "fhss_collision",
        "dsss_gain",
        "lpi_detection",
        "terrain_los",
    ),
}


def _registered() -> dict[str, dict[str, Any]]:
    server = McpServer()
    register_modeling_tools(server)
    return {tool["name"]: tool for tool in server.list_tools()}


def test_register_modeling_tools_puts_seven_tools_on_a_server() -> None:
    """Seven tools, each once, by name; the two that only compute say so and the other five, which
    change something, say nothing of the kind. Registering them twice on one server is refused."""
    tools = _registered()

    assert tuple(tools) == tuple(sorted(MODELING_TOOLS))
    for name, tool in tools.items():
        assert tool["description"], name
        assert tool["inputSchema"]["type"] == "object"
    for name in READ_ONLY:
        assert tools[name]["annotations"] == {"readOnlyHint": True}, name
    assert {name for name, tool in tools.items() if "annotations" in tool} == READ_ONLY

    server = McpServer()
    register_modeling_tools(server)
    with pytest.raises(ValueError, match="already registered"):
        register_modeling_tools(server)
    assert tuple(tool["name"] for tool in server.list_tools()) == tuple(sorted(MODELING_TOOLS))


def test_the_seven_tools_sit_beside_the_tools_of_m2_and_m3_without_sharing_a_name(
    rig: Rig,
) -> None:
    """On the server that carries the twenty-seven tools of M2 and M3, the seven of M4-T10 are
    registered beside them: thirty-four, and none registered twice."""
    tools = rig.server.list_tools()
    names = [tool["name"] for tool in tools]

    assert len(tools) == len(set(names)) == 34
    assert set(MODELING_TOOLS) < set(names)
    assert {"save_venue", "calibrate_field", "compute_coverage", "map_walk_csv"} < set(names)


@pytest.mark.parametrize("name", MODELING_TOOLS)
def test_each_tool_declares_the_arguments_it_reads_and_no_other(name: str) -> None:
    """Every argument a tool reads is declared in its schema, with what it is for, and only the
    ones a call cannot do without are required."""
    schema = _registered()[name]["inputSchema"]

    assert tuple(sorted(schema["properties"])) == tuple(sorted(ARGUMENTS[name]))
    assert set(schema.get("required", ())) == REQUIRED[name]
    for argument, declared in schema["properties"].items():
        taken = declared["type"]
        assert (set(taken) if isinstance(taken, list) else {taken}) <= {
            "string",
            "number",
            "integer",
            "boolean",
            "array",
            "object",
            "null",
        }, argument
        assert declared["description"], argument


@pytest.mark.parametrize("name", sorted(ACTIONS))
def test_each_action_a_tool_takes_is_listed_in_its_schema(name: str) -> None:
    """The ``action`` a tool takes is an enumeration, and no other action is accepted."""
    declared = _registered()[name]["inputSchema"]["properties"]["action"]

    assert tuple(declared["enum"]) == ACTIONS[name]
    assert declared["description"]


# ---------------------------------------------------------------------------
# Hostile arguments: refused with a 400 before anything is read or computed
# ---------------------------------------------------------------------------

#: A character that cannot be written as UTF-8: half of a UTF-16 pair, on its own.
LONE = "\ud800"


def loop() -> list[Any]:
    """An array that holds itself."""
    itself: list[Any] = []
    itself.append(itself)
    return itself


def nested(depth: int) -> Any:
    """An array nested ``depth`` arrays deep."""
    value: Any = []
    for _ in range(depth):
        value = [value]
    return value


#: What each tool is called with when everything is as it should be. The calls that need the
#: gateway would reach it from here; the hostile argument must stop them before that.
SOUND: dict[str, dict[str, Any]] = {
    "attach_measured_walk": {
        "venue_id": "campus",
        "version": "1.0.0",
        "new_version": "1.1.0",
        "csv_text": walk_csv(),
    },
    "manage_snapshot": {
        "action": "save",
        "session_id": "session-1",
        "name": "before the storm",
        "sim_time_s": 1.5,
        "state": {"view": "map", "zoom": 3},
    },
    "restore_site": {"session_id": "session-1"},
    "upload_gltf": {
        "action": "upload",
        "data_base64": encoded(glb()),
        "filename": "robot-dog.glb",
    },
    "manage_terminology": {"action": "save", "profile": profile_document("surveyors")},
    "steer_satellite_beam": {
        "action": "isl_route",
        "src_id": "sat-1",
        "dst_id": "sat-2",
        "edges": [{"src_id": "sat-1", "dst_id": "sat-2", "delay_s": 0.01, "capacity_mbps": 100.0}],
    },
    "ew_terrain_compute": {
        "action": "terrain_los",
        "elevations_m": [[0.0, 0.0], [0.0, 0.0]],
        "step_m": 10.0,
        "tx_pos_m": [0.0, 0.0, 2.0],
        "rx_pos_m": [10.0, 10.0, 2.0],
        "freq_hz": 2.4e9,
    },
}
#: A call of the satellite tool or of the electronic-warfare tool for one action, sound in
#: every argument but the ones named.
_STEER_CALLS: dict[str, dict[str, Any]] = {
    "rain_attenuation": {
        "action": "rain_attenuation",
        "freq_ghz": 20.0,
        "rain_rate_mm_h": 50.0,
        "elevation_deg": 30.0,
    },
    "steer_uv": {
        "action": "steer_uv",
        "satellite_position_m": LEO_POSITION_M,
        "satellite_velocity_mps": LEO_VELOCITY_MPS,
        "target_position_m": TARGET_M,
    },
    "tracking_gain": {
        "action": "tracking_gain",
        "ground_position_m": GROUND_M,
        "satellite_position_m": LEO_POSITION_M,
        "max_gain_db": 40.0,
        "half_power_beamwidth_deg": 1.0,
    },
    "doppler_precomp": {
        "action": "doppler_precomp",
        "carrier_freq_hz": 2.0e9,
        "radial_velocity_mps": -3000.0,
    },
    "isl_route": SOUND["steer_satellite_beam"],
}
_EW_CALLS: dict[str, dict[str, Any]] = {
    "sweep_band": {
        "action": "sweep_band",
        "sim_time_s": 0.004,
        "band_low_hz": 2.4e9,
        "band_high_hz": 2.5e9,
        "sweep_bandwidth_hz": 1.0e6,
        "sweep_period_s": 0.01,
    },
    "reactive_active": {
        "action": "reactive_active",
        "sim_time_s": 2.0,
        "signal_detected_at_s": 1.0,
        "reaction_delay_s": 0.5,
        "dwell_s": 2.0,
    },
    "follower_band": {
        "action": "follower_band",
        "detected_center_hz": 2.45e9,
        "jam_bandwidth_hz": 5.0e6,
        "tracking_error_hz": 0.0,
    },
    "fhss_collision": {"action": "fhss_collision", "num_channels": 20, "jammed_channels": 5},
    "dsss_gain": {"action": "dsss_gain", "chip_rate_hz": 2.0e6, "symbol_rate_hz": 1.0e6},
    "lpi_detection": {
        "action": "lpi_detection",
        "rx_snr_db": -10.0,
        "integration_time_s": 0.01,
        "bandwidth_hz": 1.0e6,
    },
    "fhss_channel": {
        "action": "fhss_channel",
        "slot_index": 3,
        "seed": 7,
        "band_low_hz": 2.4e9,
        "band_high_hz": 2.5e9,
        "num_channels": 20,
    },
}


def _STEER(action: str, **sent: Any) -> dict[str, Any]:
    return {**_STEER_CALLS[action], **sent}


def _EW(action: str, **sent: Any) -> dict[str, Any]:
    return {**_EW_CALLS[action], **sent}


#: For each tool, calls made hostile one argument at a time: the argument at fault and what is
#: sent in its place.
HOSTILE: dict[str, list[tuple[str, dict[str, Any]]]] = {
    "attach_measured_walk": [
        ("venue_id", {"venue_id": LONE}),
        ("csv_text", {"csv_text": "time,x,y,rsrp_dbm\n0,1,\udfff,-70\n"}),
        ("csv_text", {"csv_text": "x" * (MAX_CSV_BYTES + 1)}),
        ("column_map", {"column_map": cycle()}),
        ("node_id_map", {"node_id_map": {"probe-9": LONE}}),
        ("origin_lon_lat", {"origin_lon_lat": cycle()}),
        ("default_height_m", {"default_height_m": 10**5000}),
        ("default_height_m", {"default_height_m": True}),
    ],
    "manage_snapshot": [
        ("action", {"action": "teleport"}),
        ("action", {"action": None}),
        ("session_id", {"session_id": LONE}),
        ("name", {"name": LONE}),
        ("sim_time_s", {"sim_time_s": True}),
        ("sim_time_s", {"sim_time_s": 10**5000}),
        ("state", {"state": cycle()}),
        ("state", {"state": {"zoom": 10**5000}}),
        ("state", {"state": {"label": LONE}}),
        ("state", {"state": {"zoom": float("inf")}}),
        ("state", {"state": {"ids": {1, 2}}}),
        ("state", {"state": {"bytes": b"\x00"}}),
        ("state", {"state": {"deeper": nested(40)}}),
    ],
    "restore_site": [
        ("session_id", {"session_id": LONE}),
        ("session_id", {"session_id": cycle()}),
        ("session_id", {"session_id": 10**5000}),
        ("session_id", {"session_id": True}),
    ],
    "upload_gltf": [
        ("action", {"action": "teleport"}),
        ("data_base64", {"data_base64": LONE}),
        ("filename", {"filename": LONE}),
        ("filename", {"filename": "../../etc/passwd"}),
        ("data_base64", {"data_base64": cycle()}),
        ("data_base64", {"data_base64": 10**5000}),
        ("data_base64", {"data_base64": True}),
    ],
    "manage_terminology": [
        ("action", {"action": "teleport"}),
        ("profile", {"profile": cycle()}),
        ("profile", {"profile": {**profile_document("surveyors"), "name": LONE}}),
        ("profile", {"profile": {**profile_document("surveyors"), "version": 10**5000}}),
        ("profile", {"profile": {**profile_document("surveyors"), "name": True}}),
    ],
    "steer_satellite_beam": [
        ("action", {"action": "teleport"}),
        ("freq_ghz", _STEER("rain_attenuation", freq_ghz=True)),
        ("freq_ghz", _STEER("rain_attenuation", freq_ghz=10**5000)),
        ("polarization_tilt_deg", _STEER("rain_attenuation", polarization_tilt_deg=91.0)),
        ("target_position_m", _STEER("steer_uv", target_position_m=cycle())),
        ("target_position_m", _STEER("steer_uv", target_position_m=[1.0, True, 2.0])),
        ("edges", _STEER("isl_route", edges=loop())),
        ("edges", _STEER("isl_route", edges=[{"src_id": "sat-1", "delay_s": 10**5000}])),
        ("edges", _STEER("isl_route", edges=[{"link_up": "yes"}])),
        ("src_id", _STEER("isl_route", src_id=LONE)),
    ],
    "ew_terrain_compute": [
        ("action", {"action": "teleport"}),
        ("action", {"action": LONE}),
        ("sim_time_s", _EW("sweep_band", sim_time_s=True)),
        ("band_low_hz", _EW("sweep_band", band_low_hz=10**5000)),
        ("seed", _EW("fhss_channel", seed=10**5000)),
        ("num_channels", _EW("fhss_channel", num_channels=True)),
        ("elevations_m", {"elevations_m": cycle()}),
        ("elevations_m", {"elevations_m": [loop()]}),
        ("elevations_m", {"elevations_m": [[0.0, True]]}),
        ("elevations_m", {"elevations_m": [[0.0, 10**5000]]}),
        ("num_samples", {"num_samples": True}),
        ("num_samples", {"num_samples": 10**5000}),
        ("num_samples", {"num_samples": MAX_TERRAIN_SAMPLES + 1}),
    ],
}


@pytest.mark.parametrize(
    ("tool", "argument", "hostile"),
    [
        pytest.param(tool, argument, hostile, id=f"{number:02d}-{tool}-{argument}")
        for tool, entries in HOSTILE.items()
        for number, (argument, hostile) in enumerate(entries, start=1)
    ],
)
def test_a_hostile_argument_is_refused_with_a_400_before_the_gateway_is_read(
    offline: tuple[McpServer, UserRecord], tool: str, argument: str, hostile: dict[str, Any]
) -> None:
    """A string that cannot be written, an object that holds itself, a whole number too large to
    write out, a boolean sent where a number belongs and an action that is no action: each is
    refused as the fault of its argument, and the gateway is not read to find out."""
    details = _not_read(offline, tool, {**SOUND[tool], **hostile})

    assert details["argument"] == argument
    assert details["reason"] in {
        "wrong_type",
        "out_of_range",
        "not_utf8",
        "cyclic_argument",
        "csv_too_large",
        "not_one_of",
        "missing_argument",
        "unsafe_filename",
        "not_finite",
        "malformed",
        "too_deep",
    }


@pytest.mark.parametrize("name", sorted(READ_ONLY))
def test_an_unknown_argument_is_passed_over_without_being_looked_at(
    offline: tuple[McpServer, UserRecord], name: str
) -> None:
    """An argument no tool reads is passed over, and nothing in it is examined: not an object
    that holds itself, nor a number too large to write out."""
    sound = _compute(offline, name, SOUND[name])

    passed = _compute(
        offline, name, {**SOUND[name], "not_an_argument": cycle(), "nor_this": 10**5000}
    )

    assert passed == sound


# ---------------------------------------------------------------------------
# attach_measured_walk: the readings of a CSV on a new version of a stored venue
# ---------------------------------------------------------------------------


def _walks_in(rig: Rig) -> list[str]:
    """Every document the store keeps under the category of a venue's precomputed fields."""
    folder = rig.service.twin_store.store.root / OBJECTS_DIRNAME / FIELD_CATEGORY
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file())


def _attaching(document: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    """The call that attaches ``walk_csv()`` to a new version of the venue ``document`` names."""
    arguments: dict[str, Any] = {
        "venue_id": document["venue_id"],
        "version": document["version"],
        "new_version": f"{document['version']}-walk",
        "csv_text": walk_csv(),
        "field_id": "the-walk",
    }
    return {**arguments, **overrides}


def test_attach_measured_walk_puts_the_readings_of_a_csv_on_a_new_version_of_a_venue(
    rig: Rig, tag: str
) -> None:
    """The readings become a measured walk the new version of the venue ships, stored as the
    platform's own venues ship theirs: a document in the store, named in ``precomputed_fields`` by
    its digest. The version the walk was attached to is not changed, and the answer names what
    ``calibrate_field`` will need."""
    document = venue_document(f"walk-{tag}")
    first = _stored(rig, document)
    mapped = map_walk_csv(walk_csv())

    attached = _ok(rig, rig.owner, "attach_measured_walk", _attaching(document))

    assert set(attached) == {
        "venue",
        "field",
        "field_id",
        "asset_version",
        "point_count",
        "row_count",
        "binding_map",
        "source_sha256",
        "detected_columns",
    }
    assert (attached["field_id"], attached["asset_version"]) == ("the-walk", "1.0.0-walk")
    assert (attached["point_count"], attached["row_count"]) == (len(WALK_X_M), len(WALK_X_M))
    assert attached["binding_map"] == mapped.binding_map.model_dump(mode="json")
    assert attached["source_sha256"] == mapped.source_sha256
    assert attached["detected_columns"] == dict(mapped.detected_columns)

    field = attached["field"]
    digest = field["artifact_sha256"]
    assert set(field) == set(PrecomputedFieldRef.model_fields)
    assert (field["field_id"], field["kind"], field["method"]) == ("the-walk", "measured_walk", "")
    assert field["uri"] == f"{OBJECTS_DIRNAME}/{FIELD_CATEGORY}/{digest[:2]}/{digest}{FIELD_SUFFIX}"
    assert field["source_note"] == mapped.data_origin.note
    assert mapped.source_sha256 in field["source_note"]

    kept = _stored_venue(rig, rig.owner, document["venue_id"], "1.0.0-walk")
    assert [ref.model_dump(mode="json") for ref in kept.precomputed_fields] == [field]
    unchanged = {"version", "precomputed_fields"}
    assert kept.model_dump(mode="json", exclude=unchanged) == TwinVenue.model_validate(
        document
    ).model_dump(mode="json", exclude=unchanged)
    assert _stored_venue(rig, rig.owner, document["venue_id"], "1.0.0") == (
        TwinVenue.model_validate(first["venue"])
    )
    assert _versions(rig, rig.owner, document["venue_id"]) == ["1.0.0", "1.0.0-walk"]

    summary = attached["venue"]
    assert set(summary) == set(TwinVenueSummary.model_fields)
    assert (summary["venue_id"], summary["version"], summary["name"]) == (
        document["venue_id"],
        "1.0.0-walk",
        document["name"],
    )
    assert (summary["sha256"], summary["owner_user_id"]) == (
        sha256_canonical(kept),
        rig.owner.user_id,
    )
    listed = rig.service.twin.list_venues(rig.owner, venue_id=document["venue_id"])
    assert summary == next(item for item in listed if item.version == "1.0.0-walk").model_dump(
        mode="json"
    )

    # The walk is the bytes its reference names, and they read back as the batch that was mapped.
    payload = rig.service.store.verify_file_sha256(field["uri"], field["artifact_sha256"])
    assert hashlib.sha256(payload.read_bytes()).hexdigest() == field["artifact_sha256"]
    batch = RealtimeEventBatch.model_validate_json(payload.read_bytes())
    assert batch == mapped.measured_walk
    assert [point.rsrp_dbm for point in measured_points_of(batch)] == list(WALK_RSRP_DBM)


def test_attach_measured_walk_takes_the_mapping_arguments_of_map_walk_csv(
    rig: Rig, tag: str
) -> None:
    """Which column holds what, which node each id of the collector names, how high a reading
    stands and from what instant its timestamps count: all are read as ``map_walk_csv`` reads
    them. A walk left unnamed is named after its stream."""
    document = venue_document(f"mapped-{tag}")
    _stored(rig, document)
    lines = ["time,north_m,east_m,power,probe,cell"]
    for index, (east, power) in enumerate(zip(WALK_X_M, WALK_RSRP_DBM, strict=True)):
        lines.append(f"{3600 + index},{WALK_Y_M:g},{east:g},{power:g},probe-9,cell-1")
    csv = "\n".join(lines) + "\n"
    columns = {
        "x": "east_m",
        "y": "north_m",
        "rsrp_dbm": "power",
        "object_id": "probe",
        "dst_node_id": "cell",
    }
    nodes = {"probe-9": "term_2", "cell-1": "gw_1"}
    origin = "2026-12-29T08:00:00Z"

    attached = _ok(
        rig,
        rig.owner,
        "attach_measured_walk",
        _attaching(
            document,
            field_id=None,
            csv_text=csv,
            stream_id="survey-7",
            column_map=columns,
            node_id_map=nodes,
            default_height_m=1.7,
            time_origin_iso=origin,
            source_note="Walked on Tuesday",
            name="Tuesday's walk",
        ),
    )

    mapped = map_walk_csv(
        csv,
        stream_id="survey-7",
        column_map=columns,
        node_id_map=nodes,
        default_height_m=1.7,
        time_origin_iso=origin,
        source_note="Walked on Tuesday",
    )
    assert attached["field_id"] == "survey-7"
    assert (attached["field"]["field_id"], attached["field"]["name"]) == (
        "survey-7",
        "Tuesday's walk",
    )
    assert attached["binding_map"] == mapped.binding_map.model_dump(mode="json")
    assert attached["binding_map"]["raw_to_node_id"] == nodes
    assert attached["binding_map"]["raw_time_origin_iso"] == "2026-12-29T08:00:00.000000Z"
    assert attached["field"]["source_note"] == mapped.data_origin.note
    assert attached["field"]["source_note"].startswith("Walked on Tuesday;")
    kept = _stored_venue(rig, rig.owner, document["venue_id"], "1.0.0-walk")
    assert [ref.field_id for ref in kept.precomputed_fields] == ["survey-7"]


def test_attach_measured_walk_closes_the_loop_to_calibrate_field(rig: Rig, tag: str) -> None:
    """Before the walk is attached the venue ships none, and a fit asked of it is not found.
    Once it is attached, on the version that ships it, ``calibrate_field`` fits the venue's
    coverage field to every reading of the walk and knows the readings were recorded."""
    document = venue_document(f"calibrated-{tag}")
    _stored(rig, document)
    scene = _scene_in(rig, document, f"calibrated-scene-{tag}")
    field = _ok(
        rig,
        rig.owner,
        "compute_coverage",
        {
            "venue_id": document["venue_id"],
            "grid": {"bounds_m": [0.0, 120.0, 0.0, 120.0], "step_m": 10.0},
            "bundle_id": scene["bundle_id"],
        },
    )
    request = {"venue_id": document["venue_id"], "field_id": field["field_id"]}
    attached = _attach(rig, document)

    unshipped = _refused(
        rig,
        rig.owner,
        "calibrate_field",
        {"request": {**request, "asset_id": "the-walk", "asset_version": "1.0.0"}},
        NOT_FOUND,
        404,
    )
    assert unshipped["details"] == {"asset_id": "the-walk", "venue_id": document["venue_id"]}

    fitted = _ok(
        rig,
        rig.owner,
        "calibrate_field",
        {
            "request": {
                **request,
                "asset_id": attached["field_id"],
                "asset_version": attached["asset_version"],
            }
        },
    )
    assert fitted["sample_count"] == attached["point_count"] == len(WALK_X_M)
    assert (fitted["measurement_kind"], fitted["confidence_level"]) == (
        "recorded",
        "hybrid_calibrated",
    )
    assert fitted["corrected_field_id"] == f"{field['field_id']}-calibrated"


def test_attach_measured_walk_keeps_the_walks_a_version_already_ships(rig: Rig, tag: str) -> None:
    """A second walk is attached to the version that ships the first, and the new version ships
    both, in the order they were attached."""
    document = venue_document(f"twice-{tag}")
    _stored(rig, document)
    first = _attach(rig, document)

    second = _attach(
        rig,
        venue_document(document["venue_id"], version="1.0.0-walk"),
        new_version="1.0.0-walk-2",
        field_id="the-other-walk",
        csv_text=walk_csv(probe="probe-10"),
    )

    kept = _stored_venue(rig, rig.owner, document["venue_id"], "1.0.0-walk-2")
    assert [ref.field_id for ref in kept.precomputed_fields] == ["the-walk", "the-other-walk"]
    assert kept.precomputed_fields[0].model_dump(mode="json") == first["field"]
    assert kept.precomputed_fields[1].model_dump(mode="json") == second["field"]
    assert second["field"]["uri"] != first["field"]["uri"]
    assert _versions(rig, rig.owner, document["venue_id"]) == [
        "1.0.0",
        "1.0.0-walk",
        "1.0.0-walk-2",
    ]


def test_the_same_csv_is_stored_once_under_its_digest_and_is_taken_under_either_name(
    rig: Rig, tag: str
) -> None:
    """The walk's document is kept by the digest of its bytes: the same CSV attached to two
    venues names one document. The CSV is sent as ``csv_text`` or as ``raw_csv``, and not as
    both."""
    first_document = venue_document(f"same-a-{tag}")
    second_document = venue_document(f"same-b-{tag}")
    _stored(rig, first_document)
    _stored(rig, second_document)

    first = _attach(rig, first_document)
    second = _ok(
        rig,
        rig.owner,
        "attach_measured_walk",
        _attaching(second_document, csv_text=None, raw_csv=walk_csv()),
    )
    both = _bad(
        rig,
        rig.owner,
        "attach_measured_walk",
        _attaching(second_document, new_version="1.0.0-again", raw_csv=walk_csv()),
        "raw_csv",
    )

    assert second["field"] == first["field"]
    assert both["reason"] == "ambiguous_argument"
    assert _versions(rig, rig.owner, second_document["venue_id"]) == ["1.0.0", "1.0.0-walk"]


def test_attach_measured_walk_finds_no_venue_that_is_unknown_or_another_users(
    rig: Rig, tag: str
) -> None:
    """Another user's venue is not found, exactly as a version nobody stored is; nothing of the
    answer says whose it is, and no walk is attached for anyone."""
    document = venue_document(f"private-{tag}")
    _stored(rig, document)
    venue_id = document["venue_id"]

    theirs = _refused(rig, rig.other, "attach_measured_walk", _attaching(document), NOT_FOUND, 404)
    nowhere = _refused(
        rig,
        rig.other,
        "attach_measured_walk",
        _attaching({**document, "venue_id": f"nowhere-{tag}"}),
        NOT_FOUND,
        404,
    )
    never = _refused(
        rig,
        rig.owner,
        "attach_measured_walk",
        _attaching(document, version="9.9.9", new_version="9.9.9-walk"),
        NOT_FOUND,
        404,
    )

    assert theirs["details"] == {"venue_id": venue_id, "version": "1.0.0"}
    assert nowhere["details"] == {"venue_id": f"nowhere-{tag}", "version": "1.0.0"}
    assert never["details"] == {"venue_id": venue_id, "version": "9.9.9"}
    assert theirs["hint"] == nowhere["hint"] == never["hint"]
    for envelope in (theirs, nowhere, never):
        text = json.dumps(envelope)
        assert rig.owner.user_id not in text
        assert rig.owner.username not in text
    assert _versions(rig, rig.owner, venue_id) == ["1.0.0"]
    assert _versions(rig, rig.other, venue_id) == []


def test_attach_measured_walk_leaves_a_venue_of_the_platform_to_an_administrator(
    rig: Rig, tag: str
) -> None:
    """A venue the platform ships may be read by anybody and added to by an Administrator alone:
    another user is refused with 403, and nothing is attached. The Administrator's new version
    ships what the venue shipped and the walk beside it."""
    shipped = _stored_venue(rig, rig.owner, "lab-studio", _newest(rig, "lab-studio"))
    attaching = {
        "venue_id": "lab-studio",
        "version": shipped.version,
        "new_version": f"walk-{tag}",
        "csv_text": walk_csv(),
        "field_id": f"walk-{tag}",
    }

    refused = _refused(rig, rig.owner, "attach_measured_walk", attaching, FORBIDDEN, 403)
    attached = _ok(rig, rig.admin, "attach_measured_walk", attaching)

    assert refused["details"] == {"venue_id": "lab-studio", "reason": "platform_venue"}
    kept = _stored_venue(rig, rig.admin, "lab-studio", f"walk-{tag}")
    assert [ref.field_id for ref in kept.precomputed_fields] == [
        *[ref.field_id for ref in shipped.precomputed_fields],
        f"walk-{tag}",
    ]
    assert (kept.obstacles, kept.site_boundary) == (shipped.obstacles, shipped.site_boundary)
    assert attached["venue"]["owner_user_id"] is None
    assert attached["point_count"] == len(WALK_X_M)


def _newest(rig: Rig, venue_id: str) -> str:
    """The last version of a venue the owner may see, by name."""
    return _versions(rig, rig.owner, venue_id)[-1]


def test_attach_measured_walk_leaves_the_live_site_of_a_venue_as_it_was(rig: Rig, tag: str) -> None:
    """A venue whose ``Live Site`` locks its hall gets a new version that locks the same hall, in
    the same place and of the same material, and says the same of its site."""
    document = venue_document(f"locked-{tag}", locked=True)
    _stored(rig, document)

    attached = _attach(rig, document)

    before = TwinVenue.model_validate(document)
    kept = _stored_venue(rig, rig.owner, document["venue_id"], attached["asset_version"])
    assert kept.site_boundary == before.site_boundary
    assert kept.obstacles == before.obstacles
    assert kept.bounds_m == before.bounds_m
    assert [ref.field_id for ref in kept.precomputed_fields] == ["the-walk"]
    assert attached["venue"]["sha256"] != sha256_canonical(before)


def test_attach_measured_walk_passes_on_the_refusal_of_a_change_to_a_live_site(
    rig: Rig, tag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway's refusal of a version that would change what the ``Live Site`` locks reaches
    the caller as it was raised, and the version is not stored. The tool changes nothing of a
    venue but its version and its fields, so the change is made on the way to the gateway: the
    venue the gateway is handed has its locked hall moved."""
    document = venue_document(f"tampered-{tag}", locked=True)
    _stored(rig, document)
    gateway = rig.service.twin
    save_venue = gateway.save_venue

    def moved(actor: UserRecord, venue: TwinVenue) -> Any:
        hall = venue.obstacles[0]
        elsewhere = hall.model_copy(update={"position_m": (60.0, 70.0, 6.0)})
        return save_venue(actor, venue.model_copy(update={"obstacles": (elsewhere,)}))

    monkeypatch.setattr(gateway, "save_venue", moved)

    refused = _refused(rig, rig.owner, "attach_measured_walk", _attaching(document), LIVE_SITE, 403)

    assert refused["details"]["reason"] == "live_site_changed"
    assert refused["details"]["venue_id"] == document["venue_id"]
    assert any(
        "hall" in found and "position_m" in found for found in refused["details"]["violations"]
    )
    assert _versions(rig, rig.owner, document["venue_id"]) == ["1.0.0"]


def test_attach_measured_walk_refuses_a_venue_it_cannot_write_out_before_anything_is_stored(
    rig: Rig, tag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A venue holding a string that cannot be written as UTF-8 can be neither stored again nor
    answered. It is refused where it is read, and nothing is attached: no version and no walk."""
    document = venue_document(f"unwritten-{tag}")
    _stored(rig, document)
    gateway = rig.service.twin
    get_venue = gateway.get_venue
    before = _walks_in(rig)

    def unreadable(actor: UserRecord, venue_id: str, version: str) -> Any:
        found = get_venue(actor, venue_id, version)
        venue = found.venue.model_copy(update={"description": LONE})
        return found.model_copy(update={"venue": venue})

    monkeypatch.setattr(gateway, "get_venue", unreadable)

    details = _bad(rig, rig.owner, "attach_measured_walk", _attaching(document), "venue_id")

    assert details["reason"] == "not_utf8"
    assert _versions(rig, rig.owner, document["venue_id"]) == ["1.0.0"]
    assert _walks_in(rig) == before


def _attach(rig: Rig, document: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    """Attach ``walk_csv()`` to a new version of the venue ``document`` names, as its owner."""
    return _ok(rig, rig.owner, "attach_measured_walk", _attaching(document, **overrides))


@pytest.mark.parametrize(
    ("overrides", "argument", "reason"),
    [
        pytest.param({"venue_id": ""}, "venue_id", "empty", id="venue-id-empty"),
        pytest.param({"venue_id": None}, "venue_id", "missing_argument", id="venue-id-missing"),
        pytest.param({"venue_id": 7}, "venue_id", "wrong_type", id="venue-id-not-text"),
        pytest.param({"version": None}, "version", "missing_argument", id="version-missing"),
        pytest.param({"new_version": ""}, "new_version", "empty", id="new-version-empty"),
        pytest.param({"new_version": "1.0.0"}, "new_version", "same_version", id="same-version"),
        pytest.param({"field_id": ""}, "field_id", "empty", id="field-id-empty"),
        pytest.param({"csv_text": None}, "csv_text", "missing_argument", id="csv-missing"),
        pytest.param({"csv_text": 5}, "csv_text", "wrong_type", id="csv-not-text"),
        pytest.param({"origin_lon_lat": [200.0, 0.0]}, "origin_lon_lat", "out_of_range", id="lon"),
        pytest.param({"origin_lon_lat": [0.0, True]}, "origin_lon_lat", "wrong_type", id="lat"),
        pytest.param({"default_height_m": "1.5"}, "default_height_m", "wrong_type", id="height"),
        pytest.param(
            {"csv_text": "time,x,y,sinr_db\n0,1,2,5\n"},
            "csv_text",
            "no_reading_to_fit",
            id="nothing-to-fit",
        ),
    ],
)
def test_attach_measured_walk_refuses_an_argument_that_makes_no_sense(
    rig: Rig, tag: str, overrides: dict[str, Any], argument: str, reason: str
) -> None:
    """Each is refused as the fault of its argument before anything is mapped or stored, and the
    venue keeps the one version it had. A CSV with no reading of a reference-signal power has
    nothing ``calibrate_field`` can fit, so it is not attached at all."""
    document = venue_document(f"refused-{tag}")
    _stored(rig, document)

    details = _bad(
        rig, rig.owner, "attach_measured_walk", _attaching(document, **overrides), argument
    )

    assert details["reason"] == reason
    assert _versions(rig, rig.owner, document["venue_id"]) == ["1.0.0"]


def test_attach_measured_walk_passes_on_what_the_mapper_refuses(
    rig: Rig, offline: tuple[McpServer, UserRecord], tag: str
) -> None:
    """A CSV the mapper refuses is refused as the mapper refuses it, with its own reason. A path
    sent where the CSV belongs is read as text: it is never opened, and it names no column of
    timestamps."""
    document = venue_document(f"unmapped-{tag}")
    _stored(rig, document)
    walks = _walks_in(rig)

    refused = _refused(
        rig,
        rig.owner,
        "attach_measured_walk",
        _attaching(document, csv_text="/etc/passwd"),
        NOT_VALID,
        400,
    )

    assert refused["details"] == {"reason": "empty_csv"}
    untimed = _refused(
        rig,
        rig.owner,
        "attach_measured_walk",
        _attaching(document, csv_text="x,y,rsrp_dbm\n1,2,-70\n", new_version="1.0.0-untimed"),
        NOT_VALID,
        400,
    )
    assert untimed["details"] == {"reason": "missing_column", "missing": ["timestamp"]}
    assert _walks_in(rig) == walks
    assert _versions(rig, rig.owner, document["venue_id"]) == ["1.0.0"]


def test_attach_measured_walk_refuses_a_walk_named_like_one_the_venue_ships(
    rig: Rig, tag: str
) -> None:
    """Two fields of one venue never share an id: a walk attached under the id of one the version
    already ships is refused, and no version is stored."""
    document = venue_document(f"twice-named-{tag}")
    _stored(rig, document)
    _attach(rig, document)

    details = _bad(
        rig,
        rig.owner,
        "attach_measured_walk",
        _attaching(
            venue_document(document["venue_id"], version="1.0.0-walk"),
            new_version="1.0.0-walk-2",
        ),
        "field_id",
    )

    assert details["reason"] == "duplicate_field_id"
    assert _versions(rig, rig.owner, document["venue_id"]) == ["1.0.0", "1.0.0-walk"]


def test_attach_measured_walk_passes_on_a_version_that_is_already_stored(
    rig: Rig, tag: str
) -> None:
    """A version already stored is never replaced: attaching a walk under its name is refused by
    the store as any other version would be, and the stored version is as it was."""
    document = venue_document(f"taken-{tag}")
    _stored(rig, document)
    _stored(rig, venue_document(document["venue_id"], version="2.0.0"))

    _refused(
        rig,
        rig.owner,
        "attach_measured_walk",
        _attaching(document, new_version="2.0.0"),
        CONFLICT,
        409,
    )

    assert _versions(rig, rig.owner, document["venue_id"]) == ["1.0.0", "2.0.0"]
    kept = _stored_venue(rig, rig.owner, document["venue_id"], "2.0.0")
    assert kept.precomputed_fields == ()


# ---------------------------------------------------------------------------
# Snapshots, the Live Site and vocabularies: through the real gateway
# ---------------------------------------------------------------------------


class Campus(NamedTuple):
    """Two venues of the owner, a scene in each and a session on each: one venue has no ``Live
    Site``, the other locks the scene's first station."""

    plain: dict[str, Any]
    locked: dict[str, Any]
    locked_scene: dict[str, Any]
    session: str
    locked_session: str


@pytest.fixture(scope="module")
def campus(rig: Rig) -> Campus:
    """Stored as an agent stores them, through the scene tools of M2 and M3."""
    plain = venue_document("snapshots-plain")
    _stored(rig, plain)
    scene = _scene_in(rig, plain, "snapshots-plain-scene")
    session = _session_on(rig, rig.owner, scene)

    # A venue that locks a node must name the factory default of its site, or no scene is taken
    # for it at all. The digest is that of the site as the assembled scene has it.
    boundary: dict[str, Any] = {
        "has_live_site": True,
        "locked_node_ids": ["gw_0"],
        "locked_obstacle_ids": [],
        "boundary_statement": "the station is read only",
        "factory_default_snapshot_sha256": None,
    }
    declared = {**venue_document("snapshots-locked"), "site_boundary": boundary}
    assembled = _ok(
        rig,
        rig.owner,
        "assemble_scene",
        {"venue": declared, "bundle_id": "snapshots-locked-scene", "name": "The locked site"},
    )
    state = live_site_state(
        TwinVenue.model_validate(declared), TwinSceneBundle.model_validate(assembled)
    )
    assert set(state["base_stations"]) == {"gw_0"}
    locked = {
        **declared,
        "site_boundary": {**boundary, "factory_default_snapshot_sha256": sha256_canonical(state)},
    }
    _stored(rig, locked)
    locked_scene = _scene_in(rig, locked, "snapshots-locked-scene")
    return Campus(plain, locked, locked_scene, session, _session_on(rig, rig.owner, locked_scene))


def _snapshots_of(rig: Rig, session_id: str) -> list[str]:
    """The names of the snapshots of a session, as its owner's gateway lists them."""
    kept = rig.service.twin.list_snapshots(rig.owner, session_id)
    return [item.snapshot.name for item in kept.snapshots]


def _saved(rig: Rig, session_id: str, name: str, **overrides: Any) -> dict[str, Any]:
    """A snapshot of ``session_id`` saved by its owner through the tool."""
    arguments: dict[str, Any] = {
        "action": "save",
        "session_id": session_id,
        "name": name,
        "sim_time_s": 2.0,
        "state": {"view": "map", "zoom": 3},
    }
    return _ok(rig, rig.owner, "manage_snapshot", {**arguments, **overrides})


def test_manage_snapshot_saves_lists_reads_and_deletes_the_snapshots_of_a_session(
    rig: Rig, campus: Campus
) -> None:
    """A snapshot is saved at a moment of virtual time with the state it was given, listed with
    its session's snapshots in virtual-time order, read back whole and deleted; once deleted it
    is not found, exactly as one nobody saved."""
    session_id = _session_on(rig, rig.owner, campus.locked_scene)
    empty = _ok(rig, rig.owner, "manage_snapshot", {"action": "list", "session_id": session_id})
    assert empty == {"snapshots": []}

    later = _saved(rig, session_id, "at the storm", sim_time_s=4.0)
    earlier = _saved(
        rig, session_id, "at the start", sim_time_s=1.0, state={"view": "plan", "zoom": 1}
    )

    for saved in (later, earlier):
        assert set(saved) == {"snapshot", "created_at"}
        snapshot = saved["snapshot"]
        assert set(snapshot) == set(TwinSnapshot.model_fields)
        assert snapshot["session_id"] == session_id
        assert snapshot["snapshot_id"].startswith("snap-")
    assert (later["snapshot"]["name"], later["snapshot"]["sim_time_s"]) == ("at the storm", 4.0)
    assert later["snapshot"]["state"] == {"view": "map", "zoom": 3}
    assert (earlier["snapshot"]["run_id"], earlier["snapshot"]["state"]) == (
        None,
        {"view": "plan", "zoom": 1},
    )
    assert later["created_at"] <= earlier["created_at"]

    listed = _ok(rig, rig.owner, "manage_snapshot", {"action": "list", "session_id": session_id})
    assert [item["snapshot"]["name"] for item in listed["snapshots"]] == [
        "at the start",
        "at the storm",
    ]
    assert listed["snapshots"][1] == later
    kept = rig.service.twin.get_snapshot(rig.owner, later["snapshot"]["snapshot_id"])
    assert kept.snapshot.model_dump(mode="json") == later["snapshot"]

    read = _ok(
        rig,
        rig.owner,
        "manage_snapshot",
        {"action": "get", "snapshot_id": earlier["snapshot"]["snapshot_id"]},
    )
    assert read == earlier

    deleted = _ok(
        rig,
        rig.owner,
        "manage_snapshot",
        {"action": "delete", "snapshot_id": earlier["snapshot"]["snapshot_id"]},
    )
    assert deleted == {"snapshot_id": earlier["snapshot"]["snapshot_id"], "deleted": True}

    _refused(
        rig,
        rig.owner,
        "manage_snapshot",
        {"action": "get", "snapshot_id": earlier["snapshot"]["snapshot_id"]},
        NOT_FOUND,
        404,
    )
    assert _snapshots_of(rig, session_id) == ["at the storm"]


def test_manage_snapshot_names_the_run_that_was_playing(rig: Rig, campus: Campus) -> None:
    """A snapshot may name the run whose results were on screen. The session's run is made by the
    reference engine, and the snapshot that names it is stored with that name."""
    session_id = _session_on(rig, rig.owner, campus.locked_scene)
    job = rig.service.twin.run_session(rig.owner, session_id)
    deadline = time.monotonic() + 240.0
    settled = rig.service.get_job(job.job_id)
    while settled.status not in ENDED:
        assert time.monotonic() < deadline, f"job {job.job_id} did not end within 240 s"
        time.sleep(0.05)
        settled = rig.service.get_job(job.job_id)
    assert settled.status is JobStatus.SUCCEEDED, settled

    saved = _saved(
        rig,
        session_id,
        "at the end",
        sim_time_s=10.0,
        run_id=settled.target_ref_id,
        state={},
    )

    assert saved["snapshot"]["run_id"] == settled.target_ref_id
    assert saved["snapshot"]["state"] == {}


def test_manage_snapshot_names_no_run_the_store_does_not_hold(
    rig: Rig, campus: Campus, tag: str
) -> None:
    """A snapshot naming a run nobody stored is refused by the store, and nothing is saved."""
    session_id = _session_on(rig, rig.owner, campus.locked_scene)
    ghost = f"run-{tag}"

    refused = _refused(
        rig,
        rig.owner,
        "manage_snapshot",
        {"action": "save", "session_id": session_id, "name": "ghost", "run_id": ghost},
        NOT_FOUND,
        404,
    )

    assert refused["details"] == {"run_id": ghost}
    assert _snapshots_of(rig, session_id) == []


def test_manage_snapshot_finds_nothing_of_another_users_session(rig: Rig, campus: Campus) -> None:
    """A session of another user is not found, and so nothing of it is: not its listing, not a
    snapshot in it, not one saved into it and not one deleted from it. An Administrator may do
    each of these in anybody's session."""
    saved = _saved(rig, campus.locked_session, "theirs")
    snapshot_id = saved["snapshot"]["snapshot_id"]
    session_id = campus.locked_session
    other = rig.other

    listing = _refused(
        rig, other, "manage_snapshot", {"action": "list", "session_id": session_id}, NOT_FOUND, 404
    )
    saving = _refused(
        rig,
        other,
        "manage_snapshot",
        {"action": "save", "session_id": session_id, "name": "an intruder's"},
        NOT_FOUND,
        404,
    )
    reading = _refused(
        rig, other, "manage_snapshot", {"action": "get", "snapshot_id": snapshot_id}, NOT_FOUND, 404
    )
    deleting = _refused(
        rig,
        other,
        "manage_snapshot",
        {"action": "delete", "snapshot_id": snapshot_id},
        NOT_FOUND,
        404,
    )

    assert listing["details"] == {"session_id": session_id}
    assert reading["details"] == deleting["details"] == {"snapshot_id": snapshot_id}
    assert len({listing["hint"], saving["hint"], reading["hint"], deleting["hint"]}) == 1
    for envelope in (listing, saving, reading, deleting):
        text = json.dumps(envelope)
        assert rig.owner.user_id not in text
        assert rig.owner.username not in text
    assert _snapshots_of(rig, session_id) == ["theirs"]
    assert (
        _ok(rig, rig.admin, "manage_snapshot", {"action": "get", "snapshot_id": snapshot_id})
        == saved
    )
    _ok(rig, rig.admin, "manage_snapshot", {"action": "delete", "snapshot_id": snapshot_id})
    assert _snapshots_of(rig, session_id) == []


@pytest.mark.parametrize(
    ("arguments", "argument", "reason"),
    [
        pytest.param(
            {"action": "list"}, "session_id", "missing_argument", id="list-without-a-session"
        ),
        pytest.param(
            {"action": "save"}, "session_id", "missing_argument", id="save-without-a-session"
        ),
        pytest.param(
            {"action": "save", "session_id": "s"}, "name", "missing_argument", id="unnamed"
        ),
        pytest.param(
            {"action": "save", "session_id": "s", "name": "x", "sim_time_s": -1.0},
            "sim_time_s",
            "out_of_range",
            id="before-the-start",
        ),
        pytest.param(
            {"action": "save", "session_id": "s", "name": "x", "sim_time_s": True},
            "sim_time_s",
            "wrong_type",
            id="time-as-a-boolean",
        ),
        pytest.param(
            {"action": "save", "session_id": "s", "name": "x", "state": [1, 2]},
            "state",
            "wrong_type",
            id="state-as-an-array",
        ),
        pytest.param(
            {"action": "save", "session_id": "s", "name": "x", "run_id": 5},
            "run_id",
            "wrong_type",
            id="run-as-a-number",
        ),
        pytest.param({"action": "get"}, "snapshot_id", "missing_argument", id="get-without-one"),
        pytest.param(
            {"action": "delete"}, "snapshot_id", "missing_argument", id="delete-without-one"
        ),
        pytest.param({"action": "get", "snapshot_id": ""}, "snapshot_id", "empty", id="no-id"),
        pytest.param({"action": "list", "session_id": " "}, "session_id", "empty", id="blank"),
    ],
)
def test_manage_snapshot_refuses_an_argument_that_makes_no_sense(
    offline: tuple[McpServer, UserRecord],
    arguments: dict[str, Any],
    argument: str,
    reason: str,
) -> None:
    """Each is refused as the fault of its argument, before the gateway is read."""
    details = _not_read(offline, "manage_snapshot", arguments)

    assert details["reason"] == reason


def test_restore_site_says_whether_the_live_site_is_as_its_factory_default_has_it(
    rig: Rig, campus: Campus
) -> None:
    """The site's state is compared with the digest the venue names as its factory default. A
    session opened on a scene the gateway accepted leaves it exactly there."""
    restored = _ok(rig, rig.owner, "restore_site", {"session_id": campus.locked_session})

    assert set(restored) == set(TwinRestoreSiteResponse.model_fields)
    venue = _stored_venue(rig, rig.owner, "snapshots-locked", campus.locked["version"])
    scene = rig.service.twin_store.get_session(
        campus.locked_session, requester_user_id=rig.owner.user_id, is_admin=False
    ).scene
    assert restored == {
        "session_id": campus.locked_session,
        "restored_node_ids": ["gw_0"],
        "factory_default_snapshot_sha256": venue.site_boundary.factory_default_snapshot_sha256,
        "live_site_snapshot_sha256": sha256_canonical(live_site_state(venue, scene)),
        "at_factory_default": True,
        "changed": False,
    }
    assert restored["live_site_snapshot_sha256"] == restored["factory_default_snapshot_sha256"]


def test_restore_site_reports_a_locked_station_that_was_moved(rig: Rig, campus: Campus) -> None:
    """A session whose scene had its locked station moved by some other hand no longer shows the
    site as its factory default has it. The venue is the owner's own, for which the platform
    ships no scene to set the station right from, so nothing is put back and the answer says
    so."""
    session_id = _session_on(rig, rig.owner, campus.locked_scene)
    record = rig.service.twin_store.get_session(
        session_id, requester_user_id=rig.owner.user_id, is_admin=False
    )
    scenario = record.scene.scenario.model_dump(mode="json")
    where = scenario["nodes"]["gw_0"]["position_m"]
    scenario["nodes"]["gw_0"]["position_m"] = [where[0] + 1.0, *where[1:]]
    tampered = TwinSceneBundle.model_validate(
        {**record.scene.model_dump(mode="json"), "scenario": scenario}
    )
    rig.service.twin_store.update_session(
        session_id, scene=tampered, requester_user_id=rig.owner.user_id, is_admin=False
    )

    restored = _ok(rig, rig.owner, "restore_site", {"session_id": session_id})

    assert (restored["at_factory_default"], restored["changed"]) == (False, False)
    assert restored["live_site_snapshot_sha256"] != restored["factory_default_snapshot_sha256"]
    assert (
        rig.service.twin_store.get_session(
            session_id, requester_user_id=rig.owner.user_id, is_admin=False
        ).scene
        == tampered
    )


def test_restore_site_refuses_a_session_whose_venue_has_no_live_site(
    rig: Rig, campus: Campus
) -> None:
    """There is nothing to put back in a venue without a ``Live Site``: the gateway's refusal
    reaches the caller as it was raised."""
    refused = _refused(
        rig, rig.owner, "restore_site", {"session_id": campus.session}, NOT_SEMANTIC, 422
    )

    assert refused["details"] == {"venue_id": campus.plain["venue_id"], "reason": "no_live_site"}


def test_restore_site_finds_no_session_of_another_user(rig: Rig, campus: Campus, tag: str) -> None:
    """Another user's session is not found, exactly as one nobody opened; nothing of the answer
    says whose it is. An Administrator may restore the site of anybody's session."""
    theirs = _refused(
        rig, rig.other, "restore_site", {"session_id": campus.locked_session}, NOT_FOUND, 404
    )
    nowhere = _refused(
        rig, rig.other, "restore_site", {"session_id": f"nowhere-{tag}"}, NOT_FOUND, 404
    )

    assert theirs["details"] == {"session_id": campus.locked_session}
    assert theirs["hint"] == nowhere["hint"]
    text = json.dumps(theirs)
    assert rig.owner.user_id not in text
    assert rig.owner.username not in text
    assert (
        _ok(rig, rig.admin, "restore_site", {"session_id": campus.locked_session})[
            "at_factory_default"
        ]
        is True
    )


def test_restore_site_refuses_a_session_that_is_not_text(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The session is the one argument, and a call cannot do without it."""
    assert _not_read(offline, "restore_site", {})["reason"] == "missing_argument"
    assert _not_read(offline, "restore_site", {"session_id": " "})["reason"] == "empty"


def _vocabulary(rig: Rig, tag: str) -> dict[str, Any]:
    """A vocabulary the owner saves through the tool."""
    return _ok(
        rig, rig.owner, "manage_terminology", {"action": "save", "profile": profile_document(tag)}
    )


def test_manage_terminology_lists_saves_and_reads_a_vocabulary(rig: Rig, tag: str) -> None:
    """What the platform ships is listed for everybody. A vocabulary the caller saves is stored
    as theirs, under the digest of its content, and is read back whole: its terms under the one
    key each is kept by. Saving it again changes nothing."""
    shipped = _ok(rig, rig.other, "manage_terminology", {"action": "list"})

    assert set(shipped) == {"profiles"}
    assert shipped == {
        "profiles": [
            item.model_dump(mode="json") for item in rig.service.twin.list_terminology(rig.other)
        ]
    }
    assert shipped["profiles"]

    saved = _vocabulary(rig, f"surveyors-{tag}")
    document = profile_document(f"surveyors-{tag}")

    assert set(saved) == set(TerminologyProfileResponse.model_fields)
    assert (saved["owner_user_id"], saved["sha256"]) == (
        rig.owner.user_id,
        sha256_canonical(TerminologyProfile.model_validate(document)),
    )
    assert saved["profile"]["name"] == document["name"]
    assert saved["profile"]["aliases"] == {
        "terminal node": ["handset"],
        "serving base station": ["mast"],
        "user": ["operator"],
    }
    read = _ok(
        rig,
        rig.owner,
        "manage_terminology",
        {"action": "get", "profile_id": f"surveyors-{tag}", "version": "1.0.0"},
    )
    assert read == saved
    assert _vocabulary(rig, f"surveyors-{tag}") == saved
    listed = _ok(rig, rig.owner, "manage_terminology", {"action": "list"})
    assert saved in listed["profiles"]
    kept = [item["profile"]["profile_id"] for item in listed["profiles"]]
    # Run over again on one store, the owner keeps the vocabularies of the earlier runs.
    assert kept.count(f"surveyors-{tag}") == 1
    assert set(kept) >= {item["profile"]["profile_id"] for item in shipped["profiles"]}


def test_manage_terminology_keeps_a_users_vocabulary_from_another_user(rig: Rig, tag: str) -> None:
    """A vocabulary of another user is not found, and is not in anybody else's listing. An
    Administrator reads it, and a vocabulary an Administrator saves belongs to the platform, so
    everybody reads it."""
    saved = _vocabulary(rig, f"private-{tag}")
    asked = {"action": "get", "profile_id": f"private-{tag}", "version": "1.0.0"}

    refused = _refused(rig, rig.other, "manage_terminology", asked, NOT_FOUND, 404)

    assert refused["details"] == {"profile_id": f"private-{tag}", "version": "1.0.0"}
    assert f"private-{tag}" not in {
        item["profile"]["profile_id"]
        for item in _ok(rig, rig.other, "manage_terminology", {"action": "list"})["profiles"]
    }
    text = json.dumps(refused)
    assert rig.owner.user_id not in text
    assert rig.owner.username not in text
    assert _ok(rig, rig.admin, "manage_terminology", asked) == saved

    public = _ok(
        rig,
        rig.admin,
        "manage_terminology",
        {"action": "save", "profile": profile_document(f"public-{tag}")},
    )
    assert public["owner_user_id"] is None
    assert (
        _ok(rig, rig.other, "manage_terminology", asked | {"profile_id": f"public-{tag}"}) == public
    )


@pytest.mark.parametrize(
    ("arguments", "argument", "reason"),
    [
        pytest.param({"action": "save"}, "profile", "missing_argument", id="nothing-to-save"),
        pytest.param({"action": "save", "profile": 7}, "profile", "wrong_type", id="not-an-object"),
        pytest.param(
            {"action": "save", "profile": {"profile_id": "x"}}, "profile", "malformed", id="half"
        ),
        pytest.param(
            {
                "action": "save",
                "profile": {**profile_document("x"), "aliases": {"Terminal Node": ["a user"]}},
            },
            "profile",
            "malformed",
            id="a-terminal-called-a-user",
        ),
        pytest.param({"action": "get"}, "profile_id", "missing_argument", id="no-id"),
        pytest.param(
            {"action": "get", "profile_id": "x"}, "version", "missing_argument", id="no-version"
        ),
        pytest.param({"action": "get", "profile_id": ""}, "profile_id", "empty", id="blank-id"),
    ],
)
def test_manage_terminology_refuses_an_argument_that_makes_no_sense(
    offline: tuple[McpServer, UserRecord],
    arguments: dict[str, Any],
    argument: str,
    reason: str,
) -> None:
    """Each is refused as the fault of its argument, before the gateway is read. What the
    contract refuses names each field that is wrong and why."""
    details = _not_read(offline, "manage_terminology", arguments)

    assert details["reason"] == reason
    if reason == "malformed":
        assert details["errors"]
        assert all(set(error) == {"field", "message", "type"} for error in details["errors"])


# ---------------------------------------------------------------------------
# upload_gltf: an appearance model as Base64 text, and what the store holds under a digest
# ---------------------------------------------------------------------------

#: The most one appearance model may hold, as the tool reads it.
MAX_UPLOAD = 8 * MIB


def _models_in(rig: Rig) -> list[str]:
    """Every appearance model the store keeps, by its address in the glTF category."""
    folder = rig.service.store.root / OBJECTS_DIRNAME / GLTF_CATEGORY
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*") if path.is_file())


def _upload(offline: tuple[McpServer, UserRecord], data: bytes, filename: str) -> dict[str, Any]:
    return _compute(
        offline,
        "upload_gltf",
        {"action": "upload", "data_base64": encoded(data), "filename": filename},
    )


def test_upload_gltf_stores_a_glb_sent_as_base64_under_the_digest_of_its_bytes(rig: Rig) -> None:
    """The model is the bytes the Base64 text holds, stored as the gateway stores a model sent
    over HTTP: under the digest of those bytes. The answer names where, and how large; it holds
    none of the model itself."""
    model = glb(binary=b"\x00\x01\x02\x03")
    digest = hashlib.sha256(model).hexdigest()
    before = _models_in(rig)

    uploaded = _ok(
        rig,
        rig.owner,
        "upload_gltf",
        {"action": "upload", "data_base64": encoded(model), "filename": "robot-dog.glb"},
    )

    assert uploaded == {
        "uri": f"objects/{GLTF_CATEGORY}/{digest[:2]}/{digest}.glb",
        "sha256": digest,
        "size_bytes": len(model),
    }
    # The store keeps a model once under its digest, whatever ran before on it.
    assert set(_models_in(rig)) == set(before) | {f"{digest[:2]}/{digest}.glb"}
    assert rig.service.twin.get_gltf(digest) == model
    assert uploaded == rig.service.twin.put_gltf(model, "robot-dog.glb")
    assert encoded(model) not in json.dumps(uploaded)


def test_upload_gltf_stores_a_gltf_document_and_the_same_bytes_once(rig: Rig) -> None:
    """A ``.gltf`` is the JSON document on its own. Storing the same bytes again, under another
    name or with its suffix in other letters, returns the address they already have."""
    document = GLTF_2
    digest = hashlib.sha256(document).hexdigest()
    before = _models_in(rig)
    arguments = {"action": "upload", "data_base64": encoded(document)}

    first = _ok(rig, rig.owner, "upload_gltf", {**arguments, "filename": "hall.gltf"})
    again = _ok(rig, rig.other, "upload_gltf", {**arguments, "filename": "HALL.GLTF"})

    assert (
        first
        == again
        == {
            "uri": f"objects/{GLTF_CATEGORY}/{digest[:2]}/{digest}.gltf",
            "sha256": digest,
            "size_bytes": len(document),
        }
    )
    assert set(_models_in(rig)) == set(before) | {f"{digest[:2]}/{digest}.gltf"}


def test_upload_gltf_takes_a_model_up_to_eight_mebibytes_and_no_more(rig: Rig) -> None:
    """A model of exactly eight mebibytes is stored. One byte more is refused before its text is
    decoded, and so is a text longer than any model of the limit can be written in; nothing of
    either reaches the store."""
    before = _models_in(rig)
    # A GLB with a BIN chunk carries that chunk's 8-byte header besides its bytes.
    filled = glb(binary=b"\x00" * (MAX_UPLOAD - len(glb()) - 8))
    assert len(filled) == MAX_UPLOAD

    at_the_limit = _ok(
        rig,
        rig.owner,
        "upload_gltf",
        {"action": "upload", "data_base64": encoded(filled), "filename": "filled.glb"},
    )
    assert (at_the_limit["size_bytes"], at_the_limit["sha256"]) == (
        MAX_UPLOAD,
        hashlib.sha256(filled).hexdigest(),
    )
    larger = _bad(
        rig,
        rig.owner,
        "upload_gltf",
        {
            "action": "upload",
            "data_base64": encoded(b"\x00" * (MAX_UPLOAD + 1)),
            "filename": "larger.glb",
        },
        "data_base64",
    )
    longest = 4 * ((MAX_UPLOAD + 2) // 3)
    unwritten = _bad(
        rig,
        rig.owner,
        "upload_gltf",
        {"action": "upload", "data_base64": "A" * (longest + 4), "filename": "unwritten.glb"},
        "data_base64",
    )

    assert (larger["reason"], larger["limit"]) == ("too_large", MAX_UPLOAD)
    assert (unwritten["reason"], unwritten["limit"]) == ("too_large", MAX_UPLOAD)
    stored = f"{at_the_limit['sha256'][:2]}/{at_the_limit['sha256']}.glb"
    assert set(_models_in(rig)) == set(before) | {stored}


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("not Base64 at all!", id="words"),
        pytest.param(encoded(GLTF_2)[:-1], id="padding-lost"),
        pytest.param(encoded(GLTF_2) + "\n", id="a-line-end"),
        pytest.param(encoded(GLTF_2)[:10] + " " + encoded(GLTF_2)[10:], id="a-space-within"),
        pytest.param("data:model/gltf+json;base64," + encoded(GLTF_2), id="a-data-uri"),
        pytest.param("中文", id="not-ascii"),
    ],
)
def test_upload_gltf_refuses_text_that_is_not_base64(
    offline: tuple[McpServer, UserRecord], text: str
) -> None:
    """Only the standard alphabet, with its padding, is read: nothing else is decoded, so nothing
    else is stored."""
    details = _not_read(
        offline, "upload_gltf", {"action": "upload", "data_base64": text, "filename": "a.glb"}
    )

    assert details == {"argument": "data_base64", "reason": "not_base64"}


@pytest.mark.parametrize(
    ("filename", "reason"),
    [
        pytest.param("../../etc/passwd", "unsafe_filename", id="parent-directory"),
        pytest.param("..\\..\\etc\\passwd", "unsafe_filename", id="parent-by-backslash"),
        pytest.param("models/robot-dog.glb", "unsafe_filename", id="a-folder"),
        pytest.param("/tmp/robot-dog.glb", "unsafe_filename", id="an-absolute-path"),
        pytest.param("models\\robot-dog.glb", "unsafe_filename", id="a-folder-by-backslash"),
        pytest.param("robot-dog.glb\n", "unsafe_filename", id="a-control-character"),
        pytest.param("robot-dog.exe", "unsupported_filename", id="not-gltf"),
        pytest.param("robot-dog", "unsupported_filename", id="no-suffix"),
        pytest.param("", "empty", id="empty"),
    ],
)
def test_upload_gltf_refuses_a_name_that_is_not_a_plain_gltf_name(
    offline: tuple[McpServer, UserRecord], filename: str, reason: str
) -> None:
    """A name that climbs out of a folder, that names a folder, or that is not a glTF file is
    refused before the model is decoded."""
    details = _not_read(
        offline,
        "upload_gltf",
        {"action": "upload", "data_base64": encoded(glb()), "filename": filename},
    )

    assert details == {"argument": "filename", "reason": reason}


def test_upload_gltf_passes_on_what_the_store_refuses(rig: Rig) -> None:
    """A web page or a script sent as a ``.gltf``, and a container whose header is whole but
    that holds no glTF document, are refused by the store as they are over HTTP: with its own
    reason, and nothing of what was sent is repeated. Nothing is stored."""
    before = _models_in(rig)

    page = _refused(
        rig,
        rig.owner,
        "upload_gltf",
        {
            "action": "upload",
            "data_base64": encoded(b"<html><script>alert(1)</script></html>"),
            "filename": "trap.gltf",
        },
        NOT_VALID,
        400,
    )
    empty = _refused(
        rig,
        rig.owner,
        "upload_gltf",
        {
            "action": "upload",
            "data_base64": encoded(b"glTF" + struct.pack("<II", 2, 12)),
            "filename": "empty.glb",
        },
        NOT_VALID,
        400,
    )

    assert page["details"] == {"reason": "not_json"}
    assert set(empty["details"]) == {"reason"}
    assert "alert" not in json.dumps(page)
    assert _models_in(rig) == before


def test_upload_gltf_reads_the_size_of_a_stored_model_and_none_of_its_bytes(rig: Rig) -> None:
    """``meta`` names a stored model by its digest and says how large it is. Its bytes are not
    sent back: a model may be megabytes. The digest is read in either letter case, and is
    answered as the store writes it."""
    model = glb(binary=bytes(range(256)) * 64)
    digest = hashlib.sha256(model).hexdigest()
    _ok(
        rig,
        rig.owner,
        "upload_gltf",
        {"action": "upload", "data_base64": encoded(model), "filename": "speaker.glb"},
    )

    meta = _ok(rig, rig.other, "upload_gltf", {"action": "meta", "sha256": digest})
    upper = _ok(rig, rig.other, "upload_gltf", {"action": "meta", "sha256": digest.upper()})

    assert meta == upper == {"sha256": digest, "size_bytes": len(model)}
    assert rig.service.twin.get_gltf(digest) == model


@pytest.mark.parametrize(
    "digest",
    [
        pytest.param("", id="empty"),
        pytest.param("abc", id="short"),
        pytest.param("g" * 64, id="not-hexadecimal"),
        pytest.param("0" * 63, id="one-short"),
        pytest.param("0" * 65, id="one-long"),
        pytest.param(" " + "0" * 63, id="a-space"),
        pytest.param("../../etc/passwd", id="parent-directory"),
        pytest.param("0" * 64 + ".glb", id="with-a-suffix"),
        pytest.param(LONE, id="not-utf8"),
    ],
)
def test_upload_gltf_refuses_a_digest_that_is_not_64_hexadecimal_digits(
    offline: tuple[McpServer, UserRecord], digest: str
) -> None:
    """A digest is matched before the gateway is asked for it, so no address but a digest's own
    is ever looked up."""
    details = _not_read(offline, "upload_gltf", {"action": "meta", "sha256": digest})

    assert details["argument"] == "sha256"
    assert details["reason"] in {"empty", "out_of_range", "not_utf8"}


def test_upload_gltf_finds_no_model_under_a_digest_none_was_stored_under(
    rig: Rig, tag: str
) -> None:
    """A digest nothing was stored under is not found, exactly as over HTTP."""
    digest = hashlib.sha256(tag.encode()).hexdigest()

    refused = _refused(
        rig, rig.owner, "upload_gltf", {"action": "meta", "sha256": digest}, NOT_FOUND, 404
    )

    assert refused["details"] == {"sha256": digest}


def test_upload_gltf_needs_the_model_and_its_name_or_a_digest(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """What each action cannot do without is refused where it is missing."""
    model = {"action": "upload", "filename": "a.glb"}

    assert _not_read(offline, "upload_gltf", model, "data_base64")["reason"] == "missing_argument"
    assert (
        _not_read(
            offline, "upload_gltf", {"action": "upload", "data_base64": encoded(glb())}, "filename"
        )["reason"]
        == "missing_argument"
    )
    assert _not_read(offline, "upload_gltf", {"action": "meta"}, "sha256")["reason"] == (
        "missing_argument"
    )
    assert (
        _not_read(offline, "upload_gltf", {**model, "data_base64": 5}, "data_base64")["reason"]
        == "wrong_type"
    )


# ---------------------------------------------------------------------------
# steer_satellite_beam: the figures of the pure satellite modules of the engine
# ---------------------------------------------------------------------------


def _steer(offline: tuple[McpServer, UserRecord], **arguments: Any) -> dict[str, Any]:
    return _compute(offline, "steer_satellite_beam", arguments)


def _state() -> SatelliteState:
    """The satellite of ``LEO_POSITION_M``, travelling at ``LEO_VELOCITY_MPS``."""
    return SatelliteState(
        position_m=np.asarray(LEO_POSITION_M, dtype=np.float64),
        velocity_mps=np.asarray(LEO_VELOCITY_MPS, dtype=np.float64),
    )


def _rain(**arguments: Any) -> dict[str, float]:
    """What the engine's rain module gives for the arguments of the rain action."""
    read = rain_attenuation_db(
        arguments["freq_ghz"],
        arguments["rain_rate_mm_h"],
        arguments["elevation_deg"],
        rain_height_km=arguments.get("rain_height_km", 3.0),
        station_height_km=arguments.get("station_height_km", 0.0),
        polarization_tilt_deg=arguments.get("polarization_tilt_deg", 45.0),
    )
    return {
        "specific_attenuation_db_per_km": read.specific_attenuation_db_per_km,
        "effective_path_km": read.effective_path_km,
        "attenuation_db": read.attenuation_db,
    }


def test_steer_uv_is_the_place_on_the_uv_plane_a_beam_points_at_to_reach_a_target(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The answer is what the engine's own steering gives. The satellite stands over the origin
    of the frame and travels north, so a place north of the point under it is reached by a beam
    tilted towards its track, and not across it."""
    expected = steer_uv_toward(_state(), TARGET_M)

    answered = _steer(offline, **_STEER("steer_uv"))

    assert answered == {
        "u": pytest.approx(expected[0]),
        "v": pytest.approx(expected[1]),
        "off_nadir_deg": pytest.approx(math.degrees(math.asin(math.hypot(*expected)))),
    }
    assert answered["u"] == pytest.approx(0.0, abs=1e-9)
    assert 0.3 < answered["v"] < 0.6
    assert 20.0 < answered["off_nadir_deg"] < 35.0


def test_steer_uv_tilts_a_beam_no_further_than_the_greatest_angle_asked_for(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """A target far from the point under the satellite is approached only to
    ``max_off_nadir_deg``, along its own azimuth: a smaller greatest angle holds the beam closer
    to the nadir. Where none is named the greatest angle is 60 degrees."""
    far = [R_M * math.cos(math.radians(20.0)), R_M * math.sin(math.radians(20.0)), 0.0]
    azimuths = []

    for limit in (10.0, 30.0, 60.0):
        answered = _steer(
            offline, **_STEER("steer_uv", target_position_m=far, max_off_nadir_deg=limit)
        )

        expected = steer_uv_toward(_state(), far, max_off_nadir_deg=limit)
        assert (answered["u"], answered["v"]) == (
            pytest.approx(expected[0]),
            pytest.approx(expected[1]),
        )
        assert answered["off_nadir_deg"] == pytest.approx(limit, abs=1e-9)
        azimuths.append(math.atan2(answered["v"], answered["u"]))

    assert azimuths[0] == pytest.approx(azimuths[1])
    assert azimuths[1] == pytest.approx(azimuths[2])
    assert _steer(offline, **_STEER("steer_uv")) == _steer(
        offline, **_STEER("steer_uv", max_off_nadir_deg=60.0)
    )


def test_tracking_gain_is_that_of_a_dish_on_the_ground_that_follows_a_satellite(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """A satellite at the zenith is followed with the dish's greatest gain, and one lower, with
    the dish pointing out by an error, with less. A satellite below the least elevation the
    station follows is not followed: no gain is given for it, and the answer says so."""
    asked = _STEER("tracking_gain")
    pattern = {
        "max_gain_db": asked["max_gain_db"],
        "half_power_beamwidth_deg": asked["half_power_beamwidth_deg"],
    }

    overhead = _steer(offline, **asked)
    tilted = _steer(
        offline,
        **_STEER(
            "tracking_gain",
            satellite_position_m=SLANTED_M,
            pointing_error_deg=0.5,
            min_elevation_deg=10.0,
        ),
    )
    below = _steer(
        offline, **_STEER("tracking_gain", satellite_position_m=SLANTED_M, min_elevation_deg=45.0)
    )

    assert overhead == {"visible": True, "gain_db": asked["max_gain_db"]}
    assert tilted == {
        "visible": True,
        "gain_db": ground_tracking_gain_db(
            GROUND_M, SLANTED_M, pointing_error_deg=0.5, min_elevation_deg=10.0, **pattern
        ),
    }
    assert 0.0 < tilted["gain_db"] < asked["max_gain_db"]
    assert below == {"visible": False, "gain_db": None}
    assert ground_tracking_gain_db(GROUND_M, SLANTED_M, min_elevation_deg=45.0, **pattern) == float(
        "-inf"
    )


def test_rain_attenuation_is_what_the_engine_reads_for_a_slant_path_through_rain(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The three figures of the engine's own rain module for the frequency, rain rate, elevation
    and tilt asked for, with its defaults where the heights are not named. No rain attenuates
    nothing, and neither does a station standing at or above the rain."""
    asked = _STEER("rain_attenuation")
    horizontal = _STEER("rain_attenuation", polarization_tilt_deg=0.0)
    vertical = _STEER("rain_attenuation", polarization_tilt_deg=90.0)

    circular = _steer(offline, **asked)
    sideways = _steer(offline, **horizontal)
    upright = _steer(offline, **vertical)

    assert set(circular) == {
        "specific_attenuation_db_per_km",
        "effective_path_km",
        "attenuation_db",
    }
    assert circular == _rain(**asked)
    assert (sideways, upright) == (_rain(**horizontal), _rain(**vertical))
    assert circular["attenuation_db"] == pytest.approx(
        circular["specific_attenuation_db_per_km"] * circular["effective_path_km"]
    )
    assert upright["effective_path_km"] == sideways["effective_path_km"]
    assert upright["specific_attenuation_db_per_km"] < sideways["specific_attenuation_db_per_km"]

    nothing = {
        "specific_attenuation_db_per_km": 0.0,
        "effective_path_km": 0.0,
        "attenuation_db": 0.0,
    }
    dry = _STEER("rain_attenuation", rain_rate_mm_h=0.0)
    high = _STEER("rain_attenuation", station_height_km=3.0)
    assert _steer(offline, **dry) == _rain(**dry) == nothing
    assert _steer(offline, **high) == _rain(**high) == nothing

    named = _STEER(
        "rain_attenuation", rain_height_km=5.0, station_height_km=1.5, elevation_deg=90.0
    )
    assert _steer(offline, **named) == _rain(**named)
    assert _steer(offline, **named)["effective_path_km"] == pytest.approx(3.5)


def test_doppler_precomp_moves_the_carrier_against_the_shift_it_expects(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The four figures of the engine's own pre-compensation: the transmitter is moved against
    the shift the radial velocity causes, and nothing is left over where the velocity is known
    exactly. A wrong estimate of it is what the receiver is left off the nominal carrier, signed
    as the shift is."""
    asked = _STEER("doppler_precomp")

    closing = _steer(offline, **asked)
    receding = _steer(offline, **_STEER("doppler_precomp", radial_velocity_mps=3000.0))
    wrong = _steer(offline, **_STEER("doppler_precomp", velocity_estimate_error_mps=12.0))

    expected = doppler_precompensate(asked["carrier_freq_hz"], asked["radial_velocity_mps"])
    assert closing == {
        "nominal_freq_hz": expected.nominal_freq_hz,
        "predicted_shift_hz": expected.predicted_shift_hz,
        "compensated_tx_freq_hz": expected.compensated_tx_freq_hz,
        "residual_error_hz": expected.residual_error_hz,
    }
    assert closing["predicted_shift_hz"] > 0.0  # the range closes
    assert closing["residual_error_hz"] == 0.0
    assert closing["compensated_tx_freq_hz"] == pytest.approx(
        asked["carrier_freq_hz"] - closing["predicted_shift_hz"]
    )
    backwards = doppler_precompensate(asked["carrier_freq_hz"], 3000.0)
    assert receding["predicted_shift_hz"] == backwards.predicted_shift_hz < 0.0
    assert receding["compensated_tx_freq_hz"] == backwards.compensated_tx_freq_hz
    assert wrong["residual_error_hz"] == pytest.approx(
        -12.0 / C_MPS * asked["carrier_freq_hz"], rel=1e-12
    )
    assert wrong["compensated_tx_freq_hz"] == closing["compensated_tx_freq_hz"]


def test_doppler_precomp_reads_a_velocity_and_its_error_strictly_inside_the_speed_of_light(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """A link whose range does not change leaves the carrier as it is: the nominal frequency is
    what is transmitted, and nothing is left over. The speed of light itself is refused for the
    velocity and for the error of its estimate, at either sign: at minus that speed the
    transmitter would be moved to a carrier of no hertz at all, and at it to twice the nominal.
    The quickest figures the tool reads stand one floating-point step inside it, and the schema
    says the same to a client."""
    at_rest = _steer(
        offline,
        **_STEER("doppler_precomp", radial_velocity_mps=0.0, velocity_estimate_error_mps=0.0),
    )

    assert at_rest == {
        "nominal_freq_hz": 2.0e9,
        "predicted_shift_hz": 0.0,
        "compensated_tx_freq_hz": 2.0e9,
        "residual_error_hz": 0.0,
    }

    quickest = C_MPS - math.ulp(C_MPS)
    asked = _STEER(
        "doppler_precomp", radial_velocity_mps=quickest, velocity_estimate_error_mps=-quickest
    )
    expected = doppler_precompensate(2.0e9, quickest, velocity_estimate_error_mps=-quickest)

    assert _steer(offline, **asked) == {
        "nominal_freq_hz": expected.nominal_freq_hz,
        "predicted_shift_hz": expected.predicted_shift_hz,
        "compensated_tx_freq_hz": expected.compensated_tx_freq_hz,
        "residual_error_hz": expected.residual_error_hz,
    }
    declared = _registered()["steer_satellite_beam"]["inputSchema"]["properties"]
    for argument in ("radial_velocity_mps", "velocity_estimate_error_mps"):
        assert declared[argument]["exclusiveMinimum"] == -C_MPS, argument
        assert declared[argument]["exclusiveMaximum"] == C_MPS, argument
        assert "minimum" not in declared[argument], argument
        assert "maximum" not in declared[argument], argument
        assert "strictly less than the speed of light" in declared[argument]["description"]


# ---------------------------------------------------------------------------
# isl_route: one route over a snapshot, or the next hop of every node
# ---------------------------------------------------------------------------


def _grid(rows: int, columns: int) -> list[dict[str, Any]]:
    """A snapshot of a grid of ``rows`` by ``columns`` satellites: each is linked to the satellite
    east of it and the one south of it, in both directions, with delays that differ from link to
    link."""
    edges: list[dict[str, Any]] = []
    for row in range(rows):
        for column in range(columns):
            here = f"sat-{row}-{column}"
            neighbours = []
            if column + 1 < columns:
                neighbours.append(f"sat-{row}-{column + 1}")
            if row + 1 < rows:
                neighbours.append(f"sat-{row + 1}-{column}")
            for there in neighbours:
                edges.append(
                    {
                        "src_id": here,
                        "dst_id": there,
                        "delay_s": 0.002 * (1 + (row * 3 + column) % 5),
                        "capacity_mbps": 100.0 + 10.0 * ((row + column) % 3),
                    }
                )
                edges.append(
                    {
                        "src_id": there,
                        "dst_id": here,
                        "delay_s": 0.002 * (1 + (row + 2 * column) % 4),
                        "capacity_mbps": 90.0,
                    }
                )
    return edges


def _edges(snapshot: list[dict[str, Any]]) -> list[IslEdge]:
    """The same snapshot, as the engine's routing reads it."""
    return [IslEdge(**edge) for edge in snapshot]


def _same_row(edge: dict[str, Any]) -> bool:
    """Whether a link joins two satellites of one row of the grid."""
    return bool(edge["src_id"].split("-")[1] == edge["dst_id"].split("-")[1])


def _hop_of(answered: dict[str, Any], source: str, destination: str) -> str | None:
    """The next hop a table gives from ``source`` towards ``destination``, or ``None``."""
    return next(
        (
            entry["next_hop_id"]
            for entry in answered["table"]
            if (entry["src_id"], entry["dst_id"]) == (source, destination)
        ),
        None,
    )


def test_isl_route_solves_one_route_over_a_snapshot_for_either_objective(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """With ``src_id`` and ``dst_id`` the answer is the route the engine's own routing gives over
    the snapshot, by the least delay — where no objective is named — or by the fewest hops: the
    nodes it passes, the delay of its links and the least capacity among them."""
    snapshot = _grid(3, 4)
    asking = {"src_id": "sat-0-0", "dst_id": "sat-2-3", "edges": snapshot}

    for objective in ("min_delay", "min_hops"):
        answered = _steer(offline, **_STEER("isl_route", **asking, objective=objective))
        route = solve_isl_route(_edges(snapshot), "sat-0-0", "sat-2-3", objective=objective)
        assert route is not None

        assert answered == {
            "route": {
                "src_id": "sat-0-0",
                "dst_id": "sat-2-3",
                "hops": list(route.hops),
                "total_delay_s": route.total_delay_s,
                "min_capacity_mbps": route.min_capacity_mbps,
            }
        }
        assert (answered["route"]["hops"][0], answered["route"]["hops"][-1]) == (
            "sat-0-0",
            "sat-2-3",
        )
    unnamed = _steer(offline, **_STEER("isl_route", **asking))
    assert unnamed == _steer(offline, **_STEER("isl_route", **asking, objective="min_delay"))


def test_isl_route_says_when_no_route_reaches_and_names_a_node_to_itself(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """Where no route made of the links that stand reaches the destination, the answer says so
    and gives no route. From a node to itself the route is that node alone, with no delay and no
    limit on its capacity, which JSON writes as null."""
    lanes = [edge for edge in _grid(3, 4) if _same_row(edge)]

    cut = _steer(offline, **_STEER("isl_route", src_id="sat-0-0", dst_id="sat-2-3", edges=lanes))
    alone = _steer(offline, **_STEER("isl_route", src_id="sat-1-1", dst_id="sat-1-1", edges=[]))

    assert cut == {"route": None}
    assert alone == {
        "route": {
            "src_id": "sat-1-1",
            "dst_id": "sat-1-1",
            "hops": ["sat-1-1"],
            "total_delay_s": 0.0,
            "min_capacity_mbps": None,
        }
    }
    self_route = solve_isl_route([], "sat-1-1", "sat-1-1")
    assert self_route is not None and self_route.min_capacity_mbps == float("inf")


def test_isl_route_gives_the_next_hop_of_every_node_towards_each_destination(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """With ``destinations`` the answer is the engine's own routing table: for every node and
    every destination a route reaches, the node the route leaves by. A link that is down, or one
    that carries less than the floor of capacity asked for, is not taken, exactly as the engine
    does not take it."""
    snapshot = _grid(4, 4)
    down = {**snapshot[0], "link_up": False}
    thin = {**snapshot[2], "capacity_mbps": 5.0}
    asking: dict[str, Any] = {
        "destinations": ["sat-3-3", "sat-0-3"],
        "edges": [down, thin, *snapshot[2:]],
    }

    for objective in ("min_delay", "min_hops"):
        for floor in (0.0, 50.0):
            answered = _steer(
                offline,
                **{
                    "action": "isl_route",
                    **asking,
                    "objective": objective,
                    "min_capacity_mbps": floor,
                },
            )
            table = isl_routing_table(
                _edges(asking["edges"]),
                asking["destinations"],
                objective=objective,
                min_capacity_mbps=floor,
            )
            expected = [
                {"src_id": source, "dst_id": destination, "next_hop_id": hop}
                for (source, destination), hop in sorted(table.items())
            ]

            assert answered == {"table": expected, "count": len(expected)}
            sources = [entry["src_id"] for entry in answered["table"]]
            assert sources == sorted(sources)
            assert all(entry["dst_id"] != entry["src_id"] for entry in answered["table"])

    # With the first eastward link of the grid down, the fewest-hops route from the corner
    # towards the far end of its row no longer leaves along that row.
    asking = {**asking, "objective": "min_hops"}
    linked = _steer(offline, **{"action": "isl_route", **asking})
    mended = _steer(offline, **{"action": "isl_route", **asking, "edges": snapshot})

    assert _hop_of(mended, "sat-0-0", "sat-0-3") == "sat-0-1"
    assert _hop_of(linked, "sat-0-0", "sat-0-3") not in {None, "sat-0-1"}


@pytest.mark.parametrize(
    ("arguments", "argument", "reason"),
    [
        pytest.param(
            _STEER("steer_uv", target_position_m=LEO_POSITION_M),
            "target_position_m",
            "out_of_range",
            id="target-at-the-satellite",
        ),
        pytest.param(
            _STEER("steer_uv", target_position_m=[2.0 * LEO_POSITION_M[0], 0.0, 0.0]),
            "target_position_m",
            "out_of_range",
            id="target-above-the-horizon",
        ),
        pytest.param(
            _STEER("steer_uv", satellite_position_m=[0.0, 0.0, 0.0]),
            "satellite_position_m",
            "out_of_range",
            id="satellite-at-the-centre-of-the-earth",
        ),
        pytest.param(
            _STEER("steer_uv", satellite_velocity_mps=[0.0, 0.0, 0.0]),
            "satellite_velocity_mps",
            "invalid_argument",
            id="satellite-standing-still",
        ),
        pytest.param(
            _STEER("steer_uv", satellite_velocity_mps=[7600.0, 0.0, 0.0]),
            "satellite_velocity_mps",
            "invalid_argument",
            id="velocity-along-the-line-to-the-earth",
        ),
        pytest.param(
            _STEER("steer_uv", max_off_nadir_deg=90.0), "max_off_nadir_deg", "out_of_range"
        ),
        pytest.param(
            _STEER("steer_uv", max_off_nadir_deg=-1.0), "max_off_nadir_deg", "out_of_range"
        ),
        pytest.param(_STEER("steer_uv", max_off_nadir_deg=True), "max_off_nadir_deg", "wrong_type"),
        pytest.param(
            _STEER("steer_uv", target_position_m=[1.0, 2.0]),
            "target_position_m",
            "malformed",
            id="two-components",
        ),
        pytest.param(
            _STEER("steer_uv", target_position_m=[1.0, "2.0", 3.0]),
            "target_position_m",
            "wrong_type",
            id="a-component-in-words",
        ),
        pytest.param(
            _STEER("steer_uv", target_position_m=[1e11, 0.0, 0.0]),
            "target_position_m",
            "out_of_range",
            id="a-component-too-far",
        ),
        pytest.param(
            _STEER("steer_uv", satellite_velocity_mps=[0.0, C_MPS + 1.0, 0.0]),
            "satellite_velocity_mps",
            "out_of_range",
            id="faster-than-light",
        ),
        pytest.param(
            _STEER("steer_uv", target_position_m=cycle()), "target_position_m", "wrong_type"
        ),
        pytest.param(
            {"action": "steer_uv", "satellite_position_m": LEO_POSITION_M},
            "satellite_velocity_mps",
            "missing_argument",
            id="no-velocity",
        ),
        pytest.param(
            _STEER("tracking_gain", half_power_beamwidth_deg=0.0),
            "half_power_beamwidth_deg",
            "out_of_range",
        ),
        pytest.param(
            _STEER("tracking_gain", half_power_beamwidth_deg=180.0),
            "half_power_beamwidth_deg",
            "out_of_range",
        ),
        pytest.param(
            _STEER("tracking_gain", pointing_error_deg=-1.0), "pointing_error_deg", "out_of_range"
        ),
        pytest.param(_STEER("tracking_gain", max_gain_db=True), "max_gain_db", "wrong_type"),
        pytest.param(_STEER("tracking_gain", max_gain_db=10**5000), "max_gain_db", "out_of_range"),
        pytest.param(
            _STEER("tracking_gain", satellite_position_m=GROUND_M),
            "satellite_position_m",
            "invalid_argument",
            id="satellite-at-the-station",
        ),
        pytest.param(
            _STEER("tracking_gain", ground_position_m=[0.0, 0.0, 0.0]),
            "ground_position_m",
            "invalid_argument",
            id="station-at-the-centre-of-the-earth",
        ),
        pytest.param(_STEER("rain_attenuation", freq_ghz=0.05), "freq_ghz", "out_of_range"),
        pytest.param(
            _STEER("rain_attenuation", rain_rate_mm_h=501.0), "rain_rate_mm_h", "out_of_range"
        ),
        pytest.param(
            _STEER("rain_attenuation", elevation_deg=0.0), "elevation_deg", "out_of_range"
        ),
        pytest.param(
            _STEER("rain_attenuation", elevation_deg=91.0), "elevation_deg", "out_of_range"
        ),
        pytest.param(
            _STEER("rain_attenuation", rain_height_km=-1.0), "rain_height_km", "out_of_range"
        ),
        pytest.param(
            _STEER("rain_attenuation", polarization_tilt_deg=-90.5),
            "polarization_tilt_deg",
            "out_of_range",
            id="tilt-past-vertical-one-way",
        ),
        pytest.param(
            _STEER("rain_attenuation", polarization_tilt_deg=90.5),
            "polarization_tilt_deg",
            "out_of_range",
            id="tilt-past-vertical-the-other-way",
        ),
        pytest.param(
            _STEER("doppler_precomp", carrier_freq_hz=0.0), "carrier_freq_hz", "out_of_range"
        ),
        pytest.param(
            _STEER("doppler_precomp", radial_velocity_mps=C_MPS + 1.0),
            "radial_velocity_mps",
            "out_of_range",
        ),
        pytest.param(
            _STEER("doppler_precomp", radial_velocity_mps=C_MPS),
            "radial_velocity_mps",
            "out_of_range",
            id="at-the-speed-of-light",
        ),
        pytest.param(
            _STEER("doppler_precomp", radial_velocity_mps=-C_MPS),
            "radial_velocity_mps",
            "out_of_range",
            id="at-minus-the-speed-of-light",
        ),
        pytest.param(
            _STEER("doppler_precomp", velocity_estimate_error_mps=C_MPS),
            "velocity_estimate_error_mps",
            "out_of_range",
            id="an-error-at-the-speed-of-light",
        ),
        pytest.param(
            _STEER("doppler_precomp", velocity_estimate_error_mps=-C_MPS),
            "velocity_estimate_error_mps",
            "out_of_range",
            id="an-error-at-minus-the-speed-of-light",
        ),
        pytest.param(
            _STEER("doppler_precomp", velocity_estimate_error_mps=True),
            "velocity_estimate_error_mps",
            "wrong_type",
        ),
        pytest.param(
            {"action": "doppler_precomp", "radial_velocity_mps": 100.0},
            "carrier_freq_hz",
            "missing_argument",
        ),
    ],
)
def test_steer_satellite_beam_refuses_what_cannot_be_read_with_a_400(
    offline: tuple[McpServer, UserRecord], arguments: dict[str, Any], argument: str, reason: str
) -> None:
    """A place that is not a place, a target the satellite could not reach, an angle outside its
    range, a boolean sent where a number belongs and an argument a call cannot do without: each
    is refused as the fault of its argument. No raw error of the engine's modules reaches the
    caller."""
    details = _not_read(offline, "steer_satellite_beam", arguments)

    assert (details["argument"], details["reason"]) == (argument, reason)


_ISL = {"src_id": "sat-0-0", "dst_id": "sat-2-3", "edges": _grid(3, 4)}


@pytest.mark.parametrize(
    ("sent", "argument", "reason", "field"),
    [
        pytest.param(
            {"src_id": None, "dst_id": "sat-0-1", "destinations": ["sat-3-3"]},
            "destinations",
            "ambiguous_argument",
            None,
            id="a-destination-and-destinations",
        ),
        pytest.param(
            {"src_id": "sat-0-0", "dst_id": None, "destinations": ["sat-3-3"]},
            "destinations",
            "ambiguous_argument",
            None,
            id="a-source-beside-destinations",
        ),
        pytest.param(
            {"src_id": None, "dst_id": None}, "dst_id", "missing_argument", None, id="neither"
        ),
        pytest.param(
            {"src_id": None, "dst_id": None, "destinations": [LONE]},
            "destinations",
            "not_utf8",
            None,
            id="a-destination-that-is-not-text",
        ),
        pytest.param(
            {"src_id": None, "dst_id": None, "destinations": ["sat-0-0", ""]},
            "destinations",
            "empty",
            None,
            id="a-blank-destination",
        ),
        pytest.param(
            {"objective": "min_power"}, "objective", "not_one_of", None, id="an-objective"
        ),
        pytest.param(
            {
                "edges": [
                    {
                        "src_id": "sat-0-0",
                        "dst_id": "sat-1-0",
                        "delay_s": -0.1,
                        "capacity_mbps": 1.0,
                    }
                ]
            },
            "edges",
            "out_of_range",
            "delay_s",
            id="a-negative-delay",
        ),
        pytest.param(
            {
                "edges": [
                    {
                        "src_id": "sat-0-0",
                        "dst_id": "sat-1-0",
                        "delay_s": 0.01,
                        "capacity_mbps": -1.0,
                    }
                ]
            },
            "edges",
            "out_of_range",
            "capacity_mbps",
            id="a-negative-capacity",
        ),
        pytest.param(
            {
                "edges": [
                    {
                        "src_id": "sat-0-0",
                        "dst_id": "sat-1-0",
                        "delay_s": 0.01,
                        "capacity_mbps": 1.0,
                        "link_up": 1,
                    }
                ]
            },
            "edges",
            "wrong_type",
            "link_up",
            id="a-link-that-is-up-in-a-number",
        ),
        pytest.param(
            {"edges": [{"src_id": "", "dst_id": "sat-1-0"}]},
            "edges",
            "empty",
            "src_id",
            id="a-blank-name",
        ),
        pytest.param(
            {"edges": [{"src_id": "sat-0-0"}]},
            "edges",
            "missing_argument",
            "dst_id",
            id="no-far-end",
        ),
        pytest.param({"edges": ["sat-0-0"]}, "edges", "wrong_type", None, id="a-link-in-words"),
        pytest.param({"src_id": ""}, "src_id", "empty", None, id="a-blank-source"),
        pytest.param(
            {"min_capacity_mbps": -1.0},
            "min_capacity_mbps",
            "out_of_range",
            None,
            id="a-negative-floor",
        ),
    ],
)
def test_isl_route_refuses_a_snapshot_it_cannot_read(
    offline: tuple[McpServer, UserRecord],
    sent: dict[str, Any],
    argument: str,
    reason: str,
    field: str | None,
) -> None:
    """One route is asked for with ``src_id`` and ``dst_id``, a table with ``destinations``, and
    never with both or neither. A link of the snapshot is read field by field, and the refusal
    says which link and which field is at fault."""
    details = _not_read(offline, "steer_satellite_beam", {**_STEER("isl_route", **_ISL), **sent})

    assert (details["argument"], details["reason"]) == (argument, reason)
    if field is None:
        assert "field" not in details
    else:
        assert (details["index"], details["field"]) == (0, field)


def test_isl_route_reads_a_snapshot_of_at_most_256_satellites_and_2048_links(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The largest snapshot the tool reads is answered whole: a route across it, and the table
    towards a destination from every one of its other satellites. One satellite more, or more
    links than it reads, is refused with the limit, before any route is searched."""
    largest = _grid(16, 16)
    names = {name for edge in largest for name in (edge["src_id"], edge["dst_id"])}
    assert len(names) == MAX_ISL_NODES
    asking = {"src_id": "sat-0-0", "dst_id": "sat-15-15", "edges": largest}

    answered = _steer(offline, **_STEER("isl_route", **asking))
    table = _steer(
        offline, **{"action": "isl_route", "destinations": ["sat-15-15"], "edges": largest}
    )

    assert answered["route"] is not None
    assert answered["route"]["hops"][-1] == "sat-15-15"
    assert table["count"] == MAX_ISL_NODES - 1

    wider = _grid(17, 16)
    asking = _STEER("isl_route", **asking)
    nodes = _not_read(offline, "steer_satellite_beam", asking | {"edges": wider}, "edges")
    links = _not_read(offline, "steer_satellite_beam", asking | {"edges": largest * 3}, "edges")
    destinations = [f"sat-{index // 16}-{index % 16}" for index in range(65)]
    many = _not_read(
        offline,
        "steer_satellite_beam",
        {"action": "isl_route", "destinations": destinations, "edges": largest},
        "destinations",
    )
    none = _not_read(
        offline,
        "steer_satellite_beam",
        {"action": "isl_route", "destinations": [], "edges": largest},
        "destinations",
    )

    assert (nodes["reason"], nodes["limit"]) == ("too_large", MAX_ISL_NODES)
    assert (links["reason"], links["limit"]) == ("too_large", MAX_ISL_EDGES)
    assert (many["reason"], many["limit"]) == (
        "too_large",
        MAX_ISL_DESTINATIONS,
    )
    assert none["reason"] == "empty"


# ---------------------------------------------------------------------------
# ew_terrain_compute: the figures of the pure electronic-warfare and terrain modules
# ---------------------------------------------------------------------------


def _ew(offline: tuple[McpServer, UserRecord], **arguments: Any) -> dict[str, Any]:
    return _compute(offline, "ew_terrain_compute", arguments)


def test_sweep_band_is_the_band_a_sweep_jammer_fills_at_an_instant(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """At each instant the answer is the band the engine's own jammer fills. It rises through the
    period and returns to the bottom, and never touches either edge of the band swept."""
    asked = {
        name: value
        for name, value in _EW("sweep_band").items()
        if name not in {"action", "sim_time_s"}
    }
    bands = []

    for now in (0.0, 0.0025, 0.005, 0.0075, 0.0099, 0.01):
        answered = _ew(offline, **_EW("sweep_band", sim_time_s=now))

        assert answered == dict(
            zip(("low_hz", "high_hz"), military_ew.sweep_jammer_band(now, **asked), strict=True)
        )
        assert answered["high_hz"] - answered["low_hz"] == asked["sweep_bandwidth_hz"]
        assert asked["band_low_hz"] < answered["low_hz"]
        assert answered["high_hz"] < asked["band_high_hz"]
        bands.append(answered["low_hz"])

    assert bands[:5] == sorted(bands[:5]) and bands[0] < bands[4]
    assert bands[5] == bands[0]  # a whole period later the sweep is back at the bottom


def test_reactive_active_says_whether_a_reactive_jammer_is_on_the_air(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The jammer is on the air from the end of its reaction to the end of its dwell, and at no
    other time, as the engine's own jammer is."""
    asked = _EW("reactive_active")
    moments = (0.0, 1.49, 1.5, 2.75, 3.49, 3.5, 30.0)
    answers = []

    for now in moments:
        answered = _ew(offline, **_EW("reactive_active", sim_time_s=now))

        expected = military_ew.reactive_jammer_active(
            now,
            signal_detected_at_s=asked["signal_detected_at_s"],
            reaction_delay_s=asked["reaction_delay_s"],
            dwell_s=asked["dwell_s"],
        )
        assert answered == {"active": expected}
        answers.append(answered["active"])

    assert answers == [False, False, True, True, True, False, False]


def test_follower_band_is_the_band_a_follower_jammer_fills(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The band is as wide as asked for, about where the jammer believes the signal to be: the
    place it was detected at, and the tracking error where one is given."""
    asked = _EW("follower_band")
    centre = asked["detected_center_hz"]

    answered = _ew(offline, **asked)
    tracking = _ew(offline, **_EW("follower_band", tracking_error_hz=-100_000.0))

    for result, error in ((answered, 0.0), (tracking, -100_000.0)):
        expected = military_ew.follower_jammer_band(
            centre, jam_bandwidth_hz=asked["jam_bandwidth_hz"], tracking_error_hz=error
        )
        assert result == dict(zip(("low_hz", "high_hz"), expected, strict=True))
        assert result["high_hz"] - result["low_hz"] == asked["jam_bandwidth_hz"]
    assert tracking["low_hz"] == pytest.approx(answered["low_hz"] - 100_000.0)


def test_fhss_channel_is_where_a_hopper_calls_in_a_slot(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The channel is the centre of one of the band's channels, and follows from the seed and the
    slot alone: the same seed and slot call the same channel every time, as the engine does."""
    asked = _EW("fhss_channel")
    channels = set()

    for slot in (0, 1, 2, 7, 511, 2500):
        answered = _ew(offline, **_EW("fhss_channel", slot_index=slot))

        expected = military_ew.fhss_channel_hz(
            slot,
            seed=asked["seed"],
            band_low_hz=asked["band_low_hz"],
            band_high_hz=asked["band_high_hz"],
            num_channels=asked["num_channels"],
        )
        assert answered == {"channel_hz": expected}
        assert asked["band_low_hz"] < answered["channel_hz"] < asked["band_high_hz"]
        channels.add(answered["channel_hz"])

    assert len(channels) >= 2  # the hops of six slots do not all land on one channel
    assert _ew(offline, **_EW("fhss_channel", slot_index=7)) == _ew(
        offline, **_EW("fhss_channel", slot_index=7)
    )


def test_fhss_collision_is_the_share_of_a_hoppers_channels_a_jammer_holds(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """Five of twenty channels jammed is a chance of one in four. A count below zero jams
    nothing and one above the number of channels jams everything, as the engine reads it."""
    for jammed, expected in ((5, 0.25), (20, 1.0), (25, 1.0), (0, 0.0), (-3, 0.0)):
        answered = _ew(offline, **_EW("fhss_collision", num_channels=20, jammed_channels=jammed))

        assert answered == {
            "collision_probability": military_ew.fhss_collision_probability(20, jammed)
        }
        assert answered["collision_probability"] == expected


def test_dsss_gain_is_the_ratio_of_chips_to_symbols_in_decibels(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """Twice as many chips as symbols gains three decibels; as many chips as symbols gains
    nothing."""
    asked = _EW("dsss_gain")

    doubled = _ew(offline, **asked)
    alike = _ew(offline, **_EW("dsss_gain", symbol_rate_hz=asked["chip_rate_hz"]))

    assert doubled == {
        "processing_gain_db": military_ew.dsss_processing_gain_db(
            asked["chip_rate_hz"], asked["symbol_rate_hz"]
        )
    }
    assert doubled["processing_gain_db"] == pytest.approx(10.0 * math.log10(2.0))
    assert alike == {"processing_gain_db": 0.0}


def test_lpi_detection_is_a_radiometers_chance_of_finding_a_signal(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The chance is the engine's own for the signal, the integration and the false alarm rate
    asked for. With no signal at all it is the false alarm rate, and it rises with the signal."""
    asked = _EW("lpi_detection")

    faint = _ew(offline, **asked)
    quiet = _ew(offline, **_EW("lpi_detection", rx_snr_db=-300.0, false_alarm_rate=1e-3))
    loud = _ew(offline, **_EW("lpi_detection", rx_snr_db=20.0))

    expected = military_ew.lpi_detection_probability(
        asked["rx_snr_db"], asked["integration_time_s"], asked["bandwidth_hz"]
    )
    assert faint == {"detection_probability": expected}
    assert quiet == {
        "detection_probability": military_ew.lpi_detection_probability(
            -300.0, asked["integration_time_s"], asked["bandwidth_hz"], false_alarm_rate=1e-3
        )
    }
    assert quiet["detection_probability"] == pytest.approx(1e-3)
    assert faint["detection_probability"] < loud["detection_probability"] <= 1.0


# ---------------------------------------------------------------------------
# terrain_los: what the ground does to a line of sight
# ---------------------------------------------------------------------------

#: Flat ground: five samples by five, ten metres apart, with no height anywhere.
FLAT = [[0.0] * 5 for _ in range(5)]


def _terrain(**sent: Any) -> dict[str, Any]:
    """A call of the terrain action over flat ground between two antennas two metres up."""
    asking: dict[str, Any] = {
        "action": "terrain_los",
        "elevations_m": FLAT,
        "step_m": 10.0,
        "tx_pos_m": [0.0, 0.0, 2.0],
        "rx_pos_m": [40.0, 40.0, 2.0],
        "freq_hz": 2.4e9,
    }
    return asking | sent


def _read(asking: dict[str, Any]) -> dict[str, Any]:
    """What the engine's own terrain module gives for the arguments of the terrain action: the
    loss along the path and the ground under each antenna."""
    origin = asking.get("origin_xy_m", [0.0, 0.0])
    grid = DemGrid(
        np.asarray(asking["elevations_m"], dtype=np.float64),
        (origin[0], origin[1]),
        asking["step_m"],
        asking.get("nodata"),
    )
    loss = terrain_los_loss(
        grid,
        asking["tx_pos_m"],
        asking["rx_pos_m"],
        asking["freq_hz"],
        num_samples=asking.get("num_samples", 64),
        k_factor=asking.get("k_factor", 4.0 / 3.0),
    )
    return {
        "is_los": loss.is_los,
        "max_obstruction_m": loss.max_obstruction_m,
        "diffraction_loss_db": loss.diffraction_loss_db,
        "ground_at_tx_m": sample_elevation_m(grid, asking["tx_pos_m"][0], asking["tx_pos_m"][1]),
        "ground_at_rx_m": sample_elevation_m(grid, asking["rx_pos_m"][0], asking["rx_pos_m"][1]),
    }


def test_terrain_los_says_whether_two_antennas_see_each_other_over_flat_ground(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """Two antennas standing on level ground see each other, and the ground costs them nothing.
    The answer is the engine's own, with the height of the ground under each antenna beside it as
    the engine samples it. Where the origin of the grid, the count of samples and the Earth
    factor are not named, the engine's defaults are taken."""
    answered = _ew(offline, **_terrain())

    assert answered == _read(_terrain())
    assert answered["is_los"] is True
    assert answered["diffraction_loss_db"] == 0.0
    assert answered["max_obstruction_m"] < 0.0
    assert (answered["ground_at_tx_m"], answered["ground_at_rx_m"]) == (0.0, 0.0)
    assert set(answered) == {
        "is_los",
        "max_obstruction_m",
        "diffraction_loss_db",
        "ground_at_tx_m",
        "ground_at_rx_m",
    }


def test_terrain_los_finds_a_ridge_between_the_antennas(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """A hill of thirty metres halfway hides one antenna from the other, and costs more than the
    six decibels of an edge that only touches the line of sight. With the Earth taken as more
    curved the same hill costs a little more, and with more samples the path is read in more
    places."""
    ridge = [[0.0] * 5 for _ in range(5)]
    ridge[2][2] = 30.0
    asking = _terrain(elevations_m=ridge)

    blocked = _ew(offline, **asking)
    curved = _ew(offline, **asking | {"k_factor": 1.0})
    fine = _ew(offline, **asking | {"num_samples": MAX_TERRAIN_SAMPLES})

    assert blocked == _read(asking)
    assert blocked["is_los"] is False
    assert blocked["diffraction_loss_db"] > 6.0
    assert blocked["max_obstruction_m"] == pytest.approx(28.0, abs=1e-3)
    assert (blocked["ground_at_tx_m"], blocked["ground_at_rx_m"]) == (0.0, 0.0)
    assert curved == _read(asking | {"k_factor": 1.0})
    assert curved["diffraction_loss_db"] > blocked["diffraction_loss_db"]
    assert fine == _read(asking | {"num_samples": MAX_TERRAIN_SAMPLES})


def test_terrain_los_reads_the_ground_under_an_antenna_between_four_samples(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """The ground under an antenna is read as the engine samples it between the samples of the
    grid: a bilinear interpolation, not the nearest sample. The origin of the grid and the
    heights of the antennas are named here."""
    slope = [[0.0, 10.0], [20.0, 30.0]]
    asking = _terrain(
        elevations_m=slope,
        origin_xy_m=[-5.0, -5.0],
        tx_pos_m=[0.0, -5.0, 1.0],
        rx_pos_m=[-5.0, 0.0, 1.0],
    )

    answered = _ew(offline, **asking)

    assert answered == _read(asking)
    assert answered["ground_at_tx_m"] == pytest.approx(5.0)
    assert answered["ground_at_rx_m"] == pytest.approx(10.0)
    edge = _ew(offline, **asking | {"rx_pos_m": [5.0, 5.0, 1.0]})
    assert (edge["ground_at_tx_m"], edge["ground_at_rx_m"]) == (pytest.approx(5.0), 30.0)


def test_terrain_los_takes_a_grid_of_one_row_and_the_largest_grid_it_reads(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """A grid of a single row is read, and so is the largest the tool takes: 256 samples by 256,
    with a path three kilometres long read at the most samples it reads. The Earth's bulge over
    so long a path has entered the first Fresnel zone, so the line of sight is clear and the
    ground still costs a few decibels."""
    row = _terrain(
        elevations_m=[[0.0, 30.0, 0.0]], rx_pos_m=[20.0, 0.0, 1.0], tx_pos_m=[0.0, 0.0, 1.0]
    )
    flat = [[0.0] * MAX_DEM_SIDE for _ in range(MAX_DEM_SIDE)]
    largest = _terrain(
        elevations_m=flat, rx_pos_m=[2550.0, 2550.0, 2.0], num_samples=MAX_TERRAIN_SAMPLES
    )

    thin = _ew(offline, **row)
    wide = _ew(offline, **largest)

    assert thin == _read(row)
    assert thin["is_los"] is False
    assert wide == _read(largest)
    assert wide["is_los"] is True


def test_terrain_los_refuses_a_place_where_the_grid_has_no_height(
    offline: tuple[McpServer, UserRecord],
) -> None:
    """A grid may name a height that marks a sample with none. The ground is read neither at such
    a sample nor between it and its neighbours: an antenna standing there is refused, and so is a
    path that crosses one."""
    gaps = [[-9999.0, 0.0], [0.0, 0.0]]
    asking = _terrain(elevations_m=gaps, nodata=-9999.0)

    standing = _not_read(offline, "ew_terrain_compute", asking, "tx_pos_m")
    across = asking | {"tx_pos_m": [10.0, 0.0, 1.0], "rx_pos_m": [0.0, 10.0, 1.0]}
    along = asking | {"tx_pos_m": [10.0, 0.0, 1.0], "rx_pos_m": [10.0, 10.0, 1.0]}

    crossing = _not_read(offline, "ew_terrain_compute", across, "elevations_m")
    beside = _ew(offline, **along)

    assert standing["reason"] == "invalid_argument"
    assert crossing["reason"] == "invalid_argument"
    assert beside["is_los"] is True


@pytest.mark.parametrize(
    ("arguments", "argument", "reason"),
    [
        pytest.param(
            _EW("sweep_band", sweep_bandwidth_hz=2.0e8),
            "sweep_bandwidth_hz",
            "invalid_argument",
            id="a-sweep-wider-than-the-band",
        ),
        pytest.param(_EW("sweep_band", band_low_hz=-1.0), "band_low_hz", "out_of_range"),
        pytest.param(_EW("sweep_band", band_high_hz=2.4e9), "band_high_hz", "invalid_argument"),
        pytest.param(_EW("sweep_band", band_high_hz=1.0e14 + 1.0), "band_high_hz", "out_of_range"),
        pytest.param(_EW("sweep_band", sim_time_s=-1.0), "sim_time_s", "out_of_range"),
        pytest.param(_EW("sweep_band", sim_time_s=1.0e9 + 1.0), "sim_time_s", "out_of_range"),
        pytest.param(_EW("sweep_band", sweep_period_s=0.0), "sweep_period_s", "out_of_range"),
        pytest.param(_EW("reactive_active", dwell_s=0.0), "dwell_s", "out_of_range"),
        pytest.param(
            _EW("reactive_active", reaction_delay_s=-0.5), "reaction_delay_s", "out_of_range"
        ),
        pytest.param(
            _EW("follower_band", detected_center_hz=0.0), "detected_center_hz", "out_of_range"
        ),
        pytest.param(_EW("fhss_channel", slot_index=-1), "slot_index", "out_of_range"),
        pytest.param(_EW("fhss_channel", slot_index=1.5), "slot_index", "wrong_type"),
        pytest.param(_EW("fhss_channel", num_channels=0), "num_channels", "out_of_range"),
        pytest.param(
            _EW("fhss_channel", seed=2**63), "seed", "out_of_range", id="a-seed-of-64-bits-and-one"
        ),
        pytest.param(_EW("dsss_gain", chip_rate_hz=5.0e5), "chip_rate_hz", "invalid_argument"),
        pytest.param(_EW("dsss_gain", symbol_rate_hz=0.0), "symbol_rate_hz", "out_of_range"),
        pytest.param(
            _EW("lpi_detection", false_alarm_rate=1.0), "false_alarm_rate", "out_of_range"
        ),
        pytest.param(
            _EW("lpi_detection", false_alarm_rate=0.0), "false_alarm_rate", "out_of_range"
        ),
        pytest.param(_EW("lpi_detection", rx_snr_db="loud"), "rx_snr_db", "wrong_type"),
        pytest.param(
            _EW("lpi_detection", integration_time_s=True), "integration_time_s", "wrong_type"
        ),
        pytest.param(
            {"action": "dsss_gain", "symbol_rate_hz": 1.0e6},
            "chip_rate_hz",
            "missing_argument",
        ),
        pytest.param(
            _terrain(elevations_m=[[0.0, 0.0], [0.0]]),
            "elevations_m",
            "malformed",
            id="rows-of-different-lengths",
        ),
        pytest.param(_terrain(elevations_m=[]), "elevations_m", "malformed", id="no-rows"),
        pytest.param(_terrain(elevations_m=[[]]), "elevations_m", "malformed", id="no-columns"),
        pytest.param(_terrain(elevations_m=0.0), "elevations_m", "wrong_type", id="one-number"),
        pytest.param(
            _terrain(elevations_m=[[0.0] * (MAX_DEM_SIDE + 1)]),
            "elevations_m",
            "too_large",
            id="257-columns",
        ),
        pytest.param(
            _terrain(elevations_m=[[0.0]] * MAX_DEM_SIDE + [[0.0]]),
            "elevations_m",
            "too_large",
            id="257-rows",
        ),
        pytest.param(_terrain(tx_pos_m=[100.0, 0.0, 1.0]), "tx_pos_m", "invalid_argument"),
        pytest.param(_terrain(rx_pos_m=[0.0, 0.0, 2.0]), "rx_pos_m", "invalid_argument"),
        pytest.param(_terrain(step_m=0.0), "step_m", "out_of_range"),
        pytest.param(_terrain(freq_hz=0.0), "freq_hz", "out_of_range"),
        pytest.param(_terrain(k_factor=0.0), "k_factor", "out_of_range"),
        pytest.param(_terrain(num_samples=1), "num_samples", "out_of_range"),
        pytest.param(_terrain(origin_xy_m=[0.0]), "origin_xy_m", "malformed"),
        pytest.param(_terrain(nodata="none"), "nodata", "wrong_type"),
        pytest.param(
            {"action": "terrain_los", "step_m": 10.0, "freq_hz": 2.4e9},
            "elevations_m",
            "missing_argument",
        ),
        pytest.param(
            _terrain(elevations_m=None),
            "elevations_m",
            "missing_argument",
            id="null-is-not-a-grid",
        ),
    ],
)
def test_ew_terrain_compute_refuses_what_cannot_be_read_with_a_400(
    offline: tuple[McpServer, UserRecord], arguments: dict[str, Any], argument: str, reason: str
) -> None:
    """A band that is empty, a sweep wider than it, a jammer that never dwells, a count of
    channels of nothing, a grid that is not a table or is larger than the tool reads, an antenna
    outside the grid: each is refused as the fault of one argument. No raw error of the engine's
    modules reaches the caller."""
    details = _not_read(offline, "ew_terrain_compute", arguments)

    assert (details["argument"], details["reason"]) == (argument, reason)


def test_a_figure_no_float_holds_is_refused_and_never_sent(
    offline: tuple[McpServer, UserRecord], monkeypatch: pytest.MonkeyPatch
) -> None:
    """JSON carries no infinity and no number that is not a number. Should a module of the engine
    ever give one, the call is refused with a 400 that says so, and the figure is not sent."""
    import wsim.mcp.tools_modeling as tools

    def a_ridge_without_end(*arguments: Any, **options: Any) -> TerrainLosResult:
        return TerrainLosResult(True, float("inf"), 0.0)

    def a_band_without_end(*arguments: Any, **options: Any) -> tuple[float, float]:
        return 2.4e9, float("inf")

    def rain_without_measure(*arguments: Any, **options: Any) -> RainAttenuationResult:
        return RainAttenuationResult(1.0, 1.0, float("nan"))

    monkeypatch.setattr(tools, "terrain_los_loss", a_ridge_without_end)
    monkeypatch.setattr(tools, "sweep_jammer_band", a_band_without_end)
    monkeypatch.setattr(tools, "rain_attenuation_db", rain_without_measure)

    ground = _not_computed(offline, "ew_terrain_compute", _terrain())
    jammer = _not_computed(offline, "ew_terrain_compute", _EW("sweep_band"))
    rain = _not_computed(offline, "steer_satellite_beam", _STEER("rain_attenuation"))

    for refused in (ground, jammer, rain):
        assert (refused["error_code"], refused["http_status"]) == (NOT_VALID, 400)
        assert refused["details"]["reason"] == "not_computable"
    assert set(ground) == set(jammer) == set(rain) == ENVELOPE


# ---------------------------------------------------------------------------
# Every argument of the two tools that compute, sent with a value no caller should send
# ---------------------------------------------------------------------------

#: Values no honest caller sends where a tool declares a number, a text or a structure.
UNRULY: tuple[Any, ...] = (True, 10**5000, float("nan"), float("inf"), "text", [], cycle(), LONE)


@pytest.mark.parametrize(
    ("tool", "argument", "value"),
    [
        pytest.param(tool, argument, value, id=f"{tool}-{argument}-{number}")
        for tool in sorted(READ_ONLY)
        for argument in ARGUMENTS[tool]
        if argument != "action"
        for number, value in enumerate(UNRULY)
    ],
)
def test_no_unruly_value_in_any_argument_makes_a_tool_that_computes_fail_inside(
    offline: tuple[McpServer, UserRecord], tool: str, argument: str, value: Any
) -> None:
    """Every argument the two tools declare is sent, one at a time, with a value no honest caller
    sends. The call is answered: with the figure where the action does not read that argument, or
    with a 400 that names an argument. Never with a failure inside the tool."""
    answer = _call(offline[0], Unread(), offline[1], tool, {**SOUND[tool], argument: value})

    if answer.is_error:
        assert (answer.payload["error_code"], answer.payload["http_status"]) == (NOT_VALID, 400)
        assert set(answer.payload["details"]) >= REFUSAL


def test_restore_site_leaves_a_session_of_the_platform_to_an_administrator(
    rig: Rig, campus: Campus
) -> None:
    """A session filed as the platform's own may be read by everybody, but only an Administrator
    may put its site back: another user is refused with 403. A session is filed so by an
    Administrator alone, and one opened in the usual way belongs to whoever opened it, an
    Administrator included: another user finds nothing of it."""
    scene = TwinSceneBundle.model_validate(campus.locked_scene)
    shipped = rig.service.twin_store.create_session(
        scene,
        owner_user_id=None,
        engine_backend=EngineBackendKind.PYTHON_REF,
        window_ms=100,
        requester_user_id=rig.admin.user_id,
        is_admin=True,
    )

    refused = _refused(
        rig, rig.other, "restore_site", {"session_id": shipped.session_id}, FORBIDDEN, 403
    )

    assert refused["details"] == {"session_id": shipped.session_id, "reason": "platform_record"}
    restored = _ok(rig, rig.admin, "restore_site", {"session_id": shipped.session_id})
    assert restored["at_factory_default"] is True
    opened = _session_on(rig, rig.admin, campus.locked_scene)
    _refused(rig, rig.other, "restore_site", {"session_id": opened}, NOT_FOUND, 404)
