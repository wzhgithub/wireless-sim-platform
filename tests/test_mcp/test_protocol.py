"""The six properties of the MCP protocol core (M2-T01), checked at its public seams.

The matrix: what a message must be to be read and answered; how the protocol version is
negotiated; what a failed tool tells the caller and what it never does; and the context
budget — that every answer is strict JSON inside its budget, whatever shape, size, script or
nesting its payload has, and that nothing is dropped that would have fitted.
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from enum import IntEnum, StrEnum
from typing import Any, cast

import pytest
from pydantic import BaseModel

from wsim.contracts import (
    ControlTimeoutError,
    EngineUnavailableError,
    ForbiddenError,
    IdempotencyConflictError,
    ResourceNotFoundError,
    SchemaValidationError,
    SemanticValidationError,
    SiteBoundaryLockedError,
    UnauthenticatedError,
    WsimError,
)
from wsim.mcp import protocol
from wsim.mcp.protocol import (
    DEFAULT_MAX_RESPONSE_BYTES,
    INTERNAL_ERROR_CODE,
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    MIN_RESPONSE_BUDGET_BYTES,
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    JsonRpcProtocolError,
    ToolOutputError,
    error_hint,
    format_tool_error,
    jsonrpc_error,
    jsonrpc_result,
    negotiate_protocol_version,
    parse_jsonrpc_message,
    strict_json_text,
    to_json_safe,
    truncate_for_context,
    validate_jsonrpc_request,
)
from wsim.mcp.registry import McpContext, McpServer, PromptSpec, ToolSpec
from wsim.store.identity import UserRecord

#: The platform codes a caller can act on without guessing. Each has a hint of its own.
HINTED_CODES = (
    "SCHEMA_VALIDATION_ERROR",
    "SEMANTIC_VALIDATION_ERROR",
    "RESOURCE_NOT_FOUND",
    "UNAUTHENTICATED",
    "FORBIDDEN",
    "SITE_BOUNDARY_LOCKED",
    "IDEMPOTENCY_CONFLICT",
    "ENGINE_UNAVAILABLE",
    "CONTROL_TIMEOUT",
)


def _json_bytes(value: Any) -> bytes:
    """The size a budget is measured in: compact UTF-8 JSON under the strictest rules."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return text.encode("utf-8")


# ---------------------------------------------------------------------------
# State and refusal: what a message must be to be read
# ---------------------------------------------------------------------------

NOT_JSON = [
    pytest.param("", id="empty"),
    pytest.param("   ", id="blank"),
    pytest.param("{", id="cut-object"),
    pytest.param('{"jsonrpc": "2.0", "id": 1,} and then prose', id="trailing-text"),
    pytest.param('\ufeff{"jsonrpc": "2.0"}', id="byte-order-mark"),
]


@pytest.mark.parametrize("text", NOT_JSON)
def test_text_that_is_not_json_is_a_parse_error(text: str) -> None:
    with pytest.raises(JsonRpcProtocolError) as caught:
        parse_jsonrpc_message(text)
    assert caught.value.code == JSONRPC_PARSE_ERROR
    assert caught.value.req_id is None


#: A well-formed request whose one parameter is a number too large for a finite float.
_TOO_LARGE = '{"jsonrpc":"2.0","id":1,"method":"ping","params":{"gain_db":1e999}}'
#: The same request with a constant JSON does not define.
_NAN = '{"jsonrpc":"2.0","id":1,"method":"ping","params":{"gain_db":NaN}}'

NOT_FINITE = [
    pytest.param("NaN", id="nan"),
    pytest.param("Infinity", id="infinity"),
    pytest.param("-Infinity", id="negative-infinity"),
    pytest.param(_NAN, id="nested-in-a-request"),
    pytest.param(_TOO_LARGE, id="too-large-for-a-float"),
]


@pytest.mark.parametrize("text", NOT_FINITE)
def test_a_number_that_is_not_finite_is_refused_before_it_is_read(text: str) -> None:
    """Refused as unreadable (``-32700``), not as a bad request: it is not JSON at all."""
    with pytest.raises(JsonRpcProtocolError) as caught:
        parse_jsonrpc_message(text)
    assert caught.value.code == JSONRPC_PARSE_ERROR


def test_bytes_that_are_not_utf8_are_a_parse_error() -> None:
    with pytest.raises(JsonRpcProtocolError) as caught:
        parse_jsonrpc_message(b"\xff\xfe\x00")
    assert caught.value.code == JSONRPC_PARSE_ERROR


@pytest.mark.parametrize("raw", [None, 7, [1], {"jsonrpc": "2.0"}])
def test_input_that_is_neither_text_nor_bytes_is_a_parse_error(raw: Any) -> None:
    with pytest.raises(JsonRpcProtocolError) as caught:
        parse_jsonrpc_message(cast("str | bytes", raw))
    assert caught.value.code == JSONRPC_PARSE_ERROR


def test_an_object_key_given_twice_is_refused_rather_than_silently_kept_once() -> None:
    for text in ('{"jsonrpc":"2.0","id":1,"id":2,"method":"ping"}', '{"a":{"b":1,"b":2}}'):
        with pytest.raises(JsonRpcProtocolError) as caught:
            parse_jsonrpc_message(text)
        assert caught.value.code == JSONRPC_PARSE_ERROR


def test_a_request_is_read_alike_from_text_and_from_bytes_in_any_script() -> None:
    request = {
        "jsonrpc": "2.0",
        "id": "调用-1",
        "method": "tools/call",
        "params": {"name": "inspect_scene", "arguments": {"scene_id": "校园-📡"}},
    }
    text = json.dumps(request, ensure_ascii=False)
    assert parse_jsonrpc_message(text) == request
    assert parse_jsonrpc_message(text.encode("utf-8")) == request


def test_a_value_that_parses_but_breaks_the_envelope_is_answered_with_that_code() -> None:
    with pytest.raises(JsonRpcProtocolError) as caught:
        parse_jsonrpc_message("[1, 2]")
    assert (caught.value.code, caught.value.req_id) == (JSONRPC_INVALID_REQUEST, None)
    with pytest.raises(JsonRpcProtocolError) as caught:
        parse_jsonrpc_message('{"jsonrpc":"2.0","id":7,"method":"ping","params":[]}')
    assert (caught.value.code, caught.value.req_id) == (JSONRPC_INVALID_PARAMS, 7)


@pytest.mark.parametrize("payload", [[], "x", 1, None, True])
def test_a_message_that_is_not_an_object_is_an_invalid_request(payload: Any) -> None:
    with pytest.raises(JsonRpcProtocolError) as caught:
        validate_jsonrpc_request(payload)
    assert (caught.value.code, caught.value.req_id) == (JSONRPC_INVALID_REQUEST, None)


@pytest.mark.parametrize(
    "member",
    [
        pytest.param({"jsonrpc": "1.0"}, id="old-version"),
        pytest.param({"jsonrpc": "2"}, id="short-version"),
        pytest.param({"jsonrpc": 2.0}, id="version-as-number"),
        pytest.param({}, id="no-version"),
    ],
)
def test_a_message_of_another_jsonrpc_version_is_an_invalid_request(
    member: dict[str, Any],
) -> None:
    with pytest.raises(JsonRpcProtocolError) as caught:
        validate_jsonrpc_request({"id": 5, "method": "ping", **member})
    assert (caught.value.code, caught.value.req_id) == (JSONRPC_INVALID_REQUEST, 5)


@pytest.mark.parametrize(
    "member",
    [
        pytest.param({}, id="absent"),
        pytest.param({"method": ""}, id="empty"),
        pytest.param({"method": 1}, id="number"),
        pytest.param({"method": None}, id="null"),
        pytest.param({"method": ["ping"]}, id="array"),
    ],
)
def test_a_method_that_is_not_a_non_empty_string_is_an_invalid_request(
    member: dict[str, Any],
) -> None:
    with pytest.raises(JsonRpcProtocolError) as caught:
        validate_jsonrpc_request({"jsonrpc": "2.0", "id": 5, **member})
    assert (caught.value.code, caught.value.req_id) == (JSONRPC_INVALID_REQUEST, 5)


@pytest.mark.parametrize("params", [[], "x", 1, None, True])
def test_params_that_are_not_an_object_are_invalid_params(params: Any) -> None:
    message = {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": params}
    with pytest.raises(JsonRpcProtocolError) as caught:
        validate_jsonrpc_request(message)
    assert (caught.value.code, caught.value.req_id) == (JSONRPC_INVALID_PARAMS, 5)


@pytest.mark.parametrize("req_id", [True, False, 1.5, 1.0, None, [], {}])
def test_an_id_that_is_neither_text_nor_an_integer_is_an_invalid_request(req_id: Any) -> None:
    message = {"jsonrpc": "2.0", "id": req_id, "method": "ping"}
    with pytest.raises(JsonRpcProtocolError) as caught:
        validate_jsonrpc_request(message)
    assert (caught.value.code, caught.value.req_id) == (JSONRPC_INVALID_REQUEST, None)


@pytest.mark.parametrize("req_id", [0, 7, -3, 10**30, "", "call-1", "调用-📡"])
def test_a_request_gives_its_method_params_and_id_back_unchanged(req_id: str | int) -> None:
    params = {"name": "inspect_scene", "arguments": {"scene_id": "校园"}}
    message = {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params}
    before = copy.deepcopy(message)
    assert validate_jsonrpc_request(message) == ("tools/call", params, req_id, False)
    assert message == before


def test_a_message_without_an_id_is_a_notification_and_a_null_id_is_not_one() -> None:
    notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert validate_jsonrpc_request(notification) == ("notifications/initialized", {}, None, True)
    with pytest.raises(JsonRpcProtocolError) as caught:
        validate_jsonrpc_request({"jsonrpc": "2.0", "id": None, "method": "ping"})
    assert caught.value.code == JSONRPC_INVALID_REQUEST


# ---------------------------------------------------------------------------
# Transitions: the protocol version, and the two response shapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("requested", "expected"),
    [
        pytest.param("2025-03-26", "2025-03-26", id="current"),
        pytest.param("2024-11-05", "2024-11-05", id="earlier"),
        pytest.param("2099-01-01", PROTOCOL_VERSION, id="unknown"),
        pytest.param("", PROTOCOL_VERSION, id="empty"),
        pytest.param(None, PROTOCOL_VERSION, id="absent"),
    ],
)
def test_the_protocol_version_is_the_one_asked_for_when_it_is_supported(
    requested: str | None, expected: str
) -> None:
    assert negotiate_protocol_version(requested) == expected


def test_every_supported_version_is_answered_and_the_default_is_one_of_them() -> None:
    assert PROTOCOL_VERSION in SUPPORTED_PROTOCOL_VERSIONS
    for version in SUPPORTED_PROTOCOL_VERSIONS:
        assert negotiate_protocol_version(version) == version


def test_a_result_response_echoes_the_id_and_carries_the_result() -> None:
    assert jsonrpc_result(7, {"ok": True}) == {"jsonrpc": "2.0", "id": 7, "result": {"ok": True}}
    assert jsonrpc_result("call-1", {}) == {"jsonrpc": "2.0", "id": "call-1", "result": {}}


def test_an_error_response_carries_data_only_when_it_has_one() -> None:
    assert jsonrpc_error(None, JSONRPC_PARSE_ERROR, "Parse error") == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": JSONRPC_PARSE_ERROR, "message": "Parse error"},
    }
    assert jsonrpc_error(7, JSONRPC_INVALID_PARAMS, "Invalid params", {"reason": "params"}) == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {
            "code": JSONRPC_INVALID_PARAMS,
            "message": "Invalid params",
            "data": {"reason": "params"},
        },
    }


@pytest.mark.parametrize(
    "result",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="infinity"),
        pytest.param({"gain_db": float("nan")}, id="nested-nan"),
        pytest.param({"handle": object()}, id="unsupported-object"),
    ],
)
def test_a_result_that_is_not_strict_json_is_answered_as_an_internal_error(result: Any) -> None:
    """Never as a response that cannot be encoded: the client would wait for one forever."""
    response = jsonrpc_result(7, result)
    assert response["id"] == 7
    assert "result" not in response
    assert response["error"]["code"] == JSONRPC_INTERNAL_ERROR
    assert json.loads(_json_bytes(response))["id"] == 7


def test_an_id_that_cannot_be_encoded_is_answered_as_null() -> None:
    response = jsonrpc_error("\ud800", JSONRPC_INVALID_PARAMS, "Invalid params")
    assert response["id"] is None
    assert response["error"]["code"] == JSONRPC_INVALID_PARAMS
    assert json.loads(_json_bytes(response))["error"]["code"] == JSONRPC_INVALID_PARAMS


def test_strict_json_text_keeps_other_scripts_and_refuses_what_is_not_json() -> None:
    assert strict_json_text({"name": "基站📡", "gain_db": 1}) == '{"name":"基站📡","gain_db":1}'
    with pytest.raises(ValueError):
        strict_json_text(float("nan"))
    with pytest.raises(TypeError):
        strict_json_text(object())


# ---------------------------------------------------------------------------
# The error envelope: what a failed tool says, and what it never says
# ---------------------------------------------------------------------------


class _UnlistedError(WsimError):
    """A domain error whose code the hint table does not know."""

    error_code = "NOT_IN_THE_TABLE"
    http_status = 418


PLATFORM_ERRORS = [
    pytest.param(
        SchemaValidationError("the scenario is not valid", details={"field": "nodes[0].id"}),
        "SCHEMA_VALIDATION_ERROR",
        400,
        id="schema",
    ),
    pytest.param(
        SemanticValidationError("two nodes share an id", details={"node_id": "n1"}),
        "SEMANTIC_VALIDATION_ERROR",
        422,
        id="semantic",
    ),
    pytest.param(
        ResourceNotFoundError("scene 'campus' is not registered", details={"scene_id": "campus"}),
        "RESOURCE_NOT_FOUND",
        404,
        id="not-found",
    ),
    pytest.param(
        UnauthenticatedError("the token identifies nobody"), "UNAUTHENTICATED", 401, id="anonymous"
    ),
    pytest.param(
        ForbiddenError("only an administrator may do this"), "FORBIDDEN", 403, id="forbidden"
    ),
    pytest.param(
        SiteBoundaryLockedError("node 'n1' belongs to a Live Site"),
        "SITE_BOUNDARY_LOCKED",
        403,
        id="live-site",
    ),
    pytest.param(
        IdempotencyConflictError("the key already named another request"),
        "IDEMPOTENCY_CONFLICT",
        409,
        id="idempotency",
    ),
    pytest.param(
        EngineUnavailableError("the engine cannot run on this host"),
        "ENGINE_UNAVAILABLE",
        503,
        id="engine",
    ),
    pytest.param(ControlTimeoutError("the engine did not answer"), "CONTROL_TIMEOUT", 504),
]


def test_the_codes_a_caller_can_act_on_each_have_a_hint_of_their_own() -> None:
    hints = {code: error_hint(code) for code in HINTED_CODES}
    general = error_hint("NOT_A_PLATFORM_CODE")
    assert all(hints.values())
    assert len(set(hints.values())) == len(HINTED_CODES)
    assert general not in hints.values()
    assert error_hint(INTERNAL_ERROR_CODE) == general


@pytest.mark.parametrize(("error", "code", "status"), PLATFORM_ERRORS)
def test_a_platform_error_keeps_what_it_is_and_gains_a_hint(
    error: WsimError, code: str, status: int
) -> None:
    payload = format_tool_error(error)
    assert set(payload) == {"error_code", "message", "http_status", "details", "hint"}
    assert payload["error_code"] == code
    assert payload["http_status"] == status
    assert payload["message"] == error.message
    assert payload["details"] == error.details
    assert payload["hint"] == error_hint(code)
    assert json.loads(_json_bytes(payload)) == payload


def test_a_code_without_a_hint_of_its_own_gets_the_general_one() -> None:
    payload = format_tool_error(_UnlistedError("no one wrote a hint for this"))
    assert payload["error_code"] == "NOT_IN_THE_TABLE"
    assert payload["error_code"] == "NOT_IN_THE_TABLE"
    assert payload["http_status"] == 418
    assert payload["hint"] == error_hint("NOT_A_PLATFORM_CODE")


def test_an_unexpected_failure_says_nothing_about_what_went_wrong() -> None:
    payload = format_tool_error(RuntimeError("secret internal path /etc/passwd token=abc123"))
    assert set(payload) == {"error_code", "message", "http_status", "details", "hint"}
    assert payload["error_code"] == INTERNAL_ERROR_CODE
    assert payload["message"] == "the tool failed with an unexpected internal error"
    assert payload["http_status"] == 500
    assert payload["details"] == {}
    assert payload["hint"]
    text = _json_bytes(payload).decode("utf-8")
    for private in ("secret internal path", "/etc/passwd", "abc123", "RuntimeError", "Traceback"):
        assert private not in text


def test_a_result_that_was_refused_says_what_was_wrong_with_it() -> None:
    payload = format_tool_error(ToolOutputError("non-finite number nan at $['points'][3]"))
    assert payload["error_code"] == INTERNAL_ERROR_CODE
    assert payload["http_status"] == 500
    assert "non-finite number nan at $['points'][3]" in payload["message"]
    assert payload["hint"]


def test_details_that_cannot_be_encoded_are_left_out_rather_than_sent_broken() -> None:
    details: dict[str, Any] = {"handle": object(), "ratio": float("nan")}
    payload = format_tool_error(SchemaValidationError("invalid", details=details))
    assert payload["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert payload["message"] == "invalid"
    assert "omitted" in payload["details"]
    assert json.loads(_json_bytes(payload)) == payload


# ---------------------------------------------------------------------------
# Turning a tool's result into strict JSON
# ---------------------------------------------------------------------------


class _State(StrEnum):
    ACTIVE = "active"


class _Level(IntEnum):
    LOW = 1
    HIGH = 2


class _Reading(BaseModel):
    site: str
    rsrp_db: float


@dataclass(frozen=True)
class _Measurement:
    link_id: str
    state: _State
    level: _Level
    taken_at: datetime


def test_plain_json_passes_through_and_a_tuple_becomes_an_array() -> None:
    value: dict[str, Any] = {"b": [1, 2.5, True, None, "x"], "t": ({"deep": (1,)}, 2)}
    safe = to_json_safe(value)
    assert safe == {"b": [1, 2.5, True, None, "x"], "t": [{"deep": [1]}, 2]}
    assert isinstance(safe["t"], list)
    assert value["t"] == ({"deep": (1,)}, 2)


def test_models_dataclasses_enums_and_datetimes_become_json() -> None:
    measurement = _Measurement(
        link_id="l1",
        state=_State.ACTIVE,
        level=_Level.HIGH,
        taken_at=datetime(2026, 12, 28, 9, 30, tzinfo=UTC),
    )
    value = {
        "reading": _Reading(site="north", rsrp_db=-95.5),
        "measurement": measurement,
        "date": date(2026, 12, 28),
        "time": time(9, 30),
    }
    assert to_json_safe(value) == {
        "reading": {"site": "north", "rsrp_db": -95.5},
        "measurement": {
            "link_id": "l1",
            "state": "active",
            "level": 2,
            "taken_at": "2026-12-28T09:30:00+00:00",
        },
        "date": "2026-12-28",
        "time": "09:30:00",
    }


def test_an_integer_key_becomes_text_and_any_other_key_is_refused() -> None:
    assert to_json_safe({1: "a", "b": 2}) == {"1": "a", "b": 2}
    # An integer and its text would be the same key once written, so that is refused too.
    for value in ({1: "a", "1": "b"}, {None: "a"}, {True: "a"}, {1.5: "a"}):
        with pytest.raises(ToolOutputError):
            to_json_safe(value)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="infinity"),
        pytest.param(float("-inf"), id="negative-infinity"),
        pytest.param({"a": [1.5, float("nan")]}, id="nested"),
        pytest.param(_Reading(site="s", rsrp_db=float("nan")), id="inside-a-model"),
    ],
)
def test_a_number_that_is_not_finite_is_refused_wherever_it_hides(value: Any) -> None:
    with pytest.raises(ToolOutputError, match="non-finite"):
        to_json_safe(value)


def test_a_value_json_cannot_carry_is_refused_by_type_and_place() -> None:
    with pytest.raises(
        ToolOutputError, match=r"unsupported type object at \$\['points'\]\[1\]\['value'\]"
    ):
        to_json_safe({"points": [{"value": 1}, {"value": object()}]})
    with pytest.raises(ToolOutputError, match="unsupported type bytes"):
        to_json_safe({"digest": b"\x00"})


# ---------------------------------------------------------------------------
# The context budget: every answer is strict JSON inside its budget
# ---------------------------------------------------------------------------


def _sized_text(total_bytes: int) -> dict[str, str]:
    """A payload whose serialized size is exactly ``total_bytes`` bytes."""
    return {"text": "x" * (total_bytes - len(_json_bytes({"text": ""})))}


def _links(count: int) -> list[dict[str, Any]]:
    """``count`` link records, each a little over forty bytes once serialized."""
    return [{"link_id": f"link-{index:05d}", "state": "active"} for index in range(count)]


def _nested(depth: int) -> dict[str, Any]:
    """An object nested ``depth`` deep, about seventy bytes to a level."""
    node: dict[str, Any] = {"leaf": 1}
    for _ in range(depth):
        node = {"child": node, "pad": "x" * 50}
    return node


def _shaped_payload(shape: str) -> Any:
    """An oversized payload of one shape. None of them fits the default budget."""
    if shape == "text":
        return {"log": "x" * 200_000}
    if shape == "numbers":
        return {"samples": list(range(60_000))}
    if shape == "records":
        return {"run_id": "run-1", "links": _links(4_000)}
    if shape == "nested-list":
        nodes = [
            {"node_id": f"node-{index:05d}", "xy": [float(index), -float(index)]}
            for index in range(4_000)
        ]
        return {"scene": {"scene_id": "campus", "nodes": nodes}, "origin": "config"}
    if shape == "many-small-lists":
        return {f"point-{index:06d}": [index, -index] for index in range(12_000)}
    if shape == "deep-object":
        return _nested(1_000)
    if shape == "multibyte":
        return {"sites": [f"基站-{index:05d}-📡" for index in range(8_000)]}
    return {"runs": _links(1_500), "log": "y" * 60_000, "grid": list(range(10_000))}


SHAPES = [
    "text",
    "numbers",
    "records",
    "nested-list",
    "many-small-lists",
    "deep-object",
    "multibyte",
    "mixed",
]

#: From the smallest budget that can be answered up to the default one.
BUDGETS = [256, 257, 300, 1024, 4096, DEFAULT_MAX_RESPONSE_BYTES]


def test_a_payload_inside_the_budget_is_returned_as_it_is() -> None:
    payload = {"run_id": "run-1", "links": _links(5), "origin": "config"}
    kept, truncated = truncate_for_context(payload)
    assert truncated is False
    assert kept is payload
    kept, truncated = truncate_for_context(payload, max_bytes=len(_json_bytes(payload)))
    assert (truncated, kept is payload) == (False, True)


def test_the_budget_is_a_limit_that_is_met_and_then_exceeded_by_one_byte() -> None:
    budget = 1024
    at_limit = _sized_text(budget)
    assert len(_json_bytes(at_limit)) == budget
    kept, truncated = truncate_for_context(at_limit, max_bytes=budget)
    assert truncated is False
    assert kept is at_limit
    kept, truncated = truncate_for_context(_sized_text(budget + 1), max_bytes=budget)
    assert truncated is True
    assert len(_json_bytes(kept)) <= budget


def test_the_largest_list_is_cut_to_the_longest_prefix_that_fits() -> None:
    links = _links(600)
    payload = {"run_id": "run-1", "links": links, "status": "done"}
    before = copy.deepcopy(payload)
    kept, truncated = truncate_for_context(payload, max_bytes=4096)
    assert truncated is True
    assert len(_json_bytes(kept)) <= 4096
    assert 0 < len(kept["links"]) < len(links)
    assert kept["links"] == links[: len(kept["links"])]
    assert (kept["run_id"], kept["status"]) == ("run-1", "done")
    assert kept["truncated"] is True
    assert kept["omitted_items"] == len(links) - len(kept["links"])
    assert kept["total_bytes"] == len(_json_bytes(payload))
    assert kept["hint"]
    assert payload == before
    # The longest: the next item would not have fitted.
    one_more = {
        **kept,
        "links": links[: len(kept["links"]) + 1],
        "omitted_items": kept["omitted_items"] - 1,
    }
    assert len(_json_bytes(one_more)) > 4096


def test_a_list_nested_inside_objects_is_cut_and_its_surroundings_are_kept() -> None:
    nodes = [{"node_id": f"node-{index:05d}", "role": "TERMINAL"} for index in range(400)]
    payload = {"scene": {"scene_id": "campus", "nodes": nodes, "units": "m"}, "origin": "config"}
    before = copy.deepcopy(payload)
    kept, truncated = truncate_for_context(payload, max_bytes=2048)
    assert truncated is True
    assert len(_json_bytes(kept)) <= 2048
    assert 0 < len(kept["scene"]["nodes"]) < len(nodes)
    assert kept["scene"]["nodes"] == nodes[: len(kept["scene"]["nodes"])]
    assert kept["scene"]["scene_id"] == "campus"
    assert kept["scene"]["units"] == "m"
    assert kept["origin"] == "config"
    assert kept["truncated"] is True
    assert payload == before


def test_when_one_list_is_not_enough_the_next_is_cut_and_the_rest_is_kept() -> None:
    budget = 4096
    payload = {"first": _links(60), "second": _links(60), "note": "n" * 3000}
    kept, truncated = truncate_for_context(payload, max_bytes=budget)
    assert truncated is True
    assert len(_json_bytes(kept)) <= budget
    assert kept["note"] == "n" * 3000
    emptied = [name for name in ("first", "second") if kept[name] == []]
    cut = [name for name in ("first", "second") if kept[name] != []]
    assert len(emptied) == 1
    assert len(cut) == 1
    assert 0 < len(kept[cut[0]]) < 60
    assert kept[cut[0]] == payload[cut[0]][: len(kept[cut[0]])]
    assert kept["omitted_items"] == 120 - len(kept[cut[0]])


def test_a_payload_with_no_list_to_cut_is_replaced_by_a_summary_that_fills_the_budget() -> None:
    payload = {"log": "x" * 5000, "level": "info"}
    original = _json_bytes(payload).decode("utf-8")
    kept, truncated = truncate_for_context(payload, max_bytes=512)
    assert truncated is True
    assert set(kept) == {"truncated", "original_bytes", "preview", "hint"}
    assert kept["truncated"] is True
    assert kept["original_bytes"] == len(original.encode("utf-8"))
    assert kept["hint"]
    assert original.startswith(kept["preview"])
    assert len(_json_bytes(kept)) <= 512
    # The preview is as long as the budget allows: one more character does not fit.
    following = original[len(kept["preview"]) :][:1]
    assert len(_json_bytes({**kept, "preview": kept["preview"] + following})) > 512


@pytest.mark.parametrize("payload", [_links(500), "x" * 5000], ids=["array", "text"])
def test_a_payload_that_is_not_an_object_is_summarized_when_it_is_too_large(
    payload: Any,
) -> None:
    kept, truncated = truncate_for_context(payload, max_bytes=512)
    assert truncated is True
    assert set(kept) == {"truncated", "original_bytes", "preview", "hint"}
    assert kept["original_bytes"] == len(_json_bytes(payload))
    assert len(_json_bytes(kept)) <= 512


def test_the_budget_counts_bytes_and_not_characters() -> None:
    payload = {"text": "é" * 300}
    assert len(json.dumps(payload, ensure_ascii=False)) < 400 < len(_json_bytes(payload))
    kept, truncated = truncate_for_context(payload, max_bytes=400)
    assert truncated is True
    assert len(_json_bytes(kept)) <= 400


def test_items_in_other_scripts_are_kept_whole() -> None:
    sites = [f"基站-{index:05d}-📡" for index in range(100)]
    payload = {"venue_id": "校园", "sites": sites}
    kept, truncated = truncate_for_context(payload, max_bytes=512)
    assert truncated is True
    text = _json_bytes(kept)
    assert len(text) <= 512
    decoded = json.loads(text.decode("utf-8"))
    assert decoded["venue_id"] == "校园"
    assert 0 < len(decoded["sites"]) < len(sites)
    assert decoded["sites"] == sites[: len(decoded["sites"])]


def test_the_smallest_budget_still_gets_an_answer_with_a_preview() -> None:
    kept, truncated = truncate_for_context({"log": "x" * 5000}, max_bytes=256)
    assert truncated is True
    assert len(_json_bytes(kept)) <= 256
    assert kept["preview"]


@pytest.mark.parametrize("budget", [255, 0, -1])
def test_a_budget_below_the_smallest_that_can_be_answered_is_refused(budget: int) -> None:
    for payload in ({"a": 1}, {"a": "x" * 10_000}):
        with pytest.raises(ValueError, match=str(MIN_RESPONSE_BUDGET_BYTES)):
            truncate_for_context(payload, max_bytes=budget)


def test_a_hint_the_payload_brought_is_kept_when_the_payload_is_cut() -> None:
    """An error envelope says how to correct a request in its hint; the cut must not erase it."""
    payload = {
        "error_code": "SEMANTIC_VALIDATION_ERROR",
        "hint": "correct node n1",
        "links": _links(600),
    }
    kept, truncated = truncate_for_context(payload, max_bytes=2048)
    assert truncated is True
    assert kept["hint"] == "correct node n1"
    assert (kept["error_code"], kept["truncated"]) == ("SEMANTIC_VALIDATION_ERROR", True)


def test_the_cut_is_the_same_whatever_order_the_payload_was_written_in() -> None:
    links = _links(600)
    forward = {"run_id": "run-1", "links": links, "status": "done"}
    backward = {"status": "done", "links": links, "run_id": "run-1"}
    cut = truncate_for_context(forward, max_bytes=4096)
    assert truncate_for_context(backward, max_bytes=4096) == cut
    assert truncate_for_context(forward, max_bytes=4096) == cut


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param({"a": [float("nan")]}, id="nested-nan"),
        pytest.param({"a": {"b": float("-inf")}}, id="nested-infinity"),
    ],
)
def test_a_payload_that_is_not_strict_json_is_refused_and_never_partly_sent(
    payload: Any,
) -> None:
    """Cutting a payload is not a licence to mend one: a non-finite number is an error."""
    with pytest.raises(ValueError):
        truncate_for_context(payload, max_bytes=1024)


def test_a_payload_json_cannot_carry_or_read_is_refused() -> None:
    with pytest.raises(TypeError):
        truncate_for_context({"handle": object()}, max_bytes=1024)
    cycle: dict[str, Any] = {}
    cycle["self"] = cycle
    with pytest.raises(ValueError):
        truncate_for_context(cycle, max_bytes=1024)


def test_an_error_with_very_long_details_is_cut_back_and_keeps_saying_what_went_wrong() -> None:
    errors = [
        {"loc": ["nodes", index, "id"], "msg": "field required", "type": "missing"}
        for index in range(400)
    ]
    payload = format_tool_error(
        SchemaValidationError("the scenario is not valid", details={"errors": errors})
    )
    kept, truncated = truncate_for_context(payload, max_bytes=2048)
    assert truncated is True
    assert len(_json_bytes(kept)) <= 2048
    assert kept["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert kept["message"] == "the scenario is not valid"
    assert kept["http_status"] == 400
    assert kept["hint"] == payload["hint"]
    assert 0 < len(kept["details"]["errors"]) < 400
    assert kept["details"]["errors"] == errors[: len(kept["details"]["errors"])]


@pytest.mark.parametrize("budget", BUDGETS)
@pytest.mark.parametrize("shape", SHAPES)
def test_whatever_its_shape_and_budget_the_answer_is_strict_json_inside_the_budget(
    shape: str, budget: int
) -> None:
    """The postcondition, over shapes, scripts and budgets from the smallest upwards."""
    kept, truncated = truncate_for_context(_shaped_payload(shape), max_bytes=budget)
    text = _json_bytes(kept)
    assert len(text) <= budget
    assert truncated is True
    assert json.loads(text.decode("utf-8"))["truncated"] is True
    assert text.decode("utf-8") == strict_json_text(kept)


@pytest.mark.parametrize("shape", SHAPES)
def test_an_answer_that_was_cut_is_left_alone_when_it_is_cut_again(shape: str) -> None:
    kept, _ = truncate_for_context(_shaped_payload(shape), max_bytes=2048)
    again, truncated_again = truncate_for_context(kept, max_bytes=2048)
    assert truncated_again is False
    assert again == kept
    assert again["truncated"] is True


# ---------------------------------------------------------------------------
# The server: what each method answers, and what never reaches a handler
# ---------------------------------------------------------------------------

ACTOR = UserRecord(
    user_id="usr-researcher",
    username="researcher",
    password_hash="x" * 64,
    is_admin=False,
    is_active=True,
    created_at="2026-12-28T00:00:00Z",
)

#: Stands in for the gateway service a tool is handed, recognisable by identity.
_SERVICE = object()

_OBJECT_SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}}}


def _context(max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> McpContext:
    return McpContext(service=_SERVICE, actor=ACTOR, max_response_bytes=max_response_bytes)


def _request(
    method: str, params: dict[str, Any] | None = None, req_id: str | int | None = 1
) -> dict[str, Any]:
    """A request for ``method``; with ``req_id`` of ``None``, a notification."""
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        message["id"] = req_id
    if params is not None:
        message["params"] = params
    return message


def _answered(
    server: McpServer, message: dict[str, Any], ctx: McpContext | None = None
) -> dict[str, Any]:
    """The response to one message, which every message that is no notification gets."""
    response = server.handle_message(ctx or _context(), message)
    assert response is not None
    return response


def _echo(ctx: McpContext, arguments: dict[str, Any]) -> Any:
    """A tool that gives back what it was handed: its arguments, the user and the service."""
    return {
        "arguments": arguments,
        "user_id": ctx.actor.user_id,
        "session_id": ctx.session_id,
        "service_is_gateway": ctx.service is _SERVICE,
    }


def _tool(name: str, handler: Any = _echo, **extra: Any) -> ToolSpec:
    fields: dict[str, Any] = {
        "name": name,
        "description": f"Does {name}.",
        "input_schema": _OBJECT_SCHEMA,
        "handler": handler,
    }
    return ToolSpec(**{**fields, **extra})


def _with_tool(name: str, handler: Any = _echo) -> McpServer:
    server = McpServer()
    server.register_tool(_tool(name, handler))
    return server


def _render(arguments: dict[str, str]) -> list[dict[str, Any]]:
    venue = arguments.get("venue_id", "a venue")
    return [
        {"role": "user", "content": {"type": "text", "text": f"Calibrate {venue}."}},
        {
            "role": "assistant",
            "content": {"type": "text", "text": "I will start by listing what is measured."},
        },
    ]


def _prompt(name: str, render: Any = _render) -> PromptSpec:
    return PromptSpec(
        name=name,
        description=f"Walks through {name}.",
        arguments=(
            {"name": "venue_id", "description": "The venue to calibrate", "required": True},
            {"name": "goal", "description": "What the calibration is to achieve"},
        ),
        render=render,
    )


def test_initialize_negotiates_the_protocol_version_and_says_what_the_server_is() -> None:
    params: dict[str, Any] = {"capabilities": {}, "clientInfo": {"name": "agent", "version": "1"}}
    for requested, expected in (
        ("2025-03-26", "2025-03-26"),
        ("2024-11-05", "2024-11-05"),
        ("2099-01-01", "2025-03-26"),
        (None, "2025-03-26"),
    ):
        if requested is None:
            params.pop("protocolVersion", None)
        else:
            params["protocolVersion"] = requested
        response = _answered(McpServer(), _request("initialize", params, req_id="init"))
        assert response == {
            "jsonrpc": "2.0",
            "id": "init",
            "result": {
                "protocolVersion": expected,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "prompts": {"listChanged": False},
                },
                "serverInfo": {"name": "wireless-sim-platform", "version": "0.1.0"},
            },
        }


def test_the_server_tells_the_name_and_version_it_was_given() -> None:
    server = McpServer(name="campus-twin", version="2.3.4")
    response = _answered(server, _request("initialize", {"protocolVersion": "2025-03-26"}))
    assert response["result"]["serverInfo"] == {"name": "campus-twin", "version": "2.3.4"}


@pytest.mark.parametrize("req_id", [0, 7, -3, 10**30, "", "call-1", "调用-📡"])
def test_ping_is_answered_with_an_empty_result_under_the_id_sent(req_id: str | int) -> None:
    response = _answered(McpServer(), _request("ping", req_id=req_id))
    assert response == {"jsonrpc": "2.0", "id": req_id, "result": {}}


def test_a_request_for_an_unknown_method_is_answered_with_method_not_found() -> None:
    response = _answered(McpServer(), _request("resources/list", req_id=3))
    assert response == {
        "jsonrpc": "2.0",
        "id": 3,
        "error": {"code": JSONRPC_METHOD_NOT_FOUND, "message": "Method not found"},
    }


@pytest.mark.parametrize(
    "params",
    [None, {"requestId": 7}, {"progressToken": 1, "progress": 50, "total": 100}],
)
def test_a_notification_is_never_answered_whatever_its_method_or_params(
    params: dict[str, Any] | None,
) -> None:
    for method in ("notifications/initialized", "notifications/cancelled", "some/unknown"):
        response = McpServer().handle_message(_context(), _request(method, params, req_id=None))
        assert response is None


#: Messages that are not well-formed requests, with the error each is answered with: its code
#: and the ``id`` that is echoed (``None`` is echoed as ``"id": null``).
MALFORMED = [
    pytest.param([], JSONRPC_INVALID_REQUEST, None, id="array"),
    pytest.param("ping", JSONRPC_INVALID_REQUEST, None, id="text"),
    pytest.param({"jsonrpc": "1.0", "id": 3, "method": "ping"}, JSONRPC_INVALID_REQUEST, 3),
    pytest.param({"jsonrpc": "2.0", "method": ""}, JSONRPC_INVALID_REQUEST, None),
    pytest.param({"jsonrpc": "2.0", "id": True, "method": "ping"}, JSONRPC_INVALID_REQUEST, None),
    pytest.param({"jsonrpc": "2.0", "id": 1, "method": 5}, JSONRPC_INVALID_REQUEST, 1),
    pytest.param(
        {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []},
        JSONRPC_INVALID_PARAMS,
        1,
    ),
    pytest.param(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": "x"},
        JSONRPC_INVALID_PARAMS,
        1,
    ),
]


@pytest.mark.parametrize(("message", "code", "req_id"), MALFORMED)
def test_a_malformed_message_is_answered_with_its_error_and_never_a_result(
    message: Any, code: int, req_id: str | int | None
) -> None:
    response = _answered(McpServer(), cast(Any, message))
    assert response["jsonrpc"] == "2.0"
    assert response["id"] == req_id
    assert response["error"]["code"] == code
    assert response["error"]["message"]
    assert "result" not in response
    assert json.loads(_json_bytes(response)) == response


def test_a_tool_needs_a_name_an_object_schema_and_object_annotations() -> None:
    server = McpServer()
    server.register_tool(_tool("echo"))
    for spec in (
        _tool("echo"),
        _tool(""),
        ToolSpec(name=cast(Any, None), description="d", input_schema=_OBJECT_SCHEMA, handler=_echo),
        _tool("no-schema", input_schema=cast(dict[str, Any], {})),
        _tool("text-schema", input_schema=cast(dict[str, Any], {"type": "string"})),
        _tool("no-type", input_schema=cast(dict[str, Any], {"properties": {}})),
        _tool("list-annotations", annotations=cast(dict[str, Any], ["readOnlyHint"])),
    ):
        with pytest.raises(ValueError):
            server.register_tool(spec)
    assert [tool["name"] for tool in server.list_tools()] == ["echo"]


def test_a_prompt_needs_a_name_of_its_own_and_so_does_each_of_its_arguments() -> None:
    server = McpServer()
    server.register_prompt(_prompt("plan"))
    for spec in (
        _prompt("plan"),
        _prompt(""),
        PromptSpec(
            name="nameless", description="d", arguments=({"required": True},), render=_render
        ),
        PromptSpec(
            name="twice",
            description="d",
            arguments=({"name": "venue_id"}, {"name": "venue_id", "required": True}),
            render=_render,
        ),
    ):
        with pytest.raises(ValueError):
            server.register_prompt(spec)
    assert [prompt["name"] for prompt in server.list_prompts()] == ["plan"]


NAMES = ["validate_scene", "host_capabilities", "inspect_scene", "compute_coverage"]


def _listed_server() -> McpServer:
    server = McpServer()
    for name in NAMES:
        extra: dict[str, Any] = {"annotations": {"readOnlyHint": True, "title": name}}
        server.register_tool(_tool(name, **(extra if name == "host_capabilities" else {})))
    return server


def test_tools_are_listed_by_name_whatever_order_they_were_registered_in() -> None:
    server = _listed_server()
    tools = server.list_tools()
    assert [tool["name"] for tool in tools] == sorted(NAMES)
    assert tools[1] == {
        "name": "host_capabilities",
        "description": "Does host_capabilities.",
        "inputSchema": _OBJECT_SCHEMA,
        "annotations": {"readOnlyHint": True, "title": "host_capabilities"},
    }
    assert all("annotations" not in tool for tool in tools if tool["name"] != "host_capabilities")
    assert _answered(server, _request("tools/list"))["result"] == {"tools": tools}


def test_a_listing_is_a_copy_and_changes_to_it_never_reach_the_server() -> None:
    server = _listed_server()
    server.list_tools()[0]["inputSchema"]["properties"]["injected"] = {"type": "string"}
    server.list_prompts().append({"name": "injected"})
    assert "injected" not in server.list_tools()[0]["inputSchema"]["properties"]
    assert server.list_prompts() == []


def test_prompts_are_listed_by_name_with_their_arguments() -> None:
    server = McpServer()
    for name in ("run-and-compare", "diagnose-link-failure", "calibrate-venue"):
        server.register_prompt(_prompt(name))
    prompts = server.list_prompts()
    assert [prompt["name"] for prompt in prompts] == [
        "calibrate-venue",
        "diagnose-link-failure",
        "run-and-compare",
    ]
    assert prompts[0] == {
        "name": "calibrate-venue",
        "description": "Walks through calibrate-venue.",
        "arguments": [
            {"name": "venue_id", "description": "The venue to calibrate", "required": True},
            {"name": "goal", "description": "What the calibration is to achieve"},
        ],
    }
    assert _answered(server, _request("prompts/list"))["result"] == {"prompts": prompts}


def test_two_servers_hold_their_own_tools_and_prompts() -> None:
    first, second = _with_tool("first_only"), _with_tool("second_only")
    first.register_prompt(_prompt("plan"))
    second.register_prompt(_prompt("report"))
    assert [tool["name"] for tool in first.list_tools()] == ["first_only"]
    assert [tool["name"] for tool in second.list_tools()] == ["second_only"]
    assert [prompt["name"] for prompt in first.list_prompts()] == ["plan"]
    assert [prompt["name"] for prompt in second.list_prompts()] == ["report"]
    response = _answered(second, _request("tools/call", {"name": "first_only"}))
    assert response["error"]["code"] == JSONRPC_INVALID_PARAMS


def test_a_tool_is_handed_its_arguments_the_user_and_the_service() -> None:
    context = McpContext(service=_SERVICE, actor=ACTOR, session_id="session-7")
    arguments = {"text": "hello"}
    response = _answered(
        _with_tool("echo"),
        _request("tools/call", {"name": "echo", "arguments": arguments}),
        context,
    )
    assert response["id"] == 1
    result = response["result"]
    assert set(result) == {"content", "structuredContent", "isError"}
    assert result["isError"] is False
    assert result["structuredContent"] == {
        "arguments": arguments,
        "user_id": "usr-researcher",
        "session_id": "session-7",
        "service_is_gateway": True,
    }
    sent = strict_json_text(result["structuredContent"])
    assert result["content"] == [{"type": "text", "text": sent}]
    assert json.loads(sent) == result["structuredContent"]


def test_a_tool_handler_receives_the_authenticated_user_itself() -> None:
    seen: list[object] = []

    def handler(ctx: McpContext, arguments: dict[str, Any]) -> Any:
        seen.append(ctx.actor)
        return {}

    _answered(_with_tool("whoami", handler), _request("tools/call", {"name": "whoami"}))
    assert seen == [ACTOR]


def test_a_tool_may_return_models_dataclasses_enums_datetimes_and_tuples() -> None:
    def handler(ctx: McpContext, arguments: dict[str, Any]) -> Any:
        return {
            "reading": _Reading(site="north", rsrp_db=-95.5),
            "measurement": _Measurement(
                link_id="l1",
                state=_State.ACTIVE,
                level=_Level.HIGH,
                taken_at=datetime(2026, 12, 28, 9, 30, tzinfo=UTC),
            ),
            "tags": ("a", "b"),
        }

    server = _with_tool("reading", handler)
    result = _answered(server, _request("tools/call", {"name": "reading"}))["result"]
    assert result["isError"] is False
    assert result["structuredContent"] == {
        "reading": {"site": "north", "rsrp_db": -95.5},
        "measurement": {
            "link_id": "l1",
            "state": "active",
            "level": 2,
            "taken_at": "2026-12-28T09:30:00+00:00",
        },
        "tags": ["a", "b"],
    }
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        pytest.param([1, 2], {"result": [1, 2]}, id="array"),
        pytest.param("ready", {"result": "ready"}, id="text"),
        pytest.param(None, {"result": None}, id="null"),
        pytest.param(True, {"result": True}, id="boolean"),
    ],
)
def test_a_result_that_is_not_an_object_is_sent_as_one(
    outcome: Any, expected: dict[str, Any]
) -> None:
    """MCP requires ``structuredContent`` to be an object, whatever the tool returned."""

    def handler(ctx: McpContext, arguments: dict[str, Any]) -> Any:
        return outcome

    server = _with_tool("bare", handler)
    response = _answered(server, _request("tools/call", {"name": "bare"}))
    result = response["result"]
    assert result["structuredContent"] == expected
    assert json.loads(result["content"][0]["text"]) == expected


def test_a_call_that_sends_no_arguments_gives_the_tool_an_empty_object() -> None:
    result = _answered(_with_tool("echo"), _request("tools/call", {"name": "echo"}))["result"]
    assert result["structuredContent"]["arguments"] == {}


@pytest.mark.parametrize(
    ("params", "message"),
    [
        pytest.param({"name": "no_such_tool"}, "unknown tool: 'no_such_tool'", id="unknown"),
        pytest.param({}, "Invalid params", id="no-name"),
        pytest.param({"name": ""}, "Invalid params", id="empty-name"),
        pytest.param({"name": 7}, "Invalid params", id="numeric-name"),
        pytest.param({"name": "echo", "arguments": []}, "Invalid params", id="array"),
        pytest.param({"name": "echo", "arguments": "x"}, "Invalid params", id="text"),
        pytest.param({"name": "echo", "arguments": None}, "Invalid params", id="null"),
    ],
)
def test_a_call_that_names_no_tool_or_whose_arguments_are_no_object_is_refused(
    params: dict[str, Any], message: str
) -> None:
    response = _answered(_with_tool("echo"), _request("tools/call", params))
    assert response["id"] == 1
    assert response["error"]["code"] == JSONRPC_INVALID_PARAMS
    assert response["error"]["message"].startswith(message)
    assert "result" not in response


def _failing_tool(error: BaseException) -> McpServer:
    def handler(ctx: McpContext, arguments: dict[str, Any]) -> Any:
        raise error

    return _with_tool("failing", handler)


@pytest.mark.parametrize(("error", "code", "status"), PLATFORM_ERRORS)
def test_a_tool_that_fails_with_a_platform_error_is_answered_with_its_code_status_and_hint(
    error: WsimError, code: str, status: int
) -> None:
    response = _answered(
        _failing_tool(error), _request("tools/call", {"name": "failing"}, req_id="call-9")
    )
    assert response["id"] == "call-9"
    result = response["result"]
    assert result["isError"] is True
    assert result["structuredContent"] == format_tool_error(error)
    assert result["structuredContent"]["error_code"] == code
    assert result["structuredContent"]["http_status"] == status
    assert result["structuredContent"]["hint"]
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


PRIVATE = ("secret internal path", "/etc/passwd", "abc123", "RuntimeError", "Traceback")


def test_a_tool_that_fails_unexpectedly_is_answered_without_a_word_of_what_went_wrong() -> None:
    server = _failing_tool(RuntimeError("secret internal path /etc/passwd token=abc123"))
    response = _answered(server, _request("tools/call", {"name": "failing"}))
    result = response["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error_code"] == INTERNAL_ERROR_CODE
    text = _json_bytes(response).decode("utf-8")
    for private in PRIVATE:
        assert private not in text


@pytest.mark.parametrize(
    "outcome",
    [
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="infinity"),
        pytest.param({"sinr_db": [1.0, float("nan")]}, id="nested-nan"),
        pytest.param({"handle": object()}, id="unsupported-object"),
        pytest.param({"digest": b"\x00"}, id="bytes"),
    ],
)
def test_a_result_that_is_not_strict_json_is_an_error_and_never_invalid_json(
    outcome: Any,
) -> None:
    def handler(ctx: McpContext, arguments: dict[str, Any]) -> Any:
        return outcome

    response = _answered(_with_tool("broken", handler), _request("tools/call", {"name": "broken"}))
    result = response["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error_code"] == INTERNAL_ERROR_CODE
    assert result["structuredContent"]["http_status"] == 500
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


def test_an_exception_that_ends_a_process_passes_through_the_server() -> None:
    with pytest.raises(KeyboardInterrupt):
        _failing_tool(KeyboardInterrupt()).handle_message(
            _context(), _request("tools/call", {"name": "failing"})
        )


def _many_links(ctx: McpContext, arguments: dict[str, Any]) -> Any:
    return {"links": _links(4_000)}


def test_a_result_too_large_for_the_budget_is_cut_back_inside_the_budget() -> None:
    server = _with_tool("links", _many_links)
    context = _context(max_response_bytes=4096)
    result = _answered(server, _request("tools/call", {"name": "links"}), context)["result"]
    payload = result["structuredContent"]
    assert result["isError"] is False
    assert len(_json_bytes(payload)) <= 4096
    assert payload["truncated"] is True
    assert 0 < len(payload["links"]) < 4_000
    assert json.loads(result["content"][0]["text"]) == payload


def test_a_result_inside_the_budget_is_sent_whole() -> None:
    def handler(ctx: McpContext, arguments: dict[str, Any]) -> Any:
        return {"links": _links(1_000)}

    server = _with_tool("links", handler)
    response = _answered(server, _request("tools/call", {"name": "links"}))
    assert response["result"]["structuredContent"] == {"links": _links(1_000)}
    sent = _json_bytes(response["result"]["structuredContent"])
    assert 40000 < len(sent) < DEFAULT_MAX_RESPONSE_BYTES


def test_a_bare_list_too_large_for_the_budget_is_cut_as_a_list_of_its_own() -> None:
    def handler(ctx: McpContext, arguments: dict[str, Any]) -> Any:
        return _links(4_000)

    server = _with_tool("bare", handler)
    context = _context(max_response_bytes=4096)
    result = _answered(server, _request("tools/call", {"name": "bare"}), context)["result"]
    payload = result["structuredContent"]
    assert len(_json_bytes(payload)) <= 4096
    assert payload["truncated"] is True
    assert payload["result"] == _links(4_000)[: len(payload["result"])]


def test_the_server_never_gives_a_caller_more_than_the_budget_of_the_server() -> None:
    server = McpServer(max_response_bytes=2048)
    server.register_tool(_tool("links", _many_links))
    result = _answered(server, _request("tools/call", {"name": "links"}))["result"]
    assert len(_json_bytes(result["structuredContent"])) <= 2048
    assert result["structuredContent"]["truncated"] is True


def test_an_error_too_large_for_the_budget_is_cut_back_and_still_says_what_it_is() -> None:
    details = {"errors": [_links(1)[0] | {"index": index} for index in range(400)]}
    error = SchemaValidationError("the scenario is not valid", details=details)
    server = _failing_tool(error)
    context = _context(max_response_bytes=2048)
    asked = _request("tools/call", {"name": "failing"})
    result = _answered(server, asked, context)["result"]
    payload = result["structuredContent"]
    assert result["isError"] is True
    assert len(_json_bytes(payload)) <= 2048
    assert payload["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert payload["message"] == "the scenario is not valid"
    assert payload["http_status"] == 400
    assert payload["hint"] == error_hint("SCHEMA_VALIDATION_ERROR")
    assert 0 < len(payload["details"]["errors"]) < 400
    assert json.loads(result["content"][0]["text"]) == payload


def test_an_error_whose_own_text_cannot_be_encoded_is_still_answered() -> None:
    error = WsimError("a name that cannot be sent: \ud800")
    asked = _request("tools/call", {"name": "failing"})
    result = _answered(_failing_tool(error), asked, _context(256))["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error_code"] == INTERNAL_ERROR_CODE
    assert len(_json_bytes(result["structuredContent"])) <= 256


@pytest.mark.parametrize("budget", [255, 0, -1])
def test_a_context_or_a_server_whose_budget_cannot_be_answered_is_refused(budget: int) -> None:
    with pytest.raises(ValueError, match=str(MIN_RESPONSE_BUDGET_BYTES)):
        McpContext(service=_SERVICE, actor=ACTOR, max_response_bytes=budget)
    with pytest.raises(ValueError, match=str(MIN_RESPONSE_BUDGET_BYTES)):
        McpServer(max_response_bytes=budget)


def test_no_tool_or_prompt_is_served_to_a_context_that_names_no_user() -> None:
    served: list[str] = []

    def handler(ctx: McpContext, arguments: dict[str, Any]) -> Any:
        served.append("tool")
        return {}

    def render(arguments: dict[str, str]) -> list[dict[str, Any]]:
        served.append("prompt")
        return []

    server = _with_tool("tool", handler)
    server.register_prompt(_prompt("prompt", render))
    anonymous = McpContext(service=_SERVICE, actor=cast(Any, None))
    for method, params in (
        ("tools/list", None),
        ("tools/call", {"name": "tool"}),
        ("prompts/list", None),
        ("prompts/get", {"name": "prompt"}),
    ):
        response = _answered(server, _request(method, params), anonymous)
        assert response["id"] == 1
        assert response["error"]["code"] == JSONRPC_INTERNAL_ERROR
        assert "result" not in response
    assert served == []
    assert _answered(server, _request("ping"), anonymous)["result"] == {}
    assert _answered(server, _request("initialize"), anonymous)["result"]["serverInfo"] == {
        "name": "wireless-sim-platform",
        "version": "0.1.0",
    }


def test_a_prompt_is_rendered_with_the_arguments_the_caller_sent() -> None:
    server = McpServer()
    server.register_prompt(_prompt("calibrate-venue"))
    arguments = {"venue_id": "campus", "goal": "a smaller hold-out error"}
    response = _answered(
        server, _request("prompts/get", {"name": "calibrate-venue", "arguments": arguments})
    )
    assert response["result"] == {
        "description": "Walks through calibrate-venue.",
        "messages": _render(arguments),
    }


def test_a_prompt_whose_arguments_are_all_optional_is_rendered_without_any() -> None:
    server = McpServer()
    server.register_prompt(
        PromptSpec(
            name="discover-and-plan",
            description="Plans a first run.",
            arguments=({"name": "goal"}, {"name": "venue_id"}),
            render=_render,
        )
    )
    response = _answered(server, _request("prompts/get", {"name": "discover-and-plan"}))
    assert response["result"]["messages"] == _render({})


@pytest.mark.parametrize(
    ("params", "message"),
    [
        pytest.param({"name": "no_such_prompt"}, "unknown prompt: 'no_such_prompt'", id="unknown"),
        pytest.param({}, "Invalid params", id="no-name"),
        pytest.param({"name": ""}, "Invalid params", id="empty-name"),
        pytest.param({"name": "calibrate-venue"}, "Invalid params", id="no-arguments"),
        pytest.param(
            {"name": "calibrate-venue", "arguments": {"goal": "anything"}},
            "Invalid params",
            id="required-argument-missing",
        ),
        pytest.param(
            {"name": "calibrate-venue", "arguments": {"venue_id": 7}},
            "Invalid params",
            id="argument-not-text",
        ),
        pytest.param({"name": "calibrate-venue", "arguments": "campus"}, "Invalid params"),
    ],
)
def test_a_prompt_that_is_unknown_or_is_asked_for_without_a_required_argument_is_refused(
    params: dict[str, Any], message: str
) -> None:
    server = McpServer()
    server.register_prompt(_prompt("calibrate-venue"))
    response = _answered(server, _request("prompts/get", params))
    assert response["id"] == 1
    assert response["error"]["code"] == JSONRPC_INVALID_PARAMS
    assert response["error"]["message"].startswith(message)
    assert "result" not in response


def test_the_message_of_a_refused_prompt_names_the_argument_that_is_missing() -> None:
    server = McpServer()
    server.register_prompt(_prompt("calibrate-venue"))
    response = _answered(
        server, _request("prompts/get", {"name": "calibrate-venue", "arguments": {}})
    )
    assert response["error"]["message"] == "Invalid params: missing required argument 'venue_id'"


def test_a_prompt_that_cannot_be_rendered_is_an_error_that_names_nothing_private() -> None:
    def broken(arguments: dict[str, str]) -> list[dict[str, Any]]:
        raise RuntimeError("secret internal path /etc/passwd")

    error = ResourceNotFoundError(
        "venue 'campus' is not registered", details={"venue_id": "campus"}
    )

    def unknown_venue(arguments: dict[str, str]) -> list[dict[str, Any]]:
        raise error

    server = McpServer()
    server.register_prompt(_prompt("broken", broken))
    server.register_prompt(_prompt("unknown_venue", unknown_venue))
    crashed = _answered(
        server, _request("prompts/get", {"name": "broken", "arguments": {"venue_id": "campus"}})
    )
    assert crashed["error"]["code"] == JSONRPC_INTERNAL_ERROR
    assert crashed["error"]["message"] == "Internal error"
    text = _json_bytes(crashed).decode("utf-8")
    for private in PRIVATE:
        assert private not in text
    asked = {"name": "unknown_venue", "arguments": {"venue_id": "campus"}}
    refused = _answered(server, _request("prompts/get", asked))
    assert refused["error"]["code"] == JSONRPC_INVALID_PARAMS
    assert refused["error"]["data"] == format_tool_error(error)


#: What a hostile or careless client might send, none of which is a well-formed request.
HOSTILE_MESSAGES: list[Any] = [
    [],
    "ping",
    1,
    {"jsonrpc": "2.0"},
    {"jsonrpc": "2.0", "id": 1.0, "method": "ping"},
    {"jsonrpc": "2.0", "id": [1], "method": "ping"},
    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": "x"},
    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "\ud800"}},
    {"jsonrpc": "2.0", "id": "\ud800", "method": "ping"},
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "echo", "arguments": {"text": "\ud800"}},
    },
]


@pytest.mark.parametrize("message", HOSTILE_MESSAGES, ids=repr)
def test_whatever_arrives_the_answer_is_strict_jsonrpc_20(message: Any) -> None:
    """Text no encoding can carry may arrive; it never leaves again as a broken response."""
    response = _answered(_with_tool("echo"), cast(Any, message))
    assert response["jsonrpc"] == "2.0"
    assert set(response) in ({"jsonrpc", "id", "result"}, {"jsonrpc", "id", "error"})
    assert json.loads(_json_bytes(response)) == response


# ---------------------------------------------------------------------------
# Review round 1: the four blocking findings
# ---------------------------------------------------------------------------

#: The keys an error is reported under when it is too large to send whole.
ERROR_KEYS = {
    "error_code",
    "message",
    "http_status",
    "details",
    "hint",
    "truncated",
    "original_bytes",
}


@pytest.mark.parametrize("method", ["notifications/initialized", "notifications/cancelled"])
@pytest.mark.parametrize("params", [None, [], "bad", 123], ids=repr)
def test_a_notification_whose_params_are_not_an_object_is_never_answered(
    method: str, params: Any
) -> None:
    """Params that are no object do not make a notification into a request."""
    notification: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
    assert "params" in notification
    assert "id" not in notification
    assert McpServer().handle_message(_context(), notification) is None


@pytest.mark.parametrize(
    "message",
    [
        pytest.param({}, id="empty"),
        pytest.param({"jsonrpc": "1.0", "method": "notifications/initialized"}, id="other-version"),
        pytest.param({"jsonrpc": "2.0", "method": ""}, id="empty-method"),
    ],
)
def test_a_message_without_an_id_that_is_no_notification_is_still_answered(
    message: Any,
) -> None:
    """Without a version of ``2.0`` and a method, nothing marks it a notification."""
    response = _answered(McpServer(), cast(Any, message))
    assert response["id"] is None
    assert response["error"]["code"] == JSONRPC_INVALID_REQUEST


def test_a_request_whose_params_are_not_an_object_is_still_answered() -> None:
    request: dict[str, Any] = {"jsonrpc": "2.0", "id": 4, "method": "ping", "params": None}
    response = _answered(McpServer(), request)
    assert response["id"] == 4
    assert response["error"]["code"] == JSONRPC_INVALID_PARAMS


def _wide_prompt(description: str) -> PromptSpec:
    """A prompt whose one message holds 600 bytes of Chinese text: too wide for a small budget."""

    def render(arguments: dict[str, str]) -> list[dict[str, Any]]:
        return [{"role": "user", "content": {"type": "text", "text": "测" * 200}}]

    return PromptSpec(name="wide", description=description, arguments=(), render=render)


WIDE_PROMPTS = [
    pytest.param("d" * 60, 256, id="short-description-smallest-budget"),
    pytest.param("d" * 10_000, 256, id="long-description-smallest-budget"),
    pytest.param("d" * 10_000, 1024, id="long-description"),
    pytest.param("描" * 10_000, 256, id="chinese-description-smallest-budget"),
    pytest.param('说"📡' * 4_000, 256, id="quotes-and-emoji-smallest-budget"),
]


@pytest.mark.parametrize(("description", "budget"), WIDE_PROMPTS)
def test_a_prompt_too_large_to_send_comes_back_as_a_prompt_still(
    description: str, budget: int
) -> None:
    """A prompt is answered with its ``messages`` or not at all; a summary cannot stand in."""
    server = McpServer()
    server.register_prompt(_wide_prompt(description))
    asked = _request("prompts/get", {"name": "wide"})
    payload = _answered(server, asked, _context(budget))["result"]
    assert isinstance(payload["messages"], list)
    assert payload["messages"] == []
    assert payload["truncated"] is True
    assert payload["original_bytes"] > budget
    assert payload["description"]
    assert description.startswith(payload["description"])
    assert payload["hint"]
    assert set(payload) == {"description", "messages", "truncated", "original_bytes", "hint"}
    sent = _json_bytes(payload)
    assert len(sent) <= budget
    assert json.loads(sent) == payload


TOO_LARGE_ERRORS = [
    pytest.param(
        SchemaValidationError("bad scene", details={"yaml_dump": "x" * 70_000}),
        DEFAULT_MAX_RESPONSE_BYTES,
        id="long-details-at-the-default-budget",
    ),
    pytest.param(
        SchemaValidationError("bad scene", details={"yaml_dump": "x" * 700}),
        256,
        id="long-details-smallest-budget",
    ),
    pytest.param(
        SchemaValidationError('场景"无效"📡' * 400, details={}),
        256,
        id="chinese-message-smallest-budget",
    ),
    pytest.param(
        SchemaValidationError('场景"无效"📡' * 400, details={}),
        1024,
        id="chinese-message",
    ),
]


@pytest.mark.parametrize(("error", "budget"), TOO_LARGE_ERRORS)
def test_an_error_too_large_to_send_whole_still_says_which_error_it_is(
    error: WsimError, budget: int
) -> None:
    """The caller is told the kind of error and what to do, whatever the error's own size."""
    asked = _request("tools/call", {"name": "failing"})
    response = _answered(_failing_tool(error), asked, _context(budget))
    result = response["result"]
    payload = result["structuredContent"]
    assert result["isError"] is True
    assert set(payload) == ERROR_KEYS
    assert payload["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert payload["http_status"] == 400
    assert payload["message"]
    assert error.message.startswith(payload["message"])
    assert isinstance(payload["details"], dict)
    assert payload["hint"] == error_hint("SCHEMA_VALIDATION_ERROR")
    assert payload["truncated"] is True
    assert payload["original_bytes"] > budget
    assert json.loads(result["content"][0]["text"]) == payload
    assert len(_json_bytes(payload)) <= budget
    assert json.loads(_json_bytes(response)) == response


class _HugeCodeError(WsimError):
    """A domain error whose code alone is wider than the smallest budget."""

    error_code = "码📡" * 5_000
    http_status = 419


def test_an_error_whose_code_alone_is_too_wide_is_answered_with_every_key() -> None:
    error = _HugeCodeError("x" * 500)
    asked = _request("tools/call", {"name": "failing"})
    result = _answered(_failing_tool(error), asked, _context(256))["result"]
    payload = result["structuredContent"]
    assert set(payload) == ERROR_KEYS
    assert payload["error_code"]
    assert _HugeCodeError.error_code.startswith(payload["error_code"])
    assert len(payload["error_code"]) < len(_HugeCodeError.error_code)
    assert payload["http_status"] == 419
    assert payload["truncated"] is True
    assert len(_json_bytes(payload)) <= 256


def test_an_error_whose_hint_is_too_wide_is_answered_with_every_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No platform hint is this long; one is put in its place to show the cut holds."""
    monkeypatch.setattr(protocol, "error_hint", lambda code: '建议"📡' * 200)
    error = SchemaValidationError("bad scene")
    asked = _request("tools/call", {"name": "failing"})
    result = _answered(_failing_tool(error), asked, _context(256))["result"]
    payload = result["structuredContent"]
    assert set(payload) == ERROR_KEYS
    assert payload["error_code"] == "SCHEMA_VALIDATION_ERROR"
    assert payload["hint"]
    assert ('建议"📡' * 200).startswith(payload["hint"])
    assert len(payload["hint"]) < 1000
    assert len(_json_bytes(payload)) <= 256


def test_a_registered_tool_or_prompt_is_not_changed_by_its_callers_dicts_later() -> None:
    schema: dict[str, Any] = {"type": "object", "properties": {"text": {"type": "string"}}}
    annotations: dict[str, Any] = {"readOnlyHint": True}
    argument: dict[str, Any] = {"name": "venue_id", "required": True}
    servers = [McpServer(), McpServer()]
    for server in servers:
        server.register_tool(
            ToolSpec(
                name="echo",
                description="d",
                input_schema=schema,
                handler=_echo,
                annotations=annotations,
            )
        )
        server.register_prompt(
            PromptSpec(name="plan", description="d", arguments=(argument,), render=_render)
        )

    schema["type"] = "string"
    schema["properties"]["injected"] = {"type": "string"}
    annotations["readOnlyHint"] = False
    argument["required"] = False
    del argument["name"]

    for server in servers:
        tool = server.list_tools()[0]
        assert tool["inputSchema"] == {
            "type": "object",
            "properties": {"text": {"type": "string"}},
        }
        assert tool["annotations"] == {"readOnlyHint": True}
        assert server.list_prompts()[0]["arguments"] == [{"name": "venue_id", "required": True}]
        refused = _answered(server, _request("prompts/get", {"name": "plan"}))["error"]
        assert refused["code"] == JSONRPC_INVALID_PARAMS
        assert refused["message"] == "Invalid params: missing required argument 'venue_id'"
        assert _answered(server, _request("tools/list"))["result"] == {"tools": [tool]}
