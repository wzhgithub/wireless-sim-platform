"""The four prompts the MCP server ships (M2-T04), and the guide that goes with them, at the seams
an agent reaches.

The matrix: that the four prompts register under their names and nothing else does; that each
renders MCP messages from its arguments, needs the arguments it declares, ignores the ones it does
not declare and refuses what it cannot render; that no answer exceeds the context budget, whatever
the arguments; that a prompt names only tools that exist and fields the platform has; and that the
guide names every tool and every prompt and lists the tools of M3 among the tools of the server.

Nothing stands in for the server: every prompt is asked for through ``McpServer.handle_message``.
A prompt is text and asks the gateway for nothing, so the service of the context is an object that
fails the test if a prompt so much as reads it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

import wsim.contracts
from wsim.contracts import ConfidenceLevel, FailureReasonCode, enums, gateway_api, models, twin
from wsim.mcp import (
    DEFAULT_MAX_RESPONSE_BYTES,
    JSONRPC_INVALID_PARAMS,
    MIN_RESPONSE_BUDGET_BYTES,
    McpContext,
    McpServer,
    strict_json_text,
)
from wsim.mcp.prompts import register_builtin_prompts
from wsim.mcp.tools_scene import register_scene_tools
from wsim.mcp.tools_sim import register_sim_tools
from wsim.store.identity import UserRecord

#: The eleven discovery and scene tools, as the feature spec names them.
DISCOVERY_AND_SCENE: tuple[str, ...] = (
    "host_capabilities",
    "list_primitives",
    "list_venues",
    "list_constellations",
    "list_plugins",
    "list_scenes",
    "inspect_scene",
    "save_venue",
    "save_scene",
    "validate_scene",
    "edit_scene",
)

#: The eleven tools of simulation, coverage and twin analysis.
SIMULATION_AND_ANALYSIS: tuple[str, ...] = (
    "compute_coverage",
    "submit_simulation",
    "submit_experiment",
    "job_status",
    "wait_for_job",
    "calibrate_field",
    "compare_runs",
    "recommend_stations",
    "playback_query",
    "realtime_status",
    "open_in_viewport",
)

M2_TOOLS = DISCOVERY_AND_SCENE + SIMULATION_AND_ANALYSIS

#: The five tools of M3 (M3-T06), which the prompts of M2 do not offer; the guide lists them as
#: tools of the server.
M3_TOOLS = frozenset(
    {"assemble_scene", "create_twin_session", "experiment_detail", "import_venue", "map_walk_csv"}
)

#: Each prompt's arguments in the order it declares them, and whether each is required.
ARGUMENTS: dict[str, tuple[tuple[str, bool], ...]] = {
    "discover-and-plan": (("goal", False),),
    "run-and-compare": (("baseline_run_id", True), ("variant_goal", False)),
    "calibrate-venue": (("venue_id", True), ("asset_id", False)),
    "diagnose-link-failure": (("run_id", True), ("node_id", False)),
}

#: What an agent sends with each prompt. No value holds an underscore: the values are the
#: caller's text, and must not be mistaken below for a name the platform has.
GIVEN: dict[str, dict[str, str]] = {
    "discover-and-plan": {"goal": "show whether the AGVs of a factory keep their links"},
    "run-and-compare": {
        "baseline_run_id": "run-baseline-01",
        "variant_goal": "what a second station does to throughput",
    },
    "calibrate-venue": {"venue_id": "factory-demo", "asset_id": "walk-test-1"},
    "diagnose-link-failure": {"run_id": "run-baseline-01", "node_id": "agv-7"},
}

#: The tools each prompt walks through, in the order it walks them.
WALKS_THROUGH: dict[str, tuple[str, ...]] = {
    "discover-and-plan": (
        "host_capabilities",
        "list_primitives",
        "list_venues",
        "list_constellations",
        "list_plugins",
        "validate_scene",
    ),
    "run-and-compare": (
        "edit_scene",
        "submit_simulation",
        "submit_experiment",
        "wait_for_job",
        "compare_runs",
        "open_in_viewport",
    ),
    "calibrate-venue": (
        "inspect_scene",
        "compute_coverage",
        "calibrate_field",
        "recommend_stations",
    ),
    "diagnose-link-failure": ("playback_query",),
}

#: How large a prompt with ordinary arguments may be: no more than an eighth of the default
#: context budget, so that it reaches a caller whole whose budget is far smaller.
PROMPT_CEILING = DEFAULT_MAX_RESPONSE_BYTES // 8

#: The groups the guide lists the tools under, and the tools of each.
GROUPS = {
    "Discovery and scene": DISCOVERY_AND_SCENE,
    "Simulation, coverage and analysis": SIMULATION_AND_ANALYSIS,
}

GUIDE = Path(__file__).resolve().parents[2] / "docs" / "guide" / "agent-workflows.md"

ACTOR = UserRecord(
    user_id="usr-researcher",
    username="researcher",
    password_hash="x" * 64,
    is_admin=False,
    is_active=True,
    created_at="2026-12-28T00:00:00Z",
)


class _Unread:
    """Stands in for the gateway service: a prompt is rendered from its arguments alone, so the
    first thing a prompt reads from the service fails the test."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a prompt read {name!r} of the gateway service")


# ---------------------------------------------------------------------------
# Asking for a prompt
# ---------------------------------------------------------------------------

#: What a prompt that was cut to its budget carries beside its description and its messages.
CUT_KEYS = frozenset({"truncated", "omitted_items", "total_bytes", "original_bytes", "hint"})


def _server(max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> McpServer:
    """A fresh server with the built-in prompts registered and nothing else on it."""
    server = McpServer(max_response_bytes=max_response_bytes)
    register_builtin_prompts(server)
    return server


def _context(max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> McpContext:
    return McpContext(service=_Unread(), actor=ACTOR, max_response_bytes=max_response_bytes)


def _ask(name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    """The parameters of a ``prompts/get``; with ``arguments`` of ``None``, none are sent."""
    params: dict[str, Any] = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return params


def _answered(
    server: McpServer, params: dict[str, Any], ctx: McpContext | None = None
) -> dict[str, Any]:
    """The response to one ``prompts/get``, which every such request gets."""
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "prompts/get"}
    if params is not None:
        message["params"] = params
    response = server.handle_message(ctx or _context(), message)
    assert response is not None
    return response


def _rendered(
    name: str,
    arguments: dict[str, Any] | None,
    *,
    server: McpServer | None = None,
    ctx: McpContext | None = None,
) -> dict[str, Any]:
    """The prompt ``prompts/get`` answers; a refusal fails the test and shows what it was."""
    response = _answered(server or _server(), _ask(name, arguments), ctx)
    assert "result" in response, f"prompt {name!r} was refused: {response.get('error')}"
    payload: dict[str, Any] = response["result"]
    return payload


def _refused(name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    """The error of a ``prompts/get`` that was refused; a rendering fails the test.

    The same prompt is first asked for with arguments that render it, so that a refusal is about
    the arguments sent and not about the prompt being unknown, which is refused alike.
    """
    server = _server()
    assert "result" in _answered(server, _ask(name, GIVEN[name])), f"prompt {name!r} is not served"
    response = _answered(server, _ask(name, arguments))
    assert "error" in response, f"prompt {name!r} was rendered: {response.get('result')}"
    error: dict[str, Any] = response["error"]
    return error


def _required_only(name: str) -> dict[str, str]:
    return {argument: GIVEN[name][argument] for argument, required in ARGUMENTS[name] if required}


def _texts(payload: dict[str, Any]) -> list[str]:
    """The text of each message, once the payload is checked to be a prompt as MCP writes one."""
    assert {"description", "messages"} <= set(payload) <= {"description", "messages"} | CUT_KEYS
    assert isinstance(payload["description"], str) and payload["description"].strip()
    messages = payload["messages"]
    assert isinstance(messages, list)
    texts: list[str] = []
    for message in messages:
        assert isinstance(message, dict) and set(message) == {"role", "content"}
        assert message["role"] == "user"
        content = message["content"]
        assert isinstance(content, dict) and set(content) == {"type", "text"}
        assert content["type"] == "text"
        text = content["text"]
        assert isinstance(text, str) and text.strip()
        texts.append(text)
    return texts


def _bytes(value: Any) -> int:
    """What a budget is measured in: compact UTF-8 JSON under the strictest rules."""
    return len(strict_json_text(value).encode("utf-8"))


# ---------------------------------------------------------------------------
# Registering
# ---------------------------------------------------------------------------


def test_the_four_prompts_are_registered_under_their_names_and_nothing_else_is() -> None:
    assert McpServer().list_prompts() == []
    server = _server()
    prompts = server.list_prompts()
    assert [prompt["name"] for prompt in prompts] == sorted(ARGUMENTS)
    assert server.list_prompts() == prompts  # read again, in the same order
    listing: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "prompts/list"}
    response = server.handle_message(_context(), listing)
    assert response == {"jsonrpc": "2.0", "id": 1, "result": {"prompts": prompts}}
    assert _answered(server, {"name": "no-such-prompt"})["error"]["code"] == JSONRPC_INVALID_PARAMS


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_each_prompt_declares_the_arguments_it_reads_and_whether_each_is_required(
    name: str,
) -> None:
    prompts = _server().list_prompts()
    assert len({prompt["description"] for prompt in prompts}) == len(prompts)
    prompt = next(prompt for prompt in prompts if prompt["name"] == name)
    assert set(prompt) == {"name", "description", "arguments"}
    assert prompt["description"].strip()
    declared = [(argument["name"], argument["required"]) for argument in prompt["arguments"]]
    assert declared == list(ARGUMENTS[name])
    for argument in prompt["arguments"]:
        assert set(argument) == {"name", "description", "required"}
        assert argument["description"].strip()


def test_registering_the_prompts_again_is_refused_and_changes_nothing() -> None:
    server = _server()
    before = server.list_prompts()
    with pytest.raises(ValueError):
        register_builtin_prompts(server)
    assert server.list_prompts() == before


def test_two_servers_render_the_same_arguments_alike_whatever_was_asked_of_the_other() -> None:
    first, second = _server(), _server()
    assert second.list_prompts() == first.list_prompts()
    for name in sorted(ARGUMENTS):
        for arguments in (
            _required_only(name),
            GIVEN[name],
            {**_required_only(name), "unheard_of": "x"},
        ):
            alike = _rendered(name, arguments, server=first)
            # What else either server is asked in between reaches the other, and is not kept.
            _rendered(name, GIVEN[name], server=second)
            _rendered(name, _required_only(name), server=first)
            assert _rendered(name, arguments, server=second) == alike
            assert _rendered(name, arguments, server=first) == alike


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_a_prompt_renders_messages_for_a_model_with_its_arguments_in_the_first(name: str) -> None:
    server = _server()
    listed = {prompt["name"]: prompt for prompt in server.list_prompts()}.get(name)
    assert listed is not None, f"prompt {name!r} is not registered"
    payload = _rendered(name, GIVEN[name], server=server)
    assert set(payload) == {"description", "messages"}
    assert payload["description"] == listed["description"]
    texts = _texts(payload)
    assert len(texts) >= 2  # the ask and its steps, then how to read the answers
    assert len(set(texts)) == len(texts)
    # The first message alone is a prompt: what is asked, and where to start.
    for value in GIVEN[name].values():
        assert value in texts[0]
    assert WALKS_THROUGH[name][0] in texts[0]


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_a_prompt_renders_without_its_optional_argument_and_says_what_it_takes_instead(
    name: str,
) -> None:
    payload = _rendered(name, _required_only(name))
    assert set(payload) == {"description", "messages"}
    texts = _texts(payload)
    assert all("{" not in text and "None" not in text for text in texts)
    optional = [argument for argument, required in ARGUMENTS[name] if not required]
    if optional:
        with_it = _texts(_rendered(name, GIVEN[name]))
        assert with_it != texts
        assert GIVEN[name][optional[0]] in with_it[0]


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_an_argument_a_prompt_does_not_declare_is_ignored_and_never_echoed(name: str) -> None:
    declared = {argument for argument, _required in ARGUMENTS[name]}
    # A name no prompt declares, names another prompt declares and this one does not, and
    # values that say nothing.
    extras = {"unheard_of": "anything at all", "session_id": " ", "bundle_id": ""}
    others = {other for others in ARGUMENTS.values() for other, _required in others} - declared
    for argument in sorted(others):
        extras[argument] = f"a value for {argument}"
    expected = _rendered(name, GIVEN[name])
    rendered = "\n".join(_texts(expected))
    for value in extras.values():
        assert not value.strip() or value not in rendered
    assert _rendered(name, {**GIVEN[name], **extras}) == expected


# ---------------------------------------------------------------------------
# Refusing what cannot be rendered
# ---------------------------------------------------------------------------

MISSING = [
    pytest.param("run-and-compare", {}, "baseline_run_id", id="nothing"),
    pytest.param(
        "run-and-compare",
        {"variant_goal": "more throughput"},
        "baseline_run_id",
        id="only-the-optional-argument",
    ),
    pytest.param("calibrate-venue", {}, "venue_id", id="nothing"),
    pytest.param(
        "calibrate-venue", {"asset_id": "walk-test-1"}, "venue_id", id="only-the-optional"
    ),
    pytest.param("diagnose-link-failure", {}, "run_id", id="nothing"),
    pytest.param("diagnose-link-failure", {"node_id": "agv-7"}, "run_id", id="only-the-optional"),
]


@pytest.mark.parametrize(("name", "arguments", "missing"), MISSING)
def test_a_prompt_asked_for_without_a_required_argument_is_refused_and_names_it(
    name: str, arguments: dict[str, str], missing: str
) -> None:
    server = _server()
    for sent in (None, arguments):  # with no arguments at all, and with the others only
        response = _answered(server, _ask(name, sent))
        assert response["id"] == 1
        assert response["error"]["code"] == JSONRPC_INVALID_PARAMS
        assert missing in response["error"]["message"]
        assert "result" not in response


REQUIRED = [
    pytest.param("run-and-compare", "baseline_run_id"),
    pytest.param("calibrate-venue", "venue_id"),
    pytest.param("diagnose-link-failure", "run_id"),
]
BLANKS = [
    pytest.param("", id="empty"),
    pytest.param("   ", id="blank"),
    pytest.param("\t\n", id="whitespace"),
]


@pytest.mark.parametrize("blank", BLANKS)
@pytest.mark.parametrize(("name", "argument"), REQUIRED)
def test_a_required_argument_that_says_nothing_is_refused_by_name(
    name: str, argument: str, blank: str
) -> None:
    error = _refused(name, {argument: blank})
    assert error["code"] == JSONRPC_INVALID_PARAMS
    assert argument in error["message"]
    assert error["data"]["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert error["data"]["http_status"] == 400


NOT_TEXT = [
    pytest.param(7, id="number"),
    pytest.param(True, id="boolean"),
    pytest.param(None, id="null"),
    pytest.param(["campus"], id="array"),
    pytest.param({"nested": "campus"}, id="object"),
]


@pytest.mark.parametrize("value", NOT_TEXT)
def test_an_argument_that_is_not_text_is_refused(value: Any) -> None:
    error = _refused("calibrate-venue", {"venue_id": value})
    assert error["code"] == JSONRPC_INVALID_PARAMS


NOT_UTF8 = [
    pytest.param("\ud800", id="lone-surrogate"),
    pytest.param("campus\udfff", id="surrogate-at-the-end"),
]


@pytest.mark.parametrize("value", NOT_UTF8)
def test_an_argument_that_is_not_utf8_text_is_refused_and_never_an_internal_error(
    value: str,
) -> None:
    error = _refused("discover-and-plan", {"goal": value})
    assert error["code"] == JSONRPC_INVALID_PARAMS
    assert error["data"]["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert error["data"]["http_status"] == 400
    assert "Internal" not in error["message"]
    # The refusal itself is text that can be sent, and does not carry the value back.
    text = strict_json_text(error).encode("utf-8").decode("utf-8")
    assert value not in text


OPTIONAL = [
    pytest.param("run-and-compare", "variant_goal"),
    pytest.param("calibrate-venue", "asset_id"),
    pytest.param("diagnose-link-failure", "node_id"),
]


@pytest.mark.parametrize(("name", "argument"), OPTIONAL)
def test_an_optional_argument_that_says_nothing_counts_as_one_left_out(
    name: str, argument: str
) -> None:
    assert _rendered(name, {**_required_only(name), argument: "  "}) == _rendered(
        name, _required_only(name)
    )


# ---------------------------------------------------------------------------
# The context budget
# ---------------------------------------------------------------------------

BUDGETS = [
    pytest.param(MIN_RESPONSE_BUDGET_BYTES, id="smallest"),
    pytest.param(512, id="512"),
    pytest.param(1024, id="1024"),
    pytest.param(2048, id="2048"),
    pytest.param(4096, id="4096"),
    pytest.param(PROMPT_CEILING, id="eighth-of-the-default"),
    pytest.param(DEFAULT_MAX_RESPONSE_BYTES, id="default"),
]


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_a_prompt_with_ordinary_arguments_is_sent_whole_and_takes_little_of_the_budget(
    name: str,
) -> None:
    payload = _rendered(name, GIVEN[name])
    assert set(payload) == {"description", "messages"}
    assert _bytes(payload) <= PROMPT_CEILING


@pytest.mark.parametrize("budget", BUDGETS)
@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_whatever_the_budget_a_prompt_comes_back_whole_or_as_its_first_messages(
    name: str, budget: int
) -> None:
    whole = _rendered(name, GIVEN[name])
    assert set(whole) == {"description", "messages"}
    payload = _rendered(name, GIVEN[name], ctx=_context(budget))
    assert _bytes(payload) <= budget
    assert json.loads(strict_json_text(payload)) == payload
    texts = _texts(payload)
    assert texts == _texts(whole)[: len(texts)]  # the first messages, each sent whole
    if len(texts) == len(_texts(whole)):
        assert payload == whole  # nothing was cut, and nothing says anything was
    else:
        assert payload["truncated"] is True


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_a_budget_that_cannot_hold_a_whole_prompt_still_leaves_the_first_message(name: str) -> None:
    whole = _texts(_rendered(name, GIVEN[name]))
    partial: list[int] = []
    for budget in range(MIN_RESPONSE_BUDGET_BYTES, PROMPT_CEILING, 16):
        texts = _texts(_rendered(name, GIVEN[name], ctx=_context(budget)))
        if 0 < len(texts) < len(whole):
            partial.append(budget)
    assert partial, "no budget leaves part of the prompt"
    # At the smallest of them the first message is there, and carries the ask.
    texts = _texts(_rendered(name, GIVEN[name], ctx=_context(partial[0])))
    assert texts == whole[:1]
    for value in GIVEN[name].values():
        assert value in texts[0]


HUGE = [
    pytest.param("x" * 70_000, id="long-text"),
    pytest.param("测" * 30_000, id="wide-characters"),
    pytest.param('"\\"' * 20_000, id="characters-escaped-in-json"),
]


@pytest.mark.parametrize("text", HUGE)
@pytest.mark.parametrize(
    ("name", "argument"),
    [
        pytest.param("discover-and-plan", "goal", id="discover-and-plan"),
        pytest.param("diagnose-link-failure", "node_id", id="diagnose-link-failure"),
    ],
)
def test_an_argument_too_large_for_the_budget_cuts_the_prompt_and_never_the_protocol(
    name: str, argument: str, text: str
) -> None:
    payload = _rendered(name, {**_required_only(name), argument: text})
    assert _bytes(payload) <= DEFAULT_MAX_RESPONSE_BYTES
    assert payload["truncated"] is True
    assert json.loads(strict_json_text(payload)) == payload
    _texts(payload)


def test_the_servers_own_cap_bounds_what_a_caller_with_a_larger_budget_receives() -> None:
    asked = GIVEN["calibrate-venue"]
    whole = _texts(_rendered("calibrate-venue", asked))
    payload = _rendered("calibrate-venue", asked, server=_server(max_response_bytes=1024))
    assert _bytes(payload) <= 1024
    texts = _texts(payload)
    assert texts == whole[: len(texts)]
    assert payload["truncated"] is True


# ---------------------------------------------------------------------------
# What a prompt names
# ---------------------------------------------------------------------------

#: A name written as the platform writes its own: lower case, with an underscore.
IDENTIFIER = re.compile(r"(?<![A-Za-z0-9_])[a-z][a-z0-9]*(?:_[a-z0-9]+)+(?![A-Za-z0-9_])")

#: The names with an underscore that the prompts write besides the tools': the fields an agent
#: reads in an answer or sends in a request. One test holds the prompts to this list and nothing
#: outside it, and the next checks that every name on it is one the platform really has.
FIELD_NAMES = frozenset(
    {
        "asset_id",
        "asset_version",
        "base_run_id",
        "baseline_run_id",
        "bounds_m",
        "candidate_station_ids",
        "confidence_level",
        "corrected_field_id",
        "delta_patch",
        "duration_s",
        "edit_seq",
        "edit_time_s",
        "effective_sinr_db",
        "engine_backend",
        "error_code",
        "extrapolated_or_fallback",
        "failure_reason",
        "field_id",
        "frame_count",
        "from_idx",
        "has_live_site",
        "held_out_mae_db",
        "held_out_rmse_db",
        "http_status",
        "hybrid_calibrated",
        "idempotency_key",
        "include_schemas",
        "interference_dbm",
        "job_id",
        "locked_node_ids",
        "locked_obstacle_ids",
        "lost_packets",
        "measured_walk",
        "measured_replay",
        "model_assumption",
        "next_from_idx",
        "node_id",
        "noise_dbm",
        "position_m",
        "precomputed_fields",
        "queue_depth",
        "ray_field",
        "rsrp_dbm",
        "run_count",
        "run_ids",
        "rx_power_dbm",
        "serving_node_id",
        "session_id",
        "sinr_db",
        "site_boundary",
        "step_m",
        "target_id",
        "target_ref_id",
        "timed_out",
        "timeout_s",
        "uncalibrated_mae_db",
        "uncalibrated_rmse_db",
        "url_path",
        "venue_id",
        "window_idx",
        "window_ms",
    }
)

#: Keys an answer carries that no contract names: two of a tool's answer and one of the error
#: envelope the server writes around a platform error.
ANSWER_KEYS = frozenset({"http_status", "timed_out", "url_path"})


def _identifiers(name: str) -> set[str]:
    """Every name with an underscore the prompt ``name`` writes: in its description, and in its
    messages rendered with every argument and with the required ones alone."""
    server = _server()
    found: set[str] = set()
    described = next(prompt for prompt in server.list_prompts() if prompt["name"] == name)
    found.update(IDENTIFIER.findall(described["description"]))
    for arguments in (GIVEN[name], _required_only(name)):
        rendered = "\n".join(_texts(_rendered(name, arguments, server=server)))
        found.update(IDENTIFIER.findall(rendered))
    return found


def _named_in(schema: dict[str, Any]) -> Iterator[str]:
    """Every property name and every allowed value a JSON Schema holds, at whatever depth."""
    properties = schema.get("properties")
    if isinstance(properties, dict):
        yield from properties
    allowed = schema.get("enum")
    if isinstance(allowed, list):
        yield from (item for item in allowed if isinstance(item, str))
    for value in schema.values():
        if isinstance(value, dict):
            yield from _named_in(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    yield from _named_in(item)


def _platform_names() -> set[str]:
    """Every name with an underscore the platform has: of a contract's fields and allowed values,
    of a tool's input, and of a prompt's arguments; beside the keys of the answers of the tools."""
    modules = (wsim.contracts, models, enums, twin, gateway_api)
    names: set[str] = set(ANSWER_KEYS)
    for module in modules:
        for obj in vars(module).values():
            if isinstance(obj, type) and issubclass(obj, BaseModel) and obj is not BaseModel:
                names.update(_named_in(obj.model_json_schema()))
    tools = McpServer()
    register_scene_tools(tools)
    register_sim_tools(tools)
    for tool in tools.list_tools():
        names.update(_named_in(tool["inputSchema"]))
    for prompt in _server().list_prompts():
        names.update(argument["name"] for argument in prompt["arguments"])
    return names


def test_the_twenty_two_tools_named_here_are_the_ones_the_tool_modules_register() -> None:
    server = McpServer()
    register_scene_tools(server)
    register_sim_tools(server)
    assert sorted(tool["name"] for tool in server.list_tools()) == sorted(M2_TOOLS)
    assert len(M2_TOOLS) == len(set(M2_TOOLS)) == 22


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_a_prompt_names_only_the_tools_that_exist_and_the_fields_the_platform_has(
    name: str,
) -> None:
    identifiers = _identifiers(name)
    tools = identifiers & set(M2_TOOLS)
    assert set(WALKS_THROUGH[name]) <= tools
    assert identifiers - set(M2_TOOLS) <= FIELD_NAMES
    assert not identifiers & M3_TOOLS


def test_the_field_names_the_prompts_may_write_are_real_and_are_all_used() -> None:
    assert _platform_names() >= FIELD_NAMES
    # The list is nothing more than what the prompts write: no name outlives its last use.
    written: set[str] = set()
    for name in ARGUMENTS:
        written |= _identifiers(name) - set(M2_TOOLS)
    assert written == FIELD_NAMES


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_each_prompt_walks_through_its_tools_in_the_order_it_names_them(name: str) -> None:
    text = "\n".join(_texts(_rendered(name, GIVEN[name])))
    positions = []
    for tool in WALKS_THROUGH[name]:
        assert tool in text, f"{name} does not name {tool}"
        positions.append(text.index(tool))
    assert positions == sorted(set(positions))  # each named, each once in a new place, in order
    if name == "diagnose-link-failure":
        assert text.count("playback_query") >= 3  # once for each tier of the playback
        tiers = [text.index(f"mode={mode}") for mode in ("meta", "frames", "detail")]
        assert tiers == sorted(tiers)
        assert all(text.rfind("playback_query", 0, at) != -1 for at in tiers)
        assert "at most 20" in text


@pytest.mark.parametrize("name", sorted(ARGUMENTS))
def test_each_prompt_carries_what_an_agent_must_know_before_it_changes_anything(name: str) -> None:
    text = "\n".join(_texts(_rendered(name, GIVEN[name])))
    assert "Live Site" in text
    assert "403 SITE_BOUNDARY_LOCKED" in text
    assert "isError" in text and "truncated" in text
    assert "404" in text


def test_the_diagnosis_keeps_the_radio_path_apart_from_the_link_and_names_every_reason() -> None:
    text = "\n".join(_texts(_rendered("diagnose-link-failure", GIVEN["diagnose-link-failure"])))
    codes = [code.value for code in FailureReasonCode]
    assert sorted(code for group in FAILURE_CLASSES for code in group) == sorted(codes)

    # Each reason is classified once, and reasons of one class share a line that no reason of
    # another class is written on.
    line_of: dict[str, int] = {}
    for number, line in enumerate(text.split("\n")):
        for code in codes:
            if re.search(rf"(?<![A-Z0-9_]){code}(?![A-Z0-9_])", line):
                assert code not in line_of, f"{code} is classified twice"
                line_of[code] = number
    assert sorted(line_of) == sorted(codes)
    lines_of_classes = [{line_of[code] for code in group} for group in FAILURE_CLASSES]
    assert all(len(lines) == 1 for lines in lines_of_classes)
    assert len({next(iter(lines)) for lines in lines_of_classes}) == len(FAILURE_CLASSES)

    radio = next(line for line in text.split("\n") if "HEADER_SYNC_FAILED" in line)
    assert "Unified Per-Packet Adjudication Chain" in radio
    assert "Data Origin" in text and "ADR-0006" in text


@pytest.mark.parametrize("name", ["calibrate-venue", "diagnose-link-failure"])
def test_a_prompt_that_reports_numbers_says_how_far_each_may_be_trusted(name: str) -> None:
    text = "\n".join(_texts(_rendered(name, GIVEN[name])))
    assert "confidence_level" in text
    for level in ConfidenceLevel:
        assert level.value in text


#: How the failure reasons divide, as the contract's own enumeration divides them: the Unified
#: Per-Packet Adjudication Chain decides the first; the second never reaches it.
FAILURE_CLASSES = (
    ("HEADER_SYNC_FAILED", "LOW_SINR", "CRC_FAILED", "JAMMING_DOMINANT"),
    (
        "UNREGISTERED",
        "NO_ROUTE",
        "NO_SLOT",
        "HALF_DUPLEX_BLOCKED",
        "LINK_OUTAGE",
        "NODE_FAILED",
    ),
    ("DATA_GAP_UNAVAILABLE", "CONTROL_TIMEOUT_FALLBACK"),
)


# ---------------------------------------------------------------------------
# The guide
# ---------------------------------------------------------------------------

#: A row of a table whose first cell is one name written as the platform writes a tool's. The
#: guide lists a tool in no other way; a prompt's name has a hyphen and makes no such row.
ROW = re.compile(r"(?m)^\| `([a-z][a-z0-9]*(?:_[a-z0-9]+)+)` \|")
HEADING = re.compile(r"(?m)^(#{1,6}) (.+?)\s*$")

#: What the guide was written to state, each of it in so many words.
STATED = (
    "wsim mcp serve --transport stdio",
    "WSIM_GATEWAY_TOKEN",
    "stdout",
    "stderr",
    "POST /mcp",
    "GET /mcp",
    "DELETE /mcp",
    "Bearer",
    "X-CSRF-Token",
    "Mcp-Session-Id",
    "404",
    "RESOURCE_NOT_FOUND",
    "403",
    "SITE_BOUNDARY_LOCKED",
    "60",
    "65536",
    "truncated",
)


def _guide() -> str:
    assert GUIDE.is_file(), f"{GUIDE} does not exist"
    return GUIDE.read_text(encoding="utf-8")


def _sections(text: str) -> dict[str, str]:
    """The text of each titled section of ``text``, from its heading to the next heading of its
    own level or above."""
    marks = [
        (match.start(), len(match.group(1)), match.group(2)) for match in HEADING.finditer(text)
    ]
    sections: dict[str, str] = {}
    for index, (start, level, title) in enumerate(marks):
        end = next((at for at, other, _title in marks[index + 1 :] if other <= level), len(text))
        sections[title] = text[start:end]
    return sections


def test_the_guide_lists_each_group_of_tools_once_under_a_heading_of_its_own() -> None:
    text = _guide()
    sections = _sections(text)
    # Under the heading of its group, each tool has one row, and only the tools of the group do.
    for group, tools in GROUPS.items():
        titled = [title for title in sections if group in title]
        assert len(titled) == 1, f"{group!r} is not the name of one heading: {titled}"
        assert ROW.findall(sections[titled[0]]) == list(tools)


def test_the_guide_lists_every_prompt_with_its_arguments_under_one_heading() -> None:
    sections = _sections(_guide())
    titled = [title for title in sections if "Prompt" in title]
    assert len(titled) == 1, titled
    listed = sections[titled[0]]
    for name, arguments in ARGUMENTS.items():
        assert re.search(rf"(?m)^\| `{re.escape(name)}` \|", listed), f"{name} has no row"
        for argument, required in arguments:
            how = "required" if required else "optional"
            assert f"`{argument}` ({how})" in listed, f"{argument} is not said to be {how}"


def test_the_guide_gives_three_workflows_that_between_them_start_from_every_prompt() -> None:
    sections = _sections(_guide())
    workflows = [title for title in sections if title.startswith("Three workflows")]
    assert len(workflows) == 1, workflows
    inside = _sections(sections[workflows[0]])
    recipes = {title: body for title, body in inside.items() if title != workflows[0]}
    assert len(recipes) == 3, list(recipes)
    started_from: set[str] = set()
    for title, body in recipes.items():
        started_from |= {name for name in ARGUMENTS if name in title or name in body}
    assert started_from == set(ARGUMENTS)


@pytest.mark.parametrize("stated", STATED)
def test_the_guide_states_what_it_was_written_to_state(stated: str) -> None:
    assert stated in _guide()


def test_the_guide_lists_the_tools_m3_brought_as_tools_of_the_server() -> None:
    """The five tools of M3 are tools the server offers: the guide lists them together, in the
    group of the real-scene tools."""
    sections = _sections(_guide())
    titled = [title for title in sections if "Real-scene" in title]
    assert len(titled) == 1, titled
    assert set(ROW.findall(sections[titled[0]])) == M3_TOOLS
