"""The real-scene tools of the MCP server: a place from its survey, a scene from a template, a
walk from its CSV, a ``Twin`` session opened, and one ``Experiment`` read.

Five tools, each a thin adapter over what the platform already does. ``import_venue``,
``assemble_scene`` and ``map_walk_csv`` are the offline transforms of :mod:`wsim.scene_builders`
and of :mod:`wsim.adapters.csv_walk_mapper`: nothing is fetched, nothing is read from a file of
the host and nothing is stored. A caller hands over a document and is answered with a document,
and the same document makes the same answer. ``create_twin_session`` and ``experiment_detail``
are the gateway's own: who the caller is comes from the context, and what another ``User`` owns
or what belongs to a ``Live Site`` is refused by the gateway, exactly as it is over HTTP. Such a
refusal — a 404 that reveals nothing, a 403 that changes nothing, a 503 for an engine this host
cannot run — travels to the caller as it was raised.

**Arguments.** An argument that is missing, of the wrong type or outside its range is refused
with ``SCHEMA_VALIDATION_ERROR`` (400) before anything is built, and the refusal names the
argument. An argument sent as ``null`` counts as one that was not sent. A ``bool`` is never read
as a number or a count, a number that is not finite is outside every range, and a seed or a
statistics window is at most the largest integer of 64 bits, which is what the store keeps. A
string that cannot be written as UTF-8 is refused wherever it lies: a document can carry one as
an escape, and it can be written neither into an answer nor into the store. A refusal the
platform itself raises — of a document, by the builder that reads it — is passed on as it is:
its ``details`` name a ``reason``.

Nothing is kept between calls: the module holds its functions and read-only tables alone, every
input schema is made for the server that registers the tools, and a tool works only from the
context and the arguments of its own call.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ValidationError

from wsim.adapters.csv_walk_mapper import MAX_CSV_BYTES, MAX_CSV_ROWS, map_walk_csv
from wsim.contracts import (
    EngineBackendKind,
    SchemaValidationError,
    TwinSceneBundle,
    TwinVenue,
    VenueKind,
)
from wsim.gateway.listings import experiment_detail
from wsim.mcp import McpContext, McpServer, ToolSpec
from wsim.scene_builders.scene_assembler import (
    MAX_GATEWAYS,
    MAX_TERMINALS,
    MAX_TOTAL_PRBS,
    SUPPORTED_MAC_MODES,
    SUPPORTED_SCHEDULERS,
    SUPPORTED_TEMPLATES,
    MacMode,
    TemplateName,
    UplinkScheduler,
    assemble_scene,
)
from wsim.scene_builders.venue_import import MAX_IMPORT_BYTES, import_venue

if TYPE_CHECKING:  # the gateway is heavy; its type is needed for annotations alone
    from wsim.gateway.service import GatewayService

__all__ = ["register_m3_tools"]

#: The formats a venue is imported from, and the datums a height in a document is measured from.
_FORMATS: tuple[str, ...] = ("geojson", "osm_xml")
_HEIGHT_DATUMS: tuple[str, ...] = ("relative_to_ground", "amsl")
#: The largest whole number a signed 64-bit integer holds. The store keeps a statistics window
#: in one, and a seed is written out in digits to derive a stream from it.
_MAX_INT64 = (1 << 63) - 1

#: What each option of the tools is where a caller names none: what the builders take themselves,
#: which their input schemas declare as the default.
_DEFAULT_VERSION = "1.0.0"
_DEFAULT_HEIGHT_M = 12.0
_DEFAULT_SEED = 1
_DEFAULT_TEMPLATE: TemplateName = SUPPORTED_TEMPLATES[0]
_DEFAULT_DURATION_S = 10.0
_DEFAULT_BAND_HZ = 2.4e9
_DEFAULT_BANDWIDTH_HZ = 20e6
_DEFAULT_RATE_PPS = 20.0
_DEFAULT_STREAM_ID = "csv-walk"
_DEFAULT_OBJECT_ID = "probe-1"
_DEFAULT_WALK_HEIGHT_M = 1.5
_DEFAULT_TIME_ORIGIN = "1970-01-01T00:00:00Z"
_DEFAULT_WINDOW_MS = 100

#: MCP's own hint that a tool changes nothing, for the tools that only read or only compute: a
#: client may then call them without asking its user each time.
_READ_ONLY = {"readOnlyHint": True}


# ---------------------------------------------------------------------------
# Reading the arguments
# ---------------------------------------------------------------------------


def _refusal(argument: str, problem: str, **details: Any) -> SchemaValidationError:
    """The refusal of one argument; ``problem`` completes ``the argument <name> ...``."""
    return SchemaValidationError(
        f"the argument {argument!r} {problem}", details={"argument": argument, **details}
    )


def _kind(value: Any) -> str:
    """The JSON name of the type of ``value``, a boolean before an integer as JSON has it."""
    if value is None:
        return "null"
    for python, named in (
        (bool, "boolean"),
        (int, "integer"),
        (float, "number"),
        (str, "string"),
        (dict, "object"),
        (list, "array"),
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


def _shown(bound: float) -> str:
    """A bound as a message writes it: a whole number in all of its digits, and another number
    shortly."""
    return f"{bound:g}" if isinstance(bound, float) else str(bound)


def _bounds(low: float | None, high: float | None, *, low_open: bool = False) -> str:
    """``"greater than 0 and at most 60"``, ``"at least 1"``, ``"at most 20"``."""
    lower = (
        None if low is None else ("greater than" if low_open else "at least") + f" {_shown(low)}"
    )
    upper = None if high is None else f"at most {_shown(high)}"
    return " and ".join(part for part in (lower, upper) if part is not None)


def _text_value(name: str, value: Any) -> str:
    """A value that is text a JSON message can carry back."""
    if not isinstance(value, str):
        raise _wrong_type(name, value, "a string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _refusal(name, "must be UTF-8 text", reason="not_utf8") from None
    return value


def _utf8_tree(argument: str, value: Any) -> None:
    """Refuse a string of ``value``, wherever it lies among objects and arrays, that cannot be
    written as UTF-8.

    A document can carry such a string as a JSON escape, which is plain text until the document
    is read: a property of a GeoJSON feature, or a value nested in the parameters of a policy.
    It can be written neither into an answer nor into the store, so it is refused here as the
    fault of ``argument``. The walk keeps a stack of its own and recurses not at all.
    """
    pending: list[Any] = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                raise _refusal(
                    argument, "holds a string that is not UTF-8 text", reason="not_utf8"
                ) from None
        elif isinstance(item, dict):
            pending.extend(item.keys())
            pending.extend(item.values())
        elif isinstance(item, (list, tuple)):
            pending.extend(item)


def _saying(name: str, text: str) -> str:
    """Text that says something."""
    if not text:
        raise _refusal(name, "must be a non-empty string", reason="empty")
    return text


def _required_text(args: dict[str, Any], name: str) -> str:
    """A text argument the call cannot do without."""
    return _saying(name, _text_value(name, _required(args, name)))


def _text(args: dict[str, Any], name: str, *, default: str) -> str:
    """A text argument that says something: ``default`` when it is left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    return _saying(name, _text_value(name, value))


def _text_or_none(args: dict[str, Any], name: str) -> str | None:
    """A text argument that says something where it is sent: ``None`` when it is not."""
    value = _sent(args, name)
    if value is None:
        return None
    return _saying(name, _text_value(name, value))


def _any_text(args: dict[str, Any], name: str, *, default: str) -> str:
    """A text argument that may be empty: ``default`` when it is left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    return _text_value(name, value)


def _number_value(name: str, value: Any) -> float:
    """``value`` as a finite number. A ``bool`` is none, whatever Python's ``isinstance`` says of
    it, and so is a whole number too large to be written as any float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _wrong_type(name, value, "a number")
    try:
        number = float(value)
    except OverflowError:
        raise _refusal(name, "must be a finite number", reason="out_of_range") from None
    if not math.isfinite(number):
        raise _refusal(name, "must be a finite number", reason="out_of_range")
    return number


def _number(
    args: dict[str, Any],
    name: str,
    *,
    default: float,
    low: float | None = None,
    high: float | None = None,
    low_open: bool = False,
) -> float:
    """The number argument ``name``, finite and inside its bounds where it has any; ``default``
    when it is left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    number = _number_value(name, value)
    if (low is not None and (number <= low if low_open else number < low)) or (
        high is not None and number > high
    ):
        raise _refusal(
            name,
            f"must be {_bounds(low, high, low_open=low_open)}, not {number:g}",
            reason="out_of_range",
            minimum=low,
            maximum=high,
        )
    return number


def _number_or_none(args: dict[str, Any], name: str) -> float | None:
    """A finite number where the argument ``name`` is sent: ``None`` when it is not."""
    value = _sent(args, name)
    if value is None:
        return None
    return _number_value(name, value)


def _integer_value(name: str, value: Any) -> int:
    """``value`` as a whole number, which a ``bool`` never is."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise _wrong_type(name, value, "an integer")
    return value


def _written(whole: int) -> str:
    """``whole`` as a message writes it: in digits or, where it has more digits than Python
    writes out for an integer, by how many bits it has."""
    if abs(whole) <= _MAX_INT64:
        return str(whole)
    return f"an integer with {whole.bit_length()} bits"


def _bounded(name: str, whole: int, at_least: int | None, at_most: int | None) -> int:
    if (at_least is not None and whole < at_least) or (at_most is not None and whole > at_most):
        raise _refusal(
            name,
            f"must be {_bounds(at_least, at_most)}, not {_written(whole)}",
            reason="out_of_range",
            minimum=at_least,
            maximum=at_most,
        )
    return whole


def _integer(
    args: dict[str, Any],
    name: str,
    *,
    default: int,
    at_least: int | None = None,
    at_most: int | None = None,
) -> int:
    """The integer argument ``name`` inside its bounds, where it has any; ``default`` when it is
    left out or is ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    return _bounded(name, _integer_value(name, value), at_least, at_most)


def _integer_or_none(
    args: dict[str, Any], name: str, *, at_least: int | None = None, at_most: int | None = None
) -> int | None:
    """An integer inside its bounds where the argument ``name`` is sent: ``None`` when it is not."""
    value = _sent(args, name)
    if value is None:
        return None
    return _bounded(name, _integer_value(name, value), at_least, at_most)


def _flag(args: dict[str, Any], name: str, *, default: bool) -> bool:
    value = _sent(args, name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise _wrong_type(name, value, "a boolean")
    return value


def _one_of_value(name: str, value: Any, allowed: Sequence[str]) -> str:
    if not isinstance(value, str):
        raise _wrong_type(name, value, "the name of one of the allowed values")
    if value not in allowed:
        raise _refusal(
            name,
            f"must be one of {', '.join(repr(item) for item in allowed)}, not {value!r}",
            reason="not_one_of",
            allowed=list(allowed),
        )
    return value


def _one_of(args: dict[str, Any], name: str, allowed: Sequence[str], *, default: str) -> str:
    """An argument that must be one of ``allowed``: ``default`` when it is left out or is
    ``null``."""
    value = _sent(args, name)
    if value is None:
        return default
    return _one_of_value(name, value, allowed)


def _one_of_or_none(args: dict[str, Any], name: str, allowed: Sequence[str]) -> str | None:
    """One of ``allowed`` where the argument ``name`` is sent: ``None`` when it is not."""
    value = _sent(args, name)
    if value is None:
        return None
    return _one_of_value(name, value, allowed)


def _member[E: Enum](args: dict[str, Any], name: str, members: type[E], *, default: E) -> E:
    """The member of ``members`` the argument ``name`` names: ``default`` when it is left out or
    is ``null``. What comes back is the enumeration's own member, which is what the gateway
    reads."""
    value = _sent(args, name)
    if value is None:
        return default
    if not isinstance(value, str):
        raise _wrong_type(name, value, "the name of one of the allowed values")
    try:
        return members(value)
    except ValueError:
        allowed = [member.value for member in cast("Iterable[Enum]", members)]
        raise _refusal(
            name,
            f"must be one of: {', '.join(allowed)}; {value!r} is not",
            reason="not_one_of",
            allowed=allowed,
        ) from None


def _object(args: dict[str, Any], name: str) -> dict[str, Any] | None:
    """An object argument: ``None`` when it is left out or is ``null``. One holding a string that
    cannot be written as UTF-8 is refused."""
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _wrong_type(name, value, "an object")
    _utf8_tree(name, value)
    return value


def _names_of(args: dict[str, Any], name: str) -> dict[str, str] | None:
    """An argument that maps names to names: ``None`` when it is left out or is ``null``."""
    value = _object(args, name)
    if value is None:
        return None
    for named in (*value, *value.values()):
        _text_value(name, named)
    return value


def _read_as[Model: BaseModel](args: dict[str, Any], name: str, model: type[Model]) -> Model:
    """The object argument ``name``, read as the contract ``model``.

    What the contract refuses is refused as a schema error that names the argument and lists each
    field that is wrong and why, as the discovery and scene tools answer; what was sent is not
    echoed back.
    """
    value = _object(args, name)
    if value is None:
        raise _refusal(name, "is required", reason="missing_argument")
    try:
        return model.model_validate(value)
    except ValidationError as error:
        errors = [
            {
                "field": ".".join(str(part) for part in item["loc"]) or name,
                "message": str(item["msg"]),
                "type": str(item["type"]),
            }
            for item in error.errors(include_url=False)
        ]
        wrong = "; ".join(f"{item['field']}: {item['message']}" for item in errors)
        raise _refusal(
            name, f"is not a valid {model.__name__}: {wrong}", reason="malformed", errors=errors
        ) from None


def _lon_lat(args: dict[str, Any], name: str) -> tuple[float, float] | None:
    """``[lon_deg, lat_deg]``, each a finite number in its range: ``None`` when left out."""
    value = _sent(args, name)
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 2:
        raise _wrong_type(name, value, "an array of two numbers: [lon_deg, lat_deg]")
    longitude, latitude = (_number_value(name, given) for given in value)
    if abs(longitude) > 180.0 or abs(latitude) > 90.0:
        raise _refusal(
            name,
            "must hold a longitude from -180 to 180 and a latitude from -90 to 90",
            reason="out_of_range",
        )
    return longitude, latitude


def _content(args: dict[str, Any], name: str, *, limit: int, reason: str) -> str:
    """The document the caller sent, as text: required, and of at most ``limit`` bytes of UTF-8.

    The size is measured in bytes, and never counted in characters: a character of UTF-8 takes
    from one byte to four. A text with more characters than the limit is too large without being
    measured; one with fewer is measured, and may still be too large.
    """
    text = _text_value(name, _required(args, name))
    if len(text) > limit or len(text.encode("utf-8")) > limit:
        raise _refusal(name, f"must be at most {limit} bytes of UTF-8", reason=reason, limit=limit)
    return text


# ---------------------------------------------------------------------------
# What the tools are adapters of
# ---------------------------------------------------------------------------


def _service(ctx: McpContext) -> GatewayService:
    """The gateway of this call, typed: a context holds it without a type of its own."""
    service: GatewayService = ctx.service
    return service


def _import_venue(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """A ``Twin Venue`` made from the document the caller sent; nothing is stored."""
    # The document is measured before any other argument is read.
    content = _content(args, "content", limit=MAX_IMPORT_BYTES, reason="import_too_large")
    venue = import_venue(
        content,
        fmt=cast("Literal['geojson', 'osm_xml'] | None", _one_of_or_none(args, "fmt", _FORMATS)),
        venue_id=_required_text(args, "venue_id"),
        name=_required_text(args, "name"),
        version=_text(args, "version", default=_DEFAULT_VERSION),
        kind=_member(args, "kind", VenueKind, default=VenueKind.CAMPUS_3D),
        origin=_lon_lat(args, "origin"),
        default_height_m=_number(
            args, "default_height_m", default=_DEFAULT_HEIGHT_M, low=0.0, low_open=True
        ),
        height_datum=cast(
            "Literal['relative_to_ground', 'amsl']",
            _one_of(args, "height_datum", _HEIGHT_DATUMS, default=_HEIGHT_DATUMS[0]),
        ),
        seed=_integer(args, "seed", default=_DEFAULT_SEED, at_least=0, at_most=_MAX_INT64),
    )
    document = venue.model_dump(mode="json")
    # A property of the document is a string of the venue: one that cannot be written is the
    # fault of the document, and is refused before anything is answered.
    _utf8_tree("content", document)
    return document


def _assemble_scene(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """A scene laid out in a ``Twin Venue`` by a template; nothing is stored."""
    venue = _read_as(args, "venue", TwinVenue)
    # The scene is seeded with the venue's own seed where none is given, and the venue is written
    # out to be named by its digest: a seed beyond any integer of 64 bits fails at either.
    if venue.seed > _MAX_INT64:
        raise _refusal(
            "venue",
            "names a seed that no integer of 64 bits holds",
            reason="out_of_range",
            field="seed",
            maximum=_MAX_INT64,
        )
    bundle = assemble_scene(
        venue,
        template=cast(
            "TemplateName",
            _one_of(args, "template", SUPPORTED_TEMPLATES, default=_DEFAULT_TEMPLATE),
        ),
        bundle_id=_required_text(args, "bundle_id"),
        name=_required_text(args, "name"),
        description=_any_text(args, "description", default=""),
        duration_s=_number(args, "duration_s", default=_DEFAULT_DURATION_S, low=0.0, low_open=True),
        num_gateways=_integer_or_none(args, "num_gateways", at_least=1, at_most=MAX_GATEWAYS),
        num_terminals=_integer_or_none(args, "num_terminals", at_least=1, at_most=MAX_TERMINALS),
        band_center_hz=_number(
            args, "band_center_hz", default=_DEFAULT_BAND_HZ, low=0.0, low_open=True
        ),
        bandwidth_hz=_number(
            args, "bandwidth_hz", default=_DEFAULT_BANDWIDTH_HZ, low=0.0, low_open=True
        ),
        tx_power_dbm=_number_or_none(args, "tx_power_dbm"),
        rate_pps=_number(args, "rate_pps", default=_DEFAULT_RATE_PPS, low=0.0, low_open=True),
        enable_handover=_flag(args, "enable_handover", default=True),
        policy_params=_object(args, "policy_params"),
        seed=_integer_or_none(args, "seed", at_least=0, at_most=_MAX_INT64),
        mac_mode=cast(
            "MacMode",
            _one_of(args, "mac_mode", SUPPORTED_MAC_MODES, default=SUPPORTED_MAC_MODES[0]),
        ),
        ul_scheduler=cast(
            "UplinkScheduler",
            _one_of(args, "ul_scheduler", SUPPORTED_SCHEDULERS, default=SUPPORTED_SCHEDULERS[0]),
        ),
        total_prbs=_integer(args, "total_prbs", default=50, at_least=1, at_most=MAX_TOTAL_PRBS),
    )
    return bundle.model_dump(mode="json")


def _map_walk_csv(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """A measured walk made from the CSV the caller sent; nothing is stored."""
    content = _content(args, "content", limit=MAX_CSV_BYTES, reason="csv_too_large")
    mapped = map_walk_csv(
        content,
        stream_id=_text(args, "stream_id", default=_DEFAULT_STREAM_ID),
        column_map=_names_of(args, "column_map"),
        node_id_map=_names_of(args, "node_id_map"),
        origin_lon_lat=_lon_lat(args, "origin_lon_lat"),
        default_object_id=_text(args, "default_object_id", default=_DEFAULT_OBJECT_ID),
        default_dst_node_id=_text_or_none(args, "default_dst_node_id"),
        default_height_m=_number(args, "default_height_m", default=_DEFAULT_WALK_HEIGHT_M),
        time_origin_iso=_text(args, "time_origin_iso", default=_DEFAULT_TIME_ORIGIN),
        source_note=_any_text(args, "source_note", default=""),
    )
    return {
        "binding_map": mapped.binding_map.model_dump(mode="json"),
        "measured_walk": mapped.measured_walk.model_dump(mode="json"),
        "link_rows": [dict(row) for row in mapped.link_rows],
        "data_origin": mapped.data_origin.model_dump(mode="json"),
        "origin_note": mapped.origin_note,
        "source_sha256": mapped.source_sha256,
        "row_count": mapped.row_count,
        "detected_columns": dict(mapped.detected_columns),
    }


def _create_twin_session(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """A ``Twin`` session opened on a scene, by the gateway and as the gateway answers it."""
    bundle = _read_as(args, "bundle", TwinSceneBundle)
    # The store writes the scene out to keep it, and a run of the session derives its streams
    # from the seed of the scenario: a seed beyond any integer of 64 bits fails at either.
    if abs(bundle.scenario.base_seed) > _MAX_INT64:
        raise _refusal(
            "bundle",
            "names a seed that no integer of 64 bits holds",
            reason="out_of_range",
            field="scenario.base_seed",
            maximum=_MAX_INT64,
        )
    opened = _service(ctx).twin.create_session(
        ctx.actor,
        bundle,
        _member(args, "engine_backend", EngineBackendKind, default=EngineBackendKind.PYTHON_REF),
        _integer(args, "window_ms", default=_DEFAULT_WINDOW_MS, at_least=1, at_most=_MAX_INT64),
    )
    return opened.model_dump(mode="json")


def _experiment_detail(ctx: McpContext, args: dict[str, Any]) -> dict[str, Any]:
    """One ``Experiment`` with its variants, as the gateway's own listing reads it."""
    service = _service(ctx)
    detail = experiment_detail(service.store, ctx.actor, _required_text(args, "experiment_id"))
    return detail.model_dump(mode="json")


# ---------------------------------------------------------------------------
# The tools as a client sees them
# ---------------------------------------------------------------------------


def _schema(properties: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    """The input schema of a tool: an object of ``properties``, of which ``required`` must be
    sent."""
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = list(required)
    return schema


def _property(kind: str, description: str, **rules: Any) -> dict[str, Any]:
    return {"type": kind, "description": description, **rules}


#: A Twin Venue, and a scene, as the documents the tools take and give.
_VENUE_DOCUMENT = (
    "The Twin Venue as a document, as import_venue, save_venue or inspect_scene give it."
)
_SCENE_DOCUMENT = "The scene as a document, as assemble_scene, save_scene or inspect_scene give it."


def register_m3_tools(server: McpServer) -> None:
    """Register the five real-scene tools on ``server``.

    Each is registered under its own name. The server keeps a copy of every input schema, and the
    schemas are made here for the server being registered, so two servers share nothing.
    """
    server.register_tool(
        ToolSpec(
            name="import_venue",
            description=(
                "Turn a place into a Twin Venue from a document sent as text, in GeoJSON or in OSM"
                " XML. Nothing is fetched and nothing is read from the host: content is the"
                f" document itself, of at most {MAX_IMPORT_BYTES // 1024 // 1024} MiB of UTF-8, and"
                " never a path. Its polygons become obstacles and its lines routes, in metres east"
                " and north of origin. The venue is answered and not stored: store it with"
                " save_venue, and"
                " assemble a scene in it with assemble_scene. The same document makes the same"
                " venue."
            ),
            input_schema=_schema(
                {
                    "content": _property(
                        "string",
                        "The document itself: a GeoJSON FeatureCollection or Feature, or OSM XML"
                        " with osm as its root element.",
                    ),
                    "venue_id": _property("string", "The id of the venue."),
                    "name": _property("string", "The name of the venue."),
                    "fmt": {
                        "type": "string",
                        "description": (
                            "The format of the document. Where it is left out, the document is read"
                            " as GeoJSON where it begins with an opening brace, and as OSM XML"
                            " where it begins with <."
                        ),
                        "enum": list(_FORMATS),
                    },
                    "version": _property(
                        "string", "The version of the venue.", default=_DEFAULT_VERSION
                    ),
                    "kind": {
                        "type": "string",
                        "description": "What sort of place the venue is.",
                        "enum": [member.value for member in cast("Iterable[Enum]", VenueKind)],
                        "default": VenueKind.CAMPUS_3D.value,
                    },
                    "origin": {
                        "type": "array",
                        "description": (
                            "The longitude and the latitude, in degrees, from which the venue's"
                            " metres are measured: [lon_deg, lat_deg]. Where it is left out, the"
                            " centre of the box the features span is taken."
                        ),
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                    },
                    "default_height_m": _property(
                        "number",
                        "How high a body rises when the document says neither how tall it is nor"
                        " how many storeys it has.",
                        exclusiveMinimum=0,
                        default=_DEFAULT_HEIGHT_M,
                    ),
                    "height_datum": {
                        "type": "string",
                        "description": (
                            "From what a height in the document is measured: from the ground, or"
                            " from mean sea level, as the altitude of the top of the body."
                        ),
                        "enum": list(_HEIGHT_DATUMS),
                        "default": _HEIGHT_DATUMS[0],
                    },
                    "seed": _property(
                        "integer",
                        "The seed of the venue.",
                        minimum=0,
                        maximum=_MAX_INT64,
                        default=_DEFAULT_SEED,
                    ),
                },
                ("content", "venue_id", "name"),
            ),
            handler=_import_venue,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="assemble_scene",
            description=(
                "Put a network into a Twin Venue: a scene, as a Twin Scene Bundle, with its"
                " gateways, its terminals, the Logical Links between them, the traffic and the A3"
                " handover policy, laid out after a template. Nothing is stored: save the scene"
                " with save_scene, or open a Twin session on it with create_twin_session. The venue"
                " is left as it is, and every node its Live Site locks is one of the scene's first"
                " gateways. The same venue and the same arguments make the same scene. An answer"
                " too large for the context budget is cut back and marked truncated: assemble again"
                " with fewer gateways or terminals."
            ),
            input_schema=_schema(
                {
                    "venue": _property("object", _VENUE_DOCUMENT),
                    "bundle_id": _property("string", "The id of the scene."),
                    "name": _property("string", "The name of the scene."),
                    "template": {
                        "type": "string",
                        "description": (
                            "The layout of the scene. campus_grid: four gateways across the venue"
                            " and six terminals that walk its routes or stand scattered over it."
                            " indoor_office: three gateways at ceiling level and four terminals."
                            " corridor_handover: three gateways along the venue's longest route and"
                            " two terminals that walk it, so that each is handed on from one"
                            " gateway to the next."
                        ),
                        "enum": list(SUPPORTED_TEMPLATES),
                        "default": _DEFAULT_TEMPLATE,
                    },
                    "description": _property(
                        "string", "What the scene says of itself.", default=""
                    ),
                    "duration_s": _property(
                        "number",
                        "How long the scenario of the scene runs, in seconds.",
                        exclusiveMinimum=0,
                        default=_DEFAULT_DURATION_S,
                    ),
                    "num_gateways": _property(
                        "integer",
                        "How many gateways the scene holds; the template's own count where left"
                        " out.",
                        minimum=1,
                        maximum=MAX_GATEWAYS,
                    ),
                    "num_terminals": _property(
                        "integer",
                        "How many terminals the scene holds; the template's own count where left"
                        " out.",
                        minimum=1,
                        maximum=MAX_TERMINALS,
                    ),
                    "band_center_hz": _property(
                        "number",
                        "The centre of the band every Radio Interface of the scene works in.",
                        exclusiveMinimum=0,
                        default=_DEFAULT_BAND_HZ,
                    ),
                    "bandwidth_hz": _property(
                        "number",
                        "How wide the band of every Radio Interface of the scene is.",
                        exclusiveMinimum=0,
                        default=_DEFAULT_BANDWIDTH_HZ,
                    ),
                    "tx_power_dbm": _property(
                        "number",
                        "The power every node sends with, in dBm. Where it is left out, each kind"
                        " of node sends with the power of the template.",
                    ),
                    "rate_pps": _property(
                        "number",
                        "How many packets a second each terminal sends.",
                        exclusiveMinimum=0,
                        default=_DEFAULT_RATE_PPS,
                    ),
                    "enable_handover": _property(
                        "boolean",
                        "Whether the A3 handover policy is bound over the nodes of the scene.",
                        default=True,
                    ),
                    "policy_params": _property(
                        "object",
                        "The parameters of the A3 handover policy: hysteresis_db,"
                        " time_to_trigger_s, min_time_of_stay_s, min_target_rsrp_dbm and"
                        " destination_node_id, each as the policy's own schema takes it.",
                    ),
                    "seed": _property(
                        "integer",
                        "The seed of the scene; the venue's own seed where left out.",
                        minimum=0,
                        maximum=_MAX_INT64,
                    ),
                    "mac_mode": {
                        "type": "string",
                        "description": (
                            "MAC scheme mounted on every node: tdma (default) or ul_grant"
                            " (gateway-granted PRB uplink scheduling)."
                        ),
                        "enum": list(SUPPORTED_MAC_MODES),
                        "default": SUPPORTED_MAC_MODES[0],
                    },
                    "ul_scheduler": {
                        "type": "string",
                        "description": (
                            "Uplink PRB scheduler used when mac_mode is ul_grant: rr (round-robin)"
                            " or pf (proportional fair)."
                        ),
                        "enum": list(SUPPORTED_SCHEDULERS),
                        "default": SUPPORTED_SCHEDULERS[0],
                    },
                    "total_prbs": _property(
                        "integer",
                        "Physical Resource Blocks per slot when mac_mode is ul_grant.",
                        minimum=1,
                        maximum=MAX_TOTAL_PRBS,
                        default=50,
                    ),
                },
                ("venue", "bundle_id", "name"),
            ),
            handler=_assemble_scene,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="map_walk_csv",
            description=(
                "Turn the CSV of a walk test into a measured walk: its readings as the realtime"
                " batch that records a walk, the Binding Map that translates the ids of the"
                " collector, and one link row for each reading. Nothing is fetched and nothing is"
                " read from the host: content is the CSV itself, of at most"
                f" {MAX_CSV_BYTES // 1024 // 1024} MiB of UTF-8 and {MAX_CSV_ROWS} readings, and"
                " never a path. Which column holds what is read from the headers, or named in"
                " column_map. A position in degrees is projected from origin_lon_lat onto the local"
                " ENU tangent plane; one in metres is taken as it is. The walk is answered and"
                " stored nowhere. A walk too large for the context budget is cut back and marked"
                " truncated: map a CSV of fewer readings to read its events."
            ),
            input_schema=_schema(
                {
                    "content": _property(
                        "string",
                        "The CSV itself: one line of headers, and one line for each reading. It"
                        " needs a column of timestamps, a position in degrees or in metres, and at"
                        " least one column of RF metrics.",
                    ),
                    "stream_id": _property(
                        "string",
                        "The stream the measured walk belongs to.",
                        default=_DEFAULT_STREAM_ID,
                    ),
                    "column_map": _property(
                        "object",
                        "For each field of a reading, the header of the column that holds it:"
                        " timestamp, lon, lat, alt, x, y, z, object_id, dst_node_id, rsrp_dbm,"
                        " sinr_db, path_loss_db, ref_signal_power_dbm or"
                        " noise_plus_interference_dbm. A field left out is found by its header.",
                    ),
                    "node_id_map": _property(
                        "object",
                        "For each id the CSV gives an object, the canonical node it names. An id"
                        " left out keeps its own name.",
                    ),
                    "origin_lon_lat": {
                        "type": "array",
                        "description": (
                            "The longitude and the latitude, in degrees, from which a position in"
                            " degrees is measured: [lon_deg, lat_deg]. Where it is left out, the"
                            " position of the first reading is taken."
                        ),
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                    },
                    "default_object_id": _property(
                        "string",
                        "The object every reading is of, where the CSV names none.",
                        default=_DEFAULT_OBJECT_ID,
                    ),
                    "default_dst_node_id": _property(
                        "string",
                        "The destination of every link row, where the CSV names none.",
                    ),
                    "default_height_m": _property(
                        "number",
                        "How high a reading stands, in metres, where the CSV names no height.",
                        default=_DEFAULT_WALK_HEIGHT_M,
                    ),
                    "time_origin_iso": _property(
                        "string",
                        "The instant a numeric timestamp counts its seconds from, written as"
                        " ISO-8601 text.",
                        default=_DEFAULT_TIME_ORIGIN,
                    ),
                    "source_note": _property(
                        "string",
                        "What the caller says of the source of the readings, written in front of"
                        " the mapping's own note.",
                        default="",
                    ),
                },
                ("content",),
            ),
            handler=_map_walk_csv,
            annotations=dict(_READ_ONLY),
        )
    )
    server.register_tool(
        ToolSpec(
            name="create_twin_session",
            description=(
                "Open a Twin session on a scene for the signed-in user, and answer with the"
                " session: its session_id, the Engine Backend it runs on and the length of its"
                " statistics windows. The scene must run in a Twin Venue the user may read, named"
                " by the digest the library stored it under: assemble_scene gives such a scene. A"
                " scene that would change what belongs to the venue's Live Site is refused (403"
                " SITE_BOUNDARY_LOCKED). An Engine Backend this host cannot run is refused (503"
                " ENGINE_UNAVAILABLE): call host_capabilities to see which can. Follow the session"
                " with edit_scene and recommend_stations. Each call opens a session of its own."
            ),
            input_schema=_schema(
                {
                    "bundle": _property("object", _SCENE_DOCUMENT),
                    "engine_backend": {
                        "type": "string",
                        "description": "The Engine Backend the session's runs are made on.",
                        "enum": [kind.value for kind in cast("Iterable[Enum]", EngineBackendKind)],
                        "default": EngineBackendKind.PYTHON_REF.value,
                    },
                    "window_ms": _property(
                        "integer",
                        "The length of the statistics windows the session's runs are aggregated"
                        " into, in milliseconds.",
                        minimum=1,
                        maximum=_MAX_INT64,
                        default=_DEFAULT_WINDOW_MS,
                    ),
                },
                ("bundle",),
            ),
            handler=_create_twin_session,
        )
    )
    server.register_tool(
        ToolSpec(
            name="experiment_detail",
            description=(
                "Read one experiment with its variants: for each seed and each point of its sweep,"
                " the run it made, how it ended, the error that stopped it and what it measured."
                " The experiment_id is the target_ref_id of the Job that submit_experiment answered"
                " with, once it has succeeded. An experiment of anybody else's is not found."
            ),
            input_schema=_schema(
                {"experiment_id": _property("string", "The id of the experiment.")},
                ("experiment_id",),
            ),
            handler=_experiment_detail,
            annotations=dict(_READ_ONLY),
        )
    )
