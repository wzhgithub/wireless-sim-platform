"""The discovery and scene tools of the MCP server (M2-T02), at the seams an agent reaches.

Every call goes through the real :meth:`McpServer.handle_message` to a real
:class:`~wsim.gateway.GatewayService` over a real store, with three accounts signed in through
the gateway itself: ``owner``, ``other`` and ``admin``. Nothing of the gateway is doubled.

The matrix: the eleven tools and their schemas; what each lists or reads; what is refused as a
malformed argument (400, never an internal error); what the gateway refuses on behalf of another
``User`` (404, with nothing of theirs in the answer) or of a ``Live Site`` (403); and the context
budget.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from typing import Any, NamedTuple
from uuid import uuid4

import pytest

from wsim.contracts import (
    EngineBackendKind,
    JobStatus,
    PrimitiveCategory,
    TwinSceneBundle,
    TwinVenue,
    sha256_canonical,
)
from wsim.gateway import GatewayService
from wsim.gateway.constellation_view import list_constellations
from wsim.mcp import DEFAULT_MAX_RESPONSE_BYTES, McpContext, McpServer
from wsim.mcp.tools_scene import register_scene_tools
from wsim.scheduler import official_plugins
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord
from wsim.twin.live import live_site_state

#: The eleven tools, in the order ``tools/list`` names them: by name.
SCENE_TOOLS = (
    "edit_scene",
    "host_capabilities",
    "inspect_scene",
    "list_constellations",
    "list_plugins",
    "list_primitives",
    "list_scenes",
    "list_venues",
    "save_scene",
    "save_venue",
    "validate_scene",
)

#: What each tool needs, and nothing more: every other argument may be left out or null.
REQUIRED: dict[str, frozenset[str]] = {
    "edit_scene": frozenset({"session_id"}),
    "save_scene": frozenset({"bundle"}),
    "save_venue": frozenset({"venue"}),
    "validate_scene": frozenset({"scenario"}),
}

#: The Twin Venues and the scenes the platform ships, as the gateway seeds them into its store.
SHIPPED_VENUES = {
    "campus-binjiang",
    "campus-small",
    "campus-walk",
    "lab-studio",
    "factory-demo",
    "high-speed-hetero",
}
SHIPPED_SCENES = {
    "campus-binjiang-uplink-grant",
    "campus-binjiang-handover-at-the-edge",
    "campus-binjiang-handover-over-capacity",
    "campus-small-walk",
    "campus-walk",
    "lab-studio-patrol-marked-walks",
    "factory-demo-agv-inspection",
    "factory-demo-field-reconstruction",
    "factory-demo-video-backhaul",
    "factory-demo-robot-coordination",
    "factory-demo-bs-coordination",
    "high-speed-hetero",
}

#: The laboratory the platform ships: the one Twin Venue with a ``Live Site``.
LAB = ("lab-studio", "1.1.0")
LAB_SCENE = "lab-studio-patrol-marked-walks"
LAB_LOCKED = ["rru-live-1", "rru-live-2"]

#: How every account of these tests signs in.
PASSWORD = "a-passphrase-of-eight-words-or-more"

#: A context budget too small for a full listing, so what comes back is cut.
TIGHT_BUDGET = 4096

_ENDED = ("succeeded", "failed", "cancelled")


# ---------------------------------------------------------------------------
# A small venue with a Live Site, and a scene in it, as an agent writes them
# ---------------------------------------------------------------------------


def small_venue(tag: str, *, version: str = "1.0.0", live_site: bool = True) -> dict[str, Any]:
    """A venue of 200 m by 100 m with one wall. With a ``Live Site``, the station ``bs-1`` and
    the wall belong to it and are locked."""
    return {
        "venue_id": f"{tag}-venue",
        "version": version,
        "name": "A small venue",
        "kind": "factory",
        "bounds_m": [0.0, 200.0, 0.0, 100.0, 0.0, 10.0],
        "obstacles": [
            {
                "obstacle_id": "wall",
                "name": "the site's partition",
                "shape": "box",
                "position_m": [100.0, 50.0, 2.0],
                "size_m": [1.0, 40.0, 4.0],
                "attenuation_db": 20.0,
                "site_locked": live_site,
                "editable": not live_site,
            }
        ],
        "site_boundary": {
            "has_live_site": live_site,
            "locked_node_ids": ["bs-1"] if live_site else [],
            "locked_obstacle_ids": ["wall"] if live_site else [],
            "boundary_statement": "the site is read only",
        },
    }


def small_scenario(
    *,
    station_at: tuple[float, float, float] = (40.0, 50.0, 8.0),
    terminal_at: tuple[float, float, float] = (60.0, 50.0, 1.5),
) -> dict[str, Any]:
    """A station ``bs-1`` and a terminal ``ue-1`` in a small venue, the terminal sending to the
    station for one second, on the primitives the reference engine ships."""
    interface = {
        "interface_id": "rf0",
        "band_center_hz": 2.4e9,
        "bandwidth_hz": 20e6,
        "antenna": {"type": "ant.isotropic.v1", "version": "1.0.0", "params": {}},
        "protocol_stack": {"type": "mac.tdma.v1", "version": "1.0.0", "params": {}},
        "channel_mode": "physical_model",
    }
    profile = {
        "mobility": {"type": "mob.static.v1", "version": "1.0.0", "params": {}},
    }
    return {
        "scenario_id": "small-scene",
        "version": "1.0.0",
        "duration_s": 1.0,
        "environment": {
            "propagation": {
                "type": "prop.log_distance.v1",
                "version": "1.0.0",
                "params": {"exponent": 3.0},
            }
        },
        "node_profiles": {
            "station": {
                "profile_id": "station",
                "role": "gateway",
                "interfaces": [{**interface, "tx_power_dbm": 30.0}],
                **profile,
            },
            "phone": {
                "profile_id": "phone",
                "role": "terminal",
                "interfaces": [{**interface, "tx_power_dbm": 20.0}],
                **profile,
            },
        },
        "nodes": {
            "bs-1": {"node_id": "bs-1", "profile_id": "station", "position_m": list(station_at)},
            "ue-1": {"node_id": "ue-1", "profile_id": "phone", "position_m": list(terminal_at)},
        },
        "logical_links": {
            "ue-1>bs-1": {
                "link_id": "ue-1>bs-1",
                "src_node_id": "ue-1",
                "src_interface_id": "rf0",
                "dst_node_id": "bs-1",
                "dst_interface_id": "rf0",
                "link_role": "access",
            }
        },
        "traffic_flows": {
            "up-1": {
                "flow_id": "up-1",
                "src_node_id": "ue-1",
                "dst_node_id": "bs-1",
                "model": {
                    "type": "traffic.cbr.v1",
                    "version": "1.0.0",
                    "params": {"rate_pps": 20.0},
                },
                "start_s": 0.0,
                "stop_s": 1.0,
            }
        },
    }


def scene_in(
    venue: dict[str, Any], scenario: dict[str, Any], bundle_id: str, *, sha256: str = "0" * 64
) -> dict[str, Any]:
    """A scene that runs ``scenario`` in one version of ``venue``."""
    return {
        "bundle_id": bundle_id,
        "name": "A small scene",
        "venue": {"venue_id": venue["venue_id"], "version": venue["version"], "sha256": sha256},
        "scenario": scenario,
    }


def with_factory_default(venue: dict[str, Any], scenario: dict[str, Any]) -> dict[str, Any]:
    """``venue`` with the digest of its ``Live Site`` as ``scenario`` has it: a venue that locks
    a station must name that factory default, or no scene at all is taken for it."""
    document = {
        **venue,
        "site_boundary": {**venue["site_boundary"], "factory_default_snapshot_sha256": None},
    }
    scene = TwinSceneBundle.model_validate(scene_in(document, scenario, "factory-default"))
    digest = sha256_canonical(live_site_state(TwinVenue.model_validate(document), scene))
    return {
        **document,
        "site_boundary": {
            **document["site_boundary"],
            "factory_default_snapshot_sha256": digest,
        },
    }


def small_site(tag: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """A small venue with a ``Live Site`` that names its factory default, and the scenario the
    digest was taken over."""
    scenario = small_scenario()
    return with_factory_default(small_venue(tag), scenario), scenario


def edit_of(
    session_id: str, patch: dict[str, Any], *, base_run_id: str = "run-not-made"
) -> dict[str, Any]:
    """One edit of ``session_id``, numbered 1, made half a second into its run."""
    return {
        "session_id": session_id,
        "edit_seq": 1,
        "base_run_id": base_run_id,
        "edit_time_s": 0.5,
        "delta_patch": [patch],
    }


#: An edit anyone may make: the terminal transmits with less power.
LOWER_POWER = {
    "target_kind": "radio_interface",
    "target_id": "ue-1/rf0",
    "field": "tx_power_dbm",
    "value": 18.0,
}
#: An edit no one may make: the station of the ``Live Site`` is switched off.
SWITCH_OFF_STATION = {
    "target_kind": "node",
    "target_id": "bs-1",
    "field": "enabled",
    "value": False,
}


# ---------------------------------------------------------------------------
# One real gateway, three accounts signed in through it, and how a tool is called
# ---------------------------------------------------------------------------


class Gateway(NamedTuple):
    """A gateway over a real store, the MCP server whose tools reach it, and three accounts the
    gateway itself authenticated."""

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


@pytest.fixture(scope="module")
def server() -> McpServer:
    """One server with the scene tools registered, as a transport would build it."""
    opened = McpServer()
    register_scene_tools(opened)
    return opened


@pytest.fixture(scope="module")
def gateway(tmp_path_factory: pytest.TempPathFactory, server: McpServer) -> Iterator[Gateway]:
    """A gateway over a real store in a temporary directory. Its first account is the
    administrator the store is opened with; the two others are created through the gateway, and
    all three are then read back from a real sign-in, as a transport reads a caller."""
    with SqliteArtifactStore(tmp_path_factory.mktemp("mcp-scene") / "store") as store:
        service = GatewayService(store)
        try:
            admin = service.bootstrap_administrator("admin", PASSWORD)
            service.create_user(admin, "alice", PASSWORD, is_admin=False)
            service.create_user(admin, "bob", PASSWORD, is_admin=False)
            signed_in = []
            for username in ("admin", "alice", "bob"):
                session = service.sign_in(username, PASSWORD)
                user = service.authenticate(session_id=session.session_id)
                assert user is not None and user.username == username
                signed_in.append(user)
            yield Gateway(service, server, signed_in[0], signed_in[1], signed_in[2])
        finally:
            service.close()


@pytest.fixture
def tag() -> str:
    """A short name of this test's own, so no two tests store a venue under one id."""
    return uuid4().hex[:10]


def _call(
    gateway: Gateway,
    user: UserRecord,
    name: str,
    arguments: dict[str, Any],
    *,
    budget: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> Answer:
    """Call ``name`` with ``arguments`` as ``user``, through the dispatcher and no shortcut."""
    context = McpContext(service=gateway.service, actor=user, max_response_bytes=budget)
    message = {
        "jsonrpc": "2.0",
        "id": 11,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    response = gateway.server.handle_message(context, message)
    assert response is not None and "result" in response, response
    result: dict[str, Any] = response["result"]
    content: list[dict[str, Any]] = result["content"]
    assert [block["type"] for block in content] == ["text"]
    text: str = content[0]["text"]
    payload = result["structuredContent"]
    assert isinstance(payload, dict)
    # The model reads the same data a client parses, both inside the context budget.
    assert json.loads(text) == payload
    assert len(text.encode("utf-8")) <= budget
    return Answer(payload, result["isError"] is True, text)


def _ok(
    gateway: Gateway,
    user: UserRecord,
    name: str,
    arguments: dict[str, Any],
    *,
    budget: int = DEFAULT_MAX_RESPONSE_BYTES,
) -> dict[str, Any]:
    """The payload of a call that succeeded."""
    answer = _call(gateway, user, name, arguments, budget=budget)
    assert answer.is_error is False, answer.payload
    return answer.payload


def _refusal(answer: Answer, code: str, status: int) -> dict[str, Any]:
    """The envelope of a call that failed, at the status and with the code it should have."""
    assert answer.is_error is True, answer.payload
    assert answer.payload["error_code"] == code, answer.payload
    assert answer.payload["http_status"] == status, answer.payload
    assert answer.payload["message"] and answer.payload["hint"]
    return answer.payload


def _refused(
    gateway: Gateway,
    user: UserRecord,
    name: str,
    arguments: dict[str, Any],
    code: str,
    status: int,
) -> dict[str, Any]:
    """The envelope of a call that should fail with ``code``."""
    return _refusal(_call(gateway, user, name, arguments), code, status)


def open_session(gateway: Gateway, venue: dict[str, Any], scenario: dict[str, Any]) -> str:
    """Store ``venue`` and a scene in it as the owner's, through the gateway itself, and open a
    twin session on the scene: opening a session is not one of these tools."""
    twin = gateway.service.twin
    stored = twin.save_venue(gateway.owner, TwinVenue.model_validate(venue))
    scene = TwinSceneBundle.model_validate(
        scene_in(venue, scenario, f"{venue['venue_id']}-scene", sha256=stored.sha256)
    )
    twin.save_scene(gateway.owner, scene)
    opened = twin.create_session(gateway.owner, scene, EngineBackendKind.PYTHON_REF, 100)
    return str(opened.session_id)


# ---------------------------------------------------------------------------
# Registration: eleven tools, each with a schema that says what it needs
# ---------------------------------------------------------------------------


def test_the_eleven_scene_tools_are_registered_by_name_on_every_server() -> None:
    """Exactly the eleven tools, in one fixed order, and as many times as a server is built."""
    first = McpServer()
    register_scene_tools(first)
    second = McpServer()
    register_scene_tools(second)

    assert [tool["name"] for tool in first.list_tools()] == list(SCENE_TOOLS)
    assert [tool["name"] for tool in second.list_tools()] == list(SCENE_TOOLS)


def test_tools_list_names_the_scene_tools_to_an_authenticated_caller(
    server: McpServer, gateway: Gateway
) -> None:
    context = McpContext(service=gateway.service, actor=gateway.other)
    response = server.handle_message(
        context, {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    )

    assert response is not None
    assert [tool["name"] for tool in response["result"]["tools"]] == list(SCENE_TOOLS)


def test_every_scene_tool_declares_an_object_schema_of_described_properties(
    server: McpServer,
) -> None:
    """A client builds its call form from the schema: each names its properties, says what each
    is for, and lists as required exactly what the tool cannot do without."""
    tools = server.list_tools()
    assert [tool["name"] for tool in tools] == list(SCENE_TOOLS)
    for tool in tools:
        name = tool["name"]
        assert tool["description"].strip(), name
        schema: dict[str, Any] = tool["inputSchema"]
        assert schema["type"] == "object", name
        properties: dict[str, dict[str, Any]] = schema["properties"]
        # Only host_capabilities takes no argument at all.
        assert properties or name == "host_capabilities", name
        for argument, property_schema in properties.items():
            assert property_schema["type"] in {"string", "boolean", "integer", "object"}, (
                name,
                argument,
            )
            assert property_schema["description"].strip(), (name, argument)
        assert set(schema["required"]) == REQUIRED.get(name, frozenset()), name


def test_a_schema_lists_the_values_an_enumerated_argument_accepts(server: McpServer) -> None:
    by_name = {tool["name"]: tool for tool in server.list_tools()}

    primitives = by_name["list_primitives"]["inputSchema"]["properties"]
    assert primitives["category"]["enum"] == [kind.value for kind in PrimitiveCategory]
    assert primitives["include_schemas"]["default"] is False
    edit = by_name["edit_scene"]["inputSchema"]["properties"]
    assert edit["mode"]["enum"] == ["estimate", "recompute", "status"]
    assert edit["mode"]["default"] == "estimate"
    validate = by_name["validate_scene"]["inputSchema"]["properties"]
    assert validate["engine_backend"]["default"] == "python_ref"
    assert "ns3_5g_lena" in validate["engine_backend"]["enum"]


# ---------------------------------------------------------------------------
# Discovery: what the host computes with, and what a scenario may name
# ---------------------------------------------------------------------------


def test_host_capabilities_says_what_the_host_computes_with(gateway: Gateway) -> None:
    answer = _ok(gateway, gateway.owner, "host_capabilities", {})
    service = gateway.service

    assert set(answer) == {
        "host_status",
        "engine_backends",
        "tracers",
        "default_coverage_method",
        "cuda_version",
        "compute_backend",
        "presets",
        "engine_capability_api",
        "ns3_baseline_id",
        "cpu_arch",
    }
    # What the gateway answers for itself, as its own pages read it.
    assert answer["host_status"] == service.host_status().model_dump(mode="json")
    assert answer["engine_backends"] == [
        backend.model_dump(mode="json") for backend in service.engine_backends()
    ]
    assert answer["presets"] == [
        preset.model_dump(mode="json") for preset in service.list_presets()
    ]
    assert answer["tracers"] == list(service.tracers)
    assert answer["default_coverage_method"] == service.default_coverage_method
    assert answer["cuda_version"] == service.cuda_version
    capability = service.capabilities()
    assert answer["engine_capability_api"] == capability.engine_capability_api
    assert answer["ns3_baseline_id"] == capability.ns3_baseline_id
    assert answer["cpu_arch"] == capability.cpu_arch.value
    # The compute backend is resolved for this host, and says which device it is.
    compute: dict[str, Any] = answer["compute_backend"]
    assert set(compute) == {"name", "is_cuda", "device", "fallback_reason"}
    assert compute["name"] in {"cuda", "torch_cpu", "numpy"}
    assert compute["is_cuda"] is (compute["name"] == "cuda")
    assert compute["device"] == ("cuda:0" if compute["is_cuda"] else "cpu")
    assert (compute["fallback_reason"] is None) is compute["is_cuda"]
    # The Python engine needs nothing compiled, so it is always offered.
    backends = {backend["backend"]: backend for backend in answer["engine_backends"]}
    assert set(backends) == {"python_ref", "ns3_5g_lena"}
    assert backends["python_ref"]["available"] is True


def test_primitives_are_listed_compactly_by_default(gateway: Gateway) -> None:
    answer = _ok(gateway, gateway.other, "list_primitives", {})
    published = {item.primitive_id: item for item in gateway.service.capabilities().primitives}

    assert answer["count"] == 25 == len(answer["primitives"])
    assert {item["primitive_id"] for item in answer["primitives"]} == set(published)
    for item in answer["primitives"]:
        # Compact: no parameter schema, and only the names of the parameters.
        assert set(item) == {"primitive_id", "category", "version", "properties"}
        assert item["category"] == published[item["primitive_id"]].category.value
        assert item["version"] == published[item["primitive_id"]].version
        assert item["properties"] == sorted(
            published[item["primitive_id"]].params_json_schema.get("properties", {})
        )
    assert {item["category"] for item in answer["primitives"]} == {
        "mac",
        "channel",
        "antenna",
        "mobility",
        "traffic",
        "jammer",
        "fault",
    }
    tdma = next(item for item in answer["primitives"] if item["primitive_id"] == "mac.tdma.v1")
    assert "frame_duration_s" in tdma["properties"]


def test_primitives_are_listed_for_one_category_only(gateway: Gateway) -> None:
    answer = _ok(gateway, gateway.other, "list_primitives", {"category": "mac"})

    assert answer["count"] == 5 == len(answer["primitives"])
    assert {item["category"] for item in answer["primitives"]} == {"mac"}
    assert {item["primitive_id"] for item in answer["primitives"]} == {
        "mac.tdma.v1",
        "mac.csma.v1",
        "mac.tx_only.v1",
        "mac.prb_ofdma.v1",
        "mac.ul_grant.v1",
    }


def test_a_category_with_no_primitive_answers_an_empty_list(gateway: Gateway) -> None:
    """``phy`` is a category the engine declares and fills with nothing: asking for it is
    well formed, and the answer says so instead of failing."""
    answer = _ok(gateway, gateway.other, "list_primitives", {"category": "phy"})

    assert answer == {"count": 0, "primitives": []}


def test_primitive_schemas_are_read_in_full_on_request(gateway: Gateway) -> None:
    answer = _ok(gateway, gateway.other, "list_primitives", {"include_schemas": True})
    published = {item.primitive_id: item for item in gateway.service.capabilities().primitives}

    assert answer["count"] == 25 == len(answer["primitives"])
    for item in answer["primitives"]:
        assert set(item) == {
            "primitive_id",
            "category",
            "version",
            "properties",
            "params_json_schema",
        }
        assert item["params_json_schema"] == published[item["primitive_id"]].params_json_schema
    schema = next(item for item in answer["primitives"] if item["primitive_id"] == "mac.tdma.v1")
    assert schema["params_json_schema"]["properties"]["slots_per_frame"]["minimum"] == 1


def test_an_unknown_primitive_category_is_refused_as_a_schema_error(gateway: Gateway) -> None:
    refusal = _refused(
        gateway,
        gateway.other,
        "list_primitives",
        {"category": "modem"},
        "SCHEMA_VALIDATION_ERROR",
        400,
    )

    assert refusal["details"]["argument"] == "category"
    assert "mac" in refusal["details"]["allowed"]


def test_constellations_are_listed_as_summaries_and_read_in_full_by_ref(gateway: Gateway) -> None:
    listed = _ok(gateway, gateway.other, "list_constellations", {})
    shipped = list_constellations()

    assert [item["ref"] for item in listed["constellations"]] == [item.ref for item in shipped]
    assert listed["constellations"] == [item.model_dump(mode="json") for item in shipped]
    assert "geo@1.0.0" in [item["ref"] for item in listed["constellations"]]

    full = _ok(gateway, gateway.other, "list_constellations", {"ref": "geo@1.0.0"})
    assert full["ref"] == "geo@1.0.0"
    assert full["constellation_id"] == "geo"
    assert full["version"] == "1.0.0"
    assert (
        sum(shell["plane_count"] * shell["satellites_per_plane"] for shell in full["shells"]) == 1
    )
    assert full["min_elevation_deg"] == 10.0


def test_a_constellation_the_platform_does_not_ship_is_not_found(gateway: Gateway) -> None:
    refusal = _refused(
        gateway,
        gateway.other,
        "list_constellations",
        {"ref": "nowhere@1.0.0"},
        "RESOURCE_NOT_FOUND",
        404,
    )

    assert refusal["details"]["constellation_ref"] == "nowhere@1.0.0"
    assert "geo@1.0.0" in refusal["details"]["shipped"]


def test_plugins_are_listed_with_the_algorithm_benchmarks(gateway: Gateway) -> None:
    answer = _ok(gateway, gateway.other, "list_plugins", {})
    registered = sorted(
        official_plugins().manifests.values(), key=lambda m: (m.plugin_id, m.version)
    )

    assert set(answer) == {"plugins", "algorithms"}
    assert answer["plugins"] == [item.model_dump(mode="json") for item in registered]
    assert len(answer["plugins"]) > 10
    algorithms = {item["algorithm_id"] for item in answer["algorithms"]}
    assert algorithms == {
        item.algorithm_id for item in gateway.service.twin_analyses.algorithms_list()
    }
    assert len(algorithms) == 3


def test_plugins_are_listed_for_one_kind_only(gateway: Gateway) -> None:
    answer = _ok(gateway, gateway.other, "list_plugins", {"kind": "control_policy"})

    assert {item["kind"] for item in answer["plugins"]} == {"control_policy"}
    assert {item["plugin_id"] for item in answer["plugins"]} >= {
        "spectrum.sensing",
        "spectrum.power_control",
        "jam.reactive",
        "plugins_examples.handover_a3",
        "plugins_examples.handover_satellite",
        "plugins_examples.trained_mcs",
    }
    # The algorithm benchmarks are of no kind a scenario binds, and stay listed beside them.
    assert len(answer["algorithms"]) == 3


def test_an_unknown_plugin_kind_is_refused_as_a_schema_error(gateway: Gateway) -> None:
    refusal = _refused(
        gateway, gateway.other, "list_plugins", {"kind": "script"}, "SCHEMA_VALIDATION_ERROR", 400
    )

    assert refusal["details"]["argument"] == "kind"
    assert "control_policy" in refusal["details"]["allowed"]


def test_a_null_argument_is_the_same_as_one_left_out(gateway: Gateway) -> None:
    """A client that sends every property of a schema, the ones it omits as null, is heard."""
    venues = _ok(gateway, gateway.other, "list_venues", {"venue_id": None, "kind": None})
    assert venues == _ok(gateway, gateway.other, "list_venues", {})

    plugins = _ok(gateway, gateway.other, "list_plugins", {"kind": None})
    assert plugins == _ok(gateway, gateway.other, "list_plugins", {})


# ---------------------------------------------------------------------------
# Twin Venues and scenes: what is listed, and what is read
# ---------------------------------------------------------------------------


def test_the_venues_the_platform_ships_are_listed_for_everyone(gateway: Gateway) -> None:
    for user in (gateway.owner, gateway.other, gateway.admin):
        listed = _ok(gateway, user, "list_venues", {})["venues"]

        by_id = {item["venue_id"]: item for item in listed}
        assert set(by_id) >= SHIPPED_VENUES
        assert all(by_id[venue_id]["owner_user_id"] is None for venue_id in SHIPPED_VENUES)
        assert set(listed[0]) == {
            "venue_id",
            "version",
            "name",
            "kind",
            "sha256",
            "owner_user_id",
            "created_at",
        }


def test_venues_are_listed_for_one_kind_or_one_venue(gateway: Gateway, tag: str) -> None:
    venue_id = f"{tag}-venue"
    _ok(gateway, gateway.owner, "save_venue", {"venue": small_venue(tag, live_site=False)})

    laboratories = _ok(gateway, gateway.owner, "list_venues", {"kind": "indoor_lab"})["venues"]
    assert [item["venue_id"] for item in laboratories] == [LAB[0]]
    factories = _ok(gateway, gateway.owner, "list_venues", {"kind": "factory"})["venues"]
    assert {venue_id, "factory-demo"} <= {item["venue_id"] for item in factories}
    one = _ok(gateway, gateway.owner, "list_venues", {"venue_id": venue_id})["venues"]
    assert [(item["venue_id"], item["version"]) for item in one] == [(venue_id, "1.0.0")]


def test_an_unknown_venue_kind_is_refused_before_it_reaches_the_store(gateway: Gateway) -> None:
    """The store reads a kind as its enum: a name it does not know is the caller's mistake, and
    is refused here as one, rather than arriving at the store as text it cannot read."""
    refusal = _refused(
        gateway, gateway.other, "list_venues", {"kind": "castle"}, "SCHEMA_VALIDATION_ERROR", 400
    )

    assert refusal["details"]["argument"] == "kind"
    assert "indoor_lab" in refusal["details"]["allowed"]


def test_the_scenes_the_platform_ships_are_listed_for_everyone(gateway: Gateway) -> None:
    for user in (gateway.owner, gateway.other, gateway.admin):
        listed = _ok(gateway, user, "list_scenes", {})["bundles"]

        by_id = {item["bundle_id"]: item for item in listed}
        assert set(by_id) >= SHIPPED_SCENES
        assert all(by_id[bundle_id]["owner_user_id"] is None for bundle_id in SHIPPED_SCENES)
        assert set(listed[0]) == {
            "bundle_id",
            "name",
            "venue_id",
            "venue_version",
            "sha256",
            "owner_user_id",
            "created_at",
        }


def test_scenes_are_listed_for_one_venue_or_one_version_of_it(gateway: Gateway) -> None:
    of_venue = _ok(gateway, gateway.other, "list_scenes", {"venue_id": LAB[0]})["bundles"]
    assert [item["bundle_id"] for item in of_venue] == [LAB_SCENE]

    versioned = _ok(
        gateway,
        gateway.other,
        "list_scenes",
        {"venue_id": LAB[0], "venue_version": LAB[1]},
    )
    assert versioned == {"bundles": of_venue}
    other_version = _ok(
        gateway, gateway.other, "list_scenes", {"venue_id": LAB[0], "venue_version": "0.0.1"}
    )
    assert other_version == {"bundles": []}
    of_version = _ok(gateway, gateway.other, "list_scenes", {"venue_version": LAB[1]})["bundles"]
    assert [item["bundle_id"] for item in of_version] == [LAB_SCENE]


def test_a_shipped_scene_is_read_by_its_bundle_id(gateway: Gateway) -> None:
    answer = _ok(gateway, gateway.other, "inspect_scene", {"bundle_id": LAB_SCENE})

    assert set(answer) == {"scene"}
    scene = answer["scene"]
    assert set(scene) == {"bundle", "sha256", "owner_user_id", "created_at"}
    assert scene["bundle"]["bundle_id"] == LAB_SCENE
    assert scene["bundle"]["venue"]["venue_id"] == LAB[0]
    assert scene["owner_user_id"] is None
    assert scene["sha256"] == sha256_canonical(TwinSceneBundle.model_validate(scene["bundle"]))


def test_a_venue_version_is_read_by_its_id_and_version(gateway: Gateway) -> None:
    answer = _ok(gateway, gateway.other, "inspect_scene", {"venue_id": LAB[0], "version": LAB[1]})

    assert set(answer) == {"venue"}
    venue = answer["venue"]
    assert set(venue) == {"venue", "sha256", "owner_user_id", "created_at"}
    assert venue["venue"]["site_boundary"]["has_live_site"] is True
    assert list(venue["venue"]["site_boundary"]["locked_node_ids"]) == LAB_LOCKED
    assert venue["owner_user_id"] is None
    assert venue["sha256"] == sha256_canonical(TwinVenue.model_validate(venue["venue"]))


def test_a_scene_and_the_venue_it_runs_in_are_read_together(gateway: Gateway) -> None:
    both = _ok(
        gateway,
        gateway.other,
        "inspect_scene",
        {"bundle_id": LAB_SCENE, "venue_id": LAB[0], "version": LAB[1]},
    )

    scene = _ok(gateway, gateway.other, "inspect_scene", {"bundle_id": LAB_SCENE})
    venue = _ok(gateway, gateway.other, "inspect_scene", {"venue_id": LAB[0], "version": LAB[1]})
    assert both == {**venue, **scene}


def test_a_scene_no_library_holds_is_not_found(gateway: Gateway) -> None:
    _refused(
        gateway,
        gateway.other,
        "inspect_scene",
        {"bundle_id": "no-such-scene"},
        "RESOURCE_NOT_FOUND",
        404,
    )


# ---------------------------------------------------------------------------
# Saving: a venue or a scene of one's own, and what is never allowed
# ---------------------------------------------------------------------------


def test_a_venue_is_saved_for_the_user_who_saved_it_and_read_back(
    gateway: Gateway, tag: str
) -> None:
    venue = small_venue(tag, live_site=False)

    saved = _ok(gateway, gateway.owner, "save_venue", {"venue": venue})

    assert set(saved) == {"venue", "sha256", "owner_user_id", "created_at"}
    assert saved["owner_user_id"] == gateway.owner.user_id
    assert saved["venue"] == TwinVenue.model_validate(venue).model_dump(mode="json")
    assert saved["sha256"] == sha256_canonical(TwinVenue.model_validate(venue))
    read = _ok(
        gateway,
        gateway.owner,
        "inspect_scene",
        {"venue_id": venue["venue_id"], "version": venue["version"]},
    )
    assert read == {"venue": saved}


def test_a_venue_an_administrator_saves_belongs_to_the_platform(gateway: Gateway, tag: str) -> None:
    venue = small_venue(tag, live_site=False)

    saved = _ok(gateway, gateway.admin, "save_venue", {"venue": venue})

    assert saved["owner_user_id"] is None
    read = _ok(
        gateway,
        gateway.other,
        "inspect_scene",
        {"venue_id": venue["venue_id"], "version": venue["version"]},
    )
    assert read == {"venue": saved}


def test_a_private_venue_is_listed_for_its_owner_and_not_for_another_user(
    gateway: Gateway, tag: str
) -> None:
    venue_id = f"{tag}-venue"
    _ok(gateway, gateway.owner, "save_venue", {"venue": small_venue(tag, live_site=False)})

    mine = _ok(gateway, gateway.owner, "list_venues", {"venue_id": venue_id})["venues"]
    assert [(item["venue_id"], item["owner_user_id"]) for item in mine] == [
        (venue_id, gateway.owner.user_id)
    ]
    assert _ok(gateway, gateway.other, "list_venues", {"venue_id": venue_id}) == {"venues": []}
    every = _ok(gateway, gateway.other, "list_venues", {})["venues"]
    assert venue_id not in {item["venue_id"] for item in every}


def test_another_users_venue_or_scene_is_not_found_and_nothing_of_them_leaks(
    gateway: Gateway, tag: str
) -> None:
    venue, scenario = small_site(tag)
    stored = _ok(gateway, gateway.owner, "save_venue", {"venue": venue})
    scene = scene_in(venue, scenario, f"{tag}-scene", sha256=stored["sha256"])
    saved = _ok(gateway, gateway.owner, "save_scene", {"bundle": scene})

    their_venue = _call(
        gateway,
        gateway.other,
        "inspect_scene",
        {"venue_id": venue["venue_id"], "version": venue["version"]},
    )
    their_scene = _call(
        gateway, gateway.other, "inspect_scene", {"bundle_id": saved["bundle"]["bundle_id"]}
    )
    for answer in (their_venue, their_scene):
        _refusal(answer, "RESOURCE_NOT_FOUND", 404)
        # The refusal says that nothing was found, and not whose it was.
        assert gateway.owner.user_id not in answer.text
        assert gateway.owner.username not in answer.text
    scenes = _ok(gateway, gateway.other, "list_scenes", {"venue_id": venue["venue_id"]})
    assert scenes == {"bundles": []}


def test_a_venue_that_is_not_a_twin_venue_is_refused_with_what_is_wrong_with_it(
    gateway: Gateway, tag: str
) -> None:
    refusal = _refused(
        gateway,
        gateway.owner,
        "save_venue",
        {"venue": {"venue_id": f"{tag}-broken", "name": "A venue without a version"}},
        "SCHEMA_VALIDATION_ERROR",
        400,
    )

    errors = refusal["details"]["errors"]
    assert {"version", "kind", "bounds_m"} <= {error["field"] for error in errors}
    for error in errors:
        assert set(error) == {"field", "message", "type"}
        assert error["message"] and error["type"]

    stranger = {**small_venue(tag, live_site=False), "owner_user_id": "someone else"}
    refusal = _refused(
        gateway, gateway.owner, "save_venue", {"venue": stranger}, "SCHEMA_VALIDATION_ERROR", 400
    )
    assert [(error["field"], error["type"]) for error in refusal["details"]["errors"]] == [
        ("owner_user_id", "extra_forbidden")
    ]


def test_only_an_administrator_may_add_a_version_to_a_platform_venue(gateway: Gateway) -> None:
    platform = _ok(
        gateway, gateway.owner, "inspect_scene", {"venue_id": LAB[0], "version": LAB[1]}
    )["venue"]["venue"]

    refusal = _refused(
        gateway,
        gateway.owner,
        "save_venue",
        {"venue": {**platform, "version": "9.9.9"}},
        "FORBIDDEN",
        403,
    )

    assert refusal["details"] == {"venue_id": LAB[0], "reason": "platform_venue"}
    _refused(
        gateway,
        gateway.owner,
        "inspect_scene",
        {"venue_id": LAB[0], "version": "9.9.9"},
        "RESOURCE_NOT_FOUND",
        404,
    )


def test_another_users_venue_id_is_not_found_rather_than_refused(
    gateway: Gateway, tag: str
) -> None:
    """That another ``User`` has a venue under an id is not something to learn from a refusal."""
    venue_id = f"{tag}-venue"
    _ok(gateway, gateway.owner, "save_venue", {"venue": small_venue(tag, live_site=False)})

    refusal = _refused(
        gateway,
        gateway.other,
        "save_venue",
        {"venue": small_venue(tag, version="2.0.0", live_site=False)},
        "RESOURCE_NOT_FOUND",
        404,
    )

    assert refusal["details"] == {"venue_id": venue_id}


def _station_unlocked(venue: dict[str, Any]) -> dict[str, Any]:
    """Version ``1.0.1`` of ``venue``: a Live Site still, but one that no longer locks its
    station."""
    return {
        **venue,
        "version": "1.0.1",
        "site_boundary": {**venue["site_boundary"], "locked_node_ids": []},
    }


def _without_a_live_site(venue: dict[str, Any]) -> dict[str, Any]:
    """Version ``1.0.1`` of ``venue``: no Live Site at all, and nothing locked."""
    return {
        **venue,
        "version": "1.0.1",
        "obstacles": [{**venue["obstacles"][0], "site_locked": False, "editable": True}],
        "site_boundary": {
            "has_live_site": False,
            "locked_node_ids": [],
            "locked_obstacle_ids": [],
            "boundary_statement": "the site is read only",
            "factory_default_snapshot_sha256": None,
        },
    }


def _wall_moved(venue: dict[str, Any]) -> dict[str, Any]:
    """Version ``1.0.1`` of ``venue``: its locked wall stands ten metres from where the site has
    it."""
    return {
        **venue,
        "version": "1.0.1",
        "obstacles": [{**venue["obstacles"][0], "position_m": [90.0, 50.0, 2.0]}],
    }


@pytest.mark.parametrize(
    ("later", "spoken_of"),
    [
        pytest.param(_station_unlocked, "bs-1", id="station-unlocked"),
        pytest.param(_without_a_live_site, "Live Site", id="live-site-removed"),
        pytest.param(_wall_moved, "wall", id="locked-wall-moved"),
    ],
)
def test_a_version_of_a_venue_that_gives_up_part_of_its_live_site_is_refused(
    gateway: Gateway,
    tag: str,
    later: Callable[[dict[str, Any]], dict[str, Any]],
    spoken_of: str,
) -> None:
    venue, _ = small_site(tag)
    _ok(gateway, gateway.owner, "save_venue", {"venue": venue})

    refusal = _refused(
        gateway, gateway.owner, "save_venue", {"venue": later(venue)}, "SITE_BOUNDARY_LOCKED", 403
    )

    assert refusal["details"]["reason"] == "live_site_changed"
    assert refusal["details"]["violations"]
    assert any(spoken_of in violation for violation in refusal["details"]["violations"])
    # The first version stands alone: the refused one was not stored.
    versions = _ok(gateway, gateway.owner, "list_venues", {"venue_id": venue["venue_id"]})
    assert [item["version"] for item in versions["venues"]] == ["1.0.0"]


def save_small_scene(
    gateway: Gateway,
    tag: str,
    scenario: dict[str, Any] | None = None,
    *,
    bundle_id: str | None = None,
) -> dict[str, Any]:
    """Store the owner's small venue and a scene in it through the tools, and return what saving
    the scene answered."""
    venue, site_scenario = small_site(tag)
    stored = _ok(gateway, gateway.owner, "save_venue", {"venue": venue})
    scene = scene_in(
        venue,
        scenario if scenario is not None else site_scenario,
        bundle_id if bundle_id is not None else f"{tag}-scene",
        sha256=stored["sha256"],
    )
    return _ok(gateway, gateway.owner, "save_scene", {"bundle": scene})


def test_a_scene_is_saved_for_the_user_who_saved_it_and_read_back(
    gateway: Gateway, tag: str
) -> None:
    venue, scenario = small_site(tag)
    stored = _ok(gateway, gateway.owner, "save_venue", {"venue": venue})
    scene = scene_in(venue, scenario, f"{tag}-scene", sha256=stored["sha256"])

    saved = _ok(gateway, gateway.owner, "save_scene", {"bundle": scene})

    assert set(saved) == {"bundle", "sha256", "owner_user_id", "created_at"}
    assert saved["owner_user_id"] == gateway.owner.user_id
    assert saved["bundle"] == TwinSceneBundle.model_validate(scene).model_dump(mode="json")
    assert saved["sha256"] == sha256_canonical(TwinSceneBundle.model_validate(scene))
    read = _ok(gateway, gateway.owner, "inspect_scene", {"bundle_id": saved["bundle"]["bundle_id"]})
    assert read == {"scene": saved}
    listed = _ok(gateway, gateway.owner, "list_scenes", {"venue_id": venue["venue_id"]})
    assert [item["bundle_id"] for item in listed["bundles"]] == [f"{tag}-scene"]


def test_a_scene_that_moves_a_live_site_station_is_refused_and_not_saved(
    gateway: Gateway, tag: str
) -> None:
    saved = save_small_scene(gateway, tag)
    venue, _ = small_site(tag)
    moved = scene_in(
        venue,
        small_scenario(station_at=(41.0, 50.0, 8.0)),
        f"{tag}-moved",
        sha256=saved["bundle"]["venue"]["sha256"],
    )

    refusal = _refused(
        gateway, gateway.owner, "save_scene", {"bundle": moved}, "SITE_BOUNDARY_LOCKED", 403
    )

    assert refusal["details"]["reason"] == "live_site_changed"
    assert any("bs-1" in violation for violation in refusal["details"]["violations"])
    listed = _ok(gateway, gateway.owner, "list_scenes", {"venue_id": venue["venue_id"]})
    assert [item["bundle_id"] for item in listed["bundles"]] == [f"{tag}-scene"]


def test_a_scene_that_moves_a_terminal_of_its_own_is_saved(gateway: Gateway, tag: str) -> None:
    """Only what belongs to the ``Live Site`` is held: any other node is the scene's to move."""
    saved = save_small_scene(
        gateway, tag, small_scenario(terminal_at=(70.0, 50.0, 1.5)), bundle_id=f"{tag}-moved"
    )

    assert saved["bundle"]["scenario"]["nodes"]["ue-1"]["position_m"] == [70.0, 50.0, 1.5]


def test_a_scene_of_a_venue_no_library_holds_is_not_found(gateway: Gateway, tag: str) -> None:
    venue, scenario = small_site(tag)
    elsewhere = scene_in({**venue, "venue_id": f"{tag}-nowhere"}, scenario, f"{tag}-orphan")

    _refused(
        gateway,
        gateway.owner,
        "save_scene",
        {"bundle": elsewhere},
        "RESOURCE_NOT_FOUND",
        404,
    )


# ---------------------------------------------------------------------------
# Validation: a scenario compiled before anything runs
# ---------------------------------------------------------------------------


def test_a_scenario_that_compiles_is_validated_cleanly(gateway: Gateway) -> None:
    answer = _ok(gateway, gateway.owner, "validate_scene", {"scenario": small_scenario()})

    assert set(answer) == {"valid", "build_plan", "error"}
    assert answer["valid"] is True
    assert answer["error"] is None
    assert isinstance(answer["build_plan"], dict) and answer["build_plan"]

    again = _ok(
        gateway, gateway.owner, "validate_scene", {"scenario": small_scenario(), "no_cache": True}
    )
    assert again["valid"] is True


def test_the_scenario_of_a_shipped_scene_validates_for_the_python_engine(
    gateway: Gateway,
) -> None:
    """The way an agent works: read a scene the platform ships, then check a scenario like it."""
    shipped = _ok(gateway, gateway.other, "inspect_scene", {"bundle_id": "campus-small-walk"})
    scenario = shipped["scene"]["bundle"]["scenario"]

    answer = _ok(
        gateway,
        gateway.other,
        "validate_scene",
        {"scenario": scenario, "engine_backend": "python_ref"},
    )

    assert answer["valid"] is True
    assert answer["error"] is None


def test_a_scenario_the_engine_cannot_run_is_answered_as_invalid_rather_than_refused(
    gateway: Gateway,
) -> None:
    """What the compiler refuses is the answer to a dry run, not a failure of the call."""
    unknown = small_scenario()
    unknown["environment"]["propagation"]["type"] = "prop.no_such_model.v1"

    answer = _ok(gateway, gateway.owner, "validate_scene", {"scenario": unknown})

    assert answer["valid"] is False
    assert answer["build_plan"] is None
    assert answer["error"]["error_code"] == "CAPABILITY_MISMATCH"
    assert answer["error"]["message"]


# ---------------------------------------------------------------------------
# A live edit: estimated, recomputed and followed
# ---------------------------------------------------------------------------


def _ended(service: GatewayService, job_id: str) -> str:
    """How the job ``job_id`` ended, having waited for it to end."""
    deadline = time.monotonic() + 120.0
    while time.monotonic() < deadline:
        status = service.get_job(job_id).status
        if status is not JobStatus.PENDING and status is not JobStatus.RUNNING:
            return status.value
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not end in time")


def test_an_edit_is_estimated_at_once_and_not_taken(gateway: Gateway, tag: str) -> None:
    session_id = open_session(gateway, *small_site(tag))
    arguments = {"session_id": session_id, "edit": edit_of(session_id, LOWER_POWER)}

    estimate = _ok(gateway, gateway.owner, "edit_scene", arguments)

    # ``mode`` left out is an estimate, and the same one however often it is asked: only the
    # time the estimate took is not measured twice alike.
    again = _ok(gateway, gateway.owner, "edit_scene", {**arguments, "mode": "estimate"})
    measured = ("coverage_ratio", "mean_rsrp_dbm", "mean_sinr_db", "effective_throughput_mbps")
    assert {key: again["estimate"][key] for key in measured} == {
        key: estimate["estimate"][key] for key in measured
    }
    assert estimate["is_estimate"] is True
    assert estimate["session_id"] == session_id
    assert estimate["edit_seq"] == 1
    assert estimate["engine_backend"] == "python_ref"
    assert estimate["provenance"]
    assert {"coverage_ratio", "mean_rsrp_dbm", "stations", "terminals"} <= set(estimate["estimate"])
    # An estimate stores nothing and takes no edit.
    session = gateway.service.twin.get_session(gateway.owner, session_id)
    assert session.latest_edit_seq is None


@pytest.mark.parametrize(
    "patch",
    [
        pytest.param(SWITCH_OFF_STATION, id="station-switched-off"),
        pytest.param(
            {
                "target_kind": "node",
                "target_id": "bs-1",
                "field": "position_m",
                "value": [41.0, 50.0, 8.0],
            },
            id="station-moved",
        ),
        pytest.param(
            {"target_kind": "obstacle", "target_id": "wall", "op": "remove"}, id="wall-removed"
        ),
    ],
)
@pytest.mark.parametrize("mode", ["estimate", "recompute"])
def test_an_edit_that_touches_the_live_site_is_refused_and_not_taken(
    gateway: Gateway, tag: str, patch: dict[str, Any], mode: str
) -> None:
    session_id = open_session(gateway, *small_site(tag))

    refusal = _refused(
        gateway,
        gateway.owner,
        "edit_scene",
        {"session_id": session_id, "mode": mode, "edit": edit_of(session_id, patch)},
        "SITE_BOUNDARY_LOCKED",
        403,
    )

    assert refusal["details"]["reason"] == "live_site_changed"
    assert refusal["details"]["violations"]
    session = gateway.service.twin.get_session(gateway.owner, session_id)
    assert session.latest_edit_seq is None


def test_an_edit_naming_another_session_is_refused(gateway: Gateway, tag: str) -> None:
    """An edit is addressed by ``session_id``: one whose body names another session contradicts
    its own address, and is refused before it reaches either."""
    session_id = open_session(gateway, *small_site(tag))

    refusal = _refused(
        gateway,
        gateway.owner,
        "edit_scene",
        {"session_id": session_id, "edit": edit_of("twin-somewhere-else", LOWER_POWER)},
        "SCHEMA_VALIDATION_ERROR",
        400,
    )

    assert refusal["details"] == {"reason": "session_mismatch", "session_id": session_id}
    session = gateway.service.twin.get_session(gateway.owner, session_id)
    assert session.latest_edit_seq is None


def test_the_status_of_a_session_that_took_no_edit_is_not_found(gateway: Gateway, tag: str) -> None:
    session_id = open_session(gateway, *small_site(tag))

    refusal = _refused(
        gateway,
        gateway.owner,
        "edit_scene",
        {"session_id": session_id, "mode": "status"},
        "RESOURCE_NOT_FOUND",
        404,
    )

    assert refusal["details"] == {"session_id": session_id}


def test_a_session_no_store_holds_is_not_found(gateway: Gateway) -> None:
    for mode in ("estimate", "recompute", "status"):
        arguments: dict[str, Any] = {"session_id": "twin-nowhere", "mode": mode}
        if mode != "status":
            arguments["edit"] = edit_of("twin-nowhere", LOWER_POWER)
        _refused(gateway, gateway.owner, "edit_scene", arguments, "RESOURCE_NOT_FOUND", 404)


@pytest.mark.parametrize(
    "mode",
    [
        pytest.param("estimate", id="estimate"),
        pytest.param("recompute", id="recompute"),
        pytest.param("status", id="status"),
    ],
)
def test_another_users_session_is_not_found_and_nothing_of_them_leaks(
    gateway: Gateway, tag: str, mode: str
) -> None:
    session_id = open_session(gateway, *small_site(tag))
    arguments: dict[str, Any] = {"session_id": session_id, "mode": mode}
    if mode != "status":
        arguments["edit"] = edit_of(session_id, LOWER_POWER)

    answer = _call(gateway, gateway.other, "edit_scene", arguments)

    _refusal(answer, "RESOURCE_NOT_FOUND", 404)
    assert gateway.owner.user_id not in answer.text
    assert gateway.owner.username not in answer.text


def test_an_edit_is_recomputed_and_its_recomputation_followed_without_the_edit(
    gateway: Gateway, tag: str
) -> None:
    """An edit taken is recomputed by a Job, and ``mode=status`` follows that Job without the
    edit being sent again."""
    session_id = open_session(gateway, *small_site(tag))
    # The run an edit continues: the session's scene computed from the beginning.
    run = gateway.service.twin.run_session(gateway.owner, session_id)
    assert _ended(gateway.service, run.job_id) == "succeeded"
    base_run_id: str = gateway.service.get_job(run.job_id).result["run_id"]

    taken = _ok(
        gateway,
        gateway.owner,
        "edit_scene",
        {
            "session_id": session_id,
            "mode": "recompute",
            "edit": edit_of(session_id, LOWER_POWER, base_run_id=base_run_id),
        },
    )

    assert taken["session_id"] == session_id
    assert taken["edit_seq"] == 1
    assert taken["job_id"]
    assert taken["superseded_job_ids"] == []
    assert taken["resumed_from_s"] is None
    deadline = time.monotonic() + 120.0
    while True:
        status = _ok(
            gateway, gateway.owner, "edit_scene", {"session_id": session_id, "mode": "status"}
        )
        # The gateway marks a job ended before it makes the job's run the one its session
        # shows. ``succeeded`` alone therefore does not say the session has moved on: its
        # base_run_id can still be the run the edit was made on. Wait for both, so that
        # nothing read below is still changing.
        settled = status["base_run_id"] == status["run_id"]
        if status["status"] in _ENDED and (status["status"] != "succeeded" or settled):
            break
        assert time.monotonic() < deadline, status
        time.sleep(0.05)

    assert status["status"] == "succeeded", status
    assert status["job_id"] == taken["job_id"]
    assert status["edit_seq"] == 1
    assert status["run_id"] and status["run_id"] != base_run_id
    assert status["error_code"] is None
    # The session now continues from the edit's run, not from the run the edit was made on.
    assert status["base_run_id"] == status["run_id"]

    named = _ok(
        gateway,
        gateway.owner,
        "edit_scene",
        {"session_id": session_id, "mode": "status", "edit_seq": 1},
    )
    # What the Job recorded is the same whichever way its edit is named.
    for field in (
        "session_id",
        "edit_seq",
        "job_id",
        "status",
        "run_id",
        "resumed_from_s",
        "error_code",
        "error_message",
    ):
        assert named[field] == status[field], field
    assert named["base_run_id"] == status["run_id"]


# ---------------------------------------------------------------------------
# Malformed arguments: refused as the caller's mistake, and never an internal error
# ---------------------------------------------------------------------------

#: ``(tool, arguments, the argument at fault)``: every call here is malformed in one argument.
MALFORMED = [
    pytest.param("list_primitives", {"category": 5}, "category", id="primitives-category-number"),
    pytest.param(
        "list_primitives", {"category": ["mac"]}, "category", id="primitives-category-list"
    ),
    pytest.param("list_primitives", {"category": ""}, "category", id="primitives-category-empty"),
    pytest.param(
        "list_primitives", {"include_schemas": "yes"}, "include_schemas", id="primitives-flag-text"
    ),
    pytest.param(
        "list_primitives", {"include_schemas": 1}, "include_schemas", id="primitives-flag-number"
    ),
    pytest.param("list_venues", {"venue_id": 7}, "venue_id", id="venues-id-number"),
    pytest.param("list_venues", {"kind": "castle"}, "kind", id="venues-kind-unknown"),
    pytest.param(
        "list_constellations", {"ref": ["geo@1.0.0"]}, "ref", id="constellations-ref-list"
    ),
    pytest.param("list_plugins", {"kind": "script"}, "kind", id="plugins-kind-unknown"),
    pytest.param("list_scenes", {"venue_id": False}, "venue_id", id="scenes-id-flag"),
    pytest.param("inspect_scene", {}, "bundle_id", id="inspect-nothing-named"),
    pytest.param(
        "inspect_scene", {"venue_id": LAB[0]}, "version", id="inspect-venue-without-version"
    ),
    pytest.param(
        "inspect_scene", {"version": LAB[1]}, "venue_id", id="inspect-version-without-venue"
    ),
    pytest.param("inspect_scene", {"bundle_id": ""}, "bundle_id", id="inspect-empty-bundle-id"),
    pytest.param("save_venue", {}, "venue", id="venue-missing"),
    pytest.param("save_venue", {"venue": "not-an-object"}, "venue", id="venue-text"),
    pytest.param("save_venue", {"venue": ["not", "an", "object"]}, "venue", id="venue-list"),
    pytest.param("save_scene", {}, "bundle", id="scene-missing"),
    pytest.param("save_scene", {"bundle": "not-an-object"}, "bundle", id="scene-text"),
    pytest.param("save_scene", {"bundle": {"bundle_id": "x"}}, "name", id="scene-incomplete"),
    pytest.param("validate_scene", {}, "scenario", id="scenario-missing"),
    pytest.param("validate_scene", {"scenario": "not-an-object"}, "scenario", id="scenario-text"),
    pytest.param(
        "validate_scene", {"scenario": {"scenario_id": "s"}}, "duration_s", id="scenario-incomplete"
    ),
    pytest.param(
        "validate_scene",
        {"scenario": small_scenario(), "engine_backend": "fortran"},
        "engine_backend",
        id="backend-unknown",
    ),
    pytest.param(
        "validate_scene",
        {"scenario": small_scenario(), "engine_backend": 1},
        "engine_backend",
        id="backend-number",
    ),
    pytest.param(
        "validate_scene",
        {"scenario": small_scenario(), "no_cache": "yes"},
        "no_cache",
        id="no-cache-text",
    ),
    pytest.param("edit_scene", {}, "session_id", id="edit-without-session"),
    pytest.param("edit_scene", {"session_id": ""}, "session_id", id="edit-empty-session"),
    pytest.param("edit_scene", {"session_id": "twin-x"}, "edit", id="estimate-without-an-edit"),
    pytest.param(
        "edit_scene",
        {"session_id": "twin-x", "mode": "recompute"},
        "edit",
        id="recompute-without-an-edit",
    ),
    pytest.param(
        "edit_scene", {"session_id": "twin-x", "mode": "destroy"}, "mode", id="mode-unknown"
    ),
    pytest.param(
        "edit_scene", {"session_id": "twin-x", "mode": ["status"]}, "mode", id="mode-list"
    ),
    pytest.param(
        "edit_scene", {"session_id": "twin-x", "edit": "not-an-object"}, "edit", id="edit-text"
    ),
    pytest.param(
        "edit_scene",
        {"session_id": "twin-x", "edit": {"session_id": "twin-x"}},
        "delta_patch",
        id="edit-incomplete",
    ),
    pytest.param(
        "edit_scene",
        {"session_id": "twin-x", "mode": "status", "edit_seq": "1"},
        "edit_seq",
        id="status-sequence-text",
    ),
    pytest.param(
        "edit_scene",
        {"session_id": "twin-x", "mode": "status", "edit_seq": 0},
        "edit_seq",
        id="status-sequence-zero",
    ),
    pytest.param(
        "edit_scene",
        {"session_id": "twin-x", "mode": "status", "edit_seq": True},
        "edit_seq",
        id="status-sequence-flag",
    ),
]


@pytest.mark.parametrize(("name", "arguments", "at_fault"), MALFORMED)
def test_a_malformed_argument_is_refused_as_a_schema_error_naming_it(
    gateway: Gateway, name: str, arguments: dict[str, Any], at_fault: str
) -> None:
    """A malformed argument is the caller's to correct: the answer is a 400 that names the
    argument at fault, and never an internal error."""
    refusal = _refused(gateway, gateway.owner, name, arguments, "SCHEMA_VALIDATION_ERROR", 400)

    named = [refusal["details"].get("argument")]
    named += [error["field"] for error in refusal["details"].get("errors", [])]
    assert any(field == at_fault for field in named), refusal


# ---------------------------------------------------------------------------
# The context budget: a large answer is cut to fit, and stays one valid JSON object
# ---------------------------------------------------------------------------


def _bytes(payload: dict[str, Any]) -> int:
    """The size a budget is measured in: compact UTF-8 JSON under the strictest rules."""
    return len(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
            "utf-8"
        )
    )


def test_primitive_schemas_too_large_for_a_budget_are_cut_to_fit_it(gateway: Gateway) -> None:
    whole = _ok(gateway, gateway.other, "list_primitives", {"include_schemas": True})
    assert "truncated" not in whole
    assert _bytes(whole) > TIGHT_BUDGET

    cut = _ok(
        gateway, gateway.other, "list_primitives", {"include_schemas": True}, budget=TIGHT_BUDGET
    )

    assert cut["truncated"] is True
    assert cut["count"] == 25
    assert 0 < len(cut["primitives"]) < 25
    assert cut["primitives"] == whole["primitives"][: len(cut["primitives"])]
    assert cut["omitted_items"] == 25 - len(cut["primitives"])
    assert cut["total_bytes"] == _bytes(whole)
    # Without the schemas the same listing fits the budget whole.
    compact = _ok(gateway, gateway.other, "list_primitives", {}, budget=TIGHT_BUDGET)
    assert compact == _ok(gateway, gateway.other, "list_primitives", {})
    assert "truncated" not in compact


def test_one_constellation_fits_a_tight_budget_where_the_list_of_them_does_not(
    gateway: Gateway,
) -> None:
    full = _ok(
        gateway, gateway.other, "list_constellations", {"ref": "geo@1.0.0"}, budget=TIGHT_BUDGET
    )
    assert "truncated" not in full
    assert full["constellation_id"] == "geo"

    listed = _ok(gateway, gateway.other, "list_constellations", {}, budget=TIGHT_BUDGET)

    assert listed["truncated"] is True
    assert 0 < len(listed["constellations"]) < 5
    assert listed["omitted_items"] == 5 - len(listed["constellations"])
