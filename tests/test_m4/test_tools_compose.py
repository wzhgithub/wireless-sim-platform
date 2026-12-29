"""M4-T12 — the tool that composes a scene from a declaration, and the options of a console link.

:func:`wsim.mcp.tools_compose.register_compose_tools` registers ``compose_scenario``, a thin
adapter over :func:`~wsim.scene_builders.scenario_composer.compose_scenario` and over what the
gateway's twin gateway already stores. ``open_in_viewport`` gains six optional arguments, which its
link carries in its query string.

Everything runs for real: one ``GatewayService`` over a temporary ``SqliteArtifactStore``, three
accounts the gateway itself signs in, the real composer with the real compiler behind it, and
``McpServer.handle_message`` for every call. Nothing stands in for any of them, and the tools are
reached only through their public seam: what ``tools/call`` answers.

The scenes are made in a park of 400 m by 300 m with ``walk``, a closed loop of 80 m by 80 m taken
at 1.2 m/s. The campus declares two gateways that grant the uplink and a terminal between them,
which sends to the first gateway; walking, the terminal walks the loop as a pedestrian. Every node
of it mounts ``mac.ul_grant.v1``, which is mounted at both ends of a link or at neither.
"""

from __future__ import annotations

import copy
import json
import signal
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from types import FrameType
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit
from uuid import uuid4

import pytest

from wsim.compiler import validate_against_schema
from wsim.contracts import (
    EnvironmentSpec,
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
    ScenarioSpec,
    SchemaValidationError,
    TrafficFlowSpec,
    TwinSceneBundle,
    TwinVenue,
    VenueKind,
    sha256_canonical,
)
from wsim.gateway import GatewayService
from wsim.gateway.constellation_view import list_constellations
from wsim.mcp import DEFAULT_MAX_RESPONSE_BYTES, McpContext, McpServer
from wsim.mcp.tools_compose import register_compose_tools
from wsim.mcp.tools_scene import register_scene_tools
from wsim.mcp.tools_sim import register_sim_tools
from wsim.scene_builders.scenario_composer import (
    MAX_COMPOSED_FLOWS,
    MAX_COMPOSED_JAMMERS,
    MAX_COMPOSED_LINKS,
    MAX_COMPOSED_MCS,
    MAX_COMPOSED_NODES,
    MAX_DURATION_S,
    MAX_TOTAL_PRBS,
    SUPPORTED_LINK_ROLES,
    SUPPORTED_MAC_MODES,
    SUPPORTED_ROLES,
    bounding_venue,
    compose_scenario,
)
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord
from wsim.twin.live import live_site_state

NOT_FOUND = "RESOURCE_NOT_FOUND"
NOT_VALID = "SCHEMA_VALIDATION_ERROR"
LIVE_SITE = "SITE_BOUNDARY_LOCKED"
#: The largest whole number a signed 64-bit integer holds.
MAX_INT64 = (1 << 63) - 1
#: How every account of these tests signs in.
PASSPHRASE = "the-passphrase-of-every-account-of-these-tests"
#: The six arguments ``open_in_viewport`` added, in the order its link carries them.
OPTIONS = ("preset", "follow_node_id", "autoplay", "loop", "panel", "pip")

#: The radio every node of these scenes mounts unless a test says otherwise.
RADIO: dict[str, float] = {"center_freq_hz": 2.4e9, "bandwidth_hz": 20e6, "tx_power_dbm": 20.0}


# --------------------------------------------------------------------------
# What the tests run on
# --------------------------------------------------------------------------


def park(venue_id: str, **changes: Any) -> dict[str, Any]:
    """A park of 400 m by 300 m with a walking loop, as a document."""
    return {
        "venue_id": venue_id,
        "version": "1.0.0",
        "name": "The park",
        "kind": VenueKind.CAMPUS_3D.value,
        "seed": 7,
        "bounds_m": [0.0, 400.0, 0.0, 300.0, 0.0, 90.0],
        "routes": [
            {
                "route_id": "walk",
                "waypoints_m": [
                    [40.0, 40.0, 0.0],
                    [120.0, 40.0, 0.0],
                    [120.0, 120.0, 0.0],
                    [40.0, 120.0, 0.0],
                ],
                "closed_loop": True,
                "default_speed_mps": 1.2,
            }
        ],
        **changes,
    }


def node(node_id: str, role: str, place: tuple[float, float, float], **keys: Any) -> dict[str, Any]:
    """One node of a declaration, mounting the radio every node of these scenes mounts."""
    return {"node_id": node_id, "role": role, "position_m": list(place), **RADIO, **keys}


def campus(scenario_id: str, *, walking: bool = False, **changes: Any) -> dict[str, Any]:
    """Two gateways that grant the uplink and a terminal between them, which sends to the first
    gateway. ``walking``, the terminal walks the venue's loop as a pedestrian."""
    return {
        "scenario_id": scenario_id,
        "duration_s": 2.0,
        "nodes": [
            node("g1", "gateway", (0.0, 0.0, 10.0), mac="ul_grant"),
            node("g2", "gateway", (80.0, 0.0, 10.0), mac="ul_grant"),
            node(
                "ue-1",
                "terminal",
                (20.0, 20.0, 1.5),
                mac="ul_grant",
                **({"route_id": "walk"} if walking else {}),
            ),
        ],
        "flows": [
            {"src_node_id": "ue-1", "dst_node_id": "g1", "rate_pps": 50.0, "packet_size_bytes": 64}
        ],
        **changes,
    }


def every_section(scenario_id: str) -> dict[str, Any]:
    """A scene that declares every section a declaration has, each in more than one of its forms."""
    return {
        "scenario_id": scenario_id,
        "duration_s": 3.0,
        "title": "Every section",
        "description": "Links, flows, a jammer and a policy, each declared.",
        "version": "2.0.0",
        "environment": {"path_loss_exponent": 3.5, "noise_figure_db": 6.0},
        "nodes": [
            node(
                "g1",
                "gateway",
                (0.0, 0.0, 10.0),
                mac={"mode": "csma", "contention_window_slots": 31},
                noise_figure_db=6.0,
            ),
            node(
                "g2",
                "gateway",
                (80.0, 0.0, 10.0),
                mac="prb_ofdma",
                ul_scheduler="rr",
                total_prbs=25,
                terminal_type="small cell",
                metadata={"owner": "lab"},
            ),
            node("ue-1", "terminal", (20.0, 20.0, 1.5), route_id="walk"),
            node("jam-1", "jammer", (40.0, 40.0, 2.0)),
        ],
        "links": [
            {"src_node_id": "ue-1", "dst_node_id": "g1", "link_role": "backup"},
            {
                "link_id": "peer",
                "src_node_id": "g1",
                "src_interface_id": "rf0",
                "dst_node_id": "g2",
                "link_role": "backbone",
            },
            {"src_node_id": "g2", "dst_node_id": "g1"},
            {"src_node_id": "g2", "dst_node_id": "ue-1"},
        ],
        "flows": [
            {
                "src_node_id": "ue-1",
                "dst_node_id": "g2",
                "rate_pps": 40.0,
                "packet_size_bytes": 128,
                "model": "poisson",
                "mcs": 3,
            },
            {
                "flow_id": "down",
                "src_node_id": "g2",
                "dst_node_id": "ue-1",
                "rate_pps": 10.0,
                "packet_size_bytes": 64,
                "start_s": 0.5,
                "end_s": 2.5,
            },
        ],
        "jammers": [
            {
                "node_id": "jam-1",
                "waveform": "pulsed",
                "pulse_period_s": 0.001,
                "duty_cycle": 0.5,
                "start_s": 0.5,
                "end_s": 1.5,
            }
        ],
        "plugins": [
            {"plugin_id": "plugins_examples.handover_a3", "params": {"hysteresis_db": 9.0}}
        ],
    }


def wide(scenario_id: str, terminals: int = 126) -> dict[str, Any]:
    """Two gateways and as many terminals, left to join every terminal to every gateway both
    ways: a scene whose document is larger than the context budget."""
    walking = [
        node(f"ue-{step}", "terminal", (float(step % 10) * 8, float(step // 10) * 8, 1.5))
        for step in range(terminals)
    ]
    return {
        "scenario_id": scenario_id,
        "duration_s": 2.0,
        "nodes": [
            node("g0", "gateway", (0.0, 0.0, 10.0), mac="ul_grant"),
            node("g1", "gateway", (80.0, 0.0, 10.0), mac="ul_grant"),
            *(dict(item, mac="ul_grant") for item in walking),
        ],
        "flows": [
            {"src_node_id": "ue-0", "dst_node_id": "g0", "rate_pps": 50.0, "packet_size_bytes": 64}
        ],
    }


def tiny_scenario(scenario_id: str) -> dict[str, Any]:
    """The smallest scenario with packets to play back: two nodes forty metres apart, one link and
    one flow of a hundred packets a second for 0.3 s."""
    slot = {"frame_duration_s": 0.01, "slots_per_frame": 10, "tx_slots": [0]}
    interface = RadioInterfaceSpec(
        interface_id="rf0",
        band_center_hz=2.4e9,
        bandwidth_hz=20e6,
        tx_power_dbm=20.0,
        antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
        protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0", params=slot),
    )
    profile = NodeProfile(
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
        node_profiles={"node": profile},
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


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Rig]:
    """A real gateway over a temporary store, and the server a transport builds once it wires the
    composition tool in: the scene tools, the simulation tools and that one."""
    with SqliteArtifactStore(tmp_path_factory.mktemp("mcp-compose") / "store") as store:
        service = GatewayService(store)
        try:
            server = McpServer()
            register_scene_tools(server)
            register_sim_tools(server)
            register_compose_tools(server)
            admin = service.bootstrap_administrator("admin", PASSPHRASE)
            service.create_user(admin, "owner", PASSPHRASE, is_admin=False)
            service.create_user(admin, "other", PASSPHRASE, is_admin=False)
            signed_in = []
            for username in ("admin", "owner", "other"):
                session = service.sign_in(username, PASSPHRASE)
                actor = service.authenticate(session_id=session.session_id)
                assert actor is not None and actor.username == username
                signed_in.append(actor)
            yield Rig(service, server, signed_in[1], signed_in[2], signed_in[0])
        finally:
            service.close()


@pytest.fixture(scope="module")
def run(rig: Rig) -> JobResponse:
    """A run of the owner's that succeeded, submitted as the gateway's own API submits it."""
    request = JobSubmitRequest(
        job_kind=JobKind.SINGLE_RUN, scenario=ScenarioSpec.model_validate(tiny_scenario("t12-run"))
    )
    job = rig.service.submit_job(request, None, actor=rig.owner)
    deadline = time.monotonic() + 120.0
    while job.status not in (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED):
        assert time.monotonic() < deadline, f"job {job.job_id} did not end within 120 s"
        time.sleep(0.02)
        job = rig.service.get_job(job.job_id)
    assert job.status is JobStatus.SUCCEEDED, job
    return job


@pytest.fixture
def tag() -> str:
    """A short name of this test's own, so no two tests store a scene or a venue under one id."""
    return uuid4().hex[:10]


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
    text: str = result["content"][0]["text"]
    assert json.loads(text) == payload
    assert len(text.encode("utf-8")) <= DEFAULT_MAX_RESPONSE_BYTES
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


def _listed(server: McpServer) -> dict[str, dict[str, Any]]:
    """The tools of ``server`` as ``tools/list`` answers them, by name."""
    return {tool["name"]: tool for tool in server.list_tools()}


def _scene_ids(rig: Rig, actor: UserRecord) -> set[str]:
    """The ids of the scenes ``actor`` lists, read through the tool that lists them."""
    listed = _answer(rig, actor, "list_scenes")
    return {bundle["bundle_id"] for bundle in listed["bundles"]}


def _venue_ids(rig: Rig, actor: UserRecord) -> set[tuple[str, str]]:
    """The versions of the venues ``actor`` lists, read through the tool that lists them."""
    listed = _answer(rig, actor, "list_venues")
    return {(venue["venue_id"], venue["version"]) for venue in listed["venues"]}


# --------------------------------------------------------------------------
# What is registered, and what its schema says
# --------------------------------------------------------------------------


def test_the_tool_is_registered_under_its_name_on_every_server() -> None:
    first, second = McpServer(), McpServer()
    register_compose_tools(first)
    register_compose_tools(second)

    assert [tool["name"] for tool in first.list_tools()] == ["compose_scenario"]
    assert second.list_tools() == first.list_tools()
    assert first.list_tools()[0]["description"].strip()


def test_the_tool_sits_beside_the_tools_a_transport_registers_without_a_name_clash(
    rig: Rig,
) -> None:
    """A transport builds one server for every tool module: the names do not meet, and the
    server still lists them all by name."""
    names = [tool["name"] for tool in rig.server.list_tools()]

    assert names == sorted(names)
    assert names.count("compose_scenario") == 1
    assert {"open_in_viewport", "list_scenes", "save_scene", "list_venues"} <= set(names)


def test_the_schema_declares_the_declaration_and_the_two_ways_of_naming_a_venue() -> None:
    server = McpServer()
    register_compose_tools(server)
    tool = server.list_tools()[0]
    schema = tool["inputSchema"]
    properties = schema["properties"]

    assert schema["type"] == "object"
    assert list(properties) == ["spec", "venue", "venue_id", "venue_version", "base_seed", "save"]
    assert schema["required"] == ["spec"]
    for name, property_schema in properties.items():
        assert property_schema["description"].strip(), name
    seed = properties["base_seed"]
    assert {key: seed[key] for key in ("type", "minimum", "maximum", "default")} == {
        "type": "integer",
        "minimum": 0,
        "maximum": MAX_INT64,
        "default": 1,
    }
    assert properties["save"]["type"] == "boolean" and properties["save"]["default"] is False
    assert properties["venue"]["type"] == "object"
    assert {properties[name]["type"] for name in ("venue_id", "venue_version")} == {"string"}
    # The tool stores a scene where it is asked to, so it does not say that it only reads.
    assert "annotations" not in tool
    assert "tx_gain_db" not in tool["description"] and "rx_gain_db" not in tool["description"]


def test_the_declaration_the_schema_advertises_is_the_composers() -> None:
    """From ``tools/list`` alone an agent learns how to declare a scene, and is told nothing the
    composer refuses: a node sends with a power, and has no gain of its own to give."""
    server = McpServer()
    register_compose_tools(server)
    declared = server.list_tools()[0]["inputSchema"]["properties"]["spec"]
    written = json.dumps(declared)
    sections = declared["properties"]
    node_schema = sections["nodes"]["items"]

    assert declared["type"] == "object"
    assert sorted(declared["required"]) == ["duration_s", "nodes", "scenario_id"]
    assert set(sections) == {
        "scenario_id",
        "duration_s",
        "environment",
        "nodes",
        "links",
        "flows",
        "jammers",
        "plugins",
        "title",
        "description",
        "version",
    }
    for name in ("title", "description", "version", "links", "flows", "jammers", "plugins"):
        # A key a declaration gives as null is read as left out, and the schema says so.
        assert "null" in _types(sections[name]), name
    assert "tx_power_dbm" in node_schema["properties"]
    assert "tx_gain_db" not in written and "rx_gain_db" not in written
    assert sorted(node_schema["required"]) == [
        "bandwidth_hz",
        "center_freq_hz",
        "node_id",
        "position_m",
        "role",
        "tx_power_dbm",
    ]
    assert node_schema["properties"]["role"]["enum"] == list(SUPPORTED_ROLES)
    assert (
        sections["nodes"]["minItems"] == 1 and sections["nodes"]["maxItems"] == MAX_COMPOSED_NODES
    )
    assert sections["duration_s"]["exclusiveMinimum"] == 0
    assert sections["duration_s"]["maximum"] == MAX_DURATION_S
    assert sections["links"]["maxItems"] == MAX_COMPOSED_LINKS
    assert sections["flows"]["maxItems"] == MAX_COMPOSED_FLOWS
    assert sections["jammers"]["maxItems"] == MAX_COMPOSED_JAMMERS
    assert sections["flows"]["items"]["properties"]["mcs"]["maximum"] == MAX_COMPOSED_MCS
    assert sections["flows"]["items"]["properties"]["model"]["enum"] == ["cbr", "poisson"]
    assert sections["links"]["items"]["properties"]["link_role"]["enum"] == list(
        SUPPORTED_LINK_ROLES
    )
    assert "tdma" in _mac_modes(node_schema["properties"]["mac"])
    assert set(SUPPORTED_MAC_MODES) <= set(_mac_modes(node_schema["properties"]["mac"]))
    assert node_schema["properties"]["total_prbs"]["maximum"] == MAX_TOTAL_PRBS


def _types(property_schema: dict[str, Any]) -> list[str]:
    """The JSON types a property may have, as a list whether the schema writes one or many."""
    written = property_schema["type"]
    return [written] if isinstance(written, str) else list(written)


def _mac_modes(mac: dict[str, Any]) -> set[str]:
    """The names a node's ``mac`` may be written as."""
    names: set[str] = set()
    for alternative in mac.get("oneOf", [mac]):
        named = alternative.get("properties", {}).get("mode", alternative)
        names.update(named.get("enum", []))
    return names


@pytest.mark.parametrize(
    "declaration",
    [
        pytest.param(lambda tag: campus(f"{tag}-campus"), id="campus"),
        pytest.param(lambda tag: campus(f"{tag}-walk", walking=True), id="pedestrian"),
        pytest.param(lambda tag: every_section(f"{tag}-every"), id="every-section"),
        pytest.param(lambda tag: wide(f"{tag}-wide", terminals=4), id="joined-to-itself"),
        pytest.param(
            lambda tag: campus(f"{tag}-null", title=None, links=None, jammers=None),
            id="null-read-as-left-out",
        ),
    ],
)
def test_what_the_composer_composes_is_what_the_advertised_schema_accepts(
    declaration: Callable[[str], dict[str, Any]], tag: str
) -> None:
    """A client that checks a declaration against the advertised schema before sending it
    refuses nothing the composer would have composed."""
    server = McpServer()
    register_compose_tools(server)
    advertised = server.list_tools()[0]["inputSchema"]["properties"]["spec"]
    composed = declaration(tag)

    venue = TwinVenue.model_validate(park(f"{tag}-park"))
    compose_scenario(composed, venue=venue)  # the composer takes it ...
    validate_against_schema(
        composed, advertised, subject="the declaration"
    )  # ... and so does the schema


def test_the_advertised_schema_is_a_schema_a_validator_can_check() -> None:
    server = McpServer()
    register_compose_tools(server)
    advertised = server.list_tools()[0]["inputSchema"]["properties"]["spec"]

    # What the composer refuses by name is refused by the schema too, where the schema speaks.
    with pytest.raises(SchemaValidationError):
        validate_against_schema({"nodes": []}, advertised, subject="the declaration")


# --------------------------------------------------------------------------
# Composing a scene, and storing nothing
# --------------------------------------------------------------------------


def test_a_declaration_is_composed_as_the_composer_composes_it_and_nothing_is_stored(
    rig: Rig, tag: str
) -> None:
    declaration = campus(f"{tag}-campus")
    before = copy.deepcopy(declaration)
    scenes, venues = _scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)

    answer = _answer(rig, rig.owner, "compose_scenario", spec=declaration)

    expected = compose_scenario(declaration, base_seed=1)
    assert set(answer) == {"bundle", "venue_id", "venue_version", "digest", "saved"}
    assert answer["bundle"] == expected.model_dump(mode="json")
    assert answer["digest"] == sha256_canonical(expected)
    assert answer["saved"] is False
    # With no venue given, the scene stands in a venue made round its own nodes.
    assert answer["venue_id"] == bounding_venue(expected).venue_id
    assert answer["venue_id"].startswith("composed-") and answer["venue_version"] == "1.0.0"
    assert answer["bundle"]["venue"]["sha256"] == sha256_canonical(bounding_venue(expected))
    assert declaration == before  # the declaration is the caller's, and is left as it was
    assert (_scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)) == (scenes, venues)


def test_a_scene_in_a_venue_sent_as_a_document_walks_a_pedestrian_on_the_granted_uplink(
    rig: Rig, tag: str
) -> None:
    """The campus the matrix asks for: several gateways, a pedestrian, and ``mac.ul_grant.v1``."""
    venue = park(f"{tag}-park")
    declaration = campus(f"{tag}-walk", walking=True)
    venues = _venue_ids(rig, rig.owner)

    answer = _answer(rig, rig.owner, "compose_scenario", spec=declaration, venue=venue)

    expected = compose_scenario(declaration, venue=TwinVenue.model_validate(venue), base_seed=1)
    scenario = answer["bundle"]["scenario"]
    profiles = scenario["node_profiles"]
    mounted = {
        node_id: profiles[node["profile_id"]]["interfaces"][0]["protocol_stack"]["type"]
        for node_id, node in scenario["nodes"].items()
    }
    assert answer["bundle"] == expected.model_dump(mode="json")
    assert answer["digest"] == sha256_canonical(expected)
    assert mounted == {"g1": "mac.ul_grant.v1", "g2": "mac.ul_grant.v1", "ue-1": "mac.ul_grant.v1"}
    assert [node for node, kind in mounted.items() if kind.endswith("ul_grant.v1")] == [
        "g1",
        "g2",
        "ue-1",
    ]
    walker = scenario["nodes"]["ue-1"]
    assert walker["metadata"]["terminal_type"] == "pedestrian"
    assert profiles[walker["profile_id"]]["mobility"]["type"] == "mob.waypoints.v1"
    assert scenario["nodes"]["g1"]["metadata"]["terminal_type"] == "base_station"
    assert (answer["venue_id"], answer["venue_version"]) == (f"{tag}-park", "1.0.0")
    assert answer["bundle"]["venue"]["sha256"] == sha256_canonical(TwinVenue.model_validate(venue))
    assert answer["saved"] is False
    assert _venue_ids(rig, rig.owner) == venues  # a venue sent as a document is not stored


@pytest.mark.parametrize("seed", [0, 7, MAX_INT64], ids=["zero", "seven", "largest"])
def test_the_seed_given_is_the_seed_of_the_scene_and_none_given_is_the_composers(
    rig: Rig, tag: str, seed: int
) -> None:
    declaration = campus(f"{tag}-seeded-{seed}")

    seeded = _answer(rig, rig.owner, "compose_scenario", spec=declaration, base_seed=seed)
    unsaid = _answer(rig, rig.owner, "compose_scenario", spec=declaration)

    assert seeded["bundle"] == compose_scenario(declaration, base_seed=seed).model_dump(mode="json")
    assert seeded["bundle"]["scenario"]["base_seed"] == seed
    assert seeded["digest"] == sha256_canonical(compose_scenario(declaration, base_seed=seed))
    assert unsaid["bundle"] == compose_scenario(declaration, base_seed=1).model_dump(mode="json")
    # The seed is of the scene's streams alone: the venue made round it is named by it.
    assert seeded["venue_id"] != unsaid["venue_id"]


def test_a_scene_too_large_for_the_context_budget_is_cut_back_after_what_the_caller_needs(
    rig: Rig, tag: str
) -> None:
    """A scene of 128 nodes does not fit the context budget. The server answers with the start of
    the text in place of the scene, so the tool writes what the caller needs first: whether the
    scene was stored, its digest and the venue it stands in."""
    result = _call(rig, rig.owner, "compose_scenario", spec=wide(f"{tag}-wide"))
    payload: dict[str, Any] = result["structuredContent"]

    assert result["isError"] is False
    assert set(payload) == {"truncated", "original_bytes", "preview", "hint"}
    assert payload["truncated"] is True
    assert payload["original_bytes"] > DEFAULT_MAX_RESPONSE_BYTES
    digest = sha256_canonical(compose_scenario(wide(f"{tag}-wide"), base_seed=1))
    assert payload["preview"].startswith(
        f'{{"saved":false,"digest":"{digest}","venue_id":"composed-'
    )


def test_an_argument_sent_as_null_is_an_argument_left_out(rig: Rig, tag: str) -> None:
    declaration = campus(f"{tag}-nulls")

    unsaid = _answer(rig, rig.owner, "compose_scenario", spec=declaration)
    nulled = _answer(
        rig,
        rig.owner,
        "compose_scenario",
        spec=declaration,
        venue=None,
        venue_id=None,
        venue_version=None,
        base_seed=None,
        save=None,
    )

    assert nulled == unsaid
    assert nulled["saved"] is False


def test_a_list_two_nodes_share_is_no_cycle(rig: Rig, tag: str) -> None:
    """A cycle is an object that holds itself. Two nodes that stand on one and the same list, as
    no JSON text can make them, are not one."""
    place: list[float] = [0.0, 0.0, 10.0]
    standing_on = {"role": "gateway", "position_m": place, **RADIO, "mac": "ul_grant"}
    declaration = campus(
        f"{tag}-shared-list",
        nodes=[
            {"node_id": "g1", **standing_on},
            {"node_id": "g2", **standing_on},
            *campus(f"{tag}-shared-list")["nodes"][2:],
        ],
    )

    answer = _answer(rig, rig.owner, "compose_scenario", spec=declaration)

    assert answer["bundle"] == compose_scenario(declaration).model_dump(mode="json")
    assert declaration["nodes"][0]["position_m"] is place  # and the caller's list is left as it is


# --------------------------------------------------------------------------
# The venue the scene stands in
# --------------------------------------------------------------------------


def test_a_scene_is_composed_in_a_stored_venue_named_by_its_id_and_version(
    rig: Rig, tag: str
) -> None:
    venue = park(f"{tag}-park", version="2.1.0")
    rig.service.twin.save_venue(rig.owner, TwinVenue.model_validate(venue))
    declaration = campus(f"{tag}-stored")

    answer = _answer(
        rig,
        rig.owner,
        "compose_scenario",
        spec=declaration,
        venue_id=venue["venue_id"],
        venue_version="2.1.0",
        base_seed=7,
    )

    expected = compose_scenario(declaration, venue=TwinVenue.model_validate(venue), base_seed=7)
    assert answer["bundle"] == expected.model_dump(mode="json")
    assert answer["digest"] == sha256_canonical(expected)
    assert (answer["venue_id"], answer["venue_version"]) == (venue["venue_id"], "2.1.0")
    assert answer["bundle"]["venue"]["sha256"] == sha256_canonical(TwinVenue.model_validate(venue))
    assert answer["saved"] is False


def test_another_users_venue_is_not_found_and_nothing_says_whose_it_is(rig: Rig, tag: str) -> None:
    """A venue that belongs to another user is not found (404) for everybody else but an
    Administrator, exactly as over HTTP, whatever the caller already knows of it."""
    venue = park(f"{tag}-theirs")
    rig.service.twin.save_venue(rig.other, TwinVenue.model_validate(venue))
    declaration = campus(f"{tag}-peek")
    scenes = _scene_ids(rig, rig.owner)

    refused = _refusal(
        rig,
        rig.owner,
        "compose_scenario",
        NOT_FOUND,
        404,
        spec=declaration,
        venue_id=venue["venue_id"],
        venue_version="1.0.0",
        save=True,
    )
    assert refused["details"] == {"venue_id": venue["venue_id"], "version": "1.0.0"}
    assert rig.other.user_id not in refused["message"]
    assert rig.other.username not in refused["message"]
    assert _scene_ids(rig, rig.owner) == scenes  # refused before anything was composed or stored

    # A version the venue does not have is not found either, for whoever asks.
    _refusal(
        rig,
        rig.other,
        "compose_scenario",
        NOT_FOUND,
        404,
        spec=declaration,
        venue_id=venue["venue_id"],
        venue_version="9.9.9",
    )

    read = _answer(
        rig,
        rig.admin,
        "compose_scenario",
        spec=declaration,
        venue_id=venue["venue_id"],
        venue_version="1.0.0",
    )
    assert read["venue_id"] == venue["venue_id"]


@pytest.mark.parametrize(
    ("venue_id", "venue_version"),
    [
        pytest.param(True, True, id="id-and-version"),
        pytest.param(True, False, id="id-alone"),
        pytest.param(False, True, id="version-alone"),
    ],
)
def test_a_venue_named_both_as_a_document_and_by_id_is_refused(
    rig: Rig, tag: str, venue_id: bool, venue_version: bool
) -> None:
    """A venue is named one way: as a document, or by venue_id with venue_version. Sent both
    ways, the refusal names the argument that was the second way in."""
    scenes, venues = _scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)

    refused = _refusal(
        rig,
        rig.owner,
        "compose_scenario",
        NOT_VALID,
        400,
        spec=campus(f"{tag}-two-ways"),
        save=True,
        venue=park(f"{tag}-park"),
        venue_id=f"{tag}-park" if venue_id else None,
        venue_version="1.0.0" if venue_version else None,
    )

    assert refused["details"]["argument"] == ("venue_id" if venue_id else "venue_version")
    assert refused["details"]["reason"] == "ambiguous_argument"
    assert (_scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)) == (scenes, venues)


@pytest.mark.parametrize(
    ("named", "absent"),
    [
        pytest.param("venue_id", "venue_version", id="id-without-version"),
        pytest.param("venue_version", "venue_id", id="version-without-id"),
    ],
)
def test_a_venue_named_by_its_id_or_by_its_version_alone_is_refused(
    rig: Rig, tag: str, named: str, absent: str
) -> None:
    """A scene is bound to one version of a venue by its digest, so the version is never left to
    whichever is newest: venue_id and venue_version are given together."""
    scenes, venues = _scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)

    refused = _refusal(
        rig,
        rig.owner,
        "compose_scenario",
        NOT_VALID,
        400,
        spec=campus(f"{tag}-half-way"),
        save=True,
        **{named: f"{tag}-park"},
    )

    assert refused["details"]["argument"] == absent
    assert refused["details"]["reason"] == "missing_argument"
    assert absent in refused["message"] and named in refused["message"]
    assert (_scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)) == (scenes, venues)


def test_a_venue_that_is_not_a_twin_venue_is_refused_with_what_is_wrong_with_it(
    rig: Rig, tag: str
) -> None:
    refused = _refusal(
        rig,
        rig.owner,
        "compose_scenario",
        NOT_VALID,
        400,
        spec=campus(f"{tag}-broken-venue"),
        venue={"venue_id": f"{tag}-broken", "name": "A venue without a version"},
    )

    assert refused["details"]["argument"] == "venue"
    assert refused["details"]["reason"] == "malformed"
    errors = refused["details"]["errors"]
    assert {"version", "kind", "bounds_m"} <= {error["field"] for error in errors}
    for error in errors:
        assert set(error) == {"field", "message", "type"}
        assert error["message"] and error["type"]


# --------------------------------------------------------------------------
# Saving: the scene library, a stored venue, and what is never stored
# --------------------------------------------------------------------------


def test_a_saved_scene_is_stored_with_the_venue_made_round_it(rig: Rig, tag: str) -> None:
    declaration = campus(f"{tag}-kept")
    scenes, venues = _scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)
    theirs = _scene_ids(rig, rig.other)

    saved = _answer(rig, rig.owner, "compose_scenario", spec=declaration, save=True)

    expected = compose_scenario(declaration, base_seed=1)
    assert set(saved) == {"bundle", "venue_id", "venue_version", "digest", "saved"}
    assert saved["saved"] is True
    assert saved["bundle"] == expected.model_dump(mode="json")
    assert saved["digest"] == sha256_canonical(expected)
    assert (saved["venue_id"], saved["venue_version"]) == (
        bounding_venue(expected).venue_id,
        "1.0.0",
    )
    # The library lists the scene under the id the answer names and the digest it answered with.
    listed = _answer(rig, rig.owner, "list_scenes", venue_id=saved["venue_id"])
    assert [
        (item["bundle_id"], item["venue_version"], item["sha256"]) for item in listed["bundles"]
    ] == [(declaration["scenario_id"], "1.0.0", saved["digest"])]
    read = _answer(rig, rig.owner, "inspect_scene", bundle_id=saved["bundle"]["bundle_id"])
    assert read["scene"]["bundle"] == saved["bundle"]
    assert read["scene"]["sha256"] == saved["digest"]
    # The venue made round it is stored first, and it is the owner's alone.
    assert _venue_ids(rig, rig.owner) - venues == {(saved["venue_id"], "1.0.0")}
    assert (saved["venue_id"], "1.0.0") not in _venue_ids(rig, rig.other)
    assert _scene_ids(rig, rig.other) == theirs
    # Saving the same scene again stores nothing more, and answers the same.
    assert _answer(rig, rig.owner, "compose_scenario", spec=declaration, save=True) == saved
    assert _scene_ids(rig, rig.owner) - scenes == {declaration["scenario_id"]}


def test_a_scene_that_differs_from_one_stored_under_its_id_is_stored_under_an_id_of_its_own(
    rig: Rig, tag: str
) -> None:
    first = _answer(rig, rig.owner, "compose_scenario", spec=campus(f"{tag}-twice"), save=True)
    other = campus(
        f"{tag}-twice",
        flows=[
            {"src_node_id": "ue-1", "dst_node_id": "g1", "rate_pps": 80.0, "packet_size_bytes": 64}
        ],
    )

    second = _answer(rig, rig.owner, "compose_scenario", spec=other, save=True)

    assert second["saved"] is True
    assert second["bundle"]["bundle_id"] != first["bundle"]["bundle_id"]
    assert second["bundle"]["bundle_id"].startswith(f"{tag}-twice-")
    # The digest is of the scene as the library holds it, under the id it was given there.
    composed = compose_scenario(other, base_seed=1)
    assert {**second["bundle"], "bundle_id": f"{tag}-twice"} == composed.model_dump(mode="json")
    assert second["digest"] == sha256_canonical(TwinSceneBundle.model_validate(second["bundle"]))
    assert second["digest"] != sha256_canonical(composed)
    listed = {
        item["bundle_id"]: item["sha256"]
        for item in _answer(rig, rig.owner, "list_scenes", venue_id=first["venue_id"])["bundles"]
    }
    assert listed == {
        first["bundle"]["bundle_id"]: first["digest"],
        second["bundle"]["bundle_id"]: second["digest"],
    }
    # The library's copy of the first scene is as it was.
    kept = _answer(rig, rig.owner, "inspect_scene", bundle_id=first["bundle"]["bundle_id"])
    assert kept["scene"]["bundle"] == first["bundle"]


def test_a_scene_is_saved_in_the_shipped_venue_it_was_composed_in(rig: Rig, tag: str) -> None:
    declaration = campus(f"{tag}-shipped")
    venues = _venue_ids(rig, rig.owner)

    saved = _answer(
        rig,
        rig.owner,
        "compose_scenario",
        spec=declaration,
        venue_id="campus-small",
        venue_version="1.0.0",
        save=True,
    )

    shipped = rig.service.twin.get_venue(rig.owner, "campus-small", "1.0.0")
    expected = compose_scenario(declaration, venue=shipped.venue, base_seed=1)
    assert saved["saved"] is True
    assert saved["bundle"] == expected.model_dump(mode="json")
    assert (saved["venue_id"], saved["venue_version"]) == ("campus-small", "1.0.0")
    listed = _answer(rig, rig.owner, "list_scenes", venue_id="campus-small")
    assert [
        item["sha256"] for item in listed["bundles"] if item["bundle_id"] == f"{tag}-shipped"
    ] == [saved["digest"]]
    assert _venue_ids(rig, rig.owner) == venues  # a venue already stored is not stored again


def test_a_scene_is_saved_in_a_stored_venue_sent_as_a_document(rig: Rig, tag: str) -> None:
    venue = park(f"{tag}-park")
    rig.service.twin.save_venue(rig.owner, TwinVenue.model_validate(venue))
    venues = _venue_ids(rig, rig.owner)

    saved = _answer(
        rig, rig.owner, "compose_scenario", spec=campus(f"{tag}-document"), venue=venue, save=True
    )

    assert saved["saved"] is True and saved["venue_id"] == f"{tag}-park"
    assert saved["bundle"]["venue"]["sha256"] == sha256_canonical(TwinVenue.model_validate(venue))
    assert _venue_ids(rig, rig.owner) == venues
    assert (
        _answer(rig, rig.owner, "list_scenes", venue_id=f"{tag}-park")["bundles"][0]["bundle_id"]
        == f"{tag}-document"
    )


def test_a_scene_in_a_venue_no_library_holds_is_not_saved(rig: Rig, tag: str) -> None:
    venue = park(f"{tag}-nowhere")
    scenes, venues = _scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)

    refused = _refusal(
        rig,
        rig.owner,
        "compose_scenario",
        NOT_FOUND,
        404,
        spec=campus(f"{tag}-orphan"),
        venue=venue,
        save=True,
    )

    assert refused["details"] == {"venue_id": venue["venue_id"], "version": "1.0.0"}
    assert (_scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)) == (scenes, venues)


def locked_park(venue_id: str, *locked: str) -> dict[str, Any]:
    """The park with a ``Live Site`` that locks the nodes named."""
    return park(
        venue_id,
        site_boundary={
            "has_live_site": True,
            "locked_node_ids": list(locked),
            "boundary_statement": "the site is read only",
        },
    )


def campus_around(scenario_id: str, place: tuple[float, float, float]) -> dict[str, Any]:
    """The campus with its first gateway standing somewhere else."""
    return campus(
        scenario_id,
        nodes=[node("g1", "gateway", place, mac="ul_grant"), *campus(scenario_id)["nodes"][1:]],
    )


@pytest.mark.parametrize("named_by", ["document", "id"])
def test_a_scene_that_lacks_a_node_its_venues_live_site_locks_is_refused_and_nothing_is_stored(
    rig: Rig, tag: str, named_by: str
) -> None:
    """A node the ``Live Site`` locks is a node of every scene in its venue. The composer refuses
    the scene before the tool stores anything, whether the venue arrives as a document or by id."""
    venue = locked_park(f"{tag}-live", "g1")
    naming: dict[str, Any] = {"venue": venue}
    if named_by == "id":
        rig.service.twin.save_venue(rig.owner, TwinVenue.model_validate(venue))
        naming = {"venue_id": venue["venue_id"], "venue_version": "1.0.0"}
    declaration = campus(f"{tag}-unlocked")
    declaration["nodes"] = [
        node("g9", "gateway", (0.0, 0.0, 10.0), mac="ul_grant"),
        *declaration["nodes"][1:],
    ]
    scenes, venues = _scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)

    refused = _refusal(
        rig, rig.owner, "compose_scenario", NOT_VALID, 400, spec=declaration, save=True, **naming
    )

    assert refused["details"]["reason"] == "locked_node_missing"
    assert refused["details"]["missing_node_ids"] == ["g1"]
    assert refused["details"]["venue_id"] == f"{tag}-live"
    assert "argument" not in refused["details"]  # the composer's own refusal, passed on as it is
    assert (_scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)) == (scenes, venues)


def factory_park(venue_id: str) -> tuple[dict[str, Any], str]:
    """The park with a ``Live Site`` that locks ``g1`` and names the factory default of the site
    by its digest; and the id of the campus whose gateway stands where the site has it."""
    document = locked_park(venue_id, "g1")
    scenario_id = f"{venue_id}-factory"
    scene = compose_scenario(
        campus(scenario_id), venue=TwinVenue.model_validate(document), base_seed=1
    )
    digest = sha256_canonical(live_site_state(TwinVenue.model_validate(document), scene))
    return (
        {
            **document,
            "site_boundary": {
                **document["site_boundary"],
                "factory_default_snapshot_sha256": digest,
            },
        },
        scenario_id,
    )


def test_a_scene_that_moves_a_station_of_the_live_site_is_refused_by_the_gateway_and_not_saved(
    rig: Rig, tag: str
) -> None:
    """The composer holds every locked node to being a node of the scene; whether the scene leaves
    it as the site has it is the gateway's to judge when the scene is saved (403)."""
    venue, factory = factory_park(f"{tag}-site")
    rig.service.twin.save_venue(rig.owner, TwinVenue.model_validate(venue))
    venue_id = venue["venue_id"]
    scenes = _scene_ids(rig, rig.owner)

    refused = _refusal(
        rig,
        rig.owner,
        "compose_scenario",
        LIVE_SITE,
        403,
        spec=campus_around(f"{tag}-moved", (5.0, 0.0, 10.0)),
        venue_id=venue_id,
        venue_version="1.0.0",
        save=True,
    )
    assert refused["details"]["reason"] == "live_site_changed"
    assert refused["details"]["venue_id"] == venue_id
    assert any("g1" in violation for violation in refused["details"]["violations"])
    assert _scene_ids(rig, rig.owner) == scenes

    # A scene that leaves the station where the site has it is saved in the same venue.
    kept = _answer(
        rig,
        rig.owner,
        "compose_scenario",
        spec=campus_around(f"{tag}-as-is", (0.0, 0.0, 10.0)),
        venue_id=venue_id,
        venue_version="1.0.0",
        save=True,
    )
    assert kept["saved"] is True and kept["venue_id"] == venue_id
    assert factory  # the campus the factory default was taken over is a scene of this venue


def test_another_users_stored_scene_and_its_venue_are_not_found(rig: Rig, tag: str) -> None:
    saved = _answer(rig, rig.owner, "compose_scenario", spec=campus(f"{tag}-private"), save=True)
    hidden = _refusal(
        rig,
        rig.other,
        "compose_scenario",
        NOT_FOUND,
        404,
        spec=campus(f"{tag}-peek-at-private"),
        venue_id=saved["venue_id"],
        venue_version="1.0.0",
    )

    assert hidden["details"] == {"venue_id": saved["venue_id"], "version": "1.0.0"}
    assert (
        rig.owner.user_id not in hidden["message"] and rig.owner.username not in hidden["message"]
    )
    assert saved["bundle"]["bundle_id"] not in _scene_ids(rig, rig.other)
    assert (saved["venue_id"], "1.0.0") not in _venue_ids(rig, rig.other)
    _refusal(
        rig,
        rig.other,
        "open_in_viewport",
        NOT_FOUND,
        404,
        kind="scene",
        target_id=saved["bundle"]["bundle_id"],
    )


def test_a_second_user_saving_the_same_declaration_is_answered_as_for_another_users_venue(
    rig: Rig, tag: str
) -> None:
    """The venue made round a scene is named by the scene alone, so two users who compose one and
    the same declaration name one venue. The gateway gives a venue id to whoever stored a version
    under it first, and answers the second user as it answers another user's venue: not found
    (404), with nothing stored and nothing of the first user's changed."""
    declaration = campus(f"{tag}-shared")
    first = _answer(rig, rig.owner, "compose_scenario", spec=declaration, save=True)
    theirs = _scene_ids(rig, rig.other)

    refused = _refusal(
        rig, rig.other, "compose_scenario", NOT_FOUND, 404, spec=declaration, save=True
    )

    assert refused["details"] == {"venue_id": first["venue_id"]}
    assert rig.owner.user_id not in refused["message"]
    assert _scene_ids(rig, rig.other) == theirs
    assert _answer(rig, rig.owner, "compose_scenario", spec=declaration, save=True) == first


# --------------------------------------------------------------------------
# Arguments that cannot be read
# --------------------------------------------------------------------------


def holding_itself(document: dict[str, Any], key: str) -> dict[str, Any]:
    """``document`` holding itself under ``key``."""
    document[key] = document
    return document


def with_packet_size(scenario_id: str, size: Any) -> dict[str, Any]:
    """The campus whose flow sends packets of ``size`` bytes."""
    declaration = campus(scenario_id)
    declaration["flows"][0]["packet_size_bytes"] = size
    return declaration


def loop_holding_itself() -> list[Any]:
    """A list that holds itself."""
    loop: list[Any] = []
    loop.append(loop)
    return loop


def environment_holding_itself(declaration: dict[str, Any]) -> dict[str, Any]:
    """``declaration`` whose environment holds itself among its keys."""
    environment: dict[str, Any] = {}
    environment["path_loss_exponent"] = environment
    return {**declaration, "environment": environment}


def first_node(declaration: dict[str, Any], **keys: Any) -> dict[str, Any]:
    """``declaration`` with its first node given ``keys``."""
    nodes = declaration["nodes"]
    return {**declaration, "nodes": [{**nodes[0], **keys}, *nodes[1:]]}


def keyed_by_a_number(document: dict[str, Any]) -> dict[str | int, Any]:
    """``document`` with a key that is a number among its keys, as no JSON object has."""
    mixed: dict[str | int, Any] = {}
    mixed.update(document)
    mixed[7] = "x"
    return mixed


def both(tag: str, **keys: Any) -> dict[str, Any]:
    """The campus and a park, both sent, the park given ``keys``."""
    return {"spec": campus(f"{tag}-scene"), "venue": park(tag, **keys)}


#: What cannot be read as an argument. Each entry is what a call sends, the argument at fault and
#: the reason its refusal names. No JSON text carries a lone surrogate, a cycle or a number that
#: is not finite: each can still reach a handler, and is refused as the caller's own mistake.
UNREADABLE: list[pytest.ParameterSet] = [
    pytest.param(
        lambda tag: {"spec": campus(f"{tag}\ud800")}, "spec", "not_utf8", id="surrogate-in-text"
    ),
    pytest.param(
        lambda tag: {"spec": first_node(campus(tag), position_m=[0.0, 0.0, "\udfff"])},
        "spec",
        "not_utf8",
        id="surrogate-in-a-list",
    ),
    pytest.param(
        lambda tag: {"spec": first_node(campus(tag), metadata={"\ud800": "x"})},
        "spec",
        "not_utf8",
        id="surrogate-as-a-key",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "venue": park(f"{tag}\ud800")},
        "venue",
        "not_utf8",
        id="surrogate-in-venue",
    ),
    pytest.param(
        lambda tag: {"spec": holding_itself(campus(tag), "itself")},
        "spec",
        "cyclic",
        id="cyclic-object",
    ),
    pytest.param(
        lambda tag: {"spec": {**campus(tag), "links": loop_holding_itself()}},
        "spec",
        "cyclic",
        id="cyclic-list",
    ),
    pytest.param(
        lambda tag: {"spec": environment_holding_itself(campus(tag))},
        "spec",
        "cyclic",
        id="cyclic-nested",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "venue": holding_itself(park(tag), "description")},
        "venue",
        "cyclic",
        id="cyclic-venue",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "base_seed": 10**5000},
        "base_seed",
        "out_of_range",
        id="seed-of-thousands-of-digits",
    ),
    pytest.param(
        lambda tag: {"spec": with_packet_size(tag, 10**5000)},
        "spec",
        "out_of_range",
        id="whole-number-too-large-in-declaration",
    ),
    pytest.param(
        lambda tag: both(tag, seed=10**5000),
        "venue",
        "out_of_range",
        id="whole-number-too-large-in-venue",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag, duration_s=float("nan"))},
        "spec",
        "not_finite_number",
        id="not-a-number-in-declaration",
    ),
    pytest.param(
        lambda tag: both(tag, seed=float("inf")),
        "venue",
        "not_finite_number",
        id="infinite-in-venue",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "base_seed": True},
        "base_seed",
        "wrong_type",
        id="seed-true",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "base_seed": False},
        "base_seed",
        "wrong_type",
        id="seed-false",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "base_seed": "7"},
        "base_seed",
        "wrong_type",
        id="seed-as-text",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "base_seed": 7.0},
        "base_seed",
        "wrong_type",
        id="seed-as-a-float",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "base_seed": -1},
        "base_seed",
        "out_of_range",
        id="negative-seed",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "base_seed": MAX_INT64 + 1},
        "base_seed",
        "out_of_range",
        id="seed-over-the-largest",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "save": "true"},
        "save",
        "wrong_type",
        id="save-as-text",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "save": 1},
        "save",
        "wrong_type",
        id="save-as-one",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "save": 0},
        "save",
        "wrong_type",
        id="save-as-zero",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "save": []},
        "save",
        "wrong_type",
        id="save-as-a-list",
    ),
    pytest.param(lambda tag: {}, "spec", "missing_argument", id="declaration-missing"),
    pytest.param(lambda tag: {"spec": None}, "spec", "missing_argument", id="declaration-null"),
    pytest.param(
        lambda tag: {"spec": "two gateways and a terminal"},
        "spec",
        "wrong_type",
        id="declaration-as-text",
    ),
    pytest.param(
        lambda tag: {"spec": [campus(tag)]}, "spec", "wrong_type", id="declaration-as-a-list"
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "venue": "the park"},
        "venue",
        "wrong_type",
        id="venue-as-text",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "venue_id": 7, "venue_version": "1.0.0"},
        "venue_id",
        "wrong_type",
        id="venue-id-as-a-number",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "venue_id": " ", "venue_version": "1.0.0"},
        "venue_id",
        "empty",
        id="blank-venue-id",
    ),
    pytest.param(
        lambda tag: {"spec": campus(tag), "venue_id": f"{tag}-park", "venue_version": ""},
        "venue_version",
        "empty",
        id="blank-venue-version",
    ),
    pytest.param(
        lambda tag: {"spec": keyed_by_a_number(campus(tag))},
        "spec",
        "wrong_type",
        id="number-as-a-key-of-the-declaration",
    ),
    pytest.param(
        lambda tag: {"spec": campus(f"{tag}-scene"), "venue": keyed_by_a_number(park(tag))},
        "venue",
        "wrong_type",
        id="number-as-a-key-of-the-venue",
    ),
]


def _alarmed(signum: int, frame: FrameType | None) -> None:
    """What a call that has not answered in a minute raises, so that a test fails instead of
    hanging."""
    raise TimeoutError("the call did not answer within a minute")


@pytest.fixture
def impatient() -> Iterator[None]:
    """While the block runs, a call that does not answer within a minute fails the test."""
    earlier = signal.signal(signal.SIGALRM, _alarmed)
    signal.setitimer(signal.ITIMER_REAL, 60.0, 60.0)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, earlier)


@pytest.mark.parametrize(("sent", "at_fault", "reason"), UNREADABLE)
def test_an_argument_that_cannot_be_read_is_refused_as_a_schema_error_and_stores_nothing(
    rig: Rig,
    tag: str,
    impatient: None,
    sent: Callable[[str], dict[str, Any]],
    at_fault: str,
    reason: str,
) -> None:
    """Whatever is wrong with an argument, the caller is answered 400 with the argument named,
    and never an internal error; and nothing reaches the library or the venue store."""
    scenes, venues = _scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)

    refused = _refusal(
        rig,
        rig.owner,
        "compose_scenario",
        NOT_VALID,
        400,
        **{"save": True, **sent(tag)},
    )

    assert refused["details"]["argument"] == at_fault
    assert refused["details"]["reason"] == reason
    assert refused["message"].isprintable() and len(refused["message"]) < 1000
    assert (_scene_ids(rig, rig.owner), _venue_ids(rig, rig.owner)) == (scenes, venues)


def test_a_refusal_of_the_declaration_itself_is_the_composers_own(rig: Rig, tag: str) -> None:
    """What the composer refuses in a well-formed argument is refused as the composer refuses it:
    400, with the composer's reason and the place it names, and no argument of the tool's."""
    refused = _refusal(
        rig,
        rig.owner,
        "compose_scenario",
        NOT_VALID,
        400,
        spec=campus(f"{tag}-none", nodes=[]),
    )

    assert refused["details"]["reason"] == "missing_field"
    assert refused["details"]["section"] == "nodes"
    assert "argument" not in refused["details"]


# --------------------------------------------------------------------------
# The link that opens a target, with the options it now carries
# --------------------------------------------------------------------------

#: The names the two enumerated options carry.
PRESETS = ("overview", "street", "riverside", "top-down", "follow", "corner")
PANELS = ("open", "collapsed", "monitor", "edit", "analysis")
#: How long the id of a followed node may be, in characters.
LONGEST_FOLLOWED = 128
#: An id with whatever a query string gives a meaning to, and a character of another script.
FOLLOWED = "ue 7 & tab=2?x#1/'\"<b>终端"


def test_the_link_tool_declares_the_six_options_and_still_requires_only_what_it_did() -> None:
    server = McpServer()
    register_sim_tools(server)
    tool = _listed(server)["open_in_viewport"]
    schema = tool["inputSchema"]
    properties = schema["properties"]

    assert schema["required"] == ["kind", "target_id"]
    assert list(properties) == ["kind", "target_id", "version", "window_idx", *OPTIONS]
    assert properties["preset"]["enum"] == list(PRESETS)
    assert properties["panel"]["enum"] == list(PANELS)
    assert properties["follow_node_id"]["type"] == "string"
    assert properties["follow_node_id"]["maxLength"] == LONGEST_FOLLOWED
    assert {properties[name]["type"] for name in ("autoplay", "loop", "pip")} == {"boolean"}
    for name in OPTIONS:
        assert properties[name]["description"].strip(), name
        assert name in tool["description"]
        # Left out, an option is not carried at all: none has a default a client would send.
        assert "default" not in properties[name]
    assert tool["annotations"] == {"readOnlyHint": True}


def test_a_link_without_the_new_options_is_the_link_it_was(rig: Rig, run: JobResponse) -> None:
    """With no option sent, the link is what it was before there were any: byte for byte, for
    every kind of target and with every argument the tool already took. An option sent as null is
    an option not sent."""
    run_id = run.target_ref_id
    constellation = list_constellations()[0].ref
    wanted: tuple[tuple[str, str, dict[str, Any], dict[str, Any], str], ...] = (
        ("run", run_id, {}, {"run_id": run_id}, f"/twin/playback?run_id={run_id}"),
        (
            "run",
            run_id,
            {"window_idx": 2},
            {"run_id": run_id, "window_idx": 2},
            f"/twin/playback?run_id={run_id}&window_idx=2",
        ),
        (
            "scene",
            "campus-small-walk",
            {},
            {"bundle_id": "campus-small-walk"},
            "/twin/workbench?bundle_id=campus-small-walk",
        ),
        (
            "venue",
            "lab-studio",
            {},
            {"venue": "lab-studio", "version": "1.1.0"},
            "/twin?venue=lab-studio&version=1.1.0",
        ),
        (
            "venue",
            "lab-studio",
            {"version": "1.1.0"},
            {"venue": "lab-studio", "version": "1.1.0"},
            "/twin?venue=lab-studio&version=1.1.0",
        ),
        (
            "constellation",
            constellation,
            {},
            {"constellation": constellation},
            # A ref holds whatever it holds, an "@" among it: the link carries it encoded.
            f"/constellation-view?constellation={quote_plus(constellation, safe='')}",
        ),
    )
    nulls: dict[str, Any] = dict.fromkeys(OPTIONS)

    for kind, target_id, extra, params, url in wanted:
        link = _answer(rig, rig.owner, "open_in_viewport", kind=kind, target_id=target_id, **extra)
        unspoken = _answer(
            rig, rig.owner, "open_in_viewport", kind=kind, target_id=target_id, **extra, **nulls
        )

        assert link == {
            "kind": kind,
            "target_id": target_id,
            "url_path": url,
            "params": params,
        }
        assert unspoken == link


def test_a_link_carries_the_options_it_was_given_encoded(rig: Rig, run: JobResponse) -> None:
    """Six options on one link. Every space, symbol and character of another script is encoded,
    so nothing in the link is read as anything but the value of its own parameter."""
    run_id = run.target_ref_id

    link = _answer(
        rig,
        rig.owner,
        "open_in_viewport",
        kind="run",
        target_id=run_id,
        window_idx=1,
        preset="follow",
        follow_node_id=FOLLOWED,
        autoplay=True,
        loop=False,
        panel="monitor",
        pip=True,
    )

    carried = {
        "run_id": run_id,
        "window_idx": 1,
        "preset": "follow",
        "follow_node_id": FOLLOWED,
        "autoplay": "1",
        "loop": "0",
        "panel": "monitor",
        "pip": "1",
    }
    url = link["url_path"]
    assert link == {"kind": "run", "target_id": run_id, "url_path": url, "params": carried}
    assert url == "/twin/playback?" + urlencode(carried)
    assert url.isascii() and url.isprintable() and " " not in url
    assert not set("<>\"'\\") & set(url)
    assert parse_qs(urlsplit(url).query, strict_parsing=True) == {
        key: [str(value)] for key, value in carried.items()
    }


@pytest.mark.parametrize("flag", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("name", ["autoplay", "loop", "pip"])
def test_a_boolean_option_is_carried_as_1_or_0_only_where_it_is_sent(
    rig: Rig, run: JobResponse, name: str, flag: bool
) -> None:
    run_id = run.target_ref_id

    link = _answer(rig, rig.owner, "open_in_viewport", kind="run", target_id=run_id, **{name: flag})

    written = "1" if flag else "0"
    assert link["params"] == {"run_id": run_id, name: written}
    assert link["url_path"] == f"/twin/playback?run_id={run_id}&{name}={written}"


def test_every_preset_and_panel_the_schema_names_is_carried(rig: Rig, run: JobResponse) -> None:
    run_id = run.target_ref_id
    properties = _listed(rig.server)["open_in_viewport"]["inputSchema"]["properties"]

    for name in ("preset", "panel"):
        for value in properties[name]["enum"]:
            link = _answer(
                rig, rig.owner, "open_in_viewport", kind="run", target_id=run_id, **{name: value}
            )

            assert link["url_path"] == f"/twin/playback?run_id={run_id}&{name}={value}"
            assert link["params"] == {"run_id": run_id, name: value}


def test_a_followed_node_id_is_at_most_128_characters_long(rig: Rig, run: JobResponse) -> None:
    run_id = run.target_ref_id
    longest = "n" * LONGEST_FOLLOWED

    link = _answer(
        rig, rig.owner, "open_in_viewport", kind="run", target_id=run_id, follow_node_id=longest
    )
    refused = _refusal(
        rig,
        rig.owner,
        "open_in_viewport",
        NOT_VALID,
        400,
        kind="run",
        target_id=run_id,
        follow_node_id=longest + "n",
    )

    assert link["params"] == {"run_id": run_id, "follow_node_id": longest}
    assert refused["details"]["argument"] == "follow_node_id"
    assert refused["details"]["reason"] == "out_of_range"
    assert refused["details"]["maximum"] == LONGEST_FOLLOWED


#: An option no link can carry, the argument at fault and the reason its refusal names.
UNCARRIABLE: list[pytest.ParameterSet] = [
    pytest.param({"preset": "no-such-view"}, "preset", "not_one_of", id="preset-unknown"),
    pytest.param({"preset": ""}, "preset", "not_one_of", id="preset-empty"),
    pytest.param({"preset": 5}, "preset", "not_one_of", id="preset-a-number"),
    pytest.param({"preset": ["overview"]}, "preset", "not_one_of", id="preset-a-list"),
    pytest.param({"panel": "closed"}, "panel", "not_one_of", id="panel-unknown"),
    pytest.param({"panel": True}, "panel", "not_one_of", id="panel-a-boolean"),
    pytest.param({"autoplay": "1"}, "autoplay", "wrong_type", id="autoplay-as-text"),
    pytest.param({"autoplay": "true"}, "autoplay", "wrong_type", id="autoplay-spelled-out"),
    pytest.param({"autoplay": 1}, "autoplay", "wrong_type", id="autoplay-as-one"),
    pytest.param({"autoplay": 0}, "autoplay", "wrong_type", id="autoplay-as-zero"),
    pytest.param({"loop": "false"}, "loop", "wrong_type", id="loop-as-text"),
    pytest.param({"loop": 0}, "loop", "wrong_type", id="loop-as-zero"),
    pytest.param({"pip": "0"}, "pip", "wrong_type", id="pip-as-text"),
    pytest.param({"pip": []}, "pip", "wrong_type", id="pip-as-a-list"),
    pytest.param({"follow_node_id": ""}, "follow_node_id", "empty", id="followed-empty"),
    pytest.param({"follow_node_id": " \t"}, "follow_node_id", "empty", id="followed-blank"),
    pytest.param({"follow_node_id": 7}, "follow_node_id", "wrong_type", id="followed-a-number"),
    pytest.param(
        {"follow_node_id": ["ue-1"]}, "follow_node_id", "wrong_type", id="followed-a-list"
    ),
    pytest.param(
        {"follow_node_id": "\ud800"}, "follow_node_id", "not_utf8", id="followed-lone-surrogate"
    ),
    pytest.param(
        {"follow_node_id": "ue\r\nX-Injected: 1"},
        "follow_node_id",
        "control_character",
        id="followed-carriage-return",
    ),
    pytest.param(
        {"follow_node_id": "ue\x00"}, "follow_node_id", "control_character", id="followed-null"
    ),
    pytest.param(
        {"follow_node_id": "ue\x7f"}, "follow_node_id", "control_character", id="followed-delete"
    ),
    pytest.param(
        {"follow_node_id": "ue\x85"}, "follow_node_id", "control_character", id="followed-next-line"
    ),
    pytest.param(
        {"follow_node_id": "ue\x9f"},
        "follow_node_id",
        "control_character",
        id="followed-c1-control",
    ),
]


@pytest.mark.parametrize(("option", "at_fault", "reason"), UNCARRIABLE)
def test_an_option_a_link_cannot_carry_is_refused_as_a_schema_error(
    rig: Rig, run: JobResponse, option: dict[str, Any], at_fault: str, reason: str
) -> None:
    refused = _refusal(
        rig,
        rig.owner,
        "open_in_viewport",
        NOT_VALID,
        400,
        kind="run",
        target_id=run.target_ref_id,
        **option,
    )

    assert refused["details"]["argument"] == at_fault
    assert refused["details"]["reason"] == reason
    # A control character is named by its code point, and none is carried by the refusal.
    assert refused["message"].isprintable()


def test_an_option_that_cannot_be_carried_is_refused_whatever_the_target(
    rig: Rig, run: JobResponse
) -> None:
    """An argument is refused before anything is looked up: a call that cannot be read is 400 even
    for a target its caller may not read, and the same target is 404 once the call reads."""
    run_id = run.target_ref_id

    unreadable = _refusal(
        rig,
        rig.other,
        "open_in_viewport",
        NOT_VALID,
        400,
        kind="run",
        target_id=run_id,
        preset="bogus",
    )
    assert unreadable["details"]["argument"] == "preset"
    _refusal(
        rig,
        rig.other,
        "open_in_viewport",
        NOT_FOUND,
        404,
        kind="run",
        target_id=run_id,
        preset="overview",
    )


def test_options_do_not_open_what_the_caller_may_not_read(rig: Rig, run: JobResponse) -> None:
    _refusal(
        rig,
        rig.other,
        "open_in_viewport",
        NOT_FOUND,
        404,
        kind="run",
        target_id=run.target_ref_id,
        preset="overview",
        follow_node_id="a",
        autoplay=True,
        loop=True,
        panel="monitor",
        pip=True,
    )


def test_a_composed_scene_opens_in_the_console_by_the_id_it_was_stored_under(
    rig: Rig, tag: str
) -> None:
    saved = _answer(rig, rig.owner, "compose_scenario", spec=campus(f"{tag}-opened"), save=True)

    link = _answer(
        rig,
        rig.owner,
        "open_in_viewport",
        kind="scene",
        target_id=saved["bundle"]["bundle_id"],
        preset="overview",
        panel="edit",
        pip=True,
    )

    assert (
        link["url_path"]
        == f"/twin/workbench?bundle_id={tag}-opened&preset=overview&panel=edit&pip=1"
    )
