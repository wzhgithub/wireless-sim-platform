"""The measured-data and realtime tools of the MCP server: an export ingested as a ``Collected
Data Asset``, the assets a user may read, and the streams and pollers by which a ``Live Site``
reaches the platform while it runs.

Four tools, each a thin adapter over what the gateway already does. ``ingest_data_asset`` and
``manage_data_asset`` are the gateway's asset routes, and ``manage_realtime_stream`` and
``manage_realtime_poller`` are its realtime routes: the same data adapters and the same ingest, the
same store, the same check of an address and the same audit records. Nothing of them is written a
second time here.

**Nothing is read from the host.** An export arrives as an argument of the call — ``content``, the
export as text, or ``content_base64``, its bytes as Base64 — and never as a path. It is staged in a
directory that exists for the length of the call alone, whatever comes of the call, and no
argument of any of the four tools names a file of the host. ``filename`` says how the export is
named while it is staged, and by its suffix in which of the three formats it is read.

**Who sees what.** Who the caller is comes from the context. An asset, a stream or a poller that
belongs to another ``User`` is not found (404), exactly as over HTTP, so whose records exist is
never said; an ``Administrator`` may read them all. Only an Administrator may set up or remove a
poller, since a poller makes the gateway send requests to an address: anybody else is refused (403)
by every action, and a refused attempt to set one up or remove one is written to the audit record
as it is over HTTP. An answer names the headers of a poller and never says what they hold.

**Arguments.** An argument that is missing, of the wrong type or outside its range is refused with
``SCHEMA_VALIDATION_ERROR`` (400) before anything is stored, and the refusal names the argument. An
argument sent as ``null`` counts as one that was not sent. A ``bool`` is never read as a number, a
number or a text is never read as a flag, and an argument that the action does not read is refused
rather than ignored. A document — a ``Binding Map``, an alignment policy, the configuration of a
stream or of a poller, the events of a push — is refused wherever in it lies a string that cannot
be written as UTF-8, an object or an array that holds itself, a key that is not text, a whole
number longer than an integer of 64 bits or a number that is NaN or infinite: none of them can be
written as JSON. One nested more than 64 levels deep is refused too, further than the platform's
own way of writing JSON goes. A refusal the platform itself raises is passed on as it was raised,
with its ``details`` and its status. One that would name where the export was staged names the
export by ``filename`` instead, so that no directory of the host is ever said.

Within a push every event stands alone, as over HTTP: a malformed one is refused on its own and
counted as ``rejected``, and the events around it are taken in.

Nothing is kept between calls: the module holds its functions and read-only tables alone, every
input schema is made for the server that registers the tools, and a tool works only from the
context and the arguments of its own call.
"""

from __future__ import annotations

import base64
import errno
import json
import math
import tempfile
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from wsim.adapters import ADAPTERS_BY_KIND, adapter_for
from wsim.contracts import (
    BindingMap,
    DataAlignmentPolicy,
    ForbiddenError,
    RealtimePollerConfig,
    RealtimePollerListResponse,
    RealtimePollerResponse,
    RealtimeStreamConfig,
    RealtimeStreamListResponse,
    RealtimeStreamResponse,
    SchemaValidationError,
    WsimError,
)
from wsim.contracts.gateway_api import AssetSummary
from wsim.contracts.realtime import RealtimeEvent
from wsim.mcp import McpContext, McpServer, ToolSpec
from wsim.realtime import validate_poller_url
from wsim.store.identity import AssetRecord

if TYPE_CHECKING:  # the gateway is heavy; its type is needed for annotations alone
    from wsim.contracts.protocols import DataAdapterPlugin
    from wsim.gateway.service import GatewayService
    from wsim.realtime import StoredRealtimePoller, StoredRealtimeStream

__all__ = [
    "MAX_ASSET_BYTES",
    "MAX_DOCUMENT_DEPTH",
    "MAX_FILENAME_CHARS",
    "MAX_PUSHED_EVENTS",
    "MAX_READ_EVENTS",
    "register_data_tools",
]

#: The most bytes of raw export one call carries, decoded. A measured campaign's CSV, JSON or
#: Parquet export stays far below this, and the bound keeps one message from filling the context
#: of the model that called or the memory of the host that serves.
MAX_ASSET_BYTES = 4 * 1024 * 1024
#: How many characters of Base64 hold that many bytes at the most, padding included.
_MAX_BASE64_CHARS = 4 * ((MAX_ASSET_BYTES + 2) // 3)
#: The largest whole number a signed 64-bit integer holds, and the longest a document's may be.
_MAX_INT64 = (1 << 63) - 1
#: How many characters a file name may have at the most.
MAX_FILENAME_CHARS = 128
#: How deep a document may be nested, in objects and arrays one inside the other. No document
#: the platform reads is anywhere near this deep, and the walk below reads one to this depth
#: without recursing, where the platform's own way of writing JSON recurses.
MAX_DOCUMENT_DEPTH = 64
#: The most events one push carries. A batch of the IDL holds at most
#: :data:`~wsim.contracts.MAX_EVENTS_PER_BATCH`; one call holds fewer, since a push is one
#: message and what is answered of it must fit a context budget.
MAX_PUSHED_EVENTS = 500
#: The most events one reading answers, where the console's routes read 5,000.
MAX_READ_EVENTS = 500

#: What each tool takes where the caller names it: the file name of an export that is staged, and
#: how many events a reading answers.
_DEFAULT_FILENAME = "raw.csv"
_DEFAULT_LIMIT = 100

#: MCP's own hint that a tool changes nothing, for the one tool that only reads: a client may
#: then call it without asking its user each time.
_READ_ONLY = {"readOnlyHint": True}

#: The arguments of the three tools that have actions that each action reads beside ``action``.
#: An argument sent that the action does not read is refused, since nothing sent is silently
#: ignored.
_ASSET_READERS: dict[str, tuple[str, ...]] = {"asset_id": ("meta",), "version": ("meta",)}
_STREAM_READERS: dict[str, tuple[str, ...]] = {
    "stream_id": ("get", "push_events", "snapshot", "events", "rejections"),
    "config": ("save",),
    "events": ("push_events",),
    "limit": ("events", "rejections"),
}
_POLLER_READERS: dict[str, tuple[str, ...]] = {"config": ("save",), "poller_id": ("delete",)}

#: The fields of the contracts these tools read that the contracts themselves read leniently:
#: Pydantic takes ``true`` for a number, ``1`` for a flag and ``"5"`` for either. Here each is
#: what JSON says it is and nothing else, before the contract reads it.
_STRICT: dict[type[BaseModel], tuple[tuple[str, str], ...]] = {
    DataAlignmentPolicy: (("epoch_offset_s", "a number"),),
    RealtimeStreamConfig: (
        ("stale_after_ms", "a number"),
        ("future_tolerance_ms", "a number"),
        ("enabled", "a boolean"),
    ),
    RealtimePollerConfig: (
        ("poll_interval_ms", "a number"),
        ("timeout_ms", "an integer"),
        ("enabled", "a boolean"),
    ),
}

# ---------------------------------------------------------------------------
# Reading the arguments
# ---------------------------------------------------------------------------


def _refusal(argument: str, problem: str, **details: Any) -> SchemaValidationError:
    """The refusal of one argument; ``problem`` completes ``the argument <name> ...``."""
    return SchemaValidationError(
        f"the argument {argument!r} {problem}", details={"argument": argument, **details}
    )


def _kind(value: Any) -> str:
    """The JSON name of the type of ``value``, a boolean before an integer as JSON has it.

    What is said is the name of the type and never the value: a whole number of thousands of
    digits has no short spelling, and text may hold what a message cannot carry.
    """
    if value is None:
        return "null"
    for python, named in (
        (bool, "boolean"),
        (int, "integer"),
        (float, "number"),
        (str, "string"),
        (dict, "object"),
        (list, "array"),
        (tuple, "array"),
    ):
        if isinstance(value, python):
            return named
    return type(value).__name__


def _wrong_type(name: str, value: Any, expected: str) -> SchemaValidationError:
    return _refusal(
        name, f"must be {expected}, not {_kind(value)}", reason="wrong_type", expected=expected
    )


def _sent(args: dict[str, Any], name: str) -> Any:
    """The argument ``name`` as it was sent: ``None`` when it was not, or was sent as ``null``."""
    return args.get(name)


def _required(args: dict[str, Any], name: str) -> Any:
    value = _sent(args, name)
    if value is None:
        raise _refusal(name, "is required", reason="missing_argument")
    return value


def _text_value(name: str, value: Any) -> str:
    """A value that is text a JSON message can carry back."""
    if not isinstance(value, str):
        raise _wrong_type(name, value, "a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _refusal(name, "must be UTF-8 text", reason="not_utf8") from None
    return value


def _saying(name: str, value: Any) -> str:
    """A value that is text, says something and can be written as UTF-8."""
    text = _text_value(name, value)
    if not text.strip():
        raise _refusal(name, "must be a non-empty string", reason="empty")
    return text


def _required_text(args: dict[str, Any], name: str) -> str:
    """A text argument the action cannot do without."""
    return _saying(name, _required(args, name))


def _utf8(argument: str, text: str) -> None:
    """Refuse ``text`` where it cannot be written as UTF-8: a JSON escape can carry a lone
    surrogate, and it can be written neither into an answer nor into the store."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise _refusal(
            argument, "holds a string that is not UTF-8 text", reason="not_utf8"
        ) from None


def _entered(argument: str, container: Any, ancestors: set[int]) -> None:
    """Take note of a container the walk has entered, and refuse one that holds itself."""
    if id(container) in ancestors:
        raise _refusal(
            argument,
            "holds an object or an array that contains itself, and a document is a tree",
            reason="cyclic",
        )
    ancestors.add(id(container))


def _walked(argument: str, value: Any) -> None:
    """Refuse, wherever it lies in ``value``, what a document cannot hold.

    A document arrives as text, and a JSON escape can still carry a lone surrogate; a cycle, a key
    that is not text, a whole number too long for a 64-bit integer, a number that is not finite
    and a value of a type JSON has none cannot be written as JSON at all. Each is refused here as
    the fault of ``argument``, before anything parses the document. So is a document nested more
    than :data:`MAX_DOCUMENT_DEPTH` levels deep: no document the platform reads is anywhere near
    that deep, and one far deeper would fail inside the platform's own way of writing JSON, which
    recurses.

    The walk keeps a stack of its own and recurses not at all, so that a document nested to that
    depth is read to its end. ``ancestors`` holds the containers on the path from the document
    down to the one being read, and no others: a container is refused for holding itself only when
    it is its own ancestor. ``seen`` holds every container the walk has finished with, and one
    that two branches of a document both name is read once and is no cycle.
    """
    stack: list[tuple[Any, bool, int]] = [(value, True, 0)]
    ancestors: set[int] = set()
    seen: set[int] = set()
    while stack:
        item, entering, depth = stack.pop()
        if isinstance(item, str):
            _utf8(argument, item)
        elif isinstance(item, bool) or item is None:
            continue
        elif isinstance(item, int):
            if not -_MAX_INT64 <= item <= _MAX_INT64:
                raise _refusal(
                    argument,
                    f"holds a whole number of {item.bit_length()} bits, and no whole number of a"
                    " document is longer than an integer of 64 bits",
                    reason="out_of_range",
                    minimum=-_MAX_INT64,
                    maximum=_MAX_INT64,
                )
        elif isinstance(item, float):
            if not math.isfinite(item):
                raise _refusal(
                    argument, "holds a number that is NaN or infinite", reason="not_finite_number"
                )
        elif not entering:
            ancestors.discard(id(item))  # the last of a container's content has been read
        elif not isinstance(item, (dict, list, tuple)):
            raise _refusal(
                argument,
                f"holds a value of a type JSON has none, {type(item).__name__}",
                reason="wrong_type",
                expected="a JSON value",
            )
        elif id(item) in ancestors:
            _entered(argument, item, ancestors)  # its own ancestor: it holds itself, and is refused
        elif id(item) in seen:
            continue  # read to its end already, by another way to the same container
        elif depth >= MAX_DOCUMENT_DEPTH:
            raise _refusal(
                argument,
                f"is nested more than {MAX_DOCUMENT_DEPTH} levels deep, in objects and arrays one"
                " inside the other",
                reason="out_of_range",
                maximum=MAX_DOCUMENT_DEPTH,
            )
        else:
            _entered(argument, item, ancestors)
            seen.add(id(item))
            stack.append((item, False, depth))
            if isinstance(item, dict):
                if any(not isinstance(key, str) for key in item):
                    raise _refusal(
                        argument,
                        "holds a key that is not text",
                        reason="wrong_type",
                        expected="string",
                    )
                stack.extend((child, True, depth + 1) for child in (*item.keys(), *item.values()))
            else:
                stack.extend((child, True, depth + 1) for child in item)


def _document(args: dict[str, Any], name: str) -> dict[str, Any] | None:
    """The object argument ``name`` as a document: ``None`` when it is left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _wrong_type(name, value, "an object")
    _walked(name, value)
    return value


def _strictly_typed(name: str, document: dict[str, Any], fields: Sequence[tuple[str, str]]) -> None:
    """Refuse a field of ``document`` that is not of the type JSON gives it, by the table
    :data:`_STRICT`. A field that is left out, or sent as ``null``, is left to the contract."""
    for field, expected in fields:
        if field not in document or document[field] is None:
            continue
        value = document[field]
        if expected == "a boolean":
            well_typed = isinstance(value, bool)
        elif expected == "an integer":
            well_typed = isinstance(value, int) and not isinstance(value, bool)
        else:
            well_typed = isinstance(value, (int, float)) and not isinstance(value, bool)
        if not well_typed:
            raise _wrong_type(f"{name}.{field}", value, expected)


def _read[Model: BaseModel](args: dict[str, Any], name: str, model: type[Model]) -> Model:
    """The object argument ``name``, read as the contract ``model``; one that was not sent is
    required."""
    document = _document(args, name)
    if document is None:
        raise _refusal(name, "is required", reason="missing_argument")
    return _validated(name, document, model)


def _read_or_none[Model: BaseModel](
    args: dict[str, Any], name: str, model: type[Model]
) -> Model | None:
    """The object argument ``name``, read as the contract ``model``: ``None`` when it is left out
    or is ``null``."""
    document = _document(args, name)
    if document is None:
        return None
    return _validated(name, document, model)


def _validated[Model: BaseModel](name: str, document: dict[str, Any], model: type[Model]) -> Model:
    """A document read as the contract ``model``.

    What the contract refuses is refused as a schema error that names the argument and lists each
    field that is wrong and why; what was sent is not echoed back. The document has been walked,
    and its fields are typed strictly first, since the contract reads some of what it should
    refuse too leniently to refuse it, and cannot even name a whole number of thousands of digits.
    """
    _strictly_typed(name, document, _STRICT.get(model, ()))
    try:
        return model.model_validate(document)
    except ValidationError as error:
        # Each field is named as it stands in the call — ``config.url``, and not ``url`` — as
        # the fields typed strictly above are.
        errors = [
            {
                "field": ".".join((name, *(str(part) for part in item["loc"]))),
                "message": str(item["msg"]),
                "type": str(item["type"]),
            }
            for item in error.errors(include_url=False)
        ]
        wrong = "; ".join(f"{item['field']}: {item['message']}" for item in errors)
        raise _refusal(
            name, f"is not a valid {model.__name__}: {wrong}", reason="malformed", errors=errors
        ) from None


def _joined(names: Sequence[str]) -> str:
    """``"list"``, ``"events and rejections"`` or ``"get, push_events and snapshot"``."""
    if len(names) < 3:
        return " and ".join(names)
    return ", ".join((*names[:-1], f"and {names[-1]}"))


def _one_of_value(name: str, value: Any, allowed: Sequence[str]) -> str:
    """A value that must be one of ``allowed``; what it is not allowed to be is never repeated
    from its value, only from what is allowed."""
    if not isinstance(value, str):
        raise _wrong_type(name, value, "the name of one of the allowed values")
    if value not in allowed:
        raise _refusal(
            name,
            f"must be one of {_joined([repr(item) for item in allowed])}, not {value!r}",
            reason="not_one_of",
            allowed=list(allowed),
        )
    return value


def _action(
    args: dict[str, Any], actions: Sequence[str], readers: dict[str, tuple[str, ...]]
) -> str:
    """The ``action`` argument of a tool, and the rule that goes with it: every other argument of
    the tool is read by some of the actions alone, and one sent that the action does not read is
    refused rather than ignored."""
    action = _one_of_value("action", _required(args, "action"), actions)
    for name, reading in readers.items():
        if _sent(args, name) is not None and action not in reading:
            raise _refusal(
                name,
                f"is not read by the action {action!r}: it is read by {_joined(reading)}",
                reason="unread_argument",
                action=action,
                read_by=list(reading),
            )
    return action


def _limit(args: dict[str, Any]) -> int:
    """How many events a reading answers: at least one and at most :data:`MAX_READ_EVENTS`."""
    name = "limit"
    value = _sent(args, name)
    if value is None:
        return _DEFAULT_LIMIT
    if not isinstance(value, int) or isinstance(value, bool):
        raise _wrong_type(name, value, "an integer")
    if not 1 <= value <= MAX_READ_EVENTS:
        raise _refusal(
            name,
            f"must be at least 1 and at most {MAX_READ_EVENTS}, not {_written(value)}",
            reason="out_of_range",
            minimum=1,
            maximum=MAX_READ_EVENTS,
        )
    return value


def _written(whole: int) -> str:
    """``whole`` as a message writes it: in digits or, where it has more digits than Python
    writes out for an integer, by how many bits it has."""
    if abs(whole) <= _MAX_INT64:
        return str(whole)
    return f"an integer with {whole.bit_length()} bits"


def _too_large(name: str) -> SchemaValidationError:
    return _refusal(
        name,
        f"must hold at most {MAX_ASSET_BYTES} bytes once decoded",
        reason="asset_too_large",
        limit_bytes=MAX_ASSET_BYTES,
    )


def _decoded(name: str, value: Any) -> bytes:
    """The argument ``name`` as the bytes its Base64 holds.

    The text is Base64 as RFC 4648 writes it, with line breaks and spaces ignored: an export
    written out by a tool that wraps its lines is still the same export. Anything else is refused,
    and so is a text that would hold more than :data:`MAX_ASSET_BYTES` bytes — which is known from
    the length of the text, before a byte of it is decoded.
    """
    plain = "".join(_text_value(name, value).split())
    if len(plain) > _MAX_BASE64_CHARS:
        raise _too_large(name)
    try:
        data = base64.b64decode(plain, validate=True)
    except ValueError:  # binascii.Error is one, as is a character outside ASCII
        raise _refusal(name, "is not Base64 text", reason="not_base64") from None
    if len(data) > MAX_ASSET_BYTES:
        raise _too_large(name)
    return data


def _export(args: dict[str, Any]) -> bytes:
    """The raw export the caller sent, as bytes: by ``content`` as text or by ``content_base64``
    as Base64, and by exactly one of the two."""
    content, encoded = _sent(args, "content"), _sent(args, "content_base64")
    if content is not None and encoded is not None:
        raise _refusal(
            "content_base64",
            "is given together with content: send the export one way, as content or as"
            " content_base64, and not both",
            reason="ambiguous_argument",
        )
    if encoded is not None:
        return _decoded("content_base64", encoded)
    if content is None:
        raise _refusal(
            "content",
            "is required: the export itself, as content or as content_base64",
            reason="missing_argument",
        )
    text = _text_value("content", content)
    # The size is measured in bytes, and never counted in characters: a character of UTF-8 takes
    # from one byte to four. A text with more characters than the limit is too large without being
    # measured; one with fewer is measured, and may still be too large.
    if len(text) > MAX_ASSET_BYTES or len(text.encode("utf-8")) > MAX_ASSET_BYTES:
        raise _too_large("content")
    return text.encode("utf-8")


def _filename(args: dict[str, Any]) -> str:
    """The name an export is staged under: a file name alone, and never a place.

    The name is the last part of a path and nothing else, so that what is written is written
    inside the directory the call made and nowhere else: no separator, no parent, and no name that
    begins with a dot, which names the directory itself or a file with no suffix. The adapters
    tell CSV, JSON and Parquet apart by the suffix, so the name ends in one of them or the export
    is refused as of no known format.
    """
    name = "filename"
    value = _sent(args, name)
    if value is None:
        return _DEFAULT_FILENAME
    text = _text_value(name, value)
    if not text.strip():
        raise _refusal(name, "must be a non-empty string", reason="empty")
    if len(text) > MAX_FILENAME_CHARS:
        raise _refusal(
            name,
            f"must be at most {MAX_FILENAME_CHARS} characters long, not {len(text)}",
            reason="out_of_range",
            maximum=MAX_FILENAME_CHARS,
        )
    controls = sorted({f"U+{ord(char):04X}" for char in text if unicodedata.category(char) == "Cc"})
    if controls:
        raise _refusal(
            name,
            "must hold no control character; it holds " + ", ".join(controls),
            reason="control_character",
            characters=controls,
        )
    for refused in ("/", "\\", ".."):
        if refused in text:
            raise _refusal(
                name,
                f"must be a file name alone and hold no {refused!r}: the export is staged in a"
                " directory of the call's own, and in no other",
                reason="not_a_file_name",
            )
    if text.startswith("."):
        raise _refusal(
            name,
            "must not begin with a dot: it names a file, and by its suffix the format of one",
            reason="not_a_file_name",
        )
    return text


def _events(args: dict[str, Any]) -> list[Any]:
    """The events of one push: an array of at most :data:`MAX_PUSHED_EVENTS`, each a document."""
    name = "events"
    value = _required(args, name)
    if not isinstance(value, list):
        raise _wrong_type(name, value, "an array of events")
    if len(value) > MAX_PUSHED_EVENTS:
        raise _refusal(
            name,
            f"must hold at most {MAX_PUSHED_EVENTS} events, not {len(value)}: push the rest in"
            " another call",
            reason="too_many_events",
            limit_events=MAX_PUSHED_EVENTS,
            event_count=len(value),
        )
    _walked(name, value)
    return value


# ---------------------------------------------------------------------------
# What the tools are adapters of
# ---------------------------------------------------------------------------


def _service(ctx: McpContext) -> GatewayService:
    """The gateway of this call, typed: a context holds it without a type of its own."""
    service: GatewayService = ctx.service
    return service


def _registries() -> tuple[dict[str, type[DataAdapterPlugin]], Mapping[str, DataAdapterPlugin]]:
    """The registries a data adapter is named in: the platform's own adapters, as ``wsim ingest``
    names them, and the data adapters of the official plugins.

    Both are read here and not at the top of the module, as the gateway's asset routes read them
    for the same reason: ``wsim.cli.main`` imports the MCP transports, which import this module,
    so a module that imported it back would be a cycle. The scheduler, which holds the plugins,
    is heavy for a module whose schema alone is needed to list a tool.
    """
    from wsim.cli.main import BUILTIN_ADAPTERS
    from wsim.scheduler import official_plugins

    return BUILTIN_ADAPTERS, official_plugins().data_adapters


def _known_adapters() -> list[str]:
    """Every name a data adapter answers to, each once, as the gateway's asset routes list them.

    The platform's own adapters come first, then the kinds the Digital Twin added, then the data
    adapters of the official plugins. An adapter can stand in two of the registries, as the
    ephemeris adapter does: it is named once, where the first registry that holds it comes.
    """
    built_in, registered = _registries()
    kinds = sorted(kind.value for kind in ADAPTERS_BY_KIND)
    return list(dict.fromkeys((*built_in, *kinds, *sorted(registered))))


def _adapter(name: str) -> DataAdapterPlugin:
    """The data adapter ``name`` names, by the order in which the gateway's asset routes look
    for it: the platform's own adapters, then the kinds the Digital Twin added, then the official
    plugins' registered data adapters. A name no registry holds is not an argument this tool
    reads, and is refused before this is asked."""
    built_in, registered = _registries()
    if name in built_in:
        return built_in[name]()
    if name in {kind.value for kind in ADAPTERS_BY_KIND}:
        return adapter_for(name)
    if name not in registered:
        raise _refusal(
            "adapter",
            "must name a data adapter the platform holds",
            reason="not_one_of",
            allowed=_known_adapters(),
        )
    return registered[name]


def _summary(record: AssetRecord) -> dict[str, Any]:
    """One asset record as the console's asset page reads it, by the gateway's own rule for
    whether a measured SINR trace may use the asset."""
    from wsim.gateway.assets import usable_as_measured_sinr_trace

    return AssetSummary(
        asset_id=record.asset_id,
        version=record.version,
        kind=record.kind,
        sha256=record.sha256,
        owner_user_id=record.owner_user_id,
        created_at=record.created_at,
        has_reference_signal_power_s=record.has_reference_signal_power_s,
        has_noise_plus_interference=record.has_noise_plus_interference,
        has_full_psd=record.has_full_psd,
        usable_as_measured_sinr_trace=usable_as_measured_sinr_trace(record),
    ).model_dump(mode="json")


def _stream_response(stored: StoredRealtimeStream) -> RealtimeStreamResponse:
    """A stream as the gateway's realtime routes answer it: its configuration and when it was
    written, and not who owns it."""
    return RealtimeStreamResponse(
        config=stored.config, created_at=stored.created_at, updated_at=stored.updated_at
    )


def _poller_response(stored: StoredRealtimePoller) -> RealtimePollerResponse:
    """A poller as the gateway's realtime routes answer it: the names of its headers, and never
    what they hold."""
    return RealtimePollerResponse(
        poller_id=stored.poller_id,
        stream_id=stored.stream_id,
        url=stored.url,
        poll_interval_ms=stored.poll_interval_ms,
        timeout_ms=stored.timeout_ms,
        header_names=list(stored.header_names),
        enabled=stored.enabled,
        created_at=stored.created_at,
        updated_at=stored.updated_at,
    )


def _unnamed(value: Any, where: str, filename: str) -> Any:
    """``value`` with every mention of ``where`` replaced by ``filename``."""
    if isinstance(value, str):
        return value.replace(where, filename)
    if isinstance(value, dict):
        return {key: _unnamed(item, where, filename) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_unnamed(item, where, filename) for item in value]
    return value


def _staged_nowhere(error: WsimError, staged: Path, filename: str) -> WsimError:
    """``error`` as it reads once the place the export was staged in is not said.

    A data adapter refuses an export by naming the file it read, in its message and in its
    details. Over this tool that file is in a directory of the host, which exists for the length
    of the call alone and is no business of the caller's: the refusal names the export by the file
    name the caller gave instead. Its code, its status and everything else it says stay the
    adapter's own.
    """
    where = str(staged)
    return type(error)(
        error.message.replace(where, filename), details=_unnamed(error.details, where, filename)
    )


def _audit_pollers(
    service: GatewayService, actor_id: str, *, refused: bool, detail: dict[str, Any]
) -> None:
    """Write to the audit record that ``actor_id`` did, or tried to do, something with a poller,
    as the gateway's realtime routes write it."""
    # How an attempt ended is named by the gateway's identity module, which is loaded by a call
    # and never while this module is imported.
    from wsim.gateway import identity

    outcome = identity.OUTCOME_FAILURE if refused else identity.OUTCOME_SUCCESS
    service.record_audit(actor_id, "realtime_pollers", outcome, detail)


def _names(actions: Sequence[tuple[str, str]]) -> list[str]:
    return [name for name, _ in actions]


def _ingest_data_asset(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """A raw export ingested as the caller's ``Collected Data Asset``, by the gateway's ingest."""
    # The export is measured before any other argument is read.
    data = _export(args)
    adapter = _adapter(_one_of_value("adapter", _required(args, "adapter"), _known_adapters()))
    asset_id = _required_text(args, "asset_id")
    version = _required_text(args, "version")
    filename = _filename(args)
    binding = _read(args, "binding_map", BindingMap)
    policy = _read_or_none(args, "alignment_policy", DataAlignmentPolicy)
    with tempfile.TemporaryDirectory(prefix="wsim-mcp-asset-") as staging:
        staged = Path(staging) / filename
        try:
            staged.write_bytes(data)
        except OSError as error:
            if error.errno != errno.ENAMETOOLONG:
                raise
            # A name of the right length in characters, and too long for the host in bytes.
            raise _refusal(
                "filename",
                "is too long a file name for this host",
                reason="out_of_range",
                maximum=MAX_FILENAME_CHARS,
            ) from None
        try:
            record = _service(ctx).ingest_asset(
                ctx.actor, adapter, staged, asset_id, version, binding, policy
            )
        except WsimError as error:
            raise _staged_nowhere(error, staged, filename) from None
    return _summary(record)


def _manage_data_asset(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The assets the caller may read, or the size of one of them: nothing is changed."""
    action = _action(args, _names(_ASSET_ACTIONS), _ASSET_READERS)
    service = _service(ctx)
    if action == "list":
        return {"assets": [_summary(record) for record in service.list_assets(ctx.actor)]}
    asset_id = _required_text(args, "asset_id")
    version = _required_text(args, "version")
    # The gateway reads the asset as its caller may read it, and verifies the file against its
    # digest, before it says where the file is; where that is stays here.
    canonical = service.asset_file(ctx.actor, asset_id, version)
    return {
        "asset_id": asset_id,
        "version": version,
        "size_bytes": canonical.stat().st_size,
        "filename": f"{asset_id}-{version}.parquet",
    }


def _manage_realtime_stream(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The caller's realtime streams read, configured and fed, as the gateway's realtime routes
    serve them."""
    action = _action(args, _names(_STREAM_ACTIONS), _STREAM_READERS)
    service, actor = _service(ctx), ctx.actor
    store, ingest = service.realtime_store, service.realtime
    if action == "list":
        return RealtimeStreamListResponse(
            streams=[_stream_response(one) for one in store.list_streams(viewer=actor)]
        ).model_dump(mode="json")
    if action == "save":
        config = _read(args, "config", RealtimeStreamConfig)
        return _stream_response(store.save_stream(config, viewer=actor)).model_dump(mode="json")
    # Every argument is read before the stream is: a call that cannot be read is refused (400)
    # even for a stream the caller may not read, and the stream is not found (404) after.
    stream_id = _required_text(args, "stream_id")
    events = _events(args) if action == "push_events" else ()
    limit = _limit(args) if action in ("events", "rejections") else _DEFAULT_LIMIT
    stream = store.get_stream(stream_id, viewer=actor)
    if action == "get":
        return _stream_response(stream).model_dump(mode="json")
    if action == "push_events":
        # What a collector pushes over HTTP is the text of the same events; where they are said
        # to come from is the stream's own word.
        pushed = json.dumps(events).encode("utf-8")
        return ingest.ingest_ndjson(
            stream_id, pushed, source_kind=stream.config.source_kind
        ).model_dump(mode="json")
    if action == "snapshot":
        return ingest.snapshot(stream_id).model_dump(mode="json")
    if action == "events":
        return {
            "stream_id": stream_id,
            "events": [
                record.model_dump(mode="json") for record in ingest.recent_events(stream_id, limit)
            ],
        }
    return {
        "stream_id": stream_id,
        "rejections": [
            item.model_dump(mode="json") for item in ingest.recent_rejections(stream_id, limit)
        ],
    }


def _administrator(ctx: McpContext, args: dict[str, Any]) -> GatewayService:
    """The gateway of this call, once its caller is shown to be an ``Administrator``; for anybody
    else the 403 that every action about the pollers is refused with.

    Setting up or removing a poller makes the gateway send requests to an address, so the caller
    is judged before anything is read of the arguments, as the gateway's own dependency judges
    them before it reads a body. A refused attempt to do either is written to the audit record
    before it is refused; a refused read is not.
    """
    service = _service(ctx)
    if ctx.actor.is_admin:
        return service
    if args.get("action") != "list":
        _audit_pollers(
            service, ctx.actor.user_id, refused=True, detail={"reason": "administrator_required"}
        )
    raise ForbiddenError(
        "only an Administrator may set up a poller, which makes the gateway fetch from an address",
        details={"reason": "administrators_only"},
    )


def _manage_realtime_poller(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """The pollers of the gateway read, stored and removed, by an ``Administrator`` alone and as
    the gateway's realtime routes do it."""
    service = _administrator(ctx, args)
    action = _action(args, _names(_POLLER_ACTIONS), _POLLER_READERS)
    actor, store = ctx.actor, service.realtime_store
    if action == "list":
        return RealtimePollerListResponse(
            pollers=[_poller_response(one) for one in store.list_pollers(viewer=actor)]
        ).model_dump(mode="json")
    if action == "delete":
        poller_id = _required_text(args, "poller_id")
        stored = store.get_poller(poller_id, viewer=actor)
        store.delete_poller(poller_id, viewer=actor)
        _audit_pollers(
            service,
            actor.user_id,
            refused=False,
            detail={"poller_id": poller_id, "stream_id": stored.stream_id, "removed": True},
        )
        return _poller_response(stored).model_dump(mode="json")
    config = _read(args, "config", RealtimePollerConfig)
    # The address is checked for a public host before anything is stored, and the stream the
    # poller fetches for must be configured.
    validate_poller_url(config.url)
    store.get_stream(config.stream_id, viewer=actor)
    stored = store.save_poller(config, viewer=actor)
    service.pollers.start()
    # The headers carry secrets: the record names them and says nothing of what they hold.
    _audit_pollers(
        service,
        actor.user_id,
        refused=False,
        detail={
            "poller_id": stored.poller_id,
            "stream_id": stored.stream_id,
            "header_names": list(stored.header_names),
        },
    )
    return _poller_response(stored).model_dump(mode="json")


# ---------------------------------------------------------------------------
# The tools as a client sees them
# ---------------------------------------------------------------------------


def _property(kind: str, description: str, **rules: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, **rules}


def _contract(model: type[BaseModel], description: str) -> dict[str, Any]:
    """The JSON Schema of a contract as a property of a tool's input schema, saying how the tool
    reads it. The contract's own schema is embedded, so the two cannot drift apart."""
    return {**model.model_json_schema(), "description": description}


def _action_property(actions: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """The ``action`` argument of a tool: one of a fixed set, each said in a line of its own."""
    lines = "\n".join(f"- {name}: {said}" for name, said in actions)
    return {
        "type": "string",
        "enum": [name for name, _ in actions],
        "description": "What the tool does.\n" + lines,
    }


def _input_schema(properties: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    """The input schema of a tool: an object of ``properties``, of which ``required`` must be
    sent.

    A property that is the JSON Schema of a contract brings definitions under ``$defs``; JSON
    Schema resolves them from the root of the schema, so they are moved here.
    """
    lifted = {
        name: {key: value for key, value in schema.items() if key != "$defs"}
        for name, schema in properties.items()
    }
    definitions = {
        key: definition
        for schema in properties.values()
        for key, definition in schema.get("$defs", {}).items()
    }
    schema: dict[str, Any] = {"type": "object", "properties": lifted}
    schema["required"] = list(required)
    if definitions:
        schema["$defs"] = definitions
    return schema


#: What each action of the three tools that have one does, as a client reads it in the schema.
_ASSET_ACTIONS: tuple[tuple[str, str], ...] = (
    (
        "list",
        "The assets the signed-in user may read: their own, and every asset for an Administrator.",
    ),
    (
        "meta",
        "How large one asset's canonical Parquet file is, and the name it is downloaded under.",
    ),
)
_STREAM_ACTIONS: tuple[tuple[str, str], ...] = (
    ("list", "The streams the signed-in user may read."),
    (
        "save",
        "Configure a stream from config, or write one that exists again for whoever may read it.",
    ),
    ("get", "One stream, as it is configured."),
    ("push_events", "Take a batch of events in, and say what the platform made of each."),
    ("snapshot", "A stream as it stands: its entities, its counts and the time of its last event."),
    ("events", "The newest events a stream took in, oldest first, at most limit of them."),
    ("rejections", "The newest events a stream refused, oldest first, each with its reason."),
)
_POLLER_ACTIONS: tuple[tuple[str, str], ...] = (
    ("list", "The pollers of the gateway."),
    ("save", "Store a poller from config, and start the poller loop where it is not turning."),
    ("delete", "Remove a poller; the stream it fetched for stays configured."),
)

_ID = "The id of the {what}, as {where} names it."


def register_data_tools(server: McpServer) -> None:
    """Register the four measured-data and realtime tools on ``server``.

    Each is registered under its own name. The server keeps a copy of every input schema, and the
    schemas are made here for the server being registered, so two servers share nothing. The
    names of the data adapters are read from the platform's registries as each server is built,
    so the schema lists exactly what a call may send.
    """
    adapters = _known_adapters()
    stream_id = _property("string", _ID.format(what="stream", where="its configuration"))
    server.register_tool(
        ToolSpec(
            name="ingest_data_asset",
            description=(
                "Ingest a raw export as a Collected Data Asset of the signed-in user, exactly as"
                " the console's upload and wsim ingest do, and answer with the asset's summary:"
                " its asset_id, version, kind, sha256, owner and when it was created, which"
                " measurements it carries throughout, and whether a MEASURED_SINR_TRACE Radio"
                " Interface may use it as a measured SINR trace. The export is an argument of the"
                " call and never a path, and nothing is read from the host: content is the export"
                " as UTF-8 text, or content_base64 holds its bytes as Base64, of at most 4 MiB once"
                " decoded; send it one way and not both. filename names the export while it is"
                " read, and its suffix says which format it is in: .csv, .json or .parquet. Where"
                " it is left out the export is raw.csv, and so CSV. adapter names the data adapter"
                " that converts the export. binding_map translates the raw ids of the export to the"
                " canonical ids of the scenario, and an empty object translates none;"
                " alignment_policy is the default policy where it is left out. An asset is"
                " immutable: the same asset_id and version with the same content is the same asset,"
                " and the same content under another name, or another content under the same name,"
                " is refused (409). An export the adapter cannot read is refused (400) and nothing"
                " is registered. Find the asset again with manage_data_asset."
            ),
            input_schema=_input_schema(
                {
                    "adapter": _property(
                        "string",
                        "The data adapter that converts the export, by the name the console's"
                        " upload"
                        " and wsim ingest accept.",
                        enum=adapters,
                    ),
                    "asset_id": _property(
                        "string", "The id of the Collected Data Asset the export is registered as."
                    ),
                    "version": _property(
                        "string", "The version of the asset, which is immutable once registered."
                    ),
                    "content": _property(
                        "string",
                        "The export itself, as UTF-8 text: a CSV document or a JSON array of"
                        " records, of at most 4 MiB. Never a path: a path sent here is text to"
                        " ingest. Send the export one way, as content or as content_base64.",
                    ),
                    "content_base64": _property(
                        "string",
                        "The export itself, its bytes as Base64: the way to send a Parquet export."
                        " Of at most 4 MiB once decoded. Send the export one way, as content or as"
                        " content_base64.",
                    ),
                    "filename": _property(
                        "string",
                        "The name of the export while it is read: a file name alone, ending in"
                        " .csv,"
                        " .json or .parquet to say which format it is in. It holds no slash, no"
                        " backslash and no two dots one after the other.",
                        maxLength=MAX_FILENAME_CHARS,
                        default=_DEFAULT_FILENAME,
                    ),
                    "binding_map": _contract(
                        BindingMap,
                        "The Binding Map of the asset, which translates the raw ids of the export"
                        " to"
                        " the canonical ids of the scenario. An empty object translates none, and"
                        " an"
                        " id the export names that a map leaves out is refused (422).",
                    ),
                    "alignment_policy": _contract(
                        DataAlignmentPolicy,
                        "How the times of the export are aligned to the simulation clock. The"
                        " default"
                        " policy where it is left out.",
                    ),
                },
                ("adapter", "asset_id", "version", "binding_map"),
            ),
            handler=_ingest_data_asset,
        )
    )
    server.register_tool(
        ToolSpec(
            name="manage_data_asset",
            description=(
                "Read the Collected Data Assets of the signed-in user; nothing is changed. With"
                " action list, answer the assets they may read, each as ingest_data_asset answered"
                " it: their own, and every asset for an Administrator. With action meta, answer how"
                " many bytes one asset's canonical Parquet file holds, and the name the console"
                " downloads it under. An asset of anybody else's is not found (404), exactly as an"
                " unknown one is not, so whose assets exist is never said. Ingest an export with"
                " ingest_data_asset."
            ),
            input_schema=_input_schema(
                {
                    "action": _action_property(_ASSET_ACTIONS),
                    "asset_id": _property("string", "The id of the asset; read by meta alone."),
                    "version": _property("string", "The version of the asset; read by meta alone."),
                },
                ("action",),
            ),
            handler=_manage_data_asset,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="manage_realtime_stream",
            description=(
                "Read and feed the realtime streams of the signed-in user, through which a Live"
                " Site"
                " reports Realtime Events. With action list, answer the streams they may read; save"
                " configures one from config, and writes a stream that exists again for whoever may"
                " read it; get answers one; push_events takes a batch of at most 500 events in and"
                " says what the platform made of each, as live, stale, future or rejected; snapshot"
                " answers a stream as it stands, with its entities and its counts; events and"
                " rejections answer the newest events a stream took in or refused, oldest first, at"
                " most limit of them. A stream of anybody else's, or one that is not configured, is"
                " not found (404), and nothing is read from it or written to it. Within a push"
                " every"
                " event stands alone: one that is malformed is refused on its own and counted as"
                " rejected, and the events around it are taken in. Set up a poller that fetches a"
                " stream's events for it with manage_realtime_poller."
            ),
            input_schema=_input_schema(
                {
                    "action": _action_property(_STREAM_ACTIONS),
                    "stream_id": stream_id,
                    "config": _contract(
                        RealtimeStreamConfig,
                        "The configuration of the stream to save: its stream_id, where its events"
                        " are"
                        " said to come from, its Binding Map, how long an event stays current, how"
                        " far ahead of the clock an event may be, and whether it takes events in."
                        " Read by save alone; the stream is named by stream_id for every other"
                        " action.",
                    ),
                    "events": {
                        "$defs": RealtimeEvent.model_json_schema()["$defs"],
                        "type": "array",
                        "maxItems": MAX_PUSHED_EVENTS,
                        "items": {
                            key: value
                            for key, value in RealtimeEvent.model_json_schema().items()
                            if key != "$defs"
                        },
                        "description": (
                            "The events of one push, each a Realtime Event as the Real-Time Event"
                            " IDL"
                            " defines it. The push is made to the stream of stream_id, and where"
                            " the"
                            " events are said to come from is the stream's own word. Read by"
                            " push_events alone."
                        ),
                    },
                    "limit": _property(
                        "integer",
                        "How many events a reading answers, counting from the newest. Read by"
                        " events"
                        " and rejections alone.",
                        minimum=1,
                        maximum=MAX_READ_EVENTS,
                        default=_DEFAULT_LIMIT,
                    ),
                },
                ("action",),
            ),
            handler=_manage_realtime_stream,
        )
    )
    server.register_tool(
        ToolSpec(
            name="manage_realtime_poller",
            description=(
                "Read and manage the pollers of the gateway, for an Administrator alone: a poller"
                " makes the gateway fetch the events of a stream from an address on a period."
                " Anybody else is refused (403) by every action, and a refused attempt to set up or"
                " remove a poller is written to the audit record. With action list, answer the"
                " pollers; save stores one from config, checks its address first and starts the"
                " poller loop; delete removes one, and the stream it fetched for stays configured."
                " The address must be http or https, must carry no user or password, and must name"
                " a"
                " public host: the loopback, a private network, a link-local address (the cloud"
                " metadata address among them) and a host that cannot be resolved are refused"
                " (400),"
                " and nothing is stored. An answer names the headers of a poller and never says"
                " what"
                " they hold. Configure the stream a poller fetches for with manage_realtime_stream."
            ),
            input_schema=_input_schema(
                {
                    "action": _action_property(_POLLER_ACTIONS),
                    "config": _contract(
                        RealtimePollerConfig,
                        "The poller to store: its poller_id, the stream_id of the stream it fetches"
                        " for, the url it fetches from, its period and its timeout, and the headers"
                        " sent with every fetch, whose values are secrets that no answer repeats."
                        " Read by save alone.",
                    ),
                    "poller_id": _property("string", "The id of the poller; read by delete alone."),
                },
                ("action",),
            ),
            handler=_manage_realtime_poller,
        )
    )
