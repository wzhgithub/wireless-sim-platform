"""The MCP server end to end (M2-T06): every module of M2 together, as a client reaches them.

Nothing of the platform is doubled and nothing is patched. A real ``wsim mcp serve --transport
stdio`` child process serves a store of its own over pipes that stay open across turns; the
Streamable HTTP transport is asked of the real ``create_gateway_app``, with every other route of
the gateway and a Web Console build mounted beside it, through a real ``TestClient``; and the 22
tools of M2 are each called over one transport or the other, among the 45 the server lists. The
accounts are made and identified by the gateway itself (``owner``, ``attacker`` and ``admin``),
and each calls with an access token of their own.

The matrix: one stdio connection from ``initialize`` to the end of stdin, through discovery, a
validated scenario, two runs, their playback and their comparison; a scene with a ``Live Site``
stored over HTTP, from its venue to the refusals at the site's boundary; what another user finds
of the owner's work; what an Administrator finds of it; the end of a session; what fits the
context budget and what a failed call says; and an experiment, the one kind of work the other
cases leave out.
"""

from __future__ import annotations

import json
import math
import os
import selectors
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Any, NamedTuple

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from wsim.contracts import TwinSceneBundle, TwinVenue, WsimError, sha256_canonical
from wsim.gateway import TOKEN_ENV, GatewayService, create_gateway_app
from wsim.gateway.app import wsim_error_handler
from wsim.gateway.route_identity import SESSION_COOKIE
from wsim.mcp import (
    DEFAULT_MAX_RESPONSE_BYTES,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
)
from wsim.mcp.transport_http import SESSION_HEADER, mcp_router
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord
from wsim.twin.live import live_site_state

#: The eleven discovery and scene tools (M2-T02) and the eleven simulation, coverage and analysis
#: tools (M2-T03), as ``tools/list`` names them: by name.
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
SIM_TOOLS = (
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
#: The five real-scene tools (M3-T06) the server lists beside them, by name.
M3_TOOLS = (
    "assemble_scene",
    "create_twin_session",
    "experiment_detail",
    "import_venue",
    "map_walk_csv",
)
#: The six tools of execution, analysis, compute kernels and administration (M4-T09), the seven
#: of modeling, measured walks, snapshots and the satellite and electronic-warfare figures
#: (M4-T10), the four of data assets and realtime streams (M4-T11) and the one that composes a
#: scene (M4-T12), by name.
EXEC_GPU_TOOLS = (
    "algorithm_lab",
    "gpu_compute_kernel",
    "manage_gpu_host",
    "manage_run",
    "manage_scheduler",
    "run_analysis",
)
MODELING_TOOLS = (
    "attach_measured_walk",
    "ew_terrain_compute",
    "manage_snapshot",
    "manage_terminology",
    "restore_site",
    "steer_satellite_beam",
    "upload_gltf",
)
DATA_TOOLS = (
    "ingest_data_asset",
    "manage_data_asset",
    "manage_realtime_poller",
    "manage_realtime_stream",
)
COMPOSE_TOOLS = ("compose_scenario",)
ALL_TOOLS = tuple(
    sorted(
        (
            *SCENE_TOOLS,
            *SIM_TOOLS,
            *M3_TOOLS,
            *EXEC_GPU_TOOLS,
            *MODELING_TOOLS,
            *DATA_TOOLS,
            *COMPOSE_TOOLS,
        )
    )
)

#: The four built-in prompts (M2-T04), by name.
PROMPTS = ("calibrate-venue", "diagnose-link-failure", "discover-and-plan", "run-and-compare")

#: The protocol version the server speaks unless a client names one it knows.
PROTOCOL_VERSION = "2025-03-26"

#: The keys of the envelope a failed call answers with.
ENVELOPE = frozenset({"error_code", "http_status", "message", "details", "hint"})
NOT_FOUND = "RESOURCE_NOT_FOUND"
LIVE_SITE = "SITE_BOUNDARY_LOCKED"

#: What a cut answer carries beside what was kept of it.
CUT = frozenset({"truncated", "omitted_items", "total_bytes", "hint"})

#: A context budget too small for a whole coverage field, so what comes back is cut.
TIGHT_BUDGET = 4096

#: How every account of these tests signs in.
PASSPHRASE = "the-passphrase-of-every-account-of-these-tests"

#: How long a test waits for the stdio server to start answering — it imports the platform
#: first, which a loaded host can make slow — and for it to end once its stdin is closed.
CHILD_TIMEOUT_S = 300.0

#: How long a test waits for one answer from a server that is already answering. ``wait_for_job``
#: answers at its own deadline, which is 60 s at the most; a server that says nothing for longer
#: fails the test instead of leaving it waiting.
ANSWER_TIMEOUT_S = 150.0

#: How long a server left running by a failed test is given to notice its closed pipes before it
#: is killed.
GRACE_S = 15.0

#: How often ``wait_for_job`` is made for one job. Each waits for 60 s at the most, and a wait
#: that ends in a timeout is made again, as the guide tells an agent to.
WAITS = 3

#: A number no two ids of these tests share, so a run repeated in one process stores nothing twice.
SEQUENCE = count()


# ---------------------------------------------------------------------------
# Messages, and the shape of what comes back
# ---------------------------------------------------------------------------


def initialize(req_id: int = 1) -> dict[str, Any]:
    """An ``initialize`` request, asking for the protocol version the server prefers."""
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "m2-integration", "version": "0"},
        },
    }


def message(
    method: str, *, req_id: int | None = None, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """One JSON-RPC 2.0 message: a request carrying ``req_id``, or a notification without one."""
    sent: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        sent["id"] = req_id
    if params is not None:
        sent["params"] = params
    return sent


def calling(
    name: str, arguments: dict[str, Any] | None = None, *, req_id: int = 1
) -> dict[str, Any]:
    """A ``tools/call`` request for the tool ``name``."""
    return message("tools/call", req_id=req_id, params={"name": name, "arguments": arguments or {}})


def text_of(sent: dict[str, Any]) -> str:
    return json.dumps(sent, separators=(",", ":"), ensure_ascii=False)


def bytes_of(payload: Any) -> int:
    """The size a context budget is measured in: compact UTF-8 JSON under the strictest rules."""
    return len(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode(
            "utf-8"
        )
    )


def tool_result(body: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """The payload of a ``tools/call`` answer and whether it is a failure. The payload is sent
    twice — as text for a model and as data for a client — and the two must agree."""
    result: dict[str, Any] = body["result"]
    payload: dict[str, Any] = result["structuredContent"]
    assert json.loads(result["content"][0]["text"]) == payload
    return payload, result["isError"] is True


def payload_of(body: dict[str, Any]) -> dict[str, Any]:
    """The payload of a ``tools/call`` answer that is not a failure."""
    payload, is_error = tool_result(body)
    assert is_error is False, payload
    return payload


def refusal_of(body: dict[str, Any]) -> dict[str, Any]:
    """The envelope of a ``tools/call`` answer that is a failure: five fields, and no traceback."""
    payload, is_error = tool_result(body)
    assert is_error is True, payload
    assert set(payload) == ENVELOPE, payload
    assert payload["message"] and payload["hint"] and isinstance(payload["details"], dict)
    assert "Traceback" not in json.dumps(body)
    return payload


def not_registered(session_id: str) -> dict[str, Any]:
    """The one answer of the HTTP transport to an MCP session the caller may not use: also what an
    id that was never issued gets, with nothing in it about the user who owns the session."""
    return {
        "error_code": NOT_FOUND,
        "message": f"mcp session {session_id!r} is not registered",
        "details": {"session_id": session_id},
    }


def assert_not_registered(response: httpx.Response, session_id: str) -> None:
    assert response.status_code == 404, response.text
    assert response.json() == not_registered(session_id)


# ---------------------------------------------------------------------------
# What the tools are asked about: a scenario with packets, and a venue with a Live Site
# ---------------------------------------------------------------------------


def tiny_scenario(scenario_id: str, *, variant: bool = False) -> dict[str, Any]:
    """The smallest scenario with packets to play back, exactly as an agent writes it: two nodes,
    one link and one flow of a hundred packets a second for 0.8 s, which is eight windows of
    100 ms. ``variant`` sets the receiver ten times farther away and lowers the sender's power: a
    second scenario, to set beside the first in a comparison."""
    interface: dict[str, Any] = {
        "interface_id": "rf0",
        "band_center_hz": 2.4e9,
        "bandwidth_hz": 20e6,
        "tx_power_dbm": 10.0 if variant else 20.0,
        "antenna": {"type": "ant.isotropic.v1", "version": "1.0.0", "params": {}},
        "protocol_stack": {
            "type": "mac.tdma.v1",
            "version": "1.0.0",
            "params": {"frame_duration_s": 0.01, "slots_per_frame": 10, "tx_slots": [0]},
        },
    }
    node: dict[str, Any] = {
        "profile_id": "node",
        "role": "terminal",
        "mobility": {"type": "mob.static.v1", "version": "1.0.0", "params": {}},
        "interfaces": [interface],
    }
    return {
        "scenario_id": scenario_id,
        "duration_s": 0.8,
        "environment": {"propagation": {"type": "prop.free_space.v1", "version": "1.0.0"}},
        "node_profiles": {"node": node},
        "nodes": {
            "a": {"node_id": "a", "profile_id": "node", "position_m": [0.0, 0.0, 1.5]},
            "b": {
                "node_id": "b",
                "profile_id": "node",
                "position_m": [400.0 if variant else 40.0, 0.0, 1.5],
            },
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
                "stop_s": 0.8,
                "packet_size_bytes": 64,
                "mcs": 0,
            }
        },
        "base_seed": 7,
    }


def live_site_venue(tag: str) -> dict[str, Any]:
    """A venue of 200 m by 100 m whose ``Live Site`` locks its station ``bs-1`` and its wall."""
    return {
        "venue_id": f"{tag}-venue",
        "version": "1.0.0",
        "name": "A venue with a Live Site",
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
                "site_locked": True,
                "editable": False,
            }
        ],
        "site_boundary": {
            "has_live_site": True,
            "locked_node_ids": ["bs-1"],
            "locked_obstacle_ids": ["wall"],
            "boundary_statement": "the site is read only",
            "factory_default_snapshot_sha256": None,
        },
    }


def station_scenario() -> dict[str, Any]:
    """A station ``bs-1`` and a terminal ``ue-1`` in that venue, the terminal sending to the
    station for one second, on the primitives the reference engine ships."""
    interface: dict[str, Any] = {
        "interface_id": "rf0",
        "band_center_hz": 2.4e9,
        "bandwidth_hz": 20e6,
        "antenna": {"type": "ant.isotropic.v1", "version": "1.0.0", "params": {}},
        "protocol_stack": {"type": "mac.tdma.v1", "version": "1.0.0", "params": {}},
        "channel_mode": "physical_model",
    }
    mobility: dict[str, Any] = {"mobility": {"type": "mob.static.v1", "version": "1.0.0"}}
    return {
        "scenario_id": "station-and-terminal",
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
                **mobility,
            },
            "phone": {
                "profile_id": "phone",
                "role": "terminal",
                "interfaces": [{**interface, "tx_power_dbm": 20.0}],
                **mobility,
            },
        },
        "nodes": {
            "bs-1": {"node_id": "bs-1", "profile_id": "station", "position_m": [40.0, 50.0, 8.0]},
            "ue-1": {"node_id": "ue-1", "profile_id": "phone", "position_m": [60.0, 50.0, 1.5]},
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
    venue: dict[str, Any], scenario: dict[str, Any], bundle_id: str, *, sha256: str
) -> dict[str, Any]:
    """A scene that runs ``scenario`` in one version of ``venue``."""
    return {
        "bundle_id": bundle_id,
        "name": "A station and a terminal",
        "venue": {"venue_id": venue["venue_id"], "version": venue["version"], "sha256": sha256},
        "scenario": scenario,
    }


def locking(venue: dict[str, Any], scenario: dict[str, Any]) -> dict[str, Any]:
    """``venue`` with the digest of its ``Live Site`` as ``scenario`` has it: a venue that locks a
    station must name that factory default, or no scene at all is taken for it."""
    scene = TwinSceneBundle.model_validate(
        scene_in(venue, scenario, "factory-default", sha256="0" * 64)
    )
    digest = sha256_canonical(live_site_state(TwinVenue.model_validate(venue), scene))
    return {
        **venue,
        "site_boundary": {**venue["site_boundary"], "factory_default_snapshot_sha256": digest},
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
# One real gateway, three accounts made by it, and how HTTP is reached
# ---------------------------------------------------------------------------


class Account(NamedTuple):
    """One account as a transport meets it: the gateway's record and an access token of its own."""

    user: UserRecord
    token: str


class Rig(NamedTuple):
    """A gateway over a real store, served by its own application, and three accounts of it."""

    client: TestClient
    service: GatewayService
    owner: Account
    attacker: Account
    admin: Account


def accounts_of(service: GatewayService) -> tuple[Account, Account, Account]:
    """The administrator the store is opened with and two ordinary users, each with a token: the
    administrator first, then the users the tests name ``owner`` and ``attacker``."""
    admin = service.bootstrap_administrator("admin", PASSPHRASE)
    opened = [Account(admin, service.create_access_token(admin, admin.user_id, "m2 tests")[1])]
    for username in ("alice", "bob"):
        user = service.create_user(admin, username, PASSPHRASE, is_admin=False)
        opened.append(
            Account(user, service.create_access_token(admin, user.user_id, "m2 tests")[1])
        )
    administrator, owner, attacker = opened
    return administrator, owner, attacker


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Rig]:
    """The gateway application itself — every route of it, the MCP transport at its root and a
    Web Console build mounted beside it — over a real store in a temporary directory, with one
    connection kept to it, as a client of one gateway keeps one."""
    work = tmp_path_factory.mktemp("mcp-integration")
    built = work / "console"
    built.mkdir()
    (built / "index.html").write_text(
        "<!doctype html><title>wsim</title><p>the console's front door</p>", encoding="utf-8"
    )
    with SqliteArtifactStore(work / "store") as store:
        service = GatewayService(store)
        try:
            admin, owner, attacker = accounts_of(service)
            application = create_gateway_app(service=service, console_dir=built)
            with TestClient(application) as client:
                yield Rig(client, service, owner, attacker, admin)
        finally:
            service.close()


def bearer(who: Account) -> dict[str, str]:
    """The headers of a request identifying itself by ``who``'s access token."""
    return {"Authorization": f"Bearer {who.token}"}


def with_session(headers: dict[str, str], session_id: str) -> dict[str, str]:
    return {**headers, SESSION_HEADER: session_id}


def open_session(client: TestClient, headers: dict[str, str]) -> str:
    """The id of the session ``POST /mcp`` opens for the caller of ``headers``."""
    begun = client.post("/mcp", json=initialize(), headers=headers)
    assert begun.status_code == 200, begun.text
    assert begun.headers["content-type"] == "application/json"
    session_id: str = begun.headers[SESSION_HEADER]
    assert session_id and session_id.isascii() and " " not in session_id
    return session_id


def rpc(client: TestClient, headers: dict[str, str], sent: dict[str, Any]) -> dict[str, Any]:
    """The answer to one request of ``POST /mcp``: a 200 of ``application/json`` carrying one
    JSON-RPC response, whose id is the request's and which is not a protocol error."""
    response = client.post("/mcp", json=sent, headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/json"
    body: dict[str, Any] = response.json()
    assert body.get("id") == sent["id"] and "error" not in body, body
    return body


def call(
    client: TestClient,
    headers: dict[str, str],
    name: str,
    arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The payload of a call of ``name`` over HTTP that is not a failure."""
    return payload_of(rpc(client, headers, calling(name, arguments)))


def refused(
    client: TestClient,
    headers: dict[str, str],
    name: str,
    arguments: dict[str, Any],
    code: str,
    status: int,
) -> dict[str, Any]:
    """The envelope of a call of ``name`` over HTTP that failed with ``code``, at the status its
    code stands for. The call itself is answered with a 200: a failed call is a result and not a
    transport error, and its own status travels inside the envelope."""
    envelope = refusal_of(rpc(client, headers, calling(name, arguments)))
    assert envelope["error_code"] == code and envelope["http_status"] == status, envelope
    return envelope


def meddlings(client: TestClient, headers: dict[str, str], session_id: str) -> list[httpx.Response]:
    """``POST``, ``GET`` and ``DELETE /mcp`` as one caller sends them, naming a session that is
    not theirs."""
    foreign = with_session(headers, session_id)
    return [
        client.post("/mcp", json=message("tools/list", req_id=1), headers=foreign),
        client.get("/mcp", headers=foreign),
        client.delete("/mcp", headers=foreign),
    ]


def _bearer_of(request: Request) -> str | None:
    """The access token a request carries as a Bearer, or ``None``."""
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    return value if scheme.lower() == "bearer" and value else None


@contextmanager
def on_a_tight_budget(rig: Rig, budget: int) -> Iterator[TestClient]:
    """The real HTTP transport of the same gateway, mounted on an application of its own with a
    context budget of ``budget`` bytes. Its sessions are its own, and its callers need none."""
    application = FastAPI()
    application.add_exception_handler(WsimError, wsim_error_handler)
    application.include_router(
        mcp_router(
            rig.service,
            resolve_user=lambda request: rig.service.authenticate(
                session_id=request.cookies.get(SESSION_COOKIE), token=_bearer_of(request)
            ),
            bearer_token=_bearer_of,
            max_response_bytes=budget,
        )
    )
    with TestClient(application) as client:
        yield client


# ---------------------------------------------------------------------------
# The stdio transport: the real command as a child process
# ---------------------------------------------------------------------------


def console_script() -> str:
    """The installed ``wsim`` entry point of this environment."""
    script = Path(sys.executable).with_name("wsim")
    assert script.is_file(), script
    return str(script)


class StdioServer:
    """The stdio transport as an MCP client has it: the real ``wsim mcp serve`` command as a child
    process, whose stdin stays open across turns.

    Every read of the server's stdout waits for a bounded time: one that finds no answer fails
    the test instead of leaving it waiting.
    """

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self._process = process
        self._unread = b""
        #: The id of the next request that is not a tool call; the first was ``initialize``'s.
        self.ids = count(2)
        #: Every request the server answered, and every line it wrote while doing so.
        self.requests: list[dict[str, Any]] = []
        self.lines: list[str] = []

    def send(self, sent: dict[str, Any]) -> None:
        """Write one message as a line, and keep the connection open."""
        stdin = self._process.stdin
        assert stdin is not None
        stdin.write(text_of(sent).encode("utf-8") + b"\n")
        stdin.flush()

    def ask(self, sent: dict[str, Any], *, seconds: float = ANSWER_TIMEOUT_S) -> dict[str, Any]:
        """Send ``sent`` and return its answer: the next line of the server's stdout, which must
        be one JSON-RPC response carrying the id of ``sent``."""
        self.send(sent)
        self.requests.append(sent)
        line = self._line_within(seconds)
        self.lines.append(line)
        response: Any = json.loads(line)
        assert isinstance(response, dict) and response.get("jsonrpc") == "2.0", line[:300]
        assert response.get("id") == sent["id"], (
            f"the answer to {sent['method']} was not the next line of stdout: {line[:300]}"
        )
        assert "error" not in response, response
        return response

    def tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """The payload of a call of ``name`` over stdio that is not a failure."""
        asked = calling(name, arguments, req_id=next(self.ids))
        return payload_of(self.ask(asked))

    def end(self) -> int:
        """Close the connection, as a client does when it is done, and return how the server
        exited; nothing more may be left on its stdout."""
        stdin = self._process.stdin
        assert stdin is not None
        stdin.close()
        code = self._process.wait(timeout=CHILD_TIMEOUT_S)
        leftover = self._unread + self._drain()
        assert leftover == b"", (
            f"the server wrote to its stdout after its last answer: {leftover!r}"
        )
        return code

    def _line_within(self, seconds: float) -> str:
        """The next line of the server's stdout without its newline, within ``seconds``."""
        gathered = self._read_within(seconds, to_the_end=False)
        line, newline, self._unread = gathered.partition(b"\n")
        assert newline, f"the server closed its stdout inside a line: {gathered!r}"
        return line.decode("utf-8")

    def _drain(self) -> bytes:
        """Whatever the server left on its stdout, read to the end of the pipe within a bounded
        time."""
        return self._read_within(CHILD_TIMEOUT_S, to_the_end=True)

    def _read_within(self, seconds: float, *, to_the_end: bool) -> bytes:
        """What is read of the server's stdout within ``seconds`` in all: with ``to_the_end``,
        everything up to the end of the pipe; else the first line together with whatever was
        read past its newline."""
        source = self._process.stdout
        assert source is not None
        deadline = time.monotonic() + seconds
        gathered = self._unread
        self._unread = b""
        with selectors.DefaultSelector() as readable:
            readable.register(source, selectors.EVENT_READ)
            while to_the_end or b"\n" not in gathered:
                left = deadline - time.monotonic()
                what = "the end of its stdout" if to_the_end else "a complete line to its stdout"
                assert left > 0 and readable.select(timeout=left), (
                    f"the server did not write {what} within {seconds:g} s;"
                    f" its last output began {gathered[-200:]!r}"
                )
                chunk = os.read(source.fileno(), 65536)
                if not chunk:
                    assert to_the_end, (
                        f"the server closed its stdout before it answered; it wrote {gathered!r}"
                    )
                    return gathered
                gathered += chunk
        return gathered


@contextmanager
def stdio_server(root: Path, token: str, diagnostics: Path) -> Iterator[StdioServer]:
    """The real ``wsim mcp serve --transport stdio`` command over the store at ``root``, run as the
    ``User`` the access token ``token`` names and writing its stderr to ``diagnostics``.

    A server still running when the block ends — one a failed test left mid-conversation — is
    killed before the block returns, and never outlives the test.
    """
    with diagnostics.open("wb") as errors:
        process = subprocess.Popen[bytes](
            [
                console_script(),
                "mcp",
                "serve",
                "--transport",
                "stdio",
                "--store-root",
                str(root),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=errors,
            bufsize=0,
            env={**os.environ, TOKEN_ENV: token},
        )
        try:
            yield StdioServer(process)
        finally:
            for stream in (process.stdin, process.stdout):
                if stream is not None:
                    stream.close()
            if process.poll() is None:  # closed pipes end a healthy server at once
                try:
                    process.wait(timeout=GRACE_S)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=GRACE_S)


def store_with_an_owner(root: Path) -> Account:
    """Open the store at ``root`` as an operator does — the first Administrator and two ordinary
    accounts, each with an access token — and close it again, so that the command which serves it
    next is the only one over it. Returns the account the tests name ``owner``."""
    with SqliteArtifactStore(root) as store:
        service = GatewayService(store)
        try:
            admin, owner, _ = accounts_of(service)
            assert admin.user.is_admin and not owner.user.is_admin
            return owner
        finally:
            service.close()


def settled(wait: Callable[[str], dict[str, Any]], job_id: str) -> dict[str, Any]:
    """The job ``job_id`` once ``wait`` has seen it end, after at most :data:`WAITS` waits."""
    for _ in range(WAITS):
        waited = wait(job_id)
        assert set(waited) == {"job", "timed_out"}
        if waited["timed_out"] is False:
            job: dict[str, Any] = waited["job"]
            return job
    raise AssertionError(f"job {job_id} did not end while {WAITS} waits lasted")


@pytest.mark.skipif(
    sys.platform == "win32", reason="waits on a pipe with select, which Windows does not offer"
)
def test_over_stdio_one_open_connection_carries_discovery_two_runs_and_their_playback(
    tmp_path: Path,
) -> None:
    """What an MCP client does over one connection that stays open: discover what the host offers,
    check a scenario, run it and a variant of it, read the runs back, set them side by side and
    link to one of them — and close the connection when it is done."""
    owner = store_with_an_owner(tmp_path / "store")
    tag = f"m2-int-{next(SEQUENCE)}"
    stderr = tmp_path / "stderr.log"

    with stdio_server(tmp_path / "store", owner.token, stderr) as server:
        begun = server.ask(initialize(1), seconds=CHILD_TIMEOUT_S)
        assert begun["result"] == {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}, "prompts": {"listChanged": False}},
            "serverInfo": {"name": "wireless-sim-platform", "version": "0.1.0"},
        }

        # A notification is never answered: the next line on stdout is the answer to the request
        # sent after it, as the ids of every line and of every request say at the end of the test.
        server.send(message("notifications/initialized"))
        tools = server.ask(message("tools/list", req_id=next(server.ids)))["result"]["tools"]
        assert len(tools) == len(ALL_TOOLS) == 45
        assert [tool["name"] for tool in tools] == list(ALL_TOOLS)
        assert all(
            tool["description"] and tool["inputSchema"]["type"] == "object" for tool in tools
        )

        prompts = server.ask(message("prompts/list", req_id=next(server.ids)))["result"]["prompts"]
        assert len(prompts) == 4 and [prompt["name"] for prompt in prompts] == list(PROMPTS)

        asked = {"name": "discover-and-plan", "arguments": {"goal": "keep the link of two nodes"}}
        prompt = server.ask(message("prompts/get", req_id=next(server.ids), params=asked))["result"]
        assert prompt["description"] and "truncated" not in prompt
        assert prompt["messages"]
        for item in prompt["messages"]:
            assert set(item) == {"role", "content"} and item["role"] == "user"
            assert item["content"]["type"] == "text" and item["content"]["text"].strip()
        assert "validate_scene" in prompt["messages"][0]["content"]["text"]

        capabilities = server.tool("host_capabilities")
        assert {"host_status", "engine_backends", "tracers", "presets", "compute_backend"} <= set(
            capabilities
        )
        assert capabilities["engine_backends"] and capabilities["compute_backend"]["name"]

        primitives = server.tool("list_primitives")
        assert primitives["count"] == len(primitives["primitives"]) > 0
        assert all(
            {"primitive_id", "category", "version", "properties"} <= set(primitive)
            for primitive in primitives["primitives"]
        )

        venues = server.tool("list_venues")["venues"]
        assert {"lab-studio", "campus-small"} <= {venue["venue_id"] for venue in venues}
        assert all({"venue_id", "version", "name", "kind"} <= set(venue) for venue in venues)

        constellations = server.tool("list_constellations")["constellations"]
        assert constellations and all(summary["ref"] for summary in constellations)

        plugins = server.tool("list_plugins")
        assert plugins["plugins"] and all(
            {"plugin_id", "kind"} <= set(plugin) for plugin in plugins["plugins"]
        )
        assert isinstance(plugins["algorithms"], list)

        # Discover, then plan: the scenario compiles before anything is submitted.
        scenario = tiny_scenario(f"{tag}-baseline")
        checked = server.tool("validate_scene", {"scenario": scenario})
        assert checked["valid"] is True and checked["error"] is None and checked["build_plan"]

        scenarios = (scenario, tiny_scenario(f"{tag}-variant", variant=True))
        jobs = [
            server.tool(
                "submit_simulation", {"scenario": submitted, "idempotency_key": f"{tag}-{at}"}
            )
            for at, submitted in enumerate(scenarios)
        ]
        for job in jobs:
            assert job["job_kind"] == "single_run" and job["error_code"] is None
            assert job["status"] in ("pending", "running", "succeeded")
            # Every call is made as the User the token names, and as nobody else.
            assert job["submitted_by_user_id"] == owner.user.user_id
        assert len({job["job_id"] for job in jobs}) == 2

        def wait(job_id: str) -> dict[str, Any]:
            return server.tool("wait_for_job", {"job_id": job_id, "timeout_s": 60.0})

        baseline, variant = (settled(wait, job["job_id"]) for job in jobs)
        assert baseline["status"] == variant["status"] == "succeeded"
        run_id, other_run = baseline["target_ref_id"], variant["target_ref_id"]
        assert run_id.startswith("run-") and run_id != other_run

        meta = server.tool("playback_query", {"run_id": run_id})
        assert meta["run_id"] == run_id and meta["scenario_id"] == scenario["scenario_id"]
        assert meta["window_ms"] == 100 and meta["frame_count"] == 8
        assert {node["node_id"] for node in meta["nodes"]} == {"a", "b"}

        page = server.tool("playback_query", {"run_id": run_id, "mode": "frames", "limit": 5})
        assert page["total_frames"] == 8
        assert [frame["window_index"] for frame in page["frames"]] == [0, 1, 2, 3, 4]
        assert page["next_from_idx"] == 5
        rest = server.tool(
            "playback_query", {"run_id": run_id, "mode": "frames", "from_idx": 5, "limit": 5}
        )
        assert [frame["window_index"] for frame in rest["frames"]] == [5, 6, 7]
        assert "next_from_idx" in rest and rest["next_from_idx"] is None

        detail = server.tool(
            "playback_query", {"run_id": run_id, "mode": "detail", "window_idx": 0, "node_id": "a"}
        )
        assert detail["window_idx"] == 0 and detail["node_id"] == "a"
        assert detail["packets"]
        assert {packet["src_node_id"] for packet in detail["packets"]} == {"a"}

        compared = server.tool(
            "compare_runs", {"run_ids": [run_id, other_run], "baseline_run_id": run_id}
        )
        assert compared["baseline_run_id"] == run_id
        assert [run["run_id"] for run in compared["runs"]] == [run_id, other_run]
        assert compared["comparable"] is True
        assert set(compared["deltas"]) == {other_run}

        link = server.tool(
            "open_in_viewport", {"kind": "run", "target_id": run_id, "window_idx": 2}
        )
        assert link == {
            "kind": "run",
            "target_id": run_id,
            "url_path": f"/twin/playback?run_id={run_id}&window_idx=2",
            "params": {"run_id": run_id, "window_idx": 2},
        }

        # The client closes the connection: the server, having answered everything, ends cleanly.
        assert server.end() == 0
        assert [json.loads(line)["id"] for line in server.lines] == [
            sent["id"] for sent in server.requests
        ]

    diagnostics = stderr.read_text(encoding="utf-8")
    assert "Traceback" not in diagnostics and '{"jsonrpc"' not in diagnostics


# ---------------------------------------------------------------------------
# HTTP: what the owner made, through ``POST /mcp``
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Site:
    """What the owner stored over HTTP: a venue with a ``Live Site``, and a scene in it."""

    venue: dict[str, Any]
    venue_stored: dict[str, Any]
    scene_stored: dict[str, Any]

    @property
    def venue_id(self) -> str:
        return str(self.venue["venue_id"])

    @property
    def scene_id(self) -> str:
        return str(self.scene_stored["bundle"]["bundle_id"])


def stored_site(rig: Rig, tag: str) -> Site:
    """The owner stores a venue with a ``Live Site`` and a scene in it through ``POST /mcp``, in a
    session of their own: ``save_venue`` and ``save_scene`` as an agent sends them."""
    owner = bearer(rig.owner)
    headers = with_session(owner, open_session(rig.client, owner))
    scenario = station_scenario()
    venue = locking(live_site_venue(tag), scenario)
    venue_stored = call(rig.client, headers, "save_venue", {"venue": venue})
    scene = scene_in(venue, scenario, f"{venue['venue_id']}-scene", sha256=venue_stored["sha256"])
    scene_stored = call(rig.client, headers, "save_scene", {"bundle": scene})
    return Site(venue, venue_stored, scene_stored)


@dataclass(frozen=True)
class Run:
    """A run of the owner's that succeeded, made through ``POST /mcp``."""

    job_id: str
    run_id: str


def owners_run(rig: Rig, tag: str) -> Run:
    """The owner submits a scenario through ``POST /mcp`` and follows it with ``wait_for_job``
    until it has ended: a run of theirs that succeeded."""
    headers = bearer(rig.owner)
    scenario = tiny_scenario(f"{tag}-run")
    job = call(
        rig.client,
        headers,
        "submit_simulation",
        {"scenario": scenario, "idempotency_key": scenario["scenario_id"]},
    )
    assert job["submitted_by_user_id"] == rig.owner.user.user_id
    assert job["status"] in ("pending", "running", "succeeded")

    def wait(job_id: str) -> dict[str, Any]:
        return call(rig.client, headers, "wait_for_job", {"job_id": job_id, "timeout_s": 60.0})

    ended = settled(wait, job["job_id"])
    assert ended["status"] == "succeeded", ended
    return Run(job["job_id"], str(ended["target_ref_id"]))


def test_over_http_the_owner_stores_a_live_site_scene_and_is_stopped_at_its_boundary(
    rig: Rig,
) -> None:
    """The owner takes a scene with a ``Live Site`` from its venue to the refusals at the site's
    boundary through one session; a coverage field too large for a budget is cut back cleanly,
    and never dropped."""
    owner = bearer(rig.owner)
    headers = with_session(owner, open_session(rig.client, owner))

    tools = rpc(rig.client, headers, message("tools/list", req_id=1))["result"]["tools"]
    assert [tool["name"] for tool in tools] == list(ALL_TOOLS)
    # No stream is opened for anybody: the path serves ``POST`` and ``DELETE`` alone.
    asked = rig.client.get("/mcp", headers=headers)
    assert asked.status_code == 405 and asked.content == b""
    assert asked.headers["allow"] == "POST, DELETE"

    # Stored for the owner alone, and read back by the owner.
    site = stored_site(rig, f"m2-int-{next(SEQUENCE)}")
    assert site.venue_stored["owner_user_id"] == rig.owner.user.user_id
    assert site.venue_stored["venue"]["site_boundary"]["locked_node_ids"] == ["bs-1"]
    assert site.scene_stored["owner_user_id"] == rig.owner.user.user_id
    assert site.scene_stored["bundle"]["venue"]["sha256"] == site.venue_stored["sha256"]
    listed = call(rig.client, headers, "list_scenes", {"venue_id": site.venue_id})
    assert [bundle["bundle_id"] for bundle in listed["bundles"]] == [site.scene_id]
    read = call(
        rig.client,
        headers,
        "inspect_scene",
        {"bundle_id": site.scene_id, "venue_id": site.venue_id, "version": "1.0.0"},
    )
    assert read == {"scene": site.scene_stored, "venue": site.venue_stored}

    # A coverage field the default budget holds whole...
    grid = {"bounds_m": [0.0, 200.0, 0.0, 100.0], "step_m": 5.0}
    coverage = {"venue_id": site.venue_id, "bundle_id": site.scene_id}
    whole = call(rig.client, headers, "compute_coverage", {**coverage, "grid": grid})
    assert "truncated" not in whole
    assert whole["venue_id"] == site.venue_id and whole["venue_version"] == "1.0.0"
    assert whole["source"] == "builtin_ray_caster" and whole["metric"] == "rsrp_dbm"
    assert len(whole["values"]) == 21 and all(len(row) == 41 for row in whole["values"])
    assert all(math.isfinite(value) for row in whole["values"] for value in row)

    # ...which a smaller budget cuts to the first rows that fit it, saying what it left out.
    assert bytes_of(whole) > TIGHT_BUDGET
    with on_a_tight_budget(rig, TIGHT_BUDGET) as tight:
        cut = call(tight, owner, "compute_coverage", {**coverage, "grid": grid})
    assert cut["truncated"] is True and 0 < len(cut["values"]) < len(whole["values"])
    assert cut["values"] == whole["values"][: len(cut["values"])]
    assert cut["omitted_items"] == len(whole["values"]) - len(cut["values"])
    assert cut["total_bytes"] == bytes_of(whole)
    assert set(cut) == set(whole) | CUT
    assert {name: cut[name] for name in whole if name != "values"} == {
        name: whole[name] for name in whole if name != "values"
    }
    assert bytes_of(cut) <= TIGHT_BUDGET and cut["hint"]

    # ...and which a finer grid makes too large even for the default budget: cut the same way.
    oversized = call(
        rig.client, headers, "compute_coverage", {**coverage, "grid": {**grid, "step_m": 1.5}}
    )
    assert oversized["truncated"] is True
    assert 0 < len(oversized["values"]) < 67
    assert len(oversized["values"]) + oversized["omitted_items"] == 67
    assert all(len(row) == 134 for row in oversized["values"])
    assert oversized["total_bytes"] > DEFAULT_MAX_RESPONSE_BYTES
    assert bytes_of(oversized) <= DEFAULT_MAX_RESPONSE_BYTES
    assert oversized["source"] == whole["source"] and oversized["grid"]["step_m"] == 1.5

    # A Twin session is opened through the gateway's own route: no tool of M2 opens one.
    opened = rig.client.post(
        "/api/v1/twin/sessions",
        json={
            "bundle": site.scene_stored["bundle"],
            "engine_backend": "python_ref",
            "window_ms": 100,
        },
        headers=owner,
    )
    assert opened.status_code == 201, opened.text
    twin_session: str = opened.json()["session_id"]

    # The site's station is never offered to be switched off, and naming it to switch off is
    # refused at the site's boundary: a 403, and not a 404 that would hide that it is there.
    recommended = call(
        rig.client, headers, "recommend_stations", {"request": {"session_id": twin_session}}
    )
    assert recommended["is_estimate"] is True
    assert "bs-1" in recommended["recommended"]["station_ids"]
    locked = refused(
        rig.client,
        headers,
        "recommend_stations",
        {"request": {"session_id": twin_session, "candidate_station_ids": ["bs-1"]}},
        LIVE_SITE,
        403,
    )
    assert locked["details"]["reason"] == "live_site_changed"
    assert locked["details"]["violations"] == ["bs-1"]

    edit = {
        "session_id": twin_session,
        "edit_seq": 1,
        "base_run_id": "run-not-made",
        "edit_time_s": 0.5,
        "delta_patch": [LOWER_POWER],
    }
    estimate = call(rig.client, headers, "edit_scene", {"session_id": twin_session, "edit": edit})
    assert estimate["is_estimate"] is True and estimate["session_id"] == twin_session
    assert estimate["edit_seq"] == 1
    not_taken = refused(
        rig.client,
        headers,
        "edit_scene",
        {"session_id": twin_session, "edit": {**edit, "delta_patch": [SWITCH_OFF_STATION]}},
        LIVE_SITE,
        403,
    )
    assert not_taken["details"]["reason"] == "live_site_changed"


def test_over_http_another_user_finds_none_of_the_owners_work(rig: Rig) -> None:
    """Another user, signed in with a token of their own and holding a session of their own, is
    told of the owner's session, job, run, venue and scene exactly what they are told of an id that
    was never issued: nothing."""
    site = stored_site(rig, f"m2-int-{next(SEQUENCE)}")
    run = owners_run(rig, f"m2-int-{next(SEQUENCE)}")
    attacker = bearer(rig.attacker)
    owners_session = open_session(rig.client, bearer(rig.owner))
    headers = with_session(attacker, open_session(rig.client, attacker))

    # The owner's MCP session is the owner's alone.
    for meddling in meddlings(rig.client, attacker, owners_session):
        assert_not_registered(meddling, owners_session)
        assert rig.owner.user.user_id not in meddling.text
    alive = rpc(
        rig.client, with_session(bearer(rig.owner), owners_session), message("ping", req_id=1)
    )
    assert alive["result"] == {}

    # The owner's job: refused as a job nobody submitted is, and by both tools that read a job.
    hidden = refused(rig.client, headers, "job_status", {"job_id": run.job_id}, NOT_FOUND, 404)
    unknown = refused(
        rig.client, headers, "job_status", {"job_id": "job-nobody-submitted"}, NOT_FOUND, 404
    )
    assert hidden["message"] == f"job job_id={run.job_id!r} is not registered"
    assert hidden["details"] == {"job_id": run.job_id}
    apart = [name for name in ENVELOPE if name not in ("message", "details")]
    assert {name: hidden[name] for name in apart} == {name: unknown[name] for name in apart}
    refused(
        rig.client,
        headers,
        "wait_for_job",
        {"job_id": run.job_id, "timeout_s": 30.0},
        NOT_FOUND,
        404,
    )
    shown = json.dumps(hidden)
    assert rig.owner.user.user_id not in shown and run.run_id not in shown

    # The owner's run, in each tier of its playback, and the link that opens it.
    for mode, extra in (
        ("meta", {}),
        ("frames", {"limit": 5}),
        ("detail", {"window_idx": 0, "node_id": "a"}),
    ):
        refused(
            rig.client,
            headers,
            "playback_query",
            {"run_id": run.run_id, "mode": mode, **extra},
            NOT_FOUND,
            404,
        )
    refused(
        rig.client,
        headers,
        "open_in_viewport",
        {"kind": "run", "target_id": run.run_id},
        NOT_FOUND,
        404,
    )

    # The owner's venue and scene: not found by name, and not listed either.
    for named in ({"venue_id": site.venue_id, "version": "1.0.0"}, {"bundle_id": site.scene_id}):
        hidden_scene = refused(rig.client, headers, "inspect_scene", named, NOT_FOUND, 404)
        # The refusal says that nothing was found; it does not say whose, or that it is stored.
        shown = json.dumps(hidden_scene)
        assert rig.owner.user.user_id not in shown and rig.owner.user.username not in shown
    venues = call(rig.client, headers, "list_venues", {"venue_id": site.venue_id})
    scenes = call(rig.client, headers, "list_scenes", {"venue_id": site.venue_id})
    assert venues == {"venues": []} and scenes == {"bundles": []}
    every = call(rig.client, headers, "list_venues")["venues"]
    assert site.venue_id not in {venue["venue_id"] for venue in every}


def test_over_http_an_administrator_reads_the_owners_work_but_not_their_session(rig: Rig) -> None:
    """An Administrator reads the owner's job and run through tool calls, as they do over HTTP.
    The owner's MCP session is the one thing of the owner's that is not opened to them."""
    run = owners_run(rig, f"m2-int-{next(SEQUENCE)}")
    admin = bearer(rig.admin)
    owners_session = open_session(rig.client, bearer(rig.owner))

    job = call(rig.client, admin, "job_status", {"job_id": run.job_id})
    assert job["job_id"] == run.job_id and job["status"] == "succeeded"
    assert job["submitted_by_user_id"] == rig.owner.user.user_id
    waited = call(rig.client, admin, "wait_for_job", {"job_id": run.job_id})
    assert waited["timed_out"] is False
    assert waited["job"]["target_ref_id"] == run.run_id
    meta = call(rig.client, admin, "playback_query", {"run_id": run.run_id})
    assert meta["run_id"] == run.run_id

    for meddling in meddlings(rig.client, admin, owners_session):
        assert_not_registered(meddling, owners_session)

    # The session outlived every one of them, and is still the owner's and nobody else's.
    owner = with_session(bearer(rig.owner), owners_session)
    assert rpc(rig.client, owner, message("ping", req_id=1))["result"] == {}
    # An Administrator opens a session of their own, as anybody does.
    assert open_session(rig.client, admin) != owners_session


def test_over_http_a_session_ends_at_its_owners_request_and_is_known_no_longer(rig: Rig) -> None:
    """The owner ends their session with ``DELETE /mcp``; every later request that names it is
    answered as one that names an id that was never issued, until ``initialize`` opens another."""
    owner = bearer(rig.owner)
    session_id = open_session(rig.client, owner)
    headers = with_session(owner, session_id)

    used = rig.client.post("/mcp", json=message("ping", req_id=1), headers=headers)
    assert used.status_code == 200 and used.headers[SESSION_HEADER] == session_id
    ended = rig.client.delete("/mcp", headers=headers)
    assert ended.status_code == 204 and ended.content == b""

    stale = rig.client.post("/mcp", json=message("tools/list", req_id=2), headers=headers)
    assert_not_registered(stale, session_id)
    assert_not_registered(rig.client.get("/mcp", headers=headers), session_id)
    assert_not_registered(rig.client.delete("/mcp", headers=headers), session_id)

    # A client answered 404 begins again, even while it still sends the header it had.
    again = rig.client.post("/mcp", json=initialize(3), headers=headers)
    assert again.status_code == 200, again.text
    renewed: str = again.headers[SESSION_HEADER]
    assert renewed and renewed != session_id
    fresh = rpc(rig.client, with_session(owner, renewed), message("ping", req_id=4))
    assert fresh["result"] == {}


def test_over_http_a_large_listing_fits_the_budget_and_a_failed_call_says_why(rig: Rig) -> None:
    """The largest ordinary listing fits the default context budget whole. A call that fails
    answers with its envelope, and a fault of the protocol in the words of JSON-RPC; nothing of
    the inside of the platform reaches the caller in either."""
    owner = bearer(rig.owner)
    session_id = open_session(rig.client, owner)
    headers = with_session(owner, session_id)

    # Every Engine Primitive with its full parameter schema.
    listing = call(rig.client, headers, "list_primitives", {"include_schemas": True})
    assert "truncated" not in listing
    assert listing["count"] == len(listing["primitives"]) > 0
    assert all("params_json_schema" in primitive for primitive in listing["primitives"])
    assert bytes_of(listing) <= DEFAULT_MAX_RESPONSE_BYTES

    refused(
        rig.client,
        headers,
        "calibrate_field",
        {
            "request": {
                "venue_id": "lab-studio",
                "field_id": "no-such-field",
                "asset_id": "walk-test-1",
                "asset_version": "1.1.0",
            }
        },
        NOT_FOUND,
        404,
    )

    unknown_tool = rig.client.post("/mcp", json=calling("no_such_tool"), headers=headers)
    assert unknown_tool.status_code == 200, unknown_tool.text
    assert unknown_tool.json()["error"]["code"] == JSONRPC_INVALID_PARAMS
    unknown_method = rig.client.post(
        "/mcp", json=message("no/such/method", req_id=7), headers=headers
    )
    assert unknown_method.status_code == 200, unknown_method.text
    assert unknown_method.json()["error"]["code"] == JSONRPC_METHOD_NOT_FOUND
    unparsable = rig.client.post("/mcp", content=b"{", headers=headers)
    assert unparsable.status_code == 400, unparsable.text
    assert unparsable.json()["error"]["code"] == JSONRPC_PARSE_ERROR

    # A notification is taken in, and nothing is said back: an empty 202, in the same session.
    accepted = rig.client.post("/mcp", json=message("notifications/initialized"), headers=headers)
    assert accepted.status_code == 202 and accepted.content == b""
    assert accepted.headers[SESSION_HEADER] == session_id

    # No stream reports to the platform for this user yet, and the tool says so.
    assert call(rig.client, headers, "realtime_status") == {"count": 0, "streams": []}


def test_over_http_an_experiment_runs_as_one_job_that_ends_in_two_runs(rig: Rig) -> None:
    """An experiment is admitted as one job, answered at once, and ends with one run for each of
    its seeds."""
    owner = bearer(rig.owner)
    experiment_id = f"m2-int-{next(SEQUENCE)}-experiment"
    experiment = {
        "experiment_id": experiment_id,
        "scenario": tiny_scenario(f"{experiment_id}-scenario"),
        "seed_list": [7, 8],
    }
    job = call(rig.client, owner, "submit_experiment", {"experiment": experiment})
    assert job["job_kind"] == "experiment" and job["error_code"] is None
    assert job["submitted_by_user_id"] == rig.owner.user.user_id

    def wait(job_id: str) -> dict[str, Any]:
        return call(rig.client, owner, "wait_for_job", {"job_id": job_id, "timeout_s": 60.0})

    ended = settled(wait, job["job_id"])
    assert ended["status"] == "succeeded", ended
    assert ended["target_ref_id"] == experiment_id
    assert ended["result"]["run_count"] == 2
