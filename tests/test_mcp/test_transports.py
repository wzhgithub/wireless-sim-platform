"""The transports of the MCP server (M2-T05) — stdio and Streamable HTTP — at the seams a client
reaches.

Nothing of the platform is doubled. Every call goes through the real ``McpServer.handle_message``
to a real ``GatewayService`` over a real store, with three accounts the gateway itself made:
``owner``, ``attacker`` and ``admin``, each with an access token and a console session. The HTTP
routes are asked of the real ``create_gateway_app``, with the Web Console mounted beside them.

The matrix: the server a transport builds; who may call over stdio, and what its framing answers
to; the ``wsim mcp serve`` command in this process and as a real child process; who may call over
HTTP and what the console's cookie needs; the life of an HTTP session and who may use it; what
each transport refuses and how; two routers that share nothing; and the session store under
concurrent use.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import selectors
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any, NamedTuple

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from jsonschema.validators import validator_for
from typer.testing import CliRunner

import wsim.cli.mcp
from wsim.cli.main import app as wsim_app
from wsim.contracts import UnauthenticatedError, WsimError
from wsim.gateway import TOKEN_ENV, GatewayService, create_gateway_app
from wsim.gateway.app import wsim_error_handler
from wsim.gateway.route_identity import CSRF_HEADER, SESSION_COOKIE
from wsim.mcp import (
    DEFAULT_MAX_RESPONSE_BYTES,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    MIN_RESPONSE_BUDGET_BYTES,
    McpContext,
    McpServer,
    ToolSpec,
    strict_json_text,
)
from wsim.mcp.transport_http import MAX_MCP_REQUEST_BYTES, SESSION_HEADER, mcp_router
from wsim.mcp.transport_stdio import (
    MAX_STDIO_LINE_BYTES,
    authenticate_stdio_token,
    build_mcp_server,
    serve_stdio,
)
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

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
#: The five real-scene tools (M3-T06), by name.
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

#: How every account of these tests signs in.
PASSWORD = "the-passphrase-of-every-test-account"

#: How long a test waits for a child process of this environment, which imports the platform.
CHILD_TIMEOUT_S = 300.0

#: How long a test waits for one answer from a server that is already serving — a server that
#: waits for more input instead fails the test after this, rather than leaving it hanging.
ANSWER_TIMEOUT_S = 120.0


# ---------------------------------------------------------------------------
# Messages, and the shape of what comes back
# ---------------------------------------------------------------------------


def initialize(req_id: int | str = 1, version: str | None = PROTOCOL_VERSION) -> dict[str, Any]:
    """An ``initialize`` request, asking for ``version`` — or for none, when it is ``None``."""
    params: dict[str, Any] = {"capabilities": {}, "clientInfo": {"name": "tests", "version": "0"}}
    if version is not None:
        params["protocolVersion"] = version
    return {"jsonrpc": "2.0", "id": req_id, "method": "initialize", "params": params}


def message(
    method: str, *, req_id: int | str | None = None, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """One JSON-RPC 2.0 message: a request carrying ``req_id``, or a notification without one."""
    sent: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        sent["id"] = req_id
    if params is not None:
        sent["params"] = params
    return sent


def calling(
    name: str, arguments: dict[str, Any] | None = None, *, req_id: int | str = 1
) -> dict[str, Any]:
    """A ``tools/call`` request for the tool ``name``."""
    return message("tools/call", req_id=req_id, params={"name": name, "arguments": arguments or {}})


def text_of(sent: dict[str, Any]) -> str:
    return json.dumps(sent, separators=(",", ":"), ensure_ascii=False)


#: What an MCP client writes to a server it has just started, up to its first calls.
CLIENT_INPUT = "".join(
    text_of(sent) + "\n"
    for sent in (
        initialize(1),
        message("notifications/initialized"),
        message("tools/list", req_id=2),
        message("prompts/list", req_id=3),
        message("ping", req_id=4),
    )
)


def frames_of(written: str) -> list[dict[str, Any]]:
    """Every response in what a stdio server wrote: one strict JSON message per line, each line
    closed by a newline and by nothing else."""
    lines = written.split("\n")
    assert lines and lines[-1] == "", written
    responses = []
    for line in lines[:-1]:
        assert line and "\r" not in line, written
        response = json.loads(line)
        assert isinstance(response, dict) and response["jsonrpc"] == "2.0", written
        responses.append(response)
    return responses


def codes_of(responses: list[dict[str, Any]]) -> list[int | None]:
    """The JSON-RPC error code of each response, ``None`` for one that carries a result."""
    return [
        None if "error" not in response else response["error"]["code"] for response in responses
    ]


def not_registered(session_id: str) -> dict[str, Any]:
    """The one answer to an MCP session the caller may not use: also what an id that was never
    issued gets, with nothing in it about the user who owns the session."""
    return {
        "error_code": "RESOURCE_NOT_FOUND",
        "message": f"mcp session {session_id!r} is not registered",
        "details": {"session_id": session_id},
    }


# ---------------------------------------------------------------------------
# One real gateway, three accounts made by it, and how each transport is reached
# ---------------------------------------------------------------------------


class Account(NamedTuple):
    """One account as a transport meets it: the gateway's record, an access token of its own,
    and a console session."""

    user: UserRecord
    token: str
    session_id: str


class Gateway(NamedTuple):
    """A gateway over a real store: its administrator and two ordinary users as a client reaches
    them, and one more ordinary user, for a test that switches an account off and on again."""

    service: GatewayService
    admin: Account
    owner: Account
    attacker: Account
    bystander: UserRecord


def administrator_token(root: Path) -> str:
    """Open the store at ``root`` as an operator does — the first administrator and one access
    token for them — and return the token, for a command run on that store afterwards."""
    with SqliteArtifactStore(root) as store:
        service = GatewayService(store)
        try:
            admin = service.bootstrap_administrator("admin", PASSWORD)
            _, token = service.create_access_token(admin, admin.user_id, "tests")
            return token
        finally:
            service.close()


@pytest.fixture(scope="module")
def gateway(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Gateway]:
    """A gateway over a real store in a temporary directory. Its first account is the
    administrator the store is opened with and the next two are created through the gateway; each
    of the three is given an access token and signed in, as a client reaches it. A fourth ordinary
    user is created for a test that switches an account off and on again."""
    with SqliteArtifactStore(tmp_path_factory.mktemp("mcp-transports") / "store") as store:
        service = GatewayService(store)
        try:
            admin = service.bootstrap_administrator("admin", PASSWORD)
            created = (
                admin,
                service.create_user(admin, "alice", PASSWORD, is_admin=False),
                service.create_user(admin, "bob", PASSWORD, is_admin=False),
            )
            accounts = [
                Account(
                    user,
                    service.create_access_token(admin, user.user_id, "tests")[1],
                    service.sign_in(user.username, PASSWORD).session_id,
                )
                for user in created
            ]
            yield Gateway(
                service,
                accounts[0],
                accounts[1],
                accounts[2],
                service.create_user(admin, "carol", PASSWORD, is_admin=False),
            )
        finally:
            service.close()


def bearer(account: Account) -> dict[str, str]:
    """The headers of a request identifying itself by ``account``'s access token."""
    return {"Authorization": f"Bearer {account.token}"}


def console(account: Account, *, csrf: bool = True) -> dict[str, str]:
    """The headers of a request the Web Console's own page makes as ``account``: with the
    console's ``X-CSRF-Token`` header, or without it when ``csrf`` is ``False``. The page's
    session cookie is put on the client for a block by :func:`console_cookie`."""
    return {CSRF_HEADER: "the-token-of-the-consoles-own-page"} if csrf else {}


@contextmanager
def console_cookie(client: TestClient, account: Account) -> Iterator[None]:
    """The session cookie of ``account``'s console session, held by ``client`` for the block."""
    client.cookies.set(SESSION_COOKIE, account.session_id)
    try:
        yield
    finally:
        client.cookies.delete(SESSION_COOKIE)


def served(gateway: Gateway, written: str, **options: Any) -> str:
    """What ``serve_stdio`` wrote to stdout for the lines of ``written``. The owner calls unless
    ``options`` says otherwise; a call that does not end cleanly on EOF fails the test."""
    sink = io.StringIO()
    options.setdefault("token", gateway.owner.token)
    code = serve_stdio(
        gateway.service, stdin=io.StringIO(written), stdout=sink, stderr=io.StringIO(), **options
    )
    assert code == 0
    return sink.getvalue()


def bare(gateway: Gateway, **options: Any) -> FastAPI:
    """An application holding one MCP router over ``gateway``'s service and nothing else, built
    with ``options``; a platform error is answered the way the gateway answers it."""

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
        mcp_router(gateway.service, resolve_user=resolve, bearer_token=bearer_of, **options)
    )
    return application


def open_session(client: TestClient, headers: dict[str, str]) -> str:
    """The id of the session ``POST /mcp`` opens for the caller of ``headers``."""
    begun = client.post("/mcp", json=initialize(), headers=headers)
    assert begun.status_code == 200, begun.text
    session_id: str = begun.headers[SESSION_HEADER]
    assert session_id and session_id.isascii() and " " not in session_id
    return session_id


def with_session(headers: dict[str, str], session_id: str) -> dict[str, str]:
    return {**headers, SESSION_HEADER: session_id}


# ---------------------------------------------------------------------------
# The server a transport builds
# ---------------------------------------------------------------------------


def test_a_built_server_offers_the_45_tools_and_the_4_prompts_by_name() -> None:
    """The server a transport builds is the whole server: every tool module is asked once for its
    tools, so each of the 45 is on it under its name and none is on it twice, with the 4 prompts
    beside them. Two servers built apart keep apart what is registered on them."""
    first, second = build_mcp_server(), build_mcp_server()

    assert len(SCENE_TOOLS) == len(SIM_TOOLS) == 11 and len(M3_TOOLS) == 5
    assert len(EXEC_GPU_TOOLS) == 6 and len(MODELING_TOOLS) == 7
    assert len(DATA_TOOLS) == 4 and len(COMPOSE_TOOLS) == 1
    assert len(ALL_TOOLS) == len(set(ALL_TOOLS)) == 45
    assert len(PROMPTS) == 4
    assert [tool["name"] for tool in first.list_tools()] == list(ALL_TOOLS)
    assert [prompt["name"] for prompt in first.list_prompts()] == list(PROMPTS)
    assert first is not second
    assert second.list_tools() == first.list_tools()
    assert second.list_prompts() == first.list_prompts()

    # Nothing registered afterwards on one server reaches another, and no server takes a tool
    # under a name it already has: a tool of the 45 is on each of them exactly once.
    first.register_tool(
        ToolSpec(
            name="only_on_the_first",
            description="Registered by the test on one server.",
            input_schema={"type": "object"},
            handler=lambda ctx, arguments: {},
        )
    )
    with pytest.raises(ValueError, match="already registered"):
        first.register_tool(
            ToolSpec(
                name=ALL_TOOLS[0],
                description="A second tool under a name the server has.",
                input_schema={"type": "object"},
                handler=lambda ctx, arguments: {},
            )
        )
    assert [tool["name"] for tool in first.list_tools()] == sorted(
        (*ALL_TOOLS, "only_on_the_first")
    )
    assert [tool["name"] for tool in second.list_tools()] == list(ALL_TOOLS)
    assert build_mcp_server().list_tools() == second.list_tools()


def test_every_tool_the_server_offers_travels_whole_and_says_what_it_takes_on_each_transport(
    gateway: Gateway, client: TestClient
) -> None:
    """``tools/list`` as a client receives it on each transport — from the built server in this
    process, as a line of stdio and as the body of a ``POST /mcp`` — holds the same 45 tools.
    Each says what it does and declares an object schema that is itself a valid JSON Schema. The
    listing is strict JSON, and what a client parses on either transport is what the server
    holds, however large the listing has grown."""
    asked = message("tools/list", req_id=1)
    context = McpContext(service=gateway.service, actor=gateway.owner.user)

    answered = build_mcp_server().handle_message(context, asked)
    assert answered is not None and "result" in answered
    in_process = answered["result"]["tools"]
    # One line of stdout, closed by a newline and holding the whole listing as strict JSON.
    (frame,) = frames_of(served(gateway, text_of(asked) + "\n"))
    over_stdio = frame["result"]["tools"]
    response = client.post("/mcp", json=asked, headers=bearer(gateway.owner))
    assert response.status_code == 200 and response.headers["content-type"] == "application/json"
    over_http = response.json()["result"]["tools"]

    assert over_stdio == over_http == in_process
    assert [tool["name"] for tool in in_process] == list(ALL_TOOLS)
    for tool in in_process:
        schema = tool["inputSchema"]
        assert tool["description"].strip(), tool["name"]
        assert schema["type"] == "object", tool["name"]
        validator_for(schema).check_schema(schema)
    # Nothing in the listing is a number JSON cannot write or a character UTF-8 cannot carry.
    assert json.loads(strict_json_text(answered)) == answered
    json.dumps(in_process, allow_nan=False)


#: The agent guide, which tells an agent what the server offers.
GUIDE = Path(__file__).resolve().parents[2] / "docs" / "guide" / "agent-workflows.md"

#: The tools M4 brought, each under the title of the section of the guide that lists it.
M4_GROUPS = {
    "Execution, analysis, GPU compute and administration tools": EXEC_GPU_TOOLS,
    "Modeling, calibration, satellite and electronic-warfare tools": MODELING_TOOLS,
    "Data asset and realtime tools": DATA_TOOLS,
    "Scenario composition tools": COMPOSE_TOOLS,
}

#: A row of the guide whose first cell names a tool, as the platform writes a tool's name.
TOOL_ROW = re.compile(r"^\| `([a-z][a-z0-9_]*)` \|")

#: One argument as the second cell of a tool's row names it, with ``?`` where it is optional.
ARGUMENT = re.compile(r"`([a-z][a-z0-9_]*)(\?)?`")


def _section(lines: list[str], heading: str) -> str:
    """The section of the guide under its one heading that starts with ``heading``, from that
    heading to the next heading of its level or above."""
    starts = [at for at, line in enumerate(lines) if line.startswith(heading)]
    assert len(starts) == 1, heading
    level = len(heading) - len(heading.lstrip("#"))
    same_or_higher = re.compile(rf"#{{1,{level}}} ")
    end = next(
        (at for at in range(starts[0] + 1, len(lines)) if same_or_higher.match(lines[at])),
        len(lines),
    )
    return "\n".join(lines[starts[0] : end])


def test_the_guide_lists_every_tool_with_the_arguments_its_schema_ships() -> None:
    """The server a transport builds is the one the guide describes. Each of its 45 tools has one
    row in the section of the guide that says what the server offers, and the guide counts the
    tools the server lists. For the eighteen tools of M4, and for ``open_in_viewport``, whose row
    gained six arguments, that row names exactly the arguments the tool's schema declares, in the
    order ``tools/list`` declares them, and marks as optional each one the schema does not
    require. ``gpu_compute_kernel`` names below its row the arguments each of its kernels takes,
    which between them are every argument of its schema."""
    lines = GUIDE.read_text(encoding="utf-8").splitlines()
    listed = {tool["name"]: tool for tool in build_mcp_server().list_tools()}

    offered = _section(lines, "## What the server offers").splitlines()
    matches = [match for match in map(TOOL_ROW.match, offered) if match]
    assert sorted(match.group(1) for match in matches) == sorted(listed)
    counted = f"| `tools/list` | The {len(listed)} tools, "
    assert [line for line in lines if line.startswith(counted)]
    rows = {match.group(1): match.string for match in matches}
    held = {*EXEC_GPU_TOOLS, *MODELING_TOOLS, *DATA_TOOLS, *COMPOSE_TOOLS, "open_in_viewport"}
    for name in sorted(held):
        schema = listed[name]["inputSchema"]
        required = set(schema.get("required", ()))
        named = ARGUMENT.findall(rows[name].split(" | ")[1])
        assert [bool(marked) for _, marked in named] == [
            argument not in required for argument, _ in named
        ], name
        if name != "gpu_compute_kernel":
            assert [argument for argument, _ in named] == list(schema["properties"]), name
    for title, tools in M4_GROUPS.items():
        section = _section(lines, f"### {title}")
        listed_here = [
            match.group(1) for match in map(TOOL_ROW.match, section.splitlines()) if match
        ]
        # The guide lists a group's tools in the order of its subject, not by name.
        assert len(listed_here) == len(tools) and sorted(listed_here) == sorted(tools), title
    # The one row that does not name every argument of its tool: under it, the guide names the
    # arguments of each kernel, and together they are every argument of the tool's schema.
    titled = next(title for title, tools in M4_GROUPS.items() if "gpu_compute_kernel" in tools)
    kernels = _section(lines, f"### {titled}")
    declared = listed["gpu_compute_kernel"]["inputSchema"]["properties"]
    assert all(f"`{argument}`" in kernels for argument in declared)


def test_a_built_server_carries_the_name_the_version_and_the_budget_it_was_built_with(
    gateway: Gateway,
) -> None:
    context = McpContext(service=gateway.service, actor=gateway.owner.user)

    def result_of(server: McpServer, sent: dict[str, Any]) -> dict[str, Any]:
        response = server.handle_message(context, sent)
        assert response is not None and "result" in response, response
        result: dict[str, Any] = response["result"]
        return result

    default = build_mcp_server()
    assert result_of(default, initialize())["serverInfo"] == {
        "name": "wireless-sim-platform",
        "version": "0.1.0",
    }
    named = build_mcp_server(
        name="a-named-server", version="2.3.4", max_response_bytes=MIN_RESPONSE_BUDGET_BYTES
    )
    assert result_of(named, initialize())["serverInfo"] == {
        "name": "a-named-server",
        "version": "2.3.4",
    }
    # A prompt long enough to need the room: cut back under the small budget, whole under the
    # default one.
    asked = {"name": "discover-and-plan", "arguments": {"goal": "cover the whole campus " * 300}}
    tight = result_of(named, message("prompts/get", req_id=1, params=asked))
    roomy = result_of(default, message("prompts/get", req_id=1, params=asked))
    assert tight["truncated"] is True and tight["messages"] == []
    assert "truncated" not in roomy and roomy["messages"]
    assert DEFAULT_MAX_RESPONSE_BYTES > MIN_RESPONSE_BUDGET_BYTES
    with pytest.raises(ValueError, match="max_response_bytes"):
        build_mcp_server(max_response_bytes=MIN_RESPONSE_BUDGET_BYTES - 1)


# ---------------------------------------------------------------------------
# stdio: who is calling
# ---------------------------------------------------------------------------


def test_stdio_refuses_a_missing_or_blank_token_before_reading_a_word_of_stdin(
    gateway: Gateway,
) -> None:
    for token in (None, "", "   ", "\t\n"):
        source = io.StringIO(CLIENT_INPUT)
        sink = io.StringIO()
        with pytest.raises(UnauthenticatedError):
            serve_stdio(
                gateway.service, token=token, stdin=source, stdout=sink, stderr=io.StringIO()
            )
        assert source.tell() == 0 and sink.getvalue() == ""


def test_stdio_refuses_a_token_that_names_no_active_user(gateway: Gateway) -> None:
    service = gateway.service
    admin = gateway.admin.user
    record, revoked = service.create_access_token(
        admin, gateway.owner.user.user_id, "to-be-revoked"
    )
    service.revoke_access_token(admin, record.token_id)
    # An account switched off stops naming a user, tokens and sessions alike; switching it back
    # does not revive the credentials it held, so this one is given a token of its own each time.
    carol = gateway.bystander
    _, silent = service.create_access_token(admin, carol.user_id, "tests")
    service.set_user_active(admin, carol.user_id, False)
    try:
        for token in ("a-token-nobody-was-given", revoked, silent, "WSIM_GATEWAY_TOKEN"):
            with pytest.raises(UnauthenticatedError):
                authenticate_stdio_token(service, token)
    finally:
        service.set_user_active(admin, carol.user_id, True)

    # A sound token names its own user — an ordinary one, never an administrator put in its place.
    for account in (gateway.owner, gateway.attacker, gateway.admin):
        who = authenticate_stdio_token(service, account.token)
        assert (who.user_id, who.username, who.is_admin) == (
            account.user.user_id,
            account.user.username,
            account is gateway.admin,
        )


def test_stdio_makes_every_call_as_the_token_s_user(gateway: Gateway) -> None:
    seen: list[tuple[UserRecord, str | None, object, int]] = []

    def who_is_calling(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
        seen.append((ctx.actor, ctx.session_id, ctx.service, ctx.max_response_bytes))
        return {"user": ctx.actor.username}

    server = McpServer()
    server.register_tool(
        ToolSpec(
            name="who_is_calling",
            description="Says who is calling.",
            input_schema={"type": "object"},
            handler=who_is_calling,
        )
    )
    asked = text_of(calling("who_is_calling")) + "\n"
    for account in (gateway.owner, gateway.attacker):
        (response,) = frames_of(
            served(gateway, asked, token=account.token, server=server, max_response_bytes=4096)
        )
        assert response["result"]["structuredContent"] == {"user": account.user.username}
    assert seen == [
        (gateway.owner.user, "stdio", gateway.service, 4096),
        (gateway.attacker.user, "stdio", gateway.service, 4096),
    ]

    # A real tool answers through the transport, with the payload a client parses.
    (response,) = frames_of(served(gateway, text_of(calling("host_capabilities")) + "\n"))
    assert response["result"]["isError"] is False
    assert response["result"]["structuredContent"]


# ---------------------------------------------------------------------------
# stdio: the framing
# ---------------------------------------------------------------------------


def test_stdio_answers_each_line_and_nothing_else(gateway: Gateway) -> None:
    written = "\n".join(
        (
            text_of(initialize(1)),
            text_of(message("notifications/initialized")),
            '{"jsonrpc":"2.0","method":"notifications/initialized","params":null}',
            "",
            "   ",
            "\t",
            text_of(message("tools/list", req_id=2)),
            text_of(message("prompts/list", req_id=3)),
            text_of(message("ping", req_id=4)),
            text_of(message("ping", req_id="a string id")),
            '{"jsonrpc":"2.0","id":true,"method":"ping"}',
            '{"jsonrpc":"2.0","id":6,"method":"ping","params":null}',
            '{"jsonrpc":"2.0","method":"ping","params":null}',
            text_of(message("no/such/method", req_id=7)),
            '{"jsonrpc":"2.0","id":8,"method":',
            '{"jsonrpc":"2.0","id":9,"method":"ping","params":{"a":NaN}}',
            text_of(message("ping", req_id=10)),  # the last line: no newline after it
        )
    )

    responses = frames_of(served(gateway, written))

    assert [response["id"] for response in responses] == [
        1,
        2,
        3,
        4,
        "a string id",
        None,
        6,
        7,
        None,
        None,
        10,
    ]
    assert codes_of(responses) == [
        None,
        None,
        None,
        None,
        None,
        JSONRPC_INVALID_REQUEST,
        JSONRPC_INVALID_PARAMS,
        JSONRPC_METHOD_NOT_FOUND,
        JSONRPC_PARSE_ERROR,
        JSONRPC_PARSE_ERROR,
        None,
    ]
    first, tools, prompts, ping = responses[:4]
    assert first["result"]["protocolVersion"] == PROTOCOL_VERSION
    assert first["result"]["serverInfo"] == {"name": "wireless-sim-platform", "version": "0.1.0"}
    assert [tool["name"] for tool in tools["result"]["tools"]] == list(ALL_TOOLS)
    assert [prompt["name"] for prompt in prompts["result"]["prompts"]] == list(PROMPTS)
    assert ping["result"] == {} and responses[10]["result"] == {}


def test_stdio_refuses_a_line_past_the_byte_limit_and_reads_on(gateway: Gateway) -> None:
    limit = MAX_STDIO_LINE_BYTES
    assert limit == 8 * 1024 * 1024
    ping = text_of(message("ping", req_id=1))
    at_the_limit = ping + " " * (limit - len(ping))
    one_past = text_of(message("ping", req_id=2)) + " " * (limit - len(ping) + 1)
    # Fewer characters than the limit, more bytes of UTF-8: the limit is one of bytes.
    wide = '{"jsonrpc":"2.0","id":3,"method":"ping","params":{"note":"' + "€" * (limit // 2) + '"}}'
    assert len(wide) < limit < len(wide.encode("utf-8"))
    last = text_of(message("ping", req_id=5)) + " " * limit  # oversized, and never closed

    responses = frames_of(
        served(
            gateway,
            "\n".join((at_the_limit, one_past, wide, text_of(message("ping", req_id=4))))
            + "\n"
            + last,
        )
    )

    assert [response["id"] for response in responses] == [1, None, None, 4, None]
    assert codes_of(responses) == [
        None,
        JSONRPC_PARSE_ERROR,
        JSONRPC_PARSE_ERROR,
        None,
        JSONRPC_PARSE_ERROR,
    ]
    assert responses[0]["result"] == {} and responses[3]["result"] == {}
    for refused in (responses[1], responses[2], responses[4]):
        assert refused["error"]["data"] == {"reason": "line_too_long", "limit_bytes": limit}


def test_stdio_reads_and_writes_utf8_whatever_encoding_its_streams_were_given(
    gateway: Gateway,
) -> None:
    def note_back(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"note": arguments["note"]}

    server = McpServer()
    server.register_tool(
        ToolSpec(
            name="note_back",
            description="Sends a note back.",
            input_schema={"type": "object"},
            handler=note_back,
        )
    )
    # A host whose locale gave its standard streams another encoding, and a client that sent
    # one byte that is not UTF-8 before a line that is.
    undecodable = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"note":"\xff"}}\n'
    sound = text_of(calling("note_back", {"note": "杭州"}, req_id=2)).encode("utf-8") + b"\n"
    out = io.BytesIO()
    # Kept by the test: a wrapper closes the bytes under it when it is dropped.
    sink = io.TextIOWrapper(out, encoding="latin-1")
    code = serve_stdio(
        gateway.service,
        token=gateway.owner.token,
        stdin=io.TextIOWrapper(io.BytesIO(undecodable + sound), encoding="latin-1"),
        stdout=sink,
        stderr=io.StringIO(),
        server=server,
    )

    assert code == 0
    responses = frames_of(out.getvalue().decode("utf-8"))
    assert [response["id"] for response in responses] == [None, 2]
    assert codes_of(responses) == [JSONRPC_PARSE_ERROR, None]
    # The line that could not be read is refused on its own, and says why.
    assert responses[0]["error"]["data"] == {"reason": "not_utf8"}
    assert responses[1]["result"]["structuredContent"] == {"note": "杭州"}


def test_stdio_keeps_logs_off_stdout_and_puts_the_loggers_back(gateway: Gateway) -> None:
    sink, errors = io.StringIO(), io.StringIO()
    root = logging.getLogger()
    kept = root.handlers[:]
    # A process configured to log to standard output, which here is the server's ``sink``.
    handler = logging.StreamHandler(sink)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    pointed: list[bool] = []

    def explode(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
        pointed.append(handler.stream is errors)
        logging.getLogger("tests.wsim").warning("a warning on the way")
        raise RuntimeError("a detail of the inside")

    server = McpServer()
    server.register_tool(
        ToolSpec(
            name="explode",
            description="Fails inside the platform.",
            input_schema={"type": "object"},
            handler=explode,
        )
    )
    try:
        root.handlers[:] = [handler]
        code = serve_stdio(
            gateway.service,
            token=gateway.owner.token,
            stdin=io.StringIO(
                f"{text_of(calling('explode'))}\n{text_of(message('ping', req_id=2))}\n"
            ),
            stdout=sink,
            stderr=errors,
            server=server,
        )
    finally:
        root.handlers[:] = kept

    assert code == 0 and pointed == [True]
    responses = frames_of(sink.getvalue())
    assert [response["id"] for response in responses] == [1, 2]
    assert responses[0]["result"]["isError"] is True and responses[1]["result"] == {}
    # The failure is the client's to see as an error result; its detail is the operator's alone.
    written = sink.getvalue()
    assert "a detail of the inside" not in written
    assert "warning" not in written and "Traceback" not in written
    diagnostics = errors.getvalue()
    assert "WARNING tests.wsim a warning on the way" in diagnostics
    assert "ERROR wsim.mcp.registry tool 'explode' raised" in diagnostics
    assert "RuntimeError: a detail of the inside" in diagnostics
    # What was moved is back where the process had it.
    assert root.handlers == kept and handler.stream is sink


def test_stdio_ends_cleanly_when_nothing_is_written_to_it(gateway: Gateway) -> None:
    sink = io.StringIO()
    code = serve_stdio(
        gateway.service,
        token=gateway.owner.token,
        stdin=io.StringIO(""),
        stdout=sink,
        stderr=io.StringIO(),
    )
    assert code == 0 and sink.getvalue() == ""


class Watched(io.StringIO):
    """The server's stdout as a test reads it: every frame written to it sets ``written``."""

    def __init__(self) -> None:
        super().__init__()
        self.written = threading.Event()

    def write(self, text: str) -> int:
        written = super().write(text)
        self.written.set()
        return written


def test_stdio_answers_each_line_while_the_connection_stays_open(gateway: Gateway) -> None:
    """What every MCP client does: write one message, keep the connection open, and wait for the
    answer. The server answers without waiting for more input or for the end of it — here over a
    real pipe, as a client that is another process gives it stdin."""
    server_reads, client_writes = os.pipe()
    out = Watched()
    ended: list[int] = []

    def serve() -> None:
        with io.TextIOWrapper(open(server_reads, "rb"), encoding="utf-8") as source:
            ended.append(
                serve_stdio(
                    gateway.service,
                    token=gateway.owner.token,
                    stdin=source,
                    stdout=out,
                    stderr=io.StringIO(),
                )
            )

    server = threading.Thread(target=serve, name="stdio-server", daemon=True)
    server.start()
    try:
        with os.fdopen(client_writes, "w", encoding="utf-8") as to_server:
            for sent in (initialize(1), message("ping", req_id=2)):
                out.written.clear()
                to_server.write(text_of(sent) + "\n")
                to_server.flush()
                assert out.written.wait(timeout=ANSWER_TIMEOUT_S), (
                    "the server answered nothing while stdin stayed open"
                )
    finally:
        # The client's end of the pipe is closed: the connection ends and the server returns.
        server.join(timeout=ANSWER_TIMEOUT_S)

    assert not server.is_alive() and ended == [0]
    assert [response["id"] for response in frames_of(out.getvalue())] == [1, 2]


# ---------------------------------------------------------------------------
# The command line, in this process
# ---------------------------------------------------------------------------


@pytest.fixture
def runner() -> CliRunner:
    """Drives the ``wsim`` commands in this process."""
    return CliRunner()


@pytest.fixture
def root_logging() -> Iterator[None]:
    """The root logger's handlers are the test's to change, and are put back afterwards."""
    root = logging.getLogger()
    kept = root.handlers[:]
    try:
        yield
    finally:
        for handler in root.handlers:
            if handler not in kept:
                root.removeHandler(handler)
        root.handlers[:] = kept


def test_the_command_is_reached_as_wsim_mcp(runner: CliRunner) -> None:
    listed = runner.invoke(wsim_app, ["--help"])
    own = runner.invoke(wsim_app, ["mcp", "--help"])
    explained = runner.invoke(wsim_app, ["mcp", "serve", "--help"])

    assert listed.exit_code == 0 and "mcp" in listed.stdout
    assert own.exit_code == 0 and "serve" in own.stdout
    assert explained.exit_code == 0, explained.output
    for flag in (
        "--transport",
        "--token",
        "--store-root",
        "--max-response-bytes",
        "--host",
        "--port",
        "--tls-certfile",
        "--tls-keyfile",
        "--tls-dir",
        "--gpu-worker-slots",
        "--max-job-workers",
        "--log-level",
    ):
        assert flag in explained.stdout, flag


def test_the_command_refuses_a_transport_it_does_not_serve(
    runner: CliRunner, tmp_path: Path
) -> None:
    result = runner.invoke(
        wsim_app, ["mcp", "serve", "--transport", "carrier-pigeon", "--store-root", str(tmp_path)]
    )

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Traceback" not in result.stderr
    assert "SCHEMA_VALIDATION_ERROR" in result.stderr and "carrier-pigeon" in result.stderr


def test_the_command_refuses_a_budget_too_small_for_an_answer(
    runner: CliRunner, tmp_path: Path
) -> None:
    result = runner.invoke(
        wsim_app,
        [
            "mcp",
            "serve",
            "--max-response-bytes",
            str(MIN_RESPONSE_BUDGET_BYTES - 1),
            "--store-root",
            str(tmp_path),
        ],
    )

    assert result.exit_code == 1
    assert result.stdout == ""
    assert "Traceback" not in result.stderr
    assert "SCHEMA_VALIDATION_ERROR" in result.stderr and "max-response-bytes" in result.stderr


def test_over_stdio_the_command_in_this_process_writes_json_to_stdout_and_nothing_else(
    runner: CliRunner, tmp_path: Path, root_logging: None
) -> None:
    root = tmp_path / "authority"
    token = administrator_token(root)

    result = runner.invoke(
        wsim_app,
        ["mcp", "serve", "--transport", "stdio", "--store-root", str(root)],
        input=CLIENT_INPUT,
        env={TOKEN_ENV: token},
    )

    assert result.exit_code == 0, result.output
    assert "Traceback" not in result.stderr
    responses = frames_of(result.stdout)
    assert [response["id"] for response in responses] == [1, 2, 3, 4]
    assert [tool["name"] for tool in responses[1]["result"]["tools"]] == list(ALL_TOOLS)
    assert [prompt["name"] for prompt in responses[2]["result"]["prompts"]] == list(PROMPTS)
    assert responses[3]["result"] == {}


def test_over_http_the_command_serves_the_gateway_with_mcp_mounted(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[FastAPI, dict[str, Any]]] = []

    def stand_in(application: FastAPI, **options: Any) -> None:
        """Stand where ``serve_gateway`` would block: keep what it was asked to serve."""
        asked.append((application, options))

    monkeypatch.setattr(wsim.cli.mcp, "serve_gateway", stand_in)
    tls = tmp_path / "tls"
    result = runner.invoke(
        wsim_app,
        [
            "mcp",
            "serve",
            "--transport",
            "http",
            "--store-root",
            str(tmp_path / "authority"),
            "--tls-dir",
            str(tls),
            "--host",
            "127.0.0.1",
            "--port",
            "8443",
            "--log-level",
            "debug",
            "--max-response-bytes",
            "4096",
        ],
    )

    assert result.exit_code == 0, result.output
    ((application, options),) = asked
    assert options["host"] == "127.0.0.1" and options["port"] == 8443
    assert options["log_level"] == "debug"
    for named in ("ssl_certfile", "ssl_keyfile"):
        assert Path(options[named]).parent == tls and Path(options[named]).is_file()
    # The application is the gateway, and it serves the MCP transport: asked as a client asks it.
    with TestClient(application) as client:
        service: GatewayService = application.state.gateway
        admin = service.bootstrap_administrator("admin", PASSWORD)
        _, token = service.create_access_token(admin, admin.user_id, "tests")
        for response in refused_without_credentials(client, {}):
            assert response.status_code == 401
        headers = {"Authorization": f"Bearer {token}"}
        session_id = open_session(client, headers)
        limited = client.post(
            "/mcp",
            json=message(
                "tools/call",
                req_id=2,
                params={"name": "list_primitives", "arguments": {"include_schemas": True}},
            ),
            headers=with_session(headers, session_id),
        )
        assert limited.status_code == 200
        limited_payload = limited.json()["result"]["structuredContent"]
        assert limited_payload["truncated"] is True
        assert (
            len(
                json.dumps(limited_payload, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )
            <= 4096
        )
        asked = client.get("/mcp", headers=headers)
        assert asked.status_code == 405 and asked.headers["allow"] == "POST, DELETE"
        ended = client.delete("/mcp", headers=with_session(headers, session_id))
        assert ended.status_code == 204


# ---------------------------------------------------------------------------
# The command line, as a real child process
# ---------------------------------------------------------------------------


def console_script() -> str:
    """The installed ``wsim`` entry point of this environment."""
    script = Path(sys.executable).with_name("wsim")
    assert script.is_file(), script
    return str(script)


@pytest.fixture(scope="module")
def children(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[dict[str, subprocess.CompletedProcess[str]]]:
    """Real child processes, run at the same time: the ``wsim mcp serve --transport stdio``
    command as three callers run it — with a sound token, with none, with one nobody was given —
    and this package entered from each of the places a transport is entered from."""
    root = tmp_path_factory.mktemp("mcp-command") / "authority"
    command = [console_script(), "mcp", "serve", "--transport", "stdio", "--store-root", str(root)]
    runs: dict[str, tuple[list[str], str | None]] = {
        "served": (command, administrator_token(root)),
        "without a token": (command, None),
        "with a rejected token": (command, "a-token-nobody-was-given"),
        "from the tools": ([sys.executable, "-c", "import wsim.mcp.tools_sim"], None),
        "from the cli": ([sys.executable, "-c", "import wsim.cli.mcp"], None),
        "from the http transport": (
            [sys.executable, "-c", "import wsim.mcp.transport_http"],
            None,
        ),
    }

    def run(argv: list[str], token: str | None) -> subprocess.CompletedProcess[str]:
        environment = dict(os.environ)
        environment.pop(TOKEN_ENV, None)  # what this shell holds must not speak for a child
        if token is not None:
            environment[TOKEN_ENV] = token
        return subprocess.run(
            argv,
            input=CLIENT_INPUT,
            capture_output=True,
            text=True,
            env=environment,
            timeout=CHILD_TIMEOUT_S,
            check=False,
        )

    with ThreadPoolExecutor(max_workers=len(runs)) as pool:
        begun = {name: pool.submit(run, argv, token) for name, (argv, token) in runs.items()}
        yield {name: future.result() for name, future in begun.items()}


def test_the_real_command_answers_a_client_in_json_lines_and_nothing_else(
    children: dict[str, subprocess.CompletedProcess[str]],
) -> None:
    done = children["served"]

    assert done.returncode == 0, done.stderr
    responses = frames_of(done.stdout)
    assert [response["id"] for response in responses] == [1, 2, 3, 4]
    assert responses[0]["result"]["serverInfo"]["name"] == "wireless-sim-platform"
    assert [tool["name"] for tool in responses[1]["result"]["tools"]] == list(ALL_TOOLS)
    assert [prompt["name"] for prompt in responses[2]["result"]["prompts"]] == list(PROMPTS)
    assert responses[3]["result"] == {}
    # Nothing that was meant for the client went anywhere but its stdout.
    assert '{"jsonrpc"' not in done.stderr


@pytest.mark.parametrize("caller", ["without a token", "with a rejected token"])
def test_the_real_command_refuses_to_serve_and_says_why_on_stderr(
    children: dict[str, subprocess.CompletedProcess[str]], caller: str
) -> None:
    done = children[caller]

    assert done.returncode == 1
    assert done.stdout == ""
    assert "Traceback" not in done.stderr
    said = [line for line in done.stderr.splitlines() if line.strip()]
    assert said and said[0].startswith("UNAUTHENTICATED"), done.stderr
    if caller == "without a token":
        assert "--token" in said[0] and TOKEN_ENV in said[0]


@pytest.mark.parametrize(
    "entered_from", ["from the tools", "from the cli", "from the http transport"]
)
def test_the_package_imports_whichever_transport_is_entered_from_first(
    children: dict[str, subprocess.CompletedProcess[str]], entered_from: str
) -> None:
    done = children[entered_from]

    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(
    sys.platform == "win32", reason="waits on a pipe with select, which Windows does not offer"
)
def test_in_a_real_process_a_log_record_never_reaches_the_clients_stdout(tmp_path: Path) -> None:
    """A process set up — wrongly, as far as a stdio server goes — to log to standard output, and
    made to log while it serves: the log goes to standard error, and the client's stdout holds
    nothing but its answers. The client keeps the connection open while it waits for each of
    them, as an MCP client does."""
    root = tmp_path / "authority"
    launcher = textwrap.dedent(
        """
        import logging, sys
        from wsim.cli.main import app
        from wsim.mcp import McpServer

        logging.basicConfig(stream=sys.stdout)
        logged = []


        def as_served(frame, event, arg):
            # A hook of the server's own thread, run the first time a message is handled: the
            # log is written before the answer to that message is.
            if event != "call" or logged or frame.f_code is not McpServer.handle_message.__code__:
                return
            logged.append(1)
            logging.getLogger("probe").warning("a log line for the operator")


        sys.setprofile(as_served)
        app()
        """
    )
    answered: list[str] = []
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            launcher,
            "mcp",
            "serve",
            "--transport",
            "stdio",
            "--store-root",
            str(root),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, TOKEN_ENV: administrator_token(root)},
    )
    try:
        assert process.stdin is not None and process.stdout is not None  # both pipes were asked for
        to_server, from_server = process.stdin, process.stdout
        for sent in (initialize(1), message("ping", req_id=2)):
            to_server.write(f"{text_of(sent)}\n")
            to_server.flush()
            # stdin stays open until both answers have arrived.
            answered.append(line_within(from_server))
        # The client now closes the connection, and the server — which has answered everything —
        # returns; what is left of either pipe is read with it.
        rest, diagnostics = process.communicate(timeout=CHILD_TIMEOUT_S)
    finally:
        if process.poll() is None:  # a server left waiting would outlive a failed test
            process.kill()
            process.wait(timeout=CHILD_TIMEOUT_S)

    assert process.returncode == 0, diagnostics
    assert [response["id"] for response in frames_of("".join(answered) + rest)] == [1, 2]
    assert "a log line for the operator" in diagnostics


def line_within(source: IO[str], *, seconds: float = ANSWER_TIMEOUT_S) -> str:
    """The next line of ``source``, within ``seconds``: a server that says nothing fails the test
    instead of leaving it waiting."""
    with selectors.DefaultSelector() as ready:
        ready.register(source, selectors.EVENT_READ)
        assert ready.select(timeout=seconds), "the server wrote nothing to its stdout"
    answered = source.readline()
    assert answered.endswith("\n"), answered
    return answered


# ---------------------------------------------------------------------------
# HTTP: who is calling
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def client(gateway: Gateway, tmp_path_factory: pytest.TempPathFactory) -> Iterator[TestClient]:
    """The gateway application itself, with a Web Console build mounted beside the MCP route
    and one connection kept to it, as a client of one gateway keeps one."""
    built = tmp_path_factory.mktemp("console")
    (built / "index.html").write_text(
        "<!doctype html><title>wsim</title><p>the console's front door</p>", encoding="utf-8"
    )
    application = create_gateway_app(service=gateway.service, console_dir=built)
    with TestClient(application) as opened:
        yield opened


def refused_without_credentials(
    client: TestClient, headers: dict[str, str]
) -> list[httpx.Response]:
    """``POST``, ``GET`` and ``DELETE /mcp`` as one caller sends them."""
    return [
        client.post("/mcp", json=message("ping", req_id=1), headers=headers),
        client.get("/mcp", headers=headers),
        client.delete("/mcp", headers=headers),
    ]


def test_mcp_is_served_at_the_root_of_the_gateway_and_never_without_credentials(
    client: TestClient, gateway: Gateway
) -> None:
    for headers in ({}, {"Authorization": "Bearer a-token-nobody-was-given"}):
        for response in refused_without_credentials(client, headers):
            assert response.status_code == 401
            assert response.json()["error_code"] == "UNAUTHENTICATED"
    assert refused_without_credentials(client, {})[0].json()["details"] == {
        "reason": "no_credentials"
    }

    # A session the user signed out of names nobody, header or no header.
    signed_out = gateway.service.sign_in("bob", PASSWORD).session_id
    gateway.service.sign_out(signed_out, gateway.attacker.user)
    with console_cookie(client, Account(gateway.attacker.user, "", signed_out)):
        gone = client.post(
            "/mcp", json=message("ping", req_id=1), headers=console(gateway.attacker)
        )
    assert gone.status_code == 401

    # At the root of the origin, where the guide sends an agent: not a route of the API.
    misplaced = client.post(
        "/api/v1/mcp", json=message("ping", req_id=1), headers=bearer(gateway.owner)
    )
    assert misplaced.status_code == 404
    assert misplaced.json()["error_code"] == "RESOURCE_NOT_FOUND"


def test_over_http_the_consoles_cookie_needs_its_csrf_header_to_post_or_to_delete(
    client: TestClient, gateway: Gateway
) -> None:
    without = console(gateway.owner, csrf=False)
    with_header = console(gateway.owner)

    with console_cookie(client, gateway.owner):
        # A state-changing request that relies on the cookie alone is refused before anything
        # else about it is read: not even a session it names is looked at.
        bare_faced = (
            client.post("/mcp", json=message("notifications/initialized"), headers=without),
            client.delete("/mcp", headers=with_session(without, "never-issued")),
        )
        for response in bare_faced:
            assert response.status_code == 403
            assert response.json()["error_code"] == "FORBIDDEN"
            assert response.json()["details"]["reason"] == "csrf_header_missing"

        # The console's own page sends the header, and that is all the request needs.
        accepted = client.post(
            "/mcp", json=message("notifications/initialized"), headers=with_header
        )
        assert accepted.status_code == 202
        session_id = open_session(client, with_header)
        ended = client.delete("/mcp", headers=with_session(with_header, session_id))
        assert ended.status_code == 204

        # An access token says who is calling by itself: with it, no header and no cookie is
        # consulted — not even one the client is holding.
        token_only = client.post(
            "/mcp", json=message("notifications/initialized"), headers=bearer(gateway.owner)
        )
        assert token_only.status_code == 202

        # Reading changes nothing, and is asked of the cookie alone.
        assert client.get("/mcp", headers=without).status_code == 405

    # ...and without any cookie at all.
    assert open_session(client, bearer(gateway.owner))


# ---------------------------------------------------------------------------
# HTTP: the session
# ---------------------------------------------------------------------------


def test_a_session_is_opened_by_initialize_and_belongs_to_whoever_opened_it(
    client: TestClient, gateway: Gateway
) -> None:
    owner, attacker, admin = (
        bearer(account) for account in (gateway.owner, gateway.attacker, gateway.admin)
    )

    begun = client.post("/mcp", json=initialize(), headers=owner)
    assert begun.status_code == 200, begun.text
    assert begun.headers["content-type"] == "application/json"
    session_id = begun.headers[SESSION_HEADER]
    assert begun.json() == {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}, "prompts": {"listChanged": False}},
            "serverInfo": {"name": "wireless-sim-platform", "version": "0.1.0"},
        },
    }

    used = client.post(
        "/mcp", json=message("tools/list", req_id=2), headers=with_session(owner, session_id)
    )
    assert used.status_code == 200 and used.headers[SESSION_HEADER] == session_id
    assert [tool["name"] for tool in used.json()["result"]["tools"]] == list(ALL_TOOLS)

    # Whoever else presents the id — another user, or an administrator — is told what a caller
    # is told of an id that was never issued: nothing about the session or about its owner.
    never_issued = "an-id-that-was-never-issued"
    stranger = client.post(
        "/mcp", json=message("ping", req_id=3), headers=with_session(attacker, never_issued)
    )
    assert stranger.status_code == 404 and stranger.json() == not_registered(never_issued)
    for intruder in (attacker, admin):
        meddling = (
            client.post(
                "/mcp", json=message("ping", req_id=4), headers=with_session(intruder, session_id)
            ),
            client.get("/mcp", headers=with_session(intruder, session_id)),
            client.delete("/mcp", headers=with_session(intruder, session_id)),
        )
        for response in meddling:
            assert response.status_code == 404
            assert response.json() == not_registered(session_id)

    # The owner's session outlived every one of them, and only the owner can end it.
    alive = client.post(
        "/mcp", json=message("ping", req_id=5), headers=with_session(owner, session_id)
    )
    assert alive.status_code == 200 and alive.json()["result"] == {}
    for unnamed in (owner, with_session(owner, ""), with_session(owner, " ")):
        refused = client.delete("/mcp", headers=unnamed)
        assert refused.status_code == 400
        assert refused.json()["error_code"] == "SCHEMA_VALIDATION_ERROR"
    ended = client.delete("/mcp", headers=with_session(owner, session_id))
    assert ended.status_code == 204 and ended.content == b""

    after = (
        client.post(
            "/mcp", json=message("ping", req_id=6), headers=with_session(owner, session_id)
        ),
        client.get("/mcp", headers=with_session(owner, session_id)),
        client.delete("/mcp", headers=with_session(owner, session_id)),
    )
    for response in after:
        assert response.status_code == 404 and response.json() == not_registered(session_id)


def test_a_session_is_answered_in_a_protocol_version_the_server_speaks(
    client: TestClient, gateway: Gateway
) -> None:
    owner = bearer(gateway.owner)
    for asked, answered in (
        ("2025-03-26", "2025-03-26"),
        ("2024-11-05", "2024-11-05"),
        ("1999-01-01", PROTOCOL_VERSION),
        (None, PROTOCOL_VERSION),
    ):
        response = client.post("/mcp", json=initialize(version=asked), headers=owner)
        assert response.status_code == 200
        assert response.json()["result"]["protocolVersion"] == answered

    # A client that was answered 404 begins again — even while it still sends the header it had.
    stale = with_session(owner, "an-id-that-was-never-issued")
    again = client.post("/mcp", json=initialize(), headers=stale)
    assert again.status_code == 200
    assert again.headers[SESSION_HEADER] != "an-id-that-was-never-issued"


# ---------------------------------------------------------------------------
# HTTP: the framing
# ---------------------------------------------------------------------------


def test_over_http_a_request_without_a_session_is_answered_without_one(
    client: TestClient, gateway: Gateway
) -> None:
    owner = bearer(gateway.owner)

    response = client.post("/mcp", json=message("tools/list", req_id=1), headers=owner)
    assert response.status_code == 200 and SESSION_HEADER not in response.headers
    assert [tool["name"] for tool in response.json()["result"]["tools"]] == list(ALL_TOOLS)
    assert len(ALL_TOOLS) == 45

    # An error of the protocol is the answer to the request, and is carried by a 200.
    unknown = client.post("/mcp", json=message("no/such/method", req_id=7), headers=owner)
    assert unknown.status_code == 200 and unknown.json()["id"] == 7
    assert unknown.json()["error"]["code"] == JSONRPC_METHOD_NOT_FOUND


def test_over_http_a_notification_is_taken_in_and_nothing_is_said_back(
    client: TestClient, gateway: Gateway
) -> None:
    owner = bearer(gateway.owner)
    session_id = open_session(client, owner)
    sound = message("notifications/initialized")
    malformed = {"jsonrpc": "2.0", "method": "notifications/initialized", "params": None}

    for sent in (sound, malformed):
        for headers, echoed in ((owner, False), (with_session(owner, session_id), True)):
            response = client.post("/mcp", json=sent, headers=headers)
            assert response.status_code == 202 and response.content == b""
            assert (SESSION_HEADER in response.headers) is echoed

    # A notification whose envelope is broken in any other way is a request gone wrong, and is
    # answered as one: -32600, with a null id.
    broken = client.post(
        "/mcp", json={"jsonrpc": "1.0", "method": "notifications/initialized"}, headers=owner
    )
    assert broken.status_code == 400 and broken.json()["id"] is None
    assert broken.json()["error"]["code"] == JSONRPC_INVALID_REQUEST

    # The same malformed params on a request — one with an id — are answered with -32602.
    on_request = client.post(
        "/mcp", json={"jsonrpc": "2.0", "id": 7, "method": "ping", "params": None}, headers=owner
    )
    assert on_request.status_code == 400 and on_request.json()["id"] == 7
    assert on_request.json()["error"]["code"] == JSONRPC_INVALID_PARAMS

    # A malformed notification still names a session by header: an unknown one, or another
    # user's, is not found.
    never_issued = "an-id-that-was-never-issued"
    unknown = client.post("/mcp", json=malformed, headers=with_session(owner, never_issued))
    assert unknown.status_code == 404 and unknown.json() == not_registered(never_issued)
    stranger = client.post(
        "/mcp",
        json=malformed,
        headers=with_session(bearer(gateway.attacker), session_id),
    )
    assert stranger.status_code == 404 and stranger.json() == not_registered(session_id)


def test_over_http_what_is_not_one_strict_json_message_is_refused_with_a_parse_error(
    client: TestClient, gateway: Gateway
) -> None:
    owner = bearer(gateway.owner)
    for raw in (
        b"",
        b"{",
        b"NaN",
        b'{"jsonrpc":"2.0","id":1,"method":"ping"} and more',
        b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n{"jsonrpc":"2.0","id":2,"method":"ping"}',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","id":2}',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"a":NaN}}',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"note":"\xff"}}',
    ):
        response = client.post("/mcp", content=raw, headers=owner)
        assert response.status_code == 400, raw
        assert response.json()["jsonrpc"] == "2.0" and response.json()["id"] is None
        assert response.json()["error"]["code"] == JSONRPC_PARSE_ERROR

    # What parses, but is not a well-formed request, is refused with -32600 — echoing the id
    # when the message carries a valid one.
    for raw, req_id in (
        (b"[]", None),
        (b"null", None),
        (b'{"jsonrpc":"1.0","id":1,"method":"ping"}', 1),
        (b'{"jsonrpc":"2.0","id":1.5,"method":"ping"}', None),
        (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', None),
        (b'{"jsonrpc":"2.0","method":"","id":1}', 1),
    ):
        response = client.post("/mcp", content=raw, headers=owner)
        assert response.status_code == 400, raw
        assert response.json()["error"]["code"] == JSONRPC_INVALID_REQUEST
        assert response.json()["id"] is req_id, raw


def test_over_http_a_body_past_the_byte_limit_is_refused_whole(
    client: TestClient, gateway: Gateway
) -> None:
    owner = bearer(gateway.owner)
    limit = MAX_MCP_REQUEST_BYTES
    assert limit == 8 * 1024 * 1024
    ping = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'

    # Announced by its Content-Length: refused before a byte of it is read.
    announced = client.post("/mcp", content=b" " * (limit + 1), headers=owner)
    assert announced.status_code == 400
    assert announced.json()["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert announced.json()["details"] == {
        "reason": "too_many_bytes",
        "limit_bytes": limit,
        "size_bytes": limit + 1,
    }

    # Not announced: counted as it arrives, and refused as soon as it is past the limit.
    unannounced: Iterator[bytes] = iter((b" " * (limit // 2), b" " * (limit // 2 + 1)))
    streamed = client.post("/mcp", content=unannounced, headers=owner)
    assert streamed.status_code == 400
    assert streamed.json()["details"] == {"reason": "too_many_bytes", "limit_bytes": limit}

    # A body of exactly the limit is a request like any other.
    answered = client.post("/mcp", content=ping + b" " * (limit - len(ping)), headers=owner)
    assert answered.status_code == 200 and answered.json()["result"] == {}


def test_over_http_get_opens_no_stream_and_the_console_does_not_take_the_route(
    client: TestClient, gateway: Gateway
) -> None:
    owner = bearer(gateway.owner)
    session_id = open_session(client, owner)

    for headers in (owner, with_session(owner, session_id)):
        asked = client.get("/mcp", headers={**headers, "Accept": "text/html"})
        assert asked.status_code == 405 and asked.content == b""
        assert asked.headers["allow"] == "POST, DELETE"

    # The console is mounted on this gateway — its own page is served for a path of its own —
    # and /mcp is not one of its pages.
    elsewhere = client.get("/runs/some-run", headers={"Accept": "text/html"})
    assert elsewhere.status_code == 200 and "the console's front door" in elsewhere.text


# ---------------------------------------------------------------------------
# HTTP: the session store
# ---------------------------------------------------------------------------


def test_each_router_keeps_its_own_sessions_and_at_most_max_sessions_of_them(
    gateway: Gateway,
) -> None:
    first, second, small = bare(gateway), bare(gateway), bare(gateway, max_sessions=2)
    owner = bearer(gateway.owner)
    with pytest.raises(ValueError, match="max_sessions"):
        bare(gateway, max_sessions=0)

    with TestClient(first) as one, TestClient(second) as two, TestClient(small) as few:
        # Two routers over one gateway: a session is known to the router that opened it alone.
        session_id = open_session(one, owner)
        used = one.post(
            "/mcp", json=message("ping", req_id=1), headers=with_session(owner, session_id)
        )
        assert used.status_code == 200
        stranger = two.post(
            "/mcp", json=message("ping", req_id=1), headers=with_session(owner, session_id)
        )
        assert stranger.status_code == 404 and stranger.json() == not_registered(session_id)

        # A router that is full gives up its oldest session for the new one.
        oldest, middle, newest = (open_session(few, owner) for _ in range(3))

        def alive(session_id: str) -> int:
            answered: httpx.Response = few.post(
                "/mcp", json=message("ping", req_id=1), headers=with_session(owner, session_id)
            )
            return answered.status_code

        assert (alive(oldest), alive(middle), alive(newest)) == (404, 200, 200)
        # ...and what one router gave up is still known to another.
        still = one.post(
            "/mcp", json=message("ping", req_id=1), headers=with_session(owner, session_id)
        )
        assert still.status_code == 200


def test_over_http_every_call_is_made_as_its_own_user_inside_its_session_or_without_one(
    gateway: Gateway,
) -> None:
    seen: list[tuple[UserRecord, str | None, object]] = []

    def who_is_calling(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
        seen.append((ctx.actor, ctx.session_id, ctx.service))
        return {"user": ctx.actor.username}

    server = McpServer()
    server.register_tool(
        ToolSpec(
            name="who_is_calling",
            description="Says who is calling.",
            input_schema={"type": "object"},
            handler=who_is_calling,
        )
    )
    asked = calling("who_is_calling")
    with TestClient(bare(gateway, server=server)) as client:
        owner = bearer(gateway.owner)
        session_id = open_session(client, owner)
        for headers, user in (
            (with_session(owner, session_id), gateway.owner.user),
            (bearer(gateway.attacker), gateway.attacker.user),
        ):
            response = client.post("/mcp", json=asked, headers=headers)
            assert response.status_code == 200
            assert response.json()["result"]["structuredContent"] == {"user": user.username}

        # The console's cookie, with its header, is the third way a call names its user.
        with console_cookie(client, gateway.admin):
            response = client.post("/mcp", json=asked, headers=console(gateway.admin))
            assert response.status_code == 200
            assert response.json()["result"]["structuredContent"] == {"user": "admin"}
            without = console(gateway.admin, csrf=False)
            assert client.post("/mcp", json=asked, headers=without).status_code == 403

    assert seen == [
        (gateway.owner.user, session_id, gateway.service),
        (gateway.attacker.user, None, gateway.service),
        (gateway.admin.user, None, gateway.service),
    ]


def test_a_tool_that_takes_its_time_does_not_hold_up_the_gateway(gateway: Gateway) -> None:
    started = threading.Event()

    def take_time(ctx: McpContext, arguments: dict[str, Any]) -> dict[str, Any]:
        started.set()
        time.sleep(2.0)
        return {}

    server = McpServer()
    server.register_tool(
        ToolSpec(
            name="take_time",
            description="Takes its time.",
            input_schema={"type": "object"},
            handler=take_time,
        )
    )
    # One connection, so that every request below is served by the one event loop.
    with TestClient(bare(gateway, server=server)) as client:
        headers = bearer(gateway.owner)
        with ThreadPoolExecutor(max_workers=1) as pool:
            slow = pool.submit(
                client.post, "/mcp", json=calling("take_time", req_id=1), headers=headers
            )
            assert started.wait(timeout=60.0), "the slow tool was never called"
            began = time.perf_counter()
            quick = client.post("/mcp", json=message("ping", req_id=2), headers=headers)
            waited = time.perf_counter() - began
            assert slow.result(timeout=60.0).status_code == 200

    assert quick.status_code == 200
    # Not the two seconds the other call still had to run when this one was sent.
    assert waited < 1.5


def test_the_session_store_holds_when_sessions_open_and_close_at_the_same_time(
    gateway: Gateway,
) -> None:
    capacity, clients, rounds = 8, 8, 6
    application = bare(gateway, max_sessions=capacity)
    opened: list[str] = []
    guard = threading.Lock()
    unexpected: list[str] = []

    def one_client(number: int) -> None:
        with TestClient(application) as client:
            headers = bearer(gateway.owner)
            for at in range(rounds):
                begun = client.post("/mcp", json=initialize(), headers=headers)
                if begun.status_code != 200:
                    unexpected.append(f"client {number}: initialize answered {begun.status_code}")
                    continue
                session_id = begun.headers[SESSION_HEADER]
                with guard:
                    opened.append(session_id)
                used = client.post(
                    "/mcp",
                    json=message("ping", req_id=1),
                    headers=with_session(headers, session_id),
                )
                if used.status_code not in (200, 404):  # served, or given up as too old
                    unexpected.append(f"client {number}: ping answered {used.status_code}")
                if at == rounds - 1:
                    continue  # the last session of the client is left open, to be counted below
                ended = client.delete("/mcp", headers=with_session(headers, session_id))
                if ended.status_code not in (204, 404):  # ended, or given up as too old
                    unexpected.append(f"client {number}: delete answered {ended.status_code}")

    with ThreadPoolExecutor(max_workers=clients) as pool:
        for settled in [pool.submit(one_client, number) for number in range(clients)]:
            settled.result(timeout=CHILD_TIMEOUT_S)

    assert unexpected == []
    # Every session got an id of its own. Clients are each leaving one session open, so some are
    # alive at the end — and of the `clients * rounds` opened, no more than the capacity are.
    assert len(opened) == clients * rounds and len(set(opened)) == len(opened)
    owner = bearer(gateway.owner)
    with TestClient(application) as client:
        alive = [
            client.post(
                "/mcp", json=message("ping", req_id=1), headers=with_session(owner, session_id)
            ).status_code
            for session_id in opened
        ]
    assert set(alive) <= {200, 404} and 0 < alive.count(200) <= capacity
