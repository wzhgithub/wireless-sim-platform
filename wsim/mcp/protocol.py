"""The rules of JSON-RPC 2.0 and MCP messages, the error envelope, and the context budget.

Everything here is a pure function of its arguments. The module keeps nothing between calls,
so nothing a caller sends or a tool returns can reach another call, another user or another
session through it.
"""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Mapping
from datetime import date, datetime, time
from enum import Enum
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel

from wsim.contracts import WsimError

# The MCP protocol version this server speaks when the client names none it knows, and the
# versions it answers in when the client names one of them. A version it does not speak is
# answered in PROTOCOL_VERSION: a server never echoes a version it would not understand.
PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")

JSONRPC_VERSION = "2.0"

# The five error codes the JSON-RPC 2.0 specification reserves, and their short names.
JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603

PARSE_ERROR = JSONRPC_PARSE_ERROR
INVALID_REQUEST = JSONRPC_INVALID_REQUEST
METHOD_NOT_FOUND = JSONRPC_METHOD_NOT_FOUND
INVALID_PARAMS = JSONRPC_INVALID_PARAMS
INTERNAL_ERROR = JSONRPC_INTERNAL_ERROR

# How many bytes of compact UTF-8 JSON one tool result may take by default. A budget may not
# be smaller than MIN_RESPONSE_BUDGET_BYTES: the smallest budget the summary of an oversized
# payload fits, and so the smallest for which an answer always exists.
DEFAULT_MAX_RESPONSE_BYTES = 65536
MIN_RESPONSE_BUDGET_BYTES = 256

# The code every failure that is not a platform error is reported under.
INTERNAL_ERROR_CODE = "INTERNAL_ERROR"

# How many lists are cut back before what is left is replaced by the summary. Cutting the
# largest one is nearly always enough, and each further one costs an encode of all that is
# left to learn that it does not help.
MAX_TRIMMED_LISTS = 4


class JsonRpcProtocolError(Exception):
    """A message that breaks a rule of JSON-RPC 2.0 or of this server's use of MCP.

    ``code`` is the JSON-RPC error code the message is answered with and ``req_id`` the
    ``id`` to echo back: ``None``, answered as ``"id": null``, when the message carries none
    that is valid. ``data`` holds whatever further explanation the error carries.
    """

    def __init__(
        self, code: int, message: str, req_id: str | int | None = None, data: Any = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.req_id = req_id
        self.data = data


class ToolOutputError(ValueError):
    """A tool's result holds a value that strict JSON cannot carry, and was not sent."""


def negotiate_protocol_version(requested: str | None) -> str:
    """The protocol version to answer an ``initialize`` with.

    A version this server speaks is answered as it came. Anything else — a version it does
    not speak, or none at all — is answered with :data:`PROTOCOL_VERSION`, as the MCP
    lifecycle requires of a server that receives a version it does not know.
    """
    if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return PROTOCOL_VERSION


def _refuse_constant(name: str) -> Any:
    """``json`` calls this for ``NaN``, ``Infinity`` and ``-Infinity``, which are not JSON."""
    raise ValueError(f"{name} is not a JSON value")


def _finite_float(text: str) -> float:
    """``json`` calls this for every number with a fraction or an exponent."""
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text!r} is too large for a finite float")
    return value


def _object_with_unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """``json`` calls this for every object. A key given twice is refused, not kept once."""
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"object key {key!r} is given twice")
        obj[key] = value
    return obj


def parse_jsonrpc_message(raw: str | bytes) -> dict[str, Any]:
    """Read one message from UTF-8 text and check that it is a well-formed request.

    The text must be exactly one JSON value under the strictest reading of JSON. A ``NaN``,
    an ``Infinity`` or a ``-Infinity``, a number too large for a finite float, an object key
    given twice, bytes that are not UTF-8 and a value nested too deeply to read are all
    refused. What parses is then checked by :func:`validate_jsonrpc_request`.

    ``JsonRpcProtocolError`` is raised with the parse error code for text that is not strict
    JSON, and with whatever code the envelope check gives for a value that parses but is not
    a well-formed request.
    """
    if isinstance(raw, str):
        text = raw
    elif isinstance(raw, (bytes, bytearray, memoryview)):
        try:
            text = bytes(raw).decode("utf-8")
        except UnicodeDecodeError:
            raise JsonRpcProtocolError(
                JSONRPC_PARSE_ERROR, "Parse error: the message is not UTF-8"
            ) from None
    else:
        raise JsonRpcProtocolError(JSONRPC_PARSE_ERROR, "Parse error: a message is text or bytes")
    try:
        # An object is promised by the check below, before anything is returned.
        payload: dict[str, Any] = json.loads(
            text,
            parse_constant=_refuse_constant,
            parse_float=_finite_float,
            object_pairs_hook=_object_with_unique_keys,
        )
    except (ValueError, RecursionError) as exc:
        raise JsonRpcProtocolError(JSONRPC_PARSE_ERROR, f"Parse error: {exc}") from None
    validate_jsonrpc_request(payload)
    return payload


def _invalid_request(reason: str, req_id: str | int | None = None) -> JsonRpcProtocolError:
    return JsonRpcProtocolError(JSONRPC_INVALID_REQUEST, f"Invalid request: {reason}", req_id)


def _invalid_params(reason: str, req_id: str | int | None = None) -> JsonRpcProtocolError:
    return JsonRpcProtocolError(JSONRPC_INVALID_PARAMS, f"Invalid params: {reason}", req_id)


def validate_jsonrpc_request(
    payload: Any,
) -> tuple[str, dict[str, Any], int | str | None, bool]:
    """Check one parsed message against the JSON-RPC 2.0 envelope as MCP uses it.

    A message is a JSON object whose ``jsonrpc`` is ``"2.0"`` and whose ``method`` is a
    non-empty string. ``params`` may be absent but must otherwise be an object, since MCP
    sends no positional parameters. ``id`` may be absent — the message is then a
    notification, which is never answered — or a string or an integer: ``null``, a boolean,
    a float, an array or an object is not a valid ``id``, whatever a client may send.

    Returns the method, the parameters (an empty object when absent), the ``id`` to echo
    (``None`` for a notification) and whether the message is a notification.
    ``JsonRpcProtocolError`` is raised for anything else, echoing the ``id`` when the message
    carries a valid one.
    """
    if not isinstance(payload, dict):
        raise _invalid_request("a message must be a JSON object")
    has_id = "id" in payload
    req_id: str | int | None = None
    if has_id:
        req_id = payload["id"]
        if not isinstance(req_id, (str, int)) or isinstance(req_id, bool):
            raise _invalid_request("id must be a string or an integer")
    if payload.get("jsonrpc") != JSONRPC_VERSION:
        raise _invalid_request("jsonrpc must be the string '2.0'", req_id)
    method = payload.get("method")
    if not isinstance(method, str) or not method:
        raise _invalid_request("method must be a non-empty string", req_id)
    if "params" in payload and not isinstance(payload["params"], dict):
        raise _invalid_params("params must be an object when present", req_id)
    params: dict[str, Any] = payload.get("params", {})
    return method, params, req_id, not has_id


def strict_json_text(value: Any) -> str:
    """Compact JSON text for ``value`` under the strictest rules.

    Nothing is escaped that need not be, so text in any language stays readable and as short
    as it can be. A non-finite number or an unencodable string raises ``ValueError``, and an
    object JSON cannot carry raises ``TypeError``, rather than text that is not JSON.
    """
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _encode(value: Any) -> bytes:
    """``value`` as it is sent: :func:`strict_json_text` in UTF-8, which is how it is sized."""
    return strict_json_text(value).encode("utf-8")


def _is_strict_json(value: Any) -> bool:
    """Whether ``value`` can be sent as it is: strict JSON, encodable as UTF-8."""
    try:
        _encode(value)
    except (TypeError, ValueError, RecursionError):
        return False
    return True


def _unencodable_response(
    req_id: str | int | None, error: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The response sent in place of one that cannot be encoded.

    ``error`` is kept when it can itself be sent, as when only the ``id`` was at fault, and
    the response then carries ``"id": null``. When nothing of the original can be sent, an
    internal error says that the response could not be encoded.
    """
    if error is None:
        error = {
            "code": JSONRPC_INTERNAL_ERROR,
            "message": "Internal error: the response could not be encoded as strict JSON",
        }
    response: dict[str, Any] = {"jsonrpc": JSONRPC_VERSION, "id": req_id, "error": error}
    if _is_strict_json(response):
        return response
    response = {**response, "id": None}
    return response if _is_strict_json(response) else _unencodable_response(None)


def jsonrpc_result(req_id: str | int | None, result: Any) -> dict[str, Any]:
    """A success response that echoes ``req_id``.

    The response is always strict JSON. A result that is not — a non-finite number, an
    object JSON cannot carry — is answered instead with an internal error, because a
    response that cannot be encoded would leave the client waiting for one that never comes.
    """
    response = {"jsonrpc": JSONRPC_VERSION, "id": req_id, "result": result}
    return response if _is_strict_json(response) else _unencodable_response(req_id)


def jsonrpc_error(
    req_id: str | int | None, code: int, message: str, data: Any = None
) -> dict[str, Any]:
    """An error response that echoes ``req_id`` and carries ``data`` only when it has one.

    Like :func:`jsonrpc_result`, this never returns a response that is not strict JSON. An
    ``id`` that cannot be encoded is answered as ``"id": null``, with the error kept: the
    error is still true of the request without it.
    """
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    response = {"jsonrpc": JSONRPC_VERSION, "id": req_id, "error": error}
    return response if _is_strict_json(response) else _unencodable_response(req_id, error)


# What an agent should do about each platform error it can act on without guessing. The
# table is wrapped read-only: nothing may add a hint to it while the server runs.
_HINTS: Mapping[str, str] = MappingProxyType(
    {
        "SCHEMA_VALIDATION_ERROR": (
            "the arguments do not match what the tool accepts; read details for the field that"
            " failed, correct it and call again"
        ),
        "SEMANTIC_VALIDATION_ERROR": (
            "the arguments are well formed but break a rule of the platform; read message and"
            " details, correct the object they name and call again"
        ),
        "RESOURCE_NOT_FOUND": (
            "nothing of that kind is registered under this id for the signed-in user; list the"
            " objects of that kind and call again with an id from the list"
        ),
        "UNAUTHENTICATED": (
            "the call carries no credentials the platform accepts; sign in or configure a valid"
            " access token and call again"
        ),
        "FORBIDDEN": "the signed-in user may not do this; ask an administrator for the permission",
        "SITE_BOUNDARY_LOCKED": (
            "the object belongs to a Live Site, which is only ever read; change a planned object"
            " instead, or add to the scene beside what is locked"
        ),
        "IDEMPOTENCY_CONFLICT": (
            "this idempotency key already named another request; send the same request again to"
            " read its result, or send the new request under a new key"
        ),
        "ENGINE_UNAVAILABLE": (
            "the engine backend asked for cannot run on this host; call host_capabilities to see"
            " the backends that can and choose one of them"
        ),
        "CONTROL_TIMEOUT": (
            "the engine did not answer a control command in time; check that the host is not"
            " overloaded and submit the job again"
        ),
    }
)

_GENERAL_HINT = (
    "read message and details; correct the request if it is at fault and call again, otherwise"
    " report the error to the platform administrator"
)
_INTERNAL_HINT = (
    "the failure is inside the platform and not in the arguments; call again once, and report"
    " it to the platform administrator if it persists"
)
_OUTPUT_HINT = (
    "the result of the tool is at fault and not the arguments; report the failure to the"
    " platform administrator"
)


def error_hint(error_code: str) -> str:
    """One sentence an agent can act on, for the platform error ``error_code`` names.

    The codes with a hint of their own are those a caller can do something about without
    guessing. Any other code, ``INTERNAL_ERROR`` among them, gets a hint that says how to
    read the envelope instead.
    """
    return _HINTS.get(error_code, _GENERAL_HINT)


def _place(path: tuple[str | int, ...]) -> str:
    """Where a value sits in its payload, written ``$['links'][3]['state']``."""
    return "$" + "".join(f"[{part!r}]" for part in path)


def _key_name(key: Any, path: tuple[str | int, ...]) -> str:
    """The text an object key is written under: itself, or an integer's digits."""
    if isinstance(key, str):
        return key
    if isinstance(key, int) and not isinstance(key, bool):
        return str(key)
    raise ToolOutputError(f"object keys must be text, not {type(key).__name__}, at {_place(path)}")


def _json_safe(value: Any, path: tuple[str | int, ...]) -> Any:
    """The work of :func:`to_json_safe`, which also knows where each value sits."""
    if isinstance(value, Enum):
        return _json_safe(value.value, path)
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ToolOutputError(f"non-finite number {value!r} at {_place(path)}")
        return value
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, BaseModel):
        return _json_safe(value.model_dump(mode="json"), path)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        names = [field.name for field in dataclasses.fields(value)]
        return {name: _json_safe(getattr(value, name), (*path, name)) for name in names}
    if isinstance(value, Mapping):
        safe: dict[str, Any] = {}
        for key, item in value.items():
            name = _key_name(key, path)
            if name in safe:
                raise ToolOutputError(f"object key {name!r} at {_place(path)} is given twice")
            safe[name] = _json_safe(item, (*path, name))
        return safe
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, (*path, index)) for index, item in enumerate(value)]
    kind = type(value)
    named = kind.__qualname__
    if kind.__module__ != "builtins":
        named = f"{kind.__module__}.{named}"
    raise ToolOutputError(f"unsupported type {named} at {_place(path)}")


def to_json_safe(value: Any) -> Any:
    """A copy of ``value`` that holds nothing but what strict JSON can carry.

    Plain JSON values pass through, and a tuple becomes an array. A Pydantic model is dumped
    in JSON mode, a dataclass by its fields, an ``Enum`` by its value, and a ``datetime``, a
    ``date`` or a ``time`` as ISO 8601 text. A key must be a string, or an integer that
    becomes one. Anything else raises :class:`ToolOutputError` naming where it was found: a
    number that is not finite, a value of another type, or a key that is not text.
    """
    return _json_safe(value, ())


def _json_details(details: dict[str, Any]) -> dict[str, Any]:
    """``details`` as strict JSON, or a note in their place when they cannot be sent."""
    try:
        safe: dict[str, Any] = _json_safe(details, ())
    except Exception:
        return {"omitted": "the details could not be encoded as JSON"}
    return safe


def format_tool_error(error: BaseException) -> dict[str, Any]:
    """The payload a tool result carries, with ``isError`` set, when the tool failed.

    A ``WsimError`` keeps its code, message, status and details, and gains a hint. Anything
    else says only that the tool failed inside the platform: neither its message nor its
    traceback reaches the caller, since either may name a path, a token or data the caller
    is not allowed to see. A :class:`ToolOutputError` is the one exception, because its text
    is this module's own and says what the tool returned that was refused.
    """
    if isinstance(error, WsimError):
        return {
            "error_code": error.error_code,
            "message": error.message,
            "http_status": error.http_status,
            "details": _json_details(error.details),
            "hint": error_hint(error.error_code),
        }
    if isinstance(error, ToolOutputError):
        return {
            "error_code": INTERNAL_ERROR_CODE,
            "message": f"the tool returned a result that is not valid JSON: {error}",
            "http_status": 500,
            "details": {},
            "hint": _OUTPUT_HINT,
        }
    return {
        "error_code": INTERNAL_ERROR_CODE,
        "message": "the tool failed with an unexpected internal error",
        "http_status": 500,
        "details": {},
        "hint": _INTERNAL_HINT,
    }


_TRIMMED_HINT = (
    "truncated to fit the context budget; call again for fewer items: narrow the range, "
    "filter by id, or lower the limit"
)
_SUMMARY_HINT = (
    "too large to trim item by item; call again for a smaller result: narrow the range, "
    "filter by id, or lower the limit"
)


def _excess(encoded: bytes, max_bytes: int) -> int:
    """How many bytes ``encoded`` is over the budget: ``0`` when it fits.

    This is the one place a payload is judged against a budget, so a budget means the same
    wherever it is applied.
    """
    if len(encoded) <= max_bytes:
        return 0
    return len(encoded) - max_bytes


def _largest_lists(payload: Any) -> list[tuple[tuple[str, ...], list[Any]]]:
    """The lists ``payload`` holds that lie inside no other list, largest first.

    A list inside another list is left out: cutting the outer one already decides how many
    of the inner ones stay. Of two lists of the same size the one whose path comes first is
    cut, so the same payload always gives the same answer.
    """
    found: list[tuple[tuple[str, ...], list[Any]]] = []
    # Only a list inside the payload is found, never the payload itself: beside a payload
    # that is not an object there is nowhere to report the cut.
    pending: list[tuple[tuple[str, ...], Any]] = []
    if isinstance(payload, dict):
        pending.append(((), payload))
    while pending:
        path, node = pending.pop()
        if isinstance(node, dict):
            pending.extend(((*path, key), item) for key, item in node.items())
        elif isinstance(node, list) and node:
            found.append((path, node))
    found.sort(key=lambda entry: (-len(_encode(entry[1])), tuple(str(part) for part in entry[0])))
    return found


def _replaced(root: dict[str, Any], path: tuple[str, ...], value: Any) -> dict[str, Any]:
    """``root`` with the value at ``path`` replaced by ``value``.

    Only the objects along ``path`` are copied. Every other value is shared with ``root``,
    and nothing in ``root`` is changed.
    """
    parents = [root]
    for key in path[:-1]:
        parents.append(parents[-1][key])
    rebuilt = {**parents[-1], path[-1]: value}
    for parent, key in zip(reversed(parents[:-1]), reversed(path[:-1]), strict=True):
        rebuilt = {**parent, key: rebuilt}
    return rebuilt


def _pruned(payload: Any, kept: Mapping[tuple[str, ...], int], total_bytes: int) -> dict[str, Any]:
    """``payload`` with each list of ``kept`` replaced by the first items it keeps."""
    candidate: dict[str, Any] = payload
    omitted = 0
    for path, keep in kept.items():
        node: Any = candidate
        for key in path:
            node = node[key]
        omitted += len(node) - keep
        candidate = _replaced(candidate, path, node[:keep])
    candidate["truncated"] = True
    candidate["omitted_items"] = omitted
    candidate["total_bytes"] = total_bytes
    # A hint the payload brought is the better one: its author knows what the caller was
    # asking for, as an error envelope does when it says how to correct the request.
    candidate.setdefault("hint", _TRIMMED_HINT)
    return candidate


def _next_keep(low: int, high: int) -> int:
    """How many items of one list to try next, among the untried lengths ``low`` to ``high``.

    While nothing is known to fit, the empty prefix is tried first: one encode tells whether
    the list can help at all. After that the search doubles what is known to fit before it
    bisects what is left, so nothing much larger than the budget is encoded more than once.
    """
    if low == 0:
        return 0
    reach = low + max(1, low)
    return reach if reach <= high else (low + high) // 2


def _prefix_within(text: str, room: int) -> str:
    """The longest start of ``text`` that fits ``room`` bytes as the text of a JSON string.

    Its size is measured rather than counted, with the string's own quotes left out: a quote
    or a backslash in the text takes two bytes once escaped, and a character of another
    script takes up to four.
    """
    low, high = 0, min(len(text), room)
    while low < high:
        middle = (low + high + 1) // 2
        if len(_encode(text[:middle])) - 2 <= room:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def _summary(encoded: bytes, max_bytes: int) -> dict[str, Any]:
    """What is sent when nothing else fits: the size, the start of the text, and what to do.

    The fixed part and the hint are short enough to fit the smallest budget, which the tests
    pin, so the preview takes whatever room is left.
    """
    skeleton: dict[str, Any] = {
        "truncated": True,
        "original_bytes": len(encoded),
        "preview": "",
        "hint": _SUMMARY_HINT,
    }
    # The preview's own quotes take the place of the skeleton's two, so the room left over
    # is for the text of the preview alone.
    room = max_bytes - len(_encode(skeleton))
    # No character takes more than four bytes, so this much of the start of the text holds
    # enough of it to fill the room. A character cut at the end is dropped, not half read.
    head = encoded[: 4 * room].decode("utf-8", errors="ignore")
    return {**skeleton, "preview": _prefix_within(head, room)}


def _cut_back(payload: Any, encoded: bytes, max_bytes: int) -> dict[str, Any]:
    """A smaller form of one oversized payload; see :func:`truncate_for_context`."""
    kept: dict[tuple[str, ...], int] = {}
    for path, items in _largest_lists(payload)[:MAX_TRIMMED_LISTS]:
        best: dict[str, Any] | None = None
        low, high = 0, len(items) - 1
        while low <= high:
            kept[path] = _next_keep(low, high)
            candidate = _pruned(payload, kept, len(encoded))
            if _excess(_encode(candidate), max_bytes):
                high = kept[path] - 1
            else:
                best = candidate
                low = kept[path] + 1
        if best is not None:
            return best
        kept[path] = 0
    return _summary(encoded, max_bytes)


def truncate_for_context(
    payload: Any, *, max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
) -> tuple[Any, bool]:
    """Bring one payload inside the context budget, dropping as little as it can.

    A payload is measured as compact UTF-8 JSON under the strictest rules — the text a
    caller receives — and one that fits is returned untouched with ``False``.

    One that does not fit is returned with ``True``, cut back as little as the budget
    allows. The largest list it holds is cut to the longest prefix that fits, and if even an
    empty one leaves it too large, the next largest list, up to :data:`MAX_TRIMMED_LISTS` of
    them. What is kept then carries ``truncated``, ``omitted_items`` and ``total_bytes``
    beside it, in place of any values of those names the payload holds, and ``hint`` unless
    the payload has a hint of its own, which is kept. What still does not fit, or holds no
    list to cut — a long text, objects nested deeply — is replaced by a summary that always
    fits: ``truncated``, ``original_bytes``, the start of the text as ``preview``, and
    ``hint``.

    The payload itself is never changed. A value that is not strict JSON — a non-finite
    number, an object JSON cannot carry — raises ``ValueError`` or ``TypeError``, and a
    budget below :data:`MIN_RESPONSE_BUDGET_BYTES` raises ``ValueError``.
    """
    if max_bytes < MIN_RESPONSE_BUDGET_BYTES:
        raise ValueError(
            f"max_bytes must be at least {MIN_RESPONSE_BUDGET_BYTES} for an answer to fit,"
            f" got {max_bytes}"
        )
    encoded = _encode(payload)
    if not _excess(encoded, max_bytes):
        return payload, False
    return _cut_back(payload, encoded, max_bytes), True
