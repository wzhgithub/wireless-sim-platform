"""The real-scene capabilities end to end (M3-T07): the slices of M3 as one agent loop.

Nothing of the platform is doubled and nothing is patched. Every call is a ``tools/call`` answered
by the real :meth:`McpServer.handle_message` of the server that :func:`build_mcp_server` builds,
over one ``GatewayService`` on a real ``SqliteArtifactStore``: the runs are made by the reference
engine, the coverage field by the ``CoverageService``, and the walk of a survey is taken in by the
``RealtimeEventValidator``. The accounts are made by the gateway itself — ``owner``, ``other`` and
``admin`` — and each calls as themselves.

The matrix, in the order an agent meets it:

1. A campus imported from the GeoJSON text of its survey, stored, assembled by
   ``corridor_handover`` into a scene with peer ``GATEWAY`` backhaul and the A3 policy and no
   ``RELAY`` node, opened as a ``Twin`` session, run and played back; the CSV of a walk test mapped
   into a measured walk, attached to a revision of the stored venue and fitted by
   ``calibrate_field``; and a recommendation of stations.
2. The same from an OSM document through ``campus_grid``, and the refusal of a document that
   declares an entity.
3. The ``Live Site`` of a venue: kept by the scene assembled in it, never edited, never left out.
4. An experiment swept over an assembled scene, read by its owner and by an Administrator, and not
   found by anybody else.
5. A satellite steered at a target on the ground across a pass, and the dish of the station that
   follows it.
6. The 45 tools the server lists.

No tool stores a walk that ``map_walk_csv`` answers. The first case does by hand what a later tool
will do — writes the batch into the store and stores the venue again under a version that names it
— and from there ``calibrate_field`` runs on the real store.

The metres the campuses are laid out in, and the metres a walk is expected to land at, are turned
into degrees and back by the ellipsoid's own arc lengths, which is not the projection the tools
make. ``tests/test_m3`` is not a package, so this file imports nothing from another test file.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from typing import Any, NamedTuple

import numpy as np
import numpy.typing as npt
import pytest
from jsonschema.validators import validator_for

from wsim.compiler import compile_scenario
from wsim.contracts import (
    BindingMap,
    EngineBackendKind,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    RadioInterfaceSpec,
    RealtimeEventBatch,
    RejectedRealtimeEvent,
    ScenarioSpec,
    SimulationMetricsSummary,
    TwinSceneBundle,
    TwinVenue,
    TwinVenueRef,
    sha256_canonical,
)
from wsim.contracts.constellation import Constellation, OrbitalShell
from wsim.contracts.enums import ConfidenceLevel, RealtimeEventStatus
from wsim.contracts.gateway_api import ExperimentDetail
from wsim.contracts.models import OrbitSlot
from wsim.engine_ref import reference_capability_manifest
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.beams import layout_of
from wsim.engine_ref.ntn_link import NtnLinks
from wsim.engine_ref.orbits import (
    EARTH_ANGULAR_VELOCITY_RADPS,
    EARTH_RADIUS_M,
    ground_position_m,
    mean_motion_radps,
    to_local_frame,
)
from wsim.engine_ref.primitives import NtnPropagation
from wsim.engine_ref.world import InterfaceRuntime, LoadedIrs, SimulationWorld
from wsim.gateway import GatewayService
from wsim.mcp import DEFAULT_MAX_RESPONSE_BYTES, McpContext, McpServer
from wsim.mcp.transport_stdio import build_mcp_server
from wsim.realtime.validator import (
    REASON_UNKNOWN_OBJECT,
    AcceptedRealtimeEvent,
    RealtimeEventValidator,
)
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord
from wsim.twin.coverage import measured_points_of
from wsim.twin.live import live_site_state

Vector = npt.NDArray[np.float64]

#: The five real-scene tools of M3 (M3-T06), beside the twenty-two of M2, as ``tools/list`` names
#: them.
M3_TOOLS = (
    "assemble_scene",
    "create_twin_session",
    "experiment_detail",
    "import_venue",
    "map_walk_csv",
)
#: How many tools the server lists: the twenty-two of M2, the five of M3 and the eighteen of M4
#: (M4-T09 to M4-T12), none named twice.
TOOL_COUNT = 22 + len(M3_TOOLS) + 18

#: The keys of the envelope a failed call answers with, and the codes these tests meet.
ENVELOPE = frozenset({"error_code", "http_status", "message", "details", "hint"})
NOT_VALID = "SCHEMA_VALIDATION_ERROR"
NOT_FOUND = "RESOURCE_NOT_FOUND"
LIVE_SITE = "SITE_BOUNDARY_LOCKED"

#: How every account of these tests signs in.
PASSPHRASE = "the-passphrase-of-every-account-of-these-tests"
#: How many times a job is waited for before a test gives up on it. Each wait lasts 60 s at most.
WAITS = 3

#: The WGS84 ellipsoid: its semi-major axis in metres and its flattening.
_SEMI_MAJOR_AXIS_M = 6378137.0
_FLATTENING = 1.0 / 298.257223563
_ECCENTRICITY_SQUARED = _FLATTENING * (2.0 - _FLATTENING)
#: Where the origin of the campuses of these tests stands: 120° east and 30° north.
ORIGIN_LON_LAT: tuple[float, float] = (120.0, 30.0)


def _meridian_radius_m(latitude_deg: float) -> float:
    """The radius of curvature of the ellipsoid along a meridian, at ``latitude_deg``."""
    phi = math.radians(latitude_deg)
    denominator = 1.0 - _ECCENTRICITY_SQUARED * math.sin(phi) ** 2
    return (
        _SEMI_MAJOR_AXIS_M * (1.0 - _ECCENTRICITY_SQUARED) / (denominator * math.sqrt(denominator))
    )


def lon_lat_of(east_m: float, north_m: float) -> list[float]:
    """The longitude and the latitude of the place ``east_m`` east and ``north_m`` north of the
    origin, in degrees and in the order GeoJSON writes a position.

    The metres are turned into degrees by the length of a degree along a meridian and along a
    parallel. That is the ellipsoid's own arc length and not the rotation from ECEF that
    :func:`wsim.scene_builders.wgs84_to_enu` makes, so a place written with this function lands
    where it says only if the projection is right.
    """
    longitude, latitude = ORIGIN_LON_LAT
    phi = math.radians(latitude)
    parallel = _SEMI_MAJOR_AXIS_M / math.sqrt(1.0 - _ECCENTRICITY_SQUARED * math.sin(phi) ** 2)
    return [
        longitude + math.degrees(east_m / (parallel * math.cos(phi))),
        latitude + math.degrees(north_m / _meridian_radius_m(latitude)),
    ]


# ---------------------------------------------------------------------------
# What the tools are asked about: a campus, and the walk taken along its road
# ---------------------------------------------------------------------------

#: The road of the campus, in the metres of its tangent plane: it runs east along ``ROAD_Y_M``,
#: from ``ROAD_X_M[0]`` to ``ROAD_X_M[1]``. The scenes are laid out along it and the walk is taken
#: along it.
ROAD_X_M = (0.0, 270.0)
ROAD_Y_M = 60.0


def _ring(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    """The corners of a rectangle of the tangent plane, closed as a GeoJSON ring is."""
    return [
        lon_lat_of(x0, y0),
        lon_lat_of(x1, y0),
        lon_lat_of(x1, y1),
        lon_lat_of(x0, y1),
        lon_lat_of(x0, y0),
    ]


def campus_geojson() -> str:
    """A campus as a survey tool exports it: three bodies beside a road, in GeoJSON.

    The library says how tall it is and what it is made of, the hall how many storeys it has and
    nothing else, and the canteen neither. The road is a ``LineString``. The document is text:
    nothing in it is a path.
    """
    features: list[dict[str, Any]] = [
        {
            "type": "Feature",
            "properties": {"name": "图书馆", "height": "24", "building:material": "glass"},
            "geometry": {"type": "Polygon", "coordinates": [_ring(30.0, 85.0, 90.0, 115.0)]},
        },
        {
            "type": "Feature",
            "properties": {"name": "工学楼", "building:levels": "5"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        lon_lat_of(130.0, 0.0),
                        lon_lat_of(200.0, 0.0),
                        lon_lat_of(200.0, 30.0),
                        lon_lat_of(160.0, 30.0),
                        lon_lat_of(160.0, 45.0),
                        lon_lat_of(130.0, 45.0),
                        lon_lat_of(130.0, 0.0),
                    ]
                ],
            },
        },
        {
            "type": "Feature",
            "properties": {"name": "食堂"},
            "geometry": {"type": "Polygon", "coordinates": [_ring(220.0, 80.0, 260.0, 110.0)]},
        },
        {
            "type": "Feature",
            "properties": {"highway": "service", "name": "中央大道"},
            "geometry": {
                "type": "LineString",
                "coordinates": [
                    lon_lat_of(x, ROAD_Y_M) for x in (ROAD_X_M[0], 90.0, 180.0, ROAD_X_M[1])
                ],
            },
        },
    ]
    return json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False)


#: The first campus of these tests, as its venue is named in the store.
CAMPUS_ID = "surveyed-campus"
#: How fast the walkers of the road are told to go, in metres a second. The importer gives every
#: route the 1 m/s of a person on foot; the walkers of ``corridor_handover`` are vehicles, and at
#: this speed each crosses the road within the run.
DRIVE_SPEED_MPS = 10.0
#: How long the run of the corridor scene lasts, in seconds.
CORRIDOR_DURATION_S = 40.0
#: How many packets a second each terminal sends.
RATE_PPS = 20
#: The three stations the template puts along the road, and the two terminals it sends along it.
GATEWAYS = frozenset({"gw_0", "gw_1", "gw_2"})
TERMINALS = frozenset({"term_0", "term_1"})

#: The grid the coverage field is computed over. Its points are every 10 m from the origin, so a
#: reading taken at one of them is read at that point.
GRID_STEP_M = 10.0
GRID: dict[str, Any] = {"bounds_m": [0.0, ROAD_X_M[1], 0.0, 110.0], "step_m": GRID_STEP_M}
#: Where the readings of the walk were taken: along the road, every 20 m.
WALK_X_M = tuple(20.0 + 20.0 * index for index in range(13))
#: What the survey found against the model: its readings are the model's, stretched and shifted.
WALK_SLOPE = 1.2
WALK_OFFSET_DB = -2.0
#: The id of the walk as the venue that ships it names it, and the version that ships it.
WALK_ID = "central-walk-survey"
WALK_VERSION = "1.1.0"
#: The category the platform's own venues keep the documents they ship under.
FIELD_CATEGORY = "twin_fields"
#: The collector's names for the probe and for the stations of the scene.
PROBE_ID = "ue-7"
NODE_ID_MAP = {"ue-7": "term_0", "cell-1": "gw_0", "cell-2": "gw_1", "cell-3": "gw_2"}


def walk_of(model_dbm: Sequence[float], gateway_x_m: Sequence[float]) -> str:
    """The CSV of a walk test as its logger writes it.

    One reading every two seconds along the road: the latitude before the longitude, the power
    received, the cell that served and the probe's own id. ``model_dbm`` is what the coverage
    field says where each reading was taken, and ``gateway_x_m`` where the scene's stations stand,
    so that the cell named is the nearest.
    """
    lines = ["time,lat,lng,rsrp,cell_id,ue_id"]
    for index, model in enumerate(model_dbm):
        east = WALK_X_M[index]
        longitude, latitude = lon_lat_of(east, ROAD_Y_M)
        nearest = min(range(len(gateway_x_m)), key=lambda at: abs(gateway_x_m[at] - east))
        measured = round(WALK_SLOPE * model + WALK_OFFSET_DB, 2)
        lines.append(
            f"{2 * index},{latitude:.9f},{longitude:.9f},{measured:.2f},"
            f"cell-{nearest + 1},{PROBE_ID}"
        )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# One real gateway, three accounts made by it, and how a tool is called
# ---------------------------------------------------------------------------


class Answer(NamedTuple):
    """What one ``tools/call`` answered: its payload, whether it is a failure, and its text."""

    payload: dict[str, Any]
    is_error: bool
    text: str


class Rig(NamedTuple):
    """A gateway over a real store, the server both transports serve, and three accounts of it."""

    service: GatewayService
    server: McpServer
    owner: UserRecord
    other: UserRecord
    admin: UserRecord

    def _result(self, who: UserRecord, message: dict[str, Any]) -> dict[str, Any]:
        """The ``result`` of one request, read as a client reads it.

        The request goes through the dispatcher and through nothing else. A tool's failure is a
        result and never a JSON-RPC error.
        """
        context = McpContext(
            service=self.service, actor=who, max_response_bytes=DEFAULT_MAX_RESPONSE_BYTES
        )
        response = self.server.handle_message(context, {"jsonrpc": "2.0", "id": 1, **message})
        assert response is not None and set(response) == {"jsonrpc", "id", "result"}, response
        assert response["id"] == 1 and "Traceback" not in json.dumps(response)
        result: dict[str, Any] = response["result"]
        assert isinstance(result, dict)
        return result

    def answer(self, who: UserRecord, name: str, arguments: dict[str, Any]) -> Answer:
        """What the tool ``name`` answers ``who`` for ``arguments``.

        The payload is sent twice — as text for a model and as data for a client — and the two
        must agree.
        """
        result = self._result(
            who, {"method": "tools/call", "params": {"name": name, "arguments": arguments}}
        )
        assert set(result) == {"content", "structuredContent", "isError"}, result
        assert [block["type"] for block in result["content"]] == ["text"]
        text: str = result["content"][0]["text"]
        payload: dict[str, Any] = result["structuredContent"]
        assert isinstance(payload, dict) and json.loads(text) == payload
        return Answer(payload, result["isError"] is True, text)

    def call(
        self, who: UserRecord, name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """The payload of a call of the tool ``name`` that is not a failure."""
        answer = self.answer(who, name, arguments or {})
        assert answer.is_error is False, answer.payload
        return answer.payload

    def refused(
        self, who: UserRecord, name: str, arguments: dict[str, Any], code: str, status: int
    ) -> dict[str, Any]:
        """The envelope of a call that failed with ``code``, which stands for the HTTP ``status``.

        A failed call is answered as a result whose ``isError`` is set. The status its code stands
        for travels inside the envelope, as the gateway's own route would answer it.
        """
        answer = self.answer(who, name, arguments)
        assert answer.is_error is True, answer.payload
        assert set(answer.payload) == ENVELOPE, answer.payload
        assert (answer.payload["error_code"], answer.payload["http_status"]) == (code, status)
        assert answer.payload["message"] and answer.payload["hint"]
        assert isinstance(answer.payload["details"], dict)
        return answer.payload

    def tools(self) -> list[dict[str, Any]]:
        """The tools ``tools/list`` answers the owner, in the order the server lists them."""
        tools: list[dict[str, Any]] = self._result(self.owner, {"method": "tools/list"})["tools"]
        return tools


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Rig]:
    """One gateway over a real store in a temporary directory, and the server a transport builds.

    Its first account is the administrator the store is opened with; the two others are made
    through the gateway, and neither of them is an administrator.
    """
    with SqliteArtifactStore(tmp_path_factory.mktemp("m3-integration") / "store") as store:
        service = GatewayService(store)
        try:
            admin = service.bootstrap_administrator("admin", PASSPHRASE)
            owner = service.create_user(admin, "alice", PASSPHRASE, is_admin=False)
            other = service.create_user(admin, "bob", PASSPHRASE, is_admin=False)
            assert admin.is_admin and not owner.is_admin and not other.is_admin
            yield Rig(service, build_mcp_server(), owner, other, admin)
        finally:
            service.close()


def settled(rig: Rig, who: UserRecord, job_id: str) -> dict[str, Any]:
    """The job ``job_id`` once a wait has seen it end, as ``wait_for_job`` last wrote it.

    A wait that ends in a timeout is made again, as the guide tells an agent to, up to
    :data:`WAITS` times.
    """
    for _ in range(WAITS):
        waited = rig.call(who, "wait_for_job", {"job_id": job_id, "timeout_s": 60.0})
        assert set(waited) == {"job", "timed_out"}
        if waited["timed_out"] is False:
            job: dict[str, Any] = waited["job"]
            return job
    raise AssertionError(f"job {job_id} did not end while {WAITS} waits lasted")


def import_campus(rig: Rig, venue_id: str, name: str) -> dict[str, Any]:
    """The venue the owner imports the GeoJSON campus into under ``venue_id``; nothing is stored."""
    return rig.call(
        rig.owner,
        "import_venue",
        {
            "content": campus_geojson(),
            "venue_id": venue_id,
            "name": name,
            "origin": list(ORIGIN_LON_LAT),
        },
    )


# ---------------------------------------------------------------------------
# 6. What the server lists
# ---------------------------------------------------------------------------


def _references_of(node: Any) -> Iterator[str]:
    """Every ``$ref`` of a JSON Schema, wherever in it it lies."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                yield value
            yield from _references_of(value)
    elif isinstance(node, list):
        for item in node:
            yield from _references_of(item)


def test_the_server_lists_45_tools_once_each_under_valid_schemas(rig: Rig) -> None:
    """Exactly the twenty-two tools of M2, the five of M3 and the eighteen of M4, none named twice.
    Every input schema is an object schema that is itself a valid JSON Schema, whatever it refers
    to is defined in it, and it names as required only arguments it describes."""
    tools = rig.tools()
    by_name = {tool["name"]: tool for tool in tools}

    assert len(tools) == TOOL_COUNT == len(by_name)
    assert set(M3_TOOLS) <= by_name.keys()
    assert [tool["name"] for tool in tools] == sorted(by_name)
    for tool in tools:
        schema = tool["inputSchema"]
        assert tool["description"].strip() and schema["type"] == "object", tool["name"]
        validator_for(schema).check_schema(schema)
        assert set(schema.get("required", ())) <= set(schema["properties"]), tool["name"]
        described = schema["properties"].values()
        assert all(item["description"].strip() for item in described), tool["name"]
        defined = schema.get("$defs", {})
        assert all(
            reference.removeprefix("#/$defs/") in defined for reference in _references_of(schema)
        ), tool["name"]


# ---------------------------------------------------------------------------
# 1. The agent loop over a campus imported from GeoJSON
# ---------------------------------------------------------------------------


class Campus(NamedTuple):
    """What the owner stored for the surveyed campus, and the session opened on it."""

    venue: dict[str, Any]
    stored: dict[str, Any]
    scene: dict[str, Any]
    saved: dict[str, Any]
    session: dict[str, Any]


@pytest.fixture(scope="module")
def campus(rig: Rig) -> Campus:
    """The surveyed campus as an agent stores it: the venue imported from GeoJSON, with its road
    told how fast its walkers go; the scene laid out along the road by ``corridor_handover``; and a
    ``Twin`` session opened on the scene."""
    owner = rig.owner
    venue = import_campus(rig, CAMPUS_ID, "实测园区")
    venue["routes"][0]["default_speed_mps"] = DRIVE_SPEED_MPS
    stored = rig.call(owner, "save_venue", {"venue": venue})
    scene = rig.call(
        owner,
        "assemble_scene",
        {
            "venue": venue,
            "bundle_id": "corridor",
            "name": "中央大道对等切换",
            "template": "corridor_handover",
            "duration_s": CORRIDOR_DURATION_S,
        },
    )
    saved = rig.call(owner, "save_scene", {"bundle": scene})
    session = rig.call(owner, "create_twin_session", {"bundle": scene})
    return Campus(venue, stored, scene, saved, session)


def test_a_geojson_campus_is_imported_stored_assembled_and_opened(rig: Rig, campus: Campus) -> None:
    """The GeoJSON of a survey becomes a ``Twin Venue``: its polygons bodies and its line a road, in
    metres east and north of the origin the agent named. Stored, it takes a scene laid out along
    the road by ``corridor_handover`` — three peer gateways joined by backhaul links, the A3 policy
    over every node and no ``RELAY`` node between them — which is stored and opened as a session."""
    owner = rig.owner
    venue, stored, scene, saved, session = campus
    obstacles, routes = venue["obstacles"], venue["routes"]

    assert [body["obstacle_id"] for body in obstacles] == [
        "obstacle-0001",
        "obstacle-0002",
        "obstacle-0003",
    ]
    assert [body["name"] for body in obstacles] == ["图书馆", "工学楼", "食堂"]
    assert all(body["shape"] == "polygon" and body["position_m"][2] == 0.0 for body in obstacles)
    assert [body["size_m"][2] for body in obstacles] == pytest.approx([24.0, 17.5, 12.0])
    assert [body["material"] for body in obstacles] == ["glass", "concrete", "concrete"]
    assert [body["attenuation_db"] for body in obstacles] == [3.0, 12.0, 12.0]
    assert [len(body["footprint_m"]) for body in obstacles] == [4, 6, 4]
    (road,) = routes
    assert (road["name"], road["closed_loop"]) == ("中央大道", False)
    assert [point[0] for point in road["waypoints_m"]] == pytest.approx(
        [ROAD_X_M[0], 90.0, 180.0, ROAD_X_M[1]], abs=1e-2
    )
    assert venue["bounds_m"][:4] == pytest.approx([-10.0, 280.0, -10.0, 125.0], abs=0.05)
    assert (
        "Origin (lon0, lat0, alt0) = (120.0, 30.0, 0.0)"
        in (venue["coordinate_system"]["origin_note"])
    )
    assert venue["site_boundary"]["has_live_site"] is False

    assert (stored["venue"]["venue_id"], stored["owner_user_id"]) == (CAMPUS_ID, owner.user_id)
    assert stored["venue"]["routes"][0]["default_speed_mps"] == DRIVE_SPEED_MPS

    scenario = scene["scenario"]
    nodes = scenario["nodes"]
    assert scene["venue"] == {
        "venue_id": CAMPUS_ID,
        "version": venue["version"],
        "sha256": stored["sha256"],
    }
    assert scenario["scenario_id"] == "corridor"
    assert scenario["duration_s"] == CORRIDOR_DURATION_S
    assert set(nodes) == GATEWAYS | TERMINALS
    roles = sorted(scenario["node_profiles"][node["profile_id"]]["role"] for node in nodes.values())
    assert roles == ["gateway", "gateway", "gateway", "terminal", "terminal"]
    assert [nodes[f"gw_{at}"]["position_m"][0] for at in range(3)] == pytest.approx(
        [67.5, 135.0, 202.5], abs=1e-2
    )
    backhaul = sorted(
        (link["src_node_id"], link["dst_node_id"])
        for link in scenario["logical_links"].values()
        if link["link_role"] == "relay"
    )
    assert backhaul == [("gw_0", "gw_1"), ("gw_1", "gw_0"), ("gw_1", "gw_2"), ("gw_2", "gw_1")]
    handover = scenario["plugin_bindings"]["handover"]
    assert handover["plugin_id"] == "plugins_examples.handover_a3"
    assert handover["scope"]["all_nodes"] is True
    assert handover["trigger"]["kind"] == "periodic"
    for flow in scenario["traffic_flows"].values():
        assert flow["src_node_id"] in TERMINALS and flow["dst_node_id"] in GATEWAYS

    assert saved["bundle"]["bundle_id"] == "corridor"
    assert saved["owner_user_id"] == owner.user_id
    assert saved["sha256"] == sha256_canonical(TwinSceneBundle.model_validate(scene))
    read = rig.call(
        owner,
        "inspect_scene",
        {"bundle_id": "corridor", "venue_id": CAMPUS_ID, "version": venue["version"]},
    )
    assert read == {"scene": saved, "venue": stored}
    assert (session["owner_user_id"], session["venue"]) == (owner.user_id, scene["venue"])
    assert (session["engine_backend"], session["window_ms"]) == ("python_ref", 100)
    assert (session["latest_edit_seq"], session["base_run_id"]) == (None, None)


def test_the_assembled_scene_is_run_by_the_engine_and_played_back(rig: Rig, campus: Campus) -> None:
    """The scene's scenario is submitted and runs on the reference engine: every packet of both
    terminals arrives, and more hops than packets are made, since a terminal served by a gateway
    other than its destination has its packets carried over the backhaul. Played back, the run
    shows each terminal handed on from one gateway to the next along the road."""
    owner = rig.owner
    scenario = campus.scene["scenario"]

    job = rig.call(owner, "submit_simulation", {"scenario": scenario})
    assert job["job_kind"] == "single_run" and job["submitted_by_user_id"] == owner.user_id
    ended = settled(rig, owner, job["job_id"])
    assert ended["status"] == "succeeded" and ended["error_code"] is None, ended
    run_id = ended["target_ref_id"]
    metrics = ended["result"]["metrics"]
    packets = len(TERMINALS) * RATE_PPS * CORRIDOR_DURATION_S
    assert run_id.startswith("run-") and ended["result"]["run_id"] == run_id
    assert metrics["total_e2e_packets_sent"] == metrics["total_e2e_packets_delivered"] == packets
    assert metrics["e2e_delivery_ratio"] == 1.0 and metrics["failure_reason_counts"] == {}
    assert metrics["total_hop_transmissions"] > packets

    manifest = rig.service.store.get_run_manifest(run_id)
    assert manifest.engine_backend is EngineBackendKind.PYTHON_REF
    assert manifest.metrics_summary == SimulationMetricsSummary.model_validate(metrics)
    assert [locked.plugin_id for locked in manifest.locked_plugins] == [
        "plugins_examples.handover_a3"
    ]
    # The control replay log of the policy is archived in the store under the digest the run names.
    assert manifest.control_replay_log_uri is not None
    replay_log = rig.service.store.verify_file_sha256(
        manifest.control_replay_log_uri, manifest.artifact_checksums["control_replay_log"]
    )
    assert replay_log.is_file()

    meta = rig.call(owner, "playback_query", {"run_id": run_id})
    assert (meta["run_id"], meta["engine_backend"]) == (run_id, "python_ref")
    assert (meta["scenario_id"], meta["duration_s"], meta["window_ms"]) == (
        scenario["scenario_id"],
        CORRIDOR_DURATION_S,
        100,
    )
    assert {node["node_id"] for node in meta["nodes"]} == GATEWAYS | TERMINALS
    frames: list[dict[str, Any]] = []
    at: int | None = 0
    while at is not None:
        page = rig.call(
            owner,
            "playback_query",
            {"run_id": run_id, "mode": "frames", "from_idx": at, "limit": 20},
        )
        frames.extend(page["frames"])
        at = page["next_from_idx"]
    assert page["total_frames"] == len(frames) == meta["frame_count"] == 400
    assert [frame["window_index"] for frame in frames] == list(range(400))
    assert (frames[0]["start_s"], frames[-1]["stop_s"]) == (0.0, CORRIDOR_DURATION_S)
    assert (
        sum(frame["network"]["total_hop_successes"] for frame in frames)
        == metrics["total_hop_successes"]
    )

    served_by: dict[str, set[str]] = {}
    for frame in frames:
        for terminal in frame["terminals"]:
            served_by.setdefault(terminal["node_id"], set()).add(terminal["serving_node_id"])
    # Each terminal is served by every gateway in turn, and ends with the one at the end it
    # walked to.
    assert {terminal: stations == GATEWAYS for terminal, stations in served_by.items()} == {
        "term_0": True,
        "term_1": True,
    }
    last = {item["node_id"]: item["serving_node_id"] for item in frames[-1]["terminals"]}
    assert last == {"term_0": "gw_2", "term_1": "gw_0"}
    handovers = [record for frame in frames for record in frame["handovers"]]
    assert {record["node_id"] for record in handovers} == TERMINALS
    for record in handovers:
        assert record["previous_station_id"] in GATEWAYS
        assert record["target_station_id"] in GATEWAYS - {record["previous_station_id"]}
        assert "A3" in record["reason"]

    detail = rig.call(
        owner,
        "playback_query",
        {"run_id": run_id, "mode": "detail", "window_idx": 300, "node_id": "term_0"},
    )
    assert (detail["window_idx"], detail["node_id"]) == (300, "term_0")
    assert detail["packets"] and {packet["src_node_id"] for packet in detail["packets"]} == {
        "term_0"
    }
    # A packet goes first to the station serving the terminal, which by then is not the gateway
    # its flow ends at.
    assert {packet["dst_node_id"] for packet in detail["packets"]} == {"gw_2"}


def test_a_walk_of_the_campus_is_mapped_taken_in_and_fitted_to_its_coverage(
    rig: Rig, campus: Campus
) -> None:
    """The coverage field of the session's scene is computed over the campus. A walk taken along
    the road, written as its logger wrote it, is mapped into a measured walk whose events the
    validator takes with the map returned beside them, and whose readings all lie where they were
    taken. No tool stores a walk, so the batch is written into the store and the venue is stored
    again under a version that ships it; ``calibrate_field`` then finds what the survey found."""
    owner = rig.owner
    venue, session_id = campus.venue, campus.session["session_id"]
    nodes = campus.scene["scenario"]["nodes"]

    field = rig.call(
        owner,
        "compute_coverage",
        {"venue_id": CAMPUS_ID, "grid": GRID, "session_id": session_id},
    )
    assert (field["venue_id"], field["venue_version"]) == (CAMPUS_ID, venue["version"])
    assert (field["source"], field["metric"], field["unit"]) == (
        "builtin_ray_caster",
        "rsrp_dbm",
        "dBm",
    )
    assert "truncated" not in field
    assert (len(field["values"]), len(field["values"][0])) == (12, 28)
    row = field["values"][round(ROAD_Y_M / GRID_STEP_M)]
    model_dbm = [row[round(east / GRID_STEP_M)] for east in WALK_X_M]
    assert len(set(model_dbm)) == len(WALK_X_M) and max(model_dbm) - min(model_dbm) > 10.0

    gateway_x_m = [nodes[f"gw_{at}"]["position_m"][0] for at in range(3)]
    walk = rig.call(
        owner,
        "map_walk_csv",
        {
            "content": walk_of(model_dbm, gateway_x_m),
            "origin_lon_lat": list(ORIGIN_LON_LAT),
            "node_id_map": NODE_ID_MAP,
        },
    )
    measured_dbm = [round(WALK_SLOPE * model + WALK_OFFSET_DB, 2) for model in model_dbm]
    assert set(walk) == {
        "binding_map",
        "measured_walk",
        "link_rows",
        "data_origin",
        "origin_note",
        "source_sha256",
        "row_count",
        "detected_columns",
    }
    assert walk["row_count"] == len(WALK_X_M)
    assert walk["binding_map"]["raw_to_node_id"] == NODE_ID_MAP
    assert walk["data_origin"]["kind"] == "collected_data"
    assert walk["data_origin"]["note"] == walk["origin_note"]
    assert f"Source SHA-256: {walk['source_sha256']}." in walk["origin_note"]
    cells = [min(range(3), key=lambda at: abs(gateway_x_m[at] - east)) for east in WALK_X_M]
    assert [
        (row["src_node_id"], row["dst_node_id"], row["rsrp_dbm"]) for row in walk["link_rows"]
    ] == [("term_0", f"gw_{at}", power) for at, power in zip(cells, measured_dbm, strict=True)]

    batch = RealtimeEventBatch.model_validate(walk["measured_walk"])
    assert batch.source_kind == "replay" and len(batch.events) == 2 * len(WALK_X_M)
    validator = RealtimeEventValidator(BindingMap.model_validate(walk["binding_map"]))
    read_at = datetime(2026, 12, 29, tzinfo=UTC)
    checked = [
        validator.check(event, index=index, now_utc=read_at)
        for index, event in enumerate(batch.events)
    ]
    accepted = [item for item in checked if isinstance(item, AcceptedRealtimeEvent)]
    assert len(accepted) == len(checked)
    assert {item.node_id for item in accepted} == {"term_0"}
    assert [item.sim_time_s for item in accepted] == [
        2.0 * (index // 2) for index in range(len(accepted))
    ]
    assert {item.status for item in accepted} == {RealtimeEventStatus.STALE}
    # It is the map that lets the events in: under a map that names other objects, the same event
    # is refused.
    stranger = RealtimeEventValidator(BindingMap(raw_to_node_id={"probe-9": "term_9"}))
    unknown = stranger.check(batch.events[0], index=0, now_utc=read_at)
    assert isinstance(unknown, RejectedRealtimeEvent) and unknown.reason == REASON_UNKNOWN_OBJECT

    points = measured_points_of(batch)
    assert [point.rsrp_dbm for point in points] == pytest.approx(measured_dbm)
    assert [value for point in points for value in point.position_m[:2]] == pytest.approx(
        [value for east in WALK_X_M for value in (east, ROAD_Y_M)], abs=0.02
    )

    uri, digest = rig.service.store.put_bytes(
        FIELD_CATEGORY, batch.model_dump_json().encode("utf-8"), ".json"
    )
    reference: dict[str, Any] = {
        "field_id": WALK_ID,
        "name": "中央大道步测",
        "kind": "measured_walk",
        "method": "",
        "uri": uri,
        "artifact_sha256": digest,
        "source_note": walk["data_origin"]["note"],
    }
    revision = {**venue, "version": WALK_VERSION, "precomputed_fields": [reference]}
    shipped = rig.call(owner, "save_venue", {"venue": revision})
    assert shipped["sha256"] != campus.stored["sha256"]
    assert [
        (item["field_id"], item["kind"], item["uri"], item["artifact_sha256"])
        for item in shipped["venue"]["precomputed_fields"]
    ] == [(WALK_ID, "measured_walk", uri, digest)]
    assert rig.call(owner, "inspect_scene", {"venue_id": CAMPUS_ID, "version": WALK_VERSION}) == {
        "venue": shipped
    }

    # The fit is asked of the version that ships the walk. The version that ships none has nothing
    # to fit the field to.
    request = {"venue_id": CAMPUS_ID, "field_id": field["field_id"], "asset_id": WALK_ID}
    unshipped = rig.refused(
        owner,
        "calibrate_field",
        {"request": {**request, "asset_version": venue["version"]}},
        NOT_FOUND,
        404,
    )
    assert unshipped["details"] == {"asset_id": WALK_ID, "venue_id": CAMPUS_ID}

    fitted = rig.call(
        owner,
        "calibrate_field",
        {"request": {**request, "asset_version": WALK_VERSION}},
    )
    assert fitted["field_id"] == field["field_id"]
    assert (fitted["sample_count"], fitted["held_out_count"], fitted["held_out_by"]) == (
        len(WALK_X_M),
        len(WALK_X_M) // 3,
        "group",
    )
    # The line is the one the survey found, to within the hundredth of a decibel its logger
    # writes: the slope to a thousandth, and the intercept to a twentieth of a decibel, which is
    # that hundredth together with the slope's share over the width of the field.
    assert fitted["slope"] == pytest.approx(WALK_SLOPE, abs=1e-3)
    assert fitted["intercept_db"] == pytest.approx(WALK_OFFSET_DB, abs=0.05)
    assert fitted["r_squared"] is not None and fitted["r_squared"] > 1.0 - 1e-5
    assert fitted["mae_db"] < 0.006 and fitted["rmse_db"] < 0.006
    assert fitted["held_out_mae_db"] < 0.006 and fitted["uncalibrated_mae_db"] > 5.0
    assert fitted["measurement_kind"] == "recorded"
    assert fitted["confidence_level"] == "hybrid_calibrated"
    assert fitted["corrected_field_id"] == f"{field['field_id']}-calibrated"
    coverage = rig.service.twin_analyses.coverage
    corrected = coverage.field_of(fitted["corrected_field_id"])
    assert corrected is not None and corrected.source == "measured_calibrated"
    assert corrected.confidence_level is ConfidenceLevel.HYBRID_CALIBRATED
    assert [value for row in corrected.values for value in row] == pytest.approx(
        [
            fitted["slope"] * value + fitted["intercept_db"]
            for row in field["values"]
            for value in row
        ]
    )


def test_the_stations_of_the_session_are_ranked(rig: Rig, campus: Campus) -> None:
    """A recommendation for the session's scene names the stations to leave on, best first. Every
    way of staffing the three stations is considered, and the one with no station covers nothing."""
    recommended = rig.call(
        rig.owner, "recommend_stations", {"request": {"session_id": campus.session["session_id"]}}
    )
    assert recommended["is_estimate"] is True and recommended["recommended"] is not None
    best = recommended["recommended"]
    assert best["station_ids"] and set(best["station_ids"]) <= GATEWAYS
    assert best["coverage_ratio"] == 1.0 and best["feasible"] is True
    candidates = recommended["candidates"]
    assert recommended["combinations_evaluated"] == len(candidates) == 2**3
    scores = [candidate["score"] for candidate in candidates]
    assert scores == sorted(scores, reverse=True) and best["score"] == scores[0]
    bare = next(candidate for candidate in candidates if not candidate["station_ids"])
    assert bare["feasible"] is False and bare["coverage_ratio"] == 0.0


# ---------------------------------------------------------------------------
# 2. The same campus as OpenStreetMap writes it
# ---------------------------------------------------------------------------

#: The campus as OpenStreetMap writes it: two closed ways tagged ``building`` — one by its storeys
#: and one by its height — and a way tagged ``highway``.
OSM_CAMPUS = """<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6" generator="these tests">
  <node id="1" lat="30.0000" lon="120.0000"/>
  <node id="2" lat="30.0000" lon="120.0012"/>
  <node id="3" lat="30.0011" lon="120.0012"/>
  <node id="4" lat="30.0011" lon="120.0000"/>
  <node id="5" lat="30.0002" lon="120.0018"/>
  <node id="6" lat="30.0002" lon="120.0028"/>
  <node id="7" lat="30.0012" lon="120.0028"/>
  <node id="8" lat="30.0012" lon="120.0018"/>
  <node id="9" lat="30.0005" lon="120.0004"/>
  <node id="10" lat="30.0006" lon="120.0016"/>
  <node id="11" lat="30.0005" lon="120.0026"/>
  <node id="12" lat="30.0009" lon="120.0032"/>
  <way id="10">
    <nd ref="1"/><nd ref="2"/><nd ref="3"/><nd ref="4"/><nd ref="1"/>
    <tag k="building" v="yes"/>
    <tag k="name" v="理工楼"/>
    <tag k="building:levels" v="6"/>
    <tag k="building:material" v="brick"/>
  </way>
  <way id="11">
    <nd ref="5"/><nd ref="6"/><nd ref="7"/><nd ref="8"/><nd ref="5"/>
    <tag k="building" v="university"/>
    <tag k="name" v="报告厅"/>
    <tag k="height" v="15.5"/>
  </way>
  <way id="12">
    <nd ref="9"/><nd ref="10"/><nd ref="11"/><nd ref="12"/>
    <tag k="highway" v="service"/>
    <tag k="name" v="环路"/>
  </way>
</osm>
"""
#: The campus of the OSM document, as its venue is named in the store.
OSM_CAMPUS_ID = "osm-campus"


def test_an_osm_campus_is_imported_assembled_opened_and_run(rig: Rig) -> None:
    """The same loop over an OSM document: imported by naming its format, stored, assembled by
    ``campus_grid`` — four gateways across the campus and six terminals that walk its road —
    stored, opened as a ``Twin`` session and run on the reference engine."""
    owner = rig.owner
    venue = rig.call(
        owner,
        "import_venue",
        {
            "content": OSM_CAMPUS,
            "fmt": "osm_xml",
            "venue_id": OSM_CAMPUS_ID,
            "name": "环路园区",
            "origin": list(ORIGIN_LON_LAT),
        },
    )
    hall, lecture = venue["obstacles"]
    assert [body["obstacle_id"] for body in venue["obstacles"]] == [
        "obstacle-0001",
        "obstacle-0002",
    ]
    assert [body["name"] for body in (hall, lecture)] == ["理工楼", "报告厅"]
    assert [body["size_m"][2] for body in (hall, lecture)] == pytest.approx([21.0, 15.5])
    assert [body["material"] for body in (hall, lecture)] == ["brick", "concrete"]
    assert [body["attenuation_db"] for body in (hall, lecture)] == [12.0, 12.0]
    (road,) = venue["routes"]
    assert (road["name"], road["closed_loop"], len(road["waypoints_m"])) == ("环路", False, 4)

    stored = rig.call(owner, "save_venue", {"venue": venue})
    scene = rig.call(
        owner,
        "assemble_scene",
        {"venue": venue, "bundle_id": "grid", "name": "环路园区网格", "template": "campus_grid"},
    )
    scenario = scene["scenario"]
    nodes = scenario["nodes"]
    assert scene["venue"]["sha256"] == stored["sha256"]
    assert set(nodes) == {"gw_0", "gw_1", "gw_2", "gw_3"} | {f"term_{at}" for at in range(6)}
    assert [nodes[f"gw_{at}"]["position_m"][2] for at in range(4)] == [15.0] * 4
    walkers = [nodes[f"term_{at}"] for at in range(6)]
    assert {
        scenario["node_profiles"][node["profile_id"]]["mobility"]["type"] for node in walkers
    } == {"mob.waypoints.v1"}
    rig.call(owner, "save_scene", {"bundle": scene})
    session = rig.call(owner, "create_twin_session", {"bundle": scene})
    assert (session["owner_user_id"], session["venue"]) == (owner.user_id, scene["venue"])

    job = rig.call(owner, "submit_simulation", {"scenario": scenario})
    ended = settled(rig, owner, job["job_id"])
    assert ended["status"] == "succeeded" and ended["error_code"] is None, ended
    metrics = ended["result"]["metrics"]
    assert metrics["total_e2e_packets_sent"] == 6 * RATE_PPS * scenario["duration_s"]
    assert metrics["total_e2e_packets_delivered"] == metrics["total_e2e_packets_sent"]
    meta = rig.call(owner, "playback_query", {"run_id": ended["target_ref_id"]})
    assert (meta["frame_count"], meta["scenario_id"]) == (100, scenario["scenario_id"])


#: Two ways a document asks more of a parser than to read it: to open a file of the host for an
#: external entity, and to expand an entity of its own. Each is the declaration that goes in front
#: of the document's root element and the name of the entity it asks for.
XXE_DECLARATIONS = {
    "external": ('<!DOCTYPE osm [<!ENTITY secret SYSTEM "file:///etc/passwd">]>', "secret"),
    "internal": ('<!DOCTYPE osm [<!ENTITY note "read, and read again">]>', "note"),
}


@pytest.mark.parametrize("kind", sorted(XXE_DECLARATIONS))
def test_an_osm_document_that_declares_an_entity_is_refused_before_it_is_parsed(
    rig: Rig, kind: str
) -> None:
    """An OSM document that declares a doctype or an entity is refused with a 400 that says why,
    and nothing of it is stored: the parser is never given such a document, so no file of the host
    is ever opened for an entity and no entity is ever expanded."""
    declaration, entity = XXE_DECLARATIONS[kind]
    document = OSM_CAMPUS.replace(
        '<osm version="0.6"', f'{declaration}\n<osm version="0.6"', 1
    ).replace('v="理工楼"', f'v="&{entity};"', 1)
    assert "<!DOCTYPE" in document and f"&{entity};" in document

    refused = rig.refused(
        rig.owner,
        "import_venue",
        {
            "content": document,
            "fmt": "osm_xml",
            "venue_id": "entity-campus",
            "name": "实体园区",
        },
        NOT_VALID,
        400,
    )

    assert refused["details"]["reason"] == "xml_entity_forbidden"
    assert rig.call(rig.owner, "list_venues", {"venue_id": "entity-campus"})["venues"] == []


# ---------------------------------------------------------------------------
# 3. The Live Site of a venue
# ---------------------------------------------------------------------------

#: The campus with a ``Live Site``, as its venue is named in the store, and the station its site
#: locks: the first gateway the template lays along the road.
LOCKED_CAMPUS_ID = "locked-campus"
LOCKED_STATION = "gw_0"
BOUNDARY_STATEMENT = "the west station belongs to the site"
#: An edit nobody may make: the station of the ``Live Site`` is moved.
MOVE_STATION: dict[str, Any] = {
    "target_kind": "node",
    "target_id": LOCKED_STATION,
    "field": "position_m",
    "value": [61.0, ROAD_Y_M, 15.0],
}
#: An edit nobody may make: the station of the ``Live Site`` is switched off.
SWITCH_OFF_STATION: dict[str, Any] = {
    "target_kind": "node",
    "target_id": LOCKED_STATION,
    "field": "enabled",
    "value": False,
}
#: An edit anybody may make: a terminal of the road is set down ten metres further along it.
MOVE_TERMINAL: dict[str, Any] = {
    "target_kind": "node",
    "target_id": "term_0",
    "field": "position_m",
    "value": [10.0, ROAD_Y_M, 1.5],
}


class LockedSite(NamedTuple):
    """What the owner stored for the campus whose ``Live Site`` locks a station, and the session
    opened on its scene."""

    venue: dict[str, Any]
    scene: dict[str, Any]
    session_id: str


def edit_of(session_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """The first edit of the session ``session_id``, carrying ``patch`` alone."""
    return {
        "session_id": session_id,
        "edit_seq": 1,
        "base_run_id": "run-not-made",
        "edit_time_s": 0.5,
        "delta_patch": [patch],
    }


def sessions_of(rig: Rig, who: UserRecord) -> set[str]:
    """The sessions ``who`` has opened, read from the store and not through a tool."""
    return {opened.session_id for opened in rig.service.twin.list_sessions(who)}


@pytest.fixture(scope="module")
def locked_site(rig: Rig) -> LockedSite:
    """A campus whose ``Live Site`` locks a station, as the owner stores it and opens it.

    A venue that locks a node names the factory default of its site by a digest, or no scene is
    taken for it at all; the digest is that of the site as the assembled scene has it. So the scene
    is assembled once to take the digest, the venue is stored with it, and the scene is assembled
    again in the stored venue, stored, and opened.
    """
    owner = rig.owner
    imported = import_campus(rig, LOCKED_CAMPUS_ID, "锁定的园区")
    boundary: dict[str, Any] = {
        "has_live_site": True,
        "locked_node_ids": [LOCKED_STATION],
        "locked_obstacle_ids": [],
        "boundary_statement": BOUNDARY_STATEMENT,
        "factory_default_snapshot_sha256": None,
    }
    declared = {**imported, "site_boundary": boundary}
    assembling: dict[str, Any] = {
        "bundle_id": "locked-corridor",
        "name": "锁定园区的中央大道",
        "template": "corridor_handover",
    }
    first = rig.call(owner, "assemble_scene", {**assembling, "venue": declared})
    state = live_site_state(
        TwinVenue.model_validate(declared), TwinSceneBundle.model_validate(first)
    )
    venue = {
        **declared,
        "site_boundary": {**boundary, "factory_default_snapshot_sha256": sha256_canonical(state)},
    }
    rig.call(owner, "save_venue", {"venue": venue})
    scene = rig.call(owner, "assemble_scene", {**assembling, "venue": venue})
    rig.call(owner, "save_scene", {"bundle": scene})
    session = rig.call(owner, "create_twin_session", {"bundle": scene})
    return LockedSite(venue, scene, session["session_id"])


def test_the_live_site_is_kept_by_the_scene_and_never_edited(
    rig: Rig, locked_site: LockedSite
) -> None:
    """The scene assembled in a venue with a ``Live Site`` holds the station the site locks, where
    the site has it, and a session is opened on it. From then on the station is read and never
    changed: to move it or to switch it off is refused at the site's boundary, whether the edit is
    only estimated or is taken, while the same edit made to a terminal of the scene is estimated.
    Nothing of what was refused reaches the session."""
    owner = rig.owner
    venue, scene, session_id = locked_site
    boundary = venue["site_boundary"]
    nodes = scene["scenario"]["nodes"]

    assert boundary["has_live_site"] is True
    assert boundary["locked_node_ids"] == [LOCKED_STATION]
    assert scene["scenario"]["node_profiles"][nodes[LOCKED_STATION]["profile_id"]]["role"] == (
        "gateway"
    )
    assert nodes[LOCKED_STATION]["position_m"] == pytest.approx([67.5, ROAD_Y_M, 15.0], abs=1e-2)
    assert rig.service.twin.get_session(owner, session_id).venue == TwinVenueRef.model_validate(
        scene["venue"]
    )

    for mode in ("estimate", "recompute"):
        for patch in (MOVE_STATION, SWITCH_OFF_STATION):
            edit = {"session_id": session_id, "mode": mode, "edit": edit_of(session_id, patch)}
            refused = rig.refused(owner, "edit_scene", edit, LIVE_SITE, 403)
            assert refused["details"] == {
                "venue_id": LOCKED_CAMPUS_ID,
                "reason": "live_site_changed",
                "violations": [f"node {LOCKED_STATION!r}"],
            }
    estimate = rig.call(
        owner, "edit_scene", {"session_id": session_id, "edit": edit_of(session_id, MOVE_TERMINAL)}
    )
    assert estimate["is_estimate"] is True and estimate["session_id"] == session_id

    # The session took none of it: it has no edit, and no job was queued for one.
    assert rig.service.twin.get_session(owner, session_id).latest_edit_seq is None
    rig.refused(owner, "edit_scene", {"session_id": session_id, "mode": "status"}, NOT_FOUND, 404)
    # Nor is the station ever offered to be switched off.
    named = rig.refused(
        owner,
        "recommend_stations",
        {"request": {"session_id": session_id, "candidate_station_ids": [LOCKED_STATION]}},
        LIVE_SITE,
        403,
    )
    assert named["details"]["reason"] == "live_site_changed"
    assert named["details"]["violations"] == [LOCKED_STATION]
    recommended = rig.call(owner, "recommend_stations", {"request": {"session_id": session_id}})
    assert recommended["recommended"] is not None
    assert all(LOCKED_STATION in item["station_ids"] for item in recommended["candidates"])


def test_a_scene_that_leaves_out_the_live_site_is_refused_and_stored_nowhere(
    rig: Rig, locked_site: LockedSite
) -> None:
    """A scene that leaves the locked station out changes what belongs to the ``Live Site``: the
    library refuses to keep it and no session is opened on it, and the library holds afterwards
    exactly what it held before. Another user is not told that the site's scene is there — a
    session asked on it is not found for them — while an Administrator opens a session on the
    scene as its owner does."""
    owner, other = rig.owner, rig.other
    _, scene, session_id = locked_site
    nodes = scene["scenario"]["nodes"]
    without: dict[str, Any] = {
        **scene,
        "bundle_id": "a-scene-without-its-station",
        "scenario": {
            **scene["scenario"],
            "nodes": {key: node for key, node in nodes.items() if key != LOCKED_STATION},
        },
    }
    scenes_before = rig.call(owner, "list_scenes", {"venue_id": LOCKED_CAMPUS_ID})["bundles"]
    sessions_before = sessions_of(rig, owner)

    for name, arguments in (
        ("save_scene", {"bundle": without}),
        ("create_twin_session", {"bundle": without}),
    ):
        refused = rig.refused(owner, name, arguments, LIVE_SITE, 403)
        assert refused["details"]["reason"] == "live_site_changed"
        assert refused["details"]["venue_id"] == LOCKED_CAMPUS_ID
        assert any(LOCKED_STATION in item for item in refused["details"]["violations"])

    assert rig.call(owner, "list_scenes", {"venue_id": LOCKED_CAMPUS_ID})["bundles"] == (
        scenes_before
    )
    assert sessions_of(rig, owner) == sessions_before
    rig.refused(other, "create_twin_session", {"bundle": scene}, NOT_FOUND, 404)
    opened = rig.call(rig.admin, "create_twin_session", {"bundle": scene})
    assert opened["venue"] == scene["venue"] and opened["session_id"] != session_id


# ---------------------------------------------------------------------------
# 4. An experiment swept over an assembled scene
# ---------------------------------------------------------------------------

#: Two parameters of the corridor scene, by the paths an experiment sweeps, and the values each
#: takes.
EXPONENT = "environment.propagation.params.exponent"
FLOW_RATE = "traffic_flows.flow-0.model.params.rate_pps"
EXPONENTS = (2.5, 3.2)
FLOW_RATES = (10.0, 40.0)
SEEDS = (7, 8)
#: How long each run of the experiment lasts, in seconds.
SWEEP_DURATION_S = 5.0


class Swept(NamedTuple):
    """An experiment of the owner's that ran to its end: its id and the job that ran it."""

    experiment_id: str
    job_id: str
    scenario_id: str


@pytest.fixture(scope="module")
def swept(rig: Rig, campus: Campus) -> Swept:
    """An experiment over the corridor scene, assembled in the surveyed campus: its path-loss
    exponent and the rate of one of its flows are swept, and the sweep is repeated for two seeds.
    It is submitted through the tool an agent submits with, and waited for through the tool an
    agent waits with."""
    owner = rig.owner
    scene = rig.call(
        owner,
        "assemble_scene",
        {
            "venue": campus.venue,
            "bundle_id": "swept-corridor",
            "name": "扫参的中央大道",
            "template": "corridor_handover",
            "duration_s": SWEEP_DURATION_S,
        },
    )
    experiment_id = "corridor-sweep"
    job = rig.call(
        owner,
        "submit_experiment",
        {
            "experiment": {
                "experiment_id": experiment_id,
                "scenario": scene["scenario"],
                "sweep_params": {EXPONENT: list(EXPONENTS), FLOW_RATE: list(FLOW_RATES)},
                "seed_list": list(SEEDS),
            }
        },
    )
    ended = settled(rig, owner, job["job_id"])
    assert ended["status"] == "succeeded" and ended["target_ref_id"] == experiment_id, ended
    return Swept(experiment_id, job["job_id"], scene["scenario"]["scenario_id"])


def test_an_experiment_sweeps_the_scene_and_its_variants_are_read_with_what_they_measured(
    rig: Rig, swept: Swept
) -> None:
    """The experiment runs its scene once for each point of the sweep and for each seed: eight runs
    by one job. ``experiment_detail`` gives every variant in the order the sweep expands, with the
    run it made and what that run measured, and the measurements follow the swept values."""
    owner = rig.owner
    variants_count = len(EXPONENTS) * len(FLOW_RATES) * len(SEEDS)

    ended = rig.call(owner, "wait_for_job", {"job_id": swept.job_id, "timeout_s": 60.0})
    assert ended["timed_out"] is False and ended["job"]["job_kind"] == "experiment"
    assert ended["job"]["submitted_by_user_id"] == owner.user_id
    assert ended["job"]["result"]["run_count"] == variants_count

    detail = rig.call(owner, "experiment_detail", {"experiment_id": swept.experiment_id})
    assert ExperimentDetail.model_validate(detail).model_dump(mode="json") == detail
    assert (detail["status"], detail["submitted_by_user_id"]) == ("succeeded", owner.user_id)
    assert (detail["scenario_id"], detail["run_count"], detail["succeeded_run_count"]) == (
        swept.scenario_id,
        variants_count,
        variants_count,
    )
    variants = detail["variants"]
    assert [variant["variant_id"] for variant in variants] == [
        f"{swept.experiment_id}#v{index:04d}" for index in range(variants_count)
    ]
    # The sweep expands in a fixed order: its parameters by path, the values as each is listed,
    # and the seeds as listed inside every point of it.
    expansion = [
        ({EXPONENT: exponent, FLOW_RATE: rate}, seed)
        for exponent in EXPONENTS
        for rate in FLOW_RATES
        for seed in SEEDS
    ]
    assert [(variant["sweep_values"], variant["seed"]) for variant in variants] == expansion
    assert len({variant["run_id"] for variant in variants}) == variants_count

    by_point: dict[tuple[float, float, int], dict[str, Any]] = {}
    for variant in variants:
        assert (variant["status"], variant["error"]) == ("succeeded", None)
        manifest = rig.service.store.get_run_manifest(variant["run_id"])
        assert manifest.experiment_id == swept.experiment_id
        assert manifest.metrics_summary == SimulationMetricsSummary.model_validate(
            variant["metrics"]
        )
        point = (
            variant["sweep_values"][EXPONENT],
            variant["sweep_values"][FLOW_RATE],
            variant["seed"],
        )
        by_point[point] = variant
    for rate in FLOW_RATES:
        for seed in SEEDS:
            gentle = by_point[(EXPONENTS[0], rate, seed)]["metrics"]
            steep = by_point[(EXPONENTS[1], rate, seed)]["metrics"]
            # The swept rate reaches the runs, and the flow that is not swept is left alone.
            sent = (RATE_PPS + rate) * SWEEP_DURATION_S
            assert gentle["total_e2e_packets_sent"] == steep["total_e2e_packets_sent"] == sent
            assert gentle["total_e2e_packets_delivered"] == sent
            # So does the swept exponent: over the same distance the path loses less.
            assert gentle["mean_sinr_db"] > steep["mean_sinr_db"]


def test_an_experiment_is_not_found_by_another_user_and_is_read_by_an_administrator(
    rig: Rig, swept: Swept
) -> None:
    """Another user is answered as for an experiment that was never run — a 404 that says nothing
    of whose it is — both by the tool that reads an experiment and by the tool that waits for the
    job that ran it. An Administrator reads what the owner reads."""
    other, admin = rig.other, rig.admin
    job = rig.service.store.newest_experiment_job(swept.experiment_id)
    assert job is not None

    theirs = rig.refused(
        other, "experiment_detail", {"experiment_id": swept.experiment_id}, NOT_FOUND, 404
    )
    nowhere = rig.refused(
        other, "experiment_detail", {"experiment_id": "experiment-nowhere"}, NOT_FOUND, 404
    )
    assert theirs["details"] == {"experiment_id": swept.experiment_id}
    assert theirs["hint"] == nowhere["hint"]
    assert (
        theirs["message"].replace(swept.experiment_id, "experiment-nowhere") == nowhere["message"]
    )
    rig.refused(other, "wait_for_job", {"job_id": job.job_id, "timeout_s": 1.0}, NOT_FOUND, 404)
    shown = json.dumps(theirs)
    assert rig.owner.user_id not in shown and rig.owner.username not in shown

    read = rig.call(admin, "experiment_detail", {"experiment_id": swept.experiment_id})
    assert read == rig.call(rig.owner, "experiment_detail", {"experiment_id": swept.experiment_id})
    assert len(read["variants"]) == len(EXPONENTS) * len(FLOW_RATES) * len(SEEDS)


# ---------------------------------------------------------------------------
# 5. A satellite steered across a pass, and the dish that follows it
# ---------------------------------------------------------------------------

#: Where the station of the pass stands on Earth: the park.
PARK = (30.0, 120.0)
#: How high the satellite flies above the ground.
ALTITUDE_M = 550_000.0
#: The least elevation at which a station of the constellation follows a satellite.
MINIMUM_ELEVATION_DEG = 10.0
#: When, in seconds into the run, the satellite passes over the park, and how long the run is: the
#: whole pass lies within it.
ZENITH_AT_S = 300.0
PASS_DURATION_S = 600.0
#: When the pass is read: as the satellite passes over the park, and 150 and 270 seconds either
#: side of that moment.
PASS_S = tuple(ZENITH_AT_S + offset for offset in (-270.0, -150.0, 0.0, 150.0, 270.0))
#: The phase at which the satellite starts the run, so that it passes over the park at
#: :data:`ZENITH_AT_S`: it is behind the park's latitude by the angle the satellite travels in
#: that time. The plane of its orbit is put ahead of the park's meridian by the angle the Earth
#: turns through in that time, since a plane fixed in the sky turns westwards in the frame fixed
#: to the Earth.
RISE_PHASE_DEG = PARK[0] - math.degrees(mean_motion_radps(ALTITUDE_M)) * ZENITH_AT_S
OVERHEAD_RAAN_DEG = PARK[1] + math.degrees(EARTH_ANGULAR_VELOCITY_RADPS) * ZENITH_AT_S
#: How far a beam may be tilted from the nadir to reach the target. From 550 km a place on the
#: ground stands at most 67° off the nadir, so this reaches the target wherever it is in sight.
REACH_DEG = 80.0
#: A gain at which a place is taken to stand on the axis of a beam, in decibels.
AXIS_TOLERANCE_DB = 1e-6
#: The dish of the station: its greatest gain in dBi, and its half-power beamwidth in degrees.
DISH_GAIN_DB = 40.0
DISH_BEAMWIDTH_DEG = 0.2
#: What a dish gives that follows no satellite.
NO_GAIN = float("-inf")
#: ``(center, width)`` of the service link, in S band, and of the feeder link, in Ka band.
S_BAND = (2e9, 20e6)
KA_BAND = (20e9, 100e6)
#: The constellation of the pass, as a scenario names it.
CONSTELLATION_REF = "pass-orbit@1.0.0"

#: What the channel reads for one link between the ground and the satellite at one instant:
#: whether the satellite serves the ground node, its gain towards it on transmit and on receive,
#: and the loss of the link in S band.
Reading = tuple[bool, float, float, float]


def _model(kind: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=kind, version="1.0.0", params=params)


def _radio(interface_id: str, band: tuple[float, float]) -> RadioInterfaceSpec:
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=band[0],
        bandwidth_hz=band[1],
        tx_power_dbm=20.0,
        antenna=_model("ant.isotropic.v1"),
        protocol_stack=_model("mac.tdma.v1"),
    )


def _in_the_parks_frame(place: Vector) -> tuple[float, float, float]:
    """A place in the frame fixed to the Earth, in the metres of the scenario: east, north and up
    from the park."""
    local = to_local_frame(place, *PARK)
    return (float(local[0]), float(local[1]), float(local[2]))


def target_of_the_pass() -> Vector:
    """A place on the ground, south of the park on its meridian, from which a satellite over the
    park is seen at 30° of elevation: 52.9° off its nadir, where no beam that lies about the nadir
    reaches.

    By the law of sines in the triangle of the satellite, the place and the centre of the Earth,
    ``(R + h)·sin θ = R·cos(el)`` with ``θ`` the angle off the nadir, so the angle at the centre of
    the Earth is ``90° − el − θ``.
    """
    seen_at_deg = 30.0
    off_nadir = math.asin(
        EARTH_RADIUS_M * math.cos(math.radians(seen_at_deg)) / (EARTH_RADIUS_M + ALTITUDE_M)
    )
    return ground_position_m(PARK[0] - (90.0 - seen_at_deg - math.degrees(off_nadir)), PARK[1])


class Overpass(NamedTuple):
    """A world of the reference engine under the channel of TR 38.811: one satellite, the station
    at the park that follows it, and the target the satellite is steered at."""

    world: SimulationWorld
    links: NtnLinks
    satellite: InterfaceRuntime
    station: InterfaceRuntime
    target: InterfaceRuntime

    def reading(self, ground: InterfaceRuntime, at_s: float) -> Reading:
        """What the channel reads for ``ground`` under the satellite at ``at_s``."""
        satellite = self.satellite
        return (
            self.links.serves(ground, satellite, at_s),
            self.links.satellite_gain_db(ground, satellite, at_s, receiving=False),
            self.links.satellite_gain_db(ground, satellite, at_s, receiving=True),
            self.links.loss_db(ground, satellite, at_s, frequency_hz=S_BAND[0]),
        )

    def dish_gain_db(self, at_s: float, *, pointing_error_deg: float = 0.0) -> float:
        """The gain of the station's dish towards the satellite at ``at_s``."""
        return self.links.feeder_tracking_gain_db(
            self.station,
            self.satellite,
            at_s,
            max_gain_db=DISH_GAIN_DB,
            half_power_beamwidth_deg=DISH_BEAMWIDTH_DEG,
            pointing_error_deg=pointing_error_deg,
        )

    def elevation_of(self, ground_id: str, at_s: float) -> float:
        """How high the satellite stands above ``ground_id`` at ``at_s``, as the world sees it."""
        return self.world.satellites.observation_of(ground_id, "sat-1", at_s).elevation_deg


def overpass() -> Overpass:
    """A world under the channel of TR 38.811, built as the engine builds one.

    A satellite starts the run south of the park and travels north over it. A ``Feeder Station``
    stands at the park, joined to the satellite by a ``Feeder Link``; a ``Terminal Node`` stands
    at the target, joined to it by a ``Service Link``.
    """
    sky = Constellation(
        constellation_id="pass-orbit",
        version="1.0.0",
        name="过境星座",
        service_band="S",
        feeder_band="Ka",
        shells=(
            OrbitalShell.model_validate(
                {
                    "shell_id": "polar",
                    "altitude_km": ALTITUDE_M / 1000.0,
                    "inclination_deg": 90.0,
                    "plane_count": 1,
                    "satellites_per_plane": 1,
                    "raan_offset_deg": OVERHEAD_RAAN_DEG,
                    "phase_offset_deg": RISE_PHASE_DEG,
                }
            ),
        ),
    )
    satellite_radios = {LinkRole.SERVICE: "service", LinkRole.FEEDER: "feeder"}
    links: dict[str, LogicalLinkSpec] = {}
    for ground_id, role in (("station", LinkRole.FEEDER), ("target", LinkRole.SERVICE)):
        satellite_radio = satellite_radios[role]
        for source, source_radio, destination, destination_radio in (
            ("sat-1", satellite_radio, ground_id, "rf0"),
            (ground_id, "rf0", "sat-1", satellite_radio),
        ):
            links[f"{source}>{destination}"] = LogicalLinkSpec(
                link_id=f"{source}>{destination}",
                src_node_id=source,
                src_interface_id=source_radio,
                dst_node_id=destination,
                dst_interface_id=destination_radio,
                link_role=role,
            )
    still = _model("mob.static.v1")
    spec = ScenarioSpec(
        scenario_id="steered-pass",
        duration_s=PASS_DURATION_S,
        environment=EnvironmentSpec(propagation=_model("prop.ntn_38_811.v1")),
        node_profiles={
            "station": NodeProfile(
                profile_id="station",
                role=NodeRole.GATEWAY,
                mobility=still,
                interfaces=(_radio("rf0", KA_BAND),),
            ),
            "terminal": NodeProfile(
                profile_id="terminal",
                role=NodeRole.TERMINAL,
                mobility=still,
                interfaces=(_radio("rf0", S_BAND),),
            ),
            "satellite": NodeProfile(
                profile_id="satellite",
                role=NodeRole.SATELLITE,
                mobility=_model("mob.orbit.v1"),
                interfaces=(_radio("service", S_BAND), _radio("feeder", KA_BAND)),
            ),
        },
        nodes={
            "sat-1": HeterogeneousNodeSpec(
                node_id="sat-1",
                profile_id="satellite",
                orbit=OrbitSlot(shell_id="polar", plane_index=0, satellite_index=0),
            ),
            "station": HeterogeneousNodeSpec(
                node_id="station",
                profile_id="station",
                position_m=_in_the_parks_frame(ground_position_m(*PARK)),
            ),
            "target": HeterogeneousNodeSpec(
                node_id="target",
                profile_id="terminal",
                position_m=_in_the_parks_frame(target_of_the_pass()),
            ),
        },
        logical_links=links,
    ).model_copy(update={"constellation_ref": CONSTELLATION_REF})
    manifest = reference_capability_manifest()
    plan = compile_scenario(
        spec, manifest, constellations={(sky.constellation_id, sky.version): sky}
    )
    world = SimulationWorld(
        plan,
        irs=LoadedIrs(),
        seed=spec.base_seed,
        phy=PhyConfig(),
        knobs={knob.knob_id: knob for knob in manifest.knobs},
        coupling_refresh_interval_s=0.1,
    )
    by_target = world.by_target
    return Overpass(
        world,
        NtnLinks(world, NtnPropagation()),
        by_target["iface:sat-1:service"],
        by_target["iface:station:rf0"],
        by_target["iface:target:rf0"],
    )


@pytest.fixture(scope="module")
def sky() -> Overpass:
    """The pass, built once as the engine builds a world, with the channel read over it."""
    return overpass()


def test_a_steered_satellite_serves_an_off_nadir_target_across_a_pass(sky: Overpass) -> None:
    """The target stands south of the park, where no beam that lies about the nadir of a satellite
    over the park reaches. As the satellite flies from the south over the park and on north, the
    target is in sight of it — at or above the constellation's least elevation — at the first three
    readings of the pass, and below that elevation at the last two.

    With the beams about the nadir the target is served at none of the readings. Steered at it,
    the satellite serves the target at its greatest gain at every reading where the target is in
    sight, and at none where it is not. With the target taken away, every reading is the one made
    before the target was set, to the last bit."""
    world, links = sky.world, sky.links
    satellite, target = sky.satellite, sky.target
    assert world.plan.constellation is not None
    layout = layout_of(world.plan.constellation, ALTITUDE_M / 1000.0, band="S")
    in_sight = [
        at_s for at_s in PASS_S if sky.elevation_of("target", at_s) >= MINIMUM_ELEVATION_DEG
    ]
    before = {at_s: sky.reading(target, at_s) for at_s in PASS_S}

    assert in_sight == list(PASS_S[:3])
    # Over the park, the satellite is seen from the target at 30° of elevation.
    assert sky.elevation_of("target", PASS_S[2]) == pytest.approx(30.0, abs=1e-6)
    assert sky.elevation_of("station", PASS_S[2]) == pytest.approx(90.0, abs=1e-3)
    # About the nadir the beams miss the target at every reading: it is in no beam of the
    # satellite, the satellite does not serve it, and its link has an infinite loss.
    for at_s in in_sight:
        assert world.satellites.observation_of("target", "sat-1", at_s).beam is None
    assert [reading[0] for reading in before.values()] == [False] * len(PASS_S)
    assert [reading[3] for reading in before.values()] == [math.inf] * len(PASS_S)

    links.set_beam_target(
        satellite.node.node_id,
        world.satellites.ground_position_m("target", 0.0),
        max_off_nadir_deg=REACH_DEG,
    )

    for at_s in in_sight:
        served, tx_gain, rx_gain, loss = sky.reading(target, at_s)
        assert served is True and math.isfinite(loss)
        assert tx_gain == pytest.approx(layout.tx_max_gain_db, abs=AXIS_TOLERANCE_DB)
        assert rx_gain == pytest.approx(layout.rx_max_gain_db, abs=AXIS_TOLERANCE_DB)
    # Below the constellation's least elevation the satellite does not serve the target, steered
    # or not.
    for at_s in PASS_S[len(in_sight) :]:
        assert sky.reading(target, at_s)[0] is False

    links.set_beam_target(satellite.node.node_id, None)

    assert {at_s: sky.reading(target, at_s) for at_s in PASS_S} == before


def test_the_dish_of_the_station_follows_the_satellite_across_the_pass(sky: Overpass) -> None:
    """The station at the park follows the satellite with a dish of 40 dBi and a beamwidth of a
    fifth of a degree.

    It follows the satellite from the constellation's least elevation upwards. Across the pass —
    below that elevation at the first reading and the last, and over the park between — its gain is
    that of a dish pointed exactly at the satellite wherever it follows, and no gain at all where
    it does not. With its pointing out by half a beamwidth, it gives half the power."""
    elevations = [sky.elevation_of("station", at_s) for at_s in PASS_S]

    # The pass: the satellite stands below the least elevation at the first reading and the last,
    # and at the park's zenith between them.
    assert [elevation >= MINIMUM_ELEVATION_DEG for elevation in elevations] == [
        False,
        True,
        True,
        True,
        False,
    ]
    assert elevations[2] == pytest.approx(90.0, abs=1e-3) and max(elevations) == elevations[2]

    assert [sky.dish_gain_db(at_s) for at_s in PASS_S] == [
        NO_GAIN,
        DISH_GAIN_DB,
        DISH_GAIN_DB,
        DISH_GAIN_DB,
        NO_GAIN,
    ]
    half_power = sky.dish_gain_db(PASS_S[2], pointing_error_deg=DISH_BEAMWIDTH_DEG / 2.0)
    assert half_power == pytest.approx(DISH_GAIN_DB - 3.0, abs=0.02)
