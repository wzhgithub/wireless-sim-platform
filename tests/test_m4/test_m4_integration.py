"""M4-T17 — the slices of M4 as one platform, end to end, with nothing doubled.

Nothing of the platform is replaced and nothing is patched. One ``GatewayService`` serves a real
``SqliteArtifactStore``, and every tool is reached through a live transport: ``POST /mcp`` of the
real :func:`wsim.gateway.create_gateway_app` application, through a ``TestClient``, and the real
:func:`wsim.mcp.transport_stdio.serve_stdio` over real pipes, whose stdin stays open across turns.
The accounts are made by the gateway itself — ``owner``, ``other`` and ``admin`` — and each calls
as themselves. The runs are made by the reference engine, the coverage field by the
``CoverageService``, the walks by the CSV walk mapper, and the figures by the pure modules of M4.

The matrix, in the order an agent meets it:

1. The 45 tools and the 4 prompts the server lists, identically over both transports.
2. A scene composed from a declaration and stored; its link in the console with six options; the
   walking campus on the granted uplink run by ``rr`` and by ``pf`` and read back with
   ``manage_run``.
3. A measured walk attached to a new version of a venue and fitted by ``calibrate_field``.
4. A satellite steered by the tool's figures and by the engine's own geometry, whose beam target
   a checkpoint carries into a fresh engine — once under a plain TDMA frame, and once with the
   timing of Release 17, which declares its own scheduling offset.
5. The electronic-warfare figures, the terrain, and the seven compute kernels on NumPy.
6. Data assets, a realtime stream, and the gates that keep an ordinary user out of the
   administrator's tools and of another tenant's records.
7. The two routing policies of M4-T06 inside a real ``TickBatchedControlBridge``, each over a run
   the runner archives.

Last, the M4 tools are asked over the stdio connection for what the earlier sections stored, and
answer exactly what they answer over HTTP.

``tests/test_m4`` is not a package, so this file imports nothing from another test file. Neither
routing policy is in the registry the gateway's own executor compiles against, so the runs under
them are compiled, bridged and archived through the compiler, the bridge and the runner directly.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import math
import os
import selectors
import threading
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient
from jsonschema.validators import validator_for

from plugins_examples import isl_routing_policy, manet_routing
from presets_examples.venues import campus_walk as walk
from wsim.compiler import compile_scenario
from wsim.contracts import (
    ArtifactIntegrityError,
    BuildPlan,
    EngineBackendKind,
    EnvironmentSpec,
    FaultSpec,
    HeterogeneousNodeSpec,
    LinkRole,
    LogicalLinkSpec,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PluginBinding,
    PluginManifest,
    RadioInterfaceSpec,
    RealtimeEventBatch,
    RunManifest,
    ScenarioSpec,
    TrafficFlowSpec,
    TriggerKind,
    TriggerPolicy,
    TwinSceneBundle,
    TwinVenue,
    UnauthenticatedError,
    VenueKind,
    sha256_canonical,
)
from wsim.contracts.constellation import Constellation, InterSatelliteLinks, OrbitalShell
from wsim.contracts.enums import ConfidenceLevel, FailureReasonCode, RunnerState
from wsim.contracts.models import ControlScope, OrbitSlot
from wsim.engine_ref import ReferenceDiscreteEventAdapter, reference_capability_manifest
from wsim.engine_ref.adapter import CHECKPOINT_ENGINE
from wsim.engine_ref.adjudication import PhyConfig
from wsim.engine_ref.checkpoint_state import STATE_FORMAT, export_state
from wsim.engine_ref.isl_routing import IslEdge, isl_routing_table, solve_isl_route
from wsim.engine_ref.ntn_rain import doppler_precompensate, rain_attenuation_db
from wsim.engine_ref.orbits import EARTH_RADIUS_M, ground_position_m, to_local_frame
from wsim.engine_ref.world import LoadedIrs, SimulationWorld
from wsim.gateway import GatewayService, create_gateway_app
from wsim.mcp import McpContext, McpServer
from wsim.mcp.transport_stdio import build_mcp_server, serve_stdio
from wsim.runtime.checkpoint import read_checkpoint, write_checkpoint
from wsim.runtime.control_bridge import TickBatchedControlBridge
from wsim.runtime.runner import run_simulation
from wsim.scene_builders.scenario_composer import bounding_venue
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord
from wsim.twin.coverage import measured_points_of
from wsim.twin.replay import read_run_traces

#: The eighteen tools M4 added (M4-T09 to M4-T12), as ``tools/list`` names them.
M4_TOOLS = (
    "algorithm_lab",
    "attach_measured_walk",
    "compose_scenario",
    "ew_terrain_compute",
    "gpu_compute_kernel",
    "ingest_data_asset",
    "manage_data_asset",
    "manage_gpu_host",
    "manage_realtime_poller",
    "manage_realtime_stream",
    "manage_run",
    "manage_scheduler",
    "manage_snapshot",
    "manage_terminology",
    "restore_site",
    "run_analysis",
    "steer_satellite_beam",
    "upload_gltf",
)
#: How many tools the server lists: the twenty-two of M2, the five of M3 and these eighteen.
TOOL_COUNT = 22 + 5 + len(M4_TOOLS)
#: The four built-in prompts, by name.
PROMPTS = ("calibrate-venue", "diagnose-link-failure", "discover-and-plan", "run-and-compare")
#: The protocol version the server answers an ``initialize`` with.
PROTOCOL_VERSION = "2025-03-26"

#: The keys of the envelope a failed call answers with.
ENVELOPE = frozenset({"error_code", "http_status", "message", "details", "hint"})
NOT_FOUND = "RESOURCE_NOT_FOUND"
NOT_VALID = "SCHEMA_VALIDATION_ERROR"
FORBIDDEN = "FORBIDDEN"
UNAVAILABLE = "ENGINE_UNAVAILABLE"

#: How every account of these tests signs in.
PASSPHRASE = "the-passphrase-of-every-account-of-these-tests"
#: How long a call waits for one answer: ``wait_for_job`` answers at its own deadline, which is
#: 60 s at the most, and a server that says nothing for longer fails the test instead of hanging.
ANSWER_TIMEOUT_S = 150.0
#: How often ``wait_for_job`` is made for one job. Each waits for 60 s at the most.
WAITS = 3

#: The request ids of these tests, never repeated inside one transport.
_IDS = count(1)


# ---------------------------------------------------------------------------
# How a tool is called: over HTTP, over stdio, and through nothing at all
# ---------------------------------------------------------------------------


class Answer(NamedTuple):
    """What one ``tools/call`` answered: its payload, and whether it is a failure."""

    payload: dict[str, Any]
    is_error: bool


class Caller:
    """One way of reaching the server's tools, bound to the account it calls as."""

    def ask(self, message: dict[str, Any]) -> dict[str, Any]:
        """The JSON-RPC response to one request: its id is the request's, and it is no error."""
        raise NotImplementedError

    def answer(self, name: str, arguments: dict[str, Any] | None = None) -> Answer:
        """What the tool ``name`` answers for ``arguments``.

        The payload is sent twice — as text for a model and as data for a client — and the two
        must agree. A tool's failure is a result and never a JSON-RPC error.
        """
        request = {"jsonrpc": "2.0", "id": next(_IDS), "method": "tools/call"}
        params: dict[str, Any] = {"name": name, "arguments": arguments or {}}
        body = self.ask({**request, "params": params})
        assert set(body) == {"jsonrpc", "id", "result"}, body
        result: dict[str, Any] = body["result"]
        assert set(result) == {"content", "structuredContent", "isError"}, result
        assert [block["type"] for block in result["content"]] == ["text"]
        text: str = result["content"][0]["text"]
        payload: dict[str, Any] = result["structuredContent"]
        assert isinstance(payload, dict) and json.loads(text) == payload
        assert "Traceback" not in text
        return Answer(payload, result["isError"] is True)

    def call(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """The payload of a call of ``name`` that is not a failure."""
        answer = self.answer(name, arguments)
        assert answer.is_error is False, answer.payload
        return answer.payload

    def refused(
        self, name: str, arguments: dict[str, Any], code: str, status: int
    ) -> dict[str, Any]:
        """The envelope of a call that failed with ``code``, which stands for the HTTP ``status``.

        A failed call is answered as a result whose ``isError`` is set. The status its code stands
        for travels inside the envelope, as the gateway's own route would answer it.
        """
        return _refusal_of(self.answer(name, arguments), code, status)


class HttpCaller(Caller):
    """The tools over ``POST /mcp`` of the real gateway application."""

    def __init__(self, client: TestClient, token: str) -> None:
        self._client = client
        self._headers = {"Authorization": f"Bearer {token}"}

    def ask(self, message: dict[str, Any]) -> dict[str, Any]:
        sent = {"jsonrpc": "2.0", **message, "id": next(_IDS)}
        response = self._client.post("/mcp", json=sent, headers=self._headers)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        body: dict[str, Any] = response.json()
        assert body.get("id") == sent["id"] and "error" not in body, body
        return body


class StdioCaller(Caller):
    """The tools over the real :func:`serve_stdio`, run in a thread over real pipes.

    The client's end of the server's stdin stays open for as long as the caller lives, as an MCP
    client keeps it: each line is answered while the connection is open. Every read of the
    server's stdout waits for a bounded time, so a server that says nothing fails the test.
    """

    def __init__(self, service: GatewayService, token: str | None) -> None:
        self._ids = count(1)
        self.exit_code: int | None = None
        self.failure: BaseException | None = None
        self._unread = b""
        server_reads, to_server = os.pipe()
        self._from_server, server_writes = os.pipe()
        #: The client's end of the server's stdin, as the pipe's own descriptor.
        self.to_server_fd = to_server
        self._to_server = os.fdopen(to_server, "w", encoding="utf-8")
        self._thread = threading.Thread(
            target=self._serve,
            args=(service, token, server_reads, server_writes),
            name="m4-integration-stdio-server",
            daemon=True,
        )
        self._thread.start()

    def _serve(
        self, service: GatewayService, token: str | None, server_reads: int, server_writes: int
    ) -> None:
        """Serve until our stdin is closed; keep how the server ended."""
        try:
            with (
                os.fdopen(server_reads, "r", encoding="utf-8") as source,
                os.fdopen(server_writes, "w", encoding="utf-8") as sink,
            ):
                self.exit_code = serve_stdio(service, token=token, stdin=source, stdout=sink)
        except BaseException as error:  # the test reads it when the server ends
            self.failure = error

    def send(self, message: dict[str, Any]) -> None:
        """Write one message as a line, and keep the connection open."""
        self._to_server.write(json.dumps(message, separators=(",", ":")) + "\n")
        self._to_server.flush()

    def notify(self, method: str) -> None:
        """Send a notification, which the server must never answer."""
        self.send({"jsonrpc": "2.0", "method": method})

    def ask(self, message: dict[str, Any]) -> dict[str, Any]:
        message = {**message, "id": next(self._ids)}
        self.send(message)
        line = self._line_within(ANSWER_TIMEOUT_S)
        body: Any = json.loads(line)
        assert isinstance(body, dict) and body.get("id") == message["id"], (
            f"the answer to {message['method']} was not the next line of stdout: {line[:300]}"
        )
        assert "error" not in body, body
        return body

    def wait_for_the_server(self) -> None:
        """Wait for the server's thread to end, as one that refused its caller does at once."""
        self._thread.join(timeout=ANSWER_TIMEOUT_S)
        assert not self._thread.is_alive(), "the stdio server did not end"

    def end(self) -> bytes:
        """Close the connection, as a client does when it is done, and wait for the server to
        end. Returns whatever it wrote to its stdout after its last answer."""
        self._to_server.close()
        self.wait_for_the_server()
        leftover = self._unread + self._read_to_the_end()
        return leftover

    def close(self) -> int:
        """End the connection as a client does; return how a healthy server exited.

        Nothing more may be left on the server's stdout, and the server must have ended at the
        end of its stdin.
        """
        leftover = self.end()
        assert self.failure is None, self.failure
        assert leftover == b"", (
            f"the server wrote to its stdout after its last answer: {leftover!r}"
        )
        assert self.exit_code == 0, self.exit_code
        return self.exit_code

    def _line_within(self, seconds: float) -> str:
        """The next line of the server's stdout without its newline, within ``seconds``.

        The pipe is read in pieces until a newline arrives, and whatever was read past that
        newline is kept for the next line: a reader of a text pipe could hold a second line in a
        buffer of its own, where ``select`` never sees it.
        """
        stop_at = time.monotonic() + seconds
        gathered = self._unread
        self._unread = b""
        with selectors.DefaultSelector() as readable:
            readable.register(self._from_server, selectors.EVENT_READ)
            while b"\n" not in gathered:
                left = stop_at - time.monotonic()
                assert left > 0 and readable.select(timeout=left), (
                    f"the server did not write a complete line within {seconds:g} s;"
                    f" its last output began {gathered[-200:]!r}"
                )
                chunk = os.read(self._from_server, 65536)
                assert chunk, f"the server closed its stdout inside a line: {gathered!r}"
                gathered += chunk
        line, newline, self._unread = gathered.partition(b"\n")
        assert newline
        return line.decode("utf-8")

    def _read_to_the_end(self) -> bytes:
        """Whatever the server left on its stdout, read to the end of the pipe."""
        gathered = b""
        with selectors.DefaultSelector() as readable:
            readable.register(self._from_server, selectors.EVENT_READ)
            while readable.select(timeout=ANSWER_TIMEOUT_S):
                chunk = os.read(self._from_server, 65536)
                if not chunk:
                    break
                gathered += chunk
        os.close(self._from_server)
        return gathered


class DirectCaller(Caller):
    """The tools through :meth:`McpServer.handle_message` and no transport at all."""

    def __init__(self, server: McpServer, service: GatewayService, actor: UserRecord) -> None:
        self._server = server
        self._context = McpContext(service=service, actor=actor)

    def ask(self, message: dict[str, Any]) -> dict[str, Any]:
        sent = {"jsonrpc": "2.0", **message, "id": next(_IDS)}
        response = self._server.handle_message(self._context, sent)
        assert response is not None and "error" not in response, response
        assert response["id"] == sent["id"]
        return response


class Account(NamedTuple):
    """One account as a transport meets it: the gateway's record and an access token of its own."""

    user: UserRecord
    token: str


class Rig(NamedTuple):
    """One real gateway: its application, the server a transport builds, and three accounts."""

    service: GatewayService
    client: TestClient
    server: McpServer
    owner: Account
    other: Account
    admin: Account

    def http(self, who: Account) -> HttpCaller:
        """The tools over ``POST /mcp``, called as ``who``."""
        return HttpCaller(self.client, who.token)

    def request(self, who: Account, method: str, path: str, **sent: Any) -> httpx.Response:
        """One request to the gateway application itself, identified as ``who``."""
        headers = {"Authorization": f"Bearer {who.token}"}
        response: httpx.Response = self.client.request(method, path, headers=headers, **sent)
        return response

    def call(
        self, who: Account, name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """The payload of a call of ``name`` over HTTP that is not a failure."""
        caller: HttpCaller = self.http(who)
        return caller.call(name, arguments)

    def refused(
        self, who: Account, name: str, arguments: dict[str, Any], code: str, status: int
    ) -> dict[str, Any]:
        """The envelope of a call over HTTP that failed with ``code``, at its HTTP status."""
        return self.http(who).refused(name, arguments, code, status)

    def settled(self, who: Account, job_id: str) -> dict[str, Any]:
        """The job ``job_id`` once ``wait_for_job`` has seen it end, as the tool last wrote it.

        A wait that ends in a timeout is made again, as the guide tells an agent to, up to
        :data:`WAITS` times.
        """
        for _ in range(WAITS):
            waited = self.call(who, "wait_for_job", {"job_id": job_id, "timeout_s": 60.0})
            assert set(waited) == {"job", "timed_out"}
            if waited["timed_out"] is False:
                job: dict[str, Any] = waited["job"]
                return job
        raise AssertionError(f"job {job_id} did not end while {WAITS} waits lasted")


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Rig]:
    """The gateway application itself over a real store in a temporary directory, with one
    connection kept to it, and its three accounts: the administrator the store is opened with and
    two ordinary users the gateway makes."""
    work = tmp_path_factory.mktemp("m4-integration")
    console = work / "console"
    console.mkdir()  # no front end is built here, so the application serves none
    with SqliteArtifactStore(work / "store") as store:
        service = GatewayService(store)
        try:
            admin = service.bootstrap_administrator("admin", PASSPHRASE)
            users = [
                service.create_user(admin, name, PASSPHRASE, is_admin=False)
                for name in ("alice", "bob")
            ]
            assert admin.is_admin and not any(user.is_admin for user in users)
            accounts = [
                Account(user, service.create_access_token(admin, user.user_id, "m4 tests")[1])
                for user in (admin, *users)
            ]
            application = create_gateway_app(service=service, console_dir=console)
            with TestClient(application) as client:
                yield Rig(
                    service, client, build_mcp_server(), accounts[1], accounts[2], accounts[0]
                )
        finally:
            service.close()


@pytest.fixture(scope="module")
def stdio(rig: Rig) -> Iterator[StdioCaller]:
    """The real stdio transport over the same gateway, called as the owner, for the whole module."""
    caller = StdioCaller(rig.service, rig.owner.token)
    try:
        yield caller
    finally:
        caller.close()


# ---------------------------------------------------------------------------
# 1. What the server lists, over both transports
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


def _assert_listed_soundly(tools: list[dict[str, Any]]) -> None:
    """``tools`` names :data:`TOOL_COUNT` tools once each, in the order of their names.

    Each is described and takes a valid JSON object schema, which describes every argument, names
    as required only arguments it describes, and refers to nothing outside itself.
    """
    names = [tool["name"] for tool in tools]
    assert len(names) == len(set(names)) == TOOL_COUNT
    assert names == sorted(names)
    assert set(M4_TOOLS) <= set(names)
    for tool in tools:
        schema = tool["inputSchema"]
        assert tool["description"].strip() and schema["type"] == "object", tool["name"]
        validator_for(schema).check_schema(schema)
        assert set(schema.get("required", ())) <= set(schema["properties"]), tool["name"]
        assert all(item["description"].strip() for item in schema["properties"].values())
        defined = schema.get("$defs", {})
        for reference in _references_of(schema):
            assert reference.removeprefix("#/$defs/") in defined, tool["name"]


def _assert_prompts_listed(prompts: list[dict[str, Any]]) -> None:
    """``prompts`` is the four built-in prompts, by name, each described with named arguments."""
    assert [prompt["name"] for prompt in prompts] == sorted(PROMPTS)
    for prompt in prompts:
        assert prompt["description"].strip()
        assert prompt["arguments"]
        assert all(
            set(item) == {"name", "description", "required"} and item["name"]
            for item in prompt["arguments"]
        )


def test_the_server_built_for_a_transport_holds_45_tools_and_4_prompts(rig: Rig) -> None:
    """What :func:`build_mcp_server` builds for either transport: exactly 45 tools — the
    twenty-two of M2, the five of M3 and the eighteen of M4 — and the 4 built-in prompts, none
    named twice, every tool under an input schema that is itself a valid JSON Schema."""
    tools, prompts = rig.server.list_tools(), rig.server.list_prompts()

    _assert_listed_soundly(tools)
    assert len(tools) == TOOL_COUNT and len(M4_TOOLS) == 18
    _assert_prompts_listed(prompts)


def test_both_live_transports_list_the_same_45_tools_and_4_prompts(
    rig: Rig, stdio: StdioCaller
) -> None:
    """Over stdio, on one connection that stays open: ``initialize`` is answered with the
    protocol and the server's name, a notification is never answered — the next line of stdout is
    the answer to the request sent after it — and ``tools/list`` and ``prompts/list`` answer
    exactly what ``POST /mcp`` answers of the real gateway application, which is what the server a
    transport builds holds. A prompt renders to the same text over both."""
    begun = stdio.ask(
        {
            "jsonrpc": "2.0",
            "method": "initialize",
            "params": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "m4-integration", "version": "0"},
            },
        }
    )
    assert begun["result"] == {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {"tools": {"listChanged": False}, "prompts": {"listChanged": False}},
        "serverInfo": {"name": "wireless-sim-platform", "version": "0.1.0"},
    }
    stdio.notify("notifications/initialized")

    def listed(caller: Caller, method: str) -> Any:
        return caller.ask({"jsonrpc": "2.0", "method": method})["result"]

    http, built = rig.http(rig.owner), DirectCaller(rig.server, rig.service, rig.owner.user)
    for method in ("tools/list", "prompts/list"):
        over_stdio, over_http, in_process = (listed(one, method) for one in (stdio, http, built))
        assert over_stdio == over_http == in_process
        assert set(over_http) == {method.split("/")[0]}
    tools = listed(stdio, "tools/list")["tools"]
    prompts = listed(stdio, "prompts/list")["prompts"]
    _assert_listed_soundly(tools)
    _assert_prompts_listed(prompts)

    # The fourth prompt, ``run-and-compare``, needs the id of a baseline run: it is asked for
    # in section 2, once a run exists.
    asked = [
        {"name": "discover-and-plan", "arguments": {"goal": "walk the campus on a granted uplink"}},
        {"name": "calibrate-venue", "arguments": {"venue_id": "campus-walk"}},
        {"name": "diagnose-link-failure", "arguments": {"run_id": "run-not-made"}},
    ]
    for request in asked:
        message = {"jsonrpc": "2.0", "method": "prompts/get", "params": request}
        rendered: dict[str, Any] = stdio.ask(message)["result"]
        assert rendered == http.ask(message)["result"]
        assert rendered["description"] and rendered["messages"]


def test_the_transports_serve_nobody_they_cannot_identify(rig: Rig) -> None:
    """A request of ``POST /mcp`` that names nobody is a 401, and no tool is run for it. The
    stdio server identifies its caller by an access token before a word of stdin is read: with
    none there is no connection — it refuses, reads nothing and writes nothing to its stdout."""
    anonymous = rig.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert anonymous.status_code == 401

    nameless = StdioCaller(rig.service, None)
    nameless.wait_for_the_server()

    # The server refused before it read a word, and gave up its end of the pipe: a line sent
    # now reaches nobody, and nothing was ever written to its stdout.
    assert isinstance(nameless.failure, UnauthenticatedError)
    assert nameless.exit_code is None
    with pytest.raises(OSError):
        os.write(nameless.to_server_fd, b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n')
    assert nameless.end() == b""


# ---------------------------------------------------------------------------
# 2. A scene composed from a declaration, linked in the console, run and read back
# ---------------------------------------------------------------------------

#: The radio every node of the composed campus mounts.
RADIO: dict[str, float] = {"center_freq_hz": 2.4e9, "bandwidth_hz": 20e6, "tx_power_dbm": 20.0}
#: The park the composed campus stands in: 400 m by 300 m, with a closed loop of 80 m by 80 m
#: that its pedestrian walks at 1.2 m/s.
PARK_ID = "walkers-park"
PARK_BOUNDS_M = (0.0, 400.0, 0.0, 300.0, 0.0, 90.0)
WALK_ID = "walk"
WALK_CORNERS_M = ((40.0, 40.0), (120.0, 40.0), (120.0, 120.0), (40.0, 120.0))
WALK_SPEED_MPS = 1.2
#: How long the composed campus runs, in seconds, and the packets each of its two flows sends.
CAMPUS_DURATION_S = 3.0
CAMPUS_RATE_PPS = 50
#: The granted uplink, as the engine names it.
UL_GRANT_MAC = "mac.ul_grant.v1"


def following(followed: str) -> tuple[dict[str, Any], dict[str, str]]:
    """The six options of ``open_in_viewport`` as an agent sends them to follow ``followed`` in the
    console's monitor with playback started and looping, and as the link carries them: a boolean
    is written ``"1"``."""
    sent: dict[str, Any] = {
        "preset": "follow",
        "follow_node_id": followed,
        "autoplay": True,
        "loop": True,
        "panel": "monitor",
        "pip": True,
    }
    carried = {name: "1" if value is True else str(value) for name, value in sent.items()}
    return sent, carried


def park() -> dict[str, Any]:
    """The park as a venue document, with its walking loop."""
    return {
        "venue_id": PARK_ID,
        "version": "1.0.0",
        "name": "Walkers' park",
        "kind": VenueKind.CAMPUS_3D.value,
        "seed": 7,
        "bounds_m": list(PARK_BOUNDS_M),
        "routes": [
            {
                "route_id": WALK_ID,
                "waypoints_m": [[east, north, 0.0] for east, north in WALK_CORNERS_M],
                "closed_loop": True,
                "default_speed_mps": WALK_SPEED_MPS,
            }
        ],
    }


def node(node_id: str, role: str, place: tuple[float, float, float], **keys: Any) -> dict[str, Any]:
    """One node of a declaration, mounting the radio every node of the campus mounts."""
    return {"node_id": node_id, "role": role, "position_m": list(place), **RADIO, **keys}


def declaration(scenario_id: str, *, walking: bool = True, **changes: Any) -> dict[str, Any]:
    """The declaration of the composed campus: two gateways that grant the uplink by proportional
    fairness, a pedestrian who walks the park's loop and a terminal that stands still. The two
    terminals each send to a gateway, and every node mounts the granted uplink."""
    walking_keys: dict[str, Any] = (
        {"route_id": WALK_ID, "terminal_type": "pedestrian"} if walking else {}
    )
    return {
        "scenario_id": scenario_id,
        "duration_s": CAMPUS_DURATION_S,
        "nodes": [
            node("gw-west", "gateway", (0.0, 0.0, 10.0), mac="ul_grant", ul_scheduler="pf"),
            node("gw-east", "gateway", (160.0, 0.0, 10.0), mac="ul_grant", ul_scheduler="pf"),
            node("ue-walk", "terminal", (20.0, 20.0, 1.5), mac="ul_grant", **walking_keys),
            node("ue-fixed", "terminal", (60.0, 60.0, 1.5), mac="ul_grant", terminal_type="fixed"),
        ],
        "flows": [
            {
                "src_node_id": "ue-walk",
                "dst_node_id": "gw-west",
                "rate_pps": float(CAMPUS_RATE_PPS),
                "packet_size_bytes": 64,
            },
            {
                "src_node_id": "ue-fixed",
                "dst_node_id": "gw-east",
                "rate_pps": float(CAMPUS_RATE_PPS),
                "packet_size_bytes": 64,
            },
        ],
        **changes,
    }


class Campus(NamedTuple):
    """What the owner made of the declaration: the park stored, the scene composed and stored in
    it, and the job that ran the scene's scenario and the run it made."""

    stored: dict[str, Any]
    saved: dict[str, Any]
    job_id: str
    run_id: str

    @property
    def scenario(self) -> dict[str, Any]:
        scenario: dict[str, Any] = self.saved["bundle"]["scenario"]
        return scenario

    @property
    def bundle_id(self) -> str:
        bundle_id: str = self.saved["bundle"]["bundle_id"]
        return bundle_id


@pytest.fixture(scope="module")
def campus(rig: Rig) -> Campus:
    """The owner stores the park, composes the campus in it with ``save=True``, and submits the
    stored scene's scenario as an agent submits one."""
    owner = rig.owner
    stored = rig.call(owner, "save_venue", {"venue": park()})
    saved = rig.call(
        owner,
        "compose_scenario",
        {"spec": declaration("walkers-campus"), "venue": park(), "save": True},
    )
    assert saved["saved"] is True and saved["venue_id"] == PARK_ID
    job = rig.call(owner, "submit_simulation", {"scenario": saved["bundle"]["scenario"]})
    ended = rig.settled(owner, job["job_id"])
    assert ended["status"] == "succeeded" and ended["error_code"] is None, ended
    return Campus(stored, saved, job["job_id"], ended["target_ref_id"])


def _assert_followed(
    link: dict[str, Any], kind: str, target: dict[str, str], path: str, carried: dict[str, str]
) -> None:
    """``link`` opens what ``target`` names, following a node with the six options in ``carried``.

    The query string parses to exactly what the tool says its parameters are — the target's own
    first and then the six options — and is written back from them to the very same text, so the
    round trip through ``parse_qs`` is clean.
    """
    assert set(link) == {"kind", "target_id", "url_path", "params"}
    assert link["kind"] == kind
    assert link["target_id"] == target[next(iter(target))]
    assert link["params"] == {**target, **carried}
    query = urlsplit(link["url_path"]).query
    assert link["url_path"] == f"{path}?{query}"
    parsed = parse_qs(query, strict_parsing=True)
    assert parsed == {name: [value] for name, value in link["params"].items()}
    assert urlencode(parsed, doseq=True) == query


def test_a_declaration_is_composed_stored_and_listed_with_the_venue_it_stands_in(
    rig: Rig, campus: Campus
) -> None:
    """``compose_scenario`` with ``save=True`` composes the declaration with the real compiler and
    stores the scene in the library, standing in the stored park: the scene the library holds is
    the scene the tool answered, under the digest it answered, and the venue it names is the one
    the owner stored.

    Several gateways, a pedestrian and ``mac.ul_grant.v1`` are in it: both gateways grant the
    uplink by proportional fairness, each on a slot grid of its own, the pedestrian walks the
    park's loop and the fixed terminal stands still, and the granted uplink is mounted at both
    ends of every link."""
    owner, saved, scenario = rig.owner, campus.saved, campus.scenario

    assert set(saved) == {"bundle", "digest", "saved", "venue_id", "venue_version"}
    assert (saved["saved"], saved["venue_id"], saved["venue_version"]) == (True, PARK_ID, "1.0.0")
    assert saved["digest"] == sha256_canonical(TwinSceneBundle.model_validate(saved["bundle"]))
    assert saved["bundle"]["venue"] == {
        "venue_id": PARK_ID,
        "version": "1.0.0",
        "sha256": campus.stored["sha256"],
    }

    nodes, profiles = scenario["nodes"], scenario["node_profiles"]
    stacks = {
        node_id: profiles[node["profile_id"]]["interfaces"][0]["protocol_stack"]
        for node_id, node in nodes.items()
    }
    assert set(nodes) == {"gw-west", "gw-east", "ue-walk", "ue-fixed"}
    assert {node_id: stack["type"] for node_id, stack in stacks.items()} == {
        node_id: UL_GRANT_MAC for node_id in nodes
    }
    west, east = stacks["gw-west"]["params"], stacks["gw-east"]["params"]
    assert (west["scheduler"], west["total_prbs"], west["slot_duration_s"]) == ("pf", 50, 0.001)
    # The second gateway plans its slots at its own share of a millisecond.
    assert (east["scheduler"], east["slot_offset_s"]) == ("pf", 0.0005)
    assert stacks["ue-walk"]["params"] == {} and stacks["ue-fixed"]["params"] == {}
    walker = nodes["ue-walk"]
    assert walker["metadata"] == {
        "terminal_type": "pedestrian",
        "route_id": WALK_ID,
        "speed_mps": str(WALK_SPEED_MPS),
    }
    assert profiles[walker["profile_id"]]["mobility"]["type"] == "mob.waypoints.v1"
    fixed = nodes["ue-fixed"]
    assert fixed["metadata"]["terminal_type"] == "fixed"
    assert profiles[fixed["profile_id"]]["mobility"]["type"] == "mob.static.v1"
    assert {nodes[name]["metadata"]["terminal_type"] for name in ("gw-west", "gw-east")} == {
        "base_station"
    }
    terminals, gateways = ("ue-fixed", "ue-walk"), ("gw-east", "gw-west")
    joined = sorted(
        (link["src_node_id"], link["dst_node_id"], link["link_role"])
        for link in scenario["logical_links"].values()
    )
    assert joined == sorted(
        [(node_id, gateway, "access") for node_id in terminals for gateway in gateways]
        + [(gateway, node_id, "access") for node_id in terminals for gateway in gateways]
        + [
            (gateway, other, "relay")
            for gateway in gateways
            for other in gateways
            if other != gateway
        ]
    )
    flows = list(scenario["traffic_flows"].values())
    assert sorted((flow["src_node_id"], flow["dst_node_id"]) for flow in flows) == [
        ("ue-fixed", "gw-east"),
        ("ue-walk", "gw-west"),
    ]
    assert all(flow["model"]["params"]["rate_pps"] == CAMPUS_RATE_PPS for flow in flows)

    # The library holds the scene under the id and the digest the answer named, for its owner.
    listed = [
        (item["bundle_id"], item["sha256"])
        for item in rig.call(owner, "list_scenes", {"venue_id": PARK_ID})["bundles"]
        if item["bundle_id"] == campus.bundle_id
    ]
    assert listed == [(campus.bundle_id, saved["digest"])]
    read = rig.call(owner, "inspect_scene", {"bundle_id": campus.bundle_id})["scene"]
    assert read["bundle"] == saved["bundle"] and read["sha256"] == saved["digest"]
    assert read["owner_user_id"] == owner.user.user_id
    kept = rig.service.twin.get_scene(owner.user, campus.bundle_id)
    assert kept.bundle == TwinSceneBundle.model_validate(saved["bundle"])
    assert kept.owner_user_id == owner.user.user_id
    venue = rig.call(owner, "inspect_scene", {"venue_id": PARK_ID, "version": "1.0.0"})["venue"]
    # The library's copy of the park is the document the owner sent, read as the contract reads
    # it, with the defaults the contract gives.
    kept_park = TwinVenue.model_validate(park())
    assert TwinVenue.model_validate(venue["venue"]) == kept_park
    assert venue["sha256"] == campus.stored["sha256"] == sha256_canonical(kept_park)


def test_a_declaration_that_names_no_venue_is_stored_with_the_venue_made_round_it(
    rig: Rig,
) -> None:
    """A declaration composed without a venue stands in one made round its own nodes. Stored, that
    venue is stored first, under the id the answer names, and it is the owner's alone."""
    owner = rig.owner
    before = {item["venue_id"] for item in rig.call(owner, "list_venues")["venues"]}

    saved = rig.call(
        owner,
        "compose_scenario",
        {"spec": declaration("unplaced-campus", walking=False), "save": True},
    )

    made = bounding_venue(TwinSceneBundle.model_validate(saved["bundle"]))
    assert saved["saved"] is True and saved["venue_id"] == made.venue_id
    assert made.venue_id.startswith("composed-") and saved["venue_version"] == made.version
    assert saved["bundle"]["venue"] == {
        "venue_id": made.venue_id,
        "version": made.version,
        "sha256": sha256_canonical(made),
    }
    stored = rig.call(owner, "inspect_scene", {"venue_id": made.venue_id, "version": made.version})[
        "venue"
    ]
    assert stored["venue"] == made.model_dump(mode="json")
    assert stored["sha256"] == sha256_canonical(made)
    assert stored["owner_user_id"] == owner.user.user_id
    after = {item["venue_id"] for item in rig.call(owner, "list_venues")["venues"]}
    # Stored once, it stays stored: on a store that already holds it nothing is added.
    assert made.venue_id in after and after - before <= {made.venue_id}
    assert (
        rig.call(owner, "list_scenes", {"venue_id": made.venue_id})["bundles"][0]["sha256"]
        == saved["digest"]
    )


def test_the_scene_and_its_run_open_in_the_console_following_the_pedestrian(
    rig: Rig, campus: Campus
) -> None:
    """``open_in_viewport`` with all six of its options builds a link to the stored scene, which
    the workbench opens, and to the run of that scene, which the playback page opens. In each the
    pedestrian is followed, playback starts by itself and loops, the monitor is open and so is the
    small view. Every option is carried once in the query string and parses back cleanly."""
    owner = rig.owner
    sent, carried = following("ue-walk")

    scene = rig.call(
        owner, "open_in_viewport", {"kind": "scene", "target_id": campus.bundle_id, **sent}
    )
    _assert_followed(scene, "scene", {"bundle_id": campus.bundle_id}, "/twin/workbench", carried)
    assert scene["params"]["follow_node_id"] == "ue-walk"

    run = rig.call(owner, "open_in_viewport", {"kind": "run", "target_id": campus.run_id, **sent})
    _assert_followed(run, "run", {"run_id": campus.run_id}, "/twin/playback", carried)
    assert run["params"]["follow_node_id"] == "ue-walk"


def test_the_composed_scene_runs_on_the_engine_and_manage_run_reads_its_run_back(
    rig: Rig, campus: Campus
) -> None:
    """The stored scene's scenario, submitted through ``submit_simulation``, runs on the reference
    engine: both flows deliver every packet. ``manage_run`` reads the run back as the store holds
    it — its manifest, its metrics, the playback's description and its first windows."""
    owner = rig.owner
    ended = rig.settled(owner, campus.job_id)
    assert ended["status"] == "succeeded" and ended["result"]["run_id"] == campus.run_id
    packets = 2 * CAMPUS_RATE_PPS * CAMPUS_DURATION_S
    metrics: dict[str, Any] = ended["result"]["metrics"]
    assert metrics["total_e2e_packets_sent"] == metrics["total_e2e_packets_delivered"] == packets
    assert metrics["e2e_delivery_ratio"] == 1.0
    # Two stations grant on one band without knowing of one another, so a first attempt may fail
    # on its checksum and be sent again. Nothing else fails, and every packet arrives.
    assert set(metrics["failure_reason_counts"]) <= {"CRC_FAILED"}
    assert metrics["total_hop_transmissions"] >= metrics["total_hop_successes"] == packets

    shown = rig.call(owner, "manage_run", {"action": "get_run", "run_id": campus.run_id})
    assert set(shown) == {"manifest"}
    manifest = shown["manifest"]
    assert manifest == rig.service.store.get_run_manifest(campus.run_id).model_dump(mode="json")
    assert (manifest["run_id"], manifest["engine_backend"]) == (campus.run_id, "python_ref")
    assert (manifest["termination_reason"], manifest["runner_state"]) == ("completed", "succeeded")
    assert manifest["metrics_summary"] == metrics
    assert manifest["scenario_id"] == campus.scenario["scenario_id"]

    measured = rig.call(owner, "manage_run", {"action": "get_metrics", "run_id": campus.run_id})
    assert set(measured) == {"run_id", "metrics", "confidence_level", "analysis_reports"}
    assert (measured["run_id"], measured["metrics"]) == (campus.run_id, metrics)
    assert measured["confidence_level"] == ConfidenceLevel.MODEL_ASSUMPTION.value
    # The run was analyzed by the platform's own comparison analyzer.
    (report,) = measured["analysis_reports"].values()
    assert set(measured["analysis_reports"]) == {"plugins_examples.comparison_analyzer@1.0.0"}
    assert (report["run_id"], report["scenario_id"]) == (campus.run_id, "walkers-campus")

    meta = rig.call(owner, "manage_run", {"action": "playback_meta", "run_id": campus.run_id})
    assert (meta["run_id"], meta["scenario_id"]) == (campus.run_id, "walkers-campus")
    assert (meta["duration_s"], meta["window_ms"], meta["frame_count"]) == (
        CAMPUS_DURATION_S,
        100,
        30,
    )
    assert {node["node_id"] for node in meta["nodes"]} == set(campus.scenario["nodes"])
    page = rig.call(
        owner,
        "manage_run",
        {"action": "playback_frames", "run_id": campus.run_id, "from_idx": 0, "limit": 30},
    )
    assert set(page) == {"run_id", "frames", "from_idx", "limit", "next_from_idx", "total_frames"}
    assert (page["total_frames"], page["next_from_idx"]) == (30, None)
    assert [frame["window_index"] for frame in page["frames"]] == list(range(30))
    assert (page["frames"][0]["start_s"], page["frames"][-1]["stop_s"]) == (0.0, CAMPUS_DURATION_S)
    stations = {station["node_id"] for station in page["frames"][0]["stations"]}
    assert stations == {"gw-west", "gw-east"}
    assert {terminal["node_id"] for terminal in page["frames"][0]["terminals"]} == {
        "ue-fixed",
        "ue-walk",
    }
    assert all(
        terminal["serving_node_id"] in stations
        for frame in page["frames"]
        for terminal in frame["terminals"]
    )
    # The pedestrian walks the loop while the run lasts: it does not stand where it set out.
    first, last = page["frames"][0]["terminals"], page["frames"][-1]["terminals"]
    set_out = {terminal["node_id"]: terminal["position_m"] for terminal in first}
    arrived = {terminal["node_id"]: terminal["position_m"] for terminal in last}
    assert arrived["ue-walk"] != set_out["ue-walk"]
    assert arrived["ue-fixed"] == set_out["ue-fixed"]


# ---------------------------------------------------------------------------
# The walking campus on the granted uplink, by each order
# ---------------------------------------------------------------------------

#: The two orders in which the station of the walking campus grants its uplink.
GRANT_SCHEDULERS = ("rr", "pf")
#: What the walking campus offers in its minute: four flows, none of which stops early.
WALK_PACKETS = round(
    (walk.UPLINK_A_PPS + walk.UPLINK_B_PPS + walk.DOWNLINK_A_PPS + walk.DOWNLINK_B_PPS)
    * walk.DURATION_S
)
#: The nodes of the walking campus.
WALK_STATION, WALK_PEDESTRIAN, WALK_FIXED = "gnb-01", "pedestrian-a", "terminal-b"


class Granted(NamedTuple):
    """The walking campus on the granted uplink under one order, as the owner stored and ran it."""

    scheduler: str
    bundle: TwinSceneBundle
    job_id: str
    run_id: str


@pytest.fixture(scope="module")
def granted(rig: Rig) -> dict[str, Granted]:
    """For each order, the shipped walking venue's scene on the granted uplink — stored in the
    scene library, and its scenario submitted and run to its end."""
    owner = rig.owner
    venue = rig.service.twin.get_venue(owner.user, walk.VENUE_ID, walk.VENUE_VERSION).venue
    made: dict[str, Granted] = {}
    for scheduler in GRANT_SCHEDULERS:
        bundle = walk.build_campus_walk_granted_bundle(venue, scheduler=scheduler)
        stored = rig.call(owner, "save_scene", {"bundle": bundle.model_dump(mode="json")})
        assert stored["sha256"] == sha256_canonical(bundle)
        job = rig.call(
            owner, "submit_simulation", {"scenario": bundle.scenario.model_dump(mode="json")}
        )
        ended = rig.settled(owner, job["job_id"])
        assert ended["status"] == "succeeded" and ended["error_code"] is None, ended
        made[scheduler] = Granted(scheduler, bundle, job["job_id"], ended["target_ref_id"])
    return made


def test_the_walking_campus_delivers_every_packet_on_the_granted_uplink_under_either_order(
    rig: Rig, granted: dict[str, Granted]
) -> None:
    """The shipped walking campus, on the uplink its station grants by an equal turn and by
    proportional fairness, runs its minute on the reference engine under each order. Nothing is
    lost under either: a slot of fifty blocks holds two of the campus's packets, and no more than
    two links ever wait for a grant at once."""
    assert set(granted) == set(GRANT_SCHEDULERS)
    assert WALK_PACKETS == 42000
    for scheduler, run in granted.items():
        assert run.bundle.bundle_id == f"{walk.VENUE_ID}-granted-{scheduler}"
        assert run.bundle.venue.venue_id == walk.VENUE_ID
        station = run.bundle.scenario.node_profiles[walk.GRANTING_STATION_PROFILE].interfaces[0]
        assert (station.protocol_stack.type, station.protocol_stack.params["scheduler"]) == (
            UL_GRANT_MAC,
            scheduler,
        )
        ended = rig.settled(rig.owner, run.job_id)
        assert ended["status"] == "succeeded" and ended["result"]["run_id"] == run.run_id
        metrics: dict[str, Any] = ended["result"]["metrics"]
        assert metrics["total_e2e_packets_sent"] == metrics["total_e2e_packets_delivered"]
        assert metrics["total_e2e_packets_delivered"] == WALK_PACKETS
        assert metrics["failure_reason_counts"] == {} and metrics["e2e_delivery_ratio"] == 1.0
        kept = rig.service.store.get_run_manifest(run.run_id)
        assert kept.engine_backend is EngineBackendKind.PYTHON_REF
        assert (kept.termination_reason, kept.locked_plugins) == ("completed", ())
        assert kept.metrics_summary.total_e2e_packets_delivered == WALK_PACKETS


@pytest.mark.parametrize("scheduler", GRANT_SCHEDULERS)
def test_manage_run_reads_a_granted_run_back_through_its_manifest_metrics_playback_and_export(
    rig: Rig, granted: dict[str, Granted], scheduler: str
) -> None:
    """``manage_run`` reads a run of the granted campus as the store holds it: the manifest, the
    metrics with their confidence, the playback's description, its first windows — where the
    station has granted each terminal the blocks of the packets it sent — and an export whose
    text reaches the caller whole, as its digest says."""
    owner, run = rig.owner, granted[scheduler]
    run_id = run.run_id

    shown = rig.call(owner, "manage_run", {"action": "get_run", "run_id": run_id})
    assert set(shown) == {"manifest"}
    manifest = shown["manifest"]
    assert manifest == rig.service.store.get_run_manifest(run_id).model_dump(mode="json")
    assert (manifest["run_id"], manifest["engine_backend"]) == (run_id, "python_ref")
    assert (manifest["termination_reason"], manifest["runner_state"]) == ("completed", "succeeded")
    assert set(manifest["artifact_checksums"]) == {"event_trace", "packet_trace"}

    measured = rig.call(owner, "manage_run", {"action": "get_metrics", "run_id": run_id})
    assert set(measured) == {"run_id", "metrics", "confidence_level", "analysis_reports"}
    assert (measured["run_id"], measured["metrics"]) == (run_id, manifest["metrics_summary"])
    assert measured["confidence_level"] == ConfidenceLevel.MODEL_ASSUMPTION.value
    assert measured["metrics"]["total_e2e_packets_delivered"] == WALK_PACKETS

    meta = rig.call(owner, "manage_run", {"action": "playback_meta", "run_id": run_id})
    assert (meta["run_id"], meta["scenario_id"], meta["engine_backend"]) == (
        run_id,
        f"{walk.VENUE_ID}-granted-{scheduler}",
        "python_ref",
    )
    assert (meta["duration_s"], meta["window_ms"], meta["frame_count"]) == (
        walk.DURATION_S,
        100,
        600,
    )
    assert {node["node_id"] for node in meta["nodes"]} == {
        WALK_STATION,
        WALK_PEDESTRIAN,
        WALK_FIXED,
    }
    # A plain submission carries no script of timed actions, so the playback has no events.
    assert meta["events"] == []

    page = rig.call(
        owner, "manage_run", {"action": "playback_frames", "run_id": run_id, "limit": 3}
    )
    assert set(page) == {"run_id", "frames", "from_idx", "limit", "next_from_idx", "total_frames"}
    assert (page["total_frames"], page["from_idx"], page["next_from_idx"]) == (600, 0, 3)
    assert [frame["window_index"] for frame in page["frames"]] == [0, 1, 2]
    (station,) = page["frames"][0]["stations"]
    assert (station["node_id"], station["attached_terminals"], station["online"]) == (
        WALK_STATION,
        2,
        True,
    )
    # In a window of a hundred slots the station grants 1,400 of its 5,000 blocks: each terminal
    # has sent 35 packets, and a packet of the campus takes 20 blocks.
    assert station["prb_utilization"] == pytest.approx(1400 / 5000)
    first = {terminal["node_id"]: terminal for terminal in page["frames"][0]["terminals"]}
    assert set(first) == {WALK_PEDESTRIAN, WALK_FIXED}
    assert all(terminal["prb_used"] == 700 for terminal in first.values())
    assert all(terminal["serving_node_id"] == WALK_STATION for terminal in first.values())
    # Half a minute in, the pedestrian has walked 48 m east along the road.
    later = rig.call(
        owner,
        "manage_run",
        {"action": "playback_frames", "run_id": run_id, "from_idx": 300, "limit": 1},
    )
    (walking,) = [
        item for item in later["frames"][0]["terminals"] if item["node_id"] == WALK_PEDESTRIAN
    ]
    assert walking["position_m"][0] == pytest.approx(-40.0 + walk.WALK_SPEED_MPS * 30.0, abs=0.2)
    assert walking["position_m"][1] == pytest.approx(first[WALK_PEDESTRIAN]["position_m"][1])
    assert walking["lost_packets"] == 0

    exported = rig.call(
        owner,
        "manage_run",
        {"action": "export_run", "run_id": run_id, "format": "csv", "limit_frames": 2},
    )
    assert set(exported) == {
        "format",
        "content",
        "filter",
        "sha256",
        "record_count",
        "records_sha256",
    }
    assert (exported["format"], exported["record_count"]) == ("csv", 2)
    assert hashlib.sha256(exported["content"].encode("utf-8")).hexdigest() == exported["sha256"]
    rows = list(csv.reader(io.StringIO(exported["content"])))
    assert rows[0][:4] == ["run_id", "confidence_level", "manifest_sha256", "engine_backend"]
    windows = {row[rows[0].index("window_index")] for row in rows[1:]}
    assert windows == {"0", "1"}
    head = {
        "run_id": run_id,
        "scenario_id": f"{walk.VENUE_ID}-granted-{scheduler}",
        "engine_backend": "python_ref",
        "confidence_level": ConfidenceLevel.MODEL_ASSUMPTION.value,
        "manifest_sha256": sha256_canonical(RunManifest.model_validate(manifest)),
        "duration_s": walk.DURATION_S,
        "window_ms": 100,
    }
    assert exported["records_sha256"] == sha256_canonical([head])
    # Every row names the run, how far it can be trusted and the digest of its manifest. A
    # window is written as four rows: the network, the station and the two terminals.
    assert rows[0][:5] == [
        "run_id",
        "confidence_level",
        "manifest_sha256",
        "engine_backend",
        "window_index",
    ]
    assert len(rows) == 1 + 2 * 4
    for row in rows[1:]:
        assert row[:4] == [run_id, "model_assumption", head["manifest_sha256"], "python_ref"]


def test_a_run_of_the_granted_campus_opens_in_the_console_following_its_pedestrian(
    rig: Rig, granted: dict[str, Granted]
) -> None:
    """The link to a run of the granted campus carries all six options, following the pedestrian
    the campus walks along its road."""
    run = granted["rr"]
    sent, carried = following(WALK_PEDESTRIAN)

    link = rig.call(rig.owner, "open_in_viewport", {"kind": "run", "target_id": run.run_id, **sent})

    _assert_followed(link, "run", {"run_id": run.run_id}, "/twin/playback", carried)


# ---------------------------------------------------------------------------
# 3. A measured walk attached to a venue, and the field fitted to it
# ---------------------------------------------------------------------------

#: The grid the coverage field of the composed campus is computed over: every 20 m of the park.
GRID_STEP_M = 20.0
GRID: dict[str, Any] = {"bounds_m": list(PARK_BOUNDS_M[:4]), "step_m": GRID_STEP_M}
#: Where a survey took its readings: every 20 m along the park's loop, so on the field's points.
#: Each inner tuple is one side of the loop, in the order the survey walked it.
WALK_SIDES_M = (
    ((40.0, 40.0), (60.0, 40.0), (80.0, 40.0), (100.0, 40.0), (120.0, 40.0)),
    ((120.0, 60.0), (120.0, 80.0), (120.0, 100.0), (120.0, 120.0)),
    ((100.0, 120.0), (80.0, 120.0), (60.0, 120.0), (40.0, 120.0)),
    ((40.0, 100.0), (40.0, 80.0), (40.0, 60.0)),
)
WALK_POINTS_M = tuple(point for side in WALK_SIDES_M for point in side)
#: What the survey found against the model: its readings are the model's, stretched and shifted.
SURVEY_SLOPE, SURVEY_OFFSET_DB = 1.2, -2.0
#: How the survey's logger names its probe and the cell it was served by, and the nodes of the
#: composed campus these stand for.
PROBE_ID, CELL_ID = "probe-7", "cell-1"
SURVEY_BINDING: dict[str, str] = {PROBE_ID: "ue-walk", CELL_ID: "gw-west"}
#: The walk as the venue that ships it names it, and the version of the park that ships it.
SURVEY_ID, SURVEY_VERSION = "tuesday-walk", "1.1.0"
SURVEY_NOTE = "Walked on Tuesday by the east gate"


def survey_of(model_dbm: Sequence[float]) -> str:
    """The CSV of the survey as its logger writes it: one reading every 20 m along the loop — the
    pedestrian's pace makes that one reading every 20/1.2 seconds — in the metres of the park.

    ``model_dbm`` is what the coverage field says where each reading was taken; the survey measured
    that stretched by the slope and shifted by the offset, to the hundredth of a decibel the logger
    writes.
    """
    lines = ["time,x,y,rsrp_dbm,ue_id,cell_id"]
    pace_s = GRID_STEP_M / WALK_SPEED_MPS
    for index, (point, model) in enumerate(zip(WALK_POINTS_M, model_dbm, strict=True)):
        measured = round(SURVEY_SLOPE * model + SURVEY_OFFSET_DB, 2)
        east, north = point
        lines.append(f"{index * pace_s:g},{east:g},{north:g},{measured:.2f},{PROBE_ID},{CELL_ID}")
    return "\n".join(lines) + "\n"


def measured_of(model_dbm: Sequence[float]) -> list[float]:
    """What the survey measured where the model says ``model_dbm``."""
    return [round(SURVEY_SLOPE * model + SURVEY_OFFSET_DB, 2) for model in model_dbm]


class Survey(NamedTuple):
    """The coverage field of the composed campus, the walk attached to the park and the fit of the
    field to it."""

    field: dict[str, Any]
    model_dbm: list[float]
    attached: dict[str, Any]
    fitted: dict[str, Any]


@pytest.fixture(scope="module")
def survey(rig: Rig, campus: Campus) -> Survey:
    """The owner computes the coverage field of the composed campus, attaches to a new version of
    the park a walk whose readings the survey took along the loop, and asks ``calibrate_field`` for
    the fit of the field to that walk."""
    owner = rig.owner
    field = rig.call(
        owner,
        "compute_coverage",
        {"venue_id": PARK_ID, "bundle_id": campus.bundle_id, "grid": GRID},
    )
    values: list[list[float]] = field["values"]
    model_dbm = [
        values[round(north / GRID_STEP_M)][round(east / GRID_STEP_M)]
        for east, north in WALK_POINTS_M
    ]
    attached = rig.call(
        owner,
        "attach_measured_walk",
        {
            "venue_id": PARK_ID,
            "version": "1.0.0",
            "new_version": SURVEY_VERSION,
            "csv_text": survey_of(model_dbm),
            "field_id": SURVEY_ID,
            "name": "Tuesday's walk",
            "source_note": SURVEY_NOTE,
            "node_id_map": SURVEY_BINDING,
        },
    )
    fitted = rig.call(
        owner,
        "calibrate_field",
        {
            "request": {
                "venue_id": PARK_ID,
                "field_id": field["field_id"],
                "asset_id": SURVEY_ID,
                "asset_version": SURVEY_VERSION,
            }
        },
    )
    return Survey(field, model_dbm, attached, fitted)


def test_a_measured_walk_is_attached_to_a_new_version_of_the_venue(
    rig: Rig, campus: Campus, survey: Survey
) -> None:
    """The coverage field of the composed campus is computed over the park by the built-in ray
    caster, and it varies along the park's loop by more than ten decibels.

    ``attach_measured_walk`` maps the survey's CSV with the real walk mapper and makes its
    readings a measured walk that a new version of the park ships, stored as the platform's own
    venues ship theirs: a document in the store, named by its digest. The version the walk was
    attached to is not changed, and nothing says a program made the readings."""
    owner, field, attached = rig.owner, survey.field, survey.attached
    models = survey.model_dbm

    assert (field["venue_id"], field["venue_version"]) == (PARK_ID, "1.0.0")
    assert (field["source"], field["metric"], field["unit"]) == (
        "builtin_ray_caster",
        "rsrp_dbm",
        "dBm",
    )
    assert (len(field["values"]), len(field["values"][0])) == (16, 21)
    assert "truncated" not in field
    assert max(models) - min(models) > 10.0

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
    assert (attached["field_id"], attached["asset_version"]) == (SURVEY_ID, SURVEY_VERSION)
    assert (attached["point_count"], attached["row_count"]) == (len(WALK_POINTS_M),) * 2
    walk = attached["field"]
    assert (walk["field_id"], walk["name"], walk["kind"]) == (
        SURVEY_ID,
        "Tuesday's walk",
        "measured_walk",
    )
    # No method is named, as for a walk a campaign recorded: the readings are a measurement.
    assert walk["method"] == ""
    assert walk["source_note"].startswith(SURVEY_NOTE + ";")
    assert attached["source_sha256"] in walk["source_note"]
    assert (
        attached["source_sha256"] == hashlib.sha256(survey_of(models).encode("utf-8")).hexdigest()
    )
    assert attached["binding_map"]["raw_to_node_id"] == SURVEY_BINDING
    assert attached["detected_columns"]["rsrp_dbm"] == "rsrp_dbm"

    # The walk is the bytes its reference names: they hash to its digest and read back as the
    # batch the mapper made, with the readings where they were taken.
    payload = rig.service.store.verify_file_sha256(walk["uri"], walk["artifact_sha256"])
    document = payload.read_bytes()
    assert hashlib.sha256(document).hexdigest() == walk["artifact_sha256"]
    points = measured_points_of(RealtimeEventBatch.model_validate_json(document))
    assert [point.rsrp_dbm for point in points] == pytest.approx(measured_of(models))
    assert [value for point in points for value in point.position_m[:2]] == pytest.approx(
        [value for point in WALK_POINTS_M for value in point]
    )

    # The park has a version more, which ships the walk; the version it was attached to is as it
    # was and ships none.
    versions = rig.call(owner, "list_venues", {"venue_id": PARK_ID})["venues"]
    assert [item["version"] for item in versions] == ["1.0.0", SURVEY_VERSION]
    shipped = versions[1]
    assert shipped["sha256"] == attached["venue"]["sha256"]
    assert shipped["owner_user_id"] == owner.user.user_id
    kept = rig.service.twin.get_venue(owner.user, PARK_ID, SURVEY_VERSION).venue
    assert [reference.model_dump(mode="json") for reference in kept.precomputed_fields] == [walk]
    assert kept.model_dump(mode="json", exclude={"version", "precomputed_fields"}) == (
        TwinVenue.model_validate(park()).model_dump(
            mode="json", exclude={"version", "precomputed_fields"}
        )
    )
    before = rig.service.twin.get_venue(owner.user, PARK_ID, "1.0.0").venue
    assert before.precomputed_fields == ()
    assert before == TwinVenue.model_validate(campus.stored["venue"])


def test_calibrate_field_fits_the_field_to_the_walk_and_says_what_stands_behind_each(
    rig: Rig, survey: Survey
) -> None:
    """Before the walk is attached, the park ships none and a fit asked of that version is not
    found. Asked of the version that ships the walk, ``calibrate_field`` fits the field to every
    reading: the line is the one the survey found, the last third of the readings is held out of
    the fit and the fit's error on them is a hundredth of a decibel, where the field's own error
    before any calibration is more than ten.

    The gateway's own route says the same fit and, beside it, what stands behind the field and
    behind the readings; the corrected field is kept, marked as calibrated on a measurement."""
    owner, field, fitted = rig.owner, survey.field, survey.fitted
    request = {"venue_id": PARK_ID, "field_id": field["field_id"], "asset_id": SURVEY_ID}

    unshipped = rig.refused(
        owner, "calibrate_field", {"request": {**request, "asset_version": "1.0.0"}}, NOT_FOUND, 404
    )
    assert unshipped["details"] == {"asset_id": SURVEY_ID, "venue_id": PARK_ID}

    assert fitted["field_id"] == field["field_id"]
    count = len(WALK_POINTS_M)
    assert (fitted["sample_count"], fitted["held_out_count"], fitted["held_out_by"]) == (
        count,
        count // 3,
        "group",
    )
    # The line is the one the survey found, to within the hundredth of a decibel its logger
    # writes: the slope to a thousandth, and the intercept to a twentieth of a decibel.
    assert fitted["slope"] == pytest.approx(SURVEY_SLOPE, abs=1e-3)
    assert fitted["intercept_db"] == pytest.approx(SURVEY_OFFSET_DB, abs=0.05)
    assert fitted["r_squared"] is not None and fitted["r_squared"] > 1.0 - 1e-5
    assert fitted["mae_db"] < 0.01 and fitted["rmse_db"] < 0.01
    assert fitted["held_out_mae_db"] < 0.01
    assert fitted["held_out_rmse_db"] < 0.01
    assert fitted["held_out_mae_db"] <= fitted["held_out_rmse_db"]
    assert fitted["uncalibrated_mae_db"] > 10.0
    assert fitted["uncalibrated_rmse_db"] >= fitted["uncalibrated_mae_db"]
    assert (fitted["measurement_kind"], fitted["confidence_level"]) == (
        "recorded",
        "hybrid_calibrated",
    )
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

    # What stands behind the field and behind the readings, as the gateway's own route answers it.
    response = rig.request(
        owner,
        "POST",
        "/api/v1/twin/coverage/calibration",
        json={"venue_id": PARK_ID, "venue_version": SURVEY_VERSION, "field_id": field["field_id"]},
    )
    assert response.status_code == 200, response.text
    calibration: dict[str, Any] = response.json()
    assert set(calibration) == {
        "venue_id",
        "venue_version",
        "field_id",
        "calibrated",
        "reason",
        "walk_count",
        "measurement_kind",
        "field_origin",
        "measurement_origin",
        "fit",
    }
    assert (calibration["calibrated"], calibration["reason"]) == (True, None)
    assert (calibration["walk_count"], calibration["measurement_kind"]) == (1, "recorded")
    assert calibration["field_origin"] == {
        "kind": "geometry",
        "computed_by": "builtin_ray_caster",
        "asked_of": None,
        "is_estimate": True,
        "note": "",
    }
    assert calibration["measurement_origin"] == {
        "kind": "collected_data",
        "computed_by": "measurement",
        "asked_of": None,
        "is_estimate": False,
        "note": "",
    }
    assert calibration["fit"] == fitted


def test_the_field_of_a_scene_in_the_measured_version_is_answered_calibrated(
    rig: Rig, campus: Campus, survey: Survey
) -> None:
    """The campus composed again in the version of the park that ships the walk is stored as a
    scene of its own. Asked of the gateway's route with the calibration switched on, the coverage
    field of that scene comes back corrected by the fit. The scene of the version that ships no
    walk cannot be asked for a calibrated field: the gateway refuses, and answers its field as
    the model computed it."""
    owner, fitted = rig.owner, survey.fitted

    again = rig.call(
        owner,
        "compose_scenario",
        {
            "spec": declaration("walkers-campus"),
            "venue_id": PARK_ID,
            "venue_version": SURVEY_VERSION,
            "save": True,
        },
    )
    measured_id = again["bundle"]["bundle_id"]
    assert (again["saved"], again["venue_version"]) == (True, SURVEY_VERSION)
    assert measured_id.startswith("walkers-campus-") and measured_id != campus.bundle_id
    assert again["bundle"]["venue"]["version"] == SURVEY_VERSION
    plain = rig.call(
        owner,
        "compute_coverage",
        {"venue_id": PARK_ID, "bundle_id": measured_id, "grid": GRID},
    )
    assert (plain["venue_version"], plain["source"]) == (SURVEY_VERSION, "builtin_ray_caster")

    calibrated = rig.request(
        owner,
        "POST",
        "/api/v1/twin/coverage",
        params={"calibrated": "true", "bundle_id": measured_id},
        json={"venue_id": PARK_ID, "grid": GRID},
    )
    assert calibrated.status_code == 200, calibrated.text
    shown: dict[str, Any] = calibrated.json()
    assert (shown["source"], shown["confidence_level"]) == (
        "measured_calibrated",
        "hybrid_calibrated",
    )
    assert shown["grid"] == plain["grid"]
    assert [value for row in shown["values"] for value in row] == pytest.approx(
        [
            fitted["slope"] * value + fitted["intercept_db"]
            for row in plain["values"]
            for value in row
        ]
    )
    assert [len(row) for row in shown["values"]] == [len(row) for row in plain["values"]]

    unmeasured = rig.request(
        owner,
        "POST",
        "/api/v1/twin/coverage",
        params={"calibrated": "true", "bundle_id": campus.bundle_id},
        json={"venue_id": PARK_ID, "grid": GRID},
    )
    assert unmeasured.status_code == 400, unmeasured.text
    assert unmeasured.json()["error_code"] == NOT_VALID
    assert "not calibrated" in unmeasured.json()["message"]
    model = rig.request(
        owner,
        "POST",
        "/api/v1/twin/coverage",
        params={"bundle_id": campus.bundle_id},
        json={"venue_id": PARK_ID, "grid": GRID},
    )
    assert model.status_code == 200 and model.json() == survey.field


# ---------------------------------------------------------------------------
# 4. The satellite: its figures by the tools, and a steered beam across a checkpoint
# ---------------------------------------------------------------------------

#: The Earth's radius as the orbits of the engine take it, the speed of light, and where the park
#: stands — the origin of the places of this section.
EARTH_RADIUS = float(EARTH_RADIUS_M)
SPEED_OF_LIGHT_MPS = 299_792_458.0
PARK = (30.0, 120.0)
#: A satellite 550 km over a point of the equator, travelling north; the point on the ground
#: under it; and a place 300 km north of that point.
LEO_ALTITUDE_M = 550_000.0
OVERHEAD_M = (EARTH_RADIUS + LEO_ALTITUDE_M, 0.0, 0.0)
NORTHBOUND_MPS = (0.0, 7600.0, 0.0)
UNDER_IT_M = (EARTH_RADIUS, 0.0, 0.0)
NORTH_300_KM_M = (EARTH_RADIUS, 300_000.0, 0.0)


def isl_snapshot() -> list[dict[str, Any]]:
    """A snapshot of six directed links: three satellites in a line ``sat-a`` — ``sat-b`` —
    ``sat-c``, each pair joined both ways, and a direct link from ``sat-a`` to ``sat-c`` and back
    that carries well but takes three times as long as the way over ``sat-b``."""
    return [
        {"src_id": source, "dst_id": target, "delay_s": delay, "capacity_mbps": capacity}
        for source, target, delay, capacity in (
            ("sat-a", "sat-b", 0.003, 1000.0),
            ("sat-b", "sat-a", 0.003, 1000.0),
            ("sat-b", "sat-c", 0.004, 800.0),
            ("sat-c", "sat-b", 0.004, 800.0),
            ("sat-a", "sat-c", 0.020, 5000.0),
            ("sat-c", "sat-a", 0.020, 5000.0),
        )
    ]


def test_steer_satellite_beam_gives_the_figures_of_the_satellite_modules(rig: Rig) -> None:
    """``steer_satellite_beam`` reaches the pure modules of M4-T02 over MCP: where on the UV plane
    a beam points to reach a target, the gain of a dish that follows a satellite, the attenuation
    of rain on a slant path, the shift a transmitter pre-compensates, and a route over a snapshot
    of the ``Inter-Satellite Links`` — one route, and the next hop of every node towards each of
    several destinations."""
    asked = rig.http(rig.owner)

    steered = asked.call(
        "steer_satellite_beam",
        {
            "action": "steer_uv",
            "satellite_position_m": list(OVERHEAD_M),
            "satellite_velocity_mps": list(NORTHBOUND_MPS),
            "target_position_m": list(NORTH_300_KM_M),
        },
    )
    assert set(steered) == {"u", "v", "off_nadir_deg"}
    # The target lies due north of the point under the satellite, which travels north: the whole
    # tilt is on the v axis, none on the u axis, and the angle off the nadir is the one that
    # direction makes with the axis straight down.
    assert steered["u"] == 0.0 and 0.0 < steered["v"] < 1.0
    assert math.degrees(math.atan2(steered["v"], math.sqrt(1.0 - steered["v"] ** 2))) == (
        pytest.approx(steered["off_nadir_deg"])
    )
    assert steered["off_nadir_deg"] == pytest.approx(math.degrees(math.atan(300.0 / 550.0)))

    followed = asked.call(
        "steer_satellite_beam",
        {
            "action": "tracking_gain",
            "ground_position_m": list(UNDER_IT_M),
            "satellite_position_m": list(OVERHEAD_M),
            "max_gain_db": 40.0,
            "half_power_beamwidth_deg": 1.0,
        },
    )
    assert followed == {"visible": True, "gain_db": 40.0}  # the satellite stands at the zenith
    off_axis = asked.call(
        "steer_satellite_beam",
        {
            "action": "tracking_gain",
            "ground_position_m": list(UNDER_IT_M),
            "satellite_position_m": list(OVERHEAD_M),
            "max_gain_db": 40.0,
            "half_power_beamwidth_deg": 1.0,
            "pointing_error_deg": 0.5,
        },
    )
    assert off_axis["gain_db"] == pytest.approx(37.0, abs=0.1)  # half the power at half the width

    rained = asked.call(
        "steer_satellite_beam",
        {
            "action": "rain_attenuation",
            "freq_ghz": 20.0,
            "rain_rate_mm_h": 50.0,
            "elevation_deg": 30.0,
        },
    )
    rain = rain_attenuation_db(20.0, 50.0, 30.0)
    assert rained == {
        "specific_attenuation_db_per_km": rain.specific_attenuation_db_per_km,
        "effective_path_km": rain.effective_path_km,
        "attenuation_db": rain.attenuation_db,
    }
    assert rained["attenuation_db"] == pytest.approx(
        rained["specific_attenuation_db_per_km"] * rained["effective_path_km"]
    )
    drier = asked.call(
        "steer_satellite_beam",
        {
            "action": "rain_attenuation",
            "freq_ghz": 20.0,
            "rain_rate_mm_h": 0.0,
            "elevation_deg": 30.0,
        },
    )
    heavier = asked.call(
        "steer_satellite_beam",
        {
            "action": "rain_attenuation",
            "freq_ghz": 20.0,
            "rain_rate_mm_h": 80.0,
            "elevation_deg": 30.0,
        },
    )
    lower = asked.call(
        "steer_satellite_beam",
        {
            "action": "rain_attenuation",
            "freq_ghz": 20.0,
            "rain_rate_mm_h": 50.0,
            "elevation_deg": 10.0,
        },
    )
    assert drier["attenuation_db"] == 0.0
    assert heavier["attenuation_db"] > rained["attenuation_db"]
    assert lower["attenuation_db"] > rained["attenuation_db"]

    compensated = asked.call(
        "steer_satellite_beam",
        {"action": "doppler_precomp", "carrier_freq_hz": 2.0e9, "radial_velocity_mps": -3000.0},
    )
    shift = doppler_precompensate(2.0e9, -3000.0)
    assert compensated == {
        name: getattr(shift, name)
        for name in (
            "nominal_freq_hz",
            "predicted_shift_hz",
            "compensated_tx_freq_hz",
            "residual_error_hz",
        )
    }
    # A link that closes at 3 km/s raises a 2 GHz carrier by the velocity's share of the speed
    # of light; the transmitter is moved down by as much.
    assert compensated["predicted_shift_hz"] == pytest.approx(3000.0 / SPEED_OF_LIGHT_MPS * 2.0e9)
    assert compensated["compensated_tx_freq_hz"] == pytest.approx(
        2.0e9 - compensated["predicted_shift_hz"]
    )
    at_light = asked.refused(
        "steer_satellite_beam",
        {
            "action": "doppler_precomp",
            "carrier_freq_hz": 2.0e9,
            "radial_velocity_mps": SPEED_OF_LIGHT_MPS,
        },
        NOT_VALID,
        400,
    )
    assert at_light["details"]["argument"] == "radial_velocity_mps"

    snapshot = isl_snapshot()
    linked = [
        IslEdge(item["src_id"], item["dst_id"], item["delay_s"], item["capacity_mbps"])
        for item in snapshot
    ]
    route = asked.call(
        "steer_satellite_beam",
        {"action": "isl_route", "src_id": "sat-a", "dst_id": "sat-c", "edges": snapshot},
    )
    solved = solve_isl_route(linked, "sat-a", "sat-c")
    assert solved is not None
    # The direct link is the wider but the slower: the least-delay route goes over ``sat-b``.
    assert route == {
        "route": {
            "src_id": "sat-a",
            "dst_id": "sat-c",
            "hops": ["sat-a", "sat-b", "sat-c"],
            "total_delay_s": solved.total_delay_s,
            "min_capacity_mbps": solved.min_capacity_mbps,
        }
    }
    assert route["route"]["total_delay_s"] == pytest.approx(0.007)
    assert route["route"]["min_capacity_mbps"] == 800.0
    direct = asked.call(
        "steer_satellite_beam",
        {
            "action": "isl_route",
            "src_id": "sat-a",
            "dst_id": "sat-c",
            "edges": snapshot,
            "objective": "min_hops",
        },
    )
    assert direct["route"]["hops"] == ["sat-a", "sat-c"]
    assert direct["route"]["total_delay_s"] == pytest.approx(0.020)
    table = asked.call(
        "steer_satellite_beam",
        {"action": "isl_route", "destinations": ["sat-b", "sat-c"], "edges": snapshot},
    )
    assert table == {
        "table": [
            {"src_id": "sat-a", "dst_id": "sat-b", "next_hop_id": "sat-b"},
            {"src_id": "sat-a", "dst_id": "sat-c", "next_hop_id": "sat-b"},
            {"src_id": "sat-b", "dst_id": "sat-c", "next_hop_id": "sat-c"},
            {"src_id": "sat-c", "dst_id": "sat-b", "next_hop_id": "sat-b"},
        ],
        "count": 4,
    }
    assert table["table"] == [
        {"src_id": source, "dst_id": target, "next_hop_id": hop}
        for (source, target), hop in sorted(isl_routing_table(linked, ["sat-b", "sat-c"]).items())
    ]
    # One route or a routing table, never both.
    both = asked.refused(
        "steer_satellite_beam",
        {
            "action": "isl_route",
            "src_id": "sat-a",
            "dst_id": "sat-c",
            "destinations": ["sat-c"],
            "edges": snapshot,
        },
        NOT_VALID,
        400,
    )
    assert both["details"]["argument"] == "destinations"


# -- a beam target set on the geometry, carried by a checkpoint into a fresh engine ------------


#: Where the park's terminal and the one seen well off the nadir stand, as the scenario names them,
#: and the satellite that serves them.
PARK_TERMINAL, NEAR, SATELLITE = "at-the-park", "near", "sat-1"
#: From how high the near terminal sees the satellite over the park, in degrees. At 60° it stands
#: 27° off the satellite's nadir, where no beam that lies about the nadir reaches.
NEAR_ELEVATION_DEG = 60.0
#: How far the beams may be tilted from the nadir to reach it: far enough for any place on the
#: ground.
REACH_DEG = 80.0
#: The channel of TR 38.811 and the band of the service links.
NTN_PROPAGATION = "prop.ntn_38_811.v1"
S_BAND = (2e9, 20e6)
#: How long the pass runs, when the checkpoint is taken, and when the resumed run is read.
PASS_DURATION_S, CUT_S, END_S = 4.0, 1.5, 2.5


def place_seen_at(elevation_deg: float) -> tuple[float, float]:
    """A place on the ground, south of the park on its meridian, from which a satellite over the
    park is seen at ``elevation_deg``: ``(latitude, longitude)`` in degrees.

    By the law of sines in the triangle of the satellite, the place and the centre of the Earth,
    ``(R + h)·sin θ = R·cos(el)`` with ``θ`` the angle off the nadir, so the angle at the centre of
    the Earth is ``90° − el − θ``.
    """
    reach = EARTH_RADIUS + LEO_ALTITUDE_M
    off_nadir = math.asin(EARTH_RADIUS * math.cos(math.radians(elevation_deg)) / reach)
    return (PARK[0] - (90.0 - elevation_deg - math.degrees(off_nadir)), PARK[1])


def park_frame(place: Any) -> tuple[float, float, float]:
    """A place in the frame fixed to the Earth, in the metres of the scenario: east, north and up
    from the park."""
    local = to_local_frame(place, *PARK)
    return (float(local[0]), float(local[1]), float(local[2]))


def overhead_sky() -> Constellation:
    """A constellation of one satellite 550 km up on a polar orbit in the plane of the park's
    meridian, which stands over the park at the start of the run."""
    shell = OrbitalShell.model_validate(
        {
            "shell_id": "polar",
            "altitude_km": LEO_ALTITUDE_M / 1000.0,
            "inclination_deg": 90.0,
            "plane_count": 1,
            "satellites_per_plane": 1,
            "raan_offset_deg": PARK[1],
            "phase_offset_deg": PARK[0],
        }
    )
    return Constellation(
        constellation_id="steered-orbit",
        version="1.0.0",
        name="Steered orbit",
        service_band="S",
        feeder_band="Ka",
        shells=(shell,),
    )


def _model(kind: str, **params: Any) -> ModelSpecRef:
    return ModelSpecRef(type=kind, version="1.0.0", params=params)


def _radio(interface_id: str, band: tuple[float, float], **stack: Any) -> RadioInterfaceSpec:
    """A radio in ``band``: on an isotropic antenna unless ``antenna=`` and ``antenna_params=``
    name another, sending at 20 dBm unless ``power_dbm=`` says otherwise. It mounts plain
    ``mac.tdma.v1`` unless ``stack`` names another MAC as ``mac=``; the rest of ``stack`` is the
    MAC's parameters."""
    power = stack.pop("power_dbm", 20.0)
    antenna = _model(stack.pop("antenna", "ant.isotropic.v1"), **stack.pop("antenna_params", {}))
    return RadioInterfaceSpec(
        interface_id=interface_id,
        band_center_hz=band[0],
        bandwidth_hz=band[1],
        tx_power_dbm=power,
        antenna=antenna,
        protocol_stack=_model(stack.pop("mac", "mac.tdma.v1"), **stack),
    )


def service_link(source: str, target: str) -> LogicalLinkSpec:
    """A ``Service Link`` from ``source`` to ``target``, one of which is the satellite."""
    satellite, ground = (source, target) if source == SATELLITE else (target, source)
    return LogicalLinkSpec(
        link_id=f"{source}>{target}",
        src_node_id=source,
        src_interface_id="service" if source == SATELLITE else "rf0",
        dst_node_id=target,
        dst_interface_id="service" if target == SATELLITE else "rf0",
        link_role=LinkRole.SERVICE,
    )


def compile_pass(spec: ScenarioSpec, sky: Constellation) -> BuildPlan:
    """Compile one of the passes with the real compiler against the reference engine's manifest."""
    manifest = reference_capability_manifest()
    return compile_scenario(
        spec, manifest, constellations={(sky.constellation_id, sky.version): sky}
    )


def world_of(plan: BuildPlan, seed: int) -> SimulationWorld:
    """A world of the reference engine for ``plan``, built as the engine builds one."""
    knobs = {knob.knob_id: knob for knob in reference_capability_manifest().knobs}
    return SimulationWorld(
        plan,
        irs=LoadedIrs(),
        seed=seed,
        phy=PhyConfig(),
        knobs=knobs,
        coupling_refresh_interval_s=0.1,
    )


def steered_pass() -> tuple[ScenarioSpec, Constellation]:
    """A pass under the channel of TR 38.811: one satellite over the park, a terminal at the park
    and one where the satellite is seen at 60°, each joined to the satellite both ways.

    The interfaces mount plain ``mac.tdma.v1`` and declare no ``ntn_timing``. So nothing here
    derives the scheduling offset ``K_offset``: the timing of Release 17 reads it from the
    reference point of a beam about the nadir, which a steered beam has left, and a timed scene
    that steers declares ``k_offset_slots`` instead — which the test after this one shows.
    """
    sky = overhead_sky()
    still = _model("mob.static.v1")
    nodes = {
        SATELLITE: HeterogeneousNodeSpec(
            node_id=SATELLITE,
            profile_id="satellite",
            orbit=OrbitSlot(shell_id="polar", plane_index=0, satellite_index=0),
        ),
        PARK_TERMINAL: HeterogeneousNodeSpec(
            node_id=PARK_TERMINAL,
            profile_id="terminal",
            position_m=park_frame(ground_position_m(*PARK)),
        ),
        NEAR: HeterogeneousNodeSpec(
            node_id=NEAR,
            profile_id="terminal",
            position_m=park_frame(ground_position_m(*place_seen_at(NEAR_ELEVATION_DEG))),
        ),
    }
    links = [
        service_link(source, target)
        for ground in (PARK_TERMINAL, NEAR)
        for source, target in ((ground, SATELLITE), (SATELLITE, ground))
    ]
    spec = ScenarioSpec(
        scenario_id="steered-pass",
        duration_s=PASS_DURATION_S,
        environment=EnvironmentSpec(propagation=_model(NTN_PROPAGATION)),
        node_profiles={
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
                interfaces=(_radio("service", S_BAND),),
            ),
        },
        nodes=nodes,
        logical_links={link.link_id: link for link in links},
    )
    return spec.model_copy(update={"constellation_ref": sky.ref}), sky


def _served(engine: ReferenceDiscreteEventAdapter) -> list[tuple[str, float]]:
    return [
        (record.node_id, record.served_s) for record in engine.collect_results().terminal_service
    ]


def test_a_beam_target_set_on_the_geometry_is_carried_by_a_v4_checkpoint_into_a_fresh_engine(
    tmp_path: Path,
) -> None:
    """``SatelliteGeometry.set_beam_target`` points a satellite's beams at a place on the ground:
    the satellite then serves the terminal standing there, which no beam about the nadir reached,
    and no longer the one under it.

    The target is the run's state. A checkpoint of the steered run carries it — the engine's
    state of format 4 names the satellite and its target — and a fresh
    ``ReferenceDiscreteEventAdapter``
    that resumes that checkpoint serves the steered terminal exactly as long as the uninterrupted
    run does, whether the checkpoint is staged before the plan or replaces a prepared run. The
    checkpoint the resumed engine writes itself carries the target on to a third engine. A
    checkpoint of the unsteered run resumes unsteered, and a checkpoint read against the wrong
    digest is refused."""
    spec, sky = steered_pass()
    plan = compile_pass(spec, sky)
    seed = spec.base_seed
    steered = world_of(plan, seed)

    # About the nadir the satellite holds the park's terminal and misses the near one.
    unsteered = world_of(plan, seed)
    assert unsteered.satellites.beam_of(SATELLITE, PARK_TERMINAL, 0.0) is not None
    assert unsteered.satellites.beam_of(SATELLITE, NEAR, 0.0) is None
    assert unsteered.satellites.beam_target_of(SATELLITE) is None
    assert "satellite_beam_targets" not in export_state(unsteered)

    target = [float(value) for value in steered.satellites.ground_position_m(NEAR, 0.0)]
    steered.satellites.set_beam_target(SATELLITE, target, max_off_nadir_deg=REACH_DEG)
    wanted = (tuple(target), REACH_DEG)
    assert steered.satellites.beam_target_of(SATELLITE) == wanted
    beam = steered.satellites.beam_of(SATELLITE, NEAR, 0.0)
    assert beam is not None and beam.off_axis_deg == pytest.approx(0.0, abs=1e-6)
    assert steered.satellites.beam_of(SATELLITE, PARK_TERMINAL, 0.0) is None

    steered.run_until(CUT_S)
    state = export_state(steered)
    assert state["format"] == STATE_FORMAT == "wsim.engine_ref.world/4"
    assert state["satellite_beam_targets"] == {
        SATELLITE: {"max_off_nadir_deg": REACH_DEG, "target_m": list(wanted[0])}
    }
    # The whole table is plain data, as a checkpoint file carries it.
    assert (
        json.loads(json.dumps(state["satellite_beam_targets"])) == state["satellite_beam_targets"]
    )

    cut = tmp_path / "cut.json"
    tally = steered.resume_tally
    at, digest = write_checkpoint(
        cut,
        engine=CHECKPOINT_ENGINE,
        sim_time_s=steered.now,
        build_plan_digest=plan.build_plan_digest,
        base_seed=seed,
        packet_record_count=tally.packet_records + len(steered.records),
        engine_event_count=tally.engine_events + len(steered.events),
        state=state,
    )
    document: dict[str, Any] = json.loads(cut.read_text(encoding="utf-8"))
    assert at == document["sim_time_s"] == CUT_S
    assert document["checkpoint_format"] == "wsim-engine-checkpoint"
    assert (document["engine"], document["build_plan_digest"], document["base_seed"]) == (
        CHECKPOINT_ENGINE,
        plan.build_plan_digest,
        seed,
    )
    assert document["state"]["format"] == STATE_FORMAT
    assert document["state"]["satellite_beam_targets"] == state["satellite_beam_targets"]
    assert read_checkpoint(cut, digest).sim_time_s == CUT_S
    with pytest.raises(ArtifactIntegrityError) as refused:
        read_checkpoint(cut, "0" * 64)
    assert refused.value.details["reason"] == "checkpoint_digest_mismatch"

    steered.run_until(END_S)
    uninterrupted = [
        (record.node_id, record.served_s) for record in steered.results().terminal_service
    ]
    assert uninterrupted == [(PARK_TERMINAL, 0.0), (NEAR, END_S)]

    def resume(
        checkpoint: Path, expected: str, order: str, until: float
    ) -> ReferenceDiscreteEventAdapter:
        engine = ReferenceDiscreteEventAdapter()
        if order == "staged":
            staged = engine.load_checkpoint(checkpoint, expected)
            engine.prepare(plan, {}, seed)
            assert staged == engine.current_time_s
        else:
            engine.prepare(plan, {}, seed)
            assert engine.load_checkpoint(checkpoint, expected) == engine.current_time_s
        engine.step_until(until)
        return engine

    for order in ("staged", "prepared"):
        engine = resume(cut, digest, order, END_S)
        assert _served(engine) == uninterrupted
        view = engine.snapshot_views([f"node:{NEAR}"])[f"node:{NEAR}"].extra
        assert view["serving_satellite_node_id"] == SATELLITE
        assert view["satellite_beam_index"] == {SATELLITE: beam.index}
        assert view["satellite_visible"] == {SATELLITE: True}
        assert view["satellite_elevation_deg"][SATELLITE] > NEAR_ELEVATION_DEG - 10.0
        # No timing of Release 17 is declared here, so no scheduling offset is read or derived.
        assert "satellite_k_offset_slots" not in view

        again = tmp_path / f"resumed-{order}.json"
        written_at, written = engine.save_checkpoint(again)
        engine.close()
        assert written_at == END_S
        third = resume(again, written, "staged", END_S + 1.0)
        assert _served(third) == [(PARK_TERMINAL, 0.0), (NEAR, END_S + 1.0)]
        third.close()

    unsteered.run_until(CUT_S)
    plain = tmp_path / "plain.json"
    _, plain_digest = write_checkpoint(
        plain,
        engine=CHECKPOINT_ENGINE,
        sim_time_s=CUT_S,
        build_plan_digest=plan.build_plan_digest,
        base_seed=seed,
        packet_record_count=len(unsteered.records),
        engine_event_count=len(unsteered.events),
        state=export_state(unsteered),
    )
    untouched = resume(plain, plain_digest, "staged", END_S)
    assert _served(untouched) == [(PARK_TERMINAL, END_S), (NEAR, 0.0)]
    untouched.close()


#: The narrow band over which a terminal's uplink closes, and the band of the feeder link.
NARROW_BAND, FEEDER_BAND = (2e9, 2e6), (20e9, 100e6)
#: The station of the timed scene, and how far east of the near terminal it stands, in degrees of
#: longitude: about 5 km.
BESIDE = "beside-the-terminal"
BESIDE_LON_OFFSET_DEG = 0.05
#: The blocks a slot of the timed scene holds, in slots of a millisecond.
GRANT = {"slot_duration_s": 0.001, "total_prbs": 50}
#: The scheduling offset ``K_offset``, in slots, that the timed scene's terminal declares.
DECLARED_OFFSET_SLOTS = 12
#: How long the timed scene runs, and when its checkpoint is taken.
TIMED_DURATION_S, TIMED_CUT_S = 1.2, 0.5


def timed_pass() -> tuple[ScenarioSpec, Constellation]:
    """The steered pass with the timing of Release 17 declared, as a bent pipe.

    The near terminal and a ``Feeder Station`` 5 km beside it — both where the steered beams reach,
    since a ``Transparent Payload`` radiates through the beams that serve the ground — are joined
    through the satellite over the park. Both ground interfaces mount ``mac.prb_ofdma.v1`` with the
    timing switched on, and the terminal declares its own ``k_offset_slots``.
    """
    sky = overhead_sky()
    near = place_seen_at(NEAR_ELEVATION_DEG)
    slot: dict[str, Any] = {"frame_duration_s": 0.01, "slots_per_frame": 10}
    spec = ScenarioSpec(
        scenario_id="timed-pass",
        duration_s=TIMED_DURATION_S,
        environment=EnvironmentSpec(propagation=_model(NTN_PROPAGATION)),
        node_profiles={
            "terminal": NodeProfile(
                profile_id="terminal",
                role=NodeRole.TERMINAL,
                mobility=_model("mob.static.v1"),
                interfaces=(
                    _radio(
                        "rf0",
                        NARROW_BAND,
                        power_dbm=30.0,
                        mac="mac.prb_ofdma.v1",
                        **GRANT,
                        ntn_timing={"k_offset_slots": DECLARED_OFFSET_SLOTS},
                    ),
                ),
            ),
            "station": NodeProfile(
                profile_id="station",
                role=NodeRole.GATEWAY,
                mobility=_model("mob.static.v1"),
                interfaces=(
                    _radio(
                        "rf0",
                        FEEDER_BAND,
                        power_dbm=30.0,
                        antenna="ant.directional.v1",
                        # A dish of 40 dBi, wide enough to hold the satellite, pointed at the zenith
                        antenna_params={
                            "max_gain_db": 40.0,
                            "beamwidth_3db_deg": 160.0,
                            "pointing_el_deg": 90.0,
                        },
                        mac="mac.prb_ofdma.v1",
                        **GRANT,
                        ntn_timing={},
                    ),
                ),
            ),
            "satellite": NodeProfile(
                profile_id="satellite",
                role=NodeRole.SATELLITE,
                mobility=_model("mob.orbit.v1"),
                interfaces=(
                    _radio("service", NARROW_BAND, power_dbm=30.0, **slot, tx_slots=[]),
                    _radio("feeder", FEEDER_BAND, **slot, tx_slots=list(range(10))),
                ),
            ),
        },
        nodes={
            NEAR: HeterogeneousNodeSpec(
                node_id=NEAR,
                profile_id="terminal",
                position_m=park_frame(ground_position_m(*near)),
            ),
            BESIDE: HeterogeneousNodeSpec(
                node_id=BESIDE,
                profile_id="station",
                position_m=park_frame(ground_position_m(near[0], near[1] + BESIDE_LON_OFFSET_DEG)),
            ),
            SATELLITE: HeterogeneousNodeSpec(
                node_id=SATELLITE,
                profile_id="satellite",
                orbit=OrbitSlot(shell_id="polar", plane_index=0, satellite_index=0),
            ),
        },
        logical_links={
            link.link_id: link
            for link in (
                service_link(NEAR, SATELLITE),
                LogicalLinkSpec(
                    link_id="feeder-down",
                    src_node_id=SATELLITE,
                    src_interface_id="feeder",
                    dst_node_id=BESIDE,
                    dst_interface_id="rf0",
                    link_role=LinkRole.FEEDER,
                ),
            )
        },
        traffic_flows={
            "uplink": TrafficFlowSpec(
                flow_id="uplink",
                src_node_id=NEAR,
                dst_node_id=BESIDE,
                model=_model("traffic.cbr.v1", rate_pps=100.0),
                start_s=0.0,
                stop_s=TIMED_DURATION_S,
                packet_size_bytes=64,
                mcs=0,
            )
        },
    )
    return spec.model_copy(update={"constellation_ref": sky.ref}), sky


def test_a_timed_scene_that_steers_keeps_the_scheduling_offset_its_interface_declares(
    tmp_path: Path,
) -> None:
    """The timing of Release 17 derives the scheduling offset ``K_offset`` from the round trip to
    the reference point of the beam a terminal stands in, read from the beams about the nadir. A
    steered beam has left that layout, so a timed scene that steers declares ``k_offset_slots``
    on its interface instead.

    In the steered timed pass the terminal is served from the checkpoint on, the resumed engine
    reports the offset the interface declared and not one derived from the nadir, and the
    terminal's packets reach the station over the service link and the feeder link."""
    spec, sky = timed_pass()
    plan = compile_pass(spec, sky)
    seed = spec.base_seed
    world = world_of(plan, seed)
    target = [float(value) for value in world.satellites.ground_position_m(NEAR, 0.0)]
    world.satellites.set_beam_target(SATELLITE, target, max_off_nadir_deg=REACH_DEG)
    assert world.satellites.beam_of(SATELLITE, BESIDE, 0.0) is not None
    world.run_until(TIMED_CUT_S)
    checkpoint = tmp_path / "timed.json"
    _, digest = write_checkpoint(
        checkpoint,
        engine=CHECKPOINT_ENGINE,
        sim_time_s=world.now,
        build_plan_digest=plan.build_plan_digest,
        base_seed=seed,
        packet_record_count=len(world.records),
        engine_event_count=len(world.events),
        state=export_state(world),
    )

    engine = ReferenceDiscreteEventAdapter()
    engine.load_checkpoint(checkpoint, digest)
    engine.prepare(plan, {}, seed)
    assert engine.current_time_s == TIMED_CUT_S
    engine.step_until(TIMED_DURATION_S)

    view = engine.snapshot_views([f"node:{NEAR}"])[f"node:{NEAR}"].extra
    assert view["satellite_k_offset_slots"] == {SATELLITE: DECLARED_OFFSET_SLOTS}
    assert (view["serving_satellite_node_id"], view["satellite_beam_index"]) == (
        SATELLITE,
        {SATELLITE: 0},
    )
    assert _served(engine) == [(NEAR, TIMED_DURATION_S)]
    records = engine.collect_results().packet_records
    assert sum(record.delivered_e2e for record in records) > 0
    # Nothing is lost to the timing or to a link that is down: what fails, fails on its checksum.
    assert {record.failure_reason for record in records} - {None} <= {FailureReasonCode.CRC_FAILED}
    engine.close()


# ---------------------------------------------------------------------------
# 5. Electronic warfare, the ground, and the seven compute kernels
# ---------------------------------------------------------------------------

#: A band of 100 MHz in which a sweep jammer sweeps and a hopper hops.
JAMMED_BAND = {"band_low_hz": 2.4e9, "band_high_hz": 2.5e9}
#: The seed and the slot a hopper is asked for, and how many channels the band is cut into.
HOP_SEED, HOP_SLOT, HOP_CHANNELS = 7, 3, 20
#: Flat ground — five samples by five, ten metres apart — and the same ground with a hill of 30 m
#: halfway between two antennas that stand two metres up at its opposite corners.
FLAT_GROUND_M = [[0.0] * 5 for _ in range(5)]
RIDGE_M = [[0.0, 0.0, 0.0, 0.0, 0.0], [0.0] * 5, [0.0, 0.0, 30.0, 0.0, 0.0], [0.0] * 5, [0.0] * 5]
TERRAIN: dict[str, Any] = {
    "action": "terrain_los",
    "step_m": 10.0,
    "tx_pos_m": [0.0, 0.0, 2.0],
    "rx_pos_m": [40.0, 40.0, 2.0],
    "freq_hz": 2.4e9,
}


def test_ew_terrain_compute_gives_the_figures_of_the_warfare_and_terrain_modules(
    rig: Rig,
) -> None:
    """``ew_terrain_compute`` reaches the pure modules of M4-T03 over MCP.

    A sweep jammer's window is strictly inside its band and moves through it with time, and is
    where it was one period later. A hopper's channel is drawn from a SHA-256 of its seed and its
    slot. Over flat ground two antennas see each other and the ground costs them nothing; a hill
    halfway between them hides one from the other and costs more than a knife edge that only
    touches the line of sight. The answer also gives the height of the ground under each antenna,
    read between the samples of the grid."""
    asked = rig.http(rig.owner)
    sweep = {"sweep_bandwidth_hz": 1.0e6, "sweep_period_s": 0.01, **JAMMED_BAND}

    swept = asked.call("ew_terrain_compute", {"action": "sweep_band", "sim_time_s": 0.004, **sweep})
    assert set(swept) == {"low_hz", "high_hz"}
    assert swept["high_hz"] - swept["low_hz"] == pytest.approx(1.0e6)
    # Two fifths of the way through a period the window's start has swept two fifths of the
    # distance it covers: the band less the window's own width.
    travelled = (JAMMED_BAND["band_high_hz"] - JAMMED_BAND["band_low_hz"] - 1.0e6) * 0.4
    assert swept["low_hz"] == pytest.approx(JAMMED_BAND["band_low_hz"] + travelled, abs=2.0)
    started = asked.call("ew_terrain_compute", {"action": "sweep_band", "sim_time_s": 0.0, **sweep})
    assert JAMMED_BAND["band_low_hz"] < started["low_hz"] < started["high_hz"]
    again = asked.call("ew_terrain_compute", {"action": "sweep_band", "sim_time_s": 0.01, **sweep})
    assert again == started

    hopper = {"slot_index": HOP_SLOT, "seed": HOP_SEED, "num_channels": HOP_CHANNELS, **JAMMED_BAND}
    hopped = asked.call("ew_terrain_compute", {"action": "fhss_channel", **hopper})
    assert set(hopped) == {"channel_hz"}
    drawn = int.from_bytes(hashlib.sha256(f"{HOP_SEED}:{HOP_SLOT}".encode()).digest()[:8], "big")
    width = (JAMMED_BAND["band_high_hz"] - JAMMED_BAND["band_low_hz"]) / HOP_CHANNELS
    assert hopped["channel_hz"] == pytest.approx(
        JAMMED_BAND["band_low_hz"] + (drawn % HOP_CHANNELS + 0.5) * width
    )
    another = asked.call(
        "ew_terrain_compute", {"action": "fhss_channel", **hopper, "slot_index": 4}
    )
    assert another["channel_hz"] != hopped["channel_hz"]
    assert asked.call("ew_terrain_compute", {"action": "fhss_channel", **hopper}) == hopped

    clear = asked.call("ew_terrain_compute", {**TERRAIN, "elevations_m": FLAT_GROUND_M})
    assert set(clear) == {
        "is_los",
        "max_obstruction_m",
        "diffraction_loss_db",
        "ground_at_tx_m",
        "ground_at_rx_m",
    }
    assert clear["is_los"] is True and clear["diffraction_loss_db"] == 0.0
    assert clear["max_obstruction_m"] < 0.0
    assert (clear["ground_at_tx_m"], clear["ground_at_rx_m"]) == (0.0, 0.0)

    hill = asked.call("ew_terrain_compute", {**TERRAIN, "elevations_m": RIDGE_M})
    assert hill["is_los"] is False
    assert hill["diffraction_loss_db"] > 6.0  # a knife edge that only touches the line of sight
    assert hill["max_obstruction_m"] == pytest.approx(28.0, abs=1e-3)
    assert (hill["ground_at_tx_m"], hill["ground_at_rx_m"]) == (0.0, 0.0)

    # The ground under an antenna is read between four samples, not taken from the nearest one.
    sloped = asked.call(
        "ew_terrain_compute",
        {
            **TERRAIN,
            "elevations_m": [[0.0, 10.0], [20.0, 30.0]],
            "origin_xy_m": [-5.0, -5.0],
            "tx_pos_m": [0.0, -5.0, 1.0],
            "rx_pos_m": [-5.0, 0.0, 1.0],
        },
    )
    assert sloped["ground_at_tx_m"] == pytest.approx(5.0)
    assert sloped["ground_at_rx_m"] == pytest.approx(10.0)


#: What each of the seven compute kernels is called with, small enough to read: three links of
#: different lengths, a sweep of 64 trials, three grid points heard from two stations, two
#: transmitters and one receiver, two sources and three receivers, two segments and two boxes,
#: and two orbits.
KERNELS = (
    "link_budget",
    "monte_carlo",
    "coverage",
    "doppler",
    "coupling",
    "ray_aabb",
    "orbit_visibility",
)
LINK_INTERFERENCE_DBM = (-80.0, -70.0, -90.0)
_ARGUMENTS: dict[str, dict[str, Any]] = {
    "link_budget": {
        "distance_m": [100.0, 200.0, 50.0],
        "freq_hz": 2.4e9,
        "tx_power_dbm": [20.0, 23.0, 20.0],
        "tx_gain_db": 2.0,
        "rx_gain_db": [0.0, 3.0, 0.0],
        "extra_loss_db": [0.0, 1.5, 0.0],
        "interference_dbm": list(LINK_INTERFERENCE_DBM),
        "exponent": 2.5,
    },
    "monte_carlo": {
        "mean_sinr_db": 10.0,
        "shadowing_std_db": 4.0,
        "num_trials": 64,
        "outage_threshold_db": 3.0,
        "seed": 7,
    },
    "coverage": {
        "grid_xy_m": [[0.0, 0.0], [10.0, 0.0], [5.0, 5.0]],
        "station_pos_m": [[0.0, 0.0, 10.0], [30.0, 0.0, 10.0]],
        "station_tx_power_dbm": [30.0, 33.0],
        "station_freq_hz": 2.4e9,
        "station_tx_gain_db": [0.0, 3.0],
    },
    "doppler": {
        "tx_pos_m": [[0.0, 0.0, 0.0], [1000.0, 0.0, 0.0]],
        "tx_vel_mps": [[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]],
        "rx_pos_m": [[500.0, 500.0, 0.0]],
        "rx_vel_mps": [[-5.0, 0.0, 0.0]],
        "carrier_freq_hz": 2e9,
    },
    "coupling": {
        "operation": "pairwise_geometry",
        "source_positions_m": [[0.0, 0.0, 0.0], [100.0, 0.0, 0.0]],
        "receiver_positions_m": [[10.0, 0.0, 0.0], [0.0, 200.0, 0.0], [100.0, 200.0, 0.0]],
    },
    "ray_aabb": {
        "ray_starts_m": [[0.0, 0.0, 0.0], [20.0, 0.0, 0.0]],
        "ray_ends_m": [[10.0, 0.0, 0.0], [30.0, 0.0, 0.0]],
        "aabbs": {
            "min_m": [[2.0, -1.0, -1.0], [25.0, -1.0, -1.0]],
            "max_m": [[5.0, 1.0, 1.0], [28.0, 1.0, 1.0]],
        },
    },
    "orbit_visibility": {
        "operation": "walker_positions",
        "orbits": {
            "altitude_m": [550_000.0, 1_200_000.0],
            "inclination_deg": [53.0, 87.9],
            "raan_deg": [0.0, 120.0],
            "phase_deg": [0.0, 45.0],
        },
        "sim_time_s": 600.0,
    },
}
#: The same calls as the tool takes them, each naming its kernel.
KERNEL_CALLS: dict[str, dict[str, Any]] = {
    kernel: {"kernel": kernel, **arguments} for kernel, arguments in _ARGUMENTS.items()
}


def _refusal_of(answer: Answer, code: str, status: int) -> dict[str, Any]:
    """The envelope of ``answer``, which must be a failure with ``code`` at the HTTP ``status``."""
    assert answer.is_error is True, answer.payload
    assert set(answer.payload) == ENVELOPE, answer.payload
    assert (answer.payload["error_code"], answer.payload["http_status"]) == (code, status), (
        answer.payload
    )
    assert answer.payload["message"] and answer.payload["hint"]
    assert isinstance(answer.payload["details"], dict)
    return answer.payload


@pytest.mark.parametrize("kernel", KERNELS)
def test_each_kernel_computes_on_numpy_and_a_named_cuda_is_never_stood_in_for(
    rig: Rig, kernel: str
) -> None:
    """Each of the seven kernels computes through ``gpu_compute_kernel`` on NumPy when NumPy is
    named, and answers the same when the compute backend is left out on a host whose own backend
    is NumPy. Every answer names what computed and carries at least one array.

    A call that names ``cuda`` is held to CUDA. On a host without CUDA it is refused with 503
    ``ENGINE_UNAVAILABLE``, naming the backend it required and the one the host resolved to:
    NumPy never computes in CUDA's place, and nothing of a kernel's answer comes back. On a host
    with CUDA the call computes there. A call that names ``torch_cpu`` is held to PyTorch alike."""
    asked = rig.http(rig.owner)
    arguments = KERNEL_CALLS[kernel]
    host: dict[str, Any] = asked.call("host_capabilities")["compute_backend"]
    assert (host["name"], host["is_cuda"]) in (("numpy", False), ("cuda", True))

    on_numpy = asked.call("gpu_compute_kernel", {**arguments, "compute_backend": "numpy"})
    assert on_numpy.pop("compute_backend") == "numpy"
    assert on_numpy and any(isinstance(value, list) for value in on_numpy.values())
    unnamed = asked.call("gpu_compute_kernel", arguments)
    assert unnamed.pop("compute_backend") == host["name"]
    if host["name"] == "numpy":
        assert unnamed == on_numpy
    assert asked.call("gpu_compute_kernel", arguments) == {
        **unnamed,
        "compute_backend": host["name"],
    }

    cuda = asked.answer("gpu_compute_kernel", {**arguments, "compute_backend": "cuda"})
    if host["is_cuda"]:
        computed: dict[str, Any] = cuda.payload
        assert computed.pop("compute_backend") == "cuda"
        assert set(computed) == set(on_numpy)
    else:
        refused = _refusal_of(cuda, UNAVAILABLE, 503)
        assert refused["details"]["required_backend"] == "cuda"
        assert refused["details"]["resolved_backend"] == host["name"]

    torch = asked.answer("gpu_compute_kernel", {**arguments, "compute_backend": "torch_cpu"})
    if torch.is_error:
        refused_torch = _refusal_of(torch, UNAVAILABLE, 503)
        assert refused_torch["details"]["backend_kind"] == "torch_cpu"
    else:
        assert torch.payload["compute_backend"] == "torch_cpu"


def _computed(rig: Rig, arguments: dict[str, Any]) -> dict[str, Any]:
    """What ``gpu_compute_kernel`` answers for ``arguments`` on NumPy, less the backend's name."""
    computed = rig.call(rig.owner, "gpu_compute_kernel", {**arguments, "compute_backend": "numpy"})
    assert computed.pop("compute_backend") == "numpy"
    return computed


def test_the_seven_kernels_answer_the_physics_they_stand_for(rig: Rig) -> None:
    """Read by hand, the kernels' answers on NumPy are the physics they stand for.

    A link budget is the free-space loss at the reference distance and the log-distance loss
    beyond it, with the noise of the band and the interference added as powers. A Doppler matrix
    is the range's rate of change turned into a shift of the carrier. A coverage grid hears the
    nearest station best. Rays meet the boxes they cross and miss the others. Satellites stand
    over their shells at the altitude of each. Sources and receivers are the distance apart that
    Pythagoras says. A Monte Carlo sweep draws its trials from its seed and counts them."""
    budget = _computed(rig, KERNEL_CALLS["link_budget"])
    assert set(budget) == {
        "fspl_db",
        "path_loss_db",
        "rx_power_dbm",
        "noise_power_dbm",
        "snr_db",
        "sinr_db",
    }
    speed = SPEED_OF_LIGHT_MPS
    # The free-space loss at one metre and 2.4 GHz is 20·log10(4π·f/c).
    fspl = 20.0 * math.log10(4.0 * math.pi * 2.4e9 / speed)
    assert budget["fspl_db"] == pytest.approx([fspl] * 3)
    # Beyond the reference distance the loss grows as 25·log10 of the distance in metres.
    assert budget["path_loss_db"] == pytest.approx(
        [fspl + 50.0, fspl + 25.0 * math.log10(200.0) + 1.5, fspl + 25.0 * math.log10(50.0)]
    )
    noise = -174.0 + 10.0 * math.log10(20e6) + 5.0
    assert budget["noise_power_dbm"] == pytest.approx([noise] * 3)
    received = [
        20.0 + 2.0 + 0.0 - budget["path_loss_db"][0],
        23.0 + 2.0 + 3.0 - budget["path_loss_db"][1],
        20.0 + 2.0 + 0.0 - budget["path_loss_db"][2],
    ]
    assert budget["rx_power_dbm"] == pytest.approx(received)
    assert budget["snr_db"] == pytest.approx([power - noise for power in received])
    assert budget["sinr_db"] == pytest.approx(
        [
            power - 10.0 * math.log10(10.0 ** (noise / 10.0) + 10.0 ** (level / 10.0))
            for power, level in zip(received, LINK_INTERFERENCE_DBM, strict=True)
        ]
    )

    doppler = _computed(rig, KERNEL_CALLS["doppler"])
    assert set(doppler) == {
        "radial_velocity_mps",
        "doppler_shift_hz",
        "delay_s",
        "phase_rate_rad_s",
    }
    # The receiver moves west at 5 m/s. Towards a transmitter standing still to its south-west
    # that closes the range at 5/√2 m/s, and the carrier rises; from the transmitter that moves
    # east at 10 m/s the range grows at 15/√2 m/s, and the carrier falls.
    closing, opening = 5.0 / math.sqrt(2.0), 15.0 / math.sqrt(2.0)
    assert doppler["radial_velocity_mps"] == [[pytest.approx(-closing)], [pytest.approx(opening)]]
    shifts = [[pytest.approx(closing / speed * 2e9)], [pytest.approx(-opening / speed * 2e9)]]
    assert doppler["doppler_shift_hz"] == shifts
    assert doppler["phase_rate_rad_s"] == [
        [pytest.approx(2.0 * math.pi * value) for value in row]
        for row in doppler["doppler_shift_hz"]
    ]
    # Both transmitters stand 500·√2 metres from the receiver, which is 500 m east and 500 m
    # north of the first.
    delay = 500.0 * math.sqrt(2.0) / speed
    assert doppler["delay_s"] == [[pytest.approx(delay)], [pytest.approx(delay)]]

    cover = _computed(rig, KERNEL_CALLS["coverage"])
    assert set(cover) == {"grid_xy_m", "best_rsrp_dbm", "best_server_index", "sinr_db"}
    assert cover["grid_xy_m"] == KERNEL_CALLS["coverage"]["grid_xy_m"]
    assert cover["best_server_index"] == [0, 0, 0]
    # The point at the first station's foot hears it best; the point ten metres off along the
    # axis, where neither antenna points, hears it worst of the three.
    strongest, weakest, between = cover["best_rsrp_dbm"]
    assert strongest > between > weakest
    assert all(0.0 <= value < 50.0 for value in cover["sinr_db"])

    rays = _computed(rig, KERNEL_CALLS["ray_aabb"])
    assert rays["hit"] == [[True, False], [False, True]]
    # Each segment is ten metres long and meets its box from two metres to five metres in.
    assert rays["t_enter"] == [[0.2, None], [None, 0.5]]
    assert rays["t_exit"] == [[0.5, None], [None, 0.8]]

    orbits = _computed(rig, KERNEL_CALLS["orbit_visibility"])
    altitudes = KERNEL_CALLS["orbit_visibility"]["orbits"]["altitude_m"]
    assert [
        math.sqrt(sum(value * value for value in place)) for place in orbits["positions_m"]
    ] == (pytest.approx([EARTH_RADIUS + altitude for altitude in altitudes]))

    geometry = _computed(rig, KERNEL_CALLS["coupling"])
    diagonal = math.sqrt(100.0**2 + 200.0**2)
    assert geometry["distance_m"] == [
        [pytest.approx(value) for value in row]
        for row in ((10.0, 200.0, diagonal), (90.0, diagonal, 200.0))
    ]

    trials = 64
    swept = _computed(rig, KERNEL_CALLS["monte_carlo"])
    samples: list[float] = swept["sample_sinr_db"]
    assert len(samples) == trials
    assert swept["mean_sinr_db"] == pytest.approx(sum(samples) / trials)
    assert swept["p05_sinr_db"] <= swept["p50_sinr_db"] <= swept["p95_sinr_db"]
    below = sum(sample < 3.0 for sample in samples) / trials
    assert swept["outage_probability"] == pytest.approx(below)
    reseeding = _computed(rig, {**KERNEL_CALLS["monte_carlo"], "seed": 8})
    assert reseeding["sample_sinr_db"] != samples


# ---------------------------------------------------------------------------
# 6. Data assets, a realtime stream, and the gates of an administrator and of a tenant
# ---------------------------------------------------------------------------

#: The measured loss of one link as a field tool logged it: a reference-signal power and a noise
#: floor, read twice a tenth of a second apart.
MEASURED_CSV = (
    "timestamp,src_node_id,dst_node_id,ref_signal_power_dbm,noise_plus_interference_dbm\n"
    "0.0,node-a,node-b,-71.300,-101.200\n"
    "0.1,node-a,node-b,-72.000,-101.100\n"
)
#: How the field tool's names stand for the nodes of the walking campus.
MEASURED_BINDING: dict[str, Any] = {
    "raw_to_node_id": {"node-a": WALK_STATION, "node-b": WALK_PEDESTRIAN}
}
MEASURED_ASSET, MEASURED_VERSION = "measured-link", "1.0.0"
#: A phone's walk as a Parquet file carries it: where the phone stood every quarter of a second.
WALKED = tuple(
    {"timestamp": step * 0.25, "node_id": "phone-2", "x_m": 1.0 + 0.37, "y_m": 2.0, "z_m": 1.5}
    for step in range(3)
)
WALKED_ASSET = "walked-route"
#: The laboratory's realtime stream, and how its collector names the thing it reports on.
STREAM_ID = "laboratory"
LAB_BINDING: dict[str, Any] = {"raw_to_node_id": {"dog-01": WALK_PEDESTRIAN}}
#: Where the laboratory's tracker says its dog stood.
DOG_AT_M = (8.25, 3.4, 0.5)


def now_stamp() -> str:
    """This instant as the IDL writes it: to the millisecond, in UTC."""
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")
    return stamp[:-3] + "Z"


def dog_event(number: int) -> dict[str, Any]:
    """One kinematics event of the laboratory's dog, as its collector sends it."""
    return {
        "event_id": f"evt-{number:06d}",
        "seq": number,
        "timestamp_utc": now_stamp(),
        "object_id": "dog-01",
        "event_type": "kinematics",
        "payload": {"position_m": list(DOG_AT_M)},
    }


def stream_config(name: str) -> dict[str, Any]:
    """The configuration of the laboratory's stream, as a client saves it."""
    return {"stream_id": STREAM_ID, "name": name, "binding_map": LAB_BINDING}


def walked_parquet() -> bytes:
    """The phone's walk as a Parquet file."""
    written = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(list(WALKED)), written)
    return written.getvalue()


class Assets(NamedTuple):
    """Two assets of the owner's in the store, as their ingest answered."""

    measured: dict[str, Any]
    walked: dict[str, Any]


@pytest.fixture(scope="module")
def assets(rig: Rig) -> Assets:
    """The owner ingests two exports, each of which arrives as an argument of the call and as no
    path: the measured link as the text of a CSV, and a phone's walk as a Parquet file in Base64."""
    owner = rig.owner

    measured = rig.call(
        owner,
        "ingest_data_asset",
        {
            "adapter": "link_loss_or_snr",
            "asset_id": MEASURED_ASSET,
            "version": MEASURED_VERSION,
            "content": MEASURED_CSV,
            "filename": "link.csv",
            "binding_map": MEASURED_BINDING,
        },
    )
    walked = rig.call(
        owner,
        "ingest_data_asset",
        {
            "adapter": "trajectory_attitude",
            "asset_id": WALKED_ASSET,
            "version": MEASURED_VERSION,
            "content_base64": base64.b64encode(walked_parquet()).decode("ascii"),
            "filename": "walk.parquet",
            "binding_map": {"raw_to_node_id": {"phone-2": WALK_PEDESTRIAN}},
        },
    )
    return Assets(measured, walked)


def test_an_owner_finds_the_assets_ingested_and_reads_them_back(rig: Rig, assets: Assets) -> None:
    """Each asset ingested is the owner's, with the digest of the file the platform's adapter wrote
    into the store.

    ``manage_data_asset`` lists them as their ingest answered, and ``meta`` gives each one's size —
    the size of its canonical file, which the store verifies against its digest — and the name the
    console downloads it under, and says nothing of where the store keeps it."""
    owner, measured, walked = rig.owner, assets.measured, assets.walked

    keys = {
        "asset_id",
        "version",
        "kind",
        "sha256",
        "owner_user_id",
        "created_at",
        "has_reference_signal_power_s",
        "has_noise_plus_interference",
        "has_full_psd",
        "usable_as_measured_sinr_trace",
    }
    assert set(measured) == set(walked) == keys
    assert (measured["asset_id"], measured["version"], measured["kind"]) == (
        MEASURED_ASSET,
        MEASURED_VERSION,
        "link_loss_or_snr",
    )
    assert (walked["asset_id"], walked["version"], walked["kind"]) == (
        WALKED_ASSET,
        MEASURED_VERSION,
        "trajectory_attitude",
    )
    assert {asset["owner_user_id"] for asset in (measured, walked)} == {owner.user.user_id}
    # The link was measured throughout, so it can stand as a measured SINR trace; a walk cannot.
    assert (measured["has_reference_signal_power_s"], measured["has_noise_plus_interference"]) == (
        True,
        True,
    )
    assert measured["usable_as_measured_sinr_trace"] is True
    assert walked["usable_as_measured_sinr_trace"] is False
    assert all(
        datetime.fromisoformat(asset["created_at"]).tzinfo is not None
        for asset in (measured, walked)
    )

    # The digest is that of the canonical file the adapter wrote into the store, and the file
    # holds what the export said.
    for asset in (measured, walked):
        canonical = rig.service.asset_file(owner.user, asset["asset_id"], asset["version"])
        assert hashlib.sha256(canonical.read_bytes()).hexdigest() == asset["sha256"]
    table = pq.read_table(rig.service.asset_file(owner.user, MEASURED_ASSET, MEASURED_VERSION))
    assert table.num_rows == 2

    listed = rig.call(owner, "manage_data_asset", {"action": "list"})
    assert set(listed) == {"assets"}
    assert measured in listed["assets"] and walked in listed["assets"]
    for asset in (measured, walked):
        meta = rig.call(
            owner,
            "manage_data_asset",
            {"action": "meta", "asset_id": asset["asset_id"], "version": asset["version"]},
        )
        canonical = rig.service.asset_file(owner.user, asset["asset_id"], asset["version"])
        assert meta == {
            "asset_id": asset["asset_id"],
            "version": asset["version"],
            "size_bytes": canonical.stat().st_size,
            "filename": f"{asset['asset_id']}-{asset['version']}.parquet",
        }
        assert meta["size_bytes"] > 0
        assert str(canonical.parent) not in json.dumps(meta)
    assert {asset["asset_id"] for asset in listed["assets"]} >= {MEASURED_ASSET, WALKED_ASSET}


class Laboratory(NamedTuple):
    """The laboratory's stream as its owner configured it, and what the tool answered when the
    owner pushed a batch of events to it."""

    saved: dict[str, Any]
    pushed: dict[str, Any]


@pytest.fixture(scope="module")
def laboratory(rig: Rig) -> Laboratory:
    """The owner configures a realtime stream and pushes a batch of two events to it, through the
    one door through which events enter."""
    owner = rig.owner

    saved = rig.call(
        owner,
        "manage_realtime_stream",
        {"action": "save", "config": stream_config("The laboratory")},
    )
    assert set(saved) == {"config", "created_at", "updated_at"}
    config = saved["config"]
    assert (config["stream_id"], config["name"]) == (STREAM_ID, "The laboratory")
    assert config["binding_map"]["raw_to_node_id"] == LAB_BINDING["raw_to_node_id"]
    assert (config["source_kind"], config["enabled"]) == ("live_field", True)
    assert saved["created_at"] == saved["updated_at"]
    read = rig.call(owner, "manage_realtime_stream", {"action": "get", "stream_id": STREAM_ID})
    listed = rig.call(owner, "manage_realtime_stream", {"action": "list"})
    assert read == saved
    assert set(listed) == {"streams"} and saved in listed["streams"]

    pushed = rig.call(
        owner,
        "manage_realtime_stream",
        {"action": "push_events", "stream_id": STREAM_ID, "events": [dog_event(1), dog_event(2)]},
    )
    return Laboratory(saved, pushed)


def test_a_stream_is_saved_pushed_to_and_read_back_as_it_stands(
    rig: Rig, laboratory: Laboratory
) -> None:
    """The life of a realtime stream through the tool: configured and read back; fed a batch of
    events, each counted by the status the platform gave it; and read as it stands, as its newest
    events and as the events it refused. Each event's collector id is translated by the stream's
    ``Binding Map``.

    The gateway's route answers the same snapshot of the stream, and so does ``realtime_status``."""
    owner, saved, pushed = rig.owner, laboratory.saved, laboratory.pushed

    assert pushed == {
        "stream_id": STREAM_ID,
        "received": 2,
        "live": 2,
        "stale": 0,
        "future": 0,
        "rejected": 0,
        "rejections": [],
    }
    snapshot = rig.call(
        owner, "manage_realtime_stream", {"action": "snapshot", "stream_id": STREAM_ID}
    )
    standing = {
        "stream_id": STREAM_ID,
        "source_kind": "live_field",
        "enabled": True,
        "received": 2,
        "live": 2,
        "stale": 0,
        "future": 0,
        "rejected": 0,
    }
    assert {key: snapshot[key] for key in standing} == standing
    assert snapshot["last_event_timestamp_utc"] and snapshot["last_ingested_at_utc"]
    (dog,) = snapshot["entities"]
    assert {key: dog[key] for key in ("node_id", "interface_id", "status", "last_seq")} == {
        "node_id": WALK_PEDESTRIAN,
        "interface_id": None,
        "status": "live",
        "last_seq": 2,
    }
    assert dog["position_m"] == list(DOG_AT_M)
    assert dog["payloads"] == {"kinematics": {"position_m": list(DOG_AT_M)}}

    events = rig.call(owner, "manage_realtime_stream", {"action": "events", "stream_id": STREAM_ID})
    assert events["stream_id"] == STREAM_ID
    assert [item["event"]["seq"] for item in events["events"]] == [1, 2]  # the oldest first
    assert [item["index"] for item in events["events"]] == [0, 1]
    assert {item["node_id"] for item in events["events"]} == {WALK_PEDESTRIAN}
    assert all(
        item["status"] == "live" and item["out_of_order"] is False for item in events["events"]
    )
    refused = rig.call(
        owner, "manage_realtime_stream", {"action": "rejections", "stream_id": STREAM_ID}
    )
    assert refused == {"stream_id": STREAM_ID, "rejections": []}

    response = rig.request(owner, "GET", f"/api/v1/realtime/streams/{STREAM_ID}/snapshot")
    assert response.status_code == 200 and response.json() == snapshot
    status = rig.call(owner, "realtime_status", {"stream_id": STREAM_ID})
    assert set(status) == {"stream", "snapshot"}
    assert (status["stream"], status["snapshot"]) == (saved, snapshot)


def _refused_by_tenant(
    rig: Rig, tool: str, arguments: dict[str, Any], details: dict[str, Any]
) -> None:
    """Another user's call of ``tool`` is answered 404 for exactly what ``details`` names."""
    refused = rig.refused(rig.other, tool, arguments, NOT_FOUND, 404)
    assert refused["details"] == details
    shown = json.dumps(refused)
    assert rig.owner.user.user_id not in shown and rig.owner.user.username not in shown


def test_another_tenant_finds_none_of_the_owners_records_and_an_administrator_reads_them(
    rig: Rig, granted: dict[str, Granted], assets: Assets, laboratory: Laboratory
) -> None:
    """A run, a venue, an asset and a stream belong to the user who made them. For another user who
    is no administrator each is not found — a 404 that says nothing of whose it is — for every
    action that would read it or write to it, and nothing of the owner's is in the listings they
    read. An Administrator reads all of it."""
    owner, other, admin = rig.owner, rig.other, rig.admin

    for run in granted.values():
        for action in ("get_run", "get_metrics", "playback_meta", "playback_frames", "export_run"):
            _refused_by_tenant(
                rig, "manage_run", {"action": action, "run_id": run.run_id}, {"run_id": run.run_id}
            )
        assert rig.call(admin, "manage_run", {"action": "get_run", "run_id": run.run_id}) == (
            rig.call(owner, "manage_run", {"action": "get_run", "run_id": run.run_id})
        )
    assert rig.call(rig.other, "manage_run", {"action": "list_runs"}) == {"runs": []}

    _refused_by_tenant(
        rig,
        "attach_measured_walk",
        {
            "venue_id": PARK_ID,
            "version": "1.0.0",
            "new_version": "9.9.9",
            "csv_text": "time,x,y,rsrp_dbm\n0,1,2,-70\n",
            "field_id": "another-walk",
        },
        {"venue_id": PARK_ID, "version": "1.0.0"},
    )
    versions = [
        item["version"] for item in rig.call(owner, "list_venues", {"venue_id": PARK_ID})["venues"]
    ]
    assert "9.9.9" not in versions
    assert rig.call(other, "list_venues", {"venue_id": PARK_ID})["venues"] == []

    for asset_id in (MEASURED_ASSET, WALKED_ASSET):
        named = {"asset_id": asset_id, "version": MEASURED_VERSION}
        _refused_by_tenant(rig, "manage_data_asset", {"action": "meta", **named}, named)
        assert rig.call(admin, "manage_data_asset", {"action": "meta", **named}) == rig.call(
            owner, "manage_data_asset", {"action": "meta", **named}
        )
    assert rig.call(other, "manage_data_asset", {"action": "list"}) == {"assets": []}

    kept = rig.call(owner, "manage_realtime_stream", {"action": "get", "stream_id": STREAM_ID})
    before = rig.call(
        owner, "manage_realtime_stream", {"action": "snapshot", "stream_id": STREAM_ID}
    )
    asks: tuple[tuple[str, dict[str, Any]], ...] = (
        ("get", {}),
        ("snapshot", {}),
        ("events", {}),
        ("push_events", {"events": [dog_event(9)]}),
        ("save", {"config": stream_config("Taken over")}),
    )
    for action, sent in asks:
        _refused_by_tenant(
            rig,
            "manage_realtime_stream",
            {"action": action, **sent, **({} if action == "save" else {"stream_id": STREAM_ID})},
            {"stream_id": STREAM_ID},
        )
    assert rig.call(other, "manage_realtime_stream", {"action": "list"}) == {"streams": []}
    # The owner's stream is exactly as it was: nothing was taken in and nothing was renamed.
    assert (
        rig.call(owner, "manage_realtime_stream", {"action": "snapshot", "stream_id": STREAM_ID})
        == before
    )
    assert (
        rig.call(owner, "manage_realtime_stream", {"action": "get", "stream_id": STREAM_ID}) == kept
    )
    assert (
        rig.call(admin, "manage_realtime_stream", {"action": "get", "stream_id": STREAM_ID}) == kept
    )


#: What a user who is no administrator asks of the job scheduler: every action its tool takes.
SCHEDULER_ASKS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("status", {}),
    ("control", {"paused": True}),
    ("diagnostic_step", {}),
)
#: A poller at a public address written as a literal — so that no name is ever resolved — and
#: switched off, so that nothing is ever fetched from it.
POLLER_ID = "field-collector"
POLLER: dict[str, Any] = {
    "poller_id": POLLER_ID,
    "stream_id": STREAM_ID,
    "url": "https://93.184.216.34/realtime/events",
    "poll_interval_ms": 1000.0,
    "timeout_ms": 2000,
    "enabled": False,
}
#: What a user who is no administrator asks of the pollers: every action their tool takes.
POLLER_ASKS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("list", {}),
    ("save", {"config": POLLER}),
    ("delete", {"poller_id": POLLER_ID}),
)


@pytest.mark.parametrize(("action", "sent"), SCHEDULER_ASKS, ids=[ask[0] for ask in SCHEDULER_ASKS])
def test_nobody_but_an_administrator_reads_or_changes_the_job_scheduler(
    rig: Rig, action: str, sent: dict[str, Any]
) -> None:
    """The job scheduler is an administrator's alone. Any other user is refused with 403 for each
    of its actions — reading its status, changing it and asking for its diagnostic step — and the
    scheduler stands as it did: running, with nothing waiting for it."""
    for who in (rig.owner, rig.other):
        refused = rig.refused(who, "manage_scheduler", {"action": action, **sent}, FORBIDDEN, 403)
        assert refused["details"] == {"reason": "administrator_required"}

    standing = rig.call(rig.admin, "manage_scheduler", {"action": "status"})
    assert standing["paused"] is False
    assert (standing["jobs_pending"], standing["jobs_running"]) == (0, 0)


def test_an_administrator_pauses_the_scheduler_and_lets_it_run_again(rig: Rig) -> None:
    """An Administrator changes what the others were refused: the scheduler pauses, says so, and
    runs again. A change that names nothing to change is refused as a mistake in the arguments."""
    admin = rig.admin
    before = rig.call(admin, "manage_scheduler", {"action": "status"})
    assert before["paused"] is False

    paused = rig.call(admin, "manage_scheduler", {"action": "control", "paused": True})
    try:
        assert paused["paused"] is True
        assert rig.call(admin, "manage_scheduler", {"action": "status"})["paused"] is True
        unchanged = ("max_job_workers", "gpu_worker_slots")
        assert {key: paused[key] for key in unchanged} == {key: before[key] for key in unchanged}
    finally:  # the scheduler must not be left paused for whatever runs after this
        resumed = rig.call(admin, "manage_scheduler", {"action": "control", "paused": False})
    assert resumed["paused"] is False
    assert rig.call(admin, "manage_scheduler", {"action": "status"})["paused"] is False

    empty = rig.refused(admin, "manage_scheduler", {"action": "control"}, NOT_VALID, 400)
    assert empty["details"]["argument"] == "max_job_workers"


def _poller_audit(rig: Rig, who: Account) -> list[dict[str, Any]]:
    """Every audit record about the pollers that names ``who``, oldest first."""
    records = rig.service.list_audit(user_id=who.user.user_id, action="realtime_pollers", limit=500)
    return [record.model_dump(mode="json") for record in reversed(records)]


def test_nobody_but_an_administrator_reads_or_changes_the_pollers(
    rig: Rig, laboratory: Laboratory
) -> None:
    """A poller makes the gateway fetch from an address, so every action about one is an
    administrator's alone. Any other user is refused with 403 whether they would list, save or
    remove one — and before a word of their arguments is read, so an action that does not exist is
    refused the same way. A refused attempt to save or remove one is written to the audit record;
    a refused read is not.

    An administrator saves a poller for the laboratory's stream, switched off, lists it and
    removes it; the stream it would have fetched for stays configured."""
    stranger = rig.other
    before = len(_poller_audit(rig, stranger))

    for action, sent in POLLER_ASKS:
        refused = rig.refused(
            stranger, "manage_realtime_poller", {"action": action, **sent}, FORBIDDEN, 403
        )
        assert refused["details"] == {"reason": "administrators_only"}
    unknown = rig.refused(
        stranger, "manage_realtime_poller", {"action": "no-such-action"}, FORBIDDEN, 403
    )
    assert unknown["details"] == {"reason": "administrators_only"}
    # The caller is judged before any argument is read: a configuration no contract would take
    # is refused as the caller's, not as the configuration's.
    unreadable = rig.refused(
        stranger,
        "manage_realtime_poller",
        {"action": "save", "config": {"poller_id": ""}},
        FORBIDDEN,
        403,
    )
    assert unreadable["details"] == {"reason": "administrators_only"}
    written = [record["detail"] for record in _poller_audit(rig, stranger)[before:]]
    # A refused save, a refused removal, a request for an action that does not exist — refused
    # as a change would be — and the configuration no contract would take.
    assert written == [{"reason": "administrator_required"}] * 4

    saved = rig.call(rig.admin, "manage_realtime_poller", {"action": "save", "config": POLLER})
    assert (saved["poller_id"], saved["stream_id"], saved["url"]) == (
        POLLER_ID,
        STREAM_ID,
        POLLER["url"],
    )
    assert (saved["enabled"], saved["header_names"]) == (False, [])
    listed = rig.call(rig.admin, "manage_realtime_poller", {"action": "list"})
    assert set(listed) == {"pollers"} and listed["pollers"] == [saved]
    removed = rig.call(
        rig.admin, "manage_realtime_poller", {"action": "delete", "poller_id": POLLER_ID}
    )
    assert removed == saved  # what was removed is what was stored
    gone = rig.refused(
        rig.admin,
        "manage_realtime_poller",
        {"action": "delete", "poller_id": POLLER_ID},
        NOT_FOUND,
        404,
    )
    assert gone["details"] == {"poller_id": POLLER_ID}
    assert rig.call(rig.admin, "manage_realtime_poller", {"action": "list"}) == {"pollers": []}
    assert (
        rig.call(rig.owner, "manage_realtime_stream", {"action": "get", "stream_id": STREAM_ID})
        == laboratory.saved
    )


# ---------------------------------------------------------------------------
# 7. The two routing policies inside a live TickBatchedControlBridge
# ---------------------------------------------------------------------------

#: How often a policy of this section is asked to decide.
DECISION_INTERVAL_MS = 200.0
#: The tactical MANET: its headquarters and two terminals, how long it runs and what each terminal
#: sends, and when a fault takes the headquarters out of service.
HEADQUARTERS, PATROL_1, PATROL_2 = "hq", "patrol-1", "patrol-2"
PATROLS = (PATROL_1, PATROL_2)
MANET_DURATION_S, MANET_RATE_PPS = 3.0, 100
MANET_OUTAGE_S = (1.0, 2.0)
#: The band the MANET speaks in, and a frame of four slots of two milliseconds that gives each of
#: its three nodes a turn of its own.
MANET_BAND = (2.4e9, 20e6)
MANET_FRAME = {"frame_duration_s": 0.002, "slots_per_frame": 4}
#: The name of the routing.next_hop knob, which both policies write.
NEXT_HOP = "routing.next_hop"


def _bound_to(module: Any, **params: Any) -> PluginBinding:
    """A binding of the policy of ``module`` over every node of a scene, asked every 200 ms."""
    return PluginBinding(
        instance_id="routing",
        plugin_id=module.PLUGIN_ID,
        plugin_version=module.PLUGIN_VERSION,
        scope=ControlScope(all_nodes=True),
        trigger=TriggerPolicy(kind=TriggerKind.PERIODIC, interval_ms=DECISION_INTERVAL_MS),
        params=params,
    )


def _uplink(source: str, target: str, stop_s: float) -> TrafficFlowSpec:
    return TrafficFlowSpec(
        flow_id=f"{source}-to-{target}",
        src_node_id=source,
        dst_node_id=target,
        model=_model("traffic.cbr.v1", rate_pps=float(MANET_RATE_PPS)),
        start_s=0.0,
        stop_s=stop_s,
        packet_size_bytes=64,
        mcs=0,
    )


def _joined(first: str, second: str, **roles: Any) -> list[LogicalLinkSpec]:
    """A link from ``first`` to ``second`` and one back, on each one's ``rf0``."""
    return [
        LogicalLinkSpec(
            link_id=f"{source}>{target}",
            src_node_id=source,
            src_interface_id="rf0",
            dst_node_id=target,
            dst_interface_id="rf0",
            link_role=LinkRole.ACCESS,
        )
        for source, target in ((first, second), (second, first))
    ]


def manet() -> ScenarioSpec:
    """A tactical MANET: a headquarters that each of two terminals reaches over a link of its own,
    with the policy of M4-T06 asked to name every terminal's next hop towards it.

    The reference engine measures the stations around a terminal and not the stations around a
    station, so on it the graph the policy builds has a link only from a terminal to a station it
    hears: every route it finds here is one link long, to the headquarters each terminal hears. A
    fault takes the headquarters out of service from one second to two.
    """
    still = _model("mob.static.v1")
    nodes = {
        HEADQUARTERS: HeterogeneousNodeSpec(
            node_id=HEADQUARTERS, profile_id="headquarters", position_m=(0.0, 0.0, 10.0)
        ),
        PATROL_1: HeterogeneousNodeSpec(
            node_id=PATROL_1, profile_id="patrol-1", position_m=(60.0, 0.0, 1.5)
        ),
        PATROL_2: HeterogeneousNodeSpec(
            node_id=PATROL_2, profile_id="patrol-2", position_m=(0.0, 80.0, 1.5)
        ),
    }
    links = [link for patrol in PATROLS for link in _joined(patrol, HEADQUARTERS)]
    binding = {"routing": _bound_to(manet_routing)}
    return ScenarioSpec(
        scenario_id="tactical-manet",
        duration_s=MANET_DURATION_S,
        environment=EnvironmentSpec(propagation=_model("prop.log_distance.v1", exponent=3.0)),
        node_profiles={
            "headquarters": NodeProfile(
                profile_id="headquarters",
                role=NodeRole.GATEWAY,
                mobility=still,
                interfaces=(_radio("rf0", MANET_BAND, **MANET_FRAME, tx_slots=[1, 3]),),
            ),
            **{
                patrol: NodeProfile(
                    profile_id=patrol,
                    role=NodeRole.TERMINAL,
                    mobility=still,
                    interfaces=(_radio("rf0", MANET_BAND, **MANET_FRAME, tx_slots=[slot]),),
                )
                for patrol, slot in ((PATROL_1, 0), (PATROL_2, 2))
            },
        },
        nodes=nodes,
        logical_links={link.link_id: link for link in links},
        traffic_flows={
            flow.flow_id: flow
            for flow in (
                _uplink(PATROL_1, HEADQUARTERS, MANET_DURATION_S),
                _uplink(PATROL_2, HEADQUARTERS, MANET_DURATION_S),
            )
        },
        faults={
            "headquarters-out": FaultSpec(
                fault_id="headquarters-out",
                target_scope=ControlScope(node_ids=(HEADQUARTERS,)),
                rule=_model(
                    "fault.node_outage.v1", start_s=MANET_OUTAGE_S[0], end_s=MANET_OUTAGE_S[1]
                ),
            )
        },
    ).model_copy(update={"plugin_bindings": binding})


def _decisions_of(
    module: Any, bridge: TickBatchedControlBridge
) -> list[tuple[float, list[tuple[str, dict[str, Any]]]]]:
    """Of every decision that wrote something: when, and for each target what it wrote to the
    routing knob."""
    decided = []
    for entry in bridge.replay_entries():
        if entry.actions:
            writes = [
                (action.target_id, dict(action.knob_writes[module.NEXT_HOP_KNOB]))
                for action in entry.actions
            ]
            decided.append((entry.sim_time_s, writes))
    return decided


def _events_of(run: RunManifest, store: SqliteArtifactStore, kind: str) -> list[Any]:
    return [event for event in read_run_traces(run, store).events if event.event_kind == kind]


def _compile_under(
    manifest: PluginManifest,
    spec: ScenarioSpec,
    store: SqliteArtifactStore,
    *,
    constellations: dict[tuple[str, str], Constellation] | None = None,
) -> BuildPlan:
    """Compile ``spec`` with the real compiler against the reference engine's manifest and the
    policy's real one, and store the plan where the runner will look for it."""
    key = (manifest.plugin_id, manifest.version)
    plan = compile_scenario(
        spec,
        reference_capability_manifest(),
        constellations=constellations,
        plugins={key: manifest},
        store=store,
    )
    store.save_build_plan(plan)
    return plan


def _run_under(
    policy: Any,
    manifest: PluginManifest,
    plan: BuildPlan,
    store: SqliteArtifactStore,
    *,
    measurement_interval_s: float | None = None,
) -> tuple[RunManifest, TickBatchedControlBridge]:
    """Run the compiled scene on the reference engine under a real ``TickBatchedControlBridge``
    that holds ``policy``, through the runner that archives the run."""
    key = (manifest.plugin_id, manifest.version)
    bridge = TickBatchedControlBridge(plan, {key: manifest}, plugins={key: policy})
    engine = ReferenceDiscreteEventAdapter(measurement_interval_s=measurement_interval_s)
    try:
        return run_simulation(plan, engine, store, control_hook=bridge), bridge
    finally:
        bridge.close()


@pytest.fixture(scope="module")
def field_store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SqliteArtifactStore]:
    """A real store of its own for the runs made under the two policies."""
    with SqliteArtifactStore(tmp_path_factory.mktemp("m4-policies") / "store") as store:
        yield store


def test_the_manet_routing_policy_decides_inside_a_live_control_bridge(
    field_store: SqliteArtifactStore,
) -> None:
    """The MANET routing policy of M4-T06 runs inside a real ``TickBatchedControlBridge`` over a
    compiled scene, with nothing standing in for the engine's views.

    Asked every 200 ms, the policy reads what each terminal measures of the headquarters, and
    routes both terminals to it at the first decision. A fault then takes the headquarters out of
    service: a decision reads the measurement taken just before it, so at one second the
    headquarters is still heard, and at 1.2 s the policy finds no route and clears both. Once the
    headquarters is back, the routes are made again at 2.2 s. Every decision is a write the engine
    accepts and applies — the runner archives each as a commit — and no batch falls back. Every
    packet offered while the headquarters stood is delivered, and the same packets are delivered
    by the scene run with no policy at all: the engine's own route to the headquarters is the
    direct link already, so what the policy writes changes no packet's fate."""
    manifest = manet_routing.manet_routing_manifest()
    plan = _compile_under(manifest, manet(), field_store)
    run, bridge = _run_under(
        manet_routing.ManetRoutingPolicy(), manifest, plan, field_store, measurement_interval_s=0.05
    )

    assert run.runner_state is RunnerState.SUCCEEDED and run.termination_reason == "completed"
    assert [locked.plugin_id for locked in run.locked_plugins] == [manet_routing.PLUGIN_ID]
    # Asked every 200 ms of the three seconds: at the start and at each interval short of the end.
    asked_every = DECISION_INTERVAL_MS / 1000.0
    decisions = tuple(round(asked_every * index, 9) for index in range(15))
    assert bridge.decision_times == decisions and decisions[-1] + asked_every == MANET_DURATION_S
    assert bridge.fallbacks == () and run.metrics_summary.control_fallback_count == 0
    assert run.metrics_summary.control_decisions_count == len(decisions)

    decided = _decisions_of(manet_routing, bridge)
    assert [at_s for at_s, _ in decided] == [0.0, 1.2, 2.2]
    routed, cleared, restored = [writes for _, writes in decided]
    route = {"dst_node_id": HEADQUARTERS, "next_hop_node_id": HEADQUARTERS}
    for writes in (routed, cleared, restored):
        assert [target for target, _ in writes] == [f"node:{PATROL_1}", f"node:{PATROL_2}"]
    assert [{key: write[key] for key in route} for _, write in routed] == [route, route]
    assert all("routed to hq over one link" in write["reason"] for _, write in routed)
    assert [write["next_hop_node_id"] for _, write in cleared] == [None, None]
    assert all("can no longer reach hq" in write["reason"] for _, write in cleared)
    assert restored == routed

    # The engine applied every write, and the archived log of the run is the bridge's own.
    applied = _events_of(run, field_store, "knob_commit_applied")
    assert [(event.sim_time_s, event.target_id) for event in applied] == [
        (at_s, target) for at_s, writes in decided for target, _ in writes
    ]
    assert all(
        event.payload["knob_id"] == NEXT_HOP and event.payload["source_instance_id"] == "routing"
        for event in applied
    )
    assert [event.payload["value"] for event in applied[2:4]] == [write for _, write in cleared]
    assert read_run_traces(run, field_store).replay == tuple(bridge.replay_entries())
    # What the policy read were the engine's own measurements, taken every 50 ms of both terminals.
    measured = _events_of(run, field_store, "neighbor_measurement")
    assert len(measured) == 61 * len(PATROLS)
    assert {event.target_id for event in measured} == {f"node:{patrol}" for patrol in PATROLS}

    metrics = run.metrics_summary
    lost_s = MANET_OUTAGE_S[1] - MANET_OUTAGE_S[0]
    offered = len(PATROLS) * MANET_RATE_PPS * MANET_DURATION_S
    assert metrics.total_e2e_packets_sent == offered
    assert metrics.total_e2e_packets_delivered == offered - len(PATROLS) * MANET_RATE_PPS * lost_s
    assert set(metrics.failure_reason_counts) == {"NODE_FAILED"}
    assert metrics.total_hop_successes == metrics.total_e2e_packets_delivered

    # The control: the same scene bound to no policy.
    unbound = manet().model_copy(update={"plugin_bindings": {}})
    plain_plan = compile_scenario(unbound, reference_capability_manifest(), store=field_store)
    field_store.save_build_plan(plain_plan)
    plain = run_simulation(
        plain_plan, ReferenceDiscreteEventAdapter(measurement_interval_s=0.05), field_store
    )
    offered_and_delivered = ("total_e2e_packets_sent", "total_e2e_packets_delivered")
    assert plain.metrics_summary.control_decisions_count == 0
    assert [getattr(plain.metrics_summary, name) for name in offered_and_delivered] == [
        getattr(metrics, name) for name in offered_and_delivered
    ]


#: The shell the satellite handover is shown over: 720 satellites to a plane, half a degree apart,
#: so that the satellite over the park and the one half a degree north of it both hold the park in
#: one of their beams and are next to one another in the grid.
SATELLITES_PER_PLANE = 720
#: The terminal at the park, the ``Feeder Station`` that serves it, and the two satellites it is
#: linked to: the one over the park — which the engine takes as serving it, as the first its links
#: name — and the one north of it, which alone has a feeder link down to the station.
TERMINAL, STATION = "ue", "gw"
OVERHEAD, NORTHERN = 0, 1
SERVED_BY, FED_BY = "sat-b", "sat-c"
#: How long the terminal stays with its satellite before it may be handed to a better one, when
#: that handover is decided, and how long the scene runs.
DWELL_S, HANDOVER_S, SATELLITE_DURATION_S = 2.0, 2.0, 4.0
#: The narrow band over which a terminal's uplink closes, and the band of the feeder and
#: inter-satellite links.
SERVICE_BAND, KA_BAND = (2e9, 2e6), (20e9, 100e6)
SATELLITE_FRAME = {"frame_duration_s": 0.01, "slots_per_frame": 10, "max_tx_attempts": 1}


def _link(
    source: str, source_interface: str, target: str, target_interface: str, role: LinkRole
) -> LogicalLinkSpec:
    return LogicalLinkSpec(
        link_id=f"{source}>{target}",
        src_node_id=source,
        src_interface_id=source_interface,
        dst_node_id=target,
        dst_interface_id=target_interface,
        link_role=role,
    )


def satellite_pass() -> tuple[ScenarioSpec, Constellation]:
    """A ``Regenerative Payload`` scene: a terminal at the park linked to the satellite over it and
    to the one half a degree north of it, joined to each other by an ``Inter-Satellite Link``; and a
    ``Feeder Station`` at the park, which the northern satellite alone feeds.

    The terminal is served by the satellite over the park, which reaches the station over one
    ``Inter-Satellite Link``; the northern one reaches it directly. The policy of M4-T06 is asked
    every 200 ms which satellite the terminal should be handed to, and may not move it before it
    has been with its satellite for two seconds.
    """
    shell = OrbitalShell.model_validate(
        {
            "shell_id": "polar",
            "altitude_km": LEO_ALTITUDE_M / 1000.0,
            "inclination_deg": 90.0,
            "plane_count": 1,
            "satellites_per_plane": SATELLITES_PER_PLANE,
            "raan_offset_deg": PARK[1],
            "phase_offset_deg": PARK[0],
        }
    )
    plain = Constellation(
        constellation_id="handover-orbit",
        version="1.0.0",
        name="Handover orbit",
        service_band="S",
        feeder_band="Ka",
        shells=(shell,),
    )
    written: dict[str, Any] = plain.model_dump(mode="json")
    written["payload"] = "regenerative"
    written["inter_satellite_links"] = InterSatelliteLinks().model_dump(mode="json")
    sky = Constellation.model_validate(written)

    every_slot = list(range(int(SATELLITE_FRAME["slots_per_frame"])))
    at_park = park_frame(ground_position_m(*PARK))
    nodes = {
        TERMINAL: HeterogeneousNodeSpec(
            node_id=TERMINAL, profile_id="terminal", position_m=at_park
        ),
        STATION: HeterogeneousNodeSpec(node_id=STATION, profile_id="station", position_m=at_park),
        **{
            satellite: HeterogeneousNodeSpec(
                node_id=satellite,
                profile_id="satellite",
                orbit=OrbitSlot(shell_id="polar", plane_index=0, satellite_index=index),
            )
            for satellite, index in ((SERVED_BY, OVERHEAD), (FED_BY, NORTHERN))
        },
    }
    links = [
        *(
            link
            for sat in (SERVED_BY, FED_BY)
            for link in (
                _link(TERMINAL, "rf0", sat, "service", LinkRole.SERVICE),
                _link(sat, "service", TERMINAL, "rf0", LinkRole.SERVICE),
            )
        ),
        _link(SERVED_BY, "isl", FED_BY, "isl", LinkRole.INTER_SATELLITE),
        _link(FED_BY, "isl", SERVED_BY, "isl", LinkRole.INTER_SATELLITE),
        _link(FED_BY, "feeder", STATION, "rf0", LinkRole.FEEDER),
    ]
    spec = ScenarioSpec(
        scenario_id="satellite-handover",
        duration_s=SATELLITE_DURATION_S,
        environment=EnvironmentSpec(propagation=_model(NTN_PROPAGATION)),
        node_profiles={
            "terminal": NodeProfile(
                profile_id="terminal",
                role=NodeRole.TERMINAL,
                mobility=_model("mob.static.v1"),
                interfaces=(
                    _radio("rf0", SERVICE_BAND, power_dbm=30.0, **SATELLITE_FRAME, tx_slots=[0]),
                ),
            ),
            "station": NodeProfile(
                profile_id="station",
                role=NodeRole.GATEWAY,
                mobility=_model("mob.static.v1"),
                interfaces=(
                    _radio(
                        "rf0",
                        KA_BAND,
                        power_dbm=30.0,
                        antenna="ant.directional.v1",
                        antenna_params={
                            "max_gain_db": 40.0,
                            "beamwidth_3db_deg": 160.0,
                            "pointing_el_deg": 90.0,
                        },
                        **SATELLITE_FRAME,
                        tx_slots=[5],
                    ),
                ),
            ),
            "satellite": NodeProfile(
                profile_id="satellite",
                role=NodeRole.SATELLITE,
                mobility=_model("mob.orbit.v1"),
                interfaces=(
                    _radio("service", SERVICE_BAND, power_dbm=30.0, **SATELLITE_FRAME, tx_slots=[]),
                    # The feeder radio carries the satellite's dish, wide and pointed down as
                    # the shipped regenerative examples point it: over a Regenerative Payload the
                    # feeder link is read by this radio and not by the beams.
                    _radio(
                        "feeder",
                        KA_BAND,
                        power_dbm=40.0,
                        antenna="ant.directional.v1",
                        antenna_params={
                            "max_gain_db": 40.0,
                            "beamwidth_3db_deg": 120.0,
                            "pointing_az_deg": 180.0,
                            "pointing_el_deg": -45.0,
                        },
                        **SATELLITE_FRAME,
                        tx_slots=every_slot,
                    ),
                    _radio("isl", KA_BAND, power_dbm=30.0, **SATELLITE_FRAME, tx_slots=every_slot),
                ),
            ),
        },
        nodes=nodes,
        logical_links={link.link_id: link for link in links},
        traffic_flows={
            flow.flow_id: flow for flow in (_uplink(TERMINAL, STATION, SATELLITE_DURATION_S),)
        },
    )
    binding = {"routing": _bound_to(isl_routing_policy, min_dwell_s=DWELL_S)}
    return spec.model_copy(update={"constellation_ref": sky.ref, "plugin_bindings": binding}), sky


def test_the_isl_routing_policy_hands_a_terminal_over_inside_a_live_control_bridge(
    field_store: SqliteArtifactStore,
) -> None:
    """The ISL routing policy of M4-T06 runs inside a real ``TickBatchedControlBridge`` over a
    compiled scene of a ``Regenerative Payload``, with nothing standing in for the engine's views.

    The engine's view of the terminal says that the satellite serving it reaches the ``Feeder
    Station`` over one ``Inter-Satellite Link`` and the satellite north of it over none. Asked
    every 200 ms, the policy ranks the northern satellite first but keeps the terminal where it is
    until it has been there for the two seconds of its least dwell. At 2.0 s it hands the terminal
    over, and the engine applies the handover: it is counted, traced, and the terminal is served
    for the whole run. No batch falls back, and the archived log of the run is the bridge's own."""
    spec, sky = satellite_pass()
    manifest = isl_routing_policy.isl_routing_policy_manifest()
    plan = _compile_under(
        manifest, spec, field_store, constellations={(sky.constellation_id, sky.version): sky}
    )

    # What the policy ranks the two satellites by, as the engine reports it to the terminal.
    engine = ReferenceDiscreteEventAdapter()
    engine.prepare(plan, {}, spec.base_seed)
    view = engine.snapshot_views([f"node:{TERMINAL}"])[f"node:{TERMINAL}"].extra
    engine.close()
    assert view["serving_satellite_node_id"] == SERVED_BY
    assert view["satellite_feeder_hops"] == {SERVED_BY: 1, FED_BY: 0}
    assert view["satellite_visible"] == {SERVED_BY: True, FED_BY: True}
    assert min(view["satellite_elevation_deg"].values()) > 80.0
    assert set(view["satellite_beam_index"]) == {SERVED_BY, FED_BY}  # each holds it in a beam

    run, bridge = _run_under(isl_routing_policy.IslRoutingPolicy(), manifest, plan, field_store)

    assert run.runner_state is RunnerState.SUCCEEDED and run.termination_reason == "completed"
    assert [locked.plugin_id for locked in run.locked_plugins] == [isl_routing_policy.PLUGIN_ID]
    asked_every = DECISION_INTERVAL_MS / 1000.0
    asked = int(round(SATELLITE_DURATION_S / asked_every))
    assert bridge.decision_times == tuple(round(asked_every * index, 9) for index in range(asked))
    assert bridge.fallbacks == () and run.metrics_summary.control_fallback_count == 0

    decided = _decisions_of(isl_routing_policy, bridge)
    assert [at_s for at_s, _ in decided] == [HANDOVER_S]
    ((target, write),) = decided[0][1]
    assert target == f"node:{TERMINAL}"
    assert (write["dst_node_id"], write["next_hop_node_id"]) == ("*", FED_BY)
    assert "0 Inter-Satellite Links to a Feeder Station against 1" in write["reason"]
    assert f"Handed over after {DWELL_S:.1f} s with {SERVED_BY}" in write["reason"]

    (terminal,) = run.terminal_service
    assert terminal.node_id == TERMINAL
    assert (terminal.satellite_handover_count, terminal.beam_handover_count) == (1, 0)
    assert (terminal.served_s, terminal.no_service_s) == (SATELLITE_DURATION_S, 0.0)

    (applied,) = _events_of(run, field_store, "knob_commit_applied")
    assert (applied.sim_time_s, applied.target_id, applied.payload["value"]) == (
        HANDOVER_S,
        f"node:{TERMINAL}",
        write,
    )
    (handover,) = _events_of(run, field_store, "satellite_handover")
    assert (handover.sim_time_s, handover.target_id) == (HANDOVER_S, f"node:{TERMINAL}")
    assert handover.payload == {
        "handover_count": 1,
        "previous_satellite_node_id": SERVED_BY,
        "target_satellite_node_id": FED_BY,
        "reason": write["reason"],
    }
    replay = read_run_traces(run, field_store).replay
    assert [
        (entry.sim_time_s, entry.instance_id, entry.fallback_triggered) for entry in replay
    ] == [
        (entry.sim_time_s, entry.instance_id, entry.fallback_triggered)
        for entry in bridge.replay_entries()
    ]

    metrics = run.metrics_summary
    assert metrics.total_e2e_packets_sent == MANET_RATE_PPS * SATELLITE_DURATION_S
    assert metrics.total_e2e_packets_delivered > 0.9 * metrics.total_e2e_packets_sent
    assert set(metrics.failure_reason_counts) <= {"CRC_FAILED"}


# ---------------------------------------------------------------------------
# Both transports again: the M4 tools answer the same over stdio as over HTTP
# ---------------------------------------------------------------------------


def test_the_m4_tools_answer_the_same_over_the_live_stdio_connection_as_over_http(
    rig: Rig,
    stdio: StdioCaller,
    campus: Campus,
    granted: dict[str, Granted],
    assets: Assets,
    laboratory: Laboratory,
) -> None:
    """What sections 2 to 6 stored through ``POST /mcp``, the real ``serve_stdio`` connection reads
    back over its pipes — still open since the first test — and answers exactly what ``POST /mcp``
    answers: the composition of a declaration, a link to the console, a run's manifest, playback
    and export, the assets, the stream, the satellite's figures, the terrain and two kernels.

    A refusal is the same over both transports too: another tenant's venue is not found, and an
    ordinary user is kept out of the scheduler."""
    run = granted["rr"]
    readings: tuple[tuple[str, dict[str, Any]], ...] = (
        ("compose_scenario", {"spec": declaration("unplaced-campus", walking=False)}),
        (
            "open_in_viewport",
            {"kind": "run", "target_id": run.run_id, **following(WALK_PEDESTRIAN)[0]},
        ),
        ("manage_run", {"action": "get_run", "run_id": run.run_id}),
        ("manage_run", {"action": "playback_meta", "run_id": run.run_id}),
        (
            "manage_run",
            {"action": "playback_frames", "run_id": run.run_id, "from_idx": 300, "limit": 4},
        ),
        (
            "manage_run",
            {"action": "export_run", "run_id": campus.run_id, "format": "json", "limit_frames": 3},
        ),
        ("manage_data_asset", {"action": "list"}),
        (
            "manage_data_asset",
            {"action": "meta", "asset_id": MEASURED_ASSET, "version": MEASURED_VERSION},
        ),
        ("manage_realtime_stream", {"action": "get", "stream_id": STREAM_ID}),
        (
            "steer_satellite_beam",
            {
                "action": "steer_uv",
                "satellite_position_m": list(OVERHEAD_M),
                "satellite_velocity_mps": list(NORTHBOUND_MPS),
                "target_position_m": list(NORTH_300_KM_M),
            },
        ),
        (
            "steer_satellite_beam",
            {"action": "isl_route", "destinations": ["sat-b", "sat-c"], "edges": isl_snapshot()},
        ),
        ("ew_terrain_compute", {**TERRAIN, "elevations_m": RIDGE_M}),
        ("gpu_compute_kernel", {**KERNEL_CALLS["link_budget"], "compute_backend": "numpy"}),
        ("gpu_compute_kernel", dict(KERNEL_CALLS["orbit_visibility"])),
    )
    for tool, arguments in readings:
        over_stdio = stdio.call(tool, dict(arguments))
        assert over_stdio == rig.call(rig.owner, tool, dict(arguments)), tool
        assert over_stdio  # each answer carries something, and is no envelope
        assert not set(over_stdio) <= ENVELOPE

    refusals: tuple[tuple[str, dict[str, Any], str, int], ...] = (
        (
            "attach_measured_walk",
            {
                "venue_id": "no-such-venue",
                "version": "1.0.0",
                "new_version": "2.0.0",
                "csv_text": "time,x,y,rsrp_dbm\n0,1,2,-70\n",
            },
            NOT_FOUND,
            404,
        ),
        ("manage_scheduler", {"action": "status"}, FORBIDDEN, 403),
        ("manage_realtime_poller", {"action": "list"}, FORBIDDEN, 403),
    )
    for tool, arguments, code, status in refusals:
        over_stdio = stdio.refused(tool, dict(arguments), code, status)
        assert over_stdio == rig.refused(rig.owner, tool, dict(arguments), code, status), tool

    # The prompt that needs a baseline run renders to the same text over both transports too.
    rendered = {
        "jsonrpc": "2.0",
        "method": "prompts/get",
        "params": {
            "name": "run-and-compare",
            "arguments": {"baseline_run_id": run.run_id, "variant_goal": "a higher transmit power"},
        },
    }
    prompt: dict[str, Any] = stdio.ask(rendered)["result"]
    assert prompt == rig.http(rig.owner).ask(rendered)["result"]
    assert prompt["messages"] and run.run_id in prompt["messages"][0]["content"]["text"]

    # The connection is still the one the first test opened: it ends only when the client does.
    assert stdio.exit_code is None and stdio.failure is None
